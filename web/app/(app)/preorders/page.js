import Link from "next/link";
import { getPreorders } from "../../../lib/api";
import { arrivePreorder, createPreorder, deletePreorder } from "../../../lib/actions";
import Dlg from "../../../components/Dlg";

export const dynamic = "force-dynamic";
export const metadata = { title: "Preorders" };

function money(v) {
  return v == null ? "—" : `$${Number(v).toFixed(2)}`;
}

export default async function Preorders({ searchParams }) {
  const showAll = searchParams?.all === "1";
  const { data: pres, error } = await getPreorders(showAll ? "" : "?status=pending");
  if (error) return <div className="banner">{error}</div>;

  const open = pres.filter((p) => p.status === "pending");
  const committed = open.reduce((t, p) => t + (p.unit_cost || 0) * (p.quantity || 0), 0);
  const units = open.reduce((t, p) => t + (p.quantity || 0), 0);

  return (
    <>
      <div className="page-head-row">
        <div className="page-head">
          <div className="eyebrow">Paid for, not landed yet</div>
          <h1 className="page-title">Preorders</h1>
        </div>
        <div className="head-actions">
          <Dlg label="+ Add preorder" title="Add a preorder">
            <form action={createPreorder} className="form-grid">
              <label className="field wide"><span>Product</span>
                <input className="input" name="product_name" required
                       placeholder="Phantasmal Flames Booster Box" /></label>
              <label className="field"><span>Supplier</span>
                <input className="input" name="supplier" placeholder="EB Games" /></label>
              <label className="field"><span>Order number</span>
                <input className="input" name="order_number" /></label>
              <label className="field"><span>Quantity</span>
                <input className="input" name="quantity" type="number" min="1" defaultValue="1" /></label>
              <label className="field"><span>Cost each (AUD)</span>
                <input className="input" name="unit_cost" type="number" step="0.01" min="0" required /></label>
              <label className="field"><span>Paid so far</span>
                <input className="input" name="amount_paid" type="number" step="0.01" min="0" /></label>
              <label className="field"><span>Expected</span>
                <input className="input" name="expected_date" type="date" /></label>
              <div className="form-foot">
                <button className="btn btn-primary" type="submit">Add preorder</button>
              </div>
            </form>
          </Dlg>
        </div>
      </div>

      <div className="kpis">
        <div className="kpi"><div className="kpi-val">{open.length}</div><div className="kpi-lbl">On order</div></div>
        <div className="kpi"><div className="kpi-val">{units}</div><div className="kpi-lbl">Units incoming</div></div>
        <div className="kpi"><div className="kpi-val">{money(committed)}</div><div className="kpi-lbl">Capital committed</div></div>
        <div className="kpi">
          <div className="kpi-val">{open.filter((p) => p.expected_date && p.expected_date <= new Date().toISOString().slice(0, 10)).length}</div>
          <div className="kpi-lbl">Due or overdue</div>
        </div>
      </div>

      <div className="filters">
        <Link className={`chip ${!showAll ? "on" : ""}`} href="/preorders">On order</Link>
        <Link className={`chip ${showAll ? "on" : ""}`} href="/preorders?all=1">Everything</Link>
      </div>

      {pres.length === 0 ? (
        <div className="card">
          <div className="empty">
            <strong>No preorders</strong>
            Track stock you&rsquo;ve paid for before it lands — arriving moves it straight into inventory.
          </div>
        </div>
      ) : (
        <div className="card tbl-wrap">
          <table className="tbl">
            <thead>
              <tr>
                <th>Expected</th><th>Product</th><th>Supplier</th>
                <th className="num">Qty</th><th className="num">Cost each</th>
                <th className="num">Committed</th><th></th>
              </tr>
            </thead>
            <tbody>
              {pres.map((p) => (
                <tr key={p.id}>
                  <td className="mono">{p.expected_date || "—"}</td>
                  <td>{p.product_name}{p.status !== "pending" && <span className={`pill ${p.status === "arrived" ? "delivered" : "ended"}`} style={{ marginLeft: 8 }}>{p.status}</span>}</td>
                  <td>{p.supplier || "—"}</td>
                  <td className="num">{p.quantity}</td>
                  <td className="num">{money(p.unit_cost)}</td>
                  <td className="num">{money((p.unit_cost || 0) * (p.quantity || 0))}</td>
                  <td className="num">
                    <div style={{ display: "flex", gap: 6, justifyContent: "flex-end" }}>
                      {p.status === "pending" && (
                        <form action={arrivePreorder.bind(null, p.id)}>
                          <button className="btn btn-primary btn-sm" type="submit"
                                  title="Mark arrived — adds the units to inventory">Arrived</button>
                        </form>
                      )}
                      <form action={deletePreorder.bind(null, p.id)}>
                        <button className="btn btn-danger btn-sm" type="submit">✕</button>
                      </form>
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </>
  );
}
