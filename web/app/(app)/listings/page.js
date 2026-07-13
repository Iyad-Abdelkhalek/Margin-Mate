import Link from "next/link";
import { getListings } from "../../../lib/api";
import StatusPill from "../../../components/StatusPill";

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
      <div className="page-head">
        <div className="eyebrow">Selling on eBay</div>
        <h1 className="page-title">Listings</h1>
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
                List an item from your inventory and it will show up here with its live status.
              </div>
            </div>
          ) : (
            <div className="card">
              {listings.map((l) => (
                <div className="row" key={l.id}>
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
                </div>
              ))}
            </div>
          )}
        </>
      )}
    </>
  );
}
