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
"""
import re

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


def parse_bot_message(text: str) -> dict:
    """Turn a pasted cook report into {client, jobs, total, stated_total, warnings}.

    Never raises on a malformed message — it returns what it could read plus
    warnings, so the user can correct it in the review step rather than losing
    the paste.
    """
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

            expected = rate * qty * mult
            if abs(expected - total) > _TOLERANCE:
                warnings.append(
                    f"{pending or 'A line'}: ${rate:g} x {qty}"
                    + (f" x {mult:g}" if mult != 1 else "")
                    + f" is ${expected:.2f}, but the message says ${total:.2f}")

            if urls and len(urls) != qty:
                warnings.append(
                    f"{pending or 'A line'}: {len(urls)} checkout link(s) but the fee "
                    f"is charged for {qty}")

            jobs.append({
                "drop_name": pending or "(unnamed)",
                "checkouts": qty,
                "rate": rate,
                "multiplier": mult,
                "multiplier_label": (fee.group("label") or "").strip() or None,
                "fee": round(total, 2),
                "urls": urls,
            })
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
            if pending:
                warnings.append(f"'{pending}' had no fee line and was skipped")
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
        if pending is None:
            if _BARE_PRICE_RE.match(line):
                warnings.append(
                    f"Ignored a stray price line ('{line}') — it isn't a product name")
                continue
            pending = line

    if pending:
        warnings.append(f"'{pending}' had no fee line and was skipped")
    if not client:
        warnings.append("No client name found — the first line should be the client")
    if not jobs:
        warnings.append("No fee lines found (expected something like '$30 x 8 = $240')")

    total = round(sum(j["fee"] for j in jobs), 2)
    if stated_total is not None and abs(stated_total - total) > _TOLERANCE:
        warnings.append(
            f"Lines add to ${total:.2f} but the message totals ${stated_total:.2f}")

    return {
        "client": client,
        "jobs": jobs,
        "total": total,
        "stated_total": stated_total,
        "checkouts": sum(j["checkouts"] for j in jobs),
        "warnings": warnings,
    }
