import { cookies } from "next/headers";
import { NextResponse } from "next/server";
import { syncUser } from "../../../../../lib/api";
import { COOKIE_MAXAGE, COOKIE_NAME, signSession } from "../../../../../lib/session";
import { exchangeCode, hasActiveMembership, userinfo } from "../../../../../lib/whop";

export const dynamic = "force-dynamic";

export async function GET(request) {
  const url = new URL(request.url);
  const origin = process.env.APP_BASE_URL || url.origin;
  const code = url.searchParams.get("code");
  const state = url.searchParams.get("state");
  const whopError = url.searchParams.get("error");
  const whopErrorDesc = url.searchParams.get("error_description");

  const jar = cookies();
  const savedState = jar.get("mm_oauth_state")?.value;
  const verifier = jar.get("mm_oauth_verifier")?.value;

  // Diagnostic: surfaced to the dev server log so we can see exactly what Whop sent.
  console.log("[whop callback]", JSON.stringify({
    hasCode: !!code, hasState: !!state, hasSavedState: !!savedState,
    stateMatches: !!state && state === savedState,
    whopError, whopErrorDesc,
  }));

  if (whopError) {
    return NextResponse.redirect(
      `${origin}/login?error=whop&detail=${encodeURIComponent(whopErrorDesc || whopError)}`);
  }
  if (!code) {
    return NextResponse.redirect(`${origin}/login?error=nocode`);
  }
  if (!state || !savedState || state !== savedState) {
    return NextResponse.redirect(`${origin}/login?error=state`);
  }

  try {
    const tokens = await exchangeCode({
      code,
      clientId: process.env.WHOP_OAUTH_CLIENT_ID,
      clientSecret: process.env.WHOP_OAUTH_CLIENT_SECRET,
      redirectUri: `${origin}/api/auth/whop/callback`,
      verifier,
    });
    const info = await userinfo(tokens.access_token);
    const whopUserId = info.sub;

    const membership = await hasActiveMembership(whopUserId);
    // The owner always has access (so you can never lock yourself out). During
    // pre-launch testing, SKIP_MEMBERSHIP_CHECK=1 lets any Whop login in — never
    // set that in production.
    const isOwner = process.env.MM_ADMIN_WHOP_USER_ID &&
                    whopUserId === process.env.MM_ADMIN_WHOP_USER_ID;
    const bypass = process.env.SKIP_MEMBERSHIP_CHECK === "1";
    if (!membership.active && !isOwner && !bypass) {
      return NextResponse.redirect(`${origin}/no-access`);
    }

    const synced = await syncUser({
      whop_user_id: whopUserId,
      whop_username: info.username,
      email: info.email,
      membership_status: membership.status,
      plan_id: membership.plan_id,
    });

    const session = signSession({
      uid: synced.user_id, whop: whopUserId,
      username: info.username || info.email, admin: synced.is_admin,
    });
    const res = NextResponse.redirect(`${origin}/dashboard`);
    res.cookies.set(COOKIE_NAME, session, {
      httpOnly: true, secure: origin.startsWith("https"), sameSite: "lax",
      maxAge: COOKIE_MAXAGE, path: "/",
    });
    res.cookies.delete("mm_oauth_state");
    res.cookies.delete("mm_oauth_verifier");
    return res;
  } catch (e) {
    console.error("[whop callback error]", e?.message || e);
    return NextResponse.redirect(
      `${origin}/login?error=oauth&detail=${encodeURIComponent((e?.message || "").slice(0, 200))}`);
  }
}
