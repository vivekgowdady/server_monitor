import { useEffect, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import EChart, { token } from "../components/EChart";
import { Donut, FlowChart, SLA_COLOR, SLA_LABEL, STATUS_COLOR, useTicketStats } from "../components/TicketCharts";
import Icon from "../components/Icon";
import { api } from "../lib/api";
import { every } from "../lib/poll";
import { useAuth } from "../lib/auth";
import { subscribe } from "../lib/live";
import { fmtAgo } from "../lib/format";
import { SEVERITIES, type Incident } from "../lib/incidents";
import { SevBadge, StatusBadge } from "./Incidents";

type Srv = { table_name: string; name: string; location: string; status: string; last_seen: string | null; os_type: string | null;
  cpu: number | null; ram: number | null; disk: number | null; peak?: number | null; reasons?: string[] };
type Home = {
  servers: { total: number; online: number; offline: number; limits: Record<string, number>;
    avg: { cpu: number | null; ram: number | null; disk: number | null }; attention: Srv[]; busiest: Srv[]; recent: Srv[] } | null;
  dvr: { total: number; online: number; offline: number; hospitals: number } | null;
  dbmon: { total: number; live: number; stopped: number; paused: number; rows_per_min: number } | null;
  incidents: null | { days: string[]; trend: Record<string, number[]>; active: number; by_severity: Record<string, number> };
};

const SEV_COLOR: Record<string, string> = { critical: "--red", high: "--orange", medium: "--yellow", low: "--accent", info: "--text-muted" };

function Kpi({ label, value, sub, tone, icon, pct, to }: {
  label: string; value: React.ReactNode; sub?: string; tone: string; icon: string; pct?: number | null; to?: string;
}) {
  const body = (
    <>
      <div className="kpi-top"><span className="kpi-label">{label}</span><span className="kpi-icon"><Icon name={icon} /></span></div>
      <div className="kpi-value">{value}</div>
      {sub && <div className="kpi-sub">{sub}</div>}
      {pct != null && <div className="kpi-bar"><i style={{ width: `${Math.min(Math.max(pct, 0), 100)}%` }} /></div>}
    </>
  );
  return to ? <Link to={to} className={`kpi ${tone}`}>{body}</Link> : <div className={`kpi ${tone}`}>{body}</div>;
}

function Meter({ v, limit, grad }: { v: number | null; limit: number; grad: string }) {
  if (v == null) return <span className="text-muted">—</span>;
  return (
    <div className="meter" style={{ minWidth: 90 }}>
      <div className="meter-top"><span /><b className={v >= limit ? "hot" : ""}>{v.toFixed(0)}%</b></div>
      <div className="meter-bar"><i style={{ width: `${Math.min(v, 100)}%`, background: `var(${grad})` }} /></div>
    </div>
  );
}

export default function OverviewPage() {
  const { user } = useAuth();
  const [d, setD] = useState<Home | null>(null);
  const [active, setActive] = useState<Incident[]>([]);
  const [error, setError] = useState("");

  useEffect(() => {
    let alive = true;
    const load = () => Promise.all([api<Home>("/home"), api<{ items: Incident[] }>("/incidents?status=active&limit=6").catch(() => ({ items: [] as Incident[] }))])
      .then(([h, l]) => { if (alive) { setD(h); setActive(l.items); setError(""); } })
      .catch((e) => { if (alive) setError(e.message); });
    load();
    const stop = every(load, 15000);
    const off = subscribe("incidents", load);
    return () => { alive = false; stop(); off(); };
  }, []);

  const s = d?.servers;
  const st = useTicketStats(14);
  const nav = useNavigate();
  const inc = d?.incidents;
  const urgent = inc ? (inc.by_severity.critical ?? 0) + (inc.by_severity.high ?? 0) : 0;
  const hour = new Date().getHours();
  const greet = hour < 12 ? "Good morning" : hour < 17 ? "Good afternoon" : "Good evening";

  return (
    <>
      <div className="page-header">
        <div><h1>{greet}, {user?.username}</h1><p>Your infrastructure at a glance. Refreshes every 15 seconds.</p></div>
        {inc && (inc.active === 0
          ? <span className="status-pill on">All clear</span>
          : <Link to="/incidents" className="status-pill off" style={{ textDecoration: "none" }}>{inc.active} active incident{inc.active === 1 ? "" : "s"}</Link>)}
      </div>
      {error && <div className="flash-messages"><div className="flash danger">{error}</div></div>}

      <div className="kpi-grid">
        {s && <Kpi label="Servers online" value={<>{s.online}<small>/ {s.total}</small></>} tone="k-mint" icon="servers"
                   pct={s.total ? (s.online / s.total) * 100 : 0} to="/servers" />}
        {s && <Kpi label="Servers offline" value={s.offline} sub="not reporting" tone={s.offline ? "k-red" : "k-violet"} icon="incident" to="/servers" />}
        <Kpi label="Active incidents" value={inc?.active ?? "–"} sub={`${urgent} critical or high`} tone={urgent ? "k-red" : "k-ocean"} icon="bell" to="/incidents" />
        {d?.dvr && <Kpi label="DVRs online" value={<>{d.dvr.online}<small>/ {d.dvr.total}</small></>}
                        sub={d.dvr.offline ? `${d.dvr.offline} offline` : `${d.dvr.hospitals} hospital${d.dvr.hospitals === 1 ? "" : "s"}`}
                        tone={d.dvr.offline ? "k-sunset" : "k-mint"} icon="home" to="/dvr" />}
        {d?.dbmon && <Kpi label="DB feeds live" value={<>{d.dbmon.live}<small>/ {d.dbmon.total}</small></>}
                          sub={d.dbmon.stopped ? `${d.dbmon.stopped} stopped` : `${d.dbmon.rows_per_min.toLocaleString()} rows/min`}
                          tone={d.dbmon.stopped ? "k-red" : "k-violet"} icon="database" to="/databases" />}
        {s && <Kpi label="Fleet CPU / RAM" value={<>{s.avg.cpu?.toFixed(0) ?? "–"}<small>% / {s.avg.ram?.toFixed(0) ?? "–"}%</small></>}
                   sub={`disk avg ${s.avg.disk?.toFixed(0) ?? "–"}%`} tone="k-ocean" icon="reports" pct={s.avg.cpu} />}
      </div>

      <div className="ov-grid">
        <div className="panel">
          <div className="panel-head"><div><div className="panel-title">Incidents, last 14 days</div><div className="panel-sub">Opened per day by severity</div></div>
            <Link to="/incidents" className="btn btn-ghost btn-sm">Incidents</Link></div>
          {inc && <EChart height={220} deps={[inc]} build={() => ({
            grid: { left: 4, right: 8, top: 28, bottom: 4, containLabel: true },
            legend: { top: 0, right: 0, icon: "roundRect", itemWidth: 10, itemHeight: 10, textStyle: { color: token("--chart-text") } },
            tooltip: { trigger: "axis", backgroundColor: token("--tooltip-bg"), borderWidth: 0, textStyle: { color: token("--tooltip-text") } },
            xAxis: { type: "category", data: inc.days.map((x) => new Date(x).toLocaleDateString(undefined, { day: "numeric", month: "short" })),
                     axisLabel: { color: token("--chart-text") }, axisLine: { lineStyle: { color: token("--chart-grid") } }, axisTick: { show: false } },
            yAxis: { type: "value", minInterval: 1, axisLabel: { color: token("--chart-text") }, splitLine: { lineStyle: { color: token("--chart-grid") } } },
            series: SEVERITIES.filter((sv) => inc.trend[sv]?.some((n) => n > 0)).map((sv) => ({
              name: sv, type: "bar", stack: "s", barMaxWidth: 22, data: inc.trend[sv], itemStyle: { color: token(SEV_COLOR[sv]), borderRadius: 2 } })),
          })} />}
        </div>
        <div className="panel">
          <div className="panel-head"><div><div className="panel-title">Fleet status</div><div className="panel-sub">Servers right now</div></div></div>
          {s && (s.total ? (
            <div style={{ display: "flex", alignItems: "center", gap: 18 }}>
              <div className="donut-box" style={{ width: 160, height: 160 }}>
                <EChart height={160} deps={[s.online, s.offline]} build={() => ({
                  series: [{ type: "pie", radius: ["68%", "90%"], label: { show: false }, silent: true,
                    data: [{ value: s.online, itemStyle: { color: token("--green") } }, { value: s.offline, itemStyle: { color: token("--red") } }] }],
                })} />
                <div className="donut-mid"><b>{Math.round((s.online / s.total) * 100)}%</b><span>online</span></div>
              </div>
              <div className="info-list" style={{ flex: 1 }}>
                <div className="info-item"><span className="dotx" style={{ background: "var(--g-mint)" }}>{s.online}</span><div><b>Online</b><span>reporting normally</span></div></div>
                <div className="info-item"><span className="dotx" style={{ background: "linear-gradient(135deg,#ff8a8a,#e5484d)" }}>{s.offline}</span><div><b>Offline</b><span>not reporting</span></div></div>
              </div>
            </div>
          ) : <div className="empty-chart"><b>No servers yet</b><Link to="/agents">Install an agent</Link></div>)}
        </div>
      </div>

      {st && (st.active.total > 0 || Object.values(st.opened_by_type).some((v) => v.some((n) => n > 0))) && (
        <div className="tc-strip">
          <div className="panel">
            <div className="panel-head"><div><div className="panel-title">Tickets, last 14 days</div>
              <div className="panel-sub">Opened by type, resolved, and open each day</div></div>
              <Link to="/incidents/reports" className="btn btn-ghost btn-sm">Reports</Link></div>
            <FlowChart st={st} height={210} />
          </div>
          <div className="panel">
            <div className="panel-head"><div><div className="panel-title">Open tickets</div>
              <div className="panel-sub">{st.active.unassigned} unassigned · {st.active.people} raised by people</div></div></div>
            <Donut data={st.active.by_status} colors={STATUS_COLOR} sub="open"
                   onPick={(k) => nav(`/incidents?status=${k === "open" || k === "in_progress" ? "working" : k}`)} />
          </div>
          <div className="panel">
            <div className="panel-head"><div><div className="panel-title">SLA right now</div><div className="panel-sub">Open tickets against their targets</div></div></div>
            <Donut data={st.active.by_sla} colors={SLA_COLOR} labels={SLA_LABEL} sub="open"
                   onPick={(k) => { if (k === "breached" || k === "due_soon") nav(`/incidents?sla=${k}`); }} />
          </div>
        </div>
      )}

      <div className="sd-grid">
        <div className="panel fill-panel">
          <div className="panel-head"><div><div className="panel-title">Active incidents</div><div className="panel-sub">Most urgent first</div></div>
            <Link to="/incidents" className="btn btn-ghost btn-sm">All</Link></div>
          {active.length === 0 ? <div className="empty-chart" style={{ minHeight: 120 }}><b>All clear</b>No active incidents.</div> : (
            <div className="table-wrap"><table><tbody>{active.map((i) => (
              <tr key={i.id}><td style={{ width: 100 }}><SevBadge s={i.severity} /></td>
                <td><Link to={`/incidents/${i.id}`} style={{ fontWeight: 600, textDecoration: "none" }}>{i.title}</Link>
                  <div className="text-muted" style={{ fontSize: 12 }}>{fmtAgo(i.opened_at)}</div></td>
                <td style={{ width: 120 }}><StatusBadge s={i.status} /></td></tr>))}</tbody></table></div>
          )}
        </div>
        {s && (
          <div className="panel fill-panel">
            <div className="panel-head"><div><div className="panel-title">Needs attention</div><div className="panel-sub">Offline or over the alert limits</div></div></div>
            {s.attention.length === 0 ? <div className="empty-chart" style={{ minHeight: 120 }}><b>Nothing to worry about</b>Every server is online and within limits.</div> : (
              <div className="table-wrap"><table><tbody>{s.attention.map((a) => (
                <tr key={a.table_name}><td><Link to={`/servers/${a.table_name}`} style={{ fontWeight: 600, textDecoration: "none" }}>{a.name}</Link>
                  <div className="text-muted" style={{ fontSize: 12 }}>{a.location}</div></td>
                  <td style={{ textAlign: "right" }}>{a.reasons?.map((r) => <span key={r} className={`badge ${r === "offline" ? "badge-offline" : "badge-warning"}`} style={{ marginLeft: 4 }}>{r}</span>)}</td></tr>))}</tbody></table></div>
            )}
          </div>
        )}
      </div>

      {s && s.busiest.length > 0 && (
        <div className="panel">
          <div className="panel-head"><div><div className="panel-title">Busiest servers</div><div className="panel-sub">Highest CPU, memory or disk right now</div></div>
            <Link to="/servers" className="btn btn-ghost btn-sm">All servers</Link></div>
          <div className="table-wrap"><table>
            <thead><tr><th>Server</th><th>CPU</th><th>Memory</th><th className="hide-mobile">Fullest disk</th><th className="hide-mobile">Last seen</th></tr></thead>
            <tbody>{s.busiest.map((b) => (
              <tr key={b.table_name}><td><Link to={`/servers/${b.table_name}`} style={{ fontWeight: 600, textDecoration: "none" }}>{b.name}</Link>
                <div className="text-muted" style={{ fontSize: 12 }}>{b.location}{b.os_type ? ` · ${b.os_type}` : ""}</div></td>
                <td><Meter v={b.cpu} limit={s.limits.cpu} grad="--g-ocean" /></td><td><Meter v={b.ram} limit={s.limits.ram} grad="--g-violet" /></td>
                <td className="hide-mobile"><Meter v={b.disk} limit={s.limits.disk} grad="--g-sunset" /></td>
                <td className="hide-mobile text-muted">{fmtAgo(b.last_seen)}</td></tr>))}</tbody>
          </table></div>
        </div>
      )}
    </>
  );
}
