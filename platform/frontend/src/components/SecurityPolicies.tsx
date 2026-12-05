/** Settings → Security: sign-in policies, automation emergency stop, and every active session. */
import { useCallback, useEffect, useState, type FormEvent, type ReactNode } from "react";
import { Link } from "react-router-dom";
import { api } from "../lib/api";
import { SessionsPanel } from "./SessionsPanel";

type Policies = { require_admin_2fa: boolean; ip_allowlist: string; session_idle_minutes: number; automation_enabled: boolean;
  automation_max_per_hour: number; vuln_scan_enabled: boolean; audit_min_days: number; your_ip: string; admins_without_2fa: string[] };
type Msg = { kind: "success" | "danger"; text: string } | null;

function Toggle({ checked, onChange, children }: { checked: boolean; onChange: (v: boolean) => void; children: ReactNode }) {
  return (
    <label style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 12 }}>
      <span className="toggle"><input type="checkbox" checked={checked} onChange={(e) => onChange(e.target.checked)} /><span className="toggle-slider" /></span>
      {children}</label>
  );
}

export default function SecurityPolicies() {
  const [p, setP] = useState<Policies | null>(null);
  const [f, setF] = useState<Policies | null>(null);
  const [msg, setMsg] = useState<Msg>(null);
  const [busy, setBusy] = useState(false);
  const load = useCallback(() => api<Policies>("/security-center/policies").then((d) => { setP(d); setF(d); })
    .catch((e) => setMsg({ kind: "danger", text: e.message })), []);
  useEffect(() => { load(); }, [load]);
  const sessionFlash = useCallback((kind: "success" | "danger", text: string) => setMsg({ kind, text }), []);

  async function save(next: Policies, ok: string) {
    setBusy(true); setMsg(null);
    try {
      await api("/security-center/policies", { method: "PUT", body: {
        require_admin_2fa: next.require_admin_2fa, ip_allowlist: next.ip_allowlist, session_idle_minutes: Number(next.session_idle_minutes) || 0,
        automation_enabled: next.automation_enabled, automation_max_per_hour: Number(next.automation_max_per_hour) || 0,
        vuln_scan_enabled: next.vuln_scan_enabled } });
      setMsg({ kind: "success", text: ok }); await load();
    } catch (e) { setMsg({ kind: "danger", text: e instanceof Error ? e.message : "Could not save" }); }
    finally { setBusy(false); }
  }
  const submit = (e: FormEvent) => { e.preventDefault(); if (f) save(f, "Security policies saved."); };

  if (!p || !f) return msg ? <div className={`flash ${msg.kind}`}>{msg.text}</div> : <p className="text-muted">Loading…</p>;
  const stopped = !p.automation_enabled;
  return (
    <>
      {msg && <div className="flash-messages"><div className={`flash ${msg.kind}`}>{msg.text}</div></div>}
      <div className="st-grid">
        <div className="st-col">
          <form className="panel" onSubmit={submit}>
            <div className="panel-head"><div><div className="panel-title">Sign-in policies</div>
              <div className="panel-sub">Checked by the server on every request, not just hidden in the browser.</div></div></div>
            <Toggle checked={f.require_admin_2fa} onChange={(v) => setF({ ...f, require_admin_2fa: v })}>Require 2-step verification for every Super Admin</Toggle>
            {p.admins_without_2fa.length > 0 && <p className="field-hint" style={{ marginTop: -6 }}>
              Without 2FA today: <b>{p.admins_without_2fa.join(", ")}</b>. With the policy on, they're asked to set it up at their next request.</p>}
            <div className="form-group"><label htmlFor="sp-idle">Sign out after inactivity (minutes)</label>
              <input id="sp-idle" type="number" min={0} max={10080} value={f.session_idle_minutes} style={{ maxWidth: 160 }}
                     onChange={(e) => setF({ ...f, session_idle_minutes: Number(e.target.value) })} />
              <p className="field-hint">0 = off. Sessions still end after the sign-in lifetime set on the server.</p></div>
            <div className="form-group"><label htmlFor="sp-ip">IP allowlist</label>
              <textarea id="sp-ip" className="mono" rows={4} value={f.ip_allowlist} onChange={(e) => setF({ ...f, ip_allowlist: e.target.value })}
                        placeholder={"203.0.113.0/24\n10.0.0.0/8"} />
              <p className="field-hint">One address or CIDR range per line. Empty = any network. Your address is <code>{p.your_ip}</code>; it has to be in the list.
                Agents aren't affected (they use the agent keys).</p></div>
            <div className="panel-actions"><button type="submit" className="btn btn-primary" disabled={busy}>Save policies</button></div>
          </form>
          <SessionsPanel admin onFlash={sessionFlash} />
        </div>
        <div className="st-col">
          <div className="panel" style={stopped ? { borderColor: "color-mix(in srgb,var(--red) 55%,transparent)" } : undefined}>
            <div className="panel-head"><div><div className="panel-title">Automation emergency stop</div>
              <div className="panel-sub">Stops every recovery action: nothing new can be approved and agents are handed nothing.</div></div>
              <span className={`badge ${stopped ? "badge-offline" : "badge-online"}`}>{stopped ? "Stopped" : "Running"}</span></div>
            <button type="button" className={`btn ${stopped ? "btn-primary" : "btn-danger"}`} disabled={busy}
                    onClick={() => (stopped || confirm("Stop all automation now? Approved actions that haven't run yet won't be delivered.")) &&
                      save({ ...p, automation_enabled: stopped }, stopped ? "Automation is running again." : "Automation stopped.")}>
              {stopped ? "Resume automation" : "Stop all automation"}</button>
            <div className="form-group" style={{ marginTop: 16 }}><label htmlFor="sp-cap">Most recovery actions per server per hour</label>
              <div style={{ display: "flex", gap: 8 }}>
                <input id="sp-cap" type="number" min={0} max={100} value={f.automation_max_per_hour} style={{ maxWidth: 120 }}
                       onChange={(e) => setF({ ...f, automation_max_per_hour: Number(e.target.value) })} />
                <button type="button" className="btn btn-ghost" disabled={busy} onClick={() => save({ ...p, automation_max_per_hour: f.automation_max_per_hour }, "Limit saved.")}>Save</button>
              </div>
              <p className="field-hint">0 = no limit. Stops a restart loop from hammering one machine.</p></div>
          </div>
          <div className="panel">
            <div className="panel-head"><div><div className="panel-title">Vulnerability matching (CVEs)</div>
              <div className="panel-sub">Checks the OS packages agents report against OSV.dev, the open vulnerability database, and Windows servers against Microsoft's security updates.</div></div>
              <span className={`badge ${p.vuln_scan_enabled ? "badge-online" : "badge-info"}`}>{p.vuln_scan_enabled ? "On" : "Off"}</span></div>
            <p className="field-hint" style={{ marginTop: 0 }}>Only package names and versions are sent to osv.dev (Google's open-source service), from this server.
              Never host names, IPs or anything else. Each server is checked when its packages change and once a day.
              For Windows, Microsoft's public update list is downloaded daily; nothing is sent to Microsoft (untested on real Windows servers so far).</p>
            <button type="button" className={`btn ${p.vuln_scan_enabled ? "btn-ghost" : "btn-primary"}`} disabled={busy}
                    onClick={() => save({ ...p, vuln_scan_enabled: !p.vuln_scan_enabled }, p.vuln_scan_enabled ? "CVE matching turned off." : "CVE matching on. Results appear within a few minutes.")}>
              {p.vuln_scan_enabled ? "Turn off" : "Turn on CVE matching"}</button>
          </div>
          <div className="panel">
            <div className="panel-head"><div><div className="panel-title">Audit trail</div>
              <div className="panel-sub">Sign-ins (and failures), every change made in the app, exports and session sign-outs.</div></div>
              <Link to="/audit" className="btn btn-primary btn-sm">Open audit log</Link></div>
            <div className="info-list">
              <div className="info-item"><span className="dotx" style={{ background: "var(--g-ocean)" }}>1</span><div><b>Append-only</b><span>The database refuses edits to audit records.</span></div></div>
              <div className="info-item"><span className="dotx" style={{ background: "var(--g-violet)" }}>2</span><div><b>Kept at least {p.audit_min_days} days</b><span>Nothing younger can be deleted (CERT-In log retention).</span></div></div>
              <div className="info-item"><span className="dotx" style={{ background: "var(--g-mint)" }}>3</span><div><b>No secrets</b><span>Passwords, keys and tokens are never written to it.</span></div></div>
            </div>
          </div>
        </div>
      </div>
    </>
  );
}
