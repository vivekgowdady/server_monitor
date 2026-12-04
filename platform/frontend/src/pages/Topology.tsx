/** Network → Topology: a map of every server with its networks, public IP, databases, devices and cloud, a per-server list, and site cards. */
import { useEffect, useMemo, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import Icon from "../components/Icon";
import TopologyMap, { TYPE_NAME, type TEdge, type TNode } from "../components/TopologyMap";
import { api } from "../lib/api";

type Status = "up" | "down" | "warning" | "unknown";
type Node = { type: string; name: string; status: Status; detail: string; link: string };
type LinkT = { name: string; status: Status; detail: string; target: string };
type Site = { name: string; kind: "site" | "cloud"; nodes: Node[]; links: LinkT[]; uplink: "up" | "down" | "warning" | "none"; health: Status; counts: Record<string, number> };
type Net = { iface: string; ip: string; net: string; private: boolean; speed_mbps: number | null };
type Port = { port: number; process: string | null; risky: boolean | null };
type Srv = { id: string; table_name: string; name: string; site: string; status: Status; detail: string; hostname: string | null; public_ip: string | null;
  os: string | null; nets: Net[]; ports: Port[]; pm2: number; containers: number; databases: string[]; devices: string[] };
type Topo = { sites: Site[]; graph: { nodes: TNode[]; edges: TEdge[] }; servers: Srv[] };

const COLOR: Record<string, string> = { up: "var(--green)", down: "var(--red)", warning: "var(--yellow)", unknown: "var(--text-muted)", none: "var(--border-strong, var(--border))" };
const TYPE_LABEL: Record<string, string> = { server: "Servers", dvr: "DVRs / NVRs", ec2: "EC2", rds: "RDS", database: "Databases", router: "Routers", switch: "Switches",
  firewall: "Firewalls", access_point: "Access points", nvr: "NVRs", camera: "Cameras", printer: "Printers", ups: "UPS", other: "Other devices", device: "Devices" };
const ICON: Record<string, string> = { server: "servers", dvr: "video", nvr: "video", camera: "video", ec2: "cloud", rds: "database", database: "database",
  router: "router", switch: "router", firewall: "shield", access_point: "radar", printer: "box", ups: "zap", subnet: "globe", "public-ip": "globe",
  site: "layers", "cloud-region": "cloud", hub: "activity" };
const badge = (s: string) => `badge ${s === "up" ? "badge-online" : s === "down" ? "badge-offline" : s === "warning" ? "badge-warning" : "badge-info"}`;

function SiteCard({ s }: { s: Site }) {
  const groups = s.nodes.reduce<Record<string, Node[]>>((a, n) => { (a[n.type] ??= []).push(n); return a; }, {});
  return (
    <div style={{ position: "relative", paddingTop: 26 }}>
      <div title={s.uplink === "none" ? "No VPN / uplink check" : `Uplink ${s.uplink}`}
           style={{ position: "absolute", top: 0, left: "50%", height: 26, borderLeft: `3px ${s.uplink === "none" ? "dashed" : "solid"} ${COLOR[s.uplink]}` }} />
      <div className="panel" style={{ padding: "14px 16px", borderTop: `3px solid ${COLOR[s.health]}`, height: "100%" }}>
        <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8, marginBottom: 8 }}>
          <div className="panel-title" style={{ fontSize: 15, display: "inline-flex", alignItems: "center", gap: 6 }}>
            <Icon name={s.kind === "cloud" ? "cloud" : "layers"} size={15} />{s.name}</div>
          <span className={badge(s.health)}>{s.health}</span>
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
                  <Icon name={ICON[t] ?? "box"} size={15} />{n.name}</Link>))}
            </div>
          </div>))}
        {s.nodes.length === 0 && <div className="text-muted" style={{ fontSize: 12 }}>Only the tunnel is monitored here.</div>}
      </div>
    </div>
  );
}

/** Everything about the clicked node: what it is, its links, and for a server its networks, ports and services. */
function Details({ id, topo, onSelect }: { id: string; topo: Topo; onSelect: (id: string | null) => void }) {
  const byId = useMemo(() => new Map(topo.graph.nodes.map((n) => [n.id, n])), [topo]);
  const n = byId.get(id);
  if (!n) return null;
  const srv = topo.servers.find((s) => s.id === id);
  const links = topo.graph.edges.filter((e) => e.source === id || e.target === id)
    .map((e) => ({ e, other: byId.get(e.source === id ? e.target : e.source) })).filter((x) => x.other);
  return (
    <div className="panel" style={{ padding: "14px 16px", margin: 0, maxHeight: 620, overflow: "auto" }}>
      <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8 }}>
        <div className="panel-title" style={{ fontSize: 15, display: "inline-flex", alignItems: "center", gap: 6, minWidth: 0 }}>
          <Icon name={ICON[n.type] ?? "box"} size={15} /><span style={{ overflowWrap: "anywhere" }}>{n.name}</span></div>
        <button type="button" className="icon-btn" aria-label="Close" onClick={() => onSelect(null)}>✕</button>
      </div>
      <div style={{ display: "flex", gap: 6, flexWrap: "wrap", margin: "6px 0 10px" }}>
        <span className="meta-chip">{TYPE_NAME[n.type] ?? n.type}{n.engine ? ` · ${n.engine}` : ""}</span>
        {n.status !== "unknown" && <span className={badge(n.status)}>{n.status}</span>}
      </div>
      {n.detail && <div className="text-muted" style={{ fontSize: 12, marginBottom: 10 }}>{n.detail}</div>}
      {srv && <>
        {srv.os && <Row k="OS" v={srv.os} />}
        {srv.hostname && <Row k="Hostname" v={srv.hostname} />}
        <Row k="Public IP" v={srv.public_ip ?? "—"} />
        {srv.nets.length > 0 && <Row k="Networks" v={<>{srv.nets.map((x) => <div key={x.iface + x.ip}>{x.iface} · <b>{x.ip}</b> · {x.net}{x.speed_mbps ? ` · ${x.speed_mbps} Mb/s` : ""}</div>)}</>} />}
        {(srv.pm2 > 0 || srv.containers > 0) && <Row k="Services" v={[srv.pm2 ? `${srv.pm2} PM2` : "", srv.containers ? `${srv.containers} containers` : ""].filter(Boolean).join(" · ")} />}
        {srv.ports.length > 0 && <Row k="Open ports" v={<Ports ports={srv.ports} />} />}
      </>}
      <div className="text-muted" style={{ fontSize: 11, textTransform: "uppercase", letterSpacing: ".6px", fontWeight: 700, margin: "12px 0 6px" }}>Connected · {links.length}</div>
      <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
        {links.map(({ e, other }) => (
          <button key={e.source + e.target + e.kind} type="button" onClick={() => onSelect(other!.id)}
                  style={{ display: "flex", alignItems: "center", gap: 6, cursor: "pointer", textAlign: "left", font: "inherit", fontSize: 12, color: "var(--text)",
                           background: "var(--bg2)", border: "1px solid var(--border)", borderLeft: `3px solid ${COLOR[other!.status]}`, borderRadius: 8, padding: "6px 8px" }}>
            <Icon name={ICON[other!.type] ?? "box"} size={15} /><span style={{ flex: 1, minWidth: 0, overflowWrap: "anywhere" }}>{other!.name}</span>
            <span className="text-muted" style={{ fontSize: 11 }}>{e.label || e.kind}</span>
          </button>))}
      </div>
      {n.link && <Link to={n.link} className="btn btn-sm" style={{ marginTop: 12, display: "inline-block" }}>Open {TYPE_NAME[n.type]?.toLowerCase() ?? "page"} →</Link>}
    </div>
  );
}

const Row = ({ k, v }: { k: string; v: React.ReactNode }) => (
  <div style={{ display: "grid", gridTemplateColumns: "90px 1fr", gap: 8, fontSize: 12, padding: "4px 0", borderBottom: "1px solid var(--border)" }}>
    <span className="text-muted">{k}</span><span style={{ overflowWrap: "anywhere" }}>{v}</span></div>
);

const Ports = ({ ports }: { ports: Port[] }) => (
  <span style={{ display: "inline-flex", flexWrap: "wrap", gap: 4 }}>
    {ports.slice(0, 12).map((p) => <span key={p.port} className="meta-chip" title={p.process ?? ""}
      style={{ padding: "1px 6px", fontSize: 11, ...(p.risky ? { color: "var(--red)", borderColor: "var(--red)" } : {}) }}>{p.port}</span>)}
    {ports.length > 12 && <span className="text-muted" style={{ fontSize: 11 }}>+{ports.length - 12}</span>}
  </span>
);

function ServersTab({ servers, q, onMap }: { servers: Srv[]; q: string; onMap: (id: string) => void }) {
  const s = q.trim().toLowerCase();
  const rows = servers.filter((x) => !s || [x.name, x.site, x.hostname, x.public_ip, x.os, ...x.nets.flatMap((n) => [n.ip, n.net]), ...x.databases, ...x.devices]
    .some((v) => (v ?? "").toLowerCase().includes(s)));
  return (
    <div className="panel">
      <div className="table-wrap">
        <table>
          <thead><tr><th>Server</th><th>Site</th><th>Networks</th><th className="hide-mobile">Public IP</th><th className="hide-mobile">Open ports</th>
            <th className="hide-mobile">Services</th><th>Linked</th><th /></tr></thead>
          <tbody>
            {rows.map((x) => (
              <tr key={x.id}>
                <td><Link to={`/servers/${x.table_name}`} style={{ fontWeight: 600 }}>{x.name}</Link>
                  <div style={{ marginTop: 3 }}><span className={badge(x.status)}>{x.status}</span>{x.os && <span className="text-muted" style={{ fontSize: 11, marginLeft: 6 }}>{x.os}</span>}</div></td>
                <td>{x.site}</td>
                <td style={{ fontSize: 12 }}>{x.nets.length ? x.nets.map((n) => <div key={n.iface + n.ip}><b>{n.ip}</b> <span className="text-muted">{n.net} · {n.iface}</span></div>)
                  : <span className="text-muted">Not reported</span>}</td>
                <td className="hide-mobile" style={{ fontSize: 12 }}>{x.public_ip ?? <span className="text-muted">—</span>}</td>
                <td className="hide-mobile">{x.ports.length ? <Ports ports={x.ports} /> : <span className="text-muted">—</span>}</td>
                <td className="hide-mobile" style={{ fontSize: 12 }}>{[x.pm2 ? `${x.pm2} PM2` : "", x.containers ? `${x.containers} containers` : ""].filter(Boolean).join(" · ") || <span className="text-muted">—</span>}</td>
                <td style={{ fontSize: 12 }}>
                  {x.databases.map((d) => <div key={"d" + d} style={{ display: "flex", gap: 4, alignItems: "center" }}><Icon name="database" size={14} />{d}</div>)}
                  {x.devices.map((d) => <div key={"v" + d} style={{ display: "flex", gap: 4, alignItems: "center" }}><Icon name="router" size={14} />{d}</div>)}
                  {!x.databases.length && !x.devices.length && <span className="text-muted">—</span>}</td>
                <td><button type="button" className="btn btn-sm btn-ghost" onClick={() => onMap(x.id)}>On map</button></td>
              </tr>))}
            {rows.length === 0 && <tr><td colSpan={8} className="text-muted">No server matches.</td></tr>}
          </tbody>
        </table>
      </div>
    </div>
  );
}

const TABS = [["map", "Map"], ["servers", "Servers"], ["sites", "Sites"]] as const;
type Tab = (typeof TABS)[number][0];

export default function Topology() {
  const [topo, setTopo] = useState<Topo | null>(null);
  const [err, setErr] = useState("");
  const [sp, setSp] = useSearchParams();
  const tab = (TABS.some(([k]) => k === sp.get("tab")) ? sp.get("tab") : "map") as Tab;
  const [kind, setKind] = useState<"all" | "site" | "cloud" | "problems">("all");
  const [site, setSite] = useState("");
  const [q, setQ] = useState("");
  const [sel, setSel] = useState<string | null>(null);
  useEffect(() => {
    const load = () => api<Topo>("/topology").then((r) => { setTopo(r); setErr(""); }).catch((e) => setErr(e.message));
    load(); const t = setInterval(load, 30000); return () => clearInterval(t);
  }, []);
  const all = topo?.sites ?? [];
  const shown = all.filter((s) => kind === "all" || (kind === "problems" ? s.health === "down" || s.health === "warning" : s.kind === kind));
  const counts = useMemo(() => {
    const c = { up: 0, warning: 0, down: 0, unknown: 0 } as Record<Status, number>;
    for (const n of topo?.graph.nodes ?? []) if (n.type !== "hub" && n.type !== "site" && n.type !== "cloud-region" && n.type !== "subnet" && n.type !== "public-ip") c[n.status]++;
    return c;
  }, [topo]);

  // Map filter: one site keeps its own node and everything reachable from it except through the hub.
  const graph = useMemo(() => {
    if (!topo) return { nodes: [], edges: [] };
    let { nodes, edges } = topo.graph;
    if (site) {
      const keep = new Set<string>(["hub", site]);
      let frontier = [site];
      while (frontier.length) {
        const next: string[] = [];
        for (const e of edges) for (const [a, b] of [[e.source, e.target], [e.target, e.source]])
          if (frontier.includes(a) && b !== "hub" && !keep.has(b) && !b.startsWith("site:")) { keep.add(b); next.push(b); }
        frontier = next;
      }
      nodes = nodes.filter((n) => keep.has(n.id));
      edges = edges.filter((e) => keep.has(e.source) && keep.has(e.target));
    }
    return { nodes, edges };
  }, [topo, site]);
  const siteNodes = (topo?.graph.nodes ?? []).filter((n) => n.type === "site" || n.type === "cloud-region");
  const findHit = () => {
    const s = q.trim().toLowerCase();
    if (!s) return;
    const hit = graph.nodes.find((n) => n.name.toLowerCase().includes(s) || n.detail.toLowerCase().includes(s));
    if (hit) setSel(hit.id);
  };
  const go = (k: Tab) => setSp(k === "map" ? {} : { tab: k }, { replace: true });

  return (
    <>
      <div className="page-header"><div><h1>Topology</h1>
        <p>Every server with its networks, public IP, databases, devices and cloud resources, linked to this monitoring server</p></div></div>
      <div className="tabs" style={{ marginBottom: 14 }}>
        {TABS.map(([k, l]) => <button key={k} className={`tab-btn${tab === k ? " active" : ""}`} onClick={() => go(k)}>{l}
          {topo && <span className="text-muted" style={{ marginLeft: 6, fontSize: 12 }}>{k === "map" ? topo.graph.nodes.length - 1 : k === "servers" ? topo.servers.length : all.length}</span>}</button>)}
      </div>
      {err && <div className="flash-messages"><div className="flash danger">{err}</div></div>}
      <div className="panel" style={{ marginBottom: 14 }}>
        <div className="panel-head" style={{ marginBottom: 0, flexWrap: "wrap", gap: 10 }}>
          {tab === "sites" ? (
            <div className="filter-chips">
              {([["all", `All sites (${all.length})`], ["site", `On-premises (${all.filter((s) => s.kind === "site").length})`], ["cloud", `Cloud (${all.filter((s) => s.kind === "cloud").length})`],
                 ["problems", `With problems (${all.filter((s) => s.health === "down" || s.health === "warning").length})`]] as const).map(([k, l]) => (
                <button key={k} type="button" className={`fchip${kind === k ? " active" : ""}`} onClick={() => setKind(k)}>{l}</button>))}
            </div>
          ) : (
            <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center" }}>
              {tab === "map" && (
                <select className="an-select" value={site} onChange={(e) => { setSite(e.target.value); setSel(null); }} aria-label="Site">
                  <option value="">All sites ({siteNodes.length})</option>
                  {siteNodes.map((n) => <option key={n.id} value={n.id}>{n.name}</option>)}
                </select>)}
              <input type="search" placeholder={tab === "map" ? "Find a server, IP, network or database…" : "Filter by name, IP, network, site…"} value={q}
                     onChange={(e) => setQ(e.target.value)} onKeyDown={(e) => { if (e.key === "Enter") findHit(); }} style={{ minWidth: 320 }} />
              {tab === "map" && q && <button type="button" className="btn btn-sm" onClick={findHit}>Find</button>}
            </div>)}
          <div style={{ display: "flex", gap: 14, fontSize: 12, flexWrap: "wrap" }}>
            {(["up", "warning", "down", "unknown"] as const).map((k) => <span key={k} style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
              <i style={{ width: 10, height: 10, borderRadius: 3, background: COLOR[k], display: "inline-block" }} />{k} {counts[k]}</span>)}
          </div>
        </div>
      </div>

      {!topo ? <div className="text-muted">Loading…</div> : tab === "map" ? (
        topo.graph.nodes.length <= 1 ? (
          <div className="panel"><div className="empty-chart" style={{ minHeight: 140 }}><b>Nothing to draw yet</b>
            Install the agent on a server, or add DVRs, network devices, cloud accounts or databases.</div></div>
        ) : (
          <div style={{ display: "grid", gridTemplateColumns: sel ? "minmax(0,1fr) minmax(260px,340px)" : "minmax(0,1fr)", gap: 14, alignItems: "start" }} className="topo-grid">
            <div className="panel" style={{ margin: 0, padding: 8 }}>
              <TopologyMap nodes={graph.nodes} edges={graph.edges} selected={sel} onSelect={setSel} height={620} />
              <div className="text-muted" style={{ fontSize: 11, padding: "0 8px 4px" }}>
                Drag to move · scroll to zoom · click a node for details. Border = status; dashed line = internet / no VPN check; dotted = database.</div>
            </div>
            {sel && <Details id={sel} topo={topo} onSelect={setSel} />}
          </div>)
      ) : tab === "servers" ? (
        <ServersTab servers={topo.servers} q={q} onMap={(id) => { setSel(id); setSite(""); go("map"); }} />
      ) : shown.length === 0 ? (
        <div className="panel"><div className="empty-chart" style={{ minHeight: 140 }}><b>Nothing to draw yet</b>
          Sites come from server locations, DVR hospitals, the Site of each network device and VPN tunnel, and cloud regions.</div></div>
      ) : (
        <>
          <div style={{ display: "flex", flexDirection: "column", alignItems: "center" }}>
            <div className="panel" style={{ padding: "10px 22px", display: "inline-flex", alignItems: "center", gap: 10, background: "var(--accent-soft)", margin: 0 }}>
              <span className="pulse" /><b>InfraPulse monitoring server</b><span className="text-muted" style={{ fontSize: 12 }}>checks run from here</span>
            </div>
            <div style={{ height: 18, borderLeft: "3px solid var(--border)" }} />
          </div>
          <div style={{ borderTop: "3px solid var(--border)", display: "grid", gridTemplateColumns: "repeat(auto-fill,minmax(min(300px, 100%),1fr))", gap: "0 14px" }}>
            {shown.map((s) => <SiteCard key={s.name} s={s} />)}
          </div>
        </>
      )}
    </>
  );
}
