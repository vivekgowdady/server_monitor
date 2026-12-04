/** Insights → Analytics: fleet trends, uptime ranking and incident statistics over 7 / 30 / 90 days. */
import { useEffect, useMemo, useState } from "react";
import { Link } from "react-router-dom";
import Chart, { type Series } from "../components/Chart";
import Icon from "../components/Icon";
import { api } from "../lib/api";
import { fmtDuration } from "../lib/format";
import { fmtMinutes, SOURCE_LABEL } from "../lib/incidents";

type Srv = { table_name: string; system_name: string; location: string; cpu_avg: number | null; cpu_max: number | null; ram_avg: number | null;
  ram_max: number | null; samples: number; uptime_pct: number | null; outages: number | null; longest_outage_secs: number | null };
type Out = { days: number; servers: Srv[]; trend: { day: string; cpu: number | null; ram: number | null }[];
  incidents: { total: number; per_day: { day: string; count: number }[]; by_severity: Record<string, number>; by_source: Record<string, number>;
    by_rule: { rule: string; label: string; count: number }[]; noisiest: { subject: string; count: number }[];
    mtta_minutes: number | null; mttr_minutes: number | null; auto_resolved: number };
  summary: { uptime_pct: number | null; cpu_avg: number | null; busiest: string | null; outages: number } };

const pct = (v: number | null | undefined) => (v == null ? "—" : `${v.toFixed(1)}%`);
const tone = (v: number | null, warn: number, crit: number) => (v == null ? undefined : v >= crit ? "var(--red)" : v >= warn ? "var(--yellow)" : undefined);

export default function Analytics() {
  const [days, setDays] = useState(7);
  const [d, setD] = useState<Out | null>(null);
  const [err, setErr] = useState("");
  const [sort, setSort] = useState<"uptime" | "cpu" | "ram">("uptime");
  useEffect(() => { setD(null); api<Out>(`/analytics?days=${days}`).then(setD).catch((e) => setErr(e.message)); }, [days]);

  const trend = useMemo<Series[]>(() => d ? [
    { name: "CPU", color: "g:ocean", area: true, data: d.trend.map((p) => [Date.parse(p.day), p.cpu]) },
    { name: "Memory", color: "g:violet", area: false, data: d.trend.map((p) => [Date.parse(p.day), p.ram]) },
  ] : [], [d]);
  const incs = useMemo<Series[]>(() => d ? [{ name: "Incidents", color: "g:sunset", area: true, data: d.incidents.per_day.map((p) => [Date.parse(p.day), p.count]) }] : [], [d]);
  const servers = [...(d?.servers ?? [])].sort((a, b) => sort === "uptime" ? (a.uptime_pct ?? 101) - (b.uptime_pct ?? 101)
    : sort === "cpu" ? (b.cpu_avg ?? -1) - (a.cpu_avg ?? -1) : (b.ram_avg ?? -1) - (a.ram_avg ?? -1));
  const s = d?.summary, i = d?.incidents;
  return (
    <>
      <div className="page-header">
        <div><h1>Analytics</h1><p>How the fleet behaved: load, uptime and incidents over time</p></div>
        <div className="filter-chips">{[7, 30, 90].map((n) => <button key={n} type="button" className={`fchip${days === n ? " active" : ""}`} onClick={() => setDays(n)}>{n} days</button>)}</div>
      </div>
      {err && <div className="flash-messages"><div className="flash danger">{err}</div></div>}
      <div className="kpi-grid">
        <div className="kpi k-mint"><div className="kpi-top"><span className="kpi-label">Fleet uptime</span><span className="kpi-icon"><Icon name="home" /></span></div>
          <div className="kpi-value">{s?.uptime_pct != null ? `${s.uptime_pct}%` : "—"}</div><div className="kpi-sub">{s?.outages ?? 0} outages</div></div>
        <div className="kpi k-ocean"><div className="kpi-top"><span className="kpi-label">Average CPU</span><span className="kpi-icon"><Icon name="servers" /></span></div>
          <div className="kpi-value">{pct(s?.cpu_avg)}</div><div className="kpi-sub">busiest: {s?.busiest ?? "—"}</div></div>
        <div className="kpi k-sunset"><div className="kpi-top"><span className="kpi-label">Incidents</span><span className="kpi-icon"><Icon name="incident" /></span></div>
          <div className="kpi-value">{i?.total ?? "—"}</div><div className="kpi-sub">{i?.by_severity.critical ?? 0} critical · {i?.by_severity.high ?? 0} high</div></div>
        <div className="kpi k-violet"><div className="kpi-top"><span className="kpi-label">Time to acknowledge</span><span className="kpi-icon"><Icon name="bell" /></span></div>
          <div className="kpi-value">{fmtMinutes(i?.mtta_minutes ?? null)}</div><div className="kpi-sub">average (MTTA)</div></div>
        <div className="kpi k-pink"><div className="kpi-top"><span className="kpi-label">Time to resolve</span><span className="kpi-icon"><Icon name="reports" /></span></div>
          <div className="kpi-value">{fmtMinutes(i?.mttr_minutes ?? null)}</div><div className="kpi-sub">average (MTTR)</div></div>
        <div className="kpi k-red"><div className="kpi-top"><span className="kpi-label">Recovered by itself</span><span className="kpi-icon"><Icon name="grid" /></span></div>
          <div className="kpi-value">{i?.auto_resolved ?? "—"}</div><div className="kpi-sub">of {i?.total ?? 0} incidents</div></div>
      </div>

      <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit,minmax(min(380px, 100%),1fr))", gap: 14, marginBottom: 14 }}>
        <div className="panel"><div className="panel-head"><div><div className="panel-title">Fleet load</div><div className="panel-sub">Daily average across servers</div></div></div>
          {d && d.trend.length ? <Chart height={220} series={trend} unit="%" max={100} /> : <div className="empty-chart" style={{ minHeight: 160 }}>{d ? "No metrics in this period." : "Loading…"}</div>}</div>
        <div className="panel"><div className="panel-head"><div><div className="panel-title">Incidents per day</div><div className="panel-sub">Opened</div></div></div>
          {d ? <Chart height={220} series={incs} valueFormat={(v) => `${Math.round(v)}`} /> : <div className="text-muted">Loading…</div>}</div>
      </div>

      <div className="panel" style={{ marginBottom: 14 }}>
        <div className="panel-head"><div><div className="panel-title">Servers</div><div className="panel-sub">Over the last {days} days</div></div>
          <div className="filter-chips">{([["uptime", "Lowest uptime"], ["cpu", "Busiest CPU"], ["ram", "Most memory"]] as const).map(([k, l]) => (
            <button key={k} type="button" className={`fchip${sort === k ? " active" : ""}`} onClick={() => setSort(k)}>{l}</button>))}</div></div>
        {!d ? <div className="text-muted">Loading…</div> : servers.length === 0 ? <div className="text-muted">No servers with data.</div> : (
          <div className="table-wrap"><table>
            <thead><tr><th>Server</th><th>Uptime</th><th className="hide-mobile">Outages</th><th className="hide-mobile">Longest outage</th><th>CPU avg / peak</th><th>Memory avg / peak</th></tr></thead>
            <tbody>{servers.map((x) => (
              <tr key={x.table_name}>
                <td><Link to={`/servers/${x.table_name}`} style={{ fontWeight: 600 }}>{x.system_name}</Link><div className="text-muted" style={{ fontSize: 11 }}>{x.location}</div></td>
                <td style={{ color: x.uptime_pct != null && x.uptime_pct < 99 ? (x.uptime_pct < 95 ? "var(--red)" : "var(--yellow)") : undefined }}>{x.uptime_pct != null ? `${x.uptime_pct}%` : "—"}</td>
                <td className="hide-mobile">{x.outages ?? "—"}</td>
                <td className="hide-mobile">{x.longest_outage_secs ? fmtDuration(x.longest_outage_secs) : "—"}</td>
                <td><span style={{ color: tone(x.cpu_avg, 60, 85) }}>{pct(x.cpu_avg)}</span> <span className="text-muted">/ {pct(x.cpu_max)}</span></td>
                <td><span style={{ color: tone(x.ram_avg, 70, 90) }}>{pct(x.ram_avg)}</span> <span className="text-muted">/ {pct(x.ram_max)}</span></td>
              </tr>))}</tbody>
          </table></div>)}
      </div>

      <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit,minmax(min(300px, 100%),1fr))", gap: 14 }}>
        <div className="panel"><div className="panel-head"><div><div className="panel-title">Most frequent rules</div><div className="panel-sub">What raises incidents</div></div></div>
          <div className="table-wrap"><table><tbody>{i?.by_rule.map((r) => <tr key={r.rule}><td>{r.label}</td><td style={{ textAlign: "right" }}><b>{r.count}</b></td></tr>)}
            {i && i.by_rule.length === 0 && <tr><td className="text-muted">No incidents.</td></tr>}</tbody></table></div></div>
        <div className="panel"><div className="panel-head"><div><div className="panel-title">Noisiest subjects</div><div className="panel-sub">Candidates for tuning or fixing</div></div></div>
          <div className="table-wrap"><table><tbody>{i?.noisiest.map((r) => <tr key={r.subject}><td style={{ fontSize: 13 }}>{r.subject}</td><td style={{ textAlign: "right" }}><b>{r.count}</b></td></tr>)}
            {i && i.noisiest.length === 0 && <tr><td className="text-muted">No incidents.</td></tr>}</tbody></table></div></div>
        <div className="panel"><div className="panel-head"><div><div className="panel-title">By source</div><div className="panel-sub">Where incidents come from</div></div></div>
          <div className="table-wrap"><table><tbody>{i && Object.entries(i.by_source).sort((a, b) => b[1] - a[1]).map(([k, v]) => <tr key={k}><td>{SOURCE_LABEL[k] ?? k}</td><td style={{ textAlign: "right" }}><b>{v}</b></td></tr>)}
            {i && Object.keys(i.by_source).length === 0 && <tr><td className="text-muted">No incidents.</td></tr>}</tbody></table></div></div>
      </div>
    </>
  );
}
