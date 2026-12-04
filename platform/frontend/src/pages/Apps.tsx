/**
 * Applications → PM2 / Docker / Systemd / Processes: one list across every
 * server you can see, from each agent's latest snapshot (read-only).
 * Same KPI tiles, filter chips and tables as the other list pages.
 */
import { useCallback, useEffect, useState } from "react";
import { Link } from "react-router-dom";
import Icon from "../components/Icon";
import { api } from "../lib/api";
import { fmtAgo, fmtDuration } from "../lib/format";

type Pm2 = { name: string; id: number | string | null; user: string | null; status: string; cpu: number | null; memory_mb: number | null;
  restarts: number; uptime_secs: number | null; mode: string };
type Container = { id: string; name: string; image: string | null; state: string; status: string | null; health?: string | null;
  restart_count?: number; exit_code?: number | null; oom_killed?: boolean; cpu_percent?: number; mem_used_mb?: number; mem_limit_mb?: number };
type DockerInfo = { error?: string; version?: string; running?: number; stopped?: number; containers?: Container[] };
type Service = { name: string; description: string; state: string; sub: string; enabled: string | null; restarts: number | null;
  result?: string | null; active_secs?: number; mem_mb?: number; cpu_percent?: number };
type ServicesInfo = { manager: "systemd" | "windows"; units: Service[] };
type Proc = { pid: number; name: string; cpu_percent?: number; mem_percent?: number; status?: string; username?: string };
type Srv = { table_name: string; system_name: string; location: string; status: string; last_seen: string | null;
  pm2: Pm2[]; pm2_at: string | null; processes: Proc[]; docker: DockerInfo | null; services: ServicesInfo | null; apps_at: string | null };

export type AppKind = "pm2" | "docker" | "systemd" | "processes";
const TITLE: Record<AppKind, [string, string]> = {
  pm2: ["PM2", "PM2 applications on every server (camera processing, APIs…), from the latest agent report"],
  docker: ["Docker", "Containers on every server, from the agents' read-only Docker snapshot (about once a minute)"],
  systemd: ["Services", "systemd units and Windows services on every server, from the agents' read-only snapshot"],
  processes: ["Processes", "The busiest processes on every server right now, by CPU"],
};
const mb = (v?: number | null) => (v == null ? "—" : v >= 1024 ? `${(v / 1024).toFixed(1)} GB` : `${v.toFixed(v < 10 ? 1 : 0)} MB`);

type Row = { srv: Srv; key: string; name: string; sub: string; state: string; bad: boolean; badge: string; restarts: number; cells: (string | JSX.Element)[] };

function rowsFor(kind: AppKind, servers: Srv[]): { head: string[]; rows: Row[]; empty: string } {
  const rows: Row[] = [];
  for (const s of servers) {
    if (kind === "pm2") for (const p of s.pm2) {
      const bad = p.status !== "online";
      rows.push({ srv: s, key: `${s.table_name}|${p.user}|${p.name}|${p.id}`, name: p.name, sub: p.user ? `user ${p.user}` : "", state: p.status, bad,
        badge: bad ? (p.status === "stopped" ? "badge-warning" : "badge-offline") : "badge-online", restarts: p.restarts,
        cells: [p.cpu == null ? "—" : `${p.cpu.toFixed(1)}%`, mb(p.memory_mb), p.uptime_secs != null ? fmtDuration(p.uptime_secs) : "—",
          <span style={{ color: p.restarts > 0 ? "var(--yellow)" : undefined }}>{p.restarts}</span>, p.mode || "—"] });
    }
    if (kind === "docker") for (const c of s.docker?.containers ?? []) {
      const bad = c.state === "restarting" || c.state === "dead" || c.health === "unhealthy" || !!c.oom_killed
        || ((c.state === "exited" || c.state === "stopped") && (c.exit_code ?? 0) !== 0);
      rows.push({ srv: s, key: `${s.table_name}|${c.id}`, name: c.name, sub: c.image ?? "", state: c.state + (c.health ? ` · ${c.health}` : ""), bad,
        badge: bad ? "badge-offline" : c.state === "running" ? "badge-online" : "badge-info", restarts: c.restart_count ?? 0,
        cells: [c.cpu_percent == null ? "—" : `${c.cpu_percent.toFixed(1)}%`, c.mem_used_mb == null ? "—" : `${mb(c.mem_used_mb)}${c.mem_limit_mb ? ` / ${mb(c.mem_limit_mb)}` : ""}`,
          <span style={{ color: (c.restart_count ?? 0) > 0 ? "var(--yellow)" : undefined }}>{c.restart_count ?? "—"}</span>, c.status ?? "—"] });
    }
    if (kind === "systemd") for (const u of s.services?.units ?? []) {
      const bad = u.state === "failed" || (u.state === "inactive" && (u.enabled === "enabled" || u.enabled === "automatic"));
      rows.push({ srv: s, key: `${s.table_name}|${u.name}`, name: u.name, sub: u.description, state: u.state === "active" ? u.sub || "running" : u.state, bad,
        badge: u.state === "active" ? "badge-online" : u.state === "failed" ? "badge-offline" : bad ? "badge-warning" : "badge-info", restarts: u.restarts ?? 0,
        cells: [u.enabled ?? "—", u.active_secs != null ? fmtDuration(u.active_secs) : "—", mb(u.mem_mb),
          <span style={{ color: (u.restarts ?? 0) > 0 ? "var(--yellow)" : undefined }}>{u.restarts ?? "—"}</span>] });
    }
    if (kind === "processes") for (const p of s.processes) {
      const cpu = p.cpu_percent ?? 0;
      rows.push({ srv: s, key: `${s.table_name}|${p.pid}`, name: p.name, sub: `pid ${p.pid}${p.username ? ` · ${p.username}` : ""}`, state: p.status ?? "—",
        bad: cpu >= 80, badge: cpu >= 80 ? "badge-warning" : "badge-info", restarts: 0,
        cells: [<b style={{ color: cpu >= 80 ? "var(--yellow)" : undefined }}>{cpu.toFixed(1)}%</b>, p.mem_percent == null ? "—" : `${p.mem_percent.toFixed(1)}%`] });
    }
  }
  rows.sort((a, b) => Number(b.bad) - Number(a.bad) || a.srv.system_name.localeCompare(b.srv.system_name) || a.name.localeCompare(b.name));
  const head = { pm2: ["CPU", "Memory", "Up for", "Restarts", "Mode"], docker: ["CPU", "Memory", "Restarts", "Status"],
    systemd: ["Start", "Up for", "Memory", "Restarts"], processes: ["CPU", "Memory"] }[kind];
  const empty = { pm2: "No PM2 applications reported. Agents list PM2 apps of every user on Linux servers.",
    docker: "No containers reported. Docker snapshots come from agents on servers that run Docker (updated agents only).",
    systemd: "No services reported. Snapshots come from updated agents about once a minute while a server is online.",
    processes: "No process data yet." }[kind];
  return { head, rows, empty };
}

export default function Apps({ kind }: { kind: AppKind }) {
  const [d, setD] = useState<Srv[] | null>(null);
  const [err, setErr] = useState("");
  const [filter, setFilter] = useState<"bad" | "all">("all");
  const [server, setServer] = useState("");
  const [q, setQ] = useState("");
  const load = useCallback(() => api<{ servers: Srv[] }>("/servers/apps").then((r) => { setD(r.servers); setErr(""); }).catch((e) => setErr(e.message)), []);
  useEffect(() => { load(); const t = setInterval(load, 30000); return () => clearInterval(t); }, [load]);
  useEffect(() => { setFilter("all"); setQ(""); }, [kind]);

  const servers = d ?? [];
  const { head, rows, empty } = rowsFor(kind, servers);
  const shown = rows.filter((r) => (filter === "all" || r.bad) && (!server || r.srv.table_name === server)
    && (!q.trim() || `${r.name} ${r.sub} ${r.srv.system_name} ${r.srv.location}`.toLowerCase().includes(q.trim().toLowerCase())));
  const withAny = new Set(rows.map((r) => r.srv.table_name)).size;
  const bad = rows.filter((r) => r.bad).length;
  const [title, sub] = TITLE[kind];
  const badLabel = kind === "processes" ? "Over 80% CPU" : "Needs attention";
  const stale = servers.filter((s) => s.status !== "online").length;

  return (
    <>
      <div className="page-header">
        <div><h1>{title}</h1><p>{sub}</p></div>
        <button className="btn btn-ghost" onClick={load}>Refresh</button>
      </div>
      {err && <div className="flash-messages"><div className="flash danger">{err}</div></div>}
      <div className="kpi-grid">
        <div className="kpi k-ocean"><div className="kpi-top"><span className="kpi-label">{kind === "systemd" ? "Services" : kind === "docker" ? "Containers" : kind === "pm2" ? "Applications" : "Processes"}</span><span className="kpi-icon"><Icon name="grid" /></span></div>
          <div className="kpi-value">{d ? rows.length : "—"}</div><div className="kpi-sub">listed</div></div>
        <div className="kpi k-mint"><div className="kpi-top"><span className="kpi-label">Healthy</span><span className="kpi-icon"><Icon name="home" /></span></div>
          <div className="kpi-value">{d ? rows.length - bad : "—"}</div><div className="kpi-bar"><i style={{ width: `${rows.length ? ((rows.length - bad) / rows.length) * 100 : 0}%` }} /></div></div>
        <div className="kpi k-red"><div className="kpi-top"><span className="kpi-label">{badLabel}</span><span className="kpi-icon"><Icon name="incident" /></span></div>
          <div className="kpi-value">{d ? bad : "—"}</div><div className="kpi-sub">{kind === "pm2" ? "stopped or errored" : kind === "docker" ? "crashed, unhealthy, restarting" : kind === "systemd" ? "failed, or enabled but stopped" : "busy right now"}</div></div>
        <div className="kpi k-violet"><div className="kpi-top"><span className="kpi-label">Servers</span><span className="kpi-icon"><Icon name="servers" /></span></div>
          <div className="kpi-value">{d ? withAny : "—"}</div><div className="kpi-sub">of {servers.length} with data</div></div>
        <div className="kpi k-sunset"><div className="kpi-top"><span className="kpi-label">Offline servers</span><span className="kpi-icon"><Icon name="bell" /></span></div>
          <div className="kpi-value">{d ? stale : "—"}</div><div className="kpi-sub">showing last known data</div></div>
        <div className="kpi k-pink"><div className="kpi-top"><span className="kpi-label">Restarts</span><span className="kpi-icon"><Icon name="reports" /></span></div>
          <div className="kpi-value">{kind === "processes" ? "—" : d ? rows.filter((r) => r.restarts > 0).length : "—"}</div>
          <div className="kpi-sub">{kind === "processes" ? "not tracked" : "items that restarted"}</div></div>
      </div>

      <div className="panel">
        <div className="panel-head" style={{ flexWrap: "wrap", gap: 10 }}>
          <div className="filter-chips">
            <button type="button" className={`fchip${filter === "all" ? " active" : ""}`} onClick={() => setFilter("all")}>All ({rows.length})</button>
            <button type="button" className={`fchip${filter === "bad" ? " active" : ""}`} onClick={() => setFilter("bad")}>{badLabel} ({bad})</button>
          </div>
          <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
            <select aria-label="Server" value={server} onChange={(e) => setServer(e.target.value)} style={{ maxWidth: 240 }}>
              <option value="">All servers</option>
              {servers.map((s) => <option key={s.table_name} value={s.table_name}>{s.system_name} ({s.location})</option>)}
            </select>
            <input type="search" placeholder="Search…" value={q} onChange={(e) => setQ(e.target.value)} style={{ maxWidth: 240 }} />
          </div>
        </div>
        {!d ? <div className="text-muted">Loading…</div> : rows.length === 0 ? (
          <div className="empty-chart" style={{ minHeight: 160 }}><b>Nothing reported</b>{empty}</div>
        ) : (
          <div className="table-wrap"><table>
            <thead><tr><th>Server</th><th>Name</th><th>State</th>{head.map((h) => <th key={h}>{h}</th>)}</tr></thead>
            <tbody>{shown.map((r) => (
              <tr key={r.key}>
                <td style={{ whiteSpace: "nowrap" }}><Link to={`/servers/${r.srv.table_name}`} style={{ fontWeight: 600 }}>{r.srv.system_name}</Link>
                  <div className="text-muted" style={{ fontSize: 11 }}>{r.srv.location}{r.srv.status !== "online" ? ` · offline, ${fmtAgo(r.srv.last_seen)}` : ""}</div></td>
                <td><div className="mono" style={{ fontWeight: 600 }}>{r.name}</div>{r.sub && <div className="text-muted" style={{ fontSize: 11, maxWidth: 320, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }} title={r.sub}>{r.sub}</div>}</td>
                <td><span className={`badge ${r.badge}`}>{r.state}</span></td>
                {r.cells.map((c, i) => <td key={i} style={{ fontSize: 13 }}>{c}</td>)}
              </tr>))}
              {shown.length === 0 && <tr><td colSpan={3 + head.length} className="text-muted">Nothing matches.</td></tr>}
            </tbody>
          </table></div>
        )}
      </div>
    </>
  );
}
