/** Insights → SLOs: availability objectives with error budgets for servers, endpoint checks and backup jobs. */
import { useCallback, useEffect, useState, type FormEvent } from "react";
import Icon from "../components/Icon";
import { api } from "../lib/api";
import { usePoll } from "../lib/poll";
import { useAuth } from "../lib/auth";
import { fmtAgo } from "../lib/format";

type Slo = { id: number; name: string; kind: "server" | "endpoint" | "backup"; target: string; subject: string; objective_pct: number;
  window_days: number; actual_pct: number | null; allowed_minutes: number; used_minutes: number | null; remaining_pct: number | null;
  status: "ok" | "at_risk" | "breached" | "no_data"; evaluated_at: string | null };
type Out = { items: Slo[]; summary: { total: number; breached: number; at_risk: number } };
type Option = { value: string; label: string };

const KIND_LABEL = { server: "Server", endpoint: "Endpoint check", backup: "Backup job" };
const STATUS: Record<Slo["status"], [string, string]> = {
  ok: ["badge-online", "met"], at_risk: ["badge-warning", "at risk"], breached: ["badge-offline", "missed"], no_data: ["badge-info", "no data"],
};
const mins = (m: number | null) => (m == null ? "—" : m >= 120 ? `${(m / 60).toFixed(1)} h` : `${Math.round(m)} min`);

function SloForm({ initial, onClose, onSaved }: { initial: Slo | null; onClose: () => void; onSaved: (s: Slo) => void }) {
  const [f, setF] = useState({ name: initial?.name ?? "", kind: initial?.kind ?? "server", target: initial?.target ?? "",
    objective_pct: initial?.objective_pct ?? 99.9, window_days: initial?.window_days ?? 30 });
  const [options, setOptions] = useState<Option[] | null>(null);
  const [err, setErr] = useState("");
  useEffect(() => {
    setOptions(null);
    const load: Promise<Option[]> = f.kind === "server"
      ? api<{ servers: { table_name: string; system_name: string; location: string }[] }>("/servers")
        .then((d) => d.servers.map((s) => ({ value: s.table_name, label: `${s.system_name} (${s.location})` })))
      : f.kind === "endpoint"
        ? api<{ checks: { id: number; name: string }[] }>("/checks").then((d) => d.checks.map((c) => ({ value: String(c.id), label: c.name })))
        : api<{ jobs: { id: number; name: string }[] }>("/backups").then((d) => d.jobs.map((j) => ({ value: String(j.id), label: j.name })));
    load.then(setOptions).catch(() => setOptions([]));
  }, [f.kind]);
  async function submit(e: FormEvent) {
    e.preventDefault(); setErr("");
    try { onSaved(await api<Slo>(initial ? `/slo/${initial.id}` : "/slo", { method: initial ? "PUT" : "POST", body: f })); }
    catch (ex) { setErr(ex instanceof Error ? ex.message : "Could not save"); }
  }
  const allowed = ((100 - f.objective_pct) / 100) * f.window_days * 24 * 60;
  return (
    <div className="modal-backdrop open" onMouseDown={(e) => { if (e.target === e.currentTarget) onClose(); }}>
      <form className="modal" onSubmit={submit} style={{ width: 560 }}>
        <div className="modal-title">{initial ? `Edit ${initial.name}` : "Add an SLO"}</div>
        <div className="form-group"><label htmlFor="s-name">Name</label>
          <input id="s-name" required maxLength={120} value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} placeholder="Patient portal available" /></div>
        <div className="grid-2">
          <div className="form-group"><label htmlFor="s-kind">For</label>
            <select id="s-kind" value={f.kind} onChange={(e) => setF({ ...f, kind: e.target.value as Slo["kind"], target: "" })}>
              {Object.entries(KIND_LABEL).map(([k, l]) => <option key={k} value={k}>{l}</option>)}</select></div>
          <div className="form-group"><label htmlFor="s-target">{KIND_LABEL[f.kind]}</label>
            <select id="s-target" required value={f.target} onChange={(e) => setF({ ...f, target: e.target.value })}>
              <option value="">{options == null ? "Loading…" : options.length ? "Choose…" : "None yet"}</option>
              {options?.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}</select></div>
        </div>
        <div className="grid-2">
          <div className="form-group"><label htmlFor="s-obj">Objective (% of the time up)</label>
            <input id="s-obj" type="number" min={50} max={99.999} step={0.001} required value={f.objective_pct}
                   onChange={(e) => setF({ ...f, objective_pct: Number(e.target.value) })} /></div>
          <div className="form-group"><label htmlFor="s-win">Over the last</label>
            <select id="s-win" value={f.window_days} onChange={(e) => setF({ ...f, window_days: Number(e.target.value) })}>
              {[7, 30, 90].map((d) => <option key={d} value={d}>{d} days</option>)}</select></div>
        </div>
        <div className="field-hint" style={{ marginTop: -6, marginBottom: 14 }}>
          Allowed downtime (error budget): <b>{mins(allowed)}</b> per {f.window_days} days.
          {f.kind === "backup" ? " For backups, availability is the share of runs that succeeded." : f.kind === "endpoint" ? " Measured from the check's results." : " Measured from gaps in the agent's reports, as in Analytics."}
        </div>
        {err && <div className="flash danger">{err}</div>}
        <div className="modal-footer">
          <button type="button" className="btn btn-ghost" onClick={onClose}>Cancel</button>
          <button type="submit" className="btn btn-primary">Save</button>
        </div>
      </form>
    </div>
  );
}

export default function SloPage() {
  const { user } = useAuth();
  const admin = !!user?.is_admin;
  const [d, setD] = useState<Out | null>(null);
  const [edit, setEdit] = useState<Slo | "new" | null>(null);
  const [flash, setFlash] = useState<{ kind: string; msg: string } | null>(null);
  const load = useCallback(() => api<Out>("/slo").then(setD).catch((e) => setFlash({ kind: "danger", msg: e.message })), []);
  usePoll(load, 60000);
  async function remove(s: Slo) {
    if (!confirm(`Delete the SLO '${s.name}'?`)) return;
    try { await api(`/slo/${s.id}`, { method: "DELETE" }); load(); }
    catch (e) { setFlash({ kind: "danger", msg: e instanceof Error ? e.message : "Could not delete" }); }
  }
  const s = d?.summary;
  return (
    <>
      <div className="page-header">
        <div><h1>SLOs</h1><p>How much downtime each service may have, and how much of it is used up.</p></div>
        {admin && <button className="btn btn-primary" onClick={() => setEdit("new")}>+ Add SLO</button>}
      </div>
      {flash && <div className="flash-messages"><div className={`flash ${flash.kind}`}>{flash.msg}</div></div>}
      <div className="kpi-grid">
        <div className="kpi k-ocean"><div className="kpi-top"><span className="kpi-label">SLOs</span><span className="kpi-icon"><Icon name="target" /></span></div>
          <div className="kpi-value">{s?.total ?? "—"}</div></div>
        <div className="kpi k-mint"><div className="kpi-top"><span className="kpi-label">Met</span><span className="kpi-icon"><Icon name="home" /></span></div>
          <div className="kpi-value">{s ? s.total - s.breached - s.at_risk : "—"}</div></div>
        <div className="kpi k-sunset"><div className="kpi-top"><span className="kpi-label">At risk</span><span className="kpi-icon"><Icon name="bell" /></span></div>
          <div className="kpi-value">{s?.at_risk ?? "—"}</div><div className="kpi-sub">under 25 % of budget left</div></div>
        <div className="kpi k-red"><div className="kpi-top"><span className="kpi-label">Missed</span><span className="kpi-icon"><Icon name="incident" /></span></div>
          <div className="kpi-value">{s?.breached ?? "—"}</div><div className="kpi-sub">budget used up</div></div>
      </div>
      <div className="panel">
        {!d ? <div className="text-muted">Loading…</div> : d.items.length === 0 ? (
          <div className="empty-chart" style={{ minHeight: 160 }}><b>No SLOs yet</b>
            {admin ? "Add one for a server, an endpoint check or a backup job, e.g. 99.9 % over 30 days." : "An admin can add SLOs."}</div>
        ) : (
          <div className="table-wrap"><table>
            <thead><tr><th>SLO</th><th>Objective</th><th>Actual</th><th>Error budget left</th><th className="hide-mobile">Downtime used</th><th>Status</th>{admin && <th />}</tr></thead>
            <tbody>{d.items.map((x) => {
              const left = x.remaining_pct;
              const color = x.status === "breached" ? "var(--red)" : x.status === "at_risk" ? "var(--yellow)" : "var(--green)";
              return (
                <tr key={x.id}>
                  <td><b>{x.name}</b><div className="text-muted" style={{ fontSize: 12 }}>{KIND_LABEL[x.kind]}: {x.subject}</div></td>
                  <td>{x.objective_pct}%<div className="text-muted" style={{ fontSize: 12 }}>{x.window_days} days</div></td>
                  <td>{x.actual_pct != null ? `${x.actual_pct.toFixed(3)}%` : "—"}</td>
                  <td style={{ minWidth: 140 }}>{left == null ? "—" : <>
                    <div style={{ fontWeight: 600, color }}>{left}%</div>
                    <div className="kpi-bar" style={{ marginTop: 4 }}><i style={{ width: `${Math.max(0, Math.min(100, left))}%`, background: color }} /></div></>}</td>
                  <td className="hide-mobile" style={{ fontSize: 12 }}>{mins(x.used_minutes)} of {mins(x.allowed_minutes)}
                    {x.evaluated_at && <div className="text-muted">checked {fmtAgo(x.evaluated_at)}</div>}</td>
                  <td><span className={`badge ${STATUS[x.status][0]}`}>{STATUS[x.status][1]}</span></td>
                  {admin && <td style={{ whiteSpace: "nowrap", textAlign: "right" }}>
                    <button className="btn btn-ghost btn-sm" onClick={() => setEdit(x)}>Edit</button>{" "}
                    <button className="btn btn-danger btn-sm" onClick={() => remove(x)}>Delete</button></td>}
                </tr>);
            })}</tbody>
          </table></div>)}
        <div className="field-hint" style={{ marginTop: 10 }}>A missed SLO opens an incident (Alerts → Rules → "SLO error budget used up").</div>
      </div>
      {edit && <SloForm initial={edit === "new" ? null : edit} onClose={() => setEdit(null)}
                        onSaved={(x) => { setEdit(null); setFlash({ kind: "success", msg: `'${x.name}' saved.` }); load(); }} />}
    </>
  );
}
