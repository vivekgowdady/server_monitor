import { useCallback, useEffect, useMemo, useState } from "react";
import { Link, useParams } from "react-router-dom";
import Chart, { type Series } from "../components/Chart";
import Icon from "../components/Icon";
import { api, ApiError } from "../lib/api";
import { fmtAgo, fmtDateTime, fmtDuration, fmtKbs, fmtMb, fmtNum, fmtPct, level } from "../lib/format";

type Thresholds = Record<string, number[]>;
type Info = {
  server: {
    system_name: string; location: string; table_name: string; os_type: string | null;
    hostname: string | null; public_ip: string | null; registered_at: string | null;
    last_seen: string | null; status: string; alerts_enabled: boolean;
  };
  thresholds: Thresholds;
  can_manage: boolean;
};
type Disk = { mountpoint: string; device: string; fstype: string; total_gb: number | null; used_gb: number | null; free_gb: number | null; percent: number | null };
type Pm2 = { name: string; id: number | null; user: string | null; status: string; cpu: number | null; memory_mb: number | null; restarts: number; uptime_secs: number | null; mode: string };
type Proc = { pid: number; name: string; cpu_percent?: number; mem_percent?: number; status?: string };
type Gpu = Record<string, string | number | null>;
type Live = {
  ts: string | null; status: string; last_seen: string | null;
  cpu_percent: number | null; ram_percent: number | null; ram_used_gb: number | null; ram_total_gb: number | null;
  swap_percent: number | null; swap_used_gb: number | null; swap_total_gb: number | null;
  cpu_temp: number | null; cpu_freq_mhz: number | null; uptime_seconds: number | null;
  cpu_per_core: number[]; disks: Disk[]; gpus: Gpu[]; processes: Proc[]; pm2: Pm2[];
  net_recv_kbs: number | null; net_sent_kbs: number | null;
  disk_read_mbs: number | null; disk_write_mbs: number | null;
};
type Segment = { state: "online" | "offline" | "nodata"; start: number; end: number };
type Uptime = { window_start: number; window_end: number; segments: Segment[]; uptime_pct: number | null; outages: number; longest_outage_secs: number; offline_secs: number };
type Point = { t: number; avg?: number | null; min?: number | null; max?: number | null; a?: number | null; b?: number | null };
type History = { points: Point[]; avg?: number | null; min?: { value: number } | null; max?: { value: number } | null; a_avg?: number | null; b_avg?: number | null; a_peak?: { value: number } | null; b_peak?: { value: number } | null; samples: number };
type AlertRow = { alert_type: string; subject: string; sent_at: string | null; success: boolean };

const METRICS = [
  { key: "cpu", label: "CPU", unit: "%", color: "g:ocean" },
  { key: "ram", label: "Memory", unit: "%", color: "g:violet" },
  { key: "swap", label: "Swap", unit: "%", color: "g:pink" },
  { key: "disk", label: "Disk", unit: "%", color: "g:sunset" },
  { key: "temp", label: "Temperature", unit: "°C", color: "g:sunset" },
  { key: "net", label: "Network", unit: "", color: "" },
  { key: "diskio", label: "Disk I/O", unit: "", color: "" },
] as const;
const RANGES = [[1, "1h"], [6, "6h"], [24, "24h"], [168, "7d"], [720, "30d"]] as const;

function usePoll<T>(fn: () => Promise<T>, ms: number, deps: unknown[]): [T | null, string] {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState("");
  useEffect(() => {
    let alive = true;
    const run = () => fn().then((d) => { if (alive) { setData(d); setError(""); } })
      .catch((e) => { if (alive) setError(e instanceof Error ? e.message : String(e)); });
    run();
    const t = ms > 0 ? setInterval(run, ms) : undefined;
    return () => { alive = false; if (t) clearInterval(t); };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, deps);
  return [data, error];
}

function Tile({ label, value, sub, tone, icon, pct, lvl }: {
  label: string; value: React.ReactNode; sub?: string; tone: string; icon: string; pct?: number | null; lvl?: string;
}) {
  return (
    <div className={`kpi ${tone} lvl-${lvl ?? "ok"}`}>
      <div className="kpi-top"><span className="kpi-label">{label}</span><span className="kpi-icon"><Icon name={icon} /></span></div>
      <div className="kpi-value">{value}</div>
      {sub && <div className="kpi-sub">{sub}</div>}
      {pct != null && <div className="kpi-bar"><i style={{ width: `${Math.min(Math.max(pct, 0), 100)}%` }} /></div>}
    </div>
  );
}

function Bar({ value, zones }: { value: number | null; zones?: number[] }) {
  const l = level(value, zones);
  const bg = l === "crit" ? "var(--red)" : l === "warn" ? "var(--yellow)" : "var(--g-ocean)";
  return <div className="meter-bar"><i style={{ width: `${Math.min(value ?? 0, 100)}%`, background: bg }} /></div>;
}

function UptimePanel({ table }: { table: string }) {
  const [hours, setHours] = useState(24);
  const [d, err] = usePoll(() => api<Uptime>(`/servers/${table}/uptime?hours=${hours}`), 60000, [table, hours]);
  const span = d ? d.window_end - d.window_start : 1;
  return (
    <div className="panel sd-section">
      <div className="panel-head">
        <div><div className="panel-title">Online / offline history</div><div className="panel-sub">Gaps in reporting longer than the offline threshold count as down</div></div>
        <div className="seg-group">
          {[[24, "24h"], [168, "7d"], [720, "30d"]].map(([h, l]) => (
            <button key={l} className={`seg${hours === h ? " active" : ""}`} onClick={() => setHours(h as number)}>{l}</button>
          ))}
        </div>
      </div>
      {err && <div className="flash danger">{err}</div>}
      <div className="uptime-bar">
        {d?.segments.map((s, i) => (
          <i key={i} className={s.state} style={{ width: `${((s.end - s.start) / span) * 100}%` }}
             title={`${s.state} · ${fmtDateTime(s.start)} → ${fmtDateTime(s.end)} (${fmtDuration(s.end - s.start)})`} />
        ))}
      </div>
      <div className="uptime-axis"><span>{d ? fmtDateTime(d.window_start) : ""}</span><span>now</span></div>
      <div className="stat-row">
        <span><b>{d?.uptime_pct != null ? `${d.uptime_pct}%` : "—"}</b>uptime</span>
        <span><b>{d?.outages ?? "—"}</b>outages</span>
        <span><b>{d ? fmtDuration(d.offline_secs) : "—"}</b>total downtime</span>
        <span><b>{d ? fmtDuration(d.longest_outage_secs) : "—"}</b>longest outage</span>
      </div>
    </div>
  );
}

function TrendPanel({ table, thresholds, mounts }: { table: string; thresholds: Thresholds; mounts: string[] }) {
  const [metric, setMetric] = useState<(typeof METRICS)[number]["key"]>("cpu");
  const [hours, setHours] = useState(1);
  const [mount, setMount] = useState("/");
  const mountParam = metric === "disk" ? `&mount=${encodeURIComponent(mount)}` : "";
  const query = `/servers/${table}/metric-history?metric=${metric}&hours=${hours}${mountParam}`;
  const [d, err] = usePoll(() => api<History>(query), hours <= 6 ? 30000 : 120000, [query]);
  const def = METRICS.find((x) => x.key === metric)!;
  const isRate = metric === "net" || metric === "diskio";

  const series: Series[] = useMemo(() => {
    if (!d) return [];
    const pts = d.points;
    if (metric === "net") return [
      { name: "Download", color: "--series-1", area: true, data: pts.map((p) => [p.t * 1000, p.a ?? null]) },
      { name: "Upload", color: "--series-3", area: true, data: pts.map((p) => [p.t * 1000, p.b ?? null]) },
    ];
    if (metric === "diskio") return [
      { name: "Read", color: "--series-1", area: true, data: pts.map((p) => [p.t * 1000, p.a ?? null]) },
      { name: "Write", color: "--series-2", area: true, data: pts.map((p) => [p.t * 1000, p.b ?? null]) },
    ];
    return [{ name: def.label, color: def.color, area: true, data: pts.map((p) => [p.t * 1000, p.avg ?? null]) }];
  }, [d, metric, def]);

  const fmtRate = useCallback((v: number) => (metric === "net" ? fmtKbs(v) : `${v.toFixed(2)} MB/s`), [metric]);

  return (
    <div className="panel sd-section">
      <div className="panel-head">
        <div><div className="panel-title">System performance</div><div className="panel-sub">Averaged into ~120 points over the selected window</div></div>
        <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center" }}>
          {metric === "disk" && mounts.length > 0 && (
            <select className="sd-select" value={mount} onChange={(e) => setMount(e.target.value)} aria-label="Disk">
              {mounts.map((mp) => <option key={mp} value={mp}>{mp}</option>)}
            </select>
          )}
          <div className="seg-group">
            {RANGES.map(([h, l]) => (
              <button key={l} className={`seg${hours === h ? " active" : ""}`} onClick={() => setHours(h)}>{l}</button>
            ))}
          </div>
          <a className="btn btn-ghost btn-sm" href={`/api${query}&format=csv`}>CSV</a>
        </div>
      </div>
      <div className="tabs" style={{ marginBottom: 12 }}>
        {METRICS.map((x) => (
          <button key={x.key} className={`tab-btn${metric === x.key ? " active" : ""}`} onClick={() => setMetric(x.key)}>{x.label}</button>
        ))}
      </div>
      {err && <div className="flash danger">{err}</div>}
      {d && d.samples === 0 ? (
        <div className="empty-chart" style={{ height: 260 }}><b>No data in this window</b>The agent didn't report during this period.</div>
      ) : (
        <Chart series={series} height={260} unit={def.unit} max={def.unit === "%" ? 100 : undefined}
               thresholds={isRate ? undefined : thresholds[metric]} valueFormat={isRate ? fmtRate : undefined} />
      )}
      {d && d.samples > 0 && (
        <div className="stat-row">
          {isRate ? (
            <>
              <span><b>{metric === "net" ? fmtKbs(d.a_avg) : `${fmtNum(d.a_avg, 2)} MB/s`}</b>avg {metric === "net" ? "download" : "read"}</span>
              <span><b>{metric === "net" ? fmtKbs(d.a_peak?.value) : `${fmtNum(d.a_peak?.value, 2)} MB/s`}</b>peak {metric === "net" ? "download" : "read"}</span>
              <span><b>{metric === "net" ? fmtKbs(d.b_avg) : `${fmtNum(d.b_avg, 2)} MB/s`}</b>avg {metric === "net" ? "upload" : "write"}</span>
              <span><b>{metric === "net" ? fmtKbs(d.b_peak?.value) : `${fmtNum(d.b_peak?.value, 2)} MB/s`}</b>peak {metric === "net" ? "upload" : "write"}</span>
            </>
          ) : (
            <>
              <span><b>{fmtNum(d.avg)}{def.unit}</b>average</span>
              <span><b>{fmtNum(d.min?.value)}{def.unit}</b>lowest</span>
              <span><b>{fmtNum(d.max?.value)}{def.unit}</b>peak</span>
              <span><b>{d.samples}</b>samples</span>
            </>
          )}
        </div>
      )}
    </div>
  );
}

function AlertsPanel({ table }: { table: string }) {
  const [offset, setOffset] = useState(0);
  const limit = 10;
  const [d, err] = usePoll(() => api<{ total: number; alerts: AlertRow[] }>(`/servers/${table}/alerts?offset=${offset}&limit=${limit}`), 60000, [table, offset]);
  return (
    <div className="panel sd-section">
      <div className="panel-head"><div><div className="panel-title">Recent alerts</div><div className="panel-sub">{d ? `${d.total} alert${d.total === 1 ? "" : "s"} sent for this server` : ""}</div></div></div>
      {err && <div className="flash danger">{err}</div>}
      <div className="table-wrap">
        <table>
          <thead><tr><th>Type</th><th>Subject</th><th>Sent</th><th>Delivery</th></tr></thead>
          <tbody>
            {d?.alerts.map((a, i) => (
              <tr key={i}>
                <td><span className="badge badge-info">{a.alert_type}</span></td>
                <td>{a.subject}</td>
                <td className="text-muted" style={{ whiteSpace: "nowrap" }}>{fmtDateTime(a.sent_at)}</td>
                <td>{a.success ? <span className="badge badge-online">Sent</span> : <span className="badge badge-offline">Failed</span>}</td>
              </tr>
            ))}
            {d && d.alerts.length === 0 && <tr><td colSpan={4} className="text-muted">No alerts for this server.</td></tr>}
          </tbody>
        </table>
      </div>
      {d && d.total > limit && (
        <div className="pager">
          <span>{offset + 1}–{Math.min(offset + limit, d.total)} of {d.total}</span>
          <button className="btn btn-ghost btn-sm" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - limit))}>Newer</button>
          <button className="btn btn-ghost btn-sm" disabled={offset + limit >= d.total} onClick={() => setOffset(offset + limit)}>Older</button>
        </div>
      )}
    </div>
  );
}

export default function ServerDetail() {
  const { table = "" } = useParams();
  const [info, setInfo] = useState<Info | null>(null);
  const [infoErr, setInfoErr] = useState<{ status: number; msg: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const [live, liveErr] = usePoll(() => api<Live>(`/servers/${table}/live`), 5000, [table]);
  const [procSort, setProcSort] = useState<"cpu" | "mem">("cpu");

  useEffect(() => {
    setInfo(null); setInfoErr(null);
    api<Info>(`/servers/${table}`).then(setInfo)
      .catch((e) => setInfoErr({ status: e instanceof ApiError ? e.status : 0, msg: e.message }));
  }, [table]);

  async function toggleAlerts() {
    if (!info) return;
    setBusy(true);
    try {
      const r = await api<{ alerts_enabled: boolean }>(`/servers/${table}/toggle-alerts`, { method: "POST" });
      setInfo({ ...info, server: { ...info.server, alerts_enabled: r.alerts_enabled } });
    } finally { setBusy(false); }
  }

  if (infoErr) {
    return (
      <div className="panel"><div className="empty-chart">
        <b>{infoErr.status === 403 ? "No access" : infoErr.status === 404 ? "Server not found" : "Could not load server"}</b>
        {infoErr.msg}<Link to="/servers" className="btn btn-ghost btn-sm" style={{ marginTop: 10 }}>Back to servers</Link>
      </div></div>
    );
  }
  if (!info) return <div className="text-muted">Loading…</div>;

  const s = info.server;
  const th = info.thresholds;
  const status = live?.status ?? s.status;
  const online = status === "online";
  const disks = live?.disks ?? [];
  const fullest = disks.reduce<Disk | null>((a, b) => ((b.percent ?? 0) > (a?.percent ?? -1) ? b : a), null);
  const procs = [...(live?.processes ?? [])].sort((a, b) =>
    procSort === "cpu" ? (b.cpu_percent ?? 0) - (a.cpu_percent ?? 0) : (b.mem_percent ?? 0) - (a.mem_percent ?? 0)).slice(0, 15);
  const pm2 = live?.pm2 ?? [];

  return (
    <>
      <Link to="/servers" className="sd-back">← All servers</Link>
      <div className="page-header">
        <div>
          <div className="sd-title">
            <h1>{s.system_name}</h1>
            <span className={`st-pill ${online ? "online" : "offline"}`}>{online ? "ONLINE" : "OFFLINE"}</span>
            {!s.alerts_enabled && <span className="badge badge-warning">Alerts muted</span>}
          </div>
          <div className="sd-meta">
            <span>Location <b>{s.location}</b></span>
            {s.os_type && <span>OS <b>{s.os_type}</b></span>}
            {s.hostname && <span>Host <b className="mono">{s.hostname}</b></span>}
            {s.public_ip && <span>IP <b className="mono">{s.public_ip}</b></span>}
            <span>Last seen <b>{fmtAgo(live?.last_seen ?? s.last_seen)}</b></span>
            {live?.uptime_seconds != null && <span>Up <b>{fmtDuration(live.uptime_seconds)}</b></span>}
          </div>
        </div>
        {info.can_manage && (
          <button className={`btn btn-ghost mute-btn${s.alerts_enabled ? "" : " muted"}`} onClick={toggleAlerts} disabled={busy}>
            <Icon name="bell" size={16} />{s.alerts_enabled ? "Mute alerts" : "Unmute alerts"}
          </button>
        )}
      </div>

      {liveErr && <div className="flash-messages"><div className="flash danger">Live data: {liveErr}</div></div>}

      <div className="kpi-grid">
        <Tile label="CPU" tone="k-ocean" icon="servers" value={<>{fmtNum(live?.cpu_percent)}<small>%</small></>}
              sub={live?.cpu_freq_mhz ? `${(live.cpu_freq_mhz / 1000).toFixed(2)} GHz` : `${live?.cpu_per_core.length ?? 0} cores`}
              pct={live?.cpu_percent} lvl={level(live?.cpu_percent, th.cpu)} />
        <Tile label="Memory" tone="k-violet" icon="database" value={<>{fmtNum(live?.ram_percent)}<small>%</small></>}
              sub={live?.ram_total_gb ? `${fmtNum(live.ram_used_gb)} / ${fmtNum(live.ram_total_gb)} GB` : undefined}
              pct={live?.ram_percent} lvl={level(live?.ram_percent, th.ram)} />
        <Tile label="Swap" tone="k-pink" icon="database" value={<>{fmtNum(live?.swap_percent)}<small>%</small></>}
              sub={live?.swap_total_gb ? `${fmtNum(live.swap_used_gb)} / ${fmtNum(live.swap_total_gb)} GB` : "no swap"}
              pct={live?.swap_percent} lvl={level(live?.swap_percent, th.swap)} />
        <Tile label={`Disk ${fullest?.mountpoint ?? ""}`} tone="k-sunset" icon="database"
              value={<>{fmtNum(fullest?.percent)}<small>%</small></>}
              sub={fullest ? `${fmtNum(fullest.free_gb)} GB free` : undefined}
              pct={fullest?.percent} lvl={level(fullest?.percent, th.disk)} />
        <Tile label="CPU temperature" tone="k-red" icon="incident"
              value={live?.cpu_temp ? <>{live.cpu_temp.toFixed(0)}<small>°C</small></> : "—"}
              sub={live?.cpu_temp ? undefined : "no sensor"} lvl={level(live?.cpu_temp, th.temp)} />
        <Tile label="Network" tone="k-mint" icon="home" value={<small style={{ fontSize: 15, color: "var(--text)" }}>↓ {fmtKbs(live?.net_recv_kbs)}</small>}
              sub={`↑ ${fmtKbs(live?.net_sent_kbs)}`} />
      </div>

      <UptimePanel table={table} />
      <TrendPanel table={table} thresholds={th} mounts={disks.map((d) => d.mountpoint)} />

      <div className="sd-grid">
        <div className="panel">
          <div className="panel-head"><div><div className="panel-title">Disks</div><div className="panel-sub">Mounted filesystems</div></div></div>
          <div className="table-wrap">
            <table>
              <thead><tr><th>Mount</th><th className="hide-mobile">Type</th><th>Used</th><th className="td-num">Free</th></tr></thead>
              <tbody>
                {disks.map((d) => (
                  <tr key={d.mountpoint}>
                    <td><span className="mono">{d.mountpoint}</span><div className="text-muted" style={{ fontSize: 12 }}>{d.device}</div></td>
                    <td className="hide-mobile text-muted">{d.fstype}</td>
                    <td style={{ minWidth: 140 }}>
                      <div className="meter-top"><span>{fmtNum(d.used_gb)} / {fmtNum(d.total_gb)} GB</span><b>{fmtPct(d.percent)}</b></div>
                      <Bar value={d.percent} zones={th.disk} />
                    </td>
                    <td className="td-num">{fmtNum(d.free_gb)} GB</td>
                  </tr>
                ))}
                {disks.length === 0 && <tr><td colSpan={4} className="text-muted">No disk data.</td></tr>}
              </tbody>
            </table>
          </div>
          {(live?.disk_read_mbs != null || live?.disk_write_mbs != null) && (
            <div className="stat-row">
              <span><b>{fmtNum(live?.disk_read_mbs, 2)} MB/s</b>read</span>
              <span><b>{fmtNum(live?.disk_write_mbs, 2)} MB/s</b>write</span>
            </div>
          )}
        </div>

        <div className="panel">
          <div className="panel-head"><div><div className="panel-title">CPU cores</div><div className="panel-sub">{live?.cpu_per_core.length ?? 0} logical cores, live</div></div></div>
          <div className="core-grid">
            {live?.cpu_per_core.map((v, i) => (
              <div key={i} className="core">#{i}<b>{v.toFixed(0)}%</b><Bar value={v} zones={th.core} /></div>
            ))}
          </div>
          {!live?.cpu_per_core.length && <div className="text-muted">No per-core data.</div>}
        </div>
      </div>

      {pm2.length > 0 && (
        <div className="panel sd-section">
          <div className="panel-head">
            <div><div className="panel-title">PM2 processes</div>
              <div className="panel-sub">{pm2.filter((p) => p.status === "online").length} of {pm2.length} online</div></div>
          </div>
          <div className="table-wrap">
            <table>
              <thead><tr><th>App</th><th>Status</th><th className="td-num">CPU</th><th className="td-num">Memory</th>
                <th className="td-num">Restarts</th><th className="td-num hide-mobile">Uptime</th><th className="hide-mobile">Mode</th></tr></thead>
              <tbody>
                {pm2.map((p) => (
                  <tr key={`${p.user ?? ""}-${p.id ?? p.name}`}>
                    <td><b>{p.name}</b><div className="text-muted" style={{ fontSize: 12 }}>id {p.id ?? "?"}{p.user ? ` · ${p.user}` : ""}</div></td>
                    <td><span className={`badge ${p.status === "online" ? "badge-online" : "badge-offline"}`}>{p.status}</span></td>
                    <td className="td-num">{fmtPct(p.cpu, 1)}</td>
                    <td className="td-num">{fmtMb(p.memory_mb)}</td>
                    <td className="td-num" style={p.restarts > 10 ? { color: "var(--yellow)", fontWeight: 700 } : undefined}>{p.restarts}</td>
                    <td className="td-num hide-mobile">{fmtDuration(p.uptime_secs)}</td>
                    <td className="hide-mobile text-muted">{p.mode || "—"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {(live?.gpus.length ?? 0) > 0 && (
        <div className="panel sd-section">
          <div className="panel-head"><div><div className="panel-title">GPUs</div><div className="panel-sub">Live utilisation</div></div></div>
          <div className="gpu-cards">
            {live!.gpus.map((g, i) => {
              const load = Number(g.gpu_percent ?? g.load_percent ?? 0);
              const used = Number(g.mem_used_mb ?? g.memory_used_mb ?? 0), total = Number(g.mem_total_mb ?? g.memory_total_mb ?? 0);
              return (
                <div key={i} className="gpu-card">
                  <h4>{String(g.type ?? "").toUpperCase()} GPU {i}</h4>
                  <div className="text-muted">{String(g.name ?? "")}</div>
                  <div className="gpu-big">{load.toFixed(0)}%</div>
                  <Bar value={load} zones={th.cpu} />
                  <div className="stat-row" style={{ marginTop: 10 }}>
                    {total > 0 && <span><b>{fmtMb(used)}</b>of {fmtMb(total)} VRAM</span>}
                    {Number(g.temp_c) > 0 && <span><b>{Number(g.temp_c).toFixed(0)}°C</b>temp</span>}
                    {g.power_gpu_w != null && <span><b>{Number(g.power_gpu_w).toFixed(1)} W</b>GPU power</span>}
                    {g.freq_actual_mhz != null && <span><b>{Number(g.freq_actual_mhz).toFixed(0)} MHz</b>clock</span>}
                  </div>
                </div>
              );
            })}
          </div>
        </div>
      )}

      <div className="panel sd-section">
        <div className="panel-head">
          <div><div className="panel-title">Top processes</div><div className="panel-sub">Sample of the busiest processes reported by the agent</div></div>
          <div className="seg-group">
            <button className={`seg${procSort === "cpu" ? " active" : ""}`} onClick={() => setProcSort("cpu")}>By CPU</button>
            <button className={`seg${procSort === "mem" ? " active" : ""}`} onClick={() => setProcSort("mem")}>By memory</button>
          </div>
        </div>
        <div className="table-wrap">
          <table>
            <thead><tr><th>Process</th><th className="td-num">PID</th><th className="td-num">CPU</th><th className="td-num">Memory</th><th className="hide-mobile">Status</th></tr></thead>
            <tbody>
              {procs.map((p) => (
                <tr key={p.pid}>
                  <td className="mono">{p.name}</td>
                  <td className="td-num text-muted">{p.pid}</td>
                  <td className="td-num">{fmtPct(p.cpu_percent, 1)}</td>
                  <td className="td-num">{fmtPct(p.mem_percent, 1)}</td>
                  <td className="hide-mobile text-muted">{p.status ?? "—"}</td>
                </tr>
              ))}
              {procs.length === 0 && <tr><td colSpan={5} className="text-muted">No process data.</td></tr>}
            </tbody>
          </table>
        </div>
      </div>

      <AlertsPanel table={table} />
    </>
  );
}
