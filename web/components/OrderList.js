import Link from "next/link";
import StatusPill from "./StatusPill";

function money(v) {
  return v == null ? "—" : `$${Number(v).toFixed(2)}`;
}

export default function OrderList({ orders, link = false }) {
  if (!orders.length) {
    return (
      <div className="card">
        <div className="empty">
          <strong>Nothing here yet</strong>
          Orders matching this view will appear the moment they land in your inbox.
        </div>
      </div>
    );
  }
  return (
    <div className="card">
      {orders.map((o) => {
        const item = o.items?.[0]?.name || o.item_description || "—";
        const sub = o.carrier
          ? `${o.carrier}${o.tracking_number ? ` · ${o.tracking_number}` : " · no tracking yet"}`
          : (o.order_date || "");
        const body = (
          <>
            <div>
              <div className="row-merchant">{o.merchant || "—"}</div>
              <div className="row-order mono">#{o.order_number || o.id}</div>
            </div>
            <div>
              <div className="row-item">{item}</div>
              <div className="row-sub">{sub}</div>
            </div>
            <div className="row-amt">{money(o.amount)}</div>
            <StatusPill status={o.status} />
          </>
        );
        return link ? (
          <Link href={`/orders/${o.id}`} className="row row-click" key={o.id}>{body}</Link>
        ) : (
          <div className="row" key={o.id}>{body}</div>
        );
      })}
    </div>
  );
}
