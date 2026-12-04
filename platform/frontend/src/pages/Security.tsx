/** Insights → Security: per-server posture (open ports, firewall, SSH, antivirus, updates) and platform findings. */
import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import Icon from "../components/Icon";
import { api } from "../lib/api";
import { fmtAgo } from "../lib/format";

type Finding = { severity: "high" | "medium" | "low"; title: string; detail: string };
type Port = { address: string; port: number; process: string | null; risky: string | null };
type Srv = { table_name: string; system_name: string; location: string; status: string; collected_at: string | null; reported: boolean;
  findings: Finding[]; score: number | null; firewall: { tool: string | null; enabled: boolean | null } | null;
  ssh: { permit_root_login: string; password_authentication: string; port: string } | null;
  antivirus: { name: string; enabled: boolean; realtime: boolean; signature_age_days: number } | null;
  pending_updates: number | null; reboot_required: boolean | null; failed_ssh_24h: number | null; open_ports: Port[] };
type Out = { servers: Srv[]; platform: Finding[]; summary: { high: number; medium: number; low: number; score: number | null; reported: number; servers: number; open_risky: number } };

const SEV: Record<Finding["severity"], string> = { high: "badge-offline", medium: "badge-warning", low: "badge-info" };
const scoreColor = (s: number | null) => (s == null ? undefined : s >= 85 ? "var(--green)" : s >= 60 ? "var(--yellow)" : "var(--red)");
const yesNo = (v: boolean | null | undefined, good = true) => (v == null ? <span className="text-muted">—</span>
  : <span style={{ color: v === good ? "var(--green)" : "var(--red)" }}>{v ? "on" : "off"}</span>);

export default function Security() {
  const [d, setD] = useState<Out | null>(null);
  const [err, setErr] = useState("");
  const [open, setOpen] = useState<string | null>(null);
  useEffect(() => { api<Out>("/security").then(setD).catch((e) => setErr(e.message)); }, []);
  const s = d?.summary;
  const servers = [...(d?.servers ?? [])].sort((a, b) => (a.score ?? 101) - (b.score ?? 101));
  return (
    <>
      <div className="page-header"><div><h1>Security</h1><p>Open ports, firewall, SSH, antivirus, updates and sign-in hygiene, from the agents' reports</p></div></div>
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
        <div className="kpi k-mint"><div className="kpi-top"><span className="kpi-label">Servers checked</span><span className="kpi-icon"><Icon name="servers" /></span></div>
          <div className="kpi-value">{s ? `${s.reported}/${s.servers}` : "—"}</div><div className="kpi-sub">others need an agent update</div></div>
      </div>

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
            <thead><tr><th>Server</th><th>Score</th><th>Findings</th><th>Firewall</th><th className="hide-mobile">SSH</th><th className="hide-mobile">Antivirus</th><th className="hide-mobile">Updates</th><th className="hide-mobile">Checked</th></tr></thead>
            <tbody>{servers.map((x) => [
              <tr key={x.table_name} style={{ cursor: x.reported ? "pointer" : undefined }} onClick={() => x.reported && setOpen(open === x.table_name ? null : x.table_name)}>
                <td><Link to={`/servers/${x.table_name}`} onClick={(e) => e.stopPropagation()} style={{ fontWeight: 600 }}>{x.system_name}</Link>
                  <div className="text-muted" style={{ fontSize: 11 }}>{x.location}</div></td>
                {!x.reported ? <td colSpan={7} className="text-muted" style={{ fontSize: 13 }}>Not checked yet: update the agent to report security settings.</td> : <>
                  <td><b style={{ color: scoreColor(x.score), fontSize: 16 }}>{x.score}</b></td>
                  <td>{x.findings.length === 0 ? <span className="badge badge-online">none</span> : (["high", "medium", "low"] as const).map((sv) => {
                    const n = x.findings.filter((f) => f.severity === sv).length;
                    return n ? <span key={sv} className={`badge ${SEV[sv]}`} style={{ marginRight: 4 }}>{n} {sv}</span> : null; })}</td>
                  <td>{yesNo(x.firewall?.enabled)}<div className="text-muted" style={{ fontSize: 11 }}>{x.firewall?.tool ?? ""}</div></td>
                  <td className="hide-mobile" style={{ fontSize: 12 }}>{x.ssh ? <>root: {x.ssh.permit_root_login}<br />passwords: {x.ssh.password_authentication}
                    {x.failed_ssh_24h != null && <div style={{ color: x.failed_ssh_24h >= 20 ? "var(--red)" : undefined }}>{x.failed_ssh_24h} failed logins / 24 h</div>}</> : "—"}</td>
                  <td className="hide-mobile">{x.antivirus ? <>{yesNo(x.antivirus.realtime)}<div className="text-muted" style={{ fontSize: 11 }}>signatures {x.antivirus.signature_age_days} d old</div></> : "—"}</td>
                  <td className="hide-mobile" style={{ fontSize: 12 }}>{x.pending_updates != null ? `${x.pending_updates} pending` : "—"}{x.reboot_required && <div style={{ color: "var(--yellow)" }}>reboot required</div>}</td>
                  <td className="hide-mobile text-muted" style={{ fontSize: 12 }}>{fmtAgo(x.collected_at)}</td></>}
              </tr>,
              open === x.table_name && (
                <tr key={`${x.table_name}-f`}><td colSpan={8} style={{ background: "var(--bg3)" }}>
                  {x.findings.map((f, i) => <div key={i} style={{ marginBottom: 8 }}><span className={`badge ${SEV[f.severity]}`}>{f.severity}</span> <b>{f.title}</b>
                    <div className="text-muted" style={{ fontSize: 12, marginLeft: 4 }}>{f.detail}</div></div>)}
                  {x.findings.length === 0 && <div className="text-muted">No findings.</div>}
                  <div style={{ marginTop: 10, fontSize: 12 }}><b>Ports open on every interface:</b> {x.open_ports.length === 0 ? "none" : x.open_ports.map((p) => (
                    <span key={`${p.address}${p.port}`} className="meta-chip" style={{ margin: 2, color: p.risky ? "var(--red)" : undefined }}>{p.port}{p.process ? ` ${p.process}` : ""}</span>))}</div>
                </td></tr>)])}</tbody>
          </table></div>)}
      </div>
    </>
  );
}
