/** Logs collected by the agents: journald, log files, PM2 error logs, Windows Event Log. */
import { useCallback, useEffect, useMemo, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import Chart, { type Series } from "../components/Chart";
import Icon from "../components/Icon";
import { api } from "../lib/api";
import { usePoll } from "../lib/poll";
import { fmtAgo } from "../lib/format";

export type LogEntry = { id: number; ts: string; server_table: string; server: string; location: string | null;
  source: string; app: string; level: string; message: string };
type ListOut = { entries: LogEntry[]; has_more: boolean };
type Summary = { total: number; errors: number; warnings: number; bucket_secs: number;
  by_level: Record<string, number>; by_server: { server_table: string; server: string; location: string | null; total: number; errors: number }[];
  by_app: { app: string; total: number }[]; timeline: { t: number; errors: number; warnings: number }[];
  servers: { table_name: string; system_name: string; location: string }[] };

const RANGES: [number, string][] = [[1, "1h"], [6, "6h"], [24, "24h"], [72, "3d"], [168, "7d"]];
const LEVELS: [string, string][] = [["critical", "Critical"], ["error", "Error and worse"], ["warning", "Warning and worse"], ["info", "Everything kept"]];
export const LEVEL_BADGE: Record<string, string> = { emergency: "badge-offline", alert: "badge-offline", critical: "badge-offline",
  error: "badge-offline", warning: "badge-warning", notice: "badge-info", info: "badge-info", debug: "badge-info" };

export function sourceLabel(e: { source: string }): string {
  const s = e.source;
  if (s.startsWith("journal:")) return s.slice(8);
  if (s.startsWith("eventlog:")) return `Event Log · ${s.slice(9)}`;
  if (s.startsWith("pm2:")) return `PM2 · ${s.slice(4)}`;
  return s;
}

export function LogRow({ e, showServer = true }: { e: LogEntry; showServer?: boolean }) {
  const [open, setOpen] = useState(false);
  const long = e.message.length > 220 || e.message.includes("\n");
  return (
    <tr onClick={() => long && setOpen(!open)} style={{ cursor: long ? "pointer" : undefined, verticalAlign: "top" }}>
      <td className="text-muted" style={{ whiteSpace: "nowrap", fontSize: 12 }} title={new Date(e.ts).toLocaleString()}>
        {new Date(e.ts).toLocaleString([], { month: "short", day: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit" })}</td>
      {showServer && <td style={{ whiteSpace: "nowrap" }}><Link to={`/servers/${e.server_table}`} onClick={(ev) => ev.stopPropagation()} style={{ fontWeight: 600 }}>{e.server}</Link>
        {e.location && <div className="text-muted" style={{ fontSize: 11 }}>{e.location}</div>}</td>}
      <td><span className={`badge ${LEVEL_BADGE[e.level] ?? "badge-info"}`}>{e.level}</span></td>
      <td style={{ fontSize: 12, maxWidth: 200 }}><div style={{ fontWeight: 600, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{e.app || "—"}</div>
        <div className="text-muted" style={{ fontSize: 11, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }} title={e.source}>{sourceLabel(e)}</div></td>
      <td className="mono" style={{ fontSize: 12, whiteSpace: open ? "pre-wrap" : "normal", wordBreak: "break-word" }}>
        {open || !long ? e.message : `${e.message.split("\n")[0].slice(0, 220)}…`}</td>
    </tr>
  );
}

export default function Logs() {
  const [params, setParams] = useSearchParams();
  const server = params.get("server") ?? "";
  const level = params.get("level") ?? "warning";
  const hours = Number(params.get("hours") ?? 24) || 24;
  const source = params.get("source") ?? "";
  const [q, setQ] = useState(params.get("q") ?? "");
  const [query, setQuery] = useState(q);
  const [sum, setSum] = useState<Summary | null>(null);
  const [rows, setRows] = useState<LogEntry[] | null>(null);
  const [more, setMore] = useState(false);
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);

  const set = (k: string, v: string) => {
    const p = new URLSearchParams(params);
    if (v) p.set(k, v); else p.delete(k);
    setParams(p, { replace: true });
  };
  const qs = useMemo(() => {
    const p = new URLSearchParams({ level, hours: String(hours) });
    if (server) p.set("server", server);
    if (source) p.set("source", source);
    if (query.trim()) p.set("q", query.trim());
    return p.toString();
  }, [server, level, hours, source, query]);

  const load = useCallback(() => {
    setErr("");
    Promise.all([api<Summary>(`/logs/summary?${qs}`), api<ListOut>(`/logs?${qs}&limit=100`)])
      .then(([s, l]) => { setSum(s); setRows(l.entries); setMore(l.has_more); })
      .catch((e) => setErr(e.message));
  }, [qs]);
  usePoll(load, 30000);
  useEffect(() => { const t = setTimeout(() => setQuery(q), 400); return () => clearTimeout(t); }, [q]);

  async function loadMore() {
    if (!rows?.length) return;
    setBusy(true);
    try {
      const last = rows[rows.length - 1];         // rows are newest first (time, then id): continue after the last one
      const l = await api<ListOut>(`/logs?${qs}&limit=100&before_id=${last.id}&before_ts=${encodeURIComponent(last.ts)}`);
      setRows([...rows, ...l.entries]); setMore(l.has_more);
    } catch (e) { setErr(e instanceof Error ? e.message : "Could not load"); }
    finally { setBusy(false); }
  }

  const series = useMemo<Series[]>(() => sum ? [
    { name: "Errors", color: "--red", area: true, data: sum.timeline.map((p) => [p.t * 1000, p.errors]) },
    { name: level === "warning" ? "Warnings" : "Other", color: "--yellow", area: true, data: sum.timeline.map((p) => [p.t * 1000, p.warnings]) },
  ] : [], [sum, level]);
  const latest = rows?.[0];
  const serversWithErrors = sum?.by_server.filter((s) => s.errors > 0).length ?? 0;

  return (
    <>
      <div className="page-header">
        <div><h1>Logs</h1><p>Warnings and errors from journald, log files, PM2 error logs and the Windows Event Log</p></div>
        <button className="btn btn-ghost" onClick={load}>Refresh</button>
      </div>
      {err && <div className="flash-messages"><div className="flash danger">{err}</div></div>}

      <div className="kpi-grid">
        <div className="kpi k-ocean"><div className="kpi-top"><span className="kpi-label">Entries</span><span className="kpi-icon"><Icon name="reports" /></span></div>
          <div className="kpi-value">{sum?.total ?? "—"}</div><div className="kpi-sub">in the selected range</div></div>
        <div className="kpi k-red"><div className="kpi-top"><span className="kpi-label">Errors</span><span className="kpi-icon"><Icon name="incident" /></span></div>
          <div className="kpi-value">{sum?.errors ?? "—"}</div><div className="kpi-sub">error, critical and worse</div></div>
        <div className="kpi k-sunset"><div className="kpi-top"><span className="kpi-label">Warnings</span><span className="kpi-icon"><Icon name="bell" /></span></div>
          <div className="kpi-value">{sum?.warnings ?? "—"}</div><div className="kpi-sub">{level === "warning" || level === "info" ? "warning level" : "hidden by the level filter"}</div></div>
        <div className="kpi k-violet"><div className="kpi-top"><span className="kpi-label">Servers with errors</span><span className="kpi-icon"><Icon name="servers" /></span></div>
          <div className="kpi-value">{sum ? serversWithErrors : "—"}</div><div className="kpi-sub">of {sum?.servers.length ?? 0} you can see</div></div>
        <div className="kpi k-mint"><div className="kpi-top"><span className="kpi-label">Noisiest program</span><span className="kpi-icon"><Icon name="grid" /></span></div>
          <div className="kpi-value" style={{ fontSize: 18, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{sum?.by_app[0]?.app ?? "—"}</div>
          <div className="kpi-sub">{sum?.by_app[0] ? `${sum.by_app[0].total} entries` : "no entries"}</div></div>
        <div className="kpi k-pink"><div className="kpi-top"><span className="kpi-label">Latest entry</span><span className="kpi-icon"><Icon name="dot" /></span></div>
          <div className="kpi-value" style={{ fontSize: 18 }}>{latest ? fmtAgo(latest.ts) : "—"}</div><div className="kpi-sub">{latest?.server ?? "nothing yet"}</div></div>
      </div>

      <div className="panel" style={{ marginBottom: 14 }}>
        <div className="panel-head" style={{ flexWrap: "wrap", gap: 10 }}>
          <div className="filter-chips">
            {RANGES.map(([h, l]) => <button key={h} type="button" className={`fchip${hours === h ? " active" : ""}`} onClick={() => set("hours", String(h))}>{l}</button>)}
          </div>
          <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center" }}>
            <select aria-label="Server" value={server} onChange={(e) => set("server", e.target.value)} style={{ maxWidth: 240 }}>
              <option value="">All servers</option>
              {sum?.servers.map((s) => <option key={s.table_name} value={s.table_name}>{s.system_name} ({s.location})</option>)}
            </select>
            <select aria-label="Level" value={level} onChange={(e) => set("level", e.target.value)} style={{ maxWidth: 200 }}>
              {LEVELS.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
            </select>
            <input type="search" placeholder="Search messages…" value={q} onChange={(e) => { setQ(e.target.value); set("q", e.target.value); }} style={{ maxWidth: 240 }} />
          </div>
        </div>
        {source && <div style={{ marginBottom: 10 }}><span className="meta-chip">Program / source: <b>{source}</b></span>{" "}
          <button className="btn btn-ghost btn-sm" onClick={() => set("source", "")}>Clear</button></div>}
        {sum && sum.total > 0 && <Chart height={160} series={series} valueFormat={(v) => `${Math.round(v)}`} />}
      </div>

      {sum && (sum.by_server.length > 1 || sum.by_app.length > 1) && (
        <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit,minmax(min(300px, 100%),1fr))", gap: 14, marginBottom: 14 }}>
          <div className="panel">
            <div className="panel-head"><div><div className="panel-title">By server</div><div className="panel-sub">Click a row to filter</div></div></div>
            <div className="table-wrap"><table>
              <thead><tr><th>Server</th><th>Errors</th><th>Total</th></tr></thead>
              <tbody>{sum.by_server.slice(0, 8).map((s) => (
                <tr key={s.server_table} style={{ cursor: "pointer" }} onClick={() => set("server", s.server_table)}>
                  <td><b>{s.server}</b>{s.location && <span className="text-muted" style={{ fontSize: 11 }}> · {s.location}</span>}</td>
                  <td style={{ color: s.errors ? "var(--red)" : undefined }}>{s.errors}</td><td>{s.total}</td></tr>))}</tbody>
            </table></div>
          </div>
          <div className="panel">
            <div className="panel-head"><div><div className="panel-title">By program</div><div className="panel-sub">Click a row to filter</div></div></div>
            <div className="table-wrap"><table>
              <thead><tr><th>Program</th><th>Entries</th></tr></thead>
              <tbody>{sum.by_app.slice(0, 8).map((a) => (
                <tr key={a.app} style={{ cursor: "pointer" }} onClick={() => set("source", a.app === "(unknown)" ? "" : a.app)}>
                  <td className="mono">{a.app}</td><td>{a.total}</td></tr>))}</tbody>
            </table></div>
          </div>
        </div>
      )}

      <div className="panel" style={{ marginBottom: 14 }}>
        {!rows ? <div className="text-muted">Loading…</div> : rows.length === 0 ? (
          <div className="empty-chart" style={{ minHeight: 160 }}><b>No log entries</b>
            {query || source || server ? "Nothing matches these filters in this range." : "Agents send warnings and errors here about every 30 seconds. Update older agents to start collecting logs."}</div>
        ) : (
          <>
            <div className="table-wrap"><table>
              <thead><tr><th>Time</th><th>Server</th><th>Level</th><th>Program</th><th>Message</th></tr></thead>
              <tbody>{rows.map((e) => <LogRow key={e.id} e={e} />)}</tbody>
            </table></div>
            {more && <div style={{ textAlign: "center", marginTop: 12 }}><button className="btn btn-ghost" disabled={busy} onClick={loadMore}>{busy ? "Loading…" : "Load older entries"}</button></div>}
          </>
        )}
      </div>
      <p className="field-hint">Logs are kept for the data retention period in Settings. An "Error burst in logs" incident can be turned on in Alerts → Rules.</p>
    </>
  );
}
