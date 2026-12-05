/**
 * Topology workspace: layouts, filters, counts and saved preferences for the
 * Network → Topology map. Pure functions (no React, no ECharts) so they can be
 * unit-tested; the map component turns their results into a chart.
 */

import { fmtDuration, fmtKbs, level } from "./format";

export type Status = "up" | "down" | "warning" | "unknown";
/** Last readings of one node, as GET /api/topology reports them; a key is missing when it wasn't measured. */
export type Metrics = {
  cpu?: number; ram?: number; disk?: number; rx_kbs?: number; tx_kbs?: number; uptime_secs?: number;
  latency_ms?: number; loss_pct?: number; util_pct?: number; ports_up?: number; ports?: number;
  connections?: number; max_connections?: number; tps?: number; cache_hit?: number; at?: string;
};
export type GNode = { id: string; type: string; status: Status; name: string; detail: string; metrics?: Metrics };
export type GEdge = { source: string; target: string };
export type Pos = [number, number];

/** Nodes that structure the map (the hub, sites, networks) rather than being monitored devices. */
export const STRUCTURAL = new Set(["hub", "site", "cloud-region", "subnet", "public-ip"]);

export type LayoutKind = "force" | "hierarchy" | "circular" | "grid" | "manual";
export const LAYOUTS: { key: LayoutKind; label: string; hint: string }[] = [
  { key: "force", label: "Automatic", hint: "Connected devices pull together" },
  { key: "hierarchy", label: "Hierarchical", hint: "Monitoring server → sites → servers → devices, top to bottom" },
  { key: "circular", label: "Circular", hint: "Every node on a circle" },
  { key: "grid", label: "Grid", hint: "Rows grouped by type" },
  { key: "manual", label: "Manual", hint: "Drag nodes where you want them, then save the layout" },
];

/** Node sizes; Medium (44 px) is the map's normal size and the others scale every node type by the same factor. */
export type NodeSize = "xs" | "sm" | "md" | "lg" | "xl";
export const NODE_SIZES: { key: NodeSize; label: string; px: number }[] = [
  { key: "xs", label: "Extra small", px: 24 }, { key: "sm", label: "Small", px: 32 }, { key: "md", label: "Medium", px: 44 },
  { key: "lg", label: "Large", px: 56 }, { key: "xl", label: "Extra large", px: 72 },
];
export const sizeScale = (s: NodeSize): number => (NODE_SIZES.find((x) => x.key === s)?.px ?? 44) / 44;

/** Parent of each node on a shortest path from the hub (the hub and unreachable nodes have none). */
export function parents(nodes: GNode[], edges: GEdge[], root = "hub"): Map<string, string> {
  const adj = new Map<string, string[]>();
  for (const e of edges) {
    (adj.get(e.source) ?? adj.set(e.source, []).get(e.source)!).push(e.target);
    (adj.get(e.target) ?? adj.set(e.target, []).get(e.target)!).push(e.source);
  }
  const out = new Map<string, string>();
  if (!nodes.some((n) => n.id === root)) return out;
  const seen = new Set([root]);
  let frontier = [root];
  while (frontier.length) {
    const next: string[] = [];
    for (const a of frontier) for (const b of adj.get(a) ?? []) if (!seen.has(b)) { seen.add(b); out.set(b, a); next.push(b); }
    frontier = next;
  }
  return out;
}

/** Layered tree: the hub on top, then each hop from it one row lower; children sit under their parent. */
export function hierarchyLayout(nodes: GNode[], edges: GEdge[], width: number, height: number): Map<string, Pos> {
  const par = parents(nodes, edges);
  const depth = new Map<string, number>();
  const depthOf = (id: string): number => {
    if (depth.has(id)) return depth.get(id)!;
    const p = par.get(id);
    const d = p === undefined ? (id === "hub" ? 0 : -1) : depthOf(p) + 1;
    depth.set(id, d);
    return d;
  };
  const rows: string[][] = [];
  const orphans: string[] = [];
  for (const n of nodes) { const d = depthOf(n.id); if (d < 0) orphans.push(n.id); else (rows[d] ??= []).push(n.id); }
  if (orphans.length) rows.push(orphans);                     // not connected to the hub: a last row of their own
  // Order each row by its parents' order so lines don't cross more than they must.
  const order = new Map<string, number>();
  rows.forEach((row) => {
    row.sort((a, b) => (order.get(par.get(a) ?? "") ?? 0) - (order.get(par.get(b) ?? "") ?? 0));
    row.forEach((id, i) => order.set(id, i));
  });
  const out = new Map<string, Pos>();
  const widest = Math.max(1, ...rows.map((r) => r.length));
  const span = Math.max(width, widest * 70);                  // at least 70 px between neighbours
  const rowGap = Math.max(90, height / Math.max(1, rows.length));
  rows.forEach((row, d) => row.forEach((id, i) => out.set(id, [((i + 0.5) / row.length) * span, d * rowGap])));
  return out;
}

/**
 * Force-directed layout (Fruchterman-Reingold): linked nodes pull together, all nodes push apart, a light pull
 * keeps the graph round. Runs to completion here, so the map gets finished positions that always fit the view
 * (the chart's own live force layout lets nodes drift off the canvas). Deterministic: the same network gives the
 * same picture. `seeds` keeps known nodes near where they were. O(n² × iterations), with fewer iterations for
 * bigger networks (about 60 M steps at most).
 */
export function forceLayout(nodes: GNode[], edges: GEdge[], width: number, height: number, seeds?: Map<string, Pos>): Map<string, Pos> {
  const n = nodes.length;
  const out = new Map<string, Pos>();
  if (n === 0) return out;
  const index = new Map(nodes.map((x, i) => [x.id, i]));
  const start = hierarchyLayout(nodes, edges, width, height);
  const px = new Float64Array(n), py = new Float64Array(n);
  nodes.forEach((x, i) => {
    const p = seeds?.get(x.id) ?? start.get(x.id) ?? [0, 0];
    px[i] = p[0] + (i % 7) * 0.37;                // nudge apart nodes that start on the same spot
    py[i] = p[1] + (i % 5) * 0.29;
  });
  const links: [number, number][] = [];
  for (const e of edges) {
    const a = index.get(e.source), b = index.get(e.target);
    if (a !== undefined && b !== undefined && a !== b) links.push([a, b]);
  }
  const k = Math.max(40, Math.sqrt((Math.max(width, 400) * Math.max(height, 300)) / n) * 0.75);   // ideal spacing
  const iterations = Math.max(40, Math.min(300, Math.round(6e7 / (n * n + 1))));
  const dx = new Float64Array(n), dy = new Float64Array(n);
  let temp = Math.max(width, height) / 8;
  // The pull toward the middle is weaker sideways on a wide canvas, so the map takes the canvas's shape
  // instead of a circle that would have to be shrunk to fit the height.
  const gravity = 0.05 * (k / 40);
  const squash = Math.min(1, Math.max(0.25, (height / Math.max(width, 1)) ** 2));
  for (let it = 0; it < iterations; it++) {
    dx.fill(0); dy.fill(0);
    for (let i = 0; i < n; i++) for (let j = i + 1; j < n; j++) {
      const vx = px[i] - px[j], vy = py[i] - py[j];
      const f = (k * k) / Math.max(vx * vx + vy * vy, 0.01);
      dx[i] += vx * f; dy[i] += vy * f; dx[j] -= vx * f; dy[j] -= vy * f;
    }
    for (const [a, b] of links) {
      const vx = px[a] - px[b], vy = py[a] - py[b];
      const f = (Math.sqrt(vx * vx + vy * vy) / k) * 0.55;     // softer than textbook, so shared neighbours don't stack
      dx[a] -= vx * f; dy[a] -= vy * f; dx[b] += vx * f; dy[b] += vy * f;
    }
    let cx = 0, cy = 0;
    for (let i = 0; i < n; i++) { cx += px[i]; cy += py[i]; }
    cx /= n; cy /= n;
    for (let i = 0; i < n; i++) {
      const gx = dx[i] - (px[i] - cx) * gravity * squash, gy = dy[i] - (py[i] - cy) * gravity;
      const len = Math.sqrt(gx * gx + gy * gy);
      if (len > 0) { const step = Math.min(len, temp) / len; px[i] += gx * step; py[i] += gy * step; }
    }
    temp = Math.max(1, temp * 0.96);
  }
  nodes.forEach((x, i) => out.set(x.id, [Math.round(px[i] * 10) / 10, Math.round(py[i] * 10) / 10]));
  return out;
}

/** Every node on one circle, in hierarchy order so a site's nodes sit together. */
export function circularLayout(nodes: GNode[], edges: GEdge[], width: number, height: number): Map<string, Pos> {
  const rows = hierarchyLayout(nodes, edges, width, height);
  const order = [...nodes].sort((a, b) => {
    const pa = rows.get(a.id)!, pb = rows.get(b.id)!;
    return pa[1] - pb[1] || pa[0] - pb[0];
  });
  const r = Math.max(Math.min(width, height) / 2, (order.length * 60) / (2 * Math.PI));   // at least 60 px apart
  const out = new Map<string, Pos>();
  order.forEach((x, i) => {
    const a = (2 * Math.PI * i) / order.length - Math.PI / 2;
    out.set(x.id, [Math.round(r * Math.cos(a) * 10) / 10, Math.round(r * Math.sin(a) * 10) / 10]);
  });
  return out;
}

/** Rows of nodes, grouped by type in the order the types first appear. */
export function gridLayout(nodes: GNode[], width: number): Map<string, Pos> {
  const types: string[] = [];
  for (const n of nodes) if (!types.includes(n.type)) types.push(n.type);
  const sorted = [...nodes].sort((a, b) => types.indexOf(a.type) - types.indexOf(b.type));
  const cols = Math.max(1, Math.ceil(Math.sqrt(sorted.length * Math.max(1, width / 600))));
  const out = new Map<string, Pos>();
  sorted.forEach((n, i) => out.set(n.id, [(i % cols) * 110, Math.floor(i / cols) * 90]));
  return out;
}

/**
 * Keep the nodes `match` picks, plus everything on their way to the hub (site, network...) so they stay
 * attached, and the links between kept nodes.
 */
export function keepWithPath<N extends GNode, E extends GEdge>(nodes: N[], edges: E[], match: (n: N) => boolean): { nodes: N[]; edges: E[] } {
  const par = parents(nodes, edges);
  const keep = new Set<string>(["hub"]);
  for (const n of nodes) {
    if (!match(n)) continue;
    for (let id: string | undefined = n.id; id !== undefined && !keep.has(id); id = par.get(id)) keep.add(id);
  }
  return { nodes: nodes.filter((n) => keep.has(n.id)), edges: edges.filter((e) => keep.has(e.source) && keep.has(e.target)) };
}

/**
 * Keep the devices whose status is in `show`, with their path to the hub. Structural nodes are never matched
 * on their own. An empty `show` keeps everything.
 */
export function filterByStatus<N extends GNode, E extends GEdge>(nodes: N[], edges: E[], show: Set<Status>): { nodes: N[]; edges: E[] } {
  if (show.size === 0) return { nodes, edges };
  return keepWithPath(nodes, edges, (n) => !STRUCTURAL.has(n.type) && show.has(n.status));
}

/** Keep devices of the chosen types (with their path to the hub). An empty set keeps everything. */
export function filterByType<N extends GNode, E extends GEdge>(nodes: N[], edges: E[], types: Set<string>): { nodes: N[]; edges: E[] } {
  if (types.size === 0) return { nodes, edges };
  return keepWithPath(nodes, edges, (n) => !STRUCTURAL.has(n.type) && types.has(n.type));
}

/** Which connections to show: every one, failed only (status down), or one kind of network. */
export type LinkFilter = "all" | "failed" | "lan" | "wan" | "vpn";
export const LINK_FILTERS: { key: LinkFilter; label: string }[] = [
  { key: "all", label: "All connections" }, { key: "failed", label: "Failed only" }, { key: "lan", label: "LAN (private networks)" },
  { key: "wan", label: "Internet (public IPs)" }, { key: "vpn", label: "VPN tunnels" },
];

type KindEdge = GEdge & { kind?: string; status?: string | null };
const linkMatches = (e: KindEdge, f: LinkFilter) =>
  f === "failed" ? e.status === "down" : f === "lan" ? e.kind === "lan" : f === "wan" ? e.kind === "wan" : f === "vpn" ? e.kind === "uplink" && !!e.status : true;

/** Keep the matching connections, their two ends, and those ends' path to the hub. */
export function filterLinks<N extends GNode, E extends KindEdge>(nodes: N[], edges: E[], f: LinkFilter): { nodes: N[]; edges: E[] } {
  if (f === "all") return { nodes, edges };
  const ends = new Set<string>();
  for (const e of edges) if (linkMatches(e, f)) { ends.add(e.source); ends.add(e.target); }
  return keepWithPath(nodes, edges, (n) => ends.has(n.id));
}

export type Flow = { dir: 1 | -1; kbs: number; ms: number; text: string };

/**
 * Traffic on the map: each device that reports network in / out puts its traffic on the link toward the
 * monitoring core (its parent on the path to the hub). `dir` 1 means the data runs from the link's source to its
 * target. Animation period by volume: ≥ 1 MB/s fast, ≥ 64 KB/s medium, slower below; under 0.5 KB/s nothing.
 * Keyed by "source>target".
 */
export function trafficFlows(nodes: GNode[], edges: GEdge[]): Map<string, Flow> {
  const par = parents(nodes, edges);
  const out = new Map<string, Flow>();
  const has = new Set(edges.map((e) => `${e.source}>${e.target}`));
  for (const n of nodes) {
    const m = n.metrics;
    if (STRUCTURAL.has(n.type) || !m || (m.rx_kbs == null && m.tx_kbs == null)) continue;
    const p = par.get(n.id);
    if (p === undefined) continue;
    const rx = m.rx_kbs ?? 0, tx = m.tx_kbs ?? 0, kbs = rx + tx;
    if (kbs < 0.5) continue;
    const key = has.has(`${p}>${n.id}`) ? `${p}>${n.id}` : has.has(`${n.id}>${p}`) ? `${n.id}>${p}` : null;
    if (!key) continue;
    const intoNode = rx >= tx;                              // mostly downloading: data runs toward the device
    const nodeIsTarget = key.endsWith(`>${n.id}`);
    out.set(key, { dir: intoNode === nodeIsTarget ? 1 : -1, kbs, ms: kbs >= 1024 ? 700 : kbs >= 64 ? 1400 : 2400,
                   text: `↓ ${fmtKbs(rx)} ↑ ${fmtKbs(tx)}` });
  }
  return out;
}

export type Counts = { devices: number; connections: number } & Record<Status, number>;

/** Monitored devices by status, and the number of links between nodes. */
export function summarize(nodes: GNode[], edges: GEdge[]): Counts {
  const c: Counts = { devices: 0, connections: edges.length, up: 0, down: 0, warning: 0, unknown: 0 };
  for (const n of nodes) if (!STRUCTURAL.has(n.type)) { c.devices++; c[n.status]++; }
  return c;
}

/** Map layers that can be switched off. */
export type Layer = "links" | "status" | "flow" | "flowText" | "addresses" | "minimap";
export const LAYERS: { key: Layer; label: string }[] = [
  { key: "links", label: "Connections" }, { key: "status", label: "Status borders" }, { key: "flow", label: "Traffic flow (animated)" },
  { key: "flowText", label: "Traffic values" }, { key: "addresses", label: "Addresses in labels" }, { key: "minimap", label: "Minimap" },
];
export type Prefs = { layout: LayoutKind; size: NodeSize; labels: boolean; overlay: Overlay; positions: Record<string, Pos>; layers: Record<Layer, boolean> };
export const DEFAULT_LAYERS: Record<Layer, boolean> = { links: true, status: true, flow: true, flowText: false, addresses: false, minimap: true };
export const DEFAULT_PREFS: Prefs = { layout: "force", size: "md", labels: true, overlay: "status", positions: {}, layers: DEFAULT_LAYERS };
const KEY = "infrapulse.topology";

/** This browser's map settings (layout, node size, labels, saved positions). */
export function loadPrefs(storage: Pick<Storage, "getItem"> | undefined = globalThis.localStorage): Prefs {
  try {
    const p = JSON.parse(storage?.getItem(KEY) ?? "{}") as Partial<Prefs>;
    return {
      layout: LAYOUTS.some((l) => l.key === p.layout) ? p.layout! : DEFAULT_PREFS.layout,
      size: NODE_SIZES.some((s) => s.key === p.size) ? p.size! : DEFAULT_PREFS.size,
      labels: typeof p.labels === "boolean" ? p.labels : DEFAULT_PREFS.labels,
      overlay: OVERLAYS.some((o) => o.key === p.overlay) ? p.overlay! : DEFAULT_PREFS.overlay,
      layers: Object.fromEntries(LAYERS.map(({ key }) => [key, typeof p.layers?.[key] === "boolean" ? p.layers[key] : DEFAULT_LAYERS[key]])) as Record<Layer, boolean>,
      positions: Object.fromEntries(Object.entries(p.positions ?? {}).filter(([, v]) =>
        Array.isArray(v) && v.length === 2 && v.every((x) => typeof x === "number" && isFinite(x)))) as Record<string, Pos>,
    };
  } catch {
    return { ...DEFAULT_PREFS, layers: { ...DEFAULT_LAYERS } };
  }
}

export function savePrefs(p: Prefs, storage: Pick<Storage, "setItem"> | undefined = globalThis.localStorage): void {
  try { storage?.setItem(KEY, JSON.stringify(p)); } catch { /* storage full or blocked: settings just don't persist */ }
}

/** What the map colours nodes by: their status, or one measured value against warning / critical zones. */
export type Overlay = "status" | "cpu" | "ram" | "disk" | "traffic" | "latency" | "loss";
export const OVERLAYS: { key: Overlay; label: string; zones?: [number, number] }[] = [
  { key: "status", label: "Status" },
  { key: "cpu", label: "CPU", zones: [60, 85] },           // same zones as the server pages
  { key: "ram", label: "RAM", zones: [80, 95] },
  { key: "disk", label: "Disk", zones: [85, 95] },
  { key: "traffic", label: "Traffic" },
  { key: "latency", label: "Latency", zones: [100, 300] },
  { key: "loss", label: "Packet loss", zones: [1, 5] },
];

export function overlayValue(m: Metrics | undefined, o: Overlay): number | null {
  if (!m) return null;
  switch (o) {
    case "cpu": return m.cpu ?? null;
    case "ram": return m.ram ?? null;
    case "disk": return m.disk ?? null;
    case "latency": return m.latency_ms ?? null;
    case "loss": return m.loss_pct ?? null;
    case "traffic": return m.rx_kbs == null && m.tx_kbs == null ? null : (m.rx_kbs ?? 0) + (m.tx_kbs ?? 0);
    default: return null;
  }
}

export function overlayText(v: number, o: Overlay): string {
  if (o === "traffic") return fmtKbs(v);
  if (o === "latency") return `${v < 10 ? v.toFixed(1) : Math.round(v)} ms`;
  return `${o === "loss" && v > 0 && v < 1 ? v.toFixed(1) : Math.round(v)}%`;
}

export function overlayLevel(v: number | null, o: Overlay): "ok" | "warn" | "crit" {
  return level(v, OVERLAYS.find((x) => x.key === o)?.zones);
}

/** The `n` nodes with the highest value for the overlay (busiest, slowest, fullest...). */
export function topBy<N extends GNode>(nodes: N[], o: Overlay, n = 5): { node: N; value: number }[] {
  if (o === "status") return [];
  return nodes.flatMap((node) => { const value = overlayValue(node.metrics, o); return value == null ? [] : [{ node, value }]; })
    .sort((a, b) => b.value - a.value).slice(0, n);
}

/** A node's readings as short lines ("CPU 42% · RAM 71% · Disk 91%", "In 10.0 KB/s · Out 1.0 KB/s"...). */
export function metricLines(m: Metrics | undefined): string[] {
  if (!m) return [];
  const pct = (label: string, v?: number) => (v == null ? "" : `${label} ${Math.round(v)}%`);
  const join = (...xs: string[]) => xs.filter(Boolean).join(" · ");
  return [
    join(pct("CPU", m.cpu), pct("RAM", m.ram), pct("Disk", m.disk)),
    join(m.rx_kbs == null ? "" : `In ${fmtKbs(m.rx_kbs)}`, m.tx_kbs == null ? "" : `Out ${fmtKbs(m.tx_kbs)}`,
         m.util_pct == null ? "" : `busiest port ${Math.round(m.util_pct)}%`),
    join(m.latency_ms == null ? "" : `Latency ${overlayText(m.latency_ms, "latency")}`, m.loss_pct == null ? "" : `Loss ${overlayText(m.loss_pct, "loss")}`),
    join(m.ports == null ? "" : `Ports up ${m.ports_up ?? 0}/${m.ports}`, m.uptime_secs == null ? "" : `Up ${fmtDuration(m.uptime_secs)}`),
    join(m.connections == null ? "" : `Connections ${m.connections}${m.max_connections ? `/${m.max_connections}` : ""}`,
         m.tps == null ? "" : `${m.tps} tps`, m.cache_hit == null ? "" : `cache hit ${Math.round(m.cache_hit)}%`),
  ].filter(Boolean);
}
