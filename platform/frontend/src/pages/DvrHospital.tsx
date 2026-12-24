import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { api, ApiError } from "../lib/api";
import { usePoll } from "../lib/poll";
import { fmtAgo, fmtDateTime } from "../lib/format";

type Device = { id: number; name: string; ip: string; port: number; status: string; last_seen: string | null; went_offline: string | null; fail_count: number };
type Location = { id: number; name: string; devices: Device[] };
type Detail = { hospital: { id: number; name: string }; can_manage: boolean; locations: Location[] };

function StatusBadge({ d }: { d: Device }) {
  if (d.status === "online") return <><span className="status-dot online" /><span className="badge badge-online">ONLINE</span></>;
  if (d.status === "offline") return <><span className="status-dot offline" /><span className="badge badge-offline">OFFLINE</span></>;
  return <span className="badge badge-info">CHECKING</span>;
}

function DeviceRow({ d, manage, onChange, onError }: { d: Device; manage: boolean; onChange: () => void; onError: (m: string) => void }) {
  const [edit, setEdit] = useState(false);
  const [f, setF] = useState({ name: d.name, ip: d.ip, port: d.port });

  async function save(e: FormEvent) {
    e.preventDefault();
    try { await api(`/dvr/devices/${d.id}`, { method: "PATCH", body: f }); setEdit(false); onChange(); }
    catch (ex) { onError(ex instanceof Error ? ex.message : "Could not save"); }
  }
  async function remove() {
    if (!confirm(`Remove DVR ${d.name} (${d.ip})?`)) return;
    try { await api(`/dvr/devices/${d.id}`, { method: "DELETE" }); onChange(); }
    catch (ex) { onError(ex instanceof Error ? ex.message : "Could not remove"); }
  }

  if (edit) {
    return (
      <form className="dvr-row" onSubmit={save}>
        <div className="dvr-edit">
          <input aria-label="DVR name" required value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} />
          <input aria-label="IP address" required className="mono" value={f.ip} onChange={(e) => setF({ ...f, ip: e.target.value })} />
          <input aria-label="Port" type="number" min={1} max={65535} required style={{ width: 90 }} value={f.port} onChange={(e) => setF({ ...f, port: Number(e.target.value) })} />
        </div>
        <div style={{ display: "flex", gap: 6 }}>
          <button type="button" className="btn btn-ghost btn-sm" onClick={() => { setEdit(false); setF({ name: d.name, ip: d.ip, port: d.port }); }}>Cancel</button>
          <button type="submit" className="btn btn-primary btn-sm">Save</button>
        </div>
      </form>
    );
  }
  return (
    <div className={`dvr-row${d.status === "offline" ? " is-offline" : ""}`}>
      <div><div className="dvr-name">{d.name}</div><div className="mono text-muted" style={{ fontSize: 12 }}>{d.ip}:{d.port}</div></div>
      <div style={{ display: "flex", alignItems: "center", gap: 6, minWidth: 100 }}><StatusBadge d={d} /></div>
      <div className="text-muted" style={{ fontSize: 12, minWidth: 170 }}
           title={d.status === "offline" ? fmtDateTime(d.went_offline) : fmtDateTime(d.last_seen)}>
        {d.status === "online" && d.last_seen ? `Last seen ${fmtAgo(d.last_seen)}`
          : d.status === "offline" && d.went_offline ? `Offline for ${fmtAgo(d.went_offline).replace(" ago", "")}`
          : d.status !== "online" && d.fail_count > 0 ? `${d.fail_count} failed ping${d.fail_count === 1 ? "" : "s"}` : "—"}
      </div>
      {manage && (
        <div style={{ display: "flex", gap: 6 }}>
          <button className="btn btn-ghost btn-sm" onClick={() => setEdit(true)}>Edit</button>
          <button className="btn btn-danger btn-sm" onClick={remove}>Remove</button>
        </div>
      )}
    </div>
  );
}

export default function DvrHospital() {
  const { hid = "" } = useParams();
  const navigate = useNavigate();
  const [d, setD] = useState<Detail | null>(null);
  const [fatal, setFatal] = useState<{ status: number; msg: string } | null>(null);
  const [error, setError] = useState("");
  const [modal, setModal] = useState<{ kind: "loc" } | { kind: "dvr"; loc: Location } | null>(null);
  const [f, setF] = useState({ name: "", ip: "", port: 80 });

  // `d` inside a memoised callback is always the first render's; a ref knows whether the page has data.
  const loaded = useRef(false);
  useEffect(() => { loaded.current = false; setD(null); setFatal(null); }, [hid]);
  const load = useCallback(() => api<Detail>(`/dvr/hospitals/${hid}`).then((x) => { loaded.current = true; setD(x); setError(""); setFatal(null); })
    .catch((e) => {
      const status = e instanceof ApiError ? e.status : 0;
      if (loaded.current && status !== 403 && status !== 404) setError(e.message);
      else setFatal({ status, msg: e.message });
    }), [hid]);
  usePoll(load, 10000);

  async function submit(e: FormEvent) {
    e.preventDefault();
    if (!modal) return;
    try {
      if (modal.kind === "loc") await api(`/dvr/hospitals/${hid}/locations`, { method: "POST", body: { name: f.name } });
      else await api(`/dvr/locations/${modal.loc.id}/devices`, { method: "POST", body: f });
      setModal(null); load();
    } catch (ex) { setError(ex instanceof Error ? ex.message : "Could not add"); }
  }
  async function deleteLocation(l: Location) {
    if (!confirm(`Delete location '${l.name}'${l.devices.length ? ` and its ${l.devices.length} DVR(s)` : ""}?`)) return;
    try { await api(`/dvr/locations/${l.id}`, { method: "DELETE" }); load(); }
    catch (ex) { setError(ex instanceof Error ? ex.message : "Could not delete"); }
  }
  async function deleteHospital() {
    if (!d || !confirm(`Delete hospital '${d.hospital.name}' with all its locations and DVRs?`)) return;
    try { await api(`/dvr/hospitals/${hid}`, { method: "DELETE" }); navigate("/dvr"); }
    catch (ex) { setError(ex instanceof Error ? ex.message : "Could not delete"); }
  }

  if (fatal) return (
    <div className="panel"><div className="empty-chart">
      <b>{fatal.status === 403 ? "No access" : fatal.status === 404 ? "Hospital not found" : "Could not load hospital"}</b>{fatal.msg}
      <Link to="/dvr" className="btn btn-ghost btn-sm" style={{ marginTop: 10 }}>Back to DVR Monitor</Link>
    </div></div>
  );
  if (!d) return <div className="text-muted">Loading…</div>;

  const devices = d.locations.flatMap((l) => l.devices);
  const online = devices.filter((x) => x.status === "online").length;
  const offline = devices.filter((x) => x.status === "offline").length;
  return (
    <>
      <Link to="/dvr" className="sd-back">← All hospitals</Link>
      <div className="page-header">
        <div><h1>{d.hospital.name}</h1><p>{d.locations.length} location{d.locations.length === 1 ? "" : "s"} • {devices.length} DVR{devices.length === 1 ? "" : "s"} · refreshes every 10s</p></div>
        {d.can_manage && (
          <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
            <button className="btn btn-ghost btn-sm" onClick={() => { setF({ name: "", ip: "", port: 80 }); setModal({ kind: "loc" }); }}>+ Add location</button>
            <button className="btn btn-danger btn-sm" onClick={deleteHospital}>Delete hospital</button>
          </div>
        )}
      </div>
      {error && <div className="flash-messages"><div className="flash danger">{error}</div></div>}

      <div className="stat-grid">
        <div className="stat-card total"><div className="stat-value" style={{ color: "var(--accent)" }}>{devices.length}</div><div className="stat-label">Total DVRs</div></div>
        <div className="stat-card online"><div className="stat-value" style={{ color: "var(--green)" }}>{online}</div><div className="stat-label">Online</div></div>
        <div className="stat-card offline"><div className="stat-value" style={{ color: "var(--red)" }}>{offline}</div><div className="stat-label">Offline</div></div>
        <div className="stat-card warning"><div className="stat-value" style={{ color: "var(--yellow)" }}>{d.locations.length}</div><div className="stat-label">Locations</div></div>
      </div>

      {d.locations.length === 0 ? (
        <div className="card" style={{ textAlign: "center", padding: 40 }}>
          <div style={{ fontWeight: 600, marginBottom: 6 }}>No locations yet</div>
          <p className="text-muted" style={{ fontSize: 13, marginBottom: 16 }}>Add a location to start adding DVRs.</p>
          {d.can_manage && <button className="btn btn-primary" onClick={() => { setF({ name: "", ip: "", port: 80 }); setModal({ kind: "loc" }); }}>Add location</button>}
        </div>
      ) : d.locations.map((l) => {
        const on = l.devices.filter((x) => x.status === "online").length;
        const off = l.devices.filter((x) => x.status === "offline").length;
        return (
          <div key={l.id} className="loc-section">
            <div className="loc-header">
              <div>
                <div style={{ fontWeight: 600, fontSize: 14 }}>{l.name}</div>
                <div style={{ fontSize: 11, color: "var(--text-muted)", marginTop: 2 }}>
                  <span style={{ color: "var(--green)" }}>{on}</span> online • <span style={{ color: "var(--red)" }}>{off}</span> offline
                </div>
              </div>
              {d.can_manage && (
                <div style={{ display: "flex", gap: 6 }}>
                  <button className="btn btn-ghost btn-sm" onClick={() => { setF({ name: "", ip: "", port: 80 }); setModal({ kind: "dvr", loc: l }); }}>+ Add DVR</button>
                  <button className="btn btn-danger btn-sm" onClick={() => deleteLocation(l)}>Delete</button>
                </div>
              )}
            </div>
            {l.devices.length === 0
              ? <div style={{ padding: 20, textAlign: "center", color: "var(--text-muted)", fontSize: 13 }}>No DVRs in this location yet.</div>
              : l.devices.map((x) => <DeviceRow key={x.id} d={x} manage={d.can_manage} onChange={load} onError={setError} />)}
          </div>
        );
      })}

      {modal && (
        <div className="modal-backdrop open" onMouseDown={(e) => { if (e.target === e.currentTarget) setModal(null); }}>
          <form className="modal" onSubmit={submit}>
            <div className="modal-title">{modal.kind === "loc" ? "Add location" : `Add DVR to ${modal.loc.name}`}</div>
            <div className="form-group"><label htmlFor="m-name">{modal.kind === "loc" ? "Location name" : "DVR name"}</label>
              <input id="m-name" required autoFocus value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })}
                     placeholder={modal.kind === "loc" ? "Ground Floor / Bangalore" : "DVR-01"} /></div>
            {modal.kind === "dvr" && (
              <div className="grid-2">
                <div className="form-group"><label htmlFor="m-ip">IP address or hostname</label>
                  <input id="m-ip" required className="mono" value={f.ip} onChange={(e) => setF({ ...f, ip: e.target.value })} placeholder="192.168.1.100" /></div>
                <div className="form-group"><label htmlFor="m-port">Port</label>
                  <input id="m-port" type="number" min={1} max={65535} required value={f.port} onChange={(e) => setF({ ...f, port: Number(e.target.value) })} />
                  <div className="field-hint">The checker tests a TCP connection to this port (80 for the web UI, 554 for RTSP).</div></div>
              </div>
            )}
            <div className="modal-footer">
              <button type="button" className="btn btn-ghost" onClick={() => setModal(null)}>Cancel</button>
              <button type="submit" className="btn btn-primary">Add</button>
            </div>
          </form>
        </div>
      )}
    </>
  );
}
