import { useCallback, useEffect, useState, type FormEvent } from "react";
import { Link } from "react-router-dom";
import { CopyBox, KeyField, MiniMarkdown } from "../components/Keys";
import { api } from "../lib/api";
import { every } from "../lib/poll";
import { fmtAgo, fmtDateTime } from "../lib/format";

type Agent = { table_name: string; system_name: string; location: string; os_type: string | null; hostname: string | null;
  public_ip: string | null; registered_at: string | null; last_seen: string | null; status: string;
  agent_version?: string | null; updates?: boolean; outdated?: boolean; updating?: boolean; platform?: "linux" | "windows" };
type Data = { agents: Agent[]; ingest_url: string; ingest_url_saved: string; access_key: string; secret_key: string;
  default_interval: number; intervals: number[]; lan_addresses: string[]; windows_build: boolean; windows_size_mb: number | null;
  windows_activity?: string; windows_error?: string; agent_version?: string; windows_version?: string | null };

export const intervalLabel = (s: number) => (s < 60 ? `${s} seconds` : s === 60 ? "1 minute" : `${s / 60} minutes`);
const clean = (v: string) => v.trim().replace(/["'`$\\]/g, "");
const quote = (v: string) => (/^[\w.@-]+$/.test(v) ? v : `"${v}"`);

export default function Agents() {
  const [d, setD] = useState<Data | null>(null);
  const [flash, setFlash] = useState<{ kind: string; msg: string } | null>(null);
  const [os, setOs] = useState<"linux" | "windows">("linux");
  const [ingest, setIngest] = useState("");
  const [defInterval, setDefInterval] = useState(10);
  const [form, setForm] = useState({ name: "", location: "", interval: 10, withSecret: false, accept: true, updates: true });
  const [busy, setBusy] = useState("");
  const [privacy, setPrivacy] = useState("");
  const [host, setHost] = useState("");

  const load = useCallback(() => api<Data>("/agents").then((x) => { setD(x); return x; })
    .catch((e) => { setFlash({ kind: "danger", msg: e.message }); return null; }), []);
  useEffect(() => {
    load().then((x) => {
      if (!x) return;
      setIngest(x.ingest_url_saved); setDefInterval(x.default_interval); setHost(x.lan_addresses[0] ?? "");
      setForm((f) => ({ ...f, interval: x.default_interval }));
    });
    fetch("/api/agent/privacy").then((r) => r.text()).then(setPrivacy).catch(() => setPrivacy(""));
    return every(load, 30000);
  }, [load]);

  async function saveSettings(e: FormEvent) {
    e.preventDefault();
    try {
      await api("/agents/settings", { method: "PUT", body: { ingest_url: ingest, default_interval: defInterval } });
      setFlash({ kind: "success", msg: "Saved." }); setForm((f) => ({ ...f, interval: defInterval })); load();
    } catch (ex) { setFlash({ kind: "danger", msg: ex instanceof Error ? ex.message : "Could not save" }); }
  }

  // "localhost" means the machine running the command, so commands for other
  // machines (or WSL) must use this computer's network address instead.
  const local = ["localhost", "127.0.0.1", "[::1]", "::1"].includes(window.location.hostname);
  const loc = window.location;
  const origin = local && host ? `${loc.protocol}//${host}${loc.port ? `:${loc.port}` : ""}` : loc.origin;
  const server = local && host && d && !d.ingest_url_saved ? `http://${host}:8000` : d?.ingest_url ?? "http://<server>:8000";
  const access = d?.access_key ?? "<ACCESS_KEY>";
  const secret = form.withSecret && d ? d.secret_key : "<SECRET_ACCESS_KEY>";
  const extra = [
    form.name.trim() && `--name ${quote(clean(form.name))}`,
    form.location.trim() && `--location ${quote(clean(form.location))}`,
    `--interval ${form.interval}`,
    form.accept && "--accept-privacy",
  ].filter(Boolean).join(" ");
  const linuxExtra = `${extra} --allow-updates ${form.updates ? "yes" : "no"}`;
  const linux = `curl -fsSL ${origin}/api/agent/install.sh | sudo bash -s -- --url ${origin} --server ${server} --access-key ${access}`
    + `${form.withSecret ? ` --secret-key ${secret}` : ""} ${linuxExtra}`;
  const linuxRemove = `curl -fsSL ${origin}/api/agent/install.sh | sudo bash -s -- --uninstall`;
  const winSilent = `InfraPulseAgent.exe --setup --server ${server} --access-key ${access} --secret-key ${secret} --dashboard ${origin} ${extra} --allow-updates ${form.updates ? "yes" : "no"} --server-mode`;
  const online = d?.agents.filter((a) => a.status === "online").length ?? 0;
  const outdated = d?.agents.filter((a) => a.updates && a.outdated && a.status === "online" && !a.updating) ?? [];

  async function pushUpdate(a: Agent | null) {
    const what = a ? a.system_name : `${outdated.length} server${outdated.length === 1 ? "" : "s"}`;
    const v = a ? (a.platform === "windows" ? d?.windows_version : d?.agent_version) : "the current version";
    if (!window.confirm(`Push agent ${v} to ${what}? The agent checks the signature, swaps itself, restarts, and rolls back if it fails.`)) return;
    setBusy(a?.table_name ?? "all");
    try {
      if (a) {
        await api(`/agents/${a.table_name}/update`, { method: "POST" });
        setFlash({ kind: "success", msg: `Update sent to ${a.system_name}. It installs within about 15 seconds; see Automation → History for the result.` });
      } else {
        const r = await api<{ sent: string[]; skipped: string[] }>("/agents/update-all", { method: "POST" });
        setFlash({ kind: "success", msg: `Update sent to ${r.sent.length} server(s)${r.skipped.length ? `; skipped: ${r.skipped.join(", ")}` : ""}.` });
      }
      load();
    } catch (e) { setFlash({ kind: "danger", msg: e instanceof Error ? e.message : "Could not send the update" }); }
    setBusy("");
  }
  const intervals = d?.intervals ?? [5, 10, 15, 30, 60, 120, 300];

  return (
    <>
      <div className="page-header">
        <div><h1>Agents</h1><p>Install the monitoring agent on Linux or Windows machines. Each one appears under Servers within a minute.</p></div>
        <Link to="/settings#agentkey" className="btn btn-ghost btn-sm">← Settings</Link>
      </div>
      {flash && <div className="flash-messages"><div className={`flash ${flash.kind}`}>{flash.msg}</div></div>}

      <div className="st-grid">
        <div className="st-col">
          <form className="panel" onSubmit={saveSettings}>
            <div className="panel-head"><div><div className="panel-title">1 · Connection details</div>
              <div className="panel-sub">The installer asks for these. The keys are the ones in Settings → Agents.</div></div></div>
            <div className="form-group"><label htmlFor="i-url">Server address (where agents send data)</label>
              <input id="i-url" type="text" value={ingest} onChange={(e) => setIngest(e.target.value)} placeholder={d?.ingest_url ?? "http://monitor.example.com:8000"} />
              <div className="field-hint">Leave blank to use this server on port 8000. Currently: <code>{d?.ingest_url}</code></div></div>
            {d && <KeyField id="a-access" label="Access key" value={d.access_key} />}
            {d && <KeyField id="a-secret" label="Secret access key" value={d.secret_key} secret
                            hint={<>Keep it private. To replace both keys use <Link to="/settings#agentkey">Settings → Agents → Regenerate</Link>.</>} />}
            <div className="form-group"><label htmlFor="i-int">Default reporting interval</label>
              <select id="i-int" value={defInterval} onChange={(e) => setDefInterval(Number(e.target.value))}>
                {intervals.map((v) => <option key={v} value={v}>Every {intervalLabel(v)}{v === 10 ? " (recommended)" : ""}</option>)}
              </select>
              <div className="field-hint">How often agents send data. Each installer can choose its own.</div></div>
            <div className="panel-actions"><button type="submit" className="btn btn-primary">Save</button></div>
          </form>

          <div className="panel">
            <div className="panel-head"><div><div className="panel-title">2 · Install</div></div>
              <div className="filter-chips">
                <button type="button" className={`fchip${os === "linux" ? " active" : ""}`} onClick={() => setOs("linux")}>Linux</button>
                <button type="button" className={`fchip${os === "windows" ? " active" : ""}`} onClick={() => setOs("windows")}>Windows</button>
              </div></div>
            {local && (
              <div className="flash warning" style={{ display: "block", marginBottom: 14 }}>
                You opened InfraPulse as <code>{loc.hostname}</code>, which on another machine means that machine itself
                (in WSL, WSL itself). The commands below use this computer's network address instead.
                {d && d.lan_addresses.length > 0 ? (
                  <div className="form-group" style={{ margin: "10px 0 0" }}>
                    <label htmlFor="a-host">This computer's address</label>
                    <select id="a-host" value={host} onChange={(e) => setHost(e.target.value)}>
                      {d.lan_addresses.map((ip) => <option key={ip} value={ip}>{ip}</option>)}
                    </select>
                    <div className="field-hint">Pick the one the other machine can reach. For WSL on this PC, it's the address WSL's
                      default route points to (<code>ip route show default</code> in WSL).</div>
                  </div>
                ) : <div>Replace <code>localhost</code> with this computer's IP address.</div>}
              </div>
            )}
            <div className="grid-3">
              <div className="form-group"><label htmlFor="a-name">Name (optional)</label>
                <input id="a-name" type="text" value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} placeholder="hostname" maxLength={60} /></div>
              <div className="form-group"><label htmlFor="a-loc">Location (optional)</label>
                <input id="a-loc" type="text" value={form.location} onChange={(e) => setForm({ ...form, location: e.target.value })} placeholder="e.g. BLR data centre" maxLength={60} /></div>
              <div className="form-group"><label htmlFor="a-int">Send data every</label>
                <select id="a-int" value={form.interval} onChange={(e) => setForm({ ...form, interval: Number(e.target.value) })}>
                  {intervals.map((v) => <option key={v} value={v}>{intervalLabel(v)}</option>)}
                </select></div>
            </div>
            <label className="checkbox-row" style={{ display: "flex", gap: 8, alignItems: "center", marginBottom: 6 }}>
              <input type="checkbox" checked={form.accept} onChange={(e) => setForm({ ...form, accept: e.target.checked })} />
              Accept the privacy policy in the command (otherwise the installer shows it and asks)</label>
            <label className="checkbox-row" style={{ display: "flex", gap: 8, alignItems: "center", marginBottom: 14 }}>
              <input type="checkbox" checked={form.withSecret} onChange={(e) => setForm({ ...form, withSecret: e.target.checked })} />
              Put the secret access key in the command (for unattended installs)</label>
            <label className="checkbox-row" style={{ display: "flex", gap: 8, alignItems: "center", marginBottom: 14, marginTop: -8 }}>
              <input type="checkbox" checked={form.updates} onChange={(e) => setForm({ ...form, updates: e.target.checked })} />
              Allow agent updates pushed from here (signed by this server; no need to log in to the machine again)</label>

            {os === "linux" ? (
              <>
                <CopyBox label="Run on the server (as a user with sudo)" text={linux} />
                <p className="field-hint">
                  {form.withSecret ? <><b>The command contains the secret key</b>: don't paste it anywhere public. </>
                    : <>The installer asks for the <b>secret access key</b> (hidden) when it runs. </>}
                  Works on Ubuntu/Debian, RHEL/CentOS/Rocky/Alma/Fedora/Amazon Linux, SUSE, Alpine and Arch. It checks the keys with the server first,
                  installs Python if needed, puts the agent in <code>/opt/infrapulse-agent</code> and runs it as the <code>infrapulse-agent</code> service.
                  Running it again changes the settings or upgrades the agent.</p>
                <CopyBox label="Uninstall" text={linuxRemove} />
              </>
            ) : (
              <>
                {d?.windows_build ? (
                  <a className="btn btn-primary" href="/api/agent/windows" download>⬇ Download InfraPulseAgent.exe ({d.windows_size_mb} MB)</a>
                ) : (
                  d?.windows_activity ? (
                  <div className="flash info">The Windows app is {({ checking: "being fetched", downloading: "downloading", building: "being built" } as Record<string, string>)[d.windows_activity] ?? d.windows_activity} now (it's fetched automatically). Reload this page in a minute.</div>
                ) : (
                  <div className="flash warning">The Windows app isn't on this server yet. It is fetched automatically; reload this page in a minute
                    {d?.windows_error ? <>. The last try said: <code>{d.windows_error}</code></> : "."}</div>
                )
                )}
                <ol style={{ margin: "14px 0 14px 18px", lineHeight: 1.8, fontSize: 14 }}>
                  <li>Run <b>InfraPulseAgent.exe</b>. A setup wizard opens.</li>
                  <li><b>Privacy policy:</b> read and accept it.</li>
                  <li><b>Connection:</b> server address <code>{server}</code>, the access key and the secret access key from above. Press <b>Test connection</b>.</li>
                  <li><b>This computer:</b> name, location and how often to send data ({intervalLabel(form.interval)} suggested).</li>
                  <li><b>Options:</b> start with Windows, or <b>Server mode</b> to run at boot even when nobody is signed in. Then <b>Connect and start</b>.</li>
                </ol>
                <CopyBox label="Or install silently (run as administrator; for scripts, GPO or RMM tools)" text={winSilent} />
                {!form.withSecret && <p className="field-hint">Replace <code>&lt;SECRET_ACCESS_KEY&gt;</code>, or set it in the <code>INFRAPULSE_SECRET_KEY</code> environment variable and leave out <code>--secret-key</code>.</p>}
              </>
            )}
          </div>
        </div>

        <div className="st-col">
          <div className="panel">
            <div className="panel-head"><div><div className="panel-title">Agent privacy policy</div>
              <div className="panel-sub">Shown by both installers, which ask the person installing to accept it.</div></div>
              <a className="btn btn-ghost btn-sm" href="/privacy#agent" target="_blank" rel="noreferrer">Open</a></div>
            <div className="privacy-box">{privacy ? <MiniMarkdown text={privacy} /> : <p className="text-muted">Loading…</p>}</div>
          </div>
          <div className="panel">
            <div className="panel-head"><div><div className="panel-title">How agents connect</div></div></div>
            <div className="info-list">
              <div className="info-item"><span className="dotx" style={{ background: "var(--g-ocean)" }}>1</span><div><b>Server address</b><span>The ingest API, usually this server on port 8000.</span></div></div>
              <div className="info-item"><span className="dotx" style={{ background: "var(--g-violet)" }}>2</span><div><b>Access key + secret access key</b><span>Both are checked on every report. Regenerating them in Settings disconnects every agent until it is updated.</span></div></div>
              <div className="info-item"><span className="dotx" style={{ background: "var(--g-mint)" }}>3</span><div><b>Interval</b><span>Shorter is more detailed; longer uses less network and storage.</span></div></div>
            </div>
          </div>
        </div>
      </div>

      <div className="panel">
        <div className="panel-head"><div><div className="panel-title">Installed agents</div>
          <div className="panel-sub">{online} of {d?.agents.length ?? 0} online · current agent: Linux <span className="mono">{d?.agent_version ?? "—"}</span>,
            Windows <span className="mono">{d?.windows_version ?? "no build yet"}</span></div></div>
          {outdated.length > 0 && <button type="button" className="btn btn-primary btn-sm" disabled={!!busy} onClick={() => pushUpdate(null)}>
            Update all ({outdated.length})</button>}</div>
        <div className="table-wrap"><table>
          <thead><tr><th>Machine</th><th>Status</th><th className="hide-mobile">OS</th><th className="hide-mobile">Host / IP</th><th className="hide-mobile">Installed</th><th>Last seen</th><th>Agent version</th></tr></thead>
          <tbody>{d?.agents.map((a) => (
            <tr key={a.table_name}>
              <td><Link to={`/servers/${a.table_name}`} style={{ fontWeight: 600, textDecoration: "none" }}>{a.system_name}</Link><div className="text-muted" style={{ fontSize: 12 }}>{a.location}</div></td>
              <td><span className={`badge ${a.status === "online" ? "badge-online" : "badge-offline"}`}>{a.status}</span></td>
              <td className="hide-mobile">{a.os_type ?? "—"}</td>
              <td className="hide-mobile mono" style={{ fontSize: 12 }}>{a.hostname ?? "—"}<div className="text-muted">{a.public_ip ?? ""}</div></td>
              <td className="hide-mobile text-muted">{a.registered_at ? fmtDateTime(a.registered_at) : "—"}</td>
              <td className="text-muted">{fmtAgo(a.last_seen)}</td>
              <td><AgentVersion a={a} busy={busy === a.table_name} onUpdate={() => pushUpdate(a)} /></td>
            </tr>))}
            {d && d.agents.length === 0 && <tr><td colSpan={7} className="text-muted">No agents yet. Follow the steps above.</td></tr>}</tbody>
        </table></div>
      </div>
    </>
  );
}

/** Version, and Update when this machine accepts pushed updates and runs older code. */
function AgentVersion({ a, busy, onUpdate }: { a: Agent; busy: boolean; onUpdate: () => void }) {
  const v = <span className="mono" style={{ fontSize: 12 }}>{a.agent_version ?? "—"}</span>;
  if (a.updating) return <>{v}<div className="text-muted" style={{ fontSize: 12 }}>updating…</div></>;
  if (!a.updates) return <>{v}<div className="text-muted" style={{ fontSize: 11 }} title="Re-run the install command on this machine once and allow pushed updates">
    {a.agent_version ? "push updates off" : "older agent: reinstall once"}</div></>;
  if (!a.outdated) return <>{v}<div style={{ fontSize: 11, color: "var(--green)" }}>up to date</div></>;
  return <>{v} <button type="button" className="btn btn-sm btn-primary" style={{ marginLeft: 6 }} disabled={busy || a.status !== "online"}
    title={a.status !== "online" ? "The machine is offline" : "Push the current agent to this machine"} onClick={onUpdate}>{busy ? "Sending…" : "Update"}</button></>;
}
