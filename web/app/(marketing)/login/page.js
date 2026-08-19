import Link from "next/link";

export const metadata = { title: "Sign in" };

const ERRORS = {
  state: "Your sign-in session expired. Please try again.",
  nocode: "Whop didn't return an authorization code — usually a redirect-URI mismatch. Please try again.",
  oauth: "We couldn't complete sign-in with Whop. Please try again.",
  whop: "Whop reported an error during sign-in.",
  not_configured: "Sign-in isn't switched on yet — the Whop connection is being finalised.",
  dev_disabled: "Developer login is disabled.",
};

export default function Login({ searchParams }) {
  const base = ERRORS[searchParams?.error];
  const err = base && searchParams?.detail ? `${base} (${searchParams.detail})` : base;
  const devLogin = process.env.ALLOW_DEV_LOGIN === "1";

  return (
    <main className="auth-wrap">
      <div className="auth-card">
        <div className="brand-name" style={{ fontSize: "1.6rem", marginBottom: 6 }}>
          Margin<em>Mate</em>
        </div>
        <div className="eyebrow">Welcome back</div>
        <h1 className="auth-title">Sign in to your desk</h1>
        <p className="auth-sub">
          Margin Mate uses your Whop account — the same login you used to subscribe.
          No new password to remember.
        </p>

        {err && <div className="banner" style={{ marginBottom: 18 }}>{err}</div>}

        <a href="/api/auth/whop/login" className="btn btn-primary btn-lg btn-block">
          Continue with Whop
        </a>

        {devLogin && (
          <a href="/api/auth/dev-login" className="btn btn-ghost btn-block" style={{ marginTop: 10 }}>
            Dev login (owner)
          </a>
        )}

        <p className="auth-foot">
          No subscription yet? <Link href="/#pricing">See plans →</Link>
        </p>
      </div>
    </main>
  );
}
