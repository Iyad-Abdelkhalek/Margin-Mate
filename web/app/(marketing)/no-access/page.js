import Link from "next/link";

export const metadata = { title: "No active plan" };

export default function NoAccess() {
  return (
    <main className="auth-wrap">
      <div className="auth-card">
        <div className="eyebrow">Almost there</div>
        <h1 className="auth-title">No active Margin Mate plan</h1>
        <p className="auth-sub">
          You&rsquo;re signed in with Whop, but we couldn&rsquo;t find an active Margin Mate
          subscription on your account. Grab a plan and you&rsquo;ll be straight in.
        </p>
        <Link href="/#pricing" className="btn btn-primary btn-lg btn-block">See plans</Link>
        <p className="auth-foot">
          Already subscribed? <a href="/api/auth/whop/login">Try signing in again →</a>
        </p>
      </div>
    </main>
  );
}
