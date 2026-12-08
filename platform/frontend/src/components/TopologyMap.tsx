/** Network → Topology map: the monitoring hub, sites, servers, their subnets / public IPs, databases, devices and cloud. */
import * as echarts from "echarts/core";
import { GraphChart } from "echarts/charts";
import { LegendComponent, TooltipComponent } from "echarts/components";
import { CanvasRenderer, SVGRenderer } from "echarts/renderers";
import { forwardRef, useEffect, useImperativeHandle, useRef, useState } from "react";
import { busiestFlows, circularLayout, crowdScale, DEFAULT_LAYERS, LARGE_GRAPH, showsLabel, forceLayout, gridLayout, hierarchyLayout, metricLines, trafficFlows, type Flow, type Layer, overlayLevel, overlayText, overlayValue, type LayoutKind, type Metrics, type Overlay, type Pos } from "../lib/topology";
import { fixZoomedPointer } from "../lib/zoomPointer";
import { token } from "./EChart";
import { nodeSymbol } from "./topologyIcons";

echarts.use([GraphChart, LegendComponent, TooltipComponent, SVGRenderer, CanvasRenderer]);

export type TNode = { id: string; type: string; name: string; status: "up" | "down" | "warning" | "unknown"; detail: string; link: string | null; engine?: string; metrics?: Metrics };
export type TEdge = { source: string; target: string; kind: string; status: string | null; label: string; metrics?: Metrics };

/** Legend groups, in order; each node type belongs to one. Sizes are for the Medium node size. */
export const CATEGORIES: { name: string; color: string; size: number; types: string[] }[] = [
  { name: "Monitoring server", color: "--accent", size: 46, types: ["hub"] },
  { name: "Sites & cloud regions", color: "--g-violet-b", size: 34, types: ["site", "cloud-region"] },
  { name: "Servers", color: "--g-ocean-b", size: 26, types: ["server"] },
  { name: "Networks", color: "--g-mint-b", size: 20, types: ["subnet"] },
  { name: "Public IPs", color: "--g-sunset-b", size: 20, types: ["public-ip"] },
  { name: "Databases", color: "--g-pink-b", size: 24, types: ["database"] },
  { name: "Cloud resources", color: "--g-violet-a", size: 22, types: ["ec2", "rds"] },
  { name: "Devices & DVRs", color: "--yellow", size: 22, types: [] },     // everything else
];
const catOf = (type: string) => { const i = CATEGORIES.findIndex((c) => c.types.includes(type)); return i < 0 ? CATEGORIES.length - 1 : i; };
const STATUS: Record<string, string> = { up: "--green", down: "--red", warning: "--yellow", unknown: "--text-muted" };
const LEVEL: Record<string, string> = { ok: "--green", warn: "--yellow", crit: "--red" };
export const TYPE_NAME: Record<string, string> = { hub: "Monitoring server", site: "Site", "cloud-region": "Cloud region", server: "Server", subnet: "Network",
  "public-ip": "Public IP", database: "Database", ec2: "EC2 instance", rds: "RDS database", dvr: "DVR / NVR", router: "Router", switch: "Switch",
  firewall: "Firewall", access_point: "Access point", camera: "Camera", printer: "Printer", ups: "UPS", device: "Device", other: "Device" };

/** What the workspace toolbar can do to the map. */
export type MapHandle = {
  zoomBy: (factor: number) => void;
  fit: () => void;
  /** The map as a picture: SVG, or PNG for a large map (drawn on a canvas); null before it is drawn. */
  exportImage: () => { url: string; ext: "svg" | "png" } | null;
  /** Where every node is now (data coordinates), for saving a manual layout. */
  positions: () => Record<string, Pos>;
  /** Pan so this data point is in the middle (minimap clicks). */
  centerOn: (x: number, y: number) => void;
  /** Step back / forward through node moves. */
  undo: () => void;
  redo: () => void;
};

/** What the minimap draws: every node (data coordinates, status colour) and the part of the map in view. */
export type MapView = { points: { x: number; y: number; color: string }[]; view: [number, number, number, number] };

type Props = {
  nodes: TNode[]; edges: TEdge[]; selected: string | null; onSelect: (id: string | null) => void; height: number;
  layout?: LayoutKind;
  /** Node size factor: 1 = Medium. */
  scale?: number;
  labels?: boolean;
  /** Colour borders by this reading instead of status, and show its value under each label. */
  overlay?: Overlay;
  /** Saved positions for the manual layout. */
  saved?: Record<string, Pos>;
  /** Change it to lay the map out again from scratch (e.g. after resetting a manual layout). */
  relayout?: number;
  layers?: Record<Layer, boolean>;
  /** After every draw, pan, zoom or drag: for the minimap. */
  onView?: (v: MapView) => void;
  /** Whether undo / redo are possible now. */
  onHistory?: (h: { undo: boolean; redo: boolean }) => void;
};

const IPV4 = /\b(?:\d{1,3}\.){3}\d{1,3}\b/;
const reducedMotion = () => typeof matchMedia !== "undefined" && matchMedia("(prefers-reduced-motion: reduce)").matches;

/** Whether any node moved more than half a unit between two snapshots. */
function moved(a: Map<string, Pos>, b: Map<string, Pos>): boolean {
  if (a.size !== b.size) return true;
  for (const [id, p] of a) { const q = b.get(id); if (!q || Math.abs(p[0] - q[0]) > 0.5 || Math.abs(p[1] - q[1]) > 0.5) return true; }
  return false;
}

type Animatable = { style: { lineDashOffset?: number }; stopAnimation?: (scope?: string) => void;
  animate: (key: string, loop: boolean) => { when: (ms: number, to: object) => { start: () => void } } };
type EdgeData = { count(): number; getItemGraphicEl(i: number): { childOfName?: (n: string) => Animatable } | undefined; getRawDataItem(i: number): { flow?: Flow } };

/**
 * Traffic animation: each flowing link's dashes march toward where the data goes, one dash period per `ms`,
 * through the chart's own animation loop (no extra redraws of the chart). Restarted after every draw.
 */
function animateFlows(c: echarts.ECharts, on: boolean) {
  try {
    const edata = (c as unknown as { getModel(): { getSeriesByIndex(i: number): { getEdgeData(): EdgeData } | undefined } })
      .getModel().getSeriesByIndex(0)?.getEdgeData();
    if (!edata) return;
    for (let i = 0; i < edata.count(); i++) {
      const line = edata.getItemGraphicEl(i)?.childOfName?.("line");
      if (!line) continue;
      line.stopAnimation?.("style");
      const f = edata.getRawDataItem(i)?.flow;
      if (!on || !f) continue;
      line.style.lineDashOffset = 0;
      line.animate("style", true).when(f.ms, { lineDashOffset: -12 * f.dir }).start();
    }
  } catch { /* chart internals changed: the map still works, just without moving dashes */ }
}

type ModelData = { count(): number; getId(i: number): string; getItemLayout(i: number): [number, number] };
function readPositions(c: echarts.ECharts): Map<string, Pos> {
  const pos = new Map<string, Pos>();
  try {
    const data = (c as unknown as { getModel(): { getSeriesByIndex(i: number): { getData(): ModelData } | undefined } })
      .getModel().getSeriesByIndex(0)?.getData();
    if (data) for (let i = 0; i < data.count(); i++) { const l = data.getItemLayout(i); if (l && isFinite(l[0])) pos.set(data.getId(i), [l[0], l[1]]); }
  } catch { /* not drawn yet */ }
  return pos;
}

const TopologyMap = forwardRef<MapHandle, Props>(function TopologyMap(
  { nodes, edges, selected, onSelect, height, layout = "force", scale = 1, labels = true, overlay = "status", saved, relayout = 0,
    layers = DEFAULT_LAYERS, onView, onHistory }, handle) {
  const ref = useRef<HTMLDivElement>(null);
  // A large map is drawn on a canvas (SVG with thousands of elements blocks the page); switching renderer
  // means a new chart, so it only happens when the map crosses LARGE_GRAPH.
  const big = nodes.length >= LARGE_GRAPH;
  const chart = useRef<echarts.ECharts | null>(null);
  const drawn = useRef<string | null>(null);     // layout + relayout of the last full draw
  const select = useRef(onSelect);
  select.current = onSelect;
  const [fitReq, setFitReq] = useState(0);      // bumped by fit(): redraw framed around every node
  const fitDone = useRef(0);
  // Undo / redo: snapshots of node positions, one per drag; `forced` is applied on the next draw.
  const hist = useRef<{ list: Map<string, Pos>[]; at: number }>({ list: [], at: 0 });
  const forced = useRef<Map<string, Pos> | null>(null);
  const [tick, setTick] = useState(0);
  const view = useRef(onView);
  view.current = onView;
  const history = useRef(onHistory);
  history.current = onHistory;
  const tellHistory = () => history.current?.({ undo: hist.current.at > 0, redo: hist.current.at < hist.current.list.length - 1 });
  const frame = useRef(0);
  /** Minimap data, at most once per animation frame. */
  const tellView = () => {
    cancelAnimationFrame(frame.current);
    frame.current = requestAnimationFrame(() => {
      const c = chart.current;
      if (!c || !view.current) return;
      try {
        const a = c.convertFromPixel({ seriesIndex: 0 }, [0, 0]) as number[];
        const b = c.convertFromPixel({ seriesIndex: 0 }, [c.getWidth(), c.getHeight() - 40]) as number[];
        const pos = readPositions(c);
        const color = new Map(nodesRef.current.map((n) => [n.id, token(STATUS[n.status])]));
        view.current({ points: [...pos].map(([id, [x, y]]) => ({ x, y, color: color.get(id) ?? token("--text-muted") })),
                       view: [Math.min(a[0], b[0]), Math.min(a[1], b[1]), Math.max(a[0], b[0]), Math.max(a[1], b[1])] });
      } catch { /* not drawn yet */ }
    });
  };
  const flowOn = useRef(false);
  const nodesRef = useRef(nodes);
  nodesRef.current = nodes;
  const step = (d: -1 | 1) => {
    const h = hist.current;
    const to = h.at + d;
    if (to < 0 || to >= h.list.length) return;
    h.at = to;
    forced.current = h.list[to];
    setTick((t) => t + 1);
    tellHistory();
  };

  useImperativeHandle(handle, () => ({
    zoomBy: (f) => {
      const c = chart.current;
      if (!c) return;
      const z = (c.getOption() as { series?: { zoom?: number }[] }).series?.[0]?.zoom ?? 1;
      c.setOption({ series: [{ zoom: Math.min(8, Math.max(0.1, z * f)) }] });
    },
    fit: () => setFitReq((n) => n + 1),
    exportImage: () => {
      const c = chart.current;
      if (!c) return null;
      const ext = big ? "png" : "svg";
      return { url: c.getDataURL({ type: ext, pixelRatio: big ? 2 : 1, backgroundColor: token("--bg2") || "#fff" }), ext };
    },
    positions: () => (chart.current ? Object.fromEntries(readPositions(chart.current)) : {}),
    centerOn: (x, y) => { chart.current?.setOption({ series: [{ center: [x, y] }] }); tellView(); },
    undo: () => step(-1),
    redo: () => step(1),
  }));

  useEffect(() => {
    if (!ref.current) return;
    const c = echarts.init(ref.current, undefined, { renderer: big ? "canvas" : "svg" });
    chart.current = c;
    c.on("click", (p) => { if (p.dataType === "node") select.current((p.data as { id: string }).id); });
    c.getZr().on("click", (e) => { if (!e.target) select.current(null); });
    c.on("graphroam", tellView);
    // A resize or re-render redraws the links and cancels their dash animation; ECharts reports "finished" once it
    // is idle again, so restart it then. (While the dashes run the chart never goes idle, so this doesn't loop.)
    c.on("finished", () => { if (flowOn.current) animateFlows(c, true); });
    // A drag ends with a mouse-up: keep a snapshot if any node moved, dropping anything that was undone.
    c.getZr().on("mouseup", () => {
      const now = readPositions(c);
      const h = hist.current;
      if (h.list.length && moved(now, h.list[h.at])) {
        h.list = [...h.list.slice(0, h.at + 1), now].slice(-50);
        h.at = h.list.length - 1;
        tellHistory();
      }
      tellView();
    });
    const ro = new ResizeObserver(() => c.resize());
    ro.observe(ref.current);
    const unfix = fixZoomedPointer(ref.current);
    return () => {
      // Moving to the other renderer: the new chart starts with the nodes where they were.
      const keep = readPositions(c);
      if (keep.size) forced.current = keep;
      cancelAnimationFrame(frame.current); unfix(); ro.disconnect(); c.dispose(); chart.current = null; drawn.current = null;
    };
  }, [big]);

  useEffect(() => {
    const c = chart.current;
    if (!c) return;
    const text = token("--text"), muted = token("--text-muted"), bg = token("--bg2"), border = token("--border-strong") || token("--border");
    const key = `${layout}:${relayout}`;
    const full = drawn.current !== key;            // first draw, or a new layout: start from scratch
    // Otherwise keep where nodes already are, so a click or the 30 s refresh doesn't re-shuffle the map.
    const pos = forced.current ?? (full ? new Map<string, Pos>() : readPositions(c));
    forced.current = null;
    const w = c.getWidth(), h = c.getHeight() - 40;
    // Every layout is worked out here and drawn with fixed positions, so the view always frames the whole map
    // (the chart's own force layout let nodes drift off the canvas). Only new nodes need placing on a refresh.
    let placed: Map<string, Pos> | null = null;
    if (nodes.some((n) => !pos.has(n.id))) {
      if (layout === "force") placed = forceLayout(nodes, edges, w, h, pos);
      else if (layout === "circular") placed = circularLayout(nodes, edges, w, h);
      else if (layout === "grid") placed = gridLayout(nodes, w);
      else placed = hierarchyLayout(nodes, edges, w, h);
      if (layout === "manual" && saved) for (const [id, p] of Object.entries(saved)) placed.set(id, p);
    }
    const refit = full || fitDone.current !== fitReq;
    fitDone.current = fitReq;
    const at = (id: string): Pos => pos.get(id) ?? placed?.get(id) ?? [0, 0];
    const box = viewBox(nodes.map((n) => at(n.id)), c.getWidth(), c.getHeight());
    const all = layers.flow || layers.flowText ? trafficFlows(nodes, edges) : new Map<string, Flow>();
    const flows = big ? busiestFlows(all) : all;
    const sized = scale * crowdScale(nodes.length, w, h);
    const neighbours = new Set<string>();
    if (selected) for (const e of edges) { if (e.source === selected) neighbours.add(e.target); if (e.target === selected) neighbours.add(e.source); }
    c.setOption({
      animation: !big, animationDurationUpdate: 300,
      tooltip: {
        backgroundColor: token("--tooltip-bg"), borderWidth: 0, textStyle: { color: token("--tooltip-text"), fontSize: 12 },
        formatter: (p: { dataType: string; data: TNode & TEdge & { caption?: string; flow?: Flow } }) => {
          const d = p.data;
          // A link's own `label` is replaced by ECharts label settings below; its text travels as `caption`.
          if (p.dataType === "edge") return [d.caption, d.flow?.text, ...metricLines(d.metrics)].filter(Boolean).map((l) => esc(String(l))).join("<br/>");
          const lines = metricLines(d.metrics).map((l) => `<br/>${esc(l)}`).join("");
          return `<b>${esc(d.name)}</b><br/>${TYPE_NAME[d.type] ?? d.type}${d.status !== "unknown" ? ` · ${d.status}` : ""}${d.detail ? `<br/><span style="opacity:.8">${esc(d.detail)}</span>` : ""}${lines}`;
        },
      },
      legend: { bottom: 0, data: CATEGORIES.map((x) => x.name), textStyle: { color: muted, fontSize: 11 }, itemWidth: 12, itemHeight: 10 },
      series: [{
        type: "graph", layout: "none", roam: true, draggable: true, ...box,
        ...(refit ? { zoom: 1, center: null } : {}),
        // Legend entries show the group's icon tile (its first type's icon; "device" for the catch-all group).
        categories: CATEGORIES.map((x) => { const fill = token(x.color) || x.color;
          return { name: x.name, itemStyle: { color: fill }, symbol: nodeSymbol(x.types[0] ?? "device", fill, fill, 0) }; }),
        label: { show: labels, position: "bottom", fontSize: scale < 0.8 ? 10 : scale > 1.2 ? 13 : 11, color: text, distance: 4, width: 130, overflow: "truncate",
                 formatter: (p: { data: { name: string; reading?: string; address?: string } }) =>
                   [p.data.name, p.data.address, p.data.reading].filter(Boolean).join("\n") },
        labelLayout: { hideOverlap: true },
        // Hover-highlighting a neighbourhood restyles every element: too slow on a large map (selection still does it).
        emphasis: { focus: big ? "none" : "adjacency", lineStyle: { width: 3 } },
        lineStyle: { color: border, width: 1.4, curveness: layout === "circular" ? 0.25 : 0.06, opacity: 0.9 },
        data: nodes.map((n) => {
          const cat = catOf(n.type), def = CATEGORIES[cat];
          const dim = selected && n.id !== selected && !neighbours.has(n.id);
          const size = Math.max(4, Math.round(def.size * sized));
          const [x, y] = at(n.id);
          // Metric view: border by the reading's zone; nodes without that reading fade back.
          const value = overlay === "status" ? null : overlayValue(n.metrics, overlay);
          const unmeasured = overlay !== "status" && value == null;
          const plain = !layers.status && overlay === "status";      // status borders switched off
          const borderColor = value != null ? token(LEVEL[overlayLevel(value, overlay)])
            : plain || unmeasured || n.type === "hub" || n.status === "unknown" ? bg : token(STATUS[n.status]);
          const ring = value != null ? 4 : plain || unmeasured || n.status === "unknown" ? 1 : 3;
          const fill = token(def.color) || def.color;
          return {
            // The type's icon on a tile; the status / reading ring is part of the picture (images ignore borderColor).
            ...n, category: cat, symbol: nodeSymbol(n.type, fill, borderColor, ring * 1.4), symbolSize: n.id === selected ? size + 8 : size,
            reading: value != null ? overlayText(value, overlay) : undefined,
            address: layers.addresses ? n.detail.match(IPV4)?.[0] : undefined,     // the first IPv4 in the node's detail
            x, y,
            itemStyle: { color: fill, opacity: dim ? 0.25 : unmeasured && n.id !== selected ? 0.45 : 1, shadowBlur: n.id === selected ? 12 : 0, shadowColor: token("--accent") },
            label: { show: labels && showsLabel(n, nodes.length, n.id === selected || neighbours.has(n.id)), opacity: dim ? 0.3 : 1,
                     fontWeight: n.type === "hub" || n.type === "site" ? 700 : 400 },
          };
        }),
        links: layers.links ? edges.map((e) => {
          const st = e.status ? token(STATUS[e.status] ?? "--border") : border;
          const on = selected && (e.source === selected || e.target === selected);
          const flow = flows.get(`${e.source}>${e.target}`);
          const moving = !!flow && layers.flow;
          return { ...e, caption: e.label, flow: moving ? flow : undefined,
                   label: { show: !!flow && layers.flowText, formatter: flow?.text ?? "", fontSize: 10, color: muted },
                   lineStyle: { color: e.status ? st : moving ? token("--accent") : on ? token("--accent") : border,
                                width: moving ? (flow.kbs >= 1024 ? 3.2 : flow.kbs >= 64 ? 2.4 : 1.8) : e.kind === "uplink" ? 2.4 : on ? 2.4 : 1.4,
                                type: moving ? [6, 6] : e.kind === "wan" || (e.kind === "uplink" && !e.status) ? "dashed" : e.kind === "database" ? "dotted" : "solid",
                                opacity: selected && !on ? 0.2 : 0.9 } };
        }) : [],
      }],
    }, full);                                      // later updates merge, so the user's zoom and pan stay
    drawn.current = key;
    if (full) { hist.current = { list: [readPositions(c)], at: 0 }; tellHistory(); }
    flowOn.current = layers.flow && !reducedMotion();
    animateFlows(c, flowOn.current);
    tellView();
    // `saved` is left out on purpose: it is only read on a full draw (a layout or relayout change).
  }, [nodes, edges, selected, layout, scale, labels, overlay, relayout, fitReq, tick, layers, big]);

  return <div ref={ref} style={{ height, width: "100%" }} />;
});
export default TopologyMap;

/**
 * Where on the canvas to draw the map: the nodes' extent, fitted at its own aspect ratio (so shapes aren't
 * stretched) inside the canvas less room for labels and the legend. Percentages, so it follows resizes.
 */
function viewBox(points: Pos[], width: number, height: number) {
  const pad = 44, legend = 40;
  const xs = points.map((p) => p[0]), ys = points.map((p) => p[1]);
  const bw = Math.max(1, Math.max(...xs) - Math.min(...xs)), bh = Math.max(1, Math.max(...ys) - Math.min(...ys));
  const aw = Math.max(1, width - 2 * pad), ah = Math.max(1, height - legend - 2 * pad);
  const scale = Math.min(aw / bw, ah / bh, 1.6);  // a tiny map isn't blown up past 1.6×
  const w = Math.max(1, bw * scale), h = Math.max(1, bh * scale);
  const pct = (v: number, of: number) => `${(v / of) * 100}%`;
  return { left: pct((width - w) / 2, width), top: pct(pad + (ah - h) / 2, height), width: pct(w, width), height: pct(h, height) };
}

function esc(s: string): string {
  return String(s ?? "").replace(/[&<>"]/g, (ch) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[ch]!);
}
