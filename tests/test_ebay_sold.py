"""eBay sold-price scrape: the retry that fixes eBay intermittently returning the
search page with no result cards (a 200 with only 'Shop on eBay' placeholders)."""
import ebay_api


class _Resp:
    def __init__(self, text, status=200):
        self.text = text
        self.status_code = status


class _Session:
    """Returns the queued pages in order (repeating the last one)."""
    def __init__(self, pages):
        self.pages = pages
        self.calls = 0

    def get(self, url, **kw):
        page = self.pages[min(self.calls, len(self.pages) - 1)]
        self.calls += 1
        return _Resp(page)


_PLACEHOLDER = ('<html><body><div class="s-card">'
                '<div class="s-card__title">Shop on eBay</div>'
                '<div class="s-card__price">$20.00</div></div></body></html>')
_REAL = ('<html><body><div class="s-card">'
         '<div class="s-card__title">Pokemon Mega Evolution Booster Bundle</div>'
         '<div class="s-card__price">AU $121.79</div>'
         '<a href="/itm/123">l</a></div></body></html>')


def test_scrape_sold_retries_past_empty_pages(monkeypatch):
    # first two fetches have only the placeholder card, third has a real one
    sess = _Session([_PLACEHOLDER, _PLACEHOLDER, _REAL])
    monkeypatch.setattr(ebay_api, "_ebay_scrape_session", sess)
    items = ebay_api.scrape_sold("pokemon mega evolution", "EBAY_AU", 10)
    assert sess.calls == 3                      # retried past the two empty pages
    assert len(items) == 1
    assert items[0]["price"] == 121.79
    assert items[0]["title"].startswith("Pokemon Mega Evolution")


def test_scrape_sold_skips_placeholder_cards(monkeypatch):
    monkeypatch.setattr(ebay_api, "_ebay_scrape_session", _Session([_REAL]))
    items = ebay_api.scrape_sold("pokemon", "EBAY_AU", 10)
    assert all(not it["title"].lower().startswith("shop on ebay") for it in items)
    assert len(items) == 1
