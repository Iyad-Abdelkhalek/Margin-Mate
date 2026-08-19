// Server-side API client for the Margin Mate cloud API.
// The API key stays on the server (never shipped to the browser) — components that
// use these run as React Server Components, mutations via server actions.
import { currentSession } from "./session";

const API_URL = process.env.API_URL || "http://127.0.0.1:8098";
const API_KEY = process.env.API_KEY || "dev-key";

// Every request carries the master key AND the acting user's id, read from the
// verified session cookie. The browser never sees the key and can't forge the
// user id (it can't reach this API directly), so the cloud trusts X-User-Id.
function authHeaders(extra = {}) {
  const h = { "X-API-Key": API_KEY, ...extra };
  const s = currentSession();
  if (s?.uid != null) h["X-User-Id"] = String(s.uid);
  return h;
}

async function api(path) {
  try {
    const res = await fetch(`${API_URL}${path}`, { headers: authHeaders(), cache: "no-store" });
    if (!res.ok) return { error: `API ${res.status}` };
    return { data: await res.json() };
  } catch (e) {
    return { error: `Cannot reach API at ${API_URL} — is it running?` };
  }
}

/** Mutating call. Throws with the API's error detail so server actions surface it. */
export async function apiSend(path, method, body) {
  const res = await fetch(`${API_URL}${path}`, {
    method,
    headers: authHeaders({ "Content-Type": "application/json" }),
    body: body === undefined ? undefined : JSON.stringify(body),
    cache: "no-store",
  });
  if (!res.ok) {
    let detail = `API ${res.status}`;
    try {
      const j = await res.json();
      if (j.detail) detail = typeof j.detail === "string" ? j.detail : JSON.stringify(j.detail);
    } catch {}
    throw new Error(detail);
  }
  return res.json();
}

/** Raw fetch for pass-through responses (e.g. CSV downloads). */
export function apiRaw(path) {
  return fetch(`${API_URL}${path}`, { headers: authHeaders(), cache: "no-store" });
}

/** Upsert the Whop user in the cloud after login (uses the master key only, no
    session yet). Returns { user_id, is_admin, adopted }. */
export async function syncUser(payload) {
  const res = await fetch(`${API_URL}/auth/sync`, {
    method: "POST",
    headers: { "X-API-Key": API_KEY, "Content-Type": "application/json" },
    body: JSON.stringify(payload),
    cache: "no-store",
  });
  if (!res.ok) throw new Error(`auth/sync failed (${res.status})`);
  return res.json();
}

export const getOrders = (qs = "") => api(`/orders${qs}`);
export const getOrder = (id) => api(`/orders/${id}`);
export const getTracking = () => api(`/tracking`);
export const getListings = (qs = "") => api(`/listings${qs}`);
export const getListing = (id) => api(`/listings/${id}`);
export const getSold = (q, marketplace = "EBAY_AU") =>
  api(`/research/sold?q=${encodeURIComponent(q)}&marketplace=${marketplace}&limit=12`);

export const getPreorders = (qs = "") => api(`/preorders${qs}`);
export const getSummary = (month) => api(`/reports/summary${month ? `?month=${month}` : ""}`);
export const getKmartStock = (sku, region = "National") =>
  api(`/utilities/kmart-stock?sku=${encodeURIComponent(sku)}&region=${encodeURIComponent(region)}`);
export const getInventory = (qs = "") => api(`/inventory${qs}`);
export const getInventoryItem = (id) => api(`/inventory/${id}`);
export const getSales = (qs = "") => api(`/sales${qs}`);
export const getExpenses = (qs = "") => api(`/expenses${qs}`);
export const getTaxReport = (qs = "") => api(`/reports/tax${qs}`);
export const getFinancialYears = () => api(`/reports/financial-years`);
export const getProfitAnalytics = (qs = "") => api(`/analytics/profit${qs}`);
export const getInventoryIntel = (qs = "") => api(`/analytics/inventory${qs}`);
export const getSettings = () => api(`/settings`);
