"""The inbox scan does not download an email it has already applied.

Every scan used to pull the full body of every order email in its window -- a
month of them, every five minutes -- only for the ledger to recognise each one
and do nothing, until Gmail began dropping the connection mid-download. An
email's permanent name is in its headers, so an applied one is now passed over
before its body is fetched.
"""
import pathlib

import email_parser as ep

FIXTURES = pathlib.Path(__file__).resolve().parent / "fixtures" / "emails"


class FakeIMAP:
    """Just enough of imaplib.IMAP4_SSL for EmailChecker._check_account."""
    bodies_fetched = []

    def __init__(self, *a, **k):
        self.raw = {b"1": (FIXTURES / "target/confirmed.eml").read_bytes()}
        self.capabilities = ()

    def login(self, *a):
        return "OK", []

    def select(self, *a, **k):
        return "OK", [b"1"]

    def search(self, *a):
        return "OK", [b"1"]

    def fetch(self, seqs, what):
        seqs = seqs if isinstance(seqs, bytes) else str(seqs).encode()
        out = []
        for seq in seqs.split(b","):
            raw = self.raw[seq]
            if "HEADER.FIELDS" in what:
                head = raw.split(b"\r\n\r\n", 1)[0] if b"\r\n\r\n" in raw else raw.split(b"\n\n", 1)[0]
                out += [(seq + b" (BODY[HEADER.FIELDS (FROM SUBJECT DATE MESSAGE-ID)] {1}", head + b"\r\n\r\n"), b")"]
            else:
                FakeIMAP.bodies_fetched.append(seq)
                out += [(seq + b" (RFC822 {1}", raw), b")"]
        return "OK", out

    def close(self):
        pass

    def logout(self):
        pass


def test_an_applied_email_is_not_downloaded_again(db, monkeypatch):
    monkeypatch.setattr(ep.imaplib, "IMAP4_SSL", FakeIMAP)
    FakeIMAP.bodies_fetched = []
    checker = ep.EmailChecker({"merchants": {}, "imap": {}})
    account = {"username": "a@example.com", "password": "x"}

    assert checker._check_account(account, 30) == 1          # read and applied
    assert FakeIMAP.bodies_fetched == [b"1"]
    assert len(db.get_orders()) == 1

    assert checker._check_account(account, 30) == 0          # passed over by its headers
    assert FakeIMAP.bodies_fetched == [b"1"]                 # no second download
