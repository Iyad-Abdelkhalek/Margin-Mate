"use client";

export default function Error({ error, reset }) {
  return (
    <div className="card" style={{ padding: 36, maxWidth: 560 }}>
      <div className="eyebrow">Something went wrong</div>
      <h2 style={{ marginBottom: 10 }}>{error?.message || "Unexpected error"}</h2>
      <p style={{ marginBottom: 20, fontSize: "0.9rem" }}>
        Nothing was lost — go back or try again.
      </p>
      <button className="btn btn-primary" onClick={() => reset()}>Try again</button>
    </div>
  );
}
