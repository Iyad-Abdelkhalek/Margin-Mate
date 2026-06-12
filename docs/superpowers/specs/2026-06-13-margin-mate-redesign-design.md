# Margin Mate — Redesign, Feature Roadmap & Go-to-Market Spec

**Date:** 2026-06-13
**Status:** Draft for review
**Author:** Brainstormed with Claude (max effort)
**Scope of this session:** Plan everything; build nothing. This document is the master design. Implementation is phased and each phase gets its own implementation plan when we're ready to build.

---

## 1. Vision & Positioning

**What it is today:** A local (Flask + SQLite) dashboard for Australian eBay resellers doing retail arbitrage — auto-detects order emails from AU retailers, tracks inventory with FIFO costing, records sales/margins, pre-orders, expenses, monthly + financial-year summaries, plus eBay OAuth/order-sync/market-research, a Kmart stock checker, and an eBay AU fee calculator.

**What it becomes:** **The profit & inventory tracker for online resellers** — anyone selling on eBay, Amazon, Etsy, Mercari, Facebook Marketplace, Depop, or Shopify. A general-purpose core anyone can use, with the AU-eBay arbitrage tooling kept as the standout "deep integration" that makes it look far more capable than generic competitors.

**Positioning one-liner:**
> Margin Mate — the profit & inventory tracker for online resellers. Know your *real* margins, stay tax-ready, and source smarter — on any device, with your data staying yours.

**Audience strategy:** Broad market (online resellers everywhere) with a **hero niche** (AU eBay retail-arbitrage sellers) as the sharp marketing hook. Broad funnel, niche hook.

---

## 2. Strategy Decisions (locked in during brainstorming)

| Decision | Choice |
|---|---|
| **Session scope** | Plan everything first, build nothing yet. |
| **Audience** | As broad as possible; AU-eBay arbitrage as the hero niche. |
| **Business model** | Local-first **freemium**. Free core + paid **Pro** unlock. Exact price **decided later** — design the upsell hooks now. |
| **Platform strategy** | **Phased.** Ship a responsive, PWA-ready redesign + sellable desktop **now**; architect the data layer so a **cloud sync/accounts layer** can be added **later** to unlock true web + mobile anywhere + recurring revenue. |
| **UI default** | **Money & Ink** theme as default; **Daylight** and **Midnight** selectable in Settings. |

**Why phased / local-first:** True "same data on web + desktop + mobile" requires a cloud backend with accounts — which conflicts with the local-first privacy pitch and adds real cost, security/data-custody liability, and support load for a solo developer. Phasing lets us ship value and monetize now, validate demand, and add the cloud layer (e.g. Supabase-style: Postgres + auth + row-level security + hosting) only when users prove it's worth it — **without redesigning the UI**, because the responsive web UI is the universal layer for all form factors.

---

## 3. Brand & Marketing

**Name:** Keep **Margin Mate** ("Margin" = profit; "Mate" = friendly helper + likeable AU flavor that reads fine globally).

**Tagline:** **"Every sale, every cent, every margin."**

**Four messaging pillars** (repeat across every page/ad/video):
1. **See your true profit** — fees, postage, and cost-of-goods auto-subtracted. Revenue lies; margin doesn't.
2. **Tax time, sorted** — P&L + GST/expense reports your accountant will love.
3. **Source smarter** — in-store buy calculator + live eBay sold comps, so you only buy winners.
4. **Your data, your device** — local-first privacy, no forced monthly fee.

**Primary growth lever:** Publish the **eBay fee calculator as a free public web page**. Resellers constantly search "eBay fee calculator" → SEO magnet → funnel into the app ("want this to track *all* your profit? Get Margin Mate"). A free tool is the cheapest reseller-acquisition channel.

**Channels:** YouTube reseller channels, r/Flipping & r/eBaySellers, Facebook reseller groups, TikTok #reselling, eBay seller forums.

**Pricing:** Freemium. Free = orders, inventory, sales, expenses, fee calculator, 1 email account. **Pro** = eBay sync + market research, multi-platform import, tax reports, advanced analytics, in-store calculator, unlimited accounts, and (later) cloud multi-device sync. **No price committed** — the UI must carry Pro badges / upgrade points so any model (one-time, subscription, or hybrid) can slot in.

**Launch asset checklist (later phases):** landing page (hero = redesigned dashboard screenshot), demo video/GIF, Gumroad/Lemon Squeezy product page, screenshot set, the free public fee calculator.

**Rebrand cleanup:** README still calls the project "Email Order Tracker." Rename to Margin Mate everywhere (README, build artifacts, page titles, meta).

---

## 4. Feature Roadmap (full, sequenced)

All three feature groups from brainstorming are **in scope**, sequenced so the sale-ready base ships first.

### Phase 0 — Foundation & Sale-Ready Redesign *(the "make it sellable" phase)*
- **Dashboard / Home screen** (new landing tab): today/week/month revenue, net profit, margin %, sales count, low-stock + "ship today" alerts, profit-trend chart, top sellers. This is the demo/screenshot hero.
- **Theme system** — Money & Ink (default), Daylight, Midnight; switch in Settings → Appearance (see §5).
- **Responsive + PWA** — works on phone/tablet/desktop; installable; offline app shell.
- **Onboarding wizard** (first run) — currency/locale/tax, optional connect email/eBay, "load demo data" toggle (build on existing `seed_demo.py`).
- **Multi-currency & locale** — choose currency + date format + tax rate; replace hardcoded `$` with a central money formatter.
- **License / Pro activation stub + upsell hooks** — Pro-locked features show a badge + upgrade prompt (no payment integration yet).
- **Brand cleanup** — rename from "Email Order Tracker," refreshed logo usage, page metadata.

### Phase 1 — Big Value-Adds *(broaden audience + deepen the margin promise)*
- **Universal CSV / multi-platform sales import** — onboard Amazon/Etsy/Shopify/Mercari/Facebook sellers without eBay. Column-mapping importer.
- **Tax-time reporting** — P&L statement, GST/BAS-style summary (AU) + generic income/expense export (CSV/PDF), "ready for your accountant."
- **Inventory intelligence** — low-stock/reorder alerts, **dead-stock / aging report** (sitting > X days), inventory valuation at cost.
- **Profit analytics** — best/worst SKUs, ROI %, sell-through rate, avg days-to-sell, profit trend over time.

### Phase 2 — Niche Power Features *(the competitive moat)*
- **In-store "should I buy this?" calculator (mobile/PWA)** — enter/scan a barcode → eBay sold comps + fees → instant profit/margin verdict. Killer phone feature for arbitrage.
- **Generalized stock checkers** — extend beyond Kmart (Target, BigW, Woolworths) + markdown/deal alerts.
- **Goals & streaks** — monthly profit goal with progress; light gamification for retention.
- **Returns/refunds tracking, postage-cost capture, mileage & home-office deductions** — more tax wins.

### Phase 3 — Cloud Sync & Accounts *(unlock anywhere-access + recurring revenue)*
- Optional cloud backend (Supabase-style: Postgres + auth + row-level security + hosting).
- User accounts, multi-device sync, true web + mobile anywhere.
- Billing integration (Stripe / Lemon Squeezy), recurring tier.
- Local-first remains the default; cloud is an opt-in upgrade.

---

## 5. UI/UX Redesign Direction

### 5.1 Visual language — three themes, Money & Ink default

A tokenized theme system driven by a `data-theme` attribute on the root element, persisted to `localStorage` (and mirrored to config for the desktop build). Default = `money-ink`.

**Money & Ink (DEFAULT):** warm "paper" canvas, deep forest-green + gold, editorial **serif headings**, friendly geometry. Distinctive, premium, anti-generic — owns a brand, not just a theme.

| Token | Value |
|---|---|
| `--bg` | `#F6F2E8` (warm paper) |
| `--bg-card` | `#FFFDF6` |
| `--bg-brand-surface` (sidebar) | `#14301F` (deep forest) |
| `--text` | `#14301F` headings / `#2A3B30` body |
| `--text-muted` | `#8A7D5F` (warm taupe) |
| `--primary` | `#1F7A4D` (money green) |
| `--accent` | `#E7B53C` (gold) |
| `--border` | `#E2DAC6` |
| `--positive` / `--negative` | `#1F7A4D` / `#C0492F` |
| Heading font | Serif display (e.g. **Fraunces** / Source Serif 4) |
| Body / numerals | Sans (Outfit/Inter) / mono for figures (IBM Plex Mono) |

**Daylight:** clean light SaaS. `--bg #F5F6F9`, `--bg-card #FFFFFF`, `--text #11151C`, `--text-muted #8A93A3`, `--primary #0E9F6E` (emerald), `--border #EBEDF2`, `--negative #E0563F`. Sans throughout. Best for mass-market trust.

**Midnight:** refined dark fintech. `--bg #0A0D14`, sidebar `#070A10`, card gradient `#141B29 → #0E1320`, `--text #E7ECF5`, `--text-muted #7B8499`, `--accent #34E39A` (mint), `--border #1D2638`, `--negative #FF5C7A`. Mono numerals, subtle accent glow. Evolves the current look for power users.

> Mockups live in `.superpowers/brainstorm/891-1781277108/content/ui-direction.html` (labeled there as A · Midnight, B · Daylight, C · Money & Ink).

### 5.2 Design system
- **Typography:** per-theme heading font (serif for Money & Ink to deliver the editorial brand feel; sans for Daylight/Midnight). Shared sans body; mono for monetary figures. *(Minor open decision — see §8.)*
- **Spacing / radius / shadows:** consistent scale via tokens (reuse existing `--radius-*`, `--shadow-*` patterns, re-tuned per theme).
- **Components to restyle from tokens:** sidebar nav, KPI/stat cards, data tables (→ stacked cards on mobile), modals, buttons, toasts, filter pills, badges, the eBay research slide-over, empty states.

### 5.3 Information architecture
- **New:** **Dashboard / Home** becomes the landing tab (app currently opens to Orders).
- **Keep:** Orders, Inventory, Sales, Pre-orders, Expenses, Summary.
- **Utilities:** Stock checker (generalized later), Fee calculator.
- **Settings:** add an **Appearance** section (theme picker) + currency/locale/tax; existing Email/Merchants/eBay sections retained.

### 5.4 Responsive & PWA
- Sidebar collapses to icons / off-canvas on small screens; refine the existing mobile tab bar; touch-friendly targets; tables reflow to cards on mobile.
- Add `manifest.webmanifest`, app icons, and a service worker for the installable, offline-capable app shell.

### 5.5 Onboarding & monetization hooks
- First-run wizard: currency/locale/tax → optional connect email/eBay → "load demo data" toggle.
- Pro-locked features render with a Pro badge + upgrade prompt; a single, swappable "upgrade" surface so pricing can be decided later.

### 5.6 Accessibility & polish
- WCAG-AA contrast in every theme, visible focus states, `prefers-reduced-motion` support, keyboard-navigable modals.

---

## 6. Technical Approach

**Keep the existing architecture; refactor in place.** Flask + SQLite backend and vanilla HTML/CSS/JS frontend are working and well-structured — a framework rewrite (React/Vue) adds risk and effort for little benefit here. Recommendation: **refactor, don't rewrite.** *(Flagged for confirmation — see §8.)*

Likely touch points (Phase 0):
- `static/css/style.css` → split into **design tokens + three theme blocks**; restyle components from tokens.
- `templates/index.html` → add Dashboard tab markup, onboarding wizard, Settings → Appearance; PWA `<link>`/meta.
- `static/js/app.js` → dashboard data wiring, **theme switcher** (persist + apply `data-theme`), onboarding flow, **central currency/locale formatter** replacing hardcoded `$`.
- `app.py` → new `/api/dashboard` aggregate endpoint; currency/locale/tax in config; theme + onboarding-complete persistence; license/Pro stub.
- **New:** `static/manifest.webmanifest`, `static/js/sw.js` (service worker), app icons.
- **Data layer:** keep DB access clean/centralized in `database.py` so a Phase 3 cloud-sync backend is a swap, not a rewrite.

---

## 7. Phasing Summary

| Phase | Theme | Outcome |
|---|---|---|
| **0** | Foundation & sale-ready redesign | Dashboard, 3 themes (Money & Ink default), responsive + PWA, onboarding, multi-currency, Pro hooks, rebrand. **Sellable.** |
| **1** | Big value-adds | CSV/multi-platform import, tax reports, inventory intelligence, profit analytics. **Audience broadened.** |
| **2** | Niche power features | In-store buy calculator, generalized stock checkers + deal alerts, goals/streaks, returns/mileage. **Moat.** |
| **3** | Cloud & accounts | Cloud sync, multi-device anywhere, billing, recurring revenue. **Scaled.** |

---

## 8. Open Decisions (deferred, with recommendations)
1. **Exact price point** — deferred by choice; design upsell hooks now. *(Recommend: validate with a one-time "lifetime" Pro at launch, add cloud subscription in Phase 3.)*
2. **Per-theme heading fonts vs one unified font** — *Recommend per-theme* (serif for Money & Ink) to deliver the brand feel.
3. **Refactor-in-place vs framework rewrite** — *Recommend refactor-in-place.* Confirm before Phase 0 planning.

## 9. Out of Scope / YAGNI (for now)
- Native iOS/Android app-store apps (PWA suffices initially; Capacitor wrapper only if there's demand).
- Full SaaS infrastructure now (deferred to Phase 3).
- Frontend framework rewrite.

## 10. Success Criteria
- App opens to a **Dashboard that sells itself in a single screenshot.**
- **Three themes** ship, **Money & Ink** default, switchable in Settings.
- **Responsive + installable PWA** across phone/tablet/desktop.
- A **non-eBay seller** can use it end-to-end via CSV import (Phase 1).
- A **tax-time export** exists that a user could hand to an accountant (Phase 1).
- Data layer is clean enough that **cloud sync is an additive Phase 3**, not a rewrite.
