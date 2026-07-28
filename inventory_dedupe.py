"""Find inventory rows that are the same product under different wording.

`product_matcher` stops a duplicate being created at ingestion time. This is the
other half: rows that are *already* split — created before the matcher existed,
added by hand, or ingested while the API key was missing — and which quietly
split one product's stock and cost basis across two lines.

The shape mirrors the matcher deliberately: rapidfuzz proposes pairs (cheap,
local, keeps the prompt small), Claude decides. Fuzzy alone can't do this job —

    "Pokemon TCG - First Partner Illustration Collection Series 2"
    "Pokemon TCG: First Partners Illustration Collection Series 2 - Assorted"

scores 92, and so does

    "Pokemon TCG - 30th Celebration: Mini Tin"
    "Pokemon TCG - 30th Celebration: Booster Bundle"

which are different products. Only one of those pairs may be merged, and a
merge is not reversible, so the model's verdict is a *suggestion* — the user
confirms every one.

Every verdict is cached both ways, so a pair judged "different" is never
re-sent, and a rescan after adding stock costs nothing for pairs already seen.
"""
import json
import logging
import re

from product_matcher import MatcherUnavailable, normalise

logger = logging.getLogger("margin_mate.dedupe")

DEFAULT_MODEL = "claude-sonnet-4-6"
# Below this the two names have almost nothing in common; asking is a waste.
MIN_PAIR_SCORE = 62
# One call covers every pair, so this is about prompt size, not cost per pair.
MAX_PAIRS = 60
# The model's own confidence. Below it the pair is shown as "unsure" and sorted
# last rather than presented as a duplicate.
SUGGEST_CONFIDENCE = 0.7

_SYSTEM = (
    "You decide whether two product names from a reseller's inventory refer to "
    "the SAME physical product. Retailers abbreviate, reorder words, drop "
    "accents, and add words like 'Assorted' or a pack size. "
    "Same product means: same set/series, same product type, same size. "
    "A booster box is not a booster bundle; an elite trainer box is not a tin; "
    "a 36-pack is not a single pack; different sets never match. "
    "Trailing words that only describe the retailer's shelf variant "
    "('Assorted', 'Styles Vary', 'Random') do not make it a different product. "
    "Reply with JSON only."
)


def pair_key(name_a: str, name_b: str) -> str:
    """Order-independent cache key for a pair of names."""
    a, b = sorted([normalise(name_a), normalise(name_b)])
    return f"{a}||{b}"


def candidate_pairs(inventory: list, min_score: int = MIN_PAIR_SCORE,
                    limit: int = MAX_PAIRS) -> list:
    """Plausible same-product pairs, closest first.

    Compares every row against every other. Inventories here are hundreds of
    rows at most, so the quadratic scan is microseconds and avoids the blind
    spots of a blocking key (the two names above share no rare token).
    """
    from rapidfuzz import fuzz

    items = [i for i in inventory if (i.get("product_name") or "").strip()]
    keys = {i["id"]: normalise(i["product_name"]) for i in items}

    pairs = []
    for idx, a in enumerate(items):
        for b in items[idx + 1:]:
            score = fuzz.token_set_ratio(keys[a["id"]], keys[b["id"]])
            if score >= min_score:
                pairs.append({"a": a, "b": b, "fuzzy": round(score, 1)})
    pairs.sort(key=lambda p: p["fuzzy"], reverse=True)
    return pairs[:limit]


def _ask_claude(pairs: list, cfg: dict) -> dict:
    """Judge every pair in one call. Returns {index: {same, confidence, reason}}."""
    anth = ((cfg or {}).get("anthropic") or {})
    api_key = anth.get("api_key")
    if not api_key:
        import os
        api_key = os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("MM_ANTHROPIC_KEY")
    if not api_key:
        raise MatcherUnavailable(
            "No Claude API key — add one in Settings → AI Descriptions.")

    listing = "\n".join(
        f'{i}. A: {p["a"]["product_name"]}\n   B: {p["b"]["product_name"]}'
        for i, p in enumerate(pairs))
    prompt = (
        f"Product name pairs:\n{listing}\n\n"
        'Respond with a JSON array only, one object per pair, in the same order:\n'
        '[{"index": 0, "same": true, "confidence": 0.95, "reason": "short reason"}]\n'
        "Keep each reason under 12 words."
    )

    import anthropic
    client = anthropic.Anthropic(api_key=api_key)
    resp = client.messages.create(
        model=anth.get("match_model") or DEFAULT_MODEL,
        max_tokens=60 * len(pairs) + 200,
        system=_SYSTEM,
        messages=[{"role": "user", "content": prompt}],
    )
    text = "".join(b.text for b in resp.content
                   if getattr(b, "type", "") == "text").strip()
    m = re.search(r"\[.*\]", text, re.DOTALL)
    if not m:
        raise MatcherUnavailable(f"Unparseable dedupe response: {text[:120]}")

    out = {}
    for entry in json.loads(m.group(0)):
        try:
            idx = int(entry.get("index"))
        except (TypeError, ValueError):
            continue
        if not 0 <= idx < len(pairs):
            # A hallucinated index would attach a verdict to the wrong pair,
            # which is a wrong merge suggestion. Drop it.
            logger.warning("dedupe verdict for out-of-range index %r", idx)
            continue
        try:
            conf = max(0.0, min(1.0, float(entry.get("confidence") or 0)))
        except (TypeError, ValueError):
            conf = 0.0
        out[idx] = {
            "same": bool(entry.get("same")),
            "confidence": conf,
            "reason": str(entry.get("reason") or "")[:120],
        }
    return out


def find_duplicates(db, cfg=None, inventory=None, recheck=False) -> dict:
    """Suggest inventory rows that should be merged.

    Returns {pairs, checked, asked, source, error} where each pair carries both
    items, the model's verdict and its reason. Nothing is merged here — a merge
    is destructive and always needs the user's confirmation.
    """
    inventory = inventory if inventory is not None else db.get_inventory()
    pairs = candidate_pairs(inventory)
    if not pairs:
        return {"pairs": [], "checked": 0, "asked": 0, "source": "none", "error": None}

    cached = {} if recheck else db.get_dedupe_verdicts()
    unknown = [p for p in pairs if pair_key(p["a"]["product_name"],
                                            p["b"]["product_name"]) not in cached]

    error = None
    verdicts = {}
    if unknown:
        try:
            verdicts = _ask_claude(unknown, cfg)
        except MatcherUnavailable as e:
            error = str(e)
        except Exception as e:                       # noqa: BLE001 - surfaced, not swallowed
            logger.warning("dedupe call failed: %s", e)
            error = f"Claude couldn't be reached: {e}"

        for idx, verdict in verdicts.items():
            # Re-checked here, not only inside _ask_claude: this is where an
            # index becomes a stored verdict about two specific products, and
            # an out-of-range one would file the answer against the wrong pair.
            if not isinstance(idx, int) or not 0 <= idx < len(unknown):
                logger.warning("dropping dedupe verdict for index %r", idx)
                continue
            p = unknown[idx]
            db.save_dedupe_verdict(
                pair_key(p["a"]["product_name"], p["b"]["product_name"]),
                verdict["same"], verdict["confidence"], "claude", verdict["reason"])
            cached[pair_key(p["a"]["product_name"], p["b"]["product_name"])] = {
                "same": verdict["same"], "confidence": verdict["confidence"],
                "decided_by": "claude", "reason": verdict["reason"],
            }

    out = []
    for p in pairs:
        v = cached.get(pair_key(p["a"]["product_name"], p["b"]["product_name"]))
        if not v or not v["same"]:
            continue
        # The row holding more stock survives by default: it has the batches and
        # the sales history, so merging into it moves the least.
        keep, drop = p["a"], p["b"]
        if (drop.get("quantity") or 0) > (keep.get("quantity") or 0):
            keep, drop = drop, keep
        out.append({
            "keep": keep, "drop": drop, "fuzzy": p["fuzzy"],
            "confidence": v["confidence"], "reason": v.get("reason") or "",
            "decided_by": v.get("decided_by"),
            "unsure": v["confidence"] < SUGGEST_CONFIDENCE,
        })
    out.sort(key=lambda d: (d["unsure"], -d["confidence"]))

    return {"pairs": out, "checked": len(pairs), "asked": len(unknown),
            "source": "claude" if verdicts else ("cache" if not unknown else "none"),
            "error": error}
