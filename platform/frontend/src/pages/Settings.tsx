import { useCallback, useEffect, useState, type FormEvent } from "react";
import { Link, useLocation, useNavigate } from "react-router-dom";
import Icon from "../components/Icon";
import { KeyField } from "../components/Keys";
import { api } from "../lib/api";
import SignInSettings from "../components/SignInSettings";
import SecurityPolicies from "../components/SecurityPolicies";
import AppearanceSettings from "../components/AppearanceSettings";
import AgentsPage from "./Agents";
import { ChannelsTab, MaintenanceTab } from "./Alerts";

type Recipient = { id: number; email: string; label: string };
type SettingsOut = {
  general: { app_name: string; home_refresh_secs: number };
  retention: { data_retention_days: number; last_purge_at: string | null; last_purge_rows: number; last_purge_errors: number };
  email: { smtp_host: string; smtp_port: number; alert_from_email: string; smtp_username: string; smtp_password_set: boolean; encryption_configured: boolean };
  alerts_master_enabled: boolean;
  recipients: Recipient[];
  agent_api_key: string;
  agent_access_key: string;
};

const TABS = [["general", "General"], ["appearance", "Appearance"], ["signin", "Sign-in"], ["security", "Security"], ["data", "Data retention"], ["email", "Email / SMTP"],
  ["recipients", "Alert recipients"], ["channels", "Notification channels"], ["maintenance", "Maintenance windows"],
  ["agentkey", "Agent keys"], ["agents", "Install agents"]] as const;
type Tab = (typeof TABS)[number][0];
type Flash = { kind: "success" | "danger" | "warning"; msg: string } | null;

function useSave(reload: () => void, setFlash: (f: Flash) => void) {
  const [busy, setBusy] = useState(false);
  const run = useCallback(async (fn: () => Promise<unknown>, ok: string, kind: "success" | "warning" = "success") => {
    setBusy(true);
    try { await fn(); setFlash({ kind, msg: ok }); reload(); }
    catch (e) { setFlash({ kind: "danger", msg: e instanceof Error ? e.message : "Could not save" }); }
    finally { setBusy(false); }
  }, [reload, setFlash]);
  return [busy, run] as const;
}

function GeneralTab({ s, run, busy }: { s: SettingsOut; run: ReturnType<typeof useSave>[1]; busy: boolean }) {
  const [name, setName] = useState(s.general.app_name);
  const [refresh, setRefresh] = useState(s.general.home_refresh_secs);
  const on = s.alerts_master_enabled;
  return (
    <div className="st-grid">
      <div className="st-col">
        <div className={`panel${on ? "" : " danger-on"}`}>
          <div className="master">
            <span className="master-icon" style={{ background: on ? "var(--g-mint)" : "linear-gradient(135deg,#ff8a8a,#e5484d)" }}><Icon name="bell" /></span>
            <div className="master-text">
              <b>Alerts master switch</b>
              <span>Turns every alert email in the app on or off: system, machine and DB Monitor alerts alike. When off, nothing is sent regardless of any other setting.</span>
            </div>
            <button className={`btn ${on ? "btn-danger" : "btn-primary"}`} disabled={busy}
                    onClick={() => (!on || confirm("Turn off ALL alert emails app-wide?")) &&
                      run(() => api("/settings/alerts-master", { method: "PUT", body: { enabled: !on } }),
                          on ? "All alerts are now DISABLED app-wide." : "Alerts are back ON app-wide.", on ? "warning" : "success")}>
              {on ? "Turn all alerts off" : "Turn alerts back on"}
            </button>
          </div>
        </div>
        <form className="panel" onSubmit={(e: FormEvent) => { e.preventDefault();
          run(() => api("/settings/general", { method: "PUT", body: { app_name: name, home_refresh_secs: refresh } }), "General settings saved."); }}>
          <div className="panel-head"><div><div className="panel-title">General</div><div className="panel-sub">Naming and refresh behaviour</div></div></div>
          <div className="form-group">
            <label htmlFor="st-name">App name</label>
            <input id="st-name" required maxLength={80} value={name} onChange={(e) => setName(e.target.value)} />
            <div className="field-hint">Shown in the browser title bar.</div>
          </div>
          <div className="form-group">
            <label htmlFor="st-refresh">Home page refresh interval (seconds)</label>
            <input id="st-refresh" type="number" min={1} max={60} required value={refresh} onChange={(e) => setRefresh(Number(e.target.value))} />
            <div className="field-hint">How often the home page refreshes its live data. Minimum 1s, recommended 2–5s.</div>
          </div>
          <div className="panel-actions"><button type="submit" className="btn btn-primary" disabled={busy}>Save general settings</button></div>
        </form>
      </div>
      <div className="st-col">
        <div className="panel">
          <div className="panel-head"><div><div className="panel-title">At a glance</div><div className="panel-sub">Current configuration</div></div></div>
          <div className="info-list">
            <div className="info-item"><span className="dotx" style={{ background: "var(--g-ocean)" }}><Icon name="home" /></span>
              <div><b>Home refresh every {s.general.home_refresh_secs}s</b><span>Live tiles and tables on Home</span></div></div>
            <div className="info-item"><span className="dotx" style={{ background: "var(--g-sunset)" }}><Icon name="database" /></span>
              <div><b>Keep data for {s.retention.data_retention_days} days</b><span>Older metrics and alert logs are purged</span></div></div>
            <div className="info-item"><span className="dotx" style={{ background: "var(--g-violet)" }}><Icon name="bell" /></span>
              <div><b>{s.email.smtp_host}:{s.email.smtp_port}</b><span>{s.email.smtp_password_set ? "SMTP password saved" : "No SMTP password saved yet"}</span></div></div>
            <div className="info-item"><span className="dotx" style={{ background: "var(--g-mint)" }}><Icon name="users" /></span>
              <div><b>{s.recipients.length} alert recipient{s.recipients.length === 1 ? "" : "s"}</b><span>Available in every alert picker</span></div></div>
          </div>
        </div>
      </div>
    </div>
  );
}

function RetentionTab({ s, run, busy }: { s: SettingsOut; run: ReturnType<typeof useSave>[1]; busy: boolean }) {
  const [days, setDays] = useState(s.retention.data_retention_days);
  const r = s.retention;
  return (
    <div className="st-grid">
      <div className="st-col">
        <form className="panel" onSubmit={(e: FormEvent) => { e.preventDefault();
          run(() => api("/settings/retention", { method: "PUT", body: { data_retention_days: days } }), "Retention saved."); }}>
          <div className="panel-head"><div><div className="panel-title">Data retention</div><div className="panel-sub">How long metrics and alert history are kept</div></div></div>
          <div className="form-group">
            <label htmlFor="st-ret">Retention period (days)</label>
            <input id="st-ret" type="number" min={1} max={3650} required value={days} onChange={(e) => setDays(Number(e.target.value))} />
            <div className="field-hint">Metric rows and alert logs older than this are deleted automatically by the background checker every 6 hours. Default: <strong>7 days</strong>.</div>
          </div>
          <div className="panel-actions"><button type="submit" className="btn btn-primary" disabled={busy}>Save retention settings</button></div>
        </form>
        <div className="panel" style={{ borderColor: "color-mix(in srgb,var(--red) 35%,transparent)" }}>
          <div className="panel-head"><div><div className="panel-title">Purge now</div><div className="panel-sub">Run the clean-up immediately instead of waiting for the schedule</div></div></div>
          <button className="btn btn-danger" disabled={busy}
                  onClick={() => confirm("Run data purge now? This permanently deletes old metric rows and alert logs.") &&
                    run(() => api("/settings/purge", { method: "POST" }), "Purge started in the background. Refresh in a minute to see the result under Last purge.")}>
            Purge old data now
          </button>
        </div>
      </div>
      <div className="st-col">
        <div className="panel">
          <div className="panel-head"><div><div className="panel-title">What gets purged</div></div></div>
          <div className="big-stat">{r.data_retention_days} <span style={{ fontSize: 15, color: "var(--text-muted)", fontWeight: 600, letterSpacing: 0 }}>days kept</span></div>
          <div className="info-list" style={{ marginTop: 12 }}>
            <div className="info-item"><span className="dotx" style={{ background: "var(--g-ocean)" }}><Icon name="reports" /></span>
              <div><b>Last purge</b>
                <span>{r.last_purge_at
                  ? <>{new Date(r.last_purge_at).toLocaleString()} · removed {r.last_purge_rows.toLocaleString()} rows
                      {r.last_purge_errors > 0 && <b style={{ color: "var(--red)" }}> · {r.last_purge_errors} table(s) skipped</b>}</>
                  : "Not run yet. It runs automatically once the checker service is up."}</span>
              </div></div>
            <div className="info-item"><span className="dotx" style={{ background: "linear-gradient(135deg,#ff8a8a,#e5484d)" }}><Icon name="incident" /></span>
              <div><b>Deleted</b><span>Machine metric rows and alert log entries older than the retention period</span></div></div>
            <div className="info-item"><span className="dotx" style={{ background: "var(--g-mint)" }}><Icon name="lock" /></span>
              <div><b>Never deleted</b><span>Machine registry, users, settings and DB Monitor watches</span></div></div>
          </div>
        </div>
      </div>
    </div>
  );
}

function EmailTab({ s, run, busy }: { s: SettingsOut; run: ReturnType<typeof useSave>[1]; busy: boolean }) {
  const e0 = s.email;
  const [f, setF] = useState({ smtp_host: e0.smtp_host, smtp_port: e0.smtp_port, alert_from_email: e0.alert_from_email,
    smtp_username: e0.smtp_username, smtp_password: "" });
  const set = (k: keyof typeof f, v: string | number) => setF((p) => ({ ...p, [k]: v }));
  return (
    <div className="st-grid">
      <div className="st-col">
        <form className="panel" onSubmit={(ev: FormEvent) => { ev.preventDefault();
          run(async () => { await api("/settings/email", { method: "PUT", body: f }); setF((p) => ({ ...p, smtp_password: "" })); }, "Email settings saved."); }}>
          <div className="panel-head"><div><div className="panel-title">Email / SMTP</div><div className="panel-sub">The mail server used to send every alert</div></div></div>
          {e0.encryption_configured ? (
            <div className="secure-note"><Icon name="lock" size={18} />Username and password are encrypted before they are stored. The database never holds them in plain text.</div>
          ) : (
            <div className="flash warning" style={{ marginBottom: 16 }}>SETTINGS_ENCRYPTION_KEY isn't set on the server, so the SMTP username and password can't be saved. Add it to .env and restart.</div>
          )}
          <div className="grid-2">
            <div className="form-group"><label htmlFor="st-host">SMTP host</label>
              <input id="st-host" required value={f.smtp_host} onChange={(e) => set("smtp_host", e.target.value)} placeholder="smtp.gmail.com" /></div>
            <div className="form-group"><label htmlFor="st-port">SMTP port</label>
              <input id="st-port" type="number" min={1} max={65535} required value={f.smtp_port} onChange={(e) => set("smtp_port", Number(e.target.value))} /></div>
          </div>
          <div className="grid-2">
            <div className="form-group"><label htmlFor="st-user">SMTP username</label>
              <input id="st-user" type="text" value={f.smtp_username} disabled={!e0.encryption_configured} onChange={(e) => set("smtp_username", e.target.value)} placeholder="you@example.com" autoComplete="off" /></div>
            <div className="form-group"><label htmlFor="st-pass">SMTP password</label>
              <input id="st-pass" type="password" value={f.smtp_password} disabled={!e0.encryption_configured} autoComplete="new-password"
                     onChange={(e) => set("smtp_password", e.target.value)}
                     placeholder={e0.smtp_password_set ? "•••••••• saved. Leave blank to keep" : "Not set yet"} /></div>
          </div>
          <div className="field-hint" style={{ margin: "-8px 0 14px" }}>The password field is always blank when the page loads; it is never sent back to your browser. Only fill it in to change it.</div>
          <div className="form-group"><label htmlFor="st-from">From email (sender)</label>
            <input id="st-from" type="email" value={f.alert_from_email} onChange={(e) => set("alert_from_email", e.target.value)} placeholder="alerts@example.com" />
            <div className="field-hint">If blank, the SMTP username is used.</div></div>
          <div className="panel-actions"><button type="submit" className="btn btn-primary" disabled={busy}>Save email settings</button></div>
        </form>
      </div>
      <div className="st-col">
        <div className="panel">
          <div className="panel-head"><div><div className="panel-title">Delivery status</div></div></div>
          <div className="info-list">
            <div className="info-item"><span className="dotx" style={{ background: e0.smtp_password_set ? "var(--g-mint)" : "var(--g-sunset)" }}><Icon name="lock" /></span>
              <div><b>{e0.smtp_password_set ? "Credentials saved" : "No password saved"}</b><span>{e0.smtp_username || "No username set"}</span></div></div>
            <div className="info-item"><span className="dotx" style={{ background: "var(--g-ocean)" }}><Icon name="bell" /></span>
              <div><b>Gmail tip</b><span>Use an App Password (Google Account → Security → App passwords), port 465.</span></div></div>
          </div>
        </div>
      </div>
    </div>
  );
}

function RecipientsTab({ s, run, busy }: { s: SettingsOut; run: ReturnType<typeof useSave>[1]; busy: boolean }) {
  const [email, setEmail] = useState("");
  const [label, setLabel] = useState("");
  return (
    <div className="st-grid">
      <div className="st-col">
        <div className="panel">
          <div className="panel-head">
            <div><div className="panel-title">Alert recipients</div><div className="panel-sub">The address book every alert picker in the app reads from</div></div>
            <span className="badge badge-info">{s.recipients.length} saved</span>
          </div>
          <form className="rcp-add" onSubmit={(e: FormEvent) => { e.preventDefault();
            run(async () => { await api("/settings/recipients", { method: "POST", body: { email, label } }); setEmail(""); setLabel(""); }, `Added recipient ${email}.`); }}>
            <div className="form-group"><label htmlFor="rc-label">Name (optional)</label>
              <input id="rc-label" type="text" value={label} onChange={(e) => setLabel(e.target.value)} placeholder="Ops Team" /></div>
            <div className="form-group"><label htmlFor="rc-mail">Email</label>
              <input id="rc-mail" type="email" required value={email} onChange={(e) => setEmail(e.target.value)} placeholder="ops@example.com" /></div>
            <button type="submit" className="btn btn-primary" disabled={busy}>Add</button>
          </form>
          <div className="rcp-list">
            {s.recipients.map((r) => (
              <div key={r.id} className="rcp">
                <span className="rcp-av">{(r.label || r.email).slice(0, 1).toUpperCase()}</span>
                <div style={{ flex: 1, minWidth: 0 }}>
                  <div className="rcp-name">{r.label || r.email.split("@")[0]}</div>
                  <div className="rcp-mail">{r.email}</div>
                </div>
                <button className="btn btn-danger btn-del" aria-label={`Remove ${r.email}`} disabled={busy}
                        onClick={() => confirm(`Remove ${r.email} from the recipient list?`) &&
                          run(() => api(`/settings/recipients/${r.id}`, { method: "DELETE" }), "Recipient removed.")}>✕</button>
              </div>
            ))}
            {s.recipients.length === 0 && <div className="empty-chart" style={{ minHeight: 140 }}><b>No recipients yet</b>Add the first person above.</div>}
          </div>
        </div>
      </div>
      <div className="st-col">
        <div className="panel">
          <div className="panel-head"><div><div className="panel-title">How recipients work</div></div></div>
          <div className="info-list">
            <div className="info-item"><span className="dotx" style={{ background: "var(--g-ocean)" }}>1</span><div><b>Add people once</b><span>Keep every alert email address in this list.</span></div></div>
            <div className="info-item"><span className="dotx" style={{ background: "var(--g-violet)" }}>2</span><div><b>Pick per alert</b><span>Machine alerts and DB Monitor alerts let you tick who gets each alert.</span></div></div>
            <div className="info-item"><span className="dotx" style={{ background: "var(--g-mint)" }}>3</span><div><b>Fallback</b><span>Machines without their own recipients use ALERT_TO from the server config.</span></div></div>
          </div>
        </div>
      </div>
    </div>
  );
}

function AgentKeyTab({ s, run, busy }: { s: SettingsOut; run: ReturnType<typeof useSave>[1]; busy: boolean }) {
  return (
    <div className="st-grid">
      <div className="st-col">
        <div className="panel" style={{ borderColor: "color-mix(in srgb,var(--accent) 45%,transparent)" }}>
          <div className="panel-head"><div><div className="panel-title">Install agents</div>
            <div className="panel-sub">One-line install for any Linux, and a Windows app (.exe) with a setup wizard and live status.</div></div>
            <Link to="/agents" className="btn btn-primary btn-sm">Open Agents</Link></div>
        </div>
        <div className="panel">
          <div className="panel-head"><div><div className="panel-title">Agent access keys</div>
            <div className="panel-sub">Every monitoring agent connects with this pair. Enter both in the installer.</div></div></div>
          {s.agent_api_key ? (
            <>
              <KeyField id="ak-access" label="Access key" value={s.agent_access_key} />
              <KeyField id="ak" label="Secret access key" value={s.agent_api_key} secret
                        hint={<>On an agent machine these are <code>INFRAPULSE_ACCESS_KEY</code> and <code>INFRAPULSE_API_SECRET</code>.</>} />
            </>
          ) : <div className="empty-chart" style={{ minHeight: 100 }}><b>No keys yet</b>Press Regenerate to create them.</div>}
          <div className="panel-actions">
            <button className="btn btn-danger" disabled={busy}
                    onClick={() => confirm("Create new keys? Every agent using the current keys will stop sending data until you update it.") &&
                      run(() => api("/settings/agent-key/regenerate", { method: "POST" }),
                          "New access key and secret access key created. Update every agent; the old keys stop working within 30 seconds.", "warning")}>
              Regenerate keys
            </button>
          </div>
        </div>
      </div>
      <div className="st-col">
        <div className="panel">
          <div className="panel-head"><div><div className="panel-title">How agents connect</div></div></div>
          <div className="info-list">
            <div className="info-item"><span className="dotx" style={{ background: "var(--g-ocean)" }}>1</span><div><b>Server address</b><span>http://&lt;this server&gt;:8000 (set it on the Agents page)</span></div></div>
            <div className="info-item"><span className="dotx" style={{ background: "var(--g-violet)" }}>2</span><div><b>Access key + secret access key</b><span>The pair on the left, entered in the installer.</span></div></div>
            <div className="info-item"><span className="dotx" style={{ background: "var(--g-mint)" }}>3</span><div><b>Interval and privacy</b><span>The installer asks how often to send data and shows the privacy policy to accept.</span></div></div>
            <div className="info-item"><span className="dotx" style={{ background: "var(--g-sunset)" }}>!</span><div><b>Keep the secret private</b><span>Anyone with both keys can send data as an agent. Regenerate them if they leak.</span></div></div>
          </div>
        </div>
      </div>
    </div>
  );
}

export default function Settings() {
  const location = useLocation();
  const navigate = useNavigate();
  const fromHash = location.hash.slice(1) as Tab;
  const tab: Tab = TABS.some(([k]) => k === fromHash) ? fromHash : "general";
  const [s, setS] = useState<SettingsOut | null>(null);
  const [error, setError] = useState("");
  const [flash, setFlash] = useState<Flash>(null);
  const [version, setVersion] = useState(0);

  const reload = useCallback(() => {
    api<SettingsOut>("/settings").then((d) => { setS(d); setVersion((v) => v + 1); }).catch((e) => setError(e.message));
  }, []);
  useEffect(() => { reload(); }, [reload]);
  const [busy, run] = useSave(reload, setFlash);

  const on = s?.alerts_master_enabled ?? true;
  return (
    <>
      <div className="page-header">
        <div><h1>Settings</h1><p>Appearance, sign-in, security policies, email, alert delivery, maintenance, agents and data retention</p></div>
        {s && <span className={`status-pill ${on ? "on" : "off"}`}>{on ? "Alerts on" : "All alerts off"}</span>}
      </div>
      <div className="tabs">
        {TABS.map(([k, label]) => (
          <button key={k} className={`tab-btn${tab === k ? " active" : ""}`}
                  onClick={() => { setFlash(null); navigate({ hash: k === "general" ? "" : k }, { replace: true }); }}>{label}</button>
        ))}
      </div>
      {flash && <div className="flash-messages"><div className={`flash ${flash.kind}`}>{flash.msg}</div></div>}
      {error && <div className="flash-messages"><div className="flash danger">{error}</div></div>}
      {tab === "appearance" && <AppearanceSettings />}
      {s && tab !== "appearance" && (
        // key: remount forms after each save so they show the stored values
        <div key={`${tab}-${version}`}>
          {tab === "general" && <GeneralTab s={s} run={run} busy={busy} />}
          {tab === "data" && <RetentionTab s={s} run={run} busy={busy} />}
          {tab === "email" && <EmailTab s={s} run={run} busy={busy} />}
          {tab === "recipients" && <RecipientsTab s={s} run={run} busy={busy} />}
          {tab === "agentkey" && <AgentKeyTab s={s} run={run} busy={busy} />}
          {tab === "signin" && <SignInSettings smtpReady={!!(s.email.smtp_host && s.email.smtp_username && s.email.smtp_password_set)} />}
          {tab === "security" && <SecurityPolicies />}
          {tab === "channels" && <ChannelsTab flash={(f) => setFlash(f)} />}
          {tab === "maintenance" && <MaintenanceTab flash={(f) => setFlash(f)} />}
          {tab === "agents" && <div className="settings-embed"><AgentsPage /></div>}
        </div>
      )}
    </>
  );
}
