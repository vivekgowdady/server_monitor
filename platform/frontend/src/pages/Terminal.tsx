/** SQL terminal (admin): read-only queries on the metric tables, as in the legacy app. */
import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "../lib/api";
import "../styles/terminal.css";

type Machine = { table_name: string; system_name: string; location: string; status: string };
type Schema = { columns: { column_name: string; data_type: string }[]; rows: number; oldest: string | null; newest: string | null };
type Result = { columns: string[]; rows: unknown[][]; count: number; truncated: boolean; ms: number; sql: string };
type Tab = { id: number; name: string; sql: string; result: Result | null; error: string };

const QUICK: [string, string, string, (t: string) => string][] = [
  ["latest10", "📋 Latest 10 rows", "", (t) => `SELECT ts, cpu_percent, cpu_temp, ram_percent, swap_percent\nFROM ${t}\nORDER BY ts DESC\nLIMIT 10`],
  ["hightemp", "🌡️ Temp > 90°C", "qq-danger", (t) => `SELECT ts AT TIME ZONE 'Asia/Kolkata' AS ts_ist,\n       cpu_temp, cpu_percent, ram_percent\nFROM ${t}\nWHERE cpu_temp > 90\nORDER BY ts DESC\nLIMIT 100`],
  ["highcpu", "🔥 CPU > 80%", "qq-warn", (t) => `SELECT ts AT TIME ZONE 'Asia/Kolkata' AS ts_ist,\n       cpu_percent, cpu_temp, ram_percent\nFROM ${t}\nWHERE cpu_percent > 80\nORDER BY ts DESC\nLIMIT 100`],
  ["highram", "🧠 RAM > 80%", "qq-warn", (t) => `SELECT ts AT TIME ZONE 'Asia/Kolkata' AS ts_ist,\n       ram_percent, ram_used_gb, cpu_percent\nFROM ${t}\nWHERE ram_percent > 80\nORDER BY ts DESC\nLIMIT 100`],
  ["highdisk", "💿 Disk > 85%", "qq-danger", (t) => `SELECT ts AT TIME ZONE 'Asia/Kolkata' AS ts_ist,\n       p->>'mountpoint' AS mount, (p->>'percent')::float AS percent\nFROM ${t}, jsonb_array_elements(disk_partitions) p\nWHERE (p->>'percent')::float > 85\nORDER BY ts DESC\nLIMIT 100`],
  ["count", "🔢 Row count", "", (t) => `SELECT COUNT(*) AS total_rows,\n       MIN(ts AT TIME ZONE 'Asia/Kolkata') AS oldest,\n       MAX(ts AT TIME ZONE 'Asia/Kolkata') AS newest\nFROM ${t}`],
  ["daterange", "📅 Per day", "", (t) => `SELECT DATE(ts AT TIME ZONE 'Asia/Kolkata') AS day,\n       COUNT(*) AS readings,\n       ROUND(AVG(cpu_temp)::numeric, 1) AS avg_temp,\n       MAX(cpu_temp) AS max_temp,\n       ROUND(AVG(cpu_percent)::numeric, 1) AS avg_cpu\nFROM ${t}\nGROUP BY day\nORDER BY day DESC\nLIMIT 30`],
  ["logs", "📝 Recent errors", "qq-danger", (t) => `SELECT ts AT TIME ZONE 'Asia/Kolkata' AS ts_ist, level, app, message\nFROM log_entries\nWHERE server_table = '${t}' AND level IN ('critical', 'error')\nORDER BY ts DESC\nLIMIT 100`],
];

const show = (v: unknown) => (v === null || v === undefined ? null : typeof v === "object" ? JSON.stringify(v) : String(v));

function csv(r: Result): string {
  const esc = (v: unknown) => { const s = show(v) ?? ""; return /[",\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s; };
  return [r.columns.map(esc).join(","), ...r.rows.map((row) => row.map(esc).join(","))].join("\n");
}

export default function Terminal() {
  const [machines, setMachines] = useState<Machine[]>([]);
  const [active, setActive] = useState<string>("");
  const [schemas, setSchemas] = useState<Record<string, Schema | "loading" | string>>({});
  const [openSchema, setOpenSchema] = useState<string | null>(null);
  const [tabs, setTabs] = useState<Tab[]>([{ id: 1, name: "Query 1", sql: "", result: null, error: "" }]);
  const [tabId, setTabId] = useState(1);
  const [busy, setBusy] = useState(false);
  const [question, setQuestion] = useState("");
  const nextId = useRef(2);
  const tab = tabs.find((t) => t.id === tabId) ?? tabs[0];
  const setTab = (p: Partial<Tab>) => setTabs((ts) => ts.map((t) => (t.id === tab.id ? { ...t, ...p } : t)));

  useEffect(() => { api<Machine[]>("/terminal/tables").then(setMachines).catch(() => setMachines([])); }, []);

  function pick(m: Machine) {
    setActive(m.table_name);
    if (!tab.sql.trim()) setTab({ sql: QUICK[0][3](m.table_name), name: m.system_name });
  }
  async function toggleSchema(t: string) {
    if (openSchema === t) { setOpenSchema(null); return; }
    setOpenSchema(t);
    if (!schemas[t] || typeof schemas[t] === "string") {
      setSchemas((s) => ({ ...s, [t]: "loading" }));
      try { const d = await api<Schema>(`/terminal/schema/${t}`); setSchemas((s) => ({ ...s, [t]: d })); }
      catch (e) { setSchemas((s) => ({ ...s, [t]: e instanceof Error ? e.message : "Could not load" })); }
    }
  }
  const run = useCallback(async () => {
    if (!tab.sql.trim() || busy) return;
    setBusy(true);
    try { setTab({ result: await api<Result>("/terminal/query", { method: "POST", body: { sql: tab.sql } }), error: "" }); }
    catch (e) { setTab({ error: e instanceof Error ? e.message : "Query failed", result: null }); }
    finally { setBusy(false); }
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [tab, busy]);
  async function ask() {
    if (!question.trim() || busy) return;
    setBusy(true);
    try {
      const res = await api<Result>("/terminal/ask", { method: "POST", body: { question, table: active || null } });
      setTab({ sql: res.sql, result: res, error: "" });
    } catch (e) { setTab({ error: e instanceof Error ? e.message : "Could not answer", result: null }); }
    finally { setBusy(false); }
  }
  function addTab() {
    const id = nextId.current++;
    setTabs((ts) => [...ts, { id, name: `Query ${id}`, sql: "", result: null, error: "" }]);
    setTabId(id);
  }
  function closeTab(id: number) {
    if (tabs.length === 1) { setTabs([{ ...tabs[0], sql: "", result: null, error: "" }]); return; }
    const rest = tabs.filter((t) => t.id !== id);
    setTabs(rest);
    if (id === tabId) setTabId(rest[rest.length - 1].id);
  }
  function download() {
    if (!tab.result) return;
    const url = URL.createObjectURL(new Blob([csv(tab.result)], { type: "text/csv" }));
    const a = document.createElement("a");
    a.href = url; a.download = `${tab.name.replace(/\W+/g, "_")}_${new Date().toISOString().slice(0, 16).replace(/\D/g, "")}.csv`;
    document.body.appendChild(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  const r = tab.result;
  return (
    <div className="term-page">
      <div className="page-header" style={{ marginBottom: 12 }}>
        <div><h1>SQL Terminal</h1><p>Read-only queries on the machine metric tables and collected logs · admins only</p></div>
      </div>
      <div className="term-wrap">
        <div className="term-sidebar">
          <div className="term-sidebar-title">Machines <span className="term-sidebar-count">{machines.length}</span></div>
          <div className="machine-list">
            {machines.map((m) => (
              <div key={m.table_name} className={`machine-item${active === m.table_name ? " active" : ""}`} onClick={() => pick(m)}>
                <div className="machine-name"><span className={`machine-status ${m.status}`} />{m.system_name}</div>
                <div className="machine-loc">{m.location}</div>
                <button type="button" className="schema-toggle" onClick={(e) => { e.stopPropagation(); toggleSchema(m.table_name); }}>
                  {openSchema === m.table_name ? "▾" : "▸"} Columns</button>
                {openSchema === m.table_name && (() => {
                  const s = schemas[m.table_name];
                  return <div className="schema-panel" onClick={(e) => e.stopPropagation()}>
                    {s === "loading" || s === undefined ? "Loading…" : typeof s === "string" ? s : <>
                      <div className="text-muted" style={{ marginBottom: 6 }}>{s.rows} rows{s.oldest ? ` · ${s.oldest.slice(0, 10)} – ${s.newest?.slice(0, 10)}` : ""}</div>
                      {s.columns.map((c) => <div key={c.column_name} className="schema-col"><span>{c.column_name}</span><span>{c.data_type}</span></div>)}
                    </>}
                  </div>;
                })()}
              </div>))}
            {machines.length === 0 && <div className="text-muted" style={{ padding: 10, fontSize: 12 }}>No machines yet.</div>}
          </div>
        </div>

        <div className="term-main">
          <div className="term-tabs">
            {tabs.map((t) => (
              <div key={t.id} className={`term-tab${t.id === tab.id ? " active" : ""}`} onClick={() => setTabId(t.id)}>
                {t.name}<span className="tab-close" onClick={(e) => { e.stopPropagation(); closeTab(t.id); }}>✕</span>
              </div>))}
            <button type="button" className="tab-add" onClick={addTab} title="New tab">＋</button>
          </div>
          <form className="quick-queries" onSubmit={(e) => { e.preventDefault(); ask(); }} style={{ gap: 8 }}>
            <span className="quick-queries-lbl">Ask:</span>
            <input type="text" maxLength={500} value={question} onChange={(e) => setQuestion(e.target.value)} style={{ flex: 1, minWidth: 180 }}
                   placeholder="Which servers had CPU above 90 % in the last 24 hours?" aria-label="Ask a question in plain language" />
            <button type="submit" className="qq" disabled={busy || !question.trim()} title="Gemini writes the query; it runs read-only like any other">{busy ? "Thinking…" : "Ask AI"}</button>
          </form>
          <div className="quick-queries">
            <span className="quick-queries-lbl">Quick:</span>
            {QUICK.map(([k, l, cls, q]) => (
              <button key={k} type="button" className={`qq ${cls}`} disabled={!active} title={active ? "" : "Pick a machine first"}
                      onClick={() => setTab({ sql: q(active) })}>{l}</button>))}
          </div>
          <div className="term-editor-area">
            <div className="term-editor-label">SQL {active && <span className="mono" style={{ textTransform: "none", letterSpacing: 0 }}>· {active}</span>}</div>
            <textarea className="term-editor" rows={6} spellCheck={false} value={tab.sql}
                      placeholder={`SELECT * FROM ${active || "machine_<name>_<location>"} WHERE cpu_temp > 90 ORDER BY ts DESC LIMIT 100`}
                      onChange={(e) => setTab({ sql: e.target.value })}
                      onKeyDown={(e) => { if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) { e.preventDefault(); run(); } }} />
            <div className="term-toolbar">
              <span className="term-hint">Press <kbd>Ctrl</kbd>+<kbd>Enter</kbd> to run · one SELECT · read-only · up to 500 rows · 15 s limit</span>
              <button type="button" className="term-clear" onClick={() => setTab({ result: null, error: "" })}>Clear</button>
              <button type="button" className="term-run" disabled={busy || !tab.sql.trim()} onClick={run}>
                <svg width="12" height="12" viewBox="0 0 24 24" fill="currentColor"><polygon points="5 3 19 12 5 21 5 3" /></svg>
                {busy ? "Running…" : "Run Query"}
              </button>
            </div>
          </div>
          <div className="term-results">
            {tab.error && <div className="result-error">{tab.error}</div>}
            {r ? (
              <>
                <div className="result-meta">
                  <span className="r-count">{r.count} row{r.count === 1 ? "" : "s"}{r.truncated ? " (first 500)" : ""}</span>
                  <span>{r.ms} ms</span>
                  <span className="r-sql" title={r.sql}>{r.sql.replace(/\s+/g, " ")}</span>
                  {r.count > 0 && <button type="button" className="dl-btn" onClick={download}>⬇ CSV</button>}
                </div>
                {r.columns.length > 0 && (
                  <div className="result-table-wrap"><table className="result-table">
                    <thead><tr>{r.columns.map((c, i) => <th key={i}>{c}</th>)}</tr></thead>
                    <tbody>{r.rows.map((row, i) => (
                      <tr key={i}>{row.map((v, j) => { const s = show(v); return <td key={j} className={s === null ? "null" : undefined} title={s ?? "NULL"}>{s ?? "NULL"}</td>; })}</tr>))}</tbody>
                  </table></div>)}
              </>
            ) : !tab.error && (
              <div className="empty-state">
                <div className="empty-icon-wrap"><svg width="28" height="28" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.4"><rect x="2" y="3" width="20" height="14" rx="2" /><line x1="8" y1="21" x2="16" y2="21" /><line x1="12" y1="17" x2="12" y2="21" /></svg></div>
                <div>Select a machine on the left, then run a query</div>
                <div style={{ fontSize: 11 }}>Only machine_* tables and log_entries can be read</div>
              </div>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}
