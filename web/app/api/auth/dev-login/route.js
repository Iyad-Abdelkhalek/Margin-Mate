import { NextResponse } from "next/server";
import { syncUser } from "../../../../lib/api";
import { COOKIE_MAXAGE, COOKIE_NAME, signSession } from "../../../../lib/session";

// Local/testing only: sign in as the owner without the Whop OAuth round-trip.
// Guarded by ALLOW_DEV_LOGIN=1 — never set in production.
export const dynamic = "force-dynamic";

export async function GET(request) {
  const origin = process.env.APP_BASE_URL || new URL(request.url).origin;
  if (process.env.ALLOW_DEV_LOGIN !== "1") {
    return NextResponse.redirect(`${origin}/login?error=dev_disabled`);
  }
  const whopUserId = process.env.MM_ADMIN_WHOP_USER_ID || "dev_owner";
  const synced = await syncUser({
    whop_user_id: whopUserId, whop_username: "dev-owner", membership_status: "active",
  });
  const session = signSession({
    uid: synced.user_id, whop: whopUserId, username: "dev-owner", admin: synced.is_admin,
  });
  const res = NextResponse.redirect(`${origin}/dashboard`);
  res.cookies.set(COOKIE_NAME, session, {
    httpOnly: true, secure: origin.startsWith("https"), sameSite: "lax",
    maxAge: COOKIE_MAXAGE, path: "/",
  });
  return res;
}
