"use client";
/* eBay AU fee calculator — the exact fee model from the desktop app:
   Pro plan FVF 13.4% to $4k then 2.4%, capped at $440; +5.5% below-standard,
   +3% international, +10% GST on fees unless ABN-exempt. */
import { useState } from "react";

function calcFees({ salePrice = 0, postage = 0, plan, belowStandard, intl, abnExempt }) {
  const total = (Number(salePrice) || 0) + (Number(postage) || 0);
  let fvf1 = 0, fvf2 = 0, fvf = 0, fvfCapped = false;
  if (plan === "pro" && total > 0) {
    fvf1 = Math.min(total, 4000) * 0.134;
    fvf2 = Math.max(0, total - 4000) * 0.024;
    fvf = fvf1 + fvf2;
    if (fvf > 440) { fvf = 440; fvfCapped = true; }
  }
  const penalty = belowStandard ? total * 0.055 : 0;
  const intlFee = intl ? total * 0.03 : 0;
  const gst = abnExempt ? 0 : (fvf + penalty + intlFee) * 0.10;
  const totalFees = fvf + penalty + intlFee + gst;
  return { total, fvf1, fvf2, fvf, fvfCapped, penalty, intlFee, gst, totalFees, takeHome: total - totalFees };
}

const $ = (v) => `$${v.toLocaleString("en-AU", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;

export default function FeeCalc() {
  const [price, setPrice] = useState("");
  const [postage, setPostage] = useState("");
  const [cost, setCost] = useState("");
  const [plan, setPlan] = useState("pro");
  const [intl, setIntl] = useState(false);
  const [below, setBelow] = useState(false);
  const [abn, setAbn] = useState(false);

  const p = Number(price) || 0;
  const f = calcFees({ salePrice: p, postage: Number(postage) || 0, plan, belowStandard: below, intl, abnExempt: abn });
  const c = Number(cost) || 0;
  const net = f.takeHome - c;

  return (
    <div className="detail-grid">
      <div className="card">
        <div className="card-title">Sale details</div>
        <div className="form-grid">
          <label className="field"><span>Sale price (AUD)</span>
            <input className="input" type="number" step="0.01" min="0" value={price}
                   onChange={(e) => setPrice(e.target.value)} placeholder="0.00" autoFocus /></label>
          <label className="field"><span>Postage charged to buyer</span>
            <input className="input" type="number" step="0.01" min="0" value={postage}
                   onChange={(e) => setPostage(e.target.value)} placeholder="0.00" /></label>
          <label className="field"><span>Your cost price (optional)</span>
            <input className="input" type="number" step="0.01" min="0" value={cost}
                   onChange={(e) => setCost(e.target.value)} placeholder="0.00" /></label>
          <label className="field"><span>Plan</span>
            <select className="select" value={plan} onChange={(e) => setPlan(e.target.value)}>
              <option value="free">Free Selling (0% transaction fee)</option>
              <option value="pro">Pro Plan (13.4% / 2.4%)</option>
            </select></label>
        </div>
        <div style={{ display: "flex", flexDirection: "column", gap: 8, marginTop: 16, fontSize: "0.88rem" }}>
          <label><input type="checkbox" checked={intl} onChange={(e) => setIntl(e.target.checked)} /> International sale (+3% fee)</label>
          <label><input type="checkbox" checked={below} onChange={(e) => setBelow(e.target.checked)} /> Below Standard seller (+5.5% penalty)</label>
          <label><input type="checkbox" checked={abn} onChange={(e) => setAbn(e.target.checked)} /> ABN registered (GST exempt)</label>
        </div>
      </div>

      <div className="card">
        <div className="card-title">Your take-home</div>
        {p <= 0 ? (
          <div className="empty">Enter a sale price to see the itemised fee breakdown.</div>
        ) : (
          <>
            <div className="pl-row"><span>Total transaction value</span><b>{$(f.total)}</b></div>
            {plan === "pro" ? (
              f.fvfCapped
                ? <div className="pl-row pl-neg"><span>Final value fee (capped at $440)</span><b>−{$(f.fvf)}</b></div>
                : <>
                    <div className="pl-row pl-neg"><span>Final value fee (13.4%)</span><b>−{$(f.fvf1)}</b></div>
                    {f.fvf2 > 0 && <div className="pl-row pl-neg"><span>FVF tier 2 (2.4%)</span><b>−{$(f.fvf2)}</b></div>}
                  </>
            ) : (
              <div className="pl-row"><span>Transaction fee (Free plan)</span><b>{$(0)}</b></div>
            )}
            {f.penalty > 0 && <div className="pl-row pl-neg"><span>Below Standard penalty (5.5%)</span><b>−{$(f.penalty)}</b></div>}
            {f.intlFee > 0 && <div className="pl-row pl-neg"><span>International fee (3%)</span><b>−{$(f.intlFee)}</b></div>}
            {f.gst > 0 && <div className="pl-row pl-neg"><span>GST on fees (10%)</span><b>−{$(f.gst)}</b></div>}
            <div className="pl-row"><span>Total fees</span><b style={{ color: "var(--neg)" }}>−{$(f.totalFees)}</b></div>
            <div className="pl-row total"><span>Take-home</span><b>{$(f.takeHome)}</b></div>
            {c > 0 && (
              <div className="pl-row total" style={{ marginTop: 0 }}>
                <span>Net profit after your {$(c)} cost</span>
                <b style={{ color: net >= 0 ? "var(--pos)" : "var(--neg)" }}>{net >= 0 ? "+" : "−"}{$(Math.abs(net))}</b>
              </div>
            )}
          </>
        )}
      </div>
    </div>
  );
}
