import { getSettings } from "../../../lib/api";
import {
  checkInboxNow,
  disconnectEmail,
  saveEmailSettings,
  saveKmartSettings,
} from "../../../lib/actions";

export const dynamic = "force-dynamic";
export const metadata = { title: "Settings" };

function Pill({ on, onText = "Connected", offText = "Not connected", offClass = "off" }) {
  return <span className={`pill ${on ? "connected" : offClass}`}>{on ? onText : offText}</span>;
}

export default async function Settings({ searchParams }) {
  const { data: s, error } = await getSettings();
  if (error) return <div className="banner">{error}</div>;

  const saved = searchParams?.saved;

  return (
    <>
      <div className="page-head">
        <div className="eyebrow">Your account</div>
        <h1 className="page-title">Settings</h1>
      </div>

      {saved && (
        <div className="banner ok">
          Saved{saved === "email" ? " — your inbox is connected. Orders will be read from it." : "."}
        </div>
      )}
      {!s.secret_store && (
        <div className="banner">
          Secure credential storage isn&rsquo;t configured on the server yet (MM_SECRET_KEY),
          so saving is disabled. This is expected in local dev without a secret key set.
        </div>
      )}

      <div className="detail-grid">
        {/* ── Email inbox ─────────────────────────────────────────── */}
        <div className="card">
          <div className="card-title">
            Email inbox <Pill on={s.email.configured} />
          </div>
          <p className="note" style={{ marginTop: 0 }}>
            Connect the inbox your order confirmations arrive in — Margin Mate reads those
            emails to auto-log orders, tracking and delivery, and nothing else. For Gmail,
            generate an{" "}
            <a href="https://myaccount.google.com/apppasswords" target="_blank" rel="noreferrer">
              app password
            </a>{" "}
            and paste it below (never your normal password).
          </p>
          <form action={saveEmailSettings} className="form-grid">
            <label className="field"><span>IMAP host</span>
              <input className="input" name="host" defaultValue={s.email.host}
                     placeholder="imap.gmail.com" /></label>
            <label className="field"><span>Port</span>
              <input className="input" name="port" type="number" defaultValue={s.email.port} /></label>
            <label className="field wide"><span>Email address</span>
              <input className="input" name="username" defaultValue={s.email.username}
                     placeholder="you@gmail.com" autoComplete="off" /></label>
            <label className="field"><span>App password</span>
              <input className="input" name="password" type="password" autoComplete="new-password"
                     placeholder={s.email.has_password ? "•••••••• saved — blank to keep" : "app password"} /></label>
            <label className="field"><span>Scan back (days)</span>
              <input className="input" name="scan_days_back" type="number" min="1" max="365"
                     defaultValue={s.email.scan_days_back} /></label>
            <div className="form-foot">
              {s.email.configured && (
                <>
                  <button className="btn btn-ghost btn-sm" type="submit" formAction={checkInboxNow}
                          title="Read new order emails right now">Check inbox now</button>
                  <button className="btn btn-danger btn-sm" type="submit" formAction={disconnectEmail}
                          title="Forget these credentials">Disconnect</button>
                </>
              )}
              <button className="btn btn-primary" type="submit">Save inbox</button>
            </div>
          </form>
        </div>

        {/* ── eBay ────────────────────────────────────────────────── */}
        <div className="card">
          <div className="card-title">
            eBay <Pill on={s.ebay.connected} />
          </div>
          <div className="kv"><span>Marketplace</span><b>{s.ebay.marketplace}</b></div>
          <p className="note">
            {s.ebay.connected
              ? "Your eBay account is connected — publish and end listings straight from the Listings page."
              : "Not linked yet. You can still draft, price, photograph and organise listings here; " +
                "one-click Publish to eBay unlocks once your seller account is connected."}
          </p>
        </div>

        {/* ── AI descriptions ─────────────────────────────────────── */}
        <div className="card">
          <div className="card-title">
            AI descriptions{" "}
            <Pill on={s.ai.available} onText="Included" offText="Unavailable" offClass="unavailable" />
          </div>
          <p className="note" style={{ marginTop: 0 }}>
            {s.ai.available
              ? `Draft an eBay description from any listing in one click — included with your plan, ` +
                `up to ${s.ai.daily_limit} a day. No API key of your own required.`
              : "AI descriptions are temporarily unavailable — check back soon."}
          </p>
        </div>

        {/* ── Kmart ───────────────────────────────────────────────── */}
        <div className="card">
          <div className="card-title">
            Kmart stock checks <Pill on={s.kmart.configured} onText="Set" offText="Optional" offClass="optional" />
          </div>
          <p className="note" style={{ marginTop: 0 }}>
            Optional. Add a Kmart account to check live in-store stock from the Toolbox.
          </p>
          <form action={saveKmartSettings} className="form-grid">
            <label className="field wide"><span>Kmart email</span>
              <input className="input" name="email" defaultValue={s.kmart.email} autoComplete="off" /></label>
            <label className="field wide"><span>Password</span>
              <input className="input" name="password" type="password" autoComplete="new-password"
                     placeholder={s.kmart.has_password ? "•••••••• saved — blank to keep" : "password"} /></label>
            <div className="form-foot">
              <button className="btn btn-primary" type="submit">Save Kmart login</button>
            </div>
          </form>
        </div>
      </div>
    </>
  );
}
