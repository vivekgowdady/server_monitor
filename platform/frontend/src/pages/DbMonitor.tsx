import { useCallback, useEffect, useMemo, useState, type FormEvent } from "react";
import Icon from "../components/Icon";
import { api } from "../lib/api";
import { fmtAgo, fmtDateTime } from "../lib/format";

type Check = {
  error?: string; is_dead?: boolean; total_rows?: number | null; last_row_time?: string | null;
  rows_last_5min?: number; rows_last_1min?: number; location_col?: string | null; area_col?: string | null;
};
type Watch = {
  id: number; conn_id: number; conn_name: string; schema_name: string; table_name: string;
  display_name: string; group_name: string | null; monitoring: boolean; alerts_enabled: boolean;
  checked_at: string | null; check: Check | null; alert_emails?: string;
};
type Conn = { id: number; name: string; host?: string; port?: number; dbname?: string; username?: string };
type Overview = { watches: Watch[]; connections: Conn[]; dead_threshold_minutes: number; can_manage: boolean };
type Item = { id: number; monitoring: boolean; alerts_enabled: boolean; is_dead: boolean | null; last_seen: string | null; recent_rows: number };
type Loc = Item & { location: string; area_count: number | null; areas: (Item & { area: string })[] };
type Status = Check & { monitoring: boolean; pending?: boolean; checked_at?: string; locations?: Loc[] };

type State = "live" | "dead" | "paused" | "loading" | "error";

function stateOf(w: Watch): State {
  if (!w.monitoring) return "paused";
  if (!w.check) return "loading";
  if (w.check.error) return "error";
  return w.check.is_dead ? "dead" : "live";
}

const PILL: Record<State, string> = { live: "LIVE", dead: "STOPPED", paused: "PAUSED", loading: "CHECKING", error: "ERROR" };

function fmtCount(n: number | null | undefined): string {
  if (n == null) return "—";
  if (n >= 1e9) return `${(n / 1e9).toFixed(1)}B`;
  if (n >= 1e6) return `${(n / 1e6).toFixed(1)}M`;
  if (n >= 1e3) return `${(n / 1e3).toFixed(1)}K`;
  return String(n);
}

function itemState(i: { monitoring: boolean; is_dead: boolean | null }): "live" | "dead" | "paused" {
  return !i.monitoring ? "paused" : i.is_dead ? "dead" : "live";
}

function LocationPanel({ w, manage, deadMin }: { w: Watch; manage: boolean; deadMin: number }) {
  const [s, setS] = useState<Status | null>(null);
  const [openLocs, setOpenLocs] = useState<Set<number>>(new Set());
  const [err, setErr] = useState("");

  const load = useCallback(() => api<Status>(`/dbmon/watches/${w.id}/status`).then(setS).catch((e) => setErr(e.message)), [w.id]);
  useEffect(() => { load(); const t = setInterval(load, 10000); return () => clearInterval(t); }, [load]);

  async function patch(kind: "locations" | "areas", id: number, body: Partial<Item>) {
    try { await api(`/dbmon/watches/${w.id}/${kind}/${id}`, { method: "PATCH", body }); load(); }
    catch (e) { setErr(e instanceof Error ? e.message : "Could not update"); }
  }

  const locs = s?.locations ?? [];
  return (
    <div className="wloc-panel open">
      <div className="wloc-panel-title">
        {s?.location_col ? `Locations in this table (column "${s.location_col}"${s.area_col ? `, areas by "${s.area_col}"` : ""})` : "Locations"}
      </div>
      {err && <div className="flash danger">{err}</div>}
      {!s ? <div className="text-muted" style={{ fontSize: 12 }}>Loading…</div>
        : !s.monitoring ? <div className="text-muted" style={{ fontSize: 12 }}>Monitoring is paused for this table.</div>
        : s.pending ? <div className="text-muted" style={{ fontSize: 12 }}>Waiting for the first check…</div>
        : s.error ? <div className="text-muted" style={{ fontSize: 12 }}>{s.error}</div>
        : !s.location_col ? <div className="text-muted" style={{ fontSize: 12 }}>This table has no location column, so there is no per-location breakdown.</div>
        : locs.length === 0 ? <div className="text-muted" style={{ fontSize: 12 }}>No rows in the last 24 hours.</div>
        : locs.map((l) => {
          const st = itemState(l);
          const open = openLocs.has(l.id);
          const hasAreas = (l.areas?.length ?? 0) > 0;
          return (
            <div key={l.id} className={`wloc-row ${st}`}>
              <div className="wloc-row-top">
                <span className={`wloc-pill ${st}`}>{st === "dead" ? "STOPPED" : st.toUpperCase()}</span>
                <div className="wloc-info">
                  <div className={`wloc-name-click${hasAreas ? " clickable" : ""}${open ? " open" : ""}`}
                       onClick={() => hasAreas && setOpenLocs((p) => { const n = new Set(p); if (n.has(l.id)) n.delete(l.id); else n.add(l.id); return n; })}>
                    {hasAreas && <span className="chev">▸</span>}{l.location}
                    {l.area_count != null && <span className="name-sub-lbl">{l.area_count} area{l.area_count === 1 ? "" : "s"}</span>}
                  </div>
                  <div className="wloc-sub">{l.recent_rows} rows in {deadMin} min · last {l.last_seen ? fmtAgo(l.last_seen) : "never"}</div>
                </div>
                {manage && (
                  <div className="wloc-toggles">
                    <button className={`wloc-tog${l.monitoring ? " on-monitor" : ""}`} onClick={() => patch("locations", l.id, { monitoring: !l.monitoring })}>
                      {l.monitoring ? "● MON" : "○ MON"}</button>
                    <button className={`wloc-tog${l.alerts_enabled ? " on-alert" : ""}`} onClick={() => patch("locations", l.id, { alerts_enabled: !l.alerts_enabled })}>
                      {l.alerts_enabled ? "🔔 ALERT" : "🔕 ALERT"}</button>
                  </div>
                )}
              </div>
              {open && (
                <div className="warea-panel open">
                  {l.areas.map((a) => {
                    const ast = itemState(a);
                    return (
                      <div key={a.id} className={`warea-row ${ast}`}>
                        <span className={`warea-pill ${ast}`}>{ast === "dead" ? "STOPPED" : ast.toUpperCase()}</span>
                        <span className="warea-name">{a.area}<div className="warea-sub">{a.recent_rows} rows · last {a.last_seen ? fmtAgo(a.last_seen) : "never"}</div></span>
                        {manage && <>
                          <button className={`warea-tog${a.monitoring ? " on-monitor" : ""}`} onClick={() => patch("areas", a.id, { monitoring: !a.monitoring })}>{a.monitoring ? "● MON" : "○ MON"}</button>
                          <button className={`warea-tog${a.alerts_enabled ? " on-alert" : ""}`} onClick={() => patch("areas", a.id, { alerts_enabled: !a.alerts_enabled })}>{a.alerts_enabled ? "🔔" : "🔕"}</button>
                        </>}
                      </div>
                    );
                  })}
                </div>
              )}
            </div>
          );
        })}
    </div>
  );
}

function WatchCard({ w, manage, deadMin, onChange, onError }: {
  w: Watch; manage: boolean; deadMin: number; onChange: () => void; onError: (m: string) => void;
}) {
  const [open, setOpen] = useState(false);
  const st = stateOf(w);
  const c = w.check;

  async function patch(body: Partial<Watch>) {
    try { await api(`/dbmon/watches/${w.id}`, { method: "PATCH", body }); onChange(); }
    catch (e) { onError(e instanceof Error ? e.message : "Could not update"); }
  }
  async function remove() {
    if (!confirm(`Stop watching ${w.display_name}?`)) return;
    try { await api(`/dbmon/watches/${w.id}`, { method: "DELETE" }); onChange(); }
    catch (e) { onError(e instanceof Error ? e.message : "Could not remove"); }
  }

  return (
    <div className={`wcard ${st === "live" || st === "dead" ? st : ""}`}>
      <div className="wcard-main">
        <div className={`status-pill ${st === "error" ? "dead" : st}`}><span className="status-dot" />{PILL[st]}</div>
        <div className="wcard-info">
          <div className={`wcard-name-click${open ? " open" : ""}`} onClick={() => setOpen(!open)}>
            <span className="chev">▸</span>{w.display_name}
          </div>
          <div className="wcard-sub">{w.schema_name}.{w.table_name} • {w.conn_name}</div>
          {c?.error && <div style={{ color: "var(--red)", fontSize: 12, marginTop: 4 }}>{c.error}</div>}
        </div>
        <div className="wcard-stats">
          <div className="wstat"><div className="wstat-val">{fmtCount(c?.total_rows)}</div><div className="wstat-lbl">Total rows</div></div>
          <div className="wstat"><div className="wstat-val">{c?.rows_last_1min ?? "—"}</div><div className="wstat-lbl">Rows / min</div></div>
          <div className="wstat"><div className="wstat-val" style={{ fontSize: 12, maxWidth: 150, lineHeight: 1.4 }} title={fmtDateTime(c?.last_row_time)}>
            {c?.last_row_time ? fmtAgo(c.last_row_time) : "—"}</div><div className="wstat-lbl">Last row</div></div>
          {st === "dead" && c?.last_row_time && (
            <div className="wstat"><div className="dead-since">{fmtAgo(c.last_row_time).replace(" ago", "")}</div><div className="wstat-lbl">Stopped</div></div>
          )}
        </div>
        {manage && (
          <div className="toggles">
            <div className="toggle-wrap"><span className="toggle-lbl">Monitor</span>
              <button className={`tog${w.monitoring ? " on-monitor" : ""}`} onClick={() => patch({ monitoring: !w.monitoring })}>{w.monitoring ? "● ON" : "○ OFF"}</button></div>
            <div className="toggle-wrap"><span className="toggle-lbl">Alert</span>
              <button className={`tog${w.alerts_enabled ? " on-alert" : ""}`} onClick={() => patch({ alerts_enabled: !w.alerts_enabled })}>{w.alerts_enabled ? "🔔 ON" : "🔕 OFF"}</button></div>
            <button className="btn-remove" onClick={remove} aria-label={`Remove ${w.display_name}`}>✕</button>
          </div>
        )}
      </div>
      {open && <LocationPanel w={w} manage={manage} deadMin={deadMin} />}
      {manage && w.alerts_enabled && !w.alert_emails && (
        <div style={{ padding: "0 20px 14px 24px", fontSize: 11, color: "var(--text-muted)" }}>
          No alert recipients set for this table yet. Recipients are managed in the current app under Alerts → DB Monitor Alerts.
        </div>
      )}
    </div>
  );
}

function Modal({ title, onClose, children, width }: { title: string; onClose: () => void; children: React.ReactNode; width?: number }) {
  return (
    <div className="modal-backdrop open" onMouseDown={(e) => { if (e.target === e.currentTarget) onClose(); }}>
      <div className="modal" style={width ? { width } : undefined}>
        <div className="modal-title">{title}</div>
        {children}
      </div>
    </div>
  );
}

function ConnectionModal({ onClose, onSaved }: { onClose: () => void; onSaved: (m: string) => void }) {
  const [f, setF] = useState({ name: "", host: "", port: 5432, dbname: "", username: "", password: "" });
  const [err, setErr] = useState("");
  const set = (k: keyof typeof f, v: string | number) => setF((p) => ({ ...p, [k]: v }));
  async function submit(e: FormEvent) {
    e.preventDefault();
    try { await api("/dbmon/connections", { method: "POST", body: f }); onSaved(`Connection '${f.name}' added.`); }
    catch (ex) { setErr(ex instanceof Error ? ex.message : "Could not add"); }
  }
  return (
    <Modal title="Add DB connection" onClose={onClose}>
      <form onSubmit={submit}>
        <div className="form-group"><label htmlFor="c-name">Name</label><input id="c-name" required value={f.name} onChange={(e) => set("name", e.target.value)} placeholder="AWS RDS Prod" /></div>
        <div className="grid-2">
          <div className="form-group"><label htmlFor="c-host">Host</label><input id="c-host" required value={f.host} onChange={(e) => set("host", e.target.value)} placeholder="db.example.com" /></div>
          <div className="form-group"><label htmlFor="c-port">Port</label><input id="c-port" type="number" min={1} max={65535} required value={f.port} onChange={(e) => set("port", Number(e.target.value))} /></div>
        </div>
        <div className="form-group"><label htmlFor="c-db">Database</label><input id="c-db" required value={f.dbname} onChange={(e) => set("dbname", e.target.value)} /></div>
        <div className="grid-2">
          <div className="form-group"><label htmlFor="c-user">Username</label><input id="c-user" required value={f.username} onChange={(e) => set("username", e.target.value)} autoComplete="off" /></div>
          <div className="form-group"><label htmlFor="c-pass">Password</label><input id="c-pass" type="password" value={f.password} onChange={(e) => set("password", e.target.value)} autoComplete="new-password" /></div>
        </div>
        <div className="field-hint">Use a read-only database user. The monitor only reads table metadata, row counts and timestamps.</div>
        {err && <div className="flash danger" style={{ marginTop: 12 }}>{err}</div>}
        <div className="modal-footer">
          <button type="button" className="btn btn-ghost" onClick={onClose}>Cancel</button>
          <button type="submit" className="btn btn-primary">Add connection</button>
        </div>
      </form>
    </Modal>
  );
}

function WatchModal({ conns, onClose, onSaved }: { conns: Conn[]; onClose: () => void; onSaved: (m: string) => void }) {
  const [f, setF] = useState({ conn_id: conns[0]?.id ?? 0, schema_name: "public", table_name: "", display_name: "" });
  const [err, setErr] = useState("");
  async function submit(e: FormEvent) {
    e.preventDefault();
    try { await api("/dbmon/watches", { method: "POST", body: f }); onSaved(`Now watching ${f.schema_name}.${f.table_name}. The first check runs within a minute.`); }
    catch (ex) { setErr(ex instanceof Error ? ex.message : "Could not add"); }
  }
  return (
    <Modal title="Watch a table" onClose={onClose}>
      {conns.length === 0 ? (
        <><p className="text-muted">Add a DB connection first.</p>
          <div className="modal-footer"><button className="btn btn-ghost" onClick={onClose}>Close</button></div></>
      ) : (
        <form onSubmit={submit}>
          <div className="form-group"><label htmlFor="w-conn">Connection</label>
            <select id="w-conn" value={f.conn_id} onChange={(e) => setF({ ...f, conn_id: Number(e.target.value) })}>
              {conns.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
            </select></div>
          <div className="grid-2">
            <div className="form-group"><label htmlFor="w-schema">Schema</label><input id="w-schema" required value={f.schema_name} onChange={(e) => setF({ ...f, schema_name: e.target.value })} /></div>
            <div className="form-group"><label htmlFor="w-table">Table</label><input id="w-table" required value={f.table_name} onChange={(e) => setF({ ...f, table_name: e.target.value })} placeholder="sensor_readings" /></div>
          </div>
          <div className="form-group"><label htmlFor="w-name">Display name (optional)</label><input id="w-name" type="text" value={f.display_name} onChange={(e) => setF({ ...f, display_name: e.target.value })} placeholder="Sensor readings" /></div>
          {err && <div className="flash danger">{err}</div>}
          <div className="modal-footer">
            <button type="button" className="btn btn-ghost" onClick={onClose}>Cancel</button>
            <button type="submit" className="btn btn-primary">Watch table</button>
          </div>
        </form>
      )}
    </Modal>
  );
}

function GroupModal({ watches, onClose, onSaved }: { watches: Watch[]; onClose: () => void; onSaved: (m: string) => void }) {
  const names = useMemo(() => [...new Set(watches.map((w) => w.group_name).filter(Boolean) as string[])].sort(), [watches]);
  const [pick, setPick] = useState("__new__");
  const [newName, setNewName] = useState("");
  const [ids, setIds] = useState<number[]>([]);
  const [err, setErr] = useState("");
  function choose(v: string) {
    setPick(v);
    setIds(v === "__new__" ? [] : watches.filter((w) => w.group_name === v).map((w) => w.id));
  }
  async function submit(e: FormEvent) {
    e.preventDefault();
    const name = pick === "__new__" ? newName.trim() : pick;
    if (!name) { setErr("Group name is required."); return; }
    try { await api("/dbmon/groups", { method: "PUT", body: { name, watch_ids: ids } }); onSaved(`Hospital group '${name}' saved.`); }
    catch (ex) { setErr(ex instanceof Error ? ex.message : "Could not save"); }
  }
  return (
    <Modal title="Hospital group" onClose={onClose} width={560}>
      <form onSubmit={submit}>
        <div className="form-group"><label htmlFor="g-pick">Group</label>
          <select id="g-pick" value={pick} onChange={(e) => choose(e.target.value)}>
            <option value="__new__">+ Create new group…</option>
            {names.map((n) => <option key={n} value={n}>{n}</option>)}
          </select></div>
        {pick === "__new__" && (
          <div className="form-group"><label htmlFor="g-new">Group name</label>
            <input id="g-new" type="text" value={newName} onChange={(e) => setNewName(e.target.value)} placeholder="e.g. Bharath Oncology" /></div>
        )}
        <div className="form-group"><label>Tables in this group</label>
          <div className="srv-box" style={{ maxHeight: 260, flexDirection: "column", flexWrap: "nowrap" }}>
            {watches.map((w) => (
              <label key={w.id} style={{ display: "flex", alignItems: "center", gap: 8, margin: 0, fontSize: 13, color: "var(--text)", fontWeight: 500 }}>
                <input type="checkbox" style={{ width: "auto" }} checked={ids.includes(w.id)}
                       onChange={() => setIds(ids.includes(w.id) ? ids.filter((x) => x !== w.id) : [...ids, w.id])} />
                {w.display_name} <span className="text-muted" style={{ fontSize: 11 }}>{w.schema_name}.{w.table_name}</span>
              </label>
            ))}
            {watches.length === 0 && <span className="text-muted">No watched tables yet.</span>}
          </div></div>
        {err && <div className="flash danger">{err}</div>}
        <div className="modal-footer">
          <button type="button" className="btn btn-ghost" onClick={onClose}>Cancel</button>
          <button type="submit" className="btn btn-primary">Save group</button>
        </div>
      </form>
    </Modal>
  );
}

type Filter = "all" | "dead" | "live" | "paused";

export default function DbMonitor() {
  const [d, setD] = useState<Overview | null>(null);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [q, setQ] = useState("");
  const [filter, setFilter] = useState<Filter>("all");
  const [modal, setModal] = useState<"conn" | "watch" | "group" | null>(null);
  const [closed, setClosed] = useState<Set<string>>(new Set());
  const [tests, setTests] = useState<Record<number, string>>({});

  const load = useCallback(() => api<Overview>("/dbmon").then((x) => { setD(x); setError(""); }).catch((e) => setError(e.message)), []);
  useEffect(() => { load(); const t = setInterval(load, 10000); return () => clearInterval(t); }, [load]);

  const watches = d?.watches ?? [];
  const manage = !!d?.can_manage;
  const deadMin = d?.dead_threshold_minutes ?? 5;
  const counts = { live: 0, dead: 0, paused: 0 };
  let rpm = 0, rows = 0;
  for (const w of watches) {
    const s = stateOf(w);
    if (s === "live") counts.live++; else if (s === "dead" || s === "error") counts.dead++; else if (s === "paused") counts.paused++;
    rpm += w.check?.rows_last_1min ?? 0; rows += w.check?.total_rows ?? 0;
  }
  const active = watches.length - counts.paused;
  const lastCheck = watches.map((w) => w.checked_at).filter(Boolean).sort().slice(-1)[0] ?? null;

  const visible = (w: Watch) => {
    const s = stateOf(w);
    if (filter === "live" && s !== "live") return false;
    if (filter === "dead" && s !== "dead" && s !== "error") return false;
    if (filter === "paused" && s !== "paused") return false;
    const n = q.trim().toLowerCase();
    return !n || [w.display_name, w.schema_name, w.table_name, w.conn_name, w.group_name].some((v) => (v ?? "").toLowerCase().includes(n));
  };

  // Named groups first-come order, then ungrouped watches each on their own.
  const blocks: { name: string | null; items: Watch[] }[] = [];
  const byName = new Map<string, { name: string; items: Watch[] }>();
  for (const w of watches.filter(visible)) {
    if (w.group_name) {
      if (!byName.has(w.group_name)) { const g = { name: w.group_name, items: [] as Watch[] }; byName.set(w.group_name, g); blocks.push(g); }
      byName.get(w.group_name)!.items.push(w);
    } else blocks.push({ name: null, items: [w] });
  }

  const saved = (m: string) => { setModal(null); setNotice(m); load(); };
  async function testConn(c: Conn) {
    setTests((t) => ({ ...t, [c.id]: "Testing…" }));
    try {
      const r = await api<{ ok: boolean; version?: string; error?: string }>(`/dbmon/connections/${c.id}/test`, { method: "POST" });
      setTests((t) => ({ ...t, [c.id]: r.ok ? `✓ ${r.version?.split(",")[0]}` : `✕ ${r.error}` }));
    } catch (e) { setTests((t) => ({ ...t, [c.id]: `✕ ${e instanceof Error ? e.message : "failed"}` })); }
  }
  async function deleteConn(c: Conn) {
    const n = watches.filter((w) => w.conn_id === c.id).length;
    if (!confirm(`Delete connection '${c.name}'?${n ? ` Its ${n} watched table(s) will be removed too.` : ""}`)) return;
    try { await api(`/dbmon/connections/${c.id}`, { method: "DELETE" }); setNotice(`Connection '${c.name}' removed.`); load(); }
    catch (e) { setError(e instanceof Error ? e.message : "Could not delete"); }
  }

  const groupState = (items: Watch[]) => {
    const st = items.map(stateOf);
    if (st.some((s) => s === "dead" || s === "error")) return "dead";
    if (st.some((s) => s === "live")) return "live";
    return "";
  };

  return (
    <div className="dbm">
      <div className="page-header">
        <div><h1>DB Monitor</h1>
          <p>Live data-flow health for external PostgreSQL feeds. Updates every 10s · last check {lastCheck ? fmtAgo(lastCheck) : "—"}</p></div>
        {manage && (
          <div style={{ display: "flex", gap: 10, flexWrap: "wrap" }}>
            <button className="btn btn-ghost btn-sm" onClick={() => setModal("conn")}>+ Connection</button>
            <button className="btn btn-ghost btn-sm" onClick={() => setModal("group")}>+ Hospital Group</button>
            <button className="btn btn-primary btn-sm" onClick={() => setModal("watch")}>+ Watch Table</button>
          </div>
        )}
      </div>

      {notice && <div className="flash-messages"><div className="flash success">{notice}</div></div>}
      {error && <div className="flash-messages"><div className="flash danger">{error}</div></div>}

      <div className="kpi-grid">
        <div className="kpi k-ocean"><div className="kpi-top"><span className="kpi-label">Tables watched</span><span className="kpi-icon"><Icon name="database" /></span></div>
          <div className="kpi-value">{watches.length}</div><div className="kpi-sub">{d?.connections.length ?? 0} connection{d?.connections.length === 1 ? "" : "s"}</div></div>
        <div className="kpi k-mint"><div className="kpi-top"><span className="kpi-label">Live</span><span className="kpi-icon"><Icon name="home" /></span></div>
          <div className="kpi-value">{counts.live}</div><div className="kpi-bar"><i style={{ width: `${active ? (counts.live / active) * 100 : 0}%` }} /></div></div>
        <div className="kpi k-red"><div className="kpi-top"><span className="kpi-label">Stopped</span><span className="kpi-icon"><Icon name="incident" /></span></div>
          <div className="kpi-value">{counts.dead}</div><div className="kpi-sub">no new rows in {deadMin}+ min</div></div>
        <div className="kpi k-sunset"><div className="kpi-top"><span className="kpi-label">Paused</span><span className="kpi-icon"><Icon name="dot" /></span></div>
          <div className="kpi-value">{counts.paused}</div><div className="kpi-sub">monitoring turned off</div></div>
        <div className="kpi k-violet"><div className="kpi-top"><span className="kpi-label">Ingest rate</span><span className="kpi-icon"><Icon name="reports" /></span></div>
          <div className="kpi-value">{fmtCount(rpm)}</div><div className="kpi-sub">rows per minute, all tables</div></div>
        <div className="kpi k-pink"><div className="kpi-top"><span className="kpi-label">Total rows</span><span className="kpi-icon"><Icon name="database" /></span></div>
          <div className="kpi-value">{fmtCount(rows)}</div><div className="kpi-sub">estimated, across watched tables</div></div>
      </div>

      {watches.length === 0 ? (
        <div className="card" style={{ textAlign: "center", padding: 48 }}>
          <div style={{ fontWeight: 600, fontSize: 16, marginBottom: 6 }}>{d ? "No tables watched yet" : "Loading…"}</div>
          {d && <div className="text-muted" style={{ fontSize: 13 }}>Add a connection and watch a table to see live status here.</div>}
        </div>
      ) : (
        <>
          <div className="section-head">
            <h2>Watched tables</h2>
            <div style={{ display: "flex", gap: 10, alignItems: "center", flexWrap: "wrap" }}>
              <input type="search" value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search tables, groups…" aria-label="Search watched tables"
                     style={{ width: 240, height: 34, borderRadius: 99, padding: "0 14px" }} />
              <div className="filter-chips">
                {(["all", "dead", "live", "paused"] as Filter[]).map((f) => (
                  <button key={f} type="button" className={`fchip${filter === f ? " active" : ""}`} onClick={() => setFilter(f)}>
                    {f === "all" ? "All" : f === "dead" ? `Stopped ${counts.dead}` : f === "live" ? `Live ${counts.live}` : `Paused ${counts.paused}`}
                  </button>
                ))}
              </div>
            </div>
          </div>
          {blocks.map((b, i) => b.name ? (
            <div key={`g-${b.name}`} className="wgroup-card">
              <div className={`wgroup-header${closed.has(b.name) ? "" : " open"}`}
                   onClick={() => setClosed((p) => { const n = new Set(p); if (n.has(b.name!)) n.delete(b.name!); else n.add(b.name!); return n; })}>
                <span className={`wgroup-pill ${groupState(b.items)}`}><span className="status-dot" /></span>
                <span className="chev">▸</span>
                <span className="wgroup-name">{b.name}</span>
                <span className="wgroup-sub">{b.items.length} table{b.items.length === 1 ? "" : "s"}</span>
              </div>
              {!closed.has(b.name) && (
                <div className="wgroup-body open">
                  {b.items.map((w) => <WatchCard key={w.id} w={w} manage={manage} deadMin={deadMin} onChange={load} onError={setError} />)}
                </div>
              )}
            </div>
          ) : <WatchCard key={`w-${b.items[0].id}-${i}`} w={b.items[0]} manage={manage} deadMin={deadMin} onChange={load} onError={setError} />)}
          {blocks.length === 0 && <div className="text-muted" style={{ padding: 20 }}>No watched tables match.</div>}
        </>
      )}

      {manage && (d?.connections.length ?? 0) > 0 && (
        <div className="card mt-3">
          <div className="card-title">DB connections</div>
          <div className="table-wrap">
            <table>
              <thead><tr><th>Name</th><th>Host</th><th>Database</th><th>User</th><th>Test</th><th>Actions</th></tr></thead>
              <tbody>
                {d!.connections.map((c) => (
                  <tr key={c.id} className="conn-row">
                    <td className="mono" style={{ fontWeight: 600 }}>{c.name}</td>
                    <td className="mono text-muted">{c.host}:{c.port}</td>
                    <td className="mono text-muted">{c.dbname}</td>
                    <td className="mono text-muted">{c.username}</td>
                    <td style={{ maxWidth: 320, fontSize: 12, color: tests[c.id]?.startsWith("✓") ? "var(--green)" : tests[c.id]?.startsWith("✕") ? "var(--red)" : undefined }}>
                      {tests[c.id] ?? <button className="btn btn-ghost btn-sm" onClick={() => testConn(c)}>Test</button>}
                    </td>
                    <td><button className="btn btn-danger btn-sm" onClick={() => deleteConn(c)}>Delete</button></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {modal === "conn" && <ConnectionModal onClose={() => setModal(null)} onSaved={saved} />}
      {modal === "watch" && <WatchModal conns={d?.connections ?? []} onClose={() => setModal(null)} onSaved={saved} />}
      {modal === "group" && <GroupModal watches={watches} onClose={() => setModal(null)} onSaved={saved} />}
    </div>
  );
}
