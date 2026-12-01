import { useCallback, useEffect, useState, type FormEvent } from "react";
import { Link } from "react-router-dom";
import { api } from "../lib/api";
import { fmtAgo, fmtDateTime } from "../lib/format";

type Token = { id: number; prefix: string; note: string; expires_at: string; uses: number; max_uses: number; state: string; last_used_at: string | null; token?: string };
type Agent = { table_name: string; system_name: string; location: string; os_type: string | null; hostname: string | null;
  public_ip: string | null; registered_at: string | null; last_seen: string | null; status: string };
type Data = { agents: Agent[]; ingest_url: string; ingest_url_saved: string; windows_build: boolean; windows_size_mb: number | null; tokens: Token[] };

function CopyBox({ text, label }: { text: string; label?: string }) {
  const [done, setDone] = useState(false);
  async function copy() {
    try { await navigator.clipboard.writeText(text); }
    catch {
      const t = document.createElement("textarea"); t.value = text; document.body.appendChild(t); t.select(); document.execCommand("copy"); t.remove();
    }
    setDone(true); setTimeout(() => setDone(false), 1500);
  }
  return (
    <div style={{ marginBottom: 12 }}>
      {label && <label>{label}</label>}
      <div style={{ display: "flex", gap: 8, alignItems: "stretch" }}>
        <pre className="mono" style={{ flex: 1, margin: 0, padding: "10px 12px", background: "var(--bg3)", border: "1px solid var(--border)",
          borderRadius: 10, fontSize: 12, whiteSpace: "pre-wrap", wordBreak: "break-all" }}>{text}</pre>
        <button type="button" className="btn btn-ghost btn-sm" style={{ height: "auto" }} onClick={copy}>{done ? "Copied" : "Copy"}</button>
      </div>
    </div>
  );
}

export default function Agents() {
  const [d, setD] = useState<Data | null>(null);
  const [flash, setFlash] = useState<{ kind: string; msg: string } | null>(null);
  const [os, setOs] = useState<"linux" | "windows">("linux");
  const [fresh, setFresh] = useState<Token | null>(null);
  const [tf, setTf] = useState({ note: "", expires_hours: 24, max_uses: 10 });
  const [location, setLocation] = useState("");
  const [ingest, setIngest] = useState("");

  const load = useCallback(() => api<Data>("/agents").then((x) => { setD(x); setIngest(x.ingest_url_saved); })
    .catch((e) => setFlash({ kind: "danger", msg: e.message })), []);
  useEffect(() => { load(); const t = setInterval(load, 30000); return () => clearInterval(t); }, [load]);

  async function createToken(e: FormEvent) {
    e.preventDefault();
    try { setFresh(await api<Token>("/agents/tokens", { method: "POST", body: tf })); load(); }
    catch (ex) { setFlash({ kind: "danger", msg: ex instanceof Error ? ex.message : "Could not create token" }); }
  }
  async function saveIngest(e: FormEvent) {
    e.preventDefault();
    try { await api("/agents/settings", { method: "PUT", body: { ingest_url: ingest } }); setFlash({ kind: "success", msg: "Saved." }); load(); }
    catch (ex) { setFlash({ kind: "danger", msg: ex instanceof Error ? ex.message : "Could not save" }); }
  }

  const origin = window.location.origin;
  const token = fresh?.token ?? "<INSTALL_TOKEN>";
  const loc = location.trim() ? ` --location "${location.trim().replace(/"/g, "")}"` : "";
  const linux = `curl -fsSL ${origin}/api/agent/install.sh | sudo bash -s -- --url ${origin} --token ${token}${loc}`;
  const linuxRemove = `curl -fsSL ${origin}/api/agent/install.sh | sudo bash -s -- --uninstall`;
  const winSilent = `InfraPulseAgent.exe --enroll --url ${origin} --token ${token}${loc} --server-mode`;
  const online = d?.agents.filter((a) => a.status === "online").length ?? 0;

  return (
    <>
      <div className="page-header">
        <div><h1>Agents</h1><p>Install the monitoring agent on Linux or Windows machines. Each one appears under Servers within a minute.</p></div>
        <Link to="/settings" className="btn btn-ghost btn-sm">← Settings</Link>
      </div>
      {flash && <div className="flash-messages"><div className={`flash ${flash.kind}`}>{flash.msg}</div></div>}

      <div className="st-grid">
        <div className="st-col">
          <div className="panel">
            <div className="panel-head"><div><div className="panel-title">1 · Create an install token</div>
              <div className="panel-sub">The installer swaps it for the agent key, so the key itself never appears in a command.</div></div></div>
            <form onSubmit={createToken} className="grid-3" style={{ alignItems: "end" }}>
              <div className="form-group" style={{ margin: 0 }}><label htmlFor="t-note">Note</label><input id="t-note" maxLength={200} value={tf.note} onChange={(e) => setTf({ ...tf, note: e.target.value })} placeholder="Hospital rollout" /></div>
              <div className="form-group" style={{ margin: 0 }}><label htmlFor="t-h">Valid for (hours)</label><input id="t-h" type="number" min={1} max={720} value={tf.expires_hours} onChange={(e) => setTf({ ...tf, expires_hours: Number(e.target.value) })} /></div>
              <div className="form-group" style={{ margin: 0 }}><label htmlFor="t-u">Machines</label><input id="t-u" type="number" min={1} max={1000} value={tf.max_uses} onChange={(e) => setTf({ ...tf, max_uses: Number(e.target.value) })} /></div>
              <button type="submit" className="btn btn-primary" style={{ gridColumn: "1 / -1", justifySelf: "start" }}>Create token</button>
            </form>
            {fresh && (
              <div className="flash success" style={{ marginTop: 14, display: "block" }}>
                <b>Token created.</b> It's filled into the commands below and won't be shown again after you leave this page.
                <CopyBox text={fresh.token!} />
              </div>
            )}
          </div>

          <div className="panel">
            <div className="panel-head"><div><div className="panel-title">2 · Install</div></div>
              <div className="filter-chips">
                <button type="button" className={`fchip${os === "linux" ? " active" : ""}`} onClick={() => setOs("linux")}>Linux</button>
                <button type="button" className={`fchip${os === "windows" ? " active" : ""}`} onClick={() => setOs("windows")}>Windows</button>
              </div></div>
            <div className="form-group"><label htmlFor="a-loc">Location (optional)</label>
              <input id="a-loc" value={location} onChange={(e) => setLocation(e.target.value)} placeholder="e.g. Vatika, BLR data centre" maxLength={60} /></div>
            {os === "linux" ? (
              <>
                <CopyBox label="Run on the server (as a user with sudo)" text={linux} />
                <p className="field-hint">Works on Ubuntu/Debian, RHEL/CentOS/Rocky/Alma/Fedora/Amazon Linux, SUSE, Alpine and Arch. It installs Python if needed,
                  puts the agent in <code>/opt/infrapulse-agent</code>, and runs it as the <code>infrapulse-agent</code> service (systemd or OpenRC). The machine name
                  is the server's hostname; add <code>--name web-01</code> to choose one. Running it again upgrades the agent.</p>
                <CopyBox label="Uninstall" text={linuxRemove} />
              </>
            ) : (
              <>
                {d?.windows_build ? (
                  <a className="btn btn-primary" href="/api/agent/windows" download>⬇ Download InfraPulseAgent.exe ({d.windows_size_mb} MB)</a>
                ) : (
                  <div className="flash warning">The Windows app hasn't been built on this server yet. Run <code>python agent/build_windows.py</code> on a Windows machine with the repo.</div>
                )}
                <ol style={{ margin: "14px 0 14px 18px", lineHeight: 1.8, fontSize: 14 }}>
                  <li>Run <b>InfraPulseAgent.exe</b> on the Windows machine.</li>
                  <li>Enter this address: <code>{origin}</code>, the install token, a computer name and location, then press <b>Connect</b>.</li>
                  <li>It keeps running in the system tray and starts with Windows. Tick <b>Server mode</b> to run it at boot even when nobody is signed in.</li>
                </ol>
                <CopyBox label="Or install silently (run as administrator; for scripts, GPO or RMM tools)" text={winSilent} />
              </>
            )}
          </div>
        </div>

        <div className="st-col">
          <form className="panel" onSubmit={saveIngest}>
            <div className="panel-head"><div><div className="panel-title">Where agents send data</div>
              <div className="panel-sub">The ingest API address agents can reach. Leave blank to use this server on port 8000.</div></div></div>
            <div className="form-group"><label htmlFor="i-url">Ingest URL</label>
              <input id="i-url" value={ingest} onChange={(e) => setIngest(e.target.value)} placeholder={d?.ingest_url ?? "http://monitor.example.com:8000"} /></div>
            <p className="field-hint" style={{ marginTop: -8 }}>Currently: <code>{d?.ingest_url}</code></p>
            <div className="panel-actions"><button type="submit" className="btn btn-primary">Save</button></div>
          </form>

          <div className="panel">
            <div className="panel-head"><div className="panel-title">Install tokens</div></div>
            {d?.tokens.length ? d.tokens.map((t) => (
              <div key={t.id} className="info-item" style={{ marginBottom: 6 }}>
                <span className="dotx" style={{ background: t.state === "active" ? "var(--g-mint)" : "var(--border-strong)" }}>{t.uses}</span>
                <div style={{ flex: 1 }}><b className="mono">{t.prefix}…</b> {t.note && <span>· {t.note}</span>}
                  <span>{t.state} · {t.uses}/{t.max_uses} used · expires {fmtDateTime(t.expires_at)}</span></div>
                {t.state === "active" && <button className="btn btn-danger btn-sm" onClick={() => api(`/agents/tokens/${t.id}`, { method: "DELETE" }).then(load)}>Revoke</button>}
              </div>
            )) : <p className="text-muted">No tokens yet.</p>}
          </div>
        </div>
      </div>

      <div className="panel">
        <div className="panel-head"><div><div className="panel-title">Installed agents</div><div className="panel-sub">{online} of {d?.agents.length ?? 0} online</div></div></div>
        <div className="table-wrap"><table>
          <thead><tr><th>Machine</th><th>Status</th><th className="hide-mobile">OS</th><th className="hide-mobile">Host / IP</th><th className="hide-mobile">Installed</th><th>Last seen</th></tr></thead>
          <tbody>{d?.agents.map((a) => (
            <tr key={a.table_name}>
              <td><Link to={`/servers/${a.table_name}`} style={{ fontWeight: 600, textDecoration: "none" }}>{a.system_name}</Link><div className="text-muted" style={{ fontSize: 12 }}>{a.location}</div></td>
              <td><span className={`badge ${a.status === "online" ? "badge-online" : "badge-offline"}`}>{a.status}</span></td>
              <td className="hide-mobile">{a.os_type ?? "—"}</td>
              <td className="hide-mobile mono" style={{ fontSize: 12 }}>{a.hostname ?? "—"}<div className="text-muted">{a.public_ip ?? ""}</div></td>
              <td className="hide-mobile text-muted">{a.registered_at ? fmtDateTime(a.registered_at) : "—"}</td>
              <td className="text-muted">{fmtAgo(a.last_seen)}</td>
            </tr>))}
            {d && d.agents.length === 0 && <tr><td colSpan={6} className="text-muted">No agents yet. Follow the steps above.</td></tr>}</tbody>
        </table></div>
      </div>
    </>
  );
}
