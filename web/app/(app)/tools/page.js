import { getKmartStock } from "../../../lib/api";
import FeeCalc from "../../../components/FeeCalc";

export const dynamic = "force-dynamic";
export const metadata = { title: "Toolbox" };

const REGIONS = ["National", "NSW", "VIC", "QLD", "SA", "WA", "TAS", "NT", "ACT"];

export default async function Tools({ searchParams }) {
  const sku = (searchParams?.sku || "").trim();
  const region = REGIONS.includes(searchParams?.region) ? searchParams.region : "National";
  const stock = sku ? await getKmartStock(sku, region) : null;

  return (
    <>
      <div className="page-head">
        <div className="eyebrow">Sharpen the deal before you buy</div>
        <h1 className="page-title">Toolbox</h1>
      </div>

      <div className="section-title">eBay AU fee calculator</div>
      <FeeCalc />

      <div className="section-title" style={{ marginTop: 34 }}>Kmart stock checker</div>
      <form method="get" action="/tools" className="search-form">
        <input className="search-input" name="sku" defaultValue={sku}
               placeholder="Kmart keycode, e.g. 43756032" autoComplete="off" />
        <select className="select" name="region" defaultValue={region} style={{ maxWidth: 130 }}>
          {REGIONS.map((r) => <option key={r} value={r}>{r}</option>)}
        </select>
        <button className="chip on" type="submit">Check stock</button>
      </form>

      {sku && stock?.error && <div className="banner">{stock.error}</div>}

      {stock?.data && (
        <>
          <div className="kpis">
            <div className={`kpi ${stock.data.home_delivery > 0 ? "good" : "attn"}`}>
              <div className="kpi-val">{stock.data.home_delivery}</div>
              <div className="kpi-lbl">Home delivery (national)</div>
            </div>
            <div className="kpi">
              <div className="kpi-val">
                {stock.data.states.reduce((t, s) => t + (s.cnc_total || 0), 0)}
              </div>
              <div className="kpi-lbl">Click &amp; collect total</div>
            </div>
            <div className="kpi">
              <div className="kpi-val">{stock.data.states.reduce((t, s) => t + (s.stores || 0), 0)}</div>
              <div className="kpi-lbl">Stores with stock</div>
            </div>
            <div className="kpi">
              <div className="kpi-val mono" style={{ fontSize: "1.2rem" }}>{stock.data.sku}</div>
              <div className="kpi-lbl">{stock.data.pool || "keycode"}</div>
            </div>
          </div>
          <div className="card tbl-wrap">
            <table className="tbl">
              <thead>
                <tr><th>State</th><th className="num">Click &amp; collect</th><th className="num">Stores</th></tr>
              </thead>
              <tbody>
                {stock.data.states.map((s) => (
                  <tr key={s.state}>
                    <td>{s.state}</td>
                    <td className="num">{s.cnc_total ?? "—"}</td>
                    <td className="num">{s.stores ?? "—"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}

      {!sku && (
        <div className="card">
          <div className="empty">
            Enter a Kmart keycode to see live home-delivery and per-state click &amp; collect stock.
          </div>
        </div>
      )}
    </>
  );
}
