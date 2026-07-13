// Server-side API client for the Margin Mate cloud API.
// The API key stays on the server (never shipped to the browser) — components that
// use these run as React Server Components.
const API_URL = process.env.API_URL || "http://127.0.0.1:8098";
const API_KEY = process.env.API_KEY || "dev-key";

async function api(path) {
  try {
    const res = await fetch(`${API_URL}${path}`, {
      headers: { "X-API-Key": API_KEY },
      cache: "no-store",
    });
    if (!res.ok) return { error: `API ${res.status}` };
    return { data: await res.json() };
  } catch (e) {
    return { error: `Cannot reach API at ${API_URL} — is it running?` };
  }
}

export const getOrders = (qs = "") => api(`/orders${qs}`);
export const getTracking = () => api(`/tracking`);
export const getListings = (qs = "") => api(`/listings${qs}`);
export const getSold = (q, marketplace = "EBAY_AU") =>
  api(`/research/sold?q=${encodeURIComponent(q)}&marketplace=${marketplace}&limit=12`);
