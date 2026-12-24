/** DB Monitor → Database health: PostgreSQL, MySQL, MariaDB, MongoDB, Redis, SQL Server and Oracle internals and graphs, read with a read-only account. */
import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent, type ReactNode } from "react";
import { type Series } from "../components/Chart";
import CloudMetrics, { COLORS, GraphCard, fmtBytes, fmtNum, type Unit } from "../components/CloudMetrics";
import Icon from "../components/Icon";
import { api } from "../lib/api";
import { every, usePoll } from "../lib/poll";
import { nameFromUrl, parseDbUrl } from "../lib/dburl";
import { fmtAgo, fmtDuration } from "../lib/format";

type Engine = "postgresql" | "mysql" | "mariadb" | "mongodb" | "redis" | "mssql" | "oracle";
type Target = { id: number; name: string; engine: Engine; group_name: string; status: "ok" | "down" | "unknown" | "paused";
  enabled: boolean; alerts_enabled: boolean; interval_secs: number; last_check_at: string | null; last_ok_at: string | null; last_error: string;
  version: string | null; connections: number | null; max_connections: number | null; conn_pct: number | null; rate: number | null;
  rate_label: string | null; cache_hit: number | null; role: string | null; replication_lag: number | null; blocked: number;
  long_running: number; longest_secs: number; size_bytes: number | null; server_table: string | null;
  cpu: number | null; reads: number | null; writes: number | null; mem_bytes: number | null; avg_ms: number | null;
  host?: string; port?: number; dbname?: string; username?: string; ssl?: string; collect_queries?: boolean;
  options?: { auth_source?: string; srv?: boolean; db?: number } };
type Proc = { pid: number; user: string | null; db?: string | null; client?: string | null; state?: string | null; seconds: number;
  wait: string | null; query: string | null; blocked_by?: number[] };
type Stmt = { calls: number; mean_ms: number; total_ms: number; rows: number; query: string | null };
type Snapshot = { uptime_secs?: number; connections?: { total: number; max: number; active: number | null; idle: number | null; idle_in_tx: number | null };
  long_running?: Proc[]; blocked?: Proc[]; slow_statements?: Stmt[] | null; slow_statements_note?: string;
  databases?: { name: string; size_bytes: number | null; keys?: number; used_pct?: number | null; log_used_pct?: number | null }[];
  wait_classes?: { name: string; waits: number; secs: number }[]; tablespaces_note?: string; gauges?: Record<string, number | null>;
  replication?: { role: string; set?: string; lag_secs: number | null; replicas?: { client: string; name: string; state: string; lag_secs: number | null }[];
    io_running?: string; sql_running?: string; error?: string }; xid_age?: number | null; deadlocks_new?: number | null;
  persistence?: { rdb_status?: string; rdb_changes?: number; aof_enabled?: boolean; aof_status?: string | null } };
type Sample = { ts: string; up: boolean; connections: number | null; max_connections: number | null; active: number | null; tps: number | null;
  cache_hit: number | null; replication_lag: number | null; blocked: number | null; long_running: number | null; size_bytes: number | null;
  m: Record<string, number | null> };
type Detail = Target & { snapshot: Snapshot; samples: Sample[]; cloud: { id: number; name: string; region: string; type: string } | null };
type Form = { id?: number; name: string; engine: Engine; host: string; port: number; dbname: string; username: string; password: string;
  ssl: string; interval_secs: number; enabled: boolean; alerts_enabled: boolean; collect_queries: boolean; group_name: string;
  server_table: string; auth_source: string; srv: boolean; redis_db: number };
type Hist = { points: { t: number; avg: number | null }[] };

export const ENGINES: Record<Engine, { label: string; port: number; untested?: boolean }> = {
  postgresql: { label: "PostgreSQL", port: 5432 }, mysql: { label: "MySQL", port: 3306 }, mariadb: { label: "MariaDB", port: 3306 },
  mongodb: { label: "MongoDB", port: 27017 }, redis: { label: "Redis", port: 6379 },
  mssql: { label: "SQL Server", port: 1433, untested: true }, oracle: { label: "Oracle", port: 1521, untested: true } };
const SQL = (e: Engine) => e === "postgresql" || e === "mysql" || e === "mariadb" || e === "mssql" || e === "oracle";
/** Built from the vendor docs and unit-tested only, until someone checks it against a real server. */
function Untested({ engine }: { engine: Engine }) {
  return ENGINES[engine]?.untested ? <span className="badge badge-warning" style={{ fontSize: 11 }}>Untested — not yet verified on a real database</span> : null;
}
// Oracle wait classes (v$system_wait_class), graphed as seconds waited per second = average sessions waiting
const WAITS: [string, string][] = [["w_user_io", "User I/O"], ["w_system_io", "System I/O"], ["w_concurrency", "Concurrency"], ["w_commit", "Commit"],
  ["w_application", "Application"], ["w_configuration", "Configuration"], ["w_network", "Network"], ["w_cluster", "Cluster"], ["w_scheduler", "Scheduler"],
  ["w_administrative", "Administrative"], ["w_queueing", "Queueing"], ["w_other", "Other"]];

/** Graphs on a database's detail: each shows only when the engine reports those numbers. */
type G = { key: string; title: string | ((e: Engine, d: Detail) => string); unit: Unit; sub?: (e: Engine) => string | undefined; max?: number;
  series: [string, string | ((e: Engine) => string), boolean?][] };
const GRAPHS: G[] = [
  { key: "conn", title: "Connections", unit: "count", series: [["connections", "Connected"], ["active", "Active"], ["max_connections", "Limit", true]] },
  { key: "ops", title: (_e, d) => `Throughput (${d.rate_label ?? "operations/s"})`, unit: "ops/s", series: [["ops", (e) => (e === "redis" ? "Commands" : e === "mssql" ? "Batches" : e === "oracle" ? "Executions" : SQL(e) ? "Queries" : "Operations")],
    ["tx", "Transactions"]] },
  { key: "rw", title: (e) => (e === "redis" ? "Key reads / writes" : e === "mongodb" ? "Read / write operations" : e === "oracle" ? "Logical reads / block changes" : "Rows read / written"), unit: "ops/s",
    series: [["reads", "Reads"], ["writes", "Writes"]] },
  { key: "cpu", title: "CPU (database process)", unit: "%", sub: () => "% of one core", series: [["cpu", "CPU"]] },
  { key: "lat", title: "Query latency", unit: "ms", sub: (e) => (e === "redis" ? "average per command" : e === "mongodb" ? undefined : "average per statement"),
    series: [["avg_ms", "Average"], ["read_ms", "Reads"], ["write_ms", "Writes"]] },
  { key: "cache", title: "Cache hit ratio", unit: "%", max: 100, sub: (e) => (e === "postgresql" ? "shared buffers" : e === "redis" ? "key lookups found" : e === "mongodb" ? "WiredTiger cache" : e === "mssql" ? "buffer pool" : e === "oracle" ? "buffer cache" : "InnoDB buffer pool"),
    series: [["cache_hit", "Hit ratio"]] },
  { key: "mem", title: "Memory", unit: "bytes", series: [["mem_bytes", (e) => (e === "mongodb" ? "Resident" : e === "redis" ? "Used" : e === "mssql" ? "Server memory" : e === "oracle" ? "SGA + PGA" : "Buffer pool data")],
    ["mem_max", (e) => (e === "mssql" ? "Target" : "Limit"), true],
    ["cache_bytes", "WiredTiger cache"], ["cache_max", "Cache size", true]] },
  { key: "disk", title: "Disk reads / writes", unit: "ops/s", sub: (e) => (e === "postgresql" ? "blocks read from disk" : e === "mssql" ? "8 KB pages" : e === "oracle" ? "blocks" : undefined), series: [["disk_reads", "Reads"], ["disk_writes", "Writes"]] },
  { key: "net", title: "Network", unit: "bytes/s", series: [["net_in", "In"], ["net_out", "Out"]] },
  { key: "locks", title: "Locks and waits", unit: "count", series: [["blocked", "Blocked sessions"], ["long_running", "Long-running"], ["lock_waits", "Row lock waits /s"],
    ["deadlocks", "Deadlocks /s"], ["queue", "Queued operations"], ["blocked_clients", "Blocked clients"]] },
  { key: "ple", title: "Page life expectancy", unit: "s", sub: () => "how long a page stays in the buffer pool", series: [["ple", "PLE"]] },
  { key: "waits", title: "Wait time by class", unit: "count", sub: () => "average sessions waiting", series: WAITS },
  { key: "lag", title: "Replication lag", unit: "s", series: [["replication_lag", "Lag"]] },
  { key: "size", title: (e) => (e === "redis" ? "Memory used by data" : "Data size"), unit: "bytes", series: [["size_bytes", "Size"]] },
  { key: "keys", title: "Keys", unit: "count", series: [["keys", "Keys"]] },
  { key: "churn", title: "Evicted / expired keys", unit: "ops/s", series: [["evicted", "Evicted"], ["expired", "Expired"]] },
  { key: "wal", title: (e) => (e === "mssql" ? "Transaction log" : e === "oracle" ? "Redo" : "WAL and temp files"), unit: "bytes/s",
    series: [["wal", (e) => (e === "mssql" ? "Log flushed" : e === "oracle" ? "Redo written" : "WAL written")], ["temp", "Temp files"]] },
  { key: "err", title: "Rollbacks and errors", unit: "ops/s", series: [["rollbacks", "Rollbacks"], ["failed_conns", "Failed connections"], ["slow", "Slow queries"],
    ["tmp_disk", "On-disk temp tables"], ["errors", "Errors"]] },
];
const LEGACY: Record<string, keyof Sample> = { connections: "connections", max_connections: "max_connections", active: "active", blocked: "blocked",
  long_running: "long_running", cache_hit: "cache_hit", replication_lag: "replication_lag", size_bytes: "size_bytes", ops: "tps" };
const valueOf = (p: Sample, k: string): number | null => {
  if (!p.up) return null;
  const v = p.m?.[k];
  if (v != null) return v;
  const l = LEGACY[k];
  return l ? ((p[l] as number | null) ?? null) : null;
};

const bytes = (v: number | null | undefined) => (v == null ? "—" : v >= 1e12 ? `${(v / 1e12).toFixed(2)} TB` : v >= 1e9 ? `${(v / 1e9).toFixed(2)} GB`
  : v >= 1e6 ? `${(v / 1e6).toFixed(1)} MB` : `${Math.round(v / 1e3)} KB`);
const secs = (v: number | null | undefined) => (v == null ? "—" : v < 60 ? `${Math.round(v)} s` : fmtDuration(v));
const BADGE: Record<Target["status"], string> = { ok: "badge-online", down: "badge-offline", unknown: "badge-info", paused: "badge-info" };
const EMPTY: Form = { name: "", engine: "postgresql", host: "", port: 5432, dbname: "", username: "", password: "", ssl: "prefer",
  interval_secs: 60, enabled: true, alerts_enabled: true, collect_queries: false, group_name: "", server_table: "", auth_source: "admin", srv: false, redis_db: 0 };
const HINT: Record<Engine, ReactNode> = {
  postgresql: <>Create the account with <code>CREATE ROLE monitor LOGIN PASSWORD '…'; GRANT pg_monitor TO monitor;</code> For statement latency, enable <code>pg_stat_statements</code>. InfraPulse connects read-only.</>,
  mysql: <>Create the account with <code>CREATE USER monitor IDENTIFIED BY '…'; GRANT PROCESS, REPLICATION CLIENT ON *.* TO monitor; GRANT SELECT ON performance_schema.* TO monitor; GRANT SELECT ON sys.* TO monitor;</code></>,
  mariadb: <>Create the account with <code>CREATE USER monitor IDENTIFIED BY '…'; GRANT PROCESS, REPLICATION CLIENT, SLAVE MONITOR ON *.* TO monitor; GRANT SELECT ON performance_schema.* TO monitor;</code></>,
  mongodb: <>Create the account with <code>{'db.getSiblingDB("admin").createUser({ user: "monitor", pwd: "…", roles: [{ role: "clusterMonitor", db: "admin" }] })'}</code> For Atlas, use the cluster host name and tick “DNS seed list”.</>,
  redis: <>Use an ACL user that can only read stats: <code>ACL SETUSER monitor on {">…"} -@all +ping +info +slowlog|get +config|get +client|setname</code> (or leave the user blank and give the password of a server without ACLs).</>,
  mssql: <>Create a login with only <code>VIEW SERVER STATE</code>: <code>CREATE LOGIN monitor WITH PASSWORD = '…'; GRANT VIEW SERVER STATE TO monitor;</code> Optional: <code>GRANT VIEW ANY DEFINITION TO monitor;</code> for file sizes. Use the instance's TCP port (named instances too). TLS needs pyOpenSSL on the InfraPulse server.</>,
  oracle: <>Create a user with read access to the dictionary views: <code>CREATE USER monitor IDENTIFIED BY "…"; GRANT CREATE SESSION, SELECT_CATALOG_ROLE TO monitor;</code> (or <code>SELECT ANY DICTIONARY</code>). Use the service name (e.g. the PDB's). For TLS, pick “Require TLS” and the TCPS port.</>,
};

function Modal({ title, onClose, children }: { title: string; onClose: () => void; children: ReactNode }) {
  return (
    <div className="modal-backdrop open" onMouseDown={(e) => { if (e.target === e.currentTarget) onClose(); }}>
      <div className="modal" style={{ width: 640, maxWidth: "calc(100 * var(--vw) - 32px)", maxHeight: "calc(100 * var(--vh) - 48px)", overflowY: "auto" }}>
        <div className="modal-title">{title}</div>{children}
      </div>
    </div>
  );
}

function TargetForm({ initial, onClose, onSaved }: { initial: Form; onClose: () => void; onSaved: (msg: string) => void }) {
  const [f, setF] = useState<Form>(initial);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ kind: "success" | "danger" | "warning"; text: string } | null>(null);
  const set = <K extends keyof Form>(k: K, v: Form[K]) => setF((x) => ({ ...x, [k]: v }));
  // New databases start from a connection URL; editing (the saved password isn't shown) starts with the fields.
  const [mode, setMode] = useState<"url" | "fields">(initial.id ? "fields" : "url");
  const [url, setUrl] = useState("");
  const [urlErr, setUrlErr] = useState("");
  const [urlNotes, setUrlNotes] = useState<string[]>([]);
  const [autoName, setAutoName] = useState(!initial.name);
  function applyUrl(v: string) {
    setUrl(v); setMsg(null);
    if (!v.trim()) { setUrlErr(""); setUrlNotes([]); return; }
    try {
      const p = parseDbUrl(v);
      setF((x) => ({ ...x, engine: p.engine, host: p.host, port: p.port, username: p.username, password: p.password || (x.id ? "" : x.password),
        dbname: p.dbname, ssl: p.ssl, srv: p.srv, auth_source: p.auth_source, redis_db: p.redis_db, name: autoName || !x.name ? nameFromUrl(p) : x.name }));
      setUrlErr(""); setUrlNotes(p.notes);
    } catch (e) { setUrlErr(e instanceof Error ? e.message : "Not a connection URL"); setUrlNotes([]); }
  }
  const urlBlocked = mode === "url" && (!url.trim() || !!urlErr) && !f.id;
  const body = () => ({ ...f, port: Number(f.port), interval_secs: Number(f.interval_secs), redis_db: Number(f.redis_db), server_table: f.server_table || null });
  const [servers, setServers] = useState<{ table_name: string; system_name: string; location: string }[]>([]);
  useEffect(() => { api<{ servers: { table_name: string; system_name: string; location: string }[] }>("/servers").then((x) => setServers(x.servers)).catch(() => undefined); }, []);

  async function test() {
    if (urlBlocked) { setMsg({ kind: "danger", text: urlErr || "Paste a connection URL first." }); return; }
    setBusy(true); setMsg(null);
    try {
      const r = await api<{ ok: boolean; error?: string; version?: string; role?: string; connections?: number; notes?: string[] }>(
        "/db-health/test", { method: "POST", body: { ...body(), id: f.id } });
      setMsg(r.ok ? { kind: r.notes?.length ? "warning" : "success", text: `Connected: ${ENGINES[f.engine].label} ${r.version} · ${r.role} · ${r.connections} connections.${r.notes?.length ? " " + r.notes.join(" ") : ""}` }
        : { kind: "danger", text: r.error ?? "Could not connect" });
    } catch (e) { setMsg({ kind: "danger", text: e instanceof Error ? e.message : "Could not connect" }); } finally { setBusy(false); }
  }
  async function save(e: FormEvent) {
    e.preventDefault();
    if (urlBlocked) { setMsg({ kind: "danger", text: urlErr || "Paste a connection URL first." }); return; }
    if (!f.host) { setMsg({ kind: "danger", text: "Enter the host, or paste a connection URL." }); return; }
    setBusy(true); setMsg(null);
    try {
      await api(f.id ? `/db-health/${f.id}` : "/db-health", { method: f.id ? "PUT" : "POST", body: body() });
      onSaved(f.id ? "Database saved." : "Database added. The first check runs within a minute.");
    } catch (ex) { setMsg({ kind: "danger", text: ex instanceof Error ? ex.message : "Could not save" }); setBusy(false); }
  }
  return (
    <Modal title={f.id ? `Edit ${initial.name}` : "Add a database"} onClose={onClose}>
      <form onSubmit={save}>
        <div className="db-conn-mode" role="tablist" aria-label="How to connect">
          <button type="button" role="tab" aria-selected={mode === "url"} className={mode === "url" ? "on" : ""} onClick={() => setMode("url")}>Connection URL</button>
          <button type="button" role="tab" aria-selected={mode === "fields"} className={mode === "fields" ? "on" : ""} onClick={() => setMode("fields")}>Separate fields</button>
        </div>
        {mode === "url" && (
          <div className="form-group">
            <label htmlFor="d-url">Connection URL</label>
            <input id="d-url" className="mono" value={url} onChange={(e) => applyUrl(e.target.value)} autoComplete="off" spellCheck={false} autoFocus={!f.id}
                   placeholder="postgresql://monitor:password@db.example.com:5432/postgres?sslmode=require" />
            {urlErr ? <div className="field-hint" style={{ color: "var(--red)" }}>{urlErr}</div>
              : url.trim() ? (
                <div className="db-url-parsed">
                  <span><b>{ENGINES[f.engine].label}</b> <Untested engine={f.engine} /></span>
                  <span>{f.srv ? `${f.host} (DNS seed list)` : `${f.host}:${f.port}`}</span>
                  {f.engine === "redis" ? <span>database {f.redis_db}</span> : f.engine === "mongodb" ? <span>auth database {f.auth_source}</span> : f.engine === "oracle" ? <span>service {f.dbname}</span> : f.dbname && <span>database {f.dbname}</span>}
                  <span>{f.username ? `user ${f.username}` : "no user"}</span>
                  <span>{f.password ? "password set" : f.id ? "password: saved one kept" : "no password"}</span>
                  <span>{({ disable: "no TLS", prefer: "TLS if available", require: "TLS required", "verify-full": "TLS + certificate check" } as Record<string, string>)[f.ssl]}</span>
                  <button type="button" className="link-btn" onClick={() => setMode("fields")}>Review fields</button>
                </div>)
              : <div className="field-hint">Paste the URL your app uses, ideally with a read-only monitoring user: <code>postgresql://</code>, <code>mysql://</code>, <code>mariadb://</code>,
                  {" "}<code>mongodb://</code>, <code>mongodb+srv://</code>, <code>redis://</code>, <code>rediss://</code>, <code>mssql://</code> or <code>oracle://</code> (path = service name). It's split into the fields below; the password is stored encrypted, never as the URL.</div>}
            {urlNotes.map((n) => <div key={n} className="field-hint" style={{ color: "var(--yellow)" }}>{n}</div>)}
          </div>)}
        <div className="grid-2">
          <div className="form-group"><label htmlFor="d-name">Name</label><input id="d-name" required value={f.name} onChange={(e) => { setAutoName(false); set("name", e.target.value); }} placeholder="orders-primary" /></div>
          {mode === "fields" ? <div className="form-group"><label htmlFor="d-eng">Type</label>
            <select id="d-eng" value={f.engine} onChange={(e) => { const en = e.target.value as Engine;
              setF((x) => ({ ...x, engine: en, port: ENGINES[en].port, ssl: en === "oracle" && x.ssl === "prefer" ? "disable" : x.ssl })); }}>
              {(Object.keys(ENGINES) as Engine[]).map((k) => <option key={k} value={k}>{ENGINES[k].label}{ENGINES[k].untested ? " (untested)" : ""}</option>)}</select>
            {ENGINES[f.engine].untested && <div style={{ marginTop: 6 }}><Untested engine={f.engine} /></div>}</div>
            : <div className="form-group"><label htmlFor="d-grp0">Group (optional)</label><input id="d-grp0" value={f.group_name} onChange={(e) => set("group_name", e.target.value)} placeholder="City Hospital" /></div>}
        </div>
        {mode === "fields" && <>
        <div className="grid-2">
          <div className="form-group"><label htmlFor="d-host">Host</label><input id="d-host" required value={f.host} onChange={(e) => set("host", e.target.value)} placeholder="10.0.0.5" /></div>
          <div className="form-group"><label htmlFor="d-port">Port</label><input id="d-port" type="number" required min={1} max={65535} value={f.port} onChange={(e) => set("port", Number(e.target.value))} /></div>
        </div>
        <div className="grid-2">
          <div className="form-group"><label htmlFor="d-user">Read-only user {!SQL(f.engine) && "(optional)"}</label><input id="d-user" required={SQL(f.engine)} value={f.username} onChange={(e) => set("username", e.target.value)} autoComplete="off" /></div>
          <div className="form-group"><label htmlFor="d-pw">Password {!SQL(f.engine) && !f.id && "(optional)"}</label><input id="d-pw" type="password" autoComplete="new-password" value={f.password}
            onChange={(e) => set("password", e.target.value)} placeholder={f.id ? "•••••••• (saved, leave blank to keep)" : ""} required={!f.id && SQL(f.engine)} /></div>
        </div>
        <div className="grid-2">
          {SQL(f.engine) && <div className="form-group"><label htmlFor="d-db">{f.engine === "oracle" ? "Service name" : <>Database {f.engine !== "postgresql" && "(optional)"}</>}</label><input id="d-db" value={f.dbname}
            onChange={(e) => set("dbname", e.target.value)} required={f.engine === "oracle"} placeholder={f.engine === "postgresql" ? "postgres" : f.engine === "mssql" ? "master" : f.engine === "oracle" ? "ORCLPDB1" : ""} /></div>}
          {f.engine === "mongodb" && <div className="form-group"><label htmlFor="d-auth">Authentication database</label><input id="d-auth" value={f.auth_source} onChange={(e) => set("auth_source", e.target.value)} placeholder="admin" /></div>}
          {f.engine === "redis" && <div className="form-group"><label htmlFor="d-rdb">Database number</label><input id="d-rdb" type="number" min={0} max={255} value={f.redis_db} onChange={(e) => set("redis_db", Number(e.target.value))} /></div>}
          <div className="form-group"><label htmlFor="d-ssl">Encryption</label>
            <select id="d-ssl" value={f.ssl} onChange={(e) => set("ssl", e.target.value)}>
              <option value="prefer">Use TLS if available</option><option value="require">Require TLS</option>
              <option value="verify-full">Require TLS + verify certificate</option><option value="disable">No TLS</option></select></div>
        </div>
        </>}
        <div className="grid-2">
          {mode === "fields" && <div className="form-group"><label htmlFor="d-grp">Group (optional)</label><input id="d-grp" value={f.group_name} onChange={(e) => set("group_name", e.target.value)} placeholder="City Hospital" /></div>}
          <div className="form-group"><label htmlFor="d-int">Check every (seconds)</label><input id="d-int" type="number" min={15} max={3600} value={f.interval_secs} onChange={(e) => set("interval_secs", Number(e.target.value))} /></div>
        </div>
        <div className="form-group"><label htmlFor="d-srv">Runs on server (optional)</label>
          <select id="d-srv" value={f.server_table} onChange={(e) => set("server_table", e.target.value)}>
            <option value="">— Not one of my servers / managed cloud database —</option>
            {servers.map((x) => <option key={x.table_name} value={x.table_name}>{x.system_name} ({x.location})</option>)}</select>
          <div className="field-hint">Adds that server's CPU and memory graphs next to the database's. AWS RDS hosts are linked to their CloudWatch graphs automatically.</div></div>
        {([["enabled", "Check this database"], ["alerts_enabled", "Open incidents (unreachable, connections, replication lag, blocked or long queries)"],
          ["collect_queries", "Show query text (literals are replaced by ?, so values aren't stored)"],
          ...(f.engine === "mongodb" && mode === "fields" ? [["srv", "DNS seed list (mongodb+srv://, e.g. MongoDB Atlas)"]] as const : [])] as const).map(([k, l]) => (
          <label key={k} style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 10 }}>
            <span className="toggle"><input type="checkbox" checked={f[k]} onChange={(e) => set(k, e.target.checked)} /><span className="toggle-slider" /></span>{l}</label>))}
        <p className="field-hint">{HINT[f.engine]}</p>
        {msg && <div className={`flash ${msg.kind}`} style={{ marginBottom: 12 }}>{msg.text}</div>}
        <div className="modal-footer">
          <button type="button" className="btn btn-ghost" onClick={onClose}>Cancel</button>
          <button type="button" className="btn btn-ghost" disabled={busy} onClick={test}>Test connection</button>
          <button type="submit" className="btn btn-primary" disabled={busy}>Save</button>
        </div>
      </form>
    </Modal>
  );
}

function ProcTable({ rows, blocked }: { rows: Proc[]; blocked?: boolean }) {
  return (
    <div className="table-wrap" style={{ maxHeight: 280, overflowY: "auto" }}><table>
      <thead><tr><th>PID</th><th>User</th>{!blocked && <th className="hide-mobile">Database</th>}<th>For</th>
        <th>{blocked ? "Waiting on" : "State"}</th><th className="hide-mobile">Query</th></tr></thead>
      <tbody>{rows.map((p) => (
        <tr key={p.pid}><td className="mono">{p.pid}</td><td>{p.user ?? "—"}{p.client && <div className="text-muted mono" style={{ fontSize: 11 }}>{p.client}</div>}</td>
          {!blocked && <td className="hide-mobile">{p.db ?? "—"}</td>}<td style={{ whiteSpace: "nowrap" }}>{secs(p.seconds)}</td>
          <td style={{ fontSize: 12 }}>{blocked ? `PID ${(p.blocked_by ?? []).join(", ")}` : <>{p.state}{p.wait && <div className="text-muted">waits: {p.wait}</div>}</>}</td>
          <td className="hide-mobile mono" style={{ fontSize: 11, maxWidth: 420, wordBreak: "break-word" }}>{p.query ?? <span className="text-muted">hidden</span>}</td></tr>))}
      </tbody></table></div>
  );
}

function HostGraphs({ table, hours }: { table: string; hours: number }) {
  const [h, setH] = useState<{ cpu: Hist; ram: Hist } | null>(null);
  useEffect(() => {
    let alive = true;
    const load = () => Promise.all([api<Hist>(`/servers/${table}/metric-history?metric=cpu&hours=${hours}`), api<Hist>(`/servers/${table}/metric-history?metric=ram&hours=${hours}`)])
      .then(([cpu, ram]) => { if (alive) setH({ cpu, ram }); }).catch(() => undefined);
    load();
    const stop = every(load, 60000);
    return () => { alive = false; stop(); };
  }, [table, hours]);
  if (!h) return null;
  const pts = (x: Hist) => x.points.map((p) => [p.t * 1000, p.avg] as [number, number | null]);
  return <GraphCard title="Host CPU and memory" sub="the server it runs on" unit="%" max={100}
                    series={[{ name: "CPU", data: pts(h.cpu), color: "g:ocean" }, { name: "Memory", data: pts(h.ram), color: "g:violet" }]} />;
}

/** Drivers write very long connection errors; show the first sentence and keep the rest one click away. */
function ConnError({ msg }: { msg: string }) {
  const short = msg.split(/\s*(?:\(configured timeouts|, Timeout:|Topology Description|[\r\n])/)[0].slice(0, 220);
  return (
    <div className="flash danger" style={{ margin: 0 }}>
      <b>Can't connect.</b> {short}{short.length < msg.length && "…"}
      {short.length < msg.length && <details style={{ marginTop: 6 }}><summary style={{ cursor: "pointer", fontSize: 12 }}>Full error</summary>
        <div className="mono" style={{ fontSize: 11, wordBreak: "break-word", marginTop: 4 }}>{msg}</div></details>}
    </div>
  );
}

function DetailPanel({ id, hours }: { id: number; hours: number }) {
  const [d, setD] = useState<Detail | null>(null);
  useEffect(() => {
    const load = () => api<Detail>(`/db-health/${id}?hours=${hours}`).then(setD).catch(() => undefined);
    load();
    return every(load, 30000);
  }, [id, hours]);
  const graphs = useMemo(() => {
    if (!d || d.samples.length < 2) return [];
    const ts = d.samples.map((p) => Date.parse(p.ts));
    return GRAPHS.flatMap((g) => {
      const series: Series[] = g.series.flatMap(([k, name, dashed], i) => {
        const data = d.samples.map((p, j) => [ts[j], valueOf(p, k)] as [number, number | null]);
        if (!data.some(([, v]) => v != null)) return [];
        return [{ name: typeof name === "function" ? name(d.engine) : name, data, color: dashed ? "--red" : COLORS[i % COLORS.length], dashed, area: g.series.length === 1 }];
      });
      if (!series.some((x) => !x.dashed)) return [];
      return [{ key: g.key, title: typeof g.title === "function" ? g.title(d.engine, d) : g.title, unit: g.unit, max: g.max, sub: g.sub?.(d.engine), series }];
    });
  }, [d]);
  if (!d) return <div className="text-muted" style={{ padding: 12 }}>Loading…</div>;
  const sn = d.snapshot || {};
  const rep = sn.replication;
  const per = sn.persistence;
  return (
    <div style={{ display: "grid", gap: 14, padding: "8px 4px" }}>
      {d.status === "down" && <ConnError msg={d.last_error} />}
      <div className="info-list" style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(min(190px, 100%), 1fr))", gap: 8 }}>
        <div className="info-item"><div><b>{sn.connections ? `${sn.connections.total} / ${sn.connections.max ?? "—"}` : "—"}</b>
          <span>{sn.connections?.idle != null ? `${sn.connections.active} active · ${sn.connections.idle} idle · ${sn.connections.idle_in_tx} idle in transaction`
            : sn.connections?.active != null ? `${sn.connections.active} active` : "connections"}</span></div></div>
        <div className="info-item"><div><b>{secs(sn.uptime_secs)}</b><span>up since last restart</span></div></div>
        <div className="info-item"><div><b>{rep?.role ?? "—"}{rep?.set ? ` · ${rep.set}` : ""}</b><span>{rep?.role === "replica" ? `lag ${secs(rep.lag_secs)}${rep.io_running ? ` · IO ${rep.io_running}${rep.sql_running ? ` · SQL ${rep.sql_running}` : ""}` : ""}`
          : rep?.role === "standalone" ? "no replica set" : `${rep?.replicas?.length ?? 0} replica(s) attached`}</span></div></div>
        {d.cpu != null && <div className="info-item"><div><b>{d.cpu.toFixed(1)}%</b><span>database CPU (of one core)</span></div></div>}
        {d.mem_bytes != null && <div className="info-item"><div><b>{bytes(d.mem_bytes)}</b><span>{d.engine === "redis" ? "memory used" : d.engine === "mongodb" ? "resident memory"
          : d.engine === "mssql" ? "SQL Server memory" : d.engine === "oracle" ? "SGA + PGA" : "buffer pool data"}</span></div></div>}
        {sn.gauges?.ple != null && <div className="info-item"><div><b style={{ color: sn.gauges.ple < 300 ? "var(--yellow)" : undefined }}>{secs(sn.gauges.ple)}</b><span>page life expectancy</span></div></div>}
        {d.avg_ms != null && <div className="info-item"><div><b>{d.avg_ms.toFixed(2)} ms</b><span>average {d.engine === "redis" ? "command" : "statement"} time</span></div></div>}
        {sn.xid_age != null && <div className="info-item"><div><b style={{ color: sn.xid_age > 1.5e9 ? "var(--red)" : undefined }}>{(sn.xid_age / 1e6).toFixed(0)} M</b>
          <span>transaction-ID age (wraparound at 2,000 M)</span></div></div>}
        {sn.deadlocks_new != null && <div className="info-item"><div><b>{sn.deadlocks_new}</b><span>deadlocks since the last check</span></div></div>}
        {per && <div className="info-item"><div><b style={{ color: per.rdb_status && per.rdb_status !== "ok" ? "var(--red)" : undefined }}>RDB {per.rdb_status ?? "—"}{per.aof_enabled ? ` · AOF ${per.aof_status}` : ""}</b>
          <span>{per.rdb_changes ?? 0} changes since the last snapshot</span></div></div>}
      </div>
      {rep?.error && <div className="flash danger">Replication: {rep.error}</div>}

      <div>
        <div className="graph-section-title">{ENGINES[d.engine].label} graphs</div>
        {graphs.length === 0 && !d.server_table ? <div className="text-muted" style={{ fontSize: 12 }}>Graphs appear after two checks.</div> : (
          <div className="graph-grid">
            {graphs.map((g) => <GraphCard key={g.key} title={g.title} sub={g.sub} unit={g.unit} max={g.max} series={g.series} />)}
            {d.server_table && <HostGraphs table={d.server_table} hours={hours} />}
          </div>)}
      </div>
      {d.cloud && <CloudMetrics resourceId={d.cloud.id} hours={hours} title={`AWS RDS · ${d.cloud.name} (${d.cloud.region}) · CPU, memory, IOPS and storage from CloudWatch`} />}

      {(rep?.replicas?.length ?? 0) > 0 && <div className="table-wrap"><table><thead><tr><th>Replica</th><th>State</th><th>Lag</th></tr></thead>
        <tbody>{rep!.replicas!.map((r, i) => <tr key={i}><td>{r.name || r.client}<div className="text-muted mono" style={{ fontSize: 11 }}>{r.client}</div></td><td>{r.state}</td><td>{secs(r.lag_secs)}</td></tr>)}</tbody></table></div>}
      {d.engine !== "redis" && <>
        <div><b style={{ fontSize: 13 }}>Blocked {d.engine === "mongodb" ? "operations" : "sessions"} ({sn.blocked?.length ?? 0})</b>
          {(sn.blocked?.length ?? 0) > 0 ? <ProcTable rows={sn.blocked!} blocked /> : <div className="text-muted" style={{ fontSize: 12 }}>None waiting on locks.</div>}</div>
        <div><b style={{ fontSize: 13 }}>Running longer than 30 s ({sn.long_running?.length ?? 0})</b>
          {(sn.long_running?.length ?? 0) > 0 ? <ProcTable rows={sn.long_running!} /> : <div className="text-muted" style={{ fontSize: 12 }}>Nothing long-running.</div>}</div></>}
      <div><b style={{ fontSize: 13 }}>{d.engine === "redis" ? "Slowest recent commands" : "Statements using the most time"}</b>
        {sn.slow_statements ? <div className="table-wrap" style={{ maxHeight: 300, overflowY: "auto" }}><table>
          <thead><tr>{d.engine !== "redis" && <th>Calls</th>}<th>{d.engine === "redis" ? "Took" : "Average"}</th>{d.engine !== "redis" && <><th>Total</th><th className="hide-mobile">Rows</th></>}<th>{d.engine === "redis" ? "Command" : "Statement"}</th></tr></thead>
          <tbody>{sn.slow_statements.map((s, i) => (
            <tr key={i}>{d.engine !== "redis" && <td>{s.calls.toLocaleString()}</td>}<td style={{ whiteSpace: "nowrap", color: s.mean_ms > 1000 ? "var(--red)" : undefined }}>{s.mean_ms.toFixed(1)} ms</td>
              {d.engine !== "redis" && <><td style={{ whiteSpace: "nowrap" }}>{secs(s.total_ms / 1000)}</td><td className="hide-mobile">{s.rows.toLocaleString()}</td></>}
              <td className="mono" style={{ fontSize: 11, wordBreak: "break-word" }}>{s.query ?? <span className="text-muted">hidden (turn on query text)</span>}</td></tr>))}</tbody></table></div>
          : <div className="text-muted" style={{ fontSize: 12 }}>{sn.slow_statements_note ?? "—"}</div>}</div>
      {(sn.databases?.length ?? 0) > 0 && <div style={{ fontSize: 12 }}><b>{d.engine === "redis" ? "Keyspace:" : d.engine === "oracle" ? "Tablespaces:" : "Sizes:"}</b> {sn.databases!.map((x) => (
        <span key={x.name} className="meta-chip" style={{ margin: 2, color: (x.used_pct ?? 0) >= 90 || (x.log_used_pct ?? 0) >= 90 ? "var(--red)" : undefined }}>{x.name} {x.keys != null ? `${fmtNum(x.keys)} keys` : bytes(x.size_bytes)}
          {x.used_pct != null && ` · ${x.used_pct}% used`}{x.log_used_pct != null && ` · log ${x.log_used_pct}% used`}</span>))}</div>}
      {sn.tablespaces_note && <div className="text-muted" style={{ fontSize: 12 }}>{sn.tablespaces_note}</div>}
      {(sn.wait_classes?.length ?? 0) > 0 && <div style={{ fontSize: 12 }}><b>Waits since startup:</b> {sn.wait_classes!.map((w) => (
        <span key={w.name} className="meta-chip" style={{ margin: 2 }}>{w.name} {secs(w.secs)}</span>))}</div>}
    </div>
  );
}

export default function DbHealth() {
  const [d, setD] = useState<{ targets: Target[]; can_manage: boolean } | null>(null);
  const [err, setErr] = useState("");
  const [notice, setNotice] = useState("");
  const [sel, setSel] = useState<number | null>(null);
  const monitorRef = useRef<HTMLDivElement>(null);
  const [form, setForm] = useState<Form | null>(null);
  const [hours, setHours] = useState(6);
  const load = useCallback(() => api<{ targets: Target[]; can_manage: boolean }>("/db-health").then(setD).catch((e) => setErr(e.message)), []);
  usePoll(load, 15000);

  const ts = d?.targets ?? [];
  // The monitored database: the one picked, else the first reachable one (so there are graphs to see), else the first.
  const cur = ts.find((t) => t.id === sel) ?? ts.find((t) => t.status === "ok") ?? ts[0];
  const pick = (id: number, scroll = false) => {
    setSel(id);
    if (scroll) monitorRef.current?.scrollIntoView({ behavior: "smooth", block: "start" });
  };
  const ranges = <div className="filter-chips">{[1, 6, 24, 168].map((h) => <button key={h} type="button" className={`fchip${hours === h ? " active" : ""}`} onClick={() => setHours(h)}>{h < 24 ? `${h} h` : h === 24 ? "24 h" : "7 days"}</button>)}</div>;
  const down = ts.filter((t) => t.status === "down").length;
  const busy = ts.filter((t) => (t.conn_pct ?? 0) >= 85).length;
  const blocked = ts.reduce((a, t) => a + t.blocked, 0);
  const lag = Math.max(0, ...ts.map((t) => t.replication_lag ?? 0));
  async function act(path: string, method: string, ok: string) {
    try { await api(path, { method }); setNotice(ok); load(); } catch (e) { setErr(e instanceof Error ? e.message : "Failed"); }
  }
  return (
    <>
      <div className="page-header">
        <div><h1>Database health</h1><p>PostgreSQL, MySQL, MariaDB, MongoDB, Redis, SQL Server and Oracle: connections, CPU, reads and writes, latency, cache, locks, replication and sizes, with graphs. Read-only account.</p></div>
        {d?.can_manage && <button className="btn btn-primary" onClick={() => setForm(EMPTY)}>+ Database</button>}
      </div>
      {notice && <div className="flash-messages"><div className="flash success">{notice}</div></div>}
      {err && <div className="flash-messages"><div className="flash danger">{err}</div></div>}
      <div className="kpi-grid">
        <div className="kpi k-ocean"><div className="kpi-top"><span className="kpi-label">Databases</span><span className="kpi-icon"><Icon name="database" /></span></div>
          <div className="kpi-value">{ts.length}</div><div className="kpi-sub">{ts.filter((t) => t.status === "ok").length} reachable</div></div>
        <div className="kpi k-red"><div className="kpi-top"><span className="kpi-label">Unreachable</span><span className="kpi-icon"><Icon name="incident" /></span></div>
          <div className="kpi-value">{down}</div><div className="kpi-sub">can't connect</div></div>
        <div className="kpi k-sunset"><div className="kpi-top"><span className="kpi-label">Near connection limit</span><span className="kpi-icon"><Icon name="bell" /></span></div>
          <div className="kpi-value">{busy}</div><div className="kpi-sub">85% or more in use</div></div>
        <div className="kpi k-violet"><div className="kpi-top"><span className="kpi-label">Blocked sessions</span><span className="kpi-icon"><Icon name="lock" /></span></div>
          <div className="kpi-value">{blocked}</div><div className="kpi-sub">waiting on locks now</div></div>
        <div className="kpi k-pink"><div className="kpi-top"><span className="kpi-label">Worst replication lag</span><span className="kpi-icon"><Icon name="reports" /></span></div>
          <div className="kpi-value">{secs(lag)}</div><div className="kpi-sub">across replicas</div></div>
      </div>

      {cur && (
        <div className="panel db-monitor" ref={monitorRef} style={{ marginBottom: 14 }}>
          <div className="panel-head">
            <div><div className="panel-title">Monitoring · {cur.name}</div>
              <div className="panel-sub">{ENGINES[cur.engine]?.label ?? cur.engine} {cur.version ?? ""}{cur.host ? ` · ${cur.host}${cur.port ? `:${cur.port}` : ""}` : ""} · checked {fmtAgo(cur.last_check_at)} <Untested engine={cur.engine} /></div></div>
            {ranges}
          </div>
          {ts.length > 1 && (
            <div className="db-pick" role="tablist" aria-label="Database to monitor">
              {ts.map((t) => (
                <button key={t.id} type="button" role="tab" aria-selected={t.id === cur.id} className={`db-pick-item${t.id === cur.id ? " on" : ""}`} onClick={() => pick(t.id)}>
                  <span className={`db-pick-dot s-${t.status}`} />
                  <span className="db-pick-text"><b>{t.name}</b>
                    <small>{ENGINES[t.engine]?.label ?? t.engine} · {t.status === "down" ? "unreachable" : t.status === "ok"
                      ? [t.cpu != null ? `${t.cpu.toFixed(0)}% CPU` : null, t.connections != null ? `${t.connections} conn` : null].filter(Boolean).join(" · ") || "up" : t.status}</small></span>
                </button>))}
            </div>)}
          <DetailPanel key={cur.id} id={cur.id} hours={hours} />
        </div>)}

      <div className="panel">
        <div className="panel-head"><div><div className="panel-title">Databases</div><div className="panel-sub">Click a row to monitor it above</div></div></div>
        {!d ? <div className="text-muted">Loading…</div> : ts.length === 0 ? (
          <div className="empty-chart" style={{ minHeight: 140 }}><b>No databases yet</b>{d.can_manage ? "Add one with a read-only account to see its internals." : "An admin can add databases here."}</div>
        ) : (
          <div className="table-wrap"><table>
            <thead><tr><th>Database</th><th>Status</th><th>Connections</th><th className="hide-mobile">Throughput</th><th className="hide-mobile">CPU · memory</th><th className="hide-mobile">Cache hit</th>
              <th className="hide-mobile">Replication</th><th>Blocked / long</th><th className="hide-mobile">Size</th><th className="hide-mobile">Checked</th>{d.can_manage && <th />}</tr></thead>
            <tbody>{ts.map((t) => (
              <tr key={t.id} className={cur?.id === t.id ? "db-row-on" : undefined} style={{ cursor: "pointer" }} onClick={() => pick(t.id, true)}>
                <td><b>{t.name}</b><div className="text-muted" style={{ fontSize: 11 }}>{ENGINES[t.engine]?.label ?? t.engine} {t.version ?? ""}{t.group_name && ` · ${t.group_name}`}</div>
                  {ENGINES[t.engine]?.untested && <div style={{ marginTop: 2 }}><Untested engine={t.engine} /></div>}</td>
                <td><span className={`badge ${BADGE[t.status]}`}>{t.status === "ok" ? "up" : t.status}</span></td>
                <td>{t.connections != null ? <>{t.connections} / {t.max_connections}<div style={{ fontSize: 11, color: (t.conn_pct ?? 0) >= 85 ? "var(--red)" : "var(--text-muted)" }}>{t.conn_pct}%</div></> : "—"}</td>
                <td className="hide-mobile">{t.rate != null ? fmtNum(t.rate) : "—"} <span className="text-muted" style={{ fontSize: 11 }}>{t.rate_label ?? ""}</span>
                  {(t.reads != null || t.writes != null) && <div className="text-muted" style={{ fontSize: 11 }}>R {fmtNum(t.reads ?? 0)}/s · W {fmtNum(t.writes ?? 0)}/s</div>}</td>
                <td className="hide-mobile" style={{ fontSize: 12 }}>{t.cpu != null ? `${t.cpu.toFixed(1)}% CPU` : <span className="text-muted">—</span>}
                  {t.mem_bytes != null && <div className="text-muted">{fmtBytes(t.mem_bytes)}</div>}</td>
                <td className="hide-mobile" style={{ color: t.cache_hit != null && t.cache_hit < 95 ? "var(--yellow)" : undefined }}>{t.cache_hit != null ? `${t.cache_hit}%` : "—"}</td>
                <td className="hide-mobile" style={{ fontSize: 12 }}>{t.role ?? "—"}{t.role === "replica" && <div style={{ color: (t.replication_lag ?? 0) > 60 ? "var(--red)" : undefined }}>lag {secs(t.replication_lag)}</div>}</td>
                <td style={{ fontSize: 12 }}><span style={{ color: t.blocked ? "var(--red)" : undefined }}>{t.blocked} blocked</span>
                  <div className="text-muted">{t.long_running} long{t.longest_secs ? ` · max ${secs(t.longest_secs)}` : ""}</div></td>
                <td className="hide-mobile">{bytes(t.size_bytes)}</td>
                <td className="hide-mobile text-muted" style={{ fontSize: 12 }}>{fmtAgo(t.last_check_at)}</td>
                {d.can_manage && <td style={{ whiteSpace: "nowrap", textAlign: "right" }} onClick={(e) => e.stopPropagation()}>
                  <button className="btn btn-ghost btn-sm" onClick={() => act(`/db-health/${t.id}/check`, "POST", `Checked ${t.name}.`)}>Check</button>
                  <button className="btn btn-ghost btn-sm" onClick={() => setForm({ id: t.id, name: t.name, engine: t.engine, host: t.host ?? "", port: t.port ?? 5432, dbname: t.dbname ?? "",
                    username: t.username ?? "", password: "", ssl: t.ssl ?? "prefer", interval_secs: t.interval_secs, enabled: t.enabled, alerts_enabled: t.alerts_enabled,
                    collect_queries: !!t.collect_queries, group_name: t.group_name, server_table: t.server_table ?? "",
                    auth_source: t.options?.auth_source ?? "admin", srv: !!t.options?.srv, redis_db: t.options?.db ?? 0 })}>Edit</button>
                  <button className="btn btn-ghost btn-sm" style={{ color: "var(--red)" }}
                          onClick={() => confirm(`Stop checking ${t.name} and delete its history?`) && act(`/db-health/${t.id}`, "DELETE", `${t.name} removed.`)}>Delete</button></td>}
              </tr>))}
            </tbody></table></div>)}
      </div>
      {form && <TargetForm initial={form} onClose={() => setForm(null)} onSaved={(m) => { setForm(null); setNotice(m); load(); }} />}
    </>
  );
}
