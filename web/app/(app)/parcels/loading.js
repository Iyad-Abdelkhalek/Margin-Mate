export default function Loading() {
  return (
    <>
      <div className="sk sk-eyebrow" />
      <div className="sk sk-title" />
      <div className="kpis">
        <div className="sk sk-kpi" /><div className="sk sk-kpi" /><div className="sk sk-kpi" /><div className="sk sk-kpi" />
      </div>
      <div className="card">
        {Array.from({ length: 7 }).map((_, i) => <div className="sk sk-row" key={i} />)}
      </div>
    </>
  );
}
