/**
 * Network → Topology widgets: cards and lists under the map, built from the same live topology (so they refresh
 * with it) plus open incidents. "Edit widgets" turns on dragging, resizing and the add / settings panels; the
 * layout is saved in this browser. Clicking a device in a widget selects it on the map.
 */
import { useCallback, useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../lib/api";
import type { Incident } from "../lib/incidents";
import { usePoll } from "../lib/poll";
import { STRUCTURAL, summarize, type GNode, type Status } from "../lib/topology";
import { availability, clean, deviceRows, KINDS, kpi, KPI_LABEL, loadWidgets, mainReading, newWidget, problemRows, READINGS, REFRESH_CHOICES,
  resetWidget, saveWidgets, toCsv, topRows, typeCounts, type Ctx, type KpiMetric, type Reading, type Widget, type WidgetKind } from "../lib/widgets";
import EChart, { token } from "./EChart";
import { TYPE_NAME } from "./TopologyMap";
import WidgetGrid, { bodyHeight } from "./WidgetGrid";

const LEVEL = { ok: "var(--green)", warn: "var(--yellow)", crit: "var(--red)" } as const;
const STATUS_COLOR: Record<Status, string> = { up: "var(--green)", down: "var(--red)", warning: "var(--yellow)", unknown: "var(--text-muted)" };
const STATUS_LABEL: Record<Status, string> = { up: "Online", down: "Offline", warning: "Warning", unknown: "Unknown" };
const badge = (s: Status) => `badge ${s === "up" ? "badge-online" : s === "down" ? "badge-offline" : s === "warning" ? "badge-warning" : "badge-info"}`;
const typeName = (t: string) => TYPE_NAME[t] ?? t;

type Props = { nodes: GNode[]; edges: { source: string; target: string }[]; alerts: number | null; onSelect: (id: string) => void };

export default function TopologyWidgets({ nodes, edges, alerts, onSelect }: Props) {
  const [widgets, setWidgets] = useState<Widget[]>(() => loadWidgets());
  const [editing, setEditing] = useState(false);
  const [adding, setAdding] = useState(false);
  const [settings, setSettings] = useState<string | null>(null);
  useEffect(() => saveWidgets(widgets), [widgets]);
  const ctx: Ctx = { nodes, edges, alerts };

  const exportCsv = async (w: Widget) => {
    const { header, rows } = await widgetData(w, ctx);
    const url = URL.createObjectURL(new Blob([toCsv(header, rows)], { type: "text/csv;charset=utf-8" }));
    const a = document.createElement("a");
    a.href = url;
    a.download = `${w.title.replace(/[^\w.-]+/g, "_") || "widget"}.csv`;
    a.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  };
  const editingWidget = widgets.find((w) => w.id === settings) ?? null;

  return (
    <div style={{ marginTop: 14 }}>
      <div className="panel topo-toolbar">
        <div className="topo-tools">
          <b style={{ fontSize: 13 }}>Widgets</b>
          <span className="text-muted" style={{ fontSize: 12 }}>
            {widgets.filter((w) => !w.hidden).length} shown{widgets.some((w) => w.hidden) ? ` · ${widgets.filter((w) => w.hidden).length} hidden` : ""}</span>
        </div>
        <div className="topo-tools">
          {editing && <>
            <button type="button" className="btn btn-sm btn-ghost" onClick={() => setAdding(true)}>+ Add widget</button>
            <button type="button" className="btn btn-sm btn-ghost" title="Put back the starting widgets"
                    onClick={() => { if (confirm("Replace your widgets with the starting set?")) { localStorage.removeItem("infrapulse.topology.widgets"); setWidgets(loadWidgets()); } }}>
              Reset all</button>
          </>}
          <button type="button" className={`btn btn-sm ${editing ? "btn-primary" : "btn-ghost"}`} aria-pressed={editing}
                  onClick={() => { setEditing(!editing); setAdding(false); }}>{editing ? "Done" : "Edit widgets"}</button>
        </div>
      </div>
      {editing && <div className="text-muted" style={{ fontSize: 12, margin: "-6px 0 10px" }}>
        Drag a widget onto another to move it · drag its bottom-right corner to resize · ⋯ for more. Saved in this browser.</div>}
      {widgets.length === 0 ? (
        <div className="panel"><div className="empty-chart" style={{ minHeight: 120 }}><b>No widgets</b>
          <button type="button" className="btn btn-sm" onClick={() => { setEditing(true); setAdding(true); }}>Add a widget</button></div></div>
      ) : (
        <WidgetGrid widgets={widgets} editing={editing} onChange={setWidgets} onEdit={setSettings} onExport={(w) => void exportCsv(w)}
                    render={(w) => <WidgetBody w={w} ctx={ctx} onSelect={onSelect} />} />
      )}
      {adding && <AddPanel onClose={() => setAdding(false)} onAdd={(k) => { setWidgets((l) => [...l, newWidget(k)]); setAdding(false); }} />}
      {editingWidget && <SettingsPanel w={editingWidget} onClose={() => setSettings(null)}
                                       onSave={(nw) => { setWidgets((l) => l.map((x) => (x.id === nw.id ? clean(nw) : x))); setSettings(null); }} />}
    </div>
  );
}

// ── widget bodies ───────────────────────────────────────────────────────────

function WidgetBody({ w, ctx, onSelect }: { w: Widget; ctx: Ctx; onSelect: (id: string) => void }) {
  const h = bodyHeight(w.h);
  const devices = ctx.nodes.filter((n) => !STRUCTURAL.has(n.type));
  if (w.kind !== "incidents" && w.kind !== "kpi" && devices.length === 0) return <Empty text="No devices on the map yet." />;
  switch (w.kind) {
    case "kpi": {
      const v = kpi(w.kpi ?? "online", ctx);
      return (
        <div className="wkpi">
          <div className="wkpi-value" style={{ color: v.level === "ok" ? "var(--text)" : LEVEL[v.level], fontSize: w.h === 1 ? 22 : 34 }}>{v.value}</div>
          {w.h > 1 && <div className="text-muted" style={{ fontSize: 12 }}>{v.sub}</div>}
        </div>);
    }
    case "health": {
      const a = availability(ctx.nodes);
      const c = summarize(ctx.nodes, ctx.edges);
      const level = a == null ? "ok" : a < 90 ? "crit" : a < 99 ? "warn" : "ok";
      return (
        <div>
          <div style={{ display: "flex", alignItems: "baseline", gap: 8 }}>
            <span style={{ fontSize: 34, fontWeight: 800, color: LEVEL[level] }}>{a == null ? "—" : `${a}%`}</span>
            <span className="text-muted" style={{ fontSize: 12 }}>of devices with a known state are online</span>
          </div>
          <div className="progress-bar"><div className="progress-fill" style={{ width: `${a ?? 0}%`, background: LEVEL[level] }} /></div>
          {w.h > 2 && <div style={{ display: "flex", gap: 14, flexWrap: "wrap", fontSize: 12, marginTop: 10 }}>
            {(["up", "warning", "down", "unknown"] as const).map((k) => (
              <span key={k} className="topo-stat"><i style={{ background: STATUS_COLOR[k] }} />{STATUS_LABEL[k]} <b>{c[k]}</b></span>))}
          </div>}
        </div>);
    }
    case "status": {
      const c = summarize(ctx.nodes, ctx.edges);
      const data = (["up", "warning", "down", "unknown"] as const).filter((k) => c[k]).map((k) => ({
        name: STATUS_LABEL[k], value: c[k], itemStyle: { color: token(({ up: "--green", warning: "--yellow", down: "--red", unknown: "--text-muted" } as const)[k]) } }));
      return <EChart height={h} deps={[JSON.stringify(data), h]} build={() => ({
        tooltip: { trigger: "item", backgroundColor: token("--tooltip-bg"), borderWidth: 0, textStyle: { color: token("--tooltip-text"), fontSize: 12 } },
        legend: w.w >= 3 ? { orient: "vertical", right: 0, top: "middle", textStyle: { color: token("--text-muted"), fontSize: 11 }, itemWidth: 10, itemHeight: 10 } : undefined,
        series: [{ type: "pie", radius: ["55%", "80%"], center: [w.w >= 3 ? "35%" : "50%", "50%"], label: { show: false }, data }],
      })} />;
    }
    case "types": {
      const rows = typeCounts(ctx.nodes).slice(0, 12).reverse();
      return <EChart height={h} deps={[JSON.stringify(rows), h]} build={() => ({
        grid: { left: 8, right: 24, top: 4, bottom: 4, containLabel: true },
        tooltip: { trigger: "axis", axisPointer: { type: "shadow" }, backgroundColor: token("--tooltip-bg"), borderWidth: 0, textStyle: { color: token("--tooltip-text"), fontSize: 12 } },
        xAxis: { type: "value", minInterval: 1, axisLabel: { color: token("--text-muted"), fontSize: 11 }, splitLine: { lineStyle: { color: token("--border") } } },
        yAxis: { type: "category", data: rows.map((r) => typeName(r.type)), axisLabel: { color: token("--text"), fontSize: 11 }, axisTick: { show: false } },
        series: [{ type: "bar", data: rows.map((r) => r.count), barMaxWidth: 18, itemStyle: { color: token("--accent"), borderRadius: [0, 4, 4, 0] },
                   label: { show: true, position: "right", color: token("--text-muted"), fontSize: 11 } }],
      })} />;
    }
    case "top": {
      const rows = topRows(ctx.nodes, w.reading ?? "cpu", w.count ?? 5, w.warn, w.crit);
      if (!rows.length) return <Empty text={`No device reports ${READINGS.find((r) => r.key === w.reading)?.label.toLowerCase() ?? "this"} yet.`} />;
      const max = Math.max(...rows.map((r) => r.value), w.reading === "cpu" || w.reading === "ram" || w.reading === "disk" || w.reading === "loss" ? 100 : 0);
      return (
        <div className="wlist">
          {rows.map((r) => (
            <button key={r.node.id} type="button" className="wrow" onClick={() => onSelect(r.node.id)} title="Show on the map">
              <span className="wrow-name">{r.node.name}</span><b style={{ color: LEVEL[r.level] }}>{r.text}</b>
              <span className="progress-bar" style={{ gridColumn: "1 / -1", marginTop: 2 }}>
                <span className="progress-fill" style={{ display: "block", width: `${max ? (r.value / max) * 100 : 0}%`, background: LEVEL[r.level] }} /></span>
            </button>))}
        </div>);
    }
    case "problems": {
      const rows = problemRows(ctx.nodes, w.count ?? 8);
      if (!rows.length) return <Empty text="No offline or warning devices." good />;
      return (
        <div className="wlist">
          {rows.map((n) => (
            <button key={n.id} type="button" className="wrow" onClick={() => onSelect(n.id)} title="Show on the map">
              <span className="wrow-name">{n.name} <span className="text-muted" style={{ fontSize: 11 }}>{typeName(n.type)}</span></span>
              <span className={badge(n.status)}>{STATUS_LABEL[n.status]}</span>
              {n.detail && <span className="text-muted wrow-detail">{n.detail}</span>}
            </button>))}
        </div>);
    }
    case "incidents":
      return <IncidentList count={w.count ?? 6} refresh={w.refresh ?? 30} />;
    case "devices": {
      const rows = deviceRows(ctx.nodes, w.count ?? 50);
      return (
        <div className="table-wrap" style={{ maxHeight: h, overflow: "auto" }}>
          <table>
            <thead><tr><th>Device</th><th>Type</th><th>Status</th><th className="hide-mobile">Address / detail</th><th>Reading</th></tr></thead>
            <tbody>
              {rows.map((n) => (
                <tr key={n.id} onClick={() => onSelect(n.id)} style={{ cursor: "pointer" }} title="Show on the map">
                  <td style={{ fontWeight: 600 }}>{n.name}</td><td>{typeName(n.type)}</td>
                  <td><span className={badge(n.status)}>{STATUS_LABEL[n.status]}</span></td>
                  <td className="hide-mobile text-muted" style={{ fontSize: 12 }}>{n.detail}</td><td style={{ fontSize: 12 }}>{mainReading(n)}</td>
                </tr>))}
            </tbody>
          </table>
        </div>);
    }
  }
}

function IncidentList({ count, refresh }: { count: number; refresh: number }) {
  const [items, setItems] = useState<Incident[] | null>(null);
  const [err, setErr] = useState("");
  const load = useCallback(() => {
    api<{ items: Incident[] }>(`/incidents?status=active&limit=${count}`).then((r) => { setItems(r.items); setErr(""); }).catch((e) => setErr(e.message));
  }, [count]);
  usePoll(load, refresh * 1000);
  if (err) return <Empty text={err} />;
  if (!items) return <Empty text="Loading…" />;
  if (!items.length) return <Empty text="No open alerts." good />;
  return (
    <div className="wlist">
      {items.map((i) => (
        <Link key={i.id} to={`/incidents/${i.id}`} className="wrow" style={{ textDecoration: "none", color: "inherit" }}>
          <span className="wrow-name">{i.title}</span><span className={`sev sev-${i.severity}`}>{i.severity}</span>
          <span className="text-muted wrow-detail">{i.status === "acknowledged" ? `Acknowledged${i.acknowledged_by ? ` by ${i.acknowledged_by}` : ""}` : "Open"} · {new Date(i.opened_at).toLocaleString()}</span>
        </Link>))}
    </div>);
}

const Empty = ({ text, good }: { text: string; good?: boolean }) => (
  <div className="empty-chart" style={{ minHeight: 0, height: "100%", color: good ? "var(--green)" : undefined }}>{text}</div>
);

/** Rows for "Export data": what the widget shows, as a table. */
async function widgetData(w: Widget, ctx: Ctx): Promise<{ header: string[]; rows: (string | number | null)[][] }> {
  const dev = (n: GNode) => [n.name, typeName(n.type), STATUS_LABEL[n.status], n.detail, mainReading(n)];
  switch (w.kind) {
    case "kpi": { const v = kpi(w.kpi ?? "online", ctx); return { header: ["Metric", "Value", "Note"], rows: [[KPI_LABEL[w.kpi ?? "online"], v.value, v.sub]] }; }
    case "health": case "status": {
      const c = summarize(ctx.nodes, ctx.edges);
      return { header: ["Status", "Devices"], rows: [...(["up", "warning", "down", "unknown"] as const).map((k) => [STATUS_LABEL[k], c[k]]),
        ["Availability %", availability(ctx.nodes)]] };
    }
    case "types": return { header: ["Type", "Devices"], rows: typeCounts(ctx.nodes).map((r) => [typeName(r.type), r.count]) };
    case "top": return { header: ["Device", "Type", READINGS.find((r) => r.key === w.reading)?.label ?? "Value", "Level"],
      rows: topRows(ctx.nodes, w.reading ?? "cpu", w.count ?? 5, w.warn, w.crit).map((r) => [r.node.name, typeName(r.node.type), r.text, r.level]) };
    case "problems": return { header: ["Device", "Type", "Status", "Detail", "Reading"], rows: problemRows(ctx.nodes, w.count ?? 8).map(dev) };
    case "devices": return { header: ["Device", "Type", "Status", "Detail", "Reading"], rows: deviceRows(ctx.nodes, w.count ?? 50).map(dev) };
    case "incidents": {
      const r = await api<{ items: Incident[] }>(`/incidents?status=active&limit=${w.count ?? 6}`);
      return { header: ["Id", "Severity", "Status", "Title", "Opened"], rows: r.items.map((i) => [i.id, i.severity, i.status, i.title, i.opened_at]) };
    }
  }
}

// ── add and settings panels ─────────────────────────────────────────────────

function Drawer({ title, onClose, children, footer }: { title: string; onClose: () => void; children: React.ReactNode; footer?: React.ReactNode }) {
  useEffect(() => {
    const esc = (e: KeyboardEvent) => { if (e.key === "Escape") onClose(); };
    document.addEventListener("keydown", esc);
    return () => document.removeEventListener("keydown", esc);
  }, [onClose]);
  return (
    <div className="wdrawer-back" onMouseDown={(e) => { if (e.target === e.currentTarget) onClose(); }}>
      <aside className="wdrawer panel" role="dialog" aria-modal="true" aria-label={title}>
        <div className="panel-head" style={{ marginBottom: 10 }}><div className="panel-title">{title}</div>
          <button type="button" className="icon-btn" aria-label="Close" onClick={onClose}>✕</button></div>
        <div className="wdrawer-body">{children}</div>
        {footer && <div className="wdrawer-foot">{footer}</div>}
      </aside>
    </div>
  );
}

function AddPanel({ onAdd, onClose }: { onAdd: (k: WidgetKind) => void; onClose: () => void }) {
  const groups = Object.entries(KINDS).reduce<Record<string, [WidgetKind, (typeof KINDS)[WidgetKind]][]>>((a, [k, v]) => {
    (a[v.category] ??= []).push([k as WidgetKind, v]); return a;
  }, {});
  return (
    <Drawer title="Add a widget" onClose={onClose}>
      {Object.entries(groups).map(([cat, items]) => (
        <div key={cat} style={{ marginBottom: 14 }}>
          <div className="text-muted" style={{ fontSize: 11, textTransform: "uppercase", letterSpacing: ".6px", fontWeight: 700, marginBottom: 6 }}>{cat}</div>
          {items.map(([k, v]) => (
            <button key={k} type="button" className="wrow" onClick={() => onAdd(k)}>
              <span className="wrow-name">{v.label}</span><span className="text-muted" style={{ fontSize: 11 }}>{v.def[0]} × {v.def[1]}</span>
              <span className="text-muted wrow-detail">{v.hint}</span>
            </button>))}
        </div>))}
    </Drawer>
  );
}

function SettingsPanel({ w, onSave, onClose }: { w: Widget; onSave: (w: Widget) => void; onClose: () => void }) {
  const [d, setD] = useState<Widget>(w);
  const k = KINDS[w.kind];
  const set = (p: Partial<Widget>) => setD((x) => ({ ...x, ...p }));
  const range = (lo: number, hi: number) => Array.from({ length: hi - lo + 1 }, (_, i) => lo + i);
  const zones = READINGS.find((r) => r.key === (d.reading ?? "cpu"))?.zones;
  const num = (v: string) => (v.trim() === "" ? undefined : Number(v));
  return (
    <Drawer title={`Edit · ${k.label}`} onClose={onClose} footer={<>
      <button type="button" className="btn btn-sm btn-ghost" onClick={() => setD(resetWidget(w))}>Reset to default</button>
      <span style={{ flex: 1 }} />
      <button type="button" className="btn btn-sm btn-ghost" onClick={onClose}>Cancel</button>
      <button type="button" className="btn btn-sm btn-primary" onClick={() => onSave(d)}>Save</button></>}>
      <div className="form-group"><label htmlFor="w-title">Title</label>
        <input id="w-title" value={d.title} maxLength={80} onChange={(e) => set({ title: e.target.value })} /></div>
      <div className="wform-row">
        <div className="form-group"><label htmlFor="w-w">Width (columns)</label>
          <select id="w-w" value={d.w} onChange={(e) => set({ w: Number(e.target.value) })}>{range(k.min[0], k.max[0]).map((v) => <option key={v}>{v}</option>)}</select></div>
        <div className="form-group"><label htmlFor="w-h">Height (rows)</label>
          <select id="w-h" value={d.h} onChange={(e) => set({ h: Number(e.target.value) })}>{range(k.min[1], k.max[1]).map((v) => <option key={v}>{v}</option>)}</select></div>
      </div>
      <div className="text-muted" style={{ fontSize: 12, margin: "-4px 0 12px" }}>
        {k.label}: default {k.def[0]} × {k.def[1]}, from {k.min[0]} × {k.min[1]} up to {k.max[0]} × {k.max[1]}.</div>
      {w.kind === "kpi" && <div className="form-group"><label htmlFor="w-kpi">Shows</label>
        <select id="w-kpi" value={d.kpi} onChange={(e) => set({ kpi: e.target.value as KpiMetric })}>
          {Object.entries(KPI_LABEL).map(([v, l]) => <option key={v} value={v}>{l}</option>)}</select></div>}
      {w.kind === "top" && <>
        <div className="form-group"><label htmlFor="w-reading">Reading</label>
          <select id="w-reading" value={d.reading} onChange={(e) => set({ reading: e.target.value as Reading, warn: undefined, crit: undefined })}>
            {READINGS.map((r) => <option key={r.key} value={r.key}>{r.label}</option>)}</select></div>
        <div className="wform-row">
          <div className="form-group"><label htmlFor="w-warn">Warning at</label>
            <input id="w-warn" type="number" placeholder={zones ? String(zones[0]) : "none"} value={d.warn ?? ""} onChange={(e) => set({ warn: num(e.target.value) })} /></div>
          <div className="form-group"><label htmlFor="w-crit">Critical at</label>
            <input id="w-crit" type="number" placeholder={zones ? String(zones[1]) : "none"} value={d.crit ?? ""} onChange={(e) => set({ crit: num(e.target.value) })} /></div>
        </div>
        <div className="text-muted" style={{ fontSize: 12, margin: "-4px 0 12px" }}>Leave empty to use the usual levels{zones ? ` (${zones[0]} / ${zones[1]})` : ""}.</div>
      </>}
      {(w.kind === "top" || w.kind === "problems" || w.kind === "incidents" || w.kind === "devices") &&
        <div className="form-group"><label htmlFor="w-count">Rows</label>
          <input id="w-count" type="number" min={1} max={200} value={d.count ?? ""} onChange={(e) => set({ count: num(e.target.value) })} /></div>}
      {w.kind === "incidents" && <div className="form-group"><label htmlFor="w-refresh">Refresh every</label>
        <select id="w-refresh" value={d.refresh} onChange={(e) => set({ refresh: Number(e.target.value) })}>
          {REFRESH_CHOICES.map((s) => <option key={s} value={s}>{s < 60 ? `${s} seconds` : `${s / 60} minute${s > 60 ? "s" : ""}`}</option>)}</select></div>}
      {w.kind !== "incidents" && <div className="text-muted" style={{ fontSize: 12, marginBottom: 12 }}>Refreshes with the map (every 30 seconds).</div>}
      <label className="topo-field" style={{ color: "var(--text)" }}>
        <input type="checkbox" checked={!d.hidden} onChange={(e) => set({ hidden: !e.target.checked })} />Show this widget</label>
    </Drawer>
  );
}
