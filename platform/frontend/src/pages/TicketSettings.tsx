import { useCallback, useEffect, useState, type FormEvent } from "react";
import { Link } from "react-router-dom";
import { api } from "../lib/api";
import { TYPES, TYPE_LABEL, type TicketMeta } from "../lib/incidents";
import { SevBadge } from "./Incidents";
import { AssignRules, BusinessHours, Escalations, Fields, Notifications, Teams, Templates } from "../components/TicketSettingsParts";

const TABS = [["general", "SLA & hours"], ["teams", "Teams"], ["assign", "Auto-assign"], ["notify", "Emails"], ["escalations", "Escalations"],
  ["templates", "Templates"], ["fields", "Custom fields"], ["lists", "Categories & responses"]] as const;
type Tab = (typeof TABS)[number][0];

type Person = { id: number; username: string };
const hours = (m: number | null) => (m == null ? "" : String(Math.round((m / 60) * 100) / 100));

export default function TicketSettings() {
  const [meta, setMeta] = useState<TicketMeta | null>(null);
  const [people, setPeople] = useState<Person[]>([]);
  const [sla, setSla] = useState<{ priority: string; response: string; resolve: string; business_hours: boolean }[]>([]);
  const [tab, setTab] = useState<Tab>(() => (TABS.find(([k]) => `#${k}` === window.location.hash)?.[0] ?? "general"));
  const [ver, setVer] = useState(0);
  const [autoclose, setAutoclose] = useState("3");
  const [cat, setCat] = useState({ name: "", ticket_type: "", default_assignee: "" });
  const [canned, setCanned] = useState({ title: "", body: "" });
  const [error, setError] = useState("");
  const [ok, setOk] = useState("");

  const load = useCallback(() => api<TicketMeta>("/tickets/meta").then((m) => {
    setMeta(m);
    setSla(m.sla.map((s) => ({ priority: s.priority, response: s.response_minutes == null ? "" : String(s.response_minutes), resolve: hours(s.resolve_minutes),
      business_hours: !!s.business_hours })));
    setVer((v) => v + 1);
    setAutoclose(String(m.autoclose_days));
  }).catch((e) => setError(e.message)), []);
  useEffect(() => { load(); api<Person[]>("/incidents/assignees").then(setPeople).catch(() => undefined); }, [load]);

  async function run(fn: () => Promise<unknown>, done: string) {
    setError(""); setOk("");
    try { await fn(); setOk(done); await load(); return true; }
    catch (e) { setError(e instanceof Error ? e.message : "Could not save"); return false; }
  }
  const saveSla = (e: FormEvent) => { e.preventDefault(); run(() => api("/tickets/sla", { method: "PUT", body: sla.map((s) => ({
    priority: s.priority, response_minutes: s.response ? Math.round(Number(s.response)) : null,
    resolve_minutes: s.resolve ? Math.round(Number(s.resolve) * 60) : null, business_hours: s.business_hours })) }), "SLA targets saved. They apply to tickets opened from now on."); };
  const pick = (k: Tab) => { setTab(k); window.history.replaceState(null, "", `#${k}`); setOk(""); setError(""); };

  if (!meta) return <div className="text-muted">{error || "Loading…"}</div>;
  return (
    <>
      <Link to="/incidents" className="sd-back">← All incidents &amp; tickets</Link>
      <div className="page-header"><div><h1>Ticket settings</h1><p>SLA, business hours, teams and auto-assignment, who gets emails, escalations, templates and custom fields. Changes apply to everyone.</p></div></div>
      <div className="filter-chips" style={{ marginBottom: 14, flexWrap: "wrap" }}>
        {TABS.map(([k, l]) => <button key={k} type="button" className={`fchip${tab === k ? " active" : ""}`} onClick={() => pick(k)}>{l}</button>)}
      </div>
      {error && <div className="flash-messages"><div className="flash danger">{error}</div></div>}
      {ok && <div className="flash-messages"><div className="flash success">{ok}</div></div>}

      {tab === "teams" && <Teams key={ver} meta={meta} run={run} />}
      {tab === "assign" && <AssignRules key={ver} meta={meta} run={run} />}
      {tab === "notify" && <Notifications key={ver} meta={meta} run={run} />}
      {tab === "escalations" && <Escalations key={ver} meta={meta} run={run} />}
      {tab === "templates" && <Templates key={ver} meta={meta} run={run} />}
      {tab === "fields" && <Fields key={ver} meta={meta} run={run} />}
      {tab === "general" && <div className="inc-grid" style={{ gridTemplateColumns: "repeat(auto-fit,minmax(360px,1fr))" }}>
        <form className="panel" onSubmit={saveSla}>
          <div className="panel-head"><div><div className="panel-title">SLA targets</div>
            <div className="panel-sub">Counted from when a ticket opens: around the clock, or only within business hours if ticked. Response = acknowledged or first reply. Leave empty for no target.
              Breaches show on the ticket and notify your escalation channels (or the usual ones if there are none).</div></div></div>
          <div className="table-wrap"><table>
            <thead><tr><th>Priority</th><th>Respond within (minutes)</th><th>Resolve within (hours)</th><th>Working hours only</th></tr></thead>
            <tbody>{sla.map((s, n) => (
              <tr key={s.priority} className="rule-row"><td><SevBadge s={s.priority} /></td>
                <td><input type="number" min={1} value={s.response} aria-label={`${s.priority} response minutes`}
                           onChange={(e) => setSla(sla.map((x, k) => (k === n ? { ...x, response: e.target.value } : x)))} /></td>
                <td><input type="number" min={0.1} step={0.1} value={s.resolve} aria-label={`${s.priority} resolve hours`}
                           onChange={(e) => setSla(sla.map((x, k) => (k === n ? { ...x, resolve: e.target.value } : x)))} /></td>
                <td><input type="checkbox" checked={s.business_hours} aria-label={`${s.priority} business hours only`}
                           onChange={(e) => setSla(sla.map((x, k) => (k === n ? { ...x, business_hours: e.target.checked } : x)))} /></td></tr>))}</tbody>
          </table></div>
          <div className="panel-actions"><button type="submit" className="btn btn-primary">Save targets</button></div>
        </form>

        <BusinessHours key={ver} meta={meta} run={run} />

        <form className="panel" onSubmit={(e) => { e.preventDefault(); run(() => api("/tickets/settings", { method: "PUT", body: { autoclose_days: Number(autoclose) } }), "Saved."); }}>
          <div className="panel-head"><div><div className="panel-title">Auto-close</div>
            <div className="panel-sub">Resolved tickets close by themselves after this many days, so a requester can still reply or rate first. 0 = never.</div></div></div>
          <div className="form-group"><label htmlFor="ac">Close resolved tickets after (days)</label>
            <input id="ac" type="number" min={0} max={90} value={autoclose} onChange={(e) => setAutoclose(e.target.value)} style={{ width: 120 }} /></div>
          <div className="panel-actions"><button type="submit" className="btn btn-primary">Save</button></div>
        </form>
      </div>}

      {tab === "lists" && <div className="inc-grid" style={{ gridTemplateColumns: "repeat(auto-fit,minmax(360px,1fr))" }}>
        <div className="panel">
          <div className="panel-head"><div><div className="panel-title">Categories</div>
            <div className="panel-sub">Offered when creating a ticket. A default owner gets new tickets in that category automatically.</div></div></div>
          {meta.categories.length === 0 ? <div className="text-muted" style={{ fontSize: 13, marginBottom: 10 }}>No categories yet.</div> : (
            <div className="table-wrap"><table><tbody>{meta.categories.map((c) => (
              <tr key={c.id}><td><b>{c.name}</b></td><td className="text-muted">{c.ticket_type ? TYPE_LABEL[c.ticket_type] : "All types"}</td>
                <td>{c.default_assignee ? people.find((p) => p.id === c.default_assignee)?.username ?? "?" : <span className="text-muted">no default owner</span>}</td>
                <td style={{ textAlign: "right" }}><button type="button" className="btn btn-ghost btn-sm" aria-label={`Delete ${c.name}`}
                  onClick={() => window.confirm(`Delete category '${c.name}'? Tickets keep it as text.`) && run(() => api(`/tickets/categories/${c.id}`, { method: "DELETE" }), "Category deleted.")}>✕</button></td></tr>))}
            </tbody></table></div>)}
          <form style={{ display: "flex", gap: 8, flexWrap: "wrap", marginTop: 10 }}
                onSubmit={async (e) => { e.preventDefault();
                  if (await run(() => api("/tickets/categories", { method: "POST", body: { name: cat.name, ticket_type: cat.ticket_type,
                    default_assignee: cat.default_assignee ? Number(cat.default_assignee) : null } }), `Category '${cat.name}' added.`)) setCat({ name: "", ticket_type: "", default_assignee: "" }); }}>
            <input value={cat.name} onChange={(e) => setCat({ ...cat, name: e.target.value })} placeholder="e.g. Hardware" maxLength={80} aria-label="Category name" style={{ flex: "1 1 140px" }} />
            <select value={cat.ticket_type} onChange={(e) => setCat({ ...cat, ticket_type: e.target.value })} aria-label="For type" style={{ width: "auto" }}>
              <option value="">All types</option>{TYPES.map((t) => <option key={t.key} value={t.key}>{t.label}</option>)}</select>
            <select value={cat.default_assignee} onChange={(e) => setCat({ ...cat, default_assignee: e.target.value })} aria-label="Default owner" style={{ width: "auto" }}>
              <option value="">No default owner</option>{people.map((p) => <option key={p.id} value={p.id}>{p.username}</option>)}</select>
            <button type="submit" className="btn btn-ghost" disabled={!cat.name.trim()}>Add</button>
          </form>
        </div>

        <div className="panel">
          <div className="panel-head"><div><div className="panel-title">Canned responses</div>
            <div className="panel-sub">Ready-made text the team can insert into replies and notes.</div></div></div>
          {meta.canned.length === 0 ? <div className="text-muted" style={{ fontSize: 13, marginBottom: 10 }}>None yet.</div> : (
            <div className="info-list">{meta.canned.map((c) => (
              <div key={c.id} className="info-item"><div style={{ flex: 1, minWidth: 0 }}><b>{c.title}</b>
                <span style={{ whiteSpace: "pre-line" }}>{c.body.length > 160 ? `${c.body.slice(0, 160)}…` : c.body}</span></div>
                <button type="button" className="btn btn-ghost btn-sm" aria-label={`Delete ${c.title}`}
                  onClick={() => window.confirm(`Delete '${c.title}'?`) && run(() => api(`/tickets/canned/${c.id}`, { method: "DELETE" }), "Deleted.")}>✕</button></div>))}</div>)}
          <form style={{ marginTop: 10 }} onSubmit={async (e) => { e.preventDefault();
            if (await run(() => api("/tickets/canned", { method: "POST", body: canned }), `'${canned.title}' added.`)) setCanned({ title: "", body: "" }); }}>
            <div className="form-group"><input value={canned.title} onChange={(e) => setCanned({ ...canned, title: e.target.value })} placeholder="Title, e.g. Password reset done" maxLength={120} aria-label="Title" /></div>
            <div className="form-group"><textarea rows={3} value={canned.body} onChange={(e) => setCanned({ ...canned, body: e.target.value })} maxLength={8000} aria-label="Text"
                                                  placeholder="Hello, your password has been reset. Please sign in and choose a new one." /></div>
            <div className="panel-actions"><button type="submit" className="btn btn-ghost" disabled={!canned.title.trim() || !canned.body.trim()}>Add</button></div>
          </form>
        </div>
      </div>}
    </>
  );
}
