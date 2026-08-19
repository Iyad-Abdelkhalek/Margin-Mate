import Link from "next/link";
import { getTracking } from "../../../lib/api";
import { refreshTracking } from "../../../lib/actions";
import StatusPill from "../../../components/StatusPill";

export const dynamic = "force-dynamic";
export const metadata = { title: "Parcels" };

export default async function Parcels() {
  const { data: orders, error } = await getTracking();
  if (error) return <div className="banner">{error}</div>;

  const withTracking = orders.filter((o) => o.tracking_number);
  const moving = withTracking.filter((o) => o.status === "shipped");

  return (
    <>
      <div className="page-head-row">
        <div className="page-head">
          <div className="eyebrow">Every parcel, one glance</div>
          <h1 className="page-title">Parcels</h1>
        </div>
        <form action={refreshTracking}>
          <button className="btn btn-primary btn-sm" type="submit"
                  title="Poll couriers for every tracked parcel">↻ Check couriers now</button>
        </form>
      </div>

      <div className="kpis">
        <div className="kpi"><div className="kpi-val">{withTracking.length}</div><div className="kpi-lbl">Tracked parcels</div></div>
        <div className="kpi"><div className="kpi-val">{moving.length}</div><div className="kpi-lbl">In transit</div></div>
        <div className="kpi good">
          <div className="kpi-val">{withTracking.filter((o) => o.status === "delivered").length}</div>
          <div className="kpi-lbl">Delivered</div>
        </div>
        <div className="kpi">
          <div className="kpi-val">{withTracking.filter((o) => o.tracking?.estimated_delivery || o.estimated_delivery).length}</div>
          <div className="kpi-lbl">With an ETA</div>
        </div>
      </div>

      {withTracking.length === 0 ? (
        <div className="card">
          <div className="empty">
            <strong>No tracked parcels yet</strong>
            Add a tracking number to any order and its courier gets polled automatically.
          </div>
        </div>
      ) : (
        <div className="card">
          {withTracking.map((o) => {
            const t = o.tracking;
            const sub = [t?.status, t?.last_location].filter(Boolean).join(" · ") ||
                        `${o.carrier || "courier"} · awaiting first scan`;
            return (
              <Link href={`/orders/${o.id}`} className="row row-click" key={o.id}>
                <div>
                  <div className="row-merchant">{o.merchant || "—"}</div>
                  <div className="row-order mono">{o.tracking_number}</div>
                </div>
                <div>
                  <div className="row-item">{o.items?.[0]?.name || o.item_description || `#${o.order_number || o.id}`}</div>
                  <div className="row-sub">{sub}</div>
                </div>
                <div className="row-amt">{t?.estimated_delivery || o.estimated_delivery || "—"}</div>
                <StatusPill status={o.status} />
              </Link>
            );
          })}
        </div>
      )}
    </>
  );
}
