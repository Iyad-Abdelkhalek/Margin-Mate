import { getSold } from "../../../lib/api";

export const dynamic = "force-dynamic";
export const metadata = { title: "Sold Comps" };

function money(v) {
  return v == null ? "—" : `$${Number(v).toFixed(2)}`;
}

function Kpi({ val, lbl, cls = "" }) {
  return (
    <div className={`kpi ${cls}`}>
      <div className="kpi-val">{val}</div>
      <div className="kpi-lbl">{lbl}</div>
    </div>
  );
}

export default async function Research({ searchParams }) {
  const q = (searchParams?.q || "").trim();
  const res = q ? await getSold(q) : null;

  return (
    <>
      <div className="page-head">
        <div className="eyebrow">Market research</div>
        <h1 className="page-title">Sold comps</h1>
      </div>

      <form method="get" action="/research" className="search-form">
        <input className="search-input" name="q" defaultValue={q}
               placeholder="e.g. Pokemon Mega Evolution Booster Bundle" autoComplete="off" />
        <button className="chip on" type="submit">Check sold prices</button>
      </form>

      {!q && (
        <div className="empty" style={{ padding: "48px 0" }}>
          <strong>What did it actually sell for?</strong>
          Search any product to see real eBay sold prices — average, median and range in seconds.
        </div>
      )}

      {q && res.error && <div className="banner">{res.error}</div>}

      {q && res.data && (
        <>
          <div className="kpis">
            <Kpi val={res.data.summary.count} lbl="Sold (stats)" />
            <Kpi val={money(res.data.summary.avg)} lbl="Average" cls="good" />
            <Kpi val={money(res.data.summary.median)} lbl="Median" />
            <Kpi val={`${money(res.data.summary.min)}–${money(res.data.summary.max)}`} lbl="Range" />
          </div>
          {res.data.summary.excluded > 0 && (
            <p className="note" style={{ marginTop: -14, marginBottom: 20 }}>
              {res.data.summary.excluded} outlier{res.data.summary.excluded !== 1 ? "s" : ""}{" "}
              (multi-packs / cases / far-from-median) excluded from these stats — shown dimmed below.
            </p>
          )}
          <div className="section-title">
            Recent sold <span className="count">{res.data.items.length}</span>
          </div>
          {res.data.items.length === 0 ? (
            <div className="card"><div className="empty">No sold listings found for that search.</div></div>
          ) : (
            <div className="card">
              {res.data.items.map((it, i) => (
                <div className={`row${it.outlier ? " row-outlier" : ""}`} key={i}>
                  <div className="row-amt">{money(it.price)}</div>
                  <div>
                    <div className="row-item">
                      {it.url ? <a href={it.url} target="_blank" rel="noreferrer">{it.title}</a> : it.title}
                      {it.outlier && <span className="outlier-tag">outlier</span>}
                    </div>
                    <div className="row-sub">{it.condition || "—"}</div>
                  </div>
                  <div className="row-order">{it.sold_date || ""}</div>
                </div>
              ))}
            </div>
          )}
        </>
      )}
    </>
  );
}
