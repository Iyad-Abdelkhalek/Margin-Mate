"""Riding out Cloudflare without mistaking it for an empty account.

_goto polls the page title until Cloudflare's "Just a moment..." clears. If the
redirect fires DURING that poll, Playwright raises "Execution context was
destroyed, most likely because of a navigation" -- and that escaped the whole
sync. Seen for real on 2026-09-10: one navigation, then nothing, and the run
reported zero preorders.

Zero is the one answer this module must never invent. A challenge page has no
orders on it and no sign-in form either, so every parser downstream reads it as
"you have no preorders" -- the exact failure `is_challenge` was added to
prevent. A destroyed context means the redirect happened, which is what the
poll was waiting for, so it is a reason to keep waiting, not to give up.
"""
import pytest

import ebgames_account as eb


class _Page:
    """A page that behaves like Playwright's during a Cloudflare redirect."""

    def __init__(self, titles, html="<html><body>real page</body></html>"):
        self._titles = list(titles)
        self._html = html
        self.content_calls = 0
        self.gotos = []

    def goto(self, url, **kw):
        self.gotos.append(url)

    def title(self):
        t = self._titles.pop(0) if self._titles else "EB Games"
        if isinstance(t, Exception):
            raise t
        return t

    def wait_for_load_state(self, *a, **kw):
        pass

    def content(self):
        self.content_calls += 1
        if isinstance(self._html, list):
            got = self._html.pop(0)
            if isinstance(got, Exception):
                raise got
            return got
        return self._html


BOOM = "Execution context was destroyed, most likely because of a navigation"


def test_a_redirect_during_the_poll_is_waited_out(monkeypatch):
    """The bug: this aborted the sync and reported no preorders."""
    monkeypatch.setattr(eb.time, "sleep", lambda *_: None)
    page = _Page(["Just a moment...", Exception(BOOM), "EB Games | Order History"])
    assert "real page" in eb._goto(page, "https://www.ebgames.com.au/order-history")


def test_a_redirect_between_the_poll_and_the_read_is_retried(monkeypatch):
    """Same hazard one line later, and an empty page here reads as no orders
    just as surely."""
    monkeypatch.setattr(eb.time, "sleep", lambda *_: None)
    page = _Page(["EB Games"], html=[Exception(BOOM), "<html>orders</html>"])
    assert eb._goto(page, "https://www.ebgames.com.au/order-history") == "<html>orders</html>"
    assert page.content_calls == 2


def test_a_page_that_never_settles_still_raises(monkeypatch):
    """Riding out a blip must not become swallowing a real failure -- a page
    still moving after every retry has to be reported, not guessed at."""
    monkeypatch.setattr(eb.time, "sleep", lambda *_: None)
    page = _Page(["EB Games"], html=[Exception(BOOM), Exception(BOOM)])
    with pytest.raises(Exception, match="destroyed"):
        eb._goto(page, "https://www.ebgames.com.au/order-history")


def test_a_challenge_that_never_clears_is_still_an_error(monkeypatch):
    """The original guarantee, unchanged: a challenge page's zero orders are
    never returned as a real answer."""
    monkeypatch.setattr(eb.time, "sleep", lambda *_: None)
    page = _Page(["Just a moment..."] * 25,
                 html="<html><title>Just a moment...</title>"
                      "<body>Checking your browser cf-browser-verification</body></html>")
    with pytest.raises(eb.EbGamesError, match="Cloudflare"):
        eb._goto(page, "https://www.ebgames.com.au/order-history")


def test_a_settled_page_is_not_slept_on(monkeypatch):
    """The common case: the title is already right, so nothing waits."""
    slept = []
    monkeypatch.setattr(eb.time, "sleep", lambda s: slept.append(s))
    page = _Page(["EB Games | Order History"])
    eb._goto(page, "https://www.ebgames.com.au/order-history")
    assert slept == []
