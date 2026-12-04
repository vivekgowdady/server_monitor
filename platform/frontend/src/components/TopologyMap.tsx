/** Network → Topology map: the monitoring hub, sites, servers, their subnets / public IPs, databases, devices and cloud. */
import * as echarts from "echarts/core";
import { GraphChart } from "echarts/charts";
import { LegendComponent, TooltipComponent } from "echarts/components";
import { SVGRenderer } from "echarts/renderers";
import { useEffect, useRef } from "react";
import { fixZoomedPointer } from "../lib/zoomPointer";
import { token } from "./EChart";

echarts.use([GraphChart, LegendComponent, TooltipComponent, SVGRenderer]);

export type TNode = { id: string; type: string; name: string; status: "up" | "down" | "warning" | "unknown"; detail: string; link: string | null; engine?: string };
export type TEdge = { source: string; target: string; kind: string; status: string | null; label: string };

/** Legend groups, in order; each node type belongs to one. */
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
export const TYPE_NAME: Record<string, string> = { hub: "Monitoring server", site: "Site", "cloud-region": "Cloud region", server: "Server", subnet: "Network",
  "public-ip": "Public IP", database: "Database", ec2: "EC2 instance", rds: "RDS database", dvr: "DVR / NVR", router: "Router", switch: "Switch",
  firewall: "Firewall", access_point: "Access point", camera: "Camera", printer: "Printer", ups: "UPS", device: "Device", other: "Device" };

export default function TopologyMap({ nodes, edges, selected, onSelect, height }: {
  nodes: TNode[]; edges: TEdge[]; selected: string | null; onSelect: (id: string | null) => void; height: number;
}) {
  const ref = useRef<HTMLDivElement>(null);
  const chart = useRef<echarts.ECharts | null>(null);
  const drawn = useRef(false);
  const select = useRef(onSelect);
  select.current = onSelect;
  useEffect(() => {
    if (!ref.current) return;
    const c = echarts.init(ref.current, undefined, { renderer: "svg" });
    chart.current = c;
    c.on("click", (p) => { if (p.dataType === "node") select.current((p.data as { id: string }).id); });
    c.getZr().on("click", (e) => { if (!e.target) select.current(null); });
    const ro = new ResizeObserver(() => c.resize());
    ro.observe(ref.current);
    const unfix = fixZoomedPointer(ref.current);
    return () => { unfix(); ro.disconnect(); c.dispose(); chart.current = null; drawn.current = false; };
  }, []);
  useEffect(() => {
    const c = chart.current;
    if (!c) return;
    const text = token("--text"), muted = token("--text-muted"), bg = token("--bg2"), border = token("--border-strong") || token("--border");
    // Keep where nodes already are, so a click or the 30 s refresh doesn't re-shuffle the map.
    const pos = new Map<string, [number, number]>();
    try {
      const data = (c as unknown as { getModel(): { getSeriesByIndex(i: number): { getData(): { count(): number; getId(i: number): string; getItemLayout(i: number): [number, number] } } | undefined } })
        .getModel().getSeriesByIndex(0)?.getData();
      if (data) for (let i = 0; i < data.count(); i++) { const l = data.getItemLayout(i); if (l && isFinite(l[0])) pos.set(data.getId(i), [l[0], l[1]]); }
    } catch { /* first draw */ }
    const first = !drawn.current;
    const neighbours = new Set<string>();
    if (selected) for (const e of edges) { if (e.source === selected) neighbours.add(e.target); if (e.target === selected) neighbours.add(e.source); }
    c.setOption({
      animationDurationUpdate: 300,
      tooltip: {
        backgroundColor: token("--tooltip-bg"), borderWidth: 0, textStyle: { color: token("--tooltip-text"), fontSize: 12 },
        formatter: (p: { dataType: string; data: TNode & TEdge }) => {
          const d = p.data;
          if (p.dataType === "edge") return d.label || "";
          return `<b>${esc(d.name)}</b><br/>${TYPE_NAME[d.type] ?? d.type}${d.status !== "unknown" ? ` · ${d.status}` : ""}${d.detail ? `<br/><span style="opacity:.8">${esc(d.detail)}</span>` : ""}`;
        },
      },
      legend: { bottom: 0, data: CATEGORIES.map((x) => x.name), textStyle: { color: muted, fontSize: 11 }, itemWidth: 12, itemHeight: 10 },
      series: [{
        type: "graph", layout: "force", roam: true, bottom: 40, draggable: true,
        ...(first ? { zoom: c.getWidth() < 600 ? 0.55 : 1 } : {}),
        force: { repulsion: 420, edgeLength: [60, 150], gravity: 0.06, friction: 0.2, layoutAnimation: true },
        categories: CATEGORIES.map((x) => ({ name: x.name, itemStyle: { color: token(x.color) || x.color }, symbol: x.symbol })),
        label: { show: true, position: "bottom", fontSize: 11, color: text, distance: 4, width: 130, overflow: "truncate" },
        labelLayout: { hideOverlap: true },
        emphasis: { focus: "adjacency", lineStyle: { width: 3 } },
        lineStyle: { color: border, width: 1.4, curveness: 0.06, opacity: 0.9 },
        data: nodes.map((n) => {
          const cat = catOf(n.type), def = CATEGORIES[cat];
          const dim = selected && n.id !== selected && !neighbours.has(n.id);
          return {
            ...n, category: cat, symbol: def.symbol, symbolSize: n.id === selected ? def.size + 8 : def.size,
            fixed: n.type === "hub", x: n.type === "hub" ? c.getWidth() / 2 : pos.get(n.id)?.[0], y: n.type === "hub" ? (c.getHeight() - 40) / 2 : pos.get(n.id)?.[1],
            itemStyle: { color: token(def.color) || def.color, borderColor: n.type === "hub" || n.status === "unknown" ? bg : token(STATUS[n.status]), borderWidth: n.status === "unknown" ? 1 : 3,
                         opacity: dim ? 0.25 : 1, shadowBlur: n.id === selected ? 12 : 0, shadowColor: token("--accent") },
            label: { show: n.type !== "subnet" || !!selected || nodes.length < 60, opacity: dim ? 0.3 : 1, fontWeight: n.type === "hub" || n.type === "site" ? 700 : 400 },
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
    }, first);                                     // later updates merge, so the user's zoom and pan stay
    drawn.current = true;
  }, [nodes, edges, selected]);
  return <div ref={ref} style={{ height, width: "100%" }} />;
}

function esc(s: string): string {
  return String(s ?? "").replace(/[&<>"]/g, (ch) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[ch]!);
}
