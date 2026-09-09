"""The second pass that fills in what the listing does not carry.

The Open Preorders view has the release date, the RRP and the deposit, but no
quantity and no invoice link. So the sync reads the default listing to map
product -> invoice and then opens each invoice for the real quantity. Without
that pass a 12-unit order records as one unit at twelve times the true cost.

Each page load through Cloudflare costs about a second and a half, and an
invoice can hold several products: this account has both [OP-19] lines on
transaction 10230F6B4D4003B1, and the pass was opening it twice to read the two
rows off the same table. Fetch once, read every product off the one copy.
"""
import ebgames_account as eb

INVOICE = """
<table>
  <tr><th></th><th>SKU</th><th>Qty</th><th>Deposit</th></tr>
  <tr><td>One Piece - TCG - [OP-19] Booster Sku: 381002</td>
      <td>381002</td><td>24</td><td>$3.00 ea</td></tr>
  <tr><td>One Piece - TCG - [OP-19] Hangsell Booster Sku: 381003</td>
      <td>381003</td><td>12</td><td>$3.00 ea</td></tr>
</table>
"""

HREF = "/ebworld/invoice/10230F6B4D4003B1-A"


def _rows(*names):
    return [{"product_name": n, "quantity": None, "supplier": "EB Games"} for n in names]


def _invoices(*names):
    return {eb._norm_name(n): HREF for n in names}


class _Fetcher:
    def __init__(self, html=INVOICE):
        self.calls = []
        self._html = html

    def __call__(self, href):
        self.calls.append(href)
        return self._html


def test_two_products_on_one_order_open_the_invoice_once():
    """The whole point: one page load, not one per product."""
    names = ["One Piece - TCG - [OP-19] Booster",
             "One Piece - TCG - [OP-19] Hangsell Booster"]
    fetch = _Fetcher()
    eb._fill_from_invoices(_rows(*names), _invoices(*names), fetch)
    assert fetch.calls == [HREF], "the same invoice was fetched twice"


def test_each_product_still_gets_its_own_line():
    """Sharing the fetch must not share the numbers -- these two lines have
    different quantities on the same invoice."""
    names = ["One Piece - TCG - [OP-19] Booster",
             "One Piece - TCG - [OP-19] Hangsell Booster"]
    rows = _rows(*names)
    eb._fill_from_invoices(rows, _invoices(*names), _Fetcher())
    assert [r["quantity"] for r in rows] == [24, 12]


def test_the_order_number_comes_off_the_invoice_link():
    names = ["One Piece - TCG - [OP-19] Booster"]
    rows = _rows(*names)
    eb._fill_from_invoices(rows, _invoices(*names), _Fetcher())
    assert rows[0]["order_number"] == "10230F6B4D4003B1-A"


def test_a_product_with_no_invoice_is_left_alone():
    """Most open preorders have no link in the default listing at all."""
    rows = _rows("Something Not Listed")
    fetch = _Fetcher()
    eb._fill_from_invoices(rows, {}, fetch)
    assert fetch.calls == []
    assert rows[0]["quantity"] is None


def test_a_broken_invoice_does_not_take_the_sync_down():
    """One bad page is not a failed sync -- the other rows still have to land."""
    names = ["One Piece - TCG - [OP-19] Booster"]

    def boom(_href):
        raise RuntimeError("Cloudflare blocked the request")

    rows = _rows(*names)
    eb._fill_from_invoices(rows, _invoices(*names), boom)
    assert rows[0]["quantity"] is None


def test_a_failed_fetch_is_not_cached_as_a_success():
    """A raised fetch must not leave an empty entry that later rows read as a
    valid, product-less invoice."""
    names = ["One Piece - TCG - [OP-19] Booster",
             "One Piece - TCG - [OP-19] Hangsell Booster"]
    calls = []

    def flaky(href):
        calls.append(href)
        if len(calls) == 1:
            raise RuntimeError("first one blocked")
        return INVOICE

    rows = _rows(*names)
    eb._fill_from_invoices(rows, _invoices(*names), flaky)
    assert len(calls) == 2, "the failure was cached and the retry never happened"
    assert rows[1]["quantity"] == 12
