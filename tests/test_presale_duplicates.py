"""Two retailers wording one product differently.

Kmart sells "30th Celebration Mini Tin - Assorted" and JB sells "30th
Celebration: Mini Tin (Assorted Styles)". They are one thing you can sell
fifteen of, and as two rows they read as two minor lines — and post to a selling
channel as two.

Presale candidates come from ORDERS, which have no inventory row to key on;
that is the whole point of preselling, the stock does not exist yet. So the only
identity available is the wording, and the wording disagrees.

The temptation is to fold by similarity. On this ledger that is not merely
risky, it is backwards:

    Mini Tin (Assorted Styles)  vs  Mini Tin - Assorted          88   same
    Poster Collection           vs  Tech Sticker Collection      93   different

A score high enough to catch the real pair catches the wrong one first, and on a
selling post a wrong merge advertises stock that does not exist. So nothing is
folded until the user has said so, and their answer is kept.
"""
import database
import pytest

from inventory_dedupe import pair_key

MINI_A = "Pokemon TCG - 30th Celebration: Mini Tin (Assorted Styles)"
MINI_B = "Pokemon Trading Card Game: 30th Celebration Mini Tin - Assorted"
POSTER = "Pokemon Trading Card Game: 30th Celebration Poster Collection"
STICKER = "Pokemon Trading Card Game: 30th Celebration Tech Sticker Collection - Assorted"


def _cand(name, merchant, quantity, presold=0, oid=1, arrival="2026-09-16"):
    return {"id": oid, "merchant": merchant, "item_description": name,
            "quantity": quantity, "presold_quantity": presold,
            "available_quantity": max(0, quantity - presold),
            "unit_cost": 20.0, "expected_arrival": arrival,
            "business_days_to_arrival": 8, "overdue": False, "shipped": False}


def _confirm(a, b, same=True):
    database.save_dedupe_verdict(pair_key(a, b), same, 1.0, "user", "test")


# ── Nothing is folded on a guess ─────────────────────────────────────────────

def test_two_wordings_stay_apart_until_someone_says_they_are_one(db):
    groups = database.group_presale_candidates([
        _cand(MINI_A, "JBHiFiNZ", 10, oid=1),
        _cand(MINI_B, "Kmart", 5, oid=2),
    ])
    assert len(groups) == 2, "similarity must not decide this on its own"


def test_similarity_alone_would_have_picked_the_wrong_pair(db):
    """Not a hypothetical: the scores on this ledger rank the different pair
    above the identical one, so any threshold that folds the Mini Tins folds
    Poster into Tech Sticker first."""
    pytest.importorskip("rapidfuzz")
    from rapidfuzz import fuzz
    from product_matcher import normalise
    same_pair = fuzz.token_set_ratio(normalise(MINI_A), normalise(MINI_B))
    diff_pair = fuzz.token_set_ratio(normalise(POSTER), normalise(STICKER))
    assert diff_pair > same_pair, (
        f"the premise no longer holds: same={same_pair} diff={diff_pair}")


# ── Confirmed pairs fold ─────────────────────────────────────────────────────

def test_a_confirmed_pair_becomes_one_sellable_pile(db):
    _confirm(MINI_A, MINI_B)
    groups = database.group_presale_candidates([
        _cand(MINI_A, "JBHiFiNZ", 10, oid=1),
        _cand(MINI_B, "Kmart", 5, oid=2),
    ])
    assert len(groups) == 1
    g = groups[0]
    assert g["available"] == 15
    assert g["quantity"] == 15
    assert sorted(g["merchants"]) == ["JBHiFiNZ", "Kmart"]
    assert len(g["orders"]) == 2, "both orders have to survive the fold"


def test_the_wording_with_the_most_units_is_the_one_shown(db):
    _confirm(MINI_A, MINI_B)
    groups = database.group_presale_candidates([
        _cand(MINI_B, "Kmart", 5, oid=2),
        _cand(MINI_A, "JBHiFiNZ", 10, oid=1),
    ])
    assert groups[0]["product_name"] == MINI_A


def test_the_soonest_arrival_survives_the_fold(db):
    """Folded rows keep the earliest date, since that is when you can start
    shipping any of them."""
    _confirm(MINI_A, MINI_B)
    groups = database.group_presale_candidates([
        _cand(MINI_A, "JBHiFiNZ", 10, oid=1, arrival="2026-10-02"),
        _cand(MINI_B, "Kmart", 5, oid=2, arrival="2026-09-16"),
    ])
    assert groups[0]["earliest_arrival"] == "2026-09-16"


def test_saying_they_are_different_keeps_them_apart(db):
    _confirm(MINI_A, MINI_B, same=False)
    groups = database.group_presale_candidates([
        _cand(MINI_A, "JBHiFiNZ", 10, oid=1),
        _cand(MINI_B, "Kmart", 5, oid=2),
    ])
    assert len(groups) == 2


def test_three_wordings_of_one_product_all_collapse(db):
    """A=B and B=C has to put all three together, not leave C stranded."""
    third = "30th Celebration Mini Tin"
    _confirm(MINI_A, MINI_B)
    _confirm(MINI_B, third)
    groups = database.group_presale_candidates([
        _cand(MINI_A, "JBHiFiNZ", 10, oid=1),
        _cand(MINI_B, "Kmart", 5, oid=2),
        _cand(third, "Toymate", 2, oid=3),
    ])
    assert len(groups) == 1
    assert groups[0]["available"] == 17


# ── What gets offered ────────────────────────────────────────────────────────

def test_likely_pairs_are_offered_for_a_decision(db):
    pytest.importorskip("rapidfuzz")
    groups = database.group_presale_candidates([
        _cand(MINI_A, "JBHiFiNZ", 10, oid=1),
        _cand(MINI_B, "Kmart", 5, oid=2),
    ])
    pairs = database.presale_duplicate_suggestions(groups)
    assert any({p["a"], p["b"]} == {MINI_A, MINI_B} for p in pairs)


def test_a_pair_already_decided_is_never_asked_about_again(db):
    """Either answer. Re-asking a "different" pair every sync is how a prompt
    becomes something you click past without reading."""
    pytest.importorskip("rapidfuzz")
    for verdict in (True, False):
        database.save_dedupe_verdict(pair_key(MINI_A, MINI_B), verdict, 1.0, "user", "t")
        groups = database.group_presale_candidates([
            _cand(MINI_A, "JBHiFiNZ", 10, oid=1),
            _cand(MINI_B, "Kmart", 5, oid=2),
        ])
        pairs = database.presale_duplicate_suggestions(groups)
        assert not any({p["a"], p["b"]} == {MINI_A, MINI_B} for p in pairs), verdict


def test_only_a_few_are_asked_at_once(db):
    """Ten products make forty-five pairs. Asking them all buries the page."""
    pytest.importorskip("rapidfuzz")
    cands = [_cand(f"Pokemon TCG 30th Celebration Thing {i} Collection", "Kmart", 2, oid=i)
             for i in range(10)]
    groups = database.group_presale_candidates(cands)
    assert len(database.presale_duplicate_suggestions(groups)) <= 3


# ── Through the route ────────────────────────────────────────────────────────

def test_the_route_records_the_decision(db):
    import app as mm
    c = mm.app.test_client()
    assert c.post("/api/presales/same-product",
                  json={"a": MINI_A, "b": MINI_B, "same": True}).status_code == 200
    assert database.get_dedupe_verdicts()[pair_key(MINI_A, MINI_B)]["same"] is True


def test_the_route_needs_both_names(db):
    import app as mm
    c = mm.app.test_client()
    assert c.post("/api/presales/same-product", json={"a": MINI_A}).status_code == 400


def test_a_decision_made_here_is_shared_with_the_inventory_deduplicator(db):
    """One store, one meaning. Settling a pair on the presales screen must stop
    the same pair being offered again over on Inventory."""
    import app as mm
    mm.app.test_client().post("/api/presales/same-product",
                              json={"a": MINI_A, "b": MINI_B, "same": False})
    assert pair_key(MINI_A, MINI_B) in database.get_dedupe_verdicts()
