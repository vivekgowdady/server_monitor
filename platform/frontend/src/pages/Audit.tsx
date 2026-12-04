/** Insights → Audit log: who signed in (or failed to), changed, exported or ran something. Admins, auditors, security analysts. */
import { useCallback, useEffect, useState } from "react";
import { api } from "../lib/api";
import { fmtAgo, fmtDateTime } from "../lib/format";

type Ev = { id: number; at: string; actor_id: number | null; actor: string; ip: string; action: string; target: string;
  result: "ok" | "failed" | "denied"; detail: Record<string, unknown> };
type Out = { events: Ev[]; next_before_id: number | null; retention_days: number };

const KINDS: [string, string][] = [["", "Everything"], ["auth.", "Sign-ins"], ["user.", "Users"], ["session.", "Sessions"],
  ["settings.", "Policies"], ["audit.", "Exports"], ["api.", "Other changes"]];
const RESULTS: [string, string][] = [["", "Any result"], ["ok", "OK"], ["failed", "Failed"], ["denied", "Denied"]];
const DAYS: [number, string][] = [[1, "24 h"], [7, "7 days"], [30, "30 days"], [180, "180 days"], [0, "All"]];
const BADGE = { ok: "badge-online", failed: "badge-offline", denied: "badge-warning" } as const;

const LABEL: Record<string, string> = {
  "auth.login": "Sign-in", "auth.logout": "Sign-out", "auth.2fa": "2-step code", "auth.password_reset": "Password reset by email",
  "user.create": "User created", "user.update": "User changed", "user.delete": "User deleted", "user.2fa_reset": "2FA reset by admin",
  "user.2fa_enabled": "2FA turned on", "user.2fa_disabled": "2FA turned off", "user.password_changed": "Password changed",
  "user.recovery_codes": "New recovery codes", "session.revoke": "Session signed out", "session.revoke_others": "Signed out other devices",
  "session.sign_out_user": "User signed out everywhere", "settings.security_policies": "Security policies changed",
  "audit.export": "Audit log exported", "security.files_ack": "File changes acknowledged",
  "security.files_rebaseline": "File baseline reset", "user.phone": "Phone number changed",
};
const label = (a: string) => LABEL[a] ?? (a.startsWith("api.") ? `${a.slice(4).toUpperCase()} request` : a);

function Detail({ d }: { d: Record<string, unknown> }) {
  const changes = d.changes as Record<string, [unknown, unknown]> | undefined;
  const rest = Object.entries(d).filter(([k]) => k !== "changes");
  const show = (v: unknown) => (v == null || v === "" ? "—" : typeof v === "object" ? JSON.stringify(v) : String(v));
  return (
    <div style={{ fontSize: 12 }}>
      {changes && Object.entries(changes).map(([k, [a, b]]) => (
        <div key={k}><b>{k}</b>: <span className="text-muted" style={{ textDecoration: "line-through" }}>{show(a)}</span> → {show(b)}</div>))}
      {rest.map(([k, v]) => <div key={k} className="text-muted">{k}: {show(v)}</div>)}
    </div>
  );
}

export default function Audit() {
  const [f, setF] = useState({ q: "", action: "", result: "", days: 30 });
  const [rows, setRows] = useState<Ev[]>([]);
  const [next, setNext] = useState<number | null>(null);
  const [keep, setKeep] = useState(180);
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);
  const qs = `q=${encodeURIComponent(f.q)}&action=${encodeURIComponent(f.action)}&result=${f.result}&days=${f.days}`;

  const load = useCallback(async (before?: number) => {
    setBusy(true); setErr("");
    try {
      const d = await api<Out>(`/audit?${qs}&limit=100${before ? `&before_id=${before}` : ""}`);
      setRows((r) => (before ? [...r, ...d.events] : d.events)); setNext(d.next_before_id); setKeep(d.retention_days);
    } catch (e) { setErr(e instanceof Error ? e.message : "Could not load"); } finally { setBusy(false); }
  }, [qs]);
  useEffect(() => { const t = setTimeout(() => load(), 250); return () => clearTimeout(t); }, [load]);

  const failed = rows.filter((r) => r.action.startsWith("auth.") && r.result !== "ok").length;
  return (
    <>
      <div className="page-header">
        <div><h1>Audit log</h1><p>Sign-ins, changes, exports and sign-outs. Append-only, kept at least {keep} days.</p></div>
        <a className="btn btn-primary" href={`/api/audit/export?${qs}`} download>Export CSV</a>
      </div>
      {err && <div className="flash-messages"><div className="flash danger">{err}</div></div>}
      <div className="panel">
        <div style={{ display: "flex", gap: 12, flexWrap: "wrap", alignItems: "center", marginBottom: 12 }}>
          <div className="filter-chips">
            {KINDS.map(([k, l]) => <button key={k} type="button" className={`fchip${f.action === k ? " active" : ""}`} onClick={() => setF({ ...f, action: k })}>{l}</button>)}
          </div>
          <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center", marginLeft: "auto" }}>
            <input type="search" placeholder="User, IP or target…" aria-label="Search" value={f.q} onChange={(e) => setF({ ...f, q: e.target.value })} style={{ maxWidth: 220 }} />
            <select aria-label="Result" value={f.result} onChange={(e) => setF({ ...f, result: e.target.value })}>
              {RESULTS.map(([k, l]) => <option key={k} value={k}>{l}</option>)}</select>
            <select aria-label="Period" value={f.days} onChange={(e) => setF({ ...f, days: Number(e.target.value) })}>
              {DAYS.map(([k, l]) => <option key={k} value={k}>{l}</option>)}</select>
          </div>
        </div>
        {failed > 0 && <p className="field-hint" style={{ marginTop: 0 }}><b style={{ color: "var(--red)" }}>{failed}</b> failed or blocked sign-in attempt(s) in this view.</p>}
        {rows.length === 0 ? <div className="empty-chart" style={{ minHeight: 120 }}><b>{busy ? "Loading…" : "Nothing recorded"}</b>{!busy && "Try a longer period or clear the filters."}</div> : (
          <div className="table-wrap"><table>
            <thead><tr><th>When</th><th>Who</th><th>What</th><th className="hide-mobile">Target</th><th>Result</th><th className="hide-mobile">Details</th></tr></thead>
            <tbody>{rows.map((e) => (
              <tr key={e.id}>
                <td style={{ whiteSpace: "nowrap" }} title={fmtDateTime(e.at)}>{fmtAgo(e.at)}<div className="text-muted" style={{ fontSize: 11 }}>{fmtDateTime(e.at)}</div></td>
                <td style={{ whiteSpace: "nowrap" }}><b>{e.actor || "—"}</b><div className="mono text-muted" style={{ fontSize: 11 }}>{e.ip}</div></td>
                <td>{label(e.action)}</td>
                <td className="hide-mobile mono" style={{ fontSize: 12, wordBreak: "break-all" }}>{e.target}</td>
                <td><span className={`badge ${BADGE[e.result] ?? "badge-info"}`}>{e.result}</span></td>
                <td className="hide-mobile"><Detail d={e.detail} /></td>
              </tr>))}</tbody>
          </table></div>)}
        {next && <div className="panel-actions" style={{ justifyContent: "center" }}>
          <button className="btn btn-ghost" disabled={busy} onClick={() => load(next)}>{busy ? "Loading…" : "Load older"}</button></div>}
      </div>
    </>
  );
}
