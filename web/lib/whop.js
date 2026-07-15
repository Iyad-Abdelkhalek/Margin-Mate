import crypto from "crypto";

// Whop OAuth 2.1 + PKCE, plus a company-key membership check for the access gate.
const BASE = "https://api.whop.com";

// Membership statuses that grant access (past_due keeps access during the
// dunning grace window; expired/canceled/unresolved do not).
const ACTIVE = new Set(["active", "trialing", "completed", "past_due"]);

export function pkce() {
  const verifier = crypto.randomBytes(48).toString("base64url");
  const challenge = crypto.createHash("sha256").update(verifier).digest("base64url");
  return { verifier, challenge };
}

export function authorizeUrl({ clientId, redirectUri, state, challenge, nonce,
                              scope = "openid profile email" }) {
  const p = new URLSearchParams({
    response_type: "code", client_id: clientId, redirect_uri: redirectUri,
    scope, state, code_challenge: challenge, code_challenge_method: "S256",
  });
  if (nonce) p.set("nonce", nonce);   // required by Whop's OIDC for the openid scope
  return `${BASE}/oauth/authorize?${p}`;
}

export async function exchangeCode({ code, clientId, clientSecret, redirectUri, verifier }) {
  const body = new URLSearchParams({
    grant_type: "authorization_code", code, redirect_uri: redirectUri,
    client_id: clientId, code_verifier: verifier,
  });
  if (clientSecret) body.set("client_secret", clientSecret);
  const r = await fetch(`${BASE}/oauth/token`, {
    method: "POST",
    headers: { "Content-Type": "application/x-www-form-urlencoded" },
    body, cache: "no-store",
  });
  if (!r.ok) {
    const detail = await r.text().catch(() => "");
    throw new Error(`token ${r.status}: ${detail.slice(0, 300)}`);
  }
  return r.json();
}

export async function userinfo(accessToken) {
  const r = await fetch(`${BASE}/oauth/userinfo`, {
    headers: { Authorization: `Bearer ${accessToken}` }, cache: "no-store",
  });
  if (!r.ok) {
    const detail = await r.text().catch(() => "");
    throw new Error(`userinfo ${r.status}: ${detail.slice(0, 300)}`);
  }
  return r.json(); // { sub, username, email, ... }
}

/** Does this Whop user hold an active membership to our access pass? */
export async function hasActiveMembership(whopUserId) {
  const key = process.env.WHOP_API_KEY;
  const pid = process.env.WHOP_ACCESS_PASS_ID;
  if (!key || !pid) return { active: false, status: null };
  const url = `${BASE}/v5/company/memberships?access_pass_id=${pid}` +
              `&user_id=${encodeURIComponent(whopUserId)}&per=20`;
  const r = await fetch(url, { headers: { Authorization: `Bearer ${key}` }, cache: "no-store" });
  if (!r.ok) return { active: false, status: null };
  const data = await r.json();
  const rows = (data.data || []).filter(
    (m) => !m.user || m.user === whopUserId || m.user_id === whopUserId);
  for (const m of rows) {
    if (m.valid === true || ACTIVE.has(m.status)) {
      return { active: true, status: m.status, plan_id: m.plan_id || m.plan || null };
    }
  }
  return { active: false, status: rows[0]?.status || null };
}
