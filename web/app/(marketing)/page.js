import Link from "next/link";

export const metadata = {
  title: { absolute: "Margin Mate — Know your margin on every sale" },
};

/* ── Pricing: edit these two numbers and everything below updates. ── */
const PRICE_MONTHLY = 19;
const PRICE_ANNUAL = 190; // two months free

const FEATURES = [
  {
    t: "Your inbox becomes your ledger",
    d: "Forward order confirmations from Amazon, Kmart, Target, Big W and JB Hi-Fi. Every order appears on your desk — item, price, order number — with zero typing.",
    ico: "✉",
  },
  {
    t: "Parcels track themselves",
    d: "GoPeople, Couriers Please, Shippit and more, polled automatically. One glance tells you what's in transit, what's landed, and what's gone quiet.",
    ico: "◈",
  },
  {
    t: "List to eBay in one click",
    d: "Turn a delivered order into a live eBay listing — title, category and item specifics suggested for you.",
    ico: "⚡",
  },
  {
    t: "Real sold prices, not asking prices",
    d: "Check what an item actually sold for on eBay before you buy or price it. Average, median and range in seconds.",
    ico: "◔",
  },
  {
    t: "Tax time, already done",
    d: "Financial-year reports with cost, revenue, and profit — ready for your accountant instead of a shoebox of receipts.",
    ico: "§",
  },
  {
    t: "Know your true margin",
    d: "Fees, postage and cost price accounted for on every sale. Profit analytics show which lines actually make you money.",
    ico: "✦",
  },
];

const TICKER = [
  "AMAZON ORDER PARSED",
  "KMART PARCEL TRACKED",
  "EBAY LISTING PUBLISHED",
  "SOLD COMPS CHECKED",
  "TARGET ORDER PARSED",
  "MARGIN CALCULATED",
  "BIG W ORDER PARSED",
  "TAX REPORT READY",
  "JB HI-FI ORDER PARSED",
  "COURIER STATUS UPDATED",
];

function MockDesk() {
  return (
    <div className="hero-mock" aria-hidden="true">
      <div className="mock-card mock-back" />
      <div className="mock-card">
        <div className="mock-head">
          <span className="mock-brand">Margin<em>Mate</em></span>
          <span className="mock-dot-row"><i /><i /><i /></span>
        </div>
        <div className="mock-kpis">
          <div><b>84</b><span>Orders</span></div>
          <div><b className="mock-green">$1,214</b><span>Profit</span></div>
          <div><b>63%</b><span>Margin</span></div>
        </div>
        <div className="mock-rows">
          <div className="mock-row">
            <span className="mock-m">Kmart</span>
            <span className="mock-i">Pokémon TCG Booster Bundle</span>
            <span className="mock-pill shipped">shipped</span>
          </div>
          <div className="mock-row">
            <span className="mock-m">Target</span>
            <span className="mock-i">LEGO Botanical Orchid</span>
            <span className="mock-pill delivered">delivered</span>
          </div>
          <div className="mock-row">
            <span className="mock-m">Amazon</span>
            <span className="mock-i">Elite Trainer Box — Prismatic</span>
            <span className="mock-pill listed">listed $89</span>
          </div>
        </div>
      </div>
    </div>
  );
}

export default function Landing() {
  return (
    <main className="mk-main">
      {/* ── Hero ─────────────────────────────────────── */}
      <section className="hero">
        <div className="hero-copy">
          <div className="eyebrow rise" style={{ animationDelay: "0ms" }}>The reseller&rsquo;s ledger</div>
          <h1 className="hero-title rise" style={{ animationDelay: "80ms" }}>
            Know your margin on <em>every</em> sale.
          </h1>
          <p className="hero-sub rise" style={{ animationDelay: "160ms" }}>
            Margin Mate reads your order emails, tracks every parcel, checks real eBay
            sold prices, and hands you tax-ready numbers — so you spend your time
            finding deals, not filling spreadsheets.
          </p>
          <div className="hero-ctas rise" style={{ animationDelay: "240ms" }}>
            <a href="#pricing" className="btn btn-primary btn-lg">Start reselling smarter</a>
            <Link href="/dashboard" className="btn btn-ghost btn-lg">See it work →</Link>
          </div>
          <div className="hero-proof rise" style={{ animationDelay: "320ms" }}>
            <span className="mono">Amazon · Kmart · Target · Big W · JB Hi-Fi · eBay</span>
          </div>
        </div>
        <MockDesk />
      </section>

      {/* ── Ticker ───────────────────────────────────── */}
      <div className="ticker" aria-hidden="true">
        <div className="ticker-track">
          {[...TICKER, ...TICKER].map((t, i) => (
            <span key={i}>{t} <em>✓</em></span>
          ))}
        </div>
      </div>

      {/* ── Features ─────────────────────────────────── */}
      <section className="mk-section" id="features">
        <div className="eyebrow">What it does</div>
        <h2 className="mk-h2">Buying is the fun part.<br /><em>Everything after is Margin Mate.</em></h2>
        <div className="feat-grid">
          {FEATURES.map((f, i) => (
            <div className="feat" key={f.t} style={{ animationDelay: `${i * 60}ms` }}>
              <div className="feat-ico">{f.ico}</div>
              <h3>{f.t}</h3>
              <p>{f.d}</p>
            </div>
          ))}
        </div>
      </section>

      {/* ── How it works ─────────────────────────────── */}
      <section className="mk-section mk-how" id="how">
        <div className="eyebrow">How it works</div>
        <h2 className="mk-h2">Three steps. Then it runs itself.</h2>
        <ol className="how-steps">
          <li>
            <span className="how-n">01</span>
            <div>
              <h3>Connect your inbox</h3>
              <p>Point your order-confirmation emails at Margin Mate. That&rsquo;s the whole setup.</p>
            </div>
          </li>
          <li>
            <span className="how-n">02</span>
            <div>
              <h3>Your desk fills itself</h3>
              <p>Orders appear with items and prices, couriers get polled, and statuses update while you sleep.</p>
            </div>
          </li>
          <li>
            <span className="how-n">03</span>
            <div>
              <h3>Sell on the numbers</h3>
              <p>Check sold comps, list to eBay in a click, and watch profit — not guesses — land in your reports.</p>
            </div>
          </li>
        </ol>
      </section>

      {/* ── Pricing ──────────────────────────────────── */}
      <section className="mk-section" id="pricing">
        <div className="eyebrow">Pricing</div>
        <h2 className="mk-h2">One plan. Everything in it.</h2>
        <p className="mk-lede">No free tier, no feature gates, no per-order fees. If it makes you money, it&rsquo;s included.</p>

        <div className="price-cards">
          <div className="price-card">
            <div className="price-name">Monthly</div>
            <div className="price-amt"><span className="price-cur">$</span>{PRICE_MONTHLY}<span className="price-per">/month AUD</span></div>
            <ul className="price-list">
              <li>Unlimited orders &amp; parcels</li>
              <li>All merchant email parsers</li>
              <li>Automatic courier tracking</li>
              <li>eBay listing &amp; sold comps</li>
              <li>Tax &amp; profit reports</li>
            </ul>
            <a href="#pricing" className="btn btn-ghost btn-block">Get started</a>
          </div>
          <div className="price-card price-hot">
            <div className="price-flag">Two months free</div>
            <div className="price-name">Annual</div>
            <div className="price-amt"><span className="price-cur">$</span>{PRICE_ANNUAL}<span className="price-per">/year AUD</span></div>
            <ul className="price-list">
              <li>Everything in Monthly</li>
              <li>Locked-in early-access price</li>
              <li>Priority parser requests</li>
              <li>Direct line to the builder</li>
            </ul>
            <a href="#pricing" className="btn btn-primary btn-block">Get started</a>
          </div>
        </div>
        <p className="price-fine mono">Prices in AUD, incl. GST. Cancel anytime — your data exports with you.</p>
      </section>

      {/* ── Final CTA ────────────────────────────────── */}
      <section className="mk-band">
        <h2>Stop guessing your margins.</h2>
        <p>Every order you&rsquo;ve placed this month could already be on your desk.</p>
        <Link href="/dashboard" className="btn btn-gold btn-lg">Open your desk →</Link>
      </section>
    </main>
  );
}
