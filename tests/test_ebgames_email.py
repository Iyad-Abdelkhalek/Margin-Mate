import email
import os

import retailer_parsers as rp

FIXTURES = os.path.join(os.path.dirname(__file__), "fixtures", "ebgames")


def _msg(name):
    with open(os.path.join(FIXTURES, name), encoding="utf-8") as f:
        return email.message_from_string(f.read())


def test_parser_matches_ebgames_sender():
    msg = _msg("preorder_email.txt")
    parser = rp.find_parser(msg)
    assert parser is not None
    assert parser.merchant == "EB Games"


def test_parses_preorder_email():
    rec = rp.parse_order_email(_msg("preorder_email.txt"))
    assert rec.merchant == "EB Games"
    assert rec.order_number == "EB123456789"
    assert rec.order_date == "2026-07-12"
    assert rec.estimated_delivery == "2026-09-15"
    assert rec.total == 119.90
    assert len(rec.items) == 1
    assert rec.items[0].name == "Pokemon TCG Prismatic Evolutions Elite Trainer Box"
    assert rec.items[0].quantity == 2
    assert rec.items[0].unit_price == 59.95
    assert rec.needs_review is False
