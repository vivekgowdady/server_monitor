/** Server page header (admins): rename / move a server, or delete it with all its data. */
import { useState, type FormEvent } from "react";
import { useNavigate } from "react-router-dom";
import { api } from "../lib/api";

type Props = { table: string; name: string; location: string; online: boolean; onRenamed: (name: string, location: string) => void };

function Modal({ title, onClose, children }: { title: string; onClose: () => void; children: React.ReactNode }) {
  return (
    <div className="modal-backdrop open" onMouseDown={(e) => { if (e.target === e.currentTarget) onClose(); }}>
      <div className="modal" style={{ width: 520, maxWidth: "calc(100vw - 32px)" }}>
        <div className="modal-title">{title}</div>{children}
      </div>
    </div>
  );
}

export function ServerManage({ table, name, location, online, onRenamed }: Props) {
  const nav = useNavigate();
  const [open, setOpen] = useState<"edit" | "delete" | null>(null);
  const [f, setF] = useState({ system_name: name, location });
  const [confirmName, setConfirmName] = useState("");
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);

  async function save(e: FormEvent) {
    e.preventDefault(); setErr(""); setBusy(true);
    try {
      await api(`/servers/${table}`, { method: "PUT", body: f });
      onRenamed(f.system_name.trim(), f.location.trim());
      setOpen(null);
    } catch (ex) { setErr(ex instanceof Error ? ex.message : "Could not save"); }
    finally { setBusy(false); }
  }
  async function remove(e: FormEvent) {
    e.preventDefault(); setErr(""); setBusy(true);
    try {
      await api(`/servers/${table}?confirm=${encodeURIComponent(confirmName)}`, { method: "DELETE" });
      nav("/servers", { replace: true });
    } catch (ex) { setErr(ex instanceof Error ? ex.message : "Could not delete"); setBusy(false); }
  }
  const close = () => { setOpen(null); setErr(""); setConfirmName(""); setF({ system_name: name, location }); };

  return (
    <>
      <button type="button" className="btn btn-ghost btn-sm" onClick={() => setOpen("edit")}>Edit</button>
      <button type="button" className="btn btn-danger btn-sm" onClick={() => setOpen("delete")}>Delete</button>

      {open === "edit" && (
        <Modal title={`Edit server: ${name}`} onClose={close}>
          <form onSubmit={save}>
            <div className="grid-2">
              <div className="form-group"><label htmlFor="s-name">Name</label>
                <input id="s-name" type="text" required maxLength={60} value={f.system_name} onChange={(e) => setF({ ...f, system_name: e.target.value })} /></div>
              <div className="form-group"><label htmlFor="s-loc">Location</label>
                <input id="s-loc" type="text" required maxLength={60} value={f.location} onChange={(e) => setF({ ...f, location: e.target.value })} /></div>
            </div>
            <p className="field-hint">Changes how the server is shown everywhere in InfraPulse (lists, alerts, reports). Its data, history and
              user access stay as they are, and the agent keeps reporting normally: nothing needs changing on the machine.</p>
            {err && <div className="flash danger">{err}</div>}
            <div className="modal-footer"><button type="button" className="btn btn-ghost" onClick={close}>Cancel</button>
              <button type="submit" className="btn btn-primary" disabled={busy}>Save</button></div>
          </form>
        </Modal>
      )}

      {open === "delete" && (
        <Modal title={`Delete server: ${name}`} onClose={close}>
          <form onSubmit={remove}>
            <div className="flash danger" style={{ display: "block", marginBottom: 12 }}>
              This permanently deletes <b>{name}</b> and <b>all its data</b>: every metric, collected logs, alert overrides, user access
              and automation rules for it. It can't be undone.</div>
            {online && <div className="flash warning" style={{ display: "block", marginBottom: 12 }}>
              Its agent is still running and will <b>add it again as a new server</b> within seconds. To remove it for good, uninstall the
              agent first (Linux: installer <code>--uninstall</code>; Windows: InfraPulse Agent → Uninstall), then delete it here.</div>}
            <div className="form-group"><label htmlFor="s-confirm">Type <b>{name}</b> to confirm</label>
              <input id="s-confirm" type="text" autoComplete="off" value={confirmName} onChange={(e) => setConfirmName(e.target.value)} /></div>
            {err && <div className="flash danger">{err}</div>}
            <div className="modal-footer"><button type="button" className="btn btn-ghost" onClick={close}>Cancel</button>
              <button type="submit" className="btn btn-danger" disabled={busy || confirmName !== name}>{busy ? "Deleting…" : "Delete server"}</button></div>
          </form>
        </Modal>
      )}
    </>
  );
}
