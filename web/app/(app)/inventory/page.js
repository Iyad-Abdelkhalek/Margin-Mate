import Link from "next/link";
import { getInventory, getInventoryIntel } from "../../../lib/api";
import { createInventoryItem } from "../../../lib/actions";
import Dlg from "../../../components/Dlg";

export const dynamic = "force-dynamic";
export const metadata = { title: "Inventory" };

function money(v) {
  return v == null ? "—" : `$${Number(v).toFixed(2)}`;
}

export default async function Inventory({ searchParams }) {
  const inStock = searchParams?.all !== "1";
  const [{ data: items, error }, { data: intel }] = await Promise.all([
    getInventory(inStock ? "?in_stock=true" : ""),
    getInventoryIntel(),
  ]);

  return (
    <>
      <div className="page-head-row">
        <div className="page-head">
          <div className="eyebrow">Stock on hand</div>
          <h1 className="page-title">Inventory</h1>
        </div>
        <div className="head-actions">
          <Dlg label="+ Add item" title="Add inventory">
            <form action={createInventoryItem} className="form-grid">
              <label className="field wide"><span>Product name</span>
                <input className="input" name="product_name" required
                       placeholder="Pokémon Prismatic Evolutions ETB" /></label>
              <label className="field"><span>SKU</span>
                <input className="input" name="sku" /></label>
              <label className="field"><span>Category</span>
                <input className="input" name="category" placeholder="TCG" /></label>
              <label className="field"><span>Retailer</span>
                <input className="input" name="retailer" placeholder="Kmart" /></label>
              <label className="field"><span>Order number</span>
                <input className="input" name="order_number" /></label>
              <label className="field"><span>Quantity</span>
                <input className="input" name="quantity" type="number" min="0" defaultValue="1" /></label>
              <label className="field"><span>Cost each (AUD)</span>
                <input className="input" name="cost_price" type="number" step="0.01" min="0" /></label>
              <label className="field wide"><span>Expected sale price each</span>
                <input className="input" name="sale_price" type="number" step="0.01" min="0" /></label>
              <div className="form-foot">
                <button className="btn btn-primary" type="submit">Add to inventory</button>
              </div>
            </form>
          </Dlg>
        </div>
      </div>

      {intel && (
        <div className="kpis">
          <div className="kpi"><div className="kpi-val">{intel.valuation.units}</div><div className="kpi-lbl">Units on hand</div></div>
          <div className="kpi"><div className="kpi-val">{money(intel.valuation.cost_value)}</div><div className="kpi-lbl">Capital in stock</div></div>
          <div className="kpi good">
            <div className="kpi-val">{intel.valuation.retail_value > 0 ? money(intel.valuation.potential_profit) : "—"}</div>
            <div className="kpi-lbl">Potential profit</div>
          </div>
          <div className={`kpi ${intel.low_stock.length ? "attn" : ""}`}>
            <div className="kpi-val">{intel.low_stock.length}</div><div className="kpi-lbl">Low stock lines</div>
          </div>
        </div>
      )}

      <div className="filters">
        <Link className={`chip ${inStock ? "on" : ""}`} href="/inventory">In stock</Link>
        <Link className={`chip ${!inStock ? "on" : ""}`} href="/inventory?all=1">Everything</Link>
      </div>

      {error ? (
        <div className="banner">{error}</div>
      ) : items.length === 0 ? (
        <div className="card">
          <div className="empty">
            <strong>No stock yet</strong>
            Add your first item, or sell straight from a delivered order.
          </div>
        </div>
      ) : (
        <div className="card">
          {items.map((it) => (
            <Link href={`/inventory/${it.id}`} className="row row-click" key={it.id}>
              <div>
                <div className="row-merchant">{it.retailer || it.category || "—"}</div>
                <div className="row-order mono">{it.sku || `#${it.id}`}</div>
              </div>
              <div>
                <div className="row-item">{it.product_name}</div>
                <div className="row-sub">cost {money(it.cost_price)} · target {money(it.sale_price)}</div>
              </div>
              <div className="row-amt">{it.quantity} on hand</div>
              <span className={`pill ${it.quantity === 0 ? "ended" : it.quantity <= 3 ? "shipped" : "delivered"}`}>
                {it.quantity === 0 ? "out" : it.quantity <= 3 ? "low" : "stocked"}
              </span>
            </Link>
          ))}
        </div>
      )}
    </>
  );
}
