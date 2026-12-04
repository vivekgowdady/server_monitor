/** AI review (admin): a Gemini-written health summary of the whole fleet, as in the legacy app. */
import { useEffect, useState } from "react";
import Icon from "../components/Icon";
import { api } from "../lib/api";
import "../styles/terminal.css";

type Snapshot = { servers: number; online: number; offline: number; incidents: number; checks_down: number; feeds_stopped: number };
type Status = { configured: boolean; model: string; snapshot: Snapshot };
type Out = { text: string; model: string; generated_at: string; snapshot: Snapshot };

/** Tiny markdown → React (headings, bold, inline code, bullets, rules). Text is never injected as HTML. */
function inline(s: string, key: string) {
  return s.split(/(\*\*[^*]+\*\*|`[^`]+`)/g).map((part, i) =>
    part.startsWith("**") && part.endsWith("**") ? <strong key={`${key}-${i}`}>{part.slice(2, -2)}</strong>
      : part.startsWith("`") && part.endsWith("`") ? <code key={`${key}-${i}`}>{part.slice(1, -1)}</code> : part);
}

export function Markdown({ text }: { text: string }) {
  const out: JSX.Element[] = [];
  let list: { ordered: boolean; items: string[] } | null = null;
  const flush = () => {
    if (!list) return;
    const items = list.items.map((it, i) => <li key={i}>{inline(it, `li${out.length}-${i}`)}</li>);
    out.push(list.ordered ? <ol key={out.length}>{items}</ol> : <ul key={out.length}>{items}</ul>);
    list = null;
  };
  for (const raw of text.split("\n")) {
    const line = raw.trimEnd();
    const bullet = /^\s*[-*•]\s+(.*)$/.exec(line), num = /^\s*\d+[.)]\s+(.*)$/.exec(line);
    if (bullet || num) {
      const ordered = !bullet;
      if (!list || list.ordered !== ordered) { flush(); list = { ordered, items: [] }; }
      list.items.push((bullet ?? num)![1]);
      continue;
    }
    flush();
    const h = /^(#{1,3})\s+(.*)$/.exec(line);
    if (h) out.push(h[1].length === 3 ? <h3 key={out.length}>{inline(h[2], `h${out.length}`)}</h3> : <h2 key={out.length}>{inline(h[2], `h${out.length}`)}</h2>);
    else if (/^-{3,}$/.test(line)) out.push(<hr key={out.length} />);
    else if (line.trim()) out.push(<p key={out.length}>{inline(line, `p${out.length}`)}</p>);
  }
  flush();
  return <>{out}</>;
}

export default function Review() {
  const [st, setSt] = useState<Status | null>(null);
  const [out, setOut] = useState<Out | null>(null);
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);
  const [copied, setCopied] = useState(false);
  useEffect(() => { api<Status>("/review").then(setSt).catch((e) => setErr(e.message)); }, []);

  async function run() {
    setBusy(true); setErr("");
    try { const r = await api<Out>("/review/run", { method: "POST" }); setOut(r); setSt((s) => s && { ...s, snapshot: r.snapshot }); }
    catch (e) { setErr(e instanceof Error ? e.message : "Review failed"); }
    finally { setBusy(false); }
  }
  async function copy() {
    if (!out) return;
    try { await navigator.clipboard.writeText(out.text); setCopied(true); setTimeout(() => setCopied(false), 1500); } catch { /* clipboard blocked */ }
  }
  const s = st?.snapshot;
  return (
    <>
      <div className="page-header">
        <div><h1>AI Infrastructure Review</h1><p>Live data from every server, incident, check and feed, summarised by {st?.model ?? "Gemini"}</p></div>
        <button className="btn btn-primary" disabled={busy || st?.configured === false} onClick={run}>
          {busy ? "Running…" : <><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5"><polygon points="5 3 19 12 5 21 5 3" /></svg> Run Review</>}
        </button>
      </div>

      <div className="kpi-grid">
        <div className="kpi k-ocean"><div className="kpi-top"><span className="kpi-label">Servers</span><span className="kpi-icon"><Icon name="servers" /></span></div>
          <div className="kpi-value">{s?.servers ?? "—"}</div><div className="kpi-sub">registered</div></div>
        <div className="kpi k-mint"><div className="kpi-top"><span className="kpi-label">Online</span><span className="kpi-icon"><Icon name="home" /></span></div>
          <div className="kpi-value">{s?.online ?? "—"}</div><div className="kpi-sub">reporting now</div></div>
        <div className="kpi k-red"><div className="kpi-top"><span className="kpi-label">Offline</span><span className="kpi-icon"><Icon name="incident" /></span></div>
          <div className="kpi-value">{s?.offline ?? "—"}</div><div className="kpi-sub">not reporting</div></div>
        <div className="kpi k-sunset"><div className="kpi-top"><span className="kpi-label">Open incidents</span><span className="kpi-icon"><Icon name="bell" /></span></div>
          <div className="kpi-value">{s?.incidents ?? "—"}</div><div className="kpi-sub">not resolved</div></div>
        <div className="kpi k-violet"><div className="kpi-top"><span className="kpi-label">Checks down</span><span className="kpi-icon"><Icon name="lock" /></span></div>
          <div className="kpi-value">{s?.checks_down ?? "—"}</div><div className="kpi-sub">endpoint checks</div></div>
        <div className="kpi k-pink"><div className="kpi-top"><span className="kpi-label">Feeds stopped</span><span className="kpi-icon"><Icon name="database" /></span></div>
          <div className="kpi-value">{s?.feeds_stopped ?? "—"}</div><div className="kpi-sub">DB Monitor</div></div>
      </div>

      {busy && (
        <div style={{ display: "flex", alignItems: "center", gap: 10, padding: "12px 16px", background: "var(--accent-soft)", borderRadius: 12, marginBottom: 16, fontSize: 13, fontWeight: 600 }}>
          <span className="pulse" /> Collecting data and asking the model… this takes up to a minute.
        </div>)}
      {err && <div className="flash-messages"><div className="flash danger">{err}</div></div>}

      <div className="panel" style={{ minHeight: 320 }}>
        {!out ? (
          <div style={{ display: "flex", flexDirection: "column", alignItems: "center", justifyContent: "center", padding: "60px 20px", gap: 16, color: "var(--text-muted)" }}>
            <span className="kpi-icon" style={{ width: 64, height: 64, borderRadius: 20, background: "var(--g-violet)", color: "#fff", display: "flex", alignItems: "center", justifyContent: "center" }}>
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" style={{ width: 30, height: 30 }}><path d="M12 3l1.9 5.1L19 10l-5.1 1.9L12 17l-1.9-5.1L5 10l5.1-1.9z" /><path d="M19 15l.9 2.1L22 18l-2.1.9L19 21l-.9-2.1L16 18l2.1-.9z" /></svg>
            </span>
            <div style={{ textAlign: "center" }}>
              <div style={{ fontFamily: "var(--font-head)", fontSize: 18, fontWeight: 700, marginBottom: 6, color: "var(--text)" }}>
                {st?.configured === false ? "AI review isn't set up" : "Ready to analyse"}</div>
              <div style={{ fontSize: 13 }}>{st?.configured === false
                ? <>Add <code>GEMINI_API_KEY</code> to the server's <code>.env</code> (a free key from Google AI Studio) and restart.</>
                : <>Click <strong>Run Review</strong> to pull live data and generate a health summary.<br />Server names, metrics and incident titles are sent to Google Gemini; log messages and settings are not.</>}</div>
            </div>
          </div>
        ) : (
          <>
            <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", marginBottom: 16, flexWrap: "wrap", gap: 8 }}>
              <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                <span className="panel-title">AI health summary</span>
                <span style={{ fontSize: 11, color: "var(--text-muted)" }}>{new Date(out.generated_at).toLocaleString()} · {out.model}</span>
              </div>
              <div style={{ display: "flex", gap: 8 }}>
                <button className="btn btn-ghost btn-sm" onClick={copy}>{copied ? "Copied" : "Copy"}</button>
                <button className="btn btn-ghost btn-sm" disabled={busy} onClick={run}>↻ Re-run</button>
              </div>
            </div>
            <div className="md-output"><Markdown text={out.text} /></div>
          </>
        )}
      </div>
    </>
  );
}
