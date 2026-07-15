import crypto from "crypto";
import { cookies } from "next/headers";

// HMAC-signed, tamper-proof session cookie — no external deps, no server-side
// session store. Payload is public-readable but cannot be forged without
// WEB_SESSION_SECRET (which lives only in the server env).
const SECRET = process.env.WEB_SESSION_SECRET || "dev-session-secret-change-me";
export const COOKIE_NAME = "mm_session";
export const COOKIE_MAXAGE = 60 * 60 * 24 * 30; // 30 days

function hmac(body) {
  return crypto.createHmac("sha256", SECRET).update(body).digest("base64url");
}

export function signSession(data) {
  const body = Buffer.from(
    JSON.stringify({ ...data, exp: Math.floor(Date.now() / 1000) + COOKIE_MAXAGE })
  ).toString("base64url");
  return `${body}.${hmac(body)}`;
}

export function verifySession(value) {
  if (!value || !value.includes(".")) return null;
  const [body, sig] = value.split(".");
  const expected = hmac(body);
  if (sig.length !== expected.length ||
      !crypto.timingSafeEqual(Buffer.from(sig), Buffer.from(expected))) return null;
  let data;
  try { data = JSON.parse(Buffer.from(body, "base64url").toString()); } catch { return null; }
  if (!data.exp || data.exp < Math.floor(Date.now() / 1000)) return null;
  return data; // { uid, whop, username, admin, exp }
}

/** The verified session for the current request, or null. Server-only. */
export function currentSession() {
  const v = cookies().get(COOKIE_NAME)?.value;
  return v ? verifySession(v) : null;
}
