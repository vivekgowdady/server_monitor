import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import Chart, { type Series } from "../components/Chart";
import { api } from "../lib/api";
import { fmtAgo } from "../lib/format";
import { fmtMinutes, TYPES } from "../lib/incidents";
import { SevBadge } from "./Incidents";

type Report = {
  days: number; total: number; resolved: number; open_now: number;
  series: { day: string; opened: number; resolved: number }[];
  by_type: { type: string; label: string; opened: number; resolved: number; median_response_minutes: number | null; median_resolve_minutes: number | null }[];
  by_priority: { priority: string; count: number }[];
  by_status: { status: string; label: string; count: number }[];
  by_category: { category: string; count: number }[];
  by_assignee: { assignee: string; assigned: number; resolved: number; open: number; median_resolve_minutes: number | null }[];
  by_team?: { team: string; assigned: number; resolved: number; open: number; breached: number }[];
  time?: { total_minutes: number; by_assignee: { assignee: string; minutes: number }[] };
  sla: { response_pct: number | null; response_n: number; resolve_pct: number | null; resolve_n: number; breached_open: number };
  median_response_minutes: number | null; median_resolve_minutes: number | null; avg_resolve_minutes: number | null;
  csat: { avg: number | null; count: number; sent: number; distribution: number[];
    recent: { id: number; title: string; score: number; comment: string; at: string }[] };
};

function Bars({ rows }: { rows: { label: React.ReactNode; value: number }[] }) {
  const max = Math.max(1, ...rows.map((r) => r.value));
  return <div>{rows.map((r, n) => (
    <div key={n} className="hbar"><span style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{r.label}</span>
      <div className="track"><div className="fill" style={{ width: `${(r.value / max) * 100}%` }} /></div><b className="mono">{r.value}</b></div>))}</div>;
}
const pct = (v: number | null) => (v == null ? "—" : `${v}%`);

export default function TicketReports() {
  const [days, setDays] = useState(30);
  const [type, setType] = useState("");
  const [source, setSource] = useState("");
  const [r, setR] = useState<Report | null>(null);
  const [error, setError] = useState("");
  useEffect(() => {
    const p = new URLSearchParams({ days: String(days) });
    if (type) p.set("type", type);
    if (source) p.set("source", source);
    setR(null);
    api<Report>(`/tickets/report?${p}`).then((x) => { setR(x); setError(""); }).catch((e) => setError(e.message));
  }, [days, type, source]);

  const series: Series[] = r ? [
    { name: "Opened", color: "--series-1", area: true, data: r.series.map((s) => [new Date(`${s.day}T12:00:00`).getTime(), s.opened]) },
    { name: "Resolved", color: "--series-2", data: r.series.map((s) => [new Date(`${s.day}T12:00:00`).getTime(), s.resolved]) },
  ] : [];
  return (
    <>
      <Link to="/incidents" className="sd-back">← All incidents &amp; tickets</Link>
      <div className="page-header">
        <div><h1>Ticket reports</h1><p>Volumes, SLA compliance, response and resolution times, workload and requester satisfaction, for tickets opened in the period.</p></div>
        <div className="inc-actions">
          <select value={type} onChange={(e) => setType(e.target.value)} aria-label="Type">
            <option value="">All types</option>{TYPES.map((t) => <option key={t.key} value={t.key}>{t.label}</option>)}</select>
          <select value={source} onChange={(e) => setSource(e.target.value)} aria-label="Raised by">
            <option value="">Raised by anyone</option><option value="people">Raised by people</option><option value="monitoring">Raised by monitoring</option></select>
          <select value={days} onChange={(e) => setDays(Number(e.target.value))} aria-label="Period">
            {[7, 30, 90, 180, 365].map((d) => <option key={d} value={d}>Last {d} days</option>)}</select>
        </div>
      </div>
      {error && <div className="flash-messages"><div className="flash danger">{error}</div></div>}
      {!r ? <div className="text-muted">Loading…</div> : r.total === 0 ? (
        <div className="panel"><div className="empty-chart" style={{ minHeight: 160 }}><b>No tickets in this period</b>
          <span>Reports fill in as tickets are opened and resolved.</span></div></div>
      ) : (<>
        <div className="kpi-grid">
          <div className="kpi k-ocean"><div className="kpi-top"><span className="kpi-label">Opened</span></div>
            <div className="kpi-value">{r.total}</div><div className="kpi-sub">{r.open_now} still open</div></div>
          <div className="kpi k-mint"><div className="kpi-top"><span className="kpi-label">Resolved</span></div>
            <div className="kpi-value">{r.resolved}</div><div className="kpi-sub">{r.total ? Math.round((r.resolved / r.total) * 100) : 0}% of opened</div></div>
          <div className={`kpi ${r.sla.response_pct != null && r.sla.response_pct < 90 ? "k-red" : "k-mint"}`}><div className="kpi-top"><span className="kpi-label">Response SLA met</span></div>
            <div className="kpi-value">{pct(r.sla.response_pct)}</div><div className="kpi-sub">of {r.sla.response_n} with a target</div></div>
          <div className={`kpi ${r.sla.resolve_pct != null && r.sla.resolve_pct < 90 ? "k-red" : "k-mint"}`}><div className="kpi-top"><span className="kpi-label">Resolution SLA met</span></div>
            <div className="kpi-value">{pct(r.sla.resolve_pct)}</div><div className="kpi-sub">{r.sla.breached_open} open and breached</div></div>
          <div className="kpi k-violet"><div className="kpi-top"><span className="kpi-label">Median response / resolve</span></div>
            <div className="kpi-value" style={{ fontSize: "1.4em" }}>{fmtMinutes(r.median_response_minutes)} / {fmtMinutes(r.median_resolve_minutes)}</div>
            <div className="kpi-sub">average resolve {fmtMinutes(r.avg_resolve_minutes)}</div></div>
          <div className="kpi k-sunset"><div className="kpi-top"><span className="kpi-label">Satisfaction</span></div>
            <div className="kpi-value">{r.csat.avg != null ? `${r.csat.avg} / 5` : "—"}</div>
            <div className="kpi-sub">{r.csat.count} of {r.csat.sent} requesters rated</div></div>
        </div>

        <div className="panel" style={{ marginBottom: 16 }}>
          <div className="panel-head"><div className="panel-title">Opened and resolved per day</div></div>
          <Chart height={220} series={series} valueFormat={(v) => `${Math.round(v)}`} />
        </div>

        <div className="inc-grid" style={{ gridTemplateColumns: "repeat(auto-fit,minmax(320px,1fr))" }}>
          <div className="panel">
            <div className="panel-head"><div className="panel-title">By type</div></div>
            <div className="table-wrap"><table>
              <thead><tr><th>Type</th><th>Opened</th><th>Resolved</th><th>Median response</th><th>Median resolve</th></tr></thead>
              <tbody>{r.by_type.filter((t) => t.opened).map((t) => (
                <tr key={t.type}><td><Link to={`/incidents?type=${t.type}&status=all`}>{t.label}</Link></td><td className="mono">{t.opened}</td>
                  <td className="mono">{t.resolved}</td><td className="mono">{fmtMinutes(t.median_response_minutes)}</td><td className="mono">{fmtMinutes(t.median_resolve_minutes)}</td></tr>))}</tbody>
            </table></div>
          </div>
          <div className="panel">
            <div className="panel-head"><div className="panel-title">By priority</div></div>
            <Bars rows={r.by_priority.filter((p) => p.count).map((p) => ({ label: <SevBadge s={p.priority} />, value: p.count }))} />
            <div className="panel-head" style={{ marginTop: 14 }}><div className="panel-title">By status now</div></div>
            <Bars rows={r.by_status.map((s) => ({ label: s.label, value: s.count }))} />
          </div>
          <div className="panel">
            <div className="panel-head"><div className="panel-title">By category</div></div>
            <Bars rows={r.by_category.map((c) => ({ label: c.category, value: c.count }))} />
          </div>
          <div className="panel">
            <div className="panel-head"><div className="panel-title">Workload by owner</div></div>
            <div className="table-wrap"><table>
              <thead><tr><th>Owner</th><th>Assigned</th><th>Resolved</th><th>Open</th><th>Median resolve</th></tr></thead>
              <tbody>{r.by_assignee.map((a) => (
                <tr key={a.assignee}><td>{a.assignee}</td><td className="mono">{a.assigned}</td><td className="mono">{a.resolved}</td>
                  <td className="mono">{a.open}</td><td className="mono">{fmtMinutes(a.median_resolve_minutes)}</td></tr>))}</tbody>
            </table></div>
          </div>
          {!!r.by_team?.length && r.by_team.some((t) => t.team !== "No team") && (
            <div className="panel">
              <div className="panel-head"><div className="panel-title">By team</div></div>
              <div className="table-wrap"><table>
                <thead><tr><th>Team</th><th>Tickets</th><th>Resolved</th><th>Open</th><th>SLA missed</th></tr></thead>
                <tbody>{r.by_team.map((t) => (
                  <tr key={t.team}><td>{t.team}</td><td className="mono">{t.assigned}</td><td className="mono">{t.resolved}</td>
                    <td className="mono">{t.open}</td><td className="mono">{t.breached}</td></tr>))}</tbody>
              </table></div>
            </div>)}
          {!!r.time?.total_minutes && (
            <div className="panel">
              <div className="panel-head"><div><div className="panel-title">Time logged · {fmtMinutes(r.time.total_minutes)}</div>
                <div className="panel-sub">Work logged on these tickets, by ticket owner.</div></div></div>
              <Bars rows={r.time.by_assignee.map((a) => ({ label: a.assignee, value: Math.round(a.minutes / 6) / 10 }))} />
              <div className="field-hint">Hours.</div>
            </div>)}
          <div className="panel">
            <div className="panel-head"><div><div className="panel-title">Satisfaction</div>
              <div className="panel-sub">Requesters get a one-click rating link when their ticket is resolved.</div></div></div>
            {r.csat.count === 0 ? <div className="text-muted" style={{ fontSize: 13 }}>No ratings yet.</div> : (<>
              <Bars rows={[5, 4, 3, 2, 1].map((s) => ({ label: "★".repeat(s), value: r.csat.distribution[s - 1] }))} />
              <div className="info-list" style={{ marginTop: 10 }}>{r.csat.recent.map((c) => (
                <Link key={c.id} to={`/incidents/${c.id}`} className="info-item" style={{ textDecoration: "none", color: "inherit" }}>
                  <b style={{ minWidth: 40 }}>{c.score}★</b>
                  <div><b>#{c.id} {c.title}</b><span>{c.comment ? `“${c.comment}” · ` : ""}{fmtAgo(c.at)}</span></div></Link>))}</div></>)}
          </div>
        </div>
      </>)}
    </>
  );
}
