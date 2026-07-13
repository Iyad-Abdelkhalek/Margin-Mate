import Link from "next/link";
import { getOrders } from "../../../lib/api";
import OrderList from "../../../components/OrderList";

export const dynamic = "force-dynamic";
export const metadata = { title: "Orders" };

const STATUSES = ["confirmed", "shipped", "delivered", "cancelled"];
const MERCHANTS = ["Kmart", "Target", "BigW", "JBHiFi", "Amazon"];

function href({ merchant, status, needs }) {
  const p = new URLSearchParams();
  if (merchant) p.set("merchant", merchant);
  if (status) p.set("status", status);
  if (needs) p.set("needs", "1");
  const s = p.toString();
  return s ? `/orders?${s}` : "/orders";
}

export default async function Orders({ searchParams }) {
  const merchant = searchParams?.merchant || null;
  const status = searchParams?.status || null;
  const needs = searchParams?.needs === "1";

  const q = new URLSearchParams({ limit: "500" });
  if (merchant) q.set("merchant", merchant);
  if (status) q.set("status", status);
  if (needs) q.set("needs_attention", "true");
  const { data: orders, error } = await getOrders(`?${q}`);

  const noFilter = !merchant && !status && !needs;

  return (
    <>
      <div className="page-head">
        <div className="eyebrow">Every order, one place</div>
        <h1 className="page-title">Orders</h1>
      </div>

      <div className="filters">
        <Link className={`chip ${noFilter ? "on" : ""}`} href="/orders">All</Link>
        <Link className={`chip ${needs ? "on" : ""}`} href={href({ merchant, status, needs: !needs })}>
          Needs attention
        </Link>
        {STATUSES.map((s) => (
          <Link key={s} className={`chip ${status === s ? "on" : ""}`}
                href={href({ merchant, status: status === s ? null : s })}>
            {s[0].toUpperCase() + s.slice(1)}
          </Link>
        ))}
      </div>
      <div className="filters">
        {MERCHANTS.map((m) => (
          <Link key={m} className={`chip ${merchant === m ? "on" : ""}`}
                href={href({ status, needs, merchant: merchant === m ? null : m })}>
            {m}
          </Link>
        ))}
      </div>

      {error ? (
        <div className="banner">{error}</div>
      ) : (
        <>
          <div className="section-title">
            {noFilter ? "All orders" : "Filtered"} <span className="count">{orders.length}</span>
          </div>
          <OrderList orders={orders} />
        </>
      )}
    </>
  );
}
