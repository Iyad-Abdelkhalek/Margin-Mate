import Link from "next/link";
import Nav from "../../components/Nav";

export const metadata = {
  title: { default: "Desk", template: "%s — Margin Mate" },
};

export default function AppLayout({ children }) {
  return (
    <div className="shell">
      <aside className="sidebar">
        <Link href="/" className="brand">
          <span className="brand-name">Margin<em>Mate</em></span>
          <span className="brand-sub">Reseller Cloud</span>
        </Link>
        <Nav />
        <div className="sidebar-foot">
          Every sale, every cent,<br />every margin.
        </div>
      </aside>
      <main className="main">{children}</main>
      <Nav variant="tabbar" />
    </div>
  );
}
