// Streams the API's accountant-ready CSV to the browser; the API key stays here.
import { apiRaw } from "../../../../lib/api";

export const dynamic = "force-dynamic";

export async function GET(request) {
  const { searchParams } = new URL(request.url);
  const qs = searchParams.toString();
  const res = await apiRaw(`/reports/tax.csv${qs ? `?${qs}` : ""}`);
  if (!res.ok) return new Response("Report unavailable", { status: 502 });
  return new Response(res.body, {
    headers: {
      "Content-Type": "text/csv",
      "Content-Disposition": res.headers.get("content-disposition") || "attachment; filename=\"tax-report.csv\"",
    },
  });
}
