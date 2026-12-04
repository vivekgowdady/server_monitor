/** Network → Topology: every site with its servers, DVRs, devices and cloud resources, linked to the monitoring hub. */
import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../lib/api";

type Node = { type: string; name: string; status: "up" | "down" | "warning" | "unknown"; detail: string; link: string };
type LinkT = { name: string; status: Node["status"]; detail: string; target: string };
type Site = { name: string; kind: "site" | "cloud"; nodes: Node[]; links: LinkT[]; uplink: "up" | "down" | "warning" | "none"; health: Node["status"]; counts: Record<string, number> };

const COLOR: Record<string, string> = { up: "var(--green)", down: "var(--red)", warning: "var(--yellow)", unknown: "var(--text-muted)", none: "var(--border-strong, var(--border))" };
const TYPE_LABEL: Record<string, string> = { server: "Servers", dvr: "DVRs / NVRs", ec2: "EC2", rds: "RDS", router: "Routers", switch: "Switches",
  firewall: "Firewalls", access_point: "Access points", nvr: "NVRs", camera: "Cameras", printer: "Printers", ups: "UPS", other: "Other devices", device: "Devices" };
const ICON: Record<string, string> = { server: "▤", dvr: "◉", ec2: "☁", rds: "⛁", router: "⇄", switch: "⋮⋮", firewall: "▦", access_point: "📶", nvr: "◉",
  camera: "◎", printer: "⎙", ups: "⚡", other: "•", device: "•" };

function SiteCard({ s }: { s: Site }) {
  const groups = s.nodes.reduce<Record<string, Node[]>>((a, n) => { (a[n.type] ??= []).push(n); return a; }, {});
  return (
    <div style={{ position: "relative", paddingTop: 26 }}>
      {/* link to the hub */}
      <div title={s.uplink === "none" ? "No VPN / uplink check" : `Uplink ${s.uplink}`}
           style={{ position: "absolute", top: 0, left: "50%", height: 26, borderLeft: `3px ${s.uplink === "none" ? "dashed" : "solid"} ${COLOR[s.uplink]}` }} />
      <div className="panel" style={{ padding: "14px 16px", borderTop: `3px solid ${COLOR[s.health]}`, height: "100%" }}>
        <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8, marginBottom: 8 }}>
          <div className="panel-title" style={{ fontSize: 15 }}>{s.kind === "cloud" ? "☁ " : ""}{s.name}</div>
          <span className={`badge ${s.health === "up" ? "badge-online" : s.health === "down" ? "badge-offline" : s.health === "warning" ? "badge-warning" : "badge-info"}`}>{s.health}</span>
        </div>
        {s.links.map((l) => (
          <div key={l.name} style={{ fontSize: 12, marginBottom: 6 }}>
            <span style={{ color: COLOR[l.status], fontWeight: 700 }}>⇅ VPN {l.status}</span> <span className="text-muted">{l.name} · {l.target}</span>
          </div>))}
        {Object.entries(groups).map(([t, ns]) => (
          <div key={t} style={{ marginTop: 8 }}>
            <div className="text-muted" style={{ fontSize: 11, textTransform: "uppercase", letterSpacing: ".6px", fontWeight: 700 }}>{TYPE_LABEL[t] ?? t} · {ns.length}</div>
            <div style={{ display: "flex", flexWrap: "wrap", gap: 6, marginTop: 4 }}>
              {ns.map((n, i) => (
                <Link key={i} to={n.link} title={n.detail} className="meta-chip"
                      style={{ display: "inline-flex", alignItems: "center", gap: 6, borderLeft: `3px solid ${COLOR[n.status]}`, textDecoration: "none" }}>
                  <span aria-hidden>{ICON[t] ?? "•"}</span>{n.name}</Link>))}
            </div>
          </div>))}
        {s.nodes.length === 0 && <div className="text-muted" style={{ fontSize: 12 }}>Only the tunnel is monitored here.</div>}
      </div>
    </div>
  );
}

export default function Topology() {
  const [sites, setSites] = useState<Site[] | null>(null);
  const [err, setErr] = useState("");
  const [kind, setKind] = useState<"all" | "site" | "cloud" | "problems">("all");
  useEffect(() => {
    const load = () => api<{ sites: Site[] }>("/topology").then((r) => setSites(r.sites)).catch((e) => setErr(e.message));
    load(); const t = setInterval(load, 30000); return () => clearInterval(t);
  }, []);
  const all = sites ?? [];
  const shown = all.filter((s) => kind === "all" || (kind === "problems" ? s.health === "down" || s.health === "warning" : s.kind === kind));
  const nodes = all.flatMap((s) => s.nodes);
  return (
    <>
      <div className="page-header"><div><h1>Topology</h1><p>Every site and what runs there, linked to this monitoring server; link colour = VPN / uplink state</p></div></div>
      {err && <div className="flash-messages"><div className="flash danger">{err}</div></div>}
      <div className="panel" style={{ marginBottom: 0 }}>
        <div className="panel-head" style={{ marginBottom: 0 }}>
          <div className="filter-chips">
            {([["all", `All sites (${all.length})`], ["site", `On-premises (${all.filter((s) => s.kind === "site").length})`], ["cloud", `Cloud (${all.filter((s) => s.kind === "cloud").length})`],
               ["problems", `With problems (${all.filter((s) => s.health === "down" || s.health === "warning").length})`]] as const).map(([k, l]) => (
              <button key={k} type="button" className={`fchip${kind === k ? " active" : ""}`} onClick={() => setKind(k)}>{l}</button>))}
          </div>
          <div style={{ display: "flex", gap: 14, fontSize: 12, flexWrap: "wrap" }}>
            {(["up", "warning", "down", "unknown"] as const).map((k) => <span key={k} style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
              <i style={{ width: 10, height: 10, borderRadius: 3, background: COLOR[k], display: "inline-block" }} />{k} {nodes.filter((n) => n.status === k).length}</span>)}
          </div>
        </div>
      </div>
      {/* hub */}
      <div style={{ display: "flex", flexDirection: "column", alignItems: "center" }}>
        <div style={{ height: 18, borderLeft: "3px solid var(--border)" }} />
        <div className="panel" style={{ padding: "10px 22px", display: "inline-flex", alignItems: "center", gap: 10, background: "var(--accent-soft)" }}>
          <span className="pulse" /><b>InfraPulse monitoring server</b><span className="text-muted" style={{ fontSize: 12 }}>checks run from here</span>
        </div>
        <div style={{ height: 18, borderLeft: "3px solid var(--border)" }} />
      </div>
      {!sites ? <div className="text-muted">Loading…</div> : shown.length === 0 ? (
        <div className="panel"><div className="empty-chart" style={{ minHeight: 140 }}><b>Nothing to draw yet</b>
          Sites come from server locations, DVR hospitals, the Site of each network device and VPN tunnel, and cloud regions.</div></div>
      ) : (
        <div style={{ borderTop: "3px solid var(--border)", paddingTop: 0, display: "grid", gridTemplateColumns: "repeat(auto-fill,minmax(min(300px, 100%),1fr))", gap: "0 14px" }}>
          {shown.map((s) => <SiteCard key={s.name} s={s} />)}
        </div>
      )}
    </>
  );
}
