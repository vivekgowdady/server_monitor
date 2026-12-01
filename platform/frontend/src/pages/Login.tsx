import { useState, type FormEvent } from "react";
import { Navigate } from "react-router-dom";
import Icon from "../components/Icon";
import { useAuth } from "../lib/auth";
import { useTheme } from "../lib/theme";

export default function Login() {
  const { user, login, verifyTwoFactor } = useAuth();
  const [theme, toggleTheme] = useTheme();
  const [step, setStep] = useState<"password" | "code">("password");
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [code, setCode] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  if (user) return <Navigate to="/" replace />;

  async function submit(e: FormEvent) {
    e.preventDefault();
    setError("");
    setBusy(true);
    try {
      if (step === "password") {
        const r = await login(username, password);
        if (r.two_factor_required) setStep("code");
      } else {
        await verifyTwoFactor(code);
      }
    } catch (err) {
      const msg = err instanceof Error ? err.message : "Sign-in failed";
      setError(msg);
      if (step === "code" && /sign in again/i.test(msg)) { setStep("password"); setCode(""); }
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="auth-page">
      <main className="auth-card">
        <div className="auth-head">
          <img className="auth-logo" src="/logo.png" alt="Reformmed logo" />
          <div className="auth-app-name">Reformmed <span>INFRA</span> Monitor</div>
          {step === "password" ? (
            <><h1>Sign in</h1><p>to continue to Reformmed INFRA Monitor</p></>
          ) : (
            <><h1>2-Step Verification</h1><p>Enter the 6-digit code from your authenticator app</p></>
          )}
        </div>

        <div className="auth-body">
          {error && (
            <div className="auth-alert" role="alert">
              <svg width="16" height="16" viewBox="0 0 24 24" fill="currentColor"><path d="M12 2a10 10 0 100 20 10 10 0 000-20zm1 15h-2v-2h2v2zm0-4h-2V7h2v6z" /></svg>
              <span>{error}</span>
            </div>
          )}
          <form onSubmit={submit}>
            {step === "password" ? (
              <>
                <div className="field">
                  <input id="username" placeholder=" " autoComplete="username" required autoFocus
                         value={username} onChange={(e) => setUsername(e.target.value)} />
                  <label htmlFor="username">Username or email</label>
                </div>
                <div className="field">
                  <input id="password" type="password" placeholder=" " autoComplete="current-password" required
                         value={password} onChange={(e) => setPassword(e.target.value)} />
                  <label htmlFor="password">Password</label>
                </div>
              </>
            ) : (
              <div className="field">
                <input id="code" className="code" placeholder=" " inputMode="numeric" autoComplete="one-time-code"
                       required autoFocus maxLength={6} pattern="\d{6}"
                       value={code} onChange={(e) => setCode(e.target.value.replace(/\D/g, ""))} />
                <label htmlFor="code">6-digit code</label>
              </div>
            )}
            <div className="auth-actions">
              {step === "code" ? (
                <button type="button" className="btn btn-text" onClick={() => { setStep("password"); setCode(""); setError(""); }}>
                  Back
                </button>
              ) : <span />}
              <button type="submit" className="btn btn-primary" disabled={busy}>
                {busy ? "Please wait…" : step === "password" ? "Next" : "Verify"}
              </button>
            </div>
          </form>
        </div>
      </main>
      <div className="auth-footer">
        <span>Reformmed INFRA Monitor</span>
        <button className="icon-btn" type="button" onClick={toggleTheme} title="Switch light / dark theme"
                aria-label="Switch light or dark theme">
          <Icon name={theme === "dark" ? "sun" : "moon"} size={18} />
        </button>
      </div>
    </div>
  );
}
