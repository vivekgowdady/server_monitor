/**
 * Disk-full prediction: shared types/helpers, and the card shown on the
 * server page (same dash-card / an-part-table look as the other cards).
 */
import { useEffect, useMemo, useState } from "react";
import Chart, { type Series } from "./Chart";
import { api } from "../lib/api";
import { every } from "../lib/poll";

export type Forecast = {
  mountpoint: string; fstype: string | null;
  status: "learning" | "stable" | "growing" | "full";
  used_gb: number | null; total_gb: number | null; free_gb: number | null; percent: number | null;
  growth_gb_per_day: number | null; days_to_full: number | null; full_at: string | null;
  confidence: "high" | "medium" | "low" | null; r2: number | null; history_hours: number; trend_since: string | null;
  points?: [number, number][];
};

export const gbText = (v: number | null | undefined) => (v == null ? "—" : v >= 1024 ? `${(v / 1024).toFixed(2)} TB` : `${v.toFixed(1)} GB`);

export function daysText(f: Forecast): string {
  if (f.status === "full") return "Full now";
  if (f.status === "learning") return "Learning…";
  if (f.status === "stable") return "Not growing";
  const d = f.days_to_full;
  if (d == null) return "Over 10 years";
  if (d < 1) return `~${Math.max(1, Math.round(d * 24))} hours`;
  if (d < 60) return `~${Math.round(d)} day${Math.round(d) === 1 ? "" : "s"}`;
  if (d < 730) return `~${Math.round(d / 30)} months`;
  return `~${(d / 365).toFixed(1)} years`;
}

/** Colour of the "full in" value: red ≤ 7 days, yellow ≤ 30, green otherwise. */
export function daysColor(f: Forecast): string | undefined {
  if (f.status === "full") return "var(--red)";
  if (f.status !== "growing" || f.days_to_full == null) return f.status === "stable" ? "var(--green)" : undefined;
  return f.days_to_full <= 7 ? "var(--red)" : f.days_to_full <= 30 ? "var(--yellow)" : "var(--green)";
}

export function growthText(f: Forecast): string {
  const g = f.growth_gb_per_day;
  if (g == null) return "—";
  const a = Math.abs(g);
  const v = a >= 1 ? a.toFixed(1) : a >= 0.1 ? a.toFixed(2) : a.toFixed(3);
  return `${g >= 0 ? "+" : "−"}${v} GB/day`;
}

export const STATUS_BADGE: Record<Forecast["status"], string> = {
  full: "badge-offline", growing: "badge-warning", stable: "badge-online", learning: "badge-info",
};

export function DiskForecastCard({ table }: { table: string }) {
  const [parts, setParts] = useState<Forecast[] | null>(null);
  const [err, setErr] = useState("");
  const [sel, setSel] = useState("");
  useEffect(() => {
    let live = true;
    const load = () => api<{ partitions: Forecast[] }>(`/servers/${table}/disk-forecast`)
      .then((r) => { if (live) { setParts(r.partitions); setErr(""); } })
      .catch((e) => live && setErr(e.message));
    load();
    const stop = every(load, 300000);
    return () => { live = false; stop(); };
  }, [table]);

  const cur = parts?.find((p) => p.mountpoint === sel) ?? parts?.[0];
  const series = useMemo<Series[]>(() => {
    if (!cur?.points?.length) return [];
    const used: Series = { name: "Used", color: "g:sunset", area: true, data: cur.points.map(([t, v]) => [t * 1000, v]) };
    const out = [used];
    if (cur.status === "growing" && cur.growth_gb_per_day && cur.used_gb != null && cur.total_gb != null) {
      // Projection from the last reading, capped at 30 days or the full date.
      const t0 = cur.points[cur.points.length - 1][0] * 1000;
      const days = Math.min(cur.days_to_full ?? 30, 30);
      out.push({ name: "Projected", color: "--red", dashed: true,
        data: [[t0, cur.used_gb], [t0 + days * 86400000, Math.min(cur.total_gb, cur.used_gb + cur.growth_gb_per_day * days)]] });
      out.push({ name: "Size", color: "--text-muted", dashed: true, data: [[cur.points[0][0] * 1000, cur.total_gb], [t0 + days * 86400000, cur.total_gb]] });
    }
    return out;
  }, [cur]);

  if (!parts && !err) return null;
  return (
    <div className="dash-card" style={{ marginBottom: 14 }}>
      <div className="dash-card-header"><span className="dash-card-title">Disk Forecast</span>
        <span className="dash-card-sub-note">when each partition will be full at its current growth rate</span></div>
      {err ? <p className="text-muted" style={{ margin: 0, fontSize: 13 }}>{err}</p>
        : !parts?.length ? <p className="text-muted" style={{ margin: 0, fontSize: 13 }}>No disk data yet.</p> : (
        <>
          <div className="an-part-wrap">
            <table className="an-part-table">
              <thead><tr><th>Mount</th><th>Usage</th><th>Free</th><th>Growth</th><th>Full in</th><th>Expected</th><th>Trend</th></tr></thead>
              <tbody>{parts.map((p) => (
                <tr key={p.mountpoint} onClick={() => setSel(p.mountpoint)} style={{ cursor: "pointer", background: cur?.mountpoint === p.mountpoint ? "var(--bg-hover)" : undefined }}>
                  <td className="mono">{p.mountpoint}</td>
                  <td><div className="an-part-bar"><div><i style={{ width: `${Math.min(p.percent ?? 0, 100)}%`, background: "var(--g-sunset)" }} /></div>
                    <b>{p.percent == null ? "—" : `${p.percent.toFixed(1)}%`}</b></div></td>
                  <td>{gbText(p.free_gb)}</td>
                  <td style={{ color: (p.growth_gb_per_day ?? 0) > 0 && p.status === "growing" ? "var(--yellow)" : undefined }}>{growthText(p)}</td>
                  <td><b style={{ color: daysColor(p) }}>{daysText(p)}</b></td>
                  <td className="text-muted">{p.full_at ? new Date(p.full_at).toLocaleDateString([], { day: "2-digit", month: "short", year: "numeric" }) : "—"}</td>
                  <td><span className={`badge ${STATUS_BADGE[p.status]}`}>{p.status}</span>
                    {p.confidence && p.status === "growing" && <div style={{ fontSize: 11, color: "var(--text-muted)" }}>{p.confidence} confidence</div>}</td>
                </tr>))}</tbody>
            </table>
          </div>
          {cur && series.length > 0 && (
            <div style={{ marginTop: 12 }}>
              <span className="an-sub-title">Used space on <span className="mono">{cur.mountpoint}</span>{cur.status === "growing" ? " and projection" : ""}</span>
              <div style={{ marginTop: 6 }}><Chart height={170} series={series} valueFormat={(v) => gbText(v)} /></div>
            </div>
          )}
          <div className="field-hint" style={{ marginTop: 8 }}>
            Straight-line trend of the last 14 days of data (since the last clean-up, if space was freed).
            {cur?.status === "learning" ? ` Needs at least 6 hours of history; ${cur.history_hours} h so far.` : ""}
          </div>
        </>
      )}
    </div>
  );
}
