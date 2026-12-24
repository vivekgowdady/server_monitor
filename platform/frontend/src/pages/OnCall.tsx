/** Operations → On-call: who is on call now, the rotation, cover (overrides) and phone numbers. Admins edit; incident users see. */
import { useCallback, useState, type FormEvent, type ReactNode } from "react";
import { Link } from "react-router-dom";
import Icon from "../components/Icon";
import { api } from "../lib/api";
import { usePoll } from "../lib/poll";
import { fmtDateTime } from "../lib/format";

type Shift = { user_id: number; starts_at: string; ends_at: string };
type Override = { id: number; user_id: number; starts_at: string; ends_at: string; note: string };
type Schedule = { id: number; name: string; timezone: string; rotation: "daily" | "weekly"; handoff_hour: number; handoff_weekday: number;
  start_date: string; members: number[]; primary: number | null; secondary: number | null; shift_start: string | null; shift_end: string | null;
  override_id: number | null; upcoming: Shift[]; overrides: Override[] };
type Person = { id: number; username: string; active: boolean; has_phone: boolean; phone: string; email: string };
type Out = { schedules: Schedule[]; people: Person[]; can_edit: boolean };
type Form = { id?: number; name: string; timezone: string; rotation: "daily" | "weekly"; handoff_hour: number; handoff_weekday: number;
  start_date: string; members: number[] };

const DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"];
const today = () => new Date().toISOString().slice(0, 10);
const pad = (n: number) => String(n).padStart(2, "0");
const localInput = (d: Date) => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
const ZONES = ["Asia/Kolkata", "UTC", "Europe/London", "Europe/Berlin", "America/New_York", "America/Los_Angeles", "Asia/Dubai", "Asia/Singapore", "Australia/Sydney"];

function Modal({ title, onClose, children }: { title: string; onClose: () => void; children: ReactNode }) {
  return (
    <div className="modal-backdrop open" onMouseDown={(e) => { if (e.target === e.currentTarget) onClose(); }}>
      <div className="modal" style={{ width: 600, maxWidth: "calc(100 * var(--vw) - 32px)", maxHeight: "calc(100 * var(--vh) - 48px)", overflowY: "auto" }}>
        <div className="modal-title">{title}</div>{children}
      </div>
    </div>
  );
}

function ScheduleModal({ init, people, onClose, onSaved }: { init: Form; people: Person[]; onClose: () => void; onSaved: (m: string) => void }) {
  const [f, setF] = useState(init);
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);
  const move = (i: number, d: number) => { const m = [...f.members]; [m[i], m[i + d]] = [m[i + d], m[i]]; setF({ ...f, members: m }); };
  const name = (id: number) => people.find((p) => p.id === id)?.username ?? `#${id}`;
  async function submit(e: FormEvent) {
    e.preventDefault(); setBusy(true); setErr("");
    try {
      await api(f.id ? `/oncall/schedules/${f.id}` : "/oncall/schedules", { method: f.id ? "PUT" : "POST", body: f });
      onSaved(`Schedule "${f.name}" saved.`);
    } catch (ex) { setErr(ex instanceof Error ? ex.message : "Could not save"); } finally { setBusy(false); }
  }
  return (
    <Modal title={f.id ? `Edit ${init.name}` : "New on-call schedule"} onClose={onClose}>
      <form onSubmit={submit}>
        <div className="grid-2">
          <div className="form-group"><label htmlFor="o-name">Name</label><input id="o-name" required maxLength={120} value={f.name} placeholder="Infrastructure on call" onChange={(e) => setF({ ...f, name: e.target.value })} /></div>
          <div className="form-group"><label htmlFor="o-tz">Time zone</label>
            <input id="o-tz" list="o-zones" required value={f.timezone} onChange={(e) => setF({ ...f, timezone: e.target.value })} />
            <datalist id="o-zones">{ZONES.map((z) => <option key={z} value={z} />)}</datalist></div>
        </div>
        <div className="grid-2">
          <div className="form-group"><label htmlFor="o-rot">Hand over</label>
            <select id="o-rot" value={f.rotation} onChange={(e) => setF({ ...f, rotation: e.target.value as Form["rotation"] })}>
              <option value="weekly">Weekly</option><option value="daily">Daily</option></select></div>
          <div className="form-group"><label htmlFor="o-hour">At</label>
            <div style={{ display: "flex", gap: 8 }}>
              {f.rotation === "weekly" && <select aria-label="Weekday" value={f.handoff_weekday} onChange={(e) => setF({ ...f, handoff_weekday: Number(e.target.value) })}>
                {DAYS.map((d, i) => <option key={d} value={i}>{d}</option>)}</select>}
              <select id="o-hour" value={f.handoff_hour} onChange={(e) => setF({ ...f, handoff_hour: Number(e.target.value) })}>
                {Array.from({ length: 24 }, (_, h) => <option key={h} value={h}>{pad(h)}:00</option>)}</select>
            </div></div>
        </div>
        <div className="form-group"><label htmlFor="o-start">First shift starts on</label>
          <input id="o-start" type="date" required value={f.start_date} onChange={(e) => setF({ ...f, start_date: e.target.value })} style={{ maxWidth: 200 }} />
          <div className="field-hint">The first person below takes this shift; the rest follow in order, then it starts again.</div></div>
        <div className="form-group"><label>Rotation</label>
          {f.members.length === 0 && <div className="text-muted" style={{ fontSize: 13, marginBottom: 6 }}>Nobody yet.</div>}
          {f.members.map((id, i) => {
            const p = people.find((x) => x.id === id);
            return (
              <div key={id} style={{ display: "flex", gap: 8, alignItems: "center", padding: "6px 0", borderBottom: "1px solid var(--border)" }}>
                <span className="text-muted" style={{ width: 20 }}>{i + 1}.</span><b style={{ flex: 1 }}>{name(id)}</b>
                {p && !p.has_phone && <span className="badge badge-warning" title="SMS / WhatsApp can't reach them">no phone</span>}
                <button type="button" className="btn btn-ghost btn-sm" disabled={i === 0} onClick={() => move(i, -1)} aria-label="Move up">↑</button>
                <button type="button" className="btn btn-ghost btn-sm" disabled={i === f.members.length - 1} onClick={() => move(i, 1)} aria-label="Move down">↓</button>
                <button type="button" className="btn btn-ghost btn-sm" onClick={() => setF({ ...f, members: f.members.filter((x) => x !== id) })}>Remove</button>
              </div>);
          })}
          <select aria-label="Add a person" value="" style={{ marginTop: 8, maxWidth: 260 }} onChange={(e) => e.target.value && setF({ ...f, members: [...f.members, Number(e.target.value)] })}>
            <option value="">+ Add a person…</option>
            {people.filter((p) => p.active && !f.members.includes(p.id)).map((p) => <option key={p.id} value={p.id}>{p.username}</option>)}
          </select></div>
        {err && <div className="flash danger" style={{ marginTop: 10 }}>{err}</div>}
        <div className="modal-footer">
          <button type="button" className="btn btn-ghost" onClick={onClose}>Cancel</button>
          <button type="submit" className="btn btn-primary" disabled={busy}>{busy ? "Saving…" : "Save schedule"}</button>
        </div>
      </form>
    </Modal>
  );
}

function OverrideModal({ s, people, onClose, onSaved }: { s: Schedule; people: Person[]; onClose: () => void; onSaved: (m: string) => void }) {
  const now = new Date();
  const [f, setF] = useState({ user_id: "", starts_at: localInput(now), ends_at: localInput(new Date(now.getTime() + 86400000)), note: "" });
  const [err, setErr] = useState("");
  async function submit(e: FormEvent) {
    e.preventDefault(); setErr("");
    try {
      await api(`/oncall/schedules/${s.id}/overrides`, { method: "POST", body: { user_id: Number(f.user_id), note: f.note,
        starts_at: new Date(f.starts_at).toISOString(), ends_at: new Date(f.ends_at).toISOString() } });
      onSaved("Cover added.");
    } catch (ex) { setErr(ex instanceof Error ? ex.message : "Could not save"); }
  }
  return (
    <Modal title={`Cover a shift on ${s.name}`} onClose={onClose}>
      <form onSubmit={submit}>
        <div className="form-group"><label htmlFor="ov-user">Who covers</label>
          <select id="ov-user" required value={f.user_id} onChange={(e) => setF({ ...f, user_id: e.target.value })}>
            <option value="">Choose…</option>{people.filter((p) => p.active).map((p) => <option key={p.id} value={p.id}>{p.username}</option>)}</select></div>
        <div className="grid-2">
          <div className="form-group"><label htmlFor="ov-a">From</label><input id="ov-a" type="datetime-local" required value={f.starts_at} onChange={(e) => setF({ ...f, starts_at: e.target.value })} /></div>
          <div className="form-group"><label htmlFor="ov-b">Until</label><input id="ov-b" type="datetime-local" required value={f.ends_at} onChange={(e) => setF({ ...f, ends_at: e.target.value })} /></div>
        </div>
        <div className="form-group"><label htmlFor="ov-note">Note</label><input id="ov-note" maxLength={200} value={f.note} placeholder="Holiday swap" onChange={(e) => setF({ ...f, note: e.target.value })} /></div>
        <p className="field-hint">Times are in your browser's time zone. While the cover lasts, this person is the primary on call.</p>
        {err && <div className="flash danger">{err}</div>}
        <div className="modal-footer">
          <button type="button" className="btn btn-ghost" onClick={onClose}>Cancel</button>
          <button type="submit" className="btn btn-primary">Add cover</button>
        </div>
      </form>
    </Modal>
  );
}

function PhoneModal({ p, onClose, onSaved }: { p: Person; onClose: () => void; onSaved: (m: string) => void }) {
  const [phone, setPhone] = useState(p.phone);
  const [err, setErr] = useState("");
  async function submit(e: FormEvent) {
    e.preventDefault(); setErr("");
    try { await api(`/oncall/users/${p.id}/phone`, { method: "PUT", body: { phone } }); onSaved(`Phone for ${p.username} saved.`); }
    catch (ex) { setErr(ex instanceof Error ? ex.message : "Could not save"); }
  }
  return (
    <Modal title={`Phone for ${p.username}`} onClose={onClose}>
      <form onSubmit={submit}>
        <div className="form-group"><label htmlFor="ph">Mobile number</label>
          <input id="ph" className="mono" value={phone} placeholder="+919876543210" onChange={(e) => setPhone(e.target.value)} autoFocus />
          <div className="field-hint">With the country code. Used only for on-call SMS / WhatsApp. Leave blank to remove. People can also set their own in Profile.</div></div>
        {err && <div className="flash danger">{err}</div>}
        <div className="modal-footer">
          <button type="button" className="btn btn-ghost" onClick={onClose}>Cancel</button>
          <button type="submit" className="btn btn-primary">Save</button>
        </div>
      </form>
    </Modal>
  );
}

export default function OnCall() {
  const [d, setD] = useState<Out | null>(null);
  const [flash, setFlash] = useState<{ kind: "success" | "danger"; msg: string } | null>(null);
  const [edit, setEdit] = useState<Form | null>(null);
  const [cover, setCover] = useState<Schedule | null>(null);
  const [phone, setPhone] = useState<Person | null>(null);
  const load = useCallback(() => api<Out>("/oncall").then(setD).catch((e) => setFlash({ kind: "danger", msg: e.message })), []);
  usePoll(load, 60000);
  const saved = (msg: string) => { setEdit(null); setCover(null); setPhone(null); setFlash({ kind: "success", msg }); load(); };
  const who = (id: number | null) => (id == null ? "—" : d?.people.find((p) => p.id === id)?.username ?? `#${id}`);

  async function remove(s: Schedule) {
    if (!confirm(`Delete the schedule "${s.name}"?`)) return;
    try { await api(`/oncall/schedules/${s.id}`, { method: "DELETE" }); saved(`Schedule "${s.name}" deleted.`); }
    catch (e) { setFlash({ kind: "danger", msg: e instanceof Error ? e.message : "Could not delete" }); }
  }
  async function dropOverride(o: Override) {
    try { await api(`/oncall/overrides/${o.id}`, { method: "DELETE" }); load(); }
    catch (e) { setFlash({ kind: "danger", msg: e instanceof Error ? e.message : "Could not delete" }); }
  }

  const edits = d?.can_edit;
  const inRota = new Set(d?.schedules.flatMap((s) => s.members) ?? []);
  return (
    <>
      <div className="page-header">
        <div><h1>On-call</h1><p>Who answers incidents right now. Reach them with an "On-call person" channel in <Link to="/alerts/channels">Alerts → Channels</Link>.</p></div>
        {edits && <button className="btn btn-primary" onClick={() => setEdit({ name: "", timezone: "Asia/Kolkata", rotation: "weekly", handoff_hour: 9, handoff_weekday: 0, start_date: today(), members: [] })}>+ New schedule</button>}
      </div>
      {flash && <div className="flash-messages"><div className={`flash ${flash.kind}`}>{flash.msg}</div></div>}
      {d && d.schedules.length === 0 && <div className="panel" style={{ marginBottom: 14 }}><div className="empty-chart" style={{ minHeight: 160 }}><b>No on-call schedules</b>
        {edits ? "Create one, then add an \"On-call person\" channel so incidents reach whoever is on call." : "An admin hasn't set up on-call yet."}</div></div>}

      {d?.schedules.map((s) => (
        <div key={s.id} className="panel" style={{ marginBottom: 14 }}>
          <div className="panel-head">
            <div><div className="panel-title">{s.name}</div>
              <div className="panel-sub">{s.rotation === "weekly" ? `Weekly, ${DAYS[s.handoff_weekday]}` : "Daily"} at {pad(s.handoff_hour)}:00 · {s.timezone} · {s.members.length} {s.members.length === 1 ? "person" : "people"}</div></div>
            {edits && <div style={{ display: "flex", gap: 6 }}>
              <button className="btn btn-ghost btn-sm" onClick={() => setCover(s)}>Cover a shift</button>
              <button className="btn btn-ghost btn-sm" onClick={() => setEdit({ id: s.id, name: s.name, timezone: s.timezone, rotation: s.rotation, handoff_hour: s.handoff_hour,
                handoff_weekday: s.handoff_weekday, start_date: s.start_date, members: s.members })}>Edit</button>
              <button className="btn btn-danger btn-sm" onClick={() => remove(s)}>Delete</button></div>}
          </div>
          <div className="kpi-grid">
            <div className="kpi k-red"><div className="kpi-top"><span className="kpi-label">On call now</span><span className="kpi-icon"><Icon name="bell" /></span></div>
              <div className="kpi-value" style={{ fontSize: 22 }}>{who(s.primary)}</div>
              <div className="kpi-sub">{s.override_id ? "covering" : s.shift_end ? `until ${fmtDateTime(s.shift_end)}` : "nobody in the rotation"}</div></div>
            <div className="kpi k-ocean"><div className="kpi-top"><span className="kpi-label">Secondary</span><span className="kpi-icon"><Icon name="users" /></span></div>
              <div className="kpi-value" style={{ fontSize: 22 }}>{who(s.secondary)}</div><div className="kpi-sub">next in the rotation</div></div>
          </div>
          <div className="grid-2" style={{ marginTop: 14, alignItems: "start" }}>
            <div>
              <div className="panel-sub" style={{ marginBottom: 6, fontWeight: 600 }}>Next shifts</div>
              <div className="table-wrap"><table>
                <thead><tr><th>Who</th><th>From</th><th>Until</th></tr></thead>
                <tbody>{s.upcoming.map((x) => <tr key={x.starts_at}><td><b>{who(x.user_id)}</b></td><td>{fmtDateTime(x.starts_at)}</td><td>{fmtDateTime(x.ends_at)}</td></tr>)}</tbody>
              </table></div>
            </div>
            <div>
              <div className="panel-sub" style={{ marginBottom: 6, fontWeight: 600 }}>Cover</div>
              {s.overrides.length === 0 ? <p className="text-muted" style={{ fontSize: 13 }}>No cover arranged.</p> : (
                <div className="table-wrap"><table>
                  <thead><tr><th>Who</th><th>From</th><th>Until</th>{edits && <th />}</tr></thead>
                  <tbody>{s.overrides.map((o) => (
                    <tr key={o.id}><td><b>{who(o.user_id)}</b>{o.note && <div className="text-muted" style={{ fontSize: 11 }}>{o.note}</div>}</td>
                      <td>{fmtDateTime(o.starts_at)}</td><td>{fmtDateTime(o.ends_at)}</td>
                      {edits && <td><button className="btn btn-ghost btn-sm" onClick={() => dropOverride(o)}>Remove</button></td>}</tr>))}</tbody>
                </table></div>)}
            </div>
          </div>
        </div>
      ))}

      {d && inRota.size > 0 && (
        <div className="panel" style={{ marginBottom: 14 }}>
          <div className="panel-head"><div><div className="panel-title">How to reach them</div>
            <div className="panel-sub">SMS and WhatsApp go to the phone on each person's profile.</div></div></div>
          <div className="table-wrap"><table>
            <thead><tr><th>Person</th>{edits && <th className="hide-mobile">Email</th>}<th>Phone</th>{edits && <th />}</tr></thead>
            <tbody>{d.people.filter((p) => inRota.has(p.id)).map((p) => (
              <tr key={p.id}><td><b>{p.username}</b>{!p.active && <span className="badge badge-warning" style={{ marginLeft: 6 }}>disabled</span>}</td>
                {edits && <td className="hide-mobile">{p.email}</td>}
                <td className="mono">{p.phone || <span className="badge badge-warning">not set</span>}</td>
                {edits && <td><button className="btn btn-ghost btn-sm" onClick={() => setPhone(p)}>Set phone</button></td>}</tr>))}</tbody>
          </table></div>
        </div>)}

      {edit && d && <ScheduleModal init={edit} people={d.people} onClose={() => setEdit(null)} onSaved={saved} />}
      {cover && d && <OverrideModal s={cover} people={d.people} onClose={() => setCover(null)} onSaved={saved} />}
      {phone && <PhoneModal p={phone} onClose={() => setPhone(null)} onSaved={saved} />}
    </>
  );
}
