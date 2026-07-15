// Minimal server-side HTML sanitizer for the listing description preview.
// Listing descriptions are user-editable (typed in the Edit form or AI-generated),
// so before we render them with dangerouslySetInnerHTML we reduce them to a safe
// subset: a small tag allowlist, ALL attributes stripped (kills onerror/onclick/
// javascript: vectors), and <script>/<style> blocks removed outright. The raw
// HTML is still what gets sent to eBay — this only guards what we render back.
const ALLOWED = new Set(["p", "ul", "ol", "li", "b", "strong", "em", "i", "br"]);

export function sanitizeHtml(html) {
  if (!html) return "";
  let s = String(html).replace(/<(script|style)[\s\S]*?<\/\1>/gi, "");
  // Drop stray script/style openers with no close, and HTML comments.
  s = s.replace(/<(script|style)\b[^>]*>/gi, "").replace(/<!--[\s\S]*?-->/g, "");
  // Rewrite every remaining tag: allowlisted name only, no attributes.
  s = s.replace(/<\/?([a-zA-Z0-9]+)\b[^>]*>/g, (m, name) => {
    const tag = name.toLowerCase();
    if (!ALLOWED.has(tag)) return "";
    if (tag === "br") return "<br />";
    return m.startsWith("</") ? `</${tag}>` : `<${tag}>`;
  });
  return s;
}
