"use strict";

const App = (() => {

  // ── State ──────────────────────────────────────────────────────
  let _orders     = [];
  let _inventory  = [];
  let _preorders  = [];
  let _config     = {};
  let _money      = { currency: "AUD", locale: "en-AU" };  // hydrated from /api/config at boot
  let _prefs      = {};          // full preferences from /api/config (onboarding_complete, tax_rate, …)
  let _dashChart  = null;        // Chart.js instance for the dashboard trend
  let _statusPoll = null;
  let _expanded   = null;        // currently expanded order id
  let _filterStatus   = "all";
  let _filterMerchant = "all";
  let _selectedOrders = new Set();
  let _invSubtab  = "inventory";

  // ── API ────────────────────────────────────────────────────────
  const api = {
    async get(url) {
      const r = await fetch(url);
      if (!r.ok) throw new Error(await r.text());
      return r.json();
    },
    async post(url, data) {
      const r = await fetch(url, { method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify(data) });
      const j = await r.json();
      if (!r.ok) throw new Error(j.error || r.statusText);
      return j;
    },
    async put(url, data) {
      const r = await fetch(url, { method:"PUT", headers:{"Content-Type":"application/json"}, body:JSON.stringify(data) });
      const j = await r.json();
      if (!r.ok) throw new Error(j.error || r.statusText);
      return j;
    },
    async del(url) {
      const r = await fetch(url, { method:"DELETE" });
      if (!r.ok) throw new Error(r.statusText);
      return r.json();
    },
  };

  // ── Helpers ────────────────────────────────────────────────────
  const fmtMoney = v => v == null ? "—" :
    new Intl.NumberFormat(_money.locale, { style:"currency", currency:_money.currency }).format(v);

  // A profit with its sign. Only a gain is prefixed "+": fmtMoney already puts
  // the minus on a loss, so hardcoding the plus rendered "+-$5.00", and pairing
  // it with a marker prefix read as "-+" at the size these sit at.
  const _signedMoney = v => `${(v || 0) > 0 ? "+" : ""}${fmtMoney(v || 0)}`;

  const fmtDate = s => {
    if (!s) return "—";
    const d = new Date(s);
    return isNaN(d) ? s.slice(0,10) : d.toLocaleDateString(_money.locale, { day:"2-digit", month:"short", year:"numeric" });
  };

  async function loadMoneyPrefs() {
    try {
      const cfg = await api.get("/api/config");
      const p = cfg.preferences || {};
      _prefs = p;
      _money = { currency: p.currency || "AUD", locale: p.locale || "en-AU" };
    } catch (e) { /* keep defaults */ }
    return _money;
  }

  const esc = s => String(s||"").replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;").replace(/"/g,"&quot;");

  // ── Theme manager ──────────────────────────────────────────────
  const THEMES = ["money-ink", "daylight", "midnight", "holo"];
  function getTheme() {
    try { return localStorage.getItem("mm-theme") || "money-ink"; }
    catch (e) { return "money-ink"; }
  }
  const THEME_COLORS = { "money-ink": "#14301F", "daylight": "#0E9F6E", "midnight": "#070A10" };
  function _applyTheme(name) {
    if (!THEMES.includes(name)) name = "money-ink";
    document.documentElement.setAttribute("data-theme", name);
    try { localStorage.setItem("mm-theme", name); } catch (e) {}
    const meta = document.querySelector('meta[name="theme-color"]');
    if (meta) meta.setAttribute("content", THEME_COLORS[name] || "#14301F");
    _syncThemePicker(name);
  }

  function setTheme(name) {
    if (!THEMES.includes(name)) name = "money-ink";
    _applyTheme(name);
    // localStorage alone isn't enough: the desktop app binds a new random port
    // each launch, and storage is keyed by origin (port included), so the choice
    // would be lost on every restart. config.json is the durable copy.
    api.put("/api/config", { preferences: { theme: name } })
       .catch(e => toast("Theme not saved: " + e.message, "error"));
  }

  async function loadSavedTheme() {
    // localStorage has already been applied by the boot script (no flash);
    // this corrects it from the server copy, which survives a port change.
    try {
      const cfg = await api.get("/api/config");
      const saved = cfg && cfg.preferences && cfg.preferences.theme;
      if (saved && THEMES.includes(saved) && saved !== getTheme()) _applyTheme(saved);
      else _syncThemePicker(getTheme());
    } catch (e) { /* offline: keep whatever the boot script applied */ }
  }
  function _syncThemePicker(name) {
    document.querySelectorAll(".theme-swatch").forEach(el =>
      el.classList.toggle("selected", el.dataset.theme === name));
  }

  // ── eBay AU fee engine (shared by fee calculator, sale modal, research) ──────
  // ad_rate is a FRACTION here (0.03); config stores ad_rate_pct (3) because
  // that's the number eBay shows and the user types.
  let _ebaySelling = { selling_plan: "pro", below_standard: false, abn_exempt: false, ad_rate: 0 };
  // Set when the user types their own selling fee; stops auto-fill overwriting it.
  let _saleFeesTouched = false;
  // eBay runs 'no final value fee' / '50% off' promos; percentage off the FVF.
  let _saleFeeDiscount = 0;
  const FEE_DISCOUNTS = [
    { v: 0,   label: "None" },
    { v: 50,  label: "50% off fees" },
    { v: 80,  label: "80% off fees" },
    { v: 100, label: "0% fees (free)" },
  ];

  async function loadEbaySelling() {
    try {
      const cfg = await api.get("/api/config");
      const e = cfg.ebay || {};
      _ebaySelling = {
        selling_plan:   e.selling_plan   || "pro",
        below_standard: !!e.below_standard,
        abn_exempt:     !!e.abn_exempt,
        ad_rate:        _adRate(e.ad_rate_pct),
      };
    } catch(_) {}
    return _ebaySelling;
  }

  // Percent in config -> fraction for the engine. Clamped: an ad rate above
  // 100% isn't a thing, and a negative one would pay the seller.
  function _adRate(pct) {
    return Math.min(1, Math.max(0, (parseFloat(pct) || 0) / 100));
  }
  // "3% + GST" — the rate as set on the eBay campaign, plus how it's billed.
  const adRateLabel = r => `${+(r * 100).toFixed(4)}% + GST`;

  // eBay AU fee structure, May 2026. Rates are GST-inclusive.
  const EBAY_FIXED_FEE = 0.30;    // per order, Pro Starter only
  const EBAY_BAND      = 4000;    // band boundary
  const EBAY_RATE_LOW  = 0.134;   // to $4,000
  const EBAY_RATE_HIGH = 0.025;   // above $4,000
  const EBAY_AD_GST    = 0.10;    // added on top of the ad rate, unlike the FVF

  function calcEbayFees({ salePrice = 0, postage = 0, plan, belowStandard, intl, abnExempt,
                          fvfDiscount = 0, severeBelowStandard, adRate, promoted }) {
    plan          = plan          ?? _ebaySelling.selling_plan;
    belowStandard = belowStandard ?? _ebaySelling.below_standard;
    abnExempt     = abnExempt     ?? _ebaySelling.abn_exempt;
    severeBelowStandard = severeBelowStandard ?? _ebaySelling.below_standard_severe;
    // Promoted Listings Standard: the seller's ad rate off the whole sale.
    // Defaults to the store-wide rate, since every listing is promoted, but a
    // sale eBay didn't attribute to the ad carries no ad fee — hence the flag.
    adRate        = adRate ?? _ebaySelling.ad_rate ?? 0;
    adRate        = Math.min(1, Math.max(0, parseFloat(adRate) || 0));
    promoted      = promoted ?? true;
    intl          = !!intl;
    // Promotions ("0% final value fees", "50% off FVF") discount the final
    // value fee only — the below-standard penalty and international surcharge
    // still apply, and GST is charged on the fee actually payable.
    fvfDiscount   = Math.min(1, Math.max(0, parseFloat(fvfDiscount) || 0));

    // eBay AU, May 2026 rules. Every rate below is GST-INCLUSIVE — the previous
    // model added 10% GST on top of 13.4%, making it 14.74% and overstating
    // every eBay sale's fees.
    const total = (parseFloat(salePrice) || 0) + (parseFloat(postage) || 0);
    const isPro = plan === "pro";

    // Pro Starter: a fixed charge per order, plus a banded percentage.
    const fixedFee = isPro && total > 0 ? EBAY_FIXED_FEE : 0;

    let fvf1 = 0, fvf2 = 0, fvf = 0;
    if (isPro && total > 0) {
      fvf1 = Math.min(total, EBAY_BAND) * EBAY_RATE_LOW;    // 13.4% to $4,000
      fvf2 = Math.max(0, total - EBAY_BAND) * EBAY_RATE_HIGH; // 2.5% above
      fvf  = fvf1 + fvf2;
    }
    // Free tier pays no final value fee at all — only the international
    // surcharge below, if the buyer is overseas.

    const fvfBeforeDiscount = fvf;
    const fvfDiscountAmount = fvf * fvfDiscount;
    fvf -= fvfDiscountAmount;

    // Below Standard escalates to 6.6% after 4+ consecutive months.
    const penaltyRate = belowStandard ? (severeBelowStandard ? 0.066 : 0.055) : 0;
    const penalty = total * penaltyRate;
    const intlFee = intl ? total * 0.03 : 0;    // 3% incl GST, any tier

    // The ad fee is charged on the whole sale, independent of the final value
    // fee — an FVF promo doesn't discount it, and the free tier still pays it.
    //
    // GST is added ON TOP of the ad rate, unlike the FVF rates above which
    // eBay already quotes GST-inclusive. Verified against a real invoice: a
    // $129.99 sale at a 3% ad rate is billed $4.29 = 129.99 x 0.03 x 1.1, not
    // $3.90. So the rate stored is the one set on the eBay campaign.
    const adFee = promoted ? total * adRate * (1 + EBAY_AD_GST) : 0;

    const gst = 0;      // retained for callers/UI; rates above already include it
    const totalFees = fixedFee + fvf + penalty + intlFee + adFee;
    const takeHome  = total - totalFees;
    return {
      total, plan, belowStandard, severeBelowStandard, intl, abnExempt,
      fixedFee, fvf1, fvf2, fvf, fvfCapped: false, penalty, penaltyRate, intlFee, gst,
      fvfDiscount, fvfBeforeDiscount, fvfDiscountAmount,
      adRate, promoted, adFee,
      totalFees, takeHome,
    };
  }

  const planLabel = p => (p === "free" ? "Free Selling" : "Pro Plan");

  // ── Shared eBay fee options ─────────────────────────────────────
  // The sale modal grew international / promoted / fee-promo controls; the
  // presale ones only ever passed a price, so a presale and the sale it turns
  // into could price the same goods differently. One block, used by all of
  // them, so they can't drift apart again.
  function ebayFeeOptionsHtml(prefix, opts = {}) {
    const onchange = opts.onchange || "";
    const promoted = opts.promoted ?? (_ebaySelling.ad_rate > 0);
    return `<div id="${prefix}-wrap" class="ebay-fee-opts">
      <label class="sale-intl-toggle">
        <input type="checkbox" id="${prefix}-intl" ${opts.intl ? "checked" : ""}
               onchange="${onchange}" />
        International sale (+3% fee)
      </label>
      ${_ebaySelling.ad_rate > 0 ? `
      <label class="sale-intl-toggle" style="margin-top:4px">
        <input type="checkbox" id="${prefix}-promoted" ${promoted ? "checked" : ""}
               onchange="${onchange}" />
        Promoted sale (${adRateLabel(_ebaySelling.ad_rate)} ad fee)
      </label>` : ""}
      <label class="sale-intl-toggle" style="margin-top:4px">
        Fee promo
        <select id="${prefix}-discount" class="select"
                style="margin-left:8px;padding:2px 6px;font-size:12px" onchange="${onchange}">
          ${FEE_DISCOUNTS.map(d =>
            `<option value="${d.v}" ${(opts.discount || 0) === d.v ? "selected" : ""}>${d.label}</option>`).join("")}
        </select>
      </label>
    </div>`;
  }

  function readEbayFeeOptions(prefix) {
    // The toggle only exists once the block has rendered; before then fall
    // back to the store default rather than reading `false` off nothing.
    const promotedEl = document.getElementById(`${prefix}-promoted`);
    return {
      intl: !!document.getElementById(`${prefix}-intl`)?.checked,
      promoted: promotedEl ? promotedEl.checked : _ebaySelling.ad_rate > 0,
      fvfDiscount: (parseFloat(document.getElementById(`${prefix}-discount`)?.value) || 0) / 100,
    };
  }

  // A one-line summary of what makes up an auto-filled fee, so the number
  // isn't just asserted.
  function ebayFeeSummary(f) {
    const bits = [];
    if (f.fvfDiscountAmount > 0)
      bits.push(`${Math.round(f.fvfDiscount * 100)}% off fees saves ${fmtMoney(f.fvfDiscountAmount)}`);
    if (f.adFee > 0) bits.push(`${fmtMoney(f.adFee)} ad fee`);
    if (f.intlFee > 0) bits.push(`${fmtMoney(f.intlFee)} international`);
    return bits.length ? ` (incl. ${bits.join(", ")})` : "";
  }


  const MERCHANT_EMOJI  = { Amazon:"📦", Target:"🛒", Kmart:"🛍️", Shopify:"🏪", BigW:"🏬", eBay:"🏷️" };
  const MERCHANT_ABBREV = { Amazon:"AMZ", Target:"TGT", Kmart:"KMT", Shopify:"SHF", BigW:"BGW", eBay:"EBY" };

  function badge(status) {
    const labels = { preorder:"EB Games Pre-order", confirmed:"Confirmed", shipped:"Shipped", delivered:"Delivered", cancelled:"Cancelled", refunded:"Refunded" };
    return `<span class="badge badge-${status}"><span class="badge-dot"></span>${labels[status]||status}</span>`;
  }

  function trackCell(o) {
    if (!o.tracking_number) return `<span style="color:var(--t5)">—</span>`;
    if (o.tracking_url)
      return `<a class="track-link" href="${esc(o.tracking_url)}" target="_blank" rel="noopener">📮 ${esc(o.tracking_number)}</a>`;
    return `<span style="font-family:'DM Mono',monospace;font-size:12px;color:var(--t2)">${esc(o.tracking_number)}</span>`;
  }

  // ── Debounce ───────────────────────────────────────────────────
  const _timers = new Map();
  function debounce(fn, ms=300) {
    return (...args) => {
      if (_timers.has(fn)) clearTimeout(_timers.get(fn));
      _timers.set(fn, setTimeout(() => { fn(...args); _timers.delete(fn); }, ms));
    };
  }

  // ── Empty state ────────────────────────────────────────────────
  function emptyState(icon, title, msg, cta) {
    const btn = cta
      ? `<button class="btn btn-primary btn-sm" onclick="${cta.onclick}">${esc(cta.label)}</button>`
      : "";
    return `<div class="empty-state">
      <div class="empty-state-icon">${icon}</div>
      ${title ? `<div class="empty-state-title">${esc(title)}</div>` : ""}
      <p>${esc(msg)}</p>
      ${btn}
    </div>`;
  }

  // ── Toast ──────────────────────────────────────────────────────
  function toast(msg, type="info") {
    const el = document.createElement("div");
    el.className = `toast ${type}`;
    el.textContent = msg;
    document.getElementById("toast-container").appendChild(el);
    setTimeout(() => { el.classList.add("fade"); setTimeout(() => el.remove(), 350); }, 3200);
  }

  // ── Modal ──────────────────────────────────────────────────────
  function showModal(title, html, opts = {}) {
    document.getElementById("modal-title").textContent = title;
    document.getElementById("modal-body").innerHTML = html;
    // Toggled rather than added: the class would otherwise stick and every
    // later modal would open at queue width.
    document.querySelector(".modal")?.classList.toggle("modal--wide", !!opts.wide);
    document.getElementById("modal-overlay").classList.remove("hidden");
  }
  function closeModal(e) {
    if (e && e.target !== document.getElementById("modal-overlay")) return;
    document.getElementById("modal-overlay").classList.add("hidden");
  }
  function _hideModal() {
    document.getElementById("modal-overlay").classList.add("hidden");
  }

  // ── Navigation ─────────────────────────────────────────────────
  // Five destinations in the sidebar, each owning a handful of pages reached
  // from a rail across the top of the section. Nothing was lost in the
  // collapse: every page that used to sit in the flat list of fourteen is
  // still here, one level in, and every existing App.switchTab(...) call site
  // still works because switchTab remains the only thing that moves you.
  const SECTIONS = [
    { id: "today",  label: "Today",  tabs: [["today", "Work queue"]] },
    { id: "money",  label: "Money",  tabs: [
        ["dashboard", "Overview"], ["sales", "Sales"], ["botincome", "Bot income"],
        ["expenses", "Expenses"], ["reports", "Reports"]] },
    { id: "stock",  label: "Stock",  tabs: [
        ["inventory", "Inventory"], ["presales", "Presales"], ["listings", "eBay listings"]] },
    { id: "buying", label: "Buying", tabs: [
        ["orders", "Orders"], ["preorders", "Pre-orders"], ["fetcher", "Fetcher"],
        ["tracking", "Tracking"]] },
    { id: "tools",  label: "Tools",  tabs: [
        ["utilities", "Kmart stock"], ["feecalc", "Fee calculator"], ["settings", "Settings"]] },
  ];
  const SECTION_OF = {};
  SECTIONS.forEach(s => s.tabs.forEach(([t]) => { SECTION_OF[t] = s.id; }));
  // Where you were last inside each section, so coming back to Money does not
  // dump you on Overview every time.
  const _lastTab = {};

  // Tracking is shelved behind app.TRACKING_ENABLED, so its pane may not be on
  // the document at all. Rails are built from the panes that actually exist
  // rather than from the table above, or the button would render and then
  // throw the moment it was pressed.
  function _liveSections() {
    return SECTIONS
      .map(s => ({ id: s.id, label: s.label,
                   tabs: s.tabs.filter(([t]) => document.getElementById(`tab-${t}`)) }))
      .filter(s => s.tabs.length);
  }

  function switchSection(id) {
    const sec = _liveSections().find(s => s.id === id);
    if (!sec) return;
    switchTab(_lastTab[id] || sec.tabs[0][0]);
  }

  function _renderRail(name) {
    const el = document.getElementById("section-rail");
    if (!el) return;
    const sec = _liveSections().find(s => s.id === SECTION_OF[name]);
    // A rail of one is decoration; Today has nowhere else to go.
    if (!sec || sec.tabs.length < 2) { el.innerHTML = ""; el.hidden = true; return; }
    el.hidden = false;
    el.innerHTML = `<span class="rail-name">${esc(sec.label)}</span>` + sec.tabs.map(([t, label]) =>
      `<button class="rail-item${t === name ? " on" : ""}" data-rail="${t}"
               aria-current="${t === name ? "page" : "false"}"
               onclick="App.switchTab('${t}')">${esc(label)}</button>`).join("");
  }

  function switchTab(name) {
    document.querySelectorAll(".tab-pane").forEach(p => p.classList.remove("active"));
    document.querySelectorAll(".nav-item").forEach(b => b.classList.remove("active"));
    document.querySelectorAll(".mtab").forEach(b => b.classList.remove("active"));
    document.getElementById(`tab-${name}`).classList.add("active");
    // The sidebar tracks which section you are in; the rail tracks the page.
    const sec = SECTION_OF[name];
    if (sec) {
      _lastTab[sec] = name;
      document.querySelector(`.nav-sec[data-sec="${sec}"]`)?.classList.add("active");
      document.querySelector(`.mtab[data-sec="${sec}"]`)?.classList.add("active");
    }
    _renderRail(name);
    document.querySelector(".app-content")?.scrollTo(0, 0);
    if (name === "today")     { loadToday(); }
    // loadStats fills the money hero, which lives on this page — without it
    // the largest figure in the app renders blank.
    if (name === "dashboard") { loadDashboard(); loadStats(); }
    if (name === "orders")    { loadStats(); loadOrders(); }
    if (name === "inventory") { loadStats(); loadInventory(); }
    if (name === "sales")     { loadStats(); loadSalesTab(); }
    if (name === "preorders") { loadPreorders(); }
    if (name === "expenses")  { loadExpenses(); loadSubscriptions(); }
    if (name === "reports")   { loadReports(); }
    if (name === "listings")  { loadListings(); }
    // Tracking is shelved (app.TRACKING_ENABLED); its tab is not rendered, so
    // this only fires if it is switched back on.
    if (name === "tracking")  { if (document.getElementById("tracking-list")) loadTracking(); }
    if (name === "fetcher")   { _initFetcher(); }
    if (name === "presales")  { loadPresales(); }
    if (name === "botincome") { loadBotIncome(); }
    if (name === "settings")  { loadConfig(); pollEmailStatus(); loadEbaySettings(); _syncThemePicker(getTheme()); loadDemoControl(); loadAnthropicSettings(); loadProductCache(); refreshEbGamesStatus(); refreshDiscordStatus(); loadSyncStatus(); }
    if (name === "feecalc")   { _initFeeCalc(); }
    if (name === "utilities") { _initRecap(); }
  }

  // ── Today — the work queue ─────────────────────────────────────
  // Margin Mate used to open on a summary of what had already happened, and the
  // work itself was scattered: unmatched eBay sales behind a button on the
  // Settings page, presellable stock behind a tab, late arrivals behind another.
  // Twenty sold listings sat unrecorded for weeks because the page you land on
  // never said so. This is that page — what is still outstanding, in the order
  // it has to be done, actioned where it is listed.
  let _todayBusy = false;
  // How many queued sales Today shows before it asks. A queued line is a tall
  // thing -- picture, dropdown, unit count, two buttons -- so three is already
  // most of a screen; five buried the other three lanes entirely.
  const TODAY_REVIEW_CAP = 3;
  // What the sync last did. It lives next to the lane it fills, because an
  // empty matching lane means one of two opposite things -- everything is
  // matched, or the sync has not run since Tuesday -- and only this tells you
  // which.
  let _ebaySync = null;

  // "Synced 4 minutes ago" answers the question a timestamp only lets you work
  // out. Whether the sync is current is the whole point of showing it at all.
  function _ago(iso) {
    if (!iso) return null;
    const then = new Date(iso);
    if (isNaN(then)) return null;
    const mins = Math.round((Date.now() - then.getTime()) / 60000);
    if (mins < 1)    return "just now";
    if (mins < 60)   return `${mins} minute${mins === 1 ? "" : "s"} ago`;
    const hrs = Math.round(mins / 60);
    if (hrs < 24)    return `${hrs} hour${hrs === 1 ? "" : "s"} ago`;
    const days = Math.round(hrs / 24);
    return `${days} day${days === 1 ? "" : "s"} ago`;
  }

  function _greetingText() {
    const h = new Date().getHours();
    return h < 12 ? "Good morning" : h < 18 ? "Good afternoon" : "Good evening";
  }

  // One lane per kind of outstanding work. A lane with nothing in it collapses
  // to its header with a tick rather than disappearing, because a queue that
  // silently drops finished sections gives you no way to tell "done" from
  // "never loaded".
  function _lane(o) {
    const done = !o.count;
    return `<section class="lane${done ? " lane--done" : ""}" data-lane="${o.key}">
      <header class="lane-head">
        <span class="lane-count${done ? " lane-count--done" : ""}">${done ? "&#10003;" : o.count}</span>
        <div class="lane-titles">
          <h2 class="lane-title">${esc(done && o.doneTitle ? o.doneTitle : o.title)}</h2>
          <p class="lane-why">${done && o.doneWhy ? o.doneWhy : o.why}</p>
        </div>
        ${o.action || ""}
        ${o.link ? `<button class="lane-link" onclick="App.switchTab('${o.link[0]}')"
          >${esc(o.link[1])}<span aria-hidden="true"> &rarr;</span></button>` : ""}
      </header>
      ${done ? "" : `<div class="lane-body">${o.body}</div>`}
    </section>`;
  }

  async function loadToday() {
    if (_todayBusy) return;
    _todayBusy = true;
    const greet = document.getElementById("today-greeting");
    const when  = document.getElementById("today-date");
    if (greet) greet.textContent = _greetingText();
    if (when)  when.textContent = new Date().toLocaleDateString(_money.locale,
      { weekday: "long", day: "numeric", month: "long" });
    const host = document.getElementById("today-queue");
    if (host && !host.innerHTML.trim()) {
      host.innerHTML = `<div class="lane lane--loading"></div>`.repeat(3);
    }
    try {
      // Each request falls back on its own: one dead endpoint should cost you
      // that lane, not the whole page you land on.
      const [stats, review, cand, presales, orders, sync] = await Promise.all([
        api.get("/api/stats").catch(() => null),
        api.get("/api/review-items").catch(() => []),
        api.get("/api/presales/candidates").catch(() => ({})),
        api.get("/api/presales").catch(() => []),
        api.get("/api/orders").catch(() => []),
        api.get("/api/ebay/sync-status").catch(() => null),
      ]);
      _ebaySync = sync;
      // Into the same module state the Presales page keeps, not a private copy:
      // the Arrived button reads _presales to name what it is about to settle,
      // and from Today that list was empty, so the confirmation asked about
      // "this presale" arriving for "undefined" at "—" each.
      _reviewItems = review || [];
      _presaleGroups = (cand && cand.groups) || [];
      _presaleCandidates = (cand && cand.items) || [];
      _presales = presales || [];
      _renderTodayStrip(stats);
      _renderTodayQueue(presales || [], orders || []);
    } catch (e) {
      toast(e.message, "error");
    } finally { _todayBusy = false; }
  }

  // The strip is deliberately not the money hero. That figure is the point of
  // the Money section; here it is only context for the work below it, so it
  // gets one line and stays out of the way.
  function _renderTodayStrip(s) {
    const el = document.getElementById("today-strip");
    if (!el) return;
    if (!s) { el.innerHTML = ""; return; }
    const cells = [
      { label: "Net profit",  value: fmtMoney(s.profit),
        cls: (s.profit || 0) < 0 ? "red" : "green",
        sub: `${(s.margin_pct || 0).toFixed(0)}% margin` },
      { label: "Revenue",     value: fmtMoney(s.revenue), sub: "all time" },
      // Cash in hand for goods that haven't landed: not revenue until they
      // arrive, so it sits beside that figure rather than inside it.
      { label: "Presales held", value: fmtMoney(s.presales_held),
        sub: (s.presales_owed || 0) > 0
          ? `<span class="yellow">${fmtMoney(s.presales_owed)} still owed</span>`
          : `${s.presales_count || 0} presale${s.presales_count === 1 ? "" : "s"}` },
      { label: "Stock value", value: fmtMoney(s.inventory_value),
        sub: `${s.inventory_items} product${s.inventory_items === 1 ? "" : "s"}` },
      { label: "Bot income",  value: fmtMoney(s.bot_income),
        sub: (s.bot_income_unpaid || 0) > 0
          ? `<span class="yellow">${fmtMoney(s.bot_income_unpaid)} unpaid</span>` : "settled" },
    ];
    el.innerHTML = cells.map(c => `<div class="tstrip-cell">
        <span class="tstrip-label">${esc(c.label)}</span>
        <span class="tstrip-value ${c.cls || ""}">${c.value}</span>
        <span class="tstrip-sub">${c.sub}</span>
      </div>`).join("");
  }

  // One sentence under the lane, and it has to be honest about the failure
  // cases: a dead refresh token stops the sync silently, and the symptom is an
  // empty queue that looks exactly like a cleared one.
  function _syncLine() {
    const s = _ebaySync;
    if (!s) return `<span class="lane-note">Sync status unavailable.</span>`;
    if (!s.connected) return `<span class="lane-note">eBay is not connected —
      <button class="linkish" onclick="App.switchTab('settings')">connect it in Settings</button>
      and sold listings arrive here on their own.</span>`;
    if (s.needs_reconnect) return `<span class="lane-note red">Syncing has stopped: eBay
      rejected the saved token${s.last_auth_error ? ` (${esc(s.last_auth_error)})` : ""}.
      <button class="linkish" onclick="App.switchTab('settings')">Reconnect in Settings</button>.</span>`;
    const when = _ago(s.last_success_at);
    // A day is the threshold because that is roughly how long a sale can sit
    // unrecorded before you start reconciling from memory.
    const hours = s.last_success_at
      ? (Date.now() - new Date(s.last_success_at).getTime()) / 3600000 : Infinity;
    const stale = !s.auto || hours > 24;
    const auto = s.auto ? `checking every ${s.interval_minutes} min`
                        : `automatic checks are off`;
    // Postage from labels bought through eBay needs a permission older
    // connections never granted, and nothing else would say why it stays blank.
    const labels = s.postage_labels ? (s.labels_error ? ` · postage labels failed: ${esc(s.labels_error)}` : "")
      : ` · <button class="linkish" onclick="App.connectEbay()">reconnect eBay</button> to fill postage from your eBay labels`;
    return `<span class="lane-note${stale ? " warn" : ""}" id="today-sync-note">${
      when ? `Synced ${when}` : "Never synced"} · ${auto}${
      s.last_error ? ` · last attempt failed: ${esc(s.last_error)}` : ""}${labels}</span>`;
  }

  function _renderTodayQueue(presales, orders) {
    const host = document.getElementById("today-queue");
    if (!host) return;

    // 1. Unmatched eBay sales, the queue itself, inline. Nothing about these
    //    lines is recorded until you say what each one was, so this lane leads:
    //    it is the only one where the ledger is actually wrong.
    const matching = _lane({
      key: "match", count: _reviewItems.length,
      title: "Match sold listings",
      why: `eBay sold these. Until each is matched to a product, none of it is in
            your profit and none of it is out of your stock.<br>${_syncLine()}`,
      doneTitle: "Every sold listing is matched",
      doneWhy: `Nothing eBay has sent is waiting on you.<br>${_syncLine()}`,
      action: _ebaySync && _ebaySync.connected
        ? `<button class="lane-link" id="today-sync-btn" onclick="App.syncEbay()">&#8635; Sync eBay</button>`
        : "",
      body: `<div id="today-review">${_reviewQueueHtml(TODAY_REVIEW_CAP)}</div>`,
    });

    // 2. Stock you can sell before it lands.
    const groups = (_presaleGroups || []).filter(g => (g.available || 0) > 0);
    const presell = _lane({
      key: "presell", count: groups.length,
      title: "Ready to presell",
      why: "Shipped, or landing inside the window. Sell it now and the cost basis settles when it arrives.",
      doneTitle: "Nothing to presell",
      doneWhy: "Nothing has shipped or come inside the presale window yet.",
      link: ["presales", "Presales"],
      body: `<div class="qlist">${groups.slice(0, 8).map(g => {
        const lands = g.earliest_arrival
          ? `lands ${fmtDate(g.earliest_arrival)}${g.soonest_business_days != null
              ? ` &middot; ${g.soonest_business_days} business days` : ""}`
          : `<span class="yellow">no arrival date yet</span>`;
        return `<div class="qrow">
          <div class="qrow-main">
            <span class="qrow-title">${esc(g.product_name || "Unnamed product")}</span>
            <span class="qrow-meta">${g.available} free of ${g.quantity}${
              g.presold ? ` &middot; ${g.presold} already sold` : ""} &middot; ${
              esc((g.merchants || []).join(", "))} &middot; ${lands}${
              g.overdue ? ` &middot; <span class="red">overdue</span>` : ""}</span>
          </div>
          <button class="btn btn-ghost btn-sm" onclick="App.switchTab('presales')">Presell</button>
        </div>`;
      }).join("")}${groups.length > 8
        ? `<button class="qmore" onclick="App.switchTab('presales')">${groups.length - 8} more on Presales &rarr;</button>`
        : ""}</div>`,
    });

    // 3. Sold, not yet in your hands. These are promises to a buyer, so what is
    //    late matters more than what is merely open.
    const open  = (presales || []).filter(p => p.status === "presold");
    const late  = open.filter(p => p.release_date && daysUntil(p.release_date) < 0);
    const owing = open.filter(p => p.owed_applies && (p.owed || 0) > 0);
    const waiting = _lane({
      key: "waiting", count: open.length,
      title: "Presold, waiting to land",
      why: late.length
        ? `<span class="red">${late.length} past its release date.</span> Mark each arrived once it turns up and the sale settles itself.`
        : "Mark each arrived once it turns up and the sale settles itself.",
      doneTitle: "No open presales",
      doneWhy: "Everything you presold has landed and settled.",
      link: ["presales", "Presales"],
      body: `<div class="qlist">${open.slice(0, 8).map(p => {
        const overdue = p.release_date && daysUntil(p.release_date) < 0;
        return `<div class="qrow">
          <div class="qrow-main">
            <span class="qrow-title">${esc(p.customer || "Buyer")}${
              p.product_name ? ` <span class="qrow-dim">&mdash; ${esc(p.product_name)}</span>` : ""}</span>
            <span class="qrow-meta">${p.quantity} &times; ${fmtMoney(p.sale_price)}${
              p.sold_date ? ` &middot; sold ${fmtDate(p.sold_date)}` : ""}${
              p.release_date ? ` &middot; <span class="${overdue ? "red" : ""}">lands ${fmtDate(p.release_date)}</span>` : ""}${
              p.owed_applies && (p.owed || 0) > 0
                ? ` &middot; <span class="red">${fmtMoney(p.owed)} owed</span>` : ""}</span>
          </div>
          <span class="qrow-amt ${(p.profit || 0) < 0 ? "red" : "green"}">${_signedMoney(p.profit)}</span>
          <button class="btn btn-ghost btn-sm" onclick="App.markPresaleArrived(${p.id})">Arrived</button>
        </div>`;
      }).join("")}${open.length > 8
        ? `<button class="qmore" onclick="App.switchTab('presales')">${open.length - 8} more on Presales &rarr;</button>`
        : ""}${owing.length
        ? `<p class="qnote">${owing.length} presale${owing.length === 1 ? "" : "s"} still due ${
            fmtMoney(owing.reduce((n, p) => n + (p.owed || 0), 0))} on collection.</p>`
        : ""}</div>`,
    });

    // 4. What is on its way to you, soonest first, because the only question
    //    this lane answers is what lands next.
    const incoming = (orders || [])
      .filter(o => !["delivered", "cancelled"].includes(String(o.status || "").toLowerCase()))
      .map(o => ({ o, when: o.release_date || o.expected_arrival || o.estimated_delivery }))
      .filter(x => x.when)
      .sort((a, b) => String(a.when).localeCompare(String(b.when)));
    const landing = _lane({
      key: "landing", count: incoming.length,
      title: "Landing soon",
      why: "Bought and on its way. Nearest first.",
      doneTitle: "Nothing on its way",
      doneWhy: "No open order has a date on it.",
      link: ["orders", "Orders"],
      body: `<div class="qlist">${incoming.slice(0, 6).map(({ o, when }) => {
        const d = daysUntil(when);
        const isLate = d !== null && d < 0;
        return `<div class="qrow">
          <div class="qrow-main">
            <span class="qrow-title">${esc(o.item_description || o.order_number || "Order")}</span>
            <span class="qrow-meta">${esc(o.merchant || "")}${
              o.quantity ? ` &middot; ${o.quantity} unit${o.quantity === 1 ? "" : "s"}` : ""} &middot; <span class="${
              isLate ? "red" : ""}">${fmtDate(when)}${d === null ? ""
                : isLate ? ` &middot; ${Math.abs(d)}d late`
                : d === 0 ? " &middot; today" : ` &middot; ${d}d`}</span></span>
          </div>
          <span class="qrow-amt">${fmtMoney(o.amount)}</span>
        </div>`;
      }).join("")}${incoming.length > 6
        ? `<button class="qmore" onclick="App.switchTab('orders')">${incoming.length - 6} more on Orders &rarr;</button>`
        : ""}</div>`,
    });

    // 5. Shipped three weeks ago and nothing has said it landed. Some parcels
    //    cannot be followed -- a courier that turns lookups away, tracking
    //    emailed to another inbox, a code the courier has since expired -- so
    //    rather than leave them "on the way" for ever, they come here for you
    //    to say whether they arrived.
    const OVERDUE_DAYS = 21;
    const overdue = (orders || [])
      .filter(o => String(o.status || "").toLowerCase() === "shipped")
      .map(o => ({ o, days: -(daysUntil(String(o.shipped_date || o.order_date || "").slice(0, 10)) ?? 0) }))
      .filter(x => x.days > OVERDUE_DAYS)
      .sort((a, b) => b.days - a.days);
    const stalled = _lane({
      key: "overdue", count: overdue.length,
      title: "Shipped, never confirmed",
      why: `On its way for more than ${OVERDUE_DAYS} days with no delivery from the courier. If it arrived, mark it &mdash; that puts it into stock.`,
      doneTitle: "Nothing overdue",
      doneWhy: `Every parcel shipped in the last ${OVERDUE_DAYS} days or has been confirmed delivered.`,
      link: ["orders", "Orders"],
      body: `<div class="qlist">${overdue.map(({ o, days }) => `<div class="qrow">
          <div class="qrow-main">
            <span class="qrow-title">${esc(o.item_description || o.order_number || "Order")}</span>
            <span class="qrow-meta">${esc(o.merchant || "")} #${esc(o.order_number || "")}${
              o.carrier ? ` &middot; ${esc(o.carrier)}` : ""} &middot; <span class="red">shipped ${days}d ago</span></span>
          </div>
          <button class="btn btn-ghost btn-sm" onclick="App.markOrderArrived(${Number(o.id)})">Mark arrived</button>
        </div>`).join("")}</div>`,
    });

    // Only the lanes you can actually clear reach the sidebar badge. Landing
    // soon is a calendar, not work, and counting it would mean the number never
    // got to zero.
    const actionable = _reviewItems.length + groups.length + overdue.length;
    const badge = document.getElementById("nav-count-today");
    if (badge) { badge.hidden = !actionable; badge.textContent = actionable; }

    const nothing = !actionable && !open.length && !incoming.length;
    host.innerHTML = (nothing
      ? `<div class="today-clear">
           <div class="today-clear-mark">&#10003;</div>
           <h2>Nothing waiting</h2>
           <p>Every sold listing is matched, nothing is sitting unsold, and no order is in transit.</p>
           <button class="btn btn-primary btn-sm" onclick="App.switchSection('money')">See the money</button>
         </div>`
      : "") + matching + stalled + presell + waiting + landing;
  }

  async function markOrderArrived(id) {
    if (!confirm("Mark this order as arrived? Its goods go into stock.")) return;
    try {
      await api.put(`/api/orders/${id}`, { status: "delivered" });
      toast("Marked arrived — it is in stock now", "success");
      loadToday();
    } catch (e) { toast(e.message, "error"); }
  }

  // The matching queue renders in two places now — inline on Today, and in the
  // modal the eBay settings button still opens. Repaint whichever one is on
  // screen rather than assuming the modal; assuming it left Today stale after
  // every match, so a line you had just cleared looked like it had come back.
  // Matching a line creates a presale and consumes stock, and marking a presale
  // arrived moves it into inventory — so an action taken in one lane changes the
  // counts in the others. Repainting only the lane you touched left "Ready to
  // presell" and "Presold, waiting" showing the numbers from before the click.
  function _refreshToday() {
    if (document.getElementById("tab-today")?.classList.contains("active")) loadToday();
  }

  function _repaintReview() {
    const inline = document.getElementById("today-review");
    if (inline) inline.innerHTML = _reviewQueueHtml(TODAY_REVIEW_CAP);
    const overlay = document.getElementById("modal-overlay");
    if (overlay && !overlay.classList.contains("hidden")) {
      document.getElementById("modal-body").innerHTML = _reviewQueueHtml();
    }
  }

  // ── Stats ──────────────────────────────────────────────────────
  async function loadStats() {
    try {
      const s = await api.get("/api/stats");
      // Order stats sidebar counts
      document.getElementById("sc-all").textContent       = s.orders_total;
      document.getElementById("sc-preorder").textContent  = s.orders_preorder;
      document.getElementById("sc-confirmed").textContent = s.orders_confirmed;
      document.getElementById("sc-shipped").textContent   = s.orders_shipped;
      document.getElementById("sc-delivered").textContent = s.orders_delivered;
      document.getElementById("sc-cancelled").textContent = s.orders_cancelled;

      // Order stats cards
      document.getElementById("order-stats").innerHTML = [
        { label:"Total Orders",   value:s.orders_total,     icon:"≡",  cls:"",       accentCls:"stat-card--total"   },
        { label:"Confirmed",      value:s.orders_confirmed, icon:"○",  cls:"",       accentCls:"stat-card--confirm" },
        { label:"Shipped",        value:s.orders_shipped,   icon:"◎",  cls:"yellow", accentCls:"stat-card--ship"    },
        { label:"Delivered",      value:s.orders_delivered, icon:"●",  cls:"green",  accentCls:"stat-card--deliver" },
        { label:"Cancelled",      value:s.orders_cancelled, icon:"✕",  cls:"red",    accentCls:"stat-card--cancel"  },
      ].map((c,i) => statCard(c, i)).join("");
      _renderOrderValueStat();

      // Inventory stats — Stock Value is hero
      document.getElementById("inv-stats").innerHTML = [
        { label:"Products",    value:s.inventory_items,         icon:"◫", cls:"",       accentCls:"stat-card--total" },
        { label:"Stock Value", value:fmtMoney(s.inventory_value), icon:"◈", cls:"yellow", accentCls:"stat-card--inv stat-card--glow" },
      ].map((c,i) => statCard(c, i)).join("");

      _renderMoneyHero(s);

      // Sales stats — Net Profit is hero
      document.getElementById("sales-stats").innerHTML = [
        { label:"Revenue",  value:fmtMoney(s.revenue), icon:"↑",  cls:"green",                            accentCls:"stat-card--revenue" },
        { label:"Cost",     value:fmtMoney(s.cost),    icon:"↓",  cls:"yellow",                           accentCls:"stat-card--inv"     },
        // Net means net: product margin + service fees, less business expenses.
        { label:"Net Profit", value:fmtMoney(s.profit), icon: s.profit>=0?"↗":"↘", cls: s.profit>=0?"green":"red", accentCls:"stat-card--profit stat-card--glow",
          sub: s.bot_income || s.expenses_total
            ? `${fmtMoney(s.product_profit)} product${s.bot_income ? " + " + fmtMoney(s.bot_income) + " bot" : ""}${s.expenses_total ? " − " + fmtMoney(s.expenses_total) + " expenses" : ""}`
            : "" },
        { label:"Margin",   value:s.margin_pct.toFixed(1)+"%", icon:"%", cls: s.margin_pct>=0?"green":"red", accentCls:"stat-card--margin" },
      ].map((c,i) => statCard(c, i)).join("");

    } catch(e) { console.error(e); }
  }

  function statCard({label, value, icon, cls, accentCls, sub}, i) {
    return `<div class="stat-card ${accentCls||""}" style="animation-delay:${i*0.06}s">
      <div class="stat-card-top">
        <p class="stat-label">${label}</p>
        ${icon ? `<span class="stat-icon">${icon}</span>` : ""}
      </div>
      <p class="stat-value ${cls||""}">${value}</p>
      ${sub ? `<p class="stat-sub">${sub}</p>` : ""}
    </div>`;
  }

  // One figure leads the app, and it is the one that answers "am I ahead".
  // Underneath it, the parts that make it up — because the business is two
  // businesses, and no screen previously showed resale next to bot income.
  function _renderMoneyHero(s) {
    const el = document.getElementById("money-hero");
    if (!el || !s) return;
    const net = s.profit || 0;
    const part = (label, value, cls) =>
      `<span class="mh-part"><span class="mh-part-l">${label}</span>
        <b class="mh-part-v ${cls || ""}">${fmtMoney(value)}</b></span>`;
    el.innerHTML = `
      <p class="mh-label">Profit · financial year to date</p>
      <p class="mh-figure ${net < 0 ? "red" : ""}">${fmtMoney(net)}</p>
      <div class="holo-rule" aria-hidden="true"></div>
      <div class="mh-parts">
        ${part("Resale", s.product_profit)}
        ${s.bot_income ? part("Bot income", s.bot_income) : ""}
        ${s.expenses_total ? part("Expenses", -s.expenses_total, "yellow") : ""}
        ${part("In stock", s.inventory_value)}
        ${s.presales_held ? part("Presales held", s.presales_held) : ""}
        <span class="mh-part"><span class="mh-part-l">Margin</span>
          <b class="mh-part-v">${(s.margin_pct || 0).toFixed(1)}%</b></span>
      </div>`;
  }

  // ── Order filters ──────────────────────────────────────────────
  function setSidebarFilter(val, btn) {
    _filterStatus = val;
    document.querySelectorAll(".filter-pill[data-filter]").forEach(b => b.classList.remove("active"));
    btn?.classList.add("active");
    loadOrders();
  }

  function setSidebarMerchant(val, btn) {
    _filterMerchant = val;
    loadOrders();
  }

  function _merchantSelectChange() {
    _filterMerchant = document.getElementById("merchant-filter-select")?.value || "all";
    loadOrders();
  }

  // ── Orders ─────────────────────────────────────────────────────
  async function loadOrders() {
    const search = document.getElementById("f-search")?.value || "";
    const params = new URLSearchParams();
    if (_filterStatus   !== "all") params.set("status",   _filterStatus);
    if (_filterMerchant !== "all") params.set("merchant", _filterMerchant);
    if (search) params.set("search", search);

    const el = document.getElementById("orders-list");
    el.innerHTML = `<div class="empty-state"><div class="empty-state-icon">⏳</div><p>Loading…</p></div>`;

    try {
      _orders = await api.get("/api/orders?" + params);
      // Drop selections for orders the current filter hides, so a bulk delete
      // can never reach something you can't see.
      const visible = new Set(_orders.map(o => o.id));
      [..._selectedOrders].forEach(id => { if (!visible.has(id)) _selectedOrders.delete(id); });
      renderOrders();
      _updateBulkBar();
    } catch(e) { toast("Failed to load orders", "error"); }
  }

  function renderOrders() {
    const el = document.getElementById("orders-list");
    if (!el) return;
    if (!_orders.length) {
      el.innerHTML = emptyState("📭", "No orders yet", "Orders from your connected emails and eBay will appear here. Add one manually to get started.", { label: "+ Add Order", onclick: "App.openOrderModal()" });
    } else {
      el.innerHTML = `<div class="orders-list">${_orders.map((o,i) => renderOrder(o,i)).join("")}</div>`;
    }
    _renderOrderValueStat();
  }

  function _renderOrderValueStat() {
    const row = document.getElementById("order-stats");
    if (!row) return;
    const total = _orders.reduce((s, o) => s + (parseFloat(o.amount) || 0), 0);
    const label = _filterStatus === "all" ? "View Total" : `${_filterStatus.charAt(0).toUpperCase() + _filterStatus.slice(1)} Total`;
    let card = document.getElementById("order-value-stat");
    if (!card) {
      card = document.createElement("div");
      card.id = "order-value-stat";
      card.className = "stat-card";
      row.appendChild(card);
    }
    card.innerHTML = `
      <div class="stat-card-top">
        <p class="stat-label">${label}</p>
        <span class="stat-icon">💵</span>
      </div>
      <p class="stat-value green">${fmtMoney(total)}</p>`;
  }

  function renderOrderExpanded(o) {
    return `<div class="order-expanded">
      ${[
        { label:"Order #",    value: o.order_number || "—", mono:true },
        { label:"Order Date", value: fmtDate(o.order_date), mono:true },
        ...(o.release_date ? [{ label:"Release Date", value: fmtDate(o.release_date), mono:true }] : []),
        { label:"Merchant",   value: o.merchant || "—" },
        { label:"Quantity",   value: o.quantity ?? 1 },
        { label:"Amount",     value: fmtMoney(o.amount) },
        { label:"Tracking",   value: "__tracking__" },
        { label:"Carrier",    value: o.carrier || "—" },
        { label:"Notes",      value: o.notes || "—" },
      ].map(d => `<div>
        <p class="detail-label">${d.label}</p>
        <p class="detail-value${d.mono?" mono":""}">${d.value === "__tracking__" ? trackCell(o) : esc(d.value)}</p>
      </div>`).join("")}
    </div>`;
  }

  const MERCHANT_TAG_CLS = { Amazon:"m-amz", eBay:"m-eby", Target:"m-tgt", Kmart:"m-kmt", Shopify:"m-shf", BigW:"m-bgw" };

  // A pre-order's release date is the only date about it that matters — it was
  // bought months ago and the order date says nothing about when stock lands.
  // It lives on the linked preorder, not the order, and get_orders surfaces it
  // as release_date. The countdown is what makes the queue readable at a glance.
  function releaseChip(o) {
    if (!o.release_date) return "";
    const days = daysUntil(o.release_date);
    // Months once it is far out: "5 Mar 2027 (6mo)" is easier to place than a
    // bare 184, and every row keeps a countdown rather than only the near ones.
    const when = days === null ? ""
      : days < 0  ? "due"
      : days === 0 ? "today"
      : days === 1 ? "tomorrow"
      : days <= 60 ? `${days}d`
      : `${Math.round(days / 30)}mo`;
    const soon = days !== null && days >= 0 && days <= 14 ? " order-release--soon" : "";
    return `<span class="order-meta-sep">·</span><span class="order-release${soon}"
      title="Releases ${fmtDate(o.release_date)}">lands ${fmtDate(o.release_date)}${when ? ` (${when})` : ""}</span>`;
  }

  // How much of an order is already spoken for. Stock you have bought but
  // already sold is not stock you can sell again, and the Orders list was the
  // one place that still counted it as if it were.
  function commitChip(o) {
    const presold = o.presold || 0;
    if (!presold) return "";
    const ordered = Math.max(1, o.quantity || 1);
    const left = Math.max(0, ordered - presold);
    return `<span class="order-meta-sep">·</span><span class="order-commit${left ? "" : " order-commit--full"}"
      title="${presold} of ${ordered} already sold to a customer">${presold}/${ordered} sold${
      left ? ` · ${left} free` : ""}</span>`;
  }

  function daysUntil(dateStr) {
    const d = new Date(dateStr);
    if (isNaN(d)) return null;
    const today = new Date();
    // Compare calendar days, so "tomorrow" does not depend on the time of day.
    const a = Date.UTC(d.getFullYear(), d.getMonth(), d.getDate());
    const b = Date.UTC(today.getFullYear(), today.getMonth(), today.getDate());
    return Math.round((a - b) / 86400000);
  }

  function renderOrder(o, i) {
    const title     = o.item_description || o.email_subject || "Untitled Order";
    const checked   = _selectedOrders.has(o.id) ? "checked" : "";
    const abbrev    = MERCHANT_ABBREV[o.merchant] || (o.merchant||"?").slice(0,3).toUpperCase();
    const tagCls    = MERCHANT_TAG_CLS[o.merchant] || "m-def";
    // An order holding several products lists each with its own price; the
    // stitched "A; B ×2" title read as two of one thing.
    const lines     = (o.lines || []).length > 1 ? o.lines : null;
    const heading   = lines
      ? `<div class="order-lines">${lines.map(l => {
          const gone = l.cancelled >= l.quantity;
          const each = l.unit_price != null ? fmtMoney(l.unit_price * l.quantity) : "";
          return `<div class="order-line${gone ? " order-line--cancelled" : ""}" title="${esc(l.name)}">
            <span class="order-line-name">${esc(l.name)}</span>
            <span class="order-line-meta">${l.quantity > 1 ? `×${l.quantity} · ` : ""}${each}${gone ? " · cancelled" : ""}</span>
          </div>`;
        }).join("")}</div>`
      : `<div class="order-title" title="${esc(title)}">${esc(title)}</div>`;
    return `<div class="order-card" data-order-id="${o.id}" style="animation-delay:${i*0.03}s" onclick="App.toggleOrder(${o.id})">
      <div class="order-card-main">
        <div onclick="event.stopPropagation()" style="display:flex;align-items:center;justify-content:center">
          <input type="checkbox" class="order-cb" ${checked} onchange="App._onOrderSelect(${o.id},this.checked)" />
        </div>
        <div style="display:flex;align-items:center;justify-content:center">
          <span class="order-merchant-tag ${tagCls}">${abbrev}</span>
        </div>
        <div class="order-info">
          ${heading}
          <div class="order-meta">
            ${o.order_number ? `<span class="order-num">${esc(o.order_number)}</span><span class="order-meta-sep">·</span>` : ""}
            ${o.order_date   ? `<span class="order-date-m">${fmtDate(o.order_date)}</span>` : ""}
            ${o.quantity > 1 && !lines ? `<span class="order-meta-sep">·</span><span class="order-date-m">×${o.quantity}</span>` : ""}
            ${releaseChip(o)}
            ${commitChip(o)}
          </div>
        </div>
        <div class="order-right">
          ${o.amount ? `<span class="order-amount">${fmtMoney(o.amount)}</span>` : ""}
          ${badge(o.status)}
          <div class="order-actions" onclick="event.stopPropagation()">
            <button class="btn-icon" title="Duplicate" onclick="App.duplicateOrder(${o.id})">⧉</button>
            <button class="btn-icon" title="Edit"      onclick="App.openOrderModal(${o.id})">✏</button>
            <button class="btn-icon" title="Delete"    onclick="App.deleteOrder(${o.id})">🗑</button>
          </div>
        </div>
      </div>
    </div>`;
  }

  function toggleOrder(id) {
    const card = document.querySelector(`[data-order-id="${id}"]`);
    if (!card) return;

    const isOpen = _expanded === id;

    // Collapse any open card
    if (_expanded !== null) {
      const prev = document.querySelector(`[data-order-id="${_expanded}"]`);
      if (prev) {
        prev.classList.remove("expanded");
        const exp = prev.querySelector(".order-expanded");
        if (exp) exp.remove();
      }
    }

    if (isOpen) {
      _expanded = null;
    } else {
      _expanded = id;
      const order = _orders.find(o => o.id === id);
      if (order) {
        card.classList.add("expanded");
        card.insertAdjacentHTML("beforeend", renderOrderExpanded(order));
      }
    }
  }

  function openOrderModal(id = null) {
    const isEdit = id !== null;
    const go = async () => {
      let o = {};
      if (isEdit) {
        const all = await api.get("/api/orders");
        o = all.find(x => x.id === id) || {};
      }
      const merchants = ["Amazon","Target","Kmart","Shopify","BigW"];
      const statuses  = ["preorder","confirmed","shipped","delivered","cancelled","refunded"];

      const html = `<form id="order-form">
        <div class="form-row">
          <div class="form-group">
            <label class="label">Merchant</label>
            <input id="o-merchant" class="input input-full" list="merchant-list"
              required placeholder="e.g. Amazon, Nike, eBay…"
              value="${esc(o.merchant)}" />
            <datalist id="merchant-list">
              ${merchants.map(m => `<option value="${m}">`).join("")}
            </datalist>
          </div>
          <div class="form-group">
            <label class="label">Status</label>
            <select id="o-status" class="select input-full" onchange="App._trackingToggle()" required>
              ${statuses.map(s => `<option ${o.status===s?"selected":""} value="${s}">${s[0].toUpperCase()+s.slice(1)}</option>`).join("")}
            </select>
          </div>
        </div>
        <div class="form-group">
          <label class="label">Order Number</label>
          <input id="o-num" class="input input-full" placeholder="e.g. 123-4567890-1234567" value="${esc(o.order_number)}" />
        </div>
        <div class="form-group">
          <label class="label">Item Description</label>
          <input id="o-desc" class="input input-full" placeholder="What was ordered?" value="${esc(o.item_description)}" />
        </div>
        <div class="form-row">
          <div class="form-group">
            <label class="label">Amount (AUD)</label>
            <input id="o-amount" class="input input-full" type="number" step="0.01" value="${o.amount??""}" placeholder="0.00" />
          </div>
          <div class="form-group">
            <label class="label">Quantity</label>
            <input id="o-qty" class="input input-full" type="number" min="1" value="${o.quantity??1}" placeholder="1" />
          </div>
        </div>
        <div class="form-group">
          <label class="label">Order Date</label>
          <input id="o-date" class="input input-full" type="date" value="${(o.order_date||"").slice(0,10)}" />
        </div>
        <div id="tracking-fields" style="display:none">
          <div class="form-group">
            <label class="label">Tracking Number</label>
            <input id="o-tracking" class="input input-full" value="${esc(o.tracking_number)}" placeholder="e.g. JD000000000000000000" />
          </div>
          <div class="form-row">
            <div class="form-group">
              <label class="label">Carrier</label>
              <select id="o-carrier" class="select input-full">
                <option value="">Auto-detect</option>
                ${["Australia Post","StarTrack","Couriers Please","DHL","FedEx","UPS","Amazon Logistics","Sendle","Aramex/Fastway","TNT","Toll"]
                  .map(c => `<option ${o.carrier===c?"selected":""} value="${c}">${c}</option>`).join("")}
              </select>
            </div>
            <div class="form-group">
              <label class="label">Tracking URL</label>
              <input id="o-trackurl" class="input input-full" value="${esc(o.tracking_url)}" placeholder="https://…" />
            </div>
          </div>
        </div>
        <div class="form-group">
          <label class="label">Notes</label>
          <textarea id="o-notes" class="input input-full">${esc(o.notes)}</textarea>
        </div>
        <div class="form-actions">
          <button type="button" class="btn btn-ghost" onclick="App.closeModal()">Cancel</button>
          <button type="submit" class="btn btn-primary">${isEdit?"Save Changes":"Add Order"}</button>
        </div>
      </form>`;

      showModal(isEdit ? "Edit Order" : "Add Order", html);
      _trackingToggle();

      document.getElementById("order-form").onsubmit = async e => {
        e.preventDefault();
        const status = document.getElementById("o-status").value;
        const data = {
          merchant:         document.getElementById("o-merchant").value,
          order_number:     document.getElementById("o-num").value,
          status,
          item_description: document.getElementById("o-desc").value,
          amount:           parseFloat(document.getElementById("o-amount").value) || null,
          quantity:         parseInt(document.getElementById("o-qty").value) || 1,
          order_date:       document.getElementById("o-date").value,
          tracking_number:  document.getElementById("o-tracking").value || null,
          carrier:          document.getElementById("o-carrier").value  || null,
          tracking_url:     document.getElementById("o-trackurl").value || null,
          notes:            document.getElementById("o-notes").value,
        };
        try {
          let res;
          if (isEdit) res = await api.put(`/api/orders/${id}`, data);
          else        res = await api.post("/api/orders", data);
          // Set when the edit changed stock we couldn't safely rebuild
          // (e.g. units already sold) — the order saved, inventory didn't move.
          if (res && res.warning) toast(res.warning, "error");
          else toast(isEdit ? "Order updated" : "Order added", "success");
          _hideModal();
          loadOrders(); loadStats(); loadInventory();
        } catch(err) { toast(err.message, "error"); }
      };
    };
    go();
  }

  function _trackingToggle() {
    const s = document.getElementById("o-status")?.value;
    const tf = document.getElementById("tracking-fields");
    if (tf) tf.style.display = s === "shipped" ? "block" : "none";
  }

  async function deleteOrder(id) {
    if (!confirm("Delete this order?")) return;
    try {
      await api.del(`/api/orders/${id}`);
      _selectedOrders.delete(id);
      _updateBulkBar();
      toast("Deleted", "info");
      loadOrders(); loadStats();
    } catch(e) { toast(e.message, "error"); }
  }

  function _onOrderSelect(id, checked) {
    if (checked) _selectedOrders.add(id); else _selectedOrders.delete(id);
    _updateBulkBar();
  }

  function _updateBulkBar() {
    const bar   = document.getElementById("bulk-actions");
    const label = document.getElementById("selected-count-label");
    const n = _selectedOrders.size;
    if (bar) bar.style.display = n > 0 ? "flex" : "none";
    if (label) label.textContent = `${n} selected`;

    const btn = document.getElementById("select-all-btn");
    if (btn) {
      const all = _orders.length > 0 && _orders.every(o => _selectedOrders.has(o.id));
      btn.textContent = all ? "☐ Deselect all" : "☑ Select all";
    }
  }

  function toggleSelectAllOrders() {
    // Operates on what's currently shown, so it respects the active filters and
    // search rather than silently selecting orders you can't see.
    const all = _orders.length > 0 && _orders.every(o => _selectedOrders.has(o.id));
    if (all) _selectedOrders.clear();
    else _orders.forEach(o => _selectedOrders.add(o.id));
    document.querySelectorAll(".order-cb").forEach(cb => cb.checked = !all);
    _updateBulkBar();
  }

  function clearOrderSelection() {
    _selectedOrders.clear();
    _updateBulkBar();
    document.querySelectorAll(".order-cb").forEach(cb => cb.checked = false);
  }

  async function deleteSelectedOrders() {
    const n = _selectedOrders.size;
    if (!n) return;
    if (!confirm(`Delete ${n} order${n > 1 ? "s" : ""}? This cannot be undone.`)) return;
    try {
      await api.post("/api/orders/bulk-delete", { ids: [..._selectedOrders] });
      _selectedOrders.clear();
      _updateBulkBar();
      toast(`${n} order${n > 1 ? "s" : ""} deleted`, "info");
      loadOrders(); loadStats();
    } catch(e) { toast(e.message, "error"); }
  }

  async function bulkUpdateOrderStatus() {
    const status = document.getElementById("bulk-status-select")?.value;
    if (!status) { toast("Select a status first", "error"); return; }
    const n = _selectedOrders.size;
    if (!n) return;
    try {
      await api.post("/api/orders/bulk-update", { ids: [..._selectedOrders], status });
      _selectedOrders.clear();
      _updateBulkBar();
      document.getElementById("bulk-status-select").value = "";
      toast(`${n} order${n > 1 ? "s" : ""} updated to "${status}"`, "success");
      loadOrders(); loadStats();
    } catch(e) { toast(e.message, "error"); }
  }

  async function duplicateOrder(id) {
    try {
      await api.post(`/api/orders/${id}/duplicate`, {});
      toast("Order duplicated", "success");
      loadOrders(); loadStats();
    } catch(e) { toast(e.message, "error"); }
  }

  // ── Inventory ──────────────────────────────────────────────────
  let _invShowOutOfStock = false;
  let _invQuery = "";

  // Lower case, accents off: "pokemon" finds "Pokémon".
  function _fold(s) {
    return String(s || "").normalize("NFD").replace(/[\u0300-\u036f]/g, "").toLowerCase();
  }

  // Whether a product matches what was typed. Every word has to match --
  // "mega booster" is both -- and a word matches the name or the retailer,
  // or the initials of the name's words, because resellers say ETB, UPC and
  // BB far more than Elite Trainer Box, Ultra-Premium Collection and Booster
  // Bundle.
  function _invMatches(item, query) {
    const words = _fold(query).split(/\s+/).filter(Boolean);
    if (!words.length) return true;
    const name = _fold(item.product_name);
    const hay = `${name} ${_fold(item.retailer)}`;
    const initials = name.split(/[^a-z0-9]+/).filter(Boolean).map(w => w[0]).join("");
    return words.every(w => hay.includes(w) || (w.length >= 2 && /^[a-z]+$/.test(w) && initials.includes(w)));
  }

  function _invSearch(value) {
    _invQuery = value || "";
    _renderInventoryList();
  }

  function _invSearchKey(e) {
    if (e.key === "Escape" && e.target.value) {
      e.target.value = "";
      _invSearch("");
    }
  }

  function switchInvSubtab() {
    const btn = document.getElementById("inv-action-btn");
    if (btn) btn.innerHTML = `
      <button class="btn btn-ghost btn-sm" id="inv-oos-toggle" onclick="App._toggleOutOfStock()">
        ${_invShowOutOfStock ? "Hide out of stock" : "Show out of stock"}
      </button>
      <button class="btn btn-secondary btn-sm" onclick="App.openDuplicatesModal()">⧉ Find duplicates</button>
      <button class="btn btn-primary" onclick="App.openInventoryModal()">+ Add Item</button>`;
  }

  // ── Duplicate inventory rows ───────────────────────────────────
  // The same product bought from two retailers is worded differently, so it
  // lands as two rows with split stock and cost basis. Claude judges the
  // pairs; merging is destructive so the user confirms every one.
  let _dupes = null;

  function openDuplicatesModal() {
    _dupes = null;
    showModal("Duplicate products", `
      <p class="muted" style="font-size:12px;margin:0 0 12px">
        Checking your inventory for the same product listed twice…
      </p>
      <div id="dupe-body"><div class="skeleton" style="height:70px"></div></div>`);
    _scanDuplicates(false);
  }

  async function _scanDuplicates(recheck) {
    const box = () => document.getElementById("dupe-body");
    try {
      _dupes = await api.get(`/api/inventory/duplicates${recheck ? "?recheck=1" : ""}`);
    } catch (e) {
      if (box()) box().innerHTML = `<div class="banner">${esc(e.message)}</div>`;
      return;
    }
    _renderDuplicates();
  }

  function _renderDuplicates() {
    const box = document.getElementById("dupe-body");
    if (!box || !_dupes) return;
    const pairs = _dupes.pairs || [];

    const err = _dupes.error
      ? `<div class="banner" style="margin-bottom:10px">${esc(_dupes.error)}</div>` : "";

    if (!pairs.length) {
      box.innerHTML = `${err}
        <div class="empty" style="padding:18px;text-align:center">
          No duplicates found — checked ${_dupes.checked} similar pair${_dupes.checked === 1 ? "" : "s"}.
        </div>
        <div class="form-actions">
          <button type="button" class="btn btn-ghost" onclick="App.closeModal()">Close</button>
        </div>`;
      return;
    }

    const rows = pairs.map((p, i) => `
      <div class="card" style="padding:12px;margin-bottom:10px" id="dupe-${i}">
        <div style="display:flex;justify-content:space-between;gap:10px;align-items:flex-start">
          <div style="min-width:0">
            <div style="font-size:13px;font-weight:600">${esc(p.keep.product_name)}</div>
            <div class="muted" style="font-size:11px">
              keep · ${esc(p.keep.retailer || "—")} · ${p.keep.quantity || 0} in stock · ${fmtMoney(p.keep.cost_price)}
            </div>
            <div style="font-size:13px;margin-top:6px">${esc(p.drop.product_name)}</div>
            <div class="muted" style="font-size:11px">
              merge in · ${esc(p.drop.retailer || "—")} · ${p.drop.quantity || 0} in stock · ${fmtMoney(p.drop.cost_price)}
            </div>
          </div>
          <div style="text-align:right;white-space:nowrap">
            <span class="${p.unsure ? "yellow" : "green"}" style="font-size:11px">
              ${p.unsure ? "unsure" : "same product"} ${Math.round(p.confidence * 100)}%
            </span>
          </div>
        </div>
        ${p.reason ? `<div class="muted" style="font-size:11px;margin-top:6px">“${esc(p.reason)}”</div>` : ""}
        <div style="display:flex;gap:8px;margin-top:10px">
          <button class="btn btn-primary btn-sm" onclick="App.mergeDuplicate(${i})">Merge</button>
          <button class="btn btn-ghost btn-sm" onclick="App.swapDuplicate(${i})">↕ Keep the other</button>
          <button class="btn btn-ghost btn-sm" onclick="App.rejectDuplicate(${i})">Not the same</button>
        </div>
      </div>`).join("");

    box.innerHTML = `${err}
      <p class="muted" style="font-size:12px;margin:0 0 10px">
        ${pairs.length} to review · ${_dupes.checked} similar pair${_dupes.checked === 1 ? "" : "s"} checked${
          _dupes.asked ? `, ${_dupes.asked} sent to Claude` : " (all cached)"}.
        Merging keeps the stock, batches and sales of both.
      </p>
      ${rows}
      <div class="form-actions">
        <button type="button" class="btn btn-ghost" onclick="App.closeModal()">Close</button>
        <button type="button" class="btn btn-secondary" onclick="App._scanDuplicates(true)">Re-check with AI</button>
      </div>`;
  }

  function swapDuplicate(i) {
    const p = _dupes.pairs[i];
    [p.keep, p.drop] = [p.drop, p.keep];
    _renderDuplicates();
  }

  async function mergeDuplicate(i) {
    const p = _dupes.pairs[i];
    if (!confirm(`Merge "${p.drop.product_name}" into "${p.keep.product_name}"?\n\n`
                 + `Stock, batches and sales move across. This can't be undone.`)) return;
    try {
      const r = await api.post("/api/inventory/merge",
                               { keep_id: p.keep.id, drop_id: p.drop.id });
      toast(`Merged — ${r.quantity} in stock @ ${fmtMoney(r.cost_price)}`, "success");
      _dupes.pairs.splice(i, 1);
      // Any other suggested pair naming the row we just deleted is now stale.
      _dupes.pairs = _dupes.pairs.filter(
        q => q.keep.id !== p.drop.id && q.drop.id !== p.drop.id);
      _renderDuplicates();
      loadInventory(); loadStats();
    } catch (e) { toast(e.message, "error"); }
  }

  async function rejectDuplicate(i) {
    const p = _dupes.pairs[i];
    try {
      await api.post("/api/inventory/not-duplicate",
                     { name_a: p.keep.product_name, name_b: p.drop.product_name });
      _dupes.pairs.splice(i, 1);
      _renderDuplicates();
    } catch (e) { toast(e.message, "error"); }
  }

  function _toggleOutOfStock() {
    _invShowOutOfStock = !_invShowOutOfStock;
    _renderInventoryList();
    const btn = document.getElementById("inv-oos-toggle");
    if (btn) btn.textContent = _invShowOutOfStock ? "Hide out of stock" : "Show out of stock";
  }

  function _renderInventoryList() {
    const el = document.getElementById("inventory-list");
    if (!el) return;
    const matching = _inventory.filter(i => _invMatches(i, _invQuery));
    const visible = _invShowOutOfStock ? matching : matching.filter(i => i.quantity > 0);
    const outOfStockCount = matching.filter(i => i.quantity <= 0).length;
    const searching = !!_invQuery.trim();
    const count = document.getElementById("inv-search-count");
    if (count) count.textContent = searching
      ? `${visible.length} of ${(_invShowOutOfStock ? _inventory : _inventory.filter(i => i.quantity > 0)).length}` : "";

    if (!_inventory.length) {
      el.innerHTML = emptyState("📦", "No inventory yet", "Items are added automatically when orders are marked delivered, or add one manually.", { label: "+ Add Item", onclick: "App.openInventoryModal()" });
      return;
    }
    if (searching && !visible.length) {
      // Say why nothing shows: sold out is a different answer from not stocked.
      el.innerHTML = outOfStockCount
        ? emptyState("🔍", `Nothing in stock matches "${_invQuery.trim()}"`,
            `${outOfStockCount} out-of-stock product${outOfStockCount === 1 ? " matches" : "s match"}.`,
            { label: "Show out of stock", onclick: "App._toggleOutOfStock()" })
        : emptyState("🔍", `Nothing matches "${_invQuery.trim()}"`,
            "Try fewer words, or part of the name.");
      return;
    }
    if (!visible.length) {
      el.innerHTML = emptyState("📦", "All out of stock", "Every tracked item is currently at zero. Toggle below to view out-of-stock items.", { label: "Show out of stock", onclick: "App._toggleOutOfStock()" });
      return;
    }

    const oosNote = !_invShowOutOfStock && outOfStockCount > 0
      ? `<tr><td colspan="6" style="text-align:center;padding:10px;font-size:12px;color:var(--t4)">
           ${outOfStockCount} out-of-stock item${outOfStockCount !== 1 ? "s" : ""} hidden —
           <button onclick="App._toggleOutOfStock()" style="background:none;border:none;color:var(--t3);font-size:12px;cursor:pointer;text-decoration:underline">show</button>
         </td></tr>`
      : "";

    el.innerHTML = `<div class="ic-grid">
      ${visible.map(item => renderInventoryCard(item)).join("")}
    </div>${oosNote.replace("<tr>","<div style='grid-column:1/-1'>").replace("</tr>","</div>").replace(/<td[^>]*>/g,"").replace(/<\/td>/g,"")}`;
  }

  async function loadInventory() {
    _inventory = await api.get("/api/inventory").catch(() => []);
    _renderInventoryList();
    switchInvSubtab();
  }

  const SOURCE_BADGE_CLS = { Amazon:"ic-badge-amz", eBay:"ic-badge-eby", Target:"ic-badge-tgt", Kmart:"ic-badge-kmt", Shopify:"ic-badge-shf", BigW:"ic-badge-bgw" };

  function renderInventoryCard(item) {
    const qty = item.quantity || 0;
    const qtyValCls = qty === 0 ? "red" : qty <= 3 ? "yellow" : "green";
    const statusBadge = qty === 0
      ? `<span class="inv-status-outstock">Out of Stock</span>`
      : qty <= 3
        ? `<span class="inv-status-low">Low Stock</span>`
        : `<span class="inv-status-instock">In Stock</span>`;
    const srcCls = SOURCE_BADGE_CLS[item.retailer] || "ic-badge-src";
    const srcBadge = item.retailer
      ? `<span class="ic-badge ${srcCls}">${esc(item.retailer)}</span>`
      : "";
    // Most products have no picture, so the thumbnail removes itself on a 404.
    // Deliberately NOT loading="lazy": that defers the request, so for an
    // offscreen card the error never fires and an empty white tile sits there
    // forever. Inventory lists are small enough that eager loading is free.
    const thumb = `<img class="ic-thumb" alt=""
      src="/api/product-image?name=${encodeURIComponent(item.product_name || "")}"
      onerror="this.remove()" />`;
    return `<div class="ic">
      <div class="ic-head">
        <div class="ic-head-left">${srcBadge}</div>
        ${statusBadge}
      </div>
      <div class="ic-title-row">${thumb}<p class="ic-title">${esc(item.product_name)}</p></div>
      <div class="ic-stats">
        <div class="ic-stat">
          <span class="ic-stat-label">Cost</span>
          <span class="ic-stat-value">${fmtMoney(item.cost_price)}</span>
        </div>
        <div class="ic-stat">
          <span class="ic-stat-label">In Stock</span>
          <span class="ic-stat-value ${qtyValCls}">${qty}</span>
        </div>
        <div class="ic-actions">
          ${qty > 0 ? `<button class="btn-sell" onclick="App.openSaleModal(${item.id})">Sell</button>` : ""}
          ${qty > 0 ? `<button class="btn-opened" title="Opened it yourself: write it off as a loss"
                  onclick="App.openWriteOff(${item.id})">Opened</button>` : ""}
          <!-- Every product, not only the ten the best/worst tables happen to
               list. "Is this one still worth buying" is a question you ask of
               the thing in front of you. -->
          <button class="btn-icon" title="How this has been selling"
                  onclick="App.openProductPerformance(${item.id}, this.dataset.n)"
                  data-n="${esc(item.product_name || "")}">📈</button>
          <button class="btn-icon" title="Edit"   onclick="App.openInventoryModal(${item.id})">✏</button>
          <button class="btn-icon" title="Delete" onclick="App.deleteInventoryItem(${item.id})">🗑</button>
        </div>
      </div>
      <div class="ic-btn-row">
        <button class="ic-research-btn" onclick="App.openEbayResearch(${item.id})">
          <svg width="13" height="13" viewBox="0 0 15 15" fill="none"><circle cx="6.5" cy="6.5" r="4.5" stroke="currentColor" stroke-width="1.5"/><path d="M10 10l3 3" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"/></svg>
          Research
        </button>
        <button class="ic-list-btn" onclick="App.listFromInventory(${item.id})">
          <svg width="13" height="13" viewBox="0 0 15 15" fill="none"><path d="M7.6 1.5H12a1.5 1.5 0 0 1 1.5 1.5v4.4a1.5 1.5 0 0 1-.44 1.06l-5.1 5.1a1.5 1.5 0 0 1-2.12 0l-3.4-3.4a1.5 1.5 0 0 1 0-2.12l5.1-5.1A1.5 1.5 0 0 1 7.6 1.5Z" stroke="currentColor" stroke-width="1.4"/><circle cx="10.4" cy="4.6" r="1.1" fill="currentColor"/></svg>
          List on eBay
        </button>
      </div>
    </div>`;
  }

  async function listFromInventory(inventoryId) {
    try {
      const r = await api.post(`/api/listings/from-inventory/${inventoryId}`, {});
      if (r.reused) toast("Opened existing draft for this item", "info");
      await loadListings();
      openListingModal(r.listing.id);
    } catch (e) { toast(_apiErr(e), "error"); }
  }

  function openInventoryModal(id = null) {
    const isEdit = id !== null;
    const go = async () => {
      let item = {};
      if (isEdit) {
        const all = await api.get("/api/inventory");
        item = all.find(x => x.id === id) || {};
      }

      // Fetch suggestions from tracked order items (only for new items)
      let suggestions = [];
      if (!isEdit) {
        suggestions = await api.get("/api/inventory/suggestions").catch(() => []);
      }

      const suggestionsHtml = suggestions.length ? `
        <div class="form-group">
          <label class="label">From tracked orders <span style="color:var(--t4);font-weight:400">(click to pre-fill)</span></label>
          <div id="inv-suggestions" style="display:flex;flex-wrap:wrap;gap:6px;max-height:140px;overflow-y:auto;padding:4px 0">
            ${suggestions.map(s => `
              <button type="button" class="suggestion-chip" onclick="App._pickSuggestion(${JSON.stringify(esc(s.item_description))})">
                ${esc(s.item_description)}
              </button>`).join("")}
          </div>
        </div>` : "";

      const html = `<form id="inv-form">
        ${suggestionsHtml}
        <div class="form-group">
          <label class="label">Product Name *</label>
          <input id="i-name" class="input input-full" required placeholder="e.g. Nike Air Max 90" value="${esc(item.product_name)}" />
        </div>
        <div class="form-row">
          <div class="form-group">
            <label class="label">Retailer</label>
            <input id="i-retailer" class="input input-full" placeholder="e.g. Nike, Amazon" value="${esc(item.retailer)}" />
          </div>
          <div class="form-group">
            <label class="label">Order Number</label>
            <input id="i-ordernum" class="input input-full" placeholder="e.g. ORD-12345" value="${esc(item.order_number)}" />
          </div>
        </div>
        <div class="form-row">
          <div class="form-group">
            <label class="label">Quantity</label>
            <input id="i-qty" class="input input-full" type="number" min="0" value="${item.quantity??0}" required />
          </div>
          <div class="form-group">
            <label class="label">Cost Price (AUD)</label>
            <input id="i-cost" class="input input-full" type="number" step="0.01" value="${item.cost_price??""}" placeholder="0.00" oninput="App._invMargin()" />
          </div>
        </div>
        <div class="form-row">
          <div class="form-group">
            <label class="label">Sale Price (AUD)</label>
            <input id="i-sale" class="input input-full" type="number" step="0.01" value="${item.sale_price??""}" placeholder="0.00" oninput="App._invMargin()" />
          </div>
          <div class="form-group" style="display:flex;align-items:flex-end;padding-bottom:2px">
            <p id="i-margin-preview" class="hint" style="color:var(--green)"></p>
          </div>
        </div>
        <div class="form-group">
          <label class="label">Notes</label>
          <textarea id="i-notes" class="input input-full">${esc(item.notes)}</textarea>
        </div>
        <div class="form-actions">
          <button type="button" class="btn btn-ghost" onclick="App.closeModal()">Cancel</button>
          <button type="submit" class="btn btn-primary">${isEdit?"Save Changes":"Add Item"}</button>
        </div>
      </form>`;

      showModal(isEdit ? "Edit Item" : "Add Inventory Item", html);
      if (isEdit) _invMargin();

      document.getElementById("inv-form").onsubmit = async e => {
        e.preventDefault();
        const data = {
          product_name: document.getElementById("i-name").value,
          retailer:     document.getElementById("i-retailer").value  || null,
          order_number: document.getElementById("i-ordernum").value  || null,
          quantity:     parseInt(document.getElementById("i-qty").value)  || 0,
          cost_price:   parseFloat(document.getElementById("i-cost").value) || 0,
          sale_price:   parseFloat(document.getElementById("i-sale").value) || 0,
          notes:        document.getElementById("i-notes").value || null,
        };
        try {
          if (isEdit) await api.put(`/api/inventory/${id}`, data);
          else        await api.post("/api/inventory", data);
          toast(isEdit ? "Item updated" : "Item added", "success");
          _hideModal();
          loadInventory(); loadStats();
        } catch(err) { toast(err.message, "error"); }
      };
    };
    go();
  }

  function _pickSuggestion(name) {
    const el = document.getElementById("i-name");
    if (el) {
      el.value = name;
      el.focus();
      // Highlight active chip
      document.querySelectorAll(".suggestion-chip").forEach(c => {
        c.classList.toggle("active", c.textContent.trim() === name);
      });
    }
  }

  function _invMargin() {
    const cost = parseFloat(document.getElementById("i-cost")?.value) || 0;
    const sale = parseFloat(document.getElementById("i-sale")?.value) || 0;
    const el   = document.getElementById("i-margin-preview");
    if (!el) return;
    if (sale > 0) {
      const m = ((sale-cost)/sale*100).toFixed(1);
      const p = (sale-cost).toFixed(2);
      el.textContent = `Margin: ${m}%  ·  Profit: $${p}`;
      el.style.color = (sale-cost) >= 0 ? "var(--green)" : "var(--red)";
    } else { el.textContent = ""; }
  }

  // Opened it yourself. The units leave stock at what they actually cost --
  // the oldest lots first, as a sale would take them -- and that cost is
  // booked as a "Stock write-off" expense, so the loss shows in the profit
  // instead of the stock quietly shrinking. Deleting the product, the only
  // way to do this before, lost the cost entirely.
  function openWriteOff(id) {
    const item = _inventory.find(i => i.id === id);
    if (!item) return;
    const max = item.quantity || 0;
    showModal("Opened it yourself?", `<form id="wo-form">
      <p style="margin:0 0 14px;color:var(--t2)"><strong style="color:var(--text)">${esc(item.product_name)}</strong>
        <br><span style="font-size:12px;color:var(--t3)">${max} in stock</span></p>
      <div class="form-group">
        <label class="label">How many did you open?</label>
        <input id="wo-qty" class="input input-full" type="number" min="1" max="${max}" step="1" value="1"
               oninput="App._writeOffPreview(${id})" />
      </div>
      <p id="wo-preview" style="font-size:13px;color:var(--t3);margin:4px 0 16px">Working out what they cost…</p>
      <div class="form-actions">
        <button type="button" class="btn btn-ghost" onclick="App._hideModal()">Cancel</button>
        <button type="submit" id="wo-submit" class="btn btn-danger">Write off as a loss</button>
      </div>
    </form>`);
    document.getElementById("wo-form").onsubmit = async e => {
      e.preventDefault();
      const qty = parseInt(document.getElementById("wo-qty").value, 10);
      const btn = document.getElementById("wo-submit");
      btn.disabled = true;
      try {
        const r = await api.post(`/api/inventory/${id}/write-off`,
                                 { quantity: qty, reason: "Opened", date: _localToday() });
        _hideModal();
        toast(`Wrote off ${r.written_off} × ${item.product_name} — ${fmtMoney(r.cost)} booked as a loss`, "success");
        loadInventory(); loadStats();
      } catch (err) {
        toast(err.message, "error");
        btn.disabled = false;
      }
    };
    _writeOffPreview(id);
  }

  // The exact cost from the lots, asked of the server without writing it,
  // so the button says what the profit is about to lose.
  async function _writeOffPreview(id) {
    const el = document.getElementById("wo-preview");
    const qty = parseInt(document.getElementById("wo-qty")?.value, 10);
    const btn = document.getElementById("wo-submit");
    if (!el) return;
    if (!qty || qty < 1) { el.textContent = "Enter how many."; if (btn) btn.disabled = true; return; }
    try {
      const r = await api.post(`/api/inventory/${id}/write-off`, { quantity: qty, preview: true });
      el.innerHTML = `Takes ${qty} out of stock and books <strong class="red">${fmtMoney(r.cost)}</strong>
        as a Stock write-off expense.`;
      if (btn) btn.disabled = false;
    } catch (err) {
      el.innerHTML = `<span class="red">${esc(err.message)}</span>`;
      if (btn) btn.disabled = true;
    }
  }

  function _localToday() {
    const d = new Date();
    return new Date(d.getTime() - d.getTimezoneOffset() * 60000).toISOString().slice(0, 10);
  }

  async function deleteInventoryItem(id) {
    if (!confirm("Delete this item?")) return;
    try {
      await api.del(`/api/inventory/${id}`);
      toast("Deleted", "info");
      loadInventory(); loadStats();
    } catch(e) { toast(e.message, "error"); }
  }

  // ── Sales ──────────────────────────────────────────────────────
  let _sales = [];
  let _salesQuery = "";

  async function loadSalesTab() {
    _sales = await api.get("/api/sales").catch(() => []);
    _renderSales();
  }

  // Same rules as the inventory search -- every word must match, accents
  // ignored, ETB/UPC/BB by initials -- over what a sale is looked up by: the
  // product, where it sold, and the buyer or order number it was recorded
  // under (eBay's order id lives in the ref, a hand-entered one in the notes).
  function _saleMatches(sale, query) {
    const words = _fold(query).split(/\s+/).filter(Boolean);
    if (!words.length) return true;
    const name = _fold(sale.product_name);
    const hay = [name, sale.platform, sale.order_ref, sale.ebay_order_id, sale.tracking_number, sale.notes]
      .map(_fold).join(" ");
    const initials = name.split(/[^a-z0-9]+/).filter(Boolean).map(w => w[0]).join("");
    return words.every(w => hay.includes(w) || (w.length >= 2 && /^[a-z]+$/.test(w) && initials.includes(w)));
  }

  function _renderSales() {
    const el = document.getElementById("sales-list2");
    if (!el) return;
    const q = _salesQuery.trim();
    const shown = _sales.filter(s => _saleMatches(s, _salesQuery));
    const count = document.getElementById("sales-search-count");
    if (count) {
      // Searching one product is usually asking how it did, so say that too.
      const money = shown.reduce((a, s) => {
        const revenue = (s.sale_price || 0) * (s.quantity_sold || 0) + (s.shipping_charged || 0);
        a.revenue += revenue;
        a.profit += revenue - (s.cost_price || 0) * (s.quantity_sold || 0) - (s.shipping_cost || 0) - (s.fees || 0);
        return a;
      }, { revenue: 0, profit: 0 });
      count.textContent = q
        ? `${shown.length} of ${_sales.length}` + (shown.length
            ? ` · ${fmtMoney(money.revenue)} sold · ${money.profit >= 0 ? "+" : ""}${fmtMoney(money.profit)} profit` : "")
        : "";
    }
    if (q && _sales.length && !shown.length) {
      el.innerHTML = emptyState("🔍", `No sales match "${q}"`,
        "Try fewer words, or part of the name, a buyer or an order number.");
      return;
    }
    renderSalesList("sales-list2", shown);
  }

  function _salesSearch(value) {
    _salesQuery = value || "";
    _renderSales();
  }

  function _salesSearchKey(e) {
    if (e.key === "Escape" && e.target.value) {
      e.target.value = "";
      _salesSearch("");
    }
  }

  const PLATFORM_BADGE_CLS = {
    "ebay":                 "ic-badge-ebay",
    "facebook marketplace": "ic-badge-fb",
    "facebook":             "ic-badge-fb",
    "discord":              "ic-badge-fb",
    "gumtree":              "ic-badge-gumtree",
    "amazon":               "ic-badge-amazon",
    "depop":                "ic-badge-depop",
    "vinted":               "ic-badge-vinted",
    "jb hi-fi":             "ic-badge-jbhifi",
    "jbhifi":               "ic-badge-jbhifi",
    "in person":            "ic-badge-inperson",
  };

  function _platformBadge(platform) {
    if (!platform) return "";
    const cls = PLATFORM_BADGE_CLS[(platform||"").toLowerCase()] || "ic-badge-default";
    return `<span class="ic-badge ${cls}">${esc(platform)}</span>`;
  }

  // Cost, the fee bite, and what is left — as one strip. In reselling the only
  // number that matters is the gap between two others, and fees eat it
  // invisibly: an $8.00 sale keeping $1.05 reads as an ordinary row of figures
  // and reads as obviously bad as a bar. Shared by sales, presales and stock so
  // the same three colours mean the same three things everywhere.
  function spreadBar(cost, fee, net) {
    cost = Math.max(0, cost || 0); fee = Math.max(0, fee || 0);
    const gain = Math.max(0, net || 0);
    const total = cost + fee + gain;
    if (total <= 0) return "";
    const pct = v => (v / total * 100).toFixed(1) + "%";
    const loss = (net || 0) < 0;
    return `<div class="spread-bar" role="img"
      aria-label="cost ${fmtMoney(cost)}, fee ${fmtMoney(fee)}, ${loss ? "loss" : "profit"} ${fmtMoney(net || 0)}">
      <i class="sb-cost" style="width:${pct(cost)}"></i>
      <i class="sb-fee" style="width:${pct(fee)}"></i>
      <i class="${loss ? "sb-loss" : "sb-net"}" style="width:${pct(gain)}"></i>
    </div>`;
  }

  // Below about a fifth, a sale is barely worth the postage run — and that is
  // exactly the case that looks unremarkable as a number.
  function marginClass(m) { return m < 0 ? "red" : m < 0.10 ? "red" : m < 0.20 ? "yellow" : "green"; }

  function renderSalesList(elId, sales) {
    const el = document.getElementById(elId);
    if (!el) return;
    if (!sales.length) {
      el.innerHTML = emptyState("💵", "No sales yet", "Record your first sale to start tracking profit and margins.", { label: "+ Record Sale", onclick: "App.openSaleModal()" });
      return;
    }
    el.innerHTML = `<div class="ic-grid">${sales.map((s, i) => {
      const isPresale  = s.status === "presale";
      // Provisional: synced from eBay but not yet shipped, so our postage cost
      // is still unknown. Its margin is an estimate and must not read as
      // settled -- hence the tilde and the badge.
      const provisional = !!s.provisional;
      // Postage the buyer paid is money in, and is stored apart from
      // shipping_cost (what posting it cost us) so neither cancels the other out.
      const postage    = s.shipping_charged || 0;
      const revenue    = s.sale_price * s.quantity_sold + postage;
      const cost       = s.cost_price * s.quantity_sold;
      // Fees belong here: every other profit figure in the app nets them off
      // (the sale modal's preview, get_stats, the analytics and tax SQL), so
      // leaving them out made this card overstate every sale.
      const profit     = revenue - cost - (s.shipping_cost || 0) - (s.fees || 0);
      const margin     = revenue > 0 ? profit / revenue : 0;
      const borderCls  = profit < 0 ? "ic--profit-neg" : margin >= 0.15 ? "ic--profit-high" : "ic--profit-mid";
      const profitCls  = profit >= 0 ? "green" : "red";
      const profitStr  = `${provisional ? "~" : ""}${profit >= 0 ? "+" : ""}${fmtMoney(profit)}`;
      return `<div class="ic ${borderCls}" style="animation-delay:${i*0.03}s">
        <div class="ic-head">
          <div class="ic-head-left">
            ${_platformBadge(s.platform || s.order_ref)}
            ${isPresale ? `<span class="badge badge-presale"><span class="badge-dot"></span>Pre-sale</span>` : ""}
            ${s.source === "ebay" ? `<span class="ic-badge ic-badge-ebay" title="Pulled from eBay automatically, not entered by hand">Synced</span>` : ""}
            ${provisional ? `<span class="badge badge-provisional" title="Not shipped yet — postage cost unknown, so this margin is provisional"><span class="badge-dot"></span>Provisional</span>` : ""}
          </div>
          <span class="ic-date">${fmtDate(s.sale_date)}</span>
        </div>
        <p class="ic-title">${esc(s.product_name || "—")}${s.quantity_sold > 1 ? ` <span style="font-size:13px;font-weight:400;color:var(--t3)">×${s.quantity_sold}</span>` : ""}</p>
        ${spreadBar(cost, (s.fees || 0) + (s.shipping_cost || 0), profit)}
        <p class="spread-legend">
          <span>cost ${fmtMoney(cost)}</span>
          ${(s.fees || 0) ? `<span class="yellow">fee ${fmtMoney(s.fees)}</span>` : ""}
          ${s.shipping_cost != null ? `<span class="yellow"${s.postage_source === "ebay_label" ? ` title="From the postage label you bought through eBay"` : ""}>postage ${fmtMoney(s.shipping_cost)}</span>` : ""}
          <span class="${marginClass(margin)}">${(margin * 100).toFixed(0)}% margin</span>
        </p>
        <div class="ic-stats">
          <div class="ic-stat">
            <span class="ic-stat-label">Revenue</span>
            <span class="ic-stat-value">${fmtMoney(revenue)}</span>
          </div>
          <div class="ic-stat">
            <span class="ic-stat-label">Profit</span>
            <span class="ic-profit-pill ${profitCls}">${profitStr}</span>
          </div>
          <div class="ic-stat">
            <span class="ic-stat-label">Cost</span>
            <span class="ic-stat-value muted">${fmtMoney(cost)}</span>
          </div>
          <div class="ic-actions">
            ${isPresale ? `<button class="btn-fulfill" onclick="App.fulfillPresale(${s.id})">Fulfill</button>` : ""}
            <button class="btn-icon" title="Edit sale" aria-label="Edit sale" onclick="App.editSale(${s.id})">✎</button>
            <button class="btn-icon" title="Delete" onclick="App.deleteSale(${s.id})">🗑</button>
          </div>
        </div>
      </div>`;
    }).join("")}</div>`;
  }

  // ── Sale modal (multi-item) ────────────────────────────────────
  let _saleRowIds     = [];
  let _saleNextId     = 0;
  let _saleIsPresale  = false;
  let _saleRowFifoCost = {};   // rowId → total FIFO cost for selected qty

  function _invOptsHtml(preselectedId) {
    const inStock = _inventory.filter(i => i.quantity > 0);
    return [
      `<option value="">— select item —</option>`,
      ...inStock.map(i =>
        `<option value="${i.id}" data-cost="${i.cost_price}" data-sale="${i.sale_price}" ${i.id===preselectedId?"selected":""}>
          ${esc(i.product_name)} (${i.quantity} in stock)</option>`
      ),
    ].join("");
  }

  function _preorderOptsHtml() {
    return [
      `<option value="">— select pre-order —</option>`,
      ..._preorders.filter(p => p.status === "pending").map(p =>
        `<option value="${p.id}" data-cost="${p.unit_cost||0}" data-name="${esc(p.product_name)}">
          ${esc(p.product_name)}${p.order_number?" · "+esc(p.order_number):""} (qty: ${p.quantity})</option>`
      ),
    ].join("");
  }

  function _buildSaleRow(rowId, preselectedId) {
    const canRemove = _saleRowIds.length > 1;
    const opts = _saleIsPresale ? _preorderOptsHtml() : _invOptsHtml(preselectedId);
    const label = _saleIsPresale ? "Pre-order Item" : "Inventory Item";
    return `<div class="sale-multi-row" id="smr-${rowId}">
      <div class="sale-multi-row-top">
        <div class="form-group" style="flex:1;min-width:0">
          <label class="label">${label}</label>
          <select class="select input-full smr-item" id="smr-item-${rowId}"
            onchange="App._saleRowChange(${rowId})">${opts}</select>
          <p class="hint smr-hint" id="smr-hint-${rowId}"></p>
        </div>
        ${canRemove
          ? `<button type="button" class="btn-icon smr-remove" title="Remove" onclick="App._removeSaleRow(${rowId})">✕</button>`
          : `<span style="width:28px"></span>`}
      </div>
      <div class="form-row">
        <div class="form-group">
          <label class="label">Qty</label>
          <input class="input input-full smr-qty" id="smr-qty-${rowId}" type="number" min="1" value="1"
            oninput="App._saleRowChange(${rowId})" />
        </div>
        <div class="form-group">
          <label class="label">Total Price (AUD)</label>
          <input class="input input-full smr-price" id="smr-price-${rowId}" type="number" step="0.01"
            placeholder="0.00" oninput="App._saleTotalProfit()" />
        </div>
        <div class="form-group" style="display:flex;align-items:flex-end;padding-bottom:2px">
          <p class="hint smr-profit" id="smr-profit-${rowId}" style="white-space:nowrap"></p>
        </div>
      </div>
    </div>`;
  }

  function _saveSaleRowValues() {
    const saved = {};
    _saleRowIds.forEach(id => {
      saved[id] = {
        item:  document.getElementById(`smr-item-${id}`)?.value  || "",
        qty:   document.getElementById(`smr-qty-${id}`)?.value   || "1",
        price: document.getElementById(`smr-price-${id}`)?.value || "",
      };
    });
    return saved;
  }

  function _restoreSaleRowValues(saved) {
    Object.entries(saved).forEach(([id, v]) => {
      const itemEl  = document.getElementById(`smr-item-${id}`);
      const qtyEl   = document.getElementById(`smr-qty-${id}`);
      const priceEl = document.getElementById(`smr-price-${id}`);
      if (itemEl)  itemEl.value  = v.item;
      if (qtyEl)   qtyEl.value   = v.qty;
      if (priceEl) priceEl.value = v.price;
    });
  }

  function _renderSaleRows(preselectedId) {
    const c = document.getElementById("s-rows");
    if (!c) return;
    c.innerHTML = _saleRowIds.map(id => _buildSaleRow(id, preselectedId)).join("");
    _saleRowIds.forEach(id => _saleRowChange(id));
  }

  function _addSaleRow() {
    const saved = _saveSaleRowValues();
    _saleRowIds.push(_saleNextId++);
    _renderSaleRows();
    _restoreSaleRowValues(saved);
    // Re-fetch FIFO cost for restored rows (their selects now have correct values)
    Object.keys(saved).forEach(id => _saleRowChange(parseInt(id)));
  }

  function _removeSaleRow(rowId) {
    if (_saleRowIds.length <= 1) return;
    const saved = _saveSaleRowValues();
    _saleRowIds = _saleRowIds.filter(id => id !== rowId);
    delete _saleRowFifoCost[rowId];
    _renderSaleRows();
    _restoreSaleRowValues(saved);
    _saleRowIds.forEach(id => _saleRowChange(id));
  }

  function _saleRowChange(rowId) {
    const sel = document.getElementById(`smr-item-${rowId}`);
    if (!sel) return;
    const opt  = sel.options[sel.selectedIndex];
    const qty  = parseInt(document.getElementById(`smr-qty-${rowId}`)?.value) || 1;
    const hintEl = document.getElementById(`smr-hint-${rowId}`);

    if (!_saleIsPresale && opt.value) {
      const priceEl = document.getElementById(`smr-price-${rowId}`);
      if (priceEl && !priceEl.value && opt.dataset.sale)
        priceEl.value = (parseFloat(opt.dataset.sale) * qty).toFixed(2);
      const stock = parseInt(opt.text.match(/\((\d+) in stock\)/)?.[1] ?? "0");
      if (hintEl) {
        hintEl.textContent = stock === 0 ? "⚠ Out of stock" : `${stock} in stock`;
        hintEl.style.color = stock === 0 ? "var(--red)" : "var(--t4)";
      }
      // Fetch FIFO cost asynchronously
      const invId = parseInt(opt.value);
      delete _saleRowFifoCost[rowId];
      api.get(`/api/inventory/${invId}/fifo-cost?qty=${qty}`)
        .then(r => { _saleRowFifoCost[rowId] = r.total_cost; _saleTotalProfit(); })
        .catch(() => { _saleRowFifoCost[rowId] = parseFloat(opt.dataset.cost) * qty; _saleTotalProfit(); });
    } else {
      delete _saleRowFifoCost[rowId];
      if (hintEl) hintEl.textContent = "";
    }
    _saleTotalProfit();
  }

  function _saleTotalProfit() {
    let totalSale = 0, totalCost = 0;
    let anyPrice = false;
    const shipping = parseFloat(document.getElementById("s-shipping")?.value) || 0;
    const perRow   = _saleRowIds.length > 0 ? shipping / _saleRowIds.length : 0;

    // First pass reads the rows; the selling fee isn't known until the totals
    // are, and the profit shown must be after fees — it used to be before them,
    // so the headline figure disagreed with the breakdown right below it.
    const rows = _saleRowIds.map(id => {
      const sel   = document.getElementById(`smr-item-${id}`);
      const opt   = sel?.options[sel.selectedIndex];
      const price = parseFloat(document.getElementById(`smr-price-${id}`)?.value) || 0;
      const qty   = parseInt(document.getElementById(`smr-qty-${id}`)?.value) || 1;
      // Use FIFO cost if available, fall back to avg cost from option data
      const rowCost = _saleRowFifoCost[id] !== undefined
        ? _saleRowFifoCost[id]
        : (parseFloat(opt?.dataset.cost) || 0) * qty;
      totalSale += price;
      totalCost += rowCost;
      if (price) anyPrice = true;
      return { id, price, rowCost };
    });

    const fees = _renderSaleEbayFees(totalSale, totalCost, shipping, anyPrice);
    // Split evenly across rows, exactly as the save path does.
    const perRowFee = _saleRowIds.length > 0 ? fees / _saleRowIds.length : 0;

    let totalProfit = 0;
    rows.forEach(({ id, price, rowCost }) => {
      const profit = price - rowCost - perRow - perRowFee;
      totalProfit += profit;
      const pEl = document.getElementById(`smr-profit-${id}`);
      if (pEl && price) {
        pEl.textContent = `${profit>=0?"+":""}${fmtMoney(profit)}`;
        pEl.style.color = profit >= 0 ? "var(--green)" : "var(--red)";
      } else if (pEl) { pEl.textContent = ""; }
    });

    const el = document.getElementById("profit-preview");
    if (el) {
      if (!anyPrice) { el.innerHTML = ""; }
      else {
        const pos = totalProfit >= 0;
        el.innerHTML = `<div class="profit-preview ${pos?"pos":"neg"}">
          <span style="color:var(--t3);font-size:12px">${_saleRowIds.length > 1 ? "Total estimated profit" : "Estimated profit"}${fees > 0 ? " (after fees)" : ""}</span>
          <span style="font-size:16px;font-weight:700;color:${pos?"var(--green)":"var(--red)"}">${pos?"+":""}${fmtMoney(totalProfit)}</span>
        </div>`;
      }
    }
  }

  function _onFeeDiscountChange(value) {
    _saleFeeDiscount = parseFloat(value) || 0;
    // A promo change must recompute the fee even if it was auto-filled before,
    // so drop the manual flag unless the user actually typed a figure.
    _saleTotalProfit();
  }

  function _onFeesEdited() {
    // Once you type your own number we stop overwriting it, so an auto-fill
    // can never silently replace a fee you entered by hand.
    _saleFeesTouched = true;
    const hint = document.getElementById("s-fees-auto");
    if (hint) hint.textContent = "— manual";
    _saleTotalProfit();
  }

  // Returns the selling fee that will actually be saved, so the caller can
  // show profit after it.
  function _renderSaleEbayFees(totalSale, totalCost, shipping, anyPrice) {
    const box = document.getElementById("ebay-fee-preview");
    const feesEl = document.getElementById("s-fees");
    if (!box) return parseFloat(feesEl?.value) || 0;
    const platform = (document.getElementById("s-platform")?.value || "").toLowerCase();
    const isEbay = platform.includes("ebay");
    const hint = document.getElementById("s-fees-auto");

    box.style.display = isEbay && anyPrice ? "" : "none";
    if (!isEbay || !anyPrice) {
      // Leaving eBay (or no price yet): clear an auto-filled figure so a
      // Facebook sale doesn't silently carry eBay commission.
      if (feesEl && !_saleFeesTouched) feesEl.value = "";
      if (hint && !_saleFeesTouched) hint.textContent = "";
      // A hand-typed fee on a non-eBay sale is still saved, so still counts.
      return _saleFeesTouched ? (parseFloat(feesEl?.value) || 0) : 0;
    }

    const intl = !!document.getElementById("s-ebay-intl")?.checked;
    // The toggle only exists once the box has rendered; before then fall back
    // to the store default rather than reading `false` off a missing element.
    const promotedEl = document.getElementById("s-ebay-promoted");
    const promoted = promotedEl ? promotedEl.checked : _ebaySelling.ad_rate > 0;
    const fees = calcEbayFees({ salePrice: totalSale, intl, promoted,
                                fvfDiscount: _saleFeeDiscount / 100 });

    if (feesEl && !_saleFeesTouched) {
      feesEl.value = fees.totalFees.toFixed(2);
      if (hint) {
        hint.textContent = _saleFeeDiscount > 0
          ? `— auto, ${_saleFeeDiscount}% off fees`
          : `— auto (${planLabel(_ebaySelling.selling_plan)})`;
      }
    }

    // Honour a manual override in the preview, so the numbers shown match what
    // will actually be saved.
    const applied = _saleFeesTouched
      ? (parseFloat(feesEl?.value) || 0)
      : fees.totalFees;
    const netRevenue = totalSale - applied;
    const profit = netRevenue - totalCost - shipping;
    const pcls = profit >= 0 ? "green" : "red";

    const promo = _saleFeeDiscount > 0;
    box.innerHTML = `
      <label class="sale-intl-toggle">
        <input type="checkbox" id="s-ebay-intl" ${intl ? "checked" : ""} onchange="App._saleTotalProfit()" />
        International sale (+3% fee)
      </label>
      ${_ebaySelling.ad_rate > 0 ? `
      <label class="sale-intl-toggle" style="margin-top:4px">
        <input type="checkbox" id="s-ebay-promoted" ${promoted ? "checked" : ""}
               onchange="App._saleTotalProfit()" />
        Promoted sale (${adRateLabel(_ebaySelling.ad_rate)} ad fee)
      </label>` : ""}
      <label class="sale-intl-toggle" style="margin-top:4px">
        Fee promo
        <select id="s-fee-discount" class="select" style="margin-left:8px;padding:2px 6px;font-size:12px"
                onchange="App._onFeeDiscountChange(this.value)">
          ${FEE_DISCOUNTS.map(d =>
            `<option value="${d.v}" ${_saleFeeDiscount === d.v ? "selected" : ""}>${d.label}</option>`).join("")}
        </select>
      </label>
      <div class="sale-fee-rows">
        <div class="sfr"><span>Sale Price</span><span>${fmtMoney(totalSale)}</span></div>
        ${promo ? `
        <div class="sfr"><span>Final value fee</span><span>-${fmtMoney(fees.fvfBeforeDiscount)}</span></div>
        <div class="sfr"><span>Promo (${_saleFeeDiscount}% off)</span><span class="green">+${fmtMoney(fees.fvfDiscountAmount)}</span></div>` : ""}
        ${fees.adFee > 0 && !_saleFeesTouched ? `
        <div class="sfr"><span>Promoted Listings ad fee</span><span class="red">-${fmtMoney(fees.adFee)}</span></div>` : ""}
        <div class="sfr"><span>eBay Fees${_saleFeesTouched ? " (manual)" : ""}</span><span class="red">-${fmtMoney(applied)}</span></div>
        <div class="sfr"><span>Net Revenue</span><span class="green">${fmtMoney(netRevenue)}</span></div>
        <div class="sfr sfr-profit"><span>Profit</span><span class="${pcls}">${profit>=0?"+":""}${fmtMoney(profit)}</span></div>
      </div>
      <p class="sale-plan-label">Based on ${planLabel(_ebaySelling.selling_plan)}${
        promo ? ` · promo applies to the final value fee, not the ad fee` : ""}</p>`;
    return applied;
  }

  function _saleModeChange() {
    _saleIsPresale = document.getElementById("s-presale")?.checked || false;
    const hint   = document.getElementById("s-presale-hint");
    const submit = document.getElementById("s-submit");
    if (hint)   hint.textContent   = _saleIsPresale ? "Stock deducted when fulfilled" : "Stock deducted now";
    if (submit) submit.textContent = _saleIsPresale ? "Record Pre-sale" : "Record Sale";
    _renderSaleRows();
  }

  function openSaleModal(preselectedId = null) {
    const go = async () => {
      [_inventory, _preorders] = await Promise.all([
        api.get("/api/inventory").catch(() => []),
        api.get("/api/preorders").catch(() => []),
      ]);
      _saleRowIds      = [0];
      _saleNextId      = 1;
      _saleIsPresale   = false;
      _saleFeesTouched = false;
      _saleFeeDiscount = 0;
      _saleRowFifoCost = {};

      const today = new Date().toISOString().slice(0,10);
      const html = `<form id="sale-form">
        <div class="presale-toggle-row">
          <span class="label" style="margin:0">Pre-sale</span>
          <label class="toggle" style="margin-left:8px">
            <input type="checkbox" id="s-presale" onchange="App._saleModeChange()" />
            <span class="toggle-track"></span>
          </label>
          <span id="s-presale-hint" style="font-size:11px;color:var(--t4);margin-left:10px">Stock deducted now</span>
        </div>
        <div id="s-rows"></div>
        <button type="button" class="btn btn-ghost btn-sm" onclick="App._addSaleRow()" style="margin:4px 0 12px">+ Add Item</button>
        <div class="form-row">
          <div class="form-group">
            <label class="label">Shipping Cost (AUD) <span style="color:var(--t4);font-weight:400;font-size:11px">— total for this sale</span></label>
            <input id="s-shipping" class="input input-full" type="number" step="0.01" placeholder="0.00" oninput="App._saleTotalProfit()" />
          </div>
          <div class="form-group">
            <label class="label">Selling Fees (AUD) <span id="s-fees-auto" style="color:var(--t4);font-weight:400;font-size:11px"></span></label>
            <input id="s-fees" class="input input-full" type="number" step="0.01" placeholder="0.00"
                   oninput="App._onFeesEdited()" />
          </div>
        </div>
        <div id="profit-preview"></div>
        <div class="form-row" style="margin-top:12px">
          <div class="form-group">
            <label class="label">Sold On</label>
            <input id="s-platform" class="input input-full" list="platform-list" placeholder="e.g. eBay, Facebook" oninput="App._saleTotalProfit()" />
            <datalist id="platform-list">
              <option value="eBay"><option value="Facebook Marketplace">
              <option value="Gumtree"><option value="Amazon">
              <option value="Depop"><option value="Vinted">
              <option value="Instagram"><option value="In Person">
            </datalist>
          </div>
          <div class="form-group">
            <label class="label">Sale Date</label>
            <input id="s-date" class="input input-full" type="date" value="${today}" style="color-scheme:dark" />
          </div>
        </div>
        <div id="ebay-fee-preview" class="ebay-fee-preview" style="display:none"></div>
        <div class="form-group">
          <label class="label">Order / Reference Number</label>
          <input id="s-ref" class="input input-full" placeholder="Optional" />
        </div>
        <div class="form-group">
          <label class="label">Notes</label>
          <textarea id="s-notes" class="input input-full" placeholder="Optional"></textarea>
        </div>
        <div class="form-actions">
          <button type="button" class="btn btn-ghost" onclick="App.closeModal()">Cancel</button>
          <button type="submit" id="s-submit" class="btn btn-success">Record Sale</button>
        </div>
      </form>`;

      showModal("Record Sale", html);
      _renderSaleRows(preselectedId);

      document.getElementById("sale-form").onsubmit = async e => {
        e.preventDefault();
        const isPresale = document.getElementById("s-presale").checked;
        const platform  = document.getElementById("s-platform").value || null;
        const saleDate  = document.getElementById("s-date").value;
        const orderRef  = document.getElementById("s-ref").value || null;
        const notes     = document.getElementById("s-notes").value || null;
        const totalShipping = parseFloat(document.getElementById("s-shipping").value) || 0;
        const perRowShipping = _saleRowIds.length > 0
          ? Math.round(totalShipping / _saleRowIds.length * 100) / 100 : 0;
        // Fees are entered once for the whole sale; split per row like shipping
        // so a multi-item sale doesn't charge the full commission to each line.
        const totalFees = parseFloat(document.getElementById("s-fees")?.value) || 0;
        const perRowFees = _saleRowIds.length > 0
          ? Math.round(totalFees / _saleRowIds.length * 100) / 100 : 0;

        const rows = _saleRowIds.map(id => {
          const sel   = document.getElementById(`smr-item-${id}`);
          const opt   = sel?.options[sel.selectedIndex];
          return {
            selVal: sel?.value || "",
            selOpt: opt,
            qty:    parseInt(document.getElementById(`smr-qty-${id}`)?.value) || 1,
            price:  parseFloat(document.getElementById(`smr-price-${id}`)?.value) || 0,
          };
        });

        for (const row of rows) {
          if (!isPresale && !row.selVal) { toast("Select an inventory item for each row, or enable Pre-sale", "error"); return; }
          if (isPresale && !row.selVal)  { toast("Select a pre-order item for each row", "error"); return; }
          if (!row.price) { toast("Enter a sale price for each item", "error"); return; }
        }

        try {
          for (const row of rows) {
            const data = {
              inventory_id:  (!isPresale && row.selVal) ? parseInt(row.selVal) : null,
              preorder_id:   (isPresale && row.selVal)  ? parseInt(row.selVal) : null,
              product_name:  isPresale ? (row.selOpt?.dataset.name || null) : null,
              cost_price:    isPresale ? (parseFloat(row.selOpt?.dataset.cost) || 0) : undefined,
              quantity_sold:  row.qty,
              sale_price:     row.price,
              shipping_cost:  perRowShipping,
              fees:           perRowFees,
              sale_date:     saleDate,
              platform,
              order_ref:     orderRef,
              notes,
              status:        isPresale ? "presale" : "completed",
            };
            await api.post("/api/sales", data);
          }
          const n = rows.length;
          toast(isPresale
            ? `${n} pre-sale${n>1?"s":""} recorded`
            : `${n} sale${n>1?"s":""} recorded`, "success");
          _hideModal();
          loadInventory(); loadSalesTab(); loadStats();
        } catch(err) { toast(err.message, "error"); }
      };
    };
    go();
  }

  // stubs kept for any legacy inline references
  function _saleItemChange()        { _saleTotalProfit(); }
  function _saleProfit()            { _saleTotalProfit(); }
  function _presalePreorderChange() {}

  async function fulfillPresale(id) {
    document.getElementById("modal-title").textContent = "Fulfill Pre-sale";
    document.getElementById("modal-body").innerHTML = `
      <div class="form-group">
        <label class="label">Shipping Cost (AUD)</label>
        <input id="fulfill-shipping" class="input input-full" type="number" step="0.01" placeholder="0.00" />
        <p class="hint">Enter the shipping cost you paid — it will be subtracted from profit. Leave blank if none.</p>
      </div>
      <div class="form-actions">
        <button class="btn btn-ghost" onclick="App.closeModal()">Cancel</button>
        <button class="btn btn-success" onclick="App._doFulfill(${id})">Fulfill &amp; Deduct Stock</button>
      </div>`;
    document.getElementById("modal-overlay").classList.remove("hidden");
    document.getElementById("fulfill-shipping").focus();
  }

  async function _doFulfill(id) {
    const shipping = parseFloat(document.getElementById("fulfill-shipping")?.value) || 0;
    try {
      const res = await api.post(`/api/sales/${id}/fulfill`, { shipping_cost: shipping });
      closeModal();
      const msg = res.preorder_arrived
        ? "Pre-order marked arrived & stock added — pre-sale fulfilled"
        : "Pre-sale fulfilled — stock deducted";
      toast(msg, "success");
      loadInventory(); loadSalesTab(); loadStats(); loadPreorders();
    } catch(err) { toast(err.message, "error"); }
  }

  async function deleteSale(id) {
    if (!confirm("Delete this sale? Fulfilled sales will restore stock.")) return;
    try {
      await api.del(`/api/sales/${id}`);
      toast("Deleted", "info");
      loadInventory(); loadSalesTab(); loadStats();
    } catch(e) { toast(e.message, "error"); }
  }

  function editSale(id) {
    const s = _sales.find(row => Number(row.id) === Number(id));
    if (!s) { toast("Sale not found — refresh the Sales page", "error"); return; }
    const numeric = (value, places = 2) => value == null ? "" : Number(value).toFixed(places);
    const ebayNote = s.source === "ebay"
      ? `<p class="hint">This sale came from eBay. Any quantity, price, fee or buyer-shipping changes you save will be kept when eBay syncs again.</p>`
      : "";
    const html = `<form id="edit-sale-form">
      ${ebayNote}
      <div class="form-row">
        <div class="form-group">
          <label class="label" for="es-qty">Quantity</label>
          <input id="es-qty" class="input input-full" type="number" min="1" step="1" required value="${esc(s.quantity_sold || 1)}" />
        </div>
        <div class="form-group">
          <label class="label" for="es-price">Sale price per unit (AUD)</label>
          <input id="es-price" class="input input-full" type="number" min="0" step="0.01" required value="${numeric(s.sale_price)}" />
        </div>
      </div>
      <div class="form-row">
        <div class="form-group">
          <label class="label" for="es-shipping">Your postage cost (AUD)</label>
          <input id="es-shipping" class="input input-full" type="number" min="0" step="0.01" placeholder="Unknown" value="${numeric(s.shipping_cost)}" />
          <p class="hint">Leave blank if unknown; enter 0 only if postage was free.</p>
        </div>
        <div class="form-group">
          <label class="label" for="es-charged">Shipping buyer paid (AUD)</label>
          <input id="es-charged" class="input input-full" type="number" min="0" step="0.01" value="${numeric(s.shipping_charged)}" />
        </div>
      </div>
      <div class="form-row">
        <div class="form-group">
          <label class="label" for="es-fees">Selling fees (AUD)</label>
          <input id="es-fees" class="input input-full" type="number" min="0" step="0.01" value="${numeric(s.fees)}" />
        </div>
        <div class="form-group">
          <label class="label" for="es-date">Sale date</label>
          <input id="es-date" class="input input-full" type="date" value="${esc((s.sale_date || "").slice(0, 10))}" />
        </div>
      </div>
      <div class="form-row">
        <div class="form-group">
          <label class="label" for="es-platform">Platform</label>
          <input id="es-platform" class="input input-full" value="${esc(s.platform || "")}" />
        </div>
        <div class="form-group">
          <label class="label" for="es-ref">Order / reference</label>
          <input id="es-ref" class="input input-full" value="${esc(s.order_ref || "")}" />
        </div>
      </div>
      <div class="form-group">
        <label class="label" for="es-notes">Notes</label>
        <textarea id="es-notes" class="input input-full">${esc(s.notes || "")}</textarea>
      </div>
      <p class="hint">Changing quantity recalculates this sale’s cost using FIFO and updates stock. The product and sale status can’t be changed here.</p>
      <div class="form-actions">
        <button type="button" class="btn btn-ghost" onclick="App.closeModal()">Cancel</button>
        <button type="submit" class="btn btn-success">Save changes</button>
      </div>
    </form>`;
    showModal("Edit Sale", html);
    document.getElementById("edit-sale-form").onsubmit = async e => {
      e.preventDefault();
      const rawShipping = document.getElementById("es-shipping").value.trim();
      const body = {
        quantity_sold: parseInt(document.getElementById("es-qty").value, 10),
        sale_price: parseFloat(document.getElementById("es-price").value),
        shipping_cost: rawShipping === "" ? null : parseFloat(rawShipping),
        shipping_charged: parseFloat(document.getElementById("es-charged").value || "0"),
        fees: parseFloat(document.getElementById("es-fees").value || "0"),
        sale_date: document.getElementById("es-date").value || null,
        platform: document.getElementById("es-platform").value.trim() || null,
        order_ref: document.getElementById("es-ref").value.trim() || null,
        notes: document.getElementById("es-notes").value.trim() || null,
      };
      try {
        await api.put(`/api/sales/${id}`, body);
        closeModal();
        toast("Sale updated", "success");
        loadInventory(); loadSalesTab(); loadStats();
      } catch (err) { toast(err.message, "error"); }
    };
  }

  // ── Pre-orders ─────────────────────────────────────────────────
  async function loadPreorders() {
    const el = document.getElementById("preorder-list");
    if (el) el.innerHTML = `<div class="empty-state"><div class="empty-state-icon">⏳</div><p>Loading…</p></div>`;
    try {
      const [items, stats] = await Promise.all([
        api.get("/api/preorders"),
        api.get("/api/preorders/stats"),
      ]);
      _preorders = items;
      _renderPreorderStats(stats);
      _renderPreorders();
    } catch(e) { toast("Failed to load pre-orders", "error"); }
  }

  function _renderPreorderStats(s) {
    const el = document.getElementById("preorder-stats");
    if (!el) return;
    el.innerHTML = [
      { label:"Pending",          value: s.pending_count,         icon:"⏳", cls:"" },
      { label:"Arrived",          value: s.arrived_count,         icon:"✅", cls:"green" },
      { label:"Total Paid",       value: fmtMoney(s.total_paid),    icon:"💳", cls:"green" },
      { label:"Total Owed",       value: fmtMoney(s.total_owed),    icon:"💸", cls: s.total_owed > 0 ? "red" : "green" },
      { label:"Total Ordered",    value: fmtMoney(s.total_cost),    icon:"🛒", cls:"" },
      { label:"Pre-sales Owed",   value: fmtMoney(s.presales_owed), icon:"🏷️", cls: s.presales_owed > 0 ? "red" : "green" },
    ].map((c, i) => statCard(c, i)).join("");
  }

  function _renderPreorders() {
    const el = document.getElementById("preorder-list");
    if (!el) return;
    if (!_preorders.length) {
      el.innerHTML = emptyState("🛒", "No pre-orders yet", "Track stock you've paid for but not yet received. Add one or parse an order email.", { label: "+ Add Pre-order", onclick: "App.openPreorderModal()" });
      return;
    }
    el.innerHTML = `<div class="ic-grid">
      ${_preorders.map((p, i) => _renderPreorderCard(p, i)).join("")}
    </div>`;
  }

  function _preorderBadge(status) {
    const map = {
      pending:   ["badge-preorder-pending",   "Pending"],
      arrived:   ["badge-preorder-arrived",   "Arrived"],
      cancelled: ["badge-cancelled",          "Cancelled"],
    };
    const [cls, label] = map[status] || ["badge-confirmed", status];
    return `<span class="badge ${cls}"><span class="badge-dot"></span>${label}</span>`;
  }

  function _renderPreorderCard(p, i) {
    const pct      = p.total_cost > 0 ? Math.min((p.amount_paid / p.total_cost) * 100, 100) : 0;
    const owed     = p.amount_owed || 0;
    const fillCls  = pct >= 100 ? "po-fill-full" : "po-fill-part";
    return `<div class="ic" style="animation-delay:${i * 0.04}s">
      <div class="ic-head">
        <div class="ic-head-left">
          ${p.supplier ? `<span class="ic-badge ic-badge-src">${esc(p.supplier)}</span>` : ""}
        </div>
        ${_preorderBadge(p.status)}
      </div>

      <p class="ic-title">${esc(p.product_name)}</p>
      <p class="ic-sub-meta">
        Qty ${p.quantity || 1}${p.order_number ? ` · <span class="mono">${esc(p.order_number)}</span>` : ""}${p.expected_date ? ` · Due ${fmtDate(p.expected_date)}` : ""}
      </p>

      <div class="po-progress">
        <div class="po-progress-track"><div class="po-progress-fill ${fillCls}" style="width:${pct.toFixed(1)}%"></div></div>
        <span class="po-progress-label">${pct.toFixed(0)}% paid</span>
      </div>

      <div class="ic-stats" style="border-top:1px solid var(--b1);padding-top:12px;margin-top:4px">
        <div class="ic-stat">
          <span class="ic-stat-label">Total</span>
          <span class="ic-stat-value">${fmtMoney(p.total_cost)}</span>
        </div>
        <div class="ic-stat">
          <span class="ic-stat-label">Paid</span>
          <span class="ic-stat-value green">${fmtMoney(p.amount_paid)}</span>
        </div>
        <div class="ic-stat">
          <span class="ic-stat-label">Owed</span>
          <span class="ic-stat-value ${owed > 0 ? "red" : "green"}">${fmtMoney(owed)}</span>
        </div>
        <div class="ic-actions">
          ${p.status === "pending"
            ? `<button class="btn btn-ghost btn-sm" onclick="App.openPreorderPaymentModal(${p.id})" title="Record a payment against this pre-order">$ Pay</button>
               <button class="btn btn-success btn-sm" onclick="App.markPreorderArrived(${p.id})" title="Mark as arrived and add to inventory">✓ Arrived</button>`
            : ""}
          <button class="btn-icon" title="Duplicate" onclick="App.duplicatePreorder(${p.id})">⧉</button>
          <button class="btn-icon" title="Edit"      onclick="App.openPreorderModal(${p.id})">✏</button>
          <button class="btn-icon" title="Delete"    onclick="App.deletePreorder(${p.id})">🗑</button>
        </div>
      </div>
      ${p.notes ? `<div style="padding-top:10px;border-top:1px solid var(--b1);color:var(--t3);font-size:12px;line-height:1.5">${esc(p.notes)}</div>` : ""}
    </div>`;
  }

  // ── Email import for pre-orders ─────────────────────────────────
  function openPasteEmailModal() {
    showModal("Parse Email", `
      <div class="form-group">
        <label class="label">Paste email content</label>
        <textarea id="paste-email-text" class="input input-full"
          style="min-height:180px;font-size:12px;font-family:'DM Mono',monospace"
          placeholder="Paste the full email text here…"></textarea>
      </div>
      <div class="form-actions">
        <button type="button" class="btn btn-ghost" onclick="App.closeModal()">Cancel</button>
        <button type="button" class="btn btn-primary" onclick="App._extractPastedEmail()">Extract</button>
      </div>`);
  }

  async function _extractPastedEmail() {
    const text = document.getElementById("paste-email-text")?.value || "";
    if (!text.trim()) { toast("Paste some email text first", "error"); return; }
    try {
      const prefill = await api.post("/api/preorders/parse-email", { text });
      _hideModal();
      openPreorderModal(null, prefill);
    } catch(e) { toast(e.message, "error"); }
  }

  function openScanEmailsModal() {
    const today = new Date().toISOString().slice(0, 10);
    const weekAgo = new Date(Date.now() - 7 * 864e5).toISOString().slice(0, 10);
    showModal("Scan Emails for Pre-orders", `
      <p style="color:var(--t3);font-size:13px;margin-bottom:16px">
        Scans your inbox in the selected date range and extracts any emails that look like purchase orders.
      </p>
      <div class="form-row">
        <div class="form-group">
          <label class="label">From</label>
          <input id="scan-from" class="input input-full" type="date" value="${weekAgo}" style="color-scheme:dark" />
        </div>
        <div class="form-group">
          <label class="label">To</label>
          <input id="scan-to" class="input input-full" type="date" value="${today}" style="color-scheme:dark" />
        </div>
      </div>
      <div class="form-group">
        <label class="label">Subject keyword <span style="color:var(--t5);font-weight:400">(optional — leave blank to scan all)</span></label>
        <input id="scan-keyword" class="input input-full" placeholder="e.g. order, invoice, purchase" />
      </div>
      <div class="form-actions">
        <button type="button" class="btn btn-ghost" onclick="App.closeModal()">Cancel</button>
        <button type="button" class="btn btn-primary" id="scan-btn" onclick="App._runEmailScan()">Scan Emails</button>
      </div>`);
  }

  async function _runEmailScan() {
    const from_date = document.getElementById("scan-from")?.value;
    const to_date   = document.getElementById("scan-to")?.value;
    const keyword   = document.getElementById("scan-keyword")?.value || "";
    if (!from_date || !to_date) { toast("Select a date range", "error"); return; }

    const btn = document.getElementById("scan-btn");
    if (btn) { btn.disabled = true; btn.textContent = "Scanning…"; }
    document.getElementById("modal-body").innerHTML =
      `<div class="empty-state"><div class="empty-state-icon" style="font-size:32px">📬</div><p>Scanning emails…</p></div>`;

    try {
      const results = await api.post("/api/preorders/scan-emails", { from_date, to_date, keyword });
      _showScanResults(results);
    } catch(e) {
      toast(e.message, "error");
      _hideModal();
    }
  }

  function _showScanResults(results) {
    document.getElementById("modal-title").textContent = `Found ${results.length} potential order${results.length !== 1 ? "s" : ""}`;
    if (!results.length) {
      document.getElementById("modal-body").innerHTML =
        `<div class="empty-state"><div class="empty-state-icon">📭</div><p>No order emails found in that range.</p><div class="form-actions" style="justify-content:center;margin-top:16px"><button class="btn btn-ghost" onclick="App.closeModal()">Close</button></div></div>`;
      return;
    }

    const rows = results.map((r, i) => `
      <label class="scan-result-row">
        <input type="checkbox" class="scan-cb" data-idx="${i}" checked />
        <div class="scan-result-info">
          <div class="scan-result-subject">${esc(r._subject || "No subject")}</div>
          <div class="scan-result-meta">
            <span>${esc(r._from || "")}</span>
            <span style="color:var(--t5)">·</span>
            <span>${esc(r._date || "")}</span>
          </div>
          <div class="scan-result-extracted">
            ${r.order_number  ? `<span class="scan-tag">🔢 ${esc(r.order_number)}</span>` : ""}
            ${r.product_name  ? `<span class="scan-tag">📦 ${esc(r.product_name.slice(0, 40))}</span>` : ""}
            ${r.unit_cost     ? `<span class="scan-tag">💵 ${fmtMoney(r.unit_cost)}</span>` : ""}
            ${r.supplier      ? `<span class="scan-tag">🏪 ${esc(r.supplier)}</span>` : ""}
          </div>
        </div>
      </label>`).join("");

    document.getElementById("modal-body").innerHTML = `
      <div style="max-height:400px;overflow-y:auto;margin-bottom:16px">
        <div style="display:flex;flex-direction:column;gap:6px">${rows}</div>
      </div>
      <div style="display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap">
        <label style="font-size:12px;color:var(--t3);cursor:pointer">
          <input type="checkbox" id="scan-check-all" checked onchange="App._scanToggleAll(this.checked)" style="margin-right:6px" />
          Select all
        </label>
        <div style="display:flex;gap:8px">
          <button class="btn btn-ghost" onclick="App.closeModal()">Cancel</button>
          <button class="btn btn-primary" onclick="App._importScannedPreorders(${JSON.stringify(esc(JSON.stringify(results)))})">
            Create Pre-orders
          </button>
        </div>
      </div>`;

    // Store results on window for the import step
    window._scanResults = results;
  }

  function _scanToggleAll(checked) {
    document.querySelectorAll(".scan-cb").forEach(cb => cb.checked = checked);
  }

  async function _importScannedPreorders() {
    const selected = [...document.querySelectorAll(".scan-cb:checked")]
      .map(cb => window._scanResults[parseInt(cb.dataset.idx)])
      .filter(Boolean);
    if (!selected.length) { toast("Select at least one email", "error"); return; }

    let created = 0;
    for (const r of selected) {
      try {
        await api.post("/api/preorders", {
          product_name:  r.product_name  || r._subject || "Unknown",
          supplier:      r.supplier      || null,
          order_number:  r.order_number  || null,
          quantity:      r.quantity      || 1,
          unit_cost:     r.unit_cost     || 0,
          amount_paid:   0,
          expected_date: r.expected_date || null,
          status:        "pending",
          notes:         `Imported from: ${r._subject || ""}`.trim(),
        });
        created++;
      } catch(e) { /* skip failed rows */ }
    }
    _hideModal();
    toast(`Created ${created} pre-order${created !== 1 ? "s" : ""}`, "success");
    loadPreorders();
  }

  // ── Discord reminders ───────────────────────────────────────────
  async function refreshDiscordStatus() {
    const el = document.getElementById("discord-status");
    if (!el) return;
    try {
      const s = await api.get("/api/discord/status");
      el.textContent = s.configured
        ? `Webhook set${s.expenses_configured ? " (separate expenses channel)" : ""} — daily check at ${String(s.hour).padStart(2, "0")}:00${s.enabled ? "" : " (disabled)"}.`
        : "No webhook yet — paste one below to start getting reminders.";
      const hour = document.getElementById("dc-hour");
      const en = document.getElementById("dc-enabled");
      if (hour) hour.value = s.hour;
      if (en) en.value = s.enabled ? "1" : "0";
    } catch { el.textContent = ""; }
  }

  async function saveDiscordSettings() {
    const discord = {
      enabled: document.getElementById("dc-enabled").value === "1",
      hour: parseInt(document.getElementById("dc-hour").value) || 9,
    };
    // Blank means "leave the stored URL alone" — same rule as the other secrets
    const url = document.getElementById("dc-webhook").value.trim();
    const exp = document.getElementById("dc-webhook-exp").value.trim();
    if (url) discord.webhook_url = url;
    if (exp) discord.expenses_webhook_url = exp;
    try {
      await api.put("/api/config", { discord });
      document.getElementById("dc-webhook").value = "";
      document.getElementById("dc-webhook-exp").value = "";
      toast("Discord settings saved", "success");
      refreshDiscordStatus();
    } catch (e) { toast(e.message, "error"); }
  }

  async function testDiscord() {
    try {
      await api.post("/api/discord/test", {});
      toast("Test message sent — check your channel", "success");
    } catch (e) { toast(e.message, "error"); }
  }

  async function runRemindersNow() {
    toast("Checking reminders…", "info");
    try {
      const r = await api.post("/api/reminders/run", {});
      const total = (r.presell || 0) + (r.subscription || 0);
      toast(total
        ? `Sent ${r.presell} presell + ${r.subscription} subscription alert(s)`
        : "Nothing due right now", total ? "success" : "info");
    } catch (e) { toast(e.message, "error"); }
  }

  // ── Subscriptions ───────────────────────────────────────────────
  let _subscriptions = [];

  async function loadSubscriptions() {
    const el = document.getElementById("subscription-list");
    if (!el) return;
    try { _subscriptions = await api.get("/api/subscriptions"); }
    catch (e) { el.innerHTML = `<div class="empty">${esc(e.message)}</div>`; return; }

    if (!_subscriptions.length) {
      el.innerHTML = `<div class="empty"><strong>No subscriptions yet</strong>
        Add your recurring costs to get a Discord nudge before each charge.</div>`;
      return;
    }
    el.innerHTML = `<div class="ic-grid">${_subscriptions.map((s, i) => {
      const due = s.next_charge_date ? _daysUntil(s.next_charge_date) : null;
      const soon = due !== null && due <= 7;   // includes overdue (negative)
      return `<div class="ic" style="animation-delay:${i * 0.04}s">
        <div class="ic-head">
          <div class="ic-head-left">
            <span class="ic-badge ic-badge-src">${esc(s.cycle || "monthly")}</span>
          </div>
          ${s.active ? "" : `<span class="badge">Paused</span>`}
        </div>
        <p class="ic-title">${esc(s.name)}</p>
        <p class="ic-sub-meta">
          ${s.next_charge_date
            ? `Charges ${fmtDate(s.next_charge_date)}${due !== null
                ? ` · <span class="${soon ? "red" : ""}">${_dueLabel(due)}</span>` : ""}`
            : "No charge date set"}
        </p>
        <div class="ic-stats" style="border-top:1px solid var(--b1);padding-top:12px;margin-top:4px">
          <div class="ic-stat">
            <span class="ic-stat-label">Amount</span>
            <span class="ic-stat-value">${fmtMoney(s.amount)}</span>
          </div>
          <div class="ic-actions">
            ${s.next_charge_date
              ? `<button class="btn btn-ghost btn-sm" onclick="App.advanceSubscription(${s.id})" title="Charge has gone through — roll to the next cycle">↻ Next cycle</button>`
              : ""}
            <button class="btn-icon" title="Edit"   onclick="App.openSubscriptionModal(${s.id})">✏</button>
            <button class="btn-icon" title="Delete" onclick="App.deleteSubscription(${s.id})">🗑</button>
          </div>
        </div>
      </div>`;
    }).join("")}</div>`;
  }

  function _dueLabel(due) {
    // A past charge date is normal between the charge and the next app launch,
    // so it needs real wording — "in -1 days" read like a bug.
    if (due < -1) return `${Math.abs(due)} days overdue`;
    if (due === -1) return "overdue since yesterday";
    if (due === 0) return "today";
    if (due === 1) return "tomorrow";
    return `in ${due} days`;
  }

  function _daysUntil(iso) {
    const d = new Date(iso + "T00:00:00");
    const today = new Date(); today.setHours(0, 0, 0, 0);
    return Math.round((d - today) / 86400000);
  }

  function openSubscriptionModal(id = null) {
    const isEdit = id !== null;
    const s = isEdit ? (_subscriptions.find(x => x.id === id) || {}) : {};
    showModal(isEdit ? "Edit Subscription" : "Add Subscription", `<form id="sub-form">
      <div class="form-group">
        <label class="label">Name *</label>
        <input id="s-name" class="input input-full" required placeholder="e.g. Adobe Creative Cloud" value="${esc(s.name)}" />
      </div>
      <div class="form-row">
        <div class="form-group">
          <label class="label">Amount (AUD)</label>
          <input id="s-amount" class="input input-full" type="number" step="0.01" min="0" value="${s.amount ?? ""}" placeholder="0.00" />
        </div>
        <div class="form-group">
          <label class="label">Cycle</label>
          <select id="s-cycle" class="select input-full">
            ${[["monthly", "Monthly"], ["30 days", "Every 30 days"], ["yearly", "Yearly"],
               ["weekly", "Weekly"]].map(([c, label]) =>
              `<option value="${c}" ${(s.cycle||"monthly")===c?"selected":""}>${label}</option>`).join("")}
          </select>
        </div>
      </div>
      <div class="form-group">
        <label class="label">Category</label>
        <select id="s-category" class="select input-full">
          ${EXPENSE_CATEGORIES.map(c =>
            `<option ${(s.category || "Subscriptions") === c ? "selected" : ""}>${c}</option>`).join("")}
        </select>
      </div>
      <div class="form-row">
        <div class="form-group">
          <label class="label">Next charge date</label>
          <input id="s-date" class="input input-full" type="date" value="${esc(s.next_charge_date)}" />
        </div>
        <div class="form-group">
          <label class="label">Active</label>
          <select id="s-active" class="select input-full">
            <option value="1" ${(s.active ?? 1) ? "selected" : ""}>Active</option>
            <option value="0" ${(s.active ?? 1) ? "" : "selected"}>Paused</option>
          </select>
        </div>
      </div>
      <div class="form-group">
        <label class="label">Notes</label>
        <input id="s-notes" class="input input-full" value="${esc(s.notes)}" />
      </div>
      <div class="form-actions">
        <button type="button" class="btn btn-ghost" onclick="App.closeModal()">Cancel</button>
        <button type="submit" class="btn btn-primary">${isEdit ? "Save Changes" : "Add Subscription"}</button>
      </div>
    </form>`);

    document.getElementById("sub-form").onsubmit = async (ev) => {
      ev.preventDefault();
      const body = {
        name: document.getElementById("s-name").value.trim(),
        amount: parseFloat(document.getElementById("s-amount").value) || 0,
        cycle: document.getElementById("s-cycle").value,
        next_charge_date: document.getElementById("s-date").value || null,
        active: parseInt(document.getElementById("s-active").value),
        notes: document.getElementById("s-notes").value.trim() || null,
        // Each charge is booked as an expense under this, so it has to be the
        // user's choice: forcing "Subscriptions" refiled every edited Whop
        // plan away from the Whop category its past charges sit in.
        category: document.getElementById("s-category").value,
      };
      try {
        if (isEdit) await api.put(`/api/subscriptions/${id}`, body);
        else await api.post("/api/subscriptions", body);
        _hideModal();
        toast(isEdit ? "Subscription updated" : "Subscription added", "success");
        loadSubscriptions();
      } catch (e) { toast(e.message, "error"); }
    };
  }

  async function advanceSubscription(id) {
    try {
      const r = await api.post(`/api/subscriptions/${id}/advance`, {});
      toast(`Next charge ${fmtDate(r.next_charge_date)}`, "success");
      loadSubscriptions();
    } catch (e) { toast(e.message, "error"); }
  }

  async function deleteSubscription(id) {
    if (!confirm("Delete this subscription?")) return;
    try {
      await api.del(`/api/subscriptions/${id}`);
      toast("Subscription deleted", "success");
      loadSubscriptions();
    } catch (e) { toast(e.message, "error"); }
  }

  // ── Pre-order pay-off ledger ────────────────────────────────────
  async function openPreorderPaymentModal(id) {
    const p = _preorders.find(x => x.id === id);
    if (!p) return;
    let payments = [];
    try { payments = await api.get(`/api/preorders/${id}/payments`); }
    catch (e) { toast(e.message, "error"); return; }

    const rows = payments.length
      ? payments.map(pay => `<tr>
          <td>${fmtDate(pay.paid_date)}</td>
          <td>${fmtMoney(pay.amount)}</td>
          <td>${esc(pay.notes || "")}</td>
          <td><button class="btn-icon" title="Remove"
              onclick="App.deletePreorderPayment(${pay.id}, ${id})">🗑</button></td>
        </tr>`).join("")
      : `<tr><td colspan="4" class="muted" style="padding:14px 0">No payments recorded yet.</td></tr>`;

    showModal(`Payments — ${p.product_name}`, `
      <div class="ic-stats" style="margin-bottom:16px">
        <div class="ic-stat"><span class="ic-stat-label">Total</span>
          <span class="ic-stat-value">${fmtMoney(p.total_cost)}</span></div>
        <div class="ic-stat"><span class="ic-stat-label">Paid</span>
          <span class="ic-stat-value green">${fmtMoney(p.amount_paid)}</span></div>
        <div class="ic-stat"><span class="ic-stat-label">Owed</span>
          <span class="ic-stat-value ${(p.amount_owed || 0) > 0 ? "red" : "green"}">${fmtMoney(p.amount_owed)}</span></div>
      </div>
      <table class="data-table" style="margin-bottom:18px"><thead><tr>
        <th>Date</th><th>Amount</th><th>Note</th><th></th>
      </tr></thead><tbody>${rows}</tbody></table>
      <form id="payment-form">
        <div class="form-row">
          <div class="form-group">
            <label class="label">Amount (AUD) * <span class="muted">— pay any part of the balance</span></label>
            <input id="pay-amount" class="input input-full" type="number" step="0.01" min="0.01" required
                   placeholder="0.00" oninput="App._payCalc(${id})" />
            <div style="display:flex;gap:6px;margin-top:8px;flex-wrap:wrap">
              <button type="button" class="btn btn-ghost btn-sm" onclick="App._payFill(${id}, 0.25)">25%</button>
              <button type="button" class="btn btn-ghost btn-sm" onclick="App._payFill(${id}, 0.5)">50%</button>
              <button type="button" class="btn btn-ghost btn-sm" onclick="App._payFill(${id}, 1)">Remaining</button>
            </div>
            <div id="pay-preview" class="muted" style="margin-top:8px;font-size:12px"></div>
          </div>
          <div class="form-group">
            <label class="label">Date</label>
            <input id="pay-date" class="input input-full" type="date" value="${new Date().toISOString().slice(0,10)}" />
          </div>
        </div>
        <div class="form-group">
          <label class="label">Note</label>
          <input id="pay-notes" class="input input-full" placeholder="e.g. instalment 2 of 4" />
        </div>
        <div class="form-actions">
          <button type="button" class="btn btn-ghost" onclick="App.closeModal()">Cancel</button>
          <button type="submit" class="btn btn-primary">Record payment</button>
        </div>
      </form>`);

    _payCalc(id);

    document.getElementById("payment-form").onsubmit = async (ev) => {
      ev.preventDefault();
      const amount = parseFloat(document.getElementById("pay-amount").value);
      try {
        await api.post(`/api/preorders/${id}/payments`, {
          amount,
          paid_date: document.getElementById("pay-date").value || null,
          notes: document.getElementById("pay-notes").value.trim() || null,
        });
        _hideModal();
        toast(`Recorded ${fmtMoney(amount)}`, "success");
        loadPreorders();
      } catch (e) { toast(e.message, "error"); }
    };
  }

  function _payOwed(id) {
    const p = _preorders.find(x => x.id === id);
    return p ? (p.amount_owed || 0) : 0;
  }

  function _payFill(id, fraction) {
    const amount = Math.round(_payOwed(id) * fraction * 100) / 100;
    document.getElementById("pay-amount").value = amount > 0 ? amount.toFixed(2) : "";
    _payCalc(id);
  }

  function _payCalc(id) {
    const el = document.getElementById("pay-preview");
    if (!el) return;
    const owed = _payOwed(id);
    const amount = parseFloat(document.getElementById("pay-amount").value);
    if (!amount || amount <= 0) { el.textContent = `${fmtMoney(owed)} still owed.`; el.classList.remove("red"); return; }
    const left = Math.round((owed - amount) * 100) / 100;
    if (left < 0) {
      el.textContent = `That's ${fmtMoney(-left)} more than the ${fmtMoney(owed)} owed — allowed, but check it's right.`;
      el.classList.add("red");
    } else {
      el.classList.remove("red");
      el.textContent = left === 0
        ? "This clears the balance."
        : `${fmtMoney(left)} would still be owed after this payment.`;
    }
  }

  async function deletePreorderPayment(paymentId, preorderId) {
    if (!confirm("Remove this payment?")) return;
    try {
      await api.del(`/api/preorder-payments/${paymentId}`);
      toast("Payment removed", "success");
      openPreorderPaymentModal(preorderId);
      loadPreorders();
    } catch (e) { toast(e.message, "error"); }
  }

  function openPreorderModal(id = null, prefill = null) {
    const isEdit = id !== null;
    const go = async () => {
      let p = prefill || {};
      if (isEdit) p = _preorders.find(x => x.id === id) || {};

      const html = `<form id="preorder-form">
        <div class="form-group">
          <label class="label">Product Name *</label>
          <input id="p-name" class="input input-full" required placeholder="e.g. Nike Air Max 90 (×10)" value="${esc(p.product_name)}" />
        </div>
        <div class="form-row">
          <div class="form-group">
            <label class="label">Supplier</label>
            <input id="p-supplier" class="input input-full" placeholder="e.g. Alibaba, Brand Rep" value="${esc(p.supplier)}" />
          </div>
          <div class="form-group">
            <label class="label">Order Number</label>
            <input id="p-ordernum" class="input input-full" placeholder="e.g. ORD-12345" value="${esc(p.order_number)}" />
          </div>
        </div>
        <div class="form-group">
          <label class="label">Status</label>
          <select id="p-status" class="select input-full">
            ${["pending","arrived","cancelled"].map(s =>
              `<option value="${s}" ${p.status===s?"selected":""}>${s[0].toUpperCase()+s.slice(1)}</option>`
            ).join("")}
          </select>
        </div>
        <div class="form-row">
          <div class="form-group">
            <label class="label">Quantity</label>
            <input id="p-qty" class="input input-full" type="number" min="1" value="${p.quantity ?? 1}" required oninput="App._preorderCalc()" />
          </div>
          <div class="form-group">
            <label class="label">Unit Cost (AUD)</label>
            <input id="p-unit" class="input input-full" type="number" step="0.01" value="${p.unit_cost ?? ""}" placeholder="0.00" oninput="App._preorderCalc()" />
          </div>
        </div>
        <div id="p-total-preview" style="margin-bottom:12px"></div>
        <div class="form-row">
          <div class="form-group">
            <label class="label">Amount Paid (AUD)</label>
            <input id="p-paid" class="input input-full" type="number" step="0.01" value="${p.amount_paid ?? ""}" placeholder="0.00" oninput="App._preorderCalc()" />
          </div>
          <div class="form-group">
            <label class="label">Expected Arrival</label>
            <input id="p-date" class="input input-full" type="date" value="${(p.expected_date||"").slice(0,10)}" style="color-scheme:dark" />
          </div>
        </div>
        <div id="p-owed-preview" style="margin-bottom:12px"></div>
        <div class="form-group">
          <label class="label">Notes</label>
          <textarea id="p-notes" class="input input-full" placeholder="Optional">${esc(p.notes)}</textarea>
        </div>
        <div class="form-actions">
          <button type="button" class="btn btn-ghost" onclick="App.closeModal()">Cancel</button>
          <button type="submit" class="btn btn-primary">${isEdit ? "Save Changes" : "Add Pre-order"}</button>
        </div>
      </form>`;

      showModal(isEdit ? "Edit Pre-order" : "Add Pre-order", html);
      _preorderCalc();

      document.getElementById("preorder-form").onsubmit = async e => {
        e.preventDefault();
        const data = {
          product_name:  document.getElementById("p-name").value,
          supplier:      document.getElementById("p-supplier").value  || null,
          order_number:  document.getElementById("p-ordernum").value  || null,
          quantity:      parseInt(document.getElementById("p-qty").value) || 1,
          unit_cost:     parseFloat(document.getElementById("p-unit").value) || 0,
          amount_paid:   parseFloat(document.getElementById("p-paid").value) || 0,
          expected_date: document.getElementById("p-date").value || null,
          status:        document.getElementById("p-status").value,
          notes:         document.getElementById("p-notes").value || null,
        };
        try {
          if (isEdit) await api.put(`/api/preorders/${id}`, data);
          else        await api.post("/api/preorders", data);
          toast(isEdit ? "Pre-order updated" : "Pre-order added", "success");
          _hideModal();
          loadPreorders();
        } catch(err) { toast(err.message, "error"); }
      };
    };
    go();
  }

  function _preorderCalc() {
    const qty   = parseFloat(document.getElementById("p-qty")?.value)  || 0;
    const unit  = parseFloat(document.getElementById("p-unit")?.value) || 0;
    const paid  = parseFloat(document.getElementById("p-paid")?.value) || 0;
    const total = qty * unit;
    const owed  = Math.max(total - paid, 0);

    const tEl = document.getElementById("p-total-preview");
    if (tEl) {
      tEl.innerHTML = total > 0
        ? `<div class="profit-preview pos"><span style="color:var(--t3);font-size:12px">Total cost</span><span style="font-size:15px;font-weight:700">${fmtMoney(total)}</span></div>`
        : "";
    }
    const oEl = document.getElementById("p-owed-preview");
    if (oEl && total > 0) {
      const pos = owed === 0;
      oEl.innerHTML = `<div class="profit-preview ${pos?"pos":"neg"}">
        <span style="color:var(--t3);font-size:12px">Amount still owed</span>
        <span style="color:${pos?"var(--green)":"var(--red)"};font-size:15px;font-weight:700">${fmtMoney(owed)}</span>
      </div>`;
    } else if (oEl) { oEl.innerHTML = ""; }
  }

  // Double-submit guard. The server is authoritative — arrival is a conditional
  // UPDATE that only one caller can win — but there's no reason to fire six
  // requests before the first one answers, and the round trip is long enough
  // that an impatient second click feels natural.
  const _inFlight = new Set();
  async function _once(key, fn) {
    if (_inFlight.has(key)) return;
    _inFlight.add(key);
    try { return await fn(); } finally { _inFlight.delete(key); }
  }

  async function markPreorderArrived(id) {
    return _once(`preorder-arrived-${id}`, async () => {
      try {
        await api.put(`/api/preorders/${id}`, { status: "arrived" });
        toast("Arrived — it's an order now, and the stock is in inventory", "success");
        // Orders too: the pre-order leaves this tab and turns up there.
        loadPreorders(); loadInventory(); loadOrders(); loadStats();
      } catch(e) { toast(e.message, "error"); }
    });
  }

  async function duplicatePreorder(id) {
    try {
      await api.post(`/api/preorders/${id}/duplicate`, {});
      toast("Pre-order duplicated", "success");
      loadPreorders();
    } catch(e) { toast(e.message, "error"); }
  }

  async function deletePreorder(id) {
    if (!confirm("Delete this pre-order?")) return;
    try {
      await api.del(`/api/preorders/${id}`);
      toast("Deleted", "info");
      loadPreorders();
    } catch(e) { toast(e.message, "error"); }
  }

  // ── Presales ────────────────────────────────────────────────────
  // Sell before the goods exist: an order that has shipped, or is due inside
  // the window, can be committed to a customer. Marking it arrived lands the
  // stock and completes the sale in one step.
  let _presaleCandidates = [];
  let _presaleGroups = [];
  let _presales = [];
  let _presaleWindow = 40;

  // Where the arrival date came from, so a hand-typed date is never mistaken
  // for one the courier confirmed.
  const ARRIVAL_SOURCE_LABEL = {
    manual:   { text: "you set this", cls: "" },
    courier:  { text: "courier ETA",  cls: "green" },
    email:    { text: "from the order email", cls: "" },
    preorder: { text: "release date", cls: "" },
  };

  async function loadPresales() {
    try {
      const [cand, list] = await Promise.all([
        api.get("/api/presales/candidates?all=1"),     // every open order, labelled
        api.get("/api/presales"),
      ]);
      _presaleCandidates = cand.items || [];
      _presaleGroups = cand.groups || [];
      _presaleDupes = cand.possible_duplicates || [];
      _presaleMatcher = cand.matcher || "claude";
      _presaleWindow = cand.window_business_days || 40;
      _presales = list || [];
      const sub = document.getElementById("presale-sub");
      if (sub) sub.textContent =
        `Every open order, labelled by when it lands: within ${_presaleWindow} business days, further out, or no date yet.`;
      _renderPresaleStats();
      _renderPresaleDupes();
      _renderPresaleCandidates();
      _renderPresaleList();
    } catch (e) { toast(e.message, "error"); }
  }

  // ── Posting the presale list to Discord ────────────────────────
  // What goes in: the product, how many are free, and when it lands. What
  // stays out: the merchant, and above all the money. The only price a
  // candidate carries is unit_cost -- what YOU paid at the shop -- and a
  // selling channel is the last place that belongs. There is no asking price
  // in the ledger to put there instead, so the post carries none and the
  // haggling stays where it was.
  const DISCORD_LIMIT = 2000;

  // Discord reads *_~`|\ and a leading > as formatting, so a product named
  // "Charizard ex *Special Illustration*" would silently swallow its asterisks
  // and italicise the rest of the line.
  const _discordEsc = s => String(s || "").replace(/([\\*_~`|>])/g, "\\$1");


  function _presaleDiscordText() {
    // Same rule the rest of the screen follows: a product with nothing
    // uncommitted is not for sale, and listing it takes an order you cannot
    // fill.
    // Soonest to land leads, so the post reads down as a release calendar --
    // on screen these are ordered by how many are free, which is the seller's
    // question, not the buyer's. A pile with no date sinks to the bottom
    // rather than sorting as though it landed in the year 0, and same-day
    // products fall back to the name so the order is stable between copies.
    // Dates are ISO here, which is why comparing them as text is safe -- the
    // same reason the grouping in database.py picks the earliest with `<`.
    // What the filter is showing: filter to "within" first to post only what
    // lands soon.
    const ready = _visiblePresaleGroups().map(x => x.g)
      .filter(g => (g.available || 0) > 0)
      .sort((a, b) => {
        const A = a.earliest_arrival || "", B = b.earliest_arrival || "";
        if (!A !== !B) return A ? -1 : 1;
        if (A !== B) return A < B ? -1 : 1;
        return String(a.product_name || "").localeCompare(String(b.product_name || ""));
      });
    if (!ready.length) return null;

    // The seller's own posting format: WTS, then one line per product with how
    // many are going. No price -- that is settled in DMs, and the only figure
    // the ledger holds is what THEY paid, which is the one number that must
    // never reach a buyer. No arrival date either: a date in writing is a
    // promise the supplier has not made to you. Ordering by it is as far as
    // the date gets -- it decides the sequence, it never reaches the text.
    const lines = ready.map(g => `${_discordEsc(g.product_name || "Unnamed")} x${g.available}`);
    return `WTS\n\n${lines.join("\n")}`;
  }

  async function copyPresalesForDiscord() {
    const text = _presaleDiscordText();
    if (!text) { toast("Nothing is ready to presell yet", "error"); return; }
    // Discord refuses a message over 2000 characters outright. Say so before
    // they paste it and get the rejection, rather than after.
    const over = text.length > DISCORD_LIMIT;
    try {
      if (!navigator.clipboard) throw new Error("no clipboard");
      await navigator.clipboard.writeText(text);
      toast(over
        ? `Copied, but it is ${text.length} characters — Discord caps a message at ${DISCORD_LIMIT}, so paste it in two`
        : "Copied — paste it into your selling channel", over ? "error" : "success");
    } catch {
      // The desktop window does not always grant clipboard access, and a
      // failed copy that only toasts leaves you with no way to get the text
      // at all. Hand it over to select by hand instead.
      _showPresaleDiscordText(text);
    }
  }

  function _showPresaleDiscordText(text) {
    showModal("Copy for Discord", `
      <p style="font-size:12.5px;color:var(--t3);margin:0 0 10px">
        Copying straight to the clipboard was blocked, so here it is to select and copy.</p>
      <textarea id="discord-post" class="input input-full" rows="14"
                style="font-family:var(--mono);font-size:12.5px"></textarea>`);
    const box = document.getElementById("discord-post");
    if (box) { box.value = text; box.focus(); box.select(); }
  }

  let _presaleDupes = [];

  // Asked, never assumed. Similarity genuinely cannot decide this: the two Mini
  // Tin wordings on this ledger score 88, while Poster Collection against Tech
  // Sticker Collection -- different products -- scores 93. Acting on the score
  // would combine the wrong pair and advertise stock that does not exist.
  // Either answer is remembered, so a pair is only ever asked about once.
  let _presaleMatcher = "claude";

  function _renderPresaleDupes() {
    const el = document.getElementById("presale-dupes");
    if (!el) return;
    if (!_presaleDupes.length) { el.innerHTML = ""; return; }
    // Claude answers these by itself; say how to switch that on when it can't.
    const note = _presaleMatcher === "no-key"
      ? `<p class="muted" style="font-size:12px;margin:0 0 8px">Add your Claude API key in
           <button class="linkish" onclick="App.switchTab('settings')">Settings → AI Descriptions</button>
           and these get answered for you.</p>`
      : _presaleMatcher === "unavailable"
        ? `<p class="muted" style="font-size:12px;margin:0 0 8px">Claude couldn't be reached, so these are yours to answer for now.</p>`
        : "";
    el.innerHTML = note + _presaleDupes.map((d, i) => `
      <div class="dupe-ask" data-i="${i}">
        <div class="dupe-ask-q">
          <span class="dupe-ask-lbl">Same product?</span>
          <span class="dupe-ask-names">
            <b>${esc(d.a)}</b> <span class="muted">&times;${d.a_available}</span>
            <span class="dupe-ask-plus">+</span>
            <b>${esc(d.b)}</b> <span class="muted">&times;${d.b_available}</span>
          </span>
          ${d.claude ? `<span class="muted" style="font-size:11.5px;margin-left:8px">Claude isn't sure — leans
            ${d.claude.same ? "same" : "different"} (${Math.round((d.claude.confidence || 0) * 100)}%)${
            d.claude.reason ? ": " + esc(d.claude.reason) : ""}</span>` : ""}
        </div>
        <div class="dupe-ask-btns">
          <button class="btn btn-ghost btn-sm" onclick="App.resolvePresaleDupe(${i}, true)"
            >Yes, combine</button>
          <button class="btn btn-ghost btn-sm" onclick="App.resolvePresaleDupe(${i}, false)"
            >Different</button>
        </div>
      </div>`).join("");
  }

  async function resolvePresaleDupe(i, same) {
    const d = _presaleDupes[i];
    if (!d) return;
    try {
      const r = await api.post("/api/presales/same-product",
                               { a: d.a, b: d.b, same: !!same });
      if (r.error) throw new Error(r.error);
      toast(same ? "Combined — they count as one product now"
                 : "Noted — you will not be asked about those two again", "success");
      loadPresales();
    } catch (e) { toast(e.message, "error"); }
  }

  function _renderPresaleStats() {
    const el = document.getElementById("presale-stats");
    if (!el) return;
    const open = _presales.filter(p => p.status === "presold");
    const owing = open.filter(p => p.owed_applies && (p.owed || 0) > 0);
    const owed = owing.reduce((n, p) => n + (p.owed || 0), 0);
    const profit = open.reduce((n, p) => n + (p.profit || 0), 0);
    // Every open order is listed now, but "ready" still means what it did:
    // shipped, or landing inside the window.
    const ready = _presaleCandidates.filter(c => c.in_window !== false);
    const overdue = ready.filter(c => c.overdue).length;
    const undated = ready.filter(c => !c.expected_arrival).length;

    // What the stock you can still sell is worth at what it cost. This is a
    // retail business — the goods are bought over the counter at Kmart, EB
    // Games, Toymate — so the order's own amount IS their retail price; there
    // is no separate RRP anywhere to read.
    //
    // Counted on available_quantity, never on quantity: units already promised
    // to a buyer are not "ready to presell", and counting them would inflate
    // this by the $901 of the 48 free units' order-mates that are already sold.
    const readyUnits = ready.reduce(
      (n, c) => n + (c.available_quantity || 0), 0);
    const readyRetail = ready.reduce(
      (n, c) => n + (c.unit_cost || 0) * (c.available_quantity || 0), 0);
    const readyProducts = _presaleGroups.filter(g => g.in_window !== false && (g.available || 0) > 0).length;
    el.innerHTML = `
      <div class="stat-card"><div class="stat-label">Ready to presell</div>
        <div class="stat-value">${ready.length}</div>
        <div class="stat-sub ${overdue ? "red" : ""}">${
          overdue ? overdue + " overdue" : undated ? undated + " need a date" : "in window"}</div></div>
      <div class="stat-card"><div class="stat-label">Presold (open)</div>
        <div class="stat-value">${open.length}</div><div class="stat-sub">awaiting arrival</div></div>
      ${owing.length ? `<div class="stat-card"><div class="stat-label">Owed by customers</div>
        <div class="stat-value">${fmtMoney(owed)}</div>
        <div class="stat-sub">on ${owing.length} presale${owing.length === 1 ? "" : "s"}</div></div>` : ""}
      <div class="stat-card"><div class="stat-label">Retail value ready</div>
        <div class="stat-value">${fmtMoney(readyRetail)}</div>
        <div class="stat-sub">${readyUnits} unit${readyUnits === 1 ? "" : "s"} &middot; ${
          readyProducts} product${readyProducts === 1 ? "" : "s"}</div></div>
      <div class="stat-card"><div class="stat-label">Projected profit</div>
        <div class="stat-value green">${fmtMoney(profit)}</div>
        <div class="stat-sub">on open presales</div></div>`;
  }

  function _arrivalLine(c) {
    if (!c.expected_arrival) {
      return `<span class="yellow">No arrival date yet</span>`;
    }
    const src = ARRIVAL_SOURCE_LABEL[c.arrival_source] || { text: c.arrival_source || "", cls: "" };
    const d = c.business_days_to_arrival;
    const urgent = c.overdue || d <= 10 ? "red" : "";
    return `Lands ${fmtDate(c.expected_arrival)}
      <span class="muted">(${esc(src.text)})</span> ·
      <span class="${urgent}">${c.overdue
        ? Math.abs(d) + " business days overdue"
        : d + " business day" + (d === 1 ? "" : "s") + " away"}</span>`;
  }

  // Bundle selection: tick several candidates, sell them as one lot.
  let _bundlePick = new Set();

  function _bundleBar() {
    const n = _bundlePick.size;
    if (!n) return "";
    const picked = _presaleCandidates.filter(c => _bundlePick.has(c.id));
    const cost = picked.reduce((t, c) => t + (c.unit_cost || 0), 0);
    return `<div class="fetch-toolbar" style="margin-bottom:14px">
      <div><strong>${n}</strong> item${n === 1 ? "" : "s"} picked
        <span class="muted">· ${fmtMoney(cost)} cost at one unit each</span></div>
      <div style="display:flex;gap:8px">
        <button class="btn btn-ghost btn-sm" onclick="App.clearBundlePick()">Clear</button>
        <button class="btn btn-primary btn-sm" ${n < 2 ? "disabled" : ""}
                onclick="App.openBundleModal()">Presell as bundle</button>
      </div>
    </div>`;
  }

  function toggleBundlePick(orderId, on) {
    if (on) _bundlePick.add(orderId); else _bundlePick.delete(orderId);
    _renderPresaleCandidates();
  }

  function clearBundlePick() { _bundlePick.clear(); _renderPresaleCandidates(); }

  // Which window the cards show, and a search over product and retailer.
  let _presaleFilter = (() => { try { return localStorage.getItem("presaleFilter") || "all"; } catch (e) { return "all"; } })();
  let _presaleQuery = "";

  // Every window a product's orders fall in, soonest first.
  function _windowsOf(g) { return (g.windows && g.windows.length) ? g.windows : [g.window || "within"]; }

  function _windowLabel(w) {
    const n = _presaleWindow;
    return w === "outside" ? { cls: "outside", text: `Outside ${n} business days` }
         : w === "undated" ? { cls: "undated", text: "No date" }
         : { cls: "within", text: `Within ${n} business days` };
  }

  // [{g, i}] for the cards on screen; i is the index into _presaleGroups, which
  // the Presell button needs whatever the filter hides.
  function _visiblePresaleGroups() {
    const words = _fold(_presaleQuery).split(/\s+/).filter(Boolean);
    return (_presaleGroups || []).map((g, i) => ({ g, i })).filter(({ g }) => {
      if (_presaleFilter !== "all" && !_windowsOf(g).includes(_presaleFilter)) return false;
      if (!words.length) return true;
      const hay = _fold(`${g.product_name} ${(g.merchants || []).join(" ")}`);
      const initials = _fold(g.product_name).split(/[^a-z0-9]+/).filter(Boolean).map(w => w[0]).join("");
      return words.every(w => hay.includes(w) || (w.length >= 2 && /^[a-z]+$/.test(w) && initials.includes(w)));
    });
  }

  function _renderPresaleFilter() {
    const el = document.getElementById("presale-filter");
    if (!el) return;
    const count = w => (_presaleGroups || []).filter(g => w === "all" || _windowsOf(g).includes(w)).length;
    const chip = (w, label) => `<button class="chip ${w}${_presaleFilter === w ? " active" : ""}"
        onclick="App.setPresaleFilter('${w}')">${w === "all" ? "" : `<span class="dot"></span>`}${label}
        <span class="n">${count(w)}</span></button>`;
    const focused = document.activeElement && document.activeElement.id === "presale-search";
    el.innerHTML = chip("all", "All")
      + chip("within", `Within ${_presaleWindow} days`)
      + chip("undated", "No date")
      + chip("outside", `Outside ${_presaleWindow} days`)
      + `<input id="presale-search" class="input" type="search" placeholder="Search product or retailer"
           value="${esc(_presaleQuery)}" oninput="App.searchPresales(this.value)" />`;
    if (focused) {
      const box = document.getElementById("presale-search");
      box.focus(); box.setSelectionRange(box.value.length, box.value.length);
    }
  }

  function setPresaleFilter(w) {
    _presaleFilter = w;
    try { localStorage.setItem("presaleFilter", w); } catch (e) { /* fine */ }
    _renderPresaleCandidates();
  }

  function searchPresales(q) {
    _presaleQuery = q || "";
    _renderPresaleCandidates();
  }

  function _renderPresaleCandidates() {
    const el = document.getElementById("presale-candidates");
    if (!el) return;
    _renderPresaleFilter();
    if (!_presaleGroups.length) {
      el.innerHTML = emptyState("📅", "No open orders",
        "Orders show up here as soon as they're placed, labelled by when they land.");
      return;
    }
    const shown = _visiblePresaleGroups();
    if (!shown.length) {
      el.innerHTML = emptyState("🔍", "Nothing matches",
        "Try another label, or fewer words in the search.");
      return;
    }
    // One card per product: what you can presell is a property of the product,
    // not of the purchase order it happened to arrive on. A product whose
    // orders land at different times carries a label for each.
    el.innerHTML = `<div class="ic-grid">${shown.map(({ g, i }, n) => {
      const orders = g.orders || [];
      const spread = orders.length > 1
        ? `<p class="ic-sub-meta">${orders.length} orders · ${esc((g.merchants || []).join(", "))}</p>` : "";
      const when = g.earliest_arrival
        ? `${orders.length > 1 ? "First lands" : "Lands"} ${fmtDate(g.earliest_arrival)}${g.soonest_business_days != null
            ? ` · ${g.soonest_business_days} business days` : ""}`
        : (orders.some(o => o.shipped) ? "Shipped · no arrival date yet" : "No arrival date yet");
      const labels = _windowsOf(g).map(w => { const lab = _windowLabel(w);
        return `<span class="badge badge-win-${lab.cls}"><span class="badge-dot"></span>${esc(lab.text)}</span>`; }).join("");
      return `<div class="ic" style="animation-delay:${n * 0.04}s">
        <div class="ic-head">
          <div class="ic-head-left">
            ${labels}
            ${(g.merchants || []).slice(0, 2).map(m =>
              `<span class="ic-badge ic-badge-src">${esc(m)}</span>`).join("")}
            ${g.overdue ? `<span class="badge badge-shipped"><span class="badge-dot"></span>Overdue</span>` : ""}
          </div>
          ${g.presold > 0 ? `<span class="badge badge-delivered">${g.presold} presold</span>` : ""}
        </div>
        <p class="ic-title">${esc(g.product_name || "(no description)")}</p>
        ${spread}
        <p class="ic-sub-meta">${esc(when)}</p>
        <div class="ic-stats" style="border-top:1px solid var(--b1);padding-top:12px;margin-top:4px">
          <div class="ic-stat">
            <span class="ic-stat-label">Free to presell</span>
            <span class="ic-stat-value ${g.available ? "green" : ""}">${g.available}</span>
          </div>
          <div class="ic-stat">
            <span class="ic-stat-label">Ordered</span>
            <span class="ic-stat-value muted">${g.quantity}</span>
          </div>
          <div class="ic-actions">
            ${g.available ? `<button class="btn-sell" onclick="App.openPresellModal(${i})">Presell</button>` : ""}
          </div>
        </div>
      </div>`;
    }).join("")}</div>`;
  }

  async function setExpectedArrival(orderId, value) {
    try {
      await api.put(`/api/orders/${orderId}/expected-arrival`, { expected_arrival: value || null });
      toast(value ? "Arrival date saved" : "Arrival date cleared", "success");
      loadPresales();
    } catch (e) { toast(e.message, "error"); }
  }

  function _renderPresaleList() {
    const el = document.getElementById("presale-list");
    if (!el) return;
    const open = _presales.filter(p => p.status === "presold");
    if (!open.length) {
      el.innerHTML = `<div class="empty-state" style="padding:28px"><p>No open presales yet.</p></div>`;
      return;
    }
    // Bundle lines are one commitment, so show them as one row.
    const groups = [];
    const byBundle = {};
    open.forEach(p => {
      if (!p.bundle_id) { groups.push([p]); return; }
      if (!byBundle[p.bundle_id]) { byBundle[p.bundle_id] = []; groups.push(byBundle[p.bundle_id]); }
      byBundle[p.bundle_id].push(p);
    });

    el.innerHTML = `<div class="card fetch-list">${groups.map(g => {
      const p = g[0];
      const bundled = g.length > 1;
      const sum = (k) => g.reduce((t, x) => t + (x[k] || 0), 0);
      const total = g.reduce((t, x) => t + (x.sale_price || 0) * (x.quantity || 0), 0);
      const title = bundled
        ? `${esc(p.customer)} — <span class="badge badge-delivered">Bundle</span> ${g.length} items`
        : `${esc(p.customer)}${p.product_name ? " — " + esc(p.product_name) : ""}`;
      const meta = bundled
        ? g.map(x => `${x.quantity}× ${esc((x.product_name || "").slice(0, 34))}`).join(" · ")
        : `${p.quantity} × ${fmtMoney(p.sale_price)}${p.platform ? " · " + esc(p.platform) : ""}`;
      const postage = sum("shipping_charged");
      return `
      <div class="fetch-row" style="cursor:default">
        <div class="fetch-row-info">
          <div class="fetch-row-title">${title}</div>
          <div class="fetch-row-meta">
            ${meta}
            ${bundled ? " · " + fmtMoney(total) + " total" : ""}
            ${postage > 0 ? " · +" + fmtMoney(postage) + " postage in" : ""}
            ${p.sold_date ? " · sold " + fmtDate(p.sold_date) : ""}
            ${p.release_date ? " · lands " + fmtDate(p.release_date) : ""}
            ${g.some(x => x.owed_applies)
              ? ` · paid ${fmtMoney(sum("amount_paid"))}`
              + (sum("owed") > 0 ? ` · <span class="red">${fmtMoney(sum("owed"))} due</span>` : " · paid in full")
              : ""}
          </div>
        </div>
        <div class="fetch-row-spread">
          ${spreadBar(sum("total_cost"), sum("fees") + sum("shipping_cost"), sum("profit"))}
          <span class="spread-legend">
            <span>cost ${fmtMoney(sum("total_cost"))}</span>
            ${sum("fees") ? `<span class="yellow">fee ${fmtMoney(sum("fees"))}</span>` : ""}
            ${(() => { const r = sum("total_received");
                       const m = r > 0 ? sum("profit") / r : 0;
                       return `<span class="${marginClass(m)}">${(m * 100).toFixed(0)}%</span>`; })()}
          </span>
        </div>
        <div class="fetch-row-amt ${sum("profit") < 0 ? "red" : "green"}"
             title="${g.some(x => x.shipping_unknown)
               ? "What it costs to post this is not recorded yet, so the real profit is lower"
               : "Profit"}">${_signedMoney(sum("profit"))}</div>
        <div class="row-actions">
          <button class="btn btn-success btn-sm" onclick="App.markPresaleArrived(${p.id})">Mark arrived</button>
          <button class="btn-icon" title="Edit this presale" onclick="App.openPresaleEditModal(${p.id})">✏</button>
          <button class="btn-icon" title="${bundled ? "Cancel the whole bundle" : "Cancel this presale"}"
                  onclick="App.deletePresale(${p.id})">🗑</button>
        </div>
      </div>`;
    }).join("")}</div>`;
  }


  function openPresellModal(groupIndex) {
    const g = _presaleGroups[groupIndex] || { orders: [] };
    // The modal still speaks in one product; the split across orders happens on
    // submit, earliest-arriving first, so the buyer gets the stock that lands
    // soonest and each presale still points at a real order.
    const first = g.orders[0] || {};
    const c = {
      item_description: g.product_name,
      quantity: g.quantity, available_quantity: g.available,
      merchant: (g.merchants || []).join(", "),
      expected_arrival: g.earliest_arrival, unit_cost: first.unit_cost,
    };
    const platforms = ["eBay", "Facebook", "Discord", "Instagram", "In person", "Other"];
    showModal(`Presell — ${c.item_description || ""}`, `<form id="presell-form">
      <p class="muted" style="font-size:12px;margin:0 0 12px">
        ${c.available_quantity} of ${c.quantity} still unsold from this
        ${esc(c.merchant || "order")}${c.expected_arrival ? `, landing ${fmtDate(c.expected_arrival)}` : ""}.
        Nothing touches inventory until you mark it arrived.
      </p>
      <div class="form-row">
        <div class="form-group">
          <label class="label">Customer *</label>
          <input id="ps-customer" class="input input-full" required placeholder="Name or @handle" />
        </div>
        <div class="form-group">
          <label class="label">Quantity</label>
          <input id="ps-qty" class="input input-full" type="number" min="1"
                 max="${c.available_quantity || 1}" value="1" oninput="App._presellCalc()" />
        </div>
      </div>
      <div class="form-group">
        <label class="label">Item</label>
        <input id="ps-item" class="input input-full" value="${esc(c.item_description || "")}" />
      </div>
      <div class="form-row">
        <div class="form-group">
          <label class="label">Sold on</label>
          <select id="ps-platform" class="select input-full" onchange="App._presellCalc()">
            ${platforms.map(p => `<option value="${p}">${p}</option>`).join("")}
          </select>
        </div>
        <div class="form-group">
          <label class="label">Payment</label>
          <select id="ps-payment" class="select input-full" onchange="if(this.value==='partial') document.getElementById('ps-deposit').value=''; App._presellCalc()">
            <option value="partial">Part payment received</option>
            <option value="full">Paid in full</option>
          </select>
        </div>
      </div>
      <div class="form-row">
        <div class="form-group">
          <label class="label">Cost price (each)</label>
          <input id="ps-cost" class="input input-full" type="number" step="0.01"
                 value="${c.unit_cost ?? ""}" oninput="App._presellCalc()" />
        </div>
        <div class="form-group">
          <label class="label">Sale price (each) *</label>
          <input id="ps-sale" class="input input-full" type="number" step="0.01" required
                 placeholder="0.00" oninput="App._presellCalc()" />
        </div>
      </div>
      ${ebayFeeOptionsHtml("ps-ebay", { onchange: "App._presellCalc()" })}
      <div class="form-row">
        <div class="form-group">
          <label class="label">Selling fees <span id="ps-fees-auto" class="muted" style="font-size:11px"></span></label>
          <input id="ps-fees" class="input input-full" type="number" step="0.01"
                 placeholder="0.00" oninput="App._presellFeesEdited()" />
        </div>
        <div class="form-group">
          <label class="label">Postage cost</label>
          <input id="ps-shipping" class="input input-full" type="number" step="0.01"
                 placeholder="0.00" oninput="App._presellCalc()" />
        </div>
      </div>
      <div class="form-group" id="ps-deposit-wrap">
        <label class="label">Amount received so far</label>
        <input id="ps-deposit" class="input input-full" type="number" min="0" step="0.01"
               placeholder="0.00" oninput="App._presellCalc()" />
      </div>
      <div id="ps-preview" class="muted" style="font-size:12px;margin-bottom:12px"></div>
      <div class="form-group">
        <label class="label">Notes</label>
        <input id="ps-notes" class="input input-full" />
      </div>
      <div class="form-actions">
        <button type="button" class="btn btn-ghost" onclick="App.closeModal()">Cancel</button>
        <button type="submit" class="btn btn-primary">Mark presold</button>
      </div>
    </form>`);
    _presellFeesTouched = false;
    _presellCalc();

    document.getElementById("presell-form").onsubmit = async (ev) => {
      ev.preventDefault();
      try {
        // Allocate across the group's orders, soonest arrival first.
        const want = parseInt(document.getElementById("ps-qty").value) || 1;
        const slices = [];
        let left = want;
        for (const o of [...(g.orders || [])].sort((a, b) =>
              String(a.expected_arrival || "9999").localeCompare(String(b.expected_arrival || "9999")))) {
          if (left <= 0) break;
          const take = Math.min(left, o.available || 0);
          if (take > 0) { slices.push({ order_id: o.id, quantity: take }); left -= take; }
        }
        if (!slices.length) { toast("Nothing left to presell for this product", "error"); return; }
        const totalQty = slices.reduce((n, s) => n + s.quantity, 0);
        const totalPaid = parseFloat(document.getElementById("ps-deposit").value) || 0;
        let paidAllocated = 0;
        for (const [index, slice] of slices.entries()) {
          const paidShare = index === slices.length - 1
            ? Math.round((totalPaid - paidAllocated) * 100) / 100
            : Math.round((totalPaid * slice.quantity / totalQty) * 100) / 100;
          paidAllocated += paidShare;
          await api.post("/api/presales", {
            order_id: slice.order_id,
            customer: document.getElementById("ps-customer").value.trim(),
            product_name: document.getElementById("ps-item").value.trim(),
            quantity: slice.quantity,
            platform: document.getElementById("ps-platform").value,
            payment_type: document.getElementById("ps-payment").value,
            deposit_amount: paidShare,
            cost_price: parseFloat(document.getElementById("ps-cost").value) || 0,
            sale_price: parseFloat(document.getElementById("ps-sale").value) || 0,
            fees: parseFloat(document.getElementById("ps-fees").value) || 0,
            shipping_cost: parseFloat(document.getElementById("ps-shipping").value) || 0,
            notes: document.getElementById("ps-notes").value.trim() || null,
          });
        }
        _hideModal();
        toast("Marked presold — mark it arrived when the stock lands", "success");
        loadPresales();
      } catch (e) { toast(e.message, "error"); }
    };
  }

  function openBundleModal() {
    const picked = _presaleCandidates.filter(c => _bundlePick.has(c.id));
    if (picked.length < 2) return;
    const platforms = ["eBay", "Facebook", "Discord", "Instagram", "In person", "Other"];
    const latest = picked.map(c => c.expected_arrival).filter(Boolean).sort().pop();

    showModal(`Presell a bundle — ${picked.length} items`, `<form id="bundle-form">
      <p class="muted" style="font-size:12px;margin:0 0 12px">
        One customer, one price. The price, fees and postage are split across the
        lines by cost, so each product keeps a sensible margin of its own.
        ${latest ? `Ships once everything lands — the last item is due ${fmtDate(latest)}.` : ""}
      </p>
      <div class="card fetch-list" style="margin-bottom:12px">
        ${picked.map(c => `
          <div class="fetch-row" style="cursor:default">
            <div class="fetch-row-info">
              <div class="fetch-row-title">${esc(c.item_description || "(no description)")}</div>
              <div class="fetch-row-meta">
                ${esc(c.merchant || "")} · ${fmtMoney(c.unit_cost)} each ·
                ${c.available_quantity} available
                ${c.expected_arrival ? " · lands " + fmtDate(c.expected_arrival) : ""}
              </div>
            </div>
            <input type="number" class="input" style="width:74px" min="1"
                   max="${c.available_quantity}" value="1"
                   id="bl-qty-${c.id}" oninput="App._bundleCalc()" />
          </div>`).join("")}
      </div>
      <div class="form-row">
        <div class="form-group">
          <label class="label">Customer *</label>
          <input id="bl-customer" class="input input-full" required placeholder="Name or @handle" />
        </div>
        <div class="form-group">
          <label class="label">Sold on</label>
          <select id="bl-platform" class="select input-full" onchange="App._bundleCalc()">
            ${platforms.map(p => `<option value="${p}">${p}</option>`).join("")}
          </select>
        </div>
      </div>
      <div class="form-row">
        <div class="form-group">
          <label class="label">Bundle price (total) *</label>
          <input id="bl-price" class="input input-full" type="number" step="0.01" required
                 placeholder="0.00" oninput="App._bundleCalc()" />
        </div>
        <div class="form-group">
          <label class="label">Payment</label>
          <select id="bl-payment" class="select input-full" onchange="if(this.value==='partial') document.getElementById('bl-deposit').value=''; App._bundleCalc()">
            <option value="partial">Part payment received</option>
            <option value="full">Paid in full</option>
          </select>
        </div>
      </div>
      ${ebayFeeOptionsHtml("bl-ebay", { onchange: "App._bundleCalc()" })}
      <div class="form-row">
        <div class="form-group">
          <label class="label">Selling fees <span id="bl-fees-auto" class="muted" style="font-size:11px"></span></label>
          <input id="bl-fees" class="input input-full" type="number" step="0.01"
                 placeholder="0.00" oninput="App._bundleFeesEdited()" />
        </div>
        <div class="form-group">
          <label class="label">Postage cost</label>
          <input id="bl-shipping" class="input input-full" type="number" step="0.01"
                 placeholder="0.00" oninput="App._bundleCalc()" />
        </div>
      </div>
      <div class="form-group" id="bl-deposit-wrap">
        <label class="label">Amount received so far</label>
        <input id="bl-deposit" class="input input-full" type="number" min="0" step="0.01"
               placeholder="0.00" oninput="App._bundleCalc()" />
      </div>
      <div id="bl-preview" class="muted" style="font-size:12px;margin-bottom:12px"></div>
      <div class="form-group">
        <label class="label">Notes</label>
        <input id="bl-notes" class="input input-full" />
      </div>
      <div class="form-actions">
        <button type="button" class="btn btn-ghost" onclick="App.closeModal()">Cancel</button>
        <button type="submit" class="btn btn-primary">Mark bundle presold</button>
      </div>
    </form>`);
    _bundleFeesTouched = false;
    _bundleCalc();

    document.getElementById("bundle-form").onsubmit = async (ev) => {
      ev.preventDefault();
      try {
        await api.post("/api/presales/bundle", {
          customer: document.getElementById("bl-customer").value.trim(),
          platform: document.getElementById("bl-platform").value,
          payment_type: document.getElementById("bl-payment").value,
          sale_price: parseFloat(document.getElementById("bl-price").value) || 0,
          fees: parseFloat(document.getElementById("bl-fees").value) || 0,
          shipping_cost: parseFloat(document.getElementById("bl-shipping").value) || 0,
          deposit_amount: parseFloat(document.getElementById("bl-deposit").value) || 0,
          notes: document.getElementById("bl-notes").value.trim() || null,
          lines: picked.map(c => ({
            order_id: c.id,
            quantity: parseInt(document.getElementById(`bl-qty-${c.id}`).value) || 1,
          })),
        });
        _hideModal();
        _bundlePick.clear();
        toast("Bundle presold — mark it arrived when everything lands", "success");
        loadPresales();
      } catch (e) { toast(e.message, "error"); }
    };
  }

  let _bundleFeesTouched = false;
  function _bundleFeesEdited() { _bundleFeesTouched = true; _bundleCalc(); }

  function _bundleCalc() {
    const picked = _presaleCandidates.filter(c => _bundlePick.has(c.id));
    if (!picked.length) return;
    const price = parseFloat(document.getElementById("bl-price")?.value) || 0;
    const ship = parseFloat(document.getElementById("bl-shipping")?.value) || 0;
    const full = document.getElementById("bl-payment")?.value === "full";
    const wrap = document.getElementById("bl-deposit-wrap");
    const dep = document.getElementById("bl-deposit");
    const feesEl = document.getElementById("bl-fees");
    const feeHint = document.getElementById("bl-fees-auto");

    // A bundle sells as ONE eBay listing, so the fee is charged on the whole
    // price once — not per line.
    const isEbay = (document.getElementById("bl-platform")?.value || "") === "eBay";
    const optsWrap = document.getElementById("bl-ebay-wrap");
    if (optsWrap) optsWrap.style.display = isEbay ? "" : "none";
    let breakdown = "";
    if (feesEl && !_bundleFeesTouched) {
      if (isEbay && price > 0) {
        // Charged on the whole bundle price — it sells as one listing.
        const f = calcEbayFees({ salePrice: price, ...readEbayFeeOptions("bl-ebay") });
        feesEl.value = f.totalFees.toFixed(2);
        breakdown = ebayFeeSummary(f);
        if (feeHint) feeHint.textContent = `— auto (${planLabel(_ebaySelling.selling_plan)})`;
      } else {
        feesEl.value = "";
        if (feeHint) feeHint.textContent = "";
      }
    } else if (feeHint && _bundleFeesTouched) {
      feeHint.textContent = "— manual";
    }
    const fees = parseFloat(feesEl?.value) || 0;

    if (wrap) wrap.style.display = full ? "none" : "";
    if (full && dep) dep.value = price.toFixed(2);

    const qtyOf = (c) => parseInt(document.getElementById(`bl-qty-${c.id}`)?.value) || 1;
    const cost = picked.reduce((t, c) => t + (c.unit_cost || 0) * qtyOf(c), 0);
    const profit = price - cost - fees - ship;
    const paid = full ? price : (parseFloat(dep?.value) || 0);

    // Show the split, since that's what actually gets stored per product.
    const rows = picked.map(c => {
      const w = (c.unit_cost || 0) * qtyOf(c);
      const share = cost > 0 ? w / cost : 1 / picked.length;
      return `${qtyOf(c)}× ${esc((c.item_description || "").slice(0, 26))} → ${fmtMoney(price * share)}`;
    }).join("<br>");

    const el = document.getElementById("bl-preview");
    if (!el) return;
    el.innerHTML = `<strong>${fmtMoney(price)}</strong> for ${picked.length} lines ·
      profit <span class="${profit >= 0 ? "green" : "red"}">${fmtMoney(profit)}</span>
      after ${fmtMoney(cost)} cost${fees ? " + " + fmtMoney(fees) + " fees" + breakdown : ""}${ship ? " + " + fmtMoney(ship) + " postage" : ""}
      · ${fmtMoney(Math.max(price - paid, 0))} still due
      <div style="margin-top:6px;line-height:1.6">${rows}</div>`;
  }

  let _presellFeesTouched = false;
  function _presellFeesEdited() { _presellFeesTouched = true; _presellCalc(); }

  function _presellCalc() {
    const qty  = parseInt(document.getElementById("ps-qty")?.value) || 1;
    const sale = parseFloat(document.getElementById("ps-sale")?.value) || 0;
    const cost = parseFloat(document.getElementById("ps-cost")?.value) || 0;
    const ship = parseFloat(document.getElementById("ps-shipping")?.value) || 0;
    const full = document.getElementById("ps-payment")?.value === "full";
    const wrap = document.getElementById("ps-deposit-wrap");
    const dep  = document.getElementById("ps-deposit");
    const feesEl = document.getElementById("ps-fees");
    const feeHint = document.getElementById("ps-fees-auto");

    // eBay commission is knowable from the price, so fill it in — the same
    // engine the sale modal uses, so a presale and a sale never disagree.
    const isEbay = (document.getElementById("ps-platform")?.value || "") === "eBay";
    const optsWrap = document.getElementById("ps-ebay-wrap");
    if (optsWrap) optsWrap.style.display = isEbay ? "" : "none";
    let breakdown = "";
    if (feesEl && !_presellFeesTouched) {
      if (isEbay && sale > 0) {
        const f = calcEbayFees({ salePrice: sale * qty, ...readEbayFeeOptions("ps-ebay") });
        feesEl.value = f.totalFees.toFixed(2);
        breakdown = ebayFeeSummary(f);
        if (feeHint) feeHint.textContent = `— auto (${planLabel(_ebaySelling.selling_plan)})`;
      } else {
        feesEl.value = "";
        if (feeHint) feeHint.textContent = "";
      }
    } else if (feeHint && _presellFeesTouched) {
      feeHint.textContent = "— manual";
    }
    const fees = parseFloat(feesEl?.value) || 0;

    // "Paid in full" means the deposit IS the whole amount — leaving the box
    // editable there just invites an inconsistent pair of numbers.
    if (wrap) wrap.style.display = full ? "none" : "";
    if (full && dep) dep.value = (sale * qty).toFixed(2);

    const el = document.getElementById("ps-preview");
    if (!el) return;
    const totalSale = sale * qty, totalCost = cost * qty;
    const paid = full ? totalSale : (parseFloat(dep?.value) || 0);
    const profit = totalSale - totalCost - fees - ship;
    el.innerHTML = `${qty} × ${fmtMoney(sale)} = <strong>${fmtMoney(totalSale)}</strong>
      · profit <span class="${profit >= 0 ? "green" : "red"}">${fmtMoney(profit)}</span>
      after ${fmtMoney(totalCost)} cost${fees ? " + " + fmtMoney(fees) + " fees" + breakdown : ""}${ship ? " + " + fmtMoney(ship) + " postage" : ""}
      · ${fmtMoney(Math.max(totalSale - paid, 0))} still due`;
  }

  // Arriving is the moment the postage becomes knowable: the goods are in your
  // hands, so they can be posted, so what posting them cost is a real number
  // for the first time. Asking here is the point of letting a presale carry an
  // unknown postage at all -- a confirm() box had nowhere to ask it.
  function markPresaleArrived(id) {
    const p = _presales.find(x => x.id === id) || {};
    const qty = p.quantity || 1;
    showModal("Mark arrived", `
      <p style="margin:0 0 14px;font-size:13.5px;color:var(--t2)">
        <strong>${esc(p.product_name || "This presale")}</strong> lands: the order's stock
        comes into inventory and ${qty} unit${qty === 1 ? "" : "s"}
        ${p.customer ? `sold to ${esc(p.customer)} ` : ""}at ${fmtMoney(p.sale_price)} each
        become a real sale.</p>
      <div class="form-group" style="max-width:230px">
        <label class="label">Postage cost</label>
        <input id="pa-ship" class="input input-full" type="number" min="0" step="0.01"
               value="${p.shipping_cost == null ? "" : p.shipping_cost}"
               placeholder="leave blank if not posted yet" />
        <p style="font-size:11px;color:var(--t3);margin:6px 0 0">
          What it costs <em>you</em> to post, not what the buyer paid. Blank stays
          unknown &mdash; a 0 here would read as free postage and overstate the profit.</p>
      </div>
      <div class="form-actions" style="margin-top:16px">
        <button class="btn btn-ghost" onclick="App.closeModal()">Cancel</button>
        <button class="btn btn-primary" onclick="App._doPresaleArrived(${id})">Mark arrived</button>
      </div>`);
  }

  async function _doPresaleArrived(id) {
    const el = document.getElementById("pa-ship");
    const raw = el ? el.value.trim() : "";
    const shipping_cost = raw === "" ? null : parseFloat(raw);
    _hideModal();
    return _once(`presale-arrived-${id}`, async () => {
      try {
        // Send the date from here: the server stamps UTC, which is still
        // yesterday for an AU seller doing this before ~10am.
        const today = new Date();
        const local = new Date(today.getTime() - today.getTimezoneOffset() * 60000)
          .toISOString().slice(0, 10);
        const r = await api.post(`/api/presales/${id}/arrived`,
                                 { sale_date: local, shipping_cost });
        toast(`Arrived — sold ${r.quantity} at ${fmtMoney(r.unit_cost)} cost each`, "success");
        loadPresales(); loadInventory(); loadSalesTab(); loadStats(); loadOrders();
        _refreshToday();
      } catch (e) { toast(e.message, "error"); }
    });
  }

  async function setPresaleStatus(id, status) {
    try {
      await api.post(`/api/presales/${id}/status`, { status });
      loadPresales();
    } catch (e) { toast(e.message, "error"); }
  }

  async function deletePresale(id) {
    if (!confirm("Cancel this presale? The units go back to the pool you can sell.")) return;
    try {
      await api.del(`/api/presales/${id}`);
      toast("Presale cancelled", "info");
      loadPresales();
    } catch (e) { toast(e.message, "error"); }
  }

  // ── Editing a presale ───────────────────────────────────────────
  // Everything a synced eBay presale gets wrong is here: a fee the ad rate
  // missed, postage that is not known until it is posted, a customer name, a
  // quantity. Which order it draws on is deliberately NOT editable — repointing
  // a presold row would oversell one order and free another with nothing said.

  // The backend decides whether a real partial payment is being tracked;
  // this remembers that while the edit modal is open.
  let _peOwedApplies = false;

  function openPresaleEditModal(id) {
    const p = (_presales || []).find(x => x.id === id);
    if (!p) { toast("Presale not found", "error"); return; }
    _peOwedApplies = !!p.owed_applies;
    const money = (v) => (v == null ? "" : v);
    showModal(`Edit presale — ${esc(p.product_name || "")}`, `
      <div class="form-row">
        <div class="form-group" style="flex:1">
          <label class="label">Customer</label>
          <input id="pe-customer" class="input input-full" value="${esc(p.customer || "")}" />
        </div>
        <div class="form-group" style="max-width:120px">
          <label class="label">Quantity</label>
          <input id="pe-qty" class="input input-full" type="number" min="1" step="1"
                 value="${p.quantity || 1}" oninput="App._presaleEditCalc()" />
        </div>
      </div>
      <div class="form-group">
        <label class="label">Product</label>
        <input id="pe-name" class="input input-full" value="${esc(p.product_name || "")}" />
      </div>
      <div class="form-row">
        <div class="form-group" style="flex:1">
          <label class="label">Sale price <span style="color:var(--t4);font-weight:400">(per unit)</span></label>
          <input id="pe-price" class="input input-full" type="number" step="0.01"
                 value="${money(p.sale_price)}" oninput="App._presaleEditCalc()" />
        </div>
        <div class="form-group" style="flex:1">
          <label class="label">Cost <span style="color:var(--t4);font-weight:400">(per unit)</span></label>
          <input id="pe-cost" class="input input-full" type="number" step="0.01"
                 value="${money(p.cost_price)}" oninput="App._presaleEditCalc()" />
        </div>
      </div>
      <div class="form-row">
        <div class="form-group" style="flex:1">
          <label class="label">Postage the buyer paid</label>
          <input id="pe-charged" class="input input-full" type="number" step="0.01"
                 value="${money(p.shipping_charged)}" oninput="App._presaleEditCalc()" />
        </div>
        <div class="form-group" style="flex:1">
          <label class="label">Postage it cost you
            <span style="color:var(--t4);font-weight:400">(blank = not known)</span></label>
          <input id="pe-shipping" class="input input-full" type="number" step="0.01"
                 placeholder="not known yet" value="${money(p.shipping_cost)}"
                 oninput="App._presaleEditCalc()" />
        </div>
        <div class="form-group" style="flex:1">
          <label class="label">Selling fees</label>
          <input id="pe-fees" class="input input-full" type="number" step="0.01"
                 value="${money(p.fees)}" oninput="App._presaleEditCalc()" />
        </div>
      </div>
      <div class="form-row">
        <div class="form-group" style="flex:1">
          <label class="label">Payment</label>
          <select id="pe-payment" class="select input-full" onchange="App._presaleEditCalc()">
            <option value="full" ${p.payment_type === "full" ? "selected" : ""}>Paid in full</option>
            <option value="partial" ${p.payment_type !== "full" ? "selected" : ""}>Part payment</option>
          </select>
        </div>
        <div class="form-group" style="flex:1">
          <label class="label">Amount received so far</label>
          <input id="pe-deposit" class="input input-full" type="number" min="0" step="0.01"
                 value="${money(p.deposit_amount)}" oninput="App._presaleEditCalc()" />
        </div>
        <div class="form-group" style="flex:1">
          <label class="label">Date sold</label>
          <input id="pe-sold" class="input input-full" type="date"
                 value="${(p.sold_date || "").slice(0, 10)}" />
        </div>
        <div class="form-group" style="flex:1">
          <label class="label">Release date</label>
          <input id="pe-release" class="input input-full" type="date"
                 value="${(p.release_date || "").slice(0, 10)}" />
        </div>
      </div>
      <div class="form-group">
        <label class="label">Notes</label>
        <input id="pe-notes" class="input input-full" value="${esc(p.notes || "")}" />
      </div>
      <p id="pe-summary" style="font-size:13px;color:var(--t3);margin:4px 0 14px"></p>
      <div class="modal-actions">
        <button class="btn btn-ghost" onclick="App.closeModal()">Cancel</button>
        <button class="btn btn-primary" onclick="App._savePresaleEdit(${id})">Save</button>
      </div>`);
    _presaleEditCalc();
  }

  function _peNum(id) {
    const el = document.getElementById(id);
    if (!el || el.value === "") return null;
    const n = parseFloat(el.value);
    return isNaN(n) ? null : n;
  }

  function _presaleEditCalc() {
    const el = document.getElementById("pe-summary");
    if (!el) return;
    const qty = parseInt(document.getElementById("pe-qty")?.value) || 1;
    const price = _peNum("pe-price") || 0;
    const cost = _peNum("pe-cost") || 0;
    const charged = _peNum("pe-charged") || 0;
    const fees = _peNum("pe-fees") || 0;
    const post = _peNum("pe-shipping");
    const received = qty * price + charged;
    const profit = received - qty * cost - fees - (post || 0);
    const owed = Math.max(received - (_peNum("pe-deposit") || 0), 0);
    el.innerHTML =
      `Takings ${fmtMoney(received)} · cost ${fmtMoney(qty * cost)} · fees ${fmtMoney(fees)}`
      + (post === null ? ' · <span class="red">postage cost not set</span>'
                       : ` · postage ${fmtMoney(post)}`)
      + ` → profit <strong class="${profit < 0 ? "red" : "green"}">${_signedMoney(profit)}</strong>`
      + (owed > 0 && _peOwedApplies ? ` · <span class="red">${fmtMoney(owed)} still owed</span>` : "");
  }

  async function _savePresaleEdit(id) {
    const body = {
      customer: document.getElementById("pe-customer").value.trim(),
      product_name: document.getElementById("pe-name").value.trim(),
      quantity: parseInt(document.getElementById("pe-qty").value) || 1,
      sale_price: _peNum("pe-price") || 0,
      cost_price: _peNum("pe-cost") || 0,
      shipping_charged: _peNum("pe-charged") || 0,
      // Left blank on purpose means "not known yet", which is not the same as
      // free postage — so it is sent as null rather than 0.
      shipping_cost: _peNum("pe-shipping"),
      fees: _peNum("pe-fees") || 0,
      payment_type: document.getElementById("pe-payment").value,
      deposit_amount: _peNum("pe-deposit") || 0,
      sold_date: document.getElementById("pe-sold").value || null,
      release_date: document.getElementById("pe-release").value || null,
      notes: document.getElementById("pe-notes").value.trim(),
    };
    try {
      await api.put(`/api/presales/${id}`, body);
      toast("Presale updated", "success");
      closeModal();
      loadPresales();
    } catch (e) { toast(e.message, "error"); }
  }

  // ── Bot income ──────────────────────────────────────────────────
  let _botIncome = [];

  async function loadBotIncome() {
    const status = document.getElementById("bot-filter")?.value || "";
    try {
      const [rows, stats] = await Promise.all([
        api.get("/api/bot-income" + (status ? "?status=" + status : "")),
        api.get("/api/bot-income/stats"),
      ]);
      _botIncome = rows || [];
      _renderBotStats(stats);
      _renderBotList();
    } catch (e) { toast(e.message, "error"); }
  }

  function _renderBotStats(s) {
    const el = document.getElementById("bot-stats");
    if (!el) return;
    el.innerHTML = `
      <div class="stat-card"><div class="stat-label">Received</div>
        <div class="stat-value green">${fmtMoney(s.paid)}</div>
        <div class="stat-sub">${s.jobs} job${s.jobs === 1 ? "" : "s"}</div></div>
      <div class="stat-card"><div class="stat-label">Outstanding</div>
        <div class="stat-value ${s.unpaid > 0 ? "red" : ""}">${fmtMoney(s.unpaid)}</div>
        <div class="stat-sub">${s.unpaid > 0 ? "not yet paid" : "all collected"}</div></div>
      <div class="stat-card"><div class="stat-label">Checkouts</div>
        <div class="stat-value">${s.checkouts}</div>
        <div class="stat-sub">${s.clients} client${s.clients === 1 ? "" : "s"}</div></div>
      <div class="stat-card"><div class="stat-label">Avg per checkout</div>
        <div class="stat-value">${fmtMoney(s.avg_per_checkout)}</div>
        <div class="stat-sub">your effective rate</div></div>`;
  }

  function _renderBotList() {
    const el = document.getElementById("bot-list");
    if (!el) return;
    if (!_botIncome.length) {
      el.innerHTML = emptyState("🤖", "No checkouts logged",
        "Log a cook and the fee lands here — kept separate from resale profit so each stream stays visible.",
        { label: "+ Log Checkout", onclick: "App.openBotIncomeModal()" });
      return;
    }
    el.innerHTML = `<div class="card fetch-list">${_botIncome.map(b => `
      <div class="fetch-row" style="cursor:default">
        <div class="fetch-row-info">
          <div class="fetch-row-title">${esc(b.client)}${b.drop_name ? " — " + esc(b.drop_name) : ""}</div>
          <div class="fetch-row-meta">
            ${b.income_date ? fmtDate(b.income_date) : ""}
            · ${b.checkouts} checkout${b.checkouts === 1 ? "" : "s"}
            ${b.notes ? " · " + esc(b.notes) : ""}
          </div>
        </div>
        <div class="fetch-row-amt ${b.status === "paid" ? "green" : "red"}">${fmtMoney(b.fee)}</div>
        <div class="row-actions">
          <button class="btn btn-ghost btn-sm" onclick="App.toggleBotPaid(${b.id}, '${b.status}')">
            ${b.status === "paid" ? "Mark unpaid" : "Mark paid"}
          </button>
          <button class="btn-icon" title="Edit"   onclick="App.openBotIncomeModal(${b.id})">✏</button>
          <button class="btn-icon" title="Delete" onclick="App.deleteBotIncome(${b.id})">🗑</button>
        </div>
      </div>`).join("")}</div>`;
  }

  function openBotIncomeModal(id = null) {
    const isEdit = id !== null;
    const b = isEdit ? (_botIncome.find(x => x.id === id) || {}) : {};
    const today = new Date().toISOString().slice(0, 10);
    showModal(isEdit ? "Edit checkout" : "Log a checkout", `<form id="bot-form">
      <div class="form-row">
        <div class="form-group">
          <label class="label">Client *</label>
          <input id="bi-client" class="input input-full" required placeholder="@handle" value="${esc(b.client)}" />
        </div>
        <div class="form-group">
          <label class="label">Drop / release</label>
          <input id="bi-drop" class="input input-full" placeholder="e.g. Jordan 4 Bred" value="${esc(b.drop_name)}" />
        </div>
      </div>
      <div class="form-row">
        <div class="form-group">
          <label class="label">Fee charged (AUD) *</label>
          <input id="bi-fee" class="input input-full" type="number" step="0.01" min="0" required value="${b.fee ?? ""}" placeholder="0.00" />
        </div>
        <div class="form-group">
          <label class="label">Checkouts</label>
          <input id="bi-checkouts" class="input input-full" type="number" min="0" value="${b.checkouts ?? 1}" />
        </div>
      </div>
      <div class="form-row">
        <div class="form-group">
          <label class="label">Date</label>
          <input id="bi-date" class="input input-full" type="date" value="${esc(b.income_date || today)}" />
        </div>
        <div class="form-group">
          <label class="label">Status</label>
          <select id="bi-status" class="select input-full">
            <option value="unpaid" ${b.status === "paid" ? "" : "selected"}>Unpaid</option>
            <option value="paid" ${b.status === "paid" ? "selected" : ""}>Paid</option>
          </select>
        </div>
      </div>
      <div class="form-group">
        <label class="label">Notes</label>
        <input id="bi-notes" class="input input-full" value="${esc(b.notes)}" />
      </div>
      <div class="form-actions">
        <button type="button" class="btn btn-ghost" onclick="App.closeModal()">Cancel</button>
        <button type="submit" class="btn btn-primary">${isEdit ? "Save Changes" : "Log Checkout"}</button>
      </div>
    </form>`);

    document.getElementById("bot-form").onsubmit = async (ev) => {
      ev.preventDefault();
      const body = {
        client: document.getElementById("bi-client").value.trim(),
        drop_name: document.getElementById("bi-drop").value.trim() || null,
        fee: parseFloat(document.getElementById("bi-fee").value) || 0,
        checkouts: parseInt(document.getElementById("bi-checkouts").value) || 1,
        income_date: document.getElementById("bi-date").value || null,
        status: document.getElementById("bi-status").value,
        notes: document.getElementById("bi-notes").value.trim() || null,
      };
      try {
        if (isEdit) await api.put("/api/bot-income/" + id, body);
        else await api.post("/api/bot-income", body);
        _hideModal();
        toast(isEdit ? "Updated" : "Checkout logged", "success");
        loadBotIncome();
        loadStats();
      } catch (e) { toast(e.message, "error"); }
    };
  }

  // ── Paste a cook report ─────────────────────────────────────────
  let _botParsed = null;

  function openBotPasteModal() {
    _botParsed = null;
    const today = new Date().toISOString().slice(0, 10);
    showModal("Paste a cook report", `
      <p class="muted" style="font-size:12px;margin:0 0 10px">
        Paste the message you send the client. Each fee line becomes one entry, and
        the maths is checked against the links before anything is saved. If the
        message doesn't follow the usual shape, Claude reads it instead.
      </p>
      <textarea id="bot-paste" class="input input-full" rows="10"
                placeholder="ClientName&#10;Product x8&#10;  https://.../thank_you&#10;$30 x 8 = $240"></textarea>
      <div class="form-row" style="margin-top:12px">
        <div class="form-group">
          <label class="label">Date</label>
          <input id="bot-paste-date" class="input input-full" type="date" value="${today}" />
        </div>
        <div class="form-group">
          <label class="label">Status</label>
          <select id="bot-paste-status" class="select input-full">
            <option value="unpaid">Unpaid</option>
            <option value="paid">Paid</option>
          </select>
        </div>
      </div>
      <div id="bot-paste-preview" style="margin-top:12px"></div>
      <div class="form-actions">
        <button type="button" class="btn btn-ghost" onclick="App.closeModal()">Cancel</button>
        <button type="button" class="btn btn-ghost btn-sm" id="bot-paste-ai"
                onclick="App.previewBotPaste(true)" title="Force a re-read with Claude">✨ Read with AI</button>
        <button type="button" class="btn btn-secondary" onclick="App.previewBotPaste()">Preview</button>
        <button type="button" class="btn btn-primary" id="bot-paste-import"
                onclick="App.importBotPaste()" disabled>Import</button>
      </div>`);
  }

  async function previewBotPaste(useAi) {
    const text = document.getElementById("bot-paste").value;
    const btn = document.getElementById("bot-paste-import");
    const ai = document.getElementById("bot-paste-ai");
    if (useAi && ai) { ai.disabled = true; ai.textContent = "Reading…"; }
    try {
      _botParsed = await api.post("/api/bot-income/parse",
                                  useAi ? { text, use_ai: true } : { text });
      _renderBotPastePreview();
    } catch (e) {
      document.getElementById("bot-paste-preview").innerHTML =
        `<div class="banner">${esc(e.message)}</div>`;
      btn.disabled = true;
    } finally {
      if (ai) { ai.disabled = false; ai.textContent = "✨ Read with AI"; }
    }
  }

  function _renderBotPastePreview() {
    const box = document.getElementById("bot-paste-preview");
    const btn = document.getElementById("bot-paste-import");
    const r = _botParsed;
    if (!box || !r) return;

    const jobs = r.jobs || [];
    const rows = jobs.map((j, i) => `
      <div class="fetch-row" style="cursor:default">
        <div class="fetch-row-info">
          <div class="fetch-row-title">${j.client ? esc(j.client) + " — " : ""}${esc(j.drop_name)}</div>
          <div class="fetch-row-meta">
            ${j.order_ref ? `<span class="order-num">${esc(j.order_ref)}</span> · ` : ""}
            ${j.checkouts} checkout${j.checkouts === 1 ? "" : "s"} @ ${fmtMoney(j.rate)}
            ${j.multiplier !== 1 ? " × " + j.multiplier + (j.multiplier_label ? " (" + esc(j.multiplier_label) + ")" : "") : ""}
          </div>
        </div>
        <div class="fetch-row-amt green">${fmtMoney(j.fee)}</div>
        <button class="btn-icon" title="Remove this section"
                onclick="App.removeBotPasteJob(${i})">✕</button>
      </div>`).join("");

    // Warnings are shown but never block: the message is the user's source of
    // truth, they just need to see where it disagrees with itself.
    const warn = (r.warnings || []).length
      ? `<div class="banner" style="margin:10px 0">${r.warnings.map(esc).join("<br>")}</div>` : "";
    const aiErr = r.ai_error
      ? `<div class="banner" style="margin:10px 0">${esc(r.ai_error)}</div>` : "";

    const total = jobs.reduce((n, j) => n + (j.fee || 0), 0);
    const checkouts = jobs.reduce((n, j) => n + (j.checkouts || 0), 0);
    // Once a section is removed the message total no longer applies, so only
    // compare against it while the parse is untouched.
    const mismatch = !r._edited && r.stated_total != null
                     && Math.abs(r.stated_total - total) > 0.02;

    box.innerHTML = `${aiErr}${warn}
      <div class="card fetch-list">${rows ||
        '<div class="empty" style="padding:14px">Nothing left to import.</div>'}</div>
      <p style="margin:10px 0 0;font-size:13px">
        <strong>${r.client ? esc(r.client)
                  : (r.clients && r.clients.length ? r.clients.length + " clients" : "No client")}</strong> ·
        ${checkouts} checkout${checkouts === 1 ? "" : "s"} ·
        <strong>${fmtMoney(total)}</strong>
        ${mismatch ? ` <span class="red">(message says ${fmtMoney(r.stated_total)})</span>` : ""}
        ${r.allocated_from_total
          ? ` <span class="muted">· no per-line prices, so ${fmtMoney(r.stated_total)} split evenly
              at ${fmtMoney(r.allocation_rate)} per ${esc(r.allocation_unit)}</span>` : ""}
        ${r.source === "claude" ? ` <span class="muted">· read by Claude</span>` : ""}
        ${r._edited ? ` <span class="muted">· ${r.jobs.length} of ${r._originalCount} sections kept</span>` : ""}
      </p>`;
    btn.disabled = !(jobs.length && (r.client || jobs.every(j => j.client)));
  }

  function removeBotPasteJob(index) {
    if (!_botParsed) return;
    if (_botParsed._originalCount == null) _botParsed._originalCount = _botParsed.jobs.length;
    _botParsed.jobs.splice(index, 1);
    _botParsed._edited = true;
    _renderBotPastePreview();
  }

  async function importBotPaste() {
    if (!_botParsed) return;
    const btn = document.getElementById("bot-paste-import");
    btn.disabled = true; btn.textContent = "Importing…";
    try {
      const r = await api.post("/api/bot-income/import", {
        client: _botParsed.client || "",   // per-checkout rows carry their own
        jobs: _botParsed.jobs,
        income_date: document.getElementById("bot-paste-date").value || null,
        status: document.getElementById("bot-paste-status").value,
      });
      _hideModal();
      toast(`Imported ${r.created} entr${r.created === 1 ? "y" : "ies"}`, "success");
      loadBotIncome();
      loadStats();
    } catch (e) {
      toast(e.message, "error");
      btn.disabled = false; btn.textContent = "Import";
    }
  }

  async function toggleBotPaid(id, current) {
    try {
      await api.put("/api/bot-income/" + id, { status: current === "paid" ? "unpaid" : "paid" });
      loadBotIncome();
      loadStats();
    } catch (e) { toast(e.message, "error"); }
  }

  async function deleteBotIncome(id) {
    if (!confirm("Delete this entry?")) return;
    try {
      await api.del("/api/bot-income/" + id);
      toast("Deleted", "info");
      loadBotIncome();
      loadStats();
    } catch (e) { toast(e.message, "error"); }
  }

  // ── Fetcher (review order emails before importing) ──────────────
  let _fetchCandidates = [];
  let _fetcherLoaded = false;
  // True when the last fetch spanned more than one mailbox, so rows say which.
  let _fetchMultiAccount = false;

  async function _initFetcher() {
    if (_fetcherLoaded) return;
    _fetcherLoaded = true;
    // default the date range to the last 7 days
    const to = document.getElementById("fetch-to");
    const from = document.getElementById("fetch-from");
    const today = new Date();
    const wk = new Date(today.getTime() - 6 * 86400000);
    if (to && !to.value) to.value = today.toISOString().slice(0, 10);
    if (from && !from.value) from.value = wk.toISOString().slice(0, 10);
    try {
      const merchants = await api.get("/api/fetcher/merchants");
      const sel = document.getElementById("fetch-merchant");
      merchants.forEach(m => {
        const o = document.createElement("option");
        o.value = m; o.textContent = m; sel.appendChild(o);
      });
    } catch (e) { /* leave "All retailers" */ }
    try {
      const accounts = await api.get("/api/fetcher/accounts");
      const sel = document.getElementById("fetch-account");
      accounts.forEach(a => {
        const o = document.createElement("option");
        o.value = a.username; o.textContent = a.username; sel.appendChild(o);
      });
      // One mailbox: the picker is noise, so hide it rather than offer a
      // choice of one.
      if (accounts.length < 2) sel.closest(".form-group")?.style.setProperty("display", "none");
    } catch (e) { /* leave "All accounts" */ }
  }

  async function runFetcher() {
    const btn = document.getElementById("fetch-run-btn");
    const box = document.getElementById("fetcher-results");
    const since = document.getElementById("fetch-from").value || null;
    const before = document.getElementById("fetch-to").value || null;
    const merchant = document.getElementById("fetch-merchant").value || null;
    const account = document.getElementById("fetch-account")?.value || null;

    btn.disabled = true; btn.textContent = "Fetching…";
    box.innerHTML = `<div class="empty-state"><div class="empty-state-icon">📨</div>
      <p>Scanning ${account ? esc(account) : "your inbox"}…</p></div>`;
    try {
      const r = await api.post("/api/fetcher/fetch", { since, before, merchant, account });
      _fetchCandidates = r.candidates || [];
      _fetchMultiAccount = new Set(_fetchCandidates.map(c => c.account).filter(Boolean)).size > 1;
      _renderFetcherResults();
    } catch (e) {
      box.innerHTML = `<div class="empty-state"><div class="empty-state-icon">⚠️</div><p>${esc(e.message)}</p></div>`;
    } finally {
      btn.disabled = false; btn.textContent = "🔍 Fetch orders";
    }
  }

  function _renderFetcherResults() {
    const box = document.getElementById("fetcher-results");
    if (!_fetchCandidates.length) {
      box.innerHTML = emptyState("📭", "No order emails found",
        "Nothing matched that date range and retailer. Widen the dates, or check the retailer is enabled in Settings.");
      return;
    }
    // Rows that would change something, and parsed cleanly, are ticked by
    // default. A row that changes nothing -- a personal store, a courier
    // notice with no order to attach to -- cannot be ticked at all.
    _fetchCandidates.forEach((c, i) => {
      c._id = i;
      if (c._selected === undefined) c._selected = _fetchCanAdd(c) && !c.needs_review;
      if (!_fetchCanAdd(c)) c._selected = false;
    });

    const rows = _fetchCandidates.map(c => {
      const badges = [];
      if (c.already_imported) badges.push(`<span class="badge badge-cancelled">Already in Margin Mate</span>`);
      if (c.needs_review) badges.push(`<span class="badge badge-shipped">Needs review</span>`);
      const can = _fetchCanAdd(c);
      const dim = can ? "" : ' style="opacity:.55"';
      // What importing this row would do, in the scan's own terms -- a
      // courier's notice updates an order, a membership is an expense.
      const note = c.note && !c.already_imported
        ? `<div class="fetch-row-note ${can ? "" : "muted"}">${esc(c.note)}</div>` : "";
      // Only worth showing when more than one mailbox is in play — otherwise
      // it's the same string on every row.
      const acct = _fetchMultiAccount && c.account
        ? ` · <span class="muted">${esc(c.account)}</span>` : "";
      return `<label class="fetch-row"${dim}>
        <input type="checkbox" class="fetch-cb" data-id="${c._id}" ${c._selected ? "checked" : ""}
               ${can ? "" : "disabled"} onchange="App._onFetchSelect(${c._id}, this.checked)" />
        <span class="order-merchant-tag ${MERCHANT_TAG_CLS[c.merchant] || "m-def"}">${MERCHANT_ABBREV[c.merchant] || (c.merchant||"?").slice(0,3).toUpperCase()}</span>
        <div class="fetch-row-info">
          <div class="fetch-row-title">${esc(c.item_description || c.email_subject || "Untitled order")}</div>
          <div class="fetch-row-meta">
            ${c.order_number ? `<span class="order-num">${esc(c.order_number)}</span> · ` : ""}
            ${c.status || "?"}${c.quantity ? ` · qty ${c.quantity}` : ""}${c.order_date ? ` · ${fmtDate(c.order_date)}` : ""}${c.email_count > 1 ? ` · ${c.email_count} emails` : ""}${acct}
            ${badges.length ? " · " + badges.join(" ") : ""}
          </div>
          ${note}
        </div>
        <div class="fetch-row-amt">${c.amount != null ? fmtMoney(c.amount) : "—"}</div>
      </label>`;
    }).join("");

    box.innerHTML = `
      <div class="fetch-toolbar">
        <div>
          <span id="fetch-count-label" class="fetch-count"></span>
          <button class="btn btn-ghost btn-sm" onclick="App._fetchSelectAll(true)">Select all</button>
          <button class="btn btn-ghost btn-sm" onclick="App._fetchSelectAll(false)">Select none</button>
          <button class="btn btn-ghost btn-sm" onclick="App._fetchSelectNew()">Only new</button>
        </div>
        <button id="fetch-add-btn" class="btn btn-primary" onclick="App.commitFetched()">+ Add selected</button>
      </div>
      <div class="card fetch-list">${rows}</div>`;
    _updateFetchCount();
  }

  function _onFetchSelect(id, checked) {
    const c = _fetchCandidates.find(x => x._id === id);
    if (c) c._selected = checked;
    _updateFetchCount();
  }

  // Whether importing this row would change anything. Rows from an older
  // server have no `selectable`, so fall back to "not imported yet".
  function _fetchCanAdd(c) {
    return c.selectable !== undefined ? !!c.selectable : !c.already_imported;
  }

  function _fetchSelectAll(on) {
    _fetchCandidates.forEach(c => c._selected = on && _fetchCanAdd(c));
    document.querySelectorAll(".fetch-cb").forEach(cb => {
      const c = _fetchCandidates.find(x => x._id === Number(cb.dataset.id));
      cb.checked = c ? c._selected : false;
    });
    _updateFetchCount();
  }

  function _fetchSelectNew() {
    _fetchCandidates.forEach(c => c._selected = _fetchCanAdd(c) && !c.needs_review);
    document.querySelectorAll(".fetch-cb").forEach(cb => {
      const c = _fetchCandidates.find(x => x._id === Number(cb.dataset.id));
      cb.checked = c ? c._selected : false;
    });
    _updateFetchCount();
  }

  function _updateFetchCount() {
    const n = _fetchCandidates.filter(c => c._selected).length;
    const label = document.getElementById("fetch-count-label");
    if (label) label.textContent = `${n} of ${_fetchCandidates.length} selected`;
    const btn = document.getElementById("fetch-add-btn");
    if (btn) { btn.disabled = n === 0; btn.textContent = n ? `+ Add ${n} to Margin Mate` : "+ Add selected"; }
  }

  async function commitFetched() {
    // Each row goes back with its emails' plans, and the server carries those
    // out exactly as the inbox scan would.
    const chosen = _fetchCandidates.filter(c => c._selected)
      .map(c => ({ plans: c.plans || [] }));
    if (!chosen.length) return;
    const btn = document.getElementById("fetch-add-btn");
    btn.disabled = true; btn.textContent = "Adding…";
    try {
      const r = await api.post("/api/fetcher/commit", { orders: chosen });
      toast(`${r.added} change${r.added === 1 ? "" : "s"} made${r.skipped ? ` · ${r.skipped} already in Margin Mate` : ""}`, "success");
      // drop the imported ones from the list and refresh their flags
      _fetchCandidates = _fetchCandidates.filter(c => !c._selected);
      _fetchCandidates.forEach(c => c._id = undefined);
      _renderFetcherResults();
      loadStats?.();
    } catch (e) {
      toast(e.message, "error");
      btn.disabled = false; btn.textContent = "+ Add selected";
    }
  }

  // ── Email check ────────────────────────────────────────────────
  async function checkEmails() {
    const icon = document.getElementById("sync-icon");
    if (icon) icon.classList.add("spin");
    try {
      await api.post("/api/email/check", {});
      toast("Email check started…", "info");
      pollEmailStatus();
    } catch(e) { toast(e.message, "error"); }
  }

  async function checkEmailsSince() {
    const since = document.getElementById("email-since").value;
    if (!since) { toast("Pick a date first", "info"); return; }
    const icon = document.getElementById("sync-icon");
    if (icon) icon.classList.add("spin");
    try {
      const r = await api.post("/api/email/check", { since });
      toast(`Scanning emails from ${fmtDate(since)} (${r.days} day${r.days === 1 ? "" : "s"})…`, "info");
      pollEmailStatus();
    } catch(e) { toast(e.message, "error"); }
  }

  async function checkEmailsToday() {
    try {
      await api.post("/api/email/check", { today_only: true });
      toast("Checking today's emails…", "info");
      pollEmailStatus();
    } catch(e) { toast(e.message, "error"); }
  }

  function pollEmailStatus() {
    if (_statusPoll) clearInterval(_statusPoll);
    const update = async () => {
      try {
        const s = await api.get("/api/email/status");
        const chip = document.getElementById("email-chip");
        if (chip) {
          chip.className = `email-chip ${s.status}`;
          chip.textContent = s.status === "running" ? "Checking…" : (s.message || s.status);
        }
        const imp = document.getElementById("email-last-import");
        if (imp) imp.textContent = _lastImportText(s);
        const icon = document.getElementById("sync-icon");
        if (icon) icon.classList.toggle("spin", s.status === "running");
        renderCheckInfo(s);
        if (s.status !== "running" && _statusPoll) {
          clearInterval(_statusPoll); _statusPoll = null;
          if (s.status === "idle" && document.getElementById("tab-orders").classList.contains("active")) {
            loadOrders(); loadStats();
          }
        }
      } catch(e) {}
    };
    update();
    _statusPoll = setInterval(update, 2000);
  }

  // What the last check that brought something in did, and when. The scan
  // also runs on its own every few minutes, so the latest check is often one
  // that found nothing left -- this says what came in before it.
  function _lastImportText(s) {
    if (!s || !s.last_import_at) return "";
    const d = new Date(s.last_import_at);
    if (isNaN(d)) return "";
    const time = d.toLocaleTimeString(_money.locale, { hour: "numeric", minute: "2-digit" });
    const today = d.toDateString() === new Date().toDateString();
    const when = today ? time : `${fmtDate(s.last_import_at)} ${time}`;
    const n = s.last_import_count || 0;
    return `Last import ${when} · ${n} change${n === 1 ? "" : "s"}`;
  }

  async function _refreshEmailChip() {
    if (_statusPoll) return;                 // a check is already being watched
    try {
      const s = await api.get("/api/email/status");
      if (s.status === "running") { pollEmailStatus(); return; }
      const chip = document.getElementById("email-chip");
      if (chip) { chip.className = `email-chip ${s.status}`; chip.textContent = s.message || s.status; }
      const imp = document.getElementById("email-last-import");
      if (imp) imp.textContent = _lastImportText(s);
    } catch (e) { /* the next minute will try again */ }
  }

  function renderCheckInfo(s) {
    const el = document.getElementById("email-check-info");
    if (!el) return;
    const last = s.last_check
      ? fmtDate(s.last_check) + " " + new Date(s.last_check).toLocaleTimeString(_money.locale)
      : "Never";
    el.innerHTML = `
      <div class="check-row"><span class="check-key">Status</span><span class="check-val">${esc(s.status)}</span></div>
      <div class="check-row"><span class="check-key">Last check</span><span class="check-val">${last}</span></div>
      <div class="check-row"><span class="check-key">Last import</span><span class="check-val">${esc(_lastImportText(s).replace(/^Last import /, "") || "Nothing yet")}</span></div>
      <div class="check-row"><span class="check-key">Message</span><span class="check-val">${esc(s.message)}</span></div>`;
  }

  // ── Settings / Config ──────────────────────────────────────────
  function _renderImapAccounts(accounts) {
    const container = document.getElementById("imap-accounts-list");
    if (!container) return;
    if (!accounts.length) accounts = [{ host: "imap.gmail.com", port: 993, username: "", password: "" }];
    container.innerHTML = accounts.map((acc, i) => `
      <div class="imap-account-card" data-idx="${i}" style="${i > 0 ? "border-top:1px solid var(--b1);margin-top:16px;padding-top:16px" : ""}">
        <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:10px">
          <span style="font-weight:600;font-size:13px;color:var(--t2)">Account ${i + 1}${acc.username ? " · " + esc(acc.username) : ""}</span>
          ${accounts.length > 1 ? `<button class="btn btn-ghost btn-sm" onclick="App.removeImapAccount(${i})" style="color:var(--red)">Remove</button>` : ""}
        </div>
        <div class="form-row">
          <div class="form-group">
            <label class="label">IMAP Host</label>
            <input class="input input-full acc-host" placeholder="imap.gmail.com" value="${esc(acc.host || "imap.gmail.com")}" />
          </div>
          <div class="form-group">
            <label class="label">Port</label>
            <input class="input input-full acc-port" type="number" placeholder="993" value="${acc.port || 993}" style="width:80px" />
          </div>
        </div>
        <div class="form-group">
          <label class="label">Email / Username</label>
          <input class="input input-full acc-user" type="email" value="${esc(acc.username || "")}" />
        </div>
        <div class="form-group">
          <label class="label">App Password</label>
          <input class="input input-full acc-pass" type="password" placeholder="••••••••" value="${esc(acc.password || "")}" />
          <p class="hint">Gmail requires an <strong>App Password</strong> — not your account password.</p>
        </div>
      </div>`).join("");
  }

  function _collectImapAccounts() {
    return [...document.querySelectorAll(".imap-account-card")].map(card => ({
      host:     card.querySelector(".acc-host")?.value || "imap.gmail.com",
      port:     parseInt(card.querySelector(".acc-port")?.value) || 993,
      username: card.querySelector(".acc-user")?.value || "",
      password: card.querySelector(".acc-pass")?.value || "",
    }));
  }

  function addImapAccount() {
    const accounts = _collectImapAccounts();
    accounts.push({ host: "imap.gmail.com", port: 993, username: "", password: "" });
    _renderImapAccounts(accounts);
  }

  function removeImapAccount(idx) {
    const accounts = _collectImapAccounts();
    accounts.splice(idx, 1);
    _renderImapAccounts(accounts);
  }

  async function loadConfig() {
    try {
      _config = await api.get("/api/config");
      const imap = _config.imap || {};
      // Populate accounts — support both old single-account and new accounts array
      const accounts = imap.accounts && imap.accounts.length
        ? imap.accounts
        : [{ host: imap.host || "imap.gmail.com", port: imap.port || 993,
             username: imap.username || "", password: imap.password || "" }];
      _renderImapAccounts(accounts);
      const autoCheck = imap.auto_check !== false;
      document.getElementById("cfg-auto-check").checked = autoCheck;
      const wrap = document.getElementById("cfg-interval-wrap");
      if (wrap) wrap.style.display = autoCheck ? "" : "none";
      document.getElementById("cfg-auto-check").onchange = function() {
        if (wrap) wrap.style.display = this.checked ? "" : "none";
      };
      document.getElementById("cfg-interval").value = imap.check_interval_seconds || 300;
      document.getElementById("cfg-days").value      = imap.scan_days_back || 30;
      const fxEl = document.getElementById("cfg-fx-margin");
      if (fxEl) {
        const pct = (_config.preferences || {}).fx_margin_pct;
        fxEl.value = pct == null ? 3 : pct;
        _renderFxHint();
      }
      const container = document.getElementById("merchant-toggles");
      container.innerHTML = Object.entries(_config.merchants || {}).map(([name, cfg]) => `
        <div class="merchant-row">
          <div>
            <div class="merchant-name">${MERCHANT_EMOJI[name]||"🛍"} ${name}</div>
            <div class="merchant-patterns">${(cfg.sender_patterns||[]).join(", ")}</div>
          </div>
          <label class="toggle">
            <input type="checkbox" id="toggle-${name}" ${cfg.enabled?"checked":""} />
            <span class="toggle-track"></span>
          </label>
        </div>`).join("");

      const prefs = _config.preferences || {};
      const curEl = document.getElementById("cfg-currency");
      const locEl = document.getElementById("cfg-locale");
      if (curEl) curEl.value = prefs.currency || "AUD";
      if (locEl) locEl.value = prefs.locale  || "en-AU";
      pollEmailStatus();
    } catch(e) { toast("Failed to load config", "error"); }
  }

  async function saveConfig() {
    const autoCheck = document.getElementById("cfg-auto-check")?.checked ?? true;
    const data = { imap: {
      auto_check:             autoCheck,
      accounts:               _collectImapAccounts(),
      check_interval_seconds: parseInt(document.getElementById("cfg-interval").value) || 300,
      scan_days_back:         parseInt(document.getElementById("cfg-days").value) || 30,
    }};
    try { await api.put("/api/config", data); toast("Saved", "success"); loadConfig(); }
    catch(e) { toast(e.message, "error"); }
  }

  function _renderFxHint() {
    const el = document.getElementById("fx-margin-hint");
    const pct = parseFloat(document.getElementById("cfg-fx-margin")?.value);
    if (!el) return;
    if (!pct) { el.textContent = "0% uses the raw mid-market rate — usually under-states what your card charges."; return; }
    // A worked example makes an abstract percentage checkable against a statement.
    el.textContent = `Example: NZ$100 at a 0.823 mid-market rate becomes ${fmtMoney(100 * 0.823 * (1 + pct / 100))}.`;
  }

  async function saveMoneyPrefs() {
    const currency = document.getElementById("cfg-currency")?.value || "AUD";
    const locale   = document.getElementById("cfg-locale")?.value   || "en-AU";
    const fxRaw    = document.getElementById("cfg-fx-margin")?.value;
    const fx_margin_pct = fxRaw === "" || fxRaw == null ? undefined : parseFloat(fxRaw);
    try {
      await api.put("/api/config", { preferences: { currency, locale, fx_margin_pct } });
      _renderFxHint();
      _money = { currency, locale };
      toast("Currency updated", "success");
      loadStats();   // re-render the money on cards immediately
      if (document.getElementById("tab-dashboard")?.classList.contains("active")) loadDashboard();
    } catch (e) { toast(e.message, "error"); }
  }

  async function saveMerchants() {
    const merchants = {};
    Object.entries(_config.merchants || {}).forEach(([name, cfg]) => {
      merchants[name] = { ...cfg, enabled: !!document.getElementById(`toggle-${name}`)?.checked };
    });
    try { await api.put("/api/config", { merchants }); toast("Merchant settings saved", "success"); }
    catch(e) { toast(e.message, "error"); }
  }

// ── eBay Integration ───────────────────────────────────────────
  async function loadEbaySettings() {
    loadEbaySyncStatus();          // sync panel is independent of the OAuth card
    try {
      const [cfg, status] = await Promise.all([
        api.get("/api/config"),
        api.get("/api/ebay/status"),
      ]);
      const ebay = cfg.ebay || {};
      const envEl = document.getElementById("ebay-env");
      if (envEl) envEl.value = ebay.environment || "sandbox";
      _setVal("ebay-client-id",     ebay.client_id     || "");
      _setVal("ebay-client-secret", ebay.client_secret ? "••••••••" : "");
      _setVal("ebay-ru-name",       ebay.ru_name       || "");
      const mktEl = document.getElementById("ebay-marketplace");
      if (mktEl) mktEl.value = ebay.marketplace || "EBAY_AU";
      const planEl = document.getElementById("ebay-plan");
      if (planEl) planEl.value = ebay.selling_plan || "pro";
      const bsEl = document.getElementById("ebay-below-standard");
      if (bsEl) bsEl.checked = !!ebay.below_standard;
      const sevEl = document.getElementById("ebay-below-standard-severe");
      if (sevEl) sevEl.checked = !!ebay.below_standard_severe;
      _setVal("ebay-ad-rate", ebay.ad_rate_pct ?? "");
      // keep the shared fee engine in sync
      _ebaySelling = {
        selling_plan:          ebay.selling_plan || "pro",
        below_standard:        !!ebay.below_standard,
        below_standard_severe: !!ebay.below_standard_severe,
        abn_exempt:            !!ebay.abn_exempt,
        ad_rate:               _adRate(ebay.ad_rate_pct),
      };
      _renderEbayTierStatus();

      const urlEl = document.getElementById("ebay-callback-url");
      if (urlEl) urlEl.textContent = status.callback_url || "—";

      const badge      = document.getElementById("ebay-status-badge");
      const disconnBtn = document.getElementById("ebay-disconnect-btn");
      // Running the sync is no longer a button on this form -- it sits on the
      // lane it fills -- so there is nothing here to enable or disable.
      if (status.connected) {
        if (badge)      { badge.className = "badge badge-delivered"; badge.textContent = "Connected"; }
        if (disconnBtn) disconnBtn.style.display = "";
      } else {
        if (badge)      { badge.className = "badge badge-confirmed"; badge.textContent = "Not connected"; }
        if (disconnBtn) disconnBtn.style.display = "none";
      }
    } catch(e) { /* settings not loaded yet */ }
  }

  function _setVal(id, val) {
    const el = document.getElementById(id);
    if (el) el.value = val;
  }

  function _ebayEnvChange() { /* could update placeholder text */ }

  function _copyEbayCallback() {
    const url = document.getElementById("ebay-callback-url")?.textContent || "";
    navigator.clipboard?.writeText(url).then(() => toast("Callback URL copied", "success"))
      .catch(() => toast("Copy failed — select the URL manually", "error"));
  }

  async function _renderEbayTierStatus() {
    const el = document.getElementById("ebay-tier-status");
    if (!el) return;
    try {
      const t = await api.get("/api/ebay/trailing-sales");
      const chosen = document.getElementById("ebay-plan")?.value || _ebaySelling.selling_plan;
      const mismatch = chosen !== t.implied_plan;
      // eBay moves you automatically at the threshold, so surface the real
      // number rather than making the toggle a guess.
      el.innerHTML = `Trailing 12 months on eBay: <strong>${fmtMoney(t.total)}</strong>
        across ${t.sales_count} sale${t.sales_count === 1 ? "" : "s"} ·
        ${t.total > t.threshold
            ? `above the ${fmtMoney(t.threshold)} threshold`
            : `${fmtMoney(t.remaining_to_threshold)} below the ${fmtMoney(t.threshold)} threshold`}
        ${mismatch ? `<br><span class="red">Your sales suggest <strong>${t.implied_plan === "pro" ? "Pro Starter" : "Free Selling"}</strong> — the tier below doesn't match.</span>` : ""}`;
    } catch { el.textContent = ""; }
  }

  async function saveEbaySettings() {
    const env    = document.getElementById("ebay-env")?.value || "sandbox";
    const cid    = document.getElementById("ebay-client-id")?.value.trim()     || "";
    const secret = document.getElementById("ebay-client-secret")?.value.trim() || "";
    const ruName = document.getElementById("ebay-ru-name")?.value.trim()        || "";
    const mkt    = document.getElementById("ebay-marketplace")?.value || "EBAY_AU";
    const data   = { environment: env, client_id: cid, ru_name: ruName, marketplace: mkt };
    if (secret && secret !== "••••••••") data.client_secret = secret;
    const planEl = document.getElementById("ebay-plan");
    if (planEl) {
      data.selling_plan   = planEl.value;
      data.below_standard = !!document.getElementById("ebay-below-standard")?.checked;
      data.below_standard_severe = !!document.getElementById("ebay-below-standard-severe")?.checked;
      data.ad_rate_pct    = parseFloat(document.getElementById("ebay-ad-rate")?.value) || 0;
      _ebaySelling = { selling_plan: data.selling_plan, below_standard: data.below_standard,
                       below_standard_severe: data.below_standard_severe,
                       abn_exempt: !!_ebaySelling.abn_exempt,
                       ad_rate: _adRate(data.ad_rate_pct) };
    }
    try {
      await api.post("/api/ebay/save-settings", data);
      toast("eBay settings saved", "success");
      loadEbaySettings();
    } catch(e) { toast(e.message, "error"); }
  }

  async function connectEbay() {
    try {
      await saveEbaySettings();
      // "Connected" alone says nothing here: reconnecting starts out connected
      // on the old token, so the old poll declared success in three seconds
      // having seen nothing. Wait for this sign-in to land instead.
      const before = (await api.get("/api/ebay/status").catch(() => ({}))).connected_at || "";
      // The app window cannot open pop-ups, so the server opens eBay in the
      // system browser; a plain browser tab falls back to opening it here.
      const r = await api.post("/api/ebay/open-login", {}).catch(() => null);
      if (!r || !r.opened) {
        const { url } = await api.get("/api/ebay/auth-url");
        window.open(url, "_blank");
      }
      toast("eBay sign-in opened in your browser — approve it there", "info");
      let tries = 0;
      const poll = setInterval(async () => {
        tries++;
        const s = await api.get("/api/ebay/status").catch(() => ({}));
        if (s.connected_at && s.connected_at !== before) {
          clearInterval(poll);
          loadEbaySettings();
          loadEbaySyncStatus();
          toast("eBay connected!", "success");
        }
        if (tries >= 100) clearInterval(poll);    // five minutes
      }, 3000);
    } catch(e) { toast(e.message, "error"); }
  }

  function jumpToSetting(e, id) {
    e.preventDefault();
    const target = document.getElementById(id);
    if (!target) return;
    // The window does not scroll here -- a panel does. Rather than name one and
    // be wrong if the shell changes, walk up for whichever ancestor actually
    // has somewhere to scroll to.
    let box = target.parentElement;
    while (box && box !== document.body) {
      const oy = getComputedStyle(box).overflowY;
      if (/(auto|scroll)/.test(oy) && box.scrollHeight > box.clientHeight + 4) break;
      box = box.parentElement;
    }
    if (!box || box === document.body) box = document.scrollingElement;
    const top = target.getBoundingClientRect().top - box.getBoundingClientRect().top
              + box.scrollTop - 56;              // clear the sticky jump bar
    box.scrollTo({ top: Math.max(0, top), behavior: "smooth" });
    document.querySelectorAll(".settings-jump a").forEach(a => a.classList.remove("active"));
    e.currentTarget.classList.add("active");
  }

  // ── eBay review queue ──────────────────────────────────────────────────
  // Sync refuses to guess which product a sold listing was, because a wrong
  // match consumes the wrong FIFO lot and corrupts the sale's profit and the
  // remaining stock's cost basis at once. So it queues them here, ranked, and
  // the answer is remembered — you map a listing once, not every sync.
  let _reviewItems = [];
  // "slabs" shows each queued sale as a card with its product picture. A
  // Pokemon set drops a dozen items whose titles differ by two words, and at
  // row height they cannot be told apart -- which is how the wrong one gets
  // matched. Remembered per device.
  let _reviewView = localStorage.getItem("mm-review-view") || "rows";
  // The <option> markup per queued line, kept so an extra bundle pick offers the
  // same choices as the first without rebuilding the suggestion list.
  const _reviewOpts = {};
  // Which incoming group each option stands for, keyed by the order id its
  // value carries. One option can cover several orders of the same product, and
  // resolving it has to know which ones.
  const _reviewIncoming = {};
  // How many extra product rows each queued line has grown.
  const _reviewExtra = {};

  async function openReviewQueue() {
    try {
      _reviewItems = await api.get("/api/review-items");
    } catch (e) { toast(e.message, "error"); return; }
    showModal("Unmatched eBay sales", _reviewQueueHtml(), { wide: true });
  }

  // On Today the queue is one lane of four, so it shows the first few and
  // expands on request: twenty slabs inline pushed presales and arrivals off
  // the bottom of a page whose whole point is that you can see all of it. In
  // the modal there is nothing to push, so no cap is passed and none applies.
  let _reviewShowAll = false;
  function showAllReviews() { _reviewShowAll = true; _repaintReview(); }

  function _reviewQueueHtml(cap) {
    if (!_reviewItems.length) {
      return `<p style="color:var(--t3)">Nothing waiting — every synced sale matched.</p>`;
    }
    const shipped = _reviewItems.filter(r => r.shipped).length;
    const shown = cap && !_reviewShowAll ? _reviewItems.slice(0, cap) : _reviewItems;
    const hidden = _reviewItems.length - shown.length;
    const rows = shown.map(_reviewRowHtml).join("");
    // Rows are faster to clear; slabs are the only way to tell one 30th
    // Celebration item from another. A set releases a dozen products whose
    // names differ by two words, so at row size they are genuinely
    // indistinguishable -- the picture is what identifies them.
    return `
      ${shipped ? `<div class="banner" style="margin-bottom:12px">
        <strong>${shipped}</strong> of these eBay had already shipped. If you
        recorded those by hand, importing them would double your ledger.
        <button class="btn btn-ghost btn-sm" style="margin-left:8px"
                onclick="App.dismissShippedReviews()">Dismiss all ${shipped} shipped</button>
      </div>` : ""}
      <div class="review-toolbar">
        <span class="review-count">${_reviewItems.length} to match</span>
        <div class="view-toggle" role="group" aria-label="How to show these">
          <button class="vt ${_reviewView === "rows" ? "on" : ""}"
                  onclick="App.setReviewView('rows')" aria-pressed="${_reviewView === "rows"}">Rows</button>
          <button class="vt ${_reviewView === "slabs" ? "on" : ""}"
                  onclick="App.setReviewView('slabs')" aria-pressed="${_reviewView === "slabs"}">Slabs</button>
        </div>
      </div>
      <div class="review-list ${_reviewView === "slabs" ? "review-slabs" : ""}">${rows}</div>
      ${hidden ? `<button class="qmore" onclick="App.showAllReviews()"
        >Show all ${_reviewItems.length}<span aria-hidden="true"> &darr;</span></button>` : ""}`;
  }

  function _reviewRowHtml(r) {
    // Grouped, so a long list stays readable and it is obvious which choice
    // records a sale now (stock) and which only remembers the mapping
    // (arriving). Ranked best-first inside each group.
    // One option per PRODUCT. Nine Elite Trainer Boxes bought as three separate
    // BigW orders were three identical lines with nothing to tell them apart;
    // they are one sellable pile, and the orders behind it are this screen's
    // business, not yours. Said out loud when there is more than one, so the
    // single line is never mistaken for a single order.
    const incMap = (_reviewIncoming[r.id] = {});
    const inc = (r.incoming || []).map(s => {
      (s.orders || []).forEach(o => { incMap[o.id] = s; });
      incMap[s.id] = s;
      const spread = (s.orders || []).length > 1 ? ` across ${s.orders.length} orders` : "";
      return `<option value="order:${s.id}">${esc(s.name)} — ${esc(s.merchant || "")} · ${s.remaining} left${spread} · ${s.score}</option>`;
    }).join("");
    const inv = (r.suggestions || []).map(s =>
      `<option value="inv:${s.id}">${esc(s.name)} · ${s.quantity} on hand · ${s.score}</option>`).join("");
    const opts =
      (inc ? `<optgroup label="Arriving later (${r.incoming.length}) — records nothing yet">${inc}</optgroup>` : "")
    + (inv ? `<optgroup label="In stock (${r.suggestions.length}) — records the sale now">${inv}</optgroup>` : "");
    _reviewOpts[r.id] = opts;
    // The picture is what separates one 30th Celebration item from the next.
    // Not lazy-loaded on purpose: a deferred request never 404s for an
    // offscreen card, leaving an empty tile sitting there for good.
    // The listing's OWN eBay photo first -- it is the picture that actually
    // distinguishes one 30th Celebration item from the next. Falls back to the
    // retailer thumbnail, then removes itself, so a missing picture costs
    // nothing but the tile.
    // The fallback URL rides in a data- attribute rather than inside the
    // onerror handler. Interpolating a title into that handler puts it in a JS
    // string context, where encodeURIComponent does nothing useful -- an
    // apostrophe alone ("Trainer's Box") closes the string and breaks the
    // handler, and a crafted eBay title could close it deliberately.
    const fallback = `/api/product-image?name=${encodeURIComponent(r.title || "")}`;
    const thumb = r.listing_id
      ? `<img class="rv-thumb" alt=""
             src="/api/ebay/listing-image?listing_id=${encodeURIComponent(r.listing_id)}"
             data-fallback="${esc(fallback)}" onerror="App._thumbFallback(this)" />`
      : `<img class="rv-thumb" alt="" src="${esc(fallback)}" onerror="this.remove()" />`;

    // What eBay took, and the bite out of it, before any cost is known -- the
    // cost only arrives once you say which order it came from.
    const took = (r.sale_price || 0) + _reviewPostage(r);
    const fee = _reviewFee(r);
    const feePct = took > 0 ? Math.round((fee / took) * 100) : 0;
    const strip = fee > 0 ? `
      <div class="rv-strip" title="${fmtMoney(fee)} of ${fmtMoney(took)} is eBay's cut">
        <div class="rv-bar"><i style="width:${Math.min(100, feePct)}%"></i></div>
        <span class="rv-strip-l">${fmtMoney(took)} in ·
          <b>${fmtMoney(fee)} fee</b> (${feePct}%)</span>
      </div>` : "";

    return `<div class="ic" style="margin-bottom:10px">
      <div class="ic-head">
        <div class="ic-head-left">
          ${r.shipped ? `<span class="badge badge-delivered"><span class="badge-dot"></span>Shipped</span>`
                      : `<span class="badge badge-provisional"><span class="badge-dot"></span>Not shipped</span>`}
        </div>
        <span class="ic-date">${fmtMoney(r.sale_price || 0)} · qty ${r.quantity || 1}</span>
      </div>
      <div class="rv-title-row">${thumb}<p class="ic-title">${esc(r.title || "(no title)")}</p></div>
      ${strip}
      <div class="form-row" style="margin-top:8px">
        <div class="form-group" style="flex:1">
          <select id="rv-pick-${r.id}" class="select input-full"
                  onchange="App._reviewUnitsChanged(${r.id}, ${r.quantity || 1})">
            <option value="">Choose what this was…</option>
            ${opts}
          </select>
        </div>
        <div class="form-group" style="max-width:170px">
          <label class="label" style="font-size:11px">Units per listing</label>
          <input id="rv-units-${r.id}" class="input input-full" type="number" min="1" step="1"
                 value="${r.pack_hint || 1}" oninput="App._reviewUnitsChanged(${r.id}, ${r.quantity || 1})"
                 title="How many of YOUR units ONE listing contains. A 5-pack is 1 here on eBay but 5 of yours." />
        </div>
        <!-- What posting it cost YOU, which is not what the buyer paid and not
             something eBay can tell us. Left blank it stays unknown rather than
             becoming a zero that reads as free postage. -->
        <div class="form-group" style="max-width:170px">
          <label class="label" style="font-size:11px">Postage cost</label>
          <input id="rv-ship-${r.id}" class="input input-full" type="number" min="0" step="0.01"
                 placeholder="${r.shipped ? "what it cost to post" : "known once it ships"}"
                 value="${r.label_postage != null ? r.label_postage.toFixed(2) : ""}"
                 title="What it cost you to post this. Leave blank if you do not know yet — blank stays unknown, 0 would read as free postage." />
          ${r.label_postage != null ? `<p style="font-size:11px;color:var(--t3);margin:4px 0 0">From your eBay postage label</p>` : ""}
        </div>
      </div>
      <div id="rv-extra-${r.id}"></div>
      <div style="margin:-2px 0 8px">
        <button class="btn btn-ghost btn-sm" style="width:auto"
                onclick="App.addReviewPick(${r.id})"
                title="A bundle listing: several DIFFERENT products under one price">+ Add another product</button>
      </div>
      <p id="rv-total-${r.id}" style="font-size:12px;color:var(--t3);margin:-4px 0 8px">
        ${_reviewTotalText(r.quantity || 1, r.pack_hint || 1)}
      </p>
      ${r.pack_hint ? `<p style="font-size:11px;color:var(--yellow);margin:-4px 0 8px">
        Looks like a bundle of ${r.pack_hint} — check before matching, or it
        consumes the wrong number of units.</p>` : ""}
      <div class="form-actions" style="justify-content:flex-start;gap:8px">
        <button class="btn btn-success btn-sm" onclick="App.resolveReview(${r.id})">Match</button>
        <button class="btn btn-ghost btn-sm" onclick="App.resolveReview(${r.id}, true)"
                title="Not something you track — never ask again">Not mine</button>
      </div>
    </div>`;
  }

  // eBay's quantity is how many LISTINGS sold; units-per-listing is how many of
  // your things are inside one. The stock movement is the product of the two,
  // and showing only the inputs left people asking why a qty-2 order still
  // said 1 -- so state the answer.
  function _reviewTotalText(qty, units) {
    const total = (qty || 1) * (units || 1);
    const parts = `eBay sold ${qty}${units > 1 ? ` × ${units} per listing` : ""}`;
    return `${parts} — records ${total} unit${total === 1 ? "" : "s"} of stock`;
  }

  function _reviewUnitsChanged(id, qty) {
    const el = document.getElementById(`rv-total-${id}`);
    if (!el) return;
    const picks = _reviewPicks(id);
    // One product behaves as before. Several is a bundle, and then the useful
    // thing is what each product actually consumes -- "2 x 3 = 6" is the number
    // that has to be right, not the inputs it came from.
    if (picks.length > 1) {
      const parts = picks.map(p => {
        const name = _reviewPickLabel(id, p);
        return `${(qty || 1) * (p.units_per_sale || 1)} × ${name}`;
      });
      el.innerHTML = `eBay sold ${qty} — records ${esc(parts.join(", "))}`;
      return;
    }
    const units = parseInt(document.getElementById(`rv-units-${id}`)?.value) || 1;
    el.textContent = _reviewTotalText(qty, units);
  }

  // The chosen option's own wording, trimmed of the score and stock hints the
  // dropdown adds, so the summary names products rather than ids.
  // eBay's own figures ride along on the queued line, so these need no request.
  function _reviewOrderBlock(r) {
    try { return (JSON.parse(r.payload || "{}")._order) || {}; }
    catch { return {}; }
  }
  function _reviewPostage(r) {
    try {
      const d = JSON.parse(r.payload || "{}").deliveryCost || {};
      return parseFloat((d.shippingCost || {}).value) || 0;
    } catch { return 0; }
  }
  function _reviewFee(r) {
    const o = _reviewOrderBlock(r);
    const fee = parseFloat((o.totalMarketplaceFee || {}).value);
    const basis = parseFloat((o.totalFeeBasisAmount || {}).value);
    if (isNaN(fee)) return 0;
    // One order can carry several lines, so take this line's share of the
    // order-level fee rather than the whole thing.
    const mine = (r.sale_price || 0) + _reviewPostage(r);
    return (!isNaN(basis) && basis > 0) ? +(fee * (mine / basis)).toFixed(2) : fee;
  }

  // One retry, then give up and drop the tile. Assigning onerror before the
  // new src matters: without it a failing fallback re-enters this and loops.
  function _thumbFallback(img) {
    const next = img.dataset.fallback;
    img.onerror = () => img.remove();
    if (next) img.src = next; else img.remove();
  }

  function setReviewView(v) {
    _reviewView = v === "slabs" ? "slabs" : "rows";
    try { localStorage.setItem("mm-review-view", _reviewView); } catch {}
    _repaintReview();
  }

  function _reviewPickLabel(id, pick) {
    const wanted = pick.order_id ? `order:${pick.order_id}` : `inv:${pick.inventory_id}`;
    for (const sel of document.querySelectorAll(`[id^="rv-pick-${id}"]`)) {
      if (sel.value !== wanted) continue;
      return (sel.options[sel.selectedIndex]?.text || "").split(" — ")[0].split(" · ")[0];
    }
    return "item";
  }

  // A single eBay listing can be a bundle of DIFFERENT products -- not the same
  // thing several times, which is what "units per listing" covers. Each product
  // needs its own row so the sale can be split by cost and each keeps a real
  // cost basis of its own.
  function addReviewPick(id) {
    const box = document.getElementById(`rv-extra-${id}`);
    if (!box) return;
    const qty = (_reviewItems.find(r => r.id === id) || {}).quantity || 1;
    const n = (_reviewExtra[id] = (_reviewExtra[id] || 0) + 1);
    const row = document.createElement("div");
    row.className = "form-row";
    row.style.marginTop = "6px";
    row.innerHTML = `
      <div class="form-group" style="flex:1">
        <label class="label" style="font-size:11px">Also in this listing</label>
        <select id="rv-pick-${id}-${n}" class="select input-full"
                onchange="App._reviewUnitsChanged(${id}, ${qty})">
          <option value="">Also included…</option>
          ${_reviewOpts[id] || ""}
        </select>
      </div>
      <div class="form-group">
        <label class="label" style="font-size:11px">How many per listing</label>
        <div style="display:flex;align-items:center;gap:8px">
          <input id="rv-units-${id}-${n}" class="input" style="max-width:170px;flex:1"
                 type="number" min="1" step="1" value="1"
                 oninput="App._reviewUnitsChanged(${id}, ${qty})"
                 title="How many of THIS product are in one listing. A bundle is often two of one thing and one of another." />
          <button class="btn-icon" title="Remove this product"
                  onclick="this.closest('.form-row').remove(); App._reviewUnitsChanged(${id}, ${qty})">✕</button>
        </div>
      </div>`;
    box.appendChild(row);
  }

  // Every product chosen for this line, first row included, as the shape the
  // API takes. A blank select is skipped rather than sent as a target, so an
  // "Add another" the user thought better of cannot land a half-empty bundle.
  function _reviewPicks(id) {
    const picks = [];
    const take = (sel, units) => {
      const v = document.getElementById(sel)?.value || "";
      if (!v) return;
      const [kind, raw] = v.split(":");
      const target = { units_per_sale: parseInt(document.getElementById(units)?.value) || 1 };
      if (kind === "order") target.order_id = parseInt(raw);
      else target.inventory_id = parseInt(raw);
      if (target.order_id || target.inventory_id) picks.push(target);
    };
    take(`rv-pick-${id}`, `rv-units-${id}`);
    for (let n = 1; n <= (_reviewExtra[id] || 0); n++) {
      take(`rv-pick-${id}-${n}`, `rv-units-${id}-${n}`);
    }
    return picks;
  }

  // A chosen option is one PRODUCT, which may sit across several orders. The
  // presale rows underneath are still per order -- that is what carries the
  // cost basis and the arrival date -- so the sale is allocated here, taking
  // from the earliest-arriving order first and only spilling into the next
  // when the first cannot cover it. Same rule the Presales tab commits stock
  // by, so the buyer gets what lands soonest.
  //
  // Run at submit rather than inside _reviewPicks so the "records N units"
  // summary keeps counting products: a spill is one product, not two.
  function _expandPicks(id, picks) {
    const sold = (_reviewItems.find(r => r.id === id) || {}).quantity || 1;
    const out = [];
    for (const p of picks) {
      const group = p.order_id ? (_reviewIncoming[id] || {})[p.order_id] : null;
      const orders = (group && group.orders) || [];
      if (!p.order_id || orders.length < 2) { out.push(p); continue; }
      const per = p.units_per_sale || 1;
      let need = sold * per;
      const first = out.length;
      for (const o of orders) {
        if (need <= 0) break;
        const take = Math.min(need, o.remaining || 0);
        if (take <= 0) continue;
        out.push({ order_id: o.id, quantity: take, units_per_sale: per });
        need -= take;
      }
      // Asked for more than the whole pile holds. Put the excess on the first
      // line rather than quietly recording fewer units than were sold: an
      // oversell is the server's to refuse, and it says so in plain terms.
      if (need > 0) {
        if (out.length > first) out[first].quantity += need;
        else out.push({ order_id: orders[0].id, quantity: need, units_per_sale: per });
      }
    }
    return out;
  }

  async function resolveReview(id, ignore) {
    const picks = ignore ? [] : _reviewPicks(id);
    if (!ignore && !picks.length) {
      toast("Pick what this was, or press Not mine", "error"); return;
    }
    // Reading the units the same way _reviewUnitsChanged does. This was once
    // missing: `units` was referenced without ever being declared, so in strict
    // mode building the body threw ReferenceError -- and because that happened
    // OUTSIDE the try it escaped as an unhandled rejection with no request, no
    // toast and no error. Matching appeared to do nothing at all, while "Not
    // mine" kept working because the ignore branch never reads it.
    // An order pick is a PRESALE: sold, goods still arriving. It lands in the
    // Presales tab against that order and becomes a real sale, with cost basis,
    // when the order is delivered. Marking it ignored -- which is what this did
    // at first -- silently threw the sale away for good.
    try {
      const one = picks[0] || {};
      // "" is not 0. Blank means the postage is not known yet and has to stay
      // NULL; a typed 0 is a real answer -- a free satchel -- and is kept.
      const shipEl = document.getElementById(`rv-ship-${id}`);
      const shipRaw = shipEl ? shipEl.value.trim() : "";
      const ship = shipRaw === "" ? null : parseFloat(shipRaw);
      const targets = ignore ? [] : _expandPicks(id, picks);
      // One product spread over several orders is not a bundle of several
      // products, and saying "3 products" about one would be a lie about what
      // was just recorded.
      const spread = picks.length === 1 && targets.length > 1;
      const body = ignore ? { ignore: true }
        : targets.length > 1 ? { targets }
        : one.order_id ? { order_id: one.order_id, units_per_sale: one.units_per_sale,
                           shipping_cost: ship }
        : { inventory_id: one.inventory_id, units_per_sale: one.units_per_sale,
            shipping_cost: ship };
      const r = await api.post(`/api/review-items/${id}`, body);
      if (r.error) throw new Error(r.error);
      toast(r.dismissed ? "Dismissed - won't be asked again"
            : r.bundle ? `Split across ${r.bundle} ${spread ? "orders" : "products"} — ${r.presold} units in Presales`
            : r.presold ? `Presold ${r.presold} - shows in Presales until the order lands`
            : "Matched and recorded", "success");
      _reviewItems = _reviewItems.filter(x => x.id !== id);
      _repaintReview();
      loadSalesTab(); loadInventory(); loadStats(); loadEbaySyncStatus();
      if (typeof loadPresales === 'function') loadPresales();
      _refreshToday();
    } catch (e) { toast(e.message, "error"); }
  }

  async function dismissShippedReviews() {
    if (!confirm("Dismiss every eBay line that has already shipped? " + "Use this when you already recorded those sales by hand.")) return;
    try {
      const r = await api.post("/api/review-items/dismiss-shipped", {});
      toast(`Dismissed ${r.dismissed} already-shipped lines`, "success");
      _reviewItems = await api.get("/api/review-items");
      _repaintReview();
      loadEbaySyncStatus();
      _refreshToday();
    } catch (e) { toast(e.message, "error"); }
  }

  async function loadEbaySyncStatus() {
    try {
      const st = await api.get("/api/ebay/sync-status");
      const set = (id, fn) => { const el = document.getElementById(id); if (el) fn(el); };

      set("ebay-sync-auto",     el => el.checked = !!st.auto);
      set("ebay-sync-interval", el => el.value   = st.interval_minutes || 15);
      set("ebay-last-sync",     el => el.textContent = st.last_success_at
            ? new Date(st.last_success_at).toLocaleString() : "Never");
      set("ebay-sync-error",    el => el.textContent = st.last_error || "");
      // A real button: this is the one action on the page with money behind it,
      // and it was a 12px link nobody would find twice.
      // Points at Today rather than opening the queue in a modal over the
      // settings form. Matching is the work, Today is where the work lives,
      // and this is a settings page telling you there is some.
      set("ebay-review-note", el => el.innerHTML = st.review_open
            ? `<button class="btn btn-primary" onclick="App.switchSection('today')">`
              + `Match ${st.review_open} sold listing${st.review_open > 1 ? "s" : ""}`
              + `</button>`
              + `<p style="font-size:12px;color:var(--t3);margin:6px 0 0">`
              + `Sold on eBay but not matched to stock, so nothing has been recorded yet.</p>`
            : `<p style="font-size:12px;color:var(--t3);margin:0">`
              + `Every synced sale matched — nothing waiting.</p>`);
      // A dead refresh token is the one failure the user has to act on.
      set("ebay-reconnect-banner", el => el.style.display = st.needs_reconnect ? "" : "none");
      set("ebay-reconnect-reason", el => el.textContent = st.last_auth_error || "");
      set("ebay-postage-banner", el => el.style.display =
            st.connected && !st.needs_reconnect && !st.postage_labels ? "" : "none");
    } catch (e) { /* settings page may not be open */ }
  }

  async function saveEbaySyncSettings() {
    try {
      await api.put("/api/ebay/sync-settings", {
        auto: document.getElementById("ebay-sync-auto")?.checked || false,
        interval_minutes: parseInt(document.getElementById("ebay-sync-interval")?.value) || 15,
      });
      toast("Sync settings saved", "success");
      loadEbaySyncStatus();
    } catch (e) { toast(e.message, "error"); }
  }

  // The sync can take a while and its whole output is the matching lane, so it
  // says so in place. It used to report into a paragraph on the Settings page,
  // which meant pressing it from anywhere else gave you a toast and no idea
  // whether it was still going.
  async function syncEbay() {
    const note = () => document.getElementById("today-sync-note");
    const btn  = document.getElementById("today-sync-btn");
    const say  = (t) => { const n = note(); if (n) n.textContent = t; };
    if (btn) { btn.disabled = true; btn.textContent = "Syncing…"; }
    say("Asking eBay for sold orders…");
    try {
      const r = await api.post("/api/ebay/sync-now", {});
      if (r.error) throw new Error(r.error);
      const bits = [`${r.recorded||0} new`, `${r.updated||0} updated`];
      if (r.review)   bits.push(`${r.review} need review`);
      if (r.reversed) bits.push(`${r.reversed} reversed`);
      const msg = `Synced ${r.orders||0} eBay orders — ${bits.join(", ")}`;
      say(msg);
      toast(msg, "success");
      loadSalesTab(); loadInventory(); loadStats(); loadEbaySyncStatus();
      // Redraws the lane this just filled, and with it the button and the
      // status line, so no re-enabling by hand is needed on the happy path.
      _refreshToday();
    } catch(e) {
      say("");
      toast(e.message, "error");
    } finally {
      // Only matters when the redraw did not happen — Today not being the open
      // page, or the sync having failed. Leaving a button stuck on "Syncing…"
      // reads as a hung request.
      const b = document.getElementById("today-sync-btn");
      if (b) { b.disabled = false; b.innerHTML = "&#8635; Sync eBay"; }
    }
  }

  async function disconnectEbay() {
    if (!confirm("Disconnect eBay? Your existing orders will remain.")) return;
    try {
      await api.post("/api/ebay/disconnect", {});
      toast("eBay disconnected", "info");
      loadEbaySettings();
    } catch(e) { toast(e.message, "error"); }
  }

// ── Expenses ───────────────────────────────────────────────────
  const EXPENSE_CATEGORIES = ["Shipping","Packaging","Platform Fees","Subscriptions","Whop","Proxies","Bots","Equipment","Stock write-off","Other"];
  let _expenses = [];

  async function loadExpenses() {
    try {
      // Overall stats too: an expense total means little on its own, and a lot
      // next to the profit it comes out of.
      const [items, stats, overall] = await Promise.all([
        api.get("/api/expenses"),
        api.get("/api/expenses/stats"),
        api.get("/api/stats").catch(() => null),
      ]);
      const search = (document.getElementById("exp-search")?.value || "").toLowerCase();
      const cat    = document.getElementById("exp-category-filter")?.value || "";
      _expenses = items.filter(e =>
        (!search || e.description.toLowerCase().includes(search) || (e.notes||"").toLowerCase().includes(search)) &&
        (!cat || e.category === cat)
      );
      _renderExpenseStats(stats, overall);
      _renderExpenses();
    } catch(e) { toast("Failed to load expenses", "error"); }
  }

  // Running costs are only meaningful against what they come out of. $1,438 is
  // a number; "46% of everything resale made" is a decision.
  const EXP_SEGMENT = ["exp-a", "exp-b", "exp-c", "exp-d", "exp-e"];

  function _renderExpenseStats(s, overall) {
    const el = document.getElementById("expense-stats");
    if (!el) return;
    const total = s.total || 0;
    const cats = (s.by_category || []).filter(c => (c.total || 0) > 0);
    const bar = total > 0 ? `
      <div class="exp-bar" role="img" aria-label="${cats.map(c =>
          `${c.category} ${fmtMoney(c.total)}`).join(", ")}">
        ${cats.map((c, i) => `<i class="${EXP_SEGMENT[i % EXP_SEGMENT.length]}"
             style="width:${(c.total / total * 100).toFixed(1)}%"></i>`).join("")}
      </div>
      <div class="exp-legend">
        ${cats.map((c, i) => `<span class="exp-key">
          <i class="${EXP_SEGMENT[i % EXP_SEGMENT.length]}"></i>${esc(c.category)}
          <b>${fmtMoney(c.total)}</b></span>`).join("")}
      </div>` : "";

    const gross = overall ? (overall.product_profit || 0) + (overall.bot_income || 0) : 0;
    const share = gross > 0 ? total / gross : 0;
    const against = gross > 0 ? `
      <p class="exp-against">
        <b class="${share >= 0.5 ? "red" : share >= 0.3 ? "yellow" : ""}">${(share * 100).toFixed(0)}%</b>
        of everything resale and the cook service earned before expenses
        (${fmtMoney(gross)})
      </p>` : "";

    el.classList.remove("stat-row");
    el.innerHTML = `
      <div class="exp-hero">
        <p class="mh-label">Running costs · all time</p>
        <p class="mh-figure red">${fmtMoney(total)}</p>
        ${against}
        ${bar}
      </div>`;
  }

  const CAT_BADGE_CLS = {
    "shipping":      "ic-badge-shipping",
    "packaging":     "ic-badge-packaging",
    "platform fees": "ic-badge-platform",
    "subscriptions": "ic-badge-sub",
    "equipment":     "ic-badge-equipment",
    "other":         "ic-badge-other",
  };

  function _renderExpenses() {
    const el = document.getElementById("expense-list");
    if (!el) return;
    if (!_expenses.length) {
      el.innerHTML = emptyState("💸", "No expenses yet", "Log shipping, packaging, fees and subscriptions to see your true net profit.", { label: "+ Add Expense", onclick: "App.openExpenseModal()" });
      return;
    }
    el.innerHTML = `<div class="ic-grid">${_expenses.map((e, i) => {
      const cat    = e.category || "Other";
      const catCls = CAT_BADGE_CLS[cat.toLowerCase()] || "ic-badge-other";
      return `<div class="ic" style="animation-delay:${i*0.04}s">
        <div class="ic-head">
          <div class="ic-head-left">
            <span class="ic-badge ${catCls}">${esc(cat)}</span>
          </div>
          <span class="ic-date">${fmtDate(e.expense_date)}</span>
        </div>
        <p class="ic-title">${esc(e.description)}</p>
        ${e.notes ? `<p style="font-size:12px;color:var(--t3);line-height:1.4">${esc(e.notes)}</p>` : ""}
        <div style="display:flex;align-items:flex-end;justify-content:space-between;margin-top:auto">
          <p class="ic-amount">${fmtMoney(e.amount)}</p>
          <!-- no inline opacity: it beat the .ic:hover reveal rule, so these
               two buttons were invisible even on hover -->
          <div class="ic-actions" style="position:static">
            <button class="btn-icon" title="Edit"   onclick="App.openExpenseModal(${e.id})">✏</button>
            <button class="btn-icon" title="Delete" onclick="App.deleteExpense(${e.id})">🗑</button>
          </div>
        </div>
      </div>`;
    }).join("")}</div>`;
  }

  function openExpenseModal(id = null) {
    const isEdit = id !== null;
    const e = isEdit ? (_expenses.find(x => x.id === id) || {}) : {};
    const html = `
      <div class="form-group">
        <label class="label">Description</label>
        <input id="exp-desc" class="input input-full" placeholder="e.g. Bubble mailers, eBay fees…" value="${esc(e.description||"")}" required />
      </div>
      <div class="form-row">
        <div class="form-group">
          <label class="label">Amount (AUD)</label>
          <input id="exp-amount" class="input input-full" type="number" step="0.01" min="0" value="${e.amount||""}" placeholder="0.00" />
        </div>
        <div class="form-group">
          <label class="label">Category</label>
          <select id="exp-cat" class="select input-full">
            ${EXPENSE_CATEGORIES.map(c => `<option ${(e.category||"Other")===c?"selected":""}>${c}</option>`).join("")}
          </select>
        </div>
      </div>
      <div class="form-group">
        <label class="label">Date</label>
        <input id="exp-date" class="input input-full" type="date" value="${(e.expense_date||"").slice(0,10)}" />
      </div>
      <div class="form-group">
        <label class="label">Notes</label>
        <textarea id="exp-notes" class="input input-full" rows="2">${esc(e.notes||"")}</textarea>
      </div>
      <div class="form-actions">
        <button class="btn btn-ghost" onclick="App.closeModal()">Cancel</button>
        <button class="btn btn-primary" onclick="App._submitExpense(${id||"null"})"> ${isEdit?"Save Changes":"Add Expense"}</button>
      </div>`;
    showModal(isEdit ? "Edit Expense" : "Add Expense", html);
    if (!document.getElementById("exp-date").value)
      document.getElementById("exp-date").value = new Date().toISOString().slice(0,10);
  }

  async function _submitExpense(id) {
    const desc = document.getElementById("exp-desc").value.trim();
    if (!desc) { toast("Description is required", "error"); return; }
    const data = {
      description:  desc,
      amount:       parseFloat(document.getElementById("exp-amount").value) || 0,
      category:     document.getElementById("exp-cat").value,
      expense_date: document.getElementById("exp-date").value,
      notes:        document.getElementById("exp-notes").value,
    };
    try {
      if (id !== null) await api.put(`/api/expenses/${id}`, data);
      else             await api.post("/api/expenses", data);
      toast(id !== null ? "Expense updated" : "Expense added", "success");
      _hideModal();
      loadExpenses();
    } catch(e) { toast(e.message, "error"); }
  }

  async function deleteExpense(id) {
    if (!confirm("Delete this expense?")) return;
    try {
      await api.del(`/api/expenses/${id}`);
      toast("Deleted", "info");
      loadExpenses();
    } catch(e) { toast(e.message, "error"); }
  }

// ── Summary ────────────────────────────────────────────────────
  const MONTH_NAMES = ["January","February","March","April","May","June",
                       "July","August","September","October","November","December"];
  const MONTH_SHORT = ["Jan","Feb","Mar","Apr","May","Jun","Jul","Aug","Sep","Oct","Nov","Dec"];
  let _summaryYear  = new Date().getFullYear();
  let _summaryMonth = new Date().getMonth() + 1;
  let _summaryChart = null;

  // One page: the month's money at the top, then how the products and the
  // stock are actually performing. Summary and Analytics were separate tabs
  // showing the same profit figure and near-identical charts.
  async function loadReports() {
    const label = document.getElementById("summary-month-label");
    if (label) label.textContent = `${MONTH_NAMES[_summaryMonth - 1]} ${_summaryYear}`;
    const el = document.getElementById("reports-content");
    if (!el) return;
    el.innerHTML = `<div class="empty-state"><div class="empty-state-icon">⏳</div><p>Loading…</p></div>`;

    const chartMonths = [];
    for (let i = 5; i >= 0; i--) {
      let m = _summaryMonth - i, y = _summaryYear;
      while (m < 1) { m += 12; y--; }
      chartMonths.push({ y, m });
    }

    try {
      // All of it in one flight — the analytics half no longer waits on a
      // second tab switch.
      const [s, fy, profit, inv, chartData] = await Promise.all([
        api.get(`/api/summary?year=${_summaryYear}&month=${_summaryMonth}`),
        api.get(`/api/summary/fy?year=${_summaryYear}&month=${_summaryMonth}`),
        api.get("/api/analytics/profit").catch(() => null),
        api.get("/api/analytics/inventory").catch(() => null),
        Promise.all(chartMonths.map(({ y, m }) =>
          api.get(`/api/summary?year=${y}&month=${m}`).catch(() => null))),
      ]);
      el.innerHTML = _renderReceipt(s, fy) + _renderSummary(s, fy)
        + (profit && inv ? _renderAnalytics(profit, inv) : "");
      _drawSummaryChart(chartMonths, chartData);
      if (profit && inv) _drawAgeChart(inv.age_buckets);
    } catch (e) { toast("Failed to load reports", "error"); }
  }

  function _drawSummaryChart(months, data) {
    const canvas = document.getElementById("summary-chart");
    if (!canvas || typeof Chart === "undefined") return;
    if (_summaryChart) { _summaryChart.destroy(); _summaryChart = null; }
    const labels   = months.map(({m}) => MONTH_SHORT[m - 1]);
    const revenue  = data.map(d => d ? d.revenue : 0);
    const profit   = data.map(d => d ? d.net_profit : 0);
    _summaryChart = new Chart(canvas, {
      type: "bar",
      data: {
        labels,
        datasets: [
          {
            label: "Revenue",
            data: revenue,
            backgroundColor: "rgba(77,158,255,.25)",
            borderColor: "rgba(77,158,255,.6)",
            borderWidth: 1,
            borderRadius: 4,
          },
          {
            label: "Net Profit",
            data: profit,
            backgroundColor: profit.map(v => v >= 0 ? "rgba(0,230,118,.3)" : "rgba(255,68,102,.3)"),
            borderColor:     profit.map(v => v >= 0 ? "rgba(0,230,118,.7)" : "rgba(255,68,102,.7)"),
            borderWidth: 1,
            borderRadius: 4,
          },
        ],
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        interaction: { mode: "index", intersect: false },
        plugins: {
          legend: { labels: { color: "#9898b2", font: { family: "'Outfit'", size: 11 }, boxWidth: 10, padding: 16 } },
          tooltip: {
            backgroundColor: "#13131a",
            borderColor: "#1a1a24",
            borderWidth: 1,
            titleColor: "#e6e6f0",
            bodyColor: "#9898b2",
            callbacks: {
              label: ctx => ` ${ctx.dataset.label}: ${fmtMoney(ctx.raw)}`,
            },
          },
        },
        scales: {
          x: { grid: { color: "rgba(255,255,255,.04)" }, ticks: { color: "#60607a", font: { family: "'IBM Plex Mono'", size: 11 } } },
          y: {
            grid: { color: "rgba(255,255,255,.04)" },
            ticks: {
              color: "#60607a",
              font: { family: "'IBM Plex Mono'", size: 11 },
              callback: v => "$" + (Math.abs(v) >= 1000 ? (v/1000).toFixed(1)+"k" : v),
            },
          },
        },
      },
    });
  }

  // Every figure that makes up the profit, on one strip, in the order an
  // accountant reads it — and with the cook service on the same page as resale,
  // which no screen did before. Two columns because "is this month good" and
  // "is this year good" are different questions and the month alone answers
  // neither.
  function _renderReceipt(s, fy) {
    const money = v => (v == null ? "—" : fmtMoney(v));
    const signed = v => (v > 0 ? "+" : "") + fmtMoney(v);
    const line = (label, monthVal, fyVal, cls) => `
      <div class="rc-line">
        <span class="rc-label">${label}</span>
        <span class="rc-v ${cls || ""}">${monthVal}</span>
        <span class="rc-v ${cls || ""}">${fyVal}</span>
      </div>`;

    // Both columns come from their own period's figures. The year column used
    // to be back-solved from all-time cost, which mislabelled postage as fees
    // and would have drifted the moment a second financial year began.
    // Revenue includes the postage buyers paid, so it is split out here and
    // the lines add up to Net.
    const postageIn = (s.postage_in || 0) || (fy.postage_in || 0);
    const postageOut = (s.shipping_out || 0) || (fy.shipping_out || 0);
    return `
      <div class="receipt">
        <div class="rc-head">
          <span class="rc-label">${MONTH_NAMES[_summaryMonth - 1]} ${_summaryYear} · vs year</span>
          <span class="rc-col">Month</span>
          <span class="rc-col">${esc(fy.fy_label || "Year")}</span>
        </div>
        ${line("Resale revenue", money(s.revenue - (s.postage_in || 0)),
               money(fy.revenue - (fy.postage_in || 0)))}
        ${postageIn ? line("Postage buyers paid", signed(s.postage_in || 0),
                           signed(fy.postage_in || 0), "green") : ""}
        ${line("Cost of goods", "−" + money(s.cogs), "−" + money(fy.cogs), "yellow")}
        ${line("Selling fees", "−" + money(s.fees_total), "−" + money(fy.fees_total), "yellow")}
        ${postageOut ? line("Postage out", "−" + money(s.shipping_out),
                            "−" + money(fy.shipping_out), "yellow") : ""}
        ${line("Bot / cook income", signed(s.bot_income || 0), signed(fy.bot_income || 0), "green")}
        ${line("Expenses", "−" + money(s.expenses_total), "−" + money(fy.expenses_total), "yellow")}
        <div class="rc-line rc-total">
          <span class="rc-label">Net</span>
          <span class="rc-v ${s.net_profit < 0 ? "red" : "green"}">${money(s.net_profit)}</span>
          <span class="rc-v ${fy.net_profit < 0 ? "red" : "green"}">${money(fy.net_profit)}</span>
        </div>
        <p class="rc-foot">${s.sales_count} sale${s.sales_count === 1 ? "" : "s"} ·
          ${s.units_sold} unit${s.units_sold === 1 ? "" : "s"} ·
          margin ${s.revenue > 0 ? (s.net_profit / s.revenue * 100).toFixed(1) : "0.0"}%</p>
      </div>`;
  }

  function _renderSummary(s, fy) {
    const pc = (v) => v >= 0 ? "green" : "red";

    const pill = (label, value, cls = "") => value
      ? `<div class="sb-pill"><span class="sb-pill-label">${label}</span><span class="sb-pill-value ${cls}">${value}</span></div>`
      : `<div class="sb-pill sb-pill-note"><span class="sb-pill-label">${label}</span></div>`;

    const bubble = (icon, title, accentCls, mainValue, mainCls, pills) =>
      `<div class="sb-bubble ${accentCls}">
        <div class="sb-bubble-head">
          <span class="sb-bubble-icon">${icon}</span>
          <span class="sb-bubble-title">${title}</span>
        </div>
        <div class="sb-bubble-main ${mainCls}">${mainValue}</div>
        <div class="sb-pills">${pills}</div>
      </div>`;

    const expPills = s.expenses_by_cat.length
      ? s.expenses_by_cat.map(c => pill(c.category, fmtMoney(c.total), "red")).join("")
      : pill("No expenses recorded this month", "");

    const sellThruBar = `
      <div class="sb-sell-through">
        <div class="sb-sell-through-head">
          <span class="sb-pill-label">Units received this month</span>
          <span class="sb-pill-value">${s.inv_in_units}</span>
        </div>
        <div class="sb-sell-through-head" style="margin-top:6px">
          <span class="sb-pill-label">Units sold this month</span>
          <span class="sb-pill-value green">${s.units_sold}</span>
        </div>
      </div>`;

    const fyStrip = fy ? `
      <div class="fy-strip">
        <span class="fy-strip-label">${fy.fy_label}</span>
        <div class="fy-strip-divider"></div>
        <div class="fy-strip-stat">
          <span class="fy-strip-stat-label">Total Revenue</span>
          <span class="fy-strip-stat-value green">${fmtMoney(fy.revenue)}</span>
        </div>
        <div class="fy-strip-divider"></div>
        <div class="fy-strip-stat">
          <span class="fy-strip-stat-label">Gross Profit</span>
          <span class="fy-strip-stat-value ${pc(fy.gross_profit)}">${fmtMoney(fy.gross_profit)}</span>
        </div>
        <div class="fy-strip-divider"></div>
        <div class="fy-strip-stat">
          <span class="fy-strip-stat-label">Total Expenses</span>
          <span class="fy-strip-stat-value red">${fmtMoney(fy.expenses_total)}</span>
        </div>
        <div class="fy-strip-divider"></div>
        <div class="fy-strip-stat">
          <span class="fy-strip-stat-label">Net Profit</span>
          <span class="fy-strip-stat-value ${pc(fy.net_profit)}" style="font-size:20px">${fmtMoney(fy.net_profit)}</span>
        </div>
      </div>` : "";

    // ── FY metrics row ──────────────────────────────────────────
    const fyRow = fy ? `
      <div class="summary-fy-row">
        <div class="summary-fy-tag">${esc(fy.fy_label)}</div>
        <div class="sfy-card">
          <p class="sfy-label">Total Revenue</p>
          <p class="sfy-value green">${fmtMoney(fy.revenue)}</p>
        </div>
        <div class="sfy-card">
          <p class="sfy-label">Gross Profit</p>
          <p class="sfy-value ${pc(fy.gross_profit)}">${fmtMoney(fy.gross_profit)}</p>
        </div>
        ${fy.bot_income ? `
        <div class="sfy-card">
          <p class="sfy-label">Bot Income</p>
          <p class="sfy-value green">${fmtMoney(fy.bot_income)}</p>
        </div>` : ""}
        <div class="sfy-card">
          <p class="sfy-label">Total Expenses</p>
          <p class="sfy-value red">${fmtMoney(fy.expenses_total)}</p>
        </div>
        <div class="sfy-card sfy-card--hero">
          <p class="sfy-label">Net Profit</p>
          <p class="sfy-value ${pc(fy.net_profit)}">${fmtMoney(fy.net_profit)}</p>
        </div>
      </div>` : "";

    // ── Chart ───────────────────────────────────────────────────
    const chartCard = `
      <div class="summary-chart-card">
        <p class="summary-chart-title">Revenue &amp; Net Profit — Last 6 Months</p>
        <div class="summary-chart-wrap">
          <canvas id="summary-chart"></canvas>
        </div>
      </div>`;

    // ── row helper ───────────────────────────────────────────────
    const row = (label, value, cls = "") =>
      `<div class="scard-row">
        <span class="scard-row-label">${label}</span>
        ${value ? `<span class="scard-row-value ${cls}">${value}</span>` : ""}
      </div>`;

    const card = (title, accentCls, heroValue, heroCls, rows) =>
      `<div class="scard ${accentCls}">
        <p class="scard-title">${title}</p>
        <p class="scard-hero ${heroCls}">${heroValue}</p>
        <div class="scard-rows">${rows}</div>
      </div>`;

    const expRows = s.expenses_by_cat.length
      ? s.expenses_by_cat.map(c => row(c.category, fmtMoney(c.total), "red")).join("")
      : row("No expenses this month", "");

    const grid = `
      <div class="summary-grid">
        ${card("Stock In", "scard-blue", fmtMoney(s.inv_in), "",
          row("Units received", s.inv_in_units) +
          row("Units sold this month", s.units_sold, "green")
        )}
        ${card("Sales", "scard-green", fmtMoney(s.revenue), "green",
          row(`${s.sales_count} sale${s.sales_count !== 1 ? "s" : ""}`) +
          row("COGS", fmtMoney(s.cogs), "red") +
          row("Shipping Out", fmtMoney(s.shipping_out), "red") +
          row("Gross Profit", fmtMoney(s.gross_profit), pc(s.gross_profit))
        )}
        ${card("Expenses", "scard-red", fmtMoney(s.expenses_total), "red", expRows)}
        ${card("Net Profit",
          s.net_profit >= 0 ? "scard-profit-pos" : "scard-profit-neg",
          fmtMoney(s.net_profit), pc(s.net_profit) + " scard-hero-xl",
          row("Gross Profit", fmtMoney(s.gross_profit), pc(s.gross_profit)) +
          // Service fees are income with no cost of goods, so they sit beside
          // product margin rather than inside it — but they are still profit.
          (s.bot_income ? row("Bot income", fmtMoney(s.bot_income), "green") : "") +
          row("Expenses", fmtMoney(s.expenses_total), "red")
        )}
        ${card("Pre-orders", "scard-yellow", fmtMoney(s.preorder_spend), "",
          row("Deposits on pending pre-orders")
        )}
        ${card("Pending Orders", "scard-blue", fmtMoney(s.pending_value), "",
          row(`${s.pending_count} order${s.pending_count !== 1 ? "s" : ""}`) +
          row("Confirmed / Shipped — awaiting delivery")
        )}
      </div>`;

    return fyRow + chartCard + grid;
  }

  function summaryPrevMonth() {
    _summaryMonth--;
    if (_summaryMonth < 1) { _summaryMonth = 12; _summaryYear--; }
    loadReports();
  }

  function summaryNextMonth() {
    _summaryMonth++;
    if (_summaryMonth > 12) { _summaryMonth = 1; _summaryYear++; }
    loadReports();
  }

// ── Utilities ──────────────────────────────────────────────────
  function openTool(name) {
    document.getElementById("util-index").style.display = "none";
    document.querySelectorAll("[id^='util-']").forEach(el => {
      if (el.id !== "util-index") el.style.display = "none";
    });
    const target = document.getElementById(`util-${name}`);
    if (target) target.style.display = "";
  }

  function closeUtil() {
    document.querySelectorAll("[id^='util-']").forEach(el => {
      el.style.display = "none";
    });
    document.getElementById("util-index").style.display = "";
  }

  async function checkKmartStock() {
    const sku    = (document.getElementById("kmart-sku")?.value    || "").trim();
    const region = document.getElementById("kmart-region")?.value || "National";
    const panel  = document.getElementById("kmart-results");
    if (!sku) { toast("Enter a SKU first", "error"); return; }

    panel.innerHTML = `<div class="empty-state"><div class="empty-state-icon" style="font-size:32px">⏳</div><p>Checking stock for <strong>${esc(sku)}</strong>…<br><span style="font-size:12px;color:var(--t4)">${region === "National" ? "Sweeping all states — this can take a few seconds" : ""}</span></p></div>`;

    try {
      const res = await api.get(`/api/utilities/kmart-stock?sku=${encodeURIComponent(sku)}&region=${encodeURIComponent(region)}`);
      _renderKmartResults(panel, res, sku, region);
    } catch(e) {
      panel.innerHTML = `<div class="util-error"><p class="util-error-title">Error</p><p>${esc(e.message)}</p></div>`;
    }
  }

  const STATE_NAMES = { NSW:"New South Wales", VIC:"Victoria", QLD:"Queensland", SA:"South Australia", WA:"Western Australia", TAS:"Tasmania", NT:"Northern Territory", ACT:"ACT" };

  function _renderKmartResults(panel, res, sku, region) {
    const hd    = res.home_delivery ?? 0;
    const hdCls = hd > 0 ? "kmart-avail-yes" : "kmart-avail-no";

    const stateRows = (res.states || []).map(s => {
      const t = s.cnc_total;
      const cls = t == null ? "" : t > 0 ? "kmart-avail-yes" : "kmart-avail-no";
      const val = t == null ? `<span style="color:var(--t4)">unavailable</span>`
                            : `<span class="${cls}">${t > 0 ? `✓ ${t}` : "✗ 0"}</span>`;
      return `<tr>
        <td class="ksc-store">${esc(STATE_NAMES[s.state] || s.state)}</td>
        <td class="ksc-suburb" style="font-family:var(--mono)">${esc(s.postcode)}</td>
        <td class="ksc-avail">${val}</td>
        <td class="ksc-suburb">${s.stores == null ? "—" : s.stores + " store" + (s.stores !== 1 ? "s" : "")}</td>
      </tr>`;
    }).join("");

    panel.innerHTML = `
      <div class="kmart-results-header">
        <p class="kmart-results-title">SKU <span class="mono">${esc(sku)}</span></p>
        <p class="kmart-results-sub">${region === "National" ? "National + all states" : (STATE_NAMES[region] || region)}${res.pool ? ` · Pool: ${esc(res.pool)}` : ""}</p>
      </div>

      <div style="background:var(--b1);border-radius:var(--radius);padding:18px;margin-bottom:20px">
        <p style="font-size:10px;font-weight:700;letter-spacing:.07em;text-transform:uppercase;color:var(--t4);margin-bottom:8px">Home Delivery — National</p>
        <p class="${hdCls}" style="font-family:var(--mono);font-size:34px;font-weight:700;line-height:1">${hd}</p>
        <p style="font-size:12px;color:var(--t3);margin-top:6px">units available for online delivery (national pool)</p>
      </div>

      <p style="font-size:11px;font-weight:700;letter-spacing:.07em;text-transform:uppercase;color:var(--t4);margin-bottom:8px">Click &amp; Collect by State</p>
      <table class="ksc-table">
        <thead><tr><th>State</th><th>Postcode</th><th>C&amp;C Stock</th><th>Nearby Stores</th></tr></thead>
        <tbody>${stateRows}</tbody>
      </table>
      <p style="font-size:11px;color:var(--t4);margin-top:10px;line-height:1.5">Click &amp; Collect figures reflect stores near each state's capital city. Home delivery is a single national pool.</p>`;
  }

// ── eBay Market Research ───────────────────────────────────────
  let _researchData = null;   // { active, sold }
  let _researchCost = 0;      // cost price of the item being researched

  function openEbayResearch(itemId) {
    const item = _inventory.find(x => x.id === itemId);
    if (!item) { toast("Item not found", "error"); return; }
    openEbayResearchQuery(item.product_name, item.cost_price);
  }

  // Generic price-research entry point — used by inventory cards AND the listing
  // editor, so you can gauge sold + current comps from either place.
  function openEbayResearchQuery(name, cost) {
    if (!name || !name.trim()) { toast("Add a title first", "error"); return; }
    _researchCost = parseFloat(cost) || 0;
    _researchData = null;
    _researchIntl = false;
    loadEbaySelling();   // refresh plan prefs

    document.getElementById("research-item-name").textContent = name;
    document.getElementById("research-query").value = name;
    document.getElementById("ebay-research-panel").classList.add("open");
    document.getElementById("ebay-research-scrim").classList.add("open");
    runEbayResearch();
  }

  async function runEbayResearch() {
    const query = (document.getElementById("research-query")?.value || "").trim();
    if (!query) { toast("Enter a search term", "error"); return; }
    _researchData = null;
    _researchTab("listed");
    document.getElementById("research-body").innerHTML =
      `<div class="research-loading"><div class="spinner"></div><p>Searching eBay…</p></div>`;
    document.getElementById("research-footer").innerHTML = "";

    try {
      const res = await api.get(`/api/ebay/research?item=${encodeURIComponent(query)}`);
      _researchData = res;
      _researchTab("listed");
      _renderResearchFooter();
    } catch(e) {
      document.getElementById("research-body").innerHTML =
        `<div class="util-error"><p class="util-error-title">Research failed</p><p>${esc(e.message)}</p><p style="font-size:12px;color:var(--t3);margin-top:8px">Check your eBay API credentials in Settings.</p></div>`;
    }
  }

  function closeEbayResearch() {
    document.getElementById("ebay-research-panel").classList.remove("open");
    document.getElementById("ebay-research-scrim").classList.remove("open");
  }

  function _researchTab(which) {
    document.getElementById("research-tab-listed").classList.toggle("active", which === "listed");
    document.getElementById("research-tab-sold").classList.toggle("active", which === "sold");
    if (!_researchData) return;
    const body = document.getElementById("research-body");
    const section = which === "listed" ? _researchData.active : _researchData.sold;

    if (!section) { body.innerHTML = `<div class="empty-state"><p>No data.</p></div>`; return; }
    if (section.error) {
      const isSold = which === "sold";
      body.innerHTML = `<div class="util-error">
        <p class="util-error-title">${isSold ? "Sold data unavailable" : "Couldn't load listings"}</p>
        <p>${esc(section.error)}</p>
        ${isSold ? `<p style="font-size:12px;color:var(--t3);margin-top:8px">eBay's sold-items (Marketplace Insights) API requires special access approval. Current listings still work.</p>` : ""}
      </div>`;
      return;
    }

    const items = section.items || [];
    const s = section.summary || {};
    if (!items.length) {
      // Sandbox note only applies to the listed tab (Browse API); sold data is
      // scraped from the live site and works regardless of environment.
      const isSandbox = _researchData.environment === "sandbox" && which === "listed";
      body.innerHTML = isSandbox
        ? `<div class="util-error">
             <p class="util-error-title">No results — you're on eBay Sandbox</p>
             <p>The sandbox has no real product catalogue, so listing searches return nothing. Switch to <strong>Production</strong> in Settings → eBay Integration to get live listing data.</p>
           </div>`
        : `<div class="empty-state"><div class="empty-state-icon">🔍</div><div class="empty-state-title">No ${which === "listed" ? "active listings" : "sold items"} found</div><p>Nothing matched “${esc(_researchData.query || _researchData.item)}”. Try a shorter or more generic product name.</p></div>`;
      return;
    }

    const excludedNote = s.excluded > 0
      ? `<p class="research-excluded-note">${s.excluded} outlier${s.excluded !== 1 ? "s" : ""} (e.g. multi-packs / cases) excluded from these stats</p>`
      : "";
    const sourceNote = (which === "sold" && section.source === "scrape")
      ? `<p class="research-excluded-note">From eBay's public sold listings</p>`
      : "";

    const summary = `
      <div class="research-summary">
        <div class="rs-stat"><span class="rs-label">Lowest</span><span class="rs-val">${fmtMoney(s.min)}</span></div>
        <div class="rs-stat"><span class="rs-label">Average</span><span class="rs-val rs-accent">${fmtMoney(s.avg)}</span></div>
        <div class="rs-stat"><span class="rs-label">Highest</span><span class="rs-val">${fmtMoney(s.max)}</span></div>
      </div>
      ${excludedNote}${sourceNote}`;

    const rows = items.map(it => `
      <a class="research-row${it.outlier ? " research-row-outlier" : ""}" ${it.url ? `href="${esc(it.url)}" target="_blank" rel="noopener"` : ""}>
        ${it.image ? `<img class="research-thumb" src="${esc(it.image)}" alt="" />` : `<div class="research-thumb research-thumb-blank"></div>`}
        <div class="research-row-main">
          <p class="research-row-title">${esc(it.title || "—")}</p>
          <div class="research-row-meta">
            <span class="research-cond">${esc(it.condition || "—")}</span>
            ${which === "sold" && it.sold_date ? `<span>· Sold ${fmtDate(it.sold_date)}</span>` : ""}
            ${which === "listed" && it.feedback != null ? `<span>· ${it.feedback} feedback</span>` : ""}
            ${it.outlier ? `<span class="research-outlier-tag">outlier</span>` : ""}
          </div>
        </div>
        <span class="research-price">${fmtMoney(it.price)}</span>
      </a>`).join("");

    body.innerHTML = summary + `<div class="research-list">${rows}</div>`;
  }

  let _researchIntl = false;

  function _renderResearchFooter() {
    const footer = document.getElementById("research-footer");
    if (!footer || !_researchData) return;
    // Prefer sold average; fall back to active average
    const soldAvg = _researchData.sold && !_researchData.sold.error ? (_researchData.sold.summary?.avg || 0) : 0;
    const actAvg  = _researchData.active && !_researchData.active.error ? (_researchData.active.summary?.avg || 0) : 0;
    const benchmark = soldAvg || actAvg;
    const benchLabel = soldAvg ? "Avg sold price (eBay AU)" : "Avg listed price (eBay AU)";

    const fees   = calcEbayFees({ salePrice: benchmark, intl: _researchIntl });
    const net    = fees.takeHome - _researchCost;
    const margin = benchmark > 0 ? (net / benchmark) * 100 : 0;
    const cls    = net >= 0 ? "green" : "red";

    footer.innerHTML = `
      <div class="research-compare">
        <div class="rc-row"><span class="rc-label">My cost price</span><span class="rc-val">${fmtMoney(_researchCost)}</span></div>
        <div class="rc-row"><span class="rc-label">${benchLabel}</span><span class="rc-val">${fmtMoney(benchmark)}</span></div>
        <div class="rc-row"><span class="rc-label">eBay fees (est.)</span><span class="rc-val red">-${fmtMoney(fees.totalFees)}</span></div>
        <div class="rc-row rc-profit"><span class="rc-label">Net profit after fees</span><span class="rc-val ${cls}">${net >= 0 ? "+" : ""}${fmtMoney(net)}</span></div>
        <div class="rc-row"><span class="rc-label">Margin</span><span class="rc-val ${cls}">${margin.toFixed(1)}%</span></div>
      </div>
      <label class="research-intl-toggle">
        <input type="checkbox" ${_researchIntl ? "checked" : ""} onchange="App._toggleResearchIntl(this.checked)" />
        International sale (+3% fee)
      </label>
      <p class="research-plan-label">Based on ${planLabel(_ebaySelling.selling_plan)}${
        fees.adFee > 0 ? ` · incl. ${adRateLabel(fees.adRate)} ad fee` : ""}</p>`;
  }

  function _toggleResearchIntl(checked) {
    _researchIntl = checked;
    _renderResearchFooter();
  }

  async function testEbayConnection() {
    const btn = document.getElementById("ebay-test-btn");
    if (btn) { btn.disabled = true; btn.textContent = "Testing…"; }
    try {
      await saveEbaySettings();
      const res = await api.post("/api/ebay/test-connection", {});
      toast(res.message || "Connection OK", "success");
    } catch(e) {
      toast(e.message, "error");
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = "Test Connection"; }
    }
  }

// ── eBay Fee Calculator (Utilities) ────────────────────────────
  async function _initFeeCalc() {
    await loadEbaySelling();
    const planEl = document.getElementById("fc-plan");
    if (planEl) planEl.value = _ebaySelling.selling_plan;
    const below = document.getElementById("fc-below");
    if (below) below.checked = _ebaySelling.below_standard;
    const abn = document.getElementById("fc-abn");
    if (abn) abn.checked = _ebaySelling.abn_exempt;
    const ad = document.getElementById("fc-ad-rate");
    if (ad && ad.value === "" && _ebaySelling.ad_rate > 0)
      ad.value = +(_ebaySelling.ad_rate * 100).toFixed(2);
  }

  function _feeCalcInput() {
    const price = parseFloat(document.getElementById("fc-price")?.value) || 0;
    if (price > 0) calcFeeTool();
  }

  function calcFeeTool() {
    const price   = parseFloat(document.getElementById("fc-price")?.value)   || 0;
    const postage = parseFloat(document.getElementById("fc-postage")?.value) || 0;
    const el = document.getElementById("fc-results");
    if (!el) return;
    if (price <= 0) {
      el.innerHTML = `<div class="empty-state"><div class="empty-state-icon" style="font-size:40px">🧮</div><p>Enter a sale price to see your itemised eBay fee breakdown and take-home.</p></div>`;
      return;
    }
    const adEl = document.getElementById("fc-ad-rate");
    const f = calcEbayFees({
      salePrice:     price,
      postage:       postage,
      plan:          document.getElementById("fc-plan")?.value || "pro",
      intl:          !!document.getElementById("fc-intl")?.checked,
      belowStandard: !!document.getElementById("fc-below")?.checked,
      abnExempt:     !!document.getElementById("fc-abn")?.checked,
      // Blank means "use my store rate"; a typed 0 means "not promoted".
      adRate:        adEl && adEl.value !== "" ? _adRate(adEl.value) : undefined,
    });
    el.innerHTML = _feeBreakdownHtml(f, price, postage);
  }

  function _feeBreakdownHtml(f, salePrice, postage) {
    const line = (label, val, cls = "") =>
      `<div class="fc-line"><span class="fc-lbl">${label}</span><span class="fc-amt ${cls}">${val}</span></div>`;
    let rows = line("Sale Price", fmtMoney(salePrice));
    if (postage > 0) rows += line("+ Postage", fmtMoney(postage));
    rows += `<div class="fc-divider"></div>`;
    rows += line("Total Transaction Value", `<strong>${fmtMoney(f.total)}</strong>`);
    rows += `<div class="fc-divider"></div>`;
    if (f.plan === "pro") {
      // Itemised without this the lines don't sum to the total shown below.
      if (f.fixedFee > 0) rows += line("Fixed Fee (per order)", "-" + fmtMoney(f.fixedFee), "red");
      if (f.fvfCapped) {
        rows += line("Final Value Fee (capped at $440)", "-" + fmtMoney(f.fvf), "red");
      } else {
        rows += line("Final Value Fee (13.4%)", "-" + fmtMoney(f.fvf1), "red");
        if (f.fvf2 > 0) rows += line("FVF Tier 2 (2.5%)", "-" + fmtMoney(f.fvf2), "red");
      }
    } else {
      rows += line("Transaction Fee (Free plan)", fmtMoney(0));
    }
    if (f.penalty > 0) rows += line("Below Standard Penalty (5.5%)", "-" + fmtMoney(f.penalty), "red");
    if (f.intlFee > 0) rows += line("International Fee (3%)", "-" + fmtMoney(f.intlFee), "red");
    if (f.adFee > 0)
      rows += line(`Promoted Listings (${adRateLabel(f.adRate)})`, "-" + fmtMoney(f.adFee), "red");
    if (f.gst > 0)     rows += line("GST on Fees (10%)", "-" + fmtMoney(f.gst), "red");
    rows += `<div class="fc-divider"></div>`;
    rows += line("Total Fees", "-" + fmtMoney(f.totalFees), "red");
    rows += `<div class="fc-takehome"><span>Your Take-Home</span><span>${fmtMoney(f.takeHome)}</span></div>`;
    return `<div class="fc-breakdown">${rows}</div>`;
  }

  // ── Dashboard ──────────────────────────────────────────────────
  async function loadDashboard() {
    const el = document.getElementById("dashboard-content");
    if (!el) return;
    el.innerHTML = `<div class="empty-state"><div class="empty-state-icon">⏳</div><p>Loading…</p></div>`;
    try {
      const d = await api.get("/api/dashboard");
      el.innerHTML = _renderDashboard(d);
      _drawDashboardChart(d.trend);
    } catch (e) {
      console.error(e);
      el.innerHTML = `<div class="empty-state"><div class="empty-state-icon">⚠️</div><p>Couldn't load the dashboard.</p></div>`;
    }
  }

  function _renderDashboard(d) {
    const kpi = (title, p) => `
      <div class="dash-kpi">
        <p class="dash-kpi-title">${title}</p>
        <p class="dash-kpi-revenue">${fmtMoney(p.revenue)}</p>
        <div class="dash-kpi-meta">
          <span class="${p.profit >= 0 ? "green" : "red"}">${fmtMoney(p.profit)} profit</span>
          <span class="dash-kpi-sep">·</span>
          <span>${p.margin_pct.toFixed(1)}% margin</span>
          <span class="dash-kpi-sep">·</span>
          <span>${p.sales_count} sale${p.sales_count === 1 ? "" : "s"}</span>
        </div>
      </div>`;

    const lowStock = d.low_stock.length
      ? d.low_stock.map(i => `<li><span class="dash-alert-name">${esc(i.product_name)}</span><span class="dash-alert-qty">${i.quantity} left</span></li>`).join("")
      : `<li class="dash-alert-empty">All stocked up 👍</li>`;

    const toShip = d.to_ship.length
      ? d.to_ship.map(s => `<li><span class="dash-alert-name">${esc(s.product_name)}</span><span class="dash-alert-qty">×${s.quantity_sold}</span></li>`).join("")
      : `<li class="dash-alert-empty">Nothing waiting to ship ✓</li>`;

    const topSellers = d.top_sellers.length
      ? d.top_sellers.map((t, i) => `
          <li class="dash-top-row">
            <span class="dash-top-rank">${i + 1}</span>
            <span class="dash-top-name">${esc(t.product_name)}</span>
            <span class="dash-top-units">${t.units} sold</span>
            <span class="dash-top-profit ${t.profit >= 0 ? "green" : "red"}">${fmtMoney(t.profit)}</span>
          </li>`).join("")
      : `<li class="dash-alert-empty">No sales yet — record your first sale to see your top earners.</li>`;

    return `
      <div class="dash-kpis">
        ${kpi("Today", d.today)}
        ${kpi("This week", d.week)}
        ${kpi("This month", d.month)}
      </div>

      <div class="dash-grid">
        <div class="card dash-chart-card">
          <h3 class="card-title">Net profit — last 30 days</h3>
          <div class="dash-chart-wrap"><canvas id="dashboard-chart"></canvas></div>
        </div>

        <div class="card dash-alert-card">
          <h3 class="card-title">Low stock <span class="dash-alert-count">${d.low_stock_count}</span></h3>
          <ul class="dash-alert-list">${lowStock}</ul>
        </div>

        <div class="card dash-alert-card">
          <h3 class="card-title">To ship <span class="dash-alert-count">${d.to_ship_count}</span></h3>
          <ul class="dash-alert-list">${toShip}</ul>
        </div>

        <div class="card dash-top-card">
          <h3 class="card-title">Top sellers</h3>
          <ul class="dash-top-list">${topSellers}</ul>
        </div>
      </div>`;
  }

  function _drawDashboardChart(trend) {
    const canvas = document.getElementById("dashboard-chart");
    if (!canvas || typeof Chart === "undefined") return;
    if (_dashChart) { _dashChart.destroy(); _dashChart = null; }

    const css    = getComputedStyle(document.documentElement);
    const accent = (css.getPropertyValue("--green") || css.getPropertyValue("--accent") || "#1f7a4d").trim();
    const grid   = (css.getPropertyValue("--border") || "rgba(0,0,0,.08)").trim();
    const tick   = (css.getPropertyValue("--t3") || "#888").trim();

    const labels = trend.map(t => t.date.slice(5));   // MM-DD
    const profit = trend.map(t => t.profit);

    _dashChart = new Chart(canvas, {
      type: "line",
      data: {
        labels,
        datasets: [{
          label: "Net profit",
          data: profit,
          borderColor: accent,
          backgroundColor: accent + "22",
          borderWidth: 2,
          tension: 0.35,
          pointRadius: 0,
          fill: true,
        }],
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        plugins: {
          legend: { display: false },
          tooltip: { callbacks: { label: ctx => " " + fmtMoney(ctx.raw) } },
        },
        scales: {
          x: { grid: { display: false }, ticks: { color: tick, maxTicksLimit: 8, font: { size: 10 } } },
          y: { grid: { color: grid }, ticks: { color: tick, font: { size: 10 }, callback: v => fmtMoney(v) } },
        },
      },
    });
  }

// ── Init ───────────────────────────────────────────────────────
  // ── eBay Listings ──────────────────────────────────────────────
  let _listings = [];
  let _listingFilter = "all";
  let _listingTemplates = [];
  let _lstEditorId = null;
  let _lstCategoryId = "";
  let _policiesCache = null;

  const _LST_STATUS_LABEL = { draft: "Draft", published: "Live", error: "Error", ended: "Ended" };
  const _LST_DROP_HINT = "Drop photos here or click to browse — they upload straight to eBay Picture Services";

  // api.get throws with the raw response body — unwrap {"error": "..."} JSON for display
  function _apiErr(e) {
    try { return JSON.parse(e.message).error || e.message; } catch (_) { return e.message; }
  }

  async function loadListings() {
    try {
      const [listings, templates] = await Promise.all([
        api.get("/api/listings"),
        _listingTemplates.length ? Promise.resolve(_listingTemplates) : api.get("/api/listing-templates"),
      ]);
      _listings = listings;
      _listingTemplates = templates;
      renderListings();
    } catch (e) { toast(e.message, "error"); }
  }

  function setListingFilter(f, el) {
    _listingFilter = f;
    document.querySelectorAll("#lst-pills .filter-pill").forEach(p => p.classList.remove("active"));
    el?.classList.add("active");
    renderListings();
  }

  function renderListings() {
    const counts = { all: _listings.length, draft: 0, published: 0, error: 0, ended: 0 };
    _listings.forEach(l => { counts[l.status] = (counts[l.status] || 0) + 1; });
    ["all", "draft", "published", "error", "ended"].forEach(k => {
      const el = document.getElementById(`lc-${k}`);
      if (el) el.textContent = counts[k] || 0;
    });
    const rows = _listingFilter === "all" ? _listings : _listings.filter(l => l.status === _listingFilter);
    const grid = document.getElementById("listings-grid");
    if (!rows.length) {
      grid.innerHTML = `<div class="empty-state" style="grid-column:1/-1">
        <div class="empty-state-icon" style="font-size:40px">🏷️</div>
        <p>No listings${_listingFilter === "all" ? " yet" : " here"} — draft one, add your photos, let Claude write the words, and publish without leaving Margin Mate.</p>
        <button class="btn btn-primary" onclick="App.openListingModal()" style="margin-top:10px">+ New Listing</button></div>`;
      return;
    }
    grid.innerHTML = rows.map(_listingCard).join("");
  }

  function _listingCard(l) {
    const img = (l.image_urls || [])[0];
    const price = l.price != null ? fmtMoney(l.price) : "—";
    const actions = [];
    if (l.status !== "published")
      actions.push(`<button class="btn btn-sm btn-secondary" onclick="App.openListingModal(${l.id})">Edit</button>`);
    if (l.status === "draft" || l.status === "error")
      actions.push(`<button class="btn btn-sm btn-primary" onclick="App.publishListing(${l.id})">Publish</button>`);
    if (l.status === "published")
      actions.push(`<button class="btn btn-sm btn-ghost" onclick="App.endListing(${l.id})">End</button>`);
    actions.push(`<button class="btn btn-sm btn-ghost" title="Delete" onclick="App.deleteListing(${l.id})">✕</button>`);
    return `
      <div class="listing-card">
        <div class="listing-thumb">
          ${img ? `<img src="${esc(img)}" alt="" loading="lazy" />`
                : `<span class="listing-thumb-empty">✦ no photos yet</span>`}
          <span class="listing-status listing-status--${esc(l.status)}">${_LST_STATUS_LABEL[l.status] || esc(l.status)}</span>
          ${(l.image_urls || []).length > 1 ? `<span class="listing-imgcount">⧉ ${l.image_urls.length}</span>` : ""}
        </div>
        <div class="listing-body">
          <div class="listing-title">${esc(l.title || "Untitled draft")}</div>
          <div class="listing-meta"><span class="listing-sku">${esc(l.sku)}</span><span class="listing-price">${price}</span></div>
          <div class="listing-meta2">Qty ${l.quantity || 1}${l.ebay_listing_id ? ` · eBay #${esc(l.ebay_listing_id)}` : ""}</div>
          ${l.status === "error" && l.error ? `<div class="listing-error" title="${esc(l.error)}">${esc(l.error)}</div>` : ""}
          <div class="listing-actions">${actions.join("")}</div>
        </div>
      </div>`;
  }

  function _aspectRowHtml(k = "", v = "") {
    return `<div class="lst-aspect-row">
      <input class="input lst-akey" placeholder="Aspect (e.g. Set)" value="${esc(k)}" />
      <input class="input lst-aval" placeholder="Value" value="${esc(v)}" />
      <button class="btn btn-ghost btn-sm" onclick="this.parentElement.remove()">✕</button></div>`;
  }

  function addAspectRow() {
    document.getElementById("lst-aspects").insertAdjacentHTML("beforeend", _aspectRowHtml());
  }

  function openListingModal(id = null) {
    const l = id ? (_listings.find(x => x.id === id) || {}) : {};
    _lstEditorId = id;
    _lstCategoryId = l.category_id || "";
    const aspects = Object.entries(l.aspects || {});
    const invPicker = id ? "" : `
      <div class="form-group lst-from-inv">
        <label class="label">Start from inventory <span style="color:var(--t3);font-weight:400">— auto-fills title, price &amp; quantity</span></label>
        <select id="lst-inv-pick" class="select input-full" onchange="App._pickInventoryForListing(this.value)">
          <option value="">— blank listing —</option>
        </select>
      </div>`;
    const html = `
      ${invPicker}
      <div class="form-row">
        <div class="form-group" style="flex:2">
          <label class="label">Title</label>
          <input id="lst-title" class="input input-full" maxlength="80" placeholder="Specific, searchable — you have 80 characters" value="${esc(l.title || "")}" />
        </div>
        <div class="form-group">
          <label class="label">SKU</label>
          <input id="lst-sku" class="input input-full" value="${esc(l.sku || "MM-" + Date.now().toString(36).toUpperCase())}" ${id ? "disabled" : ""} />
        </div>
      </div>
      <div class="form-row">
        <div class="form-group">
          <label class="label">Template</label>
          <select id="lst-template" class="select input-full" onchange="App._applyListingTemplate()">
            <option value="">— none —</option>
            ${_listingTemplates.map(t => `<option value="${t.id}" ${l.template_id === t.id ? "selected" : ""}>${esc(t.name)}</option>`).join("")}
          </select>
        </div>
        <div class="form-group">
          <label class="label">Condition</label>
          <select id="lst-condition" class="select input-full">
            ${["NEW", "LIKE_NEW", "USED_EXCELLENT", "USED_VERY_GOOD", "USED_GOOD"].map(c =>
              `<option ${(l.condition || "NEW") === c ? "selected" : ""}>${c}</option>`).join("")}
          </select>
        </div>
      </div>
      <div class="form-row">
        <div class="form-group">
          <label class="label">Price</label>
          <input id="lst-price" class="input input-full" type="number" step="0.01" min="0" value="${l.price ?? ""}" placeholder="0.00" />
        </div>
        <div class="form-group">
          <label class="label">Quantity</label>
          <input id="lst-qty" class="input input-full" type="number" min="1" value="${l.quantity || 1}" />
        </div>
      </div>
      <button class="btn btn-secondary btn-sm lst-price-check" onclick="App.checkListingPrice()">
        <svg width="12" height="12" viewBox="0 0 15 15" fill="none" style="vertical-align:-1px"><circle cx="6.5" cy="6.5" r="4.5" stroke="currentColor" stroke-width="1.5"/><path d="M10 10l3 3" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"/></svg>
        Check eBay prices — sold &amp; current comps
      </button>
      <div class="form-group" style="position:relative">
        <label class="label">eBay category</label>
        <input id="lst-cat-q" class="input input-full" placeholder="Search categories — e.g. “pokemon booster box”" autocomplete="off"
               oninput="App._lstCatInput()" value="${esc(l.category_id ? "#" + l.category_id : "")}" />
        <div id="lst-cat-results" class="lst-cat-results hidden"></div>
      </div>
      <div class="form-group">
        <label class="label">Item specifics</label>
        <div id="lst-aspects">${aspects.map(([k, v]) => _aspectRowHtml(k, v)).join("")}</div>
        <button class="btn btn-ghost btn-sm" onclick="App.addAspectRow()">+ Add specific</button>
      </div>
      <div class="form-group">
        <label class="label">Photos</label>
        <div id="lst-images" class="lst-images">${(l.image_urls || []).map(u =>
          `<span class="lst-image-thumb"><img src="${esc(u)}" alt="" /></span>`).join("")}</div>
        <div class="lst-dropzone" onclick="document.getElementById('lst-file').click()"
             ondragover="event.preventDefault();this.classList.add('drag')"
             ondragleave="this.classList.remove('drag')"
             ondrop="event.preventDefault();this.classList.remove('drag');App._lstFilesSelected(event.dataTransfer.files)">${_LST_DROP_HINT}</div>
        <input id="lst-file" type="file" accept="image/*" multiple class="hidden" onchange="App._lstFilesSelected(this.files)" />
      </div>
      <div class="form-group">
        <div style="display:flex;align-items:center;justify-content:space-between;margin-bottom:6px">
          <label class="label" style="margin:0">Description</label>
          <button id="lst-ai-btn" class="btn btn-sm btn-ai" onclick="App.generateListingDescription()">✦ Generate with AI</button>
        </div>
        <textarea id="lst-desc" class="input input-full" rows="6" placeholder="Simple HTML — or let Claude write it from your details and photos">${esc(l.description || "")}</textarea>
      </div>
      <div id="lst-policies"></div>
      <div class="form-actions">
        <button class="btn btn-ghost" onclick="App.closeModal()">Cancel</button>
        <button class="btn btn-secondary" onclick="App.saveListingDraft()">Save Draft</button>
        <button class="btn btn-primary" onclick="App.publishListing()">Publish to eBay</button>
      </div>`;
    showModal(id ? "Edit Listing" : "New Listing", html);
    _loadPolicySelects(l);
    if (!id) _fillInventoryPicker();
  }

  async function _fillInventoryPicker() {
    const sel = document.getElementById("lst-inv-pick");
    if (!sel) return;
    try {
      const inv = _inventory.length ? _inventory : await api.get("/api/inventory");
      _inventory = inv;
      sel.insertAdjacentHTML("beforeend", inv.map(i =>
        `<option value="${i.id}">${esc(i.product_name)}${i.quantity ? ` · ${i.quantity} in stock` : ""}</option>`).join(""));
    } catch (e) { /* leave the blank option */ }
  }

  function _pickInventoryForListing(invId) {
    if (!invId) return;
    closeModal();
    listFromInventory(parseInt(invId));
  }

  function _applyListingTemplate() {
    const tpl = _listingTemplates.find(t => t.id === parseInt(document.getElementById("lst-template").value));
    if (!tpl) return;
    if (tpl.condition) document.getElementById("lst-condition").value = tpl.condition;
    document.getElementById("lst-aspects").innerHTML =
      Object.entries(tpl.aspects || {}).map(([k, v]) => _aspectRowHtml(k, v)).join("");
    if (tpl.category_id) _pickCategory(tpl.category_id, tpl.name);
    const desc = document.getElementById("lst-desc");
    if (tpl.description_template && !desc.value.trim())
      desc.value = tpl.description_template.replace("{title}", document.getElementById("lst-title").value || "");
  }

  const _lstCatSearch = debounce(async () => {
    const input = document.getElementById("lst-cat-q");
    const box = document.getElementById("lst-cat-results");
    if (!input || !box) return;
    const q = input.value.trim();
    if (q.length < 3 || q.startsWith("#")) { box.classList.add("hidden"); return; }
    try {
      const results = await api.get(`/api/ebay/category-suggestions?q=${encodeURIComponent(q)}`);
      box.innerHTML = results.slice(0, 6).map(c =>
        `<button class="lst-cat-item" onclick="App._pickCategory('${esc(c.id)}','${esc(c.name).replace(/'/g, "&#39;")}')">
           <b>${esc(c.name)}</b><span>${esc(c.path)}</span></button>`).join("")
        || `<div class="lst-cat-empty">No category matches</div>`;
      box.classList.remove("hidden");
    } catch (e) {
      box.innerHTML = `<div class="lst-cat-empty">${esc(_apiErr(e))}</div>`;
      box.classList.remove("hidden");
    }
  }, 350);

  function _lstCatInput() { _lstCatSearch(); }

  function _pickCategory(id, name) {
    _lstCategoryId = id;
    const input = document.getElementById("lst-cat-q");
    if (input) input.value = `#${id} — ${name}`;
    document.getElementById("lst-cat-results")?.classList.add("hidden");
    loadCategoryAspects(id);
  }

  // Pull the category's required/recommended item specifics into the editor,
  // merging in (never clobbering) whatever the user has already typed.
  async function loadCategoryAspects(categoryId) {
    const box = document.getElementById("lst-aspects");
    if (!box || !categoryId) return;
    try {
      const aspects = await api.get(`/api/ebay/category-aspects?category_id=${encodeURIComponent(categoryId)}`);
      const merged = {};
      box.querySelectorAll(".lst-aspect-row").forEach(r => {
        const k = r.querySelector(".lst-akey").value.trim();
        if (k) merged[k] = r.querySelector(".lst-aval").value;
      });
      aspects.filter(a => a.required || a.recommended).forEach(a => {
        if (!(a.name in merged)) merged[a.name] = "";
      });
      box.innerHTML = Object.entries(merged).map(([k, v]) => _aspectRowHtml(k, v)).join("");
    } catch (e) { /* eBay unreachable — leave the specifics as they are */ }
  }

  async function _loadPolicySelects(l) {
    const box = document.getElementById("lst-policies");
    if (!box) return;
    try {
      _policiesCache = _policiesCache || await api.get("/api/ebay/policies");
      const sel = (id, list, cur, label) => `
        <div class="form-group">
          <label class="label">${label}</label>
          <select id="${id}" class="select input-full">
            ${(list || []).map(p => `<option value="${esc(p.id)}" ${p.id === cur ? "selected" : ""}>${esc(p.name || p.id)}</option>`).join("")}
          </select>
        </div>`;
      box.innerHTML = `<div class="form-row">
        ${sel("lst-pol-f", _policiesCache.fulfillment, l.fulfillment_policy_id, "Postage policy")}
        ${sel("lst-pol-p", _policiesCache.payment, l.payment_policy_id, "Payment policy")}
        ${sel("lst-pol-r", _policiesCache.return, l.return_policy_id, "Return policy")}
      </div>`;
    } catch (e) {
      box.innerHTML = `<p class="lst-policy-warn">⚠ ${esc(_apiErr(e))}</p>`;
    }
  }

  function _collectListing() {
    const aspects = {};
    document.querySelectorAll("#lst-aspects .lst-aspect-row").forEach(r => {
      const k = r.querySelector(".lst-akey").value.trim();
      const v = r.querySelector(".lst-aval").value.trim();
      if (k) aspects[k] = v;
    });
    return {
      sku:        document.getElementById("lst-sku").value.trim(),
      title:      document.getElementById("lst-title").value.trim(),
      description: document.getElementById("lst-desc").value,
      condition:  document.getElementById("lst-condition").value,
      category_id: _lstCategoryId || null,
      price:      parseFloat(document.getElementById("lst-price").value) || null,
      quantity:   parseInt(document.getElementById("lst-qty").value) || 1,
      aspects,
      template_id: parseInt(document.getElementById("lst-template").value) || null,
      fulfillment_policy_id: document.getElementById("lst-pol-f")?.value || null,
      payment_policy_id:     document.getElementById("lst-pol-p")?.value || null,
      return_policy_id:      document.getElementById("lst-pol-r")?.value || null,
    };
  }

  async function saveListingDraft(silent = false) {
    if (!document.getElementById("lst-sku")) return _lstEditorId;   // editor not open
    const data = _collectListing();
    if (!data.sku) { toast("SKU is required", "error"); return null; }
    try {
      if (_lstEditorId) {
        await api.put(`/api/listings/${_lstEditorId}`, data);
      } else {
        const r = await api.post("/api/listings", data);
        _lstEditorId = r.id;
      }
      if (!silent) { toast("Draft saved", "success"); closeModal(); loadListings(); }
      return _lstEditorId;
    } catch (e) { toast(e.message, "error"); return null; }
  }

  async function _lstFilesSelected(files) {
    if (!files || !files.length) return;
    const id = _lstEditorId || await saveListingDraft(true);
    if (!id) return;
    const zone = document.querySelector(".lst-dropzone");
    for (const f of files) {
      if (zone) zone.textContent = `Uploading ${f.name} to eBay…`;
      const fd = new FormData();
      fd.append("file", f);
      try {
        const r = await fetch(`/api/listings/${id}/images`, { method: "POST", body: fd });
        const j = await r.json();
        if (!r.ok) throw new Error(j.error || r.statusText);
        document.getElementById("lst-images").innerHTML = j.image_urls.map(u =>
          `<span class="lst-image-thumb"><img src="${esc(u)}" alt="" /></span>`).join("");
      } catch (e) { toast(e.message, "error"); break; }
    }
    if (zone) zone.textContent = _LST_DROP_HINT;
  }

  async function generateListingDescription() {
    const id = _lstEditorId || await saveListingDraft(true);
    if (!id) return;
    const btn = document.getElementById("lst-ai-btn");
    if (btn) { btn.disabled = true; btn.classList.add("busy"); btn.textContent = "✦ Claude is writing…"; }
    try {
      const r = await api.post(`/api/listings/${id}/generate-description`, {});
      const desc = document.getElementById("lst-desc");
      if (desc) desc.value = r.description;
      toast("Description generated", "success");
    } catch (e) { toast(e.message, "error"); }
    if (btn) { btn.disabled = false; btn.classList.remove("busy"); btn.textContent = "✦ Generate with AI"; }
  }

  async function publishListing(id = null) {
    if (!id) {
      id = await saveListingDraft(true);
      if (!id) return;
    }
    try {
      const r = await api.post(`/api/listings/${id}/publish`, {});
      toast(`Published — eBay #${r.listing_id}`, "success");
      closeModal();
    } catch (e) { toast(e.message, "error"); }
    loadListings();
  }

  async function bulkPublishDrafts() {
    const ids = _listings.filter(l => l.status === "draft" || l.status === "error").map(l => l.id);
    if (!ids.length) { toast("No drafts to publish", "info"); return; }
    if (!confirm(`Publish ${ids.length} draft listing(s) to eBay?`)) return;
    try {
      const r = await api.post("/api/listings/bulk-publish", { ids });
      const failed = r.failed.length;
      toast(`${r.succeeded.length} published${failed ? `, ${failed} failed — check the Errors filter` : ""}`,
            failed ? "error" : "success");
    } catch (e) { toast(e.message, "error"); }
    loadListings();
  }

  async function endListing(id) {
    if (!confirm("End this live eBay listing?")) return;
    try { await api.post(`/api/listings/${id}/end`, {}); toast("Listing ended", "info"); }
    catch (e) { toast(e.message, "error"); }
    loadListings();
  }

  function checkListingPrice() {
    const title = document.getElementById("lst-title")?.value || "";
    openEbayResearchQuery(title, null);
  }

  async function deleteListing(id) {
    if (!confirm("Delete this listing record? (This does not end a live eBay listing.)")) return;
    try { await api.del(`/api/listings/${id}`); } catch (e) { toast(e.message, "error"); }
    loadListings();
  }

  // ── Settings: AI descriptions ─────────────────────────────────
  async function loadAnthropicSettings() {
    try {
      const cfg = await api.get("/api/config");
      const anth = cfg.anthropic || {};
      const key = document.getElementById("anth-api-key");
      if (key) { key.value = ""; key.placeholder = anth.api_key ? "•••••••• (saved)" : "sk-ant-…"; }
      const model = document.getElementById("anth-model");
      if (model && !model.value) model.value = anth.model || "";
    } catch (e) { /* keep defaults */ }
  }

  async function saveAnthropicSettings() {
    const key = document.getElementById("anth-api-key").value.trim();
    const model = document.getElementById("anth-model").value.trim();
    const anthropic = {};
    if (key) anthropic.api_key = key;
    if (model) anthropic.model = model;
    if (!Object.keys(anthropic).length) { toast("Nothing to save", "info"); return; }
    try {
      await api.put("/api/config", { anthropic });
      toast("AI settings saved", "success");
      loadAnthropicSettings();
    } catch (e) { toast(e.message, "error"); }
  }

  async function connectEbGames(account) {
    // Opens the managed Chrome at the EB World login. The user signs in there;
    // we never see the password — only the browser profile keeps the session.
    try {
      const r = await api.post("/api/ebgames/connect", account ? { account } : {});
      toast(r.message || "Chrome opened — sign in, then Sync", "success");
      refreshEbGamesStatus();
    } catch (e) { toast(e.message, "error"); }
  }

  const _ebgState = a => a.connected
    ? (a.chrome_running ? "Connected — Chrome is running." : "Connected — Chrome will start on next sync.")
    : "Not connected yet — click Connect EB Games and sign in once.";

  async function refreshEbGamesStatus() {
    const el = document.getElementById("ebg-status");
    if (!el) return;
    try {
      const s = await api.get("/api/ebgames/status");
      const accounts = s.accounts || [];
      if (accounts.length > 1) {
        // Each account is its own Chrome profile, so each signs in on its own.
        el.innerHTML = accounts.map(a => `
          <div style="display:flex;align-items:center;gap:8px;margin-bottom:6px">
            <strong style="color:var(--t1)">${esc(a.name)}</strong>
            <span style="flex:1">${esc(_ebgState(a))}</span>
            <button class="btn btn-ghost btn-sm" data-account="${esc(a.name)}"
                    onclick="App.connectEbGames(this.dataset.account)">Connect</button>
          </div>`).join("");
      } else {
        el.textContent = _ebgState(s);
      }
      const bg = document.getElementById("ebg-background");
      if (bg) bg.checked = !!s.background;
    } catch { el.textContent = ""; }
  }

  async function saveEbGamesBackground() {
    const background = document.getElementById("ebg-background").checked;
    try {
      await api.put("/api/config", { ebgames: { background } });
      toast(background ? "EB Games will sync off-screen" : "EB Games window will be visible", "success");
    } catch (e) { toast(e.message, "error"); }
  }

  // The sync drives a real Chrome through Cloudflare, so it takes seconds, not
  // milliseconds. Nothing marked the button busy, so a run that looked frozen
  // invited a second click -- and two Playwright sessions then drove the same
  // page at once, which is how "it isn't working" gets built out of something
  // that was only slow. One run at a time, and it says so while it goes.
  let _ebgSyncing = false;

  async function syncEbGames() {
    if (_ebgSyncing) { toast("Already syncing — EB Games takes a few seconds", "info"); return; }
    _ebgSyncing = true;
    const buttons = [...document.querySelectorAll('[onclick*="syncEbGames"]')];
    const was = buttons.map(b => b.textContent);
    buttons.forEach(b => { b.disabled = true; b.textContent = "Syncing…"; });
    toast("Syncing EB Games pre-orders…", "info");
    try {
      const r = await api.post("/api/preorders/sync-ebgames", {});
      const bits = [];
      if (r.created) bits.push(`${r.created} added`);
      if (r.updated) bits.push(`${r.updated} updated`);
      if (!bits.length) bits.push("already up to date");
      if (r.flagged && r.flagged.length) bits.push(`${r.flagged.length} no longer listed`);
      toast(`EB Games: ${bits.join(", ")}`, "success");
      loadPreorders();
    } catch (e) { toast(e.message, "error"); }
    finally {
      _ebgSyncing = false;
      buttons.forEach((b, i) => { b.disabled = false; b.textContent = was[i]; });
    }
  }

  // ── Tracking timeline ──────────────────────────────────────────
  let _tracking = [];
  let _trackFilter = "all";

  const _COURIER_LABEL = {
    created: "Label created", in_transit: "In transit", out_for_delivery: "Out for delivery",
    delivered: "Delivered", exception: "Needs attention",
  };

  function _trackCategory(row) {
    const t = row.tracking;
    if (row.status === "delivered" || (t && t.status === "delivered")) return "delivered";
    if (row.status === "cancelled") return "other";
    if (t && t.status === "exception") return "attention";
    if (row.status === "shipped" && !row.tracking_number) return "attention";
    if (row.status === "shipped") return "active";
    return "other";
  }

  async function loadTracking() {
    try {
      _tracking = await api.get("/api/tracking");
    } catch (e) { toast(_apiErr(e), "error"); _tracking = []; }
    renderTracking();
  }

  function setTrackingFilter(f, el) {
    _trackFilter = f;
    document.querySelectorAll("#track-pills .filter-pill").forEach(p => p.classList.remove("active"));
    el?.classList.add("active");
    renderTracking();
  }

  function renderTracking() {
    const counts = { all: 0, active: 0, delivered: 0, attention: 0 };
    _tracking.forEach(r => {
      const c = _trackCategory(r);
      counts.all++;
      if (c in counts) counts[c]++;
    });
    ["all", "active", "delivered", "attention"].forEach(k => {
      const el = document.getElementById(`tk-${k}`);
      if (el) el.textContent = counts[k] || 0;
    });
    const rows = _tracking.filter(r => _trackFilter === "all" || _trackCategory(r) === _trackFilter);
    const box = document.getElementById("tracking-list");
    if (!rows.length) {
      box.innerHTML = emptyState("🛰️", "Nothing to track here",
        "Shipped orders with a tracking number appear here. Hit “Check couriers” to pull the latest status.");
      return;
    }
    box.innerHTML = rows.map(_trackCard).join("");
  }

  function _trackCard(row) {
    const cat = _trackCategory(row);
    const t = row.tracking;
    const courierStatus = t && t.status ? (_COURIER_LABEL[t.status] || t.status) : null;
    const headline = courierStatus || (row.status ? row.status[0].toUpperCase() + row.status.slice(1) : "—");
    const events = (t && t.events) || [];
    const track = row.tracking_number
      ? `${esc(row.carrier || "Carrier")} · ${esc(row.tracking_number)}${row.tracking_url ? ` · <a href="${esc(row.tracking_url)}" target="_blank" rel="noopener">open</a>` : ""}`
      : `<span class="track-notrack">no tracking number yet</span>`;
    const timeline = events.length ? `
      <button class="track-toggle" onclick="App._toggleTrackingEvents(${row.id})">${events.length} event${events.length !== 1 ? "s" : ""} ▾</button>
      <div class="track-timeline hidden" id="track-events-${row.id}">
        ${events.slice().reverse().map(e => `
          <div class="track-event">
            <span class="track-dot"></span>
            <div class="track-event-body">
              <div class="track-event-desc">${esc(e.description || "—")}</div>
              <div class="track-event-meta">${e.location ? esc(e.location) + " · " : ""}${e.date ? esc(e.date) : ""}</div>
            </div>
          </div>`).join("")}
      </div>` : "";
    return `
      <div class="track-card track-card--${cat}">
        <div class="track-main">
          <div class="track-left">
            <div class="track-order">${esc(row.merchant || "")} ${row.order_number ? `<span class="track-ordernum">#${esc(row.order_number)}</span>` : ""}</div>
            <div class="track-item">${esc(row.item_description || "")}</div>
            <div class="track-carrier">${track}</div>
          </div>
          <div class="track-right">
            <span class="track-status track-status--${cat}">${esc(headline)}</span>
            ${t && t.last_location ? `<span class="track-loc">${esc(t.last_location)}</span>` : ""}
            ${t && t.estimated_delivery ? `<span class="track-eta">ETA ${esc(fmtDate(t.estimated_delivery))}</span>` : ""}
          </div>
        </div>
        ${timeline}
      </div>`;
  }

  function _toggleTrackingEvents(id) {
    document.getElementById(`track-events-${id}`)?.classList.toggle("hidden");
  }

  async function checkTracking() {
    const btn = document.getElementById("track-check-btn");
    if (btn) { btn.disabled = true; btn.textContent = "Checking couriers…"; }
    try {
      const r = await api.post("/api/tracking/check", {});
      const parts = [`${r.checked} checked`];
      if (r.delivered.length) parts.push(`${r.delivered.length} delivered`);
      if (r.errors.length) parts.push(`${r.errors.length} error${r.errors.length !== 1 ? "s" : ""}`);
      toast(parts.join(" · "), r.errors.length ? "info" : "success");
    } catch (e) { toast(_apiErr(e), "error"); }
    if (btn) { btn.disabled = false; btn.textContent = "⟳ Check couriers"; }
    loadTracking();
  }

  // ── Onboarding wizard ──────────────────────────────────────────
  let _wizStep = 1;

  function taxLabel(locale) {
    locale = locale || "";
    if (locale.endsWith("-AU") || locale.endsWith("-NZ")) return "GST";
    if (locale.endsWith("-GB") || locale === "de-DE" || locale === "fr-FR") return "VAT";
    if (locale.endsWith("-US")) return "Sales tax";
    return "Tax";
  }

  function _wizTaxLabel() {
    const loc = document.getElementById("wiz-locale")?.value || _money.locale;
    const el = document.getElementById("wiz-tax-label");
    if (el) el.textContent = taxLabel(loc);
  }

  function _wizShow(n) {
    _wizStep = Math.max(1, Math.min(2, n));
    document.querySelectorAll("#onboarding-overlay .wiz-step").forEach(s =>
      s.classList.toggle("active", Number(s.dataset.step) === _wizStep));
    document.querySelectorAll("#onboarding-overlay .wiz-dot").forEach(d =>
      d.classList.toggle("active", Number(d.dataset.step) <= _wizStep));
    document.getElementById("wiz-back").style.display   = _wizStep === 1 ? "none" : "";
    document.getElementById("wiz-next").style.display   = _wizStep === 2 ? "none" : "";
    document.getElementById("wiz-finish").style.display = _wizStep === 2 ? "" : "none";
  }

  function openOnboarding() {
    _wizStep = 1;
    const cur = document.getElementById("wiz-currency");
    const loc = document.getElementById("wiz-locale");
    const tax = document.getElementById("wiz-tax");
    if (cur) cur.value = _money.currency;
    if (loc) loc.value = _money.locale;
    if (tax) tax.value = (_prefs.tax_rate == null ? "" : _prefs.tax_rate);
    _wizTaxLabel();
    _wizShow(1);
    document.getElementById("onboarding-overlay").classList.remove("hidden");
  }

  async function onboardingNext() {
    if (_wizStep === 1) {
      const currency = document.getElementById("wiz-currency").value || "AUD";
      const locale   = document.getElementById("wiz-locale").value || "en-AU";
      const taxRaw   = document.getElementById("wiz-tax").value;
      const tax_rate = taxRaw === "" ? null : parseFloat(taxRaw);
      try {
        await api.put("/api/config", { preferences: { currency, locale, tax_rate } });
        _money = { currency, locale };
        _prefs = { ..._prefs, currency, locale, tax_rate };
      } catch (e) { toast(e.message, "error"); return; }
    }
    _wizShow(_wizStep + 1);
  }

  function onboardingBack() { _wizShow(_wizStep - 1); }

  function onboardingConnect(which) {
    _finishOnboarding();
    switchTab("settings");
    toast(which === "ebay" ? "Connect eBay below in Settings." : "Add your email account below in Settings.", "info");
  }

  function onboardingFinish() { _finishOnboarding(); }
  function onboardingSkip()   { _finishOnboarding(); }

  async function _finishOnboarding() {
    document.getElementById("onboarding-overlay").classList.add("hidden");
    _prefs = { ..._prefs, onboarding_complete: true };
    try { await api.put("/api/config", { preferences: { onboarding_complete: true } }); } catch (e) {}
  }

  async function loadDemoControl() {
    const el = document.getElementById("demo-data-control");
    if (!el) return;
    try {
      const s = await api.get("/api/demo/status");
      el.innerHTML = s.present
        ? `<button class="btn btn-ghost" onclick="App.clearDemoData()">Clear sample data</button>
           <span style="font-size:12px;color:var(--t3);margin-left:8px">Demo data is currently loaded.</span>`
        : `<button class="btn btn-secondary" onclick="App.loadDemoFromSettings()">Load sample data</button>`;
    } catch (e) { /* leave empty */ }
  }

  async function loadDemoFromSettings() {
    try {
      await api.post("/api/demo/load", {});
      toast("Sample data loaded", "success");
      loadDemoControl();
      loadDashboard();
    } catch (e) { toast(e.message, "error"); }
  }

  async function clearDemoData() {
    if (!confirm("Remove all sample data? Your real records are kept.")) return;
    try {
      await api.post("/api/demo/clear", {});
      toast("Sample data cleared", "info");
      loadDemoControl();
      loadDashboard();
    } catch (e) { toast(e.message, "error"); }
  }

  // ── Performance (the lower half of Reports) ────────────────────
  let _ageChart = null;

  function _pct(v) { return v == null ? "—" : v + "%"; }
  function _days(v) { return v == null ? "—" : v + (v === 1 ? " day" : " days"); }

  // ── One product's history ──────────────────────────────────────
  // The all-time table says which products made money. It cannot say whether
  // one still is: a line that earned well in July and has been sliding since
  // reads identically to a line that is climbing. This is that product on its
  // own — units and the price it is actually fetching, period by period.
  const PERF_RANGES = [
    { key: "30d",  label: "30 days",  days: 29 },
    { key: "90d",  label: "90 days",  days: 89 },
    { key: "12mo", label: "12 months", days: 364 },
    { key: "all",  label: "All time", days: null },
  ];
  let _perf = null;          // the product being looked at
  let _perfRange = "90d";
  let _perfChart = null;

  function openProductPerformance(inventoryId, name) {
    _perf = { inventory_id: inventoryId ?? null, name: name || "" };
    _perfRange = "90d";
    showModal(name || "Product", `<div id="perf-body" class="perf"></div>`, { wide: true });
    _loadProductPerformance();
  }

  function setPerfRange(key) {
    if (!PERF_RANGES.some(r => r.key === key)) return;
    _perfRange = key;
    _loadProductPerformance();
  }

  async function _loadProductPerformance() {
    const host = document.getElementById("perf-body");
    if (!host || !_perf) return;
    host.innerHTML = `<div class="lane lane--loading"></div>`;
    const range = PERF_RANGES.find(r => r.key === _perfRange) || PERF_RANGES[1];
    const q = new URLSearchParams();
    if (_perf.inventory_id != null) q.set("inventory_id", _perf.inventory_id);
    else q.set("name", _perf.name);
    if (range.days == null) q.set("from", "all");
    else {
      const from = new Date();
      from.setDate(from.getDate() - range.days);
      q.set("from", from.toISOString().slice(0, 10));
    }
    try {
      const d = await api.get(`/api/analytics/product?${q}`);
      if (d.error) throw new Error(d.error);
      host.innerHTML = _perfHtml(d);
      _drawPerfChart(d);
    } catch (e) {
      host.innerHTML = `<div class="empty-state" style="padding:24px"><p>${esc(e.message)}</p></div>`;
    }
  }

  // A change against nothing is not a change. The first period a product sold
  // in has no previous one, and rendering that as +100% reads as growth where
  // there is only a beginning.
  function _perfDelta(pct, invert) {
    if (pct == null) return `<span class="perf-delta perf-delta--none">no prior period</span>`;
    const good = invert ? pct < 0 : pct > 0;
    const arrow = pct > 0 ? "↑" : pct < 0 ? "↓" : "→";
    return `<span class="perf-delta ${pct === 0 ? "" : good ? "pos" : "neg"}">${arrow} ${
      Math.abs(pct).toFixed(0)}%</span>`;
  }

  function _perfHtml(d) {
    const t = d.totals, p = d.product, r = d.range;
    const kpi = (label, value, delta, cls) => `<div class="perf-kpi">
        <span class="perf-kpi-lbl">${esc(label)}</span>
        <span class="perf-kpi-val ${cls || ""}">${value}</span>
        ${delta || `<span class="perf-delta perf-delta--none">&nbsp;</span>`}
      </div>`;

    const pills = PERF_RANGES.map(x =>
      `<button class="perf-pill${x.key === _perfRange ? " on" : ""}"
               onclick="App.setPerfRange('${x.key}')">${esc(x.label)}</button>`).join("");

    const sold = t.units
      ? `<table class="an-table perf-sales"><thead><tr>
           <th>Sold</th><th>Qty</th><th>Each</th><th>Fee</th><th>Profit</th></tr></thead><tbody>${
          d.sales.slice().reverse().map(s => `<tr>
            <td>${fmtDate(s.date)}${s.platform ? ` <span class="an-sub">${esc(s.platform)}</span>` : ""}</td>
            <td>${s.quantity}</td>
            <td>${fmtMoney(s.sale_price)}</td>
            <td class="${s.fees ? "yellow" : ""}">${s.fees ? fmtMoney(s.fees) : "—"}</td>
            <td class="${s.profit >= 0 ? "pos" : "neg"}">${fmtMoney(s.profit)}</td>
          </tr>`).join("")}</tbody></table>`
      : `<div class="empty-state" style="padding:18px"><p>Nothing sold in this period.</p></div>`;

    return `
      <div class="perf-head">
        <div class="perf-head-meta">
          ${p.sku ? `<span class="ic-badge ic-badge-src">${esc(p.sku)}</span>` : ""}
          <span>${p.on_hand} on hand${p.stock_cost ? ` · ${fmtMoney(p.stock_cost)} tied up` : ""}</span>
          ${d.avg_days_to_sell != null
            ? `<span>· sells in ${d.avg_days_to_sell} days on average</span>` : ""}
        </div>
        <div class="perf-pills">${pills}</div>
      </div>
      <p class="perf-range">${fmtDate(r.from)} – ${fmtDate(r.to)} · by ${r.bucket}
        · compared with the ${r.days} days before it</p>

      <div class="perf-kpis">
        ${kpi("Units sold", t.units, _perfDelta(d.change.units_pct))}
        ${kpi("Profit", fmtMoney(t.profit), _perfDelta(d.change.profit_pct),
              t.profit >= 0 ? "pos" : "neg")}
        ${kpi("Avg price each", t.avg_price == null ? "—" : fmtMoney(t.avg_price),
              _perfDelta(d.change.avg_price_pct))}
        ${kpi("Margin", t.margin_pct == null ? "—" : `${t.margin_pct}%`)}
        ${kpi("ROI", t.roi_pct == null ? "—" : `${t.roi_pct}%`)}
        ${kpi("Revenue", fmtMoney(t.revenue))}
      </div>

      <div class="perf-chart"><canvas id="perf-chart"></canvas></div>
      ${sold}`;
  }

  function _drawPerfChart(d) {
    const el = document.getElementById("perf-chart");
    if (!el || typeof Chart === "undefined") return;
    if (_perfChart) { _perfChart.destroy(); _perfChart = null; }
    const css = getComputedStyle(document.documentElement);
    const c = n => css.getPropertyValue(n).trim();
    // Two questions on one chart: is it still moving, and is it still fetching
    // what it used to. Either alone can mislead — volume holding up on a
    // collapsing price is a loss you cannot see in a units bar.
    _perfChart = new Chart(el.getContext("2d"), {
      data: {
        labels: d.buckets.map(b => b.label),
        datasets: [
          { type: "bar", label: "Units", data: d.buckets.map(b => b.units),
            backgroundColor: c("--accent-dim") || "rgba(31,122,77,.35)",
            borderColor: c("--accent"), borderWidth: 1, yAxisID: "y", order: 2 },
          { type: "line", label: "Avg price each",
            // Gaps stay gaps: joining across a period with no sales draws a
            // price line through weeks where nothing was sold at any price.
            data: d.buckets.map(b => b.avg_price), spanGaps: false,
            borderColor: c("--yellow"), backgroundColor: c("--yellow"),
            borderWidth: 2, pointRadius: 3, tension: .25, yAxisID: "y1", order: 1 },
        ],
      },
      options: {
        responsive: true, maintainAspectRatio: false,
        interaction: { mode: "index", intersect: false },
        plugins: {
          legend: { labels: { color: c("--t2"), boxWidth: 12, font: { size: 11 } } },
          tooltip: {
            callbacks: {
              label: (x) => x.dataset.type === "bar"
                ? `${x.parsed.y} unit${x.parsed.y === 1 ? "" : "s"}`
                : x.parsed.y == null ? "no sales" : `${fmtMoney(x.parsed.y)} each`,
            },
          },
        },
        scales: {
          x: { ticks: { color: c("--t3"), font: { size: 10 } }, grid: { display: false } },
          y: { position: "left", beginAtZero: true,
               ticks: { color: c("--t3"), font: { size: 10 }, precision: 0 },
               grid: { color: c("--border") } },
          y1: { position: "right", beginAtZero: false,
                ticks: { color: c("--t3"), font: { size: 10 },
                         callback: v => fmtMoney(v) },
                grid: { display: false } },
        },
      },
    });
  }

  function _skuTable(rows, empty) {
    if (!rows.length) return `<div class="empty-state" style="padding:14px">${empty}</div>`;
    return `<table class="an-table an-table--clickable"><thead><tr><th>Product</th><th>Units</th><th>Profit</th><th>ROI</th></tr></thead><tbody>${
      rows.map(p => `<tr tabindex="0" role="button"
          title="See how this product has been doing"
          onclick="App.openProductPerformance(${p.inventory_id == null ? "null" : p.inventory_id}, this.dataset.name)"
          onkeydown="if(event.key==='Enter'||event.key===' '){event.preventDefault();this.click()}"
          data-name="${esc(p.name)}">
        <td class="an-name">${esc(p.name)}</td><td>${p.units}</td>
        <td class="${p.profit >= 0 ? "pos" : "neg"}">${fmtMoney(p.profit)}</td>
        <td>${_pct(p.roi_pct)}</td></tr>`).join("")}</tbody></table>`;
  }

  function _renderAnalytics(a, inv) {
    const t = a.totals, v = inv.valuation;
    const kpi = (label, val, cls = "") =>
      `<div class="report-kpi ${cls}"><span class="report-kpi-val">${val}</span>
        <span class="report-kpi-lbl">${label}</span></div>`;
    const list = (rows, empty) => rows.length
      ? rows.map(x => `<div class="pnl-row"><span>${x.left}</span><span class="pnl-amt">${x.right}</span></div>`).join("")
      : `<div class="empty-state" style="padding:14px">${empty}</div>`;

    // The profit-trend bar chart lived here, but the monthly chart above
    // already plots profit by month alongside revenue — two charts of the
    // same series was most of why these felt like duplicate pages.
    return `
      <h2 class="an-section-title">Performance <span class="an-section-note">all time</span></h2>
      <div class="report-kpis an-kpis-5">
        ${kpi("Product profit", fmtMoney(t.profit), t.profit >= 0 ? "pos" : "neg")}
        ${kpi("ROI", _pct(t.roi_pct))}
        ${kpi("Margin", _pct(t.margin_pct))}
        ${kpi("Sell-through", _pct(t.sell_through_pct))}
        ${kpi("Avg days to sell", _days(t.avg_days_to_sell))}
      </div>
      <div class="report-grid">
        <div class="card"><h3 class="card-title">Best sellers</h3>${_skuTable(a.best, "No sales yet.")}</div>
        <div class="card"><h3 class="card-title">Losing money</h3>${_skuTable(a.worst, "Nothing in the red — nice.")}</div>
      </div>

      <h2 class="an-section-title">Inventory</h2>
      <div class="report-kpis">
        ${kpi("Units in stock", v.units)}
        ${kpi("Capital tied up", fmtMoney(v.cost_value))}
        ${kpi("Retail value", fmtMoney(v.retail_value))}
        ${kpi("Potential profit", fmtMoney(v.potential_profit), "pos")}
      </div>
      <div class="report-grid">
        <div class="card"><h3 class="card-title">Stock value by age</h3>
          <div class="an-chart an-chart--sm"><canvas id="an-age-chart"></canvas></div>
        </div>
        <div class="card">
          <h3 class="card-title">Dead stock <span class="pnl-period">${inv.dead_stock.length} item(s) · ${fmtMoney(inv.dead_stock_value)} · sitting ${inv.aging_days}+ days</span></h3>
          ${list(inv.dead_stock.map(x => ({ left: `${x.name} <span class="an-sub">×${x.quantity} · ${x.days_in_stock}d</span>`, right: fmtMoney(x.cost_value) })), "No dead stock — everything's moving.")}
        </div>
        <div class="card">
          <h3 class="card-title">Low stock <span class="pnl-period">≤ ${inv.low_stock_threshold} left</span></h3>
          ${list(inv.low_stock.map(x => ({ left: x.name + (x.sku ? ` <span class="an-sub">${x.sku}</span>` : ""), right: x.quantity + " left" })), "Nothing running low.")}
        </div>
      </div>`;
  }

  function _drawAgeChart(buckets) {
    const canvas = document.getElementById("an-age-chart");
    if (!canvas || typeof Chart === "undefined") return;
    if (_ageChart) { _ageChart.destroy(); _ageChart = null; }
    const css = getComputedStyle(document.documentElement);
    const tick = (css.getPropertyValue("--t3") || "#888").trim();
    const colors = ["#1f7a4d", "#e7b53c", "#d98324", (css.getPropertyValue("--red") || "#c0492f").trim()];
    _ageChart = new Chart(canvas, {
      type: "doughnut",
      data: {
        labels: buckets.map(b => b.bucket + " days"),
        datasets: [{ data: buckets.map(b => b.value), backgroundColor: colors, borderWidth: 0 }],
      },
      options: {
        responsive: true, maintainAspectRatio: false, cutout: "62%",
        plugins: {
          legend: { position: "right", labels: { color: tick, font: { size: 11 }, boxWidth: 12 } },
          tooltip: { callbacks: { label: ctx => " " + ctx.label + ": " + fmtMoney(ctx.raw) } },
        },
      },
    });
  }

  // ── Dev: product-name (SKU) cache ──────────────────────────────
  async function loadProductCache() {
    const el = document.getElementById("dev-cache-list");
    if (!el) return;
    const q = (document.getElementById("dev-cache-search") || {}).value || "";
    try {
      const d = await api.get("/api/dev/product-cache?search=" + encodeURIComponent(q));
      if (!d.items.length) {
        el.innerHTML = `<div class="empty-state" style="padding:12px">No cached names${q ? " match" : " yet"}.</div>`;
        return;
      }
      el.innerHTML = `<div class="dev-cache-meta">${d.items.length} of ${d.total} shown</div>` +
        d.items.map(i => `<div class="dev-cache-row">
          <span class="dev-cache-sku">${i.sku}</span>
          <span class="dev-cache-nm" title="${(i.product_name || "").replace(/"/g, "&quot;")}">${i.product_name}</span>
          <button class="dev-cache-del" title="Delete" onclick="App.deleteCachedProduct('${i.retailer}','${i.sku}')">&times;</button>
        </div>`).join("");
    } catch (e) {
      el.innerHTML = `<div class="empty-state" style="padding:12px">${e.message}</div>`;
    }
  }
  async function addCachedProduct() {
    const retailer = (document.getElementById("dev-cache-retailer").value || "").trim();
    const sku = (document.getElementById("dev-cache-sku").value || "").trim();
    const product_name = (document.getElementById("dev-cache-name").value || "").trim();
    if (!(retailer && sku && product_name)) { toast("Retailer, SKU and name are required", "error"); return; }
    try {
      await api.post("/api/dev/product-cache", { retailer, sku, product_name });
      document.getElementById("dev-cache-sku").value = "";
      document.getElementById("dev-cache-name").value = "";
      toast("Added to cache", "success");
      loadProductCache();
    } catch (e) { toast(e.message, "error"); }
  }
  async function deleteCachedProduct(retailer, sku) {
    try {
      await api.del(`/api/dev/product-cache/${encodeURIComponent(retailer)}/${encodeURIComponent(sku)}`);
      loadProductCache();
    } catch (e) { toast(e.message, "error"); }
  }
  async function runKmartCatalogSync() {
    const st = document.getElementById("dev-sync-status");
    if (st) st.textContent = "Syncing… (this fetches Kmart's sitemap — a few seconds)";
    try {
      const r = await api.post("/api/dev/kmart-catalog-sync", {});
      if (st) st.textContent = `Done — ${r.new} new, ${r.cached} updated, ${r.matched} niche matches across ${r.sitemaps} sitemaps`;
      loadProductCache();
    } catch (e) { if (st) st.textContent = "Failed: " + e.message; }
  }

  // ── Drop recap card ─────────────────────────────────────────────
  let _recapLoaded = false;

  async function _initRecap() {
    const from = document.getElementById("recap-from");
    if (from && !from.value) from.value = new Date().toISOString().slice(0, 10);
    if (_recapLoaded) return;
    _recapLoaded = true;
    try {
      const sel = document.getElementById("recap-merchant");
      (await api.get("/api/fetcher/merchants")).forEach(m => {
        const o = document.createElement("option");
        o.value = m; o.textContent = m; sel.appendChild(o);
      });
    } catch (e) { /* leave "All retailers" */ }
    await _loadRecapBackgrounds();
    recapPreview();
  }

  // The built-ins, then the user's own GIFs; the last pick is remembered.
  async function _loadRecapBackgrounds(choose) {
    const sel = document.getElementById("recap-bg");
    if (!sel) return;
    let list = [];
    try { list = await api.get("/api/recap/backgrounds"); } catch (e) { /* keep whatever is there */ }
    let saved = choose;
    if (!saved) { try { saved = localStorage.getItem("recapBg"); } catch (e) { /* private window */ } }
    const opt = b => `<option value="${esc(b.id)}">${esc(b.name)}</option>`;
    const mine = list.filter(b => b.kind === "gif");
    sel.innerHTML = list.filter(b => b.kind !== "gif").map(opt).join("")
      + (mine.length ? `<optgroup label="Your GIFs">${mine.map(opt).join("")}</optgroup>` : "");
    // Nothing picked yet: the newest GIF they added, since adding one says that's the look they want.
    sel.value = list.some(b => b.id === saved) ? saved : (mine[0]?.id || "synthwave");
    _recapRemoveButton();
  }

  function _recapRemoveButton() {
    const id = document.getElementById("recap-bg")?.value || "";
    const btn = document.getElementById("recap-remove-gif");
    if (btn) btn.style.display = id.startsWith("gif:") ? "" : "none";
  }

  function _recapQuery(extra = "") {
    const since = document.getElementById("recap-from")?.value || "";
    const before = document.getElementById("recap-to")?.value || since;
    const merchant = document.getElementById("recap-merchant")?.value || "";
    const bg = document.getElementById("recap-bg")?.value || "";
    const title = (document.getElementById("recap-title")?.value || "").trim();
    return `since=${encodeURIComponent(since)}&before=${encodeURIComponent(before)}`
         + (merchant ? `&merchant=${encodeURIComponent(merchant)}` : "")
         + (bg ? `&bg=${encodeURIComponent(bg)}` : "")
         + (title ? `&title=${encodeURIComponent(title)}` : "") + extra;
  }

  async function recapPreview() {
    const box = document.getElementById("recap-preview");
    const sum = document.getElementById("recap-summary");
    if (!box || !document.getElementById("recap-from")?.value) return;
    _recapRemoveButton();
    try { localStorage.setItem("recapBg", document.getElementById("recap-bg")?.value || ""); } catch (e) { /* fine */ }
    try {
      const s = await api.get("/api/recap/stats?" + _recapQuery());
      if (sum) {
        sum.innerHTML = s.orders
          ? `<strong>${fmtMoney(s.spend)}</strong> across <strong>${s.alive}</strong> surviving
             order${s.alive === 1 ? "" : "s"} · ${s.units} units ·
             ${s.cancels} cancel${s.cancels === 1 ? "" : "s"} ·
             stick rate <strong>${s.stick_rate}%</strong>
             <span class="muted">· spend counts only what stuck</span>`
          : `<span class="muted">No orders on that date.</span>`;
      }
      // The first render of a drop looks its product pictures up on the web,
      // which takes a few seconds, so say so rather than show nothing.
      box.innerHTML = `<p class="muted" style="font-size:13px">Rendering the GIF…</p>`;
      const img = new Image();
      img.alt = "Cop recap";
      img.style.cssText = "width:100%;max-width:900px;border-radius:12px;border:1px solid var(--b1)";
      img.onload = () => { box.innerHTML = ""; box.appendChild(img); };
      img.onerror = () => { box.innerHTML = `<p class="red" style="font-size:13px">Couldn't render the card.</p>`; };
      img.src = "/api/recap.gif?" + _recapQuery("&t=" + Date.now());
    } catch (e) {
      if (sum) sum.innerHTML = `<span class="red">${esc(e.message)}</span>`;
      box.innerHTML = "";
    }
  }

  // Saved by the server into Downloads. Sending the desktop window to the
  // file instead showed it full screen in place of the app, with no way back.
  async function recapDownload(kind = "gif") {
    if (!document.getElementById("recap-from")?.value) {
      toast("Pick a drop date first", "error"); return;
    }
    const out = document.getElementById("recap-posted");
    try {
      toast("Saving…", "info");
      const r = await api.post(`/api/recap/save?` + _recapQuery(`&kind=${kind === "png" ? "png" : "gif"}`), {});
      toast(`Saved to Downloads: ${r.name}`, "success");
      if (out) {
        out.innerHTML = `Saved to Downloads as <strong>${esc(r.name)}</strong>
          <button class="btn btn-ghost btn-sm" style="width:auto;margin-left:8px"
                  onclick="App.recapReveal(${esc(JSON.stringify(r.name))})">Show in Finder</button>`;
      }
    } catch (e) { toast(e.message, "error"); }
  }

  async function recapReveal(name) {
    try { await api.post("/api/recap/reveal", { name }); }
    catch (e) { toast(e.message, "error"); }
  }

  // A public link to the GIF: pasted into any Discord chat it plays inline,
  // in any server -- no webhook, no admin rights needed.
  async function recapGetLink() {
    if (!document.getElementById("recap-from")?.value) { toast("Pick a drop date first", "error"); return; }
    const btn = document.getElementById("recap-link-btn");
    const out = document.getElementById("recap-posted");
    const keep = document.getElementById("recap-keep")?.value || "forever";
    if (btn) { btn.disabled = true; btn.textContent = "Uploading…"; }
    try {
      const r = await api.post("/api/recap/link?" + _recapQuery(`&keep=${keep}`), {});
      let copied = false;
      if (out) {
        // Text, not a link: clicked inside the desktop window, a link would
        // replace the app with the GIF, the same trap the old download fell into.
        out.innerHTML = `<code style="user-select:all">${esc(r.url)}</code>
          <button class="btn btn-ghost btn-sm" style="width:auto;margin-left:8px" onclick="App.recapCopyLink()">Copy</button>
          <span class="muted"> · paste it in Discord${r.keep === "72h" ? " · works for 3 days" : ""}</span>`;
        out.dataset.url = r.url;
      }
      try { await navigator.clipboard.writeText(r.url); copied = true; } catch (e) { /* the Copy button is there */ }
      toast(copied ? "Link copied — paste it in Discord" : "Link ready — click Copy", "success");
    } catch (e) {
      toast(e.message, "error");
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = "🔗 Copy link for Discord"; }
    }
  }

  async function recapCopyLink() {
    const url = document.getElementById("recap-posted")?.dataset.url;
    if (!url) return;
    try { await navigator.clipboard.writeText(url); toast("Link copied", "success"); }
    catch (e) { toast("Couldn't copy — select the link instead", "error"); }
  }

  async function recapAddGif() {
    const input = document.getElementById("recap-gif-url");
    const url = (input?.value || "").trim();
    if (!url) { toast("Paste a link to a GIF first", "error"); return; }
    try {
      toast("Adding the GIF…", "info");
      const r = await api.post("/api/recap/backgrounds", { url });
      input.value = "";
      await _loadRecapBackgrounds(r.id);
      toast("GIF added", "success");
      recapPreview();
    } catch (e) { toast(e.message, "error"); }
  }

  async function recapUploadGif(input) {
    const file = input?.files?.[0];
    if (!file) return;
    const form = new FormData();
    form.append("file", file);
    try {
      const r = await fetch("/api/recap/backgrounds", { method: "POST", body: form });
      const j = await r.json();
      if (!r.ok) throw new Error(j.error || r.statusText);
      await _loadRecapBackgrounds(j.id);
      toast("GIF added", "success");
      recapPreview();
    } catch (e) { toast(e.message, "error"); }
    input.value = "";
  }

  async function recapRemoveGif() {
    const id = document.getElementById("recap-bg")?.value || "";
    if (!id.startsWith("gif:")) return;
    try {
      await api.del(`/api/recap/backgrounds/${encodeURIComponent(id)}`);
      await _loadRecapBackgrounds("synthwave");
      toast("GIF removed", "info");
      recapPreview();
    } catch (e) { toast(e.message, "error"); }
  }

  // ── Database sync (two machines, one ledger) ────────────────────
  async function loadSyncStatus() {
    const el = document.getElementById("sync-status");
    if (!el) return;
    try {
      const s = await api.get("/api/sync/status");
      _fillSyncSetup(!s.configured);
      if (!s.configured) {
        el.innerHTML = `<span class="muted">Not set up yet: enter your Supabase connection below.</span>`;
        return;
      }
      if (s.error) { el.innerHTML = `<span class="red">${esc(s.error)}</span>`; return; }

      const where = `<span class="muted">${esc(s.target)}</span>`;
      const last  = s.last_sync ? ` · last synced ${esc(s.last_sync)}` : " · never synced from here";
      let line;
      if (s.conflict) {
        line = `<span class="red">Both copies have changed since the last sync.</span>
                Pulling keeps ${esc(s.holder || "the other machine")}'s version and backs this one up.`;
      } else if (!s.remote_exists) {
        line = `Nothing uploaded yet — push to make this machine's copy the shared one.`;
      } else if (s.up_to_date) {
        line = `<span class="green">In sync</span> with ${esc(s.holder || "the shared copy")}.`;
      } else if (s.remote_changed) {
        line = `<span class="yellow">${esc(s.holder || "The other machine")} has newer changes</span> — pull them.`;
      } else {
        line = `<span class="yellow">This machine has unpushed changes</span> — push before switching.`;
      }
      el.innerHTML = `${line}<br>${where}${last}`;
    } catch (e) { el.innerHTML = `<span class="red">${esc(e.message)}</span>`; }
  }

  async function _sync(action, force) {
    try {
      const r = await api.post(`/api/sync/${action}`, { force: !!force });
      toast(r.reason, r.changed ? "success" : "info");
      if (r.changed && action === "pull") location.reload();   // data underneath us changed
      loadSyncStatus();
    } catch (e) {
      // A refusal is the safety net doing its job, so offer the override rather
      // than just reporting failure.
      const msg = e.message || "Sync failed";
      if (/would (overwrite|discard)|never synced/i.test(msg)
          && confirm(`${msg}

Do it anyway? A backup of this machine's database is kept.`)) {
        return _sync(action, true);
      }
      toast(msg, "error");
      loadSyncStatus();
    }
  }

  const syncPull = () => _sync("pull", false);
  const syncPush = () => _sync("push", false);

  // The connection fields, filled from what's saved. The key never comes back
  // to the page -- only whether one is set.
  async function _fillSyncSetup(open) {
    try {
      const cfg = await api.get("/api/config");
      const sync = cfg.sync || {};
      const url = document.getElementById("sync-url");
      const bucket = document.getElementById("sync-bucket");
      const key = document.getElementById("sync-key");
      if (url && !url.value) url.value = sync.supabase_url || "";
      if (bucket && !bucket.value) bucket.value = sync.bucket || "marginmate";
      if (key) key.placeholder = sync.supabase_key ? "saved — leave blank to keep it" : "paste the service_role key";
      const box = document.getElementById("sync-setup");
      if (box && open) box.open = true;
    } catch (e) { /* the status line already says what's wrong */ }
  }

  async function saveSyncSettings() {
    const url = (document.getElementById("sync-url")?.value || "").trim();
    const key = (document.getElementById("sync-key")?.value || "").trim();
    const bucket = (document.getElementById("sync-bucket")?.value || "").trim() || "marginmate";
    if (!/^https:\/\/.+/.test(url)) { toast("Enter the project URL, starting https://", "error"); return; }
    const sync = { supabase_url: url, bucket };
    if (key) sync.supabase_key = key;
    try {
      await api.put("/api/config", { sync });
      document.getElementById("sync-key").value = "";
      toast("Sync settings saved", "success");
      loadSyncStatus();
    } catch (e) { toast(e.message, "error"); }
  }

  // On launch: if both machines have edited, say so where it will be seen,
  // rather than only on the Settings page nobody opens.
  async function _syncWarning() {
    try {
      const s = await api.get("/api/sync/status");
      if (s.conflict) toast("Sync: this machine and the other one both have changes. Settings → Sync to choose.", "error");
      else if (s.error && s.configured) toast(`Sync: ${s.error}`, "error");
    } catch (e) { /* offline is fine */ }
  }

  // ── PWA: service worker + install prompt ───────────────────────
  let _pwaPrompt = null;
  // null until the saved preference is known. The banner is never shown while
  // it's null, so a dismissed banner can't flash on the way past.
  let _installDismissed = null;

  function registerServiceWorker() {
    if (!("serviceWorker" in navigator)) return;
    window.addEventListener("load", () => {
      navigator.serviceWorker.register("/sw.js", { scope: "/" }).catch(() => {});
    });
    window.addEventListener("beforeinstallprompt", (e) => {
      e.preventDefault();
      _pwaPrompt = e;
      _maybeShowInstallBanner();
    });
    window.addEventListener("appinstalled", () => {
      _pwaPrompt = null;
      _hideInstallBanner();
      // Installed is dismissed forever — the browser can still fire
      // beforeinstallprompt in the non-installed window.
      _saveInstallDismissed();
    });
  }

  function _maybeShowInstallBanner() {
    if (!_pwaPrompt || _installDismissed !== false) return;
    const el = document.getElementById("pwa-install");
    if (el) el.hidden = false;
  }

  function _hideInstallBanner() {
    const el = document.getElementById("pwa-install");
    if (el) el.hidden = true;
  }

  // Called once the preferences are in; shows the banner only if the browser
  // offered one AND it was never dismissed.
  function applyInstallPref(dismissed) {
    _installDismissed = !!dismissed;
    if (_installDismissed) _hideInstallBanner();
    else _maybeShowInstallBanner();
  }

  function _saveInstallDismissed() {
    _installDismissed = true;
    // sessionStorage only lasted the window, and localStorage wouldn't help
    // either: the desktop app binds a new random port each launch and storage
    // is keyed by origin (port included). config.json is the durable copy.
    try { localStorage.setItem("mm-install-dismissed", "1"); } catch (e) {}
    api.put("/api/config", { preferences: { install_prompt_dismissed: true } })
       .catch(e => toast("Couldn't save that: " + e.message, "error"));
  }

  async function installApp() {
    if (!_pwaPrompt) { _hideInstallBanner(); return; }
    _pwaPrompt.prompt();
    try { await _pwaPrompt.userChoice; } catch (e) {}
    _pwaPrompt = null;
    _hideInstallBanner();
  }

  function dismissInstall() {
    _hideInstallBanner();
    _saveInstallDismissed();
  }

  async function init() {
    registerServiceWorker();
    _applyTheme(getTheme());        // no flash: whatever this origin last saw
    loadSavedTheme();               // then correct it from config.json
    // NB: must NOT be setTheme() here — that would write this origin's default
    // straight back over the saved choice on every launch.
    await loadMoneyPrefs();         // currency/locale ready before first money render
    applyInstallPref(_prefs.install_prompt_dismissed);
    // Land on the work queue, not on a summary. Routed through switchTab so
    // boot takes the same path as a click -- the sidebar, the rail and the
    // pane all agree, which is what went wrong when boot loaded a page
    // directly and left the money hero blank until you navigated away.
    switchTab("today");
    pollEmailStatus();
    // The inbox is also checked on a schedule, with nobody pressing anything;
    // look in once a minute so the sidebar says what those checks brought in.
    setInterval(_refreshEmailChip, 60000);
    loadEbaySelling();              // so fee calcs work before visiting Settings
    // Set up inventory subtab button on first render
    const btn = document.getElementById("inv-action-btn");
    if (btn) btn.innerHTML = `<button class="btn btn-primary" onclick="App.openInventoryModal()">+ Add Item</button>`;
    if (!_prefs.onboarding_complete) openOnboarding();   // first-run gate
    _syncWarning();
  }

  document.addEventListener("DOMContentLoaded", init);

  // ── Public ─────────────────────────────────────────────────────
  return {
    installApp, dismissInstall,
    loadSyncStatus, syncPull, syncPush, saveSyncSettings,
    recapPreview, recapDownload, recapAddGif, recapUploadGif, recapRemoveGif, recapGetLink, recapCopyLink, recapReveal,
    switchTab, switchSection, loadToday, setTheme, loadDashboard, setSidebarFilter, setSidebarMerchant, _merchantSelectChange,
    loadOrders, loadInventory, loadSalesTab,
    toggleOrder, openOrderModal, deleteOrder, duplicateOrder,
    _onOrderSelect, clearOrderSelection, deleteSelectedOrders, bulkUpdateOrderStatus,
    openInventoryModal, deleteInventoryItem, _invSearch, _invSearchKey, _salesSearch, _salesSearchKey, openWriteOff, _writeOffPreview, _hideModal, switchInvSubtab, _pickSuggestion, _toggleOutOfStock,
    openDuplicatesModal, _scanDuplicates, mergeDuplicate, rejectDuplicate, swapDuplicate,
    openSaleModal, editSale, deleteSale, fulfillPresale, _doFulfill,
    loadEbaySyncStatus, saveEbaySyncSettings, jumpToSetting,
    openReviewQueue, resolveReview, dismissShippedReviews, _reviewUnitsChanged,
    loadPreorders, openPreorderModal, duplicatePreorder, deletePreorder, markPreorderArrived,
    openPasteEmailModal, _extractPastedEmail,
    openScanEmailsModal, _runEmailScan, _showScanResults, _scanToggleAll, _importScannedPreorders,
    loadExpenses, openExpenseModal, _submitExpense, deleteExpense,
    loadReports, summaryPrevMonth, summaryNextMonth,
    openProductPerformance, setPerfRange,
    loadProductCache, addCachedProduct, deleteCachedProduct, runKmartCatalogSync,
    openTool, closeUtil, checkKmartStock,
    _renderEbayTierStatus, checkEmails, checkEmailsToday, checkEmailsSince, toggleSelectAllOrders, loadSavedTheme,
    loadPresales, openPresellModal, setPresaleFilter, searchPresales, _presellCalc, setPresaleStatus, deletePresale,
    copyPresalesForDiscord, resolvePresaleDupe,
    markPresaleArrived, _doPresaleArrived, setExpectedArrival, _presellFeesEdited,
    toggleBundlePick, clearBundlePick, openBundleModal, _bundleCalc, _bundleFeesEdited,
    loadBotIncome, openBotIncomeModal, toggleBotPaid, deleteBotIncome,
    openBotPasteModal, previewBotPaste, importBotPaste, removeBotPasteJob,
    runFetcher, commitFetched, _onFetchSelect, _fetchSelectAll, _fetchSelectNew, saveConfig, saveMerchants, saveMoneyPrefs,
    addImapAccount, removeImapAccount,
    loadEbaySettings, saveEbaySettings, connectEbay, syncEbay, disconnectEbay,
    openPresaleEditModal, _presaleEditCalc, _savePresaleEdit, addReviewPick, _reviewPickLabel,
    setReviewView, showAllReviews, _thumbFallback, spreadBar, commitChip,
    openEbayResearch, runEbayResearch, closeEbayResearch, _researchTab, _toggleResearchIntl, testEbayConnection,
    calcFeeTool, _feeCalcInput,
    _ebayEnvChange, _copyEbayCallback,
    closeModal, debounce,
    openOnboarding, onboardingNext, onboardingBack, onboardingConnect, onboardingFinish, onboardingSkip, _wizTaxLabel,
    loadDemoFromSettings, clearDemoData,
    loadListings, setListingFilter, openListingModal, saveListingDraft, publishListing, bulkPublishDrafts,
    endListing, deleteListing, generateListingDescription, addAspectRow, _applyListingTemplate,
    _lstCatInput, _pickCategory, _lstFilesSelected, saveAnthropicSettings,
    connectEbGames, refreshEbGamesStatus, saveEbGamesBackground, syncEbGames, markOrderArrived,
    openPreorderPaymentModal, deletePreorderPayment, _payFill, _payCalc, _onFeesEdited, _onFeeDiscountChange,
    loadSubscriptions, openSubscriptionModal, advanceSubscription, deleteSubscription,
    saveDiscordSettings, testDiscord, runRemindersNow, refreshDiscordStatus,
    listFromInventory, checkListingPrice, openEbayResearchQuery, _pickInventoryForListing,
    loadTracking, setTrackingFilter, checkTracking, _toggleTrackingEvents,
    _trackingToggle, _invMargin, _saleItemChange, _saleModeChange, _presalePreorderChange, _saleProfit, _preorderCalc,
    _addSaleRow, _removeSaleRow, _saleRowChange, _saleTotalProfit,
  };
})();
