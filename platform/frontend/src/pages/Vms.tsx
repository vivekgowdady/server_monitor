/** Infrastructure → Virtual machines: VMs found by the agents (VMware, KVM, Hyper-V…) and AWS EC2 instances. */
import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import Icon from "../components/Icon";
import { api } from "../lib/api";

type Vm = { source: "agent" | "aws"; id: string; name: string; location: string; platform: string; state: string; health: string;
  vcpus: number | null; memory_gb: number | null; os: string | null; cpu_percent?: number | null; link: string };
type Out = { vms: Vm[]; summary: { total: number; running: number; agent: number; aws: number; platforms: string[] } };
const BADGE: Record<string, string> = { ok: "badge-online", impaired: "badge-offline", stopped: "badge-warning", unknown: "badge-info" };

export default function Vms() {
  const [d, setD] = useState<Out | null>(null);
  const [err, setErr] = useState("");
  const [platform, setPlatform] = useState("");
  const [q, setQ] = useState("");
  useEffect(() => { api<Out>("/vms").then(setD).catch((e) => setErr(e.message)); }, []);
  const s = d?.summary;
  const shown = (d?.vms ?? []).filter((v) => (!platform || v.platform.startsWith(platform))
    && (!q.trim() || `${v.name} ${v.location} ${v.platform} ${v.os ?? ""}`.toLowerCase().includes(q.trim().toLowerCase())));
  return (
    <>
      <div className="page-header"><div><h1>Virtual machines</h1><p>VMs the agents detected (VMware, KVM, Hyper-V, VirtualBox, Xen…) and AWS EC2 instances</p></div></div>
      {err && <div className="flash-messages"><div className="flash danger">{err}</div></div>}
      <div className="kpi-grid">
        <div className="kpi k-ocean"><div className="kpi-top"><span className="kpi-label">Virtual machines</span><span className="kpi-icon"><Icon name="servers" /></span></div>
          <div className="kpi-value">{s?.total ?? "—"}</div><div className="kpi-sub">all platforms</div></div>
        <div className="kpi k-mint"><div className="kpi-top"><span className="kpi-label">Running</span><span className="kpi-icon"><Icon name="home" /></span></div>
          <div className="kpi-value">{s?.running ?? "—"}</div><div className="kpi-bar"><i style={{ width: `${s?.total ? (s.running / s.total) * 100 : 0}%` }} /></div></div>
        <div className="kpi k-violet"><div className="kpi-top"><span className="kpi-label">With an agent</span><span className="kpi-icon"><Icon name="grid" /></span></div>
          <div className="kpi-value">{s?.agent ?? "—"}</div><div className="kpi-sub">full metrics</div></div>
        <div className="kpi k-sunset"><div className="kpi-top"><span className="kpi-label">AWS EC2</span><span className="kpi-icon"><Icon name="database" /></span></div>
          <div className="kpi-value">{s?.aws ?? "—"}</div><div className="kpi-sub"><Link to="/cloud">Cloud resources</Link></div></div>
        <div className="kpi k-pink"><div className="kpi-top"><span className="kpi-label">Platforms</span><span className="kpi-icon"><Icon name="reports" /></span></div>
          <div className="kpi-value">{s?.platforms.length ?? "—"}</div><div className="kpi-sub" style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{s?.platforms.join(", ") || "none yet"}</div></div>
        <div className="kpi k-red"><div className="kpi-top"><span className="kpi-label">Not running</span><span className="kpi-icon"><Icon name="incident" /></span></div>
          <div className="kpi-value">{s ? s.total - s.running : "—"}</div><div className="kpi-sub">stopped or offline</div></div>
      </div>
      <div className="panel">
        <div className="panel-head" style={{ flexWrap: "wrap", gap: 10 }}>
          <div className="filter-chips">
            <button type="button" className={`fchip${!platform ? " active" : ""}`} onClick={() => setPlatform("")}>All ({s?.total ?? 0})</button>
            {s?.platforms.map((p) => <button key={p} type="button" className={`fchip${platform === p ? " active" : ""}`} onClick={() => setPlatform(p)}>{p}</button>)}
          </div>
          <input type="search" placeholder="Search name, site, OS…" value={q} onChange={(e) => setQ(e.target.value)} style={{ maxWidth: 260 }} />
        </div>
        {!d ? <div className="text-muted">Loading…</div> : d.vms.length === 0 ? (
          <div className="empty-chart" style={{ minHeight: 160 }}><b>No virtual machines found</b>
            Servers running in a VM appear here once their agent reports hardware (update older agents); EC2 instances appear after adding an AWS account in Cloud resources.</div>
        ) : (
          <div className="table-wrap"><table>
            <thead><tr><th>Name</th><th>Platform</th><th>State</th><th>vCPUs</th><th>Memory</th><th className="hide-mobile">OS</th><th className="hide-mobile">Where</th></tr></thead>
            <tbody>{shown.map((v) => (
              <tr key={`${v.source}|${v.id}`}>
                <td><Link to={v.link} style={{ fontWeight: 600 }}>{v.name}</Link>{v.source === "aws" && <div className="text-muted mono" style={{ fontSize: 11 }}>{v.id}</div>}</td>
                <td><span className="meta-chip">{v.platform}</span></td>
                <td><span className={`badge ${BADGE[v.health] ?? "badge-info"}`}>{v.state}</span></td>
                <td>{v.vcpus ?? "—"}</td>
                <td>{v.memory_gb != null ? `${Math.round(v.memory_gb)} GB` : "—"}</td>
                <td className="hide-mobile" style={{ fontSize: 12 }}>{v.os ?? "—"}</td>
                <td className="hide-mobile text-muted" style={{ fontSize: 12 }}>{v.location}</td>
              </tr>))}</tbody>
          </table></div>)}
      </div>
      <p className="field-hint">Hypervisor hosts themselves (ESXi, Proxmox) aren't read directly; install the agent inside each VM, or watch the host with a ping / port check in Network devices.</p>
    </>
  );
}
