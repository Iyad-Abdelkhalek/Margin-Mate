import Link from "next/link";
import { getListings } from "../../../lib/api";
import { createListing } from "../../../lib/actions";
import StatusPill from "../../../components/StatusPill";
import Dlg from "../../../components/Dlg";

export const dynamic = "force-dynamic";
export const metadata = { title: "Listings" };

const STATUSES = ["published", "draft", "ended", "error"];

export default async function Listings({ searchParams }) {
  const status = searchParams?.status || null;
  const q = new URLSearchParams({ limit: "500" });
  if (status) q.set("status", status);
  const { data: listings, error } = await getListings(`?${q}`);

  return (
    <>
      <div className="page-head-row">
        <div className="page-head">
          <div className="eyebrow">Selling on eBay</div>
          <h1 className="page-title">Listings</h1>
        </div>
        <div className="head-actions">
          <Dlg label="+ New listing" title="Draft an eBay listing">
            <form action={createListing} className="form-grid">
              <label className="field wide"><span>Title</span>
                <input className="input" name="title" required maxLength={80}
                       placeholder="Pokémon TCG Prismatic Evolutions ETB — Sealed AU" /></label>
              <label className="field"><span>SKU</span>
                <input className="input" name="sku" /></label>
              <label className="field"><span>Condition</span>
                <select className="select" name="condition" defaultValue="NEW">
                  {["NEW", "LIKE_NEW", "USED_EXCELLENT", "USED_GOOD"].map((c) => (
                    <option key={c} value={c}>{c.replace("_", " ").toLowerCase()}</option>
                  ))}
                </select></label>
              <label className="field"><span>Marketplace</span>
                <select className="select" name="marketplace" defaultValue="EBAY_AU">
                  {["EBAY_AU", "EBAY_US", "EBAY_UK"].map((m) => (
                    <option key={m} value={m}>{m.replace("_", " ")}</option>
                  ))}
                </select></label>
              <label className="field"><span>Price (AUD)</span>
                <input className="input" name="price" type="number" step="0.01" min="0" required /></label>
              <label className="field"><span>Quantity</span>
                <input className="input" name="quantity" type="number" min="1" defaultValue="1" /></label>
              <label className="field wide"><span>eBay category ID (optional)</span>
                <input className="input mono" name="category_id"
                       placeholder="e.g. 183454" /></label>
              <label className="field wide"><span>Photo URLs — one per line (optional)</span>
                <textarea className="input" name="image_urls" rows={2}
                          placeholder="https://…/front.jpg&#10;https://…/back.jpg" /></label>
              <label className="field wide"><span>Item specifics — “Key: Value” per line (optional)</span>
                <textarea className="input" name="aspects" rows={3}
                          placeholder="Brand: Pokémon&#10;Set: Prismatic Evolutions" /></label>
              <p className="note wide" style={{ margin: "0" }}>
                Add photos and a title, then generate the description with AI on the next screen.
              </p>
              <div className="form-foot">
                <button className="btn btn-primary" type="submit">Save draft</button>
              </div>
            </form>
          </Dlg>
        </div>
      </div>

      <div className="filters">
        <Link className={`chip ${!status ? "on" : ""}`} href="/listings">All</Link>
        {STATUSES.map((s) => (
          <Link key={s} className={`chip ${status === s ? "on" : ""}`}
                href={status === s ? "/listings" : `/listings?status=${s}`}>
            {s[0].toUpperCase() + s.slice(1)}
          </Link>
        ))}
      </div>

      {error ? (
        <div className="banner">{error}</div>
      ) : (
        <>
          <div className="section-title">
            Listings <span className="count">{listings.length}</span>
          </div>
          {listings.length === 0 ? (
            <div className="card">
              <div className="empty">
                <strong>No listings yet</strong>
                Draft one here, or publish from the app — statuses stay in sync either way.
              </div>
            </div>
          ) : (
            <div className="card">
              {listings.map((l) => (
                <Link href={`/listings/${l.id}`} className="row row-click" key={l.id}>
                  <div>
                    <div className="row-merchant mono">{l.sku || "—"}</div>
                    <div className="row-order">{l.marketplace || "EBAY_AU"}</div>
                  </div>
                  <div>
                    <div className="row-item">{l.title || "(untitled)"}</div>
                    {l.error ? <div className="row-sub">{l.error}</div> : null}
                  </div>
                  <div className="row-amt">{l.price != null ? `$${Number(l.price).toFixed(2)}` : "—"}</div>
                  <StatusPill status={l.status} />
                </Link>
              ))}
            </div>
          )}
        </>
      )}
    </>
  );
}
