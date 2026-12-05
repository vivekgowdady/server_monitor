/** Insights → Security: per-server posture (open ports, firewall, SSH, antivirus, updates) and platform findings. */
import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import Icon from "../components/Icon";
import { api } from "../lib/api";
import { useAuth } from "../lib/auth";
import { fmtAgo, fmtDateTime } from "../lib/format";

type Finding = { severity: "high" | "medium" | "low"; title: string; detail: string };
type Port = { address: string; port: number; process: string | null; risky: string | null };
type Srv = { table_name: string; system_name: string; location: string; status: string; collected_at: string | null; reported: boolean;
  findings: Finding[]; score: number | null; firewall: { tool: string | null; enabled: boolean | null } | null;
  ssh: { permit_root_login: string; password_authentication: string; port: string } | null;
  antivirus: { name: string; enabled: boolean; realtime: boolean; signature_age_days: number } | null;
  pending_updates: number | null; reboot_required: boolean | null; failed_ssh_24h: number | null; open_ports: Port[];
  security_updates: { tool: string; count: number; packages: string[]; by_severity?: Record<string, number> } | null;
  vulns: { critical: number; high: number; medium: number; low: number; unknown: number; ecosystem: string | null; packages: number;
    scanned_at: string | null; status: string | null; error: string; source?: "osv" | "msrc" | null; build?: string | null };
  files: { high: number; medium: number } };
type Out = { servers: Srv[]; platform: Finding[]; summary: { high: number; medium: number; low: number; score: number | null; reported: number;
  servers: number; open_risky: number; vulns_critical: number; vulns_high: number; file_changes: number; vuln_scan_enabled: boolean } };
type Vuln = { id: string; package: string; version: string; fixed_version: string; severity: string; score: number | null; cves: string[];
  summary: string; first_seen: string | null; url: string; source?: string };
type FileEv = { id: number; path: string; change: string; severity: "high" | "medium"; detail: Record<string, unknown>; detected_at: string;
  acknowledged_at: string | null; acknowledged_by: string | null };
const SOURCE: Record<string, string> = { msrc: "Microsoft", osv: "OSV" };
const VSEV: Record<string, string> = { critical: "badge-offline", high: "badge-offline", medium: "badge-warning", low: "badge-info", unknown: "badge-info" };

/** Expanded row: CVEs in installed packages and changes to watched files. */
function ServerDetail({ x, onChanged }: { x: Srv; onChanged: () => void }) {
  const { user } = useAuth();
  const [v, setV] = useState<{ vulns: Vuln[]; enabled: boolean } | null>(null);
  const [f, setF] = useState<{ events: FileEv[]; baseline_at: string | null; watched: number } | null>(null);
  const [err, setErr] = useState("");
  const [showAll, setShowAll] = useState(false);
  const load = () => {
    api<{ vulns: Vuln[]; enabled: boolean }>(`/security/servers/${x.table_name}/vulns`).then(setV).catch((e) => setErr(e.message));
    api<{ events: FileEv[]; baseline_at: string | null; watched: number }>(`/security/servers/${x.table_name}/files`).then(setF).catch((e) => setErr(e.message));
  };
  useEffect(load, [x.table_name]);
  async function ack(ids: number[] | "all") {
    try {
      await api(`/security/servers/${x.table_name}/files/ack`, { method: "POST", body: ids === "all" ? { all: true } : { ids } });
      load(); onChanged();
    } catch (e) { setErr(e instanceof Error ? e.message : "Could not acknowledge"); }
  }
  const open = (f?.events ?? []).filter((e) => !e.acknowledged_at);
  const vulns = (v?.vulns ?? []).filter((y) => showAll || y.severity === "critical" || y.severity === "high");
  const win = x.vulns.source === "msrc";
  return (
    <div style={{ marginTop: 12, display: "grid", gap: 14 }}>
      {err && <div className="flash danger">{err}</div>}
      {x.security_updates && x.security_updates.count > 0 && <div style={{ fontSize: 12 }}><b>Security updates not installed ({x.security_updates.count}):</b>{" "}
        {x.security_updates.packages.slice(0, 30).map((p) => <span key={p} className="meta-chip" style={{ margin: 2 }}>{p}</span>)}</div>}
      <div>
        <div style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 6 }}>
          <b style={{ fontSize: 13 }}>Known vulnerabilities</b>
          {win && <span className="badge badge-warning" title="Windows CVE matching (Microsoft security updates) is new">Untested — not yet verified on real Windows servers</span>}
          <span className="text-muted" style={{ fontSize: 12 }}>
            {!v ? "Loading…" : !v.enabled ? "CVE matching is off (Settings → Security)." : !x.vulns.ecosystem ? "This OS isn't covered (Linux packages or Windows updates)."
              : x.vulns.status === "error" ? `Last check failed: ${x.vulns.error}`
              : x.vulns.scanned_at ? (win ? `${x.vulns.ecosystem}, build ${x.vulns.build ?? "?"}, ${x.vulns.packages} updates installed · checked ${fmtAgo(x.vulns.scanned_at)}`
                : `${x.vulns.packages} packages checked ${fmtAgo(x.vulns.scanned_at)}`) : "Waiting for the first check."}</span>
          {v && v.vulns.length > 0 && <button type="button" className="btn btn-ghost btn-sm" style={{ marginLeft: "auto" }} onClick={() => setShowAll(!showAll)}>
            {showAll ? "Critical and high only" : `Show all ${v.vulns.length}`}</button>}
        </div>
        {v && vulns.length > 0 && <div className="table-wrap" style={{ maxHeight: 320, overflowY: "auto" }}><table>
          <thead><tr><th>Severity</th><th>{win ? "Windows" : "Package"}</th><th>Installed</th><th>Fixed in</th><th>Advisory</th><th>Source</th></tr></thead>
          <tbody>{vulns.map((y) => (
            <tr key={`${y.id}-${y.package}`}><td><span className={`badge ${VSEV[y.severity]}`}>{y.severity}{y.score != null ? ` ${y.score}` : ""}</span></td>
              <td><b>{y.package}</b></td><td className="mono" style={{ fontSize: 11 }}>{y.version}</td>
              <td className="mono" style={{ fontSize: 11, color: y.fixed_version ? "var(--green)" : undefined }}>{y.fixed_version || "no fix yet"}</td>
              <td style={{ fontSize: 12 }}><a href={y.url} target="_blank" rel="noreferrer">{y.cves[0] ?? y.id}</a>
                <div className="text-muted" style={{ maxWidth: 380 }}>{y.summary}</div></td>
              <td style={{ fontSize: 12 }}>{SOURCE[y.source ?? "osv"] ?? y.source}</td></tr>))}</tbody></table></div>}
        {v && v.enabled && v.vulns.length > 0 && vulns.length === 0 && <div className="text-muted" style={{ fontSize: 12 }}>No critical or high vulnerabilities.</div>}
      </div>
      <div>
        <div style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 6 }}>
          <b style={{ fontSize: 13 }}>Watched files</b>
          <span className="text-muted" style={{ fontSize: 12 }}>{!f ? "Loading…" : f.baseline_at ? `${f.watched} files · baseline ${fmtDateTime(f.baseline_at)}` : "No snapshot yet: update the agent."}</span>
          {open.length > 0 && user?.can_act !== false && <button type="button" className="btn btn-primary btn-sm" style={{ marginLeft: "auto" }}
            onClick={() => confirm(`Acknowledge all ${open.length} change(s) as expected?`) && ack("all")}>Acknowledge all</button>}
        </div>
        {f && f.events.length === 0 && f.baseline_at && <div className="text-muted" style={{ fontSize: 12 }}>No changes in the last 30 days.</div>}
        {f && f.events.length > 0 && <div className="table-wrap" style={{ maxHeight: 320, overflowY: "auto" }}><table>
          <thead><tr><th>When</th><th>File</th><th>Change</th><th>Status</th></tr></thead>
          <tbody>{f.events.map((e) => (
            <tr key={e.id}><td style={{ whiteSpace: "nowrap", fontSize: 12 }}>{fmtDateTime(e.detected_at)}</td>
              <td className="mono" style={{ fontSize: 12, wordBreak: "break-all" }}>{e.path}</td>
              <td><span className={`badge ${e.severity === "high" ? "badge-offline" : "badge-warning"}`}>{e.change}</span></td>
              <td style={{ fontSize: 12 }}>{e.acknowledged_at ? <span className="text-muted">OK'd by {e.acknowledged_by}</span>
                : user?.can_act !== false ? <button type="button" className="btn btn-ghost btn-sm" onClick={() => ack([e.id])}>Acknowledge</button> : "new"}</td></tr>))}
          </tbody></table></div>}
      </div>
    </div>
  );
}

const SEV: Record<Finding["severity"], string> = { high: "badge-offline", medium: "badge-warning", low: "badge-info" };
const scoreColor = (s: number | null) => (s == null ? undefined : s >= 85 ? "var(--green)" : s >= 60 ? "var(--yellow)" : "var(--red)");
const yesNo = (v: boolean | null | undefined, good = true) => (v == null ? <span className="text-muted">—</span>
  : <span style={{ color: v === good ? "var(--green)" : "var(--red)" }}>{v ? "on" : "off"}</span>);

export default function Security() {
  const [d, setD] = useState<Out | null>(null);
  const [err, setErr] = useState("");
  const [open, setOpen] = useState<string | null>(null);
  const { user } = useAuth();
  const reload = () => { api<Out>("/security").then(setD).catch((e) => setErr(e.message)); };
  useEffect(reload, []);
  const s = d?.summary;
  const servers = [...(d?.servers ?? [])].sort((a, b) => (a.score ?? 101) - (b.score ?? 101));
  return (
    <>
      <div className="page-header"><div><h1>Security</h1><p>Open ports, firewall, SSH, antivirus, updates, known vulnerabilities and file changes, from the agents' reports</p></div></div>
      {err && <div className="flash-messages"><div className="flash danger">{err}</div></div>}
      <div className="kpi-grid">
        <div className="kpi k-ocean"><div className="kpi-top"><span className="kpi-label">Fleet score</span><span className="kpi-icon"><Icon name="lock" /></span></div>
          <div className="kpi-value" style={{ color: scoreColor(s?.score ?? null) }}>{s?.score ?? "—"}</div><div className="kpi-sub">of 100, average</div></div>
        <div className="kpi k-red"><div className="kpi-top"><span className="kpi-label">High</span><span className="kpi-icon"><Icon name="incident" /></span></div>
          <div className="kpi-value">{s?.high ?? "—"}</div><div className="kpi-sub">fix first</div></div>
        <div className="kpi k-sunset"><div className="kpi-top"><span className="kpi-label">Medium</span><span className="kpi-icon"><Icon name="bell" /></span></div>
          <div className="kpi-value">{s?.medium ?? "—"}</div><div className="kpi-sub">plan a fix</div></div>
        <div className="kpi k-violet"><div className="kpi-top"><span className="kpi-label">Low</span><span className="kpi-icon"><Icon name="dot" /></span></div>
          <div className="kpi-value">{s?.low ?? "—"}</div><div className="kpi-sub">housekeeping</div></div>
        <div className="kpi k-pink"><div className="kpi-top"><span className="kpi-label">Exposed services</span><span className="kpi-icon"><Icon name="grid" /></span></div>
          <div className="kpi-value">{s?.open_risky ?? "—"}</div><div className="kpi-sub">databases, RDP… on all interfaces</div></div>
        <div className="kpi k-red"><div className="kpi-top"><span className="kpi-label">Critical CVEs</span><span className="kpi-icon"><Icon name="lock" /></span></div>
          <div className="kpi-value">{s ? (s.vuln_scan_enabled ? s.vulns_critical : "off") : "—"}</div><div className="kpi-sub">{s?.vuln_scan_enabled ? `${s.vulns_high} high as well` : "turn on in Settings → Security"}</div></div>
        <div className="kpi k-sunset"><div className="kpi-top"><span className="kpi-label">File changes</span><span className="kpi-icon"><Icon name="incident" /></span></div>
          <div className="kpi-value">{s?.file_changes ?? "—"}</div><div className="kpi-sub">waiting to be acknowledged</div></div>
        <div className="kpi k-mint"><div className="kpi-top"><span className="kpi-label">Servers checked</span><span className="kpi-icon"><Icon name="servers" /></span></div>
          <div className="kpi-value">{s ? `${s.reported}/${s.servers}` : "—"}</div><div className="kpi-sub">others need an agent update</div></div>
      </div>

      {d && !d.summary.vuln_scan_enabled && user?.is_admin && (
        <div className="flash-messages"><div className="flash warning">CVE matching is off. Turn it on in <Link to="/settings#security">Settings → Security</Link> to
          check installed packages against OSV.dev (only package names and versions are sent) and Windows servers against Microsoft's security updates.</div></div>)}
      {d && d.platform.length > 0 && (
        <div className="panel" style={{ marginBottom: 14 }}>
          <div className="panel-head"><div><div className="panel-title">InfraPulse itself</div><div className="panel-sub">Accounts and certificates (admins only)</div></div></div>
          <div className="table-wrap"><table><tbody>{d.platform.map((f, i) => (
            <tr key={i}><td style={{ width: 90 }}><span className={`badge ${SEV[f.severity]}`}>{f.severity}</span></td><td><b>{f.title}</b><div className="text-muted" style={{ fontSize: 12 }}>{f.detail}</div></td></tr>))}
          </tbody></table></div>
        </div>
      )}

      <div className="panel">
        <div className="panel-head"><div><div className="panel-title">Servers</div><div className="panel-sub">Worst first · click a row for findings and open ports</div></div></div>
        {!d ? <div className="text-muted">Loading…</div> : (
          <div className="table-wrap"><table>
            <thead><tr><th>Server</th><th>Score</th><th>Findings</th><th>Firewall</th><th className="hide-mobile">SSH</th><th className="hide-mobile">Antivirus</th><th className="hide-mobile">Updates</th><th className="hide-mobile">CVEs</th><th className="hide-mobile">Files</th><th className="hide-mobile">Checked</th></tr></thead>
            <tbody>{servers.map((x) => [
              <tr key={x.table_name} style={{ cursor: x.reported ? "pointer" : undefined }} onClick={() => x.reported && setOpen(open === x.table_name ? null : x.table_name)}>
                <td><Link to={`/servers/${x.table_name}`} onClick={(e) => e.stopPropagation()} style={{ fontWeight: 600 }}>{x.system_name}</Link>
                  <div className="text-muted" style={{ fontSize: 11 }}>{x.location}</div></td>
                {!x.reported ? <td colSpan={9} className="text-muted" style={{ fontSize: 13 }}>Not checked yet: update the agent to report security settings.</td> : <>
                  <td><b style={{ color: scoreColor(x.score), fontSize: 16 }}>{x.score}</b></td>
                  <td>{x.findings.length === 0 ? <span className="badge badge-online">none</span> : (["high", "medium", "low"] as const).map((sv) => {
                    const n = x.findings.filter((f) => f.severity === sv).length;
                    return n ? <span key={sv} className={`badge ${SEV[sv]}`} style={{ marginRight: 4 }}>{n} {sv}</span> : null; })}</td>
                  <td>{yesNo(x.firewall?.enabled)}<div className="text-muted" style={{ fontSize: 11 }}>{x.firewall?.tool ?? ""}</div></td>
                  <td className="hide-mobile" style={{ fontSize: 12 }}>{x.ssh ? <>root: {x.ssh.permit_root_login}<br />passwords: {x.ssh.password_authentication}
                    {x.failed_ssh_24h != null && <div style={{ color: x.failed_ssh_24h >= 20 ? "var(--red)" : undefined }}>{x.failed_ssh_24h} failed logins / 24 h</div>}</> : "—"}</td>
                  <td className="hide-mobile">{x.antivirus ? <>{yesNo(x.antivirus.realtime)}<div className="text-muted" style={{ fontSize: 11 }}>signatures {x.antivirus.signature_age_days} d old</div></> : "—"}</td>
                  <td className="hide-mobile" style={{ fontSize: 12 }}>{x.pending_updates != null ? `${x.pending_updates} pending` : "—"}
                    {(x.security_updates?.count ?? 0) > 0 && <div style={{ color: "var(--red)" }}>{x.security_updates!.count} security</div>}
                    {x.reboot_required && <div style={{ color: "var(--yellow)" }}>reboot required</div>}</td>
                  <td className="hide-mobile" style={{ fontSize: 12 }}>{x.vulns.scanned_at ? (x.vulns.critical + x.vulns.high === 0 ? <span className="badge badge-online">none high</span> : <>
                    {x.vulns.critical > 0 && <span className="badge badge-offline" style={{ marginRight: 4 }}>{x.vulns.critical} critical</span>}
                    {x.vulns.high > 0 && <span className="badge badge-warning">{x.vulns.high} high</span>}</>) : "—"}</td>
                  <td className="hide-mobile" style={{ fontSize: 12 }}>{x.files.high + x.files.medium > 0
                    ? <span className={`badge ${x.files.high ? "badge-offline" : "badge-warning"}`}>{x.files.high + x.files.medium} changed</span> : "—"}</td>
                  <td className="hide-mobile text-muted" style={{ fontSize: 12 }}>{fmtAgo(x.collected_at)}</td></>}
              </tr>,
              open === x.table_name && (
                <tr key={`${x.table_name}-f`}><td colSpan={10} style={{ background: "var(--bg3)" }}>
                  {x.findings.map((f, i) => <div key={i} style={{ marginBottom: 8 }}><span className={`badge ${SEV[f.severity]}`}>{f.severity}</span> <b>{f.title}</b>
                    <div className="text-muted" style={{ fontSize: 12, marginLeft: 4 }}>{f.detail}</div></div>)}
                  {x.findings.length === 0 && <div className="text-muted">No findings.</div>}
                  <div style={{ marginTop: 10, fontSize: 12 }}><b>Ports open on every interface:</b> {x.open_ports.length === 0 ? "none" : x.open_ports.map((p) => (
                    <span key={`${p.address}${p.port}`} className="meta-chip" style={{ margin: 2, color: p.risky ? "var(--red)" : undefined }}>{p.port}{p.process ? ` ${p.process}` : ""}</span>))}</div>
                  <ServerDetail x={x} onChanged={reload} />
                </td></tr>)])}</tbody>
          </table></div>)}
      </div>
    </>
  );
}
