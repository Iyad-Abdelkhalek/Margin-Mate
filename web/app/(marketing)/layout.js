import Link from "next/link";
import { currentSession } from "../../lib/session";

export const dynamic = "force-dynamic";

export default function MarketingLayout({ children }) {
  const signedIn = !!currentSession();
  return (
    <div className="mk">
      <header className="mk-top">
        <Link href="/" className="mk-brand">
          Margin<em>Mate</em>
        </Link>
        <nav className="mk-links">
          <a href="#features">Features</a>
          <a href="#how">How it works</a>
          <a href="#pricing">Pricing</a>
        </nav>
        {signedIn ? (
          <Link href="/dashboard" className="btn btn-primary mk-cta">Open your desk</Link>
        ) : (
          <Link href="/login" className="btn btn-primary mk-cta">Sign in</Link>
        )}
      </header>

      {children}

      <footer className="mk-foot">
        <div className="mk-foot-brand">Margin<em>Mate</em></div>
        <div className="mk-foot-line">The reseller&rsquo;s ledger. Built in Australia for Australian resellers.</div>
        <div className="mk-foot-fine">Every sale, every cent, every margin. © {new Date().getFullYear()} Margin Mate.</div>
      </footer>
    </div>
  );
}
