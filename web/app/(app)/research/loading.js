export default function Loading() {
  return (
    <>
      <div className="page-head">
        <div className="eyebrow">Market research</div>
        <h1 className="page-title">Sold comps</h1>
      </div>
      <div className="sk" style={{ maxWidth: 620, height: 48 }} />
      <div className="sk-note">Checking live eBay sold prices — usually a few seconds…</div>
      <div className="kpis" style={{ marginTop: 26 }}>
        <div className="sk sk-kpi" /><div className="sk sk-kpi" /><div className="sk sk-kpi" /><div className="sk sk-kpi" />
      </div>
      <div className="card">
        {Array.from({ length: 5 }).map((_, i) => <div className="sk sk-row" key={i} />)}
      </div>
    </>
  );
}
