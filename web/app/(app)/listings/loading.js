export default function Loading() {
  return (
    <>
      <div className="sk sk-eyebrow" />
      <div className="sk sk-title" />
      <div className="filters">
        {[70, 110, 90, 88].map((w, i) => (
          <div className="sk" key={i} style={{ width: w, height: 34, borderRadius: 999 }} />
        ))}
      </div>
      <div className="card">
        {Array.from({ length: 6 }).map((_, i) => <div className="sk sk-row" key={i} />)}
      </div>
    </>
  );
}
