export default function StatusPill({ status }) {
  const s = (status || "").toLowerCase();
  return <span className={`pill ${s}`}>{status || "unknown"}</span>;
}
