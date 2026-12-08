/** Ticket settings, part 2: business hours, teams, auto-assignment, notifications, escalations, templates, custom fields. */
import { useState, type FormEvent, type ReactNode } from "react";
import { Link } from "react-router-dom";
import { isoToLocal, localToIso } from "./NewTicket";
import { CustomFieldInputs, RecipientPicker, type CustomValues } from "./CustomFields";
import { api } from "../lib/api";
import { fmtDateTime } from "../lib/format";
import {
  NOTIFY_EVENT_LABEL, PRIORITIES, recipientLabel, TYPES, TYPE_LABEL,
  type AssignRule, type Escalation, type FieldDef, type Hours, type Team, type Template, type TicketMeta,
} from "../lib/incidents";

type Run = (fn: () => Promise<unknown>, done: string) => Promise<boolean>;
type Props = { meta: TicketMeta; run: Run };
const DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
const MODE_LABEL = { none: "Leave it to the team", round_robin: "Round-robin", least_busy: "Least busy member" };

function Modal({ title, onClose, children }: { title: string; onClose: () => void; children: ReactNode }) {
  return (
    <div className="modal-backdrop open" onMouseDown={(e) => { if (e.target === e.currentTarget) onClose(); }}>
      <div className="modal" style={{ width: 640, maxWidth: "calc(100 * var(--vw) - 32px)", maxHeight: "calc(100 * var(--vh) - 48px)", overflowY: "auto" }}>
        <div className="modal-title">{title}</div>{children}
      </div>
    </div>
  );
}
const Footer = ({ onClose, label = "Save" }: { onClose: () => void; label?: string }) => (
  <div className="modal-footer"><button type="button" className="btn btn-ghost" onClick={onClose}>Cancel</button>
    <button type="submit" className="btn btn-primary">{label}</button></div>);
const Toggle = ({ checked, onChange, children }: { checked: boolean; onChange: (v: boolean) => void; children: ReactNode }) => (
  <label style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 10 }}>
    <span className="toggle"><input type="checkbox" checked={checked} onChange={(e) => onChange(e.target.checked)} /><span className="toggle-slider" /></span>{children}</label>);
const userName = (meta: TicketMeta, id: number | null) => (id ? meta.users?.find((u) => u.id === id)?.username ?? "?" : "");
const teamName = (meta: TicketMeta, id: number | null) => (id ? meta.teams?.find((t) => t.id === id)?.name ?? "?" : "");

// ── business hours ───────────────────────────────────────────────────────────

export function BusinessHours({ meta, run }: Props) {
  const [h, setH] = useState<Hours>(meta.hours ?? { enabled: false, tz: "Asia/Kolkata", days: [0, 1, 2, 3, 4], start: "09:00", end: "18:00", holidays: [] });
  const [hol, setHol] = useState("");
  return (
    <form className="panel" onSubmit={(e) => { e.preventDefault(); run(() => api("/tickets/hours", { method: "PUT", body: h }), "Business hours saved. They apply to tickets opened from now on."); }}>
      <div className="panel-head"><div><div className="panel-title">Business hours</div>
        <div className="panel-sub">Priorities ticked "working hours only" in the SLA table count time only inside these hours. Others run 24×7.</div></div></div>
      <Toggle checked={h.enabled} onChange={(v) => setH({ ...h, enabled: v })}>Use business hours</Toggle>
      <div className="form-group"><label>Working days</label>
        <div className="filter-chips">{DAYS.map((d, n) => (
          <button key={d} type="button" className={`fchip${h.days.includes(n) ? " active" : ""}`}
                  onClick={() => setH({ ...h, days: h.days.includes(n) ? h.days.filter((x) => x !== n) : [...h.days, n].sort() })}>{d}</button>))}</div></div>
      <div className="form-row">
        <div className="form-group"><label htmlFor="bh-s">From</label><input id="bh-s" type="time" value={h.start} onChange={(e) => setH({ ...h, start: e.target.value })} /></div>
        <div className="form-group"><label htmlFor="bh-e">To</label><input id="bh-e" type="time" value={h.end} onChange={(e) => setH({ ...h, end: e.target.value })} /></div>
        <div className="form-group"><label htmlFor="bh-tz">Time zone</label><input id="bh-tz" value={h.tz} onChange={(e) => setH({ ...h, tz: e.target.value })} placeholder="Asia/Kolkata" /></div>
      </div>
      <div className="form-group"><label htmlFor="bh-h">Holidays (no SLA time counted)</label>
        <div style={{ display: "flex", gap: 6, flexWrap: "wrap", marginBottom: 6 }}>
          {h.holidays.map((d) => <span key={d} className="tag-chip" style={{ height: 26, fontSize: 12 }}>{d}
            <button type="button" aria-label={`Remove ${d}`} style={{ border: 0, background: "none", cursor: "pointer", color: "inherit", padding: "0 0 0 6px" }}
                    onClick={() => setH({ ...h, holidays: h.holidays.filter((x) => x !== d) })}>✕</button></span>)}</div>
        <div style={{ display: "flex", gap: 6 }}><input id="bh-h" type="date" value={hol} onChange={(e) => setHol(e.target.value)} style={{ width: 180 }} />
          <button type="button" className="btn btn-ghost" disabled={!hol} onClick={() => { if (!h.holidays.includes(hol)) setH({ ...h, holidays: [...h.holidays, hol].sort() }); setHol(""); }}>Add</button></div></div>
      <div className="panel-actions"><button type="submit" className="btn btn-primary">Save hours</button></div>
    </form>
  );
}

// ── teams ────────────────────────────────────────────────────────────────────

export function Teams({ meta, run }: Props) {
  const [edit, setEdit] = useState<Partial<Team> & { members?: { id: number; username: string }[] } | null>(null);
  const [memberIds, setMemberIds] = useState<number[]>([]);
  const open = (t: Team | null) => { setEdit(t ?? { name: "", description: "", email: "", lead_id: null, assign_mode: "round_robin" }); setMemberIds(t?.members.map((m) => m.id) ?? []); };
  async function save(e: FormEvent) {
    e.preventDefault();
    if (!edit) return;
    const body = { name: edit.name, description: edit.description ?? "", email: edit.email ?? "", lead_id: edit.lead_id ?? null,
      assign_mode: edit.assign_mode ?? "none", members: memberIds };
    if (await run(() => api(edit.id ? `/tickets/teams/${edit.id}` : "/tickets/teams", { method: edit.id ? "PUT" : "POST", body }), `Team '${edit.name}' saved.`)) setEdit(null);
  }
  return (
    <div className="panel">
      <div className="panel-head"><div><div className="panel-title">Teams</div>
        <div className="panel-sub">Groups that own tickets (Helpdesk, Network, Applications…). A team can pick a member automatically for each new ticket.</div></div>
        <button type="button" className="btn btn-ghost btn-sm" onClick={() => open(null)}>+ Add team</button></div>
      {!meta.teams?.length ? <div className="text-muted" style={{ fontSize: 13 }}>No teams yet.</div> : (
        <div className="table-wrap"><table>
          <thead><tr><th>Team</th><th>Members</th><th>Picks</th><th className="hide-mobile">Lead / mailbox</th><th /></tr></thead>
          <tbody>{meta.teams.map((t) => (
            <tr key={t.id}><td><b>{t.name}</b>{t.description && <div className="inc-sub">{t.description}</div>}</td>
              <td style={{ fontSize: 13 }}>{t.members.map((m) => m.username).join(", ") || <span className="text-muted">nobody</span>}</td>
              <td style={{ fontSize: 13 }}>{MODE_LABEL[t.assign_mode]}</td>
              <td className="hide-mobile" style={{ fontSize: 13 }}>{t.lead ?? "—"}{t.email && <div className="inc-sub">{t.email}</div>}</td>
              <td style={{ whiteSpace: "nowrap", textAlign: "right" }}>
                <Link className="btn btn-ghost btn-sm" to={`/incidents?team=${t.id}`}>Tickets</Link>{" "}
                <button type="button" className="btn btn-ghost btn-sm" onClick={() => open(t)}>Edit</button>{" "}
                <button type="button" className="btn btn-danger btn-sm" onClick={() => window.confirm(`Delete team '${t.name}'? Its tickets keep their owner but lose the team.`)
                  && run(() => api(`/tickets/teams/${t.id}`, { method: "DELETE" }), "Team deleted.")}>Delete</button></td></tr>))}</tbody>
        </table></div>)}
      {edit && (
        <Modal title={edit.id ? `Edit team: ${edit.name}` : "Add team"} onClose={() => setEdit(null)}>
          <form onSubmit={save}>
            <div className="form-row">
              <div className="form-group"><label htmlFor="tm-n">Name</label><input id="tm-n" required maxLength={80} value={edit.name ?? ""} onChange={(e) => setEdit({ ...edit, name: e.target.value })} placeholder="Helpdesk" /></div>
              <div className="form-group"><label htmlFor="tm-e">Team mailbox (optional)</label><input id="tm-e" type="email" maxLength={200} value={edit.email ?? ""} onChange={(e) => setEdit({ ...edit, email: e.target.value })} placeholder="helpdesk@hospital.org" /></div>
            </div>
            <div className="form-group"><label htmlFor="tm-d">What it handles</label><input id="tm-d" maxLength={2000} value={edit.description ?? ""} onChange={(e) => setEdit({ ...edit, description: e.target.value })} placeholder="Laptops, printers, accounts" /></div>
            <div className="form-group"><label>Members</label>
              <div className="filter-chips" style={{ flexWrap: "wrap" }}>{meta.users?.map((u) => (
                <button key={u.id} type="button" className={`fchip${memberIds.includes(u.id) ? " active" : ""}`}
                        onClick={() => setMemberIds(memberIds.includes(u.id) ? memberIds.filter((x) => x !== u.id) : [...memberIds, u.id])}>{u.username}</button>))}</div></div>
            <div className="form-row">
              <div className="form-group"><label htmlFor="tm-m">New tickets go to</label>
                <select id="tm-m" value={edit.assign_mode} onChange={(e) => setEdit({ ...edit, assign_mode: e.target.value as Team["assign_mode"] })}>
                  <option value="round_robin">The next member in turn (round-robin)</option><option value="least_busy">The member with the fewest open tickets</option>
                  <option value="none">Nobody: the team picks it up</option></select></div>
              <div className="form-group"><label htmlFor="tm-l">Team lead (gets escalations)</label>
                <select id="tm-l" value={edit.lead_id ?? ""} onChange={(e) => setEdit({ ...edit, lead_id: e.target.value ? Number(e.target.value) : null })}>
                  <option value="">—</option>{meta.users?.map((u) => <option key={u.id} value={u.id}>{u.username}</option>)}</select></div>
            </div>
            <Footer onClose={() => setEdit(null)} />
          </form>
        </Modal>)}
    </div>
  );
}

// ── auto-assignment rules ────────────────────────────────────────────────────

const EMPTY_RULE = { name: "", position: 0, enabled: true, match_type: "", match_category: "", match_priority: "", match_source: "", match_keyword: "",
  team_id: null as number | null, assignee_id: null as number | null };

export function AssignRules({ meta, run }: Props) {
  const [edit, setEdit] = useState<(typeof EMPTY_RULE & { id?: number }) | null>(null);
  const rules = meta.assign_rules ?? [];
  const when = (r: AssignRule) => [r.match_type && TYPE_LABEL[r.match_type], r.match_priority && `${r.match_priority} priority`,
    r.match_category && `category ${r.match_category}`, r.match_source && (r.match_source === "people" ? "raised by people" : r.match_source === "monitoring" ? "raised by monitoring" : r.match_source),
    r.match_keyword && `mentions ${r.match_keyword}`].filter(Boolean).join(" · ") || "every ticket";
  async function save(e: FormEvent) {
    e.preventDefault();
    if (!edit) return;
    if (await run(() => api(edit.id ? `/tickets/assign-rules/${edit.id}` : "/tickets/assign-rules", { method: edit.id ? "PUT" : "POST", body: edit }), `Rule '${edit.name}' saved.`)) setEdit(null);
  }
  return (
    <div className="panel">
      <div className="panel-head"><div><div className="panel-title">Auto-assignment</div>
        <div className="panel-sub">Checked in order when a ticket opens (also monitoring incidents); the first rule that matches decides. Choosing a team or person on the form skips this.</div></div>
        <button type="button" className="btn btn-ghost btn-sm" onClick={() => setEdit({ ...EMPTY_RULE, position: (rules[rules.length - 1]?.position ?? 0) + 10 })}>+ Add rule</button></div>
      {!rules.length ? <div className="text-muted" style={{ fontSize: 13 }}>No rules: tickets stay with whoever is picked on the form (or the category's default owner).</div> : (
        <div className="table-wrap"><table>
          <thead><tr><th>#</th><th>Rule</th><th>When</th><th>Goes to</th><th /></tr></thead>
          <tbody>{rules.map((r, n) => (
            <tr key={r.id} style={r.enabled ? undefined : { opacity: 0.55 }}><td className="text-muted">{n + 1}</td><td><b>{r.name}</b>{!r.enabled && <div className="inc-sub">off</div>}</td>
              <td style={{ fontSize: 13 }}>{when(r)}</td>
              <td style={{ fontSize: 13 }}>{[teamName(meta, r.team_id) && `team ${teamName(meta, r.team_id)}`, userName(meta, r.assignee_id)].filter(Boolean).join(" / ")}</td>
              <td style={{ whiteSpace: "nowrap", textAlign: "right" }}>
                <button type="button" className="btn btn-ghost btn-sm" onClick={() => setEdit({ ...r })}>Edit</button>{" "}
                <button type="button" className="btn btn-danger btn-sm" onClick={() => window.confirm(`Delete rule '${r.name}'?`)
                  && run(() => api(`/tickets/assign-rules/${r.id}`, { method: "DELETE" }), "Rule deleted.")}>Delete</button></td></tr>))}</tbody>
        </table></div>)}
      {edit && (
        <Modal title={edit.id ? `Edit rule: ${edit.name}` : "Add assignment rule"} onClose={() => setEdit(null)}>
          <form onSubmit={save}>
            <div className="form-row">
              <div className="form-group"><label htmlFor="ar-n">Name</label><input id="ar-n" required maxLength={120} value={edit.name} onChange={(e) => setEdit({ ...edit, name: e.target.value })} placeholder="Printers to Helpdesk" /></div>
              <div className="form-group" style={{ maxWidth: 130 }}><label htmlFor="ar-p">Order</label><input id="ar-p" type="number" min={0} value={edit.position} onChange={(e) => setEdit({ ...edit, position: Number(e.target.value) })} /></div>
            </div>
            <div className="panel-sub" style={{ marginBottom: 8 }}>When a new ticket matches all of these (leave empty for "any"):</div>
            <div className="form-row">
              <div className="form-group"><label htmlFor="ar-t">Type</label><select id="ar-t" value={edit.match_type} onChange={(e) => setEdit({ ...edit, match_type: e.target.value })}>
                <option value="">Any</option>{TYPES.map((t) => <option key={t.key} value={t.key}>{t.label}</option>)}</select></div>
              <div className="form-group"><label htmlFor="ar-pr">Priority</label><select id="ar-pr" value={edit.match_priority} onChange={(e) => setEdit({ ...edit, match_priority: e.target.value })}>
                <option value="">Any</option>{PRIORITIES.map((p) => <option key={p} value={p}>{p}</option>)}</select></div>
              <div className="form-group"><label htmlFor="ar-s">Raised by</label><select id="ar-s" value={edit.match_source} onChange={(e) => setEdit({ ...edit, match_source: e.target.value })}>
                <option value="">Anyone</option><option value="people">People</option><option value="monitoring">Monitoring</option>
                <option value="server">Servers</option><option value="dvr">DVRs</option><option value="check">Endpoint checks</option><option value="network">Network devices</option>
                <option value="database">Databases</option><option value="backup">Backups</option><option value="security">Security</option><option value="cloud">Cloud</option></select></div>
            </div>
            <div className="form-row">
              <div className="form-group"><label htmlFor="ar-c">Category</label><input id="ar-c" list="ar-cats" maxLength={80} value={edit.match_category} onChange={(e) => setEdit({ ...edit, match_category: e.target.value })} />
                <datalist id="ar-cats">{meta.categories.map((c) => <option key={c.id} value={c.name} />)}</datalist></div>
              <div className="form-group"><label htmlFor="ar-k">Title or description mentions</label><input id="ar-k" maxLength={120} value={edit.match_keyword} onChange={(e) => setEdit({ ...edit, match_keyword: e.target.value })} placeholder="printer, toner (any of)" /></div>
            </div>
            <div className="panel-sub" style={{ marginBottom: 8 }}>Send it to:</div>
            <div className="form-row">
              <div className="form-group"><label htmlFor="ar-tm">Team</label><select id="ar-tm" value={edit.team_id ?? ""} onChange={(e) => setEdit({ ...edit, team_id: e.target.value ? Number(e.target.value) : null })}>
                <option value="">—</option>{meta.teams?.map((t) => <option key={t.id} value={t.id}>{t.name}</option>)}</select>
                <div className="field-hint">The team's own setting then picks a member.</div></div>
              <div className="form-group"><label htmlFor="ar-u">Person</label><select id="ar-u" value={edit.assignee_id ?? ""} onChange={(e) => setEdit({ ...edit, assignee_id: e.target.value ? Number(e.target.value) : null })}>
                <option value="">—</option>{meta.users?.map((u) => <option key={u.id} value={u.id}>{u.username}</option>)}</select></div>
            </div>
            <Toggle checked={edit.enabled} onChange={(v) => setEdit({ ...edit, enabled: v })}>Rule is on</Toggle>
            <Footer onClose={() => setEdit(null)} />
          </form>
        </Modal>)}
    </div>
  );
}

// ── notifications ────────────────────────────────────────────────────────────

export function Notifications({ meta, run }: Props) {
  const [rows, setRows] = useState(meta.notify ?? {});
  const [open, setOpen] = useState<string | null>(null);
  const events = meta.notify_events ?? Object.keys(rows);
  return (
    <form className="panel" onSubmit={(e) => { e.preventDefault(); run(() => api("/tickets/notify", { method: "PUT", body: rows }), "Email rules saved."); }}>
      <div className="panel-head"><div><div className="panel-title">Who gets emails</div>
        <div className="panel-sub">For each event, the people who are emailed. Whoever made the change isn't emailed about it, and internal notes never go to the requester.
          Monitoring alerts keep using Alerts → Channels.</div></div></div>
      <div className="table-wrap"><table>
        <thead><tr><th>Event</th><th>Emailed to</th><th>On</th><th /></tr></thead>
        <tbody>{events.map((ev) => {
          const r = rows[ev] ?? { recipients: [], enabled: true };
          return (
            <tr key={ev}><td><b>{NOTIFY_EVENT_LABEL[ev] ?? ev}</b></td>
              <td style={{ fontSize: 13 }}>{open === ev ? (
                <RecipientPicker meta={meta} value={r.recipients} allowRequester={ev !== "note"} onChange={(v) => setRows({ ...rows, [ev]: { ...r, recipients: v } })} />
              ) : r.recipients.map((t) => recipientLabel(t, meta)).join(", ") || <span className="text-muted">nobody</span>}</td>
              <td><span className="toggle"><input type="checkbox" checked={r.enabled} aria-label={`${ev} on`} onChange={(e) => setRows({ ...rows, [ev]: { ...r, enabled: e.target.checked } })} /><span className="toggle-slider" /></span></td>
              <td style={{ textAlign: "right" }}><button type="button" className="btn btn-ghost btn-sm" onClick={() => setOpen(open === ev ? null : ev)}>{open === ev ? "Done" : "Change"}</button></td></tr>);
        })}</tbody>
      </table></div>
      <div className="panel-actions"><button type="submit" className="btn btn-primary">Save email rules</button></div>
    </form>
  );
}

// ── escalations ──────────────────────────────────────────────────────────────

const EMPTY_ESC = { name: "", enabled: true, match_priority: "", match_type: "", trigger: "resolve" as Escalation["trigger"], offset_minutes: -30,
  recipients: ["assignee", "team_lead"], reassign_team_id: null as number | null, raise_priority: false };

export function Escalations({ meta, run }: Props) {
  const [edit, setEdit] = useState<(typeof EMPTY_ESC & { id?: number }) | null>(null);
  const [when, setWhen] = useState<"before" | "after">("before");
  const list = meta.escalations ?? [];
  const open = (e: Escalation | null) => {
    const x = e ? { ...e } : { ...EMPTY_ESC };
    setWhen(x.offset_minutes < 0 ? "before" : "after");
    setEdit({ ...x, offset_minutes: Math.abs(x.offset_minutes) });
  };
  async function save(e: FormEvent) {
    e.preventDefault();
    if (!edit) return;
    const body = { ...edit, offset_minutes: edit.trigger !== "idle" && when === "before" ? -edit.offset_minutes : edit.offset_minutes };
    if (await run(() => api(edit.id ? `/tickets/escalations/${edit.id}` : "/tickets/escalations", { method: edit.id ? "PUT" : "POST", body }), `'${edit.name}' saved.`)) setEdit(null);
  }
  return (
    <div className="panel">
      <div className="panel-head"><div><div className="panel-title">Escalations &amp; reminders</div>
        <div className="panel-sub">Warn before an SLA is missed, escalate after, or remind the owner when a ticket goes quiet. Checked every 30 seconds by the background engine.</div></div>
        <button type="button" className="btn btn-ghost btn-sm" onClick={() => open(null)}>+ Add</button></div>
      {!list.length ? <div className="text-muted" style={{ fontSize: 13 }}>None yet. A common setup: email the team lead 30 min before the resolution target, and move the ticket to a senior team 1 h after it's missed.</div> : (
        <div className="table-wrap"><table>
          <thead><tr><th>Name</th><th>When</th><th>Then</th><th /></tr></thead>
          <tbody>{list.map((x) => (
            <tr key={x.id} style={x.enabled ? undefined : { opacity: 0.55 }}><td><b>{x.name}</b><div className="inc-sub">{[x.match_type && TYPE_LABEL[x.match_type], x.match_priority].filter(Boolean).join(" · ") || "all tickets"}</div></td>
              <td style={{ fontSize: 13 }}>{x.describe}</td>
              <td style={{ fontSize: 13 }}>{[x.recipients.length && `email ${x.recipients.map((t) => recipientLabel(t, meta)).join(", ")}`,
                x.reassign_team_id && `move to ${teamName(meta, x.reassign_team_id)}`, x.raise_priority && "raise priority"].filter(Boolean).join("; ")}</td>
              <td style={{ whiteSpace: "nowrap", textAlign: "right" }}>
                <button type="button" className="btn btn-ghost btn-sm" onClick={() => open(x)}>Edit</button>{" "}
                <button type="button" className="btn btn-danger btn-sm" onClick={() => window.confirm(`Delete '${x.name}'?`)
                  && run(() => api(`/tickets/escalations/${x.id}`, { method: "DELETE" }), "Deleted.")}>Delete</button></td></tr>))}</tbody>
        </table></div>)}
      {edit && (
        <Modal title={edit.id ? `Edit: ${edit.name}` : "Add escalation or reminder"} onClose={() => setEdit(null)}>
          <form onSubmit={save}>
            <div className="form-group"><label htmlFor="es-n">Name</label><input id="es-n" required maxLength={120} value={edit.name} onChange={(e) => setEdit({ ...edit, name: e.target.value })} placeholder="Warn lead before resolution SLA" /></div>
            <div className="form-row">
              <div className="form-group"><label htmlFor="es-t">Trigger</label>
                <select id="es-t" value={edit.trigger} onChange={(e) => setEdit({ ...edit, trigger: e.target.value as Escalation["trigger"], offset_minutes: e.target.value === "idle" ? 240 : edit.offset_minutes })}>
                  <option value="response">Response target (first reply)</option><option value="resolve">Resolution target</option><option value="idle">No activity (reminder)</option></select></div>
              <div className="form-group"><label htmlFor="es-o">{edit.trigger === "idle" ? "Quiet for (minutes)" : "Minutes"}</label>
                <div style={{ display: "flex", gap: 6 }}>
                  <input id="es-o" type="number" min={edit.trigger === "idle" ? 5 : 0} value={edit.offset_minutes} onChange={(e) => setEdit({ ...edit, offset_minutes: Number(e.target.value) })} style={{ width: 110 }} />
                  {edit.trigger !== "idle" && <select value={when} onChange={(e) => setWhen(e.target.value as "before" | "after")} aria-label="Before or after" style={{ width: "auto" }}>
                    <option value="before">before it's due</option><option value="after">after it's missed</option></select>}</div></div>
            </div>
            <div className="form-row">
              <div className="form-group"><label htmlFor="es-ty">Only for type</label><select id="es-ty" value={edit.match_type} onChange={(e) => setEdit({ ...edit, match_type: e.target.value })}>
                <option value="">Any</option>{TYPES.map((t) => <option key={t.key} value={t.key}>{t.label}</option>)}</select></div>
              <div className="form-group"><label htmlFor="es-pr">Only for priority</label><select id="es-pr" value={edit.match_priority} onChange={(e) => setEdit({ ...edit, match_priority: e.target.value })}>
                <option value="">Any</option>{PRIORITIES.map((p) => <option key={p} value={p}>{p}</option>)}</select></div>
            </div>
            <div className="form-group"><label>Email</label><RecipientPicker meta={meta} value={edit.recipients} allowRequester={false} onChange={(v) => setEdit({ ...edit, recipients: v })} /></div>
            <div className="form-row">
              <div className="form-group"><label htmlFor="es-tm">Move to team</label><select id="es-tm" value={edit.reassign_team_id ?? ""} onChange={(e) => setEdit({ ...edit, reassign_team_id: e.target.value ? Number(e.target.value) : null })}>
                <option value="">Don't move</option>{meta.teams?.map((t) => <option key={t.id} value={t.id}>{t.name}</option>)}</select></div>
            </div>
            <Toggle checked={edit.raise_priority} onChange={(v) => setEdit({ ...edit, raise_priority: v })}>Raise the priority one step</Toggle>
            <Toggle checked={edit.enabled} onChange={(v) => setEdit({ ...edit, enabled: v })}>On</Toggle>
            <Footer onClose={() => setEdit(null)} />
          </form>
        </Modal>)}
    </div>
  );
}

// ── templates & recurring tickets ────────────────────────────────────────────

type TplEdit = Omit<Template, "id" | "last_ticket_id"> & { id?: number };
const EMPTY_TPL: TplEdit = { name: "", ticket_type: "service_request", title: "", detail: "", severity: "medium", category: "", tags: "", team_id: null,
  assignee_id: null, custom: {}, tasks: [], repeat: "none", next_run_at: null };
const REPEAT_LABEL = { none: "No (template only)", daily: "Every day", weekly: "Every week", monthly: "Every month" };

export function Templates({ meta, run }: Props) {
  const [edit, setEdit] = useState<TplEdit | null>(null);
  const [tasksText, setTasksText] = useState("");
  const list = meta.templates ?? [];
  const open = (t: Template | null) => { const x = t ? { ...t } : { ...EMPTY_TPL }; setEdit(x); setTasksText(x.tasks.join("\n")); };
  async function save(e: FormEvent) {
    e.preventDefault();
    if (!edit) return;
    const body = { ...edit, tasks: tasksText.split("\n").map((x) => x.trim()).filter(Boolean) };
    if (await run(() => api(edit.id ? `/tickets/templates/${edit.id}` : "/tickets/templates", { method: edit.id ? "PUT" : "POST", body }), `Template '${edit.name}' saved.`)) setEdit(null);
  }
  const fields = (meta.fields ?? []).filter((f) => !f.ticket_type || f.ticket_type === edit?.ticket_type);
  return (
    <div className="panel">
      <div className="panel-head"><div><div className="panel-title">Templates &amp; recurring tickets</div>
        <div className="panel-sub">Templates prefill the New ticket form (fields, checklist). With a repeat, a ticket opens by itself: monthly patching, weekly backup checks, daily rounds.</div></div>
        <button type="button" className="btn btn-ghost btn-sm" onClick={() => open(null)}>+ Add template</button></div>
      {!list.length ? <div className="text-muted" style={{ fontSize: 13 }}>No templates yet.</div> : (
        <div className="table-wrap"><table>
          <thead><tr><th>Template</th><th>Creates</th><th>Repeats</th><th className="hide-mobile">Next</th><th /></tr></thead>
          <tbody>{list.map((t) => (
            <tr key={t.id}><td><b>{t.name}</b>{t.tasks.length > 0 && <div className="inc-sub">{t.tasks.length} checklist item(s)</div>}</td>
              <td style={{ fontSize: 13 }}>{TYPE_LABEL[t.ticket_type]} · {t.severity}{t.team_id ? ` · ${teamName(meta, t.team_id)}` : ""}<div className="inc-sub">{t.title || "—"}</div></td>
              <td style={{ fontSize: 13 }}>{REPEAT_LABEL[t.repeat]}</td>
              <td className="hide-mobile" style={{ fontSize: 13 }}>{t.next_run_at ? fmtDateTime(t.next_run_at) : "—"}
                {t.last_ticket_id && <div className="inc-sub"><Link to={`/incidents/${t.last_ticket_id}`}>last: #{t.last_ticket_id}</Link></div>}</td>
              <td style={{ whiteSpace: "nowrap", textAlign: "right" }}>
                <button type="button" className="btn btn-ghost btn-sm" disabled={!t.title} title={t.title ? "Open a ticket from it now" : "Needs a ticket title"}
                        onClick={() => run(() => api(`/tickets/templates/${t.id}/run`, { method: "POST" }), `Ticket opened from '${t.name}'.`)}>Open now</button>{" "}
                <button type="button" className="btn btn-ghost btn-sm" onClick={() => open(t)}>Edit</button>{" "}
                <button type="button" className="btn btn-danger btn-sm" onClick={() => window.confirm(`Delete template '${t.name}'?`)
                  && run(() => api(`/tickets/templates/${t.id}`, { method: "DELETE" }), "Template deleted.")}>Delete</button></td></tr>))}</tbody>
        </table></div>)}
      {edit && (
        <Modal title={edit.id ? `Edit template: ${edit.name}` : "Add template"} onClose={() => setEdit(null)}>
          <form onSubmit={save}>
            <div className="form-row">
              <div className="form-group"><label htmlFor="tp-n">Template name</label><input id="tp-n" required maxLength={120} value={edit.name} onChange={(e) => setEdit({ ...edit, name: e.target.value })} placeholder="New joiner setup" /></div>
              <div className="form-group"><label htmlFor="tp-ty">Type</label><select id="tp-ty" value={edit.ticket_type} onChange={(e) => setEdit({ ...edit, ticket_type: e.target.value as Template["ticket_type"] })}>
                {TYPES.map((t) => <option key={t.key} value={t.key}>{t.label}</option>)}</select></div>
            </div>
            <div className="form-group"><label htmlFor="tp-ti">Ticket title</label><input id="tp-ti" maxLength={300} value={edit.title} onChange={(e) => setEdit({ ...edit, title: e.target.value })} placeholder="Monthly patching {date}" />
              <div className="field-hint">{"{date}"} becomes the day the ticket opens.</div></div>
            <div className="form-group"><label htmlFor="tp-d">Description</label><textarea id="tp-d" rows={3} maxLength={20000} value={edit.detail} onChange={(e) => setEdit({ ...edit, detail: e.target.value })} /></div>
            <div className="form-row">
              <div className="form-group"><label htmlFor="tp-p">Priority</label><select id="tp-p" value={edit.severity} onChange={(e) => setEdit({ ...edit, severity: e.target.value })}>
                {PRIORITIES.map((p) => <option key={p} value={p}>{p}</option>)}</select></div>
              <div className="form-group"><label htmlFor="tp-c">Category</label><input id="tp-c" list="tp-cats" maxLength={80} value={edit.category} onChange={(e) => setEdit({ ...edit, category: e.target.value })} />
                <datalist id="tp-cats">{meta.categories.map((c) => <option key={c.id} value={c.name} />)}</datalist></div>
              <div className="form-group"><label htmlFor="tp-tg">Tags</label><input id="tp-tg" maxLength={400} value={edit.tags} onChange={(e) => setEdit({ ...edit, tags: e.target.value })} placeholder="comma separated" /></div>
            </div>
            <div className="form-row">
              <div className="form-group"><label htmlFor="tp-tm">Team</label><select id="tp-tm" value={edit.team_id ?? ""} onChange={(e) => setEdit({ ...edit, team_id: e.target.value ? Number(e.target.value) : null })}>
                <option value="">Automatic</option>{meta.teams?.map((t) => <option key={t.id} value={t.id}>{t.name}</option>)}</select></div>
              <div className="form-group"><label htmlFor="tp-u">Person</label><select id="tp-u" value={edit.assignee_id ?? ""} onChange={(e) => setEdit({ ...edit, assignee_id: e.target.value ? Number(e.target.value) : null })}>
                <option value="">Automatic</option>{meta.users?.map((u) => <option key={u.id} value={u.id}>{u.username}</option>)}</select></div>
            </div>
            {fields.length > 0 && <CustomFieldInputs fields={fields.map((f) => ({ ...f, required: false }))} values={edit.custom as CustomValues} onChange={(v) => setEdit({ ...edit, custom: v })} idPrefix="tp-cf" />}
            <div className="form-group"><label htmlFor="tp-ts">Checklist (one per line)</label>
              <textarea id="tp-ts" rows={4} value={tasksText} onChange={(e) => setTasksText(e.target.value)} placeholder={"Create email account\nIssue laptop\nAdd to HIS"} /></div>
            <div className="form-row">
              <div className="form-group"><label htmlFor="tp-r">Open a ticket by itself</label><select id="tp-r" value={edit.repeat} onChange={(e) => setEdit({ ...edit, repeat: e.target.value as Template["repeat"] })}>
                {(Object.keys(REPEAT_LABEL) as Template["repeat"][]).map((k) => <option key={k} value={k}>{REPEAT_LABEL[k]}</option>)}</select></div>
              {edit.repeat !== "none" && <div className="form-group"><label htmlFor="tp-nx">First one at</label>
                <input id="tp-nx" type="datetime-local" required value={isoToLocal(edit.next_run_at)} onChange={(e) => setEdit({ ...edit, next_run_at: localToIso(e.target.value) })} /></div>}
            </div>
            <Footer onClose={() => setEdit(null)} />
          </form>
        </Modal>)}
    </div>
  );
}

// ── custom fields ────────────────────────────────────────────────────────────

const KIND_LABEL = { text: "Text", number: "Number", select: "List", date: "Date", checkbox: "Yes / no" };
type FieldEdit = Omit<FieldDef, "options"> & { options: string };

export function Fields({ meta, run }: Props) {
  const [edit, setEdit] = useState<FieldEdit | null>(null);
  const list = meta.fields ?? [];
  async function save(e: FormEvent) {
    e.preventDefault();
    if (!edit) return;
    if (await run(() => api(edit.id ? `/tickets/fields/${edit.id}` : "/tickets/fields", { method: edit.id ? "PUT" : "POST", body: edit }), `Field '${edit.label}' saved.`)) setEdit(null);
  }
  return (
    <div className="panel">
      <div className="panel-head"><div><div className="panel-title">Custom fields</div>
        <div className="panel-sub">Extra details asked on the New ticket form and shown on the ticket (asset tag, ward, cost centre…).</div></div>
        <button type="button" className="btn btn-ghost btn-sm" onClick={() => setEdit({ key: "", label: "", kind: "text", options: "", ticket_type: "", required: false, position: (list[list.length - 1]?.position ?? 0) + 10 })}>+ Add field</button></div>
      {!list.length ? <div className="text-muted" style={{ fontSize: 13 }}>No custom fields yet.</div> : (
        <div className="table-wrap"><table>
          <thead><tr><th>Field</th><th>Kind</th><th>For</th><th>Required</th><th /></tr></thead>
          <tbody>{list.map((f) => (
            <tr key={f.id}><td><b>{f.label}</b><div className="inc-sub mono">{f.key}</div></td>
              <td style={{ fontSize: 13 }}>{KIND_LABEL[f.kind]}{f.kind === "select" && <div className="inc-sub">{f.options.join(", ")}</div>}</td>
              <td style={{ fontSize: 13 }}>{f.ticket_type ? TYPE_LABEL[f.ticket_type] : "All types"}</td>
              <td>{f.required ? "Yes" : "—"}</td>
              <td style={{ whiteSpace: "nowrap", textAlign: "right" }}>
                <button type="button" className="btn btn-ghost btn-sm" onClick={() => setEdit({ ...f, options: f.options.join(", ") })}>Edit</button>{" "}
                <button type="button" className="btn btn-danger btn-sm" onClick={() => window.confirm(`Delete field '${f.label}'? Values already saved on tickets are kept but hidden.`)
                  && run(() => api(`/tickets/fields/${f.id}`, { method: "DELETE" }), "Field deleted.")}>Delete</button></td></tr>))}</tbody>
        </table></div>)}
      {edit && (
        <Modal title={edit.id ? `Edit field: ${edit.label}` : "Add custom field"} onClose={() => setEdit(null)}>
          <form onSubmit={save}>
            <div className="form-row">
              <div className="form-group"><label htmlFor="cf-l">Label</label><input id="cf-l" required maxLength={80} value={edit.label}
                onChange={(e) => setEdit({ ...edit, label: e.target.value, key: edit.id ? edit.key : e.target.value.toLowerCase().replace(/[^a-z0-9]+/g, "_").replace(/^_+|_+$/g, "").replace(/^(\d)/, "f_$1").slice(0, 40) })} placeholder="Asset tag" /></div>
              <div className="form-group"><label htmlFor="cf-k">Key</label><input id="cf-k" required maxLength={40} pattern="[a-z][a-z0-9_]*" className="mono" value={edit.key} onChange={(e) => setEdit({ ...edit, key: e.target.value })} /></div>
            </div>
            <div className="form-row">
              <div className="form-group"><label htmlFor="cf-kd">Kind</label><select id="cf-kd" value={edit.kind} onChange={(e) => setEdit({ ...edit, kind: e.target.value as FieldDef["kind"] })}>
                {(Object.keys(KIND_LABEL) as FieldDef["kind"][]).map((k) => <option key={k} value={k}>{KIND_LABEL[k]}</option>)}</select></div>
              <div className="form-group"><label htmlFor="cf-t">For</label><select id="cf-t" value={edit.ticket_type ?? ""} onChange={(e) => setEdit({ ...edit, ticket_type: e.target.value })}>
                <option value="">All types</option>{TYPES.map((t) => <option key={t.key} value={t.key}>{t.label}</option>)}</select></div>
              <div className="form-group" style={{ maxWidth: 110 }}><label htmlFor="cf-p">Order</label><input id="cf-p" type="number" min={0} value={edit.position ?? 0} onChange={(e) => setEdit({ ...edit, position: Number(e.target.value) })} /></div>
            </div>
            {edit.kind === "select" && <div className="form-group"><label htmlFor="cf-o">Options (comma separated)</label><input id="cf-o" required value={edit.options} onChange={(e) => setEdit({ ...edit, options: e.target.value })} placeholder="ICU, OPD, Ward 3" /></div>}
            <Toggle checked={edit.required} onChange={(v) => setEdit({ ...edit, required: v })}>Required on new tickets</Toggle>
            <Footer onClose={() => setEdit(null)} />
          </form>
        </Modal>)}
    </div>
  );
}
