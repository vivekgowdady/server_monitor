/** Network → SNMP & discovery: SNMP-polled devices (interfaces, traffic, CPU, LLDP neighbours), NetFlow top talkers,
 *  network discovery and traceroute. */
import { useCallback, useEffect, useMemo, useState, type FormEvent } from "react";
import { Link, useSearchParams } from "react-router-dom";
import Chart, { type Series } from "../components/Chart";
import Icon from "../components/Icon";
import { api } from "../lib/api";
import { every, usePoll } from "../lib/poll";
import { useAuth } from "../lib/auth";
import { fmtAgo, fmtDuration } from "../lib/format";

type Dev = { id: number; name: string; host: string; port: number; group_name: string; device_type: string; interval_secs: number;
  enabled: boolean; alerts_enabled: boolean; status: "ok" | "down" | "unknown" | "paused"; sys_name: string; sys_descr: string;
  last_poll_at: string | null; last_ok_at: string | null; last_error: string; uptime_secs: number | null; cpu_pct: number | null;
  location: string; interfaces: number; if_up: number; watched: number[]; watched_down: number; busiest_pct: number | null;
  version: "2c" | "3"; username: string; auth_proto: string; priv_proto: string; context: string; lldp_neighbors: number; lldp_at: string | null };
type Neighbour = { local_port: string; chassis_id: string; port_id: string; port_desc: string; sys_name: string; mgmt_ip: string; known: string | null };
type Iface = { index: number; name: string; descr: string; alias: string; oper: string; admin: string; speed_mbps: number | null;
  in_bps: number | null; out_bps: number | null; util_pct: number | null; in_err: number | null; out_err: number | null };
type Detail = Dev & { ifaces: Iface[]; lldp: Neighbour[]; samples: { ts: string; up: boolean; cpu_pct: number | null; ifaces: Record<string, [number | null, number | null]> }[] };
type Found = { ip: string; latency_ms: number; hostname: string; ports: { port: number; service: string }[]; sys_name: string; sys_descr: string;
  type: string; monitored: boolean; snmp: boolean };
type Hop = { hop: number; ip: string | null; ms: number | null; lost: boolean };
type Form = { id?: number; name: string; host: string; port: number; community: string; group_name: string; device_type: string;
  interval_secs: number; enabled: boolean; alerts_enabled: boolean; watch_ifaces: number[];
  version: "2c" | "3"; username: string; auth_proto: string; auth_pass: string; priv_proto: string; priv_pass: string; context: string };
type Talker = { src: string; dst: string; proto: number; proto_name: string; port: number; bytes: number; packets: number; flows: number; pct: number };
type Exporter = { exporter: string; name: string; last_at: string | null; bytes_24h: number };

const TYPES = ["router", "switch", "firewall", "access_point", "nvr", "camera", "printer", "ups", "server", "other"];
const TYPE_LABEL: Record<string, string> = { router: "Router", switch: "Switch", firewall: "Firewall", access_point: "Access point", nvr: "NVR / DVR",
  camera: "Camera", printer: "Printer", ups: "UPS", server: "Server", other: "Other" };
const BADGE: Record<Dev["status"], string> = { ok: "badge-online", down: "badge-offline", unknown: "badge-info", paused: "badge-info" };
const EMPTY: Form = { name: "", host: "", port: 161, community: "", group_name: "", device_type: "switch", interval_secs: 300, enabled: true, alerts_enabled: true, watch_ifaces: [],
  version: "2c", username: "", auth_proto: "sha", auth_pass: "", priv_proto: "aes", priv_pass: "", context: "" };
const AUTH: [string, string][] = [["none", "None"], ["md5", "MD5"], ["sha", "SHA-1"], ["sha256", "SHA-256"]];
const PRIV: [string, string][] = [["none", "None"], ["des", "DES"], ["aes", "AES-128"]];
const bytesFmt = (v: number) => (v >= 1e9 ? `${(v / 1e9).toFixed(2)} GB` : v >= 1e6 ? `${(v / 1e6).toFixed(1)} MB` : v >= 1e3 ? `${(v / 1e3).toFixed(0)} kB` : `${v} B`);
/** Shown next to features built from the RFCs but not yet tried against real routers and switches. */
const Untested = () => <span className="badge badge-warning" title="Built from the standards and tested with sample data only">Untested — not yet verified on real devices</span>;
const bps = (v: number | null | undefined) => (v == null ? "—" : v >= 1e9 ? `${(v / 1e9).toFixed(2)} Gbit/s` : v >= 1e6 ? `${(v / 1e6).toFixed(1)} Mbit/s`
  : v >= 1e3 ? `${(v / 1e3).toFixed(0)} kbit/s` : `${v} bit/s`);
const fail = (e: unknown) => (e instanceof Error ? e.message : "Something went wrong");

function DeviceModal({ init, ifaces, onClose, onSaved }: { init: Form; ifaces: Iface[]; onClose: () => void; onSaved: (m: string) => void }) {
  const [f, setF] = useState(init);
  const [err, setErr] = useState("");
  const [test, setTest] = useState("");
  const [busy, setBusy] = useState(false);
  async function submit(e: FormEvent) {
    e.preventDefault(); setBusy(true); setErr("");
    try { await api(f.id ? `/network/snmp/${f.id}` : "/network/snmp", { method: f.id ? "PUT" : "POST", body: f }); onSaved(`"${f.name}" saved.`); }
    catch (ex) { setErr(fail(ex)); } finally { setBusy(false); }
  }
  async function tryIt() {
    setTest("Asking the device…");
    try {
      const r = await api<{ ok: boolean; error?: string; sys_name?: string; sys_descr?: string; interfaces?: number }>("/network/snmp/test", { method: "POST", body: f });
      setTest(r.ok ? `✓ ${r.sys_name || "Answered"}: ${r.interfaces} interfaces. ${r.sys_descr?.slice(0, 120) ?? ""}` : `✕ ${r.error}`);
    } catch (ex) { setTest(`✕ ${fail(ex)}`); }
  }
  const keep = (k: "auth" | "priv") => !!f.id && init.version === "3" && (k === "auth" ? init.auth_proto === f.auth_proto
    : init.priv_proto === f.priv_proto && init.auth_proto === f.auth_proto);
  const canTest = !!f.host && (f.version === "2c" ? !!f.community || (!!f.id && init.version === "2c") : !!f.username);
  const watch = (i: number) => setF({ ...f, watch_ifaces: f.watch_ifaces.includes(i) ? f.watch_ifaces.filter((x) => x !== i) : [...f.watch_ifaces, i] });
  return (
    <div className="modal-backdrop open" onMouseDown={(e) => { if (e.target === e.currentTarget) onClose(); }}>
      <form className="modal" onSubmit={submit} style={{ width: 640, maxWidth: "calc(100 * var(--vw) - 32px)", maxHeight: "calc(100 * var(--vh) - 48px)", overflowY: "auto" }}>
        <div className="modal-title">{f.id ? `Edit ${init.name}` : "Add SNMP device"}</div>
        <div className="grid-2">
          <div className="form-group"><label htmlFor="s-name">Name</label><input id="s-name" required maxLength={120} value={f.name} placeholder="Core switch" onChange={(e) => setF({ ...f, name: e.target.value })} /></div>
          <div className="form-group"><label htmlFor="s-type">Type</label>
            <select id="s-type" value={f.device_type} onChange={(e) => setF({ ...f, device_type: e.target.value })}>{TYPES.map((t) => <option key={t} value={t}>{TYPE_LABEL[t]}</option>)}</select></div>
        </div>
        <div className="grid-2">
          <div className="form-group"><label htmlFor="s-host">Host or IP</label><input id="s-host" className="mono" required value={f.host} placeholder="10.0.0.2" onChange={(e) => setF({ ...f, host: e.target.value })} /></div>
          <div className="form-group"><label htmlFor="s-port">UDP port</label><input id="s-port" type="number" min={1} max={65535} value={f.port} onChange={(e) => setF({ ...f, port: Number(e.target.value) })} /></div>
        </div>
        <div className="grid-2">
          <div className="form-group"><label htmlFor="s-ver">SNMP version</label>
            <select id="s-ver" value={f.version} onChange={(e) => setF({ ...f, version: e.target.value as Form["version"] })}><option value="2c">v2c (community)</option><option value="3">v3 (user)</option></select></div>
          {f.version === "2c" ? <div className="form-group"><label htmlFor="s-com">Community (SNMP v2c, read-only)</label>
            <input id="s-com" type="password" autoComplete="off" value={f.community} required={!f.id || init.version !== "2c"} placeholder={f.id && init.version === "2c" ? "•••• kept unless you type a new one" : "public"} onChange={(e) => setF({ ...f, community: e.target.value })} /></div>
            : <div className="form-group"><label htmlFor="s-user">User name</label><input id="s-user" required maxLength={32} autoComplete="off" value={f.username} onChange={(e) => setF({ ...f, username: e.target.value })} /></div>}
        </div>
        {f.version === "3" && <>
          <p className="field-hint" style={{ marginTop: 0 }}><Untested /></p>
          <div className="grid-2">
            <div className="form-group"><label htmlFor="s-auth">Auth</label>
              <select id="s-auth" value={f.auth_proto} onChange={(e) => setF({ ...f, auth_proto: e.target.value, priv_proto: e.target.value === "none" ? "none" : f.priv_proto })}>{AUTH.map(([k, l]) => <option key={k} value={k}>{l}</option>)}</select></div>
            <div className="form-group"><label htmlFor="s-apass">Auth passphrase</label>
              <input id="s-apass" type="password" autoComplete="off" minLength={8} maxLength={128} disabled={f.auth_proto === "none"} value={f.auth_pass} placeholder={keep("auth") ? "•••• kept unless you type a new one" : "at least 8 characters"} onChange={(e) => setF({ ...f, auth_pass: e.target.value })} /></div>
          </div>
          <div className="grid-2">
            <div className="form-group"><label htmlFor="s-priv">Privacy (encryption)</label>
              <select id="s-priv" value={f.priv_proto} disabled={f.auth_proto === "none"} onChange={(e) => setF({ ...f, priv_proto: e.target.value })}>{PRIV.map(([k, l]) => <option key={k} value={k}>{l}</option>)}</select></div>
            <div className="form-group"><label htmlFor="s-ppass">Privacy passphrase</label>
              <input id="s-ppass" type="password" autoComplete="off" minLength={8} maxLength={128} disabled={f.priv_proto === "none"} value={f.priv_pass} placeholder={keep("priv") ? "•••• kept unless you type a new one" : "at least 8 characters"} onChange={(e) => setF({ ...f, priv_pass: e.target.value })} /></div>
          </div>
        </>}
        <div className="grid-2">
          <div className="form-group"><label htmlFor="s-ctx">Context <span className="text-muted" style={{ fontWeight: 400 }}>(v3, usually blank)</span></label>
            <input id="s-ctx" maxLength={64} disabled={f.version !== "3"} value={f.context} onChange={(e) => setF({ ...f, context: e.target.value })} /></div>
          <div className="form-group"><label htmlFor="s-int">Poll every</label>
            <select id="s-int" value={f.interval_secs} onChange={(e) => setF({ ...f, interval_secs: Number(e.target.value) })}>
              {[60, 120, 300, 600, 900].map((s) => <option key={s} value={s}>{s < 120 ? "1 minute" : `${s / 60} minutes`}</option>)}</select></div>
        </div>
        <div className="form-group"><label htmlFor="s-grp">Site / group</label><input id="s-grp" maxLength={120} value={f.group_name} placeholder="Head office" onChange={(e) => setF({ ...f, group_name: e.target.value })} /></div>
        {ifaces.length > 0 && <div className="form-group"><label>Watch these interfaces <span className="text-muted" style={{ fontWeight: 400 }}>(incident when down or saturated: uplinks, WAN, links to other sites)</span></label>
          <div style={{ maxHeight: 170, overflowY: "auto", border: "1px solid var(--border)", borderRadius: 10, padding: "6px 10px" }}>
            {ifaces.map((i) => <label key={i.index} style={{ display: "flex", gap: 6, alignItems: "center", fontSize: 13, margin: "2px 0" }}>
              <input type="checkbox" checked={f.watch_ifaces.includes(i.index)} onChange={() => watch(i.index)} />
              <b>{i.name}</b>{i.alias && <span className="text-muted">{i.alias}</span>}<span className={`badge ${i.oper === "up" ? "badge-online" : "badge-offline"}`} style={{ marginLeft: "auto" }}>{i.oper}</span></label>)}
          </div></div>}
        {!f.id && <p className="field-hint">Once it has been polled, edit the device to choose which interfaces raise incidents.</p>}
        <div style={{ display: "flex", gap: 24, flexWrap: "wrap" }}>
          <label className="toggle-wrap" style={{ margin: 0, color: "var(--text)", fontSize: 13 }}><span className="toggle"><input type="checkbox" checked={f.enabled} onChange={(e) => setF({ ...f, enabled: e.target.checked })} /><span className="toggle-slider" /></span>Polling on</label>
          <label className="toggle-wrap" style={{ margin: 0, color: "var(--text)", fontSize: 13 }}><span className="toggle"><input type="checkbox" checked={f.alerts_enabled} onChange={(e) => setF({ ...f, alerts_enabled: e.target.checked })} /><span className="toggle-slider" /></span>Alerts</label>
        </div>
        {test && <div className="field-hint" style={{ marginTop: 12, color: test.startsWith("✓") ? "var(--green)" : test.startsWith("✕") ? "var(--red)" : undefined }}>{test}</div>}
        {err && <div className="flash danger" style={{ marginTop: 12 }}>{err}</div>}
        <div className="modal-footer">
          <button type="button" className="btn btn-ghost" onClick={tryIt} disabled={!canTest}>Test</button>
          <span style={{ flex: 1 }} />
          <button type="button" className="btn btn-ghost" onClick={onClose}>Cancel</button>
          <button type="submit" className="btn btn-primary" disabled={busy}>{busy ? "Saving…" : "Save"}</button>
        </div>
      </form>
    </div>
  );
}

function DeviceDetail({ id, admin, onEdit }: { id: number; admin: boolean; onEdit: (d: Detail) => void }) {
  const [d, setD] = useState<Detail | null>(null);
  const [hours, setHours] = useState(24);
  const [pick, setPick] = useState<number | null>(null);
  const [err, setErr] = useState("");
  useEffect(() => {
    api<Detail>(`/network/snmp/${id}?hours=${hours}`).then((x) => { setD(x); setErr(""); }).catch((e) => setErr(e instanceof Error ? e.message : "Could not load the device"));
  }, [id, hours]);
  const shown = pick ?? d?.watched[0] ?? d?.ifaces.find((i) => i.oper === "up")?.index ?? null;
  const series = useMemo<Series[]>(() => {
    if (!d || shown == null) return [];
    const k = String(shown);
    return [{ name: "In", color: "--series-1", area: true, data: d.samples.map((s) => [Date.parse(s.ts), s.up ? s.ifaces[k]?.[0] ?? null : null]) },
            { name: "Out", color: "--series-2", data: d.samples.map((s) => [Date.parse(s.ts), s.up ? s.ifaces[k]?.[1] ?? null : null]) }];
  }, [d, shown]);
  const cpu = useMemo<Series[]>(() => (d ? [{ name: "CPU", color: "--series-3", area: true, data: d.samples.map((s) => [Date.parse(s.ts), s.cpu_pct]) }] : []), [d]);
  if (!d) return <div className="text-muted" style={{ padding: 12, ...(err ? { color: "var(--red)" } : {}) }}>{err || "Loading…"}</div>;
  return (
    <div style={{ padding: "6px 4px 14px" }}>
      <div style={{ display: "flex", gap: 10, alignItems: "center", flexWrap: "wrap", marginBottom: 10 }}>
        <span className="text-muted" style={{ fontSize: 12, flex: 1, minWidth: 200 }}>{d.sys_descr || "No description from the device yet."}</span>
        <select aria-label="Period" value={hours} onChange={(e) => setHours(Number(e.target.value))}><option value={6}>6 h</option><option value={24}>24 h</option><option value={168}>7 days</option></select>
        {admin && <button className="btn btn-ghost btn-sm" onClick={() => onEdit(d)}>Choose watched interfaces</button>}
      </div>
      <div className="grid-2" style={{ alignItems: "start" }}>
        <div><b style={{ fontSize: 13 }}>Traffic {shown != null && `on ${d.ifaces.find((i) => i.index === shown)?.name ?? shown}`}</b>
          {d.samples.length > 1 ? <Chart height={170} series={series} valueFormat={(v) => bps(v)} /> : <div className="text-muted" style={{ fontSize: 12 }}>Traffic appears after two polls.</div>}</div>
        <div><b style={{ fontSize: 13 }}>CPU</b>{d.samples.some((s) => s.cpu_pct != null) ? <Chart height={170} series={cpu} legend={false} max={100} valueFormat={(v) => `${Math.round(v)}%`} />
          : <div className="text-muted" style={{ fontSize: 12 }}>This device doesn't report CPU over SNMP.</div>}</div>
      </div>
      <div className="table-wrap" style={{ maxHeight: 360, overflowY: "auto", marginTop: 10 }}><table>
        <thead><tr><th>Interface</th><th>Status</th><th className="hide-mobile">Speed</th><th>In</th><th>Out</th><th>Use</th><th className="hide-mobile">Errors</th></tr></thead>
        <tbody>{d.ifaces.map((i) => (
          <tr key={i.index} onClick={() => setPick(i.index)} style={{ cursor: "pointer", background: i.index === shown ? "var(--bg3)" : undefined }}>
            <td><b>{i.name}</b>{d.watched.includes(i.index) && <span className="badge badge-admin" style={{ marginLeft: 6 }}>watched</span>}
              {i.alias && <div className="text-muted" style={{ fontSize: 11 }}>{i.alias}</div>}</td>
            <td><span className={`badge ${i.oper === "up" ? "badge-online" : i.admin === "down" ? "badge-info" : "badge-offline"}`}>{i.admin === "down" ? "disabled" : i.oper}</span></td>
            <td className="hide-mobile">{i.speed_mbps ? (i.speed_mbps >= 1000 ? `${i.speed_mbps / 1000} Gbit/s` : `${i.speed_mbps} Mbit/s`) : "—"}</td>
            <td>{bps(i.in_bps)}</td><td>{bps(i.out_bps)}</td>
            <td style={{ color: (i.util_pct ?? 0) >= 90 ? "var(--red)" : undefined }}>{i.util_pct == null ? "—" : `${i.util_pct}%`}</td>
            <td className="hide-mobile">{(i.in_err ?? 0) + (i.out_err ?? 0) || "—"}</td>
          </tr>))}</tbody>
      </table></div>
      <div style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap", margin: "14px 0 6px" }}>
        <b style={{ fontSize: 13 }}>LLDP neighbours</b><Untested />
        <span className="text-muted" style={{ fontSize: 11 }}>{d.lldp_at ? `read ${fmtAgo(d.lldp_at)}` : "read every few polls"}</span>
      </div>
      {d.lldp.length === 0 ? <div className="text-muted" style={{ fontSize: 12 }}>{d.lldp_at ? "No neighbours reported (LLDP off, or no LLDP-MIB on this device)." : "Not read yet."}</div> : (
        <div className="table-wrap" style={{ maxHeight: 260, overflowY: "auto" }}><table>
          <thead><tr><th>Local port</th><th>Neighbour</th><th>Their port</th><th className="hide-mobile">Address</th></tr></thead>
          <tbody>{d.lldp.map((n, i) => (
            <tr key={i}><td>{n.local_port}</td>
              <td><b>{n.sys_name || n.chassis_id || "—"}</b>{n.known && <span className="badge badge-admin" style={{ marginLeft: 6 }}>{n.known}</span>}</td>
              <td>{n.port_desc || n.port_id || "—"}</td>
              <td className="hide-mobile mono" style={{ fontSize: 12 }}>{n.mgmt_ip || n.chassis_id || "—"}</td></tr>))}</tbody>
        </table></div>)}
    </div>
  );
}

function SnmpTab({ admin, flash }: { admin: boolean; flash: (k: "success" | "danger", m: string) => void }) {
  const [list, setList] = useState<Dev[] | null>(null);
  const [open, setOpen] = useState<number | null>(null);
  const [edit, setEdit] = useState<{ f: Form; ifaces: Iface[] } | null>(null);
  const load = useCallback(() => api<Dev[]>("/network/snmp").then(setList).catch((e) => flash("danger", fail(e))), [flash]);
  usePoll(load, 60000);
  const toForm = (d: Dev): Form => ({ id: d.id, name: d.name, host: d.host, port: d.port, community: "", group_name: d.group_name, device_type: d.device_type,
    interval_secs: d.interval_secs, enabled: d.enabled, alerts_enabled: d.alerts_enabled, watch_ifaces: d.watched,
    version: d.version, username: d.username, auth_proto: d.version === "3" ? d.auth_proto : "sha", auth_pass: "",
    priv_proto: d.version === "3" ? d.priv_proto : "aes", priv_pass: "", context: d.context });
  async function editDev(d: Dev) {
    try { const det = await api<Detail>(`/network/snmp/${d.id}?hours=1`); setEdit({ f: toForm(d), ifaces: det.ifaces }); } catch (e) { flash("danger", fail(e)); }
  }
  async function pollNow(d: Dev) {
    try { const r = await api<Dev>(`/network/snmp/${d.id}/poll`, { method: "POST" }); flash(r.status === "ok" ? "success" : "danger", r.status === "ok" ? `${d.name} answered.` : `${d.name}: ${r.last_error}`); load(); }
    catch (e) { flash("danger", fail(e)); }
  }
  async function remove(d: Dev) {
    if (!confirm(`Delete ${d.name} and its history?`)) return;
    try { await api(`/network/snmp/${d.id}`, { method: "DELETE" }); load(); } catch (e) { flash("danger", fail(e)); }
  }
  const down = list?.filter((d) => d.status === "down").length ?? 0;
  const wdown = list?.reduce((n, d) => n + d.watched_down, 0) ?? 0;
  const hot = list?.filter((d) => (d.busiest_pct ?? 0) >= 90).length ?? 0;
  return (
    <>
      <div className="kpi-grid">
        <div className="kpi k-ocean"><div className="kpi-top"><span className="kpi-label">SNMP devices</span><span className="kpi-icon"><Icon name="servers" /></span></div>
          <div className="kpi-value">{list?.length ?? "—"}</div><div className="kpi-sub">{list?.filter((d) => d.status === "ok").length ?? 0} answering</div></div>
        <div className="kpi k-red"><div className="kpi-top"><span className="kpi-label">Not answering</span><span className="kpi-icon"><Icon name="incident" /></span></div>
          <div className="kpi-value">{down}</div><div className="kpi-sub">no SNMP reply</div></div>
        <div className="kpi k-sunset"><div className="kpi-top"><span className="kpi-label">Watched links down</span><span className="kpi-icon"><Icon name="bell" /></span></div>
          <div className="kpi-value">{wdown}</div><div className="kpi-sub">uplinks, WAN…</div></div>
        <div className="kpi k-violet"><div className="kpi-top"><span className="kpi-label">Saturated</span><span className="kpi-icon"><Icon name="reports" /></span></div>
          <div className="kpi-value">{hot}</div><div className="kpi-sub">a port at 90%+</div></div>
      </div>
      <div className="panel">
        <div className="panel-head">
          <div><div className="panel-title">SNMP devices</div><div className="panel-sub">Routers, switches, firewalls and UPSes read over SNMP v2c or v3 (read-only). For plain up / down by ping, use <Link to="/network/devices">Network devices</Link>.</div></div>
          {admin && <button className="btn btn-primary btn-sm" onClick={() => setEdit({ f: { ...EMPTY }, ifaces: [] })}>+ Add device</button>}
        </div>
        {list && list.length === 0 ? <div className="empty-chart" style={{ minHeight: 140 }}><b>No SNMP devices</b>{admin ? "Add one, or find devices with Discovery." : "An admin hasn't added any yet."}</div> : (
          <div className="table-wrap"><table>
            <thead><tr><th>Device</th><th>Status</th><th className="hide-mobile">Interfaces</th><th className="hide-mobile">CPU</th><th className="hide-mobile">Uptime</th><th>Polled</th>{admin && <th />}</tr></thead>
            <tbody>{list?.map((d) => [
              <tr key={d.id} style={{ cursor: "pointer", opacity: d.enabled ? 1 : 0.6 }} onClick={() => setOpen(open === d.id ? null : d.id)}>
                <td><b>{d.name}</b> <span className="text-muted" style={{ fontSize: 11 }}>{TYPE_LABEL[d.device_type] ?? d.device_type}{d.version === "3" ? " · v3" : ""}</span>
                  <div className="mono text-muted" style={{ fontSize: 11 }}>{d.host}{d.sys_name && d.sys_name !== d.name ? ` · ${d.sys_name}` : ""}{d.group_name ? ` · ${d.group_name}` : ""}</div></td>
                <td><span className={`badge ${BADGE[d.status]}`}>{d.status === "ok" ? "answering" : d.status === "down" ? "no reply" : d.status}</span>
                  {d.status === "down" && <div style={{ fontSize: 11, color: "var(--red)", maxWidth: 240 }}>{d.last_error}</div>}</td>
                <td className="hide-mobile">{d.interfaces ? `${d.if_up} of ${d.interfaces} up` : "—"}{d.watched_down > 0 && <div style={{ fontSize: 11, color: "var(--red)" }}>{d.watched_down} watched down</div>}</td>
                <td className="hide-mobile">{d.cpu_pct == null ? "—" : `${d.cpu_pct}%`}</td>
                <td className="hide-mobile">{d.uptime_secs == null ? "—" : fmtDuration(d.uptime_secs)}</td>
                <td>{d.last_poll_at ? fmtAgo(d.last_poll_at) : "never"}</td>
                {admin && <td style={{ whiteSpace: "nowrap" }} onClick={(e) => e.stopPropagation()}>
                  <button className="btn btn-ghost btn-sm" onClick={() => pollNow(d)}>Poll</button>{" "}
                  <button className="btn btn-ghost btn-sm" onClick={() => editDev(d)}>Edit</button>{" "}
                  <button className="btn btn-danger btn-sm" onClick={() => remove(d)}>Delete</button></td>}
              </tr>,
              open === d.id && <tr key={`${d.id}-d`}><td colSpan={admin ? 7 : 6}><DeviceDetail id={d.id} admin={admin} onEdit={(det) => setEdit({ f: toForm(det), ifaces: det.ifaces })} /></td></tr>,
            ])}</tbody>
          </table></div>)}
      </div>
      {edit && <DeviceModal init={edit.f} ifaces={edit.ifaces} onClose={() => setEdit(null)} onSaved={(m) => { setEdit(null); flash("success", m); load(); }} />}
    </>
  );
}

function DiscoveryTab({ flash }: { flash: (k: "success" | "danger", m: string) => void }) {
  const [cidr, setCidr] = useState("192.168.1.0/24");
  const [community, setCommunity] = useState("");
  const [busy, setBusy] = useState(false);
  const [found, setFound] = useState<Found[] | null>(null);
  const [pick, setPick] = useState<Record<string, { on: boolean; name: string; type: string }>>({});
  const [group, setGroup] = useState("");
  async function scan(e: FormEvent) {
    e.preventDefault(); setBusy(true); setFound(null);
    try {
      const r = await api<{ found: Found[] }>("/network/discover", { method: "POST", body: { cidr, community } });
      setFound(r.found);
      setPick(Object.fromEntries(r.found.map((f) => [f.ip, { on: false, name: f.sys_name || f.hostname.split(".")[0] || `${TYPE_LABEL[f.type]} ${f.ip}`, type: f.type }])));
    } catch (ex) { flash("danger", fail(ex)); } finally { setBusy(false); }
  }
  async function add() {
    const devices = Object.entries(pick).filter(([, v]) => v.on).map(([ip, v]) => ({ ip, name: v.name, device_type: v.type, group_name: group }));
    try {
      const r = await api<{ added: string[]; skipped: string[] }>("/network/discover/add", { method: "POST", body: { devices } });
      flash("success", `Added ${r.added.length} device(s) to Network devices${r.skipped.length ? `; skipped ${r.skipped.join(", ")} (name taken or invalid)` : ""}.`);
      setFound((f) => f && f.map((x) => (devices.some((d) => d.ip === x.ip) ? { ...x, monitored: true } : x)));
      setPick((p) => Object.fromEntries(Object.entries(p).map(([k, v]) => [k, { ...v, on: false }])));
    } catch (ex) { flash("danger", fail(ex)); }
  }
  const chosen = Object.values(pick).filter((v) => v.on).length;
  return (
    <div className="panel">
      <div className="panel-head"><div><div className="panel-title">Discovery</div>
        <div className="panel-sub">Ping-sweeps a private range from the platform server (up to 256 addresses), then checks common ports, reverse DNS and, with a community string, SNMP names.</div></div></div>
      <form onSubmit={scan} style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "end", marginBottom: 12 }}>
        <div className="form-group" style={{ margin: 0 }}><label htmlFor="d-cidr">Range</label><input id="d-cidr" className="mono" required value={cidr} onChange={(e) => setCidr(e.target.value)} style={{ width: 190 }} /></div>
        <div className="form-group" style={{ margin: 0 }}><label htmlFor="d-com">SNMP community (optional)</label><input id="d-com" type="password" autoComplete="off" value={community} onChange={(e) => setCommunity(e.target.value)} style={{ width: 190 }} /></div>
        <button type="submit" className="btn btn-primary" disabled={busy}>{busy ? "Scanning… (up to a minute)" : "Scan"}</button>
      </form>
      {found && found.length === 0 && <div className="empty-chart" style={{ minHeight: 120 }}><b>Nothing answered</b>Devices that block ping won't show up.</div>}
      {found && found.length > 0 && <>
        <div className="table-wrap"><table>
          <thead><tr><th /><th>Address</th><th>Name</th><th>Type</th><th className="hide-mobile">Open ports</th><th>Ping</th></tr></thead>
          <tbody>{found.map((f) => (
            <tr key={f.ip}>
              <td><input type="checkbox" aria-label={`Add ${f.ip}`} disabled={f.monitored} checked={!!pick[f.ip]?.on} onChange={(e) => setPick({ ...pick, [f.ip]: { ...pick[f.ip], on: e.target.checked } })} /></td>
              <td className="mono">{f.ip}{f.monitored && <div><span className="badge badge-online">monitored</span></div>}{f.snmp && <div><span className="badge badge-admin">SNMP</span></div>}</td>
              <td>{f.monitored ? <>{f.sys_name || f.hostname || "—"}</> : <input value={pick[f.ip]?.name ?? ""} maxLength={120} onChange={(e) => setPick({ ...pick, [f.ip]: { ...pick[f.ip], name: e.target.value } })} style={{ minWidth: 160 }} />}
                {f.sys_descr && <div className="text-muted" style={{ fontSize: 11, maxWidth: 320 }}>{f.sys_descr}</div>}</td>
              <td><select value={pick[f.ip]?.type ?? f.type} disabled={f.monitored} onChange={(e) => setPick({ ...pick, [f.ip]: { ...pick[f.ip], type: e.target.value } })}>
                {TYPES.map((t) => <option key={t} value={t}>{TYPE_LABEL[t]}</option>)}</select></td>
              <td className="hide-mobile" style={{ fontSize: 12 }}>{f.ports.map((p) => `${p.port}${p.service ? ` ${p.service}` : ""}`).join(", ") || "—"}</td>
              <td>{f.latency_ms} ms</td>
            </tr>))}</tbody>
        </table></div>
        <div className="panel-actions" style={{ gap: 8, flexWrap: "wrap" }}>
          <input placeholder="Site / group for the new devices" value={group} maxLength={120} onChange={(e) => setGroup(e.target.value)} style={{ maxWidth: 260 }} />
          <button className="btn btn-primary" disabled={!chosen} onClick={add}>Add {chosen || ""} to Network devices</button>
        </div>
      </>}
    </div>
  );
}

function NetflowTab({ flash }: { flash: (k: "success" | "danger", m: string) => void }) {
  const [state, setState] = useState<{ enabled: boolean; port: number; exporters: Exporter[] } | null>(null);
  const [exp, setExp] = useState("");
  const [minutes, setMinutes] = useState(60);
  const [top, setTop] = useState<{ total_bytes: number; talkers: Talker[] } | null>(null);
  useEffect(() => {
    api<{ enabled: boolean; port: number; exporters: Exporter[] }>("/network/netflow")
      .then((r) => { setState(r); setExp((e) => e || r.exporters[0]?.exporter || ""); }).catch((e) => flash("danger", fail(e)));
  }, [flash]);
  useEffect(() => {
    if (!exp) return;
    const get = () => api<{ total_bytes: number; talkers: Talker[] }>(`/network/netflow/top?exporter=${encodeURIComponent(exp)}&minutes=${minutes}`).then(setTop).catch((e) => flash("danger", fail(e)));
    get(); return every(get, 60000);
  }, [exp, minutes, flash]);
  return (
    <div className="panel">
      <div className="panel-head"><div><div className="panel-title">Top talkers <Untested /></div>
        <div className="panel-sub">From NetFlow v5 / v9 that routers and firewalls send to the platform server{state ? ` (UDP ${state.port})` : ""}. Kept 7 days, up to a minute behind.</div></div></div>
      {state && !state.enabled && <div className="flash danger" style={{ marginBottom: 12 }}>The NetFlow collector is off. Set PLATFORM_NETFLOW=1 on the platform server and point your exporters at UDP {state.port}.</div>}
      {state && state.exporters.length === 0 ? <div className="empty-chart" style={{ minHeight: 120 }}><b>No flows in the last 24 hours</b>Configure a router to export NetFlow to this server.</div> : <>
        <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center", marginBottom: 12 }}>
          <select aria-label="Exporter" value={exp} onChange={(e) => setExp(e.target.value)}>
            {state?.exporters.map((x) => <option key={x.exporter} value={x.exporter}>{x.name ? `${x.name} (${x.exporter})` : x.exporter}</option>)}</select>
          {[[15, "15 min"], [60, "1 h"], [1440, "24 h"]].map(([m, l]) => <button key={m} type="button" className={`fchip${minutes === m ? " active" : ""}`} onClick={() => setMinutes(m as number)}>{l}</button>)}
          {top && <span className="text-muted" style={{ fontSize: 12, marginLeft: "auto" }}>{bytesFmt(top.total_bytes)} in total</span>}
        </div>
        {top && top.talkers.length === 0 ? <div className="text-muted" style={{ fontSize: 12 }}>No flows from this exporter in this period.</div> : (
          <div className="table-wrap"><table>
            <thead><tr><th>Source</th><th>Destination</th><th>Protocol</th><th>Port</th><th>Bytes</th><th className="hide-mobile">Packets</th><th>Share</th></tr></thead>
            <tbody>{top?.talkers.map((t, i) => (
              <tr key={i}>{t.src === "other" ? <td colSpan={4} className="text-muted">Everything else</td> : <>
                <td className="mono">{t.src}</td><td className="mono">{t.dst}</td><td>{t.proto_name}</td><td>{t.port || "—"}</td></>}
                <td>{bytesFmt(t.bytes)}</td><td className="hide-mobile">{t.packets.toLocaleString()}</td><td>{t.pct}%</td></tr>))}</tbody>
          </table></div>)}
      </>}
    </div>
  );
}

function TraceTab() {
  const [host, setHost] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const [res, setRes] = useState<{ host: string; address: string; hops: Hop[]; reached: boolean } | null>(null);
  const [sp] = useSearchParams();
  useEffect(() => { const h = sp.get("host"); if (h) setHost(h); }, [sp]);
  async function run(e: FormEvent) {
    e.preventDefault(); setBusy(true); setErr(""); setRes(null);
    try { setRes(await api("/network/traceroute", { method: "POST", body: { host: host.trim() } })); } catch (ex) { setErr(fail(ex)); } finally { setBusy(false); }
  }
  return (
    <div className="panel">
      <div className="panel-head"><div><div className="panel-title">Traceroute</div><div className="panel-sub">The path from the platform server to a host, router by router. Useful when a site or device stops answering.</div></div></div>
      <form onSubmit={run} style={{ display: "flex", gap: 8, flexWrap: "wrap", marginBottom: 12 }}>
        <input className="mono" required value={host} placeholder="10.20.0.1 or branch-fw.example.com" aria-label="Host" onChange={(e) => setHost(e.target.value)} style={{ maxWidth: 320 }} />
        <button type="submit" className="btn btn-primary" disabled={busy}>{busy ? "Tracing… (up to a minute)" : "Trace"}</button>
      </form>
      {err && <div className="flash danger">{err}</div>}
      {res && <>
        <p className="field-hint" style={{ marginTop: 0 }}>{res.reached ? <span style={{ color: "var(--green)" }}>Reached {res.address} in {res.hops.length} hops.</span>
          : <span style={{ color: "var(--red)" }}>{res.address} didn't answer. The last router that replied is where to look.</span>}</p>
        <div className="table-wrap"><table>
          <thead><tr><th>Hop</th><th>Router</th><th>Round trip</th></tr></thead>
          <tbody>{res.hops.map((h) => <tr key={h.hop}><td>{h.hop}</td><td className="mono">{h.ip ?? <span className="text-muted">no reply</span>}</td><td>{h.ms == null ? "—" : `${h.ms} ms`}</td></tr>)}</tbody>
        </table></div>
      </>}
    </div>
  );
}

const TABS = [["snmp", "SNMP devices"], ["netflow", "NetFlow"], ["discovery", "Discovery"], ["traceroute", "Traceroute"]] as const;

export default function NetworkTools() {
  const { user } = useAuth();
  const admin = !!user?.is_admin;
  const [sp, setSp] = useSearchParams();
  const tab = (TABS.find(([k]) => k === sp.get("tab"))?.[0] ?? "snmp") as (typeof TABS)[number][0];
  const [flash, setFlash] = useState<{ kind: "success" | "danger"; msg: string } | null>(null);
  const notify = useCallback((kind: "success" | "danger", msg: string) => setFlash({ kind, msg }), []);
  const tabs = TABS.filter(([k]) => (k === "discovery" ? admin : k === "traceroute" ? user?.can_act !== false : true));
  return (
    <>
      <div className="page-header"><div><h1>SNMP & discovery</h1><p>Interfaces, traffic, CPU and neighbours from network gear; top talkers from NetFlow; find devices on a subnet; trace the path to a host.</p></div></div>
      <div className="tabs" style={{ marginBottom: 14 }}>
        {tabs.map(([k, l]) => <button key={k} className={`tab-btn${tab === k ? " active" : ""}`} onClick={() => { setFlash(null); setSp({ tab: k }); }}>{l}</button>)}
      </div>
      {flash && <div className="flash-messages"><div className={`flash ${flash.kind}`}>{flash.msg}</div></div>}
      {tab === "snmp" && <SnmpTab admin={admin} flash={notify} />}
      {tab === "netflow" && <NetflowTab flash={notify} />}
      {tab === "discovery" && admin && <DiscoveryTab flash={notify} />}
      {tab === "traceroute" && <TraceTab />}
    </>
  );
}
