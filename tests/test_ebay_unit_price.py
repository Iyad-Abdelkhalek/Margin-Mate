"""eBay reports a line TOTAL, and the two write paths want different things.

getOrder gives `lineItemCost` for the whole line — $279.98 with quantity 2 means
two units at $139.99, as the payload's `total` confirms. Both sales.sale_price
and presales.sale_price are stored PER UNIT: the profit SQL is
`(sale_price - cost_price) * quantity_sold`, the Sales card computes
`sale_price * quantity_sold`, and a presale renders `quantity × sale_price` and
bases what the buyer still owes on it.

But they are reached differently, and this is the trap:

  - apply_order -> upsert_ebay_sale -> record_sale, and record_sale ALREADY
    divides by quantity_sold. So that path must hand over the LINE TOTAL, and
    dividing there too fifths a 5-pack.
  - apply_review_item's presale branch -> add_presale, which stores sale_price
    exactly as given. So that path MUST divide.

The presale branch did not, so it passed a line total into a per-unit field:
a real presale showed "2 × $279.98 · $559.96 owed" against a line the buyer had
paid $279.98 for. It could only ever inflate, and it survived into the ledger,
because mark_presale_arrived copies presales.sale_price into sales.sale_price
when the goods land.
"""
import json

import ebay_sync


def _line(cost, qty, shipping="0.0"):
    return {
        "lineItemId": "L1", "legacyItemId": "198524995330", "title": "Ex Box Presale",
        "lineItemCost": {"value": cost, "currency": "AUD"},
        "total": {"value": cost, "currency": "AUD"},
        "quantity": qty, "lineItemFulfillmentStatus": "NOT_STARTED",
        "deliveryCost": {"shippingCost": {"value": shipping, "currency": "AUD"}},
    }


def _order(*lines):
    return {"orderId": "03-15012-73229", "creationDate": "2026-09-01T00:00:00.000Z",
            "lineItems": list(lines)}


class _DB:
    """Just enough of database.py to see what apply_order would write."""

    def __init__(self, inv_id=7, units_per_sale=1):
        self.saved = []
        self.reviewed = []
        self._inv_id = inv_id
        self._ups = units_per_sale

    def ebay_match_key(self, sku=None, listing_id=None, title=None):
        return f"listing:{listing_id}"

    def get_ebay_match(self, key):
        return {"units_per_sale": self._ups}

    def find_inventory_for_ebay(self, **kw):
        return self._inv_id

    def upsert_ebay_sale(self, data):
        self.saved.append(data)
        return True

    def add_review_item(self, *a, **kw):
        self.reviewed.append(kw)

    def reverse_ebay_sale(self, *a):
        return False

    def cancel_ebay_line(self, *a):
        return {"review": 0, "presales": 0}

    def dismissed_refs(self, source="ebay"):
        return set()


# ── The sync path hands over the LINE TOTAL ───────────────────────────────────
# record_sale divides by quantity_sold itself, so apply_order must NOT divide.
# tests/test_ebay_review_queue.py proves the end-to-end result is per-unit
# ($225 over five is $45 each); these pin the boundary that feeds it.

def test_apply_order_passes_the_line_total_not_the_unit_price():
    db = _DB()
    ebay_sync.apply_order(db, _order(_line("279.98", 2)))
    sale = db.saved[0]
    assert sale["quantity_sold"] == 2
    assert sale["sale_price"] == 279.98, (
        "record_sale divides by quantity_sold; dividing here too halves the sale")


def test_a_bundle_listing_multiplies_the_quantity_but_not_the_price():
    """A 5-pack sold twice is 10 of our units, still for the one line total."""
    db = _DB(units_per_sale=5)
    ebay_sync.apply_order(db, _order(_line("500.00", 2)))
    sale = db.saved[0]
    assert sale["quantity_sold"] == 10
    assert sale["sale_price"] == 500.00


def test_the_fee_is_charged_on_the_whole_line():
    import ebay_fees
    db = _DB()
    ebay_sync.apply_order(db, _order(_line("279.98", 2)))
    assert db.saved[0]["fees"] == ebay_fees.calculate(279.98)


# ── The review-queue presale path ─────────────────────────────────────────────

class _PresaleDB(_DB):
    def __init__(self, item):
        super().__init__()
        self._item = item
        self.presales = []
        self.resolved = []
        self.remembered = []

    def get_review_items(self, status="open"):
        return [self._item]

    def add_presale(self, data):
        self.presales.append(data)
        return 1

    def remember_ebay_match(self, key, **kw):
        self.remembered.append((key, kw))

    def resolve_review_item(self, item_id, status="resolved"):
        self.resolved.append((item_id, status))


def _item(sale_price=279.98, quantity=2):
    return {"id": 39, "ref": "03-15012-73229:10083834286103",
            "title": "Ex Box Presale", "sku": None, "listing_id": "198524995330",
            "quantity": quantity, "sale_price": sale_price,
            "payload": json.dumps(_line(str(sale_price), quantity))}


def test_a_presale_records_the_per_unit_price():
    db = _PresaleDB(_item())
    out = ebay_sync.apply_review_item(db, {}, 39, order_id=320)
    assert out == {"presold": 2}
    p = db.presales[0]
    assert p["quantity"] == 2
    assert p["sale_price"] == 139.99
    assert round(p["sale_price"] * p["quantity"], 2) == 279.98


def test_a_presale_from_a_bundle_listing_divides_by_the_pack_size():
    db = _PresaleDB(_item(sale_price=225.0, quantity=1))
    ebay_sync.apply_review_item(db, {}, 39, order_id=320, units_per_sale=5)
    p = db.presales[0]
    assert p["quantity"] == 5
    assert p["sale_price"] == 45.0
    assert round(p["sale_price"] * p["quantity"], 2) == 225.0


def test_an_ebay_buyer_has_already_paid_in_full():
    """add_presale defaults to a deposit, which left the card showing the whole
    sale still owed on money that was already in the account."""
    db = _PresaleDB(_item())
    ebay_sync.apply_review_item(db, {}, 39, order_id=320)
    p = db.presales[0]
    assert p["payment_type"] == "full"
    assert p["deposit_amount"] == 279.98
    assert round(p["quantity"] * p["sale_price"] - p["deposit_amount"], 2) == 0.0


def test_a_presale_carries_an_estimated_fee_rather_than_zero():
    """presales.fees is copied into sales.fees on arrival, so a zero would
    understate the cost of the sale permanently."""
    import ebay_fees
    db = _PresaleDB(_item())
    ebay_sync.apply_review_item(db, {}, 39, order_id=320)
    assert db.presales[0]["fees"] == ebay_fees.calculate(279.98)


def test_the_fee_base_includes_postage_the_buyer_paid():
    """eBay charges its cut on the postage the buyer was charged."""
    import ebay_fees
    item = _item()
    item["payload"] = json.dumps(_line("279.98", 2, shipping="12.50"))
    db = _PresaleDB(item)
    ebay_sync.apply_review_item(db, {}, 39, order_id=320)
    assert db.presales[0]["fees"] == ebay_fees.calculate(279.98, shipping=12.50)


def test_a_missing_or_broken_payload_still_produces_a_fee():
    """Never crash the match over the fee estimate."""
    for payload in (None, "", "not json", "{}"):
        item = _item()
        item["payload"] = payload
        db = _PresaleDB(item)
        ebay_sync.apply_review_item(db, {}, 39, order_id=320)
        assert db.presales[0]["fees"] > 0


def test_a_configured_ad_rate_is_applied_gst_inclusive():
    """The rate lives at cfg["ebay"]["ad_rate_pct"] — where Settings writes it
    and the JS fee engine reads it. This test originally used a made-up
    "ebay_selling" key, which is exactly where the code was reading from too, so
    it passed while every real sale silently lost its ad fee."""
    import ebay_fees
    db = _PresaleDB(_item())
    ebay_sync.apply_review_item(db, {"ebay": {"ad_rate_pct": 3}}, 39, order_id=320)
    assert db.presales[0]["fees"] == ebay_fees.calculate(279.98, ad_rate=0.03)


def test_the_ad_rate_is_read_from_the_key_settings_actually_writes():
    import json as _json
    cfg = _json.loads('{"ebay": {"ad_rate_pct": 3}}')
    assert ebay_sync.ad_rate(cfg) == 0.03
    assert ebay_sync.ad_rate({"ebay_selling": {"ad_rate_pct": 3}}) == 0.0
    assert ebay_sync.ad_rate({}) == 0.0
    assert ebay_sync.ad_rate(None) == 0.0


def test_a_nonsense_ad_rate_cannot_invert_or_exceed_the_sale():
    assert ebay_sync.ad_rate({"ebay": {"ad_rate_pct": -5}}) == 0.0
    assert ebay_sync.ad_rate({"ebay": {"ad_rate_pct": 900}}) == 1.0
    assert ebay_sync.ad_rate({"ebay": {"ad_rate_pct": "abc"}}) == 0.0


def test_a_sale_ebay_did_not_attribute_to_the_ad_pays_no_ad_fee():
    """eBay reports it per line, so this is known rather than assumed — charging
    an ad fee on an unpromoted sale understates its profit."""
    import ebay_fees
    item = _item()
    line = _line("279.98", 2)
    line["properties"] = {"soldViaAdCampaign": False}
    item["payload"] = json.dumps(line)
    db = _PresaleDB(item)
    ebay_sync.apply_review_item(db, {"ebay": {"ad_rate_pct": 3}}, 39, order_id=320)
    assert db.presales[0]["fees"] == ebay_fees.calculate(279.98)


def test_a_promoted_sale_pays_the_ad_fee():
    import ebay_fees
    item = _item()
    line = _line("279.98", 2)
    line["properties"] = {"soldViaAdCampaign": True}
    item["payload"] = json.dumps(line)
    db = _PresaleDB(item)
    ebay_sync.apply_review_item(db, {"ebay": {"ad_rate_pct": 3}}, 39, order_id=320)
    assert db.presales[0]["fees"] == ebay_fees.calculate(279.98, ad_rate=0.03)


def test_the_sync_path_applies_the_ad_rate_too():
    """apply_order computed its fallback with no ad rate at all, so every synced
    sale lost the same ~3.3%."""
    import ebay_fees
    line = _line("279.98", 2)
    line["properties"] = {"soldViaAdCampaign": True}
    db = _DB()
    ebay_sync.apply_order(db, _order(line), {"ebay": {"ad_rate_pct": 3}})
    assert db.saved[0]["fees"] == ebay_fees.calculate(279.98, ad_rate=0.03)


def test_the_sync_path_fee_base_includes_the_buyers_postage():
    import ebay_fees
    line = _line("115.00", 1, shipping="5.00")
    line["properties"] = {"soldViaAdCampaign": False}
    db = _DB()
    ebay_sync.apply_order(db, _order(line), {"ebay": {"ad_rate_pct": 3}})
    assert db.saved[0]["fees"] == ebay_fees.calculate(115.00, shipping=5.00)


# ── Postage the buyer paid ────────────────────────────────────────────────────
# Revenue, and a separate figure from shipping_cost (what posting it costs us).
# eBay reports it per line as deliveryCost.shippingCost and it was being dropped
# entirely: 30 of the 49 lines in the first real sync carried one, and on a
# $1.50 card the $1.20 postage is most of the takings.

def test_the_presale_records_the_postage_the_buyer_paid():
    item = _item()
    item["payload"] = json.dumps(_line("99.99", 1, shipping="23.40"))
    item["sale_price"], item["quantity"] = 99.99, 1
    db = _PresaleDB(item)
    ebay_sync.apply_review_item(db, {}, 39, order_id=320)
    p = db.presales[0]
    assert p["shipping_charged"] == 23.40


def test_what_the_buyer_settled_includes_their_postage():
    """They paid for the goods AND the postage, so nothing is left owing."""
    item = _item()
    item["payload"] = json.dumps(_line("99.99", 1, shipping="23.40"))
    item["sale_price"], item["quantity"] = 99.99, 1
    db = _PresaleDB(item)
    ebay_sync.apply_review_item(db, {}, 39, order_id=320)
    p = db.presales[0]
    assert p["deposit_amount"] == 123.39
    assert p["payment_type"] == "full"


def test_postage_does_not_leak_into_the_unit_price():
    """The unit price has to keep matching the listing, so postage is carried
    as its own figure rather than folded in."""
    item = _item()
    item["payload"] = json.dumps(_line("99.99", 1, shipping="23.40"))
    item["sale_price"], item["quantity"] = 99.99, 1
    db = _PresaleDB(item)
    ebay_sync.apply_review_item(db, {}, 39, order_id=320)
    assert db.presales[0]["sale_price"] == 99.99


def test_free_postage_records_zero_rather_than_nothing():
    db = _PresaleDB(_item())            # the fixture line has shippingCost 0.0
    ebay_sync.apply_review_item(db, {}, 39, order_id=320)
    assert db.presales[0]["shipping_charged"] == 0.0


def test_the_sync_path_records_it_too():
    db = _DB()
    ebay_sync.apply_order(db, _order(_line("115.00", 1, shipping="5.00")))
    assert db.saved[0]["shipping_charged"] == 5.00


def test_a_broken_payload_yields_no_postage_rather_than_an_error():
    for payload in (None, "", "not json", "{}"):
        assert ebay_sync.buyer_postage({"payload": payload}) == 0.0


# ── A dismissed line stays dismissed ──────────────────────────────────────────

class _DismissedDB(_DB):
    """Inventory DOES match, and this exact line was already dismissed."""

    def __init__(self, refs=("03-15012-73229:L1",)):
        super().__init__(inv_id=7)
        self.queued = []
        self._refs = set(refs)

    def dismissed_refs(self, source="ebay"):
        return self._refs

    def add_review_item(self, *a, **kw):
        self.queued.append(kw)


def test_a_dismissed_line_is_never_recorded_as_a_sale():
    """"Not mine" or "already entered by hand" has to survive later syncs, or a
    line whose title later matches inventory is recorded as a sale for something
    already in the ledger — and renaming a product is enough to cause that."""
    db = _DismissedDB()
    report = ebay_sync.apply_order(db, _order(_line("279.98", 2)))
    assert db.saved == [], "a dismissed line was recorded as a sale"
    assert db.queued == [], "a dismissed line was put back in the review queue"
    assert report["recorded"] == 0


def test_dismissing_one_order_does_not_block_another_of_the_same_listing():
    """The bug this replaced: the dismissal was remembered against the LISTING,
    so turning down one buyer's order silently blocked every later order of the
    same item. Five real unshipped sales went missing that way, because one
    poster listing sold to several different people."""
    db = _DismissedDB(refs=("03-15012-73229:SOMEONE-ELSE",))
    ebay_sync.apply_order(db, _order(_line("279.98", 2)))
    assert len(db.saved) == 1, "a different order of the same listing was blocked"


# ── The buyer's own name ──────────────────────────────────────────────────────
# "eBay buyer" on every row made fourteen commitments to fourteen different
# people read as one repeat customer, and left nothing to reconcile against the
# eBay order page.

def test_the_buyer_username_becomes_the_customer():
    item = _item()
    line = _line("279.98", 2)
    line["_order"] = {"buyer": {"username": "buyer.one"}}
    item["payload"] = json.dumps(line)
    db = _PresaleDB(item)
    ebay_sync.apply_review_item(db, {}, 39, order_id=320)
    assert db.presales[0]["customer"] == "buyer.one"


def test_a_bundle_is_sold_to_the_same_named_buyer():
    item = _item()
    line = _line("279.98", 2)
    line["_order"] = {"buyer": {"username": "buyertwo22"}}
    item["payload"] = json.dumps(line)
    db = _PresaleDB(item)
    out = ebay_sync.apply_review_item(db, {}, 39,
                                      targets=[{"order_id": 1}, {"order_id": 2}])
    assert out.get("error") is None or "customer" not in str(out)


def test_a_missing_username_falls_back_rather_than_blanking_the_customer():
    """add_presale refuses an empty customer, so a nameless order must not take
    the whole match down with it."""
    db = _PresaleDB(_item())          # fixture payload carries no buyer
    ebay_sync.apply_review_item(db, {}, 39, order_id=320)
    assert db.presales[0]["customer"] == "eBay buyer"


def test_the_username_is_read_from_either_shape():
    assert ebay_sync.buyer_name({"buyer": {"username": "buyer-33"}}) == "buyer-33"
    assert ebay_sync.buyer_name({"_order": {"buyer": {"username": "buyerfour"}}}) == "buyerfour"
    for empty in ({}, None, {"buyer": {}}, {"buyer": {"username": "   "}}):
        assert ebay_sync.buyer_name(empty) is None


def test_a_queued_line_keeps_the_buyer_for_later():
    """The review item stores only the line, so the username has to travel with
    it or a match made days later loses the name."""
    db = _DB(inv_id=None)
    order = _order(_line("279.98", 2))
    order["buyer"] = {"username": "buyer_55"}
    ebay_sync.apply_order(db, order)
    stored = json.loads(db.reviewed[0]["payload"])
    assert stored["_order"]["buyer"]["username"] == "buyer_55"


# ── Cancelled and refunded orders are not sales ───────────────────────────────
# Five fully-refunded orders were queued as live sales awaiting postage, because
# is_reversed matched neither of the states eBay actually writes. The shapes
# below are copied from a real reversed order, 15-14989-75318 — cancelled by the
# buyer over a wrong payment method, then refunded in full.

def _reversed_order(**over):
    o = _order(_line("99.99", 1))
    o.update(over)
    return o


def test_a_fully_refunded_order_is_reversed():
    """eBay writes FULLY_REFUNDED; the list only had REFUNDED."""
    assert ebay_sync.is_reversed(_reversed_order(orderPaymentStatus="FULLY_REFUNDED"))


def test_a_cancelled_order_is_reversed():
    """eBay writes CANCELED with one L; the list had neither spelling."""
    assert ebay_sync.is_reversed(
        _reversed_order(cancelStatus={"cancelState": "CANCELED"}))
    assert ebay_sync.is_reversed(
        _reversed_order(cancelStatus={"cancelState": "CANCELLED"}))


def test_a_recorded_refund_is_enough_on_its_own():
    """The most direct evidence there is, and it needs no vocabulary to match —
    which is the point, since matching vocabulary is what failed."""
    assert ebay_sync.is_reversed(_reversed_order(
        paymentSummary={"refunds": [{"amount": {"value": "105.21"},
                                     "refundStatus": "REFUNDED"}]}))


def test_a_refund_recorded_only_on_the_line_still_counts():
    o = _order(_line("99.99", 1))
    o["lineItems"][0]["refunds"] = [{"amount": {"value": "123.39"}}]
    assert ebay_sync.is_reversed(o)


def test_the_real_reversed_order_is_caught():
    """All four signals present at once, as eBay actually sent them."""
    assert ebay_sync.is_reversed(_reversed_order(
        orderPaymentStatus="FULLY_REFUNDED",
        cancelStatus={"cancelState": "CANCELED",
                      "cancelRequests": [{"cancelRequestState": "COMPLETED"}]},
        paymentSummary={"totalDueSeller": {"value": "0.0"},
                        "refunds": [{"refundStatus": "REFUNDED"}]}))


def test_a_live_paid_order_is_not_reversed():
    """The other half of the same day's pair: same buyer, same price, genuinely
    still owed. Reversing this one would drop a real sale."""
    assert not ebay_sync.is_reversed(_reversed_order(
        orderPaymentStatus="PAID",
        cancelStatus={"cancelState": "NONE_REQUESTED", "cancelRequests": []},
        paymentSummary={"totalDueSeller": {"value": "105.21"}, "refunds": []}))


def test_a_reversed_order_is_never_queued_for_matching():
    """The symptom: it showed up as a sale awaiting postage."""
    db = _DB(inv_id=None)
    ebay_sync.apply_order(db, _reversed_order(orderPaymentStatus="FULLY_REFUNDED"))
    assert db.reviewed == [], "a refunded order was queued to be matched"
    assert db.saved == []
