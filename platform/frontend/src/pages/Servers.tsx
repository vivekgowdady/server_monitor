import { Fragment, useCallback, useEffect, useMemo, useState } from "react";
import { Link } from "react-router-dom";
import Icon from "../components/Icon";
import { DeleteServerModal, EditServerModal, Suggest } from "../components/ServerManage";
import { api } from "../lib/api";
import { fmtAgo } from "../lib/format";

export type ServerRow = {
  system_name: string;
  location: string;
  table_name: string;
  os_type: string | null;
  hostname: string | null;
  public_ip: string | null;
  last_seen: string | null;
  status: string;
  alerts_enabled: boolean;
  organization?: string;
  department?: string;
  cpu: number | null;
  ram: number | null;
  disk: number | null;
  pm2: { online: number; total: number } | null;
  hot: boolean;
};

type ListOut = { servers: ServerRow[]; thresholds: { cpu: number; ram: number; disk: number }; can_manage?: boolean };
type Filter = "" | "online" | "offline" | "hot";
type GroupBy = "none" | "organization" | "department" | "location";
const GROUP_LABEL: Record<Exclude<GroupBy, "none">, string> = { organization: "organization", department: "department", location: "location" };

function remember(key: string, fallback: string): string {
  try { return localStorage.getItem(key) ?? fallback; } catch { return fallback; }
}
function store(key: string, v: string) {
  try { localStorage.setItem(key, v); } catch { /* private mode */ }
}

function Meter({ value, limit, grad }: { value: number | null; limit: number; grad: string }) {
  if (value == null) return <span className="text-muted">—</span>;
  return (
    <div className="meter">
      <div className="meter-top"><span /><b className={value >= limit ? "hot" : ""}>{value.toFixed(0)}%</b></div>
      <div className="meter-bar"><i style={{ width: `${Math.min(value, 100)}%`, background: `var(${grad})` }} /></div>
    </div>
  );
}

function Kpi({ label, value, sub, tone, icon, bar }: {
  label: string; value: React.ReactNode; sub?: string; tone: string; icon: string; bar?: number;
}) {
  return (
    <div className={`kpi ${tone}`}>
      <div className="kpi-top"><span className="kpi-label">{label}</span><span className="kpi-icon"><Icon name={icon} /></span></div>
      <div className="kpi-value">{value}</div>
      {sub && <div className="kpi-sub">{sub}</div>}
      {bar !== undefined && <div className="kpi-bar"><i style={{ width: `${Math.min(Math.max(bar, 0), 100)}%` }} /></div>}
    </div>
  );
}

export default function Servers() {
  const [data, setData] = useState<ListOut | null>(null);
  const [error, setError] = useState("");
  const [q, setQ] = useState("");
  const [filter, setFilter] = useState<Filter>("");
  const [groupBy, setGroupBy] = useState<GroupBy>(() => remember("servers.groupBy", "none") as GroupBy);
  const [org, setOrg] = useState("");
  const [dept, setDept] = useState("");
  const [collapsed, setCollapsed] = useState<Set<string>>(new Set());
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [bulk, setBulk] = useState({ organization: "", department: "" });
  const [editing, setEditing] = useState<ServerRow | null>(null);
  const [deleting, setDeleting] = useState<ServerRow | null>(null);
  const [notice, setNotice] = useState<{ kind: string; msg: string } | null>(null);

  const load = useCallback(() => api<ListOut>("/servers")
    .then((d) => { setData(d); setError(""); })
    .catch((e) => setError(e.message)), []);
  useEffect(() => {
    load();
    const t = setInterval(load, 15000);
    return () => clearInterval(t);
  }, [load]);
  useEffect(() => store("servers.groupBy", groupBy), [groupBy]);

  const servers = data?.servers ?? [];
  const th = data?.thresholds ?? { cpu: 90, ram: 90, disk: 85 };
  const online = servers.filter((s) => s.status === "online").length;
  const withMetrics = servers.filter((s) => s.cpu != null);
  const avg = (k: "cpu" | "ram") => withMetrics.length ? withMetrics.reduce((a, s) => a + (s[k] ?? 0), 0) / withMetrics.length : 0;
  const hot = servers.filter((s) => s.hot).length;
  const locations = new Set(servers.map((s) => s.location)).size;
  const manage = !!data?.can_manage;
  const orgs = useMemo(() => [...new Set(servers.map((s) => s.organization || "").filter(Boolean))].sort(), [servers]);
  const depts = useMemo(() => [...new Set(servers.map((s) => s.department || "").filter(Boolean))].sort(), [servers]);

  const shown = useMemo(() => {
    const needle = q.trim().toLowerCase();
    return servers.filter((s) => {
      if (filter === "online" && s.status !== "online") return false;
      if (filter === "offline" && s.status === "online") return false;
      if (filter === "hot" && !s.hot) return false;
      if (org && (org === "-" ? !!s.organization : s.organization !== org)) return false;
      if (dept && (dept === "-" ? !!s.department : s.department !== dept)) return false;
      if (!needle) return true;
      return [s.system_name, s.location, s.hostname, s.public_ip, s.os_type, s.organization, s.department]
        .some((v) => (v ?? "").toLowerCase().includes(needle));
    });
  }, [servers, q, filter, org, dept]);

  const groups = useMemo(() => {
    if (groupBy === "none") return [{ key: "", label: "", rows: shown }];
    const by = new Map<string, ServerRow[]>();
    for (const s of shown) {
      const k = (s[groupBy] as string | undefined) || "";
      by.set(k, [...(by.get(k) ?? []), s]);
    }
    return [...by.entries()].sort(([a], [b]) => (a === "" ? 1 : b === "" ? -1 : a.localeCompare(b)))
      .map(([k, rows]) => ({ key: k, label: k || `No ${GROUP_LABEL[groupBy]}`, rows }));
  }, [shown, groupBy]);

  const toggle = (t: string) => setSelected((p) => { const n = new Set(p); n.has(t) ? n.delete(t) : n.add(t); return n; });
  const allShown = shown.length > 0 && shown.every((s) => selected.has(s.table_name));
  async function applyBulk(clear?: "organization" | "department") {
    const body: Record<string, unknown> = { tables: [...selected] };
    if (clear) body[clear] = "";
    else {
      if (bulk.organization.trim()) body.organization = bulk.organization;
      if (bulk.department.trim()) body.department = bulk.department;
    }
    try {
      const r = await api<{ updated: number }>("/servers/bulk-group", { method: "POST", body });
      setNotice({ kind: "success", msg: `${r.updated} server${r.updated === 1 ? "" : "s"} updated.` });
      setSelected(new Set()); setBulk({ organization: "", department: "" }); load();
    } catch (e) { setNotice({ kind: "danger", msg: e instanceof Error ? e.message : "Could not update" }); }
  }
  const cols = 10 + (manage ? 2 : 0);

  const chips: [Filter, string, number][] = [
    ["", "All", servers.length], ["online", "Online", online],
    ["offline", "Offline", servers.length - online], ["hot", "Over threshold", hot],
  ];

  return (
    <>
      <div className="page-header">
        <div>
          <h1>Registered Servers</h1>
          <p>{servers.length} machine{servers.length === 1 ? "" : "s"} visible to your account. Latest reading per server, refreshed every 15 seconds.</p>
        </div>
      </div>

      {error && <div className="flash-messages"><div className="flash danger">{error}</div></div>}
      {notice && <div className="flash-messages"><div className={`flash ${notice.kind}`}>{notice.msg}</div></div>}

      <div className="kpi-grid">
        <Kpi label="Total servers" value={servers.length} sub={`${locations} location${locations === 1 ? "" : "s"}${orgs.length ? ` · ${orgs.length} org${orgs.length === 1 ? "" : "s"}` : ""}${depts.length ? ` · ${depts.length} dept${depts.length === 1 ? "" : "s"}` : ""}`} tone="k-ocean" icon="servers" />
        <Kpi label="Online" value={online} tone="k-mint" icon="home" bar={servers.length ? (online / servers.length) * 100 : 0} />
        <Kpi label="Offline" value={servers.length - online} sub="not reporting right now" tone="k-red" icon="incident" />
        <Kpi label="Avg CPU" value={<>{avg("cpu").toFixed(1)}<small>%</small></>} tone="k-ocean" icon="servers" bar={avg("cpu")} />
        <Kpi label="Avg memory" value={<>{avg("ram").toFixed(1)}<small>%</small></>} tone="k-violet" icon="database" bar={avg("ram")} />
        <Kpi label="Over thresholds" value={hot} sub={`${servers.filter((s) => !s.alerts_enabled).length} with alerts muted`} tone="k-sunset" icon="bell" />
      </div>

      <div className="srv-toolbar">
        <h2>All servers</h2>
        <div className="srv-tools">
          <div className="srv-search">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2"><circle cx="11" cy="11" r="7" /><line x1="21" y1="21" x2="16.65" y2="16.65" /></svg>
            <input type="text" value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search name, location, hostname, IP…" aria-label="Search servers" />
          </div>
          <select aria-label="Group by" value={groupBy} onChange={(e) => { setGroupBy(e.target.value as GroupBy); setCollapsed(new Set()); }}
                  style={{ height: 36, width: "auto" }}>
            <option value="none">No grouping</option>
            <option value="organization">Group by organization</option>
            <option value="department">Group by department</option>
            <option value="location">Group by location</option>
          </select>
          {(orgs.length > 0 || org) && <select aria-label="Organization" value={org} onChange={(e) => setOrg(e.target.value)} style={{ height: 36, width: "auto" }}>
            <option value="">All organizations</option>{orgs.map((o) => <option key={o} value={o}>{o}</option>)}<option value="-">No organization</option>
          </select>}
          {(depts.length > 0 || dept) && <select aria-label="Department" value={dept} onChange={(e) => setDept(e.target.value)} style={{ height: 36, width: "auto" }}>
            <option value="">All departments</option>{depts.map((o) => <option key={o} value={o}>{o}</option>)}<option value="-">No department</option>
          </select>}
          <div className="filter-chips">
            {chips.map(([f, label, n]) => (
              <button key={label} type="button" className={`fchip${filter === f ? " active" : ""}`} onClick={() => setFilter(f)}>
                {label}<b>{n}</b>
              </button>
            ))}
          </div>
        </div>
      </div>

      {manage && selected.size > 0 && (
        <div className="panel" style={{ padding: "10px 14px", marginBottom: 10, display: "flex", gap: 10, alignItems: "center", flexWrap: "wrap" }}>
          <b>{selected.size} selected</b>
          <div style={{ width: 210 }}><Suggest id="bulk-org" value={bulk.organization} onChange={(v) => setBulk({ ...bulk, organization: v })} options={orgs} placeholder="Set organization…" /></div>
          <div style={{ width: 210 }}><Suggest id="bulk-dept" value={bulk.department} onChange={(v) => setBulk({ ...bulk, department: v })} options={depts} placeholder="Set department…" /></div>
          <button className="btn btn-primary btn-sm" disabled={!bulk.organization.trim() && !bulk.department.trim()} onClick={() => applyBulk()}>Apply</button>
          <button className="btn btn-ghost btn-sm" onClick={() => applyBulk("organization")}>Clear organization</button>
          <button className="btn btn-ghost btn-sm" onClick={() => applyBulk("department")}>Clear department</button>
          <button className="btn btn-ghost btn-sm" style={{ marginLeft: "auto" }} onClick={() => setSelected(new Set())}>Cancel</button>
        </div>
      )}

      <div className="panel" style={{ padding: "6px 8px" }}>
        <div className="table-wrap">
          <table className="srv-table">
            <thead>
              <tr>
                {manage && <th style={{ width: 34 }}><input type="checkbox" aria-label="Select all shown" checked={allShown}
                  onChange={() => setSelected(allShown ? new Set() : new Set(shown.map((s) => s.table_name)))} style={{ width: "auto", margin: 0 }} /></th>}
                <th>Server</th><th>Status</th><th className="hide-mobile">OS</th><th>CPU</th><th>RAM</th>
                <th className="hide-mobile">Disk</th><th>PM2</th><th className="hide-mobile">Public IP</th>
                <th className="hide-mobile">Last seen</th><th>Alerts</th>{manage && <th />}
              </tr>
            </thead>
            <tbody>
              {groups.map((g) => (
                <Fragment key={g.key || "_"}>
                {groupBy !== "none" && (
                  <tr className="srv-group-row" style={{ cursor: "pointer" }} onClick={() => setCollapsed((p) => { const n = new Set(p); n.has(g.key) ? n.delete(g.key) : n.add(g.key); return n; })}>
                    <td colSpan={cols} style={{ background: "var(--bg3)", padding: "10px 14px" }}>
                      <span style={{ display: "inline-block", width: 14 }}>{collapsed.has(g.key) ? "▸" : "▾"}</span>
                      <b style={{ fontFamily: "var(--font-head)" }}>{g.label}</b>
                      <span className="text-muted" style={{ marginLeft: 10, fontSize: 12 }}>
                        {g.rows.length} server{g.rows.length === 1 ? "" : "s"} · {g.rows.filter((x) => x.status === "online").length} online
                        {g.rows.some((x) => x.hot) ? ` · ${g.rows.filter((x) => x.hot).length} over threshold` : ""}</span>
                      {manage && <button type="button" className="btn btn-ghost btn-sm" style={{ marginLeft: 12 }}
                        onClick={(e) => { e.stopPropagation(); setSelected(new Set(g.rows.map((x) => x.table_name))); }}>Select group</button>}
                    </td>
                  </tr>
                )}
                {!collapsed.has(g.key) && g.rows.map((s) => {
                const on = s.status === "online";
                return (
                  <tr key={s.table_name} className="machine-row">
                    {manage && <td><input type="checkbox" aria-label={`Select ${s.system_name}`} checked={selected.has(s.table_name)}
                      onChange={() => toggle(s.table_name)} style={{ width: "auto", margin: 0 }} /></td>}
                    <td>
                      <Link className="srv-name" to={`/servers/${s.table_name}`}>
                        <span className={`srv-ico${on ? "" : " off"}`}><Icon name="servers" /></span>
                        <span>
                          <div className="srv-name-txt">{s.system_name}{s.hot && <span className="hot-flag">▲ hot</span>}</div>
                          <div className="srv-name-sub">{s.location}{s.hostname ? ` · ${s.hostname}` : ""}</div>
                          {(s.organization || s.department) && <div className="srv-name-sub" style={{ fontFamily: "inherit" }}>
                            {[s.organization, s.department].filter(Boolean).join(" · ")}</div>}
                        </span>
                      </Link>
                    </td>
                    <td><span className={`st-pill ${on ? "online" : "offline"}`}>{on ? "ONLINE" : "OFFLINE"}</span></td>
                    <td className="hide-mobile">{s.os_type ? <span className="os-chip">{s.os_type}</span> : <span className="text-muted">—</span>}</td>
                    <td><Meter value={s.cpu} limit={th.cpu} grad="--g-ocean" /></td>
                    <td><Meter value={s.ram} limit={th.ram} grad="--g-violet" /></td>
                    <td className="hide-mobile"><Meter value={s.disk} limit={th.disk} grad="--g-sunset" /></td>
                    <td>
                      {s.pm2 ? (
                        <span className={`pm2-chip${s.pm2.online < s.pm2.total ? " warn" : ""}`}>{s.pm2.online}/{s.pm2.total}</span>
                      ) : <span className="text-muted">—</span>}
                    </td>
                    <td className="hide-mobile mono">{s.public_ip ?? "—"}</td>
                    <td className="hide-mobile text-muted" title={s.last_seen ?? ""}>{fmtAgo(s.last_seen)}</td>
                    <td>{s.alerts_enabled ? <span className="badge badge-online">On</span> : <span className="badge badge-warning">Muted</span>}</td>
                    {manage && <td style={{ whiteSpace: "nowrap", textAlign: "right" }}>
                      <button type="button" className="btn btn-ghost btn-sm" onClick={() => setEditing(s)}>Edit</button>{" "}
                      <button type="button" className="btn btn-danger btn-sm" onClick={() => setDeleting(s)}>Delete</button></td>}
                  </tr>
                );
              })}
                </Fragment>
              ))}
              {shown.length === 0 && (
                <tr><td colSpan={cols} className="srv-empty">
                  {servers.length === 0
                    ? (data ? "No servers yet. Install the agent on a machine and it appears here." : "Loading…")
                    : "No servers match this search."}
                </td></tr>
              )}
            </tbody>
          </table>
        </div>
      </div>

      {editing && <EditServerModal server={editing} orgs={orgs} depts={depts} onClose={() => setEditing(null)}
        onSaved={(x) => { setEditing(null); setNotice({ kind: "success", msg: `'${x.system_name}' saved.` }); load(); }} />}
      {deleting && <DeleteServerModal server={deleting} onClose={() => setDeleting(null)}
        onDeleted={() => { setNotice({ kind: "success", msg: `'${deleting.system_name}' and its data were deleted.` }); setDeleting(null);
          setSelected((p) => { const n = new Set(p); n.delete(deleting.table_name); return n; }); load(); }} />}
    </>
  );
}
