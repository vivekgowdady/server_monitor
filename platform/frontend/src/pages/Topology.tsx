/**
 * Network → Topology: a workspace with a live map of every server and its networks, public IP, databases, devices and
 * cloud (toolbar, status filters, layouts, node sizes, saved positions, fullscreen, export), a per-server list, and site cards.
 */
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import Icon from "../components/Icon";
import TopologyMap, { TYPE_NAME, type MapHandle, type MapView, type TEdge, type TNode } from "../components/TopologyMap";
import TopologyWidgets from "../components/TopologyWidgets";
import TrafficTab from "../components/TrafficMap";
import { api } from "../lib/api";
import type { Summary } from "../lib/incidents";
import { fmtAgo } from "../lib/format";
import { useLive } from "../lib/live";
import { debounce, every } from "../lib/poll";
import { filterByStatus, filterByType, filterLinks, LARGE_GRAPH, LAYERS, liveState, LAYOUTS, LINK_FILTERS, loadPrefs, metricLines, NODE_SIZES, OVERLAYS, overlayLevel, overlayText, overlayValue, savePrefs, sizeScale, STRUCTURAL, summarize, topBy,
  type LayoutKind, type LinkFilter, type Metrics, type NodeSize, type Overlay, type Prefs } from "../lib/topology";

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
      <Health m={n.metrics} stale={n.status === "down"} />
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
      <div style={{ display: "flex", gap: 8, flexWrap: "wrap", marginTop: 12 }}>
        {n.link && <Link to={n.link} className="btn btn-sm">Open {TYPE_NAME[n.type]?.toLowerCase() ?? "page"} →</Link>}
        {srv && <Link to={`/network/topology?tab=traffic&server=${srv.table_name}`} className="btn btn-sm btn-ghost">Traffic map →</Link>}
      </div>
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

/** The map with its toolbar: zoom, fit, layout, node size, labels, saved layout, refresh, export and fullscreen. */
/** The overview in the map's corner: every node as a dot, the visible part as a box; click or drag to move there. */
function Minimap({ v, onCenter }: { v: MapView; onCenter: (x: number, y: number) => void }) {
  const W = 180, H = 112, pad = 8;
  const xs = v.points.map((p) => p.x), ys = v.points.map((p) => p.y);
  if (xs.length < 2) return null;
  const minX = Math.min(...xs), minY = Math.min(...ys);
  const bw = Math.max(1, Math.max(...xs) - minX), bh = Math.max(1, Math.max(...ys) - minY);
  const k = Math.min((W - 2 * pad) / bw, (H - 2 * pad) / bh);
  const ox = (W - bw * k) / 2 - minX * k, oy = (H - bh * k) / 2 - minY * k;
  // The visible part, clamped to the minimap so its outline always shows (whole map in view = the whole box).
  const rx0 = Math.max(1, v.view[0] * k + ox), ry0 = Math.max(1, v.view[1] * k + oy);
  const rx1 = Math.min(W - 1, v.view[2] * k + ox), ry1 = Math.min(H - 1, v.view[3] * k + oy);
  const go = (e: React.PointerEvent<SVGSVGElement>) => {
    const r = e.currentTarget.getBoundingClientRect();
    onCenter((e.clientX - r.left - ox) / k, (e.clientY - r.top - oy) / k);
  };
  return (
    <svg className="topo-minimap" width={W} height={H} role="img" aria-label="Minimap: click or drag to move the view"
         onPointerDown={(e) => { e.currentTarget.setPointerCapture(e.pointerId); go(e); }}
         onPointerMove={(e) => { if (e.buttons === 1) go(e); }}>
      {v.points.map((p, i) => <circle key={i} cx={p.x * k + ox} cy={p.y * k + oy} r={1.8} fill={p.color} />)}
      <rect x={Math.min(rx0, W - 5)} y={Math.min(ry0, H - 5)} width={Math.max(4, rx1 - rx0)} height={Math.max(4, ry1 - ry0)}
            fill="var(--accent)" fillOpacity={0.08} stroke="var(--accent)" strokeWidth={1.5} rx={2} />
    </svg>
  );
}

type Filters = { types: Set<string>; setTypes: (t: Set<string>) => void; links: LinkFilter; setLinks: (l: LinkFilter) => void; available: string[] };

function MapWorkspace({ nodes, edges, sel, onSelect, onRefresh, updated, failed, details, filters }: {
  nodes: TNode[]; edges: TEdge[]; sel: string | null; onSelect: (id: string | null) => void;
  onRefresh: () => void; updated: Date | null; failed: string; details: React.ReactNode; filters: Filters;
}) {
  const map = useRef<MapHandle>(null);
  const box = useRef<HTMLDivElement>(null);
  const [prefs, setPrefs] = useState<Prefs>(() => loadPrefs());
  const [relayout, setRelayout] = useState(0);
  const [full, setFull] = useState(false);
  const [note, setNote] = useState("");
  const [can, setCan] = useState({ undo: false, redo: false });
  const [mini, setMini] = useState<MapView | null>(null);
  useEffect(() => savePrefs(prefs), [prefs]);
  const [now, setNow] = useState(() => Date.now());    // for the badge to turn "stale" without a new load
  useEffect(() => every(() => setNow(Date.now()), 15000), []);
  const state = liveState(updated, !!failed, Math.max(now, updated?.getTime() ?? 0));
  // Ctrl+Z / Ctrl+Y (or Ctrl+Shift+Z) undo and redo node moves, unless typing in a field.
  useEffect(() => {
    const key = (e: KeyboardEvent) => {
      if (!(e.ctrlKey || e.metaKey) || (e.target as Element).closest?.("input, textarea, select, [contenteditable]")) return;
      const k = e.key.toLowerCase();
      if (k === "z" && !e.shiftKey) { e.preventDefault(); map.current?.undo(); }
      else if (k === "y" || (k === "z" && e.shiftKey)) { e.preventDefault(); map.current?.redo(); }
    };
    document.addEventListener("keydown", key);
    return () => document.removeEventListener("keydown", key);
  }, []);
  const activeFilters = filters.types.size + (filters.links !== "all" ? 1 : 0);
  useEffect(() => {
    const on = () => setFull(!!box.current && document.fullscreenElement === box.current);
    document.addEventListener("fullscreenchange", on);
    return () => document.removeEventListener("fullscreenchange", on);
  }, []);
  useEffect(() => { if (!note) return; const t = setTimeout(() => setNote(""), 2500); return () => clearTimeout(t); }, [note]);

  const set = (p: Partial<Prefs>) => setPrefs((old) => ({ ...old, ...p }));
  const saveLayout = () => {
    set({ layout: "manual", positions: { ...prefs.positions, ...map.current?.positions() } });
    setNote("Layout saved in this browser");
  };
  const resetLayout = () => { set({ positions: {} }); setRelayout((r) => r + 1); };
  const exportImage = () => {
    const img = map.current?.exportImage();
    if (!img) return;
    const a = document.createElement("a");
    a.href = img.url;
    a.download = `topology-${new Date().toISOString().slice(0, 10)}.${img.ext}`;
    a.click();
  };
  const toggleFull = () => {
    if (document.fullscreenElement) void document.exitFullscreen();
    else box.current?.requestFullscreen?.().catch(() => setNote("Fullscreen isn't available in this browser"));
  };
  const saved = Object.keys(prefs.positions).length > 0;

  return (
    <div ref={box} className={`topo-workspace${full ? " is-full" : ""}`}>
      <div className="panel topo-toolbar">
        <div className="topo-tools" role="toolbar" aria-label="Map view">
          <button type="button" className="btn btn-sm btn-ghost" title="Zoom in" aria-label="Zoom in" onClick={() => map.current?.zoomBy(1.25)}>+</button>
          <button type="button" className="btn btn-sm btn-ghost" title="Zoom out" aria-label="Zoom out" onClick={() => map.current?.zoomBy(0.8)}>−</button>
          <button type="button" className="btn btn-sm btn-ghost" title="Fit everything in view" onClick={() => map.current?.fit()}>Fit</button>
          <button type="button" className="btn btn-sm btn-ghost" title="Undo the last move (Ctrl+Z)" aria-label="Undo" disabled={!can.undo} onClick={() => map.current?.undo()}>↶</button>
          <button type="button" className="btn btn-sm btn-ghost" title="Redo (Ctrl+Y)" aria-label="Redo" disabled={!can.redo} onClick={() => map.current?.redo()}>↷</button>
          <span className="topo-sep" />
          <label className="topo-field">Show
            <select className="an-select" value={prefs.overlay} onChange={(e) => set({ overlay: e.target.value as Overlay })}
                    title="Colour nodes by their status, or by one reading">
              {OVERLAYS.map((o) => <option key={o.key} value={o.key}>{o.label}</option>)}
            </select></label>
          <label className="topo-field">Layout
            <select className="an-select" value={prefs.layout} onChange={(e) => set({ layout: e.target.value as LayoutKind })}
                    title={LAYOUTS.find((l) => l.key === prefs.layout)?.hint}>
              {LAYOUTS.map((l) => <option key={l.key} value={l.key} disabled={l.key === "manual" && !saved && prefs.layout !== "manual"}>{l.label}</option>)}
            </select></label>
          <label className="topo-field">Nodes
            <select className="an-select" value={prefs.size} onChange={(e) => set({ size: e.target.value as NodeSize })}>
              {NODE_SIZES.map((s) => <option key={s.key} value={s.key}>{s.label} · {s.px}px</option>)}
            </select></label>
          <label className="topo-field"><input type="checkbox" checked={prefs.labels} onChange={(e) => set({ labels: e.target.checked })} />Labels</label>
          <details className="topo-pop">
            <summary className="btn btn-sm btn-ghost">Layers</summary>
            <div className="topo-pop-body panel">
              {LAYERS.map((l) => (
                <label key={l.key} className="topo-field" style={{ color: "var(--text)" }}>
                  <input type="checkbox" checked={prefs.layers[l.key]} onChange={(e) => set({ layers: { ...prefs.layers, [l.key]: e.target.checked } })} />{l.label}</label>))}
              <div className="text-muted" style={{ fontSize: 11 }}>Traffic flow: links from devices that report network traffic move toward where the data goes.</div>
            </div>
          </details>
          <details className="topo-pop">
            <summary className={`btn btn-sm ${activeFilters ? "btn-primary" : "btn-ghost"}`}>Filters{activeFilters ? ` · ${activeFilters}` : ""}</summary>
            <div className="topo-pop-body panel" style={{ minWidth: 300 }}>
              <label className="topo-field" style={{ color: "var(--text)" }}>Connections
                <select className="an-select" style={{ minWidth: 180 }} value={filters.links} onChange={(e) => filters.setLinks(e.target.value as LinkFilter)}>
                  {LINK_FILTERS.map((f) => <option key={f.key} value={f.key}>{f.label}</option>)}</select></label>
              <div className="text-muted" style={{ fontSize: 11, textTransform: "uppercase", letterSpacing: ".6px", fontWeight: 700 }}>Device types</div>
              {filters.available.map((t) => (
                <label key={t} className="topo-field" style={{ color: "var(--text)" }}>
                  <input type="checkbox" checked={filters.types.has(t)} onChange={(e) => {
                    const n = new Set(filters.types); if (e.target.checked) n.add(t); else n.delete(t); filters.setTypes(n); }} />{TYPE_NAME[t] ?? t}</label>))}
              <div className="text-muted" style={{ fontSize: 11 }}>None ticked = every type.</div>
              {activeFilters > 0 && <button type="button" className="btn btn-sm btn-ghost" onClick={() => { filters.setTypes(new Set()); filters.setLinks("all"); }}>Clear filters</button>}
            </div>
          </details>
          <span className="topo-sep" />
          <button type="button" className="btn btn-sm btn-ghost" title="Keep every node where it is now (saved in this browser)" onClick={saveLayout}>Save layout</button>
          {prefs.layout === "manual" && saved &&
            <button type="button" className="btn btn-sm btn-ghost" title="Forget the saved positions" onClick={resetLayout}>Reset layout</button>}
          {note && <span className="text-muted" role="status" style={{ fontSize: 12 }}>{note}</span>}
        </div>
        <div className="topo-tools">
          <span className={`live-badge is-${state}`} role="status"
                title={state === "offline" ? `Couldn't refresh: ${failed}. Showing the map as it was; retrying every 30 s.`
                  : state === "stale" ? "No new data for over a minute (refreshes pause while the tab is hidden)"
                  : "Device status comes from the monitoring checks; the map refreshes on every alert change and every 30 s"}>
            <span className="pulse" />{state === "offline" ? "Offline" : state === "stale" ? "Stale" : "Live"}{updated ? ` · ${updated.toLocaleTimeString()}` : ""}</span>
          <button type="button" className="btn btn-sm btn-ghost" onClick={onRefresh}>Refresh</button>
          <button type="button" className="btn btn-sm btn-ghost" title={`Download the map as a picture (${nodes.length >= LARGE_GRAPH ? "PNG" : "SVG"})`} onClick={exportImage}>Export</button>
          <Link to="/network/diagram" className="btn btn-sm btn-ghost" title="Document this network in the diagram editor">Diagram</Link>
          <button type="button" className="btn btn-sm btn-ghost" onClick={toggleFull}>{full ? "Exit fullscreen" : "Fullscreen"}</button>
        </div>
      </div>
      {prefs.overlay !== "status" && <TopStrip nodes={nodes} overlay={prefs.overlay} sel={sel} onSelect={onSelect} />}
      <div style={{ display: "grid", gridTemplateColumns: sel ? "minmax(0,1fr) minmax(260px,340px)" : "minmax(0,1fr)", gap: 14, alignItems: "start" }} className="topo-grid">
        <div className="panel" style={{ margin: 0, padding: 8, position: "relative" }}>
          {nodes.length <= 1
            ? <div className="empty-chart" style={{ minHeight: 140 }}><b>Nothing matches</b>Clear the status filter or the filters, or choose another site.</div>
            : <TopologyMap ref={map} nodes={nodes} edges={edges} selected={sel} onSelect={onSelect} height={full ? window.innerHeight - 110 : 620}
                           layout={prefs.layout} scale={sizeScale(prefs.size)} labels={prefs.labels} overlay={prefs.overlay}
                           saved={prefs.positions} relayout={relayout} layers={prefs.layers} onView={setMini} onHistory={setCan} />}
          {prefs.layers.minimap && mini && nodes.length > 1 && <Minimap v={mini} onCenter={(x, y) => map.current?.centerOn(x, y)} />}
          <div className="text-muted" style={{ fontSize: 11, padding: "0 8px 4px" }}>
            Drag nodes to move them · scroll to zoom · click a node for details · click a legend entry to hide that type.
            Border = status; dashed line = internet / no VPN check; dotted = database.</div>
        </div>
        {details}
      </div>
    </div>
  );
}

const LEVEL_COLOR = { ok: "var(--green)", warn: "var(--yellow)", crit: "var(--red)" } as const;

/** With a reading chosen: its colour key and the five highest nodes (click one to select it). */
function TopStrip({ nodes, overlay, sel, onSelect }: { nodes: TNode[]; overlay: Overlay; sel: string | null; onSelect: (id: string) => void }) {
  const o = OVERLAYS.find((x) => x.key === overlay)!;
  const top = topBy(nodes, overlay);
  const devices = nodes.filter((n) => !STRUCTURAL.has(n.type));
  const measured = devices.filter((n) => overlayValue(n.metrics, overlay) != null).length;
  const unit = (v: number) => overlayText(v, overlay);
  return (
    <div className="panel topo-top">
      <span className="text-muted">{o.label}: {measured} of {devices.length} devices report it.</span>
      {o.zones && <span className="topo-key">
        <span><i style={{ background: LEVEL_COLOR.ok }} />below {unit(o.zones[0])}</span>
        <span><i style={{ background: LEVEL_COLOR.warn }} />{unit(o.zones[0])}+</span>
        <span><i style={{ background: LEVEL_COLOR.crit }} />{unit(o.zones[1])}+</span></span>}
      {top.length > 0 && <span className="topo-key">Highest
        {top.map(({ node, value }) => (
          <button key={node.id} type="button" className={`fchip${sel === node.id ? " active" : ""}`} onClick={() => onSelect(node.id)}>
            <i style={{ background: LEVEL_COLOR[overlayLevel(value, overlay)] }} />{node.name} · {unit(value)}</button>))}</span>}
    </div>
  );
}

/** A node's latest readings: bars for CPU / RAM / disk, then traffic, latency, ports, uptime, connections. */
function Health({ m, stale }: { m?: Metrics; stale: boolean }) {
  const bars = (["cpu", "ram", "disk"] as const).filter((k) => m?.[k] != null);
  const rest = metricLines(m && { ...m, cpu: undefined, ram: undefined, disk: undefined });
  if (!m || (!bars.length && !rest.length)) return null;
  return (
    <div style={{ marginBottom: 10 }}>
      <div className="text-muted" style={{ fontSize: 11, textTransform: "uppercase", letterSpacing: ".6px", fontWeight: 700, margin: "4px 0 6px" }}>
        {stale ? "Last reported" : "Health"}{m.at ? ` · ${fmtAgo(m.at)}` : ""}</div>
      {bars.map((k) => {
        const v = m[k]!;
        return (
          <div key={k} style={{ fontSize: 12, marginBottom: 6 }}>
            <div style={{ display: "flex", justifyContent: "space-between" }}><span className="text-muted">{k.toUpperCase()}</span><b>{overlayText(v, k)}</b></div>
            <div className="progress-bar" style={{ marginTop: 3 }}><div className="progress-fill" style={{ width: `${Math.min(v, 100)}%`, background: LEVEL_COLOR[overlayLevel(v, k)] }} /></div>
          </div>);
      })}
      {rest.map((l) => <div key={l} style={{ fontSize: 12, padding: "2px 0" }}>{l}</div>)}
    </div>
  );
}

const STATUS_LABEL: Record<Status, string> = { up: "Online", down: "Offline", warning: "Warning", unknown: "Unknown" };

const TABS = [["map", "Map"], ["traffic", "Traffic"], ["servers", "Servers"], ["sites", "Sites"]] as const;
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
  const [show, setShow] = useState<Set<Status>>(() => new Set());   // map status filter; empty = everything
  const [types, setTypes] = useState<Set<string>>(() => new Set());  // device types; empty = every type
  const [links, setLinks] = useState<LinkFilter>("all");
  const [alerts, setAlerts] = useState<number | null>(null);
  const [updated, setUpdated] = useState<Date | null>(null);
  const busy = useRef(false);
  const last = useRef("");
  const load = useCallback(() => {
    if (busy.current) return;           // a refresh is already on its way: don't stack requests on a slow server
    busy.current = true;
    api<Topo>("/topology").then((r) => {
      // Same answer as last time (the usual case): keep the old object so a large map isn't redrawn for nothing.
      const body = JSON.stringify(r);
      if (body !== last.current) { last.current = body; setTopo(r); }
      setErr(""); setUpdated(new Date());
    }).catch((e) => setErr(e.message || "network error")).finally(() => { busy.current = false; });
    api<Summary>("/incidents/summary").then((s) => setAlerts(s.open + s.acknowledged)).catch(() => setAlerts(null));
  }, []);
  useEffect(() => { load(); return every(load, 30000); }, [load]);
  // Live: an incident opening or closing means a status changed; a burst of them is one refresh.
  const soon = useMemo(() => debounce(load, 1500), [load]);
  useEffect(() => soon.cancel, [soon]);
  useLive("incidents", soon);
  const all = topo?.sites ?? [];
  const shown = all.filter((s) => kind === "all" || (kind === "problems" ? s.health === "down" || s.health === "warning" : s.kind === kind));
  const counts = useMemo(() => summarize(topo?.graph.nodes ?? [], topo?.graph.edges ?? []), [topo]);
  const toggleStatus = (k: Status) => {
    setShow((old) => { const n = new Set(old); if (n.has(k)) n.delete(k); else n.add(k); return n; });
    setSel(null);
  };

  // Map filter: one site keeps its own node and everything reachable from it except through the hub.
  const siteGraph = useMemo(() => {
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
  const graph = useMemo(() => {
    const t = filterByType(siteGraph.nodes, siteGraph.edges, types);
    const l = filterLinks(t.nodes, t.edges, links);
    return filterByStatus(l.nodes, l.edges, show);
  }, [siteGraph, types, links, show]);
  const available = useMemo(() => [...new Set(siteGraph.nodes.filter((n) => !STRUCTURAL.has(n.type)).map((n) => n.type))].sort(), [siteGraph]);
  /** From a widget: select the device on the map (clearing a status filter that hides it) and bring the map into view. */
  const showOnMap = (id: string) => {
    if (!graph.nodes.some((n) => n.id === id)) { setShow(new Set()); setTypes(new Set()); setLinks("all"); }
    setSel(id);
    document.querySelector(".topo-workspace")?.scrollIntoView({ behavior: "smooth", block: "start" });
  };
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
          {topo && k !== "traffic" && <span className="text-muted" style={{ marginLeft: 6, fontSize: 12 }}>{k === "map" ? topo.graph.nodes.length - 1 : k === "servers" ? topo.servers.length : all.length}</span>}</button>)}
      </div>
      {tab === "traffic" ? <TrafficTab server={sp.get("server") ?? ""} onServer={(t) => setSp(t ? { tab: "traffic", server: t } : { tab: "traffic" }, { replace: true })} /> : <>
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
          <div className="topo-summary">
            <span className="text-muted">{counts.devices} devices · {counts.connections} connections
              {alerts !== null && <> · <Link to="/incidents" style={{ color: alerts ? "var(--red)" : "inherit", fontWeight: alerts ? 700 : 400 }}>
                {alerts} open alert{alerts === 1 ? "" : "s"}</Link></>}</span>
            {(["up", "down", "warning", "unknown"] as const).map((k) => tab === "map" ? (
              <button key={k} type="button" className={`fchip topo-stat${show.has(k) ? " active" : ""}`} aria-pressed={show.has(k)}
                      title={show.has(k) ? `Show every status again` : `Show only ${STATUS_LABEL[k].toLowerCase()} devices`} onClick={() => toggleStatus(k)}>
                <i style={{ background: COLOR[k] }} />{STATUS_LABEL[k]} {counts[k]}</button>
            ) : (
              <span key={k} className="topo-stat"><i style={{ background: COLOR[k] }} />{STATUS_LABEL[k]} {counts[k]}</span>))}
          </div>
        </div>
      </div>

      {!topo ? (err
        ? <div className="panel"><div className="empty-chart" style={{ minHeight: 140 }}><b>Couldn't load the topology</b>
            {err}<button type="button" className="btn btn-sm" style={{ marginTop: 10 }} onClick={load}>Try again</button></div></div>
        : <div className="panel"><div className="empty-chart" style={{ minHeight: 140 }} role="status"><b>Loading the topology…</b>Servers, networks, devices and cloud resources</div></div>)
      : tab === "map" ? (
        topo.graph.nodes.length <= 1 ? (
          <div className="panel"><div className="empty-chart" style={{ minHeight: 140 }}><b>Nothing to draw yet</b>
            Install the agent on a server, or add DVRs, network devices, cloud accounts or databases.</div></div>
        ) : (
          <>
            <MapWorkspace nodes={graph.nodes} edges={graph.edges} sel={sel} onSelect={setSel} onRefresh={load} updated={updated} failed={err}
                          filters={{ types, setTypes, links, setLinks, available }}
                          details={sel && <Details id={sel} topo={topo} onSelect={setSel} />} />
            <TopologyWidgets nodes={siteGraph.nodes} edges={siteGraph.edges} alerts={alerts} onSelect={showOnMap} />
          </>)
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
      </>}
    </>
  );
}
