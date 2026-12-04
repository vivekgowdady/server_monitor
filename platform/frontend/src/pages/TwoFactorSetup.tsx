import { useEffect, useState, type FormEvent } from "react";
import { api } from "../lib/api";
import { useAuth, type User } from "../lib/auth";
import { RecoveryCodes } from "../components/SessionsPanel";

type Setup = { secret: string; otpauth_uri: string; qr_svg: string };

/** Shown instead of the app when an admin requires 2FA and it isn't set up yet. */
export default function TwoFactorSetup() {
  const { user, setUser, logout } = useAuth();
  const [setup, setSetup] = useState<Setup | null>(null);
  const [code, setCode] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [done, setDone] = useState<(User & { recovery_codes: string[] }) | null>(null);

  useEffect(() => {
    api<Setup>("/auth/2fa/setup", { method: "POST" }).then(setSetup).catch((e) => setError(e.message));
  }, []);

  async function submit(e: FormEvent) {
    e.preventDefault();
    setBusy(true); setError("");
    try {
      setDone(await api<User & { recovery_codes: string[] }>("/auth/2fa/confirm", { method: "POST", body: { code } }));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not verify the code");
    } finally { setBusy(false); }
  }

  return (
    <div className="auth-page">
      <main className="auth-card">
        <div className="auth-head">
          <img className="auth-logo" src="/logo.png" alt="InfraPulse logo" />
          <div className="auth-app-name">Infra<span>Pulse</span></div>
          <h1>Set up 2-Step Verification</h1>
          <p>Your administrator requires 2FA on this account.</p>
          <ol className="text-muted" style={{ margin: "16px 0 0 18px", fontSize: 14, lineHeight: 1.7 }}>
            <li>Open Google Authenticator, Microsoft Authenticator or a similar app.</li>
            <li>Scan the QR code, or type the key below.</li>
            <li>Enter the 6-digit code the app shows.</li>
          </ol>
        </div>
        <div className="auth-body">
          {done ? <RecoveryCodes codes={done.recovery_codes} onDone={() => setUser(done)} /> : setup ? (
            <div style={{ display: "flex", gap: 16, alignItems: "center", marginBottom: 18, flexWrap: "wrap" }}>
              <img src={`data:image/svg+xml;utf8,${encodeURIComponent(setup.qr_svg)}`} alt="2FA QR code"
                   width={150} height={150} style={{ background: "#fff", borderRadius: 12, padding: 6 }} />
              <div style={{ minWidth: 0 }}>
                <div className="text-muted" style={{ fontSize: 12 }}>Setup key</div>
                <code className="mono" style={{ wordBreak: "break-all", fontSize: 13 }}>{setup.secret}</code>
                <div className="text-muted" style={{ fontSize: 12, marginTop: 6 }}>{user?.email}</div>
              </div>
            </div>
          ) : !error && <p className="text-muted">Preparing…</p>}
          {error && (
            <div className="auth-alert" role="alert">
              <svg width="16" height="16" viewBox="0 0 24 24" fill="currentColor"><path d="M12 2a10 10 0 100 20 10 10 0 000-20zm1 15h-2v-2h2v2zm0-4h-2V7h2v6z" /></svg>
              <span>{error}</span>
            </div>
          )}
          {!done && <form onSubmit={submit}>
            <div className="field">
              <input id="code" className="code" placeholder=" " inputMode="numeric" autoComplete="one-time-code"
                     required maxLength={6} pattern="\d{6}" value={code}
                     onChange={(e) => setCode(e.target.value.replace(/\D/g, ""))} />
              <label htmlFor="code">6-digit code</label>
            </div>
            <div className="auth-actions">
              <button type="button" className="btn btn-text" onClick={logout}>Sign out</button>
              <button type="submit" className="btn btn-primary" disabled={busy || !setup}>{busy ? "Checking…" : "Turn on 2FA"}</button>
            </div>
          </form>}
        </div>
      </main>
    </div>
  );
}
