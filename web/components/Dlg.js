"use client";
/* Native <dialog> modal. showModal() renders in the browser's top layer, which is
   immune to ancestor transform animations (our staggered fadeUp reveal turned any
   position:fixed fallback into a mispositioned mess). Esc + backdrop-click close. */
import { useRef } from "react";

export default function Dlg({ label, title, ghost = false, children }) {
  const ref = useRef(null);
  return (
    <>
      <button type="button" className={`btn ${ghost ? "btn-ghost" : "btn-primary"}`}
              onClick={() => ref.current?.showModal()}>
        {label}
      </button>
      <dialog ref={ref} className="dlg-modal"
              onClick={(e) => { if (e.target === ref.current) ref.current.close(); }}
              onSubmit={(e) => {
                // Server-action redirects re-render without unmounting us, so close
                // (and reset after React has captured the FormData).
                const form = e.target;
                ref.current?.close();
                setTimeout(() => form.reset?.(), 0);
              }}>
        <div className="dlg-card">
          <div className="dlg-head">
            <div className="dlg-title">{title}</div>
            <button type="button" className="dlg-x" aria-label="Close"
                    onClick={() => ref.current?.close()}>✕</button>
          </div>
          {children}
        </div>
      </dialog>
    </>
  );
}
