import Link from "next/link";
import { notFound } from "next/navigation";
import { getListing } from "../../../../lib/api";
import {
  deleteListing,
  endListing,
  generateDescription,
  publishListing,
  updateListing,
} from "../../../../lib/actions";
import StatusPill from "../../../../components/StatusPill";
import { sanitizeHtml } from "../../../../lib/sanitize";

export const dynamic = "force-dynamic";
export const metadata = { title: "Listing" };

const STATUSES = ["draft", "published", "ended", "error"];
const CONDITIONS = ["NEW", "LIKE_NEW", "USED_EXCELLENT", "USED_GOOD"];
const MARKETS = ["EBAY_AU", "EBAY_US", "EBAY_UK"];

// aspects object -> "Key: Value" lines; image url array -> one per line
const aspectsText = (a) => Object.entries(a || {}).map(([k, v]) => `${k}: ${v}`).join("\n");
const urlsText = (u) => (u || []).join("\n");

export default async function ListingDetail({ params }) {
  const { data: l, error } = await getListing(params.id);
  if (error) {
    if (error === "API 404") notFound();
    return <div className="banner">{error}</div>;
  }

  return (
    <>
      <div className="page-head-row">
        <div className="page-head">
          <div className="eyebrow"><Link href="/listings">Listings</Link> / {l.sku || `#${l.id}`}</div>
          <h1 className="page-title">{l.title || "(untitled)"} <StatusPill status={l.status} /></h1>
        </div>
        <div className="head-actions">
          {l.status !== "published" && (
            <form action={publishListing.bind(null, l.id)}>
              <button className="btn btn-primary btn-sm" type="submit"
                      title="Push to eBay: inventory item → offer → publish">⇧ Publish to eBay</button>
            </form>
          )}
          {l.status === "published" && (
            <form action={endListing.bind(null, l.id)}>
              <button className="btn btn-ghost btn-sm" type="submit">■ End listing</button>
            </form>
          )}
          <form action={deleteListing.bind(null, l.id)}>
            <button className="btn btn-danger btn-sm" type="submit">Delete listing</button>
          </form>
        </div>
      </div>

      <div className="detail-grid">
        <div className="card">
          <div className="card-title">On eBay</div>
          <div className="kv"><span>Marketplace</span><b>{l.marketplace || "EBAY_AU"}</b></div>
          <div className="kv"><span>Category ID</span><b className="mono">{l.category_id || "—"}</b></div>
          <div className="kv"><span>eBay listing ID</span><b className="mono">{l.ebay_listing_id || "not published"}</b></div>
          <div className="kv"><span>Offer ID</span><b className="mono">{l.offer_id || "—"}</b></div>
          <div className="kv"><span>Photos</span><b>{(l.image_urls || []).length}</b></div>
          {l.error && <div className="kv"><span>Error</span><b style={{ color: "var(--neg)" }}>{l.error}</b></div>}
          <p className="note">
            Publishing needs the server&rsquo;s eBay connection plus a category and item
            specifics on the record. Set your inbox and connections in{" "}
            <Link href="/settings">Settings</Link>.
          </p>
        </div>

        <div className="card">
          <div className="card-title">Edit</div>
          <form action={updateListing.bind(null, l.id)} className="form-grid">
            <label className="field wide"><span>Title</span>
              <input className="input" name="title" defaultValue={l.title || ""} maxLength={80} /></label>
            <label className="field"><span>SKU</span>
              <input className="input" name="sku" defaultValue={l.sku || ""} /></label>
            <label className="field"><span>Status</span>
              <select className="select" name="status" defaultValue={l.status || "draft"}>
                {STATUSES.map((s) => <option key={s} value={s}>{s}</option>)}
              </select></label>
            <label className="field"><span>Condition</span>
              <select className="select" name="condition" defaultValue={l.condition || "NEW"}>
                {CONDITIONS.map((c) => (
                  <option key={c} value={c}>{c.replace("_", " ").toLowerCase()}</option>
                ))}
              </select></label>
            <label className="field"><span>Marketplace</span>
              <select className="select" name="marketplace" defaultValue={l.marketplace || "EBAY_AU"}>
                {MARKETS.map((m) => <option key={m} value={m}>{m.replace("_", " ")}</option>)}
              </select></label>
            <label className="field"><span>Price (AUD)</span>
              <input className="input" name="price" type="number" step="0.01" min="0"
                     defaultValue={l.price ?? ""} /></label>
            <label className="field"><span>Quantity</span>
              <input className="input" name="quantity" type="number" min="0"
                     defaultValue={l.quantity ?? 1} /></label>
            <label className="field wide"><span>eBay category ID</span>
              <input className="input mono" name="category_id" defaultValue={l.category_id || ""}
                     placeholder="e.g. 183454 (Pokémon Sealed Booster Boxes)" /></label>
            <label className="field wide"><span>Photo URLs — one per line</span>
              <textarea className="input" name="image_urls" rows={3} defaultValue={urlsText(l.image_urls)}
                        placeholder="https://…/front.jpg&#10;https://…/back.jpg" /></label>
            <label className="field wide"><span>Item specifics — one “Key: Value” per line</span>
              <textarea className="input" name="aspects" rows={4} defaultValue={aspectsText(l.aspects)}
                        placeholder="Brand: Pokémon&#10;Language: English&#10;Set: Prismatic Evolutions" /></label>
            <label className="field wide"><span>Description (HTML)</span>
              <textarea className="input" name="description" rows={7} defaultValue={l.description || ""}
                        placeholder="Buyer-friendly description — or generate one below." /></label>
            <div className="form-foot">
              <button className="btn btn-primary" type="submit">Save changes</button>
            </div>
          </form>
        </div>
      </div>

      <div className="card">
        <div className="card-title">AI description</div>
        <p className="note" style={{ marginTop: 0 }}>
          One click writes an eBay-ready description from this listing&rsquo;s saved title,
          condition, item specifics and photos — included with your plan.{" "}
          <b>Save your changes first</b> so it works from the latest details.
        </p>
        <form action={generateDescription.bind(null, l.id)}>
          <button className="btn btn-gold btn-sm" type="submit">✨ Generate with AI</button>
        </form>
        {l.description && (
          <div className="desc-preview" dangerouslySetInnerHTML={{ __html: sanitizeHtml(l.description) }} />
        )}
      </div>
    </>
  );
}
