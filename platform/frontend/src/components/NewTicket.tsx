import { useState, type FormEvent } from "react";
import { api } from "../lib/api";
import { useAuth } from "../lib/auth";
import { PRIORITIES, TYPES, type Incident, type TicketMeta, type TicketType } from "../lib/incidents";

type Person = { id: number; username: string };

/** "2026-12-08T14:30" (datetime-local) → ISO with the browser's offset, or null. */
export function localToIso(v: string): string | null {
  return v ? new Date(v).toISOString() : null;
}
/** ISO → value for a datetime-local input. */
export function isoToLocal(v: string | null): string {
  if (!v) return "";
  const d = new Date(v);
  const p = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}T${p(d.getHours())}:${p(d.getMinutes())}`;
}

export default function NewTicket({ meta, people, onClose, onCreated, initialType = "service_request" }: {
  meta: TicketMeta | null; people: Person[]; onClose: () => void; onCreated: (t: Incident) => void; initialType?: TicketType;
}) {
  const { user } = useAuth();
  const [f, setF] = useState({
    ticket_type: initialType, title: "", detail: "", severity: "medium", category: "", tags: "",
    requester_name: "", requester_email: "", assigned_to: "", due_at: "", planned_start: "", planned_end: "",
    notify_requester: true, watch: true,
  });
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);
  const set = <K extends keyof typeof f>(k: K, v: (typeof f)[K]) => setF((p) => ({ ...p, [k]: v }));
  const cats = (meta?.categories ?? []).filter((c) => !c.ticket_type || c.ticket_type === f.ticket_type);

  async function submit(e: FormEvent) {
    e.preventDefault();
    setErr(""); setBusy(true);
    try {
      const t = await api<Incident>("/incidents", { method: "POST", body: {
        ticket_type: f.ticket_type, title: f.title, detail: f.detail, severity: f.severity, category: f.category,
        tags: f.tags, requester_name: f.requester_name, requester_email: f.requester_email,
        assigned_to: f.assigned_to ? Number(f.assigned_to) : null, due_at: localToIso(f.due_at),
        planned_start: f.ticket_type === "change" ? localToIso(f.planned_start) : null,
        planned_end: f.ticket_type === "change" ? localToIso(f.planned_end) : null,
        notify_requester: f.notify_requester, watchers: f.watch && user ? [user.id] : [],
      } });
      onCreated(t);
    } catch (ex) { setErr(ex instanceof Error ? ex.message : "Could not create the ticket"); }
    finally { setBusy(false); }
  }

  return (
    <div className="modal-backdrop open" onMouseDown={(e) => { if (e.target === e.currentTarget) onClose(); }}>
      <div className="modal" style={{ width: 680, maxWidth: "calc(100 * var(--vw) - 32px)" }}>
        <div className="modal-title">New ticket</div>
        <form onSubmit={submit}>
          <div className="form-group"><label>Type</label>
            <div className="filter-chips" role="radiogroup" aria-label="Ticket type">
              {TYPES.map((t) => (
                <button key={t.key} type="button" role="radio" aria-checked={f.ticket_type === t.key} title={t.hint}
                        className={`fchip${f.ticket_type === t.key ? " active" : ""}`} onClick={() => { set("ticket_type", t.key); set("category", ""); }}>
                  {t.label}</button>))}
            </div>
            <div className="field-hint">{TYPES.find((t) => t.key === f.ticket_type)?.hint}
              {f.ticket_type === "change" && ". An admin approves it before work can start."}</div>
          </div>
          <div className="form-group"><label htmlFor="t-title">Title</label>
            <input id="t-title" required maxLength={300} value={f.title} onChange={(e) => set("title", e.target.value)} autoFocus
                   placeholder={f.ticket_type === "service_request" ? "New laptop for Dr. Rao" : f.ticket_type === "change" ? "Upgrade core switch firmware"
                     : f.ticket_type === "problem" ? "Ward 3 Wi-Fi keeps dropping" : f.ticket_type === "task" ? "Replace UPS battery in server room" : "Billing system not opening"} /></div>
          <div className="form-group"><label htmlFor="t-detail">Description</label>
            <textarea id="t-detail" rows={4} maxLength={20000} value={f.detail} onChange={(e) => set("detail", e.target.value)}
                      placeholder="What's needed or what's wrong, who's affected, anything already tried" /></div>
          <div className="form-row">
            <div className="form-group"><label htmlFor="t-pri">Priority</label>
              <select id="t-pri" value={f.severity} onChange={(e) => set("severity", e.target.value)}>
                {PRIORITIES.map((p) => <option key={p} value={p}>{p[0].toUpperCase() + p.slice(1)}</option>)}
              </select>
              {meta && (() => { const s = meta.sla.find((x) => x.priority === f.severity);
                return s && (s.response_minutes || s.resolve_minutes) ? <div className="field-hint">SLA: respond in {s.response_minutes ?? "–"} min, resolve in {s.resolve_minutes ? `${Math.round(s.resolve_minutes / 60 * 10) / 10} h` : "–"}</div> : null; })()}</div>
            <div className="form-group"><label htmlFor="t-cat">Category</label>
              <input id="t-cat" list="t-cats" maxLength={80} value={f.category} onChange={(e) => set("category", e.target.value)} placeholder="e.g. Hardware, Access, Network" />
              <datalist id="t-cats">{cats.map((c) => <option key={c.id} value={c.name} />)}</datalist></div>
          </div>
          <div className="form-row">
            <div className="form-group"><label htmlFor="t-rn">Requester name</label>
              <input id="t-rn" maxLength={120} value={f.requester_name} onChange={(e) => set("requester_name", e.target.value)} placeholder="Who asked" /></div>
            <div className="form-group"><label htmlFor="t-re">Requester email</label>
              <input id="t-re" type="email" maxLength={200} value={f.requester_email} onChange={(e) => set("requester_email", e.target.value)} placeholder="Gets updates by email" /></div>
          </div>
          <div className="form-row">
            <div className="form-group"><label htmlFor="t-as">Assign to</label>
              <select id="t-as" value={f.assigned_to} onChange={(e) => set("assigned_to", e.target.value)}>
                <option value="">{f.category && cats.find((c) => c.name === f.category)?.default_assignee ? "Category's default" : "Unassigned"}</option>
                {people.map((p) => <option key={p.id} value={p.id}>{p.username}{p.id === user?.id ? " (me)" : ""}</option>)}
              </select></div>
            <div className="form-group"><label htmlFor="t-due">Due (optional)</label>
              <input id="t-due" type="datetime-local" value={f.due_at} onChange={(e) => set("due_at", e.target.value)} /></div>
          </div>
          {f.ticket_type === "change" && (
            <div className="form-row">
              <div className="form-group"><label htmlFor="t-ps">Planned start</label>
                <input id="t-ps" type="datetime-local" value={f.planned_start} onChange={(e) => set("planned_start", e.target.value)} /></div>
              <div className="form-group"><label htmlFor="t-pe">Planned end</label>
                <input id="t-pe" type="datetime-local" value={f.planned_end} onChange={(e) => set("planned_end", e.target.value)} /></div>
            </div>
          )}
          <div className="form-group"><label htmlFor="t-tags">Tags (optional)</label>
            <input id="t-tags" maxLength={300} value={f.tags} onChange={(e) => set("tags", e.target.value)} placeholder="comma separated: printer, ward-3" /></div>
          <div style={{ display: "flex", gap: 20, flexWrap: "wrap" }}>
            <label className="checkbox-row" style={{ display: "flex", gap: 8, alignItems: "center" }}>
              <input type="checkbox" checked={f.notify_requester} disabled={!f.requester_email} onChange={(e) => set("notify_requester", e.target.checked)} />
              Email the requester that we received it</label>
            <label className="checkbox-row" style={{ display: "flex", gap: 8, alignItems: "center" }}>
              <input type="checkbox" checked={f.watch} onChange={(e) => set("watch", e.target.checked)} />
              Watch this ticket (get updates)</label>
          </div>
          {err && <div className="flash danger" style={{ marginTop: 12 }}>{err}</div>}
          <div className="modal-footer">
            <button type="button" className="btn btn-ghost" onClick={onClose}>Cancel</button>
            <button type="submit" className="btn btn-primary" disabled={busy || !f.title.trim()}>{busy ? "Creating…" : "Create ticket"}</button>
          </div>
        </form>
      </div>
    </div>
  );
}
