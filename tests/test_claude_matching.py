"""Claude settles "same product?" questions so the user doesn't have to.

The cheapest current model (Claude Haiku 5.5) at low effort, with the answer
forced into a JSON schema; every verdict stored, so no pair is asked twice; a
confident answer acts on its own, an unsure one still goes to the user, and the
user's own answer always wins.
"""
import json
import types

import pytest

import database
import inventory_dedupe
import product_matcher


# ── the call itself ──────────────────────────────────────────────────────────

class _FakeClient:
    def __init__(self, reply, stop="end_turn"):
        self.sent, self.reply, self.stop = {}, reply, stop
        self.messages = types.SimpleNamespace(create=self._create)

    def _create(self, **kw):
        self.sent.update(kw)
        return types.SimpleNamespace(stop_reason=self.stop, content=[
            types.SimpleNamespace(type="thinking", thinking=""),
            types.SimpleNamespace(type="text", text=json.dumps(self.reply))])


def _with_fake(monkeypatch, reply, stop="end_turn"):
    import anthropic
    fake = _FakeClient(reply, stop)
    monkeypatch.setattr(anthropic, "Anthropic", lambda api_key=None: fake)
    return fake


CFG = {"anthropic": {"api_key": "test-key"}}
SCHEMA = {"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"],
          "additionalProperties": False}


def test_the_cheapest_model_at_low_effort_with_a_schema(monkeypatch, real_claude_json):
    fake = _with_fake(monkeypatch, {"ok": True})
    assert real_claude_json(CFG, "sys", "prompt", SCHEMA) == {"ok": True}
    assert fake.sent["model"] == "claude-haiku-5-5"
    assert fake.sent["output_config"] == {"effort": "low", "format": {"type": "json_schema", "schema": SCHEMA}}


def test_a_chosen_model_overrides_the_default(monkeypatch, real_claude_json):
    fake = _with_fake(monkeypatch, {"ok": True})
    real_claude_json({"anthropic": {"api_key": "k", "match_model": "claude-sonnet-5-5"}}, "s", "p", SCHEMA)
    assert fake.sent["model"] == "claude-sonnet-5-5"


@pytest.mark.parametrize("stop", ["refusal", "max_tokens"])
def test_no_usable_answer_is_reported_not_guessed(monkeypatch, real_claude_json, stop):
    _with_fake(monkeypatch, {"ok": True}, stop=stop)
    with pytest.raises(product_matcher.MatcherUnavailable):
        real_claude_json(CFG, "s", "p", SCHEMA)


def test_no_key_means_no_call(monkeypatch, real_claude_json):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("MM_ANTHROPIC_KEY", raising=False)
    with pytest.raises(product_matcher.MatcherUnavailable, match="API key"):
        real_claude_json({}, "s", "p", SCHEMA)


def test_the_dedupe_judge_reads_the_structured_verdicts(monkeypatch):
    monkeypatch.setattr(inventory_dedupe, "claude_json", lambda *a, **k: {"verdicts": [
        {"index": 0, "same": True, "confidence": 0.97, "reason": "same tin"},
        {"index": 7, "same": True, "confidence": 0.99, "reason": "out of range"}]})
    out = inventory_dedupe._ask_claude([{"a": {"product_name": "A"}, "b": {"product_name": "B"}}], CFG)
    assert out == {0: {"same": True, "confidence": 0.97, "reason": "same tin"}}


def test_the_matcher_still_rejects_an_id_it_was_not_offered(monkeypatch):
    monkeypatch.setattr(product_matcher, "claude_json", lambda *a, **k: {"item_id": 99, "confidence": 0.99})
    out = product_matcher._ask_claude("X", [{"id": 1, "product_name": "Y"}], CFG)
    assert out == {"item_id": None, "confidence": 0.99}


# ── presales: Claude answers the "same product?" questions ───────────────────

def _group(name, available=2):
    return {"product_name": name, "available": available}


TIN_A = "Pokemon TCG: 30th Celebration Mini Tin - Assorted"
TIN_B = "Pokemon TCG - 30th Celebration: Mini Tin (Assorted Styles)"


def test_new_pairs_are_judged_once_and_remembered(db):
    asked = []

    def judge(pairs, cfg):
        asked.append(len(pairs))
        return {0: {"same": True, "confidence": 0.95, "reason": "same tin"}}

    groups = [_group(TIN_A), _group(TIN_B)]
    assert db.auto_judge_presale_pairs(groups, CFG, judge=judge) == 1
    assert db.auto_judge_presale_pairs(groups, CFG, judge=judge) == 0      # nothing new
    assert asked == [1]
    v = next(iter(db.get_dedupe_verdicts().values()))
    assert v["same"] and v["decided_by"] == "claude"


def test_a_confident_same_combines_without_asking(db):
    from inventory_dedupe import pair_key
    db.save_dedupe_verdict(pair_key(TIN_A, TIN_B), True, 0.95, "claude", "same tin")
    groups = [_group(TIN_A), _group(TIN_B)]
    assert db.presale_duplicate_suggestions(groups) == []
    assert len(db._fold_confirmed_duplicates([dict(g, quantity=2, presold=0, orders=[], merchants=[],
                                                   earliest_arrival=None, soonest_business_days=None,
                                                   overdue=False, undated=True) for g in groups])) == 1


def test_an_unsure_answer_still_asks_and_shows_claudes_lean(db):
    from inventory_dedupe import pair_key
    db.save_dedupe_verdict(pair_key(TIN_A, TIN_B), True, 0.6, "claude", "probably the same tin")
    groups = [_group(TIN_A), _group(TIN_B)]
    [q] = db.presale_duplicate_suggestions(groups)
    assert q["claude"] == {"same": True, "confidence": 0.6, "reason": "probably the same tin"}
    folded = db._fold_confirmed_duplicates([dict(g, quantity=2, presold=0, orders=[], merchants=[],
                                                 earliest_arrival=None, soonest_business_days=None,
                                                 overdue=False, undated=True) for g in groups])
    assert len(folded) == 2                                   # not combined on a guess


def test_the_users_answer_always_wins(db):
    from inventory_dedupe import pair_key
    db.save_dedupe_verdict(pair_key(TIN_A, TIN_B), True, 0.99, "claude", "same")
    db.save_dedupe_verdict(pair_key(TIN_A, TIN_B), False, 1.0, "user", None)
    assert db.auto_judge_presale_pairs([_group(TIN_A), _group(TIN_B)], CFG,
                                       judge=lambda *a: pytest.fail("re-asked a settled pair")) == 0
    assert db.presale_duplicate_suggestions([_group(TIN_A), _group(TIN_B)]) == []


def test_without_a_key_the_page_still_loads_and_says_how_to_switch_it_on(db, monkeypatch):
    import app as mm
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("MM_ANTHROPIC_KEY", raising=False)
    monkeypatch.setattr(mm, "load_config", lambda: {})
    body = mm.app.test_client().get("/api/presales/candidates?all=1").get_json()
    assert body["matcher"] == "no-key" and "groups" in body


def test_with_a_key_new_pairs_are_answered_and_combined_before_the_page_sees_them(db, monkeypatch):
    import app as mm
    conn = db.get_conn()
    for i, name in enumerate((TIN_A, TIN_B)):
        conn.execute("INSERT INTO orders (merchant, order_number, status, item_description, quantity, amount, "
                     "order_date, tracking_number) VALUES ('Kmart', ?, 'shipped', ?, 2, 20, '2026-10-01', 'T')",
                     (f"N{i}", name))
    conn.commit(); conn.close()
    monkeypatch.setattr(mm, "load_config", lambda: CFG)
    monkeypatch.setattr(inventory_dedupe, "claude_json", lambda *a, **k: {"verdicts": [
        {"index": 0, "same": True, "confidence": 0.96, "reason": "same tin"}]})
    body = mm.app.test_client().get("/api/presales/candidates?all=1").get_json()
    assert body["matcher"] == "claude" and body["possible_duplicates"] == []
    assert len(body["groups"]) == 1 and body["groups"][0]["quantity"] == 4
