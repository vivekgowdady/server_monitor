/**
 * Alerts → Machines and Alerts → DB Monitor: who gets the alert emails
 * (legacy Machine Alerts / DB Monitor tabs). Same panels, tables, toggles
 * and recipient chips as the rest of the Alerts page.
 */
import { useCallback, useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../lib/api";

type Flash = { kind: "success" | "danger" | "warning"; msg: string } | null;
type Recipient = { id: number; email: string; label: string };
type Route = { enabled: boolean; emails: string[]; custom?: boolean };
type MType = { type: string; label: string; default_enabled: boolean; threshold: number | null };
type Machine = { table_name: string; system_name: string; location: string; organization?: string; department?: string;
  alerts_enabled: boolean; custom: number; rules: Record<string, Route> };

function Modal({ title, onClose, children }: { title: string; onClose: () => void; children: React.ReactNode }) {
  return (
    <div className="modal-backdrop open" onMouseDown={(e) => { if (e.target === e.currentTarget) onClose(); }}>
      <div className="modal" style={{ width: 760, maxWidth: "calc(100 * var(--vw) - 32px)", maxHeight: "calc(100 * var(--vh) - 48px)", overflowY: "auto" }}>
        <div className="modal-title">{title}</div>
        {children}
      </div>
    </div>
  );
}

function Toggle({ on, set, label }: { on: boolean; set: (v: boolean) => void; label: string }) {
  return <label className="toggle" style={{ margin: 0 }} aria-label={label}><input type="checkbox" checked={on} onChange={(e) => set(e.target.checked)} /><span className="toggle-slider" /></label>;
}

export function RecipientPicker({ value, onChange, recipients }: { value: string[]; onChange: (v: string[]) => void; recipients: Recipient[] }) {
  const options = [...new Set([...recipients.map((r) => r.email), ...value])];
  const label = (e: string) => recipients.find((r) => r.email === e)?.label;
  return (
    <div className="recipient-picker">
      {options.map((e) => (
        <label key={e} className="recipient-chip">
          <input type="checkbox" checked={value.includes(e)} onChange={() => onChange(value.includes(e) ? value.filter((x) => x !== e) : [...value, e])} />
          {label(e) ? `${label(e)} · ${e}` : e}
        </label>))}
      {options.length === 0 && <span className="recipient-picker-empty">No recipients yet. Add them in <Link to="/settings#recipients">Settings → Alert recipients</Link>.</span>}
    </div>
  );
}

const who = (emails: string[]) => (emails.length === 0 ? "default recipients" : emails.length <= 2 ? emails.join(", ") : `${emails[0]} +${emails.length - 1}`);

// ── Machines ──

function MachineModal({ m, types, recipients, onClose, onSaved }: { m: Machine; types: MType[]; recipients: Recipient[]; onClose: () => void; onSaved: (msg: string) => void }) {
  const [rules, setRules] = useState<Record<string, Route>>(() => Object.fromEntries(types.map((t) => [t.type, { enabled: m.rules[t.type].enabled, emails: [...m.rules[t.type].emails] }])));
  const [err, setErr] = useState("");
  const set = (t: string, p: Partial<Route>) => setRules((r) => ({ ...r, [t]: { ...r[t], ...p } }));
  async function save() {
    try {
      const r = await api<{ custom: number }>(`/alerts/machines/${m.table_name}`, { method: "PUT", body: { rules } });
      onSaved(r.custom ? `Alert routing saved for ${m.system_name}.` : `Saved — ${m.system_name} follows the system rules.`);
    } catch (e) { setErr(e instanceof Error ? e.message : "Could not save"); }
  }
  async function reset() {
    try { await api(`/alerts/machines/${m.table_name}`, { method: "DELETE" }); onSaved(`${m.system_name} reset to the system rules.`); }
    catch (e) { setErr(e instanceof Error ? e.message : "Could not reset"); }
  }
  return (
    <Modal title={`Alert routing: ${m.system_name} (${m.location})`} onClose={onClose}>
      <p className="field-hint" style={{ marginTop: 0 }}>Turn each alert on or off for this machine and choose who gets its emails.
        Thresholds and cooldowns stay fleet-wide. With no recipients ticked, the system default recipients are used.</p>
      {!m.alerts_enabled && <div className="flash warning" style={{ marginBottom: 12 }}>All alerts are muted for this machine (Servers page). These settings apply when it is unmuted.</div>}
      {types.map((t) => (
        <div key={t.type} style={{ borderTop: "1px solid var(--border)", padding: "12px 0" }}>
          <div style={{ display: "flex", alignItems: "center", gap: 10, marginBottom: rules[t.type].enabled ? 10 : 0 }}>
            <Toggle on={rules[t.type].enabled} set={(v) => set(t.type, { enabled: v })} label={t.label} />
            <b>{t.label}</b>
            {t.threshold != null && <span className="text-muted" style={{ fontSize: 12 }}>limit {t.threshold}{t.type === "temp" ? "°C" : "%"}</span>}
            {rules[t.type].enabled !== t.default_enabled && <span className="badge badge-info">system: {t.default_enabled ? "on" : "off"}</span>}
          </div>
          {rules[t.type].enabled && <RecipientPicker value={rules[t.type].emails} onChange={(v) => set(t.type, { emails: v })} recipients={recipients} />}
        </div>))}
      {err && <div className="flash danger">{err}</div>}
      <div className="modal-footer">
        {m.custom > 0 && <button className="btn btn-ghost" style={{ marginRight: "auto" }} onClick={reset}>Reset to system rules</button>}
        <button className="btn btn-ghost" onClick={onClose}>Cancel</button>
        <button className="btn btn-primary" onClick={save}>Save</button>
      </div>
    </Modal>
  );
}

export function MachinesTab({ flash }: { flash: (f: Flash) => void }) {
  const [d, setD] = useState<{ types: MType[]; machines: Machine[]; recipients: Recipient[] } | null>(null);
  const [edit, setEdit] = useState<Machine | null>(null);
  const [q, setQ] = useState("");
  const [onlyCustom, setOnlyCustom] = useState(false);
  const [org, setOrg] = useState("");
  const [dept, setDept] = useState("");
  const load = useCallback(() => api<typeof d>("/alerts/machines").then(setD).catch((e) => flash({ kind: "danger", msg: e.message })), [flash]);
  useEffect(() => { load(); }, [load]);
  const orgs = [...new Set((d?.machines ?? []).map((m) => m.organization || "").filter(Boolean))].sort();
  const depts = [...new Set((d?.machines ?? []).map((m) => m.department || "").filter(Boolean))].sort();
  const shown = (d?.machines ?? []).filter((m) => (!onlyCustom || m.custom > 0) && (!org || m.organization === org) && (!dept || m.department === dept)
    && (!q.trim() || `${m.system_name} ${m.location} ${m.organization ?? ""} ${m.department ?? ""}`.toLowerCase().includes(q.trim().toLowerCase())));
  return (
    <div className="panel">
      <div className="panel-head" style={{ flexWrap: "wrap", gap: 10 }}>
        <div><div className="panel-title">Machine alerts</div>
          <div className="panel-sub">Per-machine on/off and recipients for the alert emails (offline, back online, CPU, memory, disk, temperature)</div></div>
        <div style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap" }}>
          <div className="filter-chips">
            <button type="button" className={`fchip${!onlyCustom ? " active" : ""}`} onClick={() => setOnlyCustom(false)}>All ({d?.machines.length ?? 0})</button>
            <button type="button" className={`fchip${onlyCustom ? " active" : ""}`} onClick={() => setOnlyCustom(true)}>Customised ({d?.machines.filter((m) => m.custom).length ?? 0})</button>
          </div>
          {orgs.length > 0 && <select aria-label="Organization" value={org} onChange={(e) => setOrg(e.target.value)} style={{ width: "auto" }}>
            <option value="">All organizations</option>{orgs.map((o) => <option key={o}>{o}</option>)}</select>}
          {depts.length > 0 && <select aria-label="Department" value={dept} onChange={(e) => setDept(e.target.value)} style={{ width: "auto" }}>
            <option value="">All departments</option>{depts.map((o) => <option key={o}>{o}</option>)}</select>}
          <input type="search" placeholder="Search machines…" value={q} onChange={(e) => setQ(e.target.value)} style={{ maxWidth: 220 }} />
        </div>
      </div>
      <div className="table-wrap"><table>
        <thead><tr><th>Machine</th>{d?.types.map((t) => <th key={t.type} className="hide-mobile">{t.label}</th>)}<th>Routing</th><th /></tr></thead>
        <tbody>{shown.map((m) => (
          <tr key={m.table_name}>
            <td><b>{m.system_name}</b><div className="text-muted" style={{ fontSize: 12 }}>{[m.location, m.organization, m.department].filter(Boolean).join(" · ")}{!m.alerts_enabled ? " · muted" : ""}</div></td>
            {d?.types.map((t) => {
              const r = m.rules[t.type];
              return <td key={t.type} className="hide-mobile" style={{ fontSize: 12 }}>
                <span className={`badge ${r.enabled ? "badge-online" : "badge-info"}`}>{r.enabled ? "on" : "off"}</span>
                {r.enabled && <div className="text-muted" style={{ marginTop: 3, maxWidth: 150, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }} title={r.emails.join(", ")}>{who(r.emails)}</div>}</td>;
            })}
            <td>{m.custom ? <span className="badge badge-warning">{m.custom} custom</span> : <span className="text-muted" style={{ fontSize: 12 }}>system rules</span>}</td>
            <td style={{ textAlign: "right" }}><button className="btn btn-ghost btn-sm" onClick={() => setEdit(m)}>Edit</button></td>
          </tr>))}
          {d && shown.length === 0 && <tr><td colSpan={9} className="text-muted">{d.machines.length ? "No machines match." : "No machines registered yet."}</td></tr>}
        </tbody>
      </table></div>
      <p className="field-hint" style={{ marginTop: 10 }}>These go to the alert emails. Incidents use the per-machine on/off switches too, and notify through the Channels tab.</p>
      {edit && d && <MachineModal m={edit} types={d.types} recipients={d.recipients} onClose={() => setEdit(null)}
                                   onSaved={(msg) => { setEdit(null); flash({ kind: "success", msg }); load(); }} />}
    </div>
  );
}

// ── DB Monitor ──

type Item = { id: number; alerts_enabled: boolean; monitoring: boolean; emails: string[] };
type Area = Item & { area_value: string };
type Loc = Item & { location_value: string; areas: Area[] };
type Watch = Item & { name: string; connection: string; group_name: string | null; schema_name: string; table_name: string; locations: Loc[] };

function WatchModal({ w, recipients, onClose, onSaved }: { w: Watch; recipients: Recipient[]; onClose: () => void; onSaved: (msg: string) => void }) {
  const [watch, setWatch] = useState({ alerts_enabled: w.alerts_enabled, monitoring: w.monitoring, emails: [...w.emails] });
  const [locs, setLocs] = useState(() => w.locations.map((l) => ({ ...l, emails: [...l.emails], areas: l.areas.map((a) => ({ ...a, emails: [...a.emails] })) })));
  const [open, setOpen] = useState<number | null>(null);
  const [err, setErr] = useState("");
  const setLoc = (i: number, p: Partial<Loc>) => setLocs((ls) => ls.map((l, n) => (n === i ? { ...l, ...p } : l)));
  const setArea = (i: number, j: number, p: Partial<Area>) => setLocs((ls) => ls.map((l, n) => (n === i ? { ...l, areas: l.areas.map((a, k) => (k === j ? { ...a, ...p } : a)) } : l)));
  async function save() {
    try {
      await api(`/alerts/dbmon/watches/${w.id}`, { method: "PUT", body: watch });
      for (const [i, l] of locs.entries()) {
        const o = w.locations[i];
        if (l.alerts_enabled !== o.alerts_enabled || l.emails.join() !== o.emails.join())
          await api(`/alerts/dbmon/locations/${l.id}`, { method: "PUT", body: { alerts_enabled: l.alerts_enabled, emails: l.emails } });
        for (const [j, a] of l.areas.entries()) {
          const oa = o.areas[j];
          if (a.alerts_enabled !== oa.alerts_enabled || a.emails.join() !== oa.emails.join())
            await api(`/alerts/dbmon/areas/${a.id}`, { method: "PUT", body: { alerts_enabled: a.alerts_enabled, emails: a.emails } });
        }
      }
      onSaved(`Alert routing saved for ${w.name}.`);
    } catch (e) { setErr(e instanceof Error ? e.message : "Could not save"); }
  }
  return (
    <Modal title={`Alert routing: ${w.name}`} onClose={onClose}>
      <div style={{ display: "flex", gap: 18, flexWrap: "wrap", marginBottom: 12 }}>
        <label style={{ display: "flex", alignItems: "center", gap: 8, margin: 0 }}><Toggle on={watch.monitoring} set={(v) => setWatch({ ...watch, monitoring: v })} label="Monitoring" /> Monitoring</label>
        <label style={{ display: "flex", alignItems: "center", gap: 8, margin: 0 }}><Toggle on={watch.alerts_enabled} set={(v) => setWatch({ ...watch, alerts_enabled: v })} label="Alerts" /> Email when the feed stops</label>
      </div>
      <div className="form-group"><label>Recipients for the whole feed</label>
        <RecipientPicker value={watch.emails} onChange={(v) => setWatch({ ...watch, emails: v })} recipients={recipients} /></div>
      {locs.length > 0 && <>
        <div className="panel-title" style={{ fontSize: 14, margin: "14px 0 6px" }}>Locations</div>
        <p className="field-hint" style={{ marginTop: 0 }}>Extra people to tell when one location (or one area in it) stops sending data.</p>
        {locs.map((l, i) => (
          <div key={l.id} style={{ borderTop: "1px solid var(--border)", padding: "10px 0" }}>
            <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
              <Toggle on={l.alerts_enabled} set={(v) => setLoc(i, { alerts_enabled: v })} label={`Alerts for ${l.location_value}`} />
              <b>{l.location_value}</b>
              <span className="text-muted" style={{ fontSize: 12 }}>{l.alerts_enabled ? who(l.emails) : "alerts off"}{!l.monitoring ? " · not monitored" : ""}</span>
              <button className="btn btn-ghost btn-sm" style={{ marginLeft: "auto" }} onClick={() => setOpen(open === i ? null : i)}>{open === i ? "Done" : `Recipients${l.areas.length ? ` & ${l.areas.length} areas` : ""}`}</button>
            </div>
            {open === i && (
              <div style={{ marginTop: 10, paddingLeft: 12 }}>
                <RecipientPicker value={l.emails} onChange={(v) => setLoc(i, { emails: v })} recipients={recipients} />
                {l.areas.map((a, j) => (
                  <div key={a.id} style={{ marginTop: 10 }}>
                    <div style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 6 }}>
                      <Toggle on={a.alerts_enabled} set={(v) => setArea(i, j, { alerts_enabled: v })} label={`Alerts for ${a.area_value}`} />
                      <span style={{ fontWeight: 600, fontSize: 13 }}>{a.area_value}</span></div>
                    {a.alerts_enabled && <RecipientPicker value={a.emails} onChange={(v) => setArea(i, j, { emails: v })} recipients={recipients} />}
                  </div>))}
              </div>)}
          </div>))}
      </>}
      {err && <div className="flash danger">{err}</div>}
      <div className="modal-footer">
        <button className="btn btn-ghost" onClick={onClose}>Cancel</button>
        <button className="btn btn-primary" onClick={save}>Save</button>
      </div>
    </Modal>
  );
}

export function DbmonRoutingTab({ flash }: { flash: (f: Flash) => void }) {
  const [d, setD] = useState<{ watches: Watch[]; recipients: Recipient[] } | null>(null);
  const [edit, setEdit] = useState<Watch | null>(null);
  const load = useCallback(() => api<typeof d>("/alerts/dbmon").then(setD).catch((e) => flash({ kind: "danger", msg: e.message })), [flash]);
  useEffect(() => { load(); }, [load]);
  return (
    <div className="panel">
      <div className="panel-head"><div><div className="panel-title">DB Monitor alerts</div>
        <div className="panel-sub">Who is emailed when a feed, a location or an area stops sending data</div></div></div>
      {d && d.watches.length === 0 ? <div className="empty-chart" style={{ minHeight: 140 }}><b>No feeds watched</b>Add tables to watch on the <Link to="/databases">DB Monitor</Link> page.</div> : (
        <div className="table-wrap"><table>
          <thead><tr><th>Feed</th><th>Connection</th><th>Monitoring</th><th>Alerts</th><th>Recipients</th><th className="hide-mobile">Locations</th><th /></tr></thead>
          <tbody>{d?.watches.map((w) => (
            <tr key={w.id}>
              <td><b>{w.name}</b><div className="text-muted mono" style={{ fontSize: 11 }}>{w.schema_name}.{w.table_name}</div></td>
              <td>{w.connection}</td>
              <td><span className={`badge ${w.monitoring ? "badge-online" : "badge-info"}`}>{w.monitoring ? "on" : "paused"}</span></td>
              <td><span className={`badge ${w.alerts_enabled ? "badge-online" : "badge-info"}`}>{w.alerts_enabled ? "on" : "off"}</span></td>
              <td style={{ fontSize: 12 }} title={w.emails.join(", ")}>{who(w.emails)}</td>
              <td className="hide-mobile" style={{ fontSize: 12 }}>{w.locations.length ? `${w.locations.length} · ${w.locations.filter((l) => l.emails.length).length} with own recipients` : "—"}</td>
              <td style={{ textAlign: "right" }}><button className="btn btn-ghost btn-sm" onClick={() => setEdit(w)}>Edit</button></td>
            </tr>))}</tbody>
        </table></div>)}
      {edit && d && <WatchModal w={edit} recipients={d.recipients} onClose={() => setEdit(null)}
                                onSaved={(msg) => { setEdit(null); flash({ kind: "success", msg }); load(); }} />}
    </div>
  );
}
