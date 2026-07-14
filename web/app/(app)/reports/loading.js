export default function Loading() {
  return (
    <>
      <div className="sk sk-eyebrow" />
      <div className="sk sk-title" />
      <div className="filters">
        {[90, 90, 90].map((w, i) => (
          <div className="sk" key={i} style={{ width: w, height: 34, borderRadius: 999 }} />
        ))}
      </div>
      <div className="kpis">
        <div className="sk sk-kpi" /><div className="sk sk-kpi" /><div className="sk sk-kpi" /><div className="sk sk-kpi" />
      </div>
      <div className="sk sk-block" />
    </>
  );
}
