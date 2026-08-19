import Link from "next/link";
import { getFinancialYears, getSummary, getTaxReport } from "../../../lib/api";

export const dynamic = "force-dynamic";
export const metadata = { title: "Tax Reports" };

function money(v) {
  return v == null ? "—" : `$${Number(v).toLocaleString("en-AU", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
}

function lastMonths(n = 6) {
  const now = new Date();
  return Array.from({ length: n }, (_, i) => {
    const d = new Date(now.getFullYear(), now.getMonth() - i, 1);
    return {
      key: `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}`,
      lbl: d.toLocaleString("en-AU", { month: "short", year: "2-digit" }),
    };
  });
}

export default async function Reports({ searchParams }) {
  const { data: fys, error: fyError } = await getFinancialYears();
  if (fyError) return <div className="banner">{fyError}</div>;

  let fy = Number(searchParams?.fy || fys[0]?.fy_start_year);
  let { data: r, error } = await getTaxReport(`?fy=${fy}`);
  if (error) return <div className="banner">{error}</div>;

  // A brand-new FY with no sales yet is a useless default — show the last one with data.
  if (!searchParams?.fy && r.sales_count === 0 && fys.length > 1) {
    fy = fys[1].fy_start_year;
    ({ data: r, error } = await getTaxReport(`?fy=${fy}`));
    if (error) return <div className="banner">{error}</div>;
  }

  const months = lastMonths();
  const m = /^\d{4}-\d{2}$/.test(searchParams?.m || "") ? searchParams.m : months[0].key;
  const { data: s } = await getSummary(m);

  return (
    <>
      <div className="page-head-row">
        <div className="page-head">
          <div className="eyebrow">Australian financial year · accrual basis</div>
          <h1 className="page-title">Tax reports</h1>
        </div>
        <a className="btn btn-ghost" href={`/reports/csv?fy=${fy}`}>Download CSV for your accountant</a>
      </div>

      <div className="filters">
        {fys.map((y) => (
          <Link key={y.fy_start_year} className={`chip ${y.fy_start_year === fy ? "on" : ""}`}
                href={`/reports?fy=${y.fy_start_year}`}>
            {y.label}
          </Link>
        ))}
      </div>

      <div className="kpis">
        <div className="kpi"><div className="kpi-val">{money(r.revenue)}</div><div className="kpi-lbl">Revenue</div></div>
        <div className={`kpi ${r.net_profit >= 0 ? "good" : "attn"}`}>
          <div className="kpi-val">{money(r.net_profit)}</div><div className="kpi-lbl">Net profit</div>
        </div>
        <div className="kpi"><div className="kpi-val">{r.units_sold}</div><div className="kpi-lbl">Units sold</div></div>
        <div className={`kpi ${r.gst.net_gst > 0 ? "attn" : ""}`}>
          <div className="kpi-val">{money(r.gst.net_gst)}</div><div className="kpi-lbl">Net GST (est.)</div>
        </div>
      </div>

      <div className="detail-grid">
        <div className="card">
          <div className="card-title">Profit &amp; loss — {r.start} to {r.end}</div>
          <div className="pl-row"><span>Revenue ({r.sales_count} sales)</span><b>{money(r.revenue)}</b></div>
          <div className="pl-row pl-neg"><span>Cost of goods sold</span><b>−{money(r.cogs)}</b></div>
          <div className="pl-row"><span>Gross profit</span><b>{money(r.gross_profit)}</b></div>
          <div className="pl-row pl-neg"><span>Postage &amp; shipping</span><b>−{money(r.shipping_out)}</b></div>
          <div className="pl-row pl-neg"><span>Operating expenses</span><b>−{money(r.expenses_total)}</b></div>
          <div className="pl-row total"><span>Net profit</span><b>{money(r.net_profit)}</b></div>

          {r.revenue_by_platform.length > 0 && (
            <>
              <div className="card-title" style={{ marginTop: 26 }}>Revenue by platform</div>
              {r.revenue_by_platform.map((p) => (
                <div className="pl-row" key={p.platform}><span>{p.platform}</span><b>{money(p.total)}</b></div>
              ))}
            </>
          )}
        </div>

        <div className="card">
          <div className="card-title">GST / BAS estimate (10% inclusive)</div>
          <div className="pl-row"><span>GST collected on sales</span><b>{money(r.gst.gst_on_sales)}</b></div>
          <div className="pl-row"><span>GST credits on purchases</span><b>−{money(r.gst.gst_credits)}</b></div>
          <div className="pl-row total">
            <span>{r.gst.net_gst >= 0 ? "Net GST payable" : "Net GST refund"}</span>
            <b>{money(Math.abs(r.gst.net_gst))}</b>
          </div>
          <p className="note">
            Assumes you are GST-registered and all amounts are GST-inclusive. This is a starting
            point for your accountant — not lodged advice.
          </p>

          {r.expenses_by_cat.length > 0 && (
            <>
              <div className="card-title" style={{ marginTop: 26 }}>Expenses by category</div>
              {r.expenses_by_cat.map((c) => (
                <div className="pl-row" key={c.category}><span>{c.category}</span><b>{money(c.total)}</b></div>
              ))}
            </>
          )}
        </div>
      </div>

      {s && (
        <>
          <div className="section-title" style={{ marginTop: 34 }}>
            Month at a glance <span className="count">{s.month}</span>
          </div>
          <div className="filters">
            {months.map((mo) => (
              <Link key={mo.key} className={`chip ${mo.key === m ? "on" : ""}`}
                    href={`/reports?fy=${fy}&m=${mo.key}#month`} scroll={false}>
                {mo.lbl}
              </Link>
            ))}
          </div>
          <div className="kpis" id="month">
            <div className="kpi"><div className="kpi-val">{money(s.revenue)}</div><div className="kpi-lbl">Revenue · {s.sales_count} sales</div></div>
            <div className={`kpi ${s.profit >= 0 ? "good" : "attn"}`}>
              <div className="kpi-val">{money(s.profit)}</div><div className="kpi-lbl">Profit after costs</div>
            </div>
            <div className="kpi"><div className="kpi-val">{money(s.expenses_total)}</div><div className="kpi-lbl">Expenses</div></div>
            <div className="kpi"><div className="kpi-val">{money(s.inventory_in)}</div><div className="kpi-lbl">Stock in · {s.inventory_in_units} units</div></div>
          </div>
        </>
      )}
    </>
  );
}
