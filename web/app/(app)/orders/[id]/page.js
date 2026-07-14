import Link from "next/link";
import { notFound } from "next/navigation";
import { getOrder } from "../../../../lib/api";
import { deleteOrder, duplicateOrder, updateOrder } from "../../../../lib/actions";
import StatusPill from "../../../../components/StatusPill";

export const dynamic = "force-dynamic";
export const metadata = { title: "Order" };

const STATUSES = ["confirmed", "shipped", "delivered", "cancelled"];

function money(v) {
  return v == null ? "—" : `$${Number(v).toFixed(2)}`;
}

export default async function OrderDetail({ params }) {
  const { data: o, error } = await getOrder(params.id);
  if (error) {
    if (error === "API 404") notFound();
    return <div className="banner">{error}</div>;
  }

  const t = o.tracking;

  return (
    <>
      <div className="page-head-row">
        <div className="page-head">
          <div className="eyebrow"><Link href="/orders">Orders</Link> / #{o.order_number || o.id}</div>
          <h1 className="page-title">{o.merchant || "Order"} <StatusPill status={o.status} /></h1>
        </div>
        <div className="head-actions">
          <form action={duplicateOrder.bind(null, o.id)}>
            <button className="btn btn-ghost btn-sm" type="submit"
                    title="Copy this order as a new confirmed order">⧉ Duplicate</button>
          </form>
          <form action={deleteOrder.bind(null, o.id)}>
            <button className="btn btn-danger btn-sm" type="submit">Delete order</button>
          </form>
        </div>
      </div>

      <div className="detail-grid">
        <div className="card">
          <div className="card-title">Details</div>
          <div className="kv"><span>Item</span><b>{o.items?.[0]?.name || "—"}</b></div>
          <div className="kv"><span>Amount</span><b>{money(o.amount)}</b></div>
          <div className="kv"><span>Ordered</span><b>{o.order_date || "—"}</b></div>
          <div className="kv"><span>Quantity</span><b>{o.quantity ?? o.items?.[0]?.quantity ?? "—"}</b></div>
          <div className="kv"><span>Carrier</span><b>{o.carrier || "—"}</b></div>
          <div className="kv"><span>Tracking #</span><b className="mono">{o.tracking_number || "—"}</b></div>
          <div className="kv"><span>ETA</span><b>{o.estimated_delivery || t?.estimated_delivery || "—"}</b></div>
          {t && (
            <>
              <div className="kv"><span>Courier status</span><b>{t.status || "—"}</b></div>
              <div className="kv"><span>Last seen</span><b>{t.last_location || "—"}</b></div>
            </>
          )}
        </div>

        <div className="card">
          <div className="card-title">Update</div>
          <form action={updateOrder.bind(null, o.id)} className="form-grid">
            <label className="field"><span>Status</span>
              <select className="select" name="status" defaultValue={o.status || "confirmed"}>
                {STATUSES.map((s) => <option key={s} value={s}>{s}</option>)}
              </select></label>
            <label className="field"><span>Amount (AUD)</span>
              <input className="input" name="amount" type="number" step="0.01" min="0"
                     defaultValue={o.amount ?? ""} /></label>
            <label className="field"><span>Carrier</span>
              <input className="input" name="carrier" defaultValue={o.carrier || ""}
                     placeholder="AusPost / CP / GoPeople…" /></label>
            <label className="field"><span>Tracking number</span>
              <input className="input" name="tracking_number" defaultValue={o.tracking_number || ""} /></label>
            <label className="field wide"><span>Estimated delivery</span>
              <input className="input" name="estimated_delivery" defaultValue={o.estimated_delivery || ""}
                     placeholder="2026-07-20" /></label>
            <div className="form-foot">
              <button className="btn btn-primary" type="submit">Save changes</button>
            </div>
          </form>
        </div>
      </div>
    </>
  );
}
