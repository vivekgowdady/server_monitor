import { useCallback, useEffect, useState, type FormEvent } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { api } from "../lib/api";
import { fmtAgo, fmtDateTime } from "../lib/format";
import { SEVERITIES } from "../lib/incidents";
import { DbmonRoutingTab, MachinesTab } from "../components/AlertRouting";

const TABS = [["rules", "Rules"], ["channels", "Channels"], ["machines", "Machines"], ["dbmon", "DB Monitor"], ["maintenance", "Maintenance"], ["delivery", "Delivery"], ["history", "History"]] as const;
type Tab = (typeof TABS)[number][0];
type Flash = { kind: "success" | "danger" | "warning"; msg: string } | null;
type Notify = (f: Flash) => void;

// ── Rules ──
type Rule = { rule: string; label: string; enabled: boolean; severity: string; threshold: number | null; for_minutes: number; has_threshold: boolean; unit: string | null };

function RulesTab({ flash }: { flash: Notify }) {
  const [rules, setRules] = useState<Rule[] | null>(null);
  const load = useCallback(() => api<Rule[]>("/alerts/rules").then(setRules).catch((e) => flash({ kind: "danger", msg: e.message })), [flash]);
  useEffect(() => { load(); }, [load]);
  const set = (i: number, patch: Partial<Rule>) => setRules((r) => r && r.map((x, n) => (n === i ? { ...x, ...patch } : x)));
  async function save(r: Rule) {
    try {
      await api(`/alerts/rules/${r.rule}`, { method: "PUT", body: { enabled: r.enabled, severity: r.severity, threshold: r.threshold, for_minutes: r.for_minutes } });
      flash({ kind: "success", msg: `Rule "${r.label}" saved.` }); load();
    } catch (e) { flash({ kind: "danger", msg: e instanceof Error ? e.message : "Could not save" }); }
  }
  return (
    <div className="panel">
      <div className="panel-head"><div><div className="panel-title">Incident rules</div>
        <div className="panel-sub">What opens an incident. A metric must stay over its limit for the whole "hold for" time, and clears 5 points below it.</div></div></div>
      <div className="table-wrap">
        <table>
          <thead><tr><th>On</th><th>Rule</th><th>Severity</th><th>Threshold</th><th>Hold for</th><th /></tr></thead>
          <tbody>{rules?.map((r, i) => (
            <tr key={r.rule} className="rule-row">
              <td><label className="toggle" style={{ margin: 0 }}><input type="checkbox" checked={r.enabled} onChange={(e) => set(i, { enabled: e.target.checked })} /><span className="toggle-slider" /></label></td>
              <td><b>{r.label}</b></td>
              <td><select value={r.severity} onChange={(e) => set(i, { severity: e.target.value })} aria-label="Severity">{SEVERITIES.map((s) => <option key={s}>{s}</option>)}</select></td>
              <td>{r.has_threshold ? <><input type="number" min={1} max={120} value={r.threshold ?? ""} onChange={(e) => set(i, { threshold: Number(e.target.value) })} aria-label="Threshold" /> {r.unit}</>
                : <span className="text-muted">—</span>}</td>
              <td><input type="number" min={0} max={1440} value={r.for_minutes} onChange={(e) => set(i, { for_minutes: Number(e.target.value) })} aria-label="Minutes" /> min</td>
              <td><button className="btn btn-ghost btn-sm" onClick={() => save(r)}>Save</button></td>
            </tr>))}</tbody>
        </table>
      </div>
      <p className="field-hint" style={{ marginTop: 10 }}>Per-server alert mutes (Servers page) and DVR / DB Monitor alert switches still apply: incidents are recorded, but nobody is notified.</p>
    </div>
  );
}

// ── Channels ──
type Channel = { id: number; name: string; type: string; enabled: boolean; purpose: string; min_severity: string; notify_resolved: boolean; config: Record<string, string | string[] | number | boolean | null>; config_error: string | null };
const TYPE_LABEL: Record<string, string> = { email: "Email", telegram: "Telegram", slack: "Slack", teams: "Microsoft Teams", webhook: "Webhook",
  sms: "SMS", whatsapp: "WhatsApp", voice: "Phone call", push: "Browser push", oncall: "On-call person" };
const PHONES: [string, string, string] = ["recipients", "Phone numbers", "+919876543210, +14155550100  (with country code)"];
const TWILIO: [string, string, string][] = [["account_sid", "Twilio account SID", "AC…"], ["auth_token", "Twilio auth token", "from the Twilio console"]];
/** Fields that depend on the provider (SMS / WhatsApp); other types use FIELDS. */
function fieldsFor(type: string, provider: string): [string, string, string][] {
  if (type === "sms") return provider === "http"
    ? [["url", "Gateway URL", "https://sms.example.com/send"], ["token", "Bearer token (optional)", "sent as Authorization: Bearer …"], PHONES]
    : [...TWILIO, ["from_number", "From", "+14155550100 or a sender ID like INFRAPLS"], PHONES];
  if (type === "whatsapp") return provider === "meta"
    ? [["phone_number_id", "Phone number ID", "from Meta → WhatsApp → API setup"], ["access_token", "Access token", "permanent system-user token"],
       ["template_name", "Template name (optional)", "incident_alert"], ["template_lang", "Template language", "en"], PHONES]
    : [...TWILIO, ["from_number", "WhatsApp sender", "+14155238886"], PHONES];
  if (type === "voice") return [...TWILIO, ["from_number", "Caller number", "+14155550100 (a Twilio voice number)"], PHONES];
  return FIELDS[type] ?? [];
}
const OPTIONAL = new Set(["secret", "token", "template_name", "template_lang"]);
const FIELDS: Record<string, [string, string, string][]> = {
  email: [["recipients", "Recipients", "ops@example.com, oncall@example.com"]],
  telegram: [["bot_token", "Bot token", "123456789:AA…  (from @BotFather)"], ["chat_id", "Chat ID", "-1001234567890"]],
  slack: [["webhook_url", "Incoming webhook URL", "https://hooks.slack.com/services/…"]],
  teams: [["webhook_url", "Incoming webhook URL", "https://…webhook.office.com/…"]],
  webhook: [["url", "URL", "https://example.com/hooks/incidents"], ["secret", "Signing secret (optional)", "used for the X-InfraPulse-Signature header"]],
};
const HELP: Record<string, string> = {
  telegram: "Create a bot with @BotFather and copy its token. Add the bot to your group, send a message, then open https://api.telegram.org/bot<token>/getUpdates to find the chat ID.",
  email: "Uses the SMTP server from Settings → Email / SMTP.",
  webhook: "Receives JSON {event, incident{…}}. With a secret, the body is signed: X-InfraPulse-Signature: sha256=<HMAC>.",
  slack: "Slack → Apps → Incoming Webhooks → Add to a channel.",
  teams: "Teams channel → Connectors / Workflows → Incoming Webhook.",
  sms: "Twilio, or any HTTP SMS gateway (receives JSON {to, text}). Messages are kept short: severity, title and link. With Twilio, people can reply ACK <number> or RESOLVE <number>: set the number's incoming-message webhook to the reply address shown under the channel.",
  whatsapp: "Twilio WhatsApp or the Meta WhatsApp Cloud API. To message people who haven't written to you in 24 hours, Meta needs an approved template with one body variable {{1}}.",
  voice: "Calls each number through Twilio and reads the incident out (severity, number and title), twice. Best kept for critical incidents or escalations.",
  push: "Notifications on phones and computers where people turned them on (Profile → Notifications on this device). Works best with the app installed on the phone's home screen.",
  oncall: "Reaches whoever is on call on a schedule (Alerts → On-call) at the moment of the incident: by email, and by SMS / WhatsApp to the phone on their profile, using another channel's provider account (that channel can stay off).",
};
type Sched = { id: number; name: string };

function ChannelModal({ ch, all, onClose, onSaved }: { ch: Channel | null; all: Channel[]; onClose: () => void; onSaved: (m: string) => void }) {
  const [f, setF] = useState(() => ({
    name: ch?.name ?? "", type: ch?.type ?? "telegram", enabled: ch?.enabled ?? true, purpose: ch?.purpose ?? "primary",
    min_severity: ch?.min_severity ?? "high", notify_resolved: ch?.notify_resolved ?? true,
    config: Object.fromEntries(Object.entries(ch?.config ?? {}).map(([k, v]) => [k, Array.isArray(v) ? v.join(", ") : v == null ? "" : String(v)])) as Record<string, string>,
  }));
  const [err, setErr] = useState("");
  const [scheds, setScheds] = useState<Sched[]>([]);
  const [people, setPeople] = useState<{ id: number; username: string }[]>([]);
  useEffect(() => { if (f.type === "push") api<{ id: number; username: string }[]>("/incidents/assignees").then(setPeople).catch(() => setPeople([])); }, [f.type]);
  useEffect(() => { if (f.type === "oncall") api<{ schedules: Sched[] }>("/oncall").then((d) => setScheds(d.schedules)).catch(() => setScheds([])); }, [f.type]);
  const cfg = (k: string, v: string) => setF((x) => ({ ...x, config: { ...x.config, [k]: v } }));
  const provider = f.config.provider || (f.type === "sms" || f.type === "whatsapp" ? "twilio" : "");
  const providers = f.type === "sms" ? [["twilio", "Twilio"], ["http", "HTTP gateway"]] : f.type === "whatsapp" ? [["twilio", "Twilio"], ["meta", "Meta WhatsApp Cloud API"]] : [];
  async function submit(e: FormEvent) {
    e.preventDefault();
    try {
      await api(ch ? `/alerts/channels/${ch.id}` : "/alerts/channels", { method: ch ? "PUT" : "POST", body: f });
      onSaved(`Channel "${f.name}" saved. Use Test to check it.`);
    } catch (ex) { setErr(ex instanceof Error ? ex.message : "Could not save"); }
  }
  return (
    <div className="modal-backdrop open" onMouseDown={(e) => { if (e.target === e.currentTarget) onClose(); }}>
      <form className="modal" onSubmit={submit} style={{ width: 600 }}>
        <div className="modal-title">{ch ? `Edit ${ch.name}` : "Add notification channel"}</div>
        <div className="grid-2">
          <div className="form-group"><label htmlFor="c-name">Name</label><input id="c-name" required maxLength={120} value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} placeholder="On-call Telegram" /></div>
          <div className="form-group"><label htmlFor="c-type">Type</label>
            <select id="c-type" value={f.type} disabled={!!ch} onChange={(e) => setF({ ...f, type: e.target.value, config: e.target.value === "oncall" ? { email: "true" } : {} })}>
              {Object.entries(TYPE_LABEL).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
            </select></div>
        </div>
        {providers.length > 0 && <div className="form-group"><label htmlFor="c-provider">Provider</label>
          <select id="c-provider" value={provider} onChange={(e) => cfg("provider", e.target.value)}>
            {providers.map(([k, l]) => <option key={k} value={k}>{l}</option>)}</select></div>}
        {f.type === "oncall" && <>
          <div className="grid-2">
            <div className="form-group"><label htmlFor="c-sched">Schedule</label>
              <select id="c-sched" required value={f.config.schedule_id ?? ""} onChange={(e) => cfg("schedule_id", e.target.value)}>
                <option value="">{scheds.length ? "Choose…" : "No schedules yet (Alerts → On-call)"}</option>
                {scheds.map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}</select></div>
            <div className="form-group"><label htmlFor="c-who">Who</label>
              <select id="c-who" value={f.config.who || "primary"} onChange={(e) => cfg("who", e.target.value)}>
                <option value="primary">Primary on call</option><option value="secondary">Secondary (next in the rotation)</option></select></div>
          </div>
          <div className="grid-2">
            {(["sms", "whatsapp"] as const).map((t) => (
              <div key={t} className="form-group"><label htmlFor={`c-${t}`}>{t === "sms" ? "SMS through" : "WhatsApp through"}</label>
                <select id={`c-${t}`} value={f.config[`${t}_channel_id`] ?? ""} onChange={(e) => cfg(`${t}_channel_id`, e.target.value)}>
                  <option value="">Don't send {t === "sms" ? "SMS" : "WhatsApp"}</option>
                  {all.filter((c) => c.type === t).map((c) => <option key={c.id} value={c.id}>{c.name}{c.enabled ? "" : " (off)"}</option>)}</select></div>))}
          </div>
          <label className="toggle-wrap" style={{ margin: "0 0 14px", color: "var(--text)", fontSize: 13 }}><span className="toggle"><input type="checkbox" checked={f.config.email !== "false"} onChange={(e) => cfg("email", String(e.target.checked))} /><span className="toggle-slider" /></span>Also email them</label>
        </>}
        {f.type === "push" && (() => {
          const everyone = !f.config.user_ids || f.config.user_ids === "all";
          const chosen = new Set(everyone ? [] : f.config.user_ids.split(",").map((x) => x.trim()).filter(Boolean));
          const toggle = (id: number, on: boolean) => { const n = new Set(chosen); if (on) n.add(String(id)); else n.delete(String(id)); cfg("user_ids", [...n].join(", ")); };
          return (
            <div className="form-group"><label>Who gets them</label>
              <label className="toggle-wrap" style={{ margin: "0 0 8px", color: "var(--text)", fontSize: 13 }}><span className="toggle"><input type="checkbox" checked={everyone} onChange={(e) => cfg("user_ids", e.target.checked ? "all" : "")} /><span className="toggle-slider" /></span>Everyone who turned notifications on</label>
              {!everyone && <div style={{ display: "flex", flexWrap: "wrap", gap: "6px 16px" }}>
                {people.map((u) => <label key={u.id} style={{ display: "flex", gap: 6, alignItems: "center", fontSize: 13 }}>
                  <input type="checkbox" checked={chosen.has(String(u.id))} onChange={(e) => toggle(u.id, e.target.checked)} />{u.username}</label>)}</div>}
            </div>);
        })()}
        {fieldsFor(f.type, provider).map(([k, label, ph]) => (
          <div key={k} className="form-group"><label htmlFor={`c-${k}`}>{label}</label>
            <input id={`c-${k}`} value={f.config[k] ?? ""} placeholder={ph} autoComplete="off" className={["chat_id", "account_sid", "phone_number_id", "recipients"].includes(k) && f.type !== "email" ? "mono" : undefined}
                   required={!OPTIONAL.has(k) && !(ch && String(f.config[k] ?? "").startsWith("••••"))}
                   onChange={(e) => cfg(k, e.target.value)} /></div>
        ))}
        <div className="field-hint" style={{ marginTop: -6, marginBottom: 14 }}>{HELP[f.type]}{ch ? " Masked values (••••) are kept unless you type a new one." : ""}</div>
        <div className="grid-2">
          <div className="form-group"><label htmlFor="c-sev">Send incidents of severity</label>
            <select id="c-sev" value={f.min_severity} onChange={(e) => setF({ ...f, min_severity: e.target.value })}>
              {SEVERITIES.map((s) => <option key={s} value={s}>{s === "critical" ? "critical only" : `${s} and above`}</option>)}
            </select></div>
          <div className="form-group"><label htmlFor="c-pur">Used for</label>
            <select id="c-pur" value={f.purpose} onChange={(e) => setF({ ...f, purpose: e.target.value })}>
              <option value="primary">New, reminder and resolved notices</option>
              <option value="escalation">Escalations only (unacknowledged incidents)</option>
            </select></div>
        </div>
        <div style={{ display: "flex", gap: 24, flexWrap: "wrap" }}>
          <label className="toggle-wrap" style={{ margin: 0, color: "var(--text)", fontSize: 13 }}><span className="toggle"><input type="checkbox" checked={f.enabled} onChange={(e) => setF({ ...f, enabled: e.target.checked })} /><span className="toggle-slider" /></span>Enabled</label>
          <label className="toggle-wrap" style={{ margin: 0, color: "var(--text)", fontSize: 13 }}><span className="toggle"><input type="checkbox" checked={f.notify_resolved} onChange={(e) => setF({ ...f, notify_resolved: e.target.checked })} /><span className="toggle-slider" /></span>Also send "resolved" notices</label>
        </div>
        {err && <div className="flash danger" style={{ marginTop: 14 }}>{err}</div>}
        <div className="modal-footer">
          <button type="button" className="btn btn-ghost" onClick={onClose}>Cancel</button>
          <button type="submit" className="btn btn-primary">Save channel</button>
        </div>
      </form>
    </div>
  );
}

export function ChannelsTab({ flash }: { flash: Notify }) {
  const [list, setList] = useState<Channel[] | null>(null);
  const [modal, setModal] = useState<{ ch: Channel | null } | null>(null);
  const [results, setResults] = useState<Record<number, string>>({});
  const load = useCallback(() => api<Channel[]>("/alerts/channels").then(setList).catch((e) => flash({ kind: "danger", msg: e.message })), [flash]);
  useEffect(() => { load(); }, [load]);
  async function test(c: Channel) {
    setResults((r) => ({ ...r, [c.id]: "Sending…" }));
    try {
      const r = await api<{ ok: boolean; error: string | null }>(`/alerts/channels/${c.id}/test`, { method: "POST" });
      setResults((x) => ({ ...x, [c.id]: r.ok ? "✓ Test sent. Check it arrived." : `✕ ${r.error}` }));
    } catch (e) { setResults((x) => ({ ...x, [c.id]: `✕ ${e instanceof Error ? e.message : "failed"}` })); }
  }
  async function remove(c: Channel) {
    if (!confirm(`Delete channel "${c.name}"?`)) return;
    try { await api(`/alerts/channels/${c.id}`, { method: "DELETE" }); load(); }
    catch (e) { flash({ kind: "danger", msg: e instanceof Error ? e.message : "Could not delete" }); }
  }
  return (
    <div className="panel">
      <div className="panel-head">
        <div><div className="panel-title">Notification channels</div><div className="panel-sub">Where incident notices go. Secrets are stored encrypted and never shown again.</div></div>
        <button className="btn btn-primary btn-sm" onClick={() => setModal({ ch: null })}>+ Add channel</button>
      </div>
      {list?.map((c) => (
        <div key={c.id} className="ch-card" style={c.enabled ? undefined : { opacity: 0.6 }}>
          <span className={`ch-ico t-${c.type}`}>{TYPE_LABEL[c.type][0]}</span>
          <div className="ch-main">
            <div className="ch-name">{c.name} {!c.enabled && <span className="badge badge-warning">off</span>} {c.purpose === "escalation" && <span className="badge badge-admin">escalation</span>}</div>
            <div className="ch-sub">{TYPE_LABEL[c.type]} · {c.min_severity === "critical" ? "critical only" : `${c.min_severity}+`}{c.notify_resolved ? " · resolved notices" : ""}
              {c.config.chat_id ? ` · chat ${c.config.chat_id}` : ""}{Array.isArray(c.config.recipients) ? ` · ${c.config.recipients.join(", ")}` : ""}
              {c.config.provider ? ` · ${c.config.provider}` : ""}{c.type === "oncall" ? ` · ${c.config.who === "secondary" ? "secondary" : "primary"} on call` : ""}
              {c.type === "push" ? ` · ${c.config.user_ids === "all" ? "everyone" : `${Array.isArray(c.config.user_ids) ? c.config.user_ids.length : 0} people`}` : ""}</div>
            {c.config.provider === "twilio" && <div className="ch-sub">Replies (ACK / RESOLVE): <code>{window.location.origin}/api/hooks/twilio/{c.id}</code></div>}
            {c.config_error && <div className="ch-sub" style={{ color: "var(--red)" }}>{c.config_error}</div>}
          </div>
          {results[c.id] && <span className="ch-result" style={{ color: results[c.id].startsWith("✓") ? "var(--green)" : results[c.id].startsWith("✕") ? "var(--red)" : undefined }}>{results[c.id]}</span>}
          <div style={{ display: "flex", gap: 6 }}>
            <button className="btn btn-ghost btn-sm" onClick={() => test(c)}>Test</button>
            <button className="btn btn-ghost btn-sm" onClick={() => setModal({ ch: c })}>Edit</button>
            <button className="btn btn-danger btn-sm" onClick={() => remove(c)}>Delete</button>
          </div>
        </div>
      ))}
      {list && list.length === 0 && <div className="empty-chart" style={{ minHeight: 140 }}><b>No channels yet</b>Add Telegram, Slack, Teams, SMS, WhatsApp, a webhook, an email list or the on-call person to get incident notices.</div>}
      {modal && <ChannelModal ch={modal.ch} all={list ?? []} onClose={() => setModal(null)} onSaved={(m) => { setModal(null); flash({ kind: "success", msg: m }); load(); }} />}
    </div>
  );
}

// ── Maintenance ──
type Window = { id: number; title: string; starts_at: string; ends_at: string; scope: string; target: string; state: string };
type Targets = { servers: { id: string; name: string }[]; hospitals: { id: number; name: string }[]; watches: { id: number; name: string }[] };
const pad = (n: number) => String(n).padStart(2, "0");
const local = (d: Date) => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;

export function MaintenanceTab({ flash }: { flash: Notify }) {
  const [list, setList] = useState<Window[] | null>(null);
  const [targets, setTargets] = useState<Targets | null>(null);
  const now = new Date();
  const [f, setF] = useState({ title: "", starts_at: local(now), ends_at: local(new Date(now.getTime() + 2 * 3600e3)), scope: "all", target: "" });
  const load = useCallback(() => api<Window[]>("/alerts/maintenance").then(setList).catch((e) => flash({ kind: "danger", msg: e.message })), [flash]);
  useEffect(() => { load(); api<Targets>("/alerts/targets").then(setTargets).catch(() => undefined); }, [load]);

  async function submit(e: FormEvent) {
    e.preventDefault();
    const body: Record<string, unknown> = { title: f.title, scope: f.scope,
      starts_at: new Date(f.starts_at).toISOString(), ends_at: new Date(f.ends_at).toISOString() };
    if (f.scope === "server") body.server_table = f.target;
    if (f.scope === "hospital") body.hospital_id = Number(f.target);
    if (f.scope === "watch") body.watch_id = Number(f.target);
    try { await api("/alerts/maintenance", { method: "POST", body }); flash({ kind: "success", msg: `Maintenance "${f.title}" scheduled.` }); setF({ ...f, title: "" }); load(); }
    catch (ex) { flash({ kind: "danger", msg: ex instanceof Error ? ex.message : "Could not save" }); }
  }
  const opts = f.scope === "server" ? targets?.servers : f.scope === "hospital" ? targets?.hospitals : f.scope === "watch" ? targets?.watches : [];
  return (
    <div className="st-grid">
      <div className="st-col">
        <div className="panel">
          <div className="panel-head"><div><div className="panel-title">Maintenance windows</div><div className="panel-sub">Incidents are still recorded during planned work, but nobody is notified. If the problem outlasts the window, the notice goes out when it ends.</div></div></div>
          <div className="table-wrap">
            <table>
              <thead><tr><th>Title</th><th>Covers</th><th>When</th><th>State</th><th /></tr></thead>
              <tbody>{list?.map((w) => (
                <tr key={w.id}>
                  <td><b>{w.title}</b></td><td>{w.target}</td>
                  <td className="text-muted" style={{ fontSize: 12 }}>{fmtDateTime(w.starts_at)} →<br />{fmtDateTime(w.ends_at)}</td>
                  <td>{w.state === "active" ? <span className="badge badge-warning">Active</span> : w.state === "upcoming" ? <span className="badge badge-info">Upcoming</span> : <span className="badge">Ended</span>}</td>
                  <td style={{ whiteSpace: "nowrap" }}>
                    {w.state === "active" && <button className="btn btn-ghost btn-sm" onClick={() => api(`/alerts/maintenance/${w.id}/end`, { method: "POST" }).then(load)}>End now</button>}
                    {w.state !== "active" && <button className="btn btn-danger btn-sm" onClick={() => confirm("Delete this window?") && api(`/alerts/maintenance/${w.id}`, { method: "DELETE" }).then(load)}>Delete</button>}
                  </td>
                </tr>))}
                {list && list.length === 0 && <tr><td colSpan={5} className="text-muted">No maintenance windows.</td></tr>}</tbody>
            </table>
          </div>
        </div>
      </div>
      <div className="st-col">
        <form className="panel" onSubmit={submit}>
          <div className="panel-head"><div className="panel-title">Schedule maintenance</div></div>
          <div className="form-group"><label htmlFor="m-title">Title</label><input id="m-title" required maxLength={200} value={f.title} onChange={(e) => setF({ ...f, title: e.target.value })} placeholder="Router replacement at Vatika" /></div>
          <div className="grid-2">
            <div className="form-group"><label htmlFor="m-s">Starts</label><input id="m-s" type="datetime-local" required value={f.starts_at} onChange={(e) => setF({ ...f, starts_at: e.target.value })} /></div>
            <div className="form-group"><label htmlFor="m-e">Ends</label><input id="m-e" type="datetime-local" required value={f.ends_at} onChange={(e) => setF({ ...f, ends_at: e.target.value })} /></div>
          </div>
          <div className="form-group"><label htmlFor="m-scope">Covers</label>
            <select id="m-scope" value={f.scope} onChange={(e) => setF({ ...f, scope: e.target.value, target: "" })}>
              <option value="all">Everything</option><option value="server">One server</option><option value="hospital">One hospital (DVRs)</option><option value="watch">One database feed</option>
            </select></div>
          {f.scope !== "all" && (
            <div className="form-group"><label htmlFor="m-t">Which</label>
              <select id="m-t" required value={f.target} onChange={(e) => setF({ ...f, target: e.target.value })}>
                <option value="">Choose…</option>{opts?.map((o) => <option key={String(o.id)} value={String(o.id)}>{o.name}</option>)}
              </select></div>
          )}
          <div className="panel-actions"><button type="submit" className="btn btn-primary">Schedule</button></div>
        </form>
      </div>
    </div>
  );
}

// ── Delivery ──
type Delivery = { alerts_master_enabled: boolean; legacy_email_alerts: boolean; platform_runs_checks: boolean; checks_last_run: string | null; renotify_minutes: number; escalate_minutes: number; encryption_configured: boolean; smtp_configured: boolean; channels: number };

function DeliveryTab({ flash }: { flash: Notify }) {
  const [d, setD] = useState<Delivery | null>(null);
  useEffect(() => { api<Delivery>("/alerts/delivery").then(setD).catch((e) => flash({ kind: "danger", msg: e.message })); }, [flash]);
  async function save(e: FormEvent) {
    e.preventDefault();
    if (!d) return;
    try { setD(await api<Delivery>("/alerts/delivery", { method: "PUT", body: d })); flash({ kind: "success", msg: "Delivery settings saved." }); }
    catch (ex) { flash({ kind: "danger", msg: ex instanceof Error ? ex.message : "Could not save" }); }
  }
  if (!d) return <div className="text-muted">Loading…</div>;
  const Toggle = ({ k, label, hint }: { k: "alerts_master_enabled" | "legacy_email_alerts" | "platform_runs_checks"; label: string; hint: string }) => (
    <div className="form-group">
      <label className="toggle-wrap" style={{ margin: 0, color: "var(--text)", fontSize: 14, fontWeight: 600 }}>
        <span className="toggle"><input type="checkbox" checked={d[k]} onChange={(e) => setD({ ...d, [k]: e.target.checked })} /><span className="toggle-slider" /></span>{label}</label>
      <div className="field-hint">{hint}</div>
    </div>
  );
  return (
    <div className="st-grid">
      <form className="panel" onSubmit={save}>
        <div className="panel-head"><div className="panel-title">Delivery</div></div>
        <Toggle k="alerts_master_enabled" label="All alerts (master switch)" hint="Off = nothing is sent anywhere, by either app. Incidents are still recorded." />
        <Toggle k="legacy_email_alerts" label="Old built-in email alerts" hint="The current app's own alert emails. Turn this off once your channels here are set up, so people don't get every alert twice." />
        <Toggle k="platform_runs_checks" label="Run checks in this app" hint="Server online / offline, DVR pings, DB Monitor and data clean-up move here from the old checker, which then stops checking and stops its emails. Set up channels first: notices then come only from incidents." />
        <div className="grid-2">
          <div className="form-group"><label htmlFor="d-re">Reminder every (minutes)</label>
            <input id="d-re" type="number" min={0} max={1440} value={d.renotify_minutes} onChange={(e) => setD({ ...d, renotify_minutes: Number(e.target.value) })} />
            <div className="field-hint">Repeat critical/high notices until acknowledged. 0 = never.</div></div>
          <div className="form-group"><label htmlFor="d-es">Escalate after (minutes)</label>
            <input id="d-es" type="number" min={0} max={1440} value={d.escalate_minutes} onChange={(e) => setD({ ...d, escalate_minutes: Number(e.target.value) })} />
            <div className="field-hint">Send to escalation channels if nobody acknowledges. 0 = off.</div></div>
        </div>
        <div className="panel-actions"><button type="submit" className="btn btn-primary">Save delivery settings</button></div>
      </form>
      <div className="panel">
        <div className="panel-head"><div className="panel-title">Readiness</div></div>
        <div className="info-list">
          <div className="info-item"><span className="dotx" style={{ background: d.encryption_configured ? "var(--g-mint)" : "var(--g-sunset)" }}>{d.encryption_configured ? "✓" : "!"}</span>
            <div><b>Encryption key</b><span>{d.encryption_configured ? "Channel secrets can be stored." : "Set SETTINGS_ENCRYPTION_KEY in .env before adding channels."}</span></div></div>
          <div className="info-item"><span className="dotx" style={{ background: d.channels ? "var(--g-mint)" : "var(--g-sunset)" }}>{d.channels}</span>
            <div><b>Active channels</b><span>{d.channels ? "Incident notices will be delivered." : "Add a channel, otherwise incidents are only shown in the app."}</span></div></div>
          <div className="info-item"><span className="dotx" style={{ background: !d.platform_runs_checks ? "var(--g-ocean)" : d.checks_last_run ? "var(--g-mint)" : "var(--g-sunset)" }}>{d.platform_runs_checks ? (d.checks_last_run ? "✓" : "!") : "–"}</span>
            <div><b>Checks</b><span>{!d.platform_runs_checks ? "Run by the old checker." : d.checks_last_run ? <>Run here. Last cycle {fmtAgo(d.checks_last_run)}.</> : "Switched on; waiting for the first cycle."}</span></div></div>
          <div className="info-item"><span className="dotx" style={{ background: d.smtp_configured ? "var(--g-mint)" : "var(--g-sunset)" }}>{d.smtp_configured ? "✓" : "!"}</span>
            <div><b>SMTP</b><span>{d.smtp_configured ? "Email channels can send." : <>Needed only for email channels: <Link to="/settings#email">Settings → Email</Link>.</>}</span></div></div>
        </div>
      </div>
    </div>
  );
}

// ── History ──
type History = { deliveries: { at: string; channel: string; kind: string; incident_id: number | null; success: boolean; error: string | null }[];
  legacy: { sent_at: string | null; alert_type: string; source: string; machine_key: string; subject: string; success: boolean }[] };

function HistoryTab({ flash }: { flash: Notify }) {
  const [h, setH] = useState<History | null>(null);
  useEffect(() => { api<History>("/alerts/history").then(setH).catch((e) => flash({ kind: "danger", msg: e.message })); }, [flash]);
  return (
    <div className="sd-grid">
      <div className="panel">
        <div className="panel-head"><div><div className="panel-title">Incident notifications</div><div className="panel-sub">Last 100 deliveries from this platform</div></div></div>
        <div className="table-wrap"><table>
          <thead><tr><th /><th>Channel</th><th>Kind</th><th>Incident</th><th>When</th></tr></thead>
          <tbody>{h?.deliveries.map((d, i) => (
            <tr key={i}><td>{d.success ? "✅" : "❌"}</td><td><b>{d.channel}</b>{d.error && <div className="inc-sub" style={{ color: "var(--red)" }}>{d.error}</div>}</td>
              <td>{d.kind}</td><td>{d.incident_id ? <Link to={`/incidents/${d.incident_id}`}>#{d.incident_id}</Link> : "—"}</td><td className="text-muted" title={fmtDateTime(d.at)}>{fmtAgo(d.at)}</td></tr>))}
            {h && h.deliveries.length === 0 && <tr><td colSpan={5} className="text-muted">Nothing sent yet.</td></tr>}</tbody>
        </table></div>
      </div>
      <div className="panel">
        <div className="panel-head"><div><div className="panel-title">Old email alerts</div><div className="panel-sub">Last 100 sent by the current app's checker</div></div></div>
        <div className="table-wrap"><table>
          <thead><tr><th /><th>Subject</th><th>When</th></tr></thead>
          <tbody>{h?.legacy.map((d, i) => (
            <tr key={i}><td>{d.success ? "✅" : "❌"}</td><td>{d.subject}<div className="inc-sub">{d.source} · {d.machine_key}</div></td><td className="text-muted" title={fmtDateTime(d.sent_at)}>{d.sent_at ? fmtAgo(d.sent_at) : "—"}</td></tr>))}
            {h && h.legacy.length === 0 && <tr><td colSpan={3} className="text-muted">None.</td></tr>}</tbody>
        </table></div>
      </div>
    </div>
  );
}

export default function Alerts() {
  const { tab: raw = "rules" } = useParams();
  const navigate = useNavigate();
  const tab: Tab = TABS.some(([k]) => k === raw) ? (raw as Tab) : "rules";
  const [flash, setFlash] = useState<Flash>(null);
  const notifyCb = useCallback((f: Flash) => setFlash(f), []);
  return (
    <>
      <div className="page-header"><div><h1>Alerts</h1><p>Incident rules, notification channels, who gets alert emails, maintenance windows and delivery</p></div></div>
      <div className="tabs">
        {TABS.map(([k, l]) => <button key={k} className={`tab-btn${tab === k ? " active" : ""}`} onClick={() => { setFlash(null); navigate(`/alerts/${k}`); }}>{l}</button>)}
      </div>
      {flash && <div className="flash-messages"><div className={`flash ${flash.kind}`}>{flash.msg}</div></div>}
      {tab === "rules" && <RulesTab flash={notifyCb} />}
      {tab === "channels" && <ChannelsTab flash={notifyCb} />}
      {tab === "machines" && <MachinesTab flash={notifyCb} />}
      {tab === "dbmon" && <DbmonRoutingTab flash={notifyCb} />}
      {tab === "maintenance" && <MaintenanceTab flash={notifyCb} />}
      {tab === "delivery" && <DeliveryTab flash={notifyCb} />}
      {tab === "history" && <HistoryTab flash={notifyCb} />}
    </>
  );
}
