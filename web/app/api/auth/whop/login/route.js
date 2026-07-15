import crypto from "crypto";
import { NextResponse } from "next/server";
import { authorizeUrl, pkce } from "../../../../../lib/whop";

export const dynamic = "force-dynamic";

export async function GET(request) {
  const origin = process.env.APP_BASE_URL || new URL(request.url).origin;
  const clientId = process.env.WHOP_OAUTH_CLIENT_ID;
  if (!clientId) {
    return NextResponse.redirect(`${origin}/login?error=not_configured`);
  }
  const redirectUri = `${origin}/api/auth/whop/callback`;
  const state = crypto.randomUUID();
  const nonce = crypto.randomUUID();
  const { verifier, challenge } = pkce();
  const secure = origin.startsWith("https");

  const res = NextResponse.redirect(
    authorizeUrl({ clientId, redirectUri, state, challenge, nonce }));
  const opts = { httpOnly: true, secure, sameSite: "lax", maxAge: 600, path: "/" };
  res.cookies.set("mm_oauth_state", state, opts);
  res.cookies.set("mm_oauth_verifier", verifier, opts);
  return res;
}
