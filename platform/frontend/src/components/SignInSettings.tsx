/** Settings → Sign-in: Google SSO (client ID / secret / domain) and password reset by email. */
import { useEffect, useState, type FormEvent } from "react";
import { Link } from "react-router-dom";
import { api } from "../lib/api";

type Google = { enabled: boolean; client_id: string; client_secret_set: boolean; allowed_domain: string; redirect_uri: string;
  encryption_configured: boolean; ready: boolean };

export default function SignInSettings({ smtpReady }: { smtpReady: boolean }) {
  const [g, setG] = useState<Google | null>(null);
  const [f, setF] = useState({ enabled: false, client_id: "", client_secret: "", allowed_domain: "" });
  const [msg, setMsg] = useState<{ kind: string; text: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const [copied, setCopied] = useState(false);
  useEffect(() => {
    api<Google>("/settings/google").then((d) => { setG(d); setF({ enabled: d.enabled, client_id: d.client_id, client_secret: "", allowed_domain: d.allowed_domain }); })
      .catch((e) => setMsg({ kind: "danger", text: e.message }));
  }, []);
  async function save(e: FormEvent) {
    e.preventDefault(); setBusy(true); setMsg(null);
    try {
      const d = await api<Google>("/settings/google", { method: "PUT", body: f });
      setG(d); setF({ ...f, client_secret: "" });
      setMsg({ kind: "success", text: d.enabled ? "Saved. The login page now shows “Continue with Google”." : "Saved. Google sign-in is off." });
    } catch (ex) { setMsg({ kind: "danger", text: ex instanceof Error ? ex.message : "Could not save" }); }
    finally { setBusy(false); }
  }
  async function copy() {
    if (!g) return;
    try { await navigator.clipboard.writeText(g.redirect_uri); setCopied(true); setTimeout(() => setCopied(false), 1500); } catch { /* blocked */ }
  }
  return (
    <>
      <div className="panel" style={{ marginBottom: 14 }}>
        <div className="panel-head"><div><div className="panel-title">Google sign-in (SSO)</div>
          <div className="panel-sub">Let people sign in with their Google / Google Workspace account. Only existing InfraPulse users can sign in: the Google email must match their account email.</div></div>
          {g && <span className={`badge ${g.ready ? "badge-online" : "badge-info"}`}>{g.ready ? "On" : "Off"}</span>}</div>
        {!g ? <div className="text-muted">Loading…</div> : (
          <form onSubmit={save}>
            <ol className="field-hint" style={{ paddingLeft: 18, lineHeight: 1.8, marginTop: 0 }}>
              <li>Google Cloud console → APIs &amp; Services → Credentials → <b>Create credentials → OAuth client ID</b> → Web application.</li>
              <li>Under <b>Authorized redirect URIs</b> add exactly:
                <div style={{ display: "flex", gap: 8, margin: "6px 0" }}><input readOnly className="mono" value={g.redirect_uri} style={{ fontSize: 12 }} onFocus={(e) => e.target.select()} />
                  <button type="button" className="btn btn-ghost btn-sm" onClick={copy}>{copied ? "Copied" : "Copy"}</button></div>
                If people open InfraPulse at another address, set <code>PLATFORM_PUBLIC_URL</code> in <code>.env</code> to it first.</li>
              <li>Paste the client ID and secret below, tick <b>Turn on</b>, and save.</li>
            </ol>
            <div className="grid-2">
              <div className="form-group"><label htmlFor="g-id">Client ID</label>
                <input id="g-id" type="text" className="mono" value={f.client_id} onChange={(e) => setF({ ...f, client_id: e.target.value })} placeholder="1234-abc.apps.googleusercontent.com" /></div>
              <div className="form-group"><label htmlFor="g-sec">Client secret</label>
                <input id="g-sec" type="password" autoComplete="new-password" value={f.client_secret} onChange={(e) => setF({ ...f, client_secret: e.target.value })}
                       placeholder={g.client_secret_set ? "•••••••• (saved, leave blank to keep)" : "GOCSPX-…"} /></div>
            </div>
            <div className="form-group"><label htmlFor="g-dom">Only allow this Google Workspace domain (optional)</label>
              <input id="g-dom" type="text" value={f.allowed_domain} onChange={(e) => setF({ ...f, allowed_domain: e.target.value })} placeholder="reformmed.ai" style={{ maxWidth: 320 }} /></div>
            <label style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 12 }}>
              <span className="toggle"><input type="checkbox" checked={f.enabled} onChange={(e) => setF({ ...f, enabled: e.target.checked })} /><span className="toggle-slider" /></span>
              Turn on Google sign-in</label>
            {!g.encryption_configured && <div className="flash warning" style={{ marginBottom: 12 }}>SETTINGS_ENCRYPTION_KEY isn't set on the server, so the client secret can't be saved.</div>}
            {msg && <div className={`flash ${msg.kind}`} style={{ marginBottom: 12 }}>{msg.text}</div>}
            <button type="submit" className="btn btn-primary" disabled={busy}>Save</button>
          </form>
        )}
      </div>
      <div className="panel">
        <div className="panel-head"><div><div className="panel-title">Forgot password</div>
          <div className="panel-sub">“Forgot password?” on the login page emails a 6-digit code (valid 15 minutes, 5 tries), then asks for a new password.</div></div>
          <span className={`badge ${smtpReady ? "badge-online" : "badge-warning"}`}>{smtpReady ? "On" : "Needs email"}</span></div>
        <p className="field-hint" style={{ margin: 0 }}>{smtpReady ? "Uses the server in Email / SMTP. The link only shows when email is set up."
          : <>Set up <Link to="/settings#email">Email / SMTP</Link> first; until then the link is hidden and admins reset passwords on the Users page.</>}</p>
      </div>
    </>
  );
}
