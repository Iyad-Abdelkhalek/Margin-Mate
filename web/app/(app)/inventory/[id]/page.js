import Link from "next/link";
import { notFound } from "next/navigation";
import { getInventoryItem } from "../../../../lib/api";
import { deleteInventoryItem, sellInventoryItem, updateInventoryItem } from "../../../../lib/actions";

export const dynamic = "force-dynamic";
export const metadata = { title: "Inventory item" };

function money(v) {
  return v == null ? "—" : `$${Number(v).toFixed(2)}`;
}

export default async function InventoryDetail({ params }) {
  const { data: it, error } = await getInventoryItem(params.id);
  if (error) {
    if (error === "API 404") notFound();
    return <div className="banner">{error}</div>;
  }
  const suggestedTotal = it.sale_price != null ? (it.sale_price * Math.min(it.quantity || 1, 1)).toFixed(2) : "";

  return (
    <>
      <div className="page-head-row">
        <div className="page-head">
          <div className="eyebrow"><Link href="/inventory">Inventory</Link> / {it.sku || `#${it.id}`}</div>
          <h1 className="page-title">{it.product_name}</h1>
        </div>
        <form action={deleteInventoryItem.bind(null, it.id)}>
          <button className="btn btn-danger btn-sm" type="submit">Delete item</button>
        </form>
      </div>

      <div className="kpis">
        <div className="kpi"><div className="kpi-val">{it.quantity}</div><div className="kpi-lbl">On hand</div></div>
        <div className="kpi"><div className="kpi-val">{money(it.cost_price)}</div><div className="kpi-lbl">Cost each</div></div>
        <div className="kpi"><div className="kpi-val">{money(it.sale_price)}</div><div className="kpi-lbl">Target each</div></div>
        <div className="kpi good">
          <div className="kpi-val">{it.sale_price != null ? money((it.sale_price - (it.cost_price || 0)) * (it.quantity || 0)) : "—"}</div>
          <div className="kpi-lbl">Potential profit</div>
        </div>
      </div>

      <div className="detail-grid">
        <div className="card">
          <div className="card-title">Sell from stock</div>
          <form action={sellInventoryItem.bind(null, it.id)} className="form-grid">
            <label className="field"><span>Quantity</span>
              <input className="input" name="quantity_sold" type="number" min="1"
                     defaultValue="1" required /></label>
            <label className="field"><span>Total received (AUD)</span>
              <input className="input" name="sale_price" type="number" step="0.01" min="0"
                     defaultValue={suggestedTotal} required /></label>
            <label className="field"><span>Platform</span>
              <select className="select" name="platform" defaultValue="eBay">
                {["eBay", "Facebook", "Gumtree", "In person", "Other"].map((p) => (
                  <option key={p} value={p}>{p}</option>
                ))}
              </select></label>
            <label className="field"><span>Sale date</span>
              <input className="input" name="sale_date" type="date" /></label>
            <label className="field"><span>Postage cost</span>
              <input className="input" name="shipping_cost" type="number" step="0.01" min="0" /></label>
            <label className="field"><span>Order ref</span>
              <input className="input" name="order_ref" /></label>
            <label className="field wide" style={{ flexDirection: "row", alignItems: "center", gap: 8 }}>
              <input type="checkbox" name="presale" />
              <span style={{ textTransform: "none", letterSpacing: 0, fontSize: "0.85rem" }}>
                Pre-sale — sold before stock arrives; fulfil later from the Sales page
              </span>
            </label>
            <div className="form-foot">
              <Link className="btn btn-ghost btn-sm" href={`/research?q=${encodeURIComponent(it.product_name || "")}`}>
                Check sold prices
              </Link>
              <button className="btn btn-primary" type="submit">Record sale</button>
            </div>
          </form>
        </div>

        <div className="card">
          <div className="card-title">Edit item</div>
          <form action={updateInventoryItem.bind(null, it.id)} className="form-grid">
            <label className="field wide"><span>Product name</span>
              <input className="input" name="product_name" defaultValue={it.product_name || ""} /></label>
            <label className="field"><span>SKU</span>
              <input className="input" name="sku" defaultValue={it.sku || ""} /></label>
            <label className="field"><span>Category</span>
              <input className="input" name="category" defaultValue={it.category || ""} /></label>
            <label className="field"><span>Quantity</span>
              <input className="input" name="quantity" type="number" min="0" defaultValue={it.quantity ?? 0} /></label>
            <label className="field"><span>Retailer</span>
              <input className="input" name="retailer" defaultValue={it.retailer || ""} /></label>
            <label className="field"><span>Cost each</span>
              <input className="input" name="cost_price" type="number" step="0.01" min="0"
                     defaultValue={it.cost_price ?? ""} /></label>
            <label className="field"><span>Target each</span>
              <input className="input" name="sale_price" type="number" step="0.01" min="0"
                     defaultValue={it.sale_price ?? ""} /></label>
            <div className="form-foot">
              <button className="btn btn-primary" type="submit">Save changes</button>
            </div>
          </form>
        </div>
      </div>
    </>
  );
}
