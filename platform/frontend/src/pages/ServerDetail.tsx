/**
 * Server detail — every widget of the legacy page (templates/server_detail.html),
 * same markup classes and styles (styles/server-legacy.css, scoped under .sdl):
 * header, Machine Info, stat cards, online/offline history, System Performance
 * Analytics (CPU / RAM / Swap / Temperature / Disk / Net / Cores cards with live
 * gauge, status pill, zones, trend, CSV and full screen), System Overview rings,
 * Recent Alerts, Process Status, PM2 per user, GPU Load Overview, Alert History.
 */
import { useCallback, useEffect, useMemo, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import Chart, { type Series } from "../components/Chart";
import { DiskForecastCard } from "../components/DiskForecast";
import { RecentLogsCard } from "../components/RecentLogs";
import { ServerManage } from "../components/ServerManage";
import EChart, { paint, token } from "../components/EChart";
import Icon from "../components/Icon";
import { api, ApiError } from "../lib/api";
import { every } from "../lib/poll";
import { fmtAgo, fmtDuration, fmtKbs, fmtMb } from "../lib/format";

// ── types ──
type Thr = Record<string, number[]>;
type Server = { system_name: string; location: string; table_name: string; organization?: string; department?: string; os_type: string | null; os_version: string | null;
  hostname: string | null; public_ip: string | null; registered_at: string | null; last_seen: string | null; status: string; alerts_enabled: boolean };
type Info = { server: Server; thresholds: Thr; can_manage: boolean };
type Disk = { mountpoint: string; device: string; fstype: string; total_gb: number | null; used_gb: number | null; free_gb: number | null; percent: number | null };
type Pm2 = { name: string; id: number | string | null; user: string | null; status: string; cpu: number | null; memory_mb: number | null;
  restarts: number; uptime_secs: number | null; mode: string; instances?: number | null };
type Proc = { pid: number; name: string; cpu_percent?: number; mem_percent?: number; status?: string };
type Gpu = Record<string, string | number | null | Record<string, number | null>>;
type Nic = { name: string; ipv4: string[]; mac: string | null; up: boolean; speed_mbps: number | null; mtu: number | null;
  rx_kbs?: number; tx_kbs?: number; errors_in?: number; errors_out?: number; drops_in?: number; drops_out?: number };
type SystemInfo = { kernel?: string; os_name?: string; load_avg?: number[]; cpu_iowait?: number; cpu_steal?: number;
  ram_available_gb?: number; ram_cached_gb?: number; ram_buffers_gb?: number; process_count?: number; zombie_count?: number;
  net_interfaces?: Nic[]; failed_units?: string[] | null };
type Container = { id: string; name: string; image: string | null; state: string; status: string | null; health?: string | null;
  restart_count?: number; exit_code?: number | null; oom_killed?: boolean; restart_policy?: string; cpu_percent?: number;
  mem_used_mb?: number; mem_limit_mb?: number; net_rx_kbs?: number; net_tx_kbs?: number; pids?: number | null };
type DockerInfo = { error?: string; version?: string; running?: number; paused?: number; stopped?: number; total?: number;
  images?: number; containers?: Container[] };
type Service = { name: string; description: string; state: string; sub: string; enabled: string | null; restarts: number | null;
  pid: number | null; result?: string | null; active_secs?: number; mem_mb?: number; cpu_percent?: number; note?: string };
type ServicesInfo = { manager: "systemd" | "windows"; running: number; failed: number; inactive: number; other: number; total: number;
  units: Service[] };
type Live = { ts: string | null; status: string; last_seen: string | null; cpu_percent: number | null; ram_percent: number | null;
  ram_used_gb: number | null; ram_total_gb: number | null; swap_percent: number | null; swap_used_gb: number | null; swap_total_gb: number | null;
  cpu_temp: number | null; cpu_freq_mhz: number | null; uptime_seconds: number | null; cpu_per_core: number[]; disks: Disk[]; gpus: Gpu[];
  processes: Proc[]; pm2: Pm2[]; net_recv_kbs: number | null; net_sent_kbs: number | null; net_recv_pps: number | null; net_sent_pps: number | null;
  disk_read_mbs: number | null; disk_write_mbs: number | null; system?: SystemInfo | null;
  docker?: DockerInfo | null; services?: ServicesInfo | null; apps_at?: string | null };
type Pt = { t: number; avg?: number | null; min?: number | null; max?: number | null; a?: number | null; a_max?: number | null; b?: number | null; b_max?: number | null };
type Peak = { value: number; t: number } | null;
type Hist = { points: Pt[]; samples: number; avg?: number | null; min?: Peak; max?: Peak; first?: number | null; last?: number | null;
  a_avg?: number | null; b_avg?: number | null; a_peak?: Peak; b_peak?: Peak; a_total?: number; b_total?: number };
type Range = { hours: number } | { start: string; end: string };
type Segment = { state: "online" | "offline" | "nodata"; start: number; end: number };
type Uptime = { window_start: number; window_end: number; segments: Segment[]; uptime_pct: number | null; outages: number;
  longest_outage_secs: number; offline_secs: number; nodata_secs: number; threshold_secs: number; truncated: boolean };
type AlertRow = { alert_type: string; subject: string; sent_at: string | null; success: boolean };
type GpuHist = { labels: string[]; gpus: { index: number; name: string; type: string; load: (number | null)[]; vram_pct: (number | null)[] | null;
  stats: { avg: number; min: number; max: number; time_above_50: string; time_above_80: string };
  engines?: Record<string, (number | null)[]> }[] };

const RANGES: [number, string][] = [[1, "1H"], [6, "6H"], [24, "24H"], [168, "7D"], [720, "30D"]];

// ── helpers ──
function usePoll<T>(fn: () => Promise<T>, ms: number, deps: unknown[]): [T | null, string] {
  const [d, setD] = useState<T | null>(null);
  const [err, setErr] = useState("");
  useEffect(() => {
    let alive = true;
    const run = () => fn().then((x) => { if (alive) { setD(x); setErr(""); } }).catch((e) => { if (alive) setErr(e instanceof Error ? e.message : String(e)); });
    run();
    const stop = ms > 0 ? every(run, ms) : undefined;
    return () => { alive = false; stop?.(); };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, deps);
  return [d, err];
}

const LEVELS = [{ text: "Normal", color: "--green" }, { text: "Warning", color: "--yellow" },
  { text: "Critical", color: "--red" }, { text: "Very High", color: "--red", solid: true }];
function levelOf(metric: string, v: number | null | undefined, thr: Thr) {
  const t = thr[metric] ?? [];
  let i = 0;
  if (v != null) while (i < t.length && v >= t[i]) i++;
  const L = LEVELS[i];
  return { ...L, text: metric === "core" && i === 3 ? "Overloaded" : L.text, idx: i };
}
const fmtTs = (epoch: number, date = false) => new Date(epoch * 1000).toLocaleString([], date
  ? { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" } : { hour: "2-digit", minute: "2-digit" });
const gb = (v: number | null | undefined) => (v == null ? "—" : `${v.toFixed(1)} GB`);
const pct = (v: number | null | undefined, d = 1) => (v == null ? "—" : `${v.toFixed(d)}%`);
const qs = (r: Range) => ("hours" in r ? `hours=${r.hours}` : `start=${encodeURIComponent(r.start)}&end=${encodeURIComponent(r.end)}`);
const rangeKey = (r: Range) => ("hours" in r ? `h${r.hours}` : `${r.start}-${r.end}`);
const isLong = (r: Range) => ("hours" in r ? r.hours > 24 : Date.parse(r.end) - Date.parse(r.start) > 864e5);

function Zones({ metric, unit, thr }: { metric: string; unit: string; thr: Thr }) {
  const t = thr[metric] ?? [];
  return (
    <div className="an-zones">
      {Array.from({ length: t.length + 1 }, (_, i) => {
        const L = LEVELS[i];
        const txt = metric === "core" && i === 3 ? "Overloaded" : L.text;
        const range = i === 0 ? `< ${t[0]}` : i === t.length ? `≥ ${t[i - 1]}` : `${t[i - 1]}–${t[i]}`;
        return <span key={i} title={txt}><i style={{ background: `var(${L.color})` }} />{txt} {range}{unit}</span>;
      })}
    </div>
  );
}

function Pill({ L }: { L: { text: string; color: string; solid?: boolean } | null }) {
  return (
    <div className={`an-pill${L?.solid ? " solid" : ""}`}
         style={L ? { color: `var(${L.color})`, background: `color-mix(in srgb,var(${L.color}) 14%,transparent)` } : undefined}>
      <span>{L?.text ?? "—"}</span>
    </div>
  );
}

/** Half-circle gauge (legacy look). */
function Gauge({ value, max, color }: { value: number | null; max: number; color: string }) {
  return (
    <EChart height={118} deps={[value, max, color]} build={() => ({
      series: [{ type: "gauge", startAngle: 180, endAngle: 0, min: 0, max, radius: "172%", center: ["50%", "94%"], silent: true,
        pointer: { show: false }, axisTick: { show: false }, splitLine: { show: false }, axisLabel: { show: false },
        detail: { show: false }, title: { show: false },
        progress: { show: true, width: 14, roundCap: true, itemStyle: { color: paint(color) } },
        axisLine: { roundCap: true, lineStyle: { width: 14, color: [[1, token("--chart-track")]] } },
        data: [{ value: Math.max(0, Math.min(value ?? 0, max)) }] }],
    })} />
  );
}

function Ring({ value, color, size = 84 }: { value: number | null; color: string; size?: number }) {
  return (
    <EChart height={size} deps={[value, color]} build={() => ({
      series: [{ type: "pie", radius: ["72%", "96%"], silent: true, label: { show: false },
        data: [{ value: Math.max(0, Math.min(value ?? 0, 100)), itemStyle: { color: paint(color) } },
               { value: 100 - Math.max(0, Math.min(value ?? 0, 100)), itemStyle: { color: token("--chart-track") } }] }],
    })} />
  );
}

/** Load, CPU wait, memory breakdown, network interfaces, failed services (system_info from newer agents). */
function SystemDetails({ sys, cores, ramUsed }: { sys: SystemInfo | null; cores: number; ramUsed: number | null }) {
  if (!sys) return null;
  const gb = (v?: number | null) => (v == null ? "—" : `${v.toFixed(1)} GB`);
  const kbs = (v?: number) => (v == null ? "—" : v >= 1024 ? `${(v / 1024).toFixed(1)} MB/s` : `${v.toFixed(1)} KB/s`);
  const load = sys.load_avg ?? [];
  const perCore = cores && load[0] != null ? load[0] / cores : null;
  const loadColor = perCore == null ? undefined : perCore >= 1.5 ? "var(--red)" : perCore >= 1 ? "var(--yellow)" : undefined;
  const wait = [
    ...(sys.cpu_iowait != null ? [{ label: "I/O wait", value: `${sys.cpu_iowait.toFixed(1)}%`, sub: "CPU waiting for disk",
      color: sys.cpu_iowait >= 20 ? "var(--red)" : sys.cpu_iowait >= 10 ? "var(--yellow)" : undefined }] : []),
    ...(sys.cpu_steal != null ? [{ label: "Steal", value: `${sys.cpu_steal.toFixed(1)}%`, sub: "taken by the hypervisor",
      color: sys.cpu_steal >= 10 ? "var(--yellow)" : undefined }] : []),
    ...(sys.process_count != null ? [{ label: "Processes", value: String(sys.process_count), sub: "running now" }] : []),
    ...(sys.zombie_count != null ? [{ label: "Zombies", value: String(sys.zombie_count), sub: "defunct processes",
      color: sys.zombie_count > 0 ? "var(--yellow)" : undefined }] : []),
  ];
  const mem = [
    { label: "Available", value: gb(sys.ram_available_gb), sub: "free for new work" },
    { label: "Used", value: gb(ramUsed), sub: "by programs" },
    ...(sys.ram_cached_gb != null ? [{ label: "Cached", value: gb(sys.ram_cached_gb), sub: "reclaimable" }] : []),
    ...(sys.ram_buffers_gb != null ? [{ label: "Buffers", value: gb(sys.ram_buffers_gb), sub: "kernel buffers" }] : []),
  ];
  const nics = sys.net_interfaces ?? [];
  const speed = (m: number | null) => (!m ? "—" : m >= 1000 ? `${(m / 1000).toFixed(m % 1000 ? 1 : 0)} Gb/s` : `${m} Mb/s`);
  return (
    <>
      <div className="dash-grid-3-eq">
        <div className="dash-card">
          <div className="dash-card-header"><span className="dash-card-title">Load Average</span>
            <span className="dash-card-sub-note">{cores ? `${cores} logical CPUs` : ""}</span></div>
          {load.length === 3 ? (
            <Stats items={[
              { label: "1 min", value: load[0].toFixed(2), sub: perCore != null ? `${perCore.toFixed(2)} per CPU` : "", color: loadColor },
              { label: "5 min", value: load[1].toFixed(2) }, { label: "15 min", value: load[2].toFixed(2) }]} />
          ) : <div className="empty-chart" style={{ minHeight: 80 }}>Not reported by this agent.</div>}
        </div>
        <div className="dash-card">
          <div className="dash-card-header"><span className="dash-card-title">CPU Wait &amp; Processes</span></div>
          {wait.length ? <Stats items={wait} /> : <div className="empty-chart" style={{ minHeight: 80 }}>Not reported by this agent.</div>}
        </div>
        <div className="dash-card">
          <div className="dash-card-header"><span className="dash-card-title">Memory Breakdown</span></div>
          <Stats items={mem} />
        </div>
      </div>

      {nics.length > 0 && (
        <div className="dash-card" style={{ marginBottom: 14 }}>
          <div className="dash-card-header"><span className="dash-card-title">Network Interfaces</span>
            <span className="dash-card-sub-note">{nics.filter((n) => n.up).length} of {nics.length} up</span></div>
          <div className="an-part-wrap">
            <table className="an-part-table">
              <thead><tr><th>Interface</th><th>IPv4</th><th>MAC</th><th>Status</th><th>Speed</th><th>MTU</th><th>Download</th><th>Upload</th><th>Errors / drops</th></tr></thead>
              <tbody>{nics.map((n) => {
                const errs = (n.errors_in ?? 0) + (n.errors_out ?? 0), drops = (n.drops_in ?? 0) + (n.drops_out ?? 0);
                return (
                  <tr key={n.name}>
                    <td className="mono">{n.name}</td>
                    <td className="mono">{n.ipv4.length ? n.ipv4.join(", ") : "—"}</td>
                    <td className="mono" style={{ color: "var(--text-muted)" }}>{n.mac ?? "—"}</td>
                    <td><span className={`badge ${n.up ? "badge-online" : "badge-offline"}`}>{n.up ? "up" : "down"}</span></td>
                    <td>{speed(n.speed_mbps)}</td>
                    <td>{n.mtu ?? "—"}</td>
                    <td>{kbs(n.rx_kbs)}</td><td>{kbs(n.tx_kbs)}</td>
                    <td style={{ color: errs + drops ? "var(--yellow)" : "var(--text-muted)" }}>{errs} / {drops}</td>
                  </tr>);
              })}</tbody>
            </table>
          </div>
        </div>
      )}

      {sys.failed_units != null && (
        <div className="dash-card" style={{ marginBottom: 14 }}>
          <div className="dash-card-header"><span className="dash-card-title">Failed Services</span>
            <span className="dash-card-sub-note">systemd</span></div>
          {sys.failed_units.length === 0
            ? <p className="text-muted" style={{ margin: 0, fontSize: 13 }}>None. No systemd unit has failed.</p>
            : sys.failed_units.map((u) => (
                <div key={u} className="proc-row">
                  <span className="mono" style={{ fontSize: 12 }}>{u}</span>
                  <span className="badge badge-offline">failed</span>
                </div>))}
        </div>
      )}
    </>
  );
}

const mbText = (v?: number | null) => (v == null ? "—" : v >= 1024 ? `${(v / 1024).toFixed(1)} GB` : `${v.toFixed(v < 10 ? 1 : 0)} MB`);
const kbsText = (v?: number) => (v == null ? "—" : v >= 1024 ? `${(v / 1024).toFixed(1)} MB/s` : `${v.toFixed(1)} KB/s`);

/** Docker containers (read-only snapshot, about once a minute). */
function DockerCard({ docker, at }: { docker: DockerInfo | null; at: string | null }) {
  if (!docker) return null;
  const list = docker.containers ?? [];
  const badge = (c: Container) =>
    c.state === "running" ? (c.health === "unhealthy" ? "badge-offline" : "badge-online")
      : c.state === "restarting" || c.state === "dead" || (c.restart_count ?? 0) > 0
        || ((c.state === "exited" || c.state === "stopped") && (c.exit_code ?? 0) !== 0) ? "badge-offline"
      : c.state === "paused" ? "badge-warning" : "badge-info";
  return (
    <div className="dash-card" style={{ marginBottom: 14 }}>
      <div className="dash-card-header"><span className="dash-card-title">Docker Containers</span>
        <span className="dash-card-sub-note">{docker.error ? "" :
          `Docker ${docker.version ?? ""} · ${docker.running ?? 0} running · ${docker.stopped ?? 0} stopped · ${docker.images ?? 0} images`}</span></div>
      {docker.error ? <p className="text-muted" style={{ margin: 0, fontSize: 13 }}>{docker.error}</p>
        : list.length === 0 ? <p className="text-muted" style={{ margin: 0, fontSize: 13 }}>Docker is running, with no containers.</p> : (
        <div className="an-part-wrap">
          <table className="an-part-table">
            <thead><tr><th>Container</th><th>State</th><th>Health</th><th>CPU</th><th>Memory</th><th>Network ↓ / ↑</th><th>Restarts</th><th>Status</th></tr></thead>
            <tbody>{list.map((c) => (
              <tr key={c.id}>
                <td><div className="mono" style={{ fontWeight: 600 }}>{c.name}</div>
                  <div className="mono" style={{ fontSize: 11, color: "var(--text-muted)" }}>{c.image}</div></td>
                <td><span className={`badge ${badge(c)}`}>{c.state}</span>{c.oom_killed && <span className="badge badge-offline" style={{ marginLeft: 4 }}>OOM killed</span>}</td>
                <td style={{ color: c.health === "unhealthy" ? "var(--red)" : c.health === "healthy" ? "var(--green)" : "var(--text-muted)" }}>{c.health ?? "—"}</td>
                <td>{c.cpu_percent == null ? "—" : `${c.cpu_percent.toFixed(1)}%`}</td>
                <td>{c.mem_used_mb == null ? "—" : `${mbText(c.mem_used_mb)}${c.mem_limit_mb ? ` / ${mbText(c.mem_limit_mb)}` : ""}`}</td>
                <td>{c.net_rx_kbs == null ? "—" : `${kbsText(c.net_rx_kbs)} / ${kbsText(c.net_tx_kbs)}`}</td>
                <td style={{ color: (c.restart_count ?? 0) > 0 ? "var(--yellow)" : undefined }}>{c.restart_count ?? "—"}</td>
                <td style={{ fontSize: 12, color: "var(--text-muted)" }}>{c.status ?? "—"}</td>
              </tr>))}</tbody>
          </table>
        </div>
      )}
      {at && <div className="field-hint" style={{ marginTop: 8 }}>Snapshot from {fmtAgo(at)}; the agent sends it about once a minute. CPU and network are averages since the previous snapshot.</div>}
    </div>
  );
}

/** systemd units (Linux) or Windows services, read-only snapshot. */
function ServicesCard({ svc, at }: { svc: ServicesInfo | null; at: string | null }) {
  const problem = (u: Service) => u.state === "failed" || (u.state === "inactive" && (u.enabled === "enabled" || u.enabled === "automatic"));
  const problems = svc ? svc.units.filter(problem).length : 0;
  const [filter, setFilter] = useState<"problems" | "running" | "all">(problems ? "problems" : "running");
  const [q, setQ] = useState("");
  if (!svc) return null;
  const win = svc.manager === "windows";
  const shown = svc.units
    .filter((u) => filter === "all" || (filter === "running" ? u.state === "active" : problem(u)))
    .filter((u) => !q.trim() || `${u.name} ${u.description}`.toLowerCase().includes(q.trim().toLowerCase()));
  const badge = (u: Service) => (u.state === "active" ? "badge-online" : u.state === "failed" ? "badge-offline"
    : problem(u) ? "badge-warning" : "badge-info");
  return (
    <div className="dash-card" style={{ marginBottom: 14 }}>
      <div className="dash-card-header"><span className="dash-card-title">{win ? "Windows Services" : "Systemd Services"}</span>
        <span className="dash-card-sub-note">{svc.running} running · {svc.failed} failed · {svc.inactive} stopped · {svc.total} total</span></div>
      <div style={{ display: "flex", gap: 10, alignItems: "center", flexWrap: "wrap", marginBottom: 10 }}>
        <div className="filter-chips">
          {([["problems", `Needs attention (${problems})`], ["running", `Running (${svc.running})`], ["all", "All listed"]] as const).map(([k, l]) => (
            <button key={k} type="button" className={`fchip${filter === k ? " active" : ""}`} onClick={() => setFilter(k)}>{l}</button>))}
        </div>
        <input type="search" placeholder="Search services…" value={q} onChange={(e) => setQ(e.target.value)} style={{ maxWidth: 260, padding: "6px 12px" }} />
      </div>
      {shown.length === 0 ? <p className="text-muted" style={{ margin: 0, fontSize: 13 }}>
        {filter === "problems" ? (win ? "No automatic service is stopped." : "No failed services, and every enabled service is running.") : "No services match."}</p> : (
        <div className="an-part-wrap" style={{ maxHeight: 440, overflowY: "auto" }}>
          <table className="an-part-table">
            <thead><tr><th>Service</th><th>State</th><th>Start</th>{!win && <th>Up for</th>}{!win && <th>Restarts</th>}<th>Memory</th>{!win && <th>CPU</th>}</tr></thead>
            <tbody>{shown.map((u) => (
              <tr key={u.name}>
                <td><div className="mono" style={{ fontWeight: 600 }}>{u.name}</div>
                  <div style={{ fontSize: 11, color: "var(--text-muted)" }}>{u.note ? `${u.note} · ` : ""}{u.description}</div></td>
                <td><span className={`badge ${badge(u)}`}>{u.state === "active" ? u.sub || "running" : u.state}</span>
                  {u.state === "failed" && u.result && u.result !== "success" && <div style={{ fontSize: 11, color: "var(--text-muted)" }}>{u.result}</div>}</td>
                <td>{u.enabled ?? "—"}</td>
                {!win && <td>{u.active_secs != null ? fmtDuration(u.active_secs) : "—"}</td>}
                {!win && <td style={{ color: (u.restarts ?? 0) > 0 ? "var(--yellow)" : undefined }}>{u.restarts ?? "—"}</td>}
                <td>{mbText(u.mem_mb)}</td>
                {!win && <td>{u.cpu_percent == null ? "—" : `${u.cpu_percent.toFixed(1)}%`}</td>}
              </tr>))}</tbody>
          </table>
        </div>
      )}
      {at && <div className="field-hint" style={{ marginTop: 8 }}>Snapshot from {fmtAgo(at)}. {win ? "Manual and disabled services that are stopped" : "Finished one-shot, static and disabled services"} are not listed.</div>}
    </div>
  );
}

function Stats({ items }: { items: { label: string; value: string; sub?: string; color?: string }[] }) {
  return (
    <div className="an-stats">
      {items.map((s) => (
        <div key={s.label}><span className="an-stat-lbl">{s.label}</span>
          <span className="an-stat-val" style={s.color ? { color: s.color } : undefined}>{s.value}</span>
          <span className="an-stat-at">{s.sub ?? ""}</span></div>
      ))}
    </div>
  );
}

function Tools({ range, setRange, csv, full, setFull, select }: {
  range: Range; setRange: (r: Range) => void; csv: string; full: boolean; setFull: (f: boolean) => void; select?: React.ReactNode;
}) {
  return (
    <div className="an-tools">
      {select}
      <div className="an-range" role="group" aria-label="Time range">
        {RANGES.map(([h, l]) => (
          <button key={h} type="button" className={`an-range-btn${"hours" in range && range.hours === h ? " active" : ""}`} onClick={() => setRange({ hours: h })}>{l}</button>
        ))}
      </div>
      <a className="an-icon-btn" href={csv} title="Download CSV for this range" aria-label="Download CSV">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round"><path d="M12 3v12" /><path d="m7 10 5 5 5-5" /><path d="M5 21h14" /></svg>
      </a>
      <button type="button" className="an-icon-btn" onClick={() => setFull(!full)} title={full ? "Close full screen (Esc)" : "Full screen (Esc to close)"} aria-label="Full screen">{full ? "✕" : "⤢"}</button>
    </div>
  );
}

/** Shared card state: own range (follows the global one), history, full screen. */
function useCard(table: string, metric: string, global: Range, extra = "") {
  const [range, setRange] = useState<Range>(global);
  const [full, setFull] = useState(false);
  useEffect(() => setRange(global), [global]);
  useEffect(() => {
    if (!full) return;
    const k = (e: KeyboardEvent) => { if (e.key === "Escape") setFull(false); };
    document.addEventListener("keydown", k);
    return () => document.removeEventListener("keydown", k);
  }, [full]);
  const path = `/servers/${table}/metric-history?metric=${metric}&${qs(range)}${extra}`;
  const [hist, err] = usePoll(() => api<Hist>(path), "hours" in range && range.hours <= 6 ? 60000 : 0, [path]);
  return { range, setRange, full, setFull, hist, err, csv: `/api${path}&format=csv` };
}

function series(h: Hist | null, key: "avg" | "max" | "a" | "b", name: string, color: string, area = true, dashed = false): Series {
  return { name, color, area, dashed, data: (h?.points ?? []).map((p) => [p.t * 1000, (p[key] as number | null) ?? null]) };
}

function Trend({ hist, err, empty, s, unit, max, thr, fmt, legend }: {
  hist: Hist | null; err: string; empty: string; s: Series[]; unit?: string; max?: number; thr?: number[]; fmt?: (v: number) => string;
  legend?: [string, string][];
}) {
  return (
    <>
      <div className="an-chart">
        {hist && hist.samples === 0 ? <div className="an-empty">{empty}</div>
          : <Chart series={s} height={190} unit={unit} max={max} thresholds={thr} valueFormat={fmt} legend={false} />}
      </div>
      <div className="an-foot">
        {legend?.map(([l, c]) => <span key={l} className="an-key"><i style={{ background: `var(${c})` }} />{l}</span>)}
        <span className="history-status">{err || (hist ? `${hist.samples.toLocaleString()} samples` : "Loading…")}</span>
      </div>
    </>
  );
}

// ── analytics cards ──
function GaugeCard({ table, metric, title, unit, max, now, nowSub, subs, thr, global, color, empty }: {
  table: string; metric: "cpu" | "ram" | "swap" | "temp"; title: string; unit: string; max: number; now: number | null; nowSub?: string;
  subs: [string, string][]; thr: Thr; global: Range; color: string; empty?: string;
}) {
  const c = useCard(table, metric, global);
  const L = now == null ? null : levelOf(metric, now, thr);
  const h = c.hist;
  const at = (p: Peak) => (p ? fmtTs(p.t, isLong(c.range)) : "");
  const delta = h?.first != null && h?.last != null ? h.last - h.first : null;
  return (
    <>
      {c.full && <div className="an-backdrop" onClick={() => c.setFull(false)} />}
      <div className={`dash-card an-card${c.full ? " an-full" : ""}`}>
        <div className="dash-card-header an-head">
          <span className="dash-card-title">{title}</span>
          <Tools range={c.range} setRange={c.setRange} csv={c.csv} full={c.full} setFull={c.setFull} />
        </div>
        <div className="an-body">
          <div className="an-live">
            <div className="an-gauge">
              <Gauge value={now} max={max} color={metric === "temp" ? "g:heat" : color} />
              <div className="an-gauge-center"><div className="an-now">{now == null ? "—" : `${now.toFixed(metric === "temp" ? 0 : 1)}${unit}`}</div>
                <div className="an-now-sub">{nowSub ?? ""}</div></div>
            </div>
            <Pill L={L} />
            <div className="an-subs">{subs.map(([l, v]) => <div key={l}><span>{l}</span><b>{v}</b></div>)}</div>
            <Zones metric={metric} unit={unit === "°C" ? "°" : "%"} thr={thr} />
          </div>
          <div className="an-trend">
            <Stats items={h && h.samples ? [
              { label: "Average", value: `${h.avg?.toFixed(1) ?? "—"}${unit}` },
              { label: "Peak", value: `${h.max?.value.toFixed(1) ?? "—"}${unit}`, sub: at(h.max ?? null), color: h.max ? `var(${levelOf(metric, h.max.value, thr).color})` : undefined },
              { label: "Lowest", value: `${h.min?.value.toFixed(1) ?? "—"}${unit}`, sub: at(h.min ?? null) },
              { label: "Change", value: delta == null ? "—" : `${delta >= 0 ? "+" : ""}${delta.toFixed(1)}${unit}`, sub: "first → last" },
            ] : []} />
            <Trend hist={h} err={c.err} empty={empty ?? "No data in this range."} unit={unit} max={unit === "%" ? 100 : undefined}
                   thr={thr[metric]} s={[series(h, "avg", "Average", color), series(h, "max", "Peak", "--series-8", false, true)]}
                   legend={[["Average", color.replace("g:", "--g-") + (color.startsWith("g:") ? "-a" : "")], ["Peak", "--series-8"]]} />
          </div>
        </div>
      </div>
    </>
  );
}

function DiskCard({ table, disks, live, thr, global }: { table: string; disks: Disk[]; live: Live | null; thr: Thr; global: Range }) {
  const primary = disks.find((d) => d.mountpoint === "/") ?? disks[0];
  const [mount, setMount] = useState<string>("");
  useEffect(() => { if (!mount && primary) setMount(primary.mountpoint); }, [mount, primary]);
  const d = disks.find((x) => x.mountpoint === mount) ?? primary;
  const c = useCard(table, "disk", global, `&mount=${encodeURIComponent(mount || "/")}`);
  const io = useCard(table, "diskio", c.range);
  const L = d?.percent == null ? null : levelOf("disk", d.percent, thr);
  const h = c.hist, ih = io.hist;
  const mbs = (v: number) => `${v.toFixed(2)} MB/s`;
  return (
    <>
      {c.full && <div className="an-backdrop" onClick={() => c.setFull(false)} />}
      <div className={`dash-card an-card an-wide${c.full ? " an-full" : ""}`}>
        <div className="dash-card-header an-head">
          <span className="dash-card-title">Disk Usage</span>
          <Tools range={c.range} setRange={c.setRange} csv={c.csv} full={c.full} setFull={c.setFull} select={
            <select className="an-select" aria-label="Partition" value={mount} onChange={(e) => setMount(e.target.value)}>
              {disks.map((x) => <option key={x.mountpoint} value={x.mountpoint}>{x.mountpoint}</option>)}
            </select>} />
        </div>
        <div className="an-body">
          <div className="an-live">
            <div className="an-gauge">
              <Gauge value={d?.percent ?? null} max={100} color="g:sunset" />
              <div className="an-gauge-center"><div className="an-now">{pct(d?.percent)}</div><div className="an-now-sub">{d?.mountpoint ?? ""}</div></div>
            </div>
            <Pill L={L} />
            <div className="an-subs">{[["Used", gb(d?.used_gb)], ["Free", gb(d?.free_gb)], ["Total", gb(d?.total_gb)]].map(([l, v]) => <div key={l}><span>{l}</span><b>{v}</b></div>)}</div>
            <Zones metric="disk" unit="%" thr={thr} />
          </div>
          <div className="an-trend">
            <Stats items={h && h.samples ? [
              { label: "Average", value: pct(h.avg) }, { label: "Peak", value: pct(h.max?.value) },
              { label: "Lowest", value: pct(h.min?.value) },
              { label: "Growth", value: h.first != null && h.last != null ? `${h.last - h.first >= 0 ? "+" : ""}${(h.last - h.first).toFixed(1)} pts` : "—", sub: "first → last" },
            ] : []} />
            <Trend hist={h} err={c.err} empty="No disk data for this partition in this range." unit="%" max={100} thr={thr.disk}
                   s={[series(h, "avg", "Usage", "g:sunset")]} legend={[["Usage", "--g-sunset-a"]]} />
          </div>
        </div>
        <div className="an-extra">
          <div>
            <div className="an-io-head">
              <span className="an-sub-title">Read / Write speed</span>
              <span className="an-io-now">Now: read <b>{live?.disk_read_mbs == null ? "—" : mbs(live.disk_read_mbs)}</b> · write <b>{live?.disk_write_mbs == null ? "—" : mbs(live.disk_write_mbs)}</b></span>
            </div>
            <Stats items={ih && ih.samples ? [
              { label: "Avg read", value: mbs(ih.a_avg ?? 0) }, { label: "Peak read", value: mbs(ih.a_peak?.value ?? 0) },
              { label: "Avg write", value: mbs(ih.b_avg ?? 0) }, { label: "Peak write", value: mbs(ih.b_peak?.value ?? 0) },
            ] : []} />
            <div className="an-chart an-chart-sm">
              {ih && ih.samples === 0 ? <div className="an-empty">No disk I/O data in this range.</div>
                : <Chart height={150} legend={false} valueFormat={mbs} series={[series(ih, "a", "Read", "g:mint"), series(ih, "b", "Write", "g:sunset")]} />}
            </div>
            <div className="an-foot"><span className="an-key"><i style={{ background: "var(--g-mint)" }} />Read</span><span className="an-key"><i style={{ background: "var(--g-sunset)" }} />Write</span></div>
          </div>
          <div>
            <span className="an-sub-title">Partitions</span>
            <div className="an-part-wrap">
              <table className="an-part-table">
                <thead><tr><th>Mount</th><th>Type</th><th>Total</th><th>Used</th><th>Free</th><th>Usage</th></tr></thead>
                <tbody>{disks.map((x) => {
                  const lv = levelOf("disk", x.percent, thr);
                  return (
                    <tr key={x.mountpoint} onClick={() => setMount(x.mountpoint)} style={{ cursor: "pointer" }}>
                      <td className="mono">{x.mountpoint}</td><td>{x.fstype}</td><td>{gb(x.total_gb)}</td><td>{gb(x.used_gb)}</td><td>{gb(x.free_gb)}</td>
                      <td><div className="an-part-bar"><div><i style={{ width: `${Math.min(x.percent ?? 0, 100)}%`, background: "var(--g-sunset)" }} /></div>
                        <b style={{ color: `var(${lv.color})` }}>{pct(x.percent, 1)}</b></div></td>
                    </tr>);
                })}</tbody>
              </table>
            </div>
          </div>
        </div>
      </div>
    </>
  );
}

function NetCard({ table, live, global }: { table: string; live: Live | null; global: Range }) {
  const c = useCard(table, "net", global);
  const h = c.hist;
  const total = (bytes?: number) => (bytes == null ? "—" : fmtMb(bytes / 1024 / 1024));
  const busy = (live?.net_recv_kbs ?? 0) + (live?.net_sent_kbs ?? 0);
  const L = live?.net_recv_kbs == null ? null : busy > 10240 ? { text: "Busy", color: "--yellow" } : busy > 0 ? { text: "Active", color: "--green" } : { text: "Idle", color: "--text-muted" };
  return (
    <>
      {c.full && <div className="an-backdrop" onClick={() => c.setFull(false)} />}
      <div className={`dash-card an-card an-wide${c.full ? " an-full" : ""}`}>
        <div className="dash-card-header an-head"><span className="dash-card-title">Net Traffic</span>
          <Tools range={c.range} setRange={c.setRange} csv={c.csv} full={c.full} setFull={c.setFull} /></div>
        <div className="an-body">
          <div className="an-live">
            <Pill L={L} />
            <div className="an-net-now"><span className="an-net-arrow down">↓</span><div><div className="an-now">{fmtKbs(live?.net_recv_kbs)}</div><div className="an-now-sub">Download</div></div></div>
            <div className="an-net-now"><span className="an-net-arrow up">↑</span><div><div className="an-now">{fmtKbs(live?.net_sent_kbs)}</div><div className="an-now-sub">Upload</div></div></div>
            <div className="an-subs" style={{ gridTemplateColumns: "repeat(2,minmax(0,1fr))" }}>
              <div><span>Packets ↓/s</span><b>{live?.net_recv_pps?.toFixed(0) ?? "—"}</b></div>
              <div><span>Packets ↑/s</span><b>{live?.net_sent_pps?.toFixed(0) ?? "—"}</b></div>
            </div>
          </div>
          <div className="an-trend">
            <Stats items={h && h.samples ? [
              { label: "Avg download", value: fmtKbs(h.a_avg) }, { label: "Peak download", value: fmtKbs(h.a_peak?.value), sub: h.a_peak ? fmtTs(h.a_peak.t, isLong(c.range)) : "" },
              { label: "Avg upload", value: fmtKbs(h.b_avg) }, { label: "Peak upload", value: fmtKbs(h.b_peak?.value), sub: h.b_peak ? fmtTs(h.b_peak.t, isLong(c.range)) : "" },
              { label: "Received", value: total(h.a_total) }, { label: "Sent", value: total(h.b_total) },
            ] : []} />
            <Trend hist={h} err={c.err} empty="No network data in this range." fmt={fmtKbs}
                   s={[series(h, "a", "Download", "g:ocean"), series(h, "b", "Upload", "g:sunset")]}
                   legend={[["Download", "--g-ocean-a"], ["Upload", "--g-sunset-a"]]} />
          </div>
        </div>
      </div>
    </>
  );
}

function CoresCard({ table, cores, thr, global }: { table: string; cores: number[]; thr: Thr; global: Range }) {
  const [core, setCore] = useState(0);
  const c = useCard(table, "core", global, `&core=${core}`);
  const h = c.hist;
  const avg = cores.length ? cores.reduce((a, b) => a + b, 0) / cores.length : null;
  const hi = cores.length ? cores.indexOf(Math.max(...cores)) : -1;
  const hot = cores.filter((v) => v >= (thr.core?.[1] ?? 80)).length;
  return (
    <>
      {c.full && <div className="an-backdrop" onClick={() => c.setFull(false)} />}
      <div className={`dash-card an-card an-wide an-cores${c.full ? " an-full" : ""}`}>
        <div className="dash-card-header an-head"><span className="dash-card-title">CPU Cores</span>
          <Tools range={c.range} setRange={c.setRange} csv={c.csv} full={c.full} setFull={c.setFull} select={
            <select className="an-select" aria-label="Core" value={core} onChange={(e) => setCore(Number(e.target.value))}>
              {cores.map((_, i) => <option key={i} value={i}>Core {i}</option>)}
            </select>} /></div>
        {cores.length === 0 ? <p style={{ fontSize: 13, color: "var(--text-muted)", margin: 0 }}>Per-core data not reported by this agent yet.</p> : (
          <div className="an-body">
            <div className="an-cores-live">
              <Stats items={[
                { label: "Average", value: pct(avg) }, { label: "Busiest", value: hi >= 0 ? `C${hi} · ${cores[hi].toFixed(0)}%` : "—" },
                { label: `≥ ${thr.core?.[1] ?? 80}%`, value: `${hot} core${hot === 1 ? "" : "s"}`, color: hot ? "var(--red)" : undefined },
              ]} />
              <div className="an-cores-bars">
                <EChart height={170} deps={[cores, thr]} build={() => ({
                  grid: { left: 4, right: 4, top: 8, bottom: 4, containLabel: true },
                  tooltip: { trigger: "axis", backgroundColor: token("--tooltip-bg"), borderWidth: 0, textStyle: { color: token("--tooltip-text") },
                    valueFormatter: (v: number) => `${v.toFixed(1)}%` },
                  xAxis: { type: "category", data: cores.map((_, i) => `C${i}`), axisLabel: { color: token("--chart-text"), fontSize: 10 }, axisTick: { show: false },
                    axisLine: { lineStyle: { color: token("--chart-grid") } } },
                  yAxis: { type: "value", max: 100, axisLabel: { color: token("--chart-text") }, splitLine: { lineStyle: { color: token("--chart-grid") } } },
                  series: [{ type: "bar", barMaxWidth: 26, data: cores.map((v) => ({ value: v, itemStyle: { color: paint("g:ocean", "v"), borderRadius: [4, 4, 0, 0] } })) }],
                })} />
              </div>
              <Zones metric="core" unit="%" thr={thr} />
            </div>
            <div className="an-trend">
              <Stats items={h && h.samples ? [
                { label: `Core ${core} avg`, value: pct(h.avg) }, { label: "Peak", value: pct(h.max?.value) }, { label: "Lowest", value: pct(h.min?.value) },
              ] : []} />
              <Trend hist={h} err={c.err} empty="No per-core data in this range." unit="%" max={100} thr={thr.core}
                     s={[series(h, "avg", `Core ${core}`, "g:ocean"), series(h, "max", "Peak", "--series-8", false, true)]}
                     legend={[[`Core ${core}`, "--g-ocean-a"], ["Peak", "--series-8"]]} />
            </div>
          </div>
        )}
      </div>
    </>
  );
}

// ── other widgets ──
function UptimeCard({ table }: { table: string }) {
  const [hours, setHours] = useState(24);
  const [d, err] = usePoll(() => api<Uptime>(`/servers/${table}/uptime?hours=${hours}`), 60000, [table, hours]);
  const span = d ? d.window_end - d.window_start : 1;
  const multi = hours > 24;
  const outages = d ? d.segments.filter((s) => s.state === "offline").reverse() : [];
  const label = { online: "Online", offline: "Offline", nodata: "No data" };
  return (
    <div className="dash-card" style={{ marginBottom: 14 }}>
      <div className="dash-card-header"><span className="dash-card-title">Online / Offline History</span>
        <div className="history-presets">{[[24, "24h"], [168, "7d"], [720, "30d"]].map(([h, l]) => (
          <button key={l} type="button" className={`hist-preset-btn${hours === h ? " active" : ""}`} onClick={() => setHours(h as number)}>{l}</button>))}</div></div>
      <div className="uptime-stats">
        <div><span className="uptime-stat-lbl">Uptime</span><span className="uptime-stat-val" style={{ color: d?.uptime_pct == null ? undefined : d.uptime_pct >= 99 ? "var(--green)" : d.uptime_pct >= 95 ? "var(--yellow)" : "var(--red)" }}>
          {d?.uptime_pct == null ? "—" : `${d.uptime_pct.toFixed(2)}%`}</span></div>
        <div><span className="uptime-stat-lbl">Outages</span><span className="uptime-stat-val">{d ? `${d.outages}${d.truncated ? "+" : ""}` : "—"}</span></div>
        <div><span className="uptime-stat-lbl">Total downtime</span><span className="uptime-stat-val">{d ? fmtDuration(d.offline_secs) : "—"}</span></div>
        <div><span className="uptime-stat-lbl">Longest outage</span><span className="uptime-stat-val">{d?.outages ? fmtDuration(d.longest_outage_secs) : "—"}</span></div>
      </div>
      <div className="uptime-bar" role="img" aria-label="Online and offline timeline">
        {d?.segments.map((s, i) => (
          <div key={i} className={`uptime-seg ${s.state}`} style={{ left: `${((s.start - d.window_start) / span) * 100}%`, width: `${((s.end - s.start) / span) * 100}%` }}
               title={`${label[s.state]} · ${fmtTs(s.start, true)} → ${fmtTs(s.end, true)} (${fmtDuration(s.end - s.start)})`} />
        ))}
      </div>
      <div className="uptime-axis"><span>{d ? fmtTs(d.window_start, multi) : ""}</span><span>{d ? fmtTs(d.window_start + span / 2, multi) : ""}</span><span>Now</span></div>
      <div className="uptime-legend">
        <span><i style={{ background: "var(--green)" }} />Online</span><span><i style={{ background: "var(--red)" }} />Offline</span>
        <span><i style={{ background: "var(--chart-track)" }} />No data</span>
        <span className="history-status">{err || [d && d.nodata_secs > 0 ? `${fmtDuration(d.nodata_secs)} before retained data` : "", d?.truncated ? `showing first ${d.outages} outages only` : ""].filter(Boolean).join(" · ")}</span>
      </div>
      <div className="uptime-outage-list">
        {d && (outages.length ? outages.map((s, i) => (
          <div key={i} className="uptime-outage-row"><span>{fmtTs(s.start, true)} → {d.window_end - s.end < 1 ? <strong>still offline</strong> : fmtTs(s.end, true)}</span>
            <span className="dur">{fmtDuration(s.end - s.start)}</span></div>
        )) : <p style={{ fontSize: 13, color: "var(--text-muted)", marginTop: 4 }}>No outages in this period (gaps over {d.threshold_secs}s between reports count as offline).</p>)}
      </div>
    </div>
  );
}

const PROC_COLORS: Record<string, string> = { running: "--g-ocean-a", sleeping: "--g-sunset-a", idle: "--g-violet-a", "disk-sleep": "--g-mint-a", stopped: "--g-pink-a" };

function Pm2Card({ pm2 }: { pm2: Pm2[] }) {
  const groups = useMemo(() => {
    const g: Record<string, Pm2[]> = {};
    pm2.forEach((p) => { (g[p.user || "pm2"] ??= []).push(p); });
    return Object.entries(g).sort(([a], [b]) => a.localeCompare(b));
  }, [pm2]);
  const online = pm2.filter((p) => p.status === "online").length;
  return (
    <div className="dash-card" style={{ marginBottom: 14 }}>
      <div className="dash-card-header"><span className="dash-card-title">PM2 Processes</span>
        {pm2.length > 0 && <span className="pm2-sum" style={{ color: online === pm2.length ? "var(--green)" : "var(--red)" }}>{online} / {pm2.length} online</span>}</div>
      {pm2.length === 0 ? (
        <p className="pm2-empty">No PM2 data from this server. The agent needs to send <span className="mono">pm2_processes</span> (e.g. the output of <span className="mono">pm2 jlist</span>) with each metrics report.</p>
      ) : (
        <div className={`pm2-groups${groups.length === 1 ? " single" : ""}`}>
          {groups.map(([u, list]) => {
            const up = list.filter((p) => p.status === "online").length;
            return (
              <div key={u} className="pm2-group">
                <div className="pm2-group-head"><span className="pm2-group-user">{u}</span>
                  <span className="pm2-group-count" style={{ color: up === list.length ? "var(--green)" : "var(--red)" }}>{up} / {list.length} online</span></div>
                <div className="pm2-group-scroll"><table className="pm2-table">
                  <thead><tr><th className="pm2-sno">S.No</th><th>App</th><th>Status</th><th>CPU</th><th>Memory</th><th>Restarts</th><th>Uptime</th></tr></thead>
                  <tbody>{list.map((p, i) => (
                    <tr key={`${p.id}-${p.name}`}>
                      <td className="num pm2-sno">{i + 1}</td>
                      <td><span className="pm2-name" title={p.mode ? `Mode: ${p.mode}${p.instances && p.instances > 1 ? ` ×${p.instances}` : ""}` : undefined}>{p.name}</span>{p.id != null && <span className="pm2-id">#{p.id}</span>}</td>
                      <td><span className={`pm2-st ${p.status.replace(/[^a-z_-]/gi, "")}`}>{p.status}</span></td>
                      <td className="num">{p.cpu == null ? "—" : `${p.cpu.toFixed(1)}%`}</td>
                      <td className="num">{fmtMb(p.memory_mb)}</td>
                      <td className="num"><span className={`pm2-restarts${p.restarts >= 10 ? " many" : ""}`}>{p.restarts || 0}</span></td>
                      <td className="num">{p.uptime_secs == null ? "—" : fmtDuration(p.uptime_secs)}</td>
                    </tr>))}</tbody>
                </table></div>
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}

/** Engines this GPU reports (3D, Copy, Video Decode / Encode, Compute ...): they differ by vendor, model and OS. */
function gpuEngines(g: Gpu): [string, number][] {
  const e = g.engines;
  if (e && typeof e === "object") return Object.entries(e).filter((x): x is [string, number] => typeof x[1] === "number");
  if (g.compute_percent != null)                                        // older Linux agents: intel_gpu_top fields
    return ([["3D", g.render_3d_percent], ["Video", g.video_percent], ["Compute", g.compute_percent]] as [string, unknown][])
      .filter(([, v]) => v != null).map(([k, v]) => [k, Number(v)]);
  return [];
}

const ENGINE_COLORS = ["g:violet", "g:ocean", "g:sunset", "g:mint", "g:pink", "--series-5", "--yellow", "--red"];

function GpuSection({ table, gpus }: { table: string; gpus: Gpu[] }) {
  const [minutes, setMinutes] = useState(60);
  const [view, setView] = useState<Record<number, "load" | "engines">>({});
  const [h] = usePoll(() => api<GpuHist>(`/servers/${table}/gpu-history?minutes=${minutes}`), 60000, [table, minutes]);
  if (!gpus.length) return (
    <div className="gpu-unavail"><div className="gpu-unavail-icon"><Icon name="gpu" size={22} /></div>
      <div className="gpu-unavail-text"><strong>No GPU reported</strong>The agent finds NVIDIA, AMD and Intel GPUs on Linux and Windows by itself. If this machine has one, update the agent to the latest version.</div></div>
  );
  const n = (v: unknown) => Number(v ?? 0) || 0;
  const has = (v: unknown) => v != null && v !== "" && !(typeof v === "number" && Number.isNaN(v));
  return (
    <>
      <div className="gpu-overview-header">
        <div><div className="gpu-overview-title">GPU</div><div className="gpu-overview-sub">Load, engines (3D, video encode / decode, copy, compute …), memory, clocks and power, as each GPU reports them</div></div>
        <select className="gpu-range-select" value={minutes} onChange={(e) => setMinutes(Number(e.target.value))}>
          <option value={15}>Last 15 minutes</option><option value={60}>Last 60 minutes</option><option value={360}>Last 6 hours</option><option value={1440}>Last 24 hours</option>
        </select>
      </div>
      {gpus.map((g, gi) => {
        const type = String(g.type ?? "unknown").toLowerCase();
        const accent = type === "intel" ? "--g-ocean-b" : type === "amd" ? "--g-sunset-b" : type === "nvidia" ? "--g-mint-b" : "--g-violet-b";
        const ring = type === "intel" ? "g:ocean" : type === "amd" ? "g:sunset" : type === "nvidia" ? "g:mint" : "g:violet";
        const load = n(g.load_percent ?? g.gpu_percent);
        const rawTemp = g.temperature ?? g.temp_c;
        const temp = rawTemp == null || Number(rawTemp) <= 0 ? null : Number(rawTemp);
        const freq = g.freq_mhz ?? g.freq_actual_mhz ?? null;
        const vu = n(g.memory_used_mb ?? g.mem_used_mb), vt = n(g.memory_total_mb ?? g.mem_total_mb);
        const su = n(g.shared_used_mb), st = n(g.shared_total_mb);
        const engines = gpuEngines(g);
        const power = g.power_w ?? g.power_gpu_w ?? null;
        // Details differ by vendor; show whichever this GPU sends.
        const details: [string, string][] = ([
          ["Temperature", temp == null ? null : `${temp.toFixed(0)}°C`],
          ["Hotspot", has(g.junction_temp_c) ? `${n(g.junction_temp_c).toFixed(0)}°C` : null],
          ["Memory temp", has(g.mem_temp_c) ? `${n(g.mem_temp_c).toFixed(0)}°C` : null],
          ["Power", has(power) ? `${n(power).toFixed(1)} W${has(g.power_limit_w) ? ` / ${n(g.power_limit_w).toFixed(0)} W` : ""}` : null],
          ["Package power", has(g.power_package_w) && n(g.power_package_w) > 0 ? `${n(g.power_package_w).toFixed(1)} W` : null],
          ["Clock", has(freq) && n(freq) > 0 ? `${n(freq).toFixed(0)} MHz` : null],
          ["Memory clock", has(g.mem_clock_mhz) && n(g.mem_clock_mhz) > 0 ? `${n(g.mem_clock_mhz).toFixed(0)} MHz` : null],
          ["Video clock", has(g.video_clock_mhz) && n(g.video_clock_mhz) > 0 ? `${n(g.video_clock_mhz).toFixed(0)} MHz` : null],
          ["Fan", has(g.fan_percent) ? `${n(g.fan_percent).toFixed(0)}%` : has(g.fan_rpm) ? `${n(g.fan_rpm).toFixed(0)} RPM` : null],
          ["Performance state", has(g.pstate) ? String(g.pstate) : null],
          ["Encoder sessions", has(g.encoder_sessions) ? String(g.encoder_sessions) : null],
          ["Idle (RC6)", has(g.rc6_idle_percent) ? `${n(g.rc6_idle_percent).toFixed(0)}%` : null],
          ["PCIe ↑ / ↓", has(g.pcie_tx_kbs) ? `${fmtKbs(n(g.pcie_tx_kbs))} / ${fmtKbs(n(g.pcie_rx_kbs))}` : null],
        ] as [string, string | null][]).filter((x): x is [string, string] => x[1] != null);
        const gh = h?.gpus[gi];
        const labels = (h?.labels ?? []).map((x) => Date.parse(x));
        const engHist = Object.entries(gh?.engines ?? {});
        const mode = view[gi] ?? "load";
        const s: Series[] = !gh ? [] : mode === "engines"
          ? engHist.slice(0, 8).map(([name, vals], i) => ({ name, color: ENGINE_COLORS[i % ENGINE_COLORS.length], data: labels.map((t, k) => [t, vals[k]] as [number, number | null]) }))
          : [{ name: "Load", color: ring, area: true, data: labels.map((t, i) => [t, gh.load[i]]) },
            ...(gh.vram_pct ? [{ name: "VRAM", color: "--series-5", dashed: true, data: labels.map((t, i) => [t, gh.vram_pct![i]] as [number, number | null]) }] : [])];
        return (
          <div key={gi} className="gpu-card">
            <div className="gpu-card-left">
              <div className="gpu-card-badge-row">
                <span className="gpu-vendor-badge" style={{ background: `color-mix(in srgb,var(${accent}) 16%,transparent)`, color: `var(${accent})` }}>{type[0]?.toUpperCase()}</span>
                <span className="gpu-card-title-txt">{type === "gpu" || type === "unknown" ? "GPU" : type.toUpperCase()} · GPU {gi + 1}</span>
              </div>
              <div className="gpu-card-name" title={String(g.name ?? "")}>{String(g.name ?? `GPU ${gi + 1}`).split("\n")[0]}</div>
              <div className="gpu-ring-wrap"><Ring value={load} color={ring} size={140} />
                <div className="gpu-ring-val"><span className="num">{load.toFixed(0)}%</span><span className="lbl">GPU load</span></div></div>
              {vt > 0 && (
                <div className="gpu-side-metric">
                  <div className="gpu-side-metric-row"><span>{st > 0 ? "Dedicated memory" : "GPU memory"}</span><b>{((vu / vt) * 100).toFixed(0)}%</b></div>
                  <div className="gpu-side-bar"><div className="gpu-side-bar-fill" style={{ width: `${Math.min((vu / vt) * 100, 100)}%`, background: `var(${accent.replace("-b", "")})` }} /></div>
                  <div className="gpu-side-sub">{fmtMb(vu)} / {fmtMb(vt)}</div>
                </div>)}
              {st > 0 && (
                <div className="gpu-side-metric">
                  <div className="gpu-side-metric-row"><span>Shared memory</span><b>{((su / st) * 100).toFixed(0)}%</b></div>
                  <div className="gpu-side-bar"><div className="gpu-side-bar-fill" style={{ width: `${Math.min((su / st) * 100, 100)}%`, background: "var(--g-violet)" }} /></div>
                  <div className="gpu-side-sub">{fmtMb(su)} / {fmtMb(st)}</div>
                </div>)}
              {details.length > 0 && <dl className="gpu-details">{details.map(([k, v]) => <div key={k}><dt>{k}</dt><dd>{v}</dd></div>)}</dl>}
            </div>
            <div style={{ minWidth: 0 }}>
              <div className="gpu-stats-row">
                {([["Average load", `${gh?.stats.avg ?? 0}%`], ["Lowest", `${gh?.stats.min ?? 0}%`], ["Peak", `${gh?.stats.max ?? 0}%`],
                   ["Time > 50%", gh?.stats.time_above_50 ?? "0m 0s"], ["Time > 80%", gh?.stats.time_above_80 ?? "0m 0s"]] as const).map(([l, v]) => (
                  <div key={l} className="gpu-stat-pill"><div className="gpu-stat-pill-lbl">{l}</div><div className="gpu-stat-pill-val">{v}</div></div>
                ))}
              </div>
              {engines.length > 0 && (
                <div className="gpu-engines">
                  <div className="gpu-engines-title">Engines <span>right now</span></div>
                  <div className="gpu-engines-grid">
                    {engines.map(([name, v]) => (
                      <div key={name} className="gpu-engine" title={`${name}: ${v.toFixed(1)}%`}>
                        <div className="gpu-engine-row"><span>{name}</span><b>{v.toFixed(0)}%</b></div>
                        <div className="gpu-side-bar"><div className="gpu-side-bar-fill" style={{ width: `${Math.min(v, 100)}%`, background: v >= 80 ? "var(--red)" : v >= 50 ? "var(--yellow)" : `var(${accent.replace("-b", "")})` }} /></div>
                      </div>))}
                  </div>
                </div>)}
              <div className="gpu-chart-head">
                <div className="dash-card-title">{mode === "engines" ? "Engine load (%)" : "GPU load (%)"}</div>
                {engHist.length > 0 && (
                  <div className="an-range" role="group" aria-label="Graph">
                    <button type="button" className={`an-range-btn${mode === "load" ? " active" : ""}`} onClick={() => setView({ ...view, [gi]: "load" })}>Load</button>
                    <button type="button" className={`an-range-btn${mode === "engines" ? " active" : ""}`} onClick={() => setView({ ...view, [gi]: "engines" })}>Engines</button>
                  </div>)}
              </div>
              <div style={{ height: 220, position: "relative" }}>
                {s.length && labels.length ? <Chart series={s} height={220} unit="%" max={100} legend={mode === "engines" || !!gh?.vram_pct} />
                  : <div className="an-empty">No GPU history in this range.</div>}
              </div>
            </div>
          </div>
        );
      })}
    </>
  );
}

function AlertHistory({ table }: { table: string }) {
  const [offset, setOffset] = useState(0);
  const limit = 10;
  const [d] = usePoll(() => api<{ total: number; alerts: AlertRow[] }>(`/servers/${table}/alerts?offset=${offset}&limit=${limit}`), 60000, [table, offset]);
  return (
    <div className="info-card">
      <div className="card-section-title" style={{ display: "flex", alignItems: "center", justifyContent: "space-between" }}>
        <span>Alert History</span>
        <span style={{ fontSize: 11, color: "var(--text-muted)", fontWeight: 400 }}>{d && d.total ? `${offset + 1}–${Math.min(offset + limit, d.total)} of ${d.total}` : ""}</span>
      </div>
      {d?.alerts.length ? d.alerts.map((a, i) => (
        <div key={i} className="proc-row">
          <div style={{ display: "flex", alignItems: "center", gap: 8 }}><span className="badge badge-warning">{a.alert_type}</span><span style={{ fontSize: 12 }}>{a.subject}</span></div>
          <span style={{ fontSize: 11, color: "var(--text-muted)" }}>{a.sent_at ? new Date(a.sent_at).toLocaleString([], { month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit" }) : "—"}</span>
        </div>
      )) : <p style={{ fontSize: 13, color: "var(--text-muted)" }}>{d ? "No alerts for this machine." : "Loading…"}</p>}
      {d && d.total > limit && (
        <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", marginTop: 12, paddingTop: 12, borderTop: "1px solid var(--border)" }}>
          <button type="button" className="btn btn-ghost btn-sm" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - limit))}>← Prev</button>
          <button type="button" className="btn btn-ghost btn-sm" disabled={offset + limit >= d.total} onClick={() => setOffset(offset + limit)}>Next →</button>
        </div>
      )}
    </div>
  );
}

// ── page ──
export default function ServerDetail() {
  const { table = "" } = useParams();
  const navigate = useNavigate();
  const [info, setInfo] = useState<Info | null>(null);
  const [fatal, setFatal] = useState<{ status: number; msg: string } | null>(null);
  const [live, liveErr] = usePoll(() => api<Live>(`/servers/${table}/live`), 3000, [table]);
  const [global, setGlobal] = useState<Range>({ hours: 1 });
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  // Stat-card trends and the temperature sparkline: always the last hour.
  const [cpuH] = usePoll(() => api<Hist>(`/servers/${table}/metric-history?metric=cpu&hours=1`), 60000, [table]);
  const [ramH] = usePoll(() => api<Hist>(`/servers/${table}/metric-history?metric=ram&hours=1`), 60000, [table]);
  const [tempH] = usePoll(() => api<Hist>(`/servers/${table}/metric-history?metric=temp&hours=1`), 60000, [table]);
  const [recent] = usePoll(() => api<{ alerts: AlertRow[] }>(`/servers/${table}/alerts?limit=5`), 60000, [table]);

  const loadInfo = useCallback(() => api<Info>(`/servers/${table}`).then(setInfo)
    .catch((e) => setFatal({ status: e instanceof ApiError ? e.status : 0, msg: e.message })), [table]);
  useEffect(() => { setInfo(null); setFatal(null); loadInfo(); }, [loadInfo]);

  async function toggleAlerts() {
    if (!info) return;
    try {
      const r = await api<{ alerts_enabled: boolean }>(`/servers/${table}/toggle-alerts`, { method: "POST" });
      setInfo({ ...info, server: { ...info.server, alerts_enabled: r.alerts_enabled } });
    } catch (e) { alert(`Could not change alert setting: ${e instanceof Error ? e.message : e}`); }
  }

  if (fatal) return (
    <div className="panel"><div className="empty-chart">
      <b>{fatal.status === 403 ? "No access" : fatal.status === 404 ? "Server not found" : "Could not load server"}</b>{fatal.msg}
      <Link to="/servers" className="btn btn-ghost btn-sm" style={{ marginTop: 10 }}>Back to servers</Link>
    </div></div>
  );
  if (!info) return <div className="text-muted">Loading…</div>;

  const s = info.server, thr = info.thresholds;
  const status = live?.status ?? s.status;
  const online = status === "online";
  const disks = (live?.disks ?? []).filter((d) => d.fstype !== "squashfs");
  const primary = disks.find((d) => d.mountpoint === "/") ?? disks[0];
  const cores = live?.cpu_per_core ?? [];
  const procs = (live?.processes ?? []).filter((p) => p.pid !== 0 && p.name !== "System Idle Process");
  const trend = (h: Hist | null, now: number | null | undefined) => (h?.avg != null && now != null ? now - h.avg : null);
  const tCpu = trend(cpuH, live?.cpu_percent), tRam = trend(ramH, live?.ram_percent);
  const tempL = live?.cpu_temp ? levelOf("temp", live.cpu_temp, thr) : null;
  const procCounts = procs.reduce<Record<string, number>>((a, p) => { const k = (p.status || "unknown").toLowerCase(); a[k] = (a[k] ?? 0) + 1; return a; }, {});
  const busiest = cores.length ? cores.indexOf(Math.max(...cores)) : -1;
  const custom = !("hours" in global);

  return (
    <div className="sdl">
      {!online && (
        <div style={{ background: "color-mix(in srgb,var(--red) 12%,transparent)", border: "1px solid color-mix(in srgb,var(--red) 35%,transparent)",
          borderRadius: 12, padding: "12px 16px", marginBottom: 16, display: "flex", alignItems: "center", gap: 10, fontSize: 13 }}>
          <span>This machine is <strong>offline</strong>. Charts and metrics below show the <strong>last recorded data only</strong> and are not live.</span>
        </div>
      )}

      {/* Header */}
      <div className="server-header">
        <div className="server-title">
          <Link to="/servers" className="btn btn-ghost btn-sm" aria-label="Back to servers">← Servers</Link>
          <span className={`srv-hero-ico${online ? "" : " off"}`}><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2"><rect x="2" y="2" width="20" height="8" rx="2" /><rect x="2" y="14" width="20" height="8" rx="2" /><line x1="6" y1="6" x2="6.01" y2="6" /><line x1="6" y1="18" x2="6.01" y2="18" /></svg></span>
          <div style={{ minWidth: 0 }}>
            <div style={{ display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap" }}>
              <span className="srv-hero-name">{s.system_name}</span>
              <span className={`st-pill ${online ? "online" : "offline"}`}>{status}</span>
            </div>
            <div className="server-meta">
              <span className="meta-chip"><b>{s.location}</b></span>
              {s.organization && <span className="meta-chip">{s.organization}</span>}
              {s.department && <span className="meta-chip">{s.department}</span>}
              {s.os_type && <span className="meta-chip">{s.os_type}</span>}
              {s.hostname && <span className="meta-chip mono">{s.hostname}</span>}
              <span className="meta-chip">Last seen <b className="mono">{fmtAgo(live?.last_seen ?? s.last_seen)}</b></span>
            </div>
          </div>
        </div>
        <div className="hero-actions">
          {info.can_manage && (
            <label className="hero-chip" style={{ cursor: "pointer", userSelect: "none", margin: 0 }} onClick={toggleAlerts}>
              <span>{s.alerts_enabled ? "Alerts on" : "Alerts muted"}</span>
              <span role="switch" aria-checked={s.alerts_enabled} style={{ position: "relative", width: 36, height: 20, borderRadius: 10, display: "inline-block",
                background: s.alerts_enabled ? "var(--accent)" : "var(--chart-track)", transition: "background .2s" }}>
                <span style={{ position: "absolute", top: 2, left: s.alerts_enabled ? 18 : 2, width: 16, height: 16, borderRadius: "50%", transition: "left .2s",
                  background: s.alerts_enabled ? "var(--on-accent)" : "var(--text-muted)" }} />
              </span>
            </label>
          )}
          <span className="hero-chip"><span className="pulse" /> Live · updates every 3s</span>
          {info.can_manage && <ServerManage server={{ ...s, status }}
            onChanged={(x) => setInfo({ ...info, server: { ...info.server, system_name: x.system_name, location: x.location,
              organization: x.organization ?? "", department: x.department ?? "" } })}
            onDeleted={() => navigate("/servers", { replace: true })} />}
        </div>
      </div>
      {liveErr && <div className="flash-messages"><div className="flash danger">Live data: {liveErr}</div></div>}

      {/* Machine Info */}
      <div className="info-card" style={{ marginBottom: 14 }}>
        <div className="card-section-title">Machine Info</div>
        <div className="info-grid">
          {([["System Name", s.system_name], ["Location", s.location], ["Hostname", s.hostname ?? "—"], ["Public IP", s.public_ip ?? "—"],
             ["OS Type", s.os_type ?? "—"], ["OS Version", s.os_version ?? "—"], ["Table", s.table_name],
             ["Registered", s.registered_at ? new Date(s.registered_at).toLocaleDateString() : "—"],
             ...(live?.system?.kernel ? [["Kernel", live.system.kernel]] : [])] as [string, string][]).map(([l, v]) => (
            <div key={l} className="info-item"><div className="lbl">{l}</div><div className="val" style={l === "Table" ? { color: "var(--text-muted)", fontSize: 11 } : undefined}>{v}</div></div>
          ))}
        </div>
      </div>

      {/* Stat cards */}
      <div className="stat-cards-row">
        <div className="stat-card" style={{ ["--kpi-g" as string]: "var(--g-ocean)" }}>
          <div className="stat-card-top"><span className="stat-icon" style={{ background: "var(--g-ocean)" }}><Icon name="cpu" /></span><span className="stat-label">CPU Usage</span></div>
          <div className="stat-card-val"><span>{pct(live?.cpu_percent)}</span>{tCpu != null && <span className="stat-trend" title="vs. the last hour's average">{tCpu >= 0 ? "+" : ""}{tCpu.toFixed(1)}%</span>}</div>
          <div className="stat-progress"><div className="stat-progress-fill cyan" style={{ width: `${live?.cpu_percent ?? 0}%` }} /></div>
          <div className="stat-sub">{live?.cpu_freq_mhz ? `${live.cpu_freq_mhz.toFixed(0)} MHz` : "—"}</div>
        </div>
        <div className="stat-card" style={{ ["--kpi-g" as string]: "var(--g-violet)" }}>
          <div className="stat-card-top"><span className="stat-icon" style={{ background: "var(--g-violet)" }}><Icon name="memory" /></span><span className="stat-label">RAM Usage</span></div>
          <div className="stat-card-val"><span>{pct(live?.ram_percent)}</span>{tRam != null && <span className="stat-trend" title="vs. the last hour's average">{tRam >= 0 ? "+" : ""}{tRam.toFixed(1)}%</span>}</div>
          <div className="stat-progress"><div className="stat-progress-fill purple" style={{ width: `${live?.ram_percent ?? 0}%` }} /></div>
          <div className="stat-sub">{live?.ram_used_gb?.toFixed(1) ?? 0} / {live?.ram_total_gb?.toFixed(1) ?? 0} GB</div>
        </div>
        {!!live?.swap_total_gb && (
          <div className="stat-card" style={{ ["--kpi-g" as string]: "var(--g-mint)" }}>
            <div className="stat-card-top"><span className="stat-icon" style={{ background: "var(--g-mint)" }}><Icon name="swap" /></span><span className="stat-label">Swap Usage</span></div>
            <div className="stat-card-val"><span>{pct(live.swap_percent)}</span></div>
            <div className="stat-progress"><div className="stat-progress-fill" style={{ width: `${live.swap_percent ?? 0}%`, background: "var(--g-mint)" }} /></div>
            <div className="stat-sub">{(live.swap_used_gb ?? 0).toFixed(1)} / {(live.swap_total_gb ?? 0).toFixed(1)} GB</div>
          </div>
        )}
        <div className="stat-card" style={{ ["--kpi-g" as string]: "var(--g-sunset)" }}>
          <div className="stat-card-top"><span className="stat-icon" style={{ background: "var(--g-sunset)" }}><Icon name="thermo" /></span><span className="stat-label">CPU Temperature</span></div>
          <div className="stat-card-val"><span>{live?.cpu_temp ? `${live.cpu_temp.toFixed(0)}°C` : "—"}</span></div>
          <div className="stat-card-row">
            <span className="stat-status-ok" style={tempL ? { color: `var(${tempL.color})` } : undefined}>{tempL?.text ?? "No sensor"}</span>
            <div style={{ width: 70, height: 24 }}>{tempH && tempH.samples > 0 && (
              <EChart height={24} deps={[tempH]} build={() => ({ grid: { left: 0, right: 0, top: 2, bottom: 2 }, xAxis: { type: "category", show: false },
                yAxis: { type: "value", show: false, scale: true },
                series: [{ type: "line", showSymbol: false, smooth: true, data: tempH.points.map((p) => p.avg), lineStyle: { width: 1.5, color: token("--g-sunset-a") } }] })} />)}
            </div>
          </div>
        </div>
        <div className="stat-card" style={{ ["--kpi-g" as string]: "var(--g-mint)" }}>
          <div className="stat-card-top"><span className="stat-icon" style={{ background: "var(--g-mint)" }}><Icon name="clock" /></span><span className="stat-label">Uptime</span></div>
          <div className="stat-card-val"><span style={{ fontSize: 19 }}>{live?.uptime_seconds ? fmtDuration(live.uptime_seconds) : "—"}</span></div>
          <div className="stat-status-ok" style={{ color: online ? undefined : "var(--red)" }}>{online ? "ONLINE" : "offline"}</div>
        </div>
      </div>

      <UptimeCard table={table} />

      {/* System Performance Analytics */}
      <div className="an-section-head">
        <div>
          <h2 className="an-title">System Performance Analytics</h2>
          <span className="an-subtitle">{custom ? `Showing ${new Date((global as { start: string }).start).toLocaleString()} → ${new Date((global as { end: string }).end).toLocaleString()}` : "Gauges update live · trends refresh automatically"}</span>
        </div>
        <div className="an-global">
          <span className="an-global-lbl">All charts</span>
          <div className="an-range" role="group" aria-label="Time range for all charts">
            {RANGES.map(([h, l]) => (
              <button key={h} type="button" className={`an-range-btn${"hours" in global && global.hours === h ? " active" : ""}`} onClick={() => setGlobal({ hours: h })}>{l}</button>
            ))}
          </div>
          <div className="an-custom">
            <input type="datetime-local" aria-label="From" value={from} onChange={(e) => setFrom(e.target.value)} />
            <span>→</span>
            <input type="datetime-local" aria-label="To" value={to} onChange={(e) => setTo(e.target.value)} />
            <button type="button" className="btn btn-primary btn-sm" disabled={!from || !to}
                    onClick={() => setGlobal({ start: new Date(from).toISOString(), end: new Date(to).toISOString() })}>View range</button>
            {custom && <button type="button" className="btn btn-ghost btn-sm" onClick={() => setGlobal({ hours: 1 })}>← Back to live</button>}
          </div>
        </div>
      </div>

      <div className="an-grid" key={rangeKey(global)}>
        <GaugeCard table={table} metric="cpu" title="CPU Usage" unit="%" max={100} now={live?.cpu_percent ?? null} thr={thr} global={global} color="g:ocean"
                   nowSub={live?.cpu_freq_mhz ? `${(live.cpu_freq_mhz / 1000).toFixed(2)} GHz` : ""}
                   subs={[["Frequency", live?.cpu_freq_mhz ? `${live.cpu_freq_mhz.toFixed(0)} MHz` : "—"], ["Logical CPUs", String(cores.length || "—")],
                          ["Busiest core", busiest >= 0 ? `C${busiest} · ${cores[busiest].toFixed(0)}%` : "—"]]} />
        <GaugeCard table={table} metric="ram" title="RAM Usage" unit="%" max={100} now={live?.ram_percent ?? null} thr={thr} global={global} color="g:violet"
                   nowSub={live?.ram_total_gb ? `of ${live.ram_total_gb.toFixed(1)} GB` : ""}
                   subs={[["Used", gb(live?.ram_used_gb)], ["Free", live?.ram_total_gb != null && live.ram_used_gb != null ? gb(live.ram_total_gb - live.ram_used_gb) : "—"], ["Total", gb(live?.ram_total_gb)]]} />
        <GaugeCard table={table} metric="swap" title="Swap Usage" unit="%" max={100} now={live?.swap_total_gb ? live.swap_percent : null} thr={thr} global={global} color="g:mint"
                   nowSub={live?.swap_total_gb ? `of ${live.swap_total_gb.toFixed(1)} GB` : "no swap"}
                   subs={[["Used", gb(live?.swap_used_gb)], ["Free", live?.swap_total_gb != null && live.swap_used_gb != null ? gb(live.swap_total_gb - live.swap_used_gb) : "—"], ["Total", gb(live?.swap_total_gb)]]} />
        <GaugeCard table={table} metric="temp" title="CPU Temperature" unit="°C" max={110} now={live?.cpu_temp || null} thr={thr} global={global} color="g:sunset"
                   empty="No temperature readings in this range."
                   subs={[["Warning at", `${thr.temp?.[0] ?? "—"}°C`], ["Critical at", `${thr.temp?.[1] ?? "—"}°C`],
                          ["Headroom", live?.cpu_temp && thr.temp?.[1] != null ? (thr.temp[1] - live.cpu_temp > 0 ? `${(thr.temp[1] - live.cpu_temp).toFixed(0)}°C` : "none") : "—"]]} />
        <DiskCard table={table} disks={disks} live={live} thr={thr} global={global} />
        <NetCard table={table} live={live} global={global} />
        <CoresCard table={table} cores={cores} thr={thr} global={global} />
      </div>

      <DiskForecastCard table={table} />

      {/* System overview / Recent alerts / Process status */}
      <div className="dash-grid-3">
        <div className="dash-card">
          <div className="dash-card-header"><span className="dash-card-title">System Overview</span></div>
          <div className="rings-row">
            {([["CPU", live?.cpu_percent, "g:ocean"], ["RAM", live?.ram_percent, "g:violet"], ["Swap", live?.swap_total_gb ? live.swap_percent : 0, "g:mint"],
               ...(primary ? [[`Disk ${primary.mountpoint}`, primary.percent, "g:sunset"]] : [])] as [string, number | null | undefined, string][]).map(([l, v, c]) => (
              <div key={l} className="ring-item">
                <div style={{ height: 84, width: 84, position: "relative" }}><Ring value={v ?? 0} color={c} /><div className="ring-val">{(v ?? 0).toFixed(0)}%</div></div>
                <div className="ring-lbl"><i className="key" style={{ background: `var(--g-${c.slice(2)})` }} />{l}</div>
              </div>
            ))}
          </div>
        </div>
        <div className="dash-card">
          <div className="dash-card-header"><span className="dash-card-title">Recent Alerts</span></div>
          <div className="alerts-list">
            {recent?.alerts.length ? recent.alerts.map((a, i) => (
              <div key={i} className="alert-row">
                <div className="alert-row-left"><span className={a.success ? "alert-ok" : "alert-warn"}>{a.success ? "✅" : "⚠️"}</span><span className="alert-text">{a.subject}</span></div>
                <span className="alert-time">{a.sent_at ? new Date(a.sent_at).toLocaleString([], { month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit" }) : "—"}</span>
              </div>
            )) : <p style={{ fontSize: 13, color: "var(--text-muted)" }}>No alerts for this machine.</p>}
          </div>
        </div>
        <div className="dash-card">
          <div className="dash-card-header"><span className="dash-card-title">Process Status</span><span className="dash-card-sub-note">(sampled top processes only)</span></div>
          <div className="donut-row">
            <div style={{ height: 120, width: 120, position: "relative", flexShrink: 0 }}>
              <EChart height={120} deps={[procCounts]} build={() => ({ series: [{ type: "pie", radius: ["66%", "92%"], silent: true, label: { show: false },
                data: Object.entries(procCounts).map(([k, v]) => ({ value: v, itemStyle: { color: PROC_COLORS[k] ? paint(PROC_COLORS[k].replace(/^--g-(\w+)-a$/, "g:$1")) : token("--text-muted") } })) }] })} />
              <div className="donut-center">{procs.length}</div>
            </div>
            <div className="donut-legend">
              {Object.keys(procCounts).length ? Object.entries(procCounts).map(([k, v]) => (
                <div key={k} className="donut-legend-item"><span className="dot" style={{ background: `var(${PROC_COLORS[k] ?? "--text-muted"})` }} />{k[0].toUpperCase() + k.slice(1)} <b>{v}</b></div>
              )) : <span className="text-muted" style={{ fontSize: 12 }}>No process data.</span>}
            </div>
          </div>
        </div>
      </div>

      {/* Top processes (detail list) */}
      {procs.length > 0 && (
        <div className="dash-card" style={{ marginBottom: 14 }}>
          <div className="dash-card-header"><span className="dash-card-title">Top Processes</span><span className="dash-card-sub-note">by CPU</span></div>
          {[...procs].sort((a, b) => (b.cpu_percent ?? 0) - (a.cpu_percent ?? 0)).slice(0, 10).map((p) => (
            <div key={p.pid} className="proc-row">
              <div style={{ display: "flex", alignItems: "center", gap: 8, minWidth: 0 }}><span className="mono" style={{ fontSize: 12 }}>{p.name}</span><span style={{ fontSize: 11, color: "var(--text-muted)" }}>#{p.pid} · {p.status}</span></div>
              <span style={{ fontSize: 12, fontVariantNumeric: "tabular-nums" }}>CPU <b>{pct(p.cpu_percent)}</b> · MEM <b>{pct(p.mem_percent)}</b></span>
            </div>
          ))}
        </div>
      )}

      <SystemDetails sys={live?.system ?? null} cores={live?.cpu_per_core?.length ?? 0} ramUsed={live?.ram_used_gb ?? null} />
      <DockerCard docker={live?.docker ?? null} at={live?.apps_at ?? null} />
      <ServicesCard svc={live?.services ?? null} at={live?.apps_at ?? null} />
      <RecentLogsCard table={table} />

      <Pm2Card pm2={live?.pm2 ?? []} />
      <GpuSection table={table} gpus={live?.gpus ?? []} />
      <AlertHistory table={table} />
    </div>
  );
}
