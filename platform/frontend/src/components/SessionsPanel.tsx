/** Signed-in sessions (Profile: your own; Settings → Security: everyone's) and one-time 2FA recovery codes. */
import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "../lib/api";
import { fmtAgo, fmtDateTime } from "../lib/format";

export type SessionRow = { id: string; user_id: number; username?: string; created_at: string | null; last_seen_at: string | null;
  expires_at: string | null; ip: string; user_agent: string; method: string; current: boolean };

/** "Chrome on Windows" from a user-agent string (good enough to recognise a device). */
export function device(ua: string): string {
  if (!ua) return "Unknown device";
  const browser = /Edg\//.test(ua) ? "Edge" : /OPR\/|Opera/.test(ua) ? "Opera" : /Firefox\//.test(ua) ? "Firefox"
    : /Chrome\//.test(ua) ? "Chrome" : /Safari\//.test(ua) ? "Safari" : /curl|python|httpx|okhttp/i.test(ua) ? "Script" : "Browser";
  const os = /Windows/.test(ua) ? "Windows" : /Android/.test(ua) ? "Android" : /iPhone|iPad/.test(ua) ? "iOS"
    : /Mac OS X/.test(ua) ? "macOS" : /Linux/.test(ua) ? "Linux" : "";
  return os ? `${browser} on ${os}` : browser;
}

export function SessionsPanel({ admin = false, onFlash }: { admin?: boolean; onFlash: (kind: "success" | "danger", msg: string) => void }) {
  const [rows, setRows] = useState<SessionRow[] | null>(null);
  const flash = useRef(onFlash);
  flash.current = onFlash;
  const url = admin ? "/security-center/sessions" : "/account/sessions";
  const load = useCallback(() => { api<{ sessions: SessionRow[] }>(url).then((d) => setRows(d.sessions)).catch((e) => flash.current("danger", e.message)); }, [url]);
  useEffect(() => { load(); }, [load]);

  async function act(path: string, ok: string) {
    try { await api(path, { method: "POST" }); flash.current("success", ok); load(); }
    catch (e) { flash.current("danger", e instanceof Error ? e.message : "Could not sign out"); }
  }
  const others = (rows ?? []).filter((r) => !r.current).length;
  return (
    <div className="panel">
      <div className="panel-head"><div><div className="panel-title">{admin ? "Active sessions" : "Where you're signed in"}</div>
        <div className="panel-sub">{admin ? "Every signed-in browser, newest activity first. Signing one out takes effect on its next request."
          : "Sign out a device you don't recognise, or lost."}</div></div>
        {!admin && others > 0 && <button className="btn btn-danger btn-sm" onClick={() => confirm("Sign out every other device?") &&
          act("/account/sessions/revoke-others", "Signed out everywhere else.")}>Sign out other devices</button>}</div>
      {rows === null ? <p className="text-muted">Loading…</p> : rows.length === 0 ? <p className="text-muted">No active sessions.</p> : (
        <div className="table-wrap" style={{ maxHeight: 420, overflowY: "auto" }}><table>
          <thead><tr>{admin && <th>User</th>}<th>Device</th><th>IP</th><th className="hide-mobile">Signed in</th><th>Last active</th><th /></tr></thead>
          <tbody>{rows.map((r) => (
            <tr key={r.id}>
              {admin && <td><b>{r.username}</b></td>}
              <td>{device(r.user_agent)}{r.current && <span className="badge badge-online" style={{ marginLeft: 6 }}>this device</span>}
                <div className="text-muted" style={{ fontSize: 11 }}>{r.method === "google" ? "Google sign-in" : "Password"}</div></td>
              <td className="mono" style={{ fontSize: 12 }}>{r.ip || "—"}</td>
              <td className="hide-mobile text-muted" style={{ whiteSpace: "nowrap" }}>{fmtDateTime(r.created_at)}</td>
              <td style={{ whiteSpace: "nowrap" }}>{fmtAgo(r.last_seen_at)}</td>
              <td style={{ textAlign: "right" }}>{!r.current && <button className="btn btn-ghost btn-sm" style={{ color: "var(--red)" }}
                onClick={() => act(admin ? `/security-center/sessions/${r.id}/revoke` : `/account/sessions/${r.id}/revoke`, "Session signed out.")}>Sign out</button>}</td>
            </tr>))}</tbody>
        </table></div>)}
    </div>
  );
}

/** Shown once, right after the codes are made. */
export function RecoveryCodes({ codes, onDone }: { codes: string[]; onDone?: () => void }) {
  const text = codes.join("\n");
  function download() {
    const a = document.createElement("a");
    a.href = URL.createObjectURL(new Blob([`InfraPulse 2-step verification recovery codes\nEach code works once.\n\n${text}\n`], { type: "text/plain" }));
    a.download = "infrapulse-recovery-codes.txt"; document.body.appendChild(a); a.click(); a.remove();
  }
  return (
    <div className="flash warning" style={{ display: "block", marginBottom: 12 }}>
      <b>Save these recovery codes now.</b> Each one signs you in once if you lose your phone. They won't be shown again.
      <div className="mono" style={{ display: "grid", gridTemplateColumns: "repeat(2, minmax(0, 1fr))", gap: "4px 24px", margin: "12px 0", fontSize: 15 }}>
        {codes.map((c) => <span key={c}>{c}</span>)}
      </div>
      <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
        <button type="button" className="btn btn-ghost btn-sm" onClick={() => navigator.clipboard?.writeText(text)}>Copy</button>
        <button type="button" className="btn btn-ghost btn-sm" onClick={download}>Download</button>
        {onDone && <button type="button" className="btn btn-primary btn-sm" onClick={onDone}>I've saved them</button>}
      </div>
    </div>
  );
}
