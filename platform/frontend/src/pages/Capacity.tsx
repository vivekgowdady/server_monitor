/** Disk forecast for every server: which partitions fill up first. */
import { useCallback, useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { daysColor, daysText, type Forecast, gbText, growthText, STATUS_BADGE } from "../components/DiskForecast";
import Icon from "../components/Icon";
import { api } from "../lib/api";

type Row = Forecast & { table_name: string; system_name: string; location: string; server_status: string };

export default function Capacity() {
  const [rows, setRows] = useState<Row[] | null>(null);
  const [err, setErr] = useState("");
  const [filter, setFilter] = useState<"soon" | "growing" | "all">("growing");
  const [q, setQ] = useState("");

  const load = useCallback(() => api<{ partitions: Row[] }>("/servers/disk-forecast")
    .then((r) => { setRows(r.partitions); setErr(""); }).catch((e) => setErr(e.message)), []);
  useEffect(() => { load(); const t = setInterval(load, 300000); return () => clearInterval(t); }, [load]);

  const all = rows ?? [];
  const soon = (r: Row) => r.status === "full" || (r.status === "growing" && r.days_to_full != null && r.days_to_full <= 30);
  const growing = (r: Row) => r.status === "growing" || r.status === "full";
  const n = {
    week: all.filter((r) => r.status === "full" || (r.status === "growing" && (r.days_to_full ?? 1e9) <= 7)).length,
    month: all.filter(soon).length, growing: all.filter(growing).length, learning: all.filter((r) => r.status === "learning").length,
    stable: all.filter((r) => r.status === "stable").length,
  };
  const first = all.find((r) => r.status === "full" || (r.status === "growing" && r.days_to_full != null));
  const shown = all
    .filter((r) => filter === "all" || (filter === "soon" ? soon(r) : growing(r)))
    .filter((r) => !q.trim() || `${r.system_name} ${r.location} ${r.mountpoint}`.toLowerCase().includes(q.trim().toLowerCase()));

  return (
    <>
      <div className="page-header">
        <div><h1>Disk forecast</h1><p>When each partition will be full at its current growth rate (last 14 days of data)</p></div>
        <button className="btn btn-ghost" onClick={load}>Refresh</button>
      </div>
      {err && <div className="flash-messages"><div className="flash danger">{err}</div></div>}

      <div className="kpi-grid">
        <div className="kpi k-pink"><div className="kpi-top"><span className="kpi-label">Fills up first</span><span className="kpi-icon"><Icon name="database" /></span></div>
          <div className="kpi-value" style={{ fontSize: 18 }}>{first ? daysText(first) : "—"}</div>
          <div className="kpi-sub">{first ? `${first.system_name} ${first.mountpoint}` : "nothing filling up"}</div></div>
        <div className="kpi k-red"><div className="kpi-top"><span className="kpi-label">Full within 7 days</span><span className="kpi-icon"><Icon name="incident" /></span></div>
          <div className="kpi-value">{rows ? n.week : "—"}</div><div className="kpi-sub">act now</div></div>
        <div className="kpi k-sunset"><div className="kpi-top"><span className="kpi-label">Full within 30 days</span><span className="kpi-icon"><Icon name="bell" /></span></div>
          <div className="kpi-value">{rows ? n.month : "—"}</div><div className="kpi-sub">plan a clean-up or resize</div></div>
        <div className="kpi k-ocean"><div className="kpi-top"><span className="kpi-label">Growing</span><span className="kpi-icon"><Icon name="reports" /></span></div>
          <div className="kpi-value">{rows ? n.growing : "—"}</div><div className="kpi-sub">of {all.length} partitions</div></div>
        <div className="kpi k-mint"><div className="kpi-top"><span className="kpi-label">Stable</span><span className="kpi-icon"><Icon name="home" /></span></div>
          <div className="kpi-value">{rows ? n.stable : "—"}</div><div className="kpi-sub">not growing</div></div>
        <div className="kpi k-violet"><div className="kpi-top"><span className="kpi-label">Learning</span><span className="kpi-icon"><Icon name="grid" /></span></div>
          <div className="kpi-value">{rows ? n.learning : "—"}</div><div className="kpi-sub">under 6 hours of history</div></div>
      </div>

      <div className="panel">
        <div className="panel-head" style={{ flexWrap: "wrap", gap: 10 }}>
          <div className="filter-chips">
            {([["growing", `Growing (${n.growing})`], ["soon", `Full within 30 days (${n.month})`], ["all", `All (${all.length})`]] as const).map(([k, l]) => (
              <button key={k} type="button" className={`fchip${filter === k ? " active" : ""}`} onClick={() => setFilter(k)}>{l}</button>))}
          </div>
          <input type="search" placeholder="Search server, site or mount…" value={q} onChange={(e) => setQ(e.target.value)} style={{ maxWidth: 280 }} />
        </div>
        {!rows ? <div className="text-muted">Loading…</div> : shown.length === 0 ? (
          <div className="empty-chart" style={{ minHeight: 160 }}><b>{filter === "all" ? "No disk data yet" : "Nothing is filling up"}</b>
            {filter === "all" ? "Partitions appear once agents have reported." : "No partition is growing at a measurable rate."}</div>
        ) : (
          <div className="table-wrap"><table>
            <thead><tr><th>Server</th><th>Mount</th><th>Usage</th><th className="hide-mobile">Free</th><th>Growth</th><th>Full in</th>
              <th className="hide-mobile">Expected</th><th className="hide-mobile">Trend</th></tr></thead>
            <tbody>{shown.map((r) => (
              <tr key={`${r.table_name}|${r.mountpoint}`}>
                <td><Link to={`/servers/${r.table_name}`} style={{ fontWeight: 600 }}>{r.system_name}</Link>
                  <div className="text-muted" style={{ fontSize: 12 }}>{r.location}{r.server_status !== "online" ? " · offline" : ""}</div></td>
                <td className="mono">{r.mountpoint}</td>
                <td>{r.percent == null ? "—" : `${r.percent.toFixed(1)}%`}<div className="text-muted" style={{ fontSize: 12 }}>{gbText(r.used_gb)} of {gbText(r.total_gb)}</div></td>
                <td className="hide-mobile">{gbText(r.free_gb)}</td>
                <td>{growthText(r)}</td>
                <td><b style={{ color: daysColor(r) }}>{daysText(r)}</b></td>
                <td className="hide-mobile text-muted">{r.full_at ? new Date(r.full_at).toLocaleDateString([], { day: "2-digit", month: "short", year: "numeric" }) : "—"}</td>
                <td className="hide-mobile"><span className={`badge ${STATUS_BADGE[r.status]}`}>{r.status}</span>
                  {r.confidence && r.status === "growing" && <div style={{ fontSize: 11, color: "var(--text-muted)" }}>{r.confidence} confidence</div>}</td>
              </tr>))}</tbody>
          </table></div>
        )}
      </div>
      <p className="field-hint">An incident ("Disk predicted full") opens when a steady trend says a partition will be full within the days set in Alerts → Rules (7 by default).</p>
    </>
  );
}
