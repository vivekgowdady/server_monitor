import { useEffect, useState } from "react";
import { api } from "../lib/api";
import { disablePush, enablePush, pushState, type PushState } from "../lib/pwa";

const STATE_TEXT: Record<PushState, string> = {
  unsupported: "This browser can't show notifications. On iPhone, add InfraPulse to the home screen first (Share → Add to Home Screen), then open it from there.",
  insecure: "Notifications need the app to be opened over https://.",
  denied: "Notifications are blocked for this site. Allow them in the browser's site settings, then come back.",
  off: "Get incident notices on this phone or computer, even when InfraPulse isn't open.",
  on: "This device gets notices from Browser push channels that include you.",
};

/** Profile → Notifications on this device (browser push). */
export default function PushPanel() {
  const [state, setState] = useState<PushState | null>(null);
  const [msg, setMsg] = useState<{ kind: "success" | "danger"; text: string } | null>(null);
  const [busy, setBusy] = useState(false);
  useEffect(() => { pushState().then(setState).catch(() => setState("unsupported")); }, []);

  async function run(fn: () => Promise<unknown>, ok: string) {
    setBusy(true); setMsg(null);
    try { await fn(); setMsg({ kind: "success", text: ok }); }
    catch (e) { setMsg({ kind: "danger", text: e instanceof Error ? e.message : "Something went wrong" }); }
    finally { setBusy(false); setState(await pushState().catch(() => "unsupported" as const)); }
  }

  if (!state) return null;
  return (
    <div className="panel">
      <div className="panel-head"><div><div className="panel-title">Notifications on this device</div>
        <div className="panel-sub">{state === "on" ? "On" : "Off"} for this browser</div></div></div>
      <p className="field-hint" style={{ marginTop: 0 }}>{STATE_TEXT[state]}</p>
      {msg && <div className={`flash ${msg.kind}`}>{msg.text}</div>}
      <div className="panel-actions">
        {state === "off" && <button className="btn btn-primary" disabled={busy} onClick={() => run(enablePush, "Notifications are on for this device.")}>Turn on</button>}
        {state === "on" && <>
          <button className="btn btn-ghost" disabled={busy} onClick={() => run(() => api("/push/test", { method: "POST" }), "Test sent. It should appear in a few seconds.")}>Send a test</button>
          <button className="btn btn-danger" disabled={busy} onClick={() => run(disablePush, "Notifications are off for this device.")}>Turn off</button>
        </>}
      </div>
    </div>
  );
}
