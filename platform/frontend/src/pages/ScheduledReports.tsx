/** Insights → Scheduled reports (admins): a summary emailed daily, weekly or monthly, with a CSV. */
import { useCallback, useEffect, useState, type FormEvent } from "react";
import { Link } from "react-router-dom";
import { api } from "../lib/api";
import { fmtAgo, fmtDateTime } from "../lib/format";

type Sched = { id: number; name: string; enabled: boolean; frequency: "daily" | "weekly" | "monthly"; hour: number; weekday: number; monthday: number;
  timezone: string; recipients: string[]; table_names: string[]; sections: string[]; attach_csv: boolean; next_run_at: string | null;
  last_sent_at: string | null; last_status: string; last_error: string };
type Out = { schedules: Sched[]; sections: { id: string; label: string }[] };
type Server = { table_name: string; system_name: string; location: string };
type Form = Omit<Sched, "id" | "next_run_at" | "last_sent_at" | "last_status" | "last_error" | "recipients"> & { id?: number; recipients: string };

const DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"];
const pad = (n: number) => String(n).padStart(2, "0");
const when = (s: Pick<Sched, "frequency" | "hour" | "weekday" | "monthday">) =>
  `${s.frequency === "daily" ? "Every day" : s.frequency === "weekly" ? `Every ${DAYS[s.weekday]}` : `Monthly on day ${s.monthday}`} at ${pad(s.hour)}:00`;
const EMPTY: Form = { name: "", enabled: true, frequency: "weekly", hour: 8, weekday: 0, monthday: 1, timezone: "Asia/Kolkata", recipients: "",
  table_names: [], sections: ["summary", "servers", "incidents", "alerts"], attach_csv: true };

function ScheduleModal({ init, sections, servers, onClose, onSaved }: { init: Form; sections: Out["sections"]; servers: Server[]; onClose: () => void; onSaved: (m: string) => void }) {
  const [f, setF] = useState(init);
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);
  const [q, setQ] = useState("");
  const toggle = (list: string[], v: string) => (list.includes(v) ? list.filter((x) => x !== v) : [...list, v]);
  async function submit(e: FormEvent) {
    e.preventDefault(); setBusy(true); setErr("");
    try {
      const body = { ...f, recipients: f.recipients.split(/[,;\s]+/).filter(Boolean) };
      await api(f.id ? `/report-schedules/${f.id}` : "/report-schedules", { method: f.id ? "PUT" : "POST", body });
      onSaved(`"${f.name}" saved.`);
    } catch (ex) { setErr(ex instanceof Error ? ex.message : "Could not save"); } finally { setBusy(false); }
  }
  const shown = servers.filter((s) => `${s.system_name} ${s.location}`.toLowerCase().includes(q.toLowerCase()));
  return (
    <div className="modal-backdrop open" onMouseDown={(e) => { if (e.target === e.currentTarget) onClose(); }}>
      <form className="modal" onSubmit={submit} style={{ width: 640, maxWidth: "calc(100 * var(--vw) - 32px)", maxHeight: "calc(100 * var(--vh) - 48px)", overflowY: "auto" }}>
        <div className="modal-title">{f.id ? `Edit ${init.name}` : "New scheduled report"}</div>
        <div className="form-group"><label htmlFor="r-name">Name</label><input id="r-name" required maxLength={120} value={f.name} placeholder="Weekly infrastructure summary" onChange={(e) => setF({ ...f, name: e.target.value })} /></div>
        <div className="grid-2">
          <div className="form-group"><label htmlFor="r-freq">Send</label>
            <select id="r-freq" value={f.frequency} onChange={(e) => setF({ ...f, frequency: e.target.value as Form["frequency"] })}>
              <option value="daily">Daily (last 24 hours)</option><option value="weekly">Weekly (last 7 days)</option><option value="monthly">Monthly (last month)</option></select></div>
          <div className="form-group"><label htmlFor="r-hour">At</label>
            <div style={{ display: "flex", gap: 8 }}>
              {f.frequency === "weekly" && <select aria-label="Weekday" value={f.weekday} onChange={(e) => setF({ ...f, weekday: Number(e.target.value) })}>
                {DAYS.map((d, i) => <option key={d} value={i}>{d}</option>)}</select>}
              {f.frequency === "monthly" && <select aria-label="Day of month" value={f.monthday} onChange={(e) => setF({ ...f, monthday: Number(e.target.value) })}>
                {Array.from({ length: 28 }, (_, i) => <option key={i} value={i + 1}>day {i + 1}</option>)}</select>}
              <select id="r-hour" value={f.hour} onChange={(e) => setF({ ...f, hour: Number(e.target.value) })}>
                {Array.from({ length: 24 }, (_, h) => <option key={h} value={h}>{pad(h)}:00</option>)}</select>
            </div></div>
        </div>
        <div className="grid-2">
          <div className="form-group"><label htmlFor="r-to">Email to</label>
            <input id="r-to" required value={f.recipients} placeholder="ops@example.com, cto@example.com" onChange={(e) => setF({ ...f, recipients: e.target.value })} /></div>
          <div className="form-group"><label htmlFor="r-tz">Time zone</label>
            <input id="r-tz" required value={f.timezone} onChange={(e) => setF({ ...f, timezone: e.target.value })} /></div>
        </div>
        <div className="form-group"><label>Include</label>
          <div style={{ display: "flex", gap: 16, flexWrap: "wrap" }}>
            {sections.map((s) => <label key={s.id} style={{ display: "flex", gap: 6, alignItems: "center", fontSize: 13, margin: 0 }}>
              <input type="checkbox" checked={f.sections.includes(s.id)} onChange={() => setF({ ...f, sections: toggle(f.sections, s.id) })} />{s.label}</label>)}
            <label style={{ display: "flex", gap: 6, alignItems: "center", fontSize: 13, margin: 0 }}>
              <input type="checkbox" checked={f.attach_csv} onChange={(e) => setF({ ...f, attach_csv: e.target.checked })} />Attach a CSV per server</label>
          </div></div>
        <div className="form-group"><label>Servers <span className="text-muted" style={{ fontWeight: 400 }}>({f.table_names.length ? `${f.table_names.length} chosen` : "all, including new ones"})</span></label>
          <input type="search" placeholder="Filter…" value={q} onChange={(e) => setQ(e.target.value)} style={{ marginBottom: 6, maxWidth: 260 }} />
          <div style={{ maxHeight: 160, overflowY: "auto", border: "1px solid var(--border)", borderRadius: 10, padding: "6px 10px" }}>
            {shown.map((s) => <label key={s.table_name} style={{ display: "flex", gap: 6, alignItems: "center", fontSize: 13, margin: "2px 0" }}>
              <input type="checkbox" checked={f.table_names.includes(s.table_name)} onChange={() => setF({ ...f, table_names: toggle(f.table_names, s.table_name) })} />
              {s.system_name} <span className="text-muted">{s.location}</span></label>)}
            {shown.length === 0 && <span className="text-muted" style={{ fontSize: 13 }}>No servers match.</span>}
          </div>
          {f.table_names.length > 0 && <button type="button" className="btn btn-ghost btn-sm" style={{ marginTop: 6 }} onClick={() => setF({ ...f, table_names: [] })}>Use all servers</button>}</div>
        <label className="toggle-wrap" style={{ margin: 0, color: "var(--text)", fontSize: 13 }}><span className="toggle"><input type="checkbox" checked={f.enabled} onChange={(e) => setF({ ...f, enabled: e.target.checked })} /><span className="toggle-slider" /></span>Enabled</label>
        {err && <div className="flash danger" style={{ marginTop: 14 }}>{err}</div>}
        <div className="modal-footer">
          <button type="button" className="btn btn-ghost" onClick={onClose}>Cancel</button>
          <button type="submit" className="btn btn-primary" disabled={busy}>{busy ? "Saving…" : "Save"}</button>
        </div>
      </form>
    </div>
  );
}

export default function ScheduledReports() {
  const [d, setD] = useState<Out | null>(null);
  const [servers, setServers] = useState<Server[]>([]);
  const [flash, setFlash] = useState<{ kind: "success" | "danger"; msg: string } | null>(null);
  const [edit, setEdit] = useState<Form | null>(null);
  const [busy, setBusy] = useState<number | null>(null);
  const load = useCallback(() => api<Out>("/report-schedules").then(setD).catch((e) => setFlash({ kind: "danger", msg: e.message })), []);
  useEffect(() => { load(); api<{ servers: Server[] }>("/reports/options").then((o) => setServers(o.servers)).catch(() => setServers([])); }, [load]);
  const name = (t: string) => servers.find((s) => s.table_name === t)?.system_name ?? t;

  async function send(s: Sched) {
    setBusy(s.id); setFlash(null);
    try {
      const r = await api<{ ok: boolean; error: string | null }>(`/report-schedules/${s.id}/send`, { method: "POST" });
      setFlash(r.ok ? { kind: "success", msg: `"${s.name}" sent to ${s.recipients.join(", ")}.` } : { kind: "danger", msg: `Not sent: ${r.error}` });
      load();
    } catch (e) { setFlash({ kind: "danger", msg: e instanceof Error ? e.message : "Could not send" }); } finally { setBusy(null); }
  }
  async function remove(s: Sched) {
    if (!confirm(`Delete the scheduled report "${s.name}"?`)) return;
    try { await api(`/report-schedules/${s.id}`, { method: "DELETE" }); load(); }
    catch (e) { setFlash({ kind: "danger", msg: e instanceof Error ? e.message : "Could not delete" }); }
  }
  return (
    <>
      <div className="page-header">
        <div><h1>Scheduled reports</h1><p>Emailed summaries of servers, incidents and alerts, with a CSV. Uses the SMTP server from <Link to="/settings">Settings</Link>. For a one-off report, use <Link to="/reports">Reports</Link>.</p></div>
        <button className="btn btn-primary" onClick={() => setEdit({ ...EMPTY })}>+ New scheduled report</button>
      </div>
      {flash && <div className="flash-messages"><div className={`flash ${flash.kind}`}>{flash.msg}</div></div>}
      <div className="panel">
        {d && d.schedules.length === 0 ? <div className="empty-chart" style={{ minHeight: 150 }}><b>No scheduled reports</b>Create one to email a weekly summary to your team.</div> : (
          <div className="table-wrap"><table>
            <thead><tr><th>Report</th><th>When</th><th className="hide-mobile">To</th><th>Next</th><th>Last sent</th><th /></tr></thead>
            <tbody>{d?.schedules.map((s) => (
              <tr key={s.id} style={s.enabled ? undefined : { opacity: 0.6 }}>
                <td><b>{s.name}</b> {!s.enabled && <span className="badge badge-warning">off</span>}
                  <div className="text-muted" style={{ fontSize: 11 }}>{s.table_names.length ? s.table_names.map(name).join(", ") : "All servers"}</div></td>
                <td>{when(s)}<div className="text-muted" style={{ fontSize: 11 }}>{s.timezone}</div></td>
                <td className="hide-mobile" style={{ fontSize: 12 }}>{s.recipients.join(", ")}</td>
                <td>{s.next_run_at ? fmtDateTime(s.next_run_at) : "—"}</td>
                <td>{s.last_sent_at ? <><span className={`badge ${s.last_status === "ok" ? "badge-online" : "badge-offline"}`}>{s.last_status === "ok" ? "sent" : "failed"}</span> {fmtAgo(s.last_sent_at)}</> : <span className="text-muted">never</span>}
                  {s.last_status === "error" && <div style={{ fontSize: 11, color: "var(--red)", maxWidth: 260 }}>{s.last_error}</div>}</td>
                <td style={{ whiteSpace: "nowrap" }}>
                  <button className="btn btn-ghost btn-sm" disabled={busy === s.id} onClick={() => send(s)}>{busy === s.id ? "Sending…" : "Send now"}</button>{" "}
                  <a className="btn btn-ghost btn-sm" href={`/api/report-schedules/${s.id}/preview`} target="_blank" rel="noreferrer">Preview</a>{" "}
                  <button className="btn btn-ghost btn-sm" onClick={() => setEdit({ ...s, recipients: s.recipients.join(", ") })}>Edit</button>{" "}
                  <button className="btn btn-danger btn-sm" onClick={() => remove(s)}>Delete</button></td>
              </tr>))}</tbody>
          </table></div>)}
      </div>
      {edit && d && <ScheduleModal init={edit} sections={d.sections} servers={servers} onClose={() => setEdit(null)}
        onSaved={(m) => { setEdit(null); setFlash({ kind: "success", msg: m }); load(); }} />}
    </>
  );
}
