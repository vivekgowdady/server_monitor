/** Insights → Backups: heartbeat monitors. Each job pings its URL when done; silence or a failure opens an incident. */
import { useCallback, useEffect, useState, type FormEvent } from "react";
import Icon from "../components/Icon";
import { api } from "../lib/api";
import { usePoll } from "../lib/poll";
import { useAuth } from "../lib/auth";
import { fmtAgo, fmtDateTime, fmtDuration } from "../lib/format";

type Job = { id: number; name: string; group_name: string; description: string; every_hours: number; grace_minutes: number; enabled: boolean;
  alerts_enabled: boolean; state: "new" | "running" | "ok" | "late" | "failed" | "paused"; last_ping_at: string | null; last_ok_at: string | null;
  last_status: string; last_message: string; last_duration_secs: number | null; last_size_bytes: number | null; next_due_at: string; ping_url?: string;
  restore_every_days: number; restore_state: "off" | "never" | "ok" | "failed" | "overdue"; last_restore_at: string | null; last_restore_ok: boolean | null;
  last_restore_message: string; next_restore_due_at: string | null; restore_ping_url?: string };
type Out = { jobs: Job[]; can_manage: boolean; summary: { ok: number; late: number; failed: number; running: number; new: number; paused: number;
  total: number; runs_7d: number; failed_runs_7d: number; success_rate_7d: number | null } };
type Run = { ts: string; kind?: string; status: string; message: string; duration_secs: number | null; size_bytes: number | null };

const BADGE: Record<Job["state"], string> = { ok: "badge-online", late: "badge-offline", failed: "badge-offline", running: "badge-info", new: "badge-info", paused: "badge-info" };
const RESTORE: Record<Job["restore_state"], [string, string]> = {
  off: ["badge-info", "not tracked"], never: ["badge-warning", "never tested"], ok: ["badge-online", "tested"], failed: ["badge-offline", "failed"], overdue: ["badge-offline", "overdue"],
};
const bytes = (v: number | null) => (v == null ? "—" : v >= 1e12 ? `${(v / 1e12).toFixed(2)} TB` : v >= 1e9 ? `${(v / 1e9).toFixed(2)} GB` : v >= 1e6 ? `${(v / 1e6).toFixed(1)} MB` : `${Math.round(v / 1e3)} KB`);
const every = (h: number) => (h < 1 ? `${Math.round(h * 60)} minutes` : h === 1 ? "hour" : h % 24 === 0 ? (h === 24 ? "day" : `${h / 24} days`) : `${h} hours`);

function Modal({ title, onClose, children, width = 640 }: { title: string; onClose: () => void; children: React.ReactNode; width?: number }) {
  return (
    <div className="modal-backdrop open" onMouseDown={(e) => { if (e.target === e.currentTarget) onClose(); }}>
      <div className="modal" style={{ width, maxWidth: "calc(100 * var(--vw) - 32px)", maxHeight: "calc(100 * var(--vh) - 48px)", overflowY: "auto" }}>
        <div className="modal-title">{title}</div>{children}
      </div>
    </div>
  );
}

function Snippets({ url }: { url: string }) {
  const [copied, setCopied] = useState("");
  const items: [string, string][] = [
    ["Linux cron / shell", `# at the end of the backup script\nif /path/to/backup.sh; then\n  curl -fsS -m 10 --retry 3 "${url}?size=$(stat -c%s /backups/latest.tar.gz)"\nelse\n  curl -fsS -m 10 --retry 3 "${url}?status=fail&msg=backup%20script%20failed"\nfi`],
    ["Windows PowerShell", `# at the end of the backup task\ntry {\n  & C:\\Scripts\\backup.ps1\n  Invoke-RestMethod "${url}" -TimeoutSec 10\n} catch {\n  Invoke-RestMethod "${url}?status=fail&msg=$([uri]::EscapeDataString($_.Exception.Message))" -TimeoutSec 10\n}`],
    ["Start + finish (measures duration)", `curl -fsS "${url}?status=start"\n/path/to/backup.sh && curl -fsS "${url}" || curl -fsS "${url}?status=fail"`],
  ];
  async function copy(t: string, k: string) { try { await navigator.clipboard.writeText(t); setCopied(k); setTimeout(() => setCopied(""), 1500); } catch { /* blocked */ } }
  return (
    <div>
      <div className="form-group"><label>Ping URL (keep it private: anyone with it can report for this job)</label>
        <div style={{ display: "flex", gap: 8 }}><input readOnly className="mono" value={url} style={{ fontSize: 12 }} onFocus={(e) => e.target.select()} />
          <button type="button" className="btn btn-ghost btn-sm" onClick={() => copy(url, "url")}>{copied === "url" ? "Copied" : "Copy"}</button></div></div>
      {items.map(([t, code]) => (
        <div key={t} style={{ marginBottom: 10 }}>
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}><b style={{ fontSize: 13 }}>{t}</b>
            <button type="button" className="btn btn-ghost btn-sm" onClick={() => copy(code, t)}>{copied === t ? "Copied" : "Copy"}</button></div>
          <pre className="mono" style={{ fontSize: 11, background: "var(--bg3)", padding: 10, borderRadius: 10, overflowX: "auto", margin: "4px 0 0" }}>{code}</pre>
        </div>))}
      <div className="field-hint">Parameters: <code>status=ok|fail|start</code>, <code>msg=…</code>, <code>size=</code> bytes, <code>duration=</code> seconds. GET or POST both work.</div>
    </div>
  );
}

function RestoreSnippet({ url }: { url: string }) {
  const code = `# after restoring the latest backup into a scratch database / folder and checking it\nif /path/to/restore-test.sh; then\n  curl -fsS -m 10 "${url}?status=ok&msg=restored%20and%20verified"\nelse\n  curl -fsS -m 10 "${url}?status=fail&msg=restore%20test%20failed"\nfi`;
  return (
    <div style={{ marginBottom: 12 }}>
      <b style={{ fontSize: 13 }}>Automated restore test</b>
      <pre className="mono" style={{ fontSize: 11, background: "var(--bg3)", padding: 10, borderRadius: 10, overflowX: "auto", margin: "4px 0 0" }}>{code}</pre>
      <div className="field-hint">Parameters: <code>status=ok|fail</code>, <code>msg=…</code>, <code>duration=</code> seconds.</div>
    </div>
  );
}

function RestoreForm({ job, onClose, onSaved }: { job: Job; onClose: () => void; onSaved: (j: Job) => void }) {
  const [ok, setOk] = useState(true);
  const [message, setMessage] = useState("");
  const [err, setErr] = useState("");
  async function submit(e: FormEvent) {
    e.preventDefault(); setErr("");
    try { onSaved(await api<Job>(`/backups/${job.id}/restore`, { method: "POST", body: { ok, message } })); }
    catch (ex) { setErr(ex instanceof Error ? ex.message : "Could not save"); }
  }
  return (
    <Modal title={`Record a restore test: ${job.name}`} onClose={onClose} width={520}>
      <form onSubmit={submit}>
        <div className="filter-chips" style={{ marginBottom: 12 }}>
          <button type="button" className={`fchip${ok ? " active" : ""}`} onClick={() => setOk(true)}>Restore worked</button>
          <button type="button" className={`fchip${!ok ? " active" : ""}`} onClick={() => setOk(false)}>Restore failed</button></div>
        <div className="form-group"><label htmlFor="r-msg">What was restored and checked</label>
          <textarea id="r-msg" rows={3} maxLength={2000} value={message} onChange={(e) => setMessage(e.target.value)}
                    placeholder="Restored last night's dump to the test VM, app opened, row counts match" /></div>
        <div className="field-hint" style={{ marginBottom: 12 }}>Your name is added to the note and the audit log.</div>
        {err && <div className="flash danger">{err}</div>}
        <div className="modal-footer"><button type="button" className="btn btn-ghost" onClick={onClose}>Cancel</button>
          <button type="submit" className="btn btn-primary">Save</button></div>
      </form>
    </Modal>
  );
}

function JobForm({ initial, onClose, onSaved }: { initial: Job | null; onClose: () => void; onSaved: (j: Job, created: boolean) => void }) {
  const [f, setF] = useState({ name: initial?.name ?? "", group_name: initial?.group_name ?? "", description: initial?.description ?? "",
    every_hours: initial?.every_hours ?? 24, grace_minutes: initial?.grace_minutes ?? 60, enabled: initial?.enabled ?? true, alerts_enabled: initial?.alerts_enabled ?? true,
    restore_every_days: initial?.restore_every_days ?? 0 });
  const [err, setErr] = useState("");
  async function submit(e: FormEvent) {
    e.preventDefault(); setErr("");
    try { const j = await api<Job>(initial ? `/backups/${initial.id}` : "/backups", { method: initial ? "PUT" : "POST", body: f }); onSaved(j, !initial); }
    catch (ex) { setErr(ex instanceof Error ? ex.message : "Could not save"); }
  }
  return (
    <Modal title={initial ? `Edit backup: ${initial.name}` : "Add backup job"} onClose={onClose}>
      <form onSubmit={submit}>
        <div className="grid-2">
          <div className="form-group"><label htmlFor="b-name">Name</label>
            <input id="b-name" type="text" required maxLength={120} value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} placeholder="Nightly PostgreSQL dump" /></div>
          <div className="form-group"><label htmlFor="b-grp">Site / group (optional)</label>
            <input id="b-grp" type="text" maxLength={120} value={f.group_name} onChange={(e) => setF({ ...f, group_name: e.target.value })} placeholder="HQ" /></div>
        </div>
        <div className="form-group"><label htmlFor="b-desc">What it backs up (optional)</label>
          <input id="b-desc" type="text" maxLength={300} value={f.description} onChange={(e) => setF({ ...f, description: e.target.value })} placeholder="reports DB → S3 bucket reformmed-backups" /></div>
        <div className="grid-2">
          <div className="form-group"><label htmlFor="b-every">Runs every (hours)</label>
            <input id="b-every" type="number" step="0.25" min={0.25} max={744} value={f.every_hours} onChange={(e) => setF({ ...f, every_hours: Number(e.target.value) })} />
            <div className="field-hint">24 = daily, 168 = weekly</div></div>
          <div className="form-group"><label htmlFor="b-grace">Grace (minutes)</label>
            <input id="b-grace" type="number" min={0} max={1440} value={f.grace_minutes} onChange={(e) => setF({ ...f, grace_minutes: Number(e.target.value) })} />
            <div className="field-hint">How late it may be before an incident opens</div></div>
        </div>
        <div className="form-group"><label htmlFor="b-restore">Test a restore every (days)</label>
          <input id="b-restore" type="number" min={0} max={365} value={f.restore_every_days} onChange={(e) => setF({ ...f, restore_every_days: Number(e.target.value) })} />
          <div className="field-hint">0 = don't track. A backup is only proven when it has been restored. If no restore test is recorded in time, an incident opens.</div></div>
        <div style={{ display: "flex", gap: 18, flexWrap: "wrap", marginBottom: 12 }}>
          <label style={{ display: "flex", alignItems: "center", gap: 8, margin: 0 }}><span className="toggle"><input type="checkbox" checked={f.enabled} onChange={(e) => setF({ ...f, enabled: e.target.checked })} /><span className="toggle-slider" /></span>Monitoring on</label>
          <label style={{ display: "flex", alignItems: "center", gap: 8, margin: 0 }}><span className="toggle"><input type="checkbox" checked={f.alerts_enabled} onChange={(e) => setF({ ...f, alerts_enabled: e.target.checked })} /><span className="toggle-slider" /></span>Open incidents</label>
        </div>
        {err && <div className="flash danger">{err}</div>}
        <div className="modal-footer"><button type="button" className="btn btn-ghost" onClick={onClose}>Cancel</button>
          <button type="submit" className="btn btn-primary">{initial ? "Save" : "Add job"}</button></div>
      </form>
    </Modal>
  );
}

function JobDetail({ job, admin, canAct, onClose, onToken, onRestore }: { job: Job; admin: boolean; canAct: boolean; onClose: () => void; onToken: () => void; onRestore: () => void }) {
  const [runs, setRuns] = useState<Run[] | null>(null);
  useEffect(() => { api<Run[]>(`/backups/${job.id}/runs?limit=50`).then(setRuns).catch(() => setRuns([])); }, [job.id]);
  return (
    <Modal title={job.name} onClose={onClose} width={820}>
      {admin && job.ping_url && <><Snippets url={job.ping_url} />
        <div style={{ textAlign: "right", margin: "-4px 0 14px" }}><button className="btn btn-ghost btn-sm" onClick={() => { if (confirm("Make a new ping URL? The old one stops working immediately.")) onToken(); }}>New ping URL</button></div></>}
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 10, flexWrap: "wrap", margin: "4px 0 12px", padding: 10, background: "var(--bg3)", borderRadius: 10 }}>
        <div style={{ fontSize: 13 }}><b>Restore test</b> <span className={`badge ${RESTORE[job.restore_state][0]}`}>{RESTORE[job.restore_state][1]}</span>
          <div className="text-muted" style={{ fontSize: 12 }}>{job.restore_every_days ? <>every {job.restore_every_days} days · last {job.last_restore_at ? fmtAgo(job.last_restore_at) : "never"}
            {job.next_restore_due_at && <> · next due {fmtDateTime(job.next_restore_due_at)}</>}</> : "Not tracked for this job (set it under Edit)."}
            {job.last_restore_message && <div>{job.last_restore_message}</div>}</div></div>
        {canAct && <button className="btn btn-ghost btn-sm" onClick={onRestore}>Record restore test</button>}
      </div>
      {admin && job.restore_ping_url && job.restore_every_days > 0 && <RestoreSnippet url={job.restore_ping_url} />}
      <div className="panel-title" style={{ fontSize: 14, marginBottom: 6 }}>Recent runs</div>
      {!runs ? <div className="text-muted">Loading…</div> : runs.length === 0 ? <p className="text-muted">No pings yet.</p> : (
        <div className="table-wrap" style={{ maxHeight: 300, overflowY: "auto" }}><table>
          <thead><tr><th>When</th><th>Type</th><th>Status</th><th>Duration</th><th>Size</th><th>Message</th></tr></thead>
          <tbody>{runs.map((r, i) => (
            <tr key={i}><td className="text-muted" style={{ whiteSpace: "nowrap" }}>{fmtDateTime(r.ts)}</td>
              <td style={{ fontSize: 12 }}>{r.kind === "restore" ? "restore test" : "backup"}</td>
              <td><span className={`badge ${r.status === "ok" ? "badge-online" : r.status === "fail" ? "badge-offline" : "badge-info"}`}>{r.status}</span></td>
              <td>{r.duration_secs != null ? fmtDuration(r.duration_secs) : "—"}</td><td>{bytes(r.size_bytes)}</td><td style={{ fontSize: 12 }}>{r.message}</td></tr>))}</tbody>
        </table></div>)}
      <div className="modal-footer"><button className="btn btn-ghost" onClick={onClose}>Close</button></div>
    </Modal>
  );
}

export default function Backups() {
  const [d, setD] = useState<Out | null>(null);
  const [flash, setFlash] = useState<{ kind: string; msg: string } | null>(null);
  const [edit, setEdit] = useState<Job | "new" | null>(null);
  const [view, setView] = useState<Job | null>(null);
  const [filter, setFilter] = useState<"all" | "bad">("all");
  const [restoring, setRestoring] = useState<Job | null>(null);
  const { user } = useAuth();
  const canAct = !!(user?.is_admin || user?.can_act);
  const load = useCallback(() => api<Out>("/backups").then(setD).catch((e) => setFlash({ kind: "danger", msg: e.message })), []);
  usePoll(load, 30000);
  async function remove(j: Job) {
    if (!confirm(`Stop monitoring '${j.name}' and delete its history?`)) return;
    try { await api(`/backups/${j.id}`, { method: "DELETE" }); setFlash({ kind: "success", msg: `'${j.name}' removed.` }); load(); }
    catch (e) { setFlash({ kind: "danger", msg: e instanceof Error ? e.message : "Could not remove" }); }
  }
  async function newToken(j: Job) {
    try { const r = await api<Job>(`/backups/${j.id}/token`, { method: "POST" }); setView(r); load(); }
    catch (e) { setFlash({ kind: "danger", msg: e instanceof Error ? e.message : "Could not change the URL" }); }
  }
  const s = d?.summary;
  const shown = (d?.jobs ?? []).filter((j) => filter === "all" || j.state === "late" || j.state === "failed");
  return (
    <>
      <div className="page-header">
        <div><h1>Backups</h1><p>Each backup job calls its own URL when it finishes. Missed or failed runs open an incident.</p></div>
        {d?.can_manage && <button className="btn btn-primary" onClick={() => setEdit("new")}>+ Add backup job</button>}
      </div>
      {flash && <div className="flash-messages"><div className={`flash ${flash.kind}`}>{flash.msg}</div></div>}
      <div className="kpi-grid">
        <div className="kpi k-ocean"><div className="kpi-top"><span className="kpi-label">Jobs</span><span className="kpi-icon"><Icon name="database" /></span></div>
          <div className="kpi-value">{s?.total ?? "—"}</div><div className="kpi-sub">{s?.paused ?? 0} paused</div></div>
        <div className="kpi k-mint"><div className="kpi-top"><span className="kpi-label">On time</span><span className="kpi-icon"><Icon name="home" /></span></div>
          <div className="kpi-value">{s?.ok ?? "—"}</div><div className="kpi-bar"><i style={{ width: `${s?.total ? (s.ok / s.total) * 100 : 0}%` }} /></div></div>
        <div className="kpi k-red"><div className="kpi-top"><span className="kpi-label">Late or failed</span><span className="kpi-icon"><Icon name="incident" /></span></div>
          <div className="kpi-value">{s ? s.late + s.failed : "—"}</div><div className="kpi-sub">{s?.late ?? 0} late · {s?.failed ?? 0} failed</div></div>
        <div className="kpi k-violet"><div className="kpi-top"><span className="kpi-label">Waiting</span><span className="kpi-icon"><Icon name="bell" /></span></div>
          <div className="kpi-value">{s ? s.new + s.running : "—"}</div><div className="kpi-sub">first run / running now</div></div>
        <div className="kpi k-sunset"><div className="kpi-top"><span className="kpi-label">Runs (7 days)</span><span className="kpi-icon"><Icon name="reports" /></span></div>
          <div className="kpi-value">{s?.runs_7d ?? "—"}</div><div className="kpi-sub">{s?.failed_runs_7d ?? 0} failed</div></div>
        <div className="kpi k-pink"><div className="kpi-top"><span className="kpi-label">Success rate</span><span className="kpi-icon"><Icon name="lock" /></span></div>
          <div className="kpi-value">{s?.success_rate_7d != null ? `${s.success_rate_7d}%` : "—"}</div><div className="kpi-sub">last 7 days</div></div>
      </div>
      <div className="panel">
        <div className="panel-head"><div className="filter-chips">
          <button type="button" className={`fchip${filter === "all" ? " active" : ""}`} onClick={() => setFilter("all")}>All ({s?.total ?? 0})</button>
          <button type="button" className={`fchip${filter === "bad" ? " active" : ""}`} onClick={() => setFilter("bad")}>Late or failed ({s ? s.late + s.failed : 0})</button></div></div>
        {!d ? <div className="text-muted">Loading…</div> : d.jobs.length === 0 ? (
          <div className="empty-chart" style={{ minHeight: 160 }}><b>No backup jobs yet</b>
            {d.can_manage ? "Add a job, then put its ping URL at the end of your backup script (cron, Task Scheduler, pg_dump, Veeam post-job script…)." : "An admin can add backup jobs."}</div>
        ) : (
          <div className="table-wrap"><table>
            <thead><tr><th>Job</th><th>State</th><th>Last success</th><th className="hide-mobile">Last run</th><th className="hide-mobile">Schedule</th><th className="hide-mobile">Next due</th><th className="hide-mobile">Restore test</th>{d.can_manage && <th />}</tr></thead>
            <tbody>{shown.map((j) => (
              <tr key={j.id} style={{ cursor: "pointer" }} onClick={() => setView(j)}>
                <td><b>{j.name}</b><div className="text-muted" style={{ fontSize: 12 }}>{[j.group_name, j.description].filter(Boolean).join(" · ")}</div></td>
                <td><span className={`badge ${BADGE[j.state]}`}>{j.state}</span>{j.state === "failed" && j.last_message && <div style={{ fontSize: 11, color: "var(--red)", maxWidth: 260 }}>{j.last_message}</div>}</td>
                <td>{j.last_ok_at ? fmtAgo(j.last_ok_at) : "never"}</td>
                <td className="hide-mobile" style={{ fontSize: 12 }}>{j.last_duration_secs != null ? fmtDuration(j.last_duration_secs) : "—"} · {bytes(j.last_size_bytes)}</td>
                <td className="hide-mobile" style={{ fontSize: 12 }}>every {every(j.every_hours)}<div className="text-muted">+{j.grace_minutes} min grace</div></td>
                <td className="hide-mobile text-muted" style={{ fontSize: 12 }}>{fmtDateTime(j.next_due_at)}</td>
                <td className="hide-mobile" style={{ fontSize: 12 }}><span className={`badge ${RESTORE[j.restore_state][0]}`}>{RESTORE[j.restore_state][1]}</span>
                  {j.last_restore_at && <div className="text-muted">{fmtAgo(j.last_restore_at)}</div>}</td>
                {d.can_manage && <td onClick={(e) => e.stopPropagation()} style={{ whiteSpace: "nowrap", textAlign: "right" }}>
                  <button className="btn btn-ghost btn-sm" onClick={() => setEdit(j)}>Edit</button>{" "}
                  <button className="btn btn-danger btn-sm" onClick={() => remove(j)}>Delete</button></td>}
              </tr>))}
              {shown.length === 0 && <tr><td colSpan={8} className="text-muted">All backups are on time.</td></tr>}</tbody>
          </table></div>)}
      </div>
      {edit && <JobForm initial={edit === "new" ? null : edit} onClose={() => setEdit(null)}
                        onSaved={(j, created) => { setEdit(null); load(); if (created) setView(j); else setFlash({ kind: "success", msg: `'${j.name}' saved.` }); }} />}
      {view && <JobDetail job={view} admin={!!d?.can_manage} canAct={canAct} onClose={() => setView(null)} onToken={() => newToken(view)}
                          onRestore={() => setRestoring(view)} />}
      {restoring && <RestoreForm job={restoring} onClose={() => setRestoring(null)}
                                 onSaved={(j) => { setRestoring(null); setView(j); load(); setFlash({ kind: "success", msg: `Restore test recorded for '${j.name}'.` }); }} />}
    </>
  );
}
