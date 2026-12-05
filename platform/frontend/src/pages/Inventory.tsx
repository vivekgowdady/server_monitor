/** Infrastructure → Hardware inventory: maker, model, serial, CPU, memory, disks and OS of every server. */
import { useEffect, useState, type FormEvent } from "react";
import { Link } from "react-router-dom";
import Icon from "../components/Icon";
import { api } from "../lib/api";
import { useAuth } from "../lib/auth";
import { fmtAgo } from "../lib/format";

type Disk = { name: string | null; model: string | null; size_gb: number; type: string | null; bus: string | null; health?: string | null };
export type Inv = { collected_at: string; system?: { manufacturer: string | null; model: string | null; serial: string | null; bios: string | null; virtualization: string };
  cpu?: { model: string | null; sockets: number; cores: number | null; threads: number | null; max_mhz: number | null; arch: string };
  memory?: { total_gb: number }; disks?: Disk[]; os?: { name: string; kernel: string; arch: string; boot_time: string; hostname: string } };
export type Srv = { table_name: string; system_name: string; location: string; os_type: string | null; status: string; inventory: Inv | null; collected_at: string | null };
type Out = { servers: Srv[]; summary: { servers: number; reported: number; cores: number; memory_gb: number; disk_tb: number; virtual: number } };

export type Asset = { server_table: string; asset_tag: string; vendor: string; purchase_date: string | null; warranty_until: string | null;
  warranty_state: "covered" | "expiring" | "expired" | "unknown"; cost: number | null; invoice_ref: string; notes: string; updated_at: string | null; updated_by: string };
const WARRANTY: Record<Asset["warranty_state"], [string, string]> = {
  covered: ["badge-online", "covered"], expiring: ["badge-warning", "ends soon"], expired: ["badge-offline", "expired"], unknown: ["badge-info", "not set"],
};

function AssetForm({ srv, initial, onClose, onSaved }: { srv: Srv; initial: Asset | undefined; onClose: () => void; onSaved: (a: Asset) => void }) {
  const [f, setF] = useState({ asset_tag: initial?.asset_tag ?? "", vendor: initial?.vendor ?? "", purchase_date: initial?.purchase_date ?? "",
    warranty_until: initial?.warranty_until ?? "", cost: initial?.cost != null ? String(initial.cost) : "", invoice_ref: initial?.invoice_ref ?? "", notes: initial?.notes ?? "" });
  const [err, setErr] = useState("");
  async function submit(e: FormEvent) {
    e.preventDefault(); setErr("");
    const body = { ...f, purchase_date: f.purchase_date || null, warranty_until: f.warranty_until || null, cost: f.cost === "" ? null : Number(f.cost) };
    try { onSaved(await api<Asset>(`/assets/${encodeURIComponent(srv.table_name)}`, { method: "PUT", body })); }
    catch (ex) { setErr(ex instanceof Error ? ex.message : "Could not save"); }
  }
  const field = (k: keyof typeof f, label: string, props: Record<string, unknown> = {}) => (
    <div className="form-group"><label htmlFor={`a-${k}`}>{label}</label>
      <input id={`a-${k}`} value={f[k]} onChange={(e) => setF({ ...f, [k]: e.target.value })} {...props} /></div>);
  return (
    <div className="modal-backdrop open" onMouseDown={(e) => { if (e.target === e.currentTarget) onClose(); }}>
      <form className="modal" onSubmit={submit} style={{ width: 560 }}>
        <div className="modal-title">Purchase and warranty: {srv.system_name}</div>
        <div className="grid-2">{field("asset_tag", "Asset tag", { maxLength: 60, placeholder: "RM-0042" })}{field("vendor", "Bought from", { maxLength: 120, placeholder: "Dell India" })}</div>
        <div className="grid-2">{field("purchase_date", "Purchase date", { type: "date" })}{field("warranty_until", "Warranty ends", { type: "date" })}</div>
        <div className="grid-2">{field("cost", "Cost", { type: "number", min: 0, step: "0.01" })}{field("invoice_ref", "Invoice / PO number", { maxLength: 120 })}</div>
        <div className="form-group"><label htmlFor="a-notes">Notes</label>
          <textarea id="a-notes" rows={3} maxLength={2000} value={f.notes} onChange={(e) => setF({ ...f, notes: e.target.value })} placeholder="Support contract, AMC, contact…" /></div>
        <div className="field-hint" style={{ marginBottom: 12 }}>A warranty that ends within 30 days can open an incident (Alerts → Rules → "Warranty ending", off by default).</div>
        {err && <div className="flash danger">{err}</div>}
        <div className="modal-footer">
          <button type="button" className="btn btn-ghost" onClick={onClose}>Cancel</button>
          <button type="submit" className="btn btn-primary">Save</button>
        </div>
      </form>
    </div>
  );
}

const size = (gb: number) => (gb >= 1000 ? `${(gb / 1000).toFixed(1)} TB` : `${Math.round(gb)} GB`);

function csv(rows: Srv[], assets: Record<string, Asset> = {}): string {
  const esc = (v: unknown) => { const s = v == null ? "" : String(v); return /[",\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s; };
  const head = ["Server", "Location", "Manufacturer", "Model", "Serial", "Virtualization", "CPU", "Cores", "Threads", "Memory GB", "Disks", "OS", "BIOS", "Collected", "Asset tag", "Bought from", "Purchase date", "Warranty ends", "Cost", "Invoice"];
  const body = rows.map((s) => { const i = s.inventory; const a = assets[s.table_name]; return [s.system_name, s.location, i?.system?.manufacturer, i?.system?.model, i?.system?.serial,
    i?.system?.virtualization, i?.cpu?.model, i?.cpu?.cores, i?.cpu?.threads, i?.memory?.total_gb,
    (i?.disks ?? []).map((d) => `${d.model ?? d.name} ${size(d.size_gb)} ${d.type ?? ""}`).join("; "), i?.os?.name, i?.system?.bios, s.collected_at,
    a?.asset_tag, a?.vendor, a?.purchase_date, a?.warranty_until, a?.cost, a?.invoice_ref]; });
  return [head, ...body].map((r) => r.map(esc).join(",")).join("\n");
}

export default function Inventory() {
  const [d, setD] = useState<Out | null>(null);
  const [err, setErr] = useState("");
  const [q, setQ] = useState("");
  const [open, setOpen] = useState<string | null>(null);
  const { user } = useAuth();
  const admin = !!user?.is_admin;
  const [assets, setAssets] = useState<Record<string, Asset>>({});
  const [editing, setEditing] = useState<Srv | null>(null);
  useEffect(() => {
    api<Out>("/inventory").then(setD).catch((e) => setErr(e.message));
    api<{ items: Record<string, Asset> }>("/assets").then((r) => setAssets(r.items)).catch(() => {});
  }, []);
  const s = d?.summary;
  const shown = (d?.servers ?? []).filter((x) => !q.trim() || JSON.stringify([x.system_name, x.location, x.inventory?.system, x.inventory?.cpu?.model, x.inventory?.os?.name])
    .toLowerCase().includes(q.trim().toLowerCase()));
  function download() {
    const url = URL.createObjectURL(new Blob([csv(shown, assets)], { type: "text/csv" }));
    const a = document.createElement("a"); a.href = url; a.download = `hardware_inventory_${new Date().toISOString().slice(0, 10)}.csv`;
    document.body.appendChild(a); a.click(); a.remove(); setTimeout(() => URL.revokeObjectURL(url), 1000);
  }
  return (
    <>
      <div className="page-header">
        <div><h1>Hardware inventory</h1><p>What every server is: maker, model, serial number, CPU, memory, disks and operating system</p></div>
        <button className="btn btn-ghost" disabled={!shown.length} onClick={download}>⬇ CSV</button>
      </div>
      {err && <div className="flash-messages"><div className="flash danger">{err}</div></div>}
      <div className="kpi-grid">
        <div className="kpi k-ocean"><div className="kpi-top"><span className="kpi-label">Servers</span><span className="kpi-icon"><Icon name="servers" /></span></div>
          <div className="kpi-value">{s?.servers ?? "—"}</div><div className="kpi-sub">{s?.reported ?? 0} reported hardware</div></div>
        <div className="kpi k-violet"><div className="kpi-top"><span className="kpi-label">CPU cores</span><span className="kpi-icon"><Icon name="grid" /></span></div>
          <div className="kpi-value">{s?.cores ?? "—"}</div><div className="kpi-sub">physical, all servers</div></div>
        <div className="kpi k-mint"><div className="kpi-top"><span className="kpi-label">Memory</span><span className="kpi-icon"><Icon name="database" /></span></div>
          <div className="kpi-value">{s ? `${Math.round(s.memory_gb)} GB` : "—"}</div><div className="kpi-sub">installed</div></div>
        <div className="kpi k-sunset"><div className="kpi-top"><span className="kpi-label">Disk capacity</span><span className="kpi-icon"><Icon name="reports" /></span></div>
          <div className="kpi-value">{s ? `${s.disk_tb} TB` : "—"}</div><div className="kpi-sub">physical disks</div></div>
        <div className="kpi k-pink"><div className="kpi-top"><span className="kpi-label">Virtual</span><span className="kpi-icon"><Icon name="dot" /></span></div>
          <div className="kpi-value">{s?.virtual ?? "—"}</div><div className="kpi-sub"><Link to="/vms">see Virtual machines</Link></div></div>
        <div className="kpi k-red"><div className="kpi-top"><span className="kpi-label">Not reported</span><span className="kpi-icon"><Icon name="incident" /></span></div>
          <div className="kpi-value">{s ? s.servers - s.reported : "—"}</div><div className="kpi-sub">agent needs updating</div></div>
      </div>
      <div className="panel">
        <div className="panel-head"><div><div className="panel-title">Servers</div><div className="panel-sub">Click a row for disks and details · refreshed by the agents a few times a day</div></div>
          <input type="search" placeholder="Search model, serial, CPU, OS…" value={q} onChange={(e) => setQ(e.target.value)} style={{ maxWidth: 280 }} /></div>
        {!d ? <div className="text-muted">Loading…</div> : (
          <div className="table-wrap"><table>
            <thead><tr><th>Server</th><th>Manufacturer / model</th><th className="hide-mobile">Serial</th><th>CPU</th><th>Memory</th><th className="hide-mobile">Disks</th><th className="hide-mobile">OS</th><th className="hide-mobile">Warranty</th><th className="hide-mobile">Updated</th></tr></thead>
            <tbody>{shown.map((x) => {
              const i = x.inventory;
              return [
                <tr key={x.table_name} style={{ cursor: i ? "pointer" : undefined }} onClick={() => i && setOpen(open === x.table_name ? null : x.table_name)}>
                  <td><Link to={`/servers/${x.table_name}`} onClick={(e) => e.stopPropagation()} style={{ fontWeight: 600 }}>{x.system_name}</Link>
                    <div className="text-muted" style={{ fontSize: 11 }}>{x.location}</div></td>
                  {!i ? <td colSpan={6} className="text-muted" style={{ fontSize: 13 }}>No hardware report yet. Update the agent (re-run the installer, or the new Windows app) and it reports within a minute.</td> : <>
                    <td>{i.system?.manufacturer ?? "—"}<div className="text-muted" style={{ fontSize: 12 }}>{i.system?.model ?? ""}
                      {i.system?.virtualization && i.system.virtualization !== "none" && <span className="badge badge-info" style={{ marginLeft: 6 }}>{i.system.virtualization}</span>}</div></td>
                    <td className="hide-mobile mono" style={{ fontSize: 12 }}>{i.system?.serial ?? "—"}</td>
                    <td style={{ fontSize: 12, maxWidth: 240 }}>{i.cpu?.model ?? "—"}<div className="text-muted">{i.cpu?.cores ?? "?"} cores · {i.cpu?.threads ?? "?"} threads</div></td>
                    <td>{i.memory ? `${Math.round(i.memory.total_gb)} GB` : "—"}</td>
                    <td className="hide-mobile" style={{ fontSize: 12 }}>{(i.disks ?? []).map((dk) => `${size(dk.size_gb)} ${dk.type ?? ""}`).join(" + ") || "—"}</td>
                    <td className="hide-mobile" style={{ fontSize: 12 }}>{i.os?.name ?? "—"}</td>
                    </>}
                  <td className="hide-mobile" style={{ fontSize: 12, whiteSpace: "nowrap" }}>{(() => {
                    const a = assets[x.table_name]; const st = a?.warranty_state ?? "unknown";
                    const badge = <span className={`badge ${WARRANTY[st][0]}`} title={a?.warranty_until ? `Ends ${a.warranty_until}` : undefined}>{WARRANTY[st][1]}</span>;
                    return <>{admin ? <button className="btn btn-ghost btn-sm" style={{ padding: 0, border: 0, background: "none" }} title="Edit purchase and warranty"
                      onClick={(e) => { e.stopPropagation(); setEditing(x); }}>{badge}</button> : badge}
                      {a?.warranty_until && <div className="text-muted">{a.warranty_until}</div>}</>;
                  })()}</td>
                  <td className="hide-mobile text-muted" style={{ fontSize: 12 }}>{i ? fmtAgo(x.collected_at) : ""}</td>
                </tr>,
                open === x.table_name && i && (
                  <tr key={`${x.table_name}-d`}><td colSpan={9} style={{ background: "var(--bg3)" }}>
                    <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit,minmax(min(220px, 100%),1fr))", gap: 12, fontSize: 13 }}>
                      <div><b>System</b><div className="text-muted">BIOS {i.system?.bios ?? "—"}<br />Hostname {i.os?.hostname ?? "—"}<br />Kernel {i.os?.kernel ?? "—"} · {i.os?.arch}<br />
                        Booted {i.os?.boot_time ? new Date(i.os.boot_time).toLocaleString() : "—"}</div></div>
                      <div><b>CPU</b><div className="text-muted">{i.cpu?.model}<br />{i.cpu?.sockets} socket(s), {i.cpu?.cores} cores, {i.cpu?.threads} threads<br />{i.cpu?.max_mhz ? `${i.cpu.max_mhz} MHz max` : ""}</div></div>
                      <div><b>Disks</b>{(i.disks ?? []).map((dk, n) => <div key={n} className="text-muted">{dk.model ?? dk.name} · {size(dk.size_gb)} {dk.type ?? ""} {dk.bus ? `· ${dk.bus}` : ""}{dk.health ? ` · ${dk.health}` : ""}</div>)}</div>
                      {assets[x.table_name] && (() => { const a = assets[x.table_name]; return (
                        <div><b>Purchase</b><div className="text-muted">{a.asset_tag && <>Tag {a.asset_tag}<br /></>}{a.vendor && <>From {a.vendor}<br /></>}
                          {a.purchase_date && <>Bought {a.purchase_date}<br /></>}{a.cost != null && <>Cost {a.cost.toLocaleString()}<br /></>}
                          {a.invoice_ref && <>Invoice {a.invoice_ref}<br /></>}{a.notes}</div></div>); })()}
                    </div>
                  </td></tr>)];
            })}</tbody>
          </table></div>)}
      </div>
      {editing && <AssetForm srv={editing} initial={assets[editing.table_name]} onClose={() => setEditing(null)}
                             onSaved={(a) => { setAssets({ ...assets, [a.server_table]: a }); setEditing(null); }} />}
    </>
  );
}
