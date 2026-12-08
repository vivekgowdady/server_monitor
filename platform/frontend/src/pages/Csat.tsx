/** Public page (no login): a requester rates how their resolved ticket was handled, from the link in the email. */
import { useEffect, useState, type FormEvent } from "react";
import { useParams } from "react-router-dom";
import { api } from "../lib/api";

const WORDS = ["", "Very poor", "Poor", "OK", "Good", "Excellent"];

export default function Csat() {
  const { token = "" } = useParams();
  const [app, setApp] = useState("InfraPulse");
  const [t, setT] = useState<{ id: number; title: string; score: number | null; comment: string } | null>(null);
  const [score, setScore] = useState(0);
  const [comment, setComment] = useState("");
  const [error, setError] = useState("");
  const [done, setDone] = useState(false);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    api<{ app_name: string }>("/auth/options").then((o) => setApp(o.app_name)).catch(() => undefined);
    api<{ id: number; title: string; score: number | null; comment: string }>(`/tickets/csat/${encodeURIComponent(token)}`)
      .then((x) => { setT(x); setScore(x.score ?? 0); setComment(x.comment); })
      .catch((e) => setError(e.message));
  }, [token]);

  async function submit(e: FormEvent) {
    e.preventDefault();
    setBusy(true); setError("");
    try { await api(`/tickets/csat/${encodeURIComponent(token)}`, { method: "POST", body: { score, comment } }); setDone(true); }
    catch (ex) { setError(ex instanceof Error ? ex.message : "Could not save your rating"); }
    finally { setBusy(false); }
  }

  return (
    <div style={{ minHeight: "calc(100 * var(--vh))", background: "var(--bg)", padding: "32px 16px" }}>
      <div style={{ maxWidth: 560, margin: "0 auto" }}>
        <div style={{ display: "flex", alignItems: "center", gap: 10, marginBottom: 18 }}>
          <img src="/logo.png" alt="" style={{ width: 34, height: 34 }} />
          <b style={{ fontFamily: "var(--font-head)", fontSize: 18 }}>{app}</b>
        </div>
        <div className="panel">
          {error && !t ? <div className="empty-chart" style={{ minHeight: 140 }}><b>Link not valid</b><span>{error}</span></div>
            : !t ? <div className="text-muted">Loading…</div>
            : done ? (
              <div className="empty-chart" style={{ minHeight: 160 }}><b>Thank you!</b>
                <span>Your rating for ticket #{t.id} was saved. It helps the team improve.</span></div>
            ) : (
              <form onSubmit={submit}>
                <h1 style={{ fontSize: 22, margin: "0 0 6px" }}>How did we do?</h1>
                <p className="text-muted" style={{ margin: 0 }}>Ticket #{t.id}: {t.title}</p>
                <div className="stars" role="radiogroup" aria-label="Rating">
                  {[1, 2, 3, 4, 5].map((s) => (
                    <button key={s} type="button" role="radio" aria-checked={score === s} aria-label={`${s} – ${WORDS[s]}`}
                            className={s <= score ? "on" : ""} onClick={() => setScore(s)}>★</button>))}
                </div>
                <div style={{ textAlign: "center", minHeight: 20, marginBottom: 12, fontWeight: 600 }}>{WORDS[score]}</div>
                <div className="form-group"><label htmlFor="c-comment">Anything to add? (optional)</label>
                  <textarea id="c-comment" rows={3} maxLength={2000} value={comment} onChange={(e) => setComment(e.target.value)} /></div>
                {t.score != null && <div className="field-hint" style={{ marginBottom: 10 }}>You rated this before; sending again updates your rating.</div>}
                {error && <div className="flash danger" style={{ marginBottom: 10 }}>{error}</div>}
                <button type="submit" className="btn btn-primary" disabled={!score || busy} style={{ width: "100%" }}>{busy ? "Sending…" : "Send rating"}</button>
              </form>
            )}
        </div>
      </div>
    </div>
  );
}
