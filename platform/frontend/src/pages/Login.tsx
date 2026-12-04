/**
 * Sign-in: password (+ 2FA), "Continue with Google" when an admin turned it on,
 * and password reset by a 6-digit code sent by email.
 */
import { useEffect, useState, type FormEvent } from "react";
import { Link, Navigate, useSearchParams } from "react-router-dom";
import Icon from "../components/Icon";
import { api } from "../lib/api";
import { useAuth } from "../lib/auth";
import { useTheme } from "../lib/theme";

type Step = "password" | "code" | "forgot" | "otp" | "newpw" | "done";
type Options = { google: boolean; password_reset: boolean; app_name: string };

function GoogleMark() {
  return (
    <svg width="18" height="18" viewBox="0 0 48 48" aria-hidden>
      <path fill="#FFC107" d="M43.6 20.5H42V20H24v8h11.3C33.7 32.7 29.2 36 24 36c-6.6 0-12-5.4-12-12s5.4-12 12-12c3.1 0 5.8 1.2 7.9 3l5.7-5.7C34 6.1 29.3 4 24 4 12.9 4 4 12.9 4 24s8.9 20 20 20 20-8.9 20-20c0-1.3-.1-2.4-.4-3.5z" />
      <path fill="#FF3D00" d="M6.3 14.7l6.6 4.8C14.7 15.1 19 12 24 12c3.1 0 5.8 1.2 7.9 3l5.7-5.7C34 6.1 29.3 4 24 4 16.3 4 9.7 8.3 6.3 14.7z" />
      <path fill="#4CAF50" d="M24 44c5.2 0 9.9-2 13.4-5.2l-6.2-5.2C29.2 35.1 26.7 36 24 36c-5.2 0-9.6-3.3-11.3-8l-6.5 5C9.5 39.6 16.2 44 24 44z" />
      <path fill="#1976D2" d="M43.6 20.5H42V20H24v8h11.3c-.8 2.2-2.2 4.2-4.1 5.6l6.2 5.2C37 39.2 44 34 44 24c0-1.3-.1-2.4-.4-3.5z" />
    </svg>
  );
}

const FEATURES: [string, string][] = [
  ["servers", "Servers, VMs and cloud in one place"],
  ["incident", "Incidents with Telegram, Slack and email alerts"],
  ["database", "Databases, logs, backups and endpoints"],
  ["lock", "Security posture and approved recovery actions"],
];

export default function Login() {
  const { user, login, verifyTwoFactor } = useAuth();
  const [theme, toggleTheme] = useTheme();
  const [params, setParams] = useSearchParams();
  const [step, setStep] = useState<Step>(params.get("step") === "2fa" ? "code" : "password");
  const [opts, setOpts] = useState<Options>({ google: false, password_reset: false, app_name: "InfraPulse" });
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [showPw, setShowPw] = useState(false);
  const [code, setCode] = useState("");
  const [recovery, setRecovery] = useState(false);
  const [email, setEmail] = useState("");
  const [otp, setOtp] = useState("");
  const [newPw, setNewPw] = useState("");
  const [newPw2, setNewPw2] = useState("");
  const [error, setError] = useState(params.get("error") ?? "");
  const [info, setInfo] = useState("");
  const [busy, setBusy] = useState(false);

  useEffect(() => { api<Options>("/auth/options").then(setOpts).catch(() => undefined); }, []);
  useEffect(() => {      // don't keep ?error / ?step in the address bar
    if (params.get("error") || params.get("step")) setParams({}, { replace: true });
  }, [params, setParams]);

  if (user) return <Navigate to="/" replace />;

  const go = (s: Step) => { setStep(s); setError(""); setInfo(""); };
  async function run(fn: () => Promise<void>) {
    setError(""); setBusy(true);
    try { await fn(); } catch (err) { setError(err instanceof Error ? err.message : "Something went wrong"); } finally { setBusy(false); }
  }

  async function submit(e: FormEvent) {
    e.preventDefault();
    if (step === "password") await run(async () => { const r = await login(username, password); if (r.two_factor_required) go("code"); });
    else if (step === "code") await run(async () => {
      try { await verifyTwoFactor(code); } catch (err) {
        if (err instanceof Error && /sign in again/i.test(err.message)) { setStep("password"); setCode(""); }
        throw err;
      }
    });
    else if (step === "forgot") await run(async () => {
      const r = await api<{ message: string }>("/auth/forgot", { method: "POST", body: { email } });
      setInfo(r.message); setStep("otp");
    });
    else if (step === "otp") await run(async () => { await api("/auth/forgot/verify", { method: "POST", body: { email, code: otp } }); go("newpw"); });
    else if (step === "newpw") {
      if (newPw !== newPw2) { setError("The two passwords don't match."); return; }
      await run(async () => {
        const r = await api<{ message: string }>("/auth/forgot/reset", { method: "POST", body: { email, code: otp, password: newPw } });
        setStep("done"); setInfo(r.message); setPassword(""); setUsername(email);
      });
    }
  }

  const title: Record<Step, [string, string]> = {
    password: ["Welcome back", `Sign in to ${opts.app_name}`],
    code: ["2-step verification", "Enter the 6-digit code from your authenticator app"],
    forgot: ["Reset your password", "We'll email you a 6-digit code"],
    otp: ["Check your email", `Enter the code sent to ${email}`],
    newpw: ["Choose a new password", "At least 8 characters"],
    done: ["Password changed", "You can sign in now"],
  };
  const [h, sub] = title[step];
  const button: Record<Step, string> = { password: "Sign in", code: "Verify", forgot: "Send code", otp: "Continue", newpw: "Save password", done: "" };

  return (
    <div className="login2">
      <aside className="login2-brand">
        <div className="login2-brand-top">
          <img src="/logo.png" alt="" className="login2-logo" />
          <span className="login2-name">Infra<b>Pulse</b></span>
        </div>
        <div className="login2-hero">
          <h2>Every server, network and service. One place.</h2>
          <p>Live health, incidents and alerts for your whole infrastructure.</p>
          <ul>{FEATURES.map(([icon, t]) => <li key={t}><span className="login2-ico"><Icon name={icon} size={16} /></span>{t}</li>)}</ul>
        </div>
        <div className="login2-brand-foot"><span className="pulse" /> Monitoring, 24 × 7</div>
      </aside>

      <main className="login2-main">
        <div className="login2-top">
          <button className="icon-btn" type="button" onClick={toggleTheme} title="Switch light / dark theme" aria-label="Switch light or dark theme">
            <Icon name={theme === "dark" ? "sun" : "moon"} size={18} />
          </button>
        </div>
        <div className="login2-card">
          <div className="login2-mobile-logo"><img src="/logo.png" alt="" /><span>Infra<b>Pulse</b></span></div>
          <h1>{h}</h1>
          <p className="login2-sub">{sub}</p>

          {error && <div className="login2-alert" role="alert"><Icon name="incident" size={16} /><span>{error}</span></div>}
          {info && !error && <div className="login2-info" role="status">{info}</div>}

          {step !== "done" ? (
            <form onSubmit={submit} className="login2-form">
              {step === "password" && <>
                <label className="login2-label" htmlFor="username">Username or email</label>
                <input id="username" autoComplete="username" required autoFocus value={username} onChange={(e) => setUsername(e.target.value)} />
                <div className="login2-row">
                  <label className="login2-label" htmlFor="password">Password</label>
                  {opts.password_reset && <button type="button" className="login2-link" onClick={() => { setEmail(username.includes("@") ? username : ""); go("forgot"); }}>Forgot password?</button>}
                </div>
                <div className="login2-pw">
                  <input id="password" type={showPw ? "text" : "password"} autoComplete="current-password" required value={password} onChange={(e) => setPassword(e.target.value)} />
                  <button type="button" className="login2-eye" onClick={() => setShowPw(!showPw)} aria-label={showPw ? "Hide password" : "Show password"}>{showPw ? "Hide" : "Show"}</button>
                </div>
              </>}
              {step === "code" && (recovery ? <>
                <label className="login2-label" htmlFor="code">Recovery code</label>
                <input id="code" className="login2-code" autoComplete="off" required autoFocus maxLength={9} placeholder="xxxx-xxxx"
                       value={code} onChange={(e) => setCode(e.target.value.toLowerCase().replace(/[^a-z0-9-]/g, ""))} />
                <button type="button" className="login2-link" style={{ alignSelf: "flex-start" }} onClick={() => { setRecovery(false); setCode(""); }}>
                  Use the authenticator app instead</button>
              </> : <>
                <label className="login2-label" htmlFor="code">6-digit code</label>
                <input id="code" className="login2-code" inputMode="numeric" autoComplete="one-time-code" required autoFocus maxLength={6} pattern="\d{6}"
                       value={code} onChange={(e) => setCode(e.target.value.replace(/\D/g, ""))} />
                <button type="button" className="login2-link" style={{ alignSelf: "flex-start" }} onClick={() => { setRecovery(true); setCode(""); }}>
                  Lost your phone? Use a recovery code</button>
              </>)}
              {step === "forgot" && <>
                <label className="login2-label" htmlFor="femail">Account email</label>
                <input id="femail" type="email" autoComplete="email" required autoFocus value={email} onChange={(e) => setEmail(e.target.value)} />
              </>}
              {step === "otp" && <>
                <label className="login2-label" htmlFor="otp">Code from the email</label>
                <input id="otp" className="login2-code" inputMode="numeric" autoComplete="one-time-code" required autoFocus maxLength={6} pattern="\d{6}"
                       value={otp} onChange={(e) => setOtp(e.target.value.replace(/\D/g, ""))} />
                <button type="button" className="login2-link" style={{ alignSelf: "flex-start" }} disabled={busy}
                        onClick={() => run(async () => { const r = await api<{ message: string }>("/auth/forgot", { method: "POST", body: { email } }); setInfo(r.message); })}>
                  Send a new code</button>
              </>}
              {step === "newpw" && <>
                <label className="login2-label" htmlFor="np1">New password</label>
                <input id="np1" type="password" autoComplete="new-password" required minLength={8} autoFocus value={newPw} onChange={(e) => setNewPw(e.target.value)} />
                <label className="login2-label" htmlFor="np2">Repeat it</label>
                <input id="np2" type="password" autoComplete="new-password" required minLength={8} value={newPw2} onChange={(e) => setNewPw2(e.target.value)} />
              </>}

              <button type="submit" className="btn btn-primary login2-submit" disabled={busy}>{busy ? "Please wait…" : button[step]}</button>

              {step === "password" && opts.google && <>
                <div className="login2-or"><span>or</span></div>
                <a className="login2-google" href="/api/auth/google/start"><GoogleMark /> Continue with Google</a>
              </>}
              {step !== "password" && (
                <button type="button" className="login2-back" onClick={() => { go("password"); setCode(""); setOtp(""); }}>← Back to sign in</button>
              )}
            </form>
          ) : (
            <button type="button" className="btn btn-primary login2-submit" onClick={() => go("password")}>Sign in</button>
          )}
        </div>
        <div className="login2-foot">
          <span>© {new Date().getFullYear()} {opts.app_name}</span>
          <Link to="/privacy">Privacy policy</Link>
        </div>
      </main>
    </div>
  );
}
