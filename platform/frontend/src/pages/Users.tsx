import { useCallback, useEffect, useMemo, useState, type FormEvent } from "react";
import Icon from "../components/Icon";
import { api } from "../lib/api";
import { fmtAgo } from "../lib/format";

type PermKey = "can_view_servers" | "can_view_alerts" | "can_view_dvr" | "can_view_dbmon";
type Perms = Record<PermKey, boolean>;
type UserRow = {
  id: number; username: string; email: string; role: string; is_active: boolean;
  totp_enabled: boolean; totp_required: boolean; last_login: string | null; permissions: Perms;
  server_count?: number; server_access?: string[]; hospital_access?: number[];
  role_label?: string; pages?: string[]; custom_pages?: boolean; can_act?: boolean; org_scope?: string[]; dept_scope?: string[];
};
type RoleOpt = { id: string; label: string; description: string; pages: string[]; can_act: boolean };
type PageOpt = { id: string; label: string };
const SERVER_PAGES = ["servers", "apps", "logs", "network", "cloud", "inventory", "capacity", "security", "backups", "automation", "reports", "analytics"];
type ServerOpt = { table_name: string; system_name: string; location: string };
type HospitalOpt = { id: number; name: string };
type ListOut = { users: UserRow[]; me: number; servers: ServerOpt[]; hospitals: HospitalOpt[]; roles: RoleOpt[]; pages: PageOpt[];
  organizations: string[]; departments: string[] };

type Form = {
  username: string; email: string; password: string; role: string;
  is_active: boolean; totp_required: boolean; permissions: Perms;
  server_access: string[]; hospital_access: number[];
  pages: string[]; org_scope: string[]; dept_scope: string[];
};

const EMPTY: Form = {
  username: "", email: "", password: "", role: "user", is_active: true, totp_required: false,
  permissions: { can_view_servers: true, can_view_alerts: true, can_view_dvr: true, can_view_dbmon: false },
  server_access: [], hospital_access: [], pages: [], org_scope: [], dept_scope: [],
};

function Avatar({ name }: { name: string }) {
  return <span className="avatar avatar-initial" style={{ width: 40, height: 40, fontSize: 17 }}>{name.slice(0, 1).toUpperCase()}</span>;
}

function toggleIn<T>(list: T[], v: T): T[] {
  return list.includes(v) ? list.filter((x) => x !== v) : [...list, v];
}

function UserModal({ editing, opts, isMe, onClose, onSaved }: {
  editing: UserRow | null; opts: ListOut; isMe: boolean; onClose: () => void; onSaved: (msg: string) => void;
}) {
  const [f, setF] = useState<Form>(EMPTY);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [loaded, setLoaded] = useState(!editing);
  useEffect(() => {      // a new user starts with the Custom role's pages
    if (!editing) setF((p) => ({ ...p, pages: opts.roles.find((x) => x.id === "viewer")?.pages ?? [], role: "viewer" }));
  }, [editing, opts.roles]);

  useEffect(() => {
    if (!editing) return;
    api<UserRow>(`/users/${editing.id}`).then((u) => {
      setF({
        username: u.username, email: u.email, password: "", role: u.role, is_active: u.is_active,
        totp_required: u.totp_required, permissions: u.permissions,
        server_access: u.server_access ?? [], hospital_access: u.hospital_access ?? [],
        pages: u.pages ?? [], org_scope: u.org_scope ?? [], dept_scope: u.dept_scope ?? [],
      });
      setLoaded(true);
    }).catch((e) => setError(e.message));
  }, [editing]);

  const set = <K extends keyof Form>(k: K, v: Form[K]) => setF((p) => ({ ...p, [k]: v }));
  const admin = f.role === "admin";
  const role = opts.roles.find((x) => x.id === f.role);
  const preset = role?.pages ?? [];
  const custom = f.role !== "user" && (f.pages.length !== preset.length || f.pages.some((p) => !preset.includes(p)));
  const seesServers = f.pages.some((p) => SERVER_PAGES.includes(p));

  async function submit(e: FormEvent) {
    e.preventDefault();
    setBusy(true); setError("");
    try {
      if (editing) {
        await api(`/users/${editing.id}`, { method: "PUT", body: f });
        onSaved(`User '${f.username}' updated.`);
      } else {
        await api("/users", { method: "POST", body: f });
        onSaved(`User '${f.username}' created.`);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not save");
    } finally { setBusy(false); }
  }

  async function reset2fa() {
    if (!editing || !confirm(`Reset 2FA for ${editing.username}? They'll need to set it up again.`)) return;
    try {
      await api(`/users/${editing.id}/reset-2fa`, { method: "POST" });
      onSaved(`2FA reset for '${editing.username}'.`);
    } catch (err) { setError(err instanceof Error ? err.message : "Could not reset 2FA"); }
  }

  return (
    <div className="modal-backdrop open" onMouseDown={(e) => { if (e.target === e.currentTarget) onClose(); }}>
      <form className="modal" style={{ width: 640 }} onSubmit={submit}>
        <div className="modal-title">{editing ? `Edit ${editing.username}` : "Create user"}</div>
        {!loaded ? <p className="text-muted">Loading…</p> : (
          <>
            <div className="grid-2">
              <div className="form-group">
                <label htmlFor="u-name">Username</label>
                <input id="u-name" required minLength={2} value={f.username} onChange={(e) => set("username", e.target.value)} autoComplete="off" />
              </div>
              <div className="form-group">
                <label htmlFor="u-mail">Email</label>
                <input id="u-mail" type="email" required value={f.email} onChange={(e) => set("email", e.target.value)} autoComplete="off" />
              </div>
            </div>
            <div className="grid-2">
              <div className="form-group">
                <label htmlFor="u-pass">{editing ? "New password" : "Password"}</label>
                <input id="u-pass" type="password" minLength={8} required={!editing} value={f.password}
                       placeholder={editing ? "Leave blank to keep" : "At least 8 characters"}
                       onChange={(e) => set("password", e.target.value)} autoComplete="new-password" />
              </div>
              <div className="form-group">
                <label htmlFor="u-role">Role</label>
                <select id="u-role" value={f.role} onChange={(e) => {
                  const r = opts.roles.find((x) => x.id === e.target.value);
                  setF((p) => ({ ...p, role: e.target.value, pages: e.target.value === "user" ? p.pages : r?.pages ?? p.pages }));
                }}>
                  {opts.roles.map((r) => <option key={r.id} value={r.id}>{r.label}{r.id === "admin" ? " (full access)" : ""}</option>)}
                </select>
              </div>
            </div>
            {role && <p className="field-hint" style={{ marginTop: -6 }}>{role.description}{!role.can_act && " Read-only: can't acknowledge incidents or request actions."}</p>}

            <div style={{ display: "flex", gap: 24, flexWrap: "wrap", margin: "4px 0 6px" }}>
              <label className="toggle-wrap" style={{ margin: 0, color: "var(--text)", fontSize: 13 }}>
                <span className="toggle"><input type="checkbox" checked={f.is_active} disabled={isMe}
                  onChange={(e) => set("is_active", e.target.checked)} /><span className="toggle-slider" /></span>
                Active (can sign in)
              </label>
              <label className="toggle-wrap" style={{ margin: 0, color: "var(--text)", fontSize: 13 }}>
                <span className="toggle"><input type="checkbox" checked={f.totp_required}
                  onChange={(e) => set("totp_required", e.target.checked)} /><span className="toggle-slider" /></span>
                Require 2FA
              </label>
            </div>

            {admin ? (
              <p className="field-hint" style={{ marginTop: 12 }}>Super Admins see and manage everything.</p>
            ) : (
              <>
                <div className="section-lbl" style={{ display: "flex", alignItems: "center", gap: 8 }}>Pages this user can open
                  <span className="text-muted" style={{ fontWeight: 500, fontSize: 12 }}>({f.pages.length} of {opts.pages.length})</span>
                  {custom && <><span className="badge badge-warning">changed from {role?.label}</span>
                    <button type="button" className="btn btn-ghost btn-sm" onClick={() => set("pages", preset)}>Reset to role</button></>}
                </div>
                <div className="srv-box" style={{ maxHeight: "none" }}>
                  {opts.pages.map((p) => (
                    <label key={p.id} className="srv-chip">
                      <input type="checkbox" checked={f.pages.includes(p.id)} onChange={() => set("pages", toggleIn(f.pages, p.id))} />
                      {p.label}
                    </label>
                  ))}
                </div>
                <p className="field-hint">Unticked pages disappear from the menu and their data can't be read. Users, Settings, Alerts setup,
                  SQL terminal and AI review are for Super Admins only.</p>

                {seesServers && (opts.organizations.length > 0 || opts.departments.length > 0) && (
                  <>
                    <div className="section-lbl">Whole organizations / departments <span className="text-muted" style={{ fontWeight: 500, fontSize: 12 }}>
                      (every server in them, including ones added later)</span></div>
                    <div className="srv-box">
                      {opts.organizations.map((o) => (
                        <label key={`o-${o}`} className="srv-chip"><input type="checkbox" checked={f.org_scope.includes(o)}
                          onChange={() => set("org_scope", toggleIn(f.org_scope, o))} />{o} <span>organization</span></label>))}
                      {opts.departments.map((d) => (
                        <label key={`d-${d}`} className="srv-chip"><input type="checkbox" checked={f.dept_scope.includes(d)}
                          onChange={() => set("dept_scope", toggleIn(f.dept_scope, d))} />{d} <span>department</span></label>))}
                    </div>
                  </>
                )}

                {seesServers && (
                  <>
                    <div className="section-lbl">Individual servers <span className="text-muted" style={{ fontWeight: 500, fontSize: 12 }}>({f.server_access.length} selected)</span></div>
                    <div className="srv-box">
                      {opts.servers.map((s) => (
                        <label key={s.table_name} className="srv-chip">
                          <input type="checkbox" checked={f.server_access.includes(s.table_name)}
                                 onChange={() => set("server_access", toggleIn(f.server_access, s.table_name))} />
                          {s.system_name} <span>{s.location}</span>
                        </label>
                      ))}
                      {opts.servers.length === 0 && <span className="text-muted">No servers registered yet.</span>}
                    </div>
                  </>
                )}

                {f.pages.includes("dvr") && (
                  <>
                    <div className="section-lbl">Hospitals (DVR) <span className="text-muted" style={{ fontWeight: 500, fontSize: 12 }}>({f.hospital_access.length} selected)</span></div>
                    <div className="srv-box">
                      {opts.hospitals.map((h) => (
                        <label key={h.id} className="srv-chip">
                          <input type="checkbox" checked={f.hospital_access.includes(h.id)}
                                 onChange={() => set("hospital_access", toggleIn(f.hospital_access, h.id))} />
                          {h.name}
                        </label>
                      ))}
                      {opts.hospitals.length === 0 && <span className="text-muted">No hospitals yet.</span>}
                    </div>
                  </>
                )}
              </>
            )}
          </>
        )}

        {error && <div className="flash danger" style={{ marginTop: 14 }}>{error}</div>}
        <div className="modal-footer">
          {editing?.totp_enabled && <button type="button" className="btn btn-ghost" onClick={reset2fa} style={{ marginRight: "auto" }}>Reset 2FA</button>}
          <button type="button" className="btn btn-ghost" onClick={onClose}>Cancel</button>
          <button type="submit" className="btn btn-primary" disabled={busy || !loaded}>{busy ? "Saving…" : editing ? "Save changes" : "Create user"}</button>
        </div>
      </form>
    </div>
  );
}

export default function Users() {
  const [data, setData] = useState<ListOut | null>(null);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [q, setQ] = useState("");
  const [chip, setChip] = useState<"all" | "admin" | "user" | "disabled">("all");
  const [modal, setModal] = useState<{ editing: UserRow | null } | null>(null);

  const load = useCallback(() => api<ListOut>("/users").then(setData).catch((e) => setError(e.message)), []);
  useEffect(() => { load(); }, [load]);

  const users = data?.users ?? [];
  const shown = useMemo(() => users.filter((u) => {
    if (chip === "admin" && u.role !== "admin") return false;
    if (chip === "user" && u.role === "admin") return false;
    if (chip === "disabled" && u.is_active) return false;
    const n = q.trim().toLowerCase();
    return !n || `${u.username} ${u.email}`.toLowerCase().includes(n);
  }), [users, q, chip]);

  async function remove(u: UserRow) {
    if (!confirm(`Delete user '${u.username}'? This can't be undone.`)) return;
    try {
      await api(`/users/${u.id}`, { method: "DELETE" });
      setNotice(`User '${u.username}' deleted.`); setError(""); load();
    } catch (e) { setError(e instanceof Error ? e.message : "Could not delete"); }
  }

  const nAdmin = users.filter((u) => u.role === "admin").length;
  const nActive = users.filter((u) => u.is_active).length;
  const n2fa = users.filter((u) => u.totp_enabled).length;
  const pct = (n: number) => (users.length ? (n / users.length) * 100 : 0);

  return (
    <>
      <div className="page-header">
        <div><h1>Users</h1><p>Manage sign-in accounts, roles, feature permissions and server access</p></div>
        <button className="btn btn-primary" onClick={() => setModal({ editing: null })}>+ Create user</button>
      </div>

      {notice && <div className="flash-messages"><div className="flash success">{notice}</div></div>}
      {error && <div className="flash-messages"><div className="flash danger">{error}</div></div>}

      <div className="kpi-grid users-kpis">
        <div className="kpi k-ocean"><div className="kpi-top"><span className="kpi-label">Total users</span><span className="kpi-icon"><Icon name="users" /></span></div>
          <div className="kpi-value">{users.length}</div><div className="kpi-sub">{users.length - nAdmin} standard</div></div>
        <div className="kpi k-violet"><div className="kpi-top"><span className="kpi-label">Admins</span><span className="kpi-icon"><Icon name="lock" /></span></div>
          <div className="kpi-value">{nAdmin}</div><div className="kpi-sub">full access</div></div>
        <div className="kpi k-mint"><div className="kpi-top"><span className="kpi-label">Active</span><span className="kpi-icon"><Icon name="user" /></span></div>
          <div className="kpi-value">{nActive}</div><div className="kpi-bar"><i style={{ width: `${pct(nActive)}%` }} /></div></div>
        <div className="kpi k-sunset"><div className="kpi-top"><span className="kpi-label">2FA enabled</span><span className="kpi-icon"><Icon name="lock" /></span></div>
          <div className="kpi-value">{n2fa}<small>/ {users.length}</small></div><div className="kpi-bar"><i style={{ width: `${pct(n2fa)}%` }} /></div></div>
        <div className="kpi k-red"><div className="kpi-top"><span className="kpi-label">Disabled</span><span className="kpi-icon"><Icon name="incident" /></span></div>
          <div className="kpi-value">{users.length - nActive}</div><div className="kpi-sub">cannot sign in</div></div>
      </div>

      <div className="panel">
        <div className="toolbar">
          <div className="search">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2"><circle cx="11" cy="11" r="8" /><line x1="21" y1="21" x2="16.65" y2="16.65" /></svg>
            <input type="search" value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search by name or email…" aria-label="Search users" />
          </div>
          <div className="filter-chips">
            {(["all", "admin", "user", "disabled"] as const).map((c) => (
              <button key={c} type="button" className={`fchip${chip === c ? " active" : ""}`} onClick={() => setChip(c)}>
                {c === "all" ? "All" : c === "admin" ? "Admins" : c === "user" ? "Users" : "Disabled"}
              </button>
            ))}
          </div>
        </div>
        <div className="table-wrap">
          <table className="users-table">
            <thead><tr><th>User</th><th>Role</th><th className="hide-mobile">Access</th><th className="hide-mobile">Security</th>
              <th className="hide-mobile">Last sign-in</th><th style={{ textAlign: "right" }}>Actions</th></tr></thead>
            <tbody>
              {shown.map((u) => (
                <tr key={u.id} className={u.is_active ? "" : "inactive"}>
                  <td><div className="u-cell"><Avatar name={u.username} />
                    <div style={{ minWidth: 0 }}>
                      <div className="u-name">{u.username}{u.id === data?.me && <span className="text-muted" style={{ fontWeight: 500, fontSize: 12 }}> (you)</span>}</div>
                      <div className="u-mail">{u.email}</div>
                    </div></div></td>
                  <td>
                    {u.role === "admin" ? <span className="badge badge-admin">Super Admin</span> : <span className="badge badge-info">{u.role_label ?? "User"}</span>}
                    {u.can_act === false && <div className="text-muted" style={{ fontSize: 11 }}>read-only</div>}
                    {!u.is_active && <> <span className="badge badge-offline">Disabled</span></>}
                  </td>
                  <td className="hide-mobile">
                    {u.role === "admin" ? <span className="pchip"><i />Everything</span> : <>
                      <span className="pchip"><i />{u.pages?.length ?? 0} page{u.pages?.length === 1 ? "" : "s"}{u.custom_pages ? " (custom)" : ""}</span>
                      {u.permissions.can_view_servers && <span className="pchip">{u.server_count ?? 0} server{u.server_count === 1 ? "" : "s"}</span>}
                      {(u.org_scope?.length ?? 0) > 0 && <span className="pchip">{u.org_scope!.join(", ")}</span>}
                      {(u.dept_scope?.length ?? 0) > 0 && <span className="pchip">{u.dept_scope!.join(", ")}</span>}
                    </>}
                  </td>
                  <td className="hide-mobile">
                    {u.totp_enabled ? <span className="badge badge-online">2FA on</span>
                      : u.totp_required ? <span className="badge badge-warning">2FA required</span>
                      : <span className="badge badge-warning">2FA off</span>}
                  </td>
                  <td className="hide-mobile text-muted">{u.last_login ? fmtAgo(u.last_login) : "never"}</td>
                  <td><div className="row-actions">
                    <button className="btn btn-ghost btn-sm" onClick={() => setModal({ editing: u })}>Edit</button>
                    {u.id !== data?.me && <button className="btn btn-danger btn-sm" onClick={() => remove(u)} aria-label={`Delete ${u.username}`}>Delete</button>}
                  </div></td>
                </tr>
              ))}
              {shown.length === 0 && <tr><td colSpan={6} className="empty-row">{data ? "No users match." : "Loading…"}</td></tr>}
            </tbody>
          </table>
        </div>
      </div>

      {modal && data && (
        <UserModal editing={modal.editing} opts={data} isMe={modal.editing?.id === data.me}
                   onClose={() => setModal(null)}
                   onSaved={(msg) => { setModal(null); setNotice(msg); setError(""); load(); }} />
      )}
    </>
  );
}
