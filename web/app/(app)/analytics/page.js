import Link from "next/link";
import { getInventoryIntel, getProfitAnalytics } from "../../../lib/api";

export const dynamic = "force-dynamic";
export const metadata = { title: "Analytics" };

function money(v) {
  return v == null ? "—" : `$${Number(v).toLocaleString("en-AU", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
}
const pct = (v) => (v == null ? "—" : `${v}%`);

/* Monthly profit trend as a server-rendered SVG bar chart (negatives dip below axis). */
function TrendChart({ trend }) {
  const W = 560, H = 150, BW = W / trend.length;
  const max = Math.max(...trend.map((t) => Math.abs(t.profit)), 1);
  const zero = H * 0.72; // axis line position — leaves room for negative bars
  return (
    <div className="card chart-card">
      <div className="chart-head">
        <div>
          <div className="chart-title">Profit by month</div>
          <div className="chart-sub">last {trend.length} months</div>
        </div>
      </div>
      <svg viewBox={`0 0 ${W} ${H + 26}`} className="chart" role="img" aria-label="Profit per month">
        <line x1="0" y1={zero} x2={W} y2={zero} stroke="var(--border)" strokeWidth="1" />
        {trend.map((t, i) => {
          const h = Math.max((Math.abs(t.profit) / max) * (zero - 18), t.profit !== 0 ? 5 : 2);
          const up = t.profit >= 0;
          return (
            <g key={t.month}>
              <rect className="bar" x={i * BW + 16} y={up ? zero - h : zero}
                    width={BW - 32} height={h} rx="5"
                    style={{ animationDelay: `${i * 60}ms`, fill: up ? "var(--primary)" : "var(--neg)" }} />
              {t.profit !== 0 && (
                <text className="bar-val" x={i * BW + BW / 2} y={up ? zero - h - 6 : zero + h + 13}
                      textAnchor="middle">{`$${Math.round(t.profit)}`}</text>
              )}
              <text className="bar-lbl" x={i * BW + BW / 2} y={H + 18} textAnchor="middle">
                {t.month.slice(5)}
              </text>
            </g>
          );
        })}
      </svg>
    </div>
  );
}

function SkuTable({ rows, title }) {
  return (
    <div className="card tbl-wrap">
      <div className="card-title" style={{ padding: "18px 14px 0" }}>{title}</div>
      <table className="tbl">
        <thead>
          <tr><th>Product</th><th className="num">Units</th><th className="num">Profit</th><th className="num">ROI</th><th className="num">Margin</th></tr>
        </thead>
        <tbody>
          {rows.map((p) => (
            <tr key={p.name}>
              <td>{p.name}</td>
              <td className="num">{p.units}</td>
              <td className="num" style={{ color: p.profit >= 0 ? "var(--pos)" : "var(--neg)", fontWeight: 600 }}>
                {money(p.profit)}
              </td>
              <td className="num">{pct(p.roi_pct)}</td>
              <td className="num">{pct(p.margin_pct)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export default async function Analytics() {
  const [{ data: a, error }, { data: inv, error: invError }] = await Promise.all([
    getProfitAnalytics(), getInventoryIntel(),
  ]);
  if (error || invError) return <div className="banner">{error || invError}</div>;

  const maxBucket = Math.max(...inv.age_buckets.map((b) => b.value), 1);

  return (
    <>
      <div className="page-head">
        <div className="eyebrow">Know what makes you money</div>
        <h1 className="page-title">Analytics</h1>
      </div>

      <div className="kpis">
        <div className={`kpi ${a.totals.profit >= 0 ? "good" : "attn"}`}>
          <div className="kpi-val">{money(a.totals.profit)}</div><div className="kpi-lbl">Total profit</div>
        </div>
        <div className="kpi"><div className="kpi-val">{pct(a.totals.roi_pct)}</div><div className="kpi-lbl">ROI</div></div>
        <div className="kpi"><div className="kpi-val">{pct(a.totals.sell_through_pct)}</div><div className="kpi-lbl">Sell-through</div></div>
        <div className="kpi">
          <div className="kpi-val">{a.totals.avg_days_to_sell ?? "—"}</div><div className="kpi-lbl">Avg days to sell</div>
        </div>
      </div>

      <TrendChart trend={a.trend} />

      <div className="detail-grid" style={{ marginBottom: 30 }}>
        {a.best.length > 0 && <SkuTable rows={a.best} title="Best earners" />}
        {a.worst.length > 0
          ? <SkuTable rows={a.worst} title="Losing money" />
          : (
            <div className="card">
              <div className="card-title" style={{ padding: "18px 14px 0" }}>Losing money</div>
              <div className="empty">Nothing is selling at a loss. Keep it that way.</div>
            </div>
          )}
      </div>

      <div className="section-title">Inventory intelligence</div>
      <div className="detail-grid">
        <div className="card">
          <div className="card-title">Capital by stock age</div>
          {inv.age_buckets.map((b) => (
            <div className="hbar-row" key={b.bucket}>
              <span className="mono">{b.bucket}d</span>
              <div className="hbar-track">
                <div className="hbar-fill" style={{
                  width: `${(b.value / maxBucket) * 100}%`,
                  background: b.bucket === "90+" ? "var(--neg)" : b.bucket === "61-90" ? "var(--accent)" : "var(--primary)",
                }} />
              </div>
              <span className="num">{money(b.value)}</span>
            </div>
          ))}
          <p className="note">
            {money(inv.dead_stock_value)} has been sitting {inv.aging_days}+ days —
            consider repricing or moving it on.
          </p>
        </div>

        <div className="card">
          <div className="card-title">Needs a decision</div>
          {inv.dead_stock.slice(0, 5).map((d) => (
            <div className="kv" key={`dead-${d.id}`}>
              <span><Link href={`/inventory/${d.id}`}>{d.name}</Link> · {d.days_in_stock}d</span>
              <b>{money(d.cost_value)}</b>
            </div>
          ))}
          {inv.low_stock.slice(0, 5).map((l) => (
            <div className="kv" key={`low-${l.id}`}>
              <span><Link href={`/inventory/${l.id}`}>{l.name}</Link></span>
              <b>{l.quantity} left</b>
            </div>
          ))}
          {inv.dead_stock.length === 0 && inv.low_stock.length === 0 && (
            <div className="empty">Stock levels look healthy.</div>
          )}
        </div>
      </div>
    </>
  );
}
