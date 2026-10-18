"""What a bought line is to the business: stock, an expense, or nothing at all.

Not everything bought from a retailer is for resale. Toploaders, mailers and a
photo box keep the business running -- they are expenses, and stocking them
would put them in front of buyers as things to sell. A membership (EB World
PLUS, Mattel's Red Line Club) is a subscription. And some orders are simply
personal: hot sauce, tyres, an energy drink.

The lists are defaults; config.json's "ledger_rules" adds to them, so the
user can keep a store or a product out without touching code. Matching is
case-insensitive: a store by its name, a product by any keyword in its name.
"""

DEFAULTS = {
    # Every order from these is personal and stays out of the ledger.
    "personal_stores": ["Chile Mojo", "Tyroola International", "Tyroola", "Microsoft",
                        "Whatnot", "Jenny's Store"],
    # Lines that stay out of the ledger wherever they were bought: personal
    # things, and Topps NOW -- single cards, which the business does not track
    # (the same reason eBay sales of singles are skipped).
    "personal_items": ["Monster Energy", "Robux", "Flannel Pants", "V-Neck T-shirt", "Topps NOW"],
    # Every order from these is an expense in this category.
    "expense_stores": {"eBPak": "Packaging"},
    # Lines that are an expense wherever they were bought, by category.
    "expense_items": {
        "Packaging": ["toploader", "team bag", "bubble mailer", "poly bubble", "bubble wrap",
                      "mailing box", "mailer", "penny sleeve", "card saver", "packing tape"],
        "Equipment": ["photo studio", "light tent", "label printer"],
        "Subscriptions": ["membership"],
    },
}


def rules(cfg=None) -> dict:
    """The defaults with config.json's "ledger_rules" added on top."""
    extra = (cfg or {}).get("ledger_rules") or {}
    out = {
        "personal_stores": list(DEFAULTS["personal_stores"]) + list(extra.get("personal_stores") or []),
        "personal_items": list(DEFAULTS["personal_items"]) + list(extra.get("personal_items") or []),
        "expense_stores": {**DEFAULTS["expense_stores"], **(extra.get("expense_stores") or {})},
        "expense_items": {k: list(v) for k, v in DEFAULTS["expense_items"].items()},
    }
    for cat, words in (extra.get("expense_items") or {}).items():
        out["expense_items"].setdefault(cat, []).extend(words)
    return out


def _has(name, words):
    low = (name or "").lower()
    return any(w.lower() in low for w in words if w)


def is_personal_store(store, r) -> bool:
    """By name, allowing the sender's longer legal name: "Tyroola" covers
    "Tyroola International PTY Ltd."."""
    low = (store or "").strip().lower()
    return any(low == s.lower() or low.startswith(s.lower() + " ") for s in r["personal_stores"])


def store_expense_category(store, r):
    low = (store or "").strip().lower()
    return next((cat for s, cat in r["expense_stores"].items() if s.lower() == low), None)


def classify(store, item_name, r):
    """("stock" | "personal" | "expense", category-or-None) for one line."""
    if _has(item_name, r["personal_items"]):
        return "personal", None
    cat = store_expense_category(store, r)
    if cat:
        return "expense", cat
    for cat, words in r["expense_items"].items():
        if _has(item_name, words):
            return "expense", cat
    return "stock", None
