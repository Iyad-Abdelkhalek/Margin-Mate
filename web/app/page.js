import { getOrders } from "../lib/api";
import OrderList from "../components/OrderList";

export const dynamic = "force-dynamic";

function Kpi({ val, lbl, cls = "" }) {
  return (
    <div className={`kpi ${cls}`}>
      <div className="kpi-val">{val}</div>
      <div className="kpi-lbl">{lbl}</div>
    </div>
  );
}

export default async function Dashboard() {
  const { data: orders, error } = await getOrders("?limit=500");

  if (error) {
    return (
      <>
        <div className="page-head">
          <div className="eyebrow">Overview</div>
          <h1 className="page-title">Your desk</h1>
        </div>
        <div className="banner">{error}</div>
      </>
    );
  }

  const open = orders.filter((o) => o.status === "confirmed" || o.status === "shipped").length;
  const delivered = orders.filter((o) => o.status === "delivered").length;
  const attn = orders.filter((o) => o.status === "shipped" && !o.tracking_number).length;
  const recent = orders.slice(0, 8);

  return (
    <>
      <div className="page-head">
        <div className="eyebrow">Overview</div>
        <h1 className="page-title">Your desk</h1>
      </div>
      <div className="kpis">
        <Kpi val={orders.length} lbl="Total orders" />
        <Kpi val={open} lbl="Open" />
        <Kpi val={delivered} lbl="Delivered" cls="good" />
        <Kpi val={attn} lbl="Needs attention" cls="attn" />
      </div>
      <div className="section-title">
        Recent orders <span className="count">latest {recent.length}</span>
      </div>
      <OrderList orders={recent} />
    </>
  );
}
