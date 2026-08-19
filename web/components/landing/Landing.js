"use client";
/* The marketing landing — choreographed with Motion (motion.dev).
   Server-rendered copy stays in this tree; every animation respects
   prefers-reduced-motion via useReducedMotion. */
import Link from "next/link";
import { useEffect, useRef } from "react";
import {
  animate, motion, useInView, useMotionValue, useReducedMotion,
  useScroll, useSpring, useTransform,
} from "motion/react";

/* ── Pricing: live Whop plans — edit here and everything below updates. ── */
const PRICE_MONTHLY = "9.99";
const PRICE_ANNUAL = "99.99"; // ≈ two months free vs monthly
const CHECKOUT_MONTHLY = "https://whop.com/checkout/plan_zYeq6dw10UTEp";
const CHECKOUT_ANNUAL = "https://whop.com/checkout/plan_B3TiysYZQX23g";

const EASE = [0.22, 1, 0.36, 1];

const FEATURES = [
  { t: "Your inbox becomes your ledger", ico: "✉",
    d: "Forward order confirmations from Amazon, Kmart, Target, Big W and JB Hi-Fi. Every order appears on your desk — item, price, order number — with zero typing." },
  { t: "Parcels track themselves", ico: "◈",
    d: "GoPeople, Couriers Please, Shippit and more, polled automatically. One glance tells you what's in transit, what's landed, and what's gone quiet." },
  { t: "List to eBay in one click", ico: "⚡",
    d: "Turn a delivered order into a live eBay listing — title, category and item specifics suggested for you." },
  { t: "Real sold prices, not asking prices", ico: "◔",
    d: "Check what an item actually sold for on eBay before you buy or price it. Average, median and range in seconds." },
  { t: "Tax time, already done", ico: "§",
    d: "Financial-year reports with cost, revenue, and profit — ready for your accountant instead of a shoebox of receipts." },
  { t: "Know your true margin", ico: "✦",
    d: "Fees, postage and cost price accounted for on every sale. Profit analytics show which lines actually make you money." },
];

const TICKER = [
  "AMAZON ORDER PARSED", "KMART PARCEL TRACKED", "EBAY LISTING PUBLISHED",
  "SOLD COMPS CHECKED", "TARGET ORDER PARSED", "MARGIN CALCULATED",
  "BIG W ORDER PARSED", "TAX REPORT READY", "JB HI-FI ORDER PARSED",
  "COURIER STATUS UPDATED",
];

/* ── Helpers ─────────────────────────────────────────── */

function CountUp({ to, prefix = "", suffix = "", decimals = 0, duration = 1.6 }) {
  const ref = useRef(null);
  const inView = useInView(ref, { once: true, margin: "-40px" });
  const reduce = useReducedMotion();
  useEffect(() => {
    if (!inView || !ref.current) return;
    if (reduce) {
      ref.current.textContent = prefix + to.toLocaleString("en-AU", { minimumFractionDigits: decimals, maximumFractionDigits: decimals }) + suffix;
      return;
    }
    const controls = animate(0, to, {
      duration, ease: EASE,
      onUpdate: (v) => {
        if (ref.current) {
          ref.current.textContent = prefix +
            v.toLocaleString("en-AU", { minimumFractionDigits: decimals, maximumFractionDigits: decimals }) + suffix;
        }
      },
    });
    return () => controls.stop();
  }, [inView, to, prefix, suffix, decimals, duration, reduce]);
  return <span ref={ref}>{prefix}0{suffix}</span>;
}

function useRise() {
  const reduce = useReducedMotion();
  return {
    hidden: { opacity: 0, y: reduce ? 0 : 22 },
    show: { opacity: 1, y: 0, transition: { duration: 0.7, ease: EASE } },
  };
}

/* ── Hero ────────────────────────────────────────────── */

function Hero() {
  const reduce = useReducedMotion();
  const rise = useRise();
  const words = [["Know"], ["your"], ["margin"], ["on"], ["every", true], ["sale."]];

  // gentle pointer tilt on the mock desk
  const mx = useMotionValue(0.5);
  const my = useMotionValue(0.5);
  const rotX = useSpring(useTransform(my, [0, 1], [4, -4]), { stiffness: 80, damping: 18 });
  const rotY = useSpring(useTransform(mx, [0, 1], [-5, 5]), { stiffness: 80, damping: 18 });

  return (
    <section
      className="hero"
      onMouseMove={(e) => {
        if (reduce) return;
        const r = e.currentTarget.getBoundingClientRect();
        mx.set((e.clientX - r.left) / r.width);
        my.set((e.clientY - r.top) / r.height);
      }}
    >
      <motion.div className="hero-copy" initial="hidden" animate="show"
                  variants={{ show: { transition: { staggerChildren: 0.09 } } }}>
        <motion.div className="eyebrow" variants={rise}>The reseller&rsquo;s ledger</motion.div>
        <h1 className="hero-title" aria-label="Know your margin on every sale.">
          {words.map(([w, isEm], i) => (
            <motion.span key={i} className={`hero-word ${isEm ? "hero-em" : ""}`}
                         variants={{
                           hidden: { opacity: 0, y: reduce ? 0 : "0.6em", rotate: reduce ? 0 : 3 },
                           show: { opacity: 1, y: 0, rotate: 0, transition: { duration: 0.7, ease: EASE } },
                         }}>
              {w}&nbsp;
              {isEm && (
                <motion.svg className="hero-underline" viewBox="0 0 120 12" preserveAspectRatio="none" aria-hidden="true">
                  <motion.path d="M4 8 C 30 2, 90 2, 116 7" fill="none" stroke="var(--accent)"
                               strokeWidth="5" strokeLinecap="round"
                               initial={{ pathLength: 0 }}
                               animate={{ pathLength: 1 }}
                               transition={{ delay: 1, duration: 0.7, ease: EASE }} />
                </motion.svg>
              )}
            </motion.span>
          ))}
        </h1>
        <motion.p className="hero-sub" variants={rise}>
          Margin Mate reads your order emails, tracks every parcel, checks real eBay
          sold prices, and hands you tax-ready numbers — so you spend your time
          finding deals, not filling spreadsheets.
        </motion.p>
        <motion.div className="hero-ctas" variants={rise}>
          <motion.a href="#pricing" className="btn btn-primary btn-lg"
                    whileHover={reduce ? {} : { scale: 1.04, y: -2 }} whileTap={{ scale: 0.97 }}>
            Start reselling smarter
          </motion.a>
          <motion.span whileHover={reduce ? {} : { scale: 1.04, y: -2 }} whileTap={{ scale: 0.97 }}>
            <Link href="/dashboard" className="btn btn-ghost btn-lg">See it work →</Link>
          </motion.span>
        </motion.div>
        <motion.div className="hero-proof" variants={rise}>
          <span className="mono">Amazon · Kmart · Target · Big W · JB Hi-Fi · eBay</span>
        </motion.div>
      </motion.div>

      <motion.div className="hero-mock" aria-hidden="true"
                  initial={{ opacity: 0, y: reduce ? 0 : 40, rotate: reduce ? 0 : 5 }}
                  animate={{ opacity: 1, y: 0, rotate: 0 }}
                  transition={{ delay: 0.35, duration: 0.9, ease: EASE }}
                  style={reduce ? {} : { rotateX: rotX, rotateY: rotY, transformPerspective: 900 }}>
        <div className="mock-card mock-back" />
        <div className="mock-card mock-front">
          <div className="mock-head">
            <span className="mock-brand">Margin<em>Mate</em></span>
            <span className="live-badge"><i />live</span>
          </div>
          <div className="mock-kpis">
            <div><b><CountUp to={84} /></b><span>Orders</span></div>
            <div><b className="mock-green"><CountUp to={1214} prefix="$" /></b><span>Profit</span></div>
            <div><b><CountUp to={63} suffix="%" /></b><span>Margin</span></div>
          </div>
          <div className="mock-rows">
            {[
              ["Kmart", "Pokémon TCG Booster Bundle", "shipped", "shipped"],
              ["Target", "LEGO Botanical Orchid", "delivered", "delivered"],
              ["Amazon", "Elite Trainer Box — Prismatic", "listed $89", "listed"],
            ].map(([m, item, pill, cls], i) => (
              <motion.div className="mock-row" key={m}
                          initial={{ opacity: 0, x: reduce ? 0 : 26 }}
                          animate={{ opacity: 1, x: 0 }}
                          transition={{ delay: 0.9 + i * 0.18, duration: 0.55, ease: EASE }}>
                <span className="mock-m">{m}</span>
                <span className="mock-i">{item}</span>
                <span className={`mock-pill ${cls}`}>{pill}</span>
              </motion.div>
            ))}
          </div>
        </div>
      </motion.div>
    </section>
  );
}

/* ── Stats strip ─────────────────────────────────────── */

function Stats() {
  const rise = useRise();
  const stats = [
    { to: 5, label: "retailers parsed automatically" },
    { to: 3, label: "couriers polled while you sleep" },
    { to: 100, suffix: "%", label: "of your margins, known" },
    { to: 0, label: "spreadsheets ever again" },
  ];
  return (
    <motion.section className="stats-strip" initial="hidden" whileInView="show"
                    viewport={{ once: true, margin: "-80px" }}
                    variants={{ show: { transition: { staggerChildren: 0.1 } } }}>
      {stats.map((s) => (
        <motion.div className="stat" key={s.label} variants={rise}>
          <div className="stat-num"><CountUp to={s.to} suffix={s.suffix || ""} duration={1.2} /></div>
          <div className="stat-lbl">{s.label}</div>
        </motion.div>
      ))}
    </motion.section>
  );
}

/* ── Features ────────────────────────────────────────── */

function Features() {
  const reduce = useReducedMotion();
  const rise = useRise();
  return (
    <section className="mk-section" id="features">
      <motion.div initial="hidden" whileInView="show" viewport={{ once: true, margin: "-80px" }}
                  variants={{ show: { transition: { staggerChildren: 0.08 } } }}>
        <motion.div className="eyebrow" variants={rise}>What it does</motion.div>
        <motion.h2 className="mk-h2" variants={rise}>
          Buying is the fun part.<br /><em>Everything after is Margin Mate.</em>
        </motion.h2>
        <div className="feat-grid">
          {FEATURES.map((f) => (
            <motion.div className="feat" key={f.t} variants={rise}
                        whileHover={reduce ? {} : { y: -6, transition: { duration: 0.25 } }}>
              <motion.div className="feat-ico"
                          whileHover={reduce ? {} : { rotate: [0, -8, 8, 0], transition: { duration: 0.5 } }}>
                {f.ico}
              </motion.div>
              <h3>{f.t}</h3>
              <p>{f.d}</p>
            </motion.div>
          ))}
        </div>
      </motion.div>
    </section>
  );
}

/* ── How it works: scroll-drawn ledger line ──────────── */

function How() {
  const ref = useRef(null);
  const reduce = useReducedMotion();
  const rise = useRise();
  const { scrollYProgress } = useScroll({ target: ref, offset: ["start 75%", "end 65%"] });
  const drawn = useSpring(scrollYProgress, { stiffness: 70, damping: 20 });

  const steps = [
    ["Connect your inbox", "Point your order-confirmation emails at Margin Mate. That’s the whole setup."],
    ["Your desk fills itself", "Orders appear with items and prices, couriers get polled, and statuses update while you sleep."],
    ["Sell on the numbers", "Check sold comps, list to eBay in a click, and watch profit — not guesses — land in your reports."],
  ];

  return (
    <section className="mk-section mk-how" id="how" ref={ref}>
      <motion.div initial="hidden" whileInView="show" viewport={{ once: true, margin: "-80px" }}
                  variants={{ show: { transition: { staggerChildren: 0.08 } } }}>
        <motion.div className="eyebrow" variants={rise}>How it works</motion.div>
        <motion.h2 className="mk-h2" variants={rise}>Three steps. Then it runs itself.</motion.h2>
      </motion.div>

      <div className="how-rail">
        <svg className="how-line" viewBox="0 0 4 100" preserveAspectRatio="none" aria-hidden="true">
          <line x1="2" y1="0" x2="2" y2="100" stroke="var(--border)" strokeWidth="3" />
          <motion.line x1="2" y1="0" x2="2" y2="100" stroke="var(--primary)" strokeWidth="3"
                       style={{ pathLength: reduce ? 1 : drawn }} />
        </svg>
        <ol className="how-steps">
          {steps.map(([h, p], i) => (
            <motion.li key={h}
                       initial={{ opacity: 0, x: reduce ? 0 : -24 }}
                       whileInView={{ opacity: 1, x: 0 }}
                       viewport={{ once: true, margin: "-100px" }}
                       transition={{ duration: 0.6, ease: EASE, delay: i * 0.08 }}>
              <span className="how-n">0{i + 1}</span>
              <div>
                <h3>{h}</h3>
                <p>{p}</p>
              </div>
            </motion.li>
          ))}
        </ol>
      </div>
    </section>
  );
}

/* ── Pricing ─────────────────────────────────────────── */

function Pricing() {
  const reduce = useReducedMotion();
  const rise = useRise();
  return (
    <section className="mk-section" id="pricing">
      <motion.div initial="hidden" whileInView="show" viewport={{ once: true, margin: "-80px" }}
                  variants={{ show: { transition: { staggerChildren: 0.09 } } }}>
        <motion.div className="eyebrow" variants={rise}>Pricing</motion.div>
        <motion.h2 className="mk-h2" variants={rise}>One plan. Everything in it.</motion.h2>
        <motion.p className="mk-lede" variants={rise}>
          No free tier, no feature gates, no per-order fees. If it makes you money, it&rsquo;s included.
        </motion.p>

        <div className="price-cards">
          <motion.div className="price-card" variants={rise}
                      whileHover={reduce ? {} : { y: -6, transition: { duration: 0.25 } }}>
            <div className="price-name">Monthly</div>
            <div className="price-amt"><span className="price-cur">$</span>{PRICE_MONTHLY}<span className="price-per">/month AUD</span></div>
            <ul className="price-list">
              <li>Unlimited orders &amp; parcels</li>
              <li>All merchant email parsers</li>
              <li>Automatic courier tracking</li>
              <li>eBay listing &amp; sold comps</li>
              <li>Tax &amp; profit reports</li>
            </ul>
            <a href={CHECKOUT_MONTHLY} className="btn btn-ghost btn-block">Get started</a>
          </motion.div>

          <motion.div className="price-card price-hot price-shimmer" variants={rise}
                      whileHover={reduce ? {} : { y: -6, transition: { duration: 0.25 } }}>
            <motion.div className="price-flag"
                        initial={{ opacity: 0, scale: 0.6, rotate: -6 }}
                        whileInView={{ opacity: 1, scale: 1, rotate: 0 }}
                        viewport={{ once: true }}
                        transition={{ delay: 0.5, type: "spring", stiffness: 300, damping: 16 }}>
              Two months free
            </motion.div>
            <div className="price-name">Annual</div>
            <div className="price-amt"><span className="price-cur">$</span>{PRICE_ANNUAL}<span className="price-per">/year AUD</span></div>
            <ul className="price-list">
              <li>Everything in Monthly</li>
              <li>Locked-in early-access price</li>
              <li>Priority parser requests</li>
              <li>Direct line to the builder</li>
            </ul>
            <a href={CHECKOUT_ANNUAL} className="btn btn-primary btn-block">Get started</a>
          </motion.div>
        </div>
        <motion.p className="price-fine mono" variants={rise}>
          Prices in AUD, incl. GST. Cancel anytime — your data exports with you.
        </motion.p>
      </motion.div>
    </section>
  );
}

/* ── Final CTA band with parallax grain ──────────────── */

function Band() {
  const ref = useRef(null);
  const reduce = useReducedMotion();
  const rise = useRise();
  const { scrollYProgress } = useScroll({ target: ref, offset: ["start end", "end start"] });
  const bgY = useTransform(scrollYProgress, [0, 1], ["0%", "40%"]);

  return (
    <section className="mk-band" ref={ref} style={{ position: "relative", overflow: "hidden" }}>
      {!reduce && <motion.div className="band-grain" style={{ y: bgY }} aria-hidden="true" />}
      <motion.div initial="hidden" whileInView="show" viewport={{ once: true, margin: "-60px" }}
                  variants={{ show: { transition: { staggerChildren: 0.1 } } }}
                  style={{ position: "relative" }}>
        <motion.h2 variants={rise}>Stop guessing your margins.</motion.h2>
        <motion.p variants={rise}>Every order you&rsquo;ve placed this month could already be on your desk.</motion.p>
        <motion.div variants={rise} whileHover={reduce ? {} : { scale: 1.04 }} whileTap={{ scale: 0.97 }}
                    style={{ display: "inline-block" }}>
          <Link href="/dashboard" className="btn btn-gold btn-lg">Open your desk →</Link>
        </motion.div>
      </motion.div>
    </section>
  );
}

/* ── Page ────────────────────────────────────────────── */

export default function Landing() {
  return (
    <main className="mk-main">
      <Hero />
      <div className="ticker" aria-hidden="true">
        <div className="ticker-track">
          {[...TICKER, ...TICKER].map((t, i) => (
            <span key={i}>{t} <em>✓</em></span>
          ))}
        </div>
      </div>
      <Stats />
      <Features />
      <How />
      <Pricing />
      <Band />
    </main>
  );
}
