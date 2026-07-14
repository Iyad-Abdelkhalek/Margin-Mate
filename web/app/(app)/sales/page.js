import { getSales } from "../../../lib/api";
import { createSale, deleteSale, fulfillSale } from "../../../lib/actions";
import Dlg from "../../../components/Dlg";

export const dynamic = "force-dynamic";
export const metadata = { title: "Sales" };

function money(v) {
  return v == null ? "—" : `$${Number(v).toFixed(2)}`;
}

function profit(s) {
  return ((s.sale_price || 0) - (s.cost_price || 0)) * (s.quantity_sold || 0) - (s.shipping_cost || 0);
}

export default async function Sales() {
  const { data: sales, error } = await getSales("?limit=500");

  if (error) return <div className="banner">{error}</div>;

  const revenue = sales.reduce((t, s) => t + (s.sale_price || 0) * (s.quantity_sold || 0), 0);
  const totalProfit = sales.reduce((t, s) => t + profit(s), 0);
  const units = sales.reduce((t, s) => t + (s.quantity_sold || 0), 0);

  return (
    <>
      <div className="page-head-row">
        <div className="page-head">
          <div className="eyebrow">What actually sold</div>
          <h1 className="page-title">Sales</h1>
        </div>
        <div className="head-actions">
          <Dlg label="+ Record sale" title="Record a sale (not from inventory)">
            <form action={createSale} className="form-grid">
              <label className="field wide"><span>Product</span>
                <input className="input" name="product_name" required /></label>
              <label className="field"><span>Quantity</span>
                <input className="input" name="quantity_sold" type="number" min="1" defaultValue="1" /></label>
              <label className="field"><span>Total received (AUD)</span>
                <input className="input" name="sale_price" type="number" step="0.01" min="0" required /></label>
              <label className="field"><span>Cost each</span>
                <input className="input" name="cost_price" type="number" step="0.01" min="0" /></label>
              <label className="field"><span>Postage cost</span>
                <input className="input" name="shipping_cost" type="number" step="0.01" min="0" /></label>
              <label className="field"><span>Platform</span>
                <select className="select" name="platform" defaultValue="eBay">
                  {["eBay", "Facebook", "Gumtree", "In person", "Other"].map((p) => (
                    <option key={p} value={p}>{p}</option>
                  ))}
                </select></label>
              <label className="field"><span>Sale date</span>
                <input className="input" name="sale_date" type="date" /></label>
              <div className="form-foot">
                <button className="btn btn-primary" type="submit">Record sale</button>
              </div>
            </form>
          </Dlg>
        </div>
      </div>

      <div className="kpis">
        <div className="kpi"><div className="kpi-val">{sales.length}</div><div className="kpi-lbl">Sales</div></div>
        <div className="kpi"><div className="kpi-val">{units}</div><div className="kpi-lbl">Units sold</div></div>
        <div className="kpi"><div className="kpi-val">{money(revenue)}</div><div className="kpi-lbl">Revenue</div></div>
        <div className={`kpi ${totalProfit >= 0 ? "good" : "attn"}`}>
          <div className="kpi-val">{money(totalProfit)}</div><div className="kpi-lbl">Profit</div>
        </div>
      </div>

      {sales.length === 0 ? (
        <div className="card">
          <div className="empty">
            <strong>No sales yet</strong>
            Sell from Inventory, or record a one-off sale here — profit lands in your reports automatically.
          </div>
        </div>
      ) : (
        <div className="card tbl-wrap">
          <table className="tbl">
            <thead>
              <tr>
                <th>Date</th><th>Product</th><th>Platform</th>
                <th className="num">Qty</th><th className="num">Total</th>
                <th className="num">Profit</th><th></th>
              </tr>
            </thead>
            <tbody>
              {sales.map((s) => {
                const p = profit(s);
                return (
                  <tr key={s.id}>
                    <td className="mono">{s.sale_date || "—"}</td>
                    <td>
                      {s.product_name || "—"}
                      {s.status === "presale" && <span className="pill shipped" style={{ marginLeft: 8 }}>presale</span>}
                    </td>
                    <td>{s.platform || "—"}</td>
                    <td className="num">{s.quantity_sold}</td>
                    <td className="num">{money((s.sale_price || 0) * (s.quantity_sold || 0))}</td>
                    <td className="num" style={{ color: p >= 0 ? "var(--pos)" : "var(--neg)", fontWeight: 600 }}>
                      {money(p)}
                    </td>
                    <td className="num">
                      <div style={{ display: "flex", gap: 6, justifyContent: "flex-end" }}>
                        {s.status === "presale" && (
                          <form action={fulfillSale.bind(null, s.id)}>
                            <button className="btn btn-primary btn-sm" type="submit"
                                    title="Stock arrived — consume it and complete this sale">Fulfil</button>
                          </form>
                        )}
                        <form action={deleteSale.bind(null, s.id)}>
                          <button className="btn btn-danger btn-sm" type="submit"
                                  title="Delete (restocks linked inventory)">✕</button>
                        </form>
                      </div>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </>
  );
}
