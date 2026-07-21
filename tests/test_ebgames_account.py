import os

import pytest

import ebgames_account as eb

FIXTURES = os.path.join(os.path.dirname(__file__), "fixtures", "ebgames")


def _fixture(name):
    with open(os.path.join(FIXTURES, name), encoding="utf-8") as f:
        return f.read()


def test_parse_preorders_extracts_only_preorders():
    rows = eb.parse_preorders(_fixture("order_history_sample.html"))
    assert len(rows) == 2
    numbers = {r["order_number"] for r in rows}
    assert numbers == {"EB123456789", "EB987654321"}
    # the Shipped order must not be treated as a preorder
    assert "EB555000111" not in numbers


def test_parse_preorders_fields():
    rows = eb.parse_preorders(_fixture("order_history_sample.html"))
    row = next(r for r in rows if r["order_number"] == "EB123456789")
    assert row["product_name"] == "Pokemon TCG Prismatic Evolutions Elite Trainer Box"
    assert row["quantity"] == 2
    assert row["unit_cost"] == 59.95
    assert row["amount_paid"] == 20.00
    assert row["expected_date"] == "2026-09-15"
    assert row["supplier"] == "EB Games"


def test_signed_out_page_raises_not_empty_list():
    html = _fixture("signed_out.html")
    assert eb.is_signed_out(html) is True
    with pytest.raises(eb.EbGamesAuthError):
        eb.parse_preorders(html)


def test_authenticated_page_is_not_flagged_signed_out():
    assert eb.is_signed_out(_fixture("order_history_sample.html")) is False


class _FakeResp:
    def __init__(self, text="", status_code=200, url=eb.ORDER_HISTORY_URL):
        self.text = text
        self.status_code = status_code
        self.url = url


class _FakeSession:
    """Records requests so we can assert the login POST shape."""

    def __init__(self, get_pages, post_result):
        self._get_pages = list(get_pages)
        self._post_result = post_result
        self.posts = []
        self.gets = []

    def get(self, url, **kw):
        self.gets.append(url)
        return self._get_pages.pop(0)

    def post(self, url, data=None, **kw):
        self.posts.append((url, data))
        return self._post_result


def test_login_posts_token_and_credentials(monkeypatch):
    signin_page = _fixture("signed_out.html")
    fake = _FakeSession(
        get_pages=[_FakeResp(signin_page)],
        post_result=_FakeResp(_fixture("order_history_sample.html")),
    )
    monkeypatch.setattr(eb, "_new_session", lambda: fake)

    session = eb.login("me@example.com", "hunter2")

    assert session is fake
    url, data = fake.posts[0]
    assert url == eb.SIGN_IN_URL
    assert data["Username"] == "me@example.com"
    assert data["Password"] == "hunter2"
    assert data["__RequestVerificationToken"] == "TOKEN123"
    assert data["PersistentLogin"] == "true"


def test_login_rejects_bad_credentials(monkeypatch):
    signin_page = _fixture("signed_out.html")
    fake = _FakeSession(
        get_pages=[_FakeResp(signin_page)],
        post_result=_FakeResp(signin_page),   # still the sign-in form => rejected
    )
    monkeypatch.setattr(eb, "_new_session", lambda: fake)

    with pytest.raises(eb.EbGamesAuthError):
        eb.login("me@example.com", "wrong")


def test_get_open_preorders_end_to_end(monkeypatch):
    fake = _FakeSession(
        get_pages=[_FakeResp(_fixture("signed_out.html")),
                   _FakeResp(_fixture("order_history_sample.html"))],
        post_result=_FakeResp(_fixture("order_history_sample.html")),
    )
    monkeypatch.setattr(eb, "_new_session", lambda: fake)
    eb.clear_cached_session()

    rows = eb.get_open_preorders({"ebgames": {"email": "me@example.com", "password": "pw"}})
    assert len(rows) == 2


def test_get_open_preorders_requires_credentials():
    eb.clear_cached_session()
    with pytest.raises(eb.EbGamesError):
        eb.get_open_preorders({"ebgames": {"email": "", "password": ""}})
