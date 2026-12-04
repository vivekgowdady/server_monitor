import { useCallback, useState, type FormEvent } from "react";
import { api, ApiError } from "../lib/api";
import { useAuth, type User } from "../lib/auth";
import { RecoveryCodes, SessionsPanel } from "../components/SessionsPanel";

type Flash = { kind: "success" | "danger"; msg: string } | null;
type Setup = { secret: string; otpauth_uri: string; qr_svg: string };

export function avatarUrl(u: Pick<User, "id" | "avatar_ver">): string | null {
  return u.avatar_ver ? `/api/users/${u.id}/avatar?v=${u.avatar_ver}` : null;
}

export default function Profile() {
  const { user, setUser } = useAuth();
  const [flash, setFlash] = useState<Flash>(null);
  const [busy, setBusy] = useState(false);
  const [email, setEmail] = useState(user?.email ?? "");
  const [pw, setPw] = useState({ current: "", next: "", again: "" });
  const [setup, setSetup] = useState<Setup | null>(null);
  const [code, setCode] = useState("");
  const [off, setOff] = useState({ password: "", code: "" });
  const [codes, setCodes] = useState<string[] | null>(null);
  const [regen, setRegen] = useState("");
  const [phone, setPhone] = useState(user?.phone ?? "");
  const sessionFlash = useCallback((kind: "success" | "danger", msg: string) => setFlash({ kind, msg }), []);
  if (!user) return null;

  const fail = (e: unknown) => setFlash({ kind: "danger", msg: e instanceof Error ? e.message : "Something went wrong" });

  async function saveAccount(e: FormEvent) {
    e.preventDefault();
    if (pw.next && pw.next !== pw.again) { setFlash({ kind: "danger", msg: "The new passwords don't match." }); return; }
    setBusy(true);
    try {
      const u = await api<User>("/profile", { method: "PUT", body: {
        current_password: pw.current, email: email !== user!.email ? email : undefined, new_password: pw.next || undefined } });
      setUser(u);
      setPw({ current: "", next: "", again: "" });
      setFlash({ kind: "success", msg: pw.next ? "Password changed. Other devices have been signed out." : "Email updated." });
    } catch (ex) { fail(ex); } finally { setBusy(false); }
  }

  async function savePhone(e: FormEvent) {
    e.preventDefault();
    try {
      const u = await api<User>("/profile/phone", { method: "PUT", body: { phone } });
      setUser(u); setPhone(u.phone ?? "");
      setFlash({ kind: "success", msg: u.phone ? "Phone saved." : "Phone removed." });
    } catch (ex) { fail(ex); }
  }

  async function uploadPhoto(file: File) {
    setBusy(true);
    try {
      const res = await fetch("/api/profile/avatar", { method: "POST", credentials: "same-origin",
        headers: { "X-Requested-With": "XMLHttpRequest", "Content-Type": file.type || "application/octet-stream" }, body: file });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new ApiError(res.status, typeof data.detail === "string" ? data.detail : "Upload failed");
      setUser(data as User);
      setFlash({ kind: "success", msg: "Profile photo updated." });
    } catch (ex) { fail(ex); } finally { setBusy(false); }
  }

  async function removePhoto() {
    try { setUser(await api<User>("/profile/avatar", { method: "DELETE" })); setFlash({ kind: "success", msg: "Photo removed." }); }
    catch (ex) { fail(ex); }
  }

  async function startSetup() {
    try { setSetup(await api<Setup>("/auth/2fa/setup", { method: "POST" })); } catch (ex) { fail(ex); }
  }

  async function confirmSetup(e: FormEvent) {
    e.preventDefault();
    try {
      const u = await api<User & { recovery_codes: string[] }>("/auth/2fa/confirm", { method: "POST", body: { code } });
      setUser(u); setCodes(u.recovery_codes);
      setSetup(null); setCode("");
      setFlash({ kind: "success", msg: "Two-factor authentication is on." });
    } catch (ex) { fail(ex); }
  }

  async function newCodes(e: FormEvent) {
    e.preventDefault();
    try {
      const r = await api<{ recovery_codes: string[] }>("/auth/2fa/recovery-codes", { method: "POST", body: { code: regen } });
      setCodes(r.recovery_codes); setRegen("");
      setUser({ ...user!, recovery_codes_left: r.recovery_codes.length });
      setFlash({ kind: "success", msg: "New recovery codes made. The old ones no longer work." });
    } catch (ex) { fail(ex); }
  }

  async function disable2fa(e: FormEvent) {
    e.preventDefault();
    try {
      setUser(await api<User>("/profile/2fa/disable", { method: "POST", body: off }));
      setOff({ password: "", code: "" });
      setFlash({ kind: "success", msg: "Two-factor authentication is off." });
    } catch (ex) { fail(ex); }
  }

  const photo = avatarUrl(user);
  return (
    <>
      <div className="page-header"><div><h1>My profile</h1><p>Your photo, sign-in details and two-factor authentication</p></div></div>
      {flash && <div className="flash-messages"><div className={`flash ${flash.kind}`}>{flash.msg}</div></div>}

      <div className="st-grid">
        <div className="st-col">
          <form className="panel" onSubmit={saveAccount}>
            <div className="panel-head"><div><div className="panel-title">Account</div><div className="panel-sub">Enter your current password to save changes</div></div></div>
            <div className="grid-2">
              <div className="form-group"><label>Username</label><input value={user.username} disabled /></div>
              <div className="form-group"><label htmlFor="p-email">Email</label>
                <input id="p-email" type="email" required value={email} onChange={(e) => setEmail(e.target.value)} autoComplete="email" /></div>
            </div>
            <div className="grid-2">
              <div className="form-group"><label htmlFor="p-new">New password</label>
                <input id="p-new" type="password" minLength={8} value={pw.next} onChange={(e) => setPw({ ...pw, next: e.target.value })}
                       placeholder="Leave blank to keep" autoComplete="new-password" /></div>
              <div className="form-group"><label htmlFor="p-again">Repeat new password</label>
                <input id="p-again" type="password" value={pw.again} onChange={(e) => setPw({ ...pw, again: e.target.value })} autoComplete="new-password" /></div>
            </div>
            <div className="form-group"><label htmlFor="p-cur">Current password</label>
              <input id="p-cur" type="password" required value={pw.current} onChange={(e) => setPw({ ...pw, current: e.target.value })} autoComplete="current-password" /></div>
            <div className="panel-actions"><button type="submit" className="btn btn-primary" disabled={busy}>Save changes</button></div>
          </form>

          <form className="panel" onSubmit={savePhone}>
            <div className="panel-head"><div><div className="panel-title">Phone</div><div className="panel-sub">For on-call SMS / WhatsApp alerts only</div></div></div>
            <div className="form-group"><label htmlFor="p-phone">Mobile number</label>
              <input id="p-phone" className="mono" value={phone} onChange={(e) => setPhone(e.target.value)} placeholder="+919876543210" autoComplete="tel" style={{ maxWidth: 260 }} />
              <div className="field-hint">With the country code. Leave blank to remove it.</div></div>
            <div className="panel-actions"><button type="submit" className="btn btn-ghost" disabled={phone === (user.phone ?? "")}>Save phone</button></div>
          </form>

          <div className="panel">
            <div className="panel-head"><div><div className="panel-title">Two-factor authentication</div>
              <div className="panel-sub">A 6-digit code from your phone at every sign-in</div></div>
              <span className={`badge ${user.totp_enabled ? "badge-online" : "badge-warning"}`}>{user.totp_enabled ? "On" : "Off"}</span></div>
            {codes && <RecoveryCodes codes={codes} onDone={() => setCodes(null)} />}
            {user.totp_enabled && !codes && (
              <form onSubmit={newCodes} style={{ marginBottom: 16 }}>
                <p className="text-muted" style={{ marginBottom: 8 }}>
                  Recovery codes left: <b style={{ color: (user.recovery_codes_left ?? 0) < 3 ? "var(--red)" : undefined }}>{user.recovery_codes_left ?? 0}</b>.
                  {" "}Each one signs you in once without your phone.</p>
                <div style={{ display: "flex", gap: 8, alignItems: "flex-end", flexWrap: "wrap" }}>
                  <div className="form-group" style={{ margin: 0 }}><label htmlFor="r-code">Current 6-digit code</label>
                    <input id="r-code" inputMode="numeric" required maxLength={6} pattern="\d{6}" value={regen} style={{ maxWidth: 160 }}
                           onChange={(e) => setRegen(e.target.value.replace(/\D/g, ""))} autoComplete="one-time-code" /></div>
                  <button type="submit" className="btn btn-ghost">Make new recovery codes</button>
                </div>
              </form>
            )}
            {user.totp_enabled ? (
              user.totp_required ? <p className="text-muted">Your administrator requires 2FA on this account, so it can't be turned off.</p> : (
                <form onSubmit={disable2fa}>
                  <p className="text-muted" style={{ marginBottom: 12 }}>To turn it off, confirm with your password and a current code.</p>
                  <div className="grid-2">
                    <div className="form-group"><label htmlFor="o-pw">Password</label><input id="o-pw" type="password" required value={off.password} onChange={(e) => setOff({ ...off, password: e.target.value })} autoComplete="current-password" /></div>
                    <div className="form-group"><label htmlFor="o-code">6-digit code</label><input id="o-code" inputMode="numeric" required maxLength={6} pattern="\d{6}" value={off.code} onChange={(e) => setOff({ ...off, code: e.target.value.replace(/\D/g, "") })} autoComplete="one-time-code" /></div>
                  </div>
                  <div className="panel-actions"><button type="submit" className="btn btn-danger">Turn off 2FA</button></div>
                </form>
              )
            ) : setup ? (
              <form onSubmit={confirmSetup}>
                <div style={{ display: "flex", gap: 16, alignItems: "center", flexWrap: "wrap", marginBottom: 14 }}>
                  <img src={`data:image/svg+xml;utf8,${encodeURIComponent(setup.qr_svg)}`} alt="2FA QR code" width={150} height={150}
                       style={{ background: "#fff", borderRadius: 12, padding: 6 }} />
                  <div style={{ minWidth: 0, flex: 1 }}>
                    <p className="text-muted" style={{ marginBottom: 6 }}>Scan with Google Authenticator, Microsoft Authenticator or similar, or type this key:</p>
                    <code className="mono" style={{ wordBreak: "break-all" }}>{setup.secret}</code>
                  </div>
                </div>
                <div className="form-group"><label htmlFor="s-code">Code from the app</label>
                  <input id="s-code" inputMode="numeric" required maxLength={6} pattern="\d{6}" value={code} onChange={(e) => setCode(e.target.value.replace(/\D/g, ""))} autoComplete="one-time-code" /></div>
                <div className="panel-actions">
                  <button type="button" className="btn btn-ghost" onClick={() => setSetup(null)}>Cancel</button>
                  <button type="submit" className="btn btn-primary">Turn on 2FA</button>
                </div>
              </form>
            ) : (
              <div className="panel-actions" style={{ justifyContent: "flex-start" }}><button className="btn btn-primary" onClick={startSetup}>Set up 2FA</button></div>
            )}
          </div>
        </div>

        <div className="st-col">
          <div className="panel" style={{ textAlign: "center" }}>
            <div className="panel-head"><div className="panel-title">Photo</div></div>
            {photo ? <img src={photo} alt="" width={128} height={128} style={{ borderRadius: "50%", objectFit: "cover" }} />
              : <span className="avatar avatar-initial" style={{ width: 128, height: 128, fontSize: 52 }}>{user.username.slice(0, 1).toUpperCase()}</span>}
            <div style={{ display: "flex", gap: 8, justifyContent: "center", marginTop: 16, flexWrap: "wrap" }}>
              <label className="btn btn-ghost" style={{ margin: 0, color: "var(--accent)" }}>
                {photo ? "Change photo" : "Upload photo"}
                <input type="file" accept="image/png,image/jpeg,image/webp,image/gif" hidden disabled={busy}
                       onChange={(e) => { const f = e.target.files?.[0]; if (f) uploadPhoto(f); e.target.value = ""; }} />
              </label>
              {photo && <button className="btn btn-danger" onClick={removePhoto}>Remove</button>}
            </div>
            <p className="field-hint">PNG, JPG, WEBP or GIF up to 3 MB. It's cropped to a square.</p>
          </div>
          <SessionsPanel onFlash={sessionFlash} />
          <div className="panel">
            <div className="panel-head"><div className="panel-title">Role</div></div>
            <div className="info-list">
              <div className="info-item"><span className="dotx" style={{ background: user.is_admin ? "var(--g-violet)" : "var(--g-ocean)" }}>{user.is_admin ? "A" : "U"}</span>
                <div><b>{user.is_admin ? "Administrator" : "User"}</b><span>{user.is_admin ? "Full access to everything" : "Access is set by an administrator"}</span></div></div>
            </div>
          </div>
        </div>
      </div>
    </>
  );
}
