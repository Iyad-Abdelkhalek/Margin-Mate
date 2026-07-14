import Link from "next/link";
import { notFound } from "next/navigation";
import { getListing } from "../../../../lib/api";
import { deleteListing, endListing, publishListing, updateListing } from "../../../../lib/actions";
import StatusPill from "../../../../components/StatusPill";

export const dynamic = "force-dynamic";
export const metadata = { title: "Listing" };

const STATUSES = ["draft", "published", "ended", "error"];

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
          <div className="kv"><span>eBay listing ID</span><b className="mono">{l.ebay_listing_id || "not published"}</b></div>
          <div className="kv"><span>Offer ID</span><b className="mono">{l.offer_id || "—"}</b></div>
          {l.error && <div className="kv"><span>Error</span><b style={{ color: "var(--neg)" }}>{l.error}</b></div>}
          <p className="note">
            Publishing needs the server&rsquo;s eBay connection (EBAY_CONFIG) plus a category and
            item specifics on the record — drafts made in the app carry those already.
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
            <label className="field"><span>Price (AUD)</span>
              <input className="input" name="price" type="number" step="0.01" min="0"
                     defaultValue={l.price ?? ""} /></label>
            <label className="field"><span>Quantity</span>
              <input className="input" name="quantity" type="number" min="0"
                     defaultValue={l.quantity ?? 1} /></label>
            <div className="form-foot">
              <button className="btn btn-primary" type="submit">Save changes</button>
            </div>
          </form>
        </div>
      </div>
    </>
  );
}
