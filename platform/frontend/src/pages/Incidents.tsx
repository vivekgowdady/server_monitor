import { useCallback, useEffect, useState } from "react";
import { useNavigate } from "react-router-dom";
import Icon from "../components/Icon";
import { api } from "../lib/api";
import { usePoll } from "../lib/poll";
import { useLive } from "../lib/live";
import { fmtAgo, fmtDateTime } from "../lib/format";
import { fmtMinutes, SEVERITIES, SOURCE_LABEL, SUPPRESSED_LABEL, type Incident, type Summary } from "../lib/incidents";

type StatusFilter = "active" | "open" | "acknowledged" | "resolved" | "all";
const PAGE = 50;

export function SevBadge({ s }: { s: string }) {
  return <span className={`sev sev-${s}`}>{s}</span>;
}
export function StatusBadge({ s }: { s: string }) {
  return <span className={`ist ist-${s}`}>{s === "acknowledged" ? "Acknowledged" : s === "open" ? "Open" : "Resolved"}</span>;
}

export default function Incidents() {
  const navigate = useNavigate();
  const [status, setStatus] = useState<StatusFilter>("active");
  const [severity, setSeverity] = useState("");
  const [source, setSource] = useState("");
  const [q, setQ] = useState("");
  const [offset, setOffset] = useState(0);
  const [data, setData] = useState<{ total: number; items: Incident[] } | null>(null);
  const [sum, setSum] = useState<Summary | null>(null);
  const [error, setError] = useState("");

  const load = useCallback(() => {
    const p = new URLSearchParams({ status, limit: String(PAGE), offset: String(offset) });
    if (severity) p.set("severity", severity);
    if (source) p.set("source", source);
    if (q.trim()) p.set("q", q.trim());
    Promise.all([api<{ total: number; items: Incident[] }>(`/incidents?${p}`), api<Summary>("/incidents/summary")])
      .then(([d, s]) => { setData(d); setSum(s); setError(""); })
      .catch((e) => setError(e.message));
  }, [status, severity, source, q, offset]);
  usePoll(load, 15000);
  useLive("incidents", load);
  useEffect(() => setOffset(0), [status, severity, source, q]);

  const active = (sum?.open ?? 0) + (sum?.acknowledged ?? 0);
  const urgent = (sum?.by_severity.critical ?? 0) + (sum?.by_severity.high ?? 0);
  return (
    <>
      <div className="page-header">
        <div><h1>Incidents</h1><p>Problems detected across servers, DVRs and database feeds. Refreshes every 15 seconds.</p></div>
      </div>
      {error && <div className="flash-messages"><div className="flash danger">{error}</div></div>}

      <div className="kpi-grid">
        <div className={`kpi ${sum?.open ? "k-red" : "k-mint"}`}><div className="kpi-top"><span className="kpi-label">Open</span><span className="kpi-icon"><Icon name="incident" /></span></div>
          <div className="kpi-value">{sum?.open ?? "–"}</div><div className="kpi-sub">not acknowledged yet</div></div>
        <div className="kpi k-sunset"><div className="kpi-top"><span className="kpi-label">Acknowledged</span><span className="kpi-icon"><Icon name="user" /></span></div>
          <div className="kpi-value">{sum?.acknowledged ?? "–"}</div><div className="kpi-sub">{sum?.unassigned ?? 0} active unassigned</div></div>
        <div className="kpi k-red"><div className="kpi-top"><span className="kpi-label">Critical + high</span><span className="kpi-icon"><Icon name="bell" /></span></div>
          <div className="kpi-value">{sum ? urgent : "–"}</div><div className="kpi-sub">of {active} active</div></div>
        <div className="kpi k-mint"><div className="kpi-top"><span className="kpi-label">Resolved (24h)</span><span className="kpi-icon"><Icon name="home" /></span></div>
          <div className="kpi-value">{sum?.resolved_24h ?? "–"}</div><div className="kpi-sub">{sum?.opened_30d ?? 0} opened in 30 days</div></div>
        <div className="kpi k-ocean"><div className="kpi-top"><span className="kpi-label">MTTA</span><span className="kpi-icon"><Icon name="reports" /></span></div>
          <div className="kpi-value">{fmtMinutes(sum?.mtta_minutes)}</div><div className="kpi-sub">mean time to acknowledge, 30d</div></div>
        <div className="kpi k-violet"><div className="kpi-top"><span className="kpi-label">MTTR</span><span className="kpi-icon"><Icon name="reports" /></span></div>
          <div className="kpi-value">{fmtMinutes(sum?.mttr_minutes)}</div><div className="kpi-sub">mean time to resolve, 30d</div></div>
      </div>

      <div className="panel">
        <div className="inc-tools">
          <div className="filter-chips">
            {([["active", "Active"], ["open", "Open"], ["acknowledged", "Acknowledged"], ["resolved", "Resolved"], ["all", "All"]] as [StatusFilter, string][]).map(([k, l]) => (
              <button key={k} type="button" className={`fchip${status === k ? " active" : ""}`} onClick={() => setStatus(k)}>{l}</button>
            ))}
          </div>
          <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
            <select value={severity} onChange={(e) => setSeverity(e.target.value)} aria-label="Severity">
              <option value="">All severities</option>{SEVERITIES.map((s) => <option key={s} value={s}>{s}</option>)}
            </select>
            <select value={source} onChange={(e) => setSource(e.target.value)} aria-label="Source">
              <option value="">All sources</option><option value="server">Servers</option><option value="dvr">DVRs</option><option value="dbmon">DB feeds</option><option value="check">Endpoint checks</option><option value="cloud">Cloud</option><option value="backup">Backups</option>
            </select>
            <input type="search" value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search…" aria-label="Search incidents" />
          </div>
        </div>
        <div className="table-wrap">
          <table>
            <thead><tr><th>Severity</th><th>Incident</th><th>Status</th><th className="hide-mobile">Owner</th><th className="hide-mobile">Opened</th><th className="hide-mobile">Duration</th></tr></thead>
            <tbody>
              {data?.items.map((i) => {
                const end = i.resolved_at ? new Date(i.resolved_at).getTime() : Date.now();
                return (
                  <tr key={i.id} className={`inc-row sev-row-${i.severity}`} onClick={() => navigate(`/incidents/${i.id}`)}
                      tabIndex={0} onKeyDown={(e) => { if (e.key === "Enter") navigate(`/incidents/${i.id}`); }}>
                    <td><SevBadge s={i.severity} /></td>
                    <td>
                      <div className="inc-title">{i.title}</div>
                      <div className="inc-sub">#{i.id} · {SOURCE_LABEL[i.source]} · {i.rule_label}
                        {i.group_id != null && i.group_id !== i.id && <> · related to #{i.group_id}</>}
                        {i.suppressed && <span className="muted-note" title={SUPPRESSED_LABEL[i.suppressed]}>🔕 {SUPPRESSED_LABEL[i.suppressed]}</span>}</div>
                    </td>
                    <td><StatusBadge s={i.status} />{i.status === "resolved" && i.auto_resolved && <div className="inc-sub">auto</div>}</td>
                    <td className="hide-mobile">{i.assignee ?? <span className="text-muted">—</span>}</td>
                    <td className="hide-mobile text-muted" title={fmtDateTime(i.opened_at)}>{fmtAgo(i.opened_at)}</td>
                    <td className="hide-mobile mono">{fmtMinutes((end - new Date(i.opened_at).getTime()) / 60000)}</td>
                  </tr>
                );
              })}
              {data && data.items.length === 0 && (
                <tr><td colSpan={6} className="empty-row" style={{ textAlign: "center", padding: 40, color: "var(--text-muted)" }}>
                  {status === "active" ? "No active incidents. Everything looks healthy." : "No incidents match these filters."}</td></tr>
              )}
              {!data && <tr><td colSpan={6} className="text-muted">Loading…</td></tr>}
            </tbody>
          </table>
        </div>
        {data && data.total > PAGE && (
          <div className="pager">
            <span>{offset + 1}–{Math.min(offset + PAGE, data.total)} of {data.total}</span>
            <button className="btn btn-ghost btn-sm" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - PAGE))}>Previous</button>
            <button className="btn btn-ghost btn-sm" disabled={offset + PAGE >= data.total} onClick={() => setOffset(offset + PAGE)}>Next</button>
          </div>
        )}
      </div>
    </>
  );
}
