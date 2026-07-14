import { getExpenses } from "../../../lib/api";
import { createExpense, deleteExpense } from "../../../lib/actions";
import Dlg from "../../../components/Dlg";

export const dynamic = "force-dynamic";
export const metadata = { title: "Expenses" };

const CATEGORIES = ["Packaging", "Postage", "Fees", "Subscriptions", "Fuel & travel", "Equipment", "Other"];

function money(v) {
  return v == null ? "—" : `$${Number(v).toFixed(2)}`;
}

export default async function Expenses() {
  const { data: expenses, error } = await getExpenses("?limit=500");

  if (error) return <div className="banner">{error}</div>;

  const total = expenses.reduce((t, e) => t + (e.amount || 0), 0);
  const byCat = {};
  for (const e of expenses) byCat[e.category || "Other"] = (byCat[e.category || "Other"] || 0) + (e.amount || 0);
  const topCats = Object.entries(byCat).sort((a, b) => b[1] - a[1]).slice(0, 3);

  return (
    <>
      <div className="page-head-row">
        <div className="page-head">
          <div className="eyebrow">Every deductible dollar</div>
          <h1 className="page-title">Expenses</h1>
        </div>
        <div className="head-actions">
          <Dlg label="+ Add expense" title="Add an expense">
            <form action={createExpense} className="form-grid">
              <label className="field wide"><span>Description</span>
                <input className="input" name="description" required placeholder="Bubble mailers ×100" /></label>
              <label className="field"><span>Amount (AUD)</span>
                <input className="input" name="amount" type="number" step="0.01" min="0" required /></label>
              <label className="field"><span>Category</span>
                <select className="select" name="category" defaultValue="Packaging">
                  {CATEGORIES.map((c) => <option key={c} value={c}>{c}</option>)}
                </select></label>
              <label className="field wide"><span>Date</span>
                <input className="input" name="expense_date" type="date" /></label>
              <div className="form-foot">
                <button className="btn btn-primary" type="submit">Add expense</button>
              </div>
            </form>
          </Dlg>
        </div>
      </div>

      <div className="kpis">
        <div className="kpi"><div className="kpi-val">{money(total)}</div><div className="kpi-lbl">Total recorded</div></div>
        {topCats.map(([cat, amt]) => (
          <div className="kpi" key={cat}>
            <div className="kpi-val">{money(amt)}</div><div className="kpi-lbl">{cat}</div>
          </div>
        ))}
      </div>

      {expenses.length === 0 ? (
        <div className="card">
          <div className="empty">
            <strong>No expenses yet</strong>
            Packaging, postage, fees — every dollar recorded here reduces your tax bill.
          </div>
        </div>
      ) : (
        <div className="card tbl-wrap">
          <table className="tbl">
            <thead>
              <tr><th>Date</th><th>Description</th><th>Category</th><th className="num">Amount</th><th></th></tr>
            </thead>
            <tbody>
              {expenses.map((e) => (
                <tr key={e.id}>
                  <td className="mono">{e.expense_date || "—"}</td>
                  <td>{e.description}</td>
                  <td>{e.category || "Other"}</td>
                  <td className="num">{money(e.amount)}</td>
                  <td className="num">
                    <form action={deleteExpense.bind(null, e.id)}>
                      <button className="btn btn-danger btn-sm" type="submit">✕</button>
                    </form>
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
