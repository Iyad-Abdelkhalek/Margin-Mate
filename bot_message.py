"""Parse a cook-report message into bot income entries.

Reports are pasted straight from what gets sent to the client:

    RedRobot
    Hot Wheels KPop Demon Hunters Porsche 911 GT3 R x8 (2 per order)
      https://creations.mattel.com/checkouts/c/<id>/thank_you      (x8)
    $30 x 8 x 0.9 (Bulk Discount) = $216

    Pokemon TCG - First Partner Illustration Collection Series 2 x8
      https://www.jbhifi.com.au/checkouts/c/<id>/thank_you         (x8)
    $10 x 8 = $80

    Total = $216 + $80 + $50
    = $346

Parsed deterministically rather than by model: the shape is regular, so a
regex is exact, instant and free — and it can CHECK the arithmetic instead of
trusting it. Every mismatch (a fee line that doesn't multiply out, a checkout
count that disagrees with the number of links, a grand total that doesn't add
up) is reported as a warning rather than silently imported, because these
messages are written by hand and that's where the money errors are.

The fee is charged per successful checkout, so the checkout count is the number
of links; a note like "(2 per order)" describes units inside each order and
deliberately does not change the count.

Links are parsed only to cross-check that count — they are not stored, since a
checkout URL is dead once the drop is over.

Reports that don't follow the shape (a different bot's format, a hand-written
summary, a stray line where the product name should be) fall through to Claude
via `parse_report`. The model only *reads* — every figure it returns is put
through the same arithmetic checks as the regex path, so an AI parse can never
import numbers that don't add up.
"""
import json
import logging
import re

logger = logging.getLogger("margin_mate.bot_message")

DEFAULT_MODEL = "claude-sonnet-4-6"

# "Hot Wheels ... GT3 R x8 (2 per order)"  ->  name, 8, "(2 per order)"
_PRODUCT_RE = re.compile(r"^(?P<name>.+?)\s*[x×]\s*(?P<qty>\d+)\s*(?P<note>\(.*\))?\s*$",
                         re.IGNORECASE)
_URL_RE = re.compile(r"https?://\S+")
# "$30 x 8 x 0.9 (Bulk Discount) = $216"  — the middle multiplier is optional
_FEE_RE = re.compile(
    r"^\s*\$?\s*(?P<rate>[\d,]+(?:\.\d+)?)\s*[x×]\s*(?P<qty>\d+)"
    r"(?:\s*[x×]\s*(?P<mult>[\d.]+))?"
    r"\s*(?:\((?P<label>[^)]*)\))?"
    r"\s*=\s*\$?\s*(?P<total>[\d,]+(?:\.\d+)?)\s*$",
    re.IGNORECASE)
_GRAND_TOTAL_RE = re.compile(r"^\s*(?:total\s*)?=\s*\$?\s*([\d,]+(?:\.\d+)?)\s*$", re.IGNORECASE)
_TOTAL_LINE_RE = re.compile(r"^\s*total\b", re.IGNORECASE)
# A line that is nothing but a price ("$25", "$25 each") — a stray figure, not
# a product name.
_BARE_PRICE_RE = re.compile(r"^\s*\$?\s*[\d,]+(?:\.\d+)?\s*(?:ea|each|pp)?\s*$",
                            re.IGNORECASE)

# Money comparisons are cent-level; a report rounds, so don't demand exactness.
_TOLERANCE = 0.02


def _money(text):
    return float(str(text).replace(",", "").replace("$", "").strip())


def _check_job(job: dict) -> list:
    """Warnings for one section's arithmetic.

    Shared by both parsers on purpose: the model is allowed to read a messy
    report, but not to be trusted about the money.
    """
    out = []
    name = job.get("drop_name") or "A line"
    rate = float(job.get("rate") or 0)
    qty = int(job.get("checkouts") or 0)
    mult = float(job.get("multiplier") or 1)
    fee = float(job.get("fee") or 0)

    expected = rate * qty * mult
    if abs(expected - fee) > _TOLERANCE:
        out.append(f"{name}: ${rate:g} x {qty}"
                   + (f" x {mult:g}" if mult != 1 else "")
                   + f" is ${expected:.2f}, but the message says ${fee:.2f}")

    links = job.get("link_count")
    if links is None and job.get("urls") is not None:
        links = len(job["urls"])
    if links and links != qty:
        out.append(f"{name}: {links} checkout link(s) but the fee "
                   f"is charged for {qty}")
    return out


def _check_total(jobs: list, stated_total) -> list:
    total = round(sum(float(j.get("fee") or 0) for j in jobs), 2)
    if stated_total is not None and abs(stated_total - total) > _TOLERANCE:
        return [f"Lines add to ${total:.2f} but the message totals "
                f"${stated_total:.2f}"]
    return []


def allocate_total(result: dict) -> dict:
    """Spread a lump-sum total across sections that carry no fee of their own.

    Some reports quote one figure for the whole cook and list the drops
    underneath with only their checkout links. Nothing is wrong with the
    message — there just isn't a per-line price to read, so every section
    parses at $0 and the total looks unaccounted for.

    The fee is charged per successful CHECKOUT, so that's the unit the total is
    split by, not the line. Splitting per line would give a 3-checkout drop and
    a 1-checkout drop the same fee, implying two different rates from one flat
    price — which isn't how any of these are quoted.

    Only runs when the whole report is unpriced: if some sections carry a fee
    and others don't, which is real is ambiguous and inventing the rest would
    be worse than leaving the warning up.
    """
    jobs = result.get("jobs") or []
    total = result.get("stated_total")
    if not jobs or not total or total <= 0:
        return result
    if round(sum(float(j.get("fee") or 0) for j in jobs), 2) != 0:
        return result

    units = [max(0, int(j.get("checkouts") or 0)) for j in jobs]
    per_checkout = sum(units) > 0
    if not per_checkout:
        units = [1] * len(jobs)          # nothing to weight by: even per line

    denom = sum(units)
    rate = total / denom
    running = 0.0
    for i, (job, n) in enumerate(zip(jobs, units)):
        if i == len(jobs) - 1:
            fee = round(total - running, 2)     # residue lands here, so the
        else:                                   # parts sum to the total exactly
            fee = round(rate * n, 2)
            running += fee
        job["fee"] = fee
        job["rate"] = round(rate, 4) if per_checkout else fee
        job["multiplier"] = 1.0
        job["allocated"] = True

    result["jobs"] = jobs
    result["total"] = round(sum(j["fee"] for j in jobs), 2)
    result["allocated_from_total"] = True
    result["allocation_rate"] = round(rate, 4)
    result["allocation_unit"] = "checkout" if per_checkout else "section"
    # The split reconciles by construction, so the "lines add to $0" complaint
    # no longer describes anything.
    result["warnings"] = [w for w in result.get("warnings", [])
                          if "Lines add to" not in w]
    return result


def _flush_unpriced(jobs: list, pending, urls: list):
    """Keep a section that named a product and its checkouts but quoted no fee.

    These used to be dropped with a warning. Plenty of reports price the whole
    cook once at the bottom instead of line by line, so the section is real —
    it just has no price yet. Carried through at zero so `allocate_total` can
    put a number on it.
    """
    # No checkouts means nothing was charged for, so there is no section here —
    # just a line of prose. Emitting those turned rambling messages into piles
    # of empty sections.
    if not pending or not urls:
        return
    jobs.append({
        "drop_name": pending,
        "checkouts": len(urls),
        "rate": 0.0,
        "multiplier": 1.0,
        "multiplier_label": None,
        "fee": 0.0,
        "urls": list(urls),
        "link_count": len(urls),
        "unpriced": True,
    })


def parse_bot_message(text: str) -> dict:
    """Turn a pasted cook report into {client, jobs, total, stated_total, warnings}.

    Never raises on a malformed message — it returns what it could read plus
    warnings, so the user can correct it in the review step rather than losing
    the paste.
    """
    # Two shapes exist. The per-checkout one has "Client — ORDERCODE" headers
    # and a bare "$100" as the fee, which the loop below would read as a stray
    # price — so it's detected up front rather than bent into this parser.
    per = parse_per_checkout(text)
    if per["jobs"]:
        return per

    lines = [ln.rstrip() for ln in (text or "").splitlines()]
    warnings = []

    client = None
    jobs = []
    pending = None          # the product line awaiting its links and fee
    urls = []
    stated_total = None

    for raw in lines:
        line = raw.strip()
        if not line:
            continue

        if _URL_RE.search(line):
            urls.append(_URL_RE.search(line).group(0))
            continue

        fee = _FEE_RE.match(line)
        if fee:
            rate = _money(fee.group("rate"))
            qty = int(fee.group("qty"))
            mult = float(fee.group("mult")) if fee.group("mult") else 1.0
            total = _money(fee.group("total"))

            job = {
                "drop_name": pending or "(unnamed)",
                "checkouts": qty,
                "rate": rate,
                "multiplier": mult,
                "multiplier_label": (fee.group("label") or "").strip() or None,
                "fee": round(total, 2),
                "urls": urls,
                "link_count": len(urls),
            }
            warnings.extend(_check_job(job))
            jobs.append(job)
            pending, urls = None, []
            continue

        grand = _GRAND_TOTAL_RE.match(line)
        if grand and (jobs or stated_total is None):
            # "= $346" on its own, or "Total = $346"
            stated_total = _money(grand.group(1))
            continue
        if _TOTAL_LINE_RE.match(line):
            # "Total = $216 + $80 + $50" — a working line; the figure follows.
            nums = re.findall(r"\$?\s*([\d,]+(?:\.\d+)?)", line)
            if len(nums) == 1:
                stated_total = _money(nums[0])
            continue

        product = _PRODUCT_RE.match(line)
        if product and client is not None:
            _flush_unpriced(jobs, pending, urls)
            pending = product.group("name").strip()
            note = (product.group("note") or "").strip()
            if note:
                pending = f"{pending} {note}"
            urls = []
            continue

        if client is None:
            client = line          # the first plain line is the client
            continue

        # An unrecognised line mid-report: keep it as a product name so the
        # following links/fee still attach to something nameable — unless it's
        # only a price, which is a stray "$25" rather than a product and would
        # otherwise be saved as the drop name.
        if _BARE_PRICE_RE.match(line):
            warnings.append(
                f"Ignored a stray price line ('{line}') — it isn't a product name")
            continue
        if pending is not None and urls:
            # A plain line after a section already collected its checkouts is
            # the next product, not a continuation. Without this, reports that
            # don't suffix names with "x8" collapsed into a single section
            # holding every link in the message.
            _flush_unpriced(jobs, pending, urls)
            pending, urls = None, []
        if pending is None:
            pending = line

    _flush_unpriced(jobs, pending, urls)

    if not client:
        warnings.append("No client name found — the first line should be the client")
    if not jobs:
        warnings.append("No charged sections found (expected something like "
                        "'$30 x 8 = $240', or a total to split)")

    # A section with no price of its own is only a problem when nothing can
    # price it. If the whole report is unpriced and a total was quoted,
    # allocate_total will split that across them, so don't cry wolf here.
    unpriced = [j for j in jobs if j.get("unpriced")]
    splittable = (len(unpriced) == len(jobs) and stated_total)
    if not splittable:
        for j in unpriced:
            warnings.append(f"'{j['drop_name']}' had no fee line and was skipped")

    warnings.extend(_check_total(jobs, stated_total))

    return {
        "client": client,
        "jobs": jobs,
        "total": round(sum(j["fee"] for j in jobs), 2),
        "stated_total": stated_total,
        "checkouts": sum(j["checkouts"] for j in jobs),
        "warnings": warnings,
        "source": "rules",
    }


# ── Claude fallback ──────────────────────────────────────────────────────────

class ReaderUnavailable(Exception):
    """No API key configured, or the model is unreachable."""


_AI_SYSTEM = (
    "You read a reseller's 'cook report' — the message a bot operator sends a "
    "client listing what was checked out and what they're being charged. "
    "Extract it exactly as written. Do not compute, correct or infer figures: "
    "if the message says a total, report that total even if it looks wrong. "
    "The fee is charged per successful checkout, so the checkout count is the "
    "number of checkout links for that product; a note like '(2 per order)' "
    "describes units inside one order and does NOT change the count. "
    "Reply with JSON only."
)

_AI_SCHEMA = """{
  "client": "who is being billed, usually the first line",
  "jobs": [{
    "drop_name": "the product",
    "checkouts": 8,
    "rate": 30.0,
    "multiplier": 0.9,
    "multiplier_label": "Bulk Discount" or null,
    "fee": 216.0,
    "link_count": 8
  }],
  "stated_total": 346.0
}"""


def parse_with_claude(text: str, cfg: dict = None) -> dict:
    """Read a free-form report with Claude, then verify it like any other parse."""
    anth = ((cfg or {}).get("anthropic") or {})
    api_key = anth.get("api_key")
    if not api_key:
        import os
        api_key = os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("MM_ANTHROPIC_KEY")
    if not api_key:
        raise ReaderUnavailable(
            "No Claude API key — add one in Settings → AI Descriptions.")

    import anthropic
    client_api = anthropic.Anthropic(api_key=api_key)
    resp = client_api.messages.create(
        model=anth.get("report_model") or anth.get("match_model") or DEFAULT_MODEL,
        max_tokens=2000,
        system=_AI_SYSTEM,
        messages=[{"role": "user", "content":
                   f"Report:\n{text}\n\nRespond with JSON in this shape only:\n{_AI_SCHEMA}"}],
    )
    raw = "".join(b.text for b in resp.content
                  if getattr(b, "type", "") == "text").strip()
    m = re.search(r"\{.*\}", raw, re.DOTALL)
    if not m:
        raise ReaderUnavailable(f"Unparseable report response: {raw[:120]}")
    data = json.loads(m.group(0))

    warnings = []
    jobs = []
    for entry in data.get("jobs") or []:
        try:
            job = {
                "drop_name": str(entry.get("drop_name") or "(unnamed)").strip()[:200],
                "checkouts": int(entry.get("checkouts") or 0),
                "rate": float(entry.get("rate") or 0),
                "multiplier": float(entry.get("multiplier") or 1) or 1.0,
                "multiplier_label": (str(entry["multiplier_label"]).strip()[:60]
                                     if entry.get("multiplier_label") else None),
                "fee": round(float(entry.get("fee") or 0), 2),
                "urls": [],
                "link_count": (int(entry["link_count"])
                               if entry.get("link_count") is not None else None),
            }
        except (TypeError, ValueError) as e:
            warnings.append(f"Skipped a section Claude returned in an unreadable form ({e})")
            continue
        warnings.extend(_check_job(job))
        jobs.append(job)

    try:
        stated_total = (float(data["stated_total"])
                        if data.get("stated_total") is not None else None)
    except (TypeError, ValueError):
        stated_total = None

    client = (str(data.get("client")).strip()[:120] if data.get("client") else None)
    if not client:
        warnings.append("No client name found — the first line should be the client")
    if not jobs:
        warnings.append("Claude found no charged sections in that message")
    warnings.extend(_check_total(jobs, stated_total))

    return {
        "client": client,
        "jobs": jobs,
        "total": round(sum(j["fee"] for j in jobs), 2),
        "stated_total": stated_total,
        "checkouts": sum(j["checkouts"] for j in jobs),
        "warnings": warnings,
        "source": "claude",
    }


def parse_report(text: str, cfg: dict = None, use_ai=None) -> dict:
    """Best available read of a cook report.

    The rules parser runs first — on the usual format it is exact, instant and
    free. Claude is called when that parse comes back dirty (or when the user
    asks for it), and its result is only preferred if it is actually cleaner:
    a model rewrite of a report the rules already read perfectly would be a
    downgrade, not an upgrade.
    """
    # Allocate before judging: a report that quotes one total instead of
    # per-line prices is perfectly readable, and would otherwise look dirty and
    # trigger a model call it doesn't need.
    rules = allocate_total(parse_bot_message(text))
    clean = bool(rules["jobs"]) and not rules["warnings"]

    if use_ai is False or (use_ai is None and clean):
        return rules

    try:
        ai = parse_with_claude(text, cfg)
    except ReaderUnavailable as e:
        rules["ai_error"] = str(e)
        return rules
    except Exception as e:                     # noqa: BLE001 - reported, not hidden
        logger.warning("AI report read failed: %s", e)
        rules["ai_error"] = f"Claude couldn't be reached: {e}"
        return rules

    ai = allocate_total(ai)
    if use_ai:
        return ai
    # Automatic fallback: only take the AI read if it explains more of the
    # message than the rules did.
    return ai if _quality(ai) > _quality(rules) else rules


def _quality(result: dict) -> tuple:
    """Rank two reads of the same message.

    Warnings dominate, then how much of the money is actually accounted for.
    Section count alone is a bad proxy — an unreadable message can yield a pile
    of sections that name nothing and price nothing.
    """
    jobs = result.get("jobs") or []
    priced = sum(1 for j in jobs if float(j.get("fee") or 0) > 0)
    return (-len(result.get("warnings") or []), priced, len(jobs))


# ── Per-checkout reports ─────────────────────────────────────────────────────
# A second shape entirely. The format above is one client per report with
# "$rate x qty = $total" lines; this one is one block per successful checkout,
# each carrying its OWN client, order number and fee:
#
#     Remy — TESTCODE1
#     2x Ferrari F40 + 1x RLC Membership
#     https://creations.mattel.com/checkouts/c/<id>/thank_you
#     $100
#
# Different clients pay different rates, so the fee is read per block rather
# than derived. A bare "$100" is the fee here, where the other format treats a
# lone price as a stray figure — which is why the two are parsed separately
# instead of one regex being taught to bend both ways.

# "Remy — TESTCODE1" / "big.sandwiches — TESTCODE4". The dash must be padded,
# so a hyphenated handle isn't split down the middle.
_BLOCK_HEAD_RE = re.compile(
    r"^(?P<client>\S[^\n]*?)\s+[—–]\s+(?P<order>[A-Za-z0-9]{5,})\s*$", re.MULTILINE)
_BARE_FEE_RE = re.compile(r"^\s*\$\s*(?P<fee>[\d,]+(?:\.\d+)?)\s*$", re.MULTILINE)


def parse_per_checkout(text: str) -> dict:
    """One income row per checkout, each with its own client.

    Returns the usual shape; `client` is only set at the top level when every
    block names the same one, so the caller can tell a single-client report
    from a mixed one.
    """
    text = text or ""
    heads = list(_BLOCK_HEAD_RE.finditer(text))
    if not heads:
        return {"client": None, "jobs": [], "total": 0.0, "stated_total": None,
                "checkouts": 0, "warnings": [], "source": "rules"}

    jobs, warnings = [], []
    for i, head in enumerate(heads):
        start = head.end()
        end = heads[i + 1].start() if i + 1 < len(heads) else len(text)
        body = text[start:end]

        fees = _BARE_FEE_RE.findall(body)
        client = head.group("client").strip()
        if not fees:
            warnings.append(f"{client}: no fee found for {head.group('order')}")
            continue
        if len(fees) > 1:
            warnings.append(f"{client}: {len(fees)} prices under one checkout — "
                            f"used the last, ${_money(fees[-1]):.2f}")

        urls = _URL_RE.findall(body)
        # Everything that isn't a link or a price describes what was bought.
        desc = [ln.strip() for ln in body.splitlines()
                if ln.strip() and not _URL_RE.search(ln) and not _BARE_FEE_RE.match(ln)]

        jobs.append({
            "client": client,
            "drop_name": desc[0] if desc else head.group("order"),
            "order_ref": head.group("order"),
            "checkouts": max(1, len(urls)),
            "rate": _money(fees[-1]) / max(1, len(urls)),
            "multiplier": 1.0,
            "multiplier_label": None,
            "fee": round(_money(fees[-1]), 2),
            "urls": urls,
            "link_count": len(urls),
        })

    names = {j["client"] for j in jobs}
    return {
        "client": names.pop() if len(names) == 1 else None,
        "jobs": jobs,
        "total": round(sum(j["fee"] for j in jobs), 2),
        "stated_total": None,
        "checkouts": sum(j["checkouts"] for j in jobs),
        "clients": sorted({j["client"] for j in jobs}),
        "warnings": warnings,
        "per_checkout": True,
        "source": "rules",
    }
