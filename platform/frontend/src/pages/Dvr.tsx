import { useCallback, useEffect, useState, type FormEvent } from "react";
import { Link, useNavigate } from "react-router-dom";
import Icon from "../components/Icon";
import { api } from "../lib/api";

type Hospital = { id: number; name: string; loc_count: number; total: number; online: number; offline: number };
type DvrSettings = { ping_interval_sec: number; alerts_enabled: boolean; alert_emails: string[] };
type Overview = {
  hospitals: Hospital[]; summary: { total: number; online: number; offline: number; unknown: number };
  can_manage: boolean; settings?: DvrSettings;
};

function SettingsModal({ onClose, onSaved }: { onClose: () => void; onSaved: (m: string) => void }) {
  const [s, setS] = useState<(DvrSettings & { recipients: { email: string; label: string }[] }) | null>(null);
  const [err, setErr] = useState("");
  useEffect(() => { api<typeof s>("/dvr/settings").then(setS).catch((e) => setErr(e.message)); }, []);

  async function submit(e: FormEvent) {
    e.preventDefault();
    if (!s) return;
    try {
      await api("/dvr/settings", { method: "PUT", body: { ping_interval_sec: s.ping_interval_sec, alerts_enabled: s.alerts_enabled, alert_emails: s.alert_emails } });
      onSaved("DVR settings saved.");
    } catch (ex) { setErr(ex instanceof Error ? ex.message : "Could not save"); }
  }
  // Recipients saved earlier may not be in the address book any more; still show them.
  const options = s ? [...new Set([...s.recipients.map((r) => r.email), ...s.alert_emails])] : [];
  const label = (e: string) => s?.recipients.find((r) => r.email === e)?.label;

  return (
    <div className="modal-backdrop open" onMouseDown={(e) => { if (e.target === e.currentTarget) onClose(); }}>
      <form className="modal" onSubmit={submit}>
        <div className="modal-title">DVR settings</div>
        {!s ? <p className="text-muted">{err || "Loading…"}</p> : (
          <>
            <div className="form-group">
              <label htmlFor="d-int">Ping interval (seconds)</label>
              <input id="d-int" type="number" min={10} max={3600} required value={s.ping_interval_sec}
                     onChange={(e) => setS({ ...s, ping_interval_sec: Number(e.target.value) })} />
              <div className="field-hint">How often the background checker pings each DVR. Default 30s, minimum 10s.</div>
            </div>
            <label className="toggle-wrap" style={{ margin: "4px 0 16px", color: "var(--text)", fontSize: 13 }}>
              <span className="toggle"><input type="checkbox" checked={s.alerts_enabled}
                onChange={(e) => setS({ ...s, alerts_enabled: e.target.checked })} /><span className="toggle-slider" /></span>
              Send email when a DVR goes offline or comes back
            </label>
            <div className="form-group">
              <label>Alert recipients</label>
              <div className="recipient-picker">
                {options.map((e) => (
                  <label key={e} className="recipient-chip">
                    <input type="checkbox" checked={s.alert_emails.includes(e)}
                           onChange={() => setS({ ...s, alert_emails: s.alert_emails.includes(e) ? s.alert_emails.filter((x) => x !== e) : [...s.alert_emails, e] })} />
                    {label(e) ? `${label(e)} · ${e}` : e}
                  </label>
                ))}
                {options.length === 0 && <span className="recipient-picker-empty">No recipients yet. Add them in <Link to="/settings#recipients">Settings → Alert recipients</Link>.</span>}
              </div>
            </div>
          </>
        )}
        {err && s && <div className="flash danger">{err}</div>}
        <div className="modal-footer">
          <button type="button" className="btn btn-ghost" onClick={onClose}>Cancel</button>
          <button type="submit" className="btn btn-primary" disabled={!s}>Save settings</button>
        </div>
      </form>
    </div>
  );
}

export default function Dvr() {
  const navigate = useNavigate();
  const [d, setD] = useState<Overview | null>(null);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [modal, setModal] = useState<"hosp" | "settings" | null>(null);
  const [name, setName] = useState("");

  const load = useCallback(() => api<Overview>("/dvr").then((x) => { setD(x); setError(""); }).catch((e) => setError(e.message)), []);
  useEffect(() => { load(); const t = setInterval(load, 15000); return () => clearInterval(t); }, [load]);

  async function addHospital(e: FormEvent) {
    e.preventDefault();
    try {
      const r = await api<{ id: number }>("/dvr/hospitals", { method: "POST", body: { name } });
      navigate(`/dvr/${r.id}`);
    } catch (ex) { setError(ex instanceof Error ? ex.message : "Could not add"); setModal(null); }
  }

  const s = d?.summary;
  const pct = (n: number) => (s?.total ? (n / s.total) * 100 : 0);
  return (
    <>
      <div className="page-header">
        <div><h1>DVR Monitor</h1><p>Hospital-wise DVR online/offline status{d?.settings ? `. Pinged every ${d.settings.ping_interval_sec}s` : ""}</p></div>
        {d?.can_manage && (
          <div style={{ display: "flex", gap: 8 }}>
            <button className="btn btn-ghost btn-sm" onClick={() => setModal("settings")}><Icon name="settings" size={15} />Settings</button>
            <button className="btn btn-primary btn-sm" onClick={() => { setName(""); setModal("hosp"); }}>+ Add hospital</button>
          </div>
        )}
      </div>
      {notice && <div className="flash-messages"><div className="flash success">{notice}</div></div>}
      {error && <div className="flash-messages"><div className="flash danger">{error}</div></div>}
      {d?.settings && !d.settings.alerts_enabled && (
        <div className="flash-messages"><div className="flash warning">DVR alert emails are turned off.</div></div>
      )}

      <div className="kpi-grid">
        <div className="kpi k-ocean"><div className="kpi-top"><span className="kpi-label">Total DVRs</span><span className="kpi-icon"><Icon name="servers" /></span></div>
          <div className="kpi-value">{s?.total ?? "–"}</div><div className="kpi-sub">{d?.hospitals.length ?? 0} hospital{d?.hospitals.length === 1 ? "" : "s"}</div></div>
        <div className="kpi k-mint"><div className="kpi-top"><span className="kpi-label">Online</span><span className="kpi-icon"><Icon name="home" /></span></div>
          <div className="kpi-value">{s?.online ?? "–"}</div><div className="kpi-bar"><i style={{ width: `${pct(s?.online ?? 0)}%` }} /></div></div>
        <div className="kpi k-red"><div className="kpi-top"><span className="kpi-label">Offline</span><span className="kpi-icon"><Icon name="incident" /></span></div>
          <div className="kpi-value">{s?.offline ?? "–"}</div><div className="kpi-sub">not answering on their port</div></div>
        <div className="kpi k-sunset"><div className="kpi-top"><span className="kpi-label">Checking</span><span className="kpi-icon"><Icon name="dot" /></span></div>
          <div className="kpi-value">{s?.unknown ?? "–"}</div><div className="kpi-sub">not pinged yet</div></div>
      </div>

      {d && d.hospitals.length === 0 ? (
        <div className="card" style={{ textAlign: "center", padding: 48 }}>
          <div style={{ fontWeight: 600, fontSize: 16, marginBottom: 6 }}>No hospitals yet</div>
          <p className="text-muted" style={{ fontSize: 13, marginBottom: d.can_manage ? 20 : 0 }}>
            {d.can_manage ? "Create a hospital to start monitoring DVRs." : "No hospitals have been shared with your account."}</p>
          {d.can_manage && <button className="btn btn-primary" onClick={() => setModal("hosp")}>+ Add hospital</button>}
        </div>
      ) : (
        <div className="grid-3">
          {d?.hospitals.map((h) => (
            <Link key={h.id} to={`/dvr/${h.id}`} className="card hosp-card"
                  style={h.offline ? { borderColor: "color-mix(in srgb,var(--red) 45%,transparent)" } : undefined}>
              <div style={{ fontSize: 16, fontWeight: 700, marginBottom: 6, fontFamily: "var(--font-head)" }}>{h.name}</div>
              <div className="text-muted" style={{ fontSize: 12, marginBottom: 10 }}>{h.loc_count} location{h.loc_count === 1 ? "" : "s"} • {h.total} DVRs</div>
              <div style={{ display: "flex", gap: 12, marginBottom: 8, fontSize: 13 }}>
                <span style={{ color: "var(--green)" }}>● {h.online} online</span>
                <span style={{ color: "var(--red)" }}>● {h.offline} offline</span>
              </div>
              {h.total > 0 && <div className="progress-bar"><div className="progress-fill green" style={{ width: `${(h.online / h.total) * 100}%` }} /></div>}
            </Link>
          ))}
        </div>
      )}

      {modal === "hosp" && (
        <div className="modal-backdrop open" onMouseDown={(e) => { if (e.target === e.currentTarget) setModal(null); }}>
          <form className="modal" onSubmit={addHospital}>
            <div className="modal-title">Add hospital</div>
            <div className="form-group"><label htmlFor="h-name">Hospital name</label>
              <input id="h-name" required autoFocus value={name} onChange={(e) => setName(e.target.value)} placeholder="Kangaroo Care Bangalore" /></div>
            <div className="modal-footer">
              <button type="button" className="btn btn-ghost" onClick={() => setModal(null)}>Cancel</button>
              <button type="submit" className="btn btn-primary">Create</button>
            </div>
          </form>
        </div>
      )}
      {modal === "settings" && <SettingsModal onClose={() => setModal(null)} onSaved={(m) => { setModal(null); setNotice(m); load(); }} />}
    </>
  );
}
