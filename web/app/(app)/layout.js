import Link from "next/link";
import Nav from "../../components/Nav";

export const dynamic = "force-dynamic";
export const metadata = {
  title: { default: "Desk", template: "%s — Margin Mate" },
};

// Single-user personal app, meant to run on localhost. There is no sign-in:
// see README.md — do not expose this to the internet without adding auth first.
export default function AppLayout({ children }) {
  return (
    <div className="shell">
      <aside className="sidebar">
        <Link href="/dashboard" className="brand">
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
        </div>
      </aside>
      <main className="main">{children}</main>
      <Nav variant="tabbar" />
    </div>
  );
}
