import { useCallback, useEffect, useMemo, useState, type FormEvent } from "react";
import Chart, { type Series } from "../components/Chart";
import Icon from "../components/Icon";
import { api } from "../lib/api";
import { usePoll } from "../lib/poll";
import { fmtAgo, fmtDateTime, fmtDuration } from "../lib/format";

type Kind = "tcp" | "rtsp" | "http" | "ssl" | "ping" | "dns";
/** One page, three uses: Network → Endpoints, Network devices and VPN. */
export type Mode = "endpoint" | "device" | "vpn";
type Check = {
  id: number; name: string; kind: Kind; target: string; group_name: string; interval_secs: number; timeout_secs: number;
  fail_threshold: number; expected_status: string; keyword: string; verify_tls: boolean; cert_warn_days: number;
  enabled: boolean; alerts_enabled: boolean; status: "pending" | "up" | "warning" | "down" | "paused";
  last_checked_at: string | null; last_latency_ms: number | null; last_message: string; last_change_at: string | null;
  consecutive_failures: number; cert_expires_at: string | null; cert_days_left: number | null;
  uptime_24h: number | null; avg_latency_24h: number | null; samples_24h: number;
  category: Mode; device_type: string; packet_loss: number | null; dns_record_type: string; dns_server: string;
};
type Summary = { up: number; warning: number; down: number; pending: number; paused: number; total: number;
  certs_expiring_30d: number; avg_latency_ms: number | null };
type ListOut = { checks: Check[]; summary: Summary; can_manage: boolean; intervals: number[]; device_types: string[] };
type Hist = { check: Check; hours: number; points: { t: string; ok: boolean; status: string; latency_ms: number | null }[];
  failures: { t: string; status: string; message: string }[]; uptime: number | null; samples: number;
  avg_latency_ms: number | null; p95_latency_ms: number | null };
type TestOut = { ok: boolean; latency_ms: number | null; message: string; cert_warning: string; cert_expires_at: string | null; packet_loss?: number | null };

const KIND_LABEL: Record<Kind, string> = { tcp: "TCP port", rtsp: "RTSP (NVR / camera)", http: "HTTP / HTTPS", ssl: "SSL certificate", ping: "Ping (ICMP)", dns: "DNS lookup" };
const KIND_SHORT: Record<Kind, string> = { tcp: "TCP", rtsp: "RTSP", http: "HTTP", ssl: "SSL", ping: "Ping", dns: "DNS" };
const PLACEHOLDER: Record<Kind, string> = { tcp: "10.0.0.5:5432", rtsp: "192.168.1.20  (port 554 by default)",
  http: "https://api.example.com/health", ssl: "example.com  (port 443 by default)", ping: "192.168.1.1", dns: "example.com" };
const kindShort = (c: { kind: Kind; dns_record_type?: string }) => (c.kind === "dns" ? `DNS ${c.dns_record_type || "A"}` : KIND_SHORT[c.kind]);
const DNS_TYPES = ["A", "AAAA", "CNAME", "MX", "TXT", "NS", "PTR", "SOA", "SRV", "CAA"];
const DEVICE_LABEL: Record<string, string> = { router: "Router", switch: "Switch", firewall: "Firewall", access_point: "Access point",
  nvr: "NVR", camera: "Camera", printer: "Printer", ups: "UPS", server: "Server", other: "Other" };
const MODE: Record<Mode, { title: string; sub: string; add: string; noun: string; kinds: Kind[]; group: string; groupHint: string; empty: string }> = {
  endpoint: { title: "Endpoints", sub: "Port, RTSP, HTTP, certificate and DNS checks, run from this server on a schedule", add: "+ Add check",
    noun: "check", kinds: ["http", "tcp", "rtsp", "ssl", "ping", "dns"], group: "Group (optional)", groupHint: "e.g. Kangaroo Care NVRs",
    empty: "Add one to watch a port, an NVR's RTSP service, a website or API, a certificate or a DNS record." },
  device: { title: "Network devices", sub: "Routers, switches, firewalls, access points and other devices, watched by ping or port", add: "+ Add device",
    noun: "device", kinds: ["ping", "tcp", "http"], group: "Site", groupHint: "e.g. Vatika hospital",
    empty: "Add your routers, switches, firewalls and access points. Each is pinged on a schedule; packet loss and response time are recorded." },
  vpn: { title: "VPN", sub: "Site-to-site tunnels, checked by reaching an address on the far side", add: "+ Add tunnel",
    noun: "tunnel", kinds: ["ping", "tcp"], group: "Remote site", groupHint: "e.g. JP Nagar clinic",
    empty: "Add a tunnel by pinging an address that is only reachable through it (the remote router's LAN IP), so a down tunnel shows as down." },
};
const STATUS_BADGE: Record<Check["status"], string> = { up: "badge-online", down: "badge-offline", warning: "badge-warning",
  pending: "badge-info", paused: "badge-info" };
const every = (s: number) => (s < 60 ? `${s} seconds` : s === 60 ? "1 minute" : s < 3600 ? `${s / 60} minutes` : "1 hour");
const ms = (v: number | null | undefined) => (v == null ? "—" : v >= 1000 ? `${(v / 1000).toFixed(2)} s` : `${v.toFixed(0)} ms`);

function Modal({ title, onClose, children, width }: { title: string; onClose: () => void; children: React.ReactNode; width?: number }) {
  return (
    <div className="modal-backdrop open" onMouseDown={(e) => { if (e.target === e.currentTarget) onClose(); }}>
      <div className="modal" style={width ? { width, maxWidth: "calc(100 * var(--vw) - 32px)" } : undefined}>
        <div className="modal-title">{title}</div>
        {children}
      </div>
    </div>
  );
}

const BLANK = { name: "", kind: "http" as Kind, target: "", group_name: "", interval_secs: 60, timeout_secs: 10, fail_threshold: 2,
  expected_status: "200-399", keyword: "", verify_tls: true, cert_warn_days: 14, enabled: true, alerts_enabled: true,
  category: "endpoint" as Mode, device_type: "", dns_record_type: "A", dns_server: "" };

function CheckForm({ initial, intervals, onClose, onSaved, mode = "endpoint", deviceTypes = [] }: { initial: Check | null; intervals: number[];
  onClose: () => void; onSaved: (m: string) => void; mode?: Mode; deviceTypes?: string[] }) {
  const M = MODE[mode];
  const [f, setF] = useState(initial ? { ...BLANK, ...initial } : { ...BLANK, category: mode, kind: M.kinds[0], timeout_secs: mode === "endpoint" ? 10 : 2,
    device_type: mode === "device" ? "router" : "" });
  const [err, setErr] = useState("");
  const [test, setTest] = useState<TestOut | null>(null);
  const [busy, setBusy] = useState(false);
  const set = <K extends keyof typeof f>(k: K, v: (typeof f)[K]) => { setF((p) => ({ ...p, [k]: v })); setTest(null); };
  const body = () => {
    const { name, kind, target, group_name, interval_secs, timeout_secs, fail_threshold, expected_status, keyword, verify_tls,
      cert_warn_days, enabled, alerts_enabled, category, device_type, dns_record_type, dns_server } = f;
    return { name, kind, target, group_name, interval_secs, timeout_secs, fail_threshold, expected_status, keyword, verify_tls,
      cert_warn_days, enabled, alerts_enabled, category, device_type, dns_record_type, dns_server };
  };
  async function submit(e: FormEvent) {
    e.preventDefault();
    setErr("");
    try {
      if (initial) await api(`/checks/${initial.id}`, { method: "PUT", body: body() });
      else await api("/checks", { method: "POST", body: body() });
      onSaved(initial ? `'${f.name}' saved.` : `'${f.name}' added. First result within a few seconds.`);
    } catch (ex) { setErr(ex instanceof Error ? ex.message : "Could not save"); }
  }
  async function runTest() {
    setErr(""); setBusy(true); setTest(null);
    try { setTest(await api<TestOut>("/checks/test", { method: "POST", body: { ...body(), name: f.name || "test" } })); }
    catch (ex) { setErr(ex instanceof Error ? ex.message : "Could not test"); }
    finally { setBusy(false); }
  }
  const tls = f.kind === "ssl" || (f.kind === "http" && f.target.toLowerCase().startsWith("https"));
  return (
    <Modal title={initial ? `Edit ${M.noun}: ${initial.name}` : mode === "endpoint" ? "Add endpoint check" : `Add ${M.noun}`} onClose={onClose} width={640}>
      <form onSubmit={submit}>
        <div className="grid-2">
          <div className="form-group"><label htmlFor="k-name">Name</label>
            <input id="k-name" type="text" required maxLength={120} value={f.name} onChange={(e) => set("name", e.target.value)}
                   placeholder={mode === "device" ? "Core switch" : mode === "vpn" ? "HQ ⇄ JP Nagar" : "Billing API"} /></div>
          <div className="form-group"><label htmlFor="k-kind">{mode === "endpoint" ? "Type" : "Check by"}</label>
            <select id="k-kind" value={f.kind} onChange={(e) => set("kind", e.target.value as Kind)}>
              {M.kinds.map((k) => <option key={k} value={k}>{KIND_LABEL[k]}</option>)}
            </select></div>
        </div>
        {mode === "device" && (
          <div className="form-group"><label htmlFor="k-dt">Device type</label>
            <select id="k-dt" value={f.device_type} onChange={(e) => set("device_type", e.target.value)}>
              {deviceTypes.map((t) => <option key={t} value={t}>{DEVICE_LABEL[t] ?? t}</option>)}
            </select></div>
        )}
        <div className="form-group"><label htmlFor="k-target">{f.kind === "http" ? "URL" : f.kind === "dns" ? (f.dns_record_type === "PTR" ? "IP address to look up" : "Domain name") : f.kind === "ping" ? (mode === "vpn" ? "Address on the far side of the tunnel" : "Host name or IP") : "Host and port"}</label>
          <input id="k-target" type="text" required className="mono" value={f.target} onChange={(e) => set("target", e.target.value)} placeholder={PLACEHOLDER[f.kind]} />
          {f.kind === "rtsp" && <div className="field-hint">Sends an RTSP OPTIONS request. A camera asking for a login still counts as up.</div>}
          {f.kind === "dns" && <div className="field-hint">Looks the name up on a schedule. Down when it doesn't resolve, the DNS server doesn't answer, or no answer matches the expected value.</div>}
          {f.kind === "ping" && <div className="field-hint">Sends 4 pings. Up when any reply comes back; 50% or more loss shows as a warning.</div>}</div>
        <div className="grid-3">
          <div className="form-group"><label htmlFor="k-int">Check every</label>
            <select id="k-int" value={f.interval_secs} onChange={(e) => set("interval_secs", Number(e.target.value))}>
              {intervals.map((v) => <option key={v} value={v}>{every(v)}</option>)}
            </select></div>
          <div className="form-group"><label htmlFor="k-to">Timeout (seconds)</label>
            <input id="k-to" type="number" min={1} max={60} value={f.timeout_secs} onChange={(e) => set("timeout_secs", Number(e.target.value))} /></div>
          <div className="form-group"><label htmlFor="k-ft">Failures before down</label>
            <input id="k-ft" type="number" min={1} max={10} value={f.fail_threshold} onChange={(e) => set("fail_threshold", Number(e.target.value))} /></div>
        </div>
        {f.kind === "http" && (
          <div className="grid-2">
            <div className="form-group"><label htmlFor="k-exp">Expected status</label>
              <input id="k-exp" type="text" value={f.expected_status} onChange={(e) => set("expected_status", e.target.value)} placeholder="200-399" />
              <div className="field-hint">Codes, ranges or classes: 200-399, 200,204 or 2xx</div></div>
            <div className="form-group"><label htmlFor="k-kw">Page must contain (optional)</label>
              <input id="k-kw" type="text" maxLength={200} value={f.keyword} onChange={(e) => set("keyword", e.target.value)} placeholder='"status":"ok"' /></div>
          </div>
        )}
        {f.kind === "dns" && (
          <div className="grid-3">
            <div className="form-group"><label htmlFor="k-rt">Record type</label>
              <select id="k-rt" value={f.dns_record_type} onChange={(e) => set("dns_record_type", e.target.value)}>
                {DNS_TYPES.map((t) => <option key={t} value={t}>{t}</option>)}
              </select></div>
            <div className="form-group"><label htmlFor="k-ns">DNS server (optional)</label>
              <input id="k-ns" type="text" className="mono" maxLength={255} value={f.dns_server} onChange={(e) => set("dns_server", e.target.value)} placeholder="8.8.8.8" />
              <div className="field-hint">Blank: this server's own resolver</div></div>
            <div className="form-group"><label htmlFor="k-dkw">Expected answer (optional)</label>
              <input id="k-dkw" type="text" className="mono" maxLength={200} value={f.keyword} onChange={(e) => set("keyword", e.target.value)}
                     placeholder={f.dns_record_type === "MX" ? "mail.example.com" : f.dns_record_type === "TXT" ? "v=spf1" : "203.0.113.10"} />
              <div className="field-hint">One answer must contain this</div></div>
          </div>
        )}
        {tls && (
          <div className="grid-2">
            <div className="form-group"><label htmlFor="k-warn">Warn when the certificate expires within (days)</label>
              <input id="k-warn" type="number" min={1} max={365} value={f.cert_warn_days} onChange={(e) => set("cert_warn_days", Number(e.target.value))} /></div>
            <label className="checkbox-row" style={{ display: "flex", gap: 8, alignItems: "center", marginTop: 26 }}>
              <input type="checkbox" checked={f.verify_tls} onChange={(e) => set("verify_tls", e.target.checked)} />
              Require a trusted certificate</label>
          </div>
        )}
        <div className="form-group"><label htmlFor="k-grp">{M.group}</label>
          <input id="k-grp" type="text" maxLength={120} value={f.group_name} onChange={(e) => set("group_name", e.target.value)} placeholder={M.groupHint} />
          {mode !== "endpoint" && <div className="field-hint">Used to group devices and tunnels by site on the Topology page.</div>}</div>
        <div style={{ display: "flex", gap: 20, flexWrap: "wrap", marginBottom: 12 }}>
          <label className="checkbox-row" style={{ display: "flex", gap: 8, alignItems: "center" }}>
            <input type="checkbox" checked={f.enabled} onChange={(e) => set("enabled", e.target.checked)} /> Check is on</label>
          <label className="checkbox-row" style={{ display: "flex", gap: 8, alignItems: "center" }}>
            <input type="checkbox" checked={f.alerts_enabled} onChange={(e) => set("alerts_enabled", e.target.checked)} /> Open incidents when it fails</label>
        </div>
        {test && (
          <div className={`flash ${test.ok ? (test.cert_warning ? "warning" : "success") : "danger"}`} style={{ display: "block", marginBottom: 12 }}>
            <b>{test.ok ? "Works" : "Fails"}</b>{test.latency_ms != null && ` · ${ms(test.latency_ms)}`} · {test.message}
            {test.packet_loss != null && test.packet_loss > 0 && ` · ${test.packet_loss}% loss`}
            {test.cert_warning && <div>{test.cert_warning}</div>}
            {test.cert_expires_at && !test.cert_warning && <div>Certificate valid until {fmtDateTime(test.cert_expires_at)}</div>}
          </div>
        )}
        {err && <div className="flash danger" style={{ display: "block", marginBottom: 12 }}>{err}</div>}
        <div className="modal-footer">
          <button type="button" className="btn btn-ghost" disabled={busy || !f.target} onClick={runTest} style={{ marginRight: "auto" }}>{busy ? "Testing…" : "Test now"}</button>
          <button type="button" className="btn btn-ghost" onClick={onClose}>Cancel</button>
          <button type="submit" className="btn btn-primary">{initial ? "Save" : M.add.replace("+ ", "")}</button>
        </div>
      </form>
    </Modal>
  );
}

function HistoryModal({ check, onClose }: { check: Check; onClose: () => void }) {
  const [hours, setHours] = useState(24);
  const [h, setH] = useState<Hist | null>(null);
  const [err, setErr] = useState("");
  useEffect(() => {
    setH(null);
    api<Hist>(`/checks/${check.id}/history?hours=${hours}`).then(setH).catch((e) => setErr(e.message));
  }, [check.id, hours]);
  const series: Series[] = useMemo(() => !h ? [] : [{
    name: "Response time", color: "g:ocean", area: true,
    data: h.points.map((p) => [Date.parse(p.t), p.ok ? p.latency_ms : null] as [number, number | null]),
  }], [h]);
  return (
    <Modal title={check.name} onClose={onClose} width={900}>
      <div style={{ display: "flex", gap: 10, alignItems: "center", flexWrap: "wrap", marginBottom: 12 }}>
        <span className={`badge ${STATUS_BADGE[check.status]}`}>{check.status}</span>
        <span className="mono" style={{ fontSize: 13 }}>{kindShort(check)} · {check.target}</span>
        <div className="filter-chips" style={{ marginLeft: "auto" }}>
          {[[1, "1H"], [6, "6H"], [24, "24H"], [168, "7D"], [720, "30D"]].map(([v, l]) => (
            <button key={v} type="button" className={`fchip${hours === v ? " active" : ""}`} onClick={() => setHours(v as number)}>{l}</button>))}
        </div>
      </div>
      {err && <div className="flash danger" style={{ display: "block" }}>{err}</div>}
      <div className="kpi-grid" style={{ marginBottom: 12 }}>
        <div className="kpi k-mint"><div className="kpi-top"><span className="kpi-label">Uptime</span></div>
          <div className="kpi-value">{h?.uptime == null ? "—" : `${h.uptime.toFixed(2)}%`}</div><div className="kpi-sub">{h?.samples ?? 0} checks</div></div>
        <div className="kpi k-ocean"><div className="kpi-top"><span className="kpi-label">Average</span></div>
          <div className="kpi-value">{ms(h?.avg_latency_ms)}</div><div className="kpi-sub">response time</div></div>
        <div className="kpi k-violet"><div className="kpi-top"><span className="kpi-label">95th percentile</span></div>
          <div className="kpi-value">{ms(h?.p95_latency_ms)}</div><div className="kpi-sub">1 in 20 are slower</div></div>
        <div className="kpi k-red"><div className="kpi-top"><span className="kpi-label">Failures</span></div>
          <div className="kpi-value">{h ? h.points.filter((p) => !p.ok).length : "—"}</div><div className="kpi-sub">in this period</div></div>
      </div>
      <div className="dash-card-title" style={{ marginBottom: 6 }}>Response time</div>
      {h && h.points.length ? <Chart series={series} height={220} valueFormat={(v) => ms(v)} legend={false} />
        : <div className="empty-chart" style={{ minHeight: 120 }}>{h ? "No results in this period yet." : "Loading…"}</div>}
      <div className="dash-card-title" style={{ margin: "14px 0 6px" }}>Recent failures</div>
      {h && h.failures.length ? (
        <div className="table-wrap" style={{ maxHeight: 220, overflowY: "auto" }}><table>
          <thead><tr><th>When</th><th>Status</th><th>Reason</th></tr></thead>
          <tbody>{h.failures.map((x, i) => (
            <tr key={i}><td className="text-muted" style={{ whiteSpace: "nowrap" }}>{fmtDateTime(x.t)}</td>
              <td><span className={`badge ${x.status === "down" ? "badge-offline" : "badge-warning"}`}>{x.status}</span></td>
              <td style={{ fontSize: 13 }}>{x.message}</td></tr>))}</tbody>
        </table></div>
      ) : <p className="text-muted" style={{ fontSize: 13 }}>{h ? "No failures in this period." : ""}</p>}
      <div className="modal-footer"><button className="btn btn-ghost" onClick={onClose}>Close</button></div>
    </Modal>
  );
}

export default function Endpoints({ mode = "endpoint" }: { mode?: Mode }) {
  const M = MODE[mode];
  const [d, setD] = useState<ListOut | null>(null);
  const [flash, setFlash] = useState<{ kind: string; msg: string } | null>(null);
  const [filter, setFilter] = useState<"all" | "down" | "warning" | "up" | "paused">("all");
  const [q, setQ] = useState("");
  const [edit, setEdit] = useState<Check | "new" | null>(null);
  const [view, setView] = useState<Check | null>(null);
  const [running, setRunning] = useState<number | null>(null);

  const load = useCallback(() => api<ListOut>(`/checks?category=${mode}`).then(setD).catch((e) => setFlash({ kind: "danger", msg: e.message })), [mode]);
  usePoll(load, 15000);

  async function runNow(c: Check) {
    setRunning(c.id);
    try { await api(`/checks/${c.id}/run`, { method: "POST" }); await load(); }
    catch (e) { setFlash({ kind: "danger", msg: e instanceof Error ? e.message : "Could not run" }); }
    finally { setRunning(null); }
  }
  async function remove(c: Check) {
    if (!confirm(`Delete the ${M.noun} '${c.name}' and its history?`)) return;
    try { await api(`/checks/${c.id}`, { method: "DELETE" }); setFlash({ kind: "success", msg: `'${c.name}' deleted.` }); load(); }
    catch (e) { setFlash({ kind: "danger", msg: e instanceof Error ? e.message : "Could not delete" }); }
  }

  const s = d?.summary;
  const shown = (d?.checks ?? [])
    .filter((c) => filter === "all" || c.status === filter)
    .filter((c) => !q.trim() || `${c.name} ${c.target} ${c.group_name}`.toLowerCase().includes(q.trim().toLowerCase()));
  const active = s ? s.total - s.paused : 0;
  return (
    <>
      <div className="page-header">
        <div><h1>{M.title}</h1><p>{M.sub}</p></div>
        {d?.can_manage && <button className="btn btn-primary" onClick={() => setEdit("new")}>{M.add}</button>}
      </div>
      {flash && <div className="flash-messages"><div className={`flash ${flash.kind}`}>{flash.msg}</div></div>}

      <div className="kpi-grid">
        <div className="kpi k-ocean"><div className="kpi-top"><span className="kpi-label">Checks</span><span className="kpi-icon"><Icon name="grid" /></span></div>
          <div className="kpi-value">{s?.total ?? "—"}</div><div className="kpi-sub">{s?.paused ?? 0} paused</div></div>
        <div className="kpi k-mint"><div className="kpi-top"><span className="kpi-label">Up</span><span className="kpi-icon"><Icon name="home" /></span></div>
          <div className="kpi-value">{s?.up ?? "—"}</div><div className="kpi-bar"><i style={{ width: `${active ? ((s?.up ?? 0) / active) * 100 : 0}%` }} /></div></div>
        <div className="kpi k-red"><div className="kpi-top"><span className="kpi-label">Down</span><span className="kpi-icon"><Icon name="incident" /></span></div>
          <div className="kpi-value">{s?.down ?? "—"}</div><div className="kpi-sub">failing after retries</div></div>
        <div className="kpi k-sunset"><div className="kpi-top"><span className="kpi-label">Warning</span><span className="kpi-icon"><Icon name="bell" /></span></div>
          <div className="kpi-value">{s?.warning ?? "—"}</div><div className="kpi-sub">retrying, or certificate due</div></div>
        <div className="kpi k-violet"><div className="kpi-top"><span className="kpi-label">Certificates ≤ 30 days</span><span className="kpi-icon"><Icon name="lock" /></span></div>
          <div className="kpi-value">{s?.certs_expiring_30d ?? "—"}</div><div className="kpi-sub">renew soon</div></div>
        <div className="kpi k-pink"><div className="kpi-top"><span className="kpi-label">Avg response</span><span className="kpi-icon"><Icon name="reports" /></span></div>
          <div className="kpi-value">{ms(s?.avg_latency_ms)}</div><div className="kpi-sub">last 24 hours</div></div>
      </div>

      <div className="panel">
        <div className="panel-head" style={{ flexWrap: "wrap", gap: 10 }}>
          <div className="filter-chips">
            {([["all", "All"], ["down", `Down (${s?.down ?? 0})`], ["warning", `Warning (${s?.warning ?? 0})`], ["up", `Up (${s?.up ?? 0})`], ["paused", `Paused (${s?.paused ?? 0})`]] as const).map(([k, l]) => (
              <button key={k} type="button" className={`fchip${filter === k ? " active" : ""}`} onClick={() => setFilter(k)}>{l}</button>))}
          </div>
          <input type="search" placeholder={mode === "endpoint" ? "Search name, target or group…" : "Search name, address or site…"} value={q} onChange={(e) => setQ(e.target.value)} style={{ maxWidth: 280 }} />
        </div>
        {d && d.checks.length === 0 ? (
          <div className="empty-chart" style={{ minHeight: 160 }}><b>Nothing added yet</b>
            {d.can_manage ? M.empty : "An admin can add them."}</div>
        ) : (
          <div className="table-wrap"><table>
            <thead><tr><th>Check</th><th>Type</th><th>Target</th><th>Status</th><th>Response</th><th className="hide-mobile">Uptime 24h</th>
              <th className="hide-mobile">Certificate</th><th className="hide-mobile">Last check</th>{d?.can_manage && <th />}</tr></thead>
            <tbody>{shown.map((c) => (
              <tr key={c.id} style={{ cursor: "pointer" }} onClick={() => setView(c)}>
                <td><div style={{ fontWeight: 600 }}>{c.name}</div>
                  {(c.group_name || c.device_type) && <div className="text-muted" style={{ fontSize: 12 }}>{[c.device_type && (DEVICE_LABEL[c.device_type] ?? c.device_type), c.group_name].filter(Boolean).join(" · ")}</div>}</td>
                <td><span className="meta-chip">{kindShort(c)}</span></td>
                <td className="mono" style={{ fontSize: 12, maxWidth: 260, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }} title={c.target}>{c.target}</td>
                <td><span className={`badge ${STATUS_BADGE[c.status]}`}>{c.status}</span>
                  {c.last_message && c.status !== "up" && <div style={{ fontSize: 11, color: "var(--text-muted)", maxWidth: 280 }}>{c.last_message}</div>}
                  {c.status === "down" && c.last_change_at && <div style={{ fontSize: 11, color: "var(--red)" }}>for {fmtDuration((Date.now() - Date.parse(c.last_change_at)) / 1000)}</div>}</td>
                <td>{ms(c.last_latency_ms)}{c.kind === "ping" && c.packet_loss != null && c.packet_loss > 0 &&
                  <div style={{ fontSize: 11, color: c.packet_loss >= 50 ? "var(--red)" : "var(--yellow)" }}>{c.packet_loss}% loss</div>}</td>
                <td className="hide-mobile" style={{ color: c.uptime_24h != null && c.uptime_24h < 99 ? "var(--yellow)" : undefined }}>
                  {c.uptime_24h == null ? "—" : `${c.uptime_24h.toFixed(c.uptime_24h === 100 || c.uptime_24h === 0 ? 0 : 2)}%`}</td>
                <td className="hide-mobile" style={{ color: c.cert_days_left != null && c.cert_days_left <= c.cert_warn_days ? "var(--yellow)" : undefined }}>
                  {c.cert_days_left == null ? "—" : c.cert_days_left < 0 ? "expired" : `${Math.floor(c.cert_days_left)} days`}</td>
                <td className="hide-mobile text-muted">{c.last_checked_at ? fmtAgo(c.last_checked_at) : "—"}<div style={{ fontSize: 11 }}>every {every(c.interval_secs)}</div></td>
                {d?.can_manage && (
                  <td onClick={(e) => e.stopPropagation()} style={{ whiteSpace: "nowrap", textAlign: "right" }}>
                    <button className="btn btn-ghost btn-sm" disabled={!c.enabled || running === c.id} onClick={() => runNow(c)}>{running === c.id ? "Running…" : "Run now"}</button>{" "}
                    <button className="btn btn-ghost btn-sm" onClick={() => setEdit(c)}>Edit</button>{" "}
                    <button className="btn btn-danger btn-sm" onClick={() => remove(c)}>Delete</button>
                  </td>
                )}
              </tr>))}
              {d && d.checks.length > 0 && shown.length === 0 && <tr><td colSpan={9} className="text-muted">No checks match.</td></tr>}
            </tbody>
          </table></div>
        )}
      </div>

      {edit && d && <CheckForm initial={edit === "new" ? null : edit} intervals={d.intervals} mode={mode} deviceTypes={d.device_types} onClose={() => setEdit(null)}
                               onSaved={(m) => { setEdit(null); setFlash({ kind: "success", msg: m }); load(); }} />}
      {view && <HistoryModal check={view} onClose={() => setView(null)} />}
    </>
  );
}
