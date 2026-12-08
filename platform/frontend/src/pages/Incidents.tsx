import { useCallback, useEffect, useMemo, useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import Icon from "../components/Icon";
import NewTicket from "../components/NewTicket";
import { Donut, FlowChart, PRIORITY_COLOR, SLA_LABEL, STATUS_COLOR, useTicketStats } from "../components/TicketCharts";
import { api } from "../lib/api";
import { useAuth } from "../lib/auth";
import { usePoll } from "../lib/poll";
import { useLive } from "../lib/live";
import { fmtAgo, fmtDateTime } from "../lib/format";
import {
  fmtMinutes, PRIORITIES, SEVERITIES, slaNow, slaText, SOURCE_LABEL, STATUSES, SUPPRESSED_LABEL, TYPES,
  type Incident, type Summary, type TicketMeta,
} from "../lib/incidents";

const PAGE = 50;
const FILTER_KEYS = ["status", "type", "severity", "source", "category", "assignee", "team", "tag", "sla", "q", "sort"] as const;
type Filters = Record<(typeof FILTER_KEYS)[number], string>;
const DEFAULTS: Filters = { status: "active", type: "", severity: "", source: "", category: "", assignee: "", team: "", tag: "", sla: "", q: "", sort: "priority" };
const OLD_STATUS: Record<string, string> = { open: "New", acknowledged: "Acknowledged", resolved: "Resolved" };
const NEW_STATUS: Record<string, string> = Object.fromEntries(STATUSES.map((s) => [s.key, s.label]));

export function SevBadge({ s }: { s: string }) {
  return <span className={`sev sev-${s}`}>{s}</span>;
}
/** Engine status (open / acknowledged / resolved) or a ticket status (new, in_progress, pending…). */
export function StatusBadge({ s }: { s: string }) {
  return <span className={`ist ist-${s}`}>{NEW_STATUS[s] && !OLD_STATUS[s] ? NEW_STATUS[s] : OLD_STATUS[s] ?? NEW_STATUS[s] ?? s}</span>;
}
export function TypeBadge({ t, label }: { t: string; label?: string }) {
  return <span className={`ttype ttype-${t}`}>{label ?? TYPES.find((x) => x.key === t)?.label ?? t}</span>;
}
export function SlaBadge({ i }: { i: Incident }) {
  if (i.status === "resolved") {
    const c = i.sla.resolve ?? i.sla.response;
    return c ? <span className={`sla sla-${i.sla.breached.length ? "breached" : "met"}`}>{i.sla.breached.length ? "missed" : "met"}</span>
      : <span className="text-muted">—</span>;
  }
  const c = slaNow(i.sla);
  if (!c) return <span className="text-muted">—</span>;
  const state = i.sla.breached.length && c.state !== "paused" ? "breached" : c.state;
  return <span className={`sla sla-${state}`} title={`Due ${fmtDateTime(c.due)}`}>{state === "breached" ? "⚠ " : ""}{slaText(c)}</span>;
}

export default function Incidents() {
  const navigate = useNavigate();
  const { user } = useAuth();
  const [params, setParams] = useSearchParams();
  const filters: Filters = useMemo(() => {
    const f = { ...DEFAULTS };
    for (const k of FILTER_KEYS) { const v = params.get(k); if (v != null) f[k] = v; }
    return f;
  }, [params]);
  const setFilter = (k: keyof Filters, v: string) => {
    const next = new URLSearchParams(params);
    if (v === DEFAULTS[k]) next.delete(k); else next.set(k, v);
    setParams(next, { replace: true });
  };
  const [qDraft, setQDraft] = useState(filters.q);
  useEffect(() => { const t = setTimeout(() => { if (qDraft !== filters.q) setFilter("q", qDraft); }, 350); return () => clearTimeout(t); },
    [qDraft]); // eslint-disable-line react-hooks/exhaustive-deps
  const [offset, setOffset] = useState(0);
  const [data, setData] = useState<{ total: number; items: Incident[] } | null>(null);
  const [sum, setSum] = useState<Summary | null>(null);
  const [meta, setMeta] = useState<TicketMeta | null>(null);
  const [people, setPeople] = useState<{ id: number; username: string }[]>([]);
  const [error, setError] = useState("");
  const [msg, setMsg] = useState("");
  const [creating, setCreating] = useState(false);
  const [picked, setPicked] = useState<Set<number>>(new Set());
  const [bulk, setBulk] = useState({ action: "assign", value: "" });

  const loadMeta = useCallback(() => api<TicketMeta>("/tickets/meta").then(setMeta).catch(() => undefined), []);
  useEffect(() => {
    loadMeta();
    api<{ id: number; username: string }[]>("/incidents/assignees").then(setPeople).catch(() => undefined);
  }, [loadMeta]);
  const load = useCallback(() => {
    const p = new URLSearchParams({ limit: String(PAGE), offset: String(offset) });
    for (const k of FILTER_KEYS) if (filters[k]) p.set(k, filters[k]);
    Promise.all([api<{ total: number; items: Incident[] }>(`/incidents?${p}`), api<Summary>("/incidents/summary")])
      .then(([d, s]) => { setData(d); setSum(s); setError(""); })
      .catch((e) => setError(e.message));
  }, [filters, offset]);
  usePoll(load, 15000);
  useLive("incidents", load);
  useEffect(() => { setOffset(0); setPicked(new Set()); }, [filters]);

  const canAct = !!user && user.can_act !== false;
  const toggle = (id: number) => setPicked((p) => { const n = new Set(p); if (n.has(id)) n.delete(id); else n.add(id); return n; });
  const allOnPage = !!data?.items.length && data.items.every((i) => picked.has(i.id));

  async function runBulk() {
    setError(""); setMsg("");
    try {
      const r = await api<{ done: number; skipped: string[] }>("/incidents/bulk", { method: "POST",
        body: { ids: [...picked], action: bulk.action, value: bulk.value === "" ? null : bulk.value } });
      setMsg(`${r.done} ticket${r.done === 1 ? "" : "s"} updated.${r.skipped.length ? ` Skipped: ${r.skipped.join("; ")}` : ""}`);
      setPicked(new Set());
      load();
    } catch (e) { setError(e instanceof Error ? e.message : "Bulk action failed"); }
  }

  async function saveView() {
    const name = window.prompt("Name this view (it keeps the current filters):");
    if (!name?.trim()) return;
    const shared = !!meta?.can_manage && window.confirm("Share this view with everyone? (Cancel = only you)");
    try {
      await api("/tickets/views", { method: "POST", body: { name: name.trim(), filters, shared } });
      loadMeta(); setMsg(`View '${name.trim()}' saved.`);
    } catch (e) { setError(e instanceof Error ? e.message : "Could not save the view"); }
  }
  function openView(id: string) {
    const v = meta?.views.find((x) => String(x.id) === id);
    if (!v) return;
    const next = new URLSearchParams();
    for (const [k, val] of Object.entries(v.filters)) if (val) next.set(k, val);
    setQDraft(v.filters.q ?? "");
    setParams(next, { replace: true });
  }
  const activeView = meta?.views.find((v) => FILTER_KEYS.every((k) => (v.filters[k] ?? DEFAULTS[k]) === filters[k]));

  const active = (sum?.open ?? 0) + (sum?.acknowledged ?? 0);
  const [showCharts, setShowCharts] = useState(() => localStorage.getItem("inc.charts") !== "0");
  const toggleCharts = () => setShowCharts((v) => { localStorage.setItem("inc.charts", v ? "0" : "1"); return !v; });
  const st = useTicketStats(14, filters.type ? `type=${filters.type}` : "");
  const cats = [...new Set((meta?.categories ?? []).map((c) => c.name))];
  return (
    <>
      <div className="page-header">
        <div><h1>Incidents &amp; tickets</h1><p>Problems detected by monitoring, and requests, problems, changes and tasks raised by the team. Refreshes every 15 seconds.</p></div>
        <div className="inc-actions">
          <Link to="/incidents/reports" className="btn btn-ghost">Reports</Link>
          {meta?.can_manage && <Link to="/incidents/settings" className="btn btn-ghost">Settings</Link>}
          {canAct && <button type="button" className="btn btn-primary" onClick={() => setCreating(true)}>+ New ticket</button>}
        </div>
      </div>
      {error && <div className="flash-messages"><div className="flash danger">{error}</div></div>}
      {msg && <div className="flash-messages"><div className="flash success">{msg}</div></div>}

      <div className="kpi-grid">
        <button type="button" className={`kpi ${sum?.open ? "k-red" : "k-mint"}`} style={{ textAlign: "left", cursor: "pointer" }} onClick={() => setFilter("status", "new")}>
          <div className="kpi-top"><span className="kpi-label">New</span><span className="kpi-icon"><Icon name="incident" /></span></div>
          <div className="kpi-value">{sum?.open ?? "–"}</div><div className="kpi-sub">not picked up yet</div></button>
        <button type="button" className="kpi k-sunset" style={{ textAlign: "left", cursor: "pointer" }} onClick={() => setFilter("status", "working")}>
          <div className="kpi-top"><span className="kpi-label">Being worked on</span><span className="kpi-icon"><Icon name="user" /></span></div>
          <div className="kpi-value">{sum ? (sum.by_status?.open ?? 0) + (sum.by_status?.in_progress ?? 0) : "–"}</div>
          <div className="kpi-sub">{sum?.by_status ? `${(sum.by_status.pending ?? 0) + (sum.by_status.on_hold ?? 0)} pending / on hold` : ""}</div></button>
        <button type="button" className={`kpi ${sum?.sla_breached ? "k-red" : "k-mint"}`} style={{ textAlign: "left", cursor: "pointer" }} onClick={() => setFilter("sla", "breached")}>
          <div className="kpi-top"><span className="kpi-label">SLA breached</span><span className="kpi-icon"><Icon name="bell" /></span></div>
          <div className="kpi-value">{sum?.sla_breached ?? "–"}</div><div className="kpi-sub">{sum?.sla_due_soon ?? 0} due within an hour</div></button>
        <button type="button" className="kpi k-ocean" style={{ textAlign: "left", cursor: "pointer" }} onClick={() => setFilter("assignee", "me")}>
          <div className="kpi-top"><span className="kpi-label">Mine</span><span className="kpi-icon"><Icon name="user" /></span></div>
          <div className="kpi-value">{sum?.mine ?? "–"}</div><div className="kpi-sub">{sum?.unassigned ?? 0} of {active} active unassigned</div></button>
        <div className="kpi k-mint"><div className="kpi-top"><span className="kpi-label">Resolved (24h)</span><span className="kpi-icon"><Icon name="home" /></span></div>
          <div className="kpi-value">{sum?.resolved_24h ?? "–"}</div><div className="kpi-sub">{sum?.opened_30d ?? 0} opened in 30 days</div></div>
        <div className="kpi k-violet"><div className="kpi-top"><span className="kpi-label">MTTA / MTTR</span><span className="kpi-icon"><Icon name="reports" /></span></div>
          <div className="kpi-value" style={{ fontSize: "1.4em" }}>{fmtMinutes(sum?.mtta_minutes)} / {fmtMinutes(sum?.mttr_minutes)}</div>
          <div className="kpi-sub">to respond / resolve, 30d</div></div>
      </div>

      <div className="tc-toggle">
        <button type="button" className="btn btn-ghost btn-sm" onClick={toggleCharts} aria-expanded={showCharts}>{showCharts ? "Hide charts" : "Show charts"}</button>
      </div>
      {showCharts && st && (
        <div className="tc-strip">
          <div className="panel">
            <div className="panel-head"><div><div className="panel-title">Last 14 days</div>
              <div className="panel-sub">Opened per day by type, resolved, and how many were open each day{filters.type ? ` · ${TYPES.find((t) => t.key === filters.type)?.label}` : ""}</div></div></div>
            <FlowChart st={st} height={210} />
          </div>
          <div className="panel">
            <div className="panel-head"><div><div className="panel-title">Open by status</div><div className="panel-sub">Click to filter the list</div></div></div>
            <Donut data={st.active.by_status} colors={STATUS_COLOR} sub="open"
                   onPick={(k) => setFilter("status", k === "open" || k === "in_progress" ? "working" : k)} />
          </div>
          <div className="panel">
            <div className="panel-head"><div><div className="panel-title">Open by priority</div><div className="panel-sub">SLA: {Object.entries(st.active.by_sla).filter(([, v]) => v).map(([k, v]) => `${v} ${SLA_LABEL[k]?.toLowerCase()}`).join(" · ") || "none"}</div></div></div>
            <Donut data={st.active.by_priority} colors={PRIORITY_COLOR} sub="open" onPick={(k) => setFilter("severity", k)} />
          </div>
        </div>
      )}

      <div className="panel">
        <div className="filter-chips" style={{ marginBottom: 10 }} role="tablist" aria-label="Ticket type">
          <button type="button" className={`fchip${!filters.type ? " active" : ""}`} onClick={() => setFilter("type", "")}>All types</button>
          {TYPES.map((t) => (
            <button key={t.key} type="button" title={t.hint} className={`fchip${filters.type === t.key ? " active" : ""}`} onClick={() => setFilter("type", t.key)}>
              {t.label}{sum?.by_type?.[t.key] ? ` · ${sum.by_type[t.key]}` : ""}</button>))}
        </div>
        <div className="inc-tools">
          <div className="filter-chips">
            {([["active", "Active"], ["new", "New"], ["working", "Open / in progress"], ["pending", "Pending"], ["on_hold", "On hold"],
               ["resolved", "Resolved"], ["closed", "Closed"], ["all", "All"]] as [string, string][]).map(([k, l]) => (
              <button key={k} type="button" className={`fchip${filters.status === k ? " active" : ""}`} onClick={() => setFilter("status", k)}>{l}</button>
            ))}
          </div>
          <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
            {!!meta?.views.length && (
              <select value={activeView ? String(activeView.id) : ""} onChange={(e) => openView(e.target.value)} aria-label="Saved views">
                <option value="">Saved views…</option>
                {meta.views.map((v) => <option key={v.id} value={v.id}>{v.name}{v.shared ? " (shared)" : ""}</option>)}
              </select>)}
            <button type="button" className="btn btn-ghost btn-sm" onClick={saveView} title="Save these filters as a view">Save view</button>
            <input type="search" value={qDraft} onChange={(e) => setQDraft(e.target.value)} placeholder="Search, or #123…" aria-label="Search tickets" />
          </div>
        </div>
        <div className="inc-tools">
          <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
            <select value={filters.severity} onChange={(e) => setFilter("severity", e.target.value)} aria-label="Priority">
              <option value="">All priorities</option>{SEVERITIES.map((s) => <option key={s} value={s}>{s}</option>)}
            </select>
            <select value={filters.assignee} onChange={(e) => setFilter("assignee", e.target.value)} aria-label="Owner">
              <option value="">Anyone</option><option value="me">Assigned to me</option><option value="none">Unassigned</option>
              {people.map((p) => <option key={p.id} value={String(p.id)}>{p.username}</option>)}
            </select>
            {!!meta?.teams?.length && (
              <select value={filters.team} onChange={(e) => setFilter("team", e.target.value)} aria-label="Team">
                <option value="">Any team</option><option value="mine">My teams</option><option value="none">No team</option>
                {meta.teams.map((t) => <option key={t.id} value={String(t.id)}>{t.name}</option>)}
              </select>)}
            <select value={filters.source} onChange={(e) => setFilter("source", e.target.value)} aria-label="Raised by">
              <option value="">Raised by anyone</option><option value="people">Raised by people</option><option value="monitoring">Raised by monitoring</option>
              <option value="server">Servers</option><option value="dvr">DVRs</option><option value="dbmon">DB feeds</option><option value="check">Endpoint checks</option>
              <option value="network">Network devices</option><option value="cloud">Cloud</option><option value="backup">Backups</option><option value="database">Databases</option>
            </select>
            {!!cats.length && (
              <select value={filters.category} onChange={(e) => setFilter("category", e.target.value)} aria-label="Category">
                <option value="">All categories</option>{cats.map((c) => <option key={c} value={c}>{c}</option>)}
              </select>)}
            <select value={filters.sla} onChange={(e) => setFilter("sla", e.target.value)} aria-label="SLA">
              <option value="">Any SLA</option><option value="breached">SLA breached</option><option value="due_soon">Due within an hour</option>
            </select>
            {filters.tag && <button type="button" className="fchip active" onClick={() => setFilter("tag", "")} title="Remove tag filter">#{filters.tag} ✕</button>}
          </div>
          <select value={filters.sort} onChange={(e) => setFilter("sort", e.target.value)} aria-label="Sort">
            <option value="priority">Sort: priority</option><option value="due">Sort: due first</option>
            <option value="newest">Sort: newest</option><option value="oldest">Sort: oldest</option><option value="updated">Sort: last activity</option>
          </select>
        </div>

        {canAct && picked.size > 0 && (
          <div className="bulk-bar">
            <b>{picked.size} selected</b>
            <select value={bulk.action} onChange={(e) => setBulk({ action: e.target.value, value: "" })} aria-label="Bulk action">
              <option value="assign">Assign to</option>{!!meta?.teams?.length && <option value="team">Move to team</option>}<option value="status">Set status</option><option value="priority">Set priority</option>
              <option value="type">Set type</option><option value="category">Set category</option><option value="add_tag">Add tag</option><option value="merge">Merge into ticket #</option>
            </select>
            {bulk.action === "assign" && (
              <select value={bulk.value} onChange={(e) => setBulk({ ...bulk, value: e.target.value })} aria-label="Assignee">
                <option value="">Unassigned</option>{people.map((p) => <option key={p.id} value={p.id}>{p.username}</option>)}
              </select>)}
            {bulk.action === "team" && (
              <select value={bulk.value} onChange={(e) => setBulk({ ...bulk, value: e.target.value })} aria-label="Team">
                <option value="">No team</option>{meta?.teams?.map((t) => <option key={t.id} value={t.id}>{t.name}</option>)}
              </select>)}
            {bulk.action === "status" && (
              <select value={bulk.value} onChange={(e) => setBulk({ ...bulk, value: e.target.value })} aria-label="Status">
                <option value="">Pick…</option>{STATUSES.filter((s) => s.key !== "new").map((s) => <option key={s.key} value={s.key}>{s.label}</option>)}
              </select>)}
            {bulk.action === "priority" && (
              <select value={bulk.value} onChange={(e) => setBulk({ ...bulk, value: e.target.value })} aria-label="Priority">
                <option value="">Pick…</option>{PRIORITIES.map((p) => <option key={p} value={p}>{p}</option>)}
              </select>)}
            {bulk.action === "type" && (
              <select value={bulk.value} onChange={(e) => setBulk({ ...bulk, value: e.target.value })} aria-label="Type">
                <option value="">Pick…</option>{TYPES.map((t) => <option key={t.key} value={t.key}>{t.label}</option>)}
              </select>)}
            {(bulk.action === "category" || bulk.action === "add_tag" || bulk.action === "merge") && (
              <input value={bulk.value} onChange={(e) => setBulk({ ...bulk, value: e.target.value.replace(bulk.action === "merge" ? /\D/g : /$^/, "") })}
                     placeholder={bulk.action === "merge" ? "Ticket number" : bulk.action === "add_tag" ? "tag" : "Category"}
                     list={bulk.action === "category" ? "bulk-cats" : undefined} aria-label="Value" />)}
            <datalist id="bulk-cats">{cats.map((c) => <option key={c} value={c} />)}</datalist>
            <button type="button" className="btn btn-primary btn-sm" onClick={runBulk}
                    disabled={(bulk.action !== "assign" && bulk.action !== "team" && bulk.action !== "category" && !bulk.value)}>Apply</button>
            <button type="button" className="btn btn-ghost btn-sm" onClick={() => setPicked(new Set())}>Clear</button>
          </div>
        )}

        <div className="table-wrap">
          <table>
            <thead><tr>
              {canAct && <th className="inc-check"><input type="checkbox" aria-label="Select all on this page" checked={allOnPage}
                onChange={() => setPicked(allOnPage ? new Set() : new Set(data?.items.map((i) => i.id)))} /></th>}
              <th>Priority</th><th>Ticket</th><th>Status</th><th className="hide-mobile">SLA</th><th className="hide-mobile">Owner</th>
              <th className="hide-mobile">Opened</th><th className="hide-mobile">Age</th></tr></thead>
            <tbody>
              {data?.items.map((i) => {
                const end = i.resolved_at ? new Date(i.resolved_at).getTime() : Date.now();
                return (
                  <tr key={i.id} className={`inc-row sev-row-${i.severity}`} onClick={() => navigate(`/incidents/${i.id}`)}
                      tabIndex={0} onKeyDown={(e) => { if (e.key === "Enter") navigate(`/incidents/${i.id}`); }}>
                    {canAct && <td className="inc-check" onClick={(e) => e.stopPropagation()}>
                      <input type="checkbox" aria-label={`Select #${i.id}`} checked={picked.has(i.id)} onChange={() => toggle(i.id)} /></td>}
                    <td><SevBadge s={i.severity} /></td>
                    <td>
                      <div className="inc-title">{i.title}</div>
                      <div className="inc-sub" style={{ display: "flex", gap: 6, flexWrap: "wrap", alignItems: "center" }}>
                        <span>#{i.id}</span><TypeBadge t={i.ticket_type} label={i.type_label} />
                        <span>{i.manual ? (i.requester_name || i.requester_email || `by ${i.created_by ?? "?"}`) : `${SOURCE_LABEL[i.source]} · ${i.rule_label}`}</span>
                        {i.category && <span>· {i.category}</span>}
                        {i.tags.map((t) => <button key={t} type="button" className="tag-chip" style={{ border: 0, cursor: "pointer" }}
                          onClick={(e) => { e.stopPropagation(); setFilter("tag", t); }}>#{t}</button>)}
                        {i.group_id != null && i.group_id !== i.id && <span>· related to #{i.group_id}</span>}
                        {i.suppressed && <span className="muted-note" title={SUPPRESSED_LABEL[i.suppressed]}>🔕 {SUPPRESSED_LABEL[i.suppressed]}</span>}
                        {i.ticket_type === "change" && i.approval === "pending" && <span className="sla sla-due_soon">awaiting approval</span>}
                      </div>
                    </td>
                    <td><StatusBadge s={i.ticket_status} />{i.status === "resolved" && i.auto_resolved && <div className="inc-sub">auto</div>}</td>
                    <td className="hide-mobile"><SlaBadge i={i} /></td>
                    <td className="hide-mobile">{i.assignee ?? <span className="text-muted">—</span>}{i.team && <div className="inc-sub">{i.team}</div>}</td>
                    <td className="hide-mobile text-muted" title={fmtDateTime(i.opened_at)}>{fmtAgo(i.opened_at)}</td>
                    <td className="hide-mobile mono">{fmtMinutes((end - new Date(i.opened_at).getTime()) / 60000)}</td>
                  </tr>
                );
              })}
              {data && data.items.length === 0 && (
                <tr><td colSpan={8} className="empty-row" style={{ textAlign: "center", padding: 40, color: "var(--text-muted)" }}>
                  {filters.status === "active" && !filters.type && !filters.q ? "Nothing active. Everything looks healthy." : "No tickets match these filters."}</td></tr>
              )}
              {!data && <tr><td colSpan={8} className="text-muted">Loading…</td></tr>}
            </tbody>
          </table>
        </div>
        {data && data.total > PAGE && (
          <div className="pager">
            <span>{offset + 1}–{Math.min(offset + PAGE, data.total)} of {data.total}</span>
            <button className="btn btn-ghost btn-sm" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - PAGE))}>Previous</button>
            <button className="btn btn-ghost btn-sm" disabled={offset + PAGE >= data.total} onClick={() => setOffset(offset + PAGE)}>Next</button>
          </div>
        )}
      </div>
      {creating && <NewTicket meta={meta} people={people} onClose={() => setCreating(false)}
                              initialType={(filters.type || "service_request") as never}
                              onCreated={(t) => { setCreating(false); navigate(`/incidents/${t.id}`); }} />}
    </>
  );
}
