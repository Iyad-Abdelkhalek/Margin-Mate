"""AI listing descriptions via the user's own Claude API key.

Uses the official Anthropic SDK. The product record and the user's actual
photos (base64) are given to the model so descriptions reflect the real item
— nothing is fabricated. Key/model come from config.json["anthropic"].
"""
import base64
import mimetypes

DEFAULT_MODEL = "claude-opus-4-8"

_SYSTEM = (
    "You write eBay listing descriptions for a trading-card reseller (sealed TCG "
    "product and singles). Write accurate, buyer-friendly HTML using only simple "
    "tags (<p>, <ul>, <li>, <b>). Describe ONLY what the provided details and "
    "photos support — never invent condition claims, print runs, or contents. "
    "Structure: short opening line, key details as a list, condition, then "
    "shipping/handling note. No headings, no emojis, no ALL-CAPS hype, no "
    "'Buy It Now!' filler. Respond with the HTML only."
)


class ListingAiError(Exception):
    pass


def _get_client(api_key):
    import anthropic
    return anthropic.Anthropic(api_key=api_key)


def _image_block(path_or_url):
    if str(path_or_url).startswith(("http://", "https://")):
        return {"type": "image", "source": {"type": "url", "url": path_or_url}}
    media_type = mimetypes.guess_type(path_or_url)[0] or "image/jpeg"
    with open(path_or_url, "rb") as f:
        data = base64.standard_b64encode(f.read()).decode()
    return {"type": "image", "source": {"type": "base64", "media_type": media_type, "data": data}}


def generate_description(product: dict, image_paths: list, cfg: dict) -> str:
    """Generate an HTML description for a listing draft. Raises ListingAiError
    with a user-displayable message on any failure."""
    anth = (cfg or {}).get("anthropic", {})
    api_key = anth.get("api_key")
    if not api_key:
        raise ListingAiError("No Claude API key configured — add it in Settings → AI.")
    model = anth.get("model") or DEFAULT_MODEL

    details = [f"Title: {product.get('title', '')}"]
    if product.get("condition"):
        details.append(f"Condition: {product['condition']}")
    if product.get("price"):
        details.append(f"Price: {product['price']}")
    for k, v in (product.get("aspects") or {}).items():
        if v not in (None, ""):
            details.append(f"{k}: {v}")

    content = [_image_block(p) for p in (image_paths or [])]
    content.append({
        "type": "text",
        "text": "Write the eBay description for this item:\n" + "\n".join(details),
    })

    client = _get_client(api_key)
    try:
        response = client.messages.create(
            model=model,
            max_tokens=2048,
            system=_SYSTEM,
            messages=[{"role": "user", "content": content}],
        )
    except Exception as e:  # surfaced verbatim to the UI; typed handling in the route
        raise ListingAiError(f"Claude API error: {e}")

    if getattr(response, "stop_reason", None) == "refusal":
        raise ListingAiError("Claude declined to generate this description.")
    text = next((b.text for b in response.content if getattr(b, "type", "") == "text"), "")
    if not text.strip():
        raise ListingAiError("Claude returned an empty description — try again.")
    return text.strip()
