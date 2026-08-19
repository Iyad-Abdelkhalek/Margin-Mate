import Link from "next/link";
import { getOrders } from "../../../lib/api";
import { checkInbox, refreshTracking } from "../../../lib/actions";
import OrderList from "../../../components/OrderList";

export const dynamic = "force-dynamic";
export const metadata = { title: "Dashboard" };

function money(v) {
  return `$${Number(v || 0).toLocaleString("en-AU", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
}

function Kpi({ val, lbl, cls = "" }) {
  return (
    <div className={`kpi ${cls}`}>
      <div className="kpi-val">{val}</div>
      <div className="kpi-lbl">{lbl}</div>
    </div>
  );
}

/* Last-6-months spend, server-rendered as a small SVG bar chart. */
function SpendChart({ orders }) {
  const now = new Date();
  const months = [];
  for (let i = 5; i >= 0; i--) {
    const d = new Date(now.getFullYear(), now.getMonth() - i, 1);
    months.push({ key: `${d.getFullYear()}-${d.getMonth()}`, lbl: d.toLocaleString("en-AU", { month: "short" }).slice(0, 3), total: 0, count: 0 });
  }
  const idx = Object.fromEntries(months.map((m, i) => [m.key, i]));
  for (const o of orders) {
    const d = o.order_date ? new Date(o.order_date) : null;
    if (!d || isNaN(d)) continue;
    const k = `${d.getFullYear()}-${d.getMonth()}`;
    if (k in idx) {
      months[idx[k]].total += Number(o.amount || 0);
      months[idx[k]].count += 1;
    }
  }
  const max = Math.max(...months.map((m) => m.total), 1);
  const W = 560, H = 150, PAD = 4, BW = W / 6;

  return (
    <div className="card chart-card">
      <div className="chart-head">
        <div>
          <div className="chart-title">Buying, last 6 months</div>
          <div className="chart-sub">{months.reduce((s, m) => s + m.count, 0)} orders · {money(months.reduce((s, m) => s + m.total, 0))} spent</div>
        </div>
      </div>
      <svg viewBox={`0 0 ${W} ${H + 26}`} className="chart" role="img" aria-label="Spend per month, last six months">
        {months.map((m, i) => {
          const h = Math.max((m.total / max) * H, m.total > 0 ? 6 : 2);
          return (
            <g key={m.key}>
              <rect className="bar" x={i * BW + PAD + 14} y={H - h} width={BW - 28 - PAD * 2} height={h} rx="5"
                    style={{ animationDelay: `${i * 60}ms` }} />
              {m.total > 0 && (
                <text className="bar-val" x={i * BW + BW / 2} y={H - h - 7} textAnchor="middle">{`$${Math.round(m.total)}`}</text>
              )}
              <text className="bar-lbl" x={i * BW + BW / 2} y={H + 18} textAnchor="middle">{m.lbl}</text>
            </g>
          );
        })}
      </svg>
    </div>
  );
}

function Onboarding() {
  return (
    <div className="card onboard">
      <div className="onboard-mark">✦</div>
      <h2>Your desk is ready.</h2>
      <p>Margin Mate builds itself from your order emails — no data entry, no spreadsheets.</p>
      <ol className="onboard-steps">
        <li><span>1</span><div><strong>Connect your inbox</strong><br />Order confirmations from Amazon, Kmart, Target, Big W and JB Hi-Fi are parsed automatically.</div></li>
        <li><span>2</span><div><strong>Watch parcels track themselves</strong><br />Couriers are polled for you — no more pasting tracking numbers into five websites.</div></li>
        <li><span>3</span><div><strong>Sell with confidence</strong><br />Check real eBay sold prices, list in one click, and see your true margin on every sale.</div></li>
      </ol>
      <Link href="/research" className="btn btn-primary">Try a sold-price search →</Link>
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
  const inTransit = orders.filter((o) => o.status === "shipped" && o.tracking_number).length;
  const delivered = orders.filter((o) => o.status === "delivered").length;
  const attn = orders.filter((o) => o.status === "shipped" && !o.tracking_number).length;
  const recent = orders.slice(0, 8);

  const insights = [];
  if (inTransit) insights.push({ txt: `${inTransit} parcel${inTransit > 1 ? "s" : ""} in transit`, href: "/orders?status=shipped" });
  if (attn) insights.push({ txt: `${attn} shipped with no tracking`, href: "/orders?needs=1", warn: true });
  if (open - inTransit - attn > 0) insights.push({ txt: `${open - inTransit - attn} awaiting dispatch`, href: "/orders?status=confirmed" });

  return (
    <>
      <div className="page-head-row">
        <div className="page-head">
          <div className="eyebrow">Overview</div>
          <h1 className="page-title">Your desk</h1>
        </div>
        <div className="head-actions">
          <form action={checkInbox}>
            <button className="btn btn-primary btn-sm" type="submit"
                    title="Scan your inbox for new order emails (needs IMAP_USERNAME/IMAP_PASSWORD on the server)">
              ✉ Check inbox
            </button>
          </form>
          <form action={refreshTracking}>
            <button className="btn btn-ghost btn-sm" type="submit" title="Poll couriers for every tracked parcel">
              ↻ Refresh tracking
            </button>
          </form>
        </div>
      </div>

      {orders.length === 0 ? (
        <Onboarding />
      ) : (
        <>
          <div className="kpis">
            <Kpi val={orders.length} lbl="Total orders" />
            <Kpi val={open} lbl="Open" />
            <Kpi val={delivered} lbl="Delivered" cls="good" />
            <Kpi val={attn} lbl="Needs attention" cls={attn ? "attn" : ""} />
          </div>

          {insights.length > 0 && (
            <div className="insights">
              {insights.map((i) => (
                <Link key={i.txt} href={i.href} className={`insight ${i.warn ? "warn" : ""}`}>
                  <span className="insight-dot" />{i.txt}
                </Link>
              ))}
            </div>
          )}

          <SpendChart orders={orders} />

          <div className="section-title">
            Recent orders <span className="count">latest {recent.length}</span>
            <Link href="/orders" className="section-link">All orders →</Link>
          </div>
          <OrderList orders={recent} link />
        </>
      )}
    </>
  );
}
