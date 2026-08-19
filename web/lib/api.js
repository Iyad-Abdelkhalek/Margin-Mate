// Server-side API client for the Margin Mate cloud API.
// The API key stays on the server (never shipped to the browser) — components that
// use these run as React Server Components, mutations via server actions.

const API_URL = process.env.API_URL || "http://127.0.0.1:8098";
const API_KEY = process.env.API_KEY || "dev-key";

// Single-user app: requests carry only the master key. Deliberately no
// X-User-Id — the API reads that as "unscoped", which turns per-user filtering
// into a no-op and grants owner rights (see cloud/auth.py, cloud/scoping.py).
// Leave MM_REQUIRE_USER unset, or the API will start rejecting these calls.
function authHeaders(extra = {}) {
  return { "X-API-Key": API_KEY, ...extra };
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
