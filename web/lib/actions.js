"use server";
// Server actions — every mutation the UI can perform, executed server-side so the
// API key never reaches the browser. Numbers arrive as form strings; _num/_int
// coerce them ("" -> undefined so PATCHes stay partial).
import { revalidatePath } from "next/cache";
import { redirect } from "next/navigation";

import { apiSend } from "./api";

const _s = (fd, k) => {
  const v = fd.get(k);
  return v == null || v === "" ? undefined : String(v).trim() || undefined;
};
const _num = (fd, k) => {
  const v = fd.get(k);
  return v == null || v === "" ? undefined : Number(v);
};
const _int = (fd, k) => {
  const v = _num(fd, k);
  return v === undefined ? undefined : Math.trunc(v);
};
// Textarea of one URL per line -> array (undefined when the field wasn't sent).
const _lines = (fd, k) => {
  const v = fd.get(k);
  if (v == null) return undefined;
  return String(v).split(/\r?\n/).map((s) => s.trim()).filter(Boolean);
};
// Textarea of "Key: Value" lines -> item-specifics object (undefined when blank).
const _aspects = (fd, k) => {
  const v = fd.get(k);
  if (v == null) return undefined;
  const out = {};
  for (const line of String(v).split(/\r?\n/)) {
    const i = line.indexOf(":");
    if (i > 0) {
      const key = line.slice(0, i).trim();
      const val = line.slice(i + 1).trim();
      if (key && val) out[key] = val;
    }
  }
  return Object.keys(out).length ? out : {};
};

function _refresh(...paths) {
  for (const p of paths) revalidatePath(p);
}

/* ── Orders ─────────────────────────────────────────── */

export async function createOrder(fd) {
  await apiSend("/orders", "POST", {
    merchant: _s(fd, "merchant") || "Other",
    order_number: _s(fd, "order_number"),
    status: _s(fd, "status") || "confirmed",
    amount: _num(fd, "amount"),
    order_date: _s(fd, "order_date"),
    quantity: _int(fd, "quantity"),
    items: _s(fd, "item_name")
      ? [{ name: _s(fd, "item_name"), quantity: _int(fd, "quantity") || 1 }]
      : [],
  });
  _refresh("/orders", "/dashboard");
  redirect("/orders");
}

export async function updateOrder(id, fd) {
  await apiSend(`/orders/${id}`, "PATCH", {
    status: _s(fd, "status"),
    amount: _num(fd, "amount"),
    tracking_number: _s(fd, "tracking_number"),
    carrier: _s(fd, "carrier"),
    estimated_delivery: _s(fd, "estimated_delivery"),
  });
  _refresh("/orders", `/orders/${id}`, "/dashboard");
  redirect(`/orders/${id}`);
}

export async function deleteOrder(id) {
  await apiSend(`/orders/${id}`, "DELETE");
  _refresh("/orders", "/dashboard");
  redirect("/orders");
}

export async function refreshTracking() {
  await apiSend("/jobs/tracking", "POST");
  _refresh("/dashboard", "/orders", "/parcels");
}

export async function checkInbox() {
  await apiSend("/jobs/email", "POST");
  _refresh("/dashboard", "/orders", "/parcels");
}

export async function duplicateOrder(id) {
  const src = await apiSend(`/orders/${id}`, "GET");
  const copy = await apiSend("/orders", "POST", {
    merchant: src.merchant || "Other",
    order_number: src.order_number ? `${src.order_number}-copy` : undefined,
    status: "confirmed",
    amount: src.amount,
    order_date: src.order_date,
    quantity: src.quantity,
    items: (src.items || []).map(({ name, sku, quantity, unit_price }) => ({ name, sku, quantity, unit_price })),
  });
  _refresh("/orders", "/dashboard");
  redirect(`/orders/${copy.id}`);
}

/* ── Preorders ──────────────────────────────────────── */

export async function createPreorder(fd) {
  await apiSend("/preorders", "POST", {
    product_name: _s(fd, "product_name") || "(unnamed)",
    supplier: _s(fd, "supplier"),
    order_number: _s(fd, "order_number"),
    quantity: _int(fd, "quantity") ?? 1,
    unit_cost: _num(fd, "unit_cost") ?? 0,
    amount_paid: _num(fd, "amount_paid") ?? 0,
    expected_date: _s(fd, "expected_date"),
    notes: _s(fd, "notes"),
  });
  _refresh("/preorders");
  redirect("/preorders");
}

export async function arrivePreorder(id) {
  await apiSend(`/preorders/${id}/arrive`, "POST");
  _refresh("/preorders", "/inventory", "/analytics");
}

export async function deletePreorder(id) {
  await apiSend(`/preorders/${id}`, "DELETE");
  _refresh("/preorders");
}

/* ── Inventory + sell flow ──────────────────────────── */

export async function createInventoryItem(fd) {
  await apiSend("/inventory", "POST", {
    product_name: _s(fd, "product_name") || "(unnamed)",
    sku: _s(fd, "sku"),
    category: _s(fd, "category"),
    retailer: _s(fd, "retailer"),
    order_number: _s(fd, "order_number"),
    quantity: _int(fd, "quantity") ?? 0,
    cost_price: _num(fd, "cost_price") ?? 0,
    sale_price: _num(fd, "sale_price"),
    notes: _s(fd, "notes"),
  });
  _refresh("/inventory", "/analytics");
  redirect("/inventory");
}

export async function updateInventoryItem(id, fd) {
  await apiSend(`/inventory/${id}`, "PATCH", {
    product_name: _s(fd, "product_name"),
    sku: _s(fd, "sku"),
    category: _s(fd, "category"),
    retailer: _s(fd, "retailer"),
    quantity: _int(fd, "quantity"),
    cost_price: _num(fd, "cost_price"),
    sale_price: _num(fd, "sale_price"),
    notes: _s(fd, "notes"),
  });
  _refresh("/inventory", `/inventory/${id}`, "/analytics");
  redirect(`/inventory/${id}`);
}

export async function deleteInventoryItem(id) {
  await apiSend(`/inventory/${id}`, "DELETE");
  _refresh("/inventory", "/analytics");
  redirect("/inventory");
}

export async function sellInventoryItem(id, fd) {
  await apiSend(`/inventory/${id}/sell`, "POST", {
    quantity_sold: _int(fd, "quantity_sold") ?? 1,
    sale_price: _num(fd, "sale_price") ?? 0,
    sale_date: _s(fd, "sale_date"),
    platform: _s(fd, "platform"),
    order_ref: _s(fd, "order_ref"),
    shipping_cost: _num(fd, "shipping_cost") ?? 0,
    notes: _s(fd, "notes"),
    presale: fd.get("presale") === "on",
  });
  _refresh("/inventory", `/inventory/${id}`, "/sales", "/analytics", "/reports");
  redirect("/sales");
}

export async function fulfillSale(id) {
  await apiSend(`/sales/${id}/fulfill`, "POST");
  _refresh("/sales", "/inventory", "/preorders", "/analytics", "/reports");
}

/* ── Sales ──────────────────────────────────────────── */

export async function createSale(fd) {
  await apiSend("/sales", "POST", {
    product_name: _s(fd, "product_name") || "(unnamed)",
    quantity_sold: _int(fd, "quantity_sold") ?? 1,
    sale_price: _num(fd, "sale_price") ?? 0,
    cost_price: _num(fd, "cost_price") ?? 0,
    sale_date: _s(fd, "sale_date"),
    platform: _s(fd, "platform"),
    order_ref: _s(fd, "order_ref"),
    shipping_cost: _num(fd, "shipping_cost") ?? 0,
    notes: _s(fd, "notes"),
  });
  _refresh("/sales", "/analytics", "/reports");
  redirect("/sales");
}

export async function deleteSale(id) {
  await apiSend(`/sales/${id}`, "DELETE");
  _refresh("/sales", "/inventory", "/analytics", "/reports");
}

/* ── Expenses ───────────────────────────────────────── */

export async function createExpense(fd) {
  await apiSend("/expenses", "POST", {
    description: _s(fd, "description") || "(no description)",
    amount: _num(fd, "amount") ?? 0,
    category: _s(fd, "category") || "Other",
    expense_date: _s(fd, "expense_date"),
    notes: _s(fd, "notes"),
  });
  _refresh("/expenses", "/reports");
  redirect("/expenses");
}

export async function updateExpense(id, fd) {
  await apiSend(`/expenses/${id}`, "PATCH", {
    description: _s(fd, "description"),
    amount: _num(fd, "amount"),
    category: _s(fd, "category"),
    expense_date: _s(fd, "expense_date"),
  });
  _refresh("/expenses", "/reports");
  redirect("/expenses");
}

export async function deleteExpense(id) {
  await apiSend(`/expenses/${id}`, "DELETE");
  _refresh("/expenses", "/reports");
}

/* ── eBay listings ──────────────────────────────────── */

export async function createListing(fd) {
  const { id } = await apiSend("/listings", "POST", {
    sku: _s(fd, "sku"),
    title: _s(fd, "title"),
    price: _num(fd, "price"),
    quantity: _int(fd, "quantity"),
    condition: _s(fd, "condition"),
    marketplace: _s(fd, "marketplace") || "EBAY_AU",
    category_id: _s(fd, "category_id"),
    description: _s(fd, "description"),
    image_urls: _lines(fd, "image_urls"),
    aspects: _aspects(fd, "aspects"),
    status: _s(fd, "status") || "draft",
  });
  _refresh("/listings");
  redirect(`/listings/${id}`);
}

export async function updateListing(id, fd) {
  await apiSend(`/listings/${id}`, "PATCH", {
    sku: _s(fd, "sku"),
    title: _s(fd, "title"),
    price: _num(fd, "price"),
    quantity: _int(fd, "quantity"),
    condition: _s(fd, "condition"),
    marketplace: _s(fd, "marketplace"),
    category_id: _s(fd, "category_id"),
    description: _s(fd, "description"),
    image_urls: _lines(fd, "image_urls"),
    aspects: _aspects(fd, "aspects"),
    status: _s(fd, "status"),
  });
  _refresh("/listings", `/listings/${id}`);
  redirect(`/listings/${id}`);
}

export async function deleteListing(id) {
  await apiSend(`/listings/${id}`, "DELETE");
  _refresh("/listings");
  redirect("/listings");
}

export async function generateDescription(id) {
  await apiSend(`/listings/${id}/generate-description`, "POST");
  _refresh(`/listings/${id}`);
}

export async function publishListing(id) {
  await apiSend(`/listings/${id}/publish`, "POST");
  _refresh("/listings", `/listings/${id}`);
}

export async function endListing(id) {
  await apiSend(`/listings/${id}/end`, "POST");
  _refresh("/listings", `/listings/${id}`);
}

/* ── Settings ───────────────────────────────────────── */

export async function saveEmailSettings(fd) {
  await apiSend("/settings", "PUT", {
    email: {
      host: _s(fd, "host") || "imap.gmail.com",
      port: _int(fd, "port") || 993,
      username: _s(fd, "username") || "",
      password: fd.get("password") ?? "",   // "" or the mask => server keeps existing
      scan_days_back: _int(fd, "scan_days_back") || 30,
    },
  });
  _refresh("/settings");
  redirect("/settings?saved=email");
}

export async function disconnectEmail() {
  await apiSend("/settings/email", "DELETE");
  _refresh("/settings");
  redirect("/settings");
}

export async function saveKmartSettings(fd) {
  await apiSend("/settings", "PUT", {
    kmart: {
      email: _s(fd, "email") || "",
      password: fd.get("password") ?? "",
    },
  });
  _refresh("/settings");
  redirect("/settings?saved=kmart");
}

export async function checkInboxNow() {
  await apiSend("/jobs/email", "POST");
  _refresh("/orders", "/settings");
  redirect("/orders");
}
