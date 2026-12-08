import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { Donut, FlowChart, HBars, PRIORITY_COLOR, SlaTrendChart, STATUS_COLOR, TYPE_COLOR, useTicketStats } from "../components/TicketCharts";
import { api } from "../lib/api";
import { fmtAgo } from "../lib/format";
import { fmtMinutes, TYPES } from "../lib/incidents";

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

  const st = useTicketStats(days, new URLSearchParams({ ...(type ? { type } : {}), ...(source ? { source } : {}) }).toString());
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

        <div className="rep-grid">
          <div className="panel wide">
            <div className="panel-head"><div><div className="panel-title">Flow per day</div>
              <div className="panel-sub">Opened by type (bars), resolved, and how many were open at the end of each day</div></div></div>
            {st ? <FlowChart st={st} height={250} /> : <div className="text-muted">Loading…</div>}
          </div>
          <div className="panel">
            <div className="panel-head"><div><div className="panel-title">SLA and speed per day</div>
              <div className="panel-sub">Share resolved within target (bars) and median hours to resolve (line)</div></div></div>
            {st ? <SlaTrendChart st={st} height={230} /> : <div className="text-muted">Loading…</div>}
          </div>
          <div className="panel">
            <div className="panel-head"><div><div className="panel-title">Open right now</div><div className="panel-sub">By status, all open tickets of this filter</div></div></div>
            {st && <Donut data={st.active.by_status} colors={STATUS_COLOR} size={170} />}
          </div>
          <div className="panel">
            <div className="panel-head"><div><div className="panel-title">Opened by type</div><div className="panel-sub">In the period</div></div></div>
            <Donut data={Object.fromEntries(r.by_type.map((t) => [t.type, t.opened]))} colors={TYPE_COLOR} sub="opened" size={170} />
          </div>
          <div className="panel">
            <div className="panel-head"><div><div className="panel-title">Opened by priority</div><div className="panel-sub">In the period</div></div></div>
            <Donut data={Object.fromEntries(r.by_priority.map((p) => [p.priority, p.count]))} colors={PRIORITY_COLOR} sub="opened" size={170} />
          </div>

          <div className="panel wide">
            <div className="panel-head"><div className="panel-title">By type</div></div>
            <div className="table-wrap"><table>
              <thead><tr><th>Type</th><th>Opened</th><th>Resolved</th><th>Median response</th><th>Median resolve</th></tr></thead>
              <tbody>{r.by_type.filter((t) => t.opened).map((t) => (
                <tr key={t.type}><td><Link to={`/incidents?type=${t.type}&status=all`}>{t.label}</Link></td><td className="mono">{t.opened}</td>
                  <td className="mono">{t.resolved}</td><td className="mono">{fmtMinutes(t.median_response_minutes)}</td><td className="mono">{fmtMinutes(t.median_resolve_minutes)}</td></tr>))}</tbody>
            </table></div>
          </div>
          <div className="panel wide">
            <div className="panel-head"><div className="panel-title">Workload by owner</div></div>
            <div className="table-wrap"><table>
              <thead><tr><th>Owner</th><th>Assigned</th><th>Resolved</th><th>Open</th><th>Median resolve</th><th style={{ width: "30%" }}>Share of tickets</th></tr></thead>
              <tbody>{r.by_assignee.map((a) => (
                <tr key={a.assignee}><td>{a.assignee}</td><td className="mono">{a.assigned}</td><td className="mono">{a.resolved}</td>
                  <td className="mono">{a.open}</td><td className="mono">{fmtMinutes(a.median_resolve_minutes)}</td>
                  <td><div className="tc-track"><i style={{ width: `${(a.assigned * 100) / Math.max(1, r.total)}%`, background: "var(--accent)" }} /></div></td></tr>))}</tbody>
            </table></div>
          </div>
          {!!r.by_team?.length && r.by_team.some((t) => t.team !== "No team") && (
            <div className="panel wide">
              <div className="panel-head"><div className="panel-title">By team</div></div>
              <div className="table-wrap"><table>
                <thead><tr><th>Team</th><th>Tickets</th><th>Resolved</th><th>Open</th><th>SLA missed</th><th style={{ width: "30%" }}>Resolved share</th></tr></thead>
                <tbody>{r.by_team.map((t) => (
                  <tr key={t.team}><td>{t.team}</td><td className="mono">{t.assigned}</td><td className="mono">{t.resolved}</td>
                    <td className="mono">{t.open}</td><td className="mono">{t.breached}</td>
                    <td><div className="tc-track"><i style={{ width: `${(t.resolved * 100) / Math.max(1, t.assigned)}%`, background: "var(--green)" }} /></div></td></tr>))}</tbody>
              </table></div>
            </div>)}

          <div className="panel">
            <div className="panel-head"><div><div className="panel-title">By category</div><div className="panel-sub">Top categories in the period</div></div></div>
            <HBars data={Object.fromEntries(r.by_category.map((c) => [c.category || "Uncategorised", c.count]))} max={10} />
          </div>
          <div className="panel">
            <div className="panel-head"><div><div className="panel-title">Open by team</div><div className="panel-sub">Right now</div></div></div>
            {st && <HBars data={st.active.by_team} color="--violet" />}
          </div>
          {!!r.time?.total_minutes && (
            <div className="panel">
              <div className="panel-head"><div><div className="panel-title">Time logged · {fmtMinutes(r.time.total_minutes)}</div>
                <div className="panel-sub">Hours logged on these tickets, by ticket owner</div></div></div>
              <HBars data={Object.fromEntries(r.time.by_assignee.map((a) => [a.assignee, Math.round(a.minutes / 6) / 10]))} color="--orange" />
            </div>)}
          <div className={`panel${r.time?.total_minutes ? "" : " wide"}`}>
            <div className="panel-head"><div><div className="panel-title">Satisfaction</div>
              <div className="panel-sub">Requesters get a one-click rating link when their ticket is resolved.</div></div></div>
            {r.csat.count === 0 ? <div className="empty-chart" style={{ minHeight: 100 }}>No ratings yet.</div> : (<>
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
