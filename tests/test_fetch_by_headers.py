"""Which messages the fetcher decides to look at.

It used to ask the server: `SEARCH FROM "bigw.com.au"`. That cannot work for a
mailbox fed by iCloud Hide My Email. The order arrives from

    noreply_bigw_at_bigw_com_au_aaaaaaaaaaaaaa_00000000@icloud.com

and Gmail — which tokenises rather than substring-matching — matches neither
"bigw.com.au" nor "bigw_com_au" against that. Measured against the real
mailbox, the sender search returned 226 messages, all of them newsletters sent
direct from the retailer, and none of the 11 actual orders sitting in the same
inbox. Exactly backwards, and silent about it.

So the window is chosen by date server-side, and the sender is judged here, by
the same parsers that will read the message, against the same two headers they
match on. The body is only downloaded once something has been recognised —
which also stopped the fetcher pulling 226 full messages to discard them.
"""
import email

import pytest

import email_parser as ep

ORDER_FROM = "BIG W <noreply_bigw_at_bigw_com_au_aaaaaaaaaaaaaa_00000000@icloud.com>"
NEWSLETTER_FROM = "BIG W <noreply_bigw@bigw.com.au>"


def _headers(from_addr, subject):
    return email.message_from_string(f"From: {from_addr}\nSubject: {subject}\n\n")


class FakeIMAP:
    """Just enough IMAP to drive _headers_in_window."""

    def __init__(self, messages):
        self.messages = messages           # seq -> (from, subject)
        self.searched = None
        self.header_fetches = []
        self.body_fetches = []

    def search(self, charset, criteria):
        self.searched = criteria
        return "OK", [b" ".join(str(s).encode() for s in self.messages)]

    def fetch(self, seqs, spec):
        if "HEADER.FIELDS" in spec:
            self.header_fetches.append(seqs)
            out = []
            for s in seqs.decode().split(","):
                frm, subj = self.messages[s]
                out.append((f"{s} (BODY[HEADER.FIELDS (FROM SUBJECT DATE)] {{1}}".encode(),
                            f"From: {frm}\nSubject: {subj}\n\n".encode()))
            return "OK", out
        self.body_fetches.append(seqs)
        return "OK", [(b"1 (RFC822 {1}", b"From: x\n\n")]


def _checker():
    return ep.EmailChecker({"imap": {}, "merchants": {"BigW": {"enabled": True}}})


def test_the_window_is_chosen_by_date_not_by_sender():
    """The sender clause is what made the orders invisible."""
    mail = FakeIMAP({"1": (ORDER_FROM, "BIG W: order received AUBW1")})
    _checker()._headers_in_window(mail, "SINCE 31-Aug-2026 BEFORE 03-Sep-2026")
    assert "SINCE" in mail.searched
    assert "FROM" not in mail.searched, "asking the server about the sender is the bug"


def test_a_relayed_order_is_recognised_from_its_headers():
    import retailer_parsers as rp
    parser = rp.find_parser(_headers(ORDER_FROM, "BIG W: Your order has been received AUBW1"))
    assert parser is not None
    assert parser.merchant == "BigW"


def test_headers_come_back_paired_with_their_sequence_numbers():
    """A batched FETCH answers with the number at the front of each line, and
    that number is the only thing tying a header block to its message."""
    mail = FakeIMAP({"7": (ORDER_FROM, "one"), "9": (NEWSLETTER_FROM, "two")})
    got = _checker()._headers_in_window(mail, "SINCE 31-Aug-2026")
    assert [seq for seq, _ in got] == ["7", "9"]
    assert got[0][1].get("Subject") == "one"


def test_headers_are_fetched_in_batches_not_one_at_a_time():
    """639 messages in a three-day window is normal for this mailbox; a round
    trip each would be unusable."""
    mail = FakeIMAP({str(i): (NEWSLETTER_FROM, "hi") for i in range(1, 451)})
    _checker()._headers_in_window(mail, "SINCE 31-Aug-2026", batch=200)
    assert len(mail.header_fetches) == 3
    assert mail.body_fetches == [], "headers only — bodies come later, if at all"


def test_a_search_failure_yields_nothing_rather_than_raising():
    class Broken(FakeIMAP):
        def search(self, charset, criteria):
            raise RuntimeError("NO [SERVERBUG]")

    assert _checker()._headers_in_window(Broken({}), "SINCE 31-Aug-2026") == []


def test_the_merchant_key_keeps_the_configs_spelling():
    """email_uid is built from it, so a changed spelling would make every
    already-imported order look new again."""
    import retailer_parsers as rp
    checker = ep.EmailChecker({"imap": {}, "merchants": {"BigW": {}, "JBHiFi": {}}})
    assert checker._merchant_key(rp.BigWParser()) == "BigW"


def test_an_unknown_merchant_still_gets_a_key():
    class Odd:
        merchant = "Somewhere Else"

    assert _checker()._merchant_key(Odd()) == "Somewhere Else"


@pytest.mark.parametrize("part,expected", [
    (b"123 (BODY[HEADER.FIELDS (FROM SUBJECT DATE)] {456}", "123"),
    (b"7 (BODY[HEADER.FIELDS (FROM)] {12}", "7"),
])
def test_the_sequence_number_is_read_off_the_response(part, expected):
    assert ep.EmailChecker._seq_of(part) == expected


# ── Letting Gmail rule out the marketing ─────────────────────────────────────
# Roughly half of everything in a window is the retailers' own marketing, and
# their parsers claim it, so the body has to be read before it can be ruled out.
# Gmail has already sorted it into Promotions. Asking it to leave that out took
# a real three-day fetch from 31.5s to 13.4s, with all 11 orders still found.
#
# It is Gmail's judgement rather than ours, so every way it can go wrong falls
# back to the plain date search instead of quietly returning nothing.

class GmailIMAP(FakeIMAP):
    capabilities = ("IMAP4REV1", "X-GM-EXT-1")

    def __init__(self, messages, raw_result=None, raw_raises=False):
        super().__init__(messages)
        self.raw_result = raw_result
        self.raw_raises = raw_raises
        self.raw_query = None

    def search(self, charset, *args):
        if args and args[0] == "X-GM-RAW":
            self.raw_query = args[1]
            if self.raw_raises:
                raise imaplib_error("BAD [CLIENTBUG] could not parse")
            return "OK", [self.raw_result if self.raw_result is not None else b""]
        return super().search(charset, args[0])


def imaplib_error(msg):
    import imaplib
    return imaplib.IMAP4.error(msg)


def _plain():
    m = FakeIMAP({"1": (ORDER_FROM, "one")})
    m.capabilities = ("IMAP4REV1",)
    return m


def test_the_window_maps_onto_gmails_own_syntax():
    """after:/before: line up exactly with IMAP SINCE/BEFORE — checked against
    the real mailbox, both return the same 639 messages."""
    assert ep._gmail_window(since="2026-08-31", before_exclusive="2026-09-03") == \
        "after:2026/08/31 before:2026/09/03"
    assert ep._gmail_window(since="2026-08-31") == "after:2026/08/31"
    assert ep._gmail_window() == ""


def test_gmail_is_detected_from_its_capability_not_the_hostname():
    assert ep._is_gmail(GmailIMAP({})) is True
    assert ep._is_gmail(_plain()) is False


def test_marketing_is_excluded_when_gmail_can_do_it():
    mail = GmailIMAP({"1": (ORDER_FROM, "one")}, raw_result=b"1")
    got = _checker()._window_seqs(mail, "SINCE 31-Aug-2026", "after:2026/08/31")
    assert got == [b"1"]
    assert "-category:promotions" in mail.raw_query
    assert "after:2026/08/31" in mail.raw_query


def test_a_server_without_gmail_search_uses_the_plain_window():
    mail = _plain()
    _checker()._window_seqs(mail, "SINCE 31-Aug-2026", "after:2026/08/31")
    assert "SINCE" in mail.searched


def test_a_rejected_gmail_query_falls_back_rather_than_finding_nothing():
    """The failure that would look exactly like an empty mailbox."""
    mail = GmailIMAP({"1": (ORDER_FROM, "one")}, raw_raises=True)
    got = _checker()._window_seqs(mail, "SINCE 31-Aug-2026", "after:2026/08/31")
    assert got == [b"1"], "a broken query must not read as no orders"


def test_an_empty_gmail_answer_is_confirmed_against_the_plain_search():
    mail = GmailIMAP({"1": (ORDER_FROM, "one")}, raw_result=b"")
    got = _checker()._window_seqs(mail, "SINCE 31-Aug-2026", "after:2026/08/31")
    assert got == [b"1"]


def test_the_filter_can_be_switched_off():
    """It is Gmail deciding what is marketing, not us, so it has an off switch."""
    checker = ep.EmailChecker({"imap": {"skip_promotions": False},
                               "merchants": {"BigW": {"enabled": True}}})
    mail = GmailIMAP({"1": (ORDER_FROM, "one")}, raw_result=b"1")
    checker._window_seqs(mail, "SINCE 31-Aug-2026", "after:2026/08/31")
    assert mail.raw_query is None
    assert "SINCE" in mail.searched


def test_it_is_on_unless_asked_otherwise():
    assert _checker().skip_promotions is True
