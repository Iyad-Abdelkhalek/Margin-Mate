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
