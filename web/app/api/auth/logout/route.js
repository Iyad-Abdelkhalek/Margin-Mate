import { NextResponse } from "next/server";
import { COOKIE_NAME } from "../../../../lib/session";

export const dynamic = "force-dynamic";

export async function GET(request) {
  const origin = process.env.APP_BASE_URL || new URL(request.url).origin;
  const res = NextResponse.redirect(`${origin}/`);
  res.cookies.delete(COOKIE_NAME);
  return res;
}
