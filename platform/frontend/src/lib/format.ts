export function fmtPct(v: number | null | undefined, digits = 0): string {
  return v == null ? "—" : `${v.toFixed(digits)}%`;
}

export function fmtNum(v: number | null | undefined, digits = 1): string {
  return v == null ? "—" : v.toFixed(digits);
}

/** 3725 → "1h 2m", 90000 → "1d 1h" */
export function fmtDuration(secs: number | null | undefined): string {
  if (secs == null) return "—";
  const s = Math.max(0, Math.round(secs));
  const d = Math.floor(s / 86400), h = Math.floor((s % 86400) / 3600), m = Math.floor((s % 3600) / 60);
  if (d) return `${d}d ${h}h`;
  if (h) return `${h}h ${m}m`;
  if (m) return `${m}m ${s % 60}s`;
  return `${s}s`;
}

export function fmtAgo(iso: string | null | undefined): string {
  if (!iso) return "never";
  const secs = (Date.now() - new Date(iso).getTime()) / 1000;
  if (!isFinite(secs)) return "—";
  if (secs < 5) return "just now";
  return `${fmtDuration(secs)} ago`;
}

export function fmtDateTime(iso: string | number | null | undefined): string {
  if (iso == null) return "—";
  const d = typeof iso === "number" ? new Date(iso * 1000) : new Date(iso);
  return isNaN(d.getTime()) ? "—" : d.toLocaleString();
}

/** KB/s → readable rate */
export function fmtKbs(v: number | null | undefined): string {
  if (v == null) return "—";
  if (v >= 1024 * 1024) return `${(v / 1024 / 1024).toFixed(1)} GB/s`;
  if (v >= 1024) return `${(v / 1024).toFixed(1)} MB/s`;
  return `${v.toFixed(1)} KB/s`;
}

export function fmtMb(v: number | null | undefined): string {
  if (v == null) return "—";
  return v >= 1024 ? `${(v / 1024).toFixed(1)} GB` : `${v.toFixed(0)} MB`;
}

/** Colour class for a value against [warn, crit] thresholds. */
export function level(v: number | null | undefined, zones: number[] | undefined): "ok" | "warn" | "crit" {
  if (v == null || !zones) return "ok";
  if (v >= zones[1]) return "crit";
  if (v >= zones[0]) return "warn";
  return "ok";
}
