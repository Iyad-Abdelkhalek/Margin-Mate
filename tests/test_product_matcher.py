"""Product-name matching: fuzzy shortlist -> Claude adjudication -> cache.

The Claude call is mocked throughout — the suite must be offline, deterministic
and free. What's tested is the surrounding logic: normalisation, shortlisting,
the auto-link threshold, caching, and that ingestion merges rather than
duplicating.
"""
import product_matcher as pm


INVENTORY = [
    {"id": 1, "product_name": "Pokémon 151 Booster Box (36pk)"},
    {"id": 2, "product_name": "Pokemon Prismatic Evolutions ETB"},
    {"id": 3, "product_name": "Pokemon TCG Scarlet & Violet 151 Booster Bundle"},
    {"id": 4, "product_name": "LEGO Star Wars Millennium Falcon"},
]


def test_normalise_ignores_case_accents_and_punctuation():
    assert pm.normalise("Pokémon 151 Booster Box (36pk)") == "pokemon 151 booster box 36pk"
    assert pm.normalise("POKEMON,  151!") == "pokemon 151"


def test_shortlist_drops_unrelated_products():
    got = pm.shortlist("Pokemon TCG Scarlet & Violet 151 Booster Box", INVENTORY)
    assert "LEGO Star Wars Millennium Falcon" not in [c["product_name"] for c in got]


def test_fuzzy_alone_would_pick_the_wrong_product():
    """The whole reason Claude adjudicates: the BUNDLE outscores the BOX, so a
    fuzzy-only matcher would merge two different products' stock."""
    got = pm.shortlist("Pokemon TCG Scarlet & Violet 151 Booster Box", INVENTORY)
    assert got[0]["product_name"].endswith("Booster Bundle")     # highest fuzzy
    assert got[0]["fuzzy"] > next(c["fuzzy"] for c in got if c["id"] == 1)


def test_exact_normalised_name_skips_the_api(db, monkeypatch):
    monkeypatch.setattr(pm, "_ask_claude", lambda *a: (_ for _ in ()).throw(
        AssertionError("must not call the API for an exact name match")))
    inv_id = db.add_inventory_item({"product_name": "Pokemon 151 Booster Box",
                                    "quantity": 1, "cost_price": 10, "sale_price": 0})
    out = pm.match_product(db, "POKEMON  151  BOOSTER  BOX!", retailer="Target")
    assert out["inventory_id"] == inv_id
    assert out["source"] == "exact" and out["auto"] is True


def test_confident_match_is_auto_linked_and_cached(db, monkeypatch):
    calls = []

    def fake(name, candidates, cfg):
        calls.append(name)
        return {"item_id": 1, "confidence": 0.92}

    monkeypatch.setattr(pm, "_ask_claude", fake)
    for _ in range(3):
        out = pm.match_product(db, "Pokemon TCG Scarlet & Violet 151 Booster Box",
                               retailer="Target", inventory=INVENTORY)
    assert out["inventory_id"] == 1 and out["auto"] is True
    assert len(calls) == 1                     # cached after the first decision


def test_low_confidence_is_not_linked_or_cached(db, monkeypatch):
    """An uncertain guess must not harden into a permanent wrong answer."""
    monkeypatch.setattr(pm, "_ask_claude", lambda *a: {"item_id": 3, "confidence": 0.4})
    name = "Pokemon 151 Booster Something"        # close enough to shortlist
    out = pm.match_product(db, name, retailer="Target", inventory=INVENTORY)
    assert out["auto"] is False
    assert db.get_product_match(pm.normalise(name), "Target") is None


def test_a_name_with_no_close_candidates_is_a_new_product(db, monkeypatch):
    """Nothing similar in stock isn't a matching failure — it's a new product,
    and asking the model (or the user) about it would be pointless."""
    monkeypatch.setattr(pm, "_ask_claude", lambda *a: (_ for _ in ()).throw(
        AssertionError("no candidates should mean no API call")))
    out = pm.match_product(db, "Dyson V15 Vacuum Cleaner", retailer="X", inventory=INVENTORY)
    assert out["inventory_id"] is None and out["auto"] is True


def test_confident_no_match_is_actionable_not_queued(db, monkeypatch):
    """A confident null means 'genuinely a new product' — asking would be noise."""
    monkeypatch.setattr(pm, "_ask_claude", lambda *a: {"item_id": None, "confidence": 0.99})
    # No product type in the name, so no candidate is held back as a type conflict.
    out = pm.match_product(db, "Pokemon Surging Sparks Collection", retailer="JBHiFi", inventory=INVENTORY)
    assert out["inventory_id"] is None and out["auto"] is True


def test_only_different_product_types_close_by_goes_to_review(db, monkeypatch):
    """A mini tin whose nearest stock is a booster box, an ETB and a bundle is
    never linked or created on a guess: a clear type conflict is the user's call."""
    monkeypatch.setattr(pm, "_ask_claude", lambda *a: (_ for _ in ()).throw(
        AssertionError("type conflicts are not put to the model")))
    out = pm.match_product(db, "Pokemon Mini Tin", retailer="JBHiFi", inventory=INVENTORY)
    assert out["source"] == "type-conflict" and out["auto"] is False and out["candidates"]


def test_hallucinated_id_is_rejected(db, monkeypatch):
    """An id outside the shortlist must never become an inventory link — the
    guard has to hold at the linking boundary, not just inside the API wrapper."""
    monkeypatch.setattr(pm, "_ask_claude", lambda *a: {"item_id": 9999, "confidence": 0.99})
    out = pm.match_product(db, "Pokemon 151 Booster Bxx", retailer="X", inventory=INVENTORY)
    assert out["inventory_id"] is None
    assert out["auto"] is False


def test_api_failure_queues_rather_than_guessing(db, monkeypatch):
    monkeypatch.setattr(pm, "_ask_claude", lambda *a: (_ for _ in ()).throw(
        pm.MatcherUnavailable("no key")))
    out = pm.match_product(db, "Pokemon 151 Booster Box", retailer="X", inventory=INVENTORY)
    assert out["auto"] is False and out["inventory_id"] is None
    assert out["candidates"]                   # the user still gets the shortlist


# ── ingestion: merge instead of duplicating ─────────────────────────────────

def test_delivered_order_merges_into_the_matched_item(db, monkeypatch):
    import product_matcher
    monkeypatch.setattr(product_matcher, "_ask_claude",
                        lambda *a: {"item_id": 1, "confidence": 0.95})
    inv_id = db.add_inventory_item({"product_name": "Pokémon 151 Booster Box (36pk)",
                                    "quantity": 2, "cost_price": 300, "sale_price": 0})
    monkeypatch.setattr(product_matcher, "_ask_claude",
                        lambda *a: {"item_id": inv_id, "confidence": 0.95})

    db.upsert_order_by_uid({"merchant": "Target", "order_number": "T1", "status": "delivered",
                            "item_description": "Pokemon TCG Scarlet & Violet 151 Booster Box",
                            "amount": 320.0, "quantity": 1, "email_uid": "t1"})

    inventory = db.get_inventory()
    assert len(inventory) == 1                 # merged, not duplicated
    assert inventory[0]["quantity"] == 3


def test_uncertain_match_leaves_a_review_queue_entry(db, monkeypatch):
    import product_matcher
    db.add_inventory_item({"product_name": "Pokémon 151 Booster Box (36pk)",
                           "quantity": 2, "cost_price": 300, "sale_price": 0})
    monkeypatch.setattr(product_matcher, "_ask_claude",
                        lambda *a: {"item_id": 1, "confidence": 0.3})

    db.upsert_order_by_uid({"merchant": "Target", "order_number": "T2", "status": "delivered",
                            "item_description": "Pokemon 151 Booster Bundle Maybe",
                            "amount": 100.0, "quantity": 1, "email_uid": "t2"})

    queue = db.get_match_queue()
    assert len(queue) == 1
    assert queue[0]["candidates"]              # shortlist preserved for the user


def test_resolving_a_queue_item_remembers_the_decision(db):
    qid = db.queue_match_review("some name", "Target", None, [{"id": 1}], 1, 0.4)
    assert db.resolve_match(qid, 1) is True
    assert db.get_match_queue() == []          # no longer pending
    cached = db.get_product_match("some name", "Target")
    assert cached["inventory_id"] == 1 and cached["decided_by"] == "user"
