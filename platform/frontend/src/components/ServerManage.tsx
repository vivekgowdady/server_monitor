/**
 * Edit / delete a server (admins). Used on the Servers list (each row) and in
 * the server page header. Organization and department group servers on the list.
 */
import { useState, type FormEvent } from "react";
import { api } from "../lib/api";

export type ManagedServer = { table_name: string; system_name: string; location: string; organization?: string | null;
  department?: string | null; status: string };

function Modal({ title, onClose, children }: { title: string; onClose: () => void; children: React.ReactNode }) {
  return (
    <div className="modal-backdrop open" onMouseDown={(e) => { if (e.target === e.currentTarget) onClose(); }}>
      <div className="modal" style={{ width: 560, maxWidth: "calc(100 * var(--vw) - 32px)" }}>
        <div className="modal-title">{title}</div>{children}
      </div>
    </div>
  );
}

/** Text input with suggestions from values already in use. */
export function Suggest({ id, value, onChange, options, placeholder }: { id: string; value: string; onChange: (v: string) => void;
  options: string[]; placeholder?: string }) {
  return (
    <>
      <input id={id} type="text" maxLength={80} list={`${id}-list`} value={value} placeholder={placeholder} autoComplete="off"
             onChange={(e) => onChange(e.target.value)} />
      <datalist id={`${id}-list`}>{options.map((o) => <option key={o} value={o} />)}</datalist>
    </>
  );
}

export function EditServerModal({ server, orgs = [], depts = [], onClose, onSaved }: { server: ManagedServer; orgs?: string[]; depts?: string[];
  onClose: () => void; onSaved: (s: ManagedServer) => void }) {
  const [f, setF] = useState({ system_name: server.system_name, location: server.location,
    organization: server.organization ?? "", department: server.department ?? "" });
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);
  async function save(e: FormEvent) {
    e.preventDefault(); setErr(""); setBusy(true);
    try {
      const r = await api<{ server: ManagedServer }>(`/servers/${server.table_name}`, { method: "PUT", body: f });
      onSaved({ ...server, ...r.server });
    } catch (ex) { setErr(ex instanceof Error ? ex.message : "Could not save"); setBusy(false); }
  }
  return (
    <Modal title={`Edit server: ${server.system_name}`} onClose={onClose}>
      <form onSubmit={save}>
        <div className="grid-2">
          <div className="form-group"><label htmlFor="s-name">Name</label>
            <input id="s-name" type="text" required maxLength={60} value={f.system_name} onChange={(e) => setF({ ...f, system_name: e.target.value })} /></div>
          <div className="form-group"><label htmlFor="s-loc">Location</label>
            <input id="s-loc" type="text" required maxLength={60} value={f.location} onChange={(e) => setF({ ...f, location: e.target.value })} /></div>
          <div className="form-group"><label htmlFor="s-org">Organization</label>
            <Suggest id="s-org" value={f.organization} onChange={(v) => setF({ ...f, organization: v })} options={orgs} placeholder="e.g. Reformmed, City Hospital" /></div>
          <div className="form-group"><label htmlFor="s-dept">Department</label>
            <Suggest id="s-dept" value={f.department} onChange={(v) => setF({ ...f, department: v })} options={depts} placeholder="e.g. Radiology, IT, CCTV" /></div>
        </div>
        <p className="field-hint">Changes how the server is shown and grouped everywhere in InfraPulse. Its data, history and user access stay as
          they are, and the agent keeps reporting normally: nothing needs changing on the machine.</p>
        {err && <div className="flash danger">{err}</div>}
        <div className="modal-footer"><button type="button" className="btn btn-ghost" onClick={onClose}>Cancel</button>
          <button type="submit" className="btn btn-primary" disabled={busy}>Save</button></div>
      </form>
    </Modal>
  );
}

export function DeleteServerModal({ server, onClose, onDeleted }: { server: ManagedServer; onClose: () => void; onDeleted: () => void }) {
  const [confirmName, setConfirmName] = useState("");
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);
  const name = server.system_name;
  async function remove(e: FormEvent) {
    e.preventDefault(); setErr(""); setBusy(true);
    try {
      await api(`/servers/${server.table_name}?confirm=${encodeURIComponent(confirmName)}`, { method: "DELETE" });
      onDeleted();
    } catch (ex) { setErr(ex instanceof Error ? ex.message : "Could not delete"); setBusy(false); }
  }
  return (
    <Modal title={`Delete server: ${name}`} onClose={onClose}>
      <form onSubmit={remove}>
        <div className="flash danger" style={{ display: "block", marginBottom: 12 }}>
          This permanently deletes <b>{name}</b> and <b>all its data</b>: every metric, collected logs, alert overrides, user access
          and automation rules for it. It can't be undone.</div>
        {server.status === "online" && <div className="flash warning" style={{ display: "block", marginBottom: 12 }}>
          Its agent is still running and will <b>add it again as a new server</b> within seconds. To remove it for good, uninstall the
          agent first (Linux: installer <code>--uninstall</code>; Windows: InfraPulse Agent → Uninstall), then delete it here.</div>}
        <div className="form-group"><label htmlFor="s-confirm">Type <b>{name}</b> to confirm</label>
          <input id="s-confirm" type="text" autoComplete="off" value={confirmName} onChange={(e) => setConfirmName(e.target.value)} /></div>
        {err && <div className="flash danger">{err}</div>}
        <div className="modal-footer"><button type="button" className="btn btn-ghost" onClick={onClose}>Cancel</button>
          <button type="submit" className="btn btn-danger" disabled={busy || confirmName !== name}>{busy ? "Deleting…" : "Delete server"}</button></div>
      </form>
    </Modal>
  );
}

/** Server page header buttons. */
export function ServerManage({ server, onChanged, onDeleted }: { server: ManagedServer; onChanged: (s: ManagedServer) => void; onDeleted: () => void }) {
  const [open, setOpen] = useState<"edit" | "delete" | null>(null);
  return (
    <>
      <button type="button" className="btn btn-ghost btn-sm" onClick={() => setOpen("edit")}>Edit</button>
      <button type="button" className="btn btn-danger btn-sm" onClick={() => setOpen("delete")}>Delete</button>
      {open === "edit" && <EditServerModal server={server} onClose={() => setOpen(null)} onSaved={(s) => { setOpen(null); onChanged(s); }} />}
      {open === "delete" && <DeleteServerModal server={server} onClose={() => setOpen(null)} onDeleted={onDeleted} />}
    </>
  );
}
