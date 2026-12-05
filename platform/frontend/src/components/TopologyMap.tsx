/** Network → Topology map: the monitoring hub, sites, servers, their subnets / public IPs, databases, devices and cloud. */
import * as echarts from "echarts/core";
import { GraphChart } from "echarts/charts";
import { LegendComponent, TooltipComponent } from "echarts/components";
import { SVGRenderer } from "echarts/renderers";
import { forwardRef, useEffect, useImperativeHandle, useRef, useState } from "react";
import { circularLayout, forceLayout, gridLayout, hierarchyLayout, metricLines, overlayLevel, overlayText, overlayValue, type LayoutKind, type Metrics, type Overlay, type Pos } from "../lib/topology";
import { fixZoomedPointer } from "../lib/zoomPointer";
import { token } from "./EChart";

echarts.use([GraphChart, LegendComponent, TooltipComponent, SVGRenderer]);

export type TNode = { id: string; type: string; name: string; status: "up" | "down" | "warning" | "unknown"; detail: string; link: string | null; engine?: string; metrics?: Metrics };
export type TEdge = { source: string; target: string; kind: string; status: string | null; label: string; metrics?: Metrics };

/** Legend groups, in order; each node type belongs to one. Sizes are for the Medium node size. */
export const CATEGORIES: { name: string; color: string; symbol: string; size: number; types: string[] }[] = [
  { name: "Monitoring server", color: "--accent", symbol: "roundRect", size: 46, types: ["hub"] },
  { name: "Sites & cloud regions", color: "--g-violet-b", symbol: "roundRect", size: 34, types: ["site", "cloud-region"] },
  { name: "Servers", color: "--g-ocean-b", symbol: "rect", size: 26, types: ["server"] },
  { name: "Networks", color: "--g-mint-b", symbol: "circle", size: 16, types: ["subnet"] },
  { name: "Public IPs", color: "--g-sunset-b", symbol: "diamond", size: 18, types: ["public-ip"] },
  { name: "Databases", color: "--g-pink-b", symbol: "pin", size: 24, types: ["database"] },
  { name: "Cloud resources", color: "--g-violet-a", symbol: "rect", size: 22, types: ["ec2", "rds"] },
  { name: "Devices & DVRs", color: "--yellow", symbol: "triangle", size: 20, types: [] },     // everything else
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
  /** The map as an SVG data URL, or null before it is drawn. */
  exportSvg: () => string | null;
  /** Where every node is now (data coordinates), for saving a manual layout. */
  positions: () => Record<string, Pos>;
};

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
};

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
  { nodes, edges, selected, onSelect, height, layout = "force", scale = 1, labels = true, overlay = "status", saved, relayout = 0 }, handle) {
  const ref = useRef<HTMLDivElement>(null);
  const chart = useRef<echarts.ECharts | null>(null);
  const drawn = useRef<string | null>(null);     // layout + relayout of the last full draw
  const select = useRef(onSelect);
  select.current = onSelect;
  const [fitReq, setFitReq] = useState(0);      // bumped by fit(): redraw framed around every node
  const fitDone = useRef(0);

  useImperativeHandle(handle, () => ({
    zoomBy: (f) => {
      const c = chart.current;
      if (!c) return;
      const z = (c.getOption() as { series?: { zoom?: number }[] }).series?.[0]?.zoom ?? 1;
      c.setOption({ series: [{ zoom: Math.min(8, Math.max(0.1, z * f)) }] });
    },
    fit: () => setFitReq((n) => n + 1),
    exportSvg: () => chart.current?.getDataURL({ type: "svg", backgroundColor: token("--bg2") || "#fff" }) ?? null,
    positions: () => (chart.current ? Object.fromEntries(readPositions(chart.current)) : {}),
  }));

  useEffect(() => {
    if (!ref.current) return;
    const c = echarts.init(ref.current, undefined, { renderer: "svg" });
    chart.current = c;
    c.on("click", (p) => { if (p.dataType === "node") select.current((p.data as { id: string }).id); });
    c.getZr().on("click", (e) => { if (!e.target) select.current(null); });
    const ro = new ResizeObserver(() => c.resize());
    ro.observe(ref.current);
    const unfix = fixZoomedPointer(ref.current);
    return () => { unfix(); ro.disconnect(); c.dispose(); chart.current = null; drawn.current = null; };
  }, []);

  useEffect(() => {
    const c = chart.current;
    if (!c) return;
    const text = token("--text"), muted = token("--text-muted"), bg = token("--bg2"), border = token("--border-strong") || token("--border");
    const key = `${layout}:${relayout}`;
    const full = drawn.current !== key;            // first draw, or a new layout: start from scratch
    // Otherwise keep where nodes already are, so a click or the 30 s refresh doesn't re-shuffle the map.
    const pos = full ? new Map<string, Pos>() : readPositions(c);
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
    const neighbours = new Set<string>();
    if (selected) for (const e of edges) { if (e.source === selected) neighbours.add(e.target); if (e.target === selected) neighbours.add(e.source); }
    c.setOption({
      animationDurationUpdate: 300,
      tooltip: {
        backgroundColor: token("--tooltip-bg"), borderWidth: 0, textStyle: { color: token("--tooltip-text"), fontSize: 12 },
        formatter: (p: { dataType: string; data: TNode & TEdge }) => {
          const d = p.data;
          if (p.dataType === "edge") return [d.label, ...metricLines(d.metrics)].filter(Boolean).map(esc).join("<br/>");
          const lines = metricLines(d.metrics).map((l) => `<br/>${esc(l)}`).join("");
          return `<b>${esc(d.name)}</b><br/>${TYPE_NAME[d.type] ?? d.type}${d.status !== "unknown" ? ` · ${d.status}` : ""}${d.detail ? `<br/><span style="opacity:.8">${esc(d.detail)}</span>` : ""}${lines}`;
        },
      },
      legend: { bottom: 0, data: CATEGORIES.map((x) => x.name), textStyle: { color: muted, fontSize: 11 }, itemWidth: 12, itemHeight: 10 },
      series: [{
        type: "graph", layout: "none", roam: true, draggable: true, ...box,
        ...(refit ? { zoom: 1, center: null } : {}),
        categories: CATEGORIES.map((x) => ({ name: x.name, itemStyle: { color: token(x.color) || x.color }, symbol: x.symbol })),
        label: { show: labels, position: "bottom", fontSize: scale < 0.8 ? 10 : scale > 1.2 ? 13 : 11, color: text, distance: 4, width: 130, overflow: "truncate",
                 formatter: (p: { data: { name: string; reading?: string } }) => p.data.reading ? `${p.data.name}
${p.data.reading}` : p.data.name },
        labelLayout: { hideOverlap: true },
        emphasis: { focus: "adjacency", lineStyle: { width: 3 } },
        lineStyle: { color: border, width: 1.4, curveness: layout === "circular" ? 0.25 : 0.06, opacity: 0.9 },
        data: nodes.map((n) => {
          const cat = catOf(n.type), def = CATEGORIES[cat];
          const dim = selected && n.id !== selected && !neighbours.has(n.id);
          const size = Math.round(def.size * scale);
          const [x, y] = at(n.id);
          // Metric view: border by the reading's zone; nodes without that reading fade back.
          const value = overlay === "status" ? null : overlayValue(n.metrics, overlay);
          const unmeasured = overlay !== "status" && value == null;
          const borderColor = value != null ? token(LEVEL[overlayLevel(value, overlay)])
            : unmeasured || n.type === "hub" || n.status === "unknown" ? bg : token(STATUS[n.status]);
          return {
            ...n, category: cat, symbol: def.symbol, symbolSize: n.id === selected ? size + 8 : size,
            reading: value != null ? overlayText(value, overlay) : undefined,
            x, y,
            itemStyle: { color: token(def.color) || def.color, borderColor, borderWidth: value != null ? 4 : unmeasured || n.status === "unknown" ? 1 : 3,
                         opacity: dim ? 0.25 : unmeasured && n.id !== selected ? 0.45 : 1, shadowBlur: n.id === selected ? 12 : 0, shadowColor: token("--accent") },
            label: { show: labels && (n.type !== "subnet" || !!selected || nodes.length < 60 || n.id === selected), opacity: dim ? 0.3 : 1,
                     fontWeight: n.type === "hub" || n.type === "site" ? 700 : 400 },
          };
        }),
        links: edges.map((e) => {
          const st = e.status ? token(STATUS[e.status] ?? "--border") : border;
          const on = selected && (e.source === selected || e.target === selected);
          return { ...e, lineStyle: { color: e.status ? st : on ? token("--accent") : border, width: e.kind === "uplink" ? 2.4 : on ? 2.4 : 1.4,
                   type: e.kind === "wan" || (e.kind === "uplink" && !e.status) ? "dashed" : e.kind === "database" ? "dotted" : "solid",
                   opacity: selected && !on ? 0.2 : 0.9 } };
        }),
      }],
    }, full);                                      // later updates merge, so the user's zoom and pan stay
    drawn.current = key;
    // `saved` is left out on purpose: it is only read on a full draw (a layout or relayout change).
  }, [nodes, edges, selected, layout, scale, labels, overlay, relayout, fitReq]);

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
