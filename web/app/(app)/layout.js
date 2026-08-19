import Link from "next/link";
import { redirect } from "next/navigation";
import Nav from "../../components/Nav";
import { currentSession } from "../../lib/session";

export const dynamic = "force-dynamic";
export const metadata = {
  title: { default: "Desk", template: "%s — Margin Mate" },
};

export default function AppLayout({ children }) {
  // Auth gate: no valid session → sign in. In production only a verified Whop
  // membership mints a session, so this is the paywall.
  const session = currentSession();
  if (!session) redirect("/login");

  return (
    <div className="shell">
      <aside className="sidebar">
        <Link href="/" className="brand">
          <span className="brand-name">Margin<em>Mate</em></span>
          <span className="brand-sub">Reseller Cloud</span>
        </Link>
        <Nav />
        <div className="sidebar-foot">
          <Link href="/settings" className="whoami-settings">
            <svg viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="1.6"
                 strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
              <circle cx="10" cy="10" r="2.6" />
              <path d="M10 2.5v2M10 15.5v2M2.5 10h2M15.5 10h2M4.7 4.7l1.4 1.4M13.9 13.9l1.4 1.4M15.3 4.7l-1.4 1.4M6.1 13.9l-1.4 1.4" />
            </svg>
            Settings
          </Link>
          <div className="whoami">
            <span className="whoami-name">{session.username || "Signed in"}</span>
            <a href="/api/auth/logout" className="whoami-out">Sign out</a>
          </div>
        </div>
      </aside>
      <main className="main">{children}</main>
      <Nav variant="tabbar" />
    </div>
  );
}
