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

# Matching names is a short classification, so the cheapest current model does
# it: Claude Haiku 5.5, $0.10 / $0.50 per million tokens, at low effort. A judge
# call over a handful of names costs a small fraction of a cent.
# config.json["anthropic"]["match_model"] overrides it.
DEFAULT_MODEL = "claude-haiku-5-5"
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


# These rules are deliberately limited to candidate discovery. `normalise()`
# remains the stable cache key, and the model/user still decides whether a
# candidate is actually the same product.
_NAME_ALIASES = (
    (r"\bpokemon trading card game\b", "pokemon tcg"),
    (r"\belite trainer boxes?\b", "etb"),
    (r"\bultra premium collections?\b", "upc"),
    (r"\bfirst partners\b", "first partner"),
    (r"\bbooster display\b", "booster box"),
    (r"\bbooster box display\b", "booster box"),
    (r"\bsealed case\b", "case"),
)
_RETAILER_NOISE = re.compile(
    r"\b(?:assorted styles?|styles vary|random(?: design)?|new|sealed)\b")


def _candidate_name(name: str) -> str:
    """Canonical wording for fuzzy retrieval, never for identity decisions."""
    value = normalise(name)
    for pattern, replacement in _NAME_ALIASES:
        value = re.sub(pattern, replacement, value)
    value = _RETAILER_NOISE.sub(" ", value)
    return re.sub(r"\s+", " ", value).strip()


def name_similarity(name_a: str, name_b: str) -> float:
    """Similarity that tolerates retailer aliases and truncated title words."""
    from rapidfuzz import fuzz

    a, b = _candidate_name(name_a), _candidate_name(name_b)
    if not a or not b:
        return 0.0
    score = float(fuzz.token_set_ratio(a, b))

    # Retailer feeds often cut the last word at a fixed character limit. Treat
    # a 4+ character token prefix as a likely spelling completion, but only
    # within the full token comparison so one shared prefix cannot dominate.
    at, bt = a.split(), b.split()
    prefix_matches = sum(1 for x in at if len(x) >= 4 and any(
        len(y) >= 4 and (x.startswith(y) or y.startswith(x)) for y in bt))
    if prefix_matches:
        coverage = 100.0 * prefix_matches / max(len(at), len(bt))
        score = max(score, min(92.0, coverage + 35.0))
    return score


_PRODUCT_TYPES = (
    ("ultra premium collection", "upc"), ("upc", "upc"),
    ("elite trainer box", "etb"), ("etb", "etb"),
    ("booster box", "booster box"), ("booster bundle", "booster bundle"),
    ("booster pack", "booster pack"), ("mini tin", "mini tin"),
    ("tech sticker collection", "tech sticker collection"),
    ("poster collection", "poster collection"),
    ("first partner illustration collection", "first partner illustration collection"),
    ("illustration collection", "illustration collection"),
    ("knock out collection", "knock out collection"),
    ("ex box", "ex box"), ("sticker blister", "sticker blister"),
)


def product_type(name: str):
    """Return a recognized, explicit product type, if the title contains one."""
    value = _candidate_name(name)
    for phrase, kind in _PRODUCT_TYPES:
        if re.search(r"\b" + re.escape(phrase) + r"\b", value):
            return kind
    return None


def has_product_type_conflict(name_a: str, name_b: str) -> bool:
    """A clear type mismatch is never safe to auto-link."""
    a, b = product_type(name_a), product_type(name_b)
    return a is not None and b is not None and a != b


def shortlist(name: str, inventory: list, limit: int = MAX_CANDIDATES) -> list:
    """The most plausible inventory candidates, best first.

    token_set_ratio is used because retailer names reorder and pad words rather
    than misspell them — it ignores word order and extra tokens.
    """
    scored = []
    for item in inventory:
        score = name_similarity(name, item.get("product_name"))
        if score >= MIN_FUZZY_SCORE:
            scored.append((score, item))
    scored.sort(key=lambda pair: pair[0], reverse=True)
    return [{"id": i["id"], "product_name": i["product_name"], "fuzzy": round(s, 1)}
            for s, i in scored[:limit]]


def has_api_key(cfg) -> bool:
    """Whether a Claude key is set, in Settings or the environment."""
    import os
    return bool(((cfg or {}).get("anthropic") or {}).get("api_key")
                or os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("MM_ANTHROPIC_KEY"))


def claude_json(cfg, system, prompt, schema, max_tokens=1024):
    """One Claude call whose answer must fit `schema`; returns it parsed.

    Structured outputs make the reply valid JSON for the schema, so nothing has
    to be fished out of prose. Low effort: these are quick yes/no calls, and
    effort is where most of the cost of a short call goes. Raises
    MatcherUnavailable when there's no key or no usable answer; API errors are
    left to the caller, who reports them.
    """
    import os
    anth = (cfg or {}).get("anthropic") or {}
    api_key = anth.get("api_key") or os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("MM_ANTHROPIC_KEY")
    if not api_key:
        raise MatcherUnavailable("No Claude API key — add one in Settings → AI Descriptions.")
    import anthropic
    client = anthropic.Anthropic(api_key=api_key)
    resp = client.messages.create(
        model=anth.get("match_model") or DEFAULT_MODEL,
        max_tokens=max_tokens,
        system=system,
        messages=[{"role": "user", "content": prompt}],
        output_config={"effort": "low", "format": {"type": "json_schema", "schema": schema}},
    )
    if resp.stop_reason == "refusal":
        raise MatcherUnavailable("Claude declined to judge these names")
    if resp.stop_reason == "max_tokens":
        raise MatcherUnavailable("Claude's answer was cut off")
    text = next((b.text for b in resp.content if getattr(b, "type", "") == "text"), "")
    try:
        return json.loads(text)
    except ValueError:
        raise MatcherUnavailable(f"Unparseable answer: {text[:120]}")


def _ask_claude(name: str, candidates: list, cfg: dict) -> dict:
    """Ask the model to pick from the shortlist. Returns {item_id, confidence}."""
    listing = "\n".join(f'{c["id"]}: {c["product_name"]}' for c in candidates)
    prompt = (
        f"Incoming product name:\n{name}\n\n"
        f"Existing inventory (id: name):\n{listing}\n\n"
        "item_id must be one of the ids above, or null if none is the same product."
    )
    data = claude_json(cfg, _SYSTEM, prompt, {
        "type": "object",
        "properties": {"item_id": {"type": ["integer", "null"]}, "confidence": {"type": "number"}},
        "required": ["item_id", "confidence"], "additionalProperties": False,
    })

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

    inventory = inventory if inventory is not None else db.get_inventory()
    cached = db.get_product_match(key, retailer)
    if cached is not None:
        cached_item = next((i for i in inventory
                            if i.get("id") == cached["inventory_id"]), None)
        if (cached_item and has_product_type_conflict(
                name, cached_item.get("product_name", ""))):
            candidate = {"id": cached_item["id"],
                         "product_name": cached_item["product_name"], "fuzzy": 100.0}
            return {"inventory_id": None, "confidence": 0.0,
                    "source": "cached-type-conflict", "candidates": [candidate],
                    "auto": False}
        return {"inventory_id": cached["inventory_id"], "confidence": cached["confidence"],
                "source": "cache", "candidates": [], "auto": cached["inventory_id"] is not None}

    # An exact normalised match needs no model call at all.
    for item in inventory:
        if normalise(item.get("product_name")) == key:
            db.save_product_match(key, retailer, item["id"], 1.0, "exact")
            return {"inventory_id": item["id"], "confidence": 1.0, "source": "exact",
                    "candidates": [], "auto": True}

    # A user-confirmed equivalence in inventory dedupe is also useful when a
    # later retailer uses a third name. Follow only confirmed-same edges and
    # link only when they resolve to exactly one current inventory row.
    get_verdicts = getattr(db, "get_dedupe_verdicts", None)
    if get_verdicts:
        verdicts = get_verdicts() or {}
        graph = {}
        for pair, verdict in verdicts.items():
            if not verdict.get("same"):
                continue
            left, sep, right = pair.partition("||")
            if not sep or not left or not right:
                continue
            graph.setdefault(left, set()).add(right)
            graph.setdefault(right, set()).add(left)
        reachable, todo = {key}, [key]
        while todo:
            for neighbor in graph.get(todo.pop(), ()):
                if neighbor not in reachable:
                    reachable.add(neighbor)
                    todo.append(neighbor)
        confirmed = [item for item in inventory
                     if normalise(item.get("product_name")) in reachable]
        # A direct user decision that two names differ overrides an indirect
        # chain, and protects against a bad transitive equivalence.
        direct_different = set()
        for pair, verdict in verdicts.items():
            if verdict.get("same"):
                continue
            left, sep, right = pair.partition("||")
            if sep and key in (left, right):
                direct_different.add(right if left == key else left)
        confirmed = [i for i in confirmed
                     if normalise(i.get("product_name")) not in direct_different]
        if len(confirmed) == 1:
            item = confirmed[0]
            db.save_product_match(key, retailer, item["id"], 1.0, "user-alias")
            return {"inventory_id": item["id"], "confidence": 1.0,
                    "source": "confirmed-alias", "candidates": [], "auto": True}

    candidates = shortlist(name, inventory)
    if not candidates:
        # Nothing even close: a genuinely new product, not a matching failure.
        db.save_product_match(key, retailer, None, 1.0, "no-candidates")
        return {"inventory_id": None, "confidence": 1.0, "source": "fuzzy-only",
                "candidates": [], "auto": True}

    # A model can still be useful for presenting a suspected match, but a
    # recognized product-type conflict must always go to the user for review.
    conflicting_candidates = [c for c in candidates
                              if has_product_type_conflict(
                                  name, c.get("product_name", ""))]
    safe_candidates = [c for c in candidates
                       if not has_product_type_conflict(
                           name, c.get("product_name", ""))]
    if not safe_candidates:
        return {"inventory_id": None, "confidence": 0.0, "source": "type-conflict",
                "candidates": candidates, "auto": False}

    try:
        verdict = _ask_claude(name, safe_candidates, cfg)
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
    if verdict.get("item_id") is not None and verdict["item_id"] not in {c["id"] for c in safe_candidates}:
        logger.warning("matcher returned id %r outside the shortlist — discarding",
                       verdict["item_id"])
        verdict = {"item_id": None, "confidence": 0.0}

    # Do not auto-create a second row merely because the model saw only the
    # safe candidates and returned null while a plausible type-conflicting row
    # was intentionally withheld from its choices.
    if verdict.get("item_id") is None and conflicting_candidates:
        verdict["confidence"] = 0.0

    auto = (verdict["confidence"] >= AUTO_LINK_CONFIDENCE and
            not (verdict.get("item_id") is not None and has_product_type_conflict(
                name, next((c["product_name"] for c in candidates
                            if c["id"] == verdict["item_id"]), ""))))
    if auto:
        # Only cache confident decisions: a low-confidence guess must not
        # harden into a permanent wrong answer.
        db.save_product_match(key, retailer, verdict["item_id"], verdict["confidence"], "claude")
    return {"inventory_id": verdict["item_id"], "confidence": verdict["confidence"],
            "source": "claude", "candidates": candidates, "auto": auto}
