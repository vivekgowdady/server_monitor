/**
 * Topology workspace widgets: the catalogue (sizes in grid columns × rows), the saved layout, and the data each
 * widget shows. Everything is computed from the topology the page already loaded (GET /api/topology with its
 * readings) plus the open-alert count, so widgets add no requests except "Open alerts", which lists incidents.
 * Pure functions: no React, so they can be unit-tested.
 */
import { OVERLAYS, overlayLevel, overlayText, overlayValue, STRUCTURAL, summarize, type GNode, type Overlay, type Status } from "./topology";

export type WidgetKind = "kpi" | "health" | "status" | "types" | "top" | "problems" | "incidents" | "devices";
export type KpiMetric = "devices" | "online" | "offline" | "warning" | "alerts" | "connections" | "availability";
export type Reading = Exclude<Overlay, "status">;

export type Widget = {
  id: string; kind: WidgetKind; title: string;
  /** Width in grid columns (of 12) and height in rows. */
  w: number; h: number;
  hidden?: boolean;
  kpi?: KpiMetric;
  reading?: Reading;
  /** Rows to list (top / problems / incidents / devices). */
  count?: number;
  /** Seconds between refreshes ("Open alerts" only; the rest follow the map's 30 s refresh). */
  refresh?: number;
  /** Warning / critical overrides for "Top devices"; the reading's usual zones otherwise. */
  warn?: number; crit?: number;
};

type Size = [number, number];
export type KindInfo = { label: string; category: string; hint: string; def: Size; min: Size; max: Size; defaults: Partial<Widget> };

/** Sizes follow the workspace spec (KPI card 3×2, 2×1–4×3; device table 6×5, 4×3–12×10...). */
export const KINDS: Record<WidgetKind, KindInfo> = {
  kpi: { label: "KPI card", category: "Network health", hint: "One number: devices, online, offline, warning, open alerts, connections or availability",
    def: [3, 2], min: [2, 1], max: [4, 3], defaults: { kpi: "online" } },
  health: { label: "Network health", category: "Network health", hint: "Availability score with online / warning / offline counts",
    def: [4, 3], min: [3, 2], max: [6, 5], defaults: {} },
  status: { label: "Device status", category: "Network health", hint: "Online / warning / offline / unknown as a donut",
    def: [3, 3], min: [2, 2], max: [6, 5], defaults: {} },
  types: { label: "Device distribution", category: "Network health", hint: "How many devices of each type",
    def: [6, 4], min: [4, 3], max: [12, 8], defaults: {} },
  top: { label: "Top devices", category: "Performance", hint: "Highest CPU, RAM, disk, traffic, latency or packet loss",
    def: [4, 4], min: [3, 2], max: [6, 8], defaults: { reading: "cpu", count: 5 } },
  problems: { label: "Problem devices", category: "Alerts and events", hint: "Offline devices first, then warnings",
    def: [4, 4], min: [3, 2], max: [6, 8], defaults: { count: 8 } },
  incidents: { label: "Open alerts", category: "Alerts and events", hint: "Unresolved incidents, most severe first",
    def: [4, 4], min: [3, 2], max: [6, 8], defaults: { count: 6, refresh: 30 } },
  devices: { label: "Device table", category: "Device inventory", hint: "Every device with its status, address and main reading",
    def: [12, 5], min: [6, 3], max: [12, 10], defaults: { count: 50 } },
};

export const KPI_LABEL: Record<KpiMetric, string> = { devices: "Devices", online: "Online", offline: "Offline", warning: "Warning",
  alerts: "Open alerts", connections: "Connections", availability: "Availability" };
export const READINGS = OVERLAYS.filter((o) => o.key !== "status") as { key: Reading; label: string; zones?: [number, number] }[];
export const REFRESH_CHOICES = [10, 30, 60, 300];

let seq = 0;
const newId = () => `w${Date.now().toString(36)}${(seq++).toString(36)}`;

export function defaultTitle(w: Pick<Widget, "kind" | "kpi" | "reading">): string {
  if (w.kind === "kpi") return KPI_LABEL[w.kpi ?? "online"];
  if (w.kind === "top") return `Top ${READINGS.find((r) => r.key === (w.reading ?? "cpu"))?.label ?? ""}`;
  return KINDS[w.kind].label;
}

export function newWidget(kind: WidgetKind, extra: Partial<Widget> = {}): Widget {
  const k = KINDS[kind];
  const w: Widget = { id: newId(), kind, title: "", w: k.def[0], h: k.def[1], ...k.defaults, ...extra };
  return { ...w, title: extra.title ?? defaultTitle(w) };
}

/** First visit: a few cards and lists; the map stays the main view. */
export function defaultWidgets(): Widget[] {
  return [
    newWidget("kpi", { kpi: "online" }), newWidget("kpi", { kpi: "offline" }), newWidget("kpi", { kpi: "warning" }), newWidget("kpi", { kpi: "alerts" }),
    newWidget("health"), newWidget("problems"), newWidget("top", { reading: "cpu" }),
  ];
}

const clampN = (v: unknown, lo: number, hi: number, dflt: number) =>
  typeof v === "number" && isFinite(v) ? Math.min(hi, Math.max(lo, Math.round(v))) : dflt;

/** A widget with its size inside its kind's limits and its settings valid. */
export function clean(w: Widget): Widget {
  const k = KINDS[w.kind];
  const out: Widget = { ...k.defaults, ...w, w: clampN(w.w, k.min[0], k.max[0], k.def[0]), h: clampN(w.h, k.min[1], k.max[1], k.def[1]) };
  if (out.kind === "kpi" && !(out.kpi && out.kpi in KPI_LABEL)) out.kpi = "online";
  if (out.kind === "top" && !READINGS.some((r) => r.key === out.reading)) out.reading = "cpu";
  if (out.count !== undefined) out.count = clampN(out.count, 1, 200, (k.defaults.count as number) ?? 5);
  if (out.refresh !== undefined && !REFRESH_CHOICES.includes(out.refresh)) out.refresh = 30;
  if (typeof out.title !== "string" || !out.title.trim()) out.title = defaultTitle(out);
  out.title = out.title.slice(0, 80);
  for (const key of ["warn", "crit"] as const) if (out[key] !== undefined && !(typeof out[key] === "number" && isFinite(out[key]!))) delete out[key];
  return out;
}

export function resetWidget(w: Widget): Widget {
  return newWidget(w.kind, { id: w.id, ...(w.kind === "kpi" ? { kpi: w.kpi } : {}), ...(w.kind === "top" ? { reading: w.reading } : {}) });
}

export function duplicate(list: Widget[], id: string): Widget[] {
  const i = list.findIndex((w) => w.id === id);
  if (i < 0) return list;
  return [...list.slice(0, i + 1), { ...list[i], id: newId(), title: `${list[i].title} (copy)`.slice(0, 80) }, ...list.slice(i + 1)];
}

/** Move widget `from` to where `to` is (dragging onto another widget), or by `step` places (menu). */
export function move(list: Widget[], from: string, to: string | number): Widget[] {
  const i = list.findIndex((w) => w.id === from);
  if (i < 0) return list;
  const j = typeof to === "number" ? Math.min(list.length - 1, Math.max(0, i + to)) : list.findIndex((w) => w.id === to);
  if (j < 0 || j === i) return list;
  const next = [...list];
  const [item] = next.splice(i, 1);
  next.splice(j, 0, item);
  return next;
}

const KEY = "infrapulse.topology.widgets";

export function loadWidgets(storage: Pick<Storage, "getItem"> | undefined = globalThis.localStorage): Widget[] {
  try {
    const raw = storage?.getItem(KEY);
    if (raw == null) return defaultWidgets();
    const list = JSON.parse(raw) as unknown;
    if (!Array.isArray(list)) return defaultWidgets();
    return list.filter((w): w is Widget => !!w && typeof w === "object" && typeof (w as Widget).id === "string" && (w as Widget).kind in KINDS)
      .slice(0, 60).map(clean);
  } catch {
    return defaultWidgets();
  }
}

export function saveWidgets(list: Widget[], storage: Pick<Storage, "setItem"> | undefined = globalThis.localStorage): void {
  try { storage?.setItem(KEY, JSON.stringify(list)); } catch { /* storage full or blocked */ }
}

/** Grid columns for the space available: 12 on desktop, 8 on a laptop, 6 on a tablet, 2 on a phone. */
export function columnsFor(width: number): number {
  return width >= 1200 ? 12 : width >= 900 ? 8 : width >= 600 ? 6 : 2;
}

// ── data ─────────────────────────────────────────────────────────────────────

export type Ctx = { nodes: GNode[]; edges: { source: string; target: string }[]; alerts: number | null };
const devicesOf = (nodes: GNode[]) => nodes.filter((n) => !STRUCTURAL.has(n.type));

/** Share of devices with a known state that are online (0–100), or null with none. */
export function availability(nodes: GNode[]): number | null {
  const c = summarize(nodes, []);
  const known = c.up + c.down + c.warning;
  return known ? Math.round((c.up / known) * 1000) / 10 : null;
}

export function kpi(metric: KpiMetric, ctx: Ctx): { value: string; level: "ok" | "warn" | "crit"; sub: string } {
  const c = summarize(ctx.nodes, ctx.edges);
  switch (metric) {
    case "devices": return { value: String(c.devices), level: "ok", sub: `${c.up} online` };
    case "online": return { value: String(c.up), level: "ok", sub: `of ${c.devices} devices` };
    case "offline": return { value: String(c.down), level: c.down ? "crit" : "ok", sub: `of ${c.devices} devices` };
    case "warning": return { value: String(c.warning), level: c.warning ? "warn" : "ok", sub: `of ${c.devices} devices` };
    case "connections": return { value: String(c.connections), level: "ok", sub: "links on the map" };
    case "alerts": return ctx.alerts == null ? { value: "—", level: "ok", sub: "not available" }
      : { value: String(ctx.alerts), level: ctx.alerts ? "crit" : "ok", sub: "open or acknowledged" };
    case "availability": {
      const a = availability(ctx.nodes);
      return { value: a == null ? "—" : `${a}%`, level: a == null ? "ok" : a < 90 ? "crit" : a < 99 ? "warn" : "ok", sub: "of devices online" };
    }
  }
}

/** Devices per type, largest first. */
export function typeCounts(nodes: GNode[]): { type: string; count: number }[] {
  const m = new Map<string, number>();
  for (const n of devicesOf(nodes)) m.set(n.type, (m.get(n.type) ?? 0) + 1);
  return [...m].map(([type, count]) => ({ type, count })).sort((a, b) => b.count - a.count || a.type.localeCompare(b.type));
}

export type TopRow = { node: GNode; value: number; text: string; level: "ok" | "warn" | "crit" };

/** Highest readings; `warn` / `crit` override the reading's usual zones. */
export function topRows(nodes: GNode[], reading: Reading, count: number, warn?: number, crit?: number): TopRow[] {
  const zones = READINGS.find((r) => r.key === reading)?.zones;
  const grade = (v: number) => (warn != null || crit != null)
    ? v >= (crit ?? Infinity) ? "crit" : v >= (warn ?? Infinity) ? "warn" : "ok"
    : zones ? overlayLevel(v, reading) : "ok";
  return devicesOf(nodes)
    .flatMap((node) => { const value = overlayValue(node.metrics, reading); return value == null ? [] : [{ node, value }]; })
    .sort((a, b) => b.value - a.value).slice(0, count)
    .map(({ node, value }) => ({ node, value, text: overlayText(value, reading), level: grade(value) as TopRow["level"] }));
}

const RANK: Record<Status, number> = { down: 0, warning: 1, unknown: 2, up: 3 };

/** Offline devices, then warnings, by name. */
export function problemRows(nodes: GNode[], count: number): GNode[] {
  return devicesOf(nodes).filter((n) => n.status === "down" || n.status === "warning")
    .sort((a, b) => RANK[a.status] - RANK[b.status] || a.name.localeCompare(b.name)).slice(0, count);
}

/** Every device, problems first, then by name. */
export function deviceRows(nodes: GNode[], count: number): GNode[] {
  return [...devicesOf(nodes)].sort((a, b) => RANK[a.status] - RANK[b.status] || a.name.localeCompare(b.name)).slice(0, count);
}

/** The main reading of a device for the table: CPU for servers, latency for pinged devices... */
export function mainReading(n: GNode): string {
  const m = n.metrics;
  if (!m) return "";
  if (m.cpu != null) return `CPU ${overlayText(m.cpu, "cpu")}`;
  if (m.latency_ms != null) return `${overlayText(m.latency_ms, "latency")}${m.loss_pct ? ` · loss ${overlayText(m.loss_pct, "loss")}` : ""}`;
  if (m.connections != null) return `${m.connections} connections`;
  if (m.rx_kbs != null || m.tx_kbs != null) return overlayText((m.rx_kbs ?? 0) + (m.tx_kbs ?? 0), "traffic");
  return "";
}

/** CSV text (RFC 4180 quoting) for "Export data". */
export function toCsv(header: string[], rows: (string | number | null | undefined)[][]): string {
  const cell = (v: string | number | null | undefined) => {
    const s = v == null ? "" : String(v);
    // A leading = + - @ would run as a formula when opened in a spreadsheet.
    const safe = /^[=+\-@]/.test(s) && !/^-?\d/.test(s) ? `'${s}` : s;
    return /[",\n\r]/.test(safe) ? `"${safe.replace(/"/g, '""')}"` : safe;
  };
  return [header, ...rows].map((r) => r.map(cell).join(",")).join("\r\n");
}
