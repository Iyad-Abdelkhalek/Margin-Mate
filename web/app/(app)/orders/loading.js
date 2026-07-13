export default function Loading() {
  return (
    <>
      <div className="sk sk-eyebrow" />
      <div className="sk sk-title" />
      <div className="filters">
        {[90, 130, 110, 96, 104].map((w, i) => (
          <div className="sk" key={i} style={{ width: w, height: 34, borderRadius: 999 }} />
        ))}
      </div>
      <div className="card">
        {Array.from({ length: 8 }).map((_, i) => <div className="sk sk-row" key={i} />)}
      </div>
    </>
  );
}
