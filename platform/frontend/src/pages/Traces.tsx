/** Application traces (APM) sent by OpenTelemetry SDKs over OTLP/HTTP JSON. */
import { useCallback, useEffect, useMemo, useState } from "react";
import { useSearchParams } from "react-router-dom";
import Chart, { type Series } from "../components/Chart";
import Icon from "../components/Icon";
import { api } from "../lib/api";
import { every, usePoll } from "../lib/poll";
import { fmtAgo } from "../lib/format";

type Stat = { name: string; count: number; errors: number; error_pct: number; rpm: number;
  avg_ms: number | null; p50_ms: number | null; p95_ms: number | null; p99_ms: number | null; spans?: number };
type ServicesOut = { minutes: number; services: Stat[]; last_received: string | null };
type DetailOut = { service: string; minutes: number; summary: Stat | null; operations: Stat[]; dependencies: Stat[];
  bucket_secs: number; timeline: { t: number; count: number; errors: number; p95_ms: number | null }[] };
type Span = { trace_id: string; span_id: string; parent_span_id: string; service: string; name: string; kind: number;
  start: string; start_us: number; duration_ms: number; error: boolean; status_code: number; status_message: string;
  http_method: string | null; http_route: string | null; http_status: number | null; db_system: string | null;
  attributes?: Record<string, unknown>; span_count?: number; error_spans?: number };
type TraceOut = { trace_id: string; start_us: number; duration_ms: number; services: string[];
  root: { service: string; name: string }; errors: number; truncated: boolean; spans: Span[] };
type Setup = { endpoint: string; configured: boolean; is_admin: boolean; retention_days: number;
  token: string | null; token_hidden: boolean; max_spans: number };

const RANGES: [number, string][] = [[15, "15m"], [60, "1h"], [360, "6h"], [1440, "24h"], [10080, "7d"]];
const KINDS = ["", "internal", "server", "client", "producer", "consumer"];
const COLORS = ["--series-1", "--series-2", "--series-3", "--series-4", "--series-5", "--series-6"];

function fmtMs(v: number | null | undefined): string {
  if (v == null) return "—";
  if (v >= 1000) return `${(v / 1000).toFixed(v >= 10000 ? 0 : 2)} s`;
  return `${v >= 100 ? Math.round(v) : v.toFixed(1)} ms`;
}

function errClass(pct: number): string {
  return pct >= 5 ? "badge-offline" : pct >= 1 ? "badge-warning" : "badge-online";
}

function Copy({ text }: { text: string }) {
  const [done, setDone] = useState(false);
  return <button type="button" className="btn btn-ghost btn-sm" onClick={async () => {
    try { await navigator.clipboard.writeText(text); setDone(true); setTimeout(() => setDone(false), 1500); } catch { /* blocked */ }
  }}>{done ? "Copied" : "Copy"}</button>;
}

function SetupPanel({ onClose }: { onClose: () => void }) {
  const [s, setS] = useState<Setup | null>(null);
  const [fresh, setFresh] = useState<{ token: string; note: string | null } | null>(null);
  const [err, setErr] = useState("");
  const load = useCallback(() => { api<Setup>("/traces/setup").then(setS).catch((e) => setErr(e.message)); }, []);
  useEffect(load, [load]);

  async function regenerate() {
    if (s?.configured && !confirm("Create a new token? Apps using the old one stop sending traces until updated.")) return;
    try {
      const r = await api<{ token: string; note: string | null }>("/traces/setup/token", { method: "POST" });
      setFresh(r); load();
    } catch (e) { setErr(e instanceof Error ? e.message : "Could not create the token"); }
  }
  async function setRetention(days: number) {
    try { await api("/traces/setup", { method: "PUT", body: { retention_days: days } }); load(); }
    catch (e) { setErr(e instanceof Error ? e.message : "Could not save"); }
  }

  const token = fresh?.token ?? s?.token ?? null;
  const shown = token ?? (s?.configured ? "<your ingest token>" : "<create a token first>");
  const env = s ? [
    `OTEL_SERVICE_NAME=my-app`,
    `OTEL_TRACES_EXPORTER=otlp`,
    `OTEL_EXPORTER_OTLP_PROTOCOL=http/json`,
    `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT=${s.endpoint}`,
    `OTEL_EXPORTER_OTLP_HEADERS=Authorization=Bearer ${shown}`,
  ].join("\n") : "";
  const pre = { fontSize: 11, background: "var(--bg3)", padding: 10, borderRadius: 10, overflowX: "auto" as const, margin: "4px 0 0" };

  return (
    <div className="panel" style={{ marginBottom: 14 }}>
      <div className="panel-head">
        <div><div className="panel-title">How to send traces</div>
          <div className="panel-sub">Any OpenTelemetry SDK or Collector, over OTLP/HTTP with JSON encoding</div></div>
        <button className="btn btn-ghost btn-sm" onClick={onClose}>Hide</button>
      </div>
      {err && <div className="flash-messages"><div className="flash danger">{err}</div></div>}
      {!s ? <div className="text-muted">Loading…</div> : <>
        <div className="form-group"><label>Endpoint</label>
          <div style={{ display: "flex", gap: 8, alignItems: "center" }}><code className="mono" style={{ fontSize: 12, wordBreak: "break-all" }}>{s.endpoint}</code><Copy text={s.endpoint} /></div></div>
        <div className="form-group"><label>Ingest token</label>
          {token ? <div style={{ display: "flex", gap: 8, alignItems: "center" }}><code className="mono" style={{ fontSize: 12, wordBreak: "break-all" }}>{token}</code><Copy text={token} /></div>
            : <div className="text-muted" style={{ fontSize: 13 }}>
              {!s.configured ? "No token yet." : s.is_admin ? "Set, but it can't be shown again (SETTINGS_ENCRYPTION_KEY isn't set). Create a new one if you lost it." : "Ask an admin for the token."}</div>}
          {fresh?.note && <div className="field-hint" style={{ color: "var(--yellow)" }}>{fresh.note}</div>}
          {s.is_admin && <div style={{ marginTop: 6 }}><button className="btn btn-ghost btn-sm" onClick={regenerate}>{s.configured ? "Create a new token" : "Create token"}</button></div>}
          <div className="field-hint">Send it as <span className="mono">Authorization: Bearer &lt;token&gt;</span> or <span className="mono">x-infrapulse-token</span>.</div>
        </div>
        <div className="form-group"><div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}><label>Example environment</label><Copy text={env} /></div>
          <pre className="mono" style={pre}>{env}</pre>
          <div className="field-hint">Protobuf isn't accepted: keep <span className="mono">http/json</span>. gzip is fine. Up to {s.max_spans} spans per request.</div></div>
        <div className="form-group"><label>Keep traces for</label>
          {s.is_admin ? <select aria-label="Retention" value={s.retention_days} onChange={(e) => setRetention(Number(e.target.value))} style={{ maxWidth: 160 }}>
              {[1, 3, 7, 14, 30].concat([1, 3, 7, 14, 30].includes(s.retention_days) ? [] : [s.retention_days]).map((d) => <option key={d} value={d}>{d} day{d > 1 ? "s" : ""}</option>)}
            </select> : <span>{s.retention_days} days</span>}</div>
      </>}
    </div>
  );
}

function StatCells({ s }: { s: Stat }) {
  return <>
    <td>{s.rpm.toFixed(s.rpm < 10 ? 2 : 0)}</td>
    <td><span className={`badge ${errClass(s.error_pct)}`}>{s.error_pct.toFixed(1)}%</span></td>
    <td className="hide-mobile">{fmtMs(s.p50_ms)}</td>
    <td>{fmtMs(s.p95_ms)}</td>
    <td className="hide-mobile">{fmtMs(s.p99_ms)}</td>
  </>;
}
const STAT_HEAD = <><th>Req / min</th><th>Errors</th><th className="hide-mobile">p50</th><th>p95</th><th className="hide-mobile">p99</th></>;

function TraceTable({ rows, open, showService }: { rows: Span[] | null; open: (id: string) => void; showService: boolean }) {
  if (!rows) return <div className="text-muted">Loading…</div>;
  if (!rows.length) return <div className="empty-chart" style={{ minHeight: 100 }}>No traces match</div>;
  return (
    <div className="table-wrap"><table>
      <thead><tr><th>Time</th>{showService && <th>Service</th>}<th>Operation</th><th>Duration</th><th className="hide-mobile">Spans</th><th>Status</th></tr></thead>
      <tbody>{rows.map((t) => (
        <tr key={t.trace_id} onClick={() => open(t.trace_id)} style={{ cursor: "pointer" }}>
          <td className="text-muted" style={{ whiteSpace: "nowrap", fontSize: 12 }} title={new Date(t.start).toLocaleString()}>
            {new Date(t.start).toLocaleString([], { month: "short", day: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit" })}</td>
          {showService && <td style={{ fontWeight: 600 }}>{t.service}</td>}
          <td style={{ maxWidth: 360, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }} title={t.name}>{t.name}</td>
          <td>{fmtMs(t.duration_ms)}</td>
          <td className="hide-mobile">{t.span_count ?? "—"}</td>
          <td>{t.error ? <span className="badge badge-offline">{t.http_status ?? "error"}</span>
            : <span className="badge badge-online">{t.http_status ?? "ok"}</span>}</td>
        </tr>))}</tbody>
    </table></div>
  );
}

function Waterfall({ id, back }: { id: string; back: () => void }) {
  const [t, setT] = useState<TraceOut | null>(null);
  const [err, setErr] = useState("");
  const [sel, setSel] = useState<string>("");
  useEffect(() => { setT(null); api<TraceOut>(`/traces/${id}`).then(setT).catch((e) => setErr(e.message)); }, [id]);

  const rows = useMemo(() => {
    if (!t) return [];
    const ids = new Set(t.spans.map((s) => s.span_id));
    const kids = new Map<string, Span[]>();
    const roots: Span[] = [];
    for (const s of t.spans) {
      if (s.parent_span_id && ids.has(s.parent_span_id) && s.parent_span_id !== s.span_id) {
        const k = kids.get(s.parent_span_id) ?? []; k.push(s); kids.set(s.parent_span_id, k);
      } else roots.push(s);
    }
    const out: { s: Span; depth: number }[] = [];
    const seen = new Set<string>();
    const walk = (s: Span, depth: number) => {
      if (seen.has(s.span_id)) return;
      seen.add(s.span_id); out.push({ s, depth });
      for (const c of kids.get(s.span_id) ?? []) walk(c, Math.min(depth + 1, 20));
    };
    roots.forEach((r) => walk(r, 0));
    return out;
  }, [t]);
  const colorOf = useMemo(() => {
    const m = new Map<string, string>();
    t?.services.forEach((s, i) => m.set(s, COLORS[i % COLORS.length]));
    return m;
  }, [t]);

  const selected = t?.spans.find((s) => s.span_id === sel);
  const total = Math.max(t?.duration_ms ?? 1, 0.001);
  return (
    <div className="panel" style={{ marginBottom: 14 }}>
      <div className="panel-head" style={{ flexWrap: "wrap", gap: 10 }}>
        <div><div className="panel-title">{t ? `${t.root.service} · ${t.root.name}` : "Trace"}</div>
          <div className="panel-sub mono">{id}</div></div>
        <button className="btn btn-ghost btn-sm" onClick={back}>Back</button>
      </div>
      {err && <div className="flash-messages"><div className="flash danger">{err}</div></div>}
      {t && <>
        <div style={{ display: "flex", gap: 8, flexWrap: "wrap", marginBottom: 10 }}>
          <span className="meta-chip">Duration <b>{fmtMs(t.duration_ms)}</b></span>
          <span className="meta-chip">Spans <b>{t.spans.length}{t.truncated ? "+" : ""}</b></span>
          <span className="meta-chip">Errors <b>{t.errors}</b></span>
          <span className="meta-chip">Started <b>{new Date(t.start_us / 1000).toLocaleString()}</b></span>
          {t.services.map((s) => <span key={s} className="meta-chip"><span style={{ display: "inline-block", width: 8, height: 8, borderRadius: 4, background: `var(${colorOf.get(s)})`, marginRight: 4 }} />{s}</span>)}
        </div>
        <div className="table-wrap"><table>
          <thead><tr><th style={{ width: "38%" }}>Span</th><th>Timeline</th><th style={{ width: 90 }}>Duration</th></tr></thead>
          <tbody>{rows.map(({ s, depth }) => {
            const left = ((s.start_us - t.start_us) / 1000 / total) * 100;
            const width = Math.max((s.duration_ms / total) * 100, 0.4);
            return (
              <tr key={s.span_id} onClick={() => setSel(sel === s.span_id ? "" : s.span_id)} style={{ cursor: "pointer", background: sel === s.span_id ? "var(--accent-soft)" : undefined }}>
                <td style={{ paddingLeft: 8 + depth * 14, maxWidth: 380, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }} title={s.name}>
                  {s.error && <span className="badge badge-offline" style={{ marginRight: 6 }}>error</span>}
                  <span style={{ fontWeight: 600 }}>{s.name}</span>
                  <span className="text-muted" style={{ fontSize: 11, marginLeft: 6 }}>{s.service}{KINDS[s.kind] ? ` · ${KINDS[s.kind]}` : ""}{s.db_system ? ` · ${s.db_system}` : ""}</span></td>
                <td style={{ minWidth: 200 }}>
                  <div style={{ position: "relative", height: 12, background: "var(--bg3)", borderRadius: 6 }}>
                    <div style={{ position: "absolute", left: `${Math.min(left, 99.6)}%`, width: `${Math.min(width, 100 - Math.min(left, 99.6))}%`, top: 0, bottom: 0, borderRadius: 6,
                      background: s.error ? "var(--red)" : `var(${colorOf.get(s.service)})` }} />
                  </div></td>
                <td style={{ whiteSpace: "nowrap" }}>{fmtMs(s.duration_ms)}</td>
              </tr>);
          })}</tbody>
        </table></div>
        {selected && <div style={{ marginTop: 12 }}>
          <div className="panel-title" style={{ fontSize: 14 }}>{selected.name}</div>
          <div className="text-muted" style={{ fontSize: 12, marginBottom: 6 }}>
            {selected.service} · {KINDS[selected.kind] || "span"} · {fmtMs(selected.duration_ms)}
            {selected.http_method ? ` · ${selected.http_method} ${selected.http_route ?? ""}` : ""}{selected.http_status ? ` · ${selected.http_status}` : ""}
            {selected.status_message ? ` · ${selected.status_message}` : ""}</div>
          <div className="table-wrap"><table><tbody>
            {Object.entries(selected.attributes ?? {}).map(([k, v]) => <tr key={k}>
              <td className="mono" style={{ fontSize: 12, whiteSpace: "nowrap" }}>{k}</td>
              <td className="mono" style={{ fontSize: 12, wordBreak: "break-word" }}>{typeof v === "string" ? v : JSON.stringify(v)}</td></tr>)}
            {!Object.keys(selected.attributes ?? {}).length && <tr><td className="text-muted">No attributes</td></tr>}
          </tbody></table></div>
        </div>}
      </>}
    </div>
  );
}

function TraceList({ service, minutes, open }: { service: string; minutes: number; open: (id: string) => void }) {
  const [mode, setMode] = useState<"recent" | "slowest" | "failed">("recent");
  const [op, setOp] = useState("");
  const [rows, setRows] = useState<Span[] | null>(null);
  const [err, setErr] = useState("");
  useEffect(() => { setOp(""); }, [service]);
  useEffect(() => {
    const p = new URLSearchParams({ minutes: String(minutes), sort: mode === "slowest" ? "slowest" : "recent", limit: "50" });
    if (service) p.set("service", service);
    if (op) p.set("operation", op);
    if (mode === "failed") p.set("errors", "true");
    setRows(null); setErr("");
    api<{ traces: Span[] }>(`/traces?${p}`).then((r) => setRows(r.traces)).catch((e) => setErr(e.message));
  }, [service, minutes, mode, op]);
  return (
    <div className="panel" style={{ marginBottom: 14 }}>
      <div className="panel-head" style={{ flexWrap: "wrap", gap: 10 }}>
        <div><div className="panel-title">Traces</div><div className="panel-sub">Click one to see its spans{op ? ` · ${op}` : ""}</div></div>
        <div style={{ display: "flex", gap: 8, alignItems: "center" }}>
          {op && <button className="btn btn-ghost btn-sm" onClick={() => setOp("")}>Clear operation</button>}
          <div className="filter-chips">
            {(["recent", "slowest", "failed"] as const).map((m) => <button key={m} type="button" className={`fchip${mode === m ? " active" : ""}`} onClick={() => setMode(m)}>{m[0].toUpperCase() + m.slice(1)}</button>)}
          </div>
        </div>
      </div>
      {err ? <div className="flash danger">{err}</div> : <TraceTable rows={rows} open={open} showService={!service} />}
    </div>
  );
}

function ServiceDetail({ name, minutes, open, back }: { name: string; minutes: number; open: (id: string) => void; back: () => void }) {
  const [d, setD] = useState<DetailOut | null>(null);
  const [err, setErr] = useState("");
  const load = useCallback(() => {
    api<DetailOut>(`/traces/services/${encodeURIComponent(name)}?minutes=${minutes}`).then(setD).catch((e) => setErr(e.message));
  }, [name, minutes]);
  useEffect(() => { setD(null); load(); return every(load, 30000); }, [load]);
  const per = d ? 60 / d.bucket_secs : 1;
  const reqSeries = useMemo<Series[]>(() => d ? [
    { name: "Requests / min", color: "--series-1", area: true, data: d.timeline.map((p) => [p.t * 1000, p.count * per]) },
    { name: "Errors / min", color: "--red", area: true, data: d.timeline.map((p) => [p.t * 1000, p.errors * per]) },
  ] : [], [d, per]);
  const latSeries = useMemo<Series[]>(() => d ? [
    { name: "p95", color: "--series-3", data: d.timeline.map((p) => [p.t * 1000, p.p95_ms]) },
  ] : [], [d]);
  const s = d?.summary;
  return <>
    <div className="panel" style={{ marginBottom: 14 }}>
      <div className="panel-head">
        <div><div className="panel-title">{name}</div><div className="panel-sub">Requests are server / consumer spans and trace roots</div></div>
        <button className="btn btn-ghost btn-sm" onClick={back}>All services</button>
      </div>
      {err && <div className="flash danger">{err}</div>}
      <div className="kpi-grid">
        <div className="kpi k-ocean"><div className="kpi-top"><span className="kpi-label">Requests / min</span><span className="kpi-icon"><Icon name="activity" /></span></div>
          <div className="kpi-value">{s ? s.rpm.toFixed(s.rpm < 10 ? 2 : 0) : "—"}</div><div className="kpi-sub">{s ? `${s.count} requests` : "no requests"}</div></div>
        <div className="kpi k-red"><div className="kpi-top"><span className="kpi-label">Error rate</span><span className="kpi-icon"><Icon name="incident" /></span></div>
          <div className="kpi-value">{s ? `${s.error_pct.toFixed(1)}%` : "—"}</div><div className="kpi-sub">{s ? `${s.errors} failed` : ""}</div></div>
        <div className="kpi k-mint"><div className="kpi-top"><span className="kpi-label">p50</span><span className="kpi-icon"><Icon name="clock" /></span></div>
          <div className="kpi-value">{fmtMs(s?.p50_ms)}</div><div className="kpi-sub">median</div></div>
        <div className="kpi k-sunset"><div className="kpi-top"><span className="kpi-label">p95</span><span className="kpi-icon"><Icon name="clock" /></span></div>
          <div className="kpi-value">{fmtMs(s?.p95_ms)}</div><div className="kpi-sub">p99 {fmtMs(s?.p99_ms)}</div></div>
      </div>
      {d && d.timeline.length > 0 && <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit,minmax(min(320px, 100%),1fr))", gap: 14 }}>
        <Chart height={170} series={reqSeries} valueFormat={(v) => v.toFixed(v < 10 ? 1 : 0)} />
        <Chart height={170} series={latSeries} valueFormat={(v) => fmtMs(v)} />
      </div>}
    </div>
    {d && <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit,minmax(min(380px, 100%),1fr))", gap: 14, marginBottom: 14 }}>
      <div className="panel">
        <div className="panel-head"><div><div className="panel-title">Top operations</div><div className="panel-sub">By number of requests</div></div></div>
        {d.operations.length ? <div className="table-wrap"><table>
          <thead><tr><th>Operation</th><th>Count</th>{STAT_HEAD}</tr></thead>
          <tbody>{d.operations.map((o) => <tr key={o.name}>
            <td style={{ maxWidth: 260, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap", fontWeight: 600 }} title={o.name}>{o.name}</td>
            <td>{o.count}</td><StatCells s={o} /></tr>)}</tbody>
        </table></div> : <div className="empty-chart" style={{ minHeight: 100 }}>No requests in this range</div>}
      </div>
      <div className="panel">
        <div className="panel-head"><div><div className="panel-title">Outgoing calls</div><div className="panel-sub">Client spans: databases, HTTP and other services</div></div></div>
        {d.dependencies.length ? <div className="table-wrap"><table>
          <thead><tr><th>Called</th><th>Count</th><th>Errors</th><th>p95</th></tr></thead>
          <tbody>{d.dependencies.map((o) => <tr key={o.name}>
            <td style={{ maxWidth: 260, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }} title={o.name}>{o.name}</td>
            <td>{o.count}</td><td><span className={`badge ${errClass(o.error_pct)}`}>{o.error_pct.toFixed(1)}%</span></td><td>{fmtMs(o.p95_ms)}</td></tr>)}</tbody>
        </table></div> : <div className="empty-chart" style={{ minHeight: 100 }}>No outgoing calls</div>}
      </div>
    </div>}
    <TraceList service={name} minutes={minutes} open={open} />
  </>;
}

export default function Traces() {
  const [params, setParams] = useSearchParams();
  const service = params.get("service") ?? "";
  const trace = params.get("trace") ?? "";
  const minutes = Number(params.get("minutes") ?? 60) || 60;
  const [data, setData] = useState<ServicesOut | null>(null);
  const [err, setErr] = useState("");
  const [help, setHelp] = useState<boolean | null>(null);

  const set = (patch: Record<string, string>) => {
    const p = new URLSearchParams(params);
    for (const [k, v] of Object.entries(patch)) { if (v) p.set(k, v); else p.delete(k); }
    setParams(p);
  };
  const load = useCallback(() => {
    setErr("");
    api<ServicesOut>(`/traces/services?minutes=${minutes}`).then(setData).catch((e) => setErr(e.message));
  }, [minutes]);
  usePoll(load, 30000);
  const showHelp = help ?? (data !== null && !data.last_received);

  const totals = useMemo(() => {
    const svcs = data?.services ?? [];
    const req = svcs.reduce((a, s) => a + s.count, 0), errs = svcs.reduce((a, s) => a + s.errors, 0);
    const worst = [...svcs].filter((s) => s.count > 0).sort((a, b) => (b.p95_ms ?? 0) - (a.p95_ms ?? 0))[0];
    return { req, errs, worst, n: svcs.length };
  }, [data]);

  return (
    <>
      <div className="page-header">
        <div><h1>Traces <span className="badge badge-warning" style={{ fontSize: 11, verticalAlign: "middle" }}>New — not yet tried with a real application</span></h1>
          <p>Requests, errors and latency from apps instrumented with OpenTelemetry</p></div>
        <div style={{ display: "flex", gap: 8 }}>
          <button className="btn btn-ghost" onClick={() => setHelp(!showHelp)}>How to send traces</button>
          <button className="btn btn-ghost" onClick={load}>Refresh</button>
        </div>
      </div>
      {err && <div className="flash-messages"><div className="flash danger">{err}</div></div>}
      {showHelp && <SetupPanel onClose={() => setHelp(false)} />}

      <div className="panel" style={{ paddingTop: 10, paddingBottom: 10, marginBottom: 14 }}>
        <div className="panel-head" style={{ marginBottom: 0, flexWrap: "wrap", gap: 10 }}>
          <div className="filter-chips">
            {RANGES.map(([m, l]) => <button key={m} type="button" className={`fchip${minutes === m ? " active" : ""}`} onClick={() => set({ minutes: String(m) })}>{l}</button>)}
          </div>
          <span className="text-muted" style={{ fontSize: 12 }}>Last span received: {fmtAgo(data?.last_received)}</span>
        </div>
      </div>

      {trace ? <Waterfall id={trace} back={() => set({ trace: "" })} />
        : service ? <ServiceDetail name={service} minutes={minutes} open={(id) => set({ trace: id })} back={() => set({ service: "" })} />
        : <>
          <div className="kpi-grid">
            <div className="kpi k-violet"><div className="kpi-top"><span className="kpi-label">Services</span><span className="kpi-icon"><Icon name="layers" /></span></div>
              <div className="kpi-value">{data ? totals.n : "—"}</div><div className="kpi-sub">sending traces</div></div>
            <div className="kpi k-ocean"><div className="kpi-top"><span className="kpi-label">Requests</span><span className="kpi-icon"><Icon name="activity" /></span></div>
              <div className="kpi-value">{data ? totals.req : "—"}</div><div className="kpi-sub">in the selected range</div></div>
            <div className="kpi k-red"><div className="kpi-top"><span className="kpi-label">Failed</span><span className="kpi-icon"><Icon name="incident" /></span></div>
              <div className="kpi-value">{data ? totals.errs : "—"}</div><div className="kpi-sub">{totals.req ? `${((100 * totals.errs) / totals.req).toFixed(1)}% of requests` : "no requests"}</div></div>
            <div className="kpi k-sunset"><div className="kpi-top"><span className="kpi-label">Slowest service</span><span className="kpi-icon"><Icon name="clock" /></span></div>
              <div className="kpi-value" style={{ fontSize: 18, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{totals.worst?.name ?? "—"}</div>
              <div className="kpi-sub">{totals.worst ? `p95 ${fmtMs(totals.worst.p95_ms)}` : "no requests"}</div></div>
          </div>
          <div className="panel" style={{ marginBottom: 14 }}>
            <div className="panel-head"><div><div className="panel-title">Services</div><div className="panel-sub">Click a service for its operations and traces</div></div></div>
            {!data ? <div className="text-muted">Loading…</div> : !data.services.length
              ? <div className="empty-chart" style={{ minHeight: 120 }}>No traces in this range.<button className="btn btn-ghost btn-sm" onClick={() => setHelp(true)}>How to send traces</button></div>
              : <div className="table-wrap"><table>
                <thead><tr><th>Service</th><th>Requests</th>{STAT_HEAD}<th className="hide-mobile">Spans</th></tr></thead>
                <tbody>{data.services.map((s) => <tr key={s.name} onClick={() => set({ service: s.name })} style={{ cursor: "pointer" }}>
                  <td style={{ fontWeight: 600 }}>{s.name}</td><td>{s.count}</td><StatCells s={s} /><td className="hide-mobile">{s.spans ?? "—"}</td></tr>)}</tbody>
              </table></div>}
          </div>
          {data && data.services.length > 0 && <TraceList service="" minutes={minutes} open={(id) => set({ trace: id })} />}
        </>}
    </>
  );
}
