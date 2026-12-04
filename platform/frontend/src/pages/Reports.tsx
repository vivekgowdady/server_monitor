import { useEffect, useMemo, useState } from "react";
import Chart, { type Series } from "../components/Chart";
import { api, apiDownload } from "../lib/api";
import { fmtDuration, fmtKbs } from "../lib/format";

type Opt = { id: string; label: string };
type ServerOpt = { table_name: string; system_name: string; location: string; status: string; organization?: string; department?: string };
type Options = { servers: ServerOpt[]; metrics: Opt[]; sections: Opt[]; intervals: Opt[]; max_range_days: number; max_servers: number };
type Stat = { min: number | null; avg: number | null; p95: number | null; max: number | null };
type Gap = { start: string; end: string; seconds: number };
type Srv = {
  table_name: string; name: string; location: string; os?: string; hostname?: string; public_ip?: string; status?: string;
  samples: number; first_ts?: string; last_ts?: string; coverage_pct?: number; gaps?: Gap[]; error?: string;
  ram_total_gb?: number | null; uptime_seconds?: number | null; alert_count?: number;
  stats?: { cpu: Stat; ram: Stat; swap: Stat; temp: Stat; net_up: { avg: number | null; max: number | null }; net_down: { avg: number | null; max: number | null } };
  series?: Record<string, (number | null)[]> & { t: string[] };
  disks?: { mount: string; percent: number | null; used_gb: number | null; total_gb: number | null; fstype?: string }[];
  gpus?: { name: string; type?: string; load: number | null; temp: number | null; vram_used_mb: number | null; vram_total_mb: number | null }[];
};
type Doc = {
  title: string; period: { start: string; end: string; bucket_seconds: number; interval: string };
  generated_at: string; generated_by: string; sections: string[];
  totals: { servers: number; with_data: number; samples: number; alerts: number; alerts_failed: number;
    cpu_avg: number | null; cpu_peak: number | null; ram_avg: number | null; ram_peak: number | null; coverage_avg: number | null };
  servers: Srv[]; alerts: { time: string; server: string; label: string; subject: string; success: boolean }[]; alerts_truncated: boolean;
};
type Table = { columns: string[]; rows: string[][]; truncated: boolean };

const pad = (n: number) => String(n).padStart(2, "0");
const toInput = (d: Date) => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
const fmtDt = (iso: string) => new Date(iso).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
const pct = (v: number | null | undefined) => (v == null ? "—" : `${v.toFixed(1)}%`);
const PRESETS: [string, () => [Date, Date]][] = [
  ["Last 24 hours", () => [new Date(Date.now() - 864e5), new Date()]],
  ["Last 7 days", () => [new Date(Date.now() - 7 * 864e5), new Date()]],
  ["Last 30 days", () => [new Date(Date.now() - 30 * 864e5), new Date()]],
  ["This month", () => { const n = new Date(); return [new Date(n.getFullYear(), n.getMonth(), 1), n]; }],
  ["Last month", () => { const n = new Date(); return [new Date(n.getFullYear(), n.getMonth() - 1, 1), new Date(n.getFullYear(), n.getMonth(), 1)]; }],
];
const DEFAULT_SECTIONS = ["summary", "availability", "cpu", "memory", "disk", "network", "temperature", "gpu", "alerts"];
const DEFAULT_METRICS = ["status", "cpu", "ram", "swap", "disk", "cpu_temp"];

function hot(v: number | null | undefined, warn: number, crit: number) {
  return v == null ? "" : v >= crit ? "hot" : v >= warn ? "warm" : "";
}

function series(s: Srv, keys: [string, string, string, boolean?][]): Series[] {
  const t = (s.series?.t ?? []).map((x) => Date.parse(x));
  return keys.map(([k, name, color, dashed]) => ({
    name, color, dashed, area: !dashed,
    data: t.map((ts, i) => [ts, s.series?.[k]?.[i] ?? null] as [number, number | null]),
  }));
}

function DocChart({ title, s, keys, unit, max, legend, fmt }: {
  title: string; s: Srv; keys: [string, string, string, boolean?][]; unit?: string; max?: number; legend: [string, string, boolean?][];
  fmt?: (v: number) => string;
}) {
  const data = useMemo(() => series(s, keys), [s, keys]);
  return (
    <div className="doc-chart">
      <div className="ct"><span>{title}</span>
        <span className="lg">{legend.map(([l, c, dash]) => <span key={l}><i className={dash ? "dash" : ""} style={{ background: c }} />{l}</span>)}</span>
      </div>
      <div className="cv"><Chart series={data} height={190} unit={unit} max={max} svg legend={false} valueFormat={fmt} /></div>
    </div>
  );
}

function StatRow({ label, st, unit = "%", warn = 70, crit = 90 }: { label: string; st?: Stat; unit?: string; warn?: number; crit?: number }) {
  const f = (v: number | null | undefined) => (v == null ? "—" : `${v.toFixed(1)}${unit}`);
  return (
    <tr><td>{label}</td>
      <td className="n">{f(st?.min)}</td><td className="n">{f(st?.avg)}</td>
      <td className={`n ${hot(st?.p95, warn, crit)}`}>{f(st?.p95)}</td><td className={`n ${hot(st?.max, warn, crit)}`}>{f(st?.max)}</td></tr>
  );
}

function ServerSection({ s, sections }: { s: Srv; sections: Set<string> }) {
  const on = (k: string) => sections.has(k);
  const st = s.stats;
  return (
    <section className="doc-server">
      <div className="ds-head">
        <div><h3>{s.name}</h3><div className="sub">{s.location}{s.hostname ? ` · ${s.hostname}` : ""}{s.public_ip ? ` · ${s.public_ip}` : ""}{s.os ? ` · ${s.os}` : ""}</div></div>
        {s.status && <span className={`ds-badge ${s.status === "online" ? "online" : "offline"}`}>{s.status.toUpperCase()} now</span>}
      </div>
      {s.error || !s.samples ? (
        <div className="doc-empty" style={{ marginTop: 12 }}>{s.error ?? "No readings from this server in the selected period."}</div>
      ) : (
        <>
          <div className="ds-kpis">
            <div className="dk"><div className="l">Avg CPU</div><div className="v">{pct(st?.cpu.avg)}</div><div className="s">peak {pct(st?.cpu.max)}</div></div>
            <div className="dk" style={{ ["--dk-g" as string]: "var(--g-violet)" }}><div className="l">Avg RAM</div><div className="v">{pct(st?.ram.avg)}</div><div className="s">{s.ram_total_gb ? `of ${s.ram_total_gb} GB` : `peak ${pct(st?.ram.max)}`}</div></div>
            <div className="dk" style={{ ["--dk-g" as string]: "var(--g-mint)" }}><div className="l">Data coverage</div><div className="v">{pct(s.coverage_pct)}</div><div className="s">{s.gaps?.length ?? 0} gap{s.gaps?.length === 1 ? "" : "s"}</div></div>
            <div className="dk" style={{ ["--dk-g" as string]: "var(--g-sunset)" }}><div className="l">Peak temp</div><div className="v">{st?.temp.max != null ? `${st.temp.max.toFixed(0)}°C` : "—"}</div><div className="s">avg {st?.temp.avg != null ? `${st.temp.avg.toFixed(0)}°C` : "—"}</div></div>
            <div className="dk" style={{ ["--dk-g" as string]: "var(--g-pink)" }}><div className="l">Alerts</div><div className="v">{s.alert_count ?? 0}</div><div className="s">in this period</div></div>
            <div className="dk"><div className="l">Samples</div><div className="v">{s.samples.toLocaleString()}</div><div className="s">up {fmtDuration(s.uptime_seconds)}</div></div>
          </div>

          <div className="charts-2">
            {on("cpu") && <DocChart title="CPU %" s={s} unit="%" max={100}
              keys={[["cpu_avg", "Average", "g:ocean"], ["cpu_max", "Peak", "--series-2", true]]}
              legend={[["Average", "var(--g-ocean-a)"], ["Peak", "var(--series-2)", true]]} />}
            {on("memory") && <DocChart title="Memory %" s={s} unit="%" max={100}
              keys={[["ram_avg", "RAM", "g:violet"], ["swap_avg", "Swap", "--series-5", true]]}
              legend={[["RAM", "var(--g-violet-a)"], ["Swap", "var(--series-5)", true]]} />}
            {on("network") && <DocChart title="Network" s={s} fmt={fmtKbs}
              keys={[["net_down", "Download", "--series-1"], ["net_up", "Upload", "--series-3"]]}
              legend={[["Download", "var(--series-1)"], ["Upload", "var(--series-3)"]]} />}
            {on("temperature") && (st?.temp.max != null) && <DocChart title="CPU temperature °C" s={s} unit="°C"
              keys={[["temp_avg", "Average", "g:sunset"], ["temp_max", "Peak", "--series-8", true]]}
              legend={[["Average", "var(--g-sunset-a)"], ["Peak", "var(--series-8)", true]]} />}
          </div>

          {(on("cpu") || on("memory") || on("temperature")) && (
            <>
              <div className="doc-h3">Statistics</div>
              <table className="doc-table">
                <thead><tr><th>Metric</th><th className="n">Min</th><th className="n">Average</th><th className="n">95th pct</th><th className="n">Max</th></tr></thead>
                <tbody>
                  {on("cpu") && <StatRow label="CPU" st={st?.cpu} />}
                  {on("memory") && <><StatRow label="RAM" st={st?.ram} warn={80} crit={95} /><StatRow label="Swap" st={st?.swap} warn={40} crit={70} /></>}
                  {on("temperature") && <StatRow label="CPU temperature" st={st?.temp} unit="°C" warn={65} crit={80} />}
                  {on("network") && (
                    <tr><td>Network (avg / peak)</td><td className="n">—</td>
                      <td className="n">↓ {fmtKbs(st?.net_down.avg)} · ↑ {fmtKbs(st?.net_up.avg)}</td><td className="n">—</td>
                      <td className="n">↓ {fmtKbs(st?.net_down.max)} · ↑ {fmtKbs(st?.net_up.max)}</td></tr>
                  )}
                </tbody>
              </table>
            </>
          )}

          {on("availability") && (
            <>
              <div className="doc-h3">Availability</div>
              <p className="doc-note" style={{ marginTop: 0 }}>
                First reading {s.first_ts ? fmtDt(s.first_ts) : "—"} · last reading {s.last_ts ? fmtDt(s.last_ts) : "—"} · {pct(s.coverage_pct)} of the period has data.
              </p>
              {s.gaps && s.gaps.length > 0 ? (
                <table className="doc-table">
                  <thead><tr><th>No data from</th><th>Until</th><th className="n">Duration</th></tr></thead>
                  <tbody>{s.gaps.map((g, i) => <tr key={i}><td>{fmtDt(g.start)}</td><td>{fmtDt(g.end)}</td><td className="n">{fmtDuration(g.seconds)}</td></tr>)}</tbody>
                </table>
              ) : <div className="doc-empty">No gaps in reporting.</div>}
            </>
          )}

          {on("disk") && (
            <>
              <div className="doc-h3">Disks (at end of period)</div>
              {s.disks?.length ? s.disks.map((d) => (
                <div key={d.mount} className="disk-row">
                  <span className="m" title={d.mount}>{d.mount}</span>
                  <span className="bar"><i className={(d.percent ?? 0) < 80 ? "ok" : ""} style={{ width: `${Math.min(d.percent ?? 0, 100)}%` }} /></span>
                  <span className="n">{pct(d.percent)} · {d.used_gb ?? "—"} / {d.total_gb ?? "—"} GB</span>
                </div>
              )) : <div className="doc-empty">No disk data.</div>}
            </>
          )}

          {on("gpu") && s.gpus && s.gpus.length > 0 && (
            <>
              <div className="doc-h3">GPUs (at end of period)</div>
              <table className="doc-table">
                <thead><tr><th>GPU</th><th className="n">Load</th><th className="n">Temp</th><th className="n">VRAM</th></tr></thead>
                <tbody>{s.gpus.map((g, i) => (
                  <tr key={i}><td>{g.name}</td><td className="n">{pct(g.load)}</td><td className="n">{g.temp ? `${g.temp}°C` : "—"}</td>
                    <td className="n">{g.vram_total_mb ? `${g.vram_used_mb} / ${g.vram_total_mb} MB` : "—"}</td></tr>))}</tbody>
              </table>
            </>
          )}
        </>
      )}
    </section>
  );
}

function Document({ doc, raw, logo }: { doc: Doc; raw: Table | null; logo: string }) {
  const sections = new Set(doc.sections);
  const t = doc.totals;
  const withData = doc.servers.filter((s) => s.samples);
  return (
    <article className="doc show">
      <div className="doc-cover">
        <div className="doc-brand">
          <img src={logo} alt="" />
          <div><div className="bn">InfraPulse</div><h2>{doc.title}</h2>
            <div className="doc-period">{fmtDt(doc.period.start)} → {fmtDt(doc.period.end)}</div></div>
        </div>
        <div className="doc-meta">
          <span>Generated</span><b>{fmtDt(doc.generated_at)}</b>
          <span>By</span><b>{doc.generated_by}</b>
          <span>Servers</span><b>{t.servers}</b>
          <span>Resolution</span><b>{fmtDuration(doc.period.bucket_seconds)}</b>
        </div>
      </div>

      {sections.has("summary") && (
        <>
          <div className="doc-h">Executive summary</div>
          <div className="doc-kpis">
            <div className="dk"><div className="l">Servers</div><div className="v">{t.servers}</div><div className="s">{t.with_data} with data</div></div>
            <div className="dk" style={{ ["--dk-g" as string]: "var(--g-mint)" }}><div className="l">Avg coverage</div><div className="v">{pct(t.coverage_avg)}</div><div className="s">of the period</div></div>
            <div className="dk"><div className="l">Avg CPU</div><div className="v">{pct(t.cpu_avg)}</div><div className="s">peak {pct(t.cpu_peak)}</div></div>
            <div className="dk" style={{ ["--dk-g" as string]: "var(--g-violet)" }}><div className="l">Avg RAM</div><div className="v">{pct(t.ram_avg)}</div><div className="s">peak {pct(t.ram_peak)}</div></div>
            <div className="dk" style={{ ["--dk-g" as string]: "var(--g-pink)" }}><div className="l">Alerts</div><div className="v">{t.alerts}</div><div className="s">{t.alerts_failed} not delivered</div></div>
            <div className="dk" style={{ ["--dk-g" as string]: "var(--g-sunset)" }}><div className="l">Readings</div><div className="v">{t.samples.toLocaleString()}</div><div className="s">raw samples</div></div>
          </div>
          {withData.length > 0 && (
            <table className="doc-table" style={{ marginTop: 16 }}>
              <thead><tr><th>Server</th><th className="n">Coverage</th><th className="n">Avg CPU</th><th className="n">Peak CPU</th><th className="n">Avg RAM</th><th className="n">Peak RAM</th><th className="n">Alerts</th></tr></thead>
              <tbody>{doc.servers.map((s) => (
                <tr key={s.table_name}><td>{s.name} <span className="text-muted">({s.location})</span></td>
                  <td className={`n ${s.coverage_pct != null && s.coverage_pct < 95 ? "warm" : ""}`}>{s.samples ? pct(s.coverage_pct) : "no data"}</td>
                  <td className="n">{pct(s.stats?.cpu.avg)}</td><td className={`n ${hot(s.stats?.cpu.max, 70, 90)}`}>{pct(s.stats?.cpu.max)}</td>
                  <td className="n">{pct(s.stats?.ram.avg)}</td><td className={`n ${hot(s.stats?.ram.max, 80, 95)}`}>{pct(s.stats?.ram.max)}</td>
                  <td className="n">{s.alert_count ?? 0}</td></tr>))}</tbody>
            </table>
          )}
        </>
      )}

      {doc.servers.map((s) => <ServerSection key={s.table_name} s={s} sections={sections} />)}

      {sections.has("alerts") && (
        <section className="doc-server">
          <div className="doc-h">Alerts in period</div>
          {doc.alerts.length ? (
            <table className="doc-table">
              <thead><tr><th>Time</th><th>Server</th><th>Event</th><th>Subject</th><th>Delivered</th></tr></thead>
              <tbody>{doc.alerts.map((a, i) => (
                <tr key={i}><td>{fmtDt(a.time)}</td><td>{a.server}</td><td>{a.label}</td><td>{a.subject}</td>
                  <td>{a.success ? <span className="pill-ok">Yes</span> : <span className="pill-bad">No</span>}</td></tr>))}</tbody>
            </table>
          ) : <div className="doc-empty">No alerts in this period.</div>}
          {doc.alerts_truncated && <p className="doc-note">Showing the latest 500 alerts.</p>}
        </section>
      )}

      {sections.has("raw") && raw && (
        <section className="doc-server">
          <div className="doc-h">Raw data</div>
          <div className="table-wrap">
            <table className="doc-table">
              <thead><tr>{raw.columns.map((c) => <th key={c}>{c}</th>)}</tr></thead>
              <tbody>{raw.rows.map((r, i) => <tr key={i}>{r.map((c, j) => <td key={j}>{c}</td>)}</tr>)}</tbody>
            </table>
          </div>
          {raw.truncated && <p className="doc-note">Limited to 1,000 readings per server. Use the CSV export for a shorter period to get everything.</p>}
        </section>
      )}

      <div className="doc-foot"><span>InfraPulse · {doc.title}</span><span>Generated {fmtDt(doc.generated_at)} by {doc.generated_by}</span></div>
    </article>
  );
}

export default function Reports() {
  const [opts, setOpts] = useState<Options | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [q, setQ] = useState("");
  const [picked, setPicked] = useState<string[]>([]);
  const [org, setOrg] = useState("");
  const [dept, setDept] = useState("");
  const [[start, end], setRange] = useState<[string, string]>(() => { const [a, b] = PRESETS[0][1](); return [toInput(a), toInput(b)]; });
  const [preset, setPreset] = useState(PRESETS[0][0]);
  const [interval, setInterval_] = useState("auto");
  const [sections, setSections] = useState<string[]>(DEFAULT_SECTIONS);
  const [metrics, setMetrics] = useState<string[]>(DEFAULT_METRICS);
  const [doc, setDoc] = useState<Doc | null>(null);
  const [raw, setRaw] = useState<Table | null>(null);

  useEffect(() => {
    api<Options>("/reports/options").then((o) => { setOpts(o); setPicked(o.servers.slice(0, o.max_servers).map((s) => s.table_name)); })
      .catch((e) => setError(e.message));
  }, []);

  const orgs = [...new Set((opts?.servers ?? []).map((s) => s.organization || "").filter(Boolean))].sort();
  const depts = [...new Set((opts?.servers ?? []).map((s) => s.department || "").filter(Boolean))].sort();
  const shown = (opts?.servers ?? []).filter((s) => `${s.system_name} ${s.location} ${s.organization ?? ""} ${s.department ?? ""}`.toLowerCase().includes(q.trim().toLowerCase())
    && (!org || s.organization === org) && (!dept || s.department === dept));
  const toggle = <T,>(list: T[], v: T) => (list.includes(v) ? list.filter((x) => x !== v) : [...list, v]);
  const tableBody = (mode: "range") => ({ table_names: picked, mode, metrics, start, end });

  async function generate() {
    setBusy(true); setError(""); setDoc(null); setRaw(null);
    try {
      const d = await api<Doc>("/reports/document", { method: "POST", body: { table_names: picked, start, end, sections, interval } });
      if (sections.includes("raw")) setRaw(await api<Table>("/reports/table", { method: "POST", body: tableBody("range") }));
      setDoc(d);
      setTimeout(() => document.querySelector(".doc")?.scrollIntoView({ behavior: "smooth" }), 50);
    } catch (e) { setError(e instanceof Error ? e.message : "Could not build the report"); }
    finally { setBusy(false); }
  }

  async function csv() {
    try { await apiDownload("/reports/table.csv", tableBody("range"), "report.csv"); }
    catch (e) { setError(e instanceof Error ? e.message : "Download failed"); }
  }

  return (
    <div className="rpt">
      <div className="page-header">
        <div><h1>Reports</h1><p>Build a detailed infrastructure report for any servers and period, then print it or save it as PDF</p></div>
        {doc && (
          <div className="doc-actions show">
            <button className="btn btn-ghost" onClick={csv} disabled={metrics.length === 0}>CSV data</button>
            <button className="btn btn-primary" onClick={() => window.print()}>Print / Save as PDF</button>
          </div>
        )}
      </div>

      <div className="panel rb">
        <div className="rb-grid">
          <div className="rb-col servers">
            <div className="rb-step"><span className="rb-num">1</span><span className="rb-title">Servers<small>{picked.length} of {opts?.servers.length ?? 0} selected</small></span></div>
            <div className="rb-tools">
              <input type="search" value={q} onChange={(e) => setQ(e.target.value)} placeholder="Filter servers…" aria-label="Filter servers" />
              <button type="button" className="rb-link" onClick={() => setPicked((opts?.servers ?? []).slice(0, opts?.max_servers ?? 50).map((s) => s.table_name))}>All</button>
              <button type="button" className="rb-link" onClick={() => setPicked([])}>None</button>
            </div>
            {(orgs.length > 0 || depts.length > 0) && (
              <div className="rb-tools">
                {orgs.length > 0 && <select aria-label="Organization" value={org} onChange={(e) => setOrg(e.target.value)}>
                  <option value="">All organizations</option>{orgs.map((o) => <option key={o}>{o}</option>)}</select>}
                {depts.length > 0 && <select aria-label="Department" value={dept} onChange={(e) => setDept(e.target.value)}>
                  <option value="">All departments</option>{depts.map((o) => <option key={o}>{o}</option>)}</select>}
                {(org || dept) && <button type="button" className="rb-link" onClick={() => setPicked(shown.slice(0, opts?.max_servers ?? 50).map((s) => s.table_name))}>Select shown</button>}
              </div>
            )}
            <div className="srv-list">
              {shown.map((s) => (
                <label key={s.table_name} className={`srv-chip${picked.includes(s.table_name) ? " on" : ""}`}>
                  <input type="checkbox" checked={picked.includes(s.table_name)} onChange={() => setPicked(toggle(picked, s.table_name))} />
                  <span className={`dot ${s.status === "online" ? "online" : "offline"}`} />{s.system_name} <small>{[s.location, s.organization, s.department].filter(Boolean).join(" · ")}</small>
                </label>
              ))}
              {opts && opts.servers.length === 0 && <span className="text-muted" style={{ fontSize: 13 }}>No servers you can report on yet.</span>}
            </div>
          </div>

          <div className="rb-col">
            <div className="rb-step"><span className="rb-num">2</span><span className="rb-title">Period<small>Up to {opts?.max_range_days ?? 93} days</small></span></div>
            <div className="preset-row">
              {PRESETS.map(([label, fn]) => (
                <button key={label} type="button" className={`preset${preset === label ? " active" : ""}`}
                        onClick={() => { const [a, b] = fn(); setRange([toInput(a), toInput(b)]); setPreset(label); }}>{label}</button>
              ))}
            </div>
            <div className="rb-fields">
              <div><label htmlFor="r-start">From</label><input id="r-start" type="datetime-local" value={start} onChange={(e) => { setRange([e.target.value, end]); setPreset(""); }} /></div>
              <div><label htmlFor="r-end">To</label><input id="r-end" type="datetime-local" value={end} onChange={(e) => { setRange([start, e.target.value]); setPreset(""); }} /></div>
              <div><label htmlFor="r-int">Chart resolution</label>
                <select id="r-int" value={interval} onChange={(e) => setInterval_(e.target.value)}>
                  {opts?.intervals.map((i) => <option key={i.id} value={i.id}>{i.label}</option>)}
                </select></div>
            </div>
          </div>

          <div className="rb-col">
            <div className="rb-step"><span className="rb-num">3</span><span className="rb-title">Include<small>Sections of the report</small></span></div>
            <div className="sec-list">
              {opts?.sections.map((s) => (
                <label key={s.id} className="sec-item">
                  <input type="checkbox" checked={sections.includes(s.id)} onChange={() => setSections(toggle(sections, s.id))} />{s.label}
                </label>
              ))}
            </div>
            <div className="raw-cols show">
              <div className="text-muted" style={{ fontSize: 11, fontWeight: 700, marginBottom: 4 }}>COLUMNS FOR RAW DATA &amp; CSV</div>
              <div className="sec-list">
                {opts?.metrics.map((m) => (
                  <label key={m.id} className="sec-item">
                    <input type="checkbox" checked={metrics.includes(m.id)} onChange={() => setMetrics(toggle(metrics, m.id))} />{m.label}
                  </label>
                ))}
              </div>
            </div>
          </div>
        </div>
        <div className="rb-foot">
          <button className="btn btn-primary" onClick={generate} disabled={busy || picked.length === 0 || sections.length === 0}>
            {busy ? "Building report…" : "Generate report"}</button>
          <button className="btn btn-ghost" onClick={csv} disabled={busy || picked.length === 0 || metrics.length === 0}>Download CSV only</button>
          <span className={`rb-status${error ? " err" : ""}`}>{error || (picked.length > (opts?.max_servers ?? 50) ? `Select at most ${opts?.max_servers} servers.` : "")}</span>
        </div>
      </div>

      {doc && <Document doc={doc} raw={raw} logo="/logo.png" />}
      {!doc && !busy && <p className="text-muted no-print" style={{ textAlign: "center" }}>Pick servers and a period, then press Generate report.</p>}
    </div>
  );
}
