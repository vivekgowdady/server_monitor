/** Infrastructure → Hardware inventory: maker, model, serial, CPU, memory, disks and OS of every server. */
import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import Icon from "../components/Icon";
import { api } from "../lib/api";
import { fmtAgo } from "../lib/format";

type Disk = { name: string | null; model: string | null; size_gb: number; type: string | null; bus: string | null; health?: string | null };
export type Inv = { collected_at: string; system?: { manufacturer: string | null; model: string | null; serial: string | null; bios: string | null; virtualization: string };
  cpu?: { model: string | null; sockets: number; cores: number | null; threads: number | null; max_mhz: number | null; arch: string };
  memory?: { total_gb: number }; disks?: Disk[]; os?: { name: string; kernel: string; arch: string; boot_time: string; hostname: string } };
export type Srv = { table_name: string; system_name: string; location: string; os_type: string | null; status: string; inventory: Inv | null; collected_at: string | null };
type Out = { servers: Srv[]; summary: { servers: number; reported: number; cores: number; memory_gb: number; disk_tb: number; virtual: number } };

const size = (gb: number) => (gb >= 1000 ? `${(gb / 1000).toFixed(1)} TB` : `${Math.round(gb)} GB`);

function csv(rows: Srv[]): string {
  const esc = (v: unknown) => { const s = v == null ? "" : String(v); return /[",\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s; };
  const head = ["Server", "Location", "Manufacturer", "Model", "Serial", "Virtualization", "CPU", "Cores", "Threads", "Memory GB", "Disks", "OS", "BIOS", "Collected"];
  const body = rows.map((s) => { const i = s.inventory; return [s.system_name, s.location, i?.system?.manufacturer, i?.system?.model, i?.system?.serial,
    i?.system?.virtualization, i?.cpu?.model, i?.cpu?.cores, i?.cpu?.threads, i?.memory?.total_gb,
    (i?.disks ?? []).map((d) => `${d.model ?? d.name} ${size(d.size_gb)} ${d.type ?? ""}`).join("; "), i?.os?.name, i?.system?.bios, s.collected_at]; });
  return [head, ...body].map((r) => r.map(esc).join(",")).join("\n");
}

export default function Inventory() {
  const [d, setD] = useState<Out | null>(null);
  const [err, setErr] = useState("");
  const [q, setQ] = useState("");
  const [open, setOpen] = useState<string | null>(null);
  useEffect(() => { api<Out>("/inventory").then(setD).catch((e) => setErr(e.message)); }, []);
  const s = d?.summary;
  const shown = (d?.servers ?? []).filter((x) => !q.trim() || JSON.stringify([x.system_name, x.location, x.inventory?.system, x.inventory?.cpu?.model, x.inventory?.os?.name])
    .toLowerCase().includes(q.trim().toLowerCase()));
  function download() {
    const url = URL.createObjectURL(new Blob([csv(shown)], { type: "text/csv" }));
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
            <thead><tr><th>Server</th><th>Manufacturer / model</th><th className="hide-mobile">Serial</th><th>CPU</th><th>Memory</th><th className="hide-mobile">Disks</th><th className="hide-mobile">OS</th><th className="hide-mobile">Updated</th></tr></thead>
            <tbody>{shown.map((x) => {
              const i = x.inventory;
              return [
                <tr key={x.table_name} style={{ cursor: i ? "pointer" : undefined }} onClick={() => i && setOpen(open === x.table_name ? null : x.table_name)}>
                  <td><Link to={`/servers/${x.table_name}`} onClick={(e) => e.stopPropagation()} style={{ fontWeight: 600 }}>{x.system_name}</Link>
                    <div className="text-muted" style={{ fontSize: 11 }}>{x.location}</div></td>
                  {!i ? <td colSpan={7} className="text-muted" style={{ fontSize: 13 }}>No hardware report yet. Update the agent (re-run the installer, or the new Windows app) and it reports within a minute.</td> : <>
                    <td>{i.system?.manufacturer ?? "—"}<div className="text-muted" style={{ fontSize: 12 }}>{i.system?.model ?? ""}
                      {i.system?.virtualization && i.system.virtualization !== "none" && <span className="badge badge-info" style={{ marginLeft: 6 }}>{i.system.virtualization}</span>}</div></td>
                    <td className="hide-mobile mono" style={{ fontSize: 12 }}>{i.system?.serial ?? "—"}</td>
                    <td style={{ fontSize: 12, maxWidth: 240 }}>{i.cpu?.model ?? "—"}<div className="text-muted">{i.cpu?.cores ?? "?"} cores · {i.cpu?.threads ?? "?"} threads</div></td>
                    <td>{i.memory ? `${Math.round(i.memory.total_gb)} GB` : "—"}</td>
                    <td className="hide-mobile" style={{ fontSize: 12 }}>{(i.disks ?? []).map((dk) => `${size(dk.size_gb)} ${dk.type ?? ""}`).join(" + ") || "—"}</td>
                    <td className="hide-mobile" style={{ fontSize: 12 }}>{i.os?.name ?? "—"}</td>
                    <td className="hide-mobile text-muted" style={{ fontSize: 12 }}>{fmtAgo(x.collected_at)}</td></>}
                </tr>,
                open === x.table_name && i && (
                  <tr key={`${x.table_name}-d`}><td colSpan={8} style={{ background: "var(--bg3)" }}>
                    <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit,minmax(min(220px, 100%),1fr))", gap: 12, fontSize: 13 }}>
                      <div><b>System</b><div className="text-muted">BIOS {i.system?.bios ?? "—"}<br />Hostname {i.os?.hostname ?? "—"}<br />Kernel {i.os?.kernel ?? "—"} · {i.os?.arch}<br />
                        Booted {i.os?.boot_time ? new Date(i.os.boot_time).toLocaleString() : "—"}</div></div>
                      <div><b>CPU</b><div className="text-muted">{i.cpu?.model}<br />{i.cpu?.sockets} socket(s), {i.cpu?.cores} cores, {i.cpu?.threads} threads<br />{i.cpu?.max_mhz ? `${i.cpu.max_mhz} MHz max` : ""}</div></div>
                      <div><b>Disks</b>{(i.disks ?? []).map((dk, n) => <div key={n} className="text-muted">{dk.model ?? dk.name} · {size(dk.size_gb)} {dk.type ?? ""} {dk.bus ? `· ${dk.bus}` : ""}{dk.health ? ` · ${dk.health}` : ""}</div>)}</div>
                    </div>
                  </td></tr>)];
            })}</tbody>
          </table></div>)}
      </div>
    </>
  );
}
