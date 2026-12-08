/** Ticket charts shared by the Incidents list, Ticket reports and Home (data from GET /tickets/stats). */
import { useEffect, useState } from "react";
import EChart, { token } from "./EChart";
import { api } from "../lib/api";
import { every } from "../lib/poll";
import { subscribe } from "../lib/live";
import { STATUS_LABEL, TYPE_LABEL } from "../lib/incidents";

export type TicketStats = {
  days: string[];
  opened_by_type: Record<string, number[]>;
  resolved: number[];
  backlog: number[];
  sla_met_pct: (number | null)[];
  median_resolve_hours: (number | null)[];
  active: {
    total: number; unassigned: number; people: number;
    by_status: Record<string, number>; by_priority: Record<string, number>; by_type: Record<string, number>;
    by_team: Record<string, number>; by_sla: Record<string, number>;
  };
};

export const TYPE_COLOR: Record<string, string> = {
  incident: "--red", service_request: "--accent", problem: "--orange", change: "--violet", task: "--green",
};
export const PRIORITY_COLOR: Record<string, string> = {
  critical: "--red", high: "--orange", medium: "--yellow", low: "--accent", info: "--series-6",
};
export const STATUS_COLOR: Record<string, string> = {
  new: "--red", open: "--orange", in_progress: "--accent", pending: "--yellow", on_hold: "--violet", resolved: "--green", closed: "--series-6",
};
export const SLA_COLOR: Record<string, string> = {
  breached: "--red", due_soon: "--orange", on_track: "--green", paused: "--violet", none: "--series-6",
};
export const SLA_LABEL: Record<string, string> = {
  breached: "Breached", due_soon: "Due within an hour", on_track: "On track", paused: "Paused", none: "No SLA",
};

/** Poll /tickets/stats; refreshes on ticket changes and every 30 s. */
export function useTicketStats(days = 14, query = ""): TicketStats | null {
  const [st, setSt] = useState<TicketStats | null>(null);
  useEffect(() => {
    let alive = true;
    const load = () => api<TicketStats>(`/tickets/stats?days=${days}${query ? `&${query}` : ""}`)
      .then((r) => { if (alive) setSt(r); }).catch(() => undefined);
    load();
    const stop = every(load, 30000);
    const off = subscribe("incidents", load);
    return () => { alive = false; stop(); off(); };
  }, [days, query]);
  return st;
}

const nameOf = (k: string, labels?: Record<string, string>) =>
  labels?.[k] ?? STATUS_LABEL[k] ?? TYPE_LABEL[k] ?? (k ? k[0].toUpperCase() + k.slice(1).replace(/_/g, " ") : k);
const dayLabel = (x: string) => new Date(`${x}T00:00:00`).toLocaleDateString(undefined, { day: "numeric", month: "short" });

function axes(days: string[]) {
  return {
    grid: { left: 4, right: 8, top: 30, bottom: 4, containLabel: true },
    legend: { top: 0, right: 0, icon: "roundRect", itemWidth: 10, itemHeight: 10, textStyle: { color: token("--chart-text") } },
    tooltip: { trigger: "axis", backgroundColor: token("--tooltip-bg"), borderWidth: 0, textStyle: { color: token("--tooltip-text") } },
    xAxis: { type: "category", data: days.map(dayLabel), axisLabel: { color: token("--chart-text") },
             axisLine: { lineStyle: { color: token("--chart-grid") } }, axisTick: { show: false } },
  };
}
const yAxis = (extra: Record<string, unknown> = {}) => ({
  type: "value", minInterval: 1, axisLabel: { color: token("--chart-text") }, splitLine: { lineStyle: { color: token("--chart-grid") } }, ...extra,
});

/** Opened per day (stacked by type) with resolved and backlog lines. */
export function FlowChart({ st, height = 230 }: { st: TicketStats; height?: number }) {
  return <EChart height={height} deps={[st]} build={() => ({
    ...axes(st.days),
    yAxis: yAxis(),
    series: [
      ...Object.entries(st.opened_by_type).map(([t, v]) => ({
        name: TYPE_LABEL[t] ?? t, type: "bar", stack: "o", barMaxWidth: 22, data: v, itemStyle: { color: token(TYPE_COLOR[t] ?? "--series-1"), borderRadius: 2 } })),
      { name: "Resolved", type: "line", smooth: true, symbolSize: 5, data: st.resolved, itemStyle: { color: token("--green") }, lineStyle: { width: 2 } },
      { name: "Open (backlog)", type: "line", smooth: true, symbol: "none", data: st.backlog,
        itemStyle: { color: token("--chart-text") }, lineStyle: { width: 1.5, type: "dashed" } },
    ],
  })} />;
}

/** SLA met % (bars) and median time to resolve (line) per day. */
export function SlaTrendChart({ st, height = 230 }: { st: TicketStats; height?: number }) {
  return <EChart height={height} deps={[st]} build={() => ({
    ...axes(st.days),
    yAxis: [yAxis({ max: 100, axisLabel: { color: token("--chart-text"), formatter: "{value}%" } }),
            yAxis({ minInterval: 0, axisLabel: { color: token("--chart-text"), formatter: "{value}h" }, splitLine: { show: false } })],
    series: [
      { name: "Resolution SLA met", type: "bar", barMaxWidth: 18, data: st.sla_met_pct,
        itemStyle: { color: (p: { value: number | null }) => token((p.value ?? 100) >= 90 ? "--green" : (p.value ?? 0) >= 70 ? "--yellow" : "--red"), borderRadius: 2 } },
      { name: "Median time to resolve", type: "line", yAxisIndex: 1, smooth: true, connectNulls: true, symbolSize: 5,
        data: st.median_resolve_hours, itemStyle: { color: token("--accent") } },
    ],
  })} />;
}

/** Donut with a centre figure and a clickable legend list beside it. */
export function Donut({ data, colors, labels, center, sub, onPick, size = 150 }: {
  data: Record<string, number>; colors: Record<string, string>; labels?: Record<string, string>;
  center?: string | number; sub?: string; onPick?: (key: string) => void; size?: number;
}) {
  const order = Object.keys(colors);
  const rows = Object.entries(data).filter(([, v]) => v > 0)
    .sort((a, b) => (order.indexOf(a[0]) + 99 * +(order.indexOf(a[0]) < 0)) - (order.indexOf(b[0]) + 99 * +(order.indexOf(b[0]) < 0)) || b[1] - a[1]);
  const total = rows.reduce((n, [, v]) => n + v, 0);
  const color = (k: string) => token(colors[k] ?? `--series-${(rows.findIndex((r) => r[0] === k) % 8) + 1}`);
  if (!total) return <div className="empty-chart" style={{ minHeight: size }}><b>Nothing open</b>No active tickets.</div>;
  return (
    <div className="tc-donut">
      <div className="donut-box" style={{ width: size, height: size }}>
        <EChart height={size} deps={[data]} build={() => ({
          tooltip: { trigger: "item", backgroundColor: token("--tooltip-bg"), borderWidth: 0, textStyle: { color: token("--tooltip-text") } },
          series: [{ type: "pie", radius: ["66%", "90%"], label: { show: false }, padAngle: 1,
            data: rows.map(([k, v]) => ({ name: nameOf(k, labels), value: v, itemStyle: { color: color(k) } })) }],
        })} />
        <div className="donut-mid"><b>{center ?? total}</b><span>{sub ?? "open"}</span></div>
      </div>
      <div className="tc-legend">
        {rows.map(([k, v]) => (
          <button key={k} type="button" className="tc-leg" onClick={onPick ? () => onPick(k) : undefined} disabled={!onPick}>
            <i style={{ background: color(k) }} />
            <span>{nameOf(k, labels)}</span>
            <b>{v}</b><small>{Math.round((v * 100) / total)}%</small>
          </button>
        ))}
      </div>
    </div>
  );
}

/** Horizontal bars, one row per item (teams, categories, people). */
export function HBars({ data, color = "--accent", max = 8 }: { data: Record<string, number>; color?: string; max?: number }) {
  const rows = Object.entries(data).sort((a, b) => b[1] - a[1]).slice(0, max);
  const top = Math.max(1, ...rows.map((r) => r[1]));
  if (!rows.length) return <div className="empty-chart" style={{ minHeight: 100 }}>Nothing yet.</div>;
  return (
    <div className="tc-hbars">
      {rows.map(([k, v]) => (
        <div key={k} className="tc-hbar"><span title={k}>{k}</span>
          <div className="tc-track"><i style={{ width: `${(v * 100) / top}%`, background: `var(${color})` }} /></div><b>{v}</b></div>
      ))}
    </div>
  );
}
