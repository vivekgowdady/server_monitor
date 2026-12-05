/** CloudWatch graphs for one cloud resource (RDS / EC2 / S3), used by Cloud resources and Database health. */
import { useEffect, useState } from "react";
import { api } from "../lib/api";
import { every } from "../lib/poll";
import Chart, { type Series } from "./Chart";

export type Unit = "%" | "count" | "bytes" | "bytes/s" | "ops/s" | "ms" | "s";
type CW = { kind: string; period_secs: number; hours: number; charts: { key: string; title: string; unit: Unit; series: { name: string; data: [number, number][] }[] }[] };

export const COLORS = ["g:ocean", "g:violet", "g:sunset", "g:mint", "g:pink"];

export function fmtBytes(v: number): string {
  const a = Math.abs(v);
  return a >= 1e12 ? `${(v / 1e12).toFixed(2)} TB` : a >= 1e9 ? `${(v / 1e9).toFixed(2)} GB` : a >= 1e6 ? `${(v / 1e6).toFixed(1)} MB`
    : a >= 1e3 ? `${(v / 1e3).toFixed(1)} KB` : `${Math.round(v)} B`;
}
export function fmtNum(v: number): string {
  const a = Math.abs(v);
  return a >= 1e6 ? `${(v / 1e6).toFixed(1)} M` : a >= 1e4 ? `${(v / 1e3).toFixed(1)} k` : a >= 100 ? `${Math.round(v)}` : a >= 10 ? v.toFixed(1)
    : a >= 1 || a === 0 ? v.toFixed(2) : `${Number(v.toPrecision(2))}`;            // 0.025, not a row of "0.03"
}
/** Value formatter for a chart's unit. */
export function unitFormat(unit: Unit): (v: number) => string {
  switch (unit) {
    case "%": return (v) => `${v.toFixed(1)}%`;
    case "bytes": return fmtBytes;
    case "bytes/s": return (v) => `${fmtBytes(v)}/s`;
    case "ops/s": return (v) => `${fmtNum(v)}/s`;
    case "ms": return (v) => `${v >= 100 ? Math.round(v) : v.toFixed(2)} ms`;
    case "s": return (v) => (v >= 60 ? `${(v / 60).toFixed(1)} min` : `${v.toFixed(1)} s`);
    default: return fmtNum;
  }
}

/** One small chart card in a graph grid. */
export function GraphCard({ title, sub, series, unit, max }: { title: string; sub?: string; series: Series[]; unit: Unit; max?: number }) {
  return (
    <div className="graph-card">
      <div className="graph-card-head"><b>{title}</b>{sub && <span>{sub}</span>}</div>
      <Chart height={150} series={series} legend={series.length > 1} max={max} valueFormat={unitFormat(unit)} />
    </div>
  );
}

export default function CloudMetrics({ resourceId, hours, title }: { resourceId: number; hours: number; title?: string }) {
  const [d, setD] = useState<CW | null>(null);
  const [err, setErr] = useState("");
  useEffect(() => {
    let alive = true;
    setErr("");
    const load = () => api<CW>(`/cloud/resources/${resourceId}/metrics?hours=${hours}`)
      .then((x) => { if (alive) setD(x); }).catch((e) => { if (alive) setErr(e instanceof Error ? e.message : "Could not read CloudWatch"); });
    load();
    const stop = every(load, 120000);
    return () => { alive = false; stop(); };
  }, [resourceId, hours]);
  if (err) return <div className="flash warning" style={{ margin: 0 }}>{err}</div>;
  if (!d) return <div className="text-muted" style={{ fontSize: 12 }}>Reading CloudWatch…</div>;
  return (
    <div>
      {title && <div className="graph-section-title">{title} <span className="text-muted">· every {d.period_secs >= 3600 ? `${d.period_secs / 3600} h` : `${d.period_secs / 60} min`}</span></div>}
      {d.charts.length === 0 ? <div className="text-muted" style={{ fontSize: 12 }}>CloudWatch has no data for this period yet.</div> : (
        <div className="graph-grid">
          {d.charts.map((c) => (
            <GraphCard key={c.key} title={c.title} unit={c.unit} max={c.unit === "%" ? 100 : undefined}
                       series={c.series.map((s, i) => ({ name: s.name, data: s.data, color: COLORS[i % COLORS.length], area: c.series.length === 1 }))} />))}
        </div>)}
    </div>
  );
}
