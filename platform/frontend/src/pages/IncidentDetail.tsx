import { Fragment, useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import { Link, useParams } from "react-router-dom";
import { isoToLocal, localToIso } from "../components/NewTicket";
import { api, ApiError } from "../lib/api";
import { usePoll } from "../lib/poll";
import { useAuth } from "../lib/auth";
import { useLive } from "../lib/live";
import { fmtAgo, fmtDateTime } from "../lib/format";
import {
  fmtMinutes, LINK_KINDS, PRIORITIES, slaText, SOURCE_LABEL, STATUSES, SUPPRESSED_LABEL, subjectLink, TYPES,
  type Incident, type SlaClock, type TicketMeta,
} from "../lib/incidents";
import { SevBadge, StatusBadge, TypeBadge } from "./Incidents";
import { CustomFieldInputs, customText, type CustomValues } from "../components/CustomFields";
import type { FieldDef } from "../lib/incidents";
import { STATUS_COLOR } from "../components/TicketCharts";

type LinkRow = { id: number; kind: string; forward: boolean; label: string;
  ticket: { id: number; title: string; severity: string; status: string; ticket_status: string; ticket_type: string } };
type Detail = {
  incident: Incident;
  events: { at: string; kind: string; message: string; user: string | null }[];
  deliveries: { at: string; channel: string; kind: string; success: boolean; error: string | null }[];
  related?: { id: number; title: string; severity: Incident["severity"]; status: Incident["status"]; source: string; opened_at: string }[];
  attachments: { id: number; filename: string; content_type: string; size: number; uploaded_by: string | null; uploaded_at: string; can_delete: boolean }[];
  watchers: { id: number; username: string }[]; watching: boolean; links: LinkRow[]; can_approve: boolean;
  tasks?: { id: number; title: string; done: boolean; assignee_id: number | null; assignee: string | null; done_by: string | null; done_at: string | null }[];
  time_logs?: { id: number; user: string | null; minutes: number; note: string; at: string; can_delete: boolean }[];
  fields?: FieldDef[];
};
const KIND_LABEL: Record<string, string> = {
  related: "Grouped", opened: "Opened", acknowledged: "Acknowledged", assigned: "Assignment", note: "Internal note", resolved: "Resolved",
  notified: "Notified", notify_failed: "Notification failed", escalated: "Escalated", unsuppressed: "Notifications resumed",
  reply: "Reply to requester", status: "Status", updated: "Edited", linked: "Link", merged: "Merged", attachment: "File",
  approval: "Approval", sla_breached: "SLA breached", emailed: "Email sent", email_failed: "Email failed", closed: "Closed", csat: "Rating",
  task: "Task", time: "Time",
};
const kb = (n: number) => (n >= 1024 * 1024 ? `${(n / 1024 / 1024).toFixed(1)} MB` : `${Math.max(1, Math.round(n / 1024))} KB`);

function Clock({ label, c }: { label: string; c: SlaClock }) {
  if (!c) return <><dt>{label}</dt><dd className="text-muted">no target</dd></>;
  return <><dt>{label}</dt><dd><span className={`sla sla-${c.state}`}>{c.state === "breached" ? "⚠ " : ""}{c.state === "met" ? "✓ met" : slaText(c)}</span>
    <div className="inc-sub">due {fmtDateTime(c.due)}</div></dd></>;
}

/** How much of the target is used up, as a bar (green → orange → red). */
function SlaBar({ label, c, from }: { label: string; c: SlaClock; from: string }) {
  if (!c) return null;
  const start = new Date(from).getTime(), due = new Date(c.due).getTime();
  const span = Math.max(1, due - start);
  const used = c.state === "met" ? null
    : c.state === "breached" ? 100
    : c.minutes_left != null ? Math.min(100, Math.max(0, 100 - (c.minutes_left * 60000 * 100) / span))
    : Math.min(100, ((Date.now() - start) * 100) / span);
  const color = used == null ? "--green" : used >= 100 ? "--red" : used >= 75 ? "--orange" : c.state === "paused" ? "--violet" : "--accent";
  return (
    <div className="sla-bar">
      <div className="sla-bar-top"><span>{label}</span><span>{used == null ? "met" : `${Math.round(used)}% of target used`}</span></div>
      <div className="tc-track"><i style={{ width: `${used ?? 100}%`, background: `var(${color})` }} /></div>
    </div>
  );
}

const STATUS_BY_LABEL: Record<string, string> = Object.fromEntries(STATUSES.map((s) => [s.label, s.key]));
/** Time spent in each status, from the timeline ("Status: Open → Pending.", acknowledged, resolved, closed). */
function statusTimes(i: Incident, events: Detail["events"]): [string, number][] {
  const marks: [number, string][] = [[new Date(i.opened_at).getTime(), "new"]];
  for (const e of [...events].sort((a, b) => a.at.localeCompare(b.at))) {
    const t = new Date(e.at).getTime();
    const m = e.kind === "status" ? /→\s*([^.]+)\./.exec(e.message) : null;
    const k = m ? STATUS_BY_LABEL[m[1].trim()] : e.kind === "acknowledged" ? "open" : e.kind === "resolved" ? "resolved" : e.kind === "closed" ? "closed" : null;
    if (k && k !== marks[marks.length - 1][1]) marks.push([t, k]);
  }
  const end = i.closed_at ? new Date(i.closed_at).getTime() : Date.now();
  const out: Record<string, number> = {};
  marks.forEach(([t, k], n) => {
    if (k === "closed") return;
    const until = n + 1 < marks.length ? marks[n + 1][0] : end;
    out[k] = (out[k] ?? 0) + Math.max(0, until - t) / 60000;
  });
  return STATUSES.map((s) => [s.key, out[s.key] ?? 0] as [string, number]).filter(([, v]) => v > 0);
}

function StatusTime({ i, events }: { i: Incident; events: Detail["events"] }) {
  const rows = statusTimes(i, events);
  const total = rows.reduce((n, [, v]) => n + v, 0);
  if (!total) return null;
  const label = Object.fromEntries(STATUSES.map((s) => [s.key, s.label]));
  return (
    <div className="panel">
      <div className="panel-head"><div><div className="panel-title">Time in each status · {fmtMinutes(total)}</div>
        <div className="panel-sub">From the timeline, since the ticket opened{i.closed_at ? " until it closed" : ""}.</div></div></div>
      <div className="st-time">{rows.map(([k, v]) => <i key={k} title={`${label[k]}: ${fmtMinutes(v)}`}
        style={{ width: `${(v * 100) / total}%`, background: `var(${STATUS_COLOR[k] ?? "--series-6"})` }} />)}</div>
      <div className="st-legend">{rows.map(([k, v]) => (
        <span key={k}><i style={{ background: `var(${STATUS_COLOR[k] ?? "--series-6"})` }} />{label[k]} <b>{fmtMinutes(v)}</b>
          <span className="text-muted">({Math.round((v * 100) / total)}%)</span></span>))}</div>
    </div>
  );
}

export default function IncidentDetail() {
  const { id = "" } = useParams();
  const { user } = useAuth();
  const [d, setD] = useState<Detail | null>(null);
  const [meta, setMeta] = useState<TicketMeta | null>(null);
  const [fatal, setFatal] = useState<{ status: number; msg: string } | null>(null);
  const [error, setError] = useState("");
  const [ok, setOk] = useState("");
  const [people, setPeople] = useState<{ id: number; username: string }[]>([]);
  const [mode, setMode] = useState<"reply" | "note">("note");
  const [text, setText] = useState("");
  const [statusNote, setStatusNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [editing, setEditing] = useState(false);
  const [link, setLink] = useState({ kind: "related", other: "" });
  const [mergeInto, setMergeInto] = useState("");
  const [rcEdit, setRcEdit] = useState<{ root_cause: string; workaround: string } | null>(null);
  const [taskText, setTaskText] = useState("");
  const [timeIn, setTimeIn] = useState({ minutes: "", note: "" });
  const [cfEdit, setCfEdit] = useState<CustomValues | null>(null);
  const fileRef = useRef<HTMLInputElement>(null);

  // A failed poll once the ticket is showing (backend restart, network blip) is a passing error, not a dead page.
  const loaded = useRef(false);
  useEffect(() => { loaded.current = false; setD(null); setFatal(null); }, [id]);
  const load = useCallback(() => api<Detail>(`/incidents/${id}`).then((x) => { loaded.current = true; setD(x); setError(""); setFatal(null); })
    .catch((e) => {
      const status = e instanceof ApiError ? e.status : 0;
      if (loaded.current && status !== 403 && status !== 404) setError(e.message);
      else setFatal({ status, msg: e.message });
    }), [id]);
  usePoll(load, 15000);
  useLive("incidents", load);
  useEffect(() => {
    api<{ id: number; username: string }[]>("/incidents/assignees").then(setPeople).catch(() => undefined);
    api<TicketMeta>("/tickets/meta").then(setMeta).catch(() => undefined);
  }, []);
  useEffect(() => { if (d && !d.incident.requester_email && mode === "reply") setMode("note"); }, [d, mode]);

  /** `path` is relative to this ticket ("/status"), or absolute under /api when it starts with "~" ("~/incidents/attachments/3"). */
  async function call(method: string, path: string, body?: unknown, done?: string) {
    setBusy(true); setError(""); setOk("");
    const url = path.startsWith("~") ? path.slice(1) : `/incidents/${id}${path}`;
    try { await api(url, { method, body: method === "DELETE" ? undefined : body ?? {} }); await load(); if (done) setOk(done); return true; }
    catch (e) { setError(e instanceof Error ? e.message : "Action failed"); return false; }
    finally { setBusy(false); }
  }
  const act = (path: string, body?: unknown, done?: string) => call("POST", `/${path}`, body, done);

  async function upload(files: FileList | null) {
    if (!files?.length) return;
    for (const file of Array.from(files)) {
      if (file.size > 10 * 1024 * 1024) { setError(`${file.name} is larger than 10 MB.`); continue; }
      const data = await new Promise<string>((res, rej) => {
        const r = new FileReader();
        r.onload = () => res(String(r.result).split(",", 2)[1] ?? "");
        r.onerror = () => rej(r.error);
        r.readAsDataURL(file);
      });
      await act("attachments", { filename: file.name, content_type: file.type || "application/octet-stream", data }, `Attached ${file.name}.`);
    }
    if (fileRef.current) fileRef.current.value = "";
  }

  if (fatal) return (
    <div className="panel"><div className="empty-chart">
      <b>{fatal.status === 404 ? "Ticket not found" : "Could not load the ticket"}</b>{fatal.msg}
      <Link to="/incidents" className="btn btn-ghost btn-sm" style={{ marginTop: 10 }}>Back to incidents &amp; tickets</Link>
    </div></div>
  );
  if (!d) return <div className="text-muted">Loading…</div>;

  const i = d.incident;
  const subject = subjectLink(i);
  const end = i.resolved_at ? new Date(i.resolved_at).getTime() : Date.now();
  const st = i.ticket_status;
  const resolved = i.status === "resolved";
  const closed = st === "closed";
  const canAct = !!user && user.can_act !== false;
  const needsApproval = i.ticket_type === "change" && i.approval !== "approved";
  const moves: [string, string][] = [];
  if (!closed) {
    if (st === "new") moves.push(["open", "Acknowledge"]);
    if (!resolved && st !== "in_progress") moves.push(["in_progress", "Start work"]);
    if (!resolved && st !== "pending") moves.push(["pending", "Pending"]);
    if (!resolved && st !== "on_hold") moves.push(["on_hold", "On hold"]);
    if (resolved && i.manual) moves.push(["open", "Reopen"]);
    if (resolved) moves.push(["closed", "Close"]);
  }

  return (
    <>
      <Link to="/incidents" className="sd-back">← All incidents &amp; tickets</Link>
      <div className="page-header">
        <div>
          <div className="inc-head"><SevBadge s={i.severity} /><TypeBadge t={i.ticket_type} label={i.type_label} /><StatusBadge s={st} />
            <span className="text-muted">#{i.id}</span>
            {i.category && <span className="text-muted">· {i.category}</span>}
            {i.tags.map((t) => <Link key={t} to={`/incidents?tag=${encodeURIComponent(t)}`} className="tag-chip">#{t}</Link>)}</div>
          <h1>{i.title}</h1>
          <p>{i.manual ? <>Raised by {i.created_by ?? "?"}{i.requester_name || i.requester_email ? <> for {i.requester_name || i.requester_email}</> : null}</>
            : <>{SOURCE_LABEL[i.source]} · {i.rule_label}</>} · opened {fmtAgo(i.opened_at)}
            {subject && <> · <Link to={subject}>Open {SOURCE_LABEL[i.source].toLowerCase()}</Link></>}</p>
        </div>
        {canAct && !closed && (
          <div className="inc-actions">
            {moves.map(([to, label]) => (
              <button key={to + label} type="button" className={`btn ${to === "open" && st === "new" ? "btn-primary" : "btn-ghost"}`}
                      disabled={busy || (to === "in_progress" && needsApproval)} title={to === "in_progress" && needsApproval ? "Needs approval first" : undefined}
                      onClick={() => act("status", { status: to, note: statusNote }, `Status: ${label}.`).then((x) => x && setStatusNote(""))}>{label}</button>))}
            {!resolved && !!meta?.teams?.length && (
              <select aria-label="Team" value={i.team_id ?? ""} disabled={busy}
                      onChange={(e) => act("team", { team_id: e.target.value ? Number(e.target.value) : null, pick: true })}>
                <option value="">No team</option>
                {meta.teams.map((t) => <option key={t.id} value={t.id}>{t.name}</option>)}
              </select>)}
            {!resolved && (
              <select aria-label="Assign to" value={i.assigned_to ?? ""} disabled={busy}
                      onChange={(e) => act("assign", { user_id: e.target.value ? Number(e.target.value) : null })}>
                <option value="">Unassigned</option>
                {people.map((p) => <option key={p.id} value={p.id}>{p.username}{p.id === user?.id ? " (me)" : ""}</option>)}
              </select>)}
            <button type="button" className="btn btn-ghost" disabled={busy} onClick={() => act("watch", { watching: !d.watching })}>
              {d.watching ? "★ Watching" : "☆ Watch"}</button>
            <button type="button" className="btn btn-ghost" onClick={() => setEditing(true)}>Edit</button>
          </div>
        )}
      </div>
      {error && <div className="flash-messages"><div className="flash danger">{error}</div></div>}
      {ok && <div className="flash-messages"><div className="flash success">{ok}</div></div>}
      {i.merged_into && <div className="flash-messages"><div className="flash info">Merged into <Link to={`/incidents/${i.merged_into}`}>#{i.merged_into}</Link>. Follow that ticket.</div></div>}
      {closed && <div className="flash-messages"><div className="flash info">Closed {fmtAgo(i.closed_at!)}. To follow up, create a new ticket and link it to this one.</div></div>}
      {i.suppressed && !resolved && (
        <div className="flash-messages"><div className="flash warning">Nobody was notified: {SUPPRESSED_LABEL[i.suppressed].toLowerCase()}.</div></div>
      )}

      <div className="inc-grid">
        <div className="st-col" style={{ display: "flex", flexDirection: "column", gap: 16 }}>
          <div className="panel">
            <div className="panel-head"><div className="panel-title">{i.manual ? "Description" : "What happened"}</div></div>
            <div className="inc-detail">{i.detail || "—"}</div>
            {resolved && i.resolution && (
              <div className="flash success" style={{ marginTop: 14 }}>
                <span><b>{i.auto_resolved ? "Resolved automatically" : `Resolved by ${i.resolved_by ?? "?"}`}:</b> {i.resolution}</span>
              </div>
            )}
          </div>

          <StatusTime i={i} events={d.events} />

          {(!!d.tasks?.length || (canAct && !closed)) && (() => {
            const tasks = d.tasks ?? [];
            const done = tasks.filter((t) => t.done).length;
            return (
              <div className="panel">
                <div className="panel-head"><div><div className="panel-title">Checklist{tasks.length ? ` · ${done}/${tasks.length}` : ""}</div>
                  <div className="panel-sub">Steps to finish this ticket. Anyone working it can tick them off.</div></div></div>
                {tasks.length > 0 && <div className="hbar" style={{ marginBottom: 10 }}><span style={{ width: `${(done / tasks.length) * 100}%` }} /></div>}
                {tasks.map((t) => (
                  <div key={t.id} className="inc-check" style={{ display: "flex", alignItems: "center", gap: 8, padding: "4px 0" }}>
                    <input type="checkbox" checked={t.done} disabled={busy || !canAct || closed} aria-label={t.title}
                           onChange={(e) => call("PATCH", `~/incidents/tasks/${t.id}`, { done: e.target.checked })} />
                    <span style={{ flex: 1, textDecoration: t.done ? "line-through" : undefined, opacity: t.done ? 0.65 : 1 }}>{t.title}
                      {t.done && t.done_by && <span className="inc-sub"> · {t.done_by}, {fmtAgo(t.done_at!)}</span>}</span>
                    {canAct && !closed && <select aria-label={`Owner of ${t.title}`} value={t.assignee_id ?? ""} style={{ width: "auto", height: 28 }}
                      onChange={(e) => call("PATCH", `~/incidents/tasks/${t.id}`, { assignee_id: e.target.value ? Number(e.target.value) : null })}>
                      <option value="">—</option>{people.map((p) => <option key={p.id} value={p.id}>{p.username}</option>)}</select>}
                    {canAct && !closed && <button type="button" className="btn btn-ghost btn-sm" aria-label={`Remove ${t.title}`} disabled={busy}
                      onClick={() => call("DELETE", `~/incidents/tasks/${t.id}`, undefined)}>✕</button>}
                  </div>))}
                {canAct && !closed && (
                  <form style={{ display: "flex", gap: 8, marginTop: 8 }} onSubmit={async (e: FormEvent) => { e.preventDefault();
                    if (await act("tasks", { title: taskText })) setTaskText(""); }}>
                    <input value={taskText} onChange={(e) => setTaskText(e.target.value)} placeholder="Add a step, e.g. Image the laptop" maxLength={300} aria-label="New task" />
                    <button type="submit" className="btn btn-ghost" disabled={busy || !taskText.trim()}>Add</button>
                  </form>)}
              </div>);
          })()}

          {i.ticket_type === "change" && (
            <div className="panel">
              <div className="panel-head"><div><div className="panel-title">Change approval</div>
                <div className="panel-sub">Work can start once an admin approves.</div></div></div>
              <dl className="inc-facts">
                <dt>Approval</dt><dd><span className={`sla sla-${i.approval === "approved" ? "met" : i.approval === "rejected" ? "breached" : "due_soon"}`}>
                  {i.approval ? i.approval[0].toUpperCase() + i.approval.slice(1) : "Not requested"}</span>
                  {i.approved_by && <span className="inc-sub"> by {i.approved_by}, {fmtAgo(i.approved_at!)}</span>}</dd>
                <dt>Planned</dt><dd>{i.planned_start ? fmtDateTime(i.planned_start) : "—"} → {i.planned_end ? fmtDateTime(i.planned_end) : "—"}</dd>
              </dl>
              {canAct && !closed && (
                <div className="panel-actions" style={{ gap: 8 }}>
                  {d.can_approve && i.approval === "pending" && <>
                    <button type="button" className="btn btn-primary" disabled={busy} onClick={() => act("approval", { decision: "approve", note: statusNote }, "Change approved.")}>Approve</button>
                    <button type="button" className="btn btn-ghost" disabled={busy} onClick={() => act("approval", { decision: "reject", note: statusNote }, "Change rejected.")}>Reject</button></>}
                  {(i.approval === "" || i.approval === "rejected") &&
                    <button type="button" className="btn btn-ghost" disabled={busy} onClick={() => act("approval", { decision: "request", note: statusNote }, "Approval requested.")}>Request approval</button>}
                  {!d.can_approve && i.approval === "pending" && <span className="text-muted" style={{ fontSize: 13 }}>Waiting for an admin to approve.</span>}
                </div>)}
            </div>
          )}

          {i.ticket_type === "problem" && (
            <div className="panel">
              <div className="panel-head"><div><div className="panel-title">Root cause &amp; workaround</div>
                <div className="panel-sub">Link the incidents this problem causes below ("Caused by").</div></div>
                {canAct && !closed && !rcEdit && <button type="button" className="btn btn-ghost btn-sm" onClick={() => setRcEdit({ root_cause: i.root_cause, workaround: i.workaround })}>Edit</button>}</div>
              {rcEdit ? (
                <form onSubmit={async (e: FormEvent) => { e.preventDefault(); if (await call("PATCH", "", rcEdit, "Saved.")) setRcEdit(null); }}>
                  <div className="form-group"><label htmlFor="rc">Root cause</label>
                    <textarea id="rc" rows={3} value={rcEdit.root_cause} onChange={(e) => setRcEdit({ ...rcEdit, root_cause: e.target.value })} /></div>
                  <div className="form-group"><label htmlFor="wa">Workaround</label>
                    <textarea id="wa" rows={3} value={rcEdit.workaround} onChange={(e) => setRcEdit({ ...rcEdit, workaround: e.target.value })} /></div>
                  <div className="panel-actions"><button type="button" className="btn btn-ghost" onClick={() => setRcEdit(null)}>Cancel</button>
                    <button type="submit" className="btn btn-primary" disabled={busy}>Save</button></div>
                </form>
              ) : (
                <dl className="inc-facts"><dt>Root cause</dt><dd className="inc-detail" style={{ fontWeight: 400 }}>{i.root_cause || "Not found yet"}</dd>
                  <dt>Workaround</dt><dd className="inc-detail" style={{ fontWeight: 400 }}>{i.workaround || "—"}</dd></dl>
              )}
            </div>
          )}

          {!!d.related?.length && (
            <div className="panel">
              <div className="panel-head"><div><div className="panel-title">Related incidents</div>
                <div className="panel-sub">Same server, site or hospital, opened within 10 minutes. Often one cause.</div></div></div>
              <div className="info-list">
                {d.related.map((r) => (
                  <Link key={r.id} to={`/incidents/${r.id}`} className="info-item" style={{ textDecoration: "none", color: "inherit" }}>
                    <SevBadge s={r.severity} />
                    <div><b>#{r.id} {r.title}</b><span><StatusBadge s={r.status} /> · {SOURCE_LABEL[r.source] ?? r.source} · {fmtAgo(r.opened_at)}</span></div>
                  </Link>))}
              </div>
            </div>
          )}

          <div className="panel">
            <div className="panel-head"><div><div className="panel-title">Linked tickets</div>
              <div className="panel-sub">Related tickets, duplicates, the problem behind it, subtasks.</div></div></div>
            {d.links.length === 0 ? <div className="text-muted" style={{ fontSize: 13 }}>No links yet.</div> : (
              <div className="info-list">
                {d.links.map((l) => (
                  <div key={l.id} className="info-item">
                    <SevBadge s={l.ticket.severity} />
                    <div style={{ flex: 1, minWidth: 0 }}><span className="text-muted" style={{ fontSize: 12 }}>{l.label}</span>
                      <b><Link to={`/incidents/${l.ticket.id}`}>#{l.ticket.id} {l.ticket.title}</Link></b>
                      <span><TypeBadge t={l.ticket.ticket_type} /> <StatusBadge s={l.ticket.ticket_status} /></span></div>
                    {canAct && <button type="button" className="btn btn-ghost btn-sm" disabled={busy} aria-label="Remove link"
                      onClick={() => call("DELETE", `/links/${l.id}`, undefined, "Link removed.")}>✕</button>}
                  </div>))}
              </div>)}
            {canAct && (
              <form style={{ display: "flex", gap: 8, marginTop: 10, flexWrap: "wrap" }}
                    onSubmit={async (e: FormEvent) => { e.preventDefault();
                      if (await act("links", { other_id: Number(link.other), kind: link.kind }, `Linked to #${link.other}.`)) setLink({ ...link, other: "" }); }}>
                <select value={link.kind} onChange={(e) => setLink({ ...link, kind: e.target.value })} aria-label="Link type" style={{ width: "auto" }}>
                  {LINK_KINDS.map((k) => <option key={k.key} value={k.key}>{k.label}</option>)}</select>
                <input value={link.other} onChange={(e) => setLink({ ...link, other: e.target.value.replace(/\D/g, "") })} placeholder="Ticket #" aria-label="Ticket number" style={{ width: 120 }} />
                <button type="submit" className="btn btn-ghost" disabled={busy || !link.other}>Link</button>
              </form>)}
            {canAct && !resolved && (
              <form style={{ display: "flex", gap: 8, marginTop: 8, flexWrap: "wrap", alignItems: "center" }}
                    onSubmit={async (e: FormEvent) => { e.preventDefault();
                      if (window.confirm(`Merge #${i.id} into #${mergeInto}? This ticket is resolved and its watchers move to #${mergeInto}.`)
                        && await act("merge", { into_id: Number(mergeInto) }, `Merged into #${mergeInto}.`)) setMergeInto(""); }}>
                <span className="text-muted" style={{ fontSize: 13 }}>Duplicate? Merge into</span>
                <input value={mergeInto} onChange={(e) => setMergeInto(e.target.value.replace(/\D/g, ""))} placeholder="Ticket #" aria-label="Merge into ticket number" style={{ width: 120 }} />
                <button type="submit" className="btn btn-ghost" disabled={busy || !mergeInto}>Merge</button>
              </form>)}
          </div>

          <div className="panel">
            <div className="panel-head"><div className="panel-title">Conversation &amp; timeline</div></div>
            <ul className="timeline">
              {d.events.map((e, n) => (
                <li key={n} className={`k-${e.kind}`}><i />
                  <div className="tl-top"><span className="tl-kind">{KIND_LABEL[e.kind] ?? e.kind}</span>
                    {e.user && <span>by {e.user}</span>}<span className="tl-time" title={fmtDateTime(e.at)}>{fmtAgo(e.at)}</span></div>
                  {e.message && <div className="tl-msg">{e.message}</div>}
                </li>
              ))}
            </ul>
            {canAct && !closed && (
              <form onSubmit={async (e: FormEvent) => { e.preventDefault();
                if (await act(mode, { message: text }, mode === "reply" ? "Reply sent to the requester." : "Note added.")) setText(""); }}>
                <div className="reply-tabs">
                  <button type="button" className={`fchip${mode === "note" ? " active" : ""}`} onClick={() => setMode("note")}>Internal note</button>
                  <button type="button" className={`fchip${mode === "reply" ? " active" : ""}`} onClick={() => setMode("reply")} disabled={!i.requester_email}
                          title={i.requester_email ? `Emailed to ${i.requester_email}` : "Add a requester email to reply"}>Reply to requester</button>
                  {!!meta?.canned.length && (
                    <select aria-label="Insert canned response" value="" style={{ width: "auto", height: 30, marginLeft: "auto" }}
                            onChange={(e) => { const c = meta.canned.find((x) => String(x.id) === e.target.value); if (c) setText((t) => (t ? `${t}\n\n` : "") + c.body); }}>
                      <option value="">Canned response…</option>{meta.canned.map((c) => <option key={c.id} value={c.id}>{c.title}</option>)}
                    </select>)}
                </div>
                <textarea rows={3} value={text} onChange={(e) => setText(e.target.value)} maxLength={8000} aria-label={mode === "reply" ? "Reply" : "Note"}
                          placeholder={mode === "reply" ? `Emailed to ${i.requester_email}` : "Only the team sees this"} />
                <div className="panel-actions"><button type="submit" className="btn btn-primary" disabled={busy || !text.trim()}>
                  {mode === "reply" ? "Send reply" : "Add note"}</button></div>
              </form>)}
          </div>
        </div>

        <div style={{ display: "flex", flexDirection: "column", gap: 16 }}>
          {(i.sla.response || i.sla.resolve) && (
            <div className="panel">
              <div className="panel-head"><div><div className="panel-title">SLA</div>
                <div className="panel-sub">Targets for {i.severity} priority. Pending and on hold pause the resolution clock.</div></div></div>
              <dl className="inc-facts"><Clock label="First response" c={i.sla.response} /><Clock label="Resolution" c={i.sla.resolve} /></dl>
              <SlaBar label="First response" c={i.sla.response} from={i.opened_at} />
              <SlaBar label="Resolution" c={i.sla.resolve} from={i.opened_at} />
            </div>)}

          <div className="panel">
            <div className="panel-head"><div className="panel-title">Details</div></div>
            <dl className="inc-facts">
              <dt>Type</dt><dd>{i.type_label}</dd>
              <dt>Priority</dt><dd style={{ textTransform: "capitalize" }}>{i.severity}</dd>
              <dt>Status</dt><dd>{i.status_label}</dd>
              <dt>Category</dt><dd>{i.category || "—"}</dd>
              <dt>Team</dt><dd>{i.team ?? "—"}</dd>
              <dt>Owner</dt><dd>{i.assignee ?? "—"}</dd>
              {!!i.time_spent && <><dt>Time spent</dt><dd>{fmtMinutes(i.time_spent)}</dd></>}
              {(i.requester_name || i.requester_email) && <><dt>Requester</dt><dd>{i.requester_name}{i.requester_email && <div className="inc-sub">{i.requester_email}</div>}</dd></>}
              {i.due_at && <><dt>Due</dt><dd className={!resolved && new Date(i.due_at).getTime() < Date.now() ? "sla sla-breached" : ""}>{fmtDateTime(i.due_at)}</dd></>}
              <dt>Opened</dt><dd>{fmtDateTime(i.opened_at)}</dd>
              <dt>Age</dt><dd>{fmtMinutes((end - new Date(i.opened_at).getTime()) / 60000)}{resolved ? "" : " so far"}</dd>
              <dt>First response</dt><dd>{i.first_response_at ? fmtAgo(i.first_response_at) : i.acknowledged_at ? fmtAgo(i.acknowledged_at) : "—"}</dd>
              {!i.manual && <><dt>Last checked</dt><dd>{fmtAgo(i.last_seen_at)}</dd></>}
              {i.peak_value != null && <><dt>Peak value</dt><dd>{i.peak_value}</dd></>}
              {!i.manual && <><dt>Notified</dt><dd>{i.notified_at ? fmtAgo(i.notified_at) : "—"}</dd></>}
              {i.escalated_at && <><dt>Escalated</dt><dd>{fmtAgo(i.escalated_at)}</dd></>}
              {!i.manual && <><dt>Key</dt><dd className="mono" style={{ fontSize: 11, fontWeight: 400 }}>{i.key}</dd></>}
            </dl>
          </div>

          {!!d.fields?.length && (
            <div className="panel">
              <div className="panel-head"><div className="panel-title">More details</div>
                {canAct && !closed && !cfEdit && <button type="button" className="btn btn-ghost btn-sm" onClick={() => setCfEdit({ ...(i.custom ?? {}) })}>Edit</button>}</div>
              {cfEdit ? (
                <form onSubmit={async (e: FormEvent) => { e.preventDefault(); if (await call("PATCH", "", { custom: cfEdit }, "Saved.")) setCfEdit(null); }}>
                  <CustomFieldInputs fields={d.fields} values={cfEdit} onChange={setCfEdit} idPrefix="d-cf" />
                  <div className="panel-actions"><button type="button" className="btn btn-ghost" onClick={() => setCfEdit(null)}>Cancel</button>
                    <button type="submit" className="btn btn-primary" disabled={busy}>Save</button></div>
                </form>
              ) : (
                <dl className="inc-facts">{d.fields.map((f) => <Fragment key={f.key}><dt>{f.label}</dt><dd>{customText(f, i.custom?.[f.key])}</dd></Fragment>)}</dl>
              )}
            </div>)}

          {(canAct && !closed) || d.time_logs?.length ? (
            <div className="panel">
              <div className="panel-head"><div><div className="panel-title">Time spent{i.time_spent ? ` · ${fmtMinutes(i.time_spent)}` : ""}</div>
                <div className="panel-sub">Log work on this ticket; it adds up in Reports.</div></div></div>
              {canAct && !closed && (
                <form style={{ display: "flex", gap: 8, flexWrap: "wrap", marginBottom: 8 }} onSubmit={async (e: FormEvent) => { e.preventDefault();
                  if (await act("time", { minutes: Number(timeIn.minutes), note: timeIn.note }, `Logged ${timeIn.minutes} min.`)) setTimeIn({ minutes: "", note: "" }); }}>
                  <input type="number" min={1} max={1440} value={timeIn.minutes} onChange={(e) => setTimeIn({ ...timeIn, minutes: e.target.value })}
                         placeholder="min" aria-label="Minutes" style={{ width: 80 }} />
                  <input value={timeIn.note} onChange={(e) => setTimeIn({ ...timeIn, note: e.target.value })} placeholder="What was done (optional)"
                         maxLength={500} aria-label="Time note" style={{ flex: "1 1 140px" }} />
                  <button type="submit" className="btn btn-ghost" disabled={busy || !(Number(timeIn.minutes) > 0)}>Log</button>
                </form>)}
              {(d.time_logs ?? []).map((t) => (
                <div key={t.id} className="att"><b>{fmtMinutes(t.minutes)}</b>
                  <span style={{ flex: 1, fontSize: 13 }}>{t.note}<span className="text-muted" style={{ fontSize: 12 }}> · {t.user ?? "?"} · {fmtAgo(t.at)}</span></span>
                  {t.can_delete && !closed && <button type="button" className="btn btn-ghost btn-sm" aria-label="Remove time entry"
                    onClick={() => call("DELETE", `~/incidents/time/${t.id}`, undefined)}>✕</button>}</div>))}
            </div>) : null}

          {!resolved && canAct && (
            <form className="panel" onSubmit={async (e: FormEvent) => { e.preventDefault(); if (await act("resolve", { note: statusNote }, "Resolved.")) setStatusNote(""); }}>
              <div className="panel-head"><div><div className="panel-title">Resolve</div>
                <div className="panel-sub">{i.manual ? (i.requester_email ? "The requester gets an email with a one-click rating link." : "Add a note on what was done.")
                  : "Incidents also resolve themselves when the problem clears."}</div></div></div>
              <textarea rows={3} value={statusNote} onChange={(e) => setStatusNote(e.target.value)} placeholder="What fixed it? Also used as the note for status changes and approvals (optional)" aria-label="Resolution note" maxLength={4000} />
              <div className="panel-actions"><button type="submit" className="btn btn-primary" disabled={busy}>Mark resolved</button></div>
            </form>
          )}

          <div className="panel">
            <div className="panel-head"><div className="panel-title">Files</div>
              {canAct && !closed && <><button type="button" className="btn btn-ghost btn-sm" onClick={() => fileRef.current?.click()} disabled={busy}>+ Attach</button>
                <input ref={fileRef} type="file" multiple hidden onChange={(e) => upload(e.target.files)} /></>}</div>
            {d.attachments.length === 0 ? <div className="text-muted" style={{ fontSize: 13 }}>No files. Up to 10 MB each (screenshots, logs, quotes).</div> : (
              <div className="att-list">{d.attachments.map((a) => (
                <div key={a.id} className="att">
                  <a href={`/api/incidents/attachments/${a.id}`} download={a.filename}>{a.filename}</a>
                  <span className="text-muted" style={{ fontSize: 12 }}>{kb(a.size)} · {a.uploaded_by ?? "?"} · {fmtAgo(a.uploaded_at)}</span>
                  {a.can_delete && !closed && <button type="button" className="btn btn-ghost btn-sm" aria-label={`Remove ${a.filename}`}
                    onClick={() => window.confirm(`Remove ${a.filename}?`) && call("DELETE", `~/incidents/attachments/${a.id}`, undefined, "File removed.")}>✕</button>}
                </div>))}</div>)}
          </div>

          <div className="panel">
            <div className="panel-head"><div><div className="panel-title">Watchers</div>
              <div className="panel-sub">Get an email when this ticket changes. The owner always does.</div></div></div>
            <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
              {d.watchers.length === 0 && <span className="text-muted" style={{ fontSize: 13 }}>Nobody yet.</span>}
              {d.watchers.map((w) => <span key={w.id} className="tag-chip" style={{ height: 26, fontSize: 12 }}>{w.username}
                {canAct && <button type="button" aria-label={`Remove ${w.username}`} style={{ border: 0, background: "none", cursor: "pointer", color: "inherit", padding: "0 0 0 6px" }}
                  onClick={() => act("watch", { user_id: w.id, watching: false })}>✕</button>}</span>)}
            </div>
            {canAct && (
              <select aria-label="Add watcher" value="" style={{ marginTop: 10 }}
                      onChange={(e) => e.target.value && act("watch", { user_id: Number(e.target.value), watching: true })}>
                <option value="">+ Add a watcher…</option>
                {people.filter((p) => !d.watchers.some((w) => w.id === p.id)).map((p) => <option key={p.id} value={p.id}>{p.username}</option>)}
              </select>)}
          </div>

          {(i.csat_score != null || (resolved && i.requester_email && i.manual)) && (
            <div className="panel">
              <div className="panel-head"><div className="panel-title">Requester rating</div></div>
              {i.csat_score != null ? (<>
                <div style={{ fontSize: 22 }} aria-label={`${i.csat_score} out of 5`}>{"★".repeat(i.csat_score)}<span className="text-muted">{"★".repeat(5 - i.csat_score)}</span></div>
                {i.csat_comment && <div className="inc-detail" style={{ marginTop: 6 }}>“{i.csat_comment}”</div>}
                <div className="inc-sub">{fmtAgo(i.csat_at!)}</div></>)
                : <div className="text-muted" style={{ fontSize: 13 }}>Rating link sent with the resolution email; no rating yet.</div>}
            </div>)}

          {!!d.deliveries.length && (
            <div className="panel">
              <div className="panel-head"><div className="panel-title">Notifications</div></div>
              <table>
                <tbody>{d.deliveries.map((x, n) => (
                  <tr key={n}><td style={{ padding: "8px 6px" }}>{x.success ? "✅" : "❌"}</td>
                    <td style={{ padding: "8px 6px" }}><b>{x.channel}</b><div className="inc-sub">{x.kind} · {fmtAgo(x.at)}</div>
                      {x.error && <div className="inc-sub" style={{ color: "var(--red)" }}>{x.error}</div>}</td></tr>))}</tbody>
              </table>
            </div>)}
        </div>
      </div>
      {editing && <EditTicket i={i} meta={meta} busy={busy} onClose={() => setEditing(false)}
                              onSave={async (body) => { if (await call("PATCH", "", body, "Saved.")) setEditing(false); }} />}
    </>
  );
}

function EditTicket({ i, meta, busy, onClose, onSave }: { i: Incident; meta: TicketMeta | null; busy: boolean; onClose: () => void;
  onSave: (body: Record<string, unknown>) => void }) {
  const [f, setF] = useState({
    title: i.title, detail: i.detail, ticket_type: i.ticket_type, severity: i.severity, category: i.category, tags: i.tags.join(", "),
    requester_name: i.requester_name, requester_email: i.requester_email, due_at: isoToLocal(i.due_at),
    planned_start: isoToLocal(i.planned_start), planned_end: isoToLocal(i.planned_end),
  });
  const set = <K extends keyof typeof f>(k: K, v: (typeof f)[K]) => setF((p) => ({ ...p, [k]: v }));
  const cats = (meta?.categories ?? []).filter((c) => !c.ticket_type || c.ticket_type === f.ticket_type);
  function submit(e: FormEvent) {
    e.preventDefault();
    const body: Record<string, unknown> = {
      ticket_type: f.ticket_type, severity: f.severity, category: f.category, tags: f.tags,
      requester_name: f.requester_name, requester_email: f.requester_email, due_at: localToIso(f.due_at),
    };
    if (i.manual) { body.title = f.title; body.detail = f.detail; }
    if (f.ticket_type === "change") { body.planned_start = localToIso(f.planned_start); body.planned_end = localToIso(f.planned_end); }
    onSave(body);
  }
  return (
    <div className="modal-backdrop open" onMouseDown={(e) => { if (e.target === e.currentTarget) onClose(); }}>
      <div className="modal" style={{ width: 680, maxWidth: "calc(100 * var(--vw) - 32px)" }}>
        <div className="modal-title">Edit #{i.id}</div>
        <form onSubmit={submit}>
          {i.manual ? (<>
            <div className="form-group"><label htmlFor="e-title">Title</label>
              <input id="e-title" required maxLength={300} value={f.title} onChange={(e) => set("title", e.target.value)} /></div>
            <div className="form-group"><label htmlFor="e-detail">Description</label>
              <textarea id="e-detail" rows={4} maxLength={20000} value={f.detail} onChange={(e) => set("detail", e.target.value)} /></div></>)
            : <div className="field-hint" style={{ marginBottom: 12 }}>The title and description come from monitoring.</div>}
          <div className="form-row">
            <div className="form-group"><label htmlFor="e-type">Type</label>
              <select id="e-type" value={f.ticket_type} onChange={(e) => set("ticket_type", e.target.value as never)}>
                {TYPES.map((t) => <option key={t.key} value={t.key}>{t.label}</option>)}</select></div>
            <div className="form-group"><label htmlFor="e-pri">Priority</label>
              <select id="e-pri" value={f.severity} onChange={(e) => set("severity", e.target.value as never)}>
                {(i.severity === "info" ? [...PRIORITIES, "info"] : PRIORITIES).map((p) => <option key={p} value={p}>{p[0].toUpperCase() + p.slice(1)}</option>)}</select>
              <div className="field-hint">Changing it recalculates the SLA targets.</div></div>
          </div>
          <div className="form-row">
            <div className="form-group"><label htmlFor="e-cat">Category</label>
              <input id="e-cat" list="e-cats" maxLength={80} value={f.category} onChange={(e) => set("category", e.target.value)} />
              <datalist id="e-cats">{cats.map((c) => <option key={c.id} value={c.name} />)}</datalist></div>
            <div className="form-group"><label htmlFor="e-tags">Tags</label>
              <input id="e-tags" maxLength={300} value={f.tags} onChange={(e) => set("tags", e.target.value)} placeholder="comma separated" /></div>
          </div>
          <div className="form-row">
            <div className="form-group"><label htmlFor="e-rn">Requester name</label>
              <input id="e-rn" maxLength={120} value={f.requester_name} onChange={(e) => set("requester_name", e.target.value)} /></div>
            <div className="form-group"><label htmlFor="e-re">Requester email</label>
              <input id="e-re" type="email" maxLength={200} value={f.requester_email} onChange={(e) => set("requester_email", e.target.value)} /></div>
          </div>
          <div className="form-row">
            <div className="form-group"><label htmlFor="e-due">Due</label>
              <input id="e-due" type="datetime-local" value={f.due_at} onChange={(e) => set("due_at", e.target.value)} /></div>
            {f.ticket_type === "change" && <div className="form-group"><label htmlFor="e-ps">Planned start / end</label>
              <div style={{ display: "flex", gap: 6 }}>
                <input id="e-ps" type="datetime-local" value={f.planned_start} onChange={(e) => set("planned_start", e.target.value)} aria-label="Planned start" />
                <input type="datetime-local" value={f.planned_end} onChange={(e) => set("planned_end", e.target.value)} aria-label="Planned end" /></div></div>}
          </div>
          <div className="modal-footer">
            <button type="button" className="btn btn-ghost" onClick={onClose}>Cancel</button>
            <button type="submit" className="btn btn-primary" disabled={busy}>Save</button>
          </div>
        </form>
      </div>
    </div>
  );
}
