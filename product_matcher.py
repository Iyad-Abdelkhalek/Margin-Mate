"""Match a retailer's product name to an existing inventory item.

Retailers write the same product differently — "Pokemon TCG Scarlet & Violet 151
Booster Box" vs "Pokémon 151 Booster Box (36pk)" — and naive matching creates a
duplicate inventory row per retailer, splitting stock and cost basis.

Two stages, deliberately in this order:

1. rapidfuzz shortlists ~12 plausible candidates. Cheap, local, and it keeps the
   prompt small — sending the whole inventory table on every order would be slow
   and expensive.
2. Claude picks from the shortlist and returns a confidence. The example above
   scores only ~67 on token_set_ratio, so fuzzy alone can't decide it; the model
   knows "151" and "Scarlet & Violet 151" are the same set.

A decision is only applied automatically when confidence is high. Anything less
goes to a review queue — a wrong auto-link silently merges two different
products' stock and cost basis, which is far worse than asking.

Every decision is cached by (normalised name, retailer), so a recurring retailer
format is resolved once and never re-sent to the API.
"""
import json
import logging
import re

logger = logging.getLogger("margin_mate.matcher")

DEFAULT_MODEL = "claude-sonnet-4-6"
MAX_CANDIDATES = 12
# Below this the shortlist entry isn't worth showing the model at all.
MIN_FUZZY_SCORE = 45
# Claude's own confidence, not the fuzzy score. Auto-link only when it's sure.
AUTO_LINK_CONFIDENCE = 0.85

_SYSTEM = (
    "You match retailer product names to a seller's existing inventory. "
    "Retailers abbreviate, reorder words, drop accents, and add pack sizes, so "
    "the same product often looks different. Two names match only if they are "
    "the SAME product: same set/series, same product type, same size. "
    "A booster box is not a booster bundle; a 36-pack is not a single pack; "
    "different sets never match. Reply with JSON only."
)


class MatcherUnavailable(Exception):
    """No API key configured, or the SDK/model is unreachable."""


def normalise(name: str) -> str:
    """Cache key: case/accent/punctuation-insensitive, whitespace collapsed."""
    import unicodedata
    s = unicodedata.normalize("NFKD", str(name or ""))
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = re.sub(r"[^a-z0-9]+", " ", s.lower())
    return re.sub(r"\s+", " ", s).strip()


def shortlist(name: str, inventory: list, limit: int = MAX_CANDIDATES) -> list:
    """The most plausible inventory candidates, best first.

    token_set_ratio is used because retailer names reorder and pad words rather
    than misspell them — it ignores word order and extra tokens.
    """
    from rapidfuzz import fuzz

    scored = []
    for item in inventory:
        score = fuzz.token_set_ratio(normalise(name), normalise(item.get("product_name")))
        if score >= MIN_FUZZY_SCORE:
            scored.append((score, item))
    scored.sort(key=lambda pair: pair[0], reverse=True)
    return [{"id": i["id"], "product_name": i["product_name"], "fuzzy": round(s, 1)}
            for s, i in scored[:limit]]


def _ask_claude(name: str, candidates: list, cfg: dict) -> dict:
    """Ask the model to pick from the shortlist. Returns {item_id, confidence}."""
    api_key = ((cfg or {}).get("anthropic", {}) or {}).get("api_key")
    if not api_key:
        import os
        api_key = os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("MM_ANTHROPIC_KEY")
    if not api_key:
        raise MatcherUnavailable("No Claude API key — add one in Settings → AI Descriptions.")

    model = ((cfg or {}).get("anthropic", {}) or {}).get("match_model") or DEFAULT_MODEL
    listing = "\n".join(f'{c["id"]}: {c["product_name"]}' for c in candidates)
    prompt = (
        f"Incoming product name:\n{name}\n\n"
        f"Existing inventory (id: name):\n{listing}\n\n"
        'Respond with JSON only: {"item_id": <id or null>, "confidence": <0.0-1.0>}\n'
        "item_id must be one of the ids above, or null if none is the same product."
    )

    import anthropic
    client = anthropic.Anthropic(api_key=api_key)
    resp = client.messages.create(
        model=model,
        max_tokens=100,               # a classification, not generation
        system=_SYSTEM,
        messages=[{"role": "user", "content": prompt}],
    )
    text = "".join(b.text for b in resp.content if getattr(b, "type", "") == "text").strip()
    # Models sometimes wrap JSON in prose or a fence despite instructions.
    m = re.search(r"\{.*\}", text, re.DOTALL)
    if not m:
        raise MatcherUnavailable(f"Unparseable match response: {text[:120]}")
    data = json.loads(m.group(0))

    item_id = data.get("item_id")
    valid_ids = {c["id"] for c in candidates}
    if item_id is not None and item_id not in valid_ids:
        # Guard against a hallucinated id being written into inventory links.
        logger.warning("matcher returned unknown id %r — treating as no match", item_id)
        item_id = None
    try:
        confidence = max(0.0, min(1.0, float(data.get("confidence") or 0)))
    except (TypeError, ValueError):
        confidence = 0.0
    return {"item_id": item_id, "confidence": confidence}


def match_product(db, name: str, retailer=None, cfg=None, inventory=None) -> dict:
    """Resolve `name` to an inventory id.

    Returns {inventory_id, confidence, source, candidates, auto} where `source`
    is cache | exact | claude | fuzzy-only, and `auto` says whether the caller
    should link it without asking.
    """
    key = normalise(name)
    if not key:
        return {"inventory_id": None, "confidence": 0.0, "source": "empty",
                "candidates": [], "auto": False}

    cached = db.get_product_match(key, retailer)
    if cached is not None:
        return {"inventory_id": cached["inventory_id"], "confidence": cached["confidence"],
                "source": "cache", "candidates": [], "auto": cached["inventory_id"] is not None}

    inventory = inventory if inventory is not None else db.get_inventory()

    # An exact normalised match needs no model call at all.
    for item in inventory:
        if normalise(item.get("product_name")) == key:
            db.save_product_match(key, retailer, item["id"], 1.0, "exact")
            return {"inventory_id": item["id"], "confidence": 1.0, "source": "exact",
                    "candidates": [], "auto": True}

    candidates = shortlist(name, inventory)
    if not candidates:
        # Nothing even close: a genuinely new product, not a matching failure.
        db.save_product_match(key, retailer, None, 1.0, "no-candidates")
        return {"inventory_id": None, "confidence": 1.0, "source": "fuzzy-only",
                "candidates": [], "auto": True}

    try:
        verdict = _ask_claude(name, candidates, cfg)
    except MatcherUnavailable as e:
        logger.info("matcher unavailable (%s) — queueing for review", e)
        return {"inventory_id": None, "confidence": 0.0, "source": "unavailable",
                "candidates": candidates, "auto": False}
    except Exception as e:
        logger.warning("matcher call failed: %s", e)
        return {"inventory_id": None, "confidence": 0.0, "source": "error",
                "candidates": candidates, "auto": False}

    # A confident verdict is actionable either way: an id means "link to this",
    # and a confident null means "genuinely a new product, create it" — asking
    # about that would just be noise. Only uncertainty goes to review.
    # Re-validate here, not only inside _ask_claude: this is the boundary where
    # an id becomes an inventory link, and it must hold however the verdict was
    # produced (a future provider, a stub, a replayed response).
    if verdict.get("item_id") is not None and verdict["item_id"] not in {c["id"] for c in candidates}:
        logger.warning("matcher returned id %r outside the shortlist — discarding",
                       verdict["item_id"])
        verdict = {"item_id": None, "confidence": 0.0}

    auto = verdict["confidence"] >= AUTO_LINK_CONFIDENCE
    if auto:
        # Only cache confident decisions: a low-confidence guess must not
        # harden into a permanent wrong answer.
        db.save_product_match(key, retailer, verdict["item_id"], verdict["confidence"], "claude")
    return {"inventory_id": verdict["item_id"], "confidence": verdict["confidence"],
            "source": "claude", "candidates": candidates, "auto": auto}
