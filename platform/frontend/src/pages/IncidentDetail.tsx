import { useCallback, useEffect, useState, type FormEvent } from "react";
import { Link, useParams } from "react-router-dom";
import { api, ApiError } from "../lib/api";
import { usePoll } from "../lib/poll";
import { useAuth } from "../lib/auth";
import { useLive } from "../lib/live";
import { fmtAgo, fmtDateTime } from "../lib/format";
import { fmtMinutes, SOURCE_LABEL, SUPPRESSED_LABEL, subjectLink, type Incident } from "../lib/incidents";
import { SevBadge, StatusBadge } from "./Incidents";

type Detail = {
  incident: Incident;
  events: { at: string; kind: string; message: string; user: string | null }[];
  deliveries: { at: string; channel: string; kind: string; success: boolean; error: string | null }[];
  related?: { id: number; title: string; severity: Incident["severity"]; status: Incident["status"]; source: string; opened_at: string }[];
};
const KIND_LABEL: Record<string, string> = {
  related: "Grouped", opened: "Opened", acknowledged: "Acknowledged", assigned: "Assignment", note: "Note", resolved: "Resolved",
  notified: "Notified", notify_failed: "Notification failed", escalated: "Escalated", unsuppressed: "Notifications resumed",
};

export default function IncidentDetail() {
  const { id = "" } = useParams();
  const { user } = useAuth();
  const [d, setD] = useState<Detail | null>(null);
  const [fatal, setFatal] = useState<{ status: number; msg: string } | null>(null);
  const [error, setError] = useState("");
  const [people, setPeople] = useState<{ id: number; username: string }[]>([]);
  const [note, setNote] = useState("");
  const [resolveNote, setResolveNote] = useState("");
  const [busy, setBusy] = useState(false);

  const load = useCallback(() => api<Detail>(`/incidents/${id}`).then((x) => { setD(x); setError(""); })
    .catch((e) => setFatal({ status: e instanceof ApiError ? e.status : 0, msg: e.message })), [id]);
  usePoll(load, 15000);
  useLive("incidents", load);
  useEffect(() => { api<{ id: number; username: string }[]>("/incidents/assignees").then(setPeople).catch(() => undefined); }, []);

  async function act(path: string, body?: unknown) {
    setBusy(true);
    try { await api(`/incidents/${id}/${path}`, { method: "POST", body: body ?? {} }); await load(); return true; }
    catch (e) { setError(e instanceof Error ? e.message : "Action failed"); return false; }
    finally { setBusy(false); }
  }

  if (fatal) return (
    <div className="panel"><div className="empty-chart">
      <b>{fatal.status === 404 ? "Incident not found" : "Could not load incident"}</b>{fatal.msg}
      <Link to="/incidents" className="btn btn-ghost btn-sm" style={{ marginTop: 10 }}>Back to incidents</Link>
    </div></div>
  );
  if (!d) return <div className="text-muted">Loading…</div>;

  const i = d.incident;
  const link = subjectLink(i);
  const end = i.resolved_at ? new Date(i.resolved_at).getTime() : Date.now();
  const resolved = i.status === "resolved";
  return (
    <>
      <Link to="/incidents" className="sd-back">← All incidents</Link>
      <div className="page-header">
        <div>
          <div className="inc-head"><SevBadge s={i.severity} /><StatusBadge s={i.status} /><span className="text-muted">#{i.id}</span></div>
          <h1>{i.title}</h1>
          <p>{SOURCE_LABEL[i.source]} · {i.rule_label} · opened {fmtAgo(i.opened_at)}{link && <> · <Link to={link}>Open {SOURCE_LABEL[i.source].toLowerCase()}</Link></>}</p>
        </div>
        {!resolved && (
          <div className="inc-actions">
            {i.status === "open" && <button className="btn btn-primary" disabled={busy} onClick={() => act("ack")}>Acknowledge</button>}
            <select aria-label="Assign to" value={i.assigned_to ?? ""} disabled={busy}
                    onChange={(e) => act("assign", { user_id: e.target.value ? Number(e.target.value) : null })}>
              <option value="">Unassigned</option>
              {people.map((p) => <option key={p.id} value={p.id}>{p.username}{p.id === user?.id ? " (me)" : ""}</option>)}
            </select>
          </div>
        )}
      </div>
      {error && <div className="flash-messages"><div className="flash danger">{error}</div></div>}
      {i.suppressed && !resolved && (
        <div className="flash-messages"><div className="flash warning">Nobody was notified: {SUPPRESSED_LABEL[i.suppressed].toLowerCase()}.</div></div>
      )}

      <div className="inc-grid">
        <div className="st-col" style={{ display: "flex", flexDirection: "column", gap: 16 }}>
          <div className="panel">
            <div className="panel-head"><div className="panel-title">What happened</div></div>
            <div className="inc-detail">{i.detail || "—"}</div>
            {resolved && i.resolution && (
              <div className="flash success" style={{ marginTop: 14 }}>
                <span><b>{i.auto_resolved ? "Resolved automatically" : `Resolved by ${i.resolved_by}`}:</b> {i.resolution}</span>
              </div>
            )}
          </div>

          {!!d.related?.length && (
            <div className="panel">
              <div className="panel-head"><div><div className="panel-title">Related incidents</div>
                <div className="panel-sub">Same server, site or hospital, opened within 10 minutes. Often one cause.</div></div></div>
              <div className="info-list">
                {d.related.map((r) => (
                  <Link key={r.id} to={`/incidents/${r.id}`} className="info-item" style={{ textDecoration: "none", color: "inherit" }}>
                    <SevBadge s={r.severity} />
                    <div><b>#{r.id} {r.title}</b><span><StatusBadge s={r.status} /> · {SOURCE_LABEL[r.source] ?? r.source} · {fmtAgo(r.opened_at)}</span></div>
                  </Link>))}
              </div>
            </div>
          )}

          <div className="panel">
            <div className="panel-head"><div className="panel-title">Timeline</div></div>
            <ul className="timeline">
              {d.events.map((e, n) => (
                <li key={n} className={`k-${e.kind}`}><i />
                  <div className="tl-top"><span className="tl-kind">{KIND_LABEL[e.kind] ?? e.kind}</span>
                    {e.user && <span>by {e.user}</span>}<span className="tl-time" title={fmtDateTime(e.at)}>{fmtAgo(e.at)}</span></div>
                  {e.message && <div className="tl-msg">{e.message}</div>}
                </li>
              ))}
            </ul>
            <form onSubmit={async (e: FormEvent) => { e.preventDefault(); if (await act("note", { message: note })) setNote(""); }}
                  style={{ display: "flex", gap: 8, marginTop: 8 }}>
              <input value={note} onChange={(e) => setNote(e.target.value)} placeholder="Add a note for the team…" aria-label="Note" maxLength={4000} />
              <button type="submit" className="btn btn-ghost" disabled={busy || !note.trim()}>Add note</button>
            </form>
          </div>
        </div>

        <div style={{ display: "flex", flexDirection: "column", gap: 16 }}>
          <div className="panel">
            <div className="panel-head"><div className="panel-title">Details</div></div>
            <dl className="inc-facts">
              <dt>Opened</dt><dd>{fmtDateTime(i.opened_at)}</dd>
              <dt>Duration</dt><dd>{fmtMinutes((end - new Date(i.opened_at).getTime()) / 60000)}{resolved ? "" : " so far"}</dd>
              <dt>Last checked</dt><dd>{fmtAgo(i.last_seen_at)}</dd>
              <dt>Acknowledged</dt><dd>{i.acknowledged_at ? `${fmtAgo(i.acknowledged_at)} by ${i.acknowledged_by ?? "?"}` : "—"}</dd>
              <dt>Owner</dt><dd>{i.assignee ?? "—"}</dd>
              {i.peak_value != null && <><dt>Peak value</dt><dd>{i.peak_value}</dd></>}
              <dt>Notified</dt><dd>{i.notified_at ? fmtAgo(i.notified_at) : "—"}</dd>
              {i.escalated_at && <><dt>Escalated</dt><dd>{fmtAgo(i.escalated_at)}</dd></>}
              <dt>Key</dt><dd className="mono" style={{ fontSize: 11, fontWeight: 400 }}>{i.key}</dd>
            </dl>
          </div>

          {!resolved && (
            <form className="panel" onSubmit={async (e: FormEvent) => { e.preventDefault(); if (await act("resolve", { note: resolveNote })) setResolveNote(""); }}>
              <div className="panel-head"><div><div className="panel-title">Resolve</div>
                <div className="panel-sub">Incidents also resolve themselves when the problem clears.</div></div></div>
              <textarea rows={3} value={resolveNote} onChange={(e) => setResolveNote(e.target.value)} placeholder="What fixed it? (optional)" aria-label="Resolution note" maxLength={4000} />
              <div className="panel-actions"><button type="submit" className="btn btn-primary" disabled={busy}>Mark resolved</button></div>
            </form>
          )}

          <div className="panel">
            <div className="panel-head"><div className="panel-title">Notifications</div></div>
            {d.deliveries.length === 0 ? <div className="text-muted" style={{ fontSize: 13 }}>None sent for this incident.</div> : (
              <table>
                <tbody>{d.deliveries.map((x, n) => (
                  <tr key={n}><td style={{ padding: "8px 6px" }}>{x.success ? "✅" : "❌"}</td>
                    <td style={{ padding: "8px 6px" }}><b>{x.channel}</b><div className="inc-sub">{x.kind} · {fmtAgo(x.at)}</div>
                      {x.error && <div className="inc-sub" style={{ color: "var(--red)" }}>{x.error}</div>}</td></tr>))}</tbody>
              </table>
            )}
          </div>
        </div>
      </div>
    </>
  );
}
