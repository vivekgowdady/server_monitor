/** Server page: the latest warnings / errors from this machine's logs. */
import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../lib/api";
import { every } from "../lib/poll";
import { type LogEntry, LogRow } from "../pages/Logs";

export function RecentLogsCard({ table }: { table: string }) {
  const [rows, setRows] = useState<LogEntry[] | null>(null);
  const [level, setLevel] = useState<"warning" | "error">("warning");
  useEffect(() => {
    let live = true;
    const load = () => api<{ entries: LogEntry[] }>(`/logs?server=${table}&level=${level}&hours=24&limit=15`)
      .then((r) => live && setRows(r.entries)).catch(() => live && setRows([]));
    load();
    const stop = every(load, 30000);
    return () => { live = false; stop(); };
  }, [table, level]);
  if (rows === null) return null;
  return (
    <div className="dash-card" style={{ marginBottom: 14 }}>
      <div className="dash-card-header"><span className="dash-card-title">Recent Logs</span>
        <span className="dash-card-sub-note">last 24 hours · <Link to={`/logs?server=${table}`}>open in Logs</Link></span></div>
      <div className="filter-chips" style={{ marginBottom: 10 }}>
        {([["warning", "Warnings and errors"], ["error", "Errors only"]] as const).map(([k, l]) => (
          <button key={k} type="button" className={`fchip${level === k ? " active" : ""}`} onClick={() => setLevel(k)}>{l}</button>))}
      </div>
      {rows.length === 0 ? <p className="text-muted" style={{ margin: 0, fontSize: 13 }}>No {level === "error" ? "errors" : "warnings or errors"} logged in the last 24 hours.</p> : (
        <div className="an-part-wrap" style={{ maxHeight: 420, overflowY: "auto" }}>
          <table className="an-part-table">
            <thead><tr><th>Time</th><th>Level</th><th>Program</th><th>Message</th></tr></thead>
            <tbody>{rows.map((e) => <LogRow key={e.id} e={e} showServer={false} />)}</tbody>
          </table>
        </div>
      )}
    </div>
  );
}
