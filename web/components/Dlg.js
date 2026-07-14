/* CSS-only modal: <details> whose open summary becomes the full-screen overlay,
   so clicking outside closes it — no client JS shipped. */
export default function Dlg({ label, title, ghost = false, children }) {
  return (
    <details className="dlg">
      <summary className={`btn ${ghost ? "btn-ghost" : "btn-primary"}`} data-label={label}>
        <span className="dlg-summary-lbl">{label}</span>
      </summary>
      <div className="dlg-panel">
        <div className="dlg-title">{title}</div>
        {children}
      </div>
    </details>
  );
}
