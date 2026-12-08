/**
 * Operations → Automation: admin-approved recovery actions (restart a PM2 app,
 * a service or a container) on servers that opted in when the agent was installed.
 */
import { useCallback, useEffect, useState, type FormEvent } from "react";
import { Link } from "react-router-dom";
import Icon from "../components/Icon";
import { api } from "../lib/api";
import { usePoll } from "../lib/poll";
import { fmtAgo, fmtDateTime } from "../lib/format";
import { isoToLocal, localToIso } from "../components/NewTicket";

type ActionType = { id: "pm2_restart" | "service_restart" | "docker_restart"; label: string; target_key: string };
type Server = { table_name: string; system_name: string; location: string; status: string; allowed: string[]; reported_at: string | null };
type Act = { id: number; table_name: string; server: string; location: string | null; action: string; action_label: string; target: Record<string, string>;
  description: string; reason: string; source: "manual" | "rule" | "schedule"; status: string; requested_by: string | null; requested_at: string;
  approved_by: string | null; approved_at: string | null; decided_by: string | null; sent_at: string | null; finished_at: string | null; output: string;
  can_approve?: boolean; can_cancel?: boolean; can_delete?: boolean; schedule_id?: number | null };
type Rule = { id: number; name: string; table_name: string; server: string; action: string; action_label: string; target: Record<string, string>;
  description: string; for_minutes: number; cooldown_minutes: number; enabled: boolean; down_since: string | null; last_proposed_at: string | null;
  last_state: string; server_allows: boolean; auto_run: boolean };
type Repeat = "once" | "hourly" | "daily" | "weekly" | "monthly";
type Schedule = { id: number; name: string; table_name: string; server: string; action: string; action_label: string; target: Record<string, string>;
  description: string; run_at: string; repeat: Repeat; auto_run: boolean; enabled: boolean; next_run_at: string | null; last_run_at: string | null;
  last_action_id: number | null; last_result: string; server_allows: boolean };
const REPEAT_LABEL: Record<Repeat, string> = { once: "Once", hourly: "Every hour", daily: "Every day", weekly: "Every week", monthly: "Every month" };
type Out = { actions: Act[]; rules: Rule[]; schedules: Schedule[]; engine: { enabled: boolean; last_tick: string | null }; servers: Server[]; action_types: ActionType[]; is_admin: boolean; two_person: boolean;
  summary: { pending: number; running: number; succeeded_30d: number; failed_30d: number; success_rate_30d: number | null; opted_in: number; servers: number; rules: number; schedules: number } };
type Targets = { allowed: string[]; reported_at: string | null; fresh: boolean; pm2: { name: string; user: string | null; status: string }[];
  services: { name: string; state: string }[]; containers: { name: string; state: string; health?: string | null }[] };
type Detail = Act & { events: { at: string; kind: string; user: string | null; message: string }[] };

const STATUS_BADGE: Record<string, string> = { pending: "badge-warning", approved: "badge-info", sent: "badge-info", succeeded: "badge-online",
  failed: "badge-offline", rejected: "badge-info", cancelled: "badge-info", expired: "badge-offline" };
const STATUS_LABEL: Record<string, string> = { pending: "waiting for approval", approved: "approved", sent: "running", succeeded: "done",
  failed: "failed", rejected: "rejected", cancelled: "cancelled", expired: "expired" };

function Modal({ title, onClose, children, width = 620 }: { title: string; onClose: () => void; children: React.ReactNode; width?: number }) {
  return (
    <div className="modal-backdrop open" onMouseDown={(e) => { if (e.target === e.currentTarget) onClose(); }}>
      <div className="modal" style={{ width, maxWidth: "calc(100 * var(--vw) - 32px)", maxHeight: "calc(100 * var(--vh) - 48px)", overflowY: "auto" }}>
        <div className="modal-title">{title}</div>{children}
      </div>
    </div>
  );
}

/** Server → action → target pickers, shared by the request and rule forms. */
function TargetPicker({ d, value, onChange }: { d: Out; value: { table_name: string; action: string; target: Record<string, string> };
  onChange: (v: { table_name: string; action: string; target: Record<string, string> }) => void }) {
  const [t, setT] = useState<Targets | null>(null);
  useEffect(() => {
    setT(null);
    if (value.table_name) api<Targets>(`/automation/targets/${value.table_name}`).then(setT).catch(() => setT(null));
  }, [value.table_name]);
  const srv = d.servers.find((s) => s.table_name === value.table_name);
  const type = d.action_types.find((a) => a.id === value.action);
  const options: { value: string; label: string; user?: string | null }[] = !t || !type ? [] :
    type.id === "pm2_restart" ? t.pm2.map((p) => ({ value: p.name, user: p.user, label: `${p.name}${p.user ? ` (${p.user})` : ""} · ${p.status}` }))
    : type.id === "service_restart" ? t.services.map((s) => ({ value: s.name, label: `${s.name} · ${s.state}` }))
    : t.containers.map((c) => ({ value: c.name, label: `${c.name} · ${c.state}${c.health ? ` · ${c.health}` : ""}` }));
  const key = type?.target_key ?? "";
  const current = value.target[key] ?? "";
  return (
    <>
      <div className="grid-2">
        <div className="form-group"><label htmlFor="a-srv">Server</label>
          <select id="a-srv" required value={value.table_name} onChange={(e) => onChange({ table_name: e.target.value, action: "", target: {} })}>
            <option value="">Choose…</option>
            {d.servers.map((s) => <option key={s.table_name} value={s.table_name}>{s.system_name} ({s.location}){s.allowed.length ? "" : " · not opted in"}</option>)}
          </select></div>
        <div className="form-group"><label htmlFor="a-act">Action</label>
          <select id="a-act" required value={value.action} disabled={!srv} onChange={(e) => onChange({ ...value, action: e.target.value, target: {} })}>
            <option value="">Choose…</option>
            {d.action_types.map((a) => <option key={a.id} value={a.id} disabled={!srv?.allowed.includes(a.id)}>{a.label}{srv && !srv.allowed.includes(a.id) ? " (not allowed on this server)" : ""}</option>)}
          </select></div>
      </div>
      {srv && srv.allowed.length === 0 && <div className="flash warning" style={{ marginBottom: 12 }}>This server's agent doesn't allow any recovery action. It is switched on
        when installing: Linux <code>--allow-actions pm2_restart,service_restart,docker_restart</code>, Windows setup → Recovery actions.</div>}
      {type && (
        <div className="form-group"><label htmlFor="a-tgt">{type.id === "pm2_restart" ? "PM2 app" : type.id === "service_restart" ? "Service" : "Container"}</label>
          {options.length > 0 ? (
            <select id="a-tgt" required value={current} onChange={(e) => {
              const o = options.find((x) => x.value === e.target.value);
              onChange({ ...value, target: { [key]: e.target.value, ...(o?.user ? { user: o.user } : {}) } });
            }}>
              <option value="">Choose…</option>{options.map((o) => <option key={`${o.value}|${o.user ?? ""}`} value={o.value}>{o.label}</option>)}
            </select>
          ) : (
            <input id="a-tgt" type="text" required className="mono" value={current} placeholder={t ? "Not in the latest report; type the exact name" : "Loading…"}
                   onChange={(e) => onChange({ ...value, target: { [key]: e.target.value.trim() } })} />
          )}
          <div className="field-hint">{t?.fresh === false ? "This server hasn't reported recently; the list may be out of date." : "From the server's latest report."}</div>
        </div>
      )}
    </>
  );
}

function RequestForm({ d, onClose, onSaved }: { d: Out; onClose: () => void; onSaved: (m: string) => void }) {
  const first = d.servers.find((s) => s.allowed.length);
  const [v, setV] = useState({ table_name: first?.table_name ?? "", action: "", target: {} as Record<string, string> });
  const [reason, setReason] = useState("");
  const [err, setErr] = useState("");
  async function submit(e: FormEvent) {
    e.preventDefault(); setErr("");
    try {
      const a = await api<Act>("/automation/actions", { method: "POST", body: { ...v, reason } });
      onSaved(`Requested: ${a.description} on ${a.server}. ${d.is_admin ? (a.can_approve ? "Approve it below to run it." : "Another admin has to approve it.") : "An admin has been asked to approve it."}`);
    } catch (ex) { setErr(ex instanceof Error ? ex.message : "Could not request"); }
  }
  return (
    <Modal title="Request a recovery action" onClose={onClose}>
      <form onSubmit={submit}>
        <TargetPicker d={d} value={v} onChange={setV} />
        <div className="form-group"><label htmlFor="a-why">Why</label>
          <textarea id="a-why" rows={2} maxLength={2000} value={reason} onChange={(e) => setReason(e.target.value)} placeholder="Camera feed stuck since 10:40, logs show RTSP timeouts" /></div>
        <p className="field-hint">Nothing runs until an admin approves it. The server's agent then restarts it within about 15 seconds and reports back.</p>
        {err && <div className="flash danger">{err}</div>}
        <div className="modal-footer"><button type="button" className="btn btn-ghost" onClick={onClose}>Cancel</button>
          <button type="submit" className="btn btn-primary">Request</button></div>
      </form>
    </Modal>
  );
}

function RuleForm({ d, initial, onClose, onSaved }: { d: Out; initial: Rule | null; onClose: () => void; onSaved: (m: string) => void }) {
  const [v, setV] = useState({ table_name: initial?.table_name ?? "", action: initial?.action ?? "", target: initial?.target ?? {} });
  const [f, setF] = useState({ name: initial?.name ?? "", for_minutes: initial?.for_minutes ?? 5, cooldown_minutes: initial?.cooldown_minutes ?? 60,
    enabled: initial?.enabled ?? true, auto_run: initial?.auto_run ?? false });
  const [err, setErr] = useState("");
  async function submit(e: FormEvent) {
    e.preventDefault(); setErr("");
    try {
      await api(initial ? `/automation/rules/${initial.id}` : "/automation/rules", { method: initial ? "PUT" : "POST", body: { ...f, ...v } });
      onSaved(`Rule '${f.name}' saved.`);
    } catch (ex) { setErr(ex instanceof Error ? ex.message : "Could not save"); }
  }
  return (
    <Modal title={initial ? `Edit rule: ${initial.name}` : "Add recovery rule"} onClose={onClose}>
      <form onSubmit={submit}>
        <div className="form-group"><label htmlFor="r-name">Name</label>
          <input id="r-name" type="text" required maxLength={120} value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} placeholder="Restart cam-proc when it stops" /></div>
        <TargetPicker d={d} value={v} onChange={setV} />
        <div className="grid-2">
          <div className="form-group"><label htmlFor="r-for">Down for (minutes)</label>
            <input id="r-for" type="number" min={1} max={1440} value={f.for_minutes} onChange={(e) => setF({ ...f, for_minutes: Number(e.target.value) })} /></div>
          <div className="form-group"><label htmlFor="r-cd">At most once every (minutes)</label>
            <input id="r-cd" type="number" min={5} max={10080} value={f.cooldown_minutes} onChange={(e) => setF({ ...f, cooldown_minutes: Number(e.target.value) })} /></div>
        </div>
        <label style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 10 }}><span className="toggle"><input type="checkbox" checked={f.enabled} onChange={(e) => setF({ ...f, enabled: e.target.checked })} /><span className="toggle-slider" /></span>Rule is on</label>
        <label style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 10 }}><span className="toggle"><input type="checkbox" checked={f.auto_run} onChange={(e) => setF({ ...f, auto_run: e.target.checked })} /><span className="toggle-slider" /></span>Restart right away (no approval wait)</label>
        <p className="field-hint">{f.auto_run
          ? <>When the target is stopped, crashed or unhealthy for this long, InfraPulse <b>restarts it straight away</b> (approved in your name). The emergency stop and the per-hour limit still apply.</>
          : <>When the target is stopped, crashed or unhealthy for this long, InfraPulse <b>proposes</b> a restart and notifies your channels. An admin still approves it.</>}</p>
        {err && <div className="flash danger">{err}</div>}
        <div className="modal-footer"><button type="button" className="btn btn-ghost" onClick={onClose}>Cancel</button>
          <button type="submit" className="btn btn-primary">{initial ? "Save" : "Add rule"}</button></div>
      </form>
    </Modal>
  );
}

function ScheduleForm({ d, initial, onClose, onSaved }: { d: Out; initial: Schedule | null; onClose: () => void; onSaved: (m: string) => void }) {
  const [v, setV] = useState({ table_name: initial?.table_name ?? "", action: initial?.action ?? "", target: initial?.target ?? {} });
  const soon = new Date(Date.now() + 10 * 60000).toISOString();
  const [f, setF] = useState({ name: initial?.name ?? "", run_at: isoToLocal(initial?.run_at ?? soon), repeat: (initial?.repeat ?? "once") as Repeat,
    auto_run: initial?.auto_run ?? true, enabled: initial?.enabled ?? true });
  const [err, setErr] = useState("");
  async function submit(e: FormEvent) {
    e.preventDefault(); setErr("");
    const run_at = localToIso(f.run_at);
    if (!run_at) { setErr("Pick a date and time."); return; }
    try {
      const sc = await api<Schedule>(initial ? `/automation/schedules/${initial.id}` : "/automation/schedules",
        { method: initial ? "PUT" : "POST", body: { ...f, ...v, run_at } });
      onSaved(`Schedule '${sc.name}' saved.${sc.next_run_at ? ` Next run ${fmtDateTime(sc.next_run_at)}.` : ""}`);
    } catch (ex) { setErr(ex instanceof Error ? ex.message : "Could not save"); }
  }
  return (
    <Modal title={initial ? `Edit schedule: ${initial.name}` : "Schedule an action"} onClose={onClose}>
      <form onSubmit={submit}>
        <div className="form-group"><label htmlFor="s-name">Name</label>
          <input id="s-name" type="text" required maxLength={120} value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} placeholder="Nightly restart of cam-proc" /></div>
        <TargetPicker d={d} value={v} onChange={setV} />
        <div className="grid-2">
          <div className="form-group"><label htmlFor="s-at">{f.repeat === "once" ? "Date and time" : "Starting at"}</label>
            <input id="s-at" type="datetime-local" required value={f.run_at} onChange={(e) => setF({ ...f, run_at: e.target.value })} /></div>
          <div className="form-group"><label htmlFor="s-rep">Repeat</label>
            <select id="s-rep" value={f.repeat} onChange={(e) => setF({ ...f, repeat: e.target.value as Repeat })}>
              {(Object.keys(REPEAT_LABEL) as Repeat[]).map((k) => <option key={k} value={k}>{REPEAT_LABEL[k]}</option>)}
            </select></div>
        </div>
        <label style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 8 }}><span className="toggle"><input type="checkbox" checked={f.auto_run} onChange={(e) => setF({ ...f, auto_run: e.target.checked })} /><span className="toggle-slider" /></span>Run without asking (approved in your name)</label>
        <label style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 10 }}><span className="toggle"><input type="checkbox" checked={f.enabled} onChange={(e) => setF({ ...f, enabled: e.target.checked })} /><span className="toggle-slider" /></span>Schedule is on</label>
        <p className="field-hint">Times are in your browser's time zone. {f.auto_run ? "At that time the server's agent restarts it within about 15–45 seconds." : "At that time an admin is asked to approve it."} The emergency stop and the per-hour limit still apply.</p>
        {err && <div className="flash danger">{err}</div>}
        <div className="modal-footer"><button type="button" className="btn btn-ghost" onClick={onClose}>Cancel</button>
          <button type="submit" className="btn btn-primary">{initial ? "Save" : "Add schedule"}</button></div>
      </form>
    </Modal>
  );
}

function DetailModal({ id, onClose }: { id: number; onClose: () => void }) {
  const [d, setD] = useState<Detail | null>(null);
  useEffect(() => { api<Detail>(`/automation/actions/${id}`).then(setD).catch(() => setD(null)); }, [id]);
  return (
    <Modal title={d ? `#${d.id} · ${d.description}` : "Action"} onClose={onClose} width={720}>
      {!d ? <div className="text-muted">Loading…</div> : <>
        <div style={{ display: "flex", gap: 8, flexWrap: "wrap", marginBottom: 12 }}>
          <span className={`badge ${STATUS_BADGE[d.status]}`}>{STATUS_LABEL[d.status] ?? d.status}</span>
          <span className="meta-chip">{d.server}{d.location ? ` · ${d.location}` : ""}</span>
          <span className="meta-chip">{d.source === "rule" ? "proposed by a rule" : d.source === "schedule" ? "started by a schedule" : `requested by ${d.requested_by ?? "?"}`}</span>
        </div>
        {d.reason && <p style={{ fontSize: 13 }}>{d.reason}</p>}
        {d.output && <pre className="mono" style={{ fontSize: 12, background: "var(--bg3)", padding: 10, borderRadius: 10, whiteSpace: "pre-wrap" }}>{d.output}</pre>}
        <div className="panel-title" style={{ fontSize: 14, margin: "12px 0 6px" }}>Audit trail</div>
        <div className="table-wrap"><table><tbody>{d.events.map((e, i) => (
          <tr key={i}><td className="text-muted" style={{ whiteSpace: "nowrap", fontSize: 12 }}>{fmtDateTime(e.at)}</td>
            <td><span className={`badge ${STATUS_BADGE[e.kind] ?? (e.kind === "held" ? "badge-warning" : "badge-info")}`}>{e.kind}</span></td>
            <td style={{ fontSize: 13 }}>{e.user ? <b>{e.user}</b> : <span className="text-muted">{e.kind === "requested" ? "rule" : "agent"}</span>} {e.message}</td></tr>))}</tbody></table></div>
      </>}
      <div className="modal-footer"><button className="btn btn-ghost" onClick={onClose}>Close</button></div>
    </Modal>
  );
}

export default function Automation() {
  const [d, setD] = useState<Out | null>(null);
  const [flash, setFlash] = useState<{ kind: string; msg: string } | null>(null);
  const [tab, setTab] = useState<"approvals" | "history" | "rules" | "schedules" | "servers">("approvals");
  const [form, setForm] = useState<"request" | "rule" | "schedule" | { rule: Rule } | { schedule: Schedule } | null>(null);
  const [view, setView] = useState<number | null>(null);
  const [busy, setBusy] = useState<number | null>(null);
  const load = useCallback(() => api<Out>("/automation").then(setD).catch((e) => setFlash({ kind: "danger", msg: e.message })), []);
  usePoll(load, 10000);

  async function act(a: Act, what: "approve" | "reject" | "cancel") {
    let note = "";
    if (what !== "approve") {
      const n = prompt(what === "reject" ? "Reason for rejecting (optional):" : "Reason for cancelling (optional):", "");
      if (n === null) return;
      note = n;
    } else if (!confirm(`Approve: ${a.description} on ${a.server}?\n\nThe server's agent will do it within about 15 seconds.`)) return;
    setBusy(a.id);
    try {
      await api(`/automation/actions/${a.id}/${what}`, { method: "POST", body: what === "approve" ? undefined : { note } });
      setFlash({ kind: "success", msg: `#${a.id} ${what === "approve" ? "approved" : what === "reject" ? "rejected" : "cancelled"}.` });
      load();
    } catch (e) { setFlash({ kind: "danger", msg: e instanceof Error ? e.message : "Failed" }); }
    finally { setBusy(null); }
  }
  const fail = (e: unknown) => setFlash({ kind: "danger", msg: e instanceof Error ? e.message : "Failed" });
  async function removeAction(a: Act) {
    if (!confirm(`Delete #${a.id} (${a.description}) and its audit trail?`)) return;
    try { await api(`/automation/actions/${a.id}`, { method: "DELETE" }); setFlash({ kind: "success", msg: `#${a.id} deleted.` }); load(); } catch (e) { fail(e); }
  }
  async function clearFinished() {
    if (!confirm("Delete every finished action (done, failed, rejected, cancelled, expired) and its audit trail?")) return;
    try { const r = await api<{ deleted: number }>("/automation/actions?scope=finished", { method: "DELETE" }); setFlash({ kind: "success", msg: `${r.deleted} action(s) deleted.` }); load(); } catch (e) { fail(e); }
  }
  async function removeSchedule(x: Schedule) {
    if (!confirm(`Delete the schedule '${x.name}'?`)) return;
    try { await api(`/automation/schedules/${x.id}`, { method: "DELETE" }); load(); } catch (e) { fail(e); }
  }
  async function runNow(x: Schedule) {
    if (!confirm(`Run '${x.name}' now?\n\n${x.description} on ${x.server}`)) return;
    try {
      const r = await api<Schedule & { action: Act }>(`/automation/schedules/${x.id}/run`, { method: "POST" });
      setFlash({ kind: "success", msg: `Started #${r.action.id}: ${r.action.status === "pending" ? "waiting for another admin's approval" : "sent to the agent"}.` });
      setTab("approvals"); load();
    } catch (e) { fail(e); load(); }
  }
  async function removeRule(r: Rule) {
    if (!confirm(`Delete the rule '${r.name}'?`)) return;
    try { await api(`/automation/rules/${r.id}`, { method: "DELETE" }); load(); } catch (e) { setFlash({ kind: "danger", msg: e instanceof Error ? e.message : "Failed" }); }
  }
  async function toggleTwoPerson(on: boolean) {
    try { await api("/automation/settings", { method: "PUT", body: { two_person: on } }); load(); } catch (e) { setFlash({ kind: "danger", msg: e instanceof Error ? e.message : "Failed" }); }
  }

  const s = d?.summary;
  const pending = (d?.actions ?? []).filter((a) => a.status === "pending" || a.status === "approved" || a.status === "sent");
  return (
    <>
      <div className="page-header">
        <div><h1>Automation</h1><p>Restart a PM2 app, a service or a container on servers that allow it. Every action needs an admin's approval and is logged.</p></div>
        <div style={{ display: "flex", gap: 8 }}>
          {d?.is_admin && <button className="btn btn-ghost" onClick={() => { setTab("schedules"); setForm("schedule"); }}>+ Schedule</button>}
          <button className="btn btn-primary" disabled={!d} onClick={() => setForm("request")}>+ Request action</button>
        </div>
      </div>
      {d && !d.engine.enabled && <div className="flash warning" style={{ marginBottom: 12 }}>
        The background engine is off on this server (<code>PLATFORM_ENGINE=0</code> in .env), so <b>recovery rules and schedules never fire</b>.
        Set <code>PLATFORM_ENGINE=1</code> and restart InfraPulse. Manual requests still work.</div>}
      {flash && <div className="flash-messages"><div className={`flash ${flash.kind}`}>{flash.msg}</div></div>}
      <div className="kpi-grid">
        <div className="kpi k-sunset"><div className="kpi-top"><span className="kpi-label">Waiting for approval</span><span className="kpi-icon"><Icon name="bell" /></span></div>
          <div className="kpi-value">{s?.pending ?? "—"}</div><div className="kpi-sub">{d?.two_person ? "two admins needed" : "one admin approves"}</div></div>
        <div className="kpi k-ocean"><div className="kpi-top"><span className="kpi-label">Running</span><span className="kpi-icon"><Icon name="reports" /></span></div>
          <div className="kpi-value">{s?.running ?? "—"}</div><div className="kpi-sub">approved, on the way</div></div>
        <div className="kpi k-mint"><div className="kpi-top"><span className="kpi-label">Done (30 days)</span><span className="kpi-icon"><Icon name="home" /></span></div>
          <div className="kpi-value">{s?.succeeded_30d ?? "—"}</div><div className="kpi-sub">{s?.success_rate_30d != null ? `${s.success_rate_30d}% succeeded` : "no runs yet"}</div></div>
        <div className="kpi k-red"><div className="kpi-top"><span className="kpi-label">Failed (30 days)</span><span className="kpi-icon"><Icon name="incident" /></span></div>
          <div className="kpi-value">{s?.failed_30d ?? "—"}</div><div className="kpi-sub">or refused by the agent</div></div>
        <div className="kpi k-violet"><div className="kpi-top"><span className="kpi-label">Servers opted in</span><span className="kpi-icon"><Icon name="servers" /></span></div>
          <div className="kpi-value">{s ? `${s.opted_in}/${s.servers}` : "—"}</div><div className="kpi-sub">chosen at install</div></div>
        <div className="kpi k-pink"><div className="kpi-top"><span className="kpi-label">Recovery rules</span><span className="kpi-icon"><Icon name="grid" /></span></div>
          <div className="kpi-value">{s?.rules ?? "—"}</div><div className="kpi-sub">{s?.schedules ? `${s.schedules} schedule(s) on` : "watch and restart"}</div></div>
      </div>

      <div className="panel">
        <div className="panel-head" style={{ flexWrap: "wrap", gap: 10 }}>
          <div className="filter-chips">
            {([["approvals", `Open (${pending.length})`], ["history", "History & audit"], ["rules", `Rules (${d?.rules.length ?? 0})`], ["schedules", `Schedules (${d?.schedules.length ?? 0})`], ["servers", "Servers"]] as const).map(([k, l]) => (
              <button key={k} type="button" className={`fchip${tab === k ? " active" : ""}`} onClick={() => setTab(k)}>{l}</button>))}
          </div>
          {tab === "rules" && d?.is_admin && <button className="btn btn-ghost btn-sm" onClick={() => setForm("rule")}>+ Add rule</button>}
          {tab === "schedules" && d?.is_admin && <button className="btn btn-ghost btn-sm" onClick={() => setForm("schedule")}>+ Add schedule</button>}
          {tab === "history" && d?.is_admin && d.actions.some((a) => a.can_delete) && <button className="btn btn-danger btn-sm" onClick={clearFinished}>Clear finished</button>}
        </div>

        {!d ? <div className="text-muted">Loading…</div> : tab === "approvals" || tab === "history" ? (() => {
          const rows = tab === "approvals" ? pending : d.actions;
          return rows.length === 0 ? <div className="empty-chart" style={{ minHeight: 150 }}><b>{tab === "approvals" ? "Nothing waiting" : "No actions yet"}</b>
            {s?.opted_in ? "Request an action, or add a recovery rule to have InfraPulse propose restarts." : "No server allows recovery actions yet: opt in when installing the agent (see the Servers tab)."}</div> : (
            <div className="table-wrap"><table>
              <thead><tr><th>#</th><th>Action</th><th>Server</th><th>Status</th><th className="hide-mobile">Requested</th><th className="hide-mobile">Approved</th><th /></tr></thead>
              <tbody>{rows.map((a) => (
                <tr key={a.id} style={{ cursor: "pointer" }} onClick={() => setView(a.id)}>
                  <td className="text-muted">{a.id}</td>
                  <td><b>{a.description}</b>{a.reason && <div className="text-muted" style={{ fontSize: 12, maxWidth: 380 }}>{a.reason}</div>}</td>
                  <td><Link to={`/servers/${a.table_name}`} onClick={(e) => e.stopPropagation()}>{a.server}</Link></td>
                  <td><span className={`badge ${STATUS_BADGE[a.status]}`}>{STATUS_LABEL[a.status] ?? a.status}</span>
                    {(a.status === "failed" || a.status === "expired") && a.output && <div style={{ fontSize: 11, color: "var(--red)", maxWidth: 260 }}>{a.output}</div>}
                    {a.status === "succeeded" && a.output && <div className="text-muted" style={{ fontSize: 11, maxWidth: 260 }}>{a.output}</div>}</td>
                  <td className="hide-mobile" style={{ fontSize: 12 }}>{a.source === "rule" ? "rule" : a.source === "schedule" ? `schedule${a.requested_by ? ` · ${a.requested_by}` : ""}` : a.requested_by}<div className="text-muted">{fmtAgo(a.requested_at)}</div></td>
                  <td className="hide-mobile" style={{ fontSize: 12 }}>{a.approved_by ?? (a.decided_by ? `${a.status} by ${a.decided_by}` : "—")}{a.approved_at && <div className="text-muted">{fmtAgo(a.approved_at)}</div>}</td>
                  <td onClick={(e) => e.stopPropagation()} style={{ whiteSpace: "nowrap", textAlign: "right" }}>
                    {a.can_approve && <><button className="btn btn-primary btn-sm" disabled={busy === a.id} onClick={() => act(a, "approve")}>Approve</button>{" "}
                      <button className="btn btn-ghost btn-sm" disabled={busy === a.id} onClick={() => act(a, "reject")}>Reject</button>{" "}</>}
                    {a.can_cancel && !a.can_approve && <button className="btn btn-ghost btn-sm" disabled={busy === a.id} onClick={() => act(a, "cancel")}>Cancel</button>}
                    {a.can_delete && <button className="btn btn-ghost btn-sm" title="Delete" onClick={() => removeAction(a)}>Delete</button>}
                    {a.status === "pending" && d.is_admin && !a.can_approve && d.two_person && <div className="text-muted" style={{ fontSize: 11 }}>needs another admin</div>}
                  </td>
                </tr>))}</tbody>
            </table></div>);
        })() : tab === "rules" ? (
          d.rules.length === 0 ? <div className="empty-chart" style={{ minHeight: 150 }}><b>No recovery rules</b>
            {d.is_admin ? "A rule watches one PM2 app, service or container and proposes a restart when it stays down. Approval is still required." : "Admins can add rules."}</div> : (
            <div className="table-wrap"><table>
              <thead><tr><th>Rule</th><th>Server</th><th>Watching</th><th>Now</th><th className="hide-mobile">Last proposal</th>{d.is_admin && <th />}</tr></thead>
              <tbody>{d.rules.map((r) => (
                <tr key={r.id}>
                  <td><b>{r.name}</b><div className="text-muted" style={{ fontSize: 12 }}>down {r.for_minutes} min → {r.auto_run ? "restart" : "propose"} · at most every {r.cooldown_minutes} min{r.enabled ? "" : " · off"}</div></td>
                  <td>{r.server}{!r.server_allows && <div style={{ fontSize: 11, color: "var(--yellow)" }}>server doesn't allow this action</div>}</td>
                  <td style={{ fontSize: 13 }}>{r.description}</td>
                  <td>{r.last_state ? <span className={`badge ${["online", "active", "running"].includes(r.last_state.split(" ")[0]) ? "badge-online" : "badge-offline"}`}>{r.last_state}</span> : <span className="text-muted">—</span>}
                    {r.down_since && <div style={{ fontSize: 11, color: "var(--red)" }}>down since {fmtAgo(r.down_since)}</div>}</td>
                  <td className="hide-mobile text-muted" style={{ fontSize: 12 }}>{r.last_proposed_at ? fmtAgo(r.last_proposed_at) : "never"}</td>
                  {d.is_admin && <td style={{ whiteSpace: "nowrap", textAlign: "right" }}><button className="btn btn-ghost btn-sm" onClick={() => setForm({ rule: r })}>Edit</button>{" "}
                    <button className="btn btn-danger btn-sm" onClick={() => removeRule(r)}>Delete</button></td>}
                </tr>))}</tbody>
            </table></div>)
        ) : tab === "schedules" ? (
          d.schedules.length === 0 ? <div className="empty-chart" style={{ minHeight: 150 }}><b>No schedules</b>
            {d.is_admin ? "Restart a PM2 app, service or container at a date and time: once, or every hour / day / week / month." : "Admins can add schedules."}</div> : (
            <div className="table-wrap"><table>
              <thead><tr><th>Schedule</th><th>Server</th><th>Action</th><th>Next run</th><th className="hide-mobile">Last run</th>{d.is_admin && <th />}</tr></thead>
              <tbody>{d.schedules.map((x) => (
                <tr key={x.id} style={x.enabled ? undefined : { opacity: 0.6 }}>
                  <td><b>{x.name}</b><div className="text-muted" style={{ fontSize: 12 }}>{REPEAT_LABEL[x.repeat]} · {x.auto_run ? "runs by itself" : "asks for approval"}{x.enabled ? "" : " · off"}</div></td>
                  <td>{x.server}{!x.server_allows && <div style={{ fontSize: 11, color: "var(--yellow)" }}>server doesn't allow this action</div>}</td>
                  <td style={{ fontSize: 13 }}>{x.description}</td>
                  <td style={{ fontSize: 13 }}>{x.next_run_at ? <>{fmtDateTime(x.next_run_at)}<div className="text-muted" style={{ fontSize: 11 }}>{new Date(x.next_run_at) > new Date() ? "upcoming" : "due now"}</div></> : <span className="text-muted">{x.repeat === "once" && x.last_run_at ? "done" : "—"}</span>}</td>
                  <td className="hide-mobile" style={{ fontSize: 12 }}>{x.last_run_at ? <>{fmtAgo(x.last_run_at)}<div className="text-muted" style={{ maxWidth: 240 }}>{x.last_action_id
                    ? <a href="#" onClick={(e) => { e.preventDefault(); setView(x.last_action_id); }}>{x.last_result}</a> : x.last_result}</div></> : <span className="text-muted">never</span>}</td>
                  {d.is_admin && <td style={{ whiteSpace: "nowrap", textAlign: "right" }}>
                    <button className="btn btn-primary btn-sm" onClick={() => runNow(x)}>Run now</button>{" "}
                    <button className="btn btn-ghost btn-sm" onClick={() => setForm({ schedule: x })}>Edit</button>{" "}
                    <button className="btn btn-danger btn-sm" onClick={() => removeSchedule(x)}>Delete</button></td>}
                </tr>))}</tbody>
            </table></div>)
        ) : (
          <>
            <div className="table-wrap"><table>
              <thead><tr><th>Server</th><th>Allows</th><th className="hide-mobile">Reported</th></tr></thead>
              <tbody>{d.servers.map((x) => (
                <tr key={x.table_name}>
                  <td><b>{x.system_name}</b><div className="text-muted" style={{ fontSize: 11 }}>{x.location} · {x.status}</div></td>
                  <td>{x.allowed.length ? x.allowed.map((a) => <span key={a} className="badge badge-online" style={{ marginRight: 4 }}>{d.action_types.find((t) => t.id === a)?.label ?? a}</span>)
                    : <span className="text-muted">nothing (read-only)</span>}</td>
                  <td className="hide-mobile text-muted" style={{ fontSize: 12 }}>{x.reported_at ? fmtAgo(x.reported_at) : "never: agent too old or not polling"}</td>
                </tr>))}</tbody>
            </table></div>
            <div className="field-hint" style={{ marginTop: 10 }}>
              A server only accepts actions it opted in to, chosen on the machine itself, never from here. Linux: re-run the installer and answer yes,
              or add <code>--allow-actions pm2_restart,service_restart,docker_restart</code>. Windows: InfraPulse Agent setup → Recovery actions,
              or <code>--setup … --allow-actions service_restart</code>. To opt out, reinstall without it.
            </div>
            {d.is_admin && (
              <label style={{ display: "flex", alignItems: "center", gap: 8, marginTop: 14 }}>
                <span className="toggle"><input type="checkbox" checked={d.two_person} onChange={(e) => toggleTwoPerson(e.target.checked)} /><span className="toggle-slider" /></span>
                Two-person rule: an admin can't approve an action they requested themselves</label>)}
          </>
        )}
      </div>

      {form === "request" && d && <RequestForm d={d} onClose={() => setForm(null)} onSaved={(m) => { setForm(null); setFlash({ kind: "success", msg: m }); setTab("approvals"); load(); }} />}
      {(form === "rule" || (form && typeof form === "object" && "rule" in form)) && d && <RuleForm d={d} initial={typeof form === "object" && "rule" in form ? form.rule : null}
        onClose={() => setForm(null)} onSaved={(m) => { setForm(null); setFlash({ kind: "success", msg: m }); load(); }} />}
      {(form === "schedule" || (form && typeof form === "object" && "schedule" in form)) && d && <ScheduleForm d={d} initial={typeof form === "object" && "schedule" in form ? form.schedule : null}
        onClose={() => setForm(null)} onSaved={(m) => { setForm(null); setFlash({ kind: "success", msg: m }); setTab("schedules"); load(); }} />}
      {view !== null && <DetailModal id={view} onClose={() => setView(null)} />}
    </>
  );
}
