import { useEffect, useMemo, useState } from "react";
import { Link } from "react-router-dom";
import Icon from "../components/Icon";
import { api } from "../lib/api";
import { fmtAgo } from "../lib/format";

export type ServerRow = {
  system_name: string;
  location: string;
  table_name: string;
  os_type: string | null;
  hostname: string | null;
  public_ip: string | null;
  last_seen: string | null;
  status: string;
  alerts_enabled: boolean;
  cpu: number | null;
  ram: number | null;
  disk: number | null;
  pm2: { online: number; total: number } | null;
  hot: boolean;
};

type ListOut = { servers: ServerRow[]; thresholds: { cpu: number; ram: number; disk: number } };
type Filter = "" | "online" | "offline" | "hot";

function Meter({ value, limit, grad }: { value: number | null; limit: number; grad: string }) {
  if (value == null) return <span className="text-muted">—</span>;
  return (
    <div className="meter">
      <div className="meter-top"><span /><b className={value >= limit ? "hot" : ""}>{value.toFixed(0)}%</b></div>
      <div className="meter-bar"><i style={{ width: `${Math.min(value, 100)}%`, background: `var(${grad})` }} /></div>
    </div>
  );
}

function Kpi({ label, value, sub, tone, icon, bar }: {
  label: string; value: React.ReactNode; sub?: string; tone: string; icon: string; bar?: number;
}) {
  return (
    <div className={`kpi ${tone}`}>
      <div className="kpi-top"><span className="kpi-label">{label}</span><span className="kpi-icon"><Icon name={icon} /></span></div>
      <div className="kpi-value">{value}</div>
      {sub && <div className="kpi-sub">{sub}</div>}
      {bar !== undefined && <div className="kpi-bar"><i style={{ width: `${Math.min(Math.max(bar, 0), 100)}%` }} /></div>}
    </div>
  );
}

export default function Servers() {
  const [data, setData] = useState<ListOut | null>(null);
  const [error, setError] = useState("");
  const [q, setQ] = useState("");
  const [filter, setFilter] = useState<Filter>("");

  useEffect(() => {
    let alive = true;
    const load = () => api<ListOut>("/servers")
      .then((d) => { if (alive) { setData(d); setError(""); } })
      .catch((e) => { if (alive) setError(e.message); });
    load();
    const t = setInterval(load, 15000);
    return () => { alive = false; clearInterval(t); };
  }, []);

  const servers = data?.servers ?? [];
  const th = data?.thresholds ?? { cpu: 90, ram: 90, disk: 85 };
  const online = servers.filter((s) => s.status === "online").length;
  const withMetrics = servers.filter((s) => s.cpu != null);
  const avg = (k: "cpu" | "ram") => withMetrics.length ? withMetrics.reduce((a, s) => a + (s[k] ?? 0), 0) / withMetrics.length : 0;
  const hot = servers.filter((s) => s.hot).length;
  const locations = new Set(servers.map((s) => s.location)).size;

  const shown = useMemo(() => {
    const needle = q.trim().toLowerCase();
    return servers.filter((s) => {
      if (filter === "online" && s.status !== "online") return false;
      if (filter === "offline" && s.status === "online") return false;
      if (filter === "hot" && !s.hot) return false;
      if (!needle) return true;
      return [s.system_name, s.location, s.hostname, s.public_ip, s.os_type]
        .some((v) => (v ?? "").toLowerCase().includes(needle));
    });
  }, [servers, q, filter]);

  const chips: [Filter, string, number][] = [
    ["", "All", servers.length], ["online", "Online", online],
    ["offline", "Offline", servers.length - online], ["hot", "Over threshold", hot],
  ];

  return (
    <>
      <div className="page-header">
        <div>
          <h1>Registered Servers</h1>
          <p>{servers.length} machine{servers.length === 1 ? "" : "s"} visible to your account. Latest reading per server, refreshed every 15 seconds.</p>
        </div>
      </div>

      {error && <div className="flash-messages"><div className="flash danger">{error}</div></div>}

      <div className="kpi-grid">
        <Kpi label="Total servers" value={servers.length} sub={`${locations} location${locations === 1 ? "" : "s"}`} tone="k-ocean" icon="servers" />
        <Kpi label="Online" value={online} tone="k-mint" icon="home" bar={servers.length ? (online / servers.length) * 100 : 0} />
        <Kpi label="Offline" value={servers.length - online} sub="not reporting right now" tone="k-red" icon="incident" />
        <Kpi label="Avg CPU" value={<>{avg("cpu").toFixed(1)}<small>%</small></>} tone="k-ocean" icon="servers" bar={avg("cpu")} />
        <Kpi label="Avg memory" value={<>{avg("ram").toFixed(1)}<small>%</small></>} tone="k-violet" icon="database" bar={avg("ram")} />
        <Kpi label="Over thresholds" value={hot} sub={`${servers.filter((s) => !s.alerts_enabled).length} with alerts muted`} tone="k-sunset" icon="bell" />
      </div>

      <div className="srv-toolbar">
        <h2>All servers</h2>
        <div className="srv-tools">
          <div className="srv-search">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2"><circle cx="11" cy="11" r="7" /><line x1="21" y1="21" x2="16.65" y2="16.65" /></svg>
            <input type="text" value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search name, location, hostname, IP…" aria-label="Search servers" />
          </div>
          <div className="filter-chips">
            {chips.map(([f, label, n]) => (
              <button key={label} type="button" className={`fchip${filter === f ? " active" : ""}`} onClick={() => setFilter(f)}>
                {label}<b>{n}</b>
              </button>
            ))}
          </div>
        </div>
      </div>

      <div className="panel" style={{ padding: "6px 8px" }}>
        <div className="table-wrap">
          <table className="srv-table">
            <thead>
              <tr>
                <th>Server</th><th>Status</th><th className="hide-mobile">OS</th><th>CPU</th><th>RAM</th>
                <th className="hide-mobile">Disk</th><th>PM2</th><th className="hide-mobile">Public IP</th>
                <th className="hide-mobile">Last seen</th><th>Alerts</th>
              </tr>
            </thead>
            <tbody>
              {shown.map((s) => {
                const on = s.status === "online";
                return (
                  <tr key={s.table_name} className="machine-row">
                    <td>
                      <Link className="srv-name" to={`/servers/${s.table_name}`}>
                        <span className={`srv-ico${on ? "" : " off"}`}><Icon name="servers" /></span>
                        <span>
                          <div className="srv-name-txt">{s.system_name}{s.hot && <span className="hot-flag">▲ hot</span>}</div>
                          <div className="srv-name-sub">{s.location}{s.hostname ? ` · ${s.hostname}` : ""}</div>
                        </span>
                      </Link>
                    </td>
                    <td><span className={`st-pill ${on ? "online" : "offline"}`}>{on ? "ONLINE" : "OFFLINE"}</span></td>
                    <td className="hide-mobile">{s.os_type ? <span className="os-chip">{s.os_type}</span> : <span className="text-muted">—</span>}</td>
                    <td><Meter value={s.cpu} limit={th.cpu} grad="--g-ocean" /></td>
                    <td><Meter value={s.ram} limit={th.ram} grad="--g-violet" /></td>
                    <td className="hide-mobile"><Meter value={s.disk} limit={th.disk} grad="--g-sunset" /></td>
                    <td>
                      {s.pm2 ? (
                        <span className={`pm2-chip${s.pm2.online < s.pm2.total ? " warn" : ""}`}>{s.pm2.online}/{s.pm2.total}</span>
                      ) : <span className="text-muted">—</span>}
                    </td>
                    <td className="hide-mobile mono">{s.public_ip ?? "—"}</td>
                    <td className="hide-mobile text-muted" title={s.last_seen ?? ""}>{fmtAgo(s.last_seen)}</td>
                    <td>{s.alerts_enabled ? <span className="badge badge-online">On</span> : <span className="badge badge-warning">Muted</span>}</td>
                  </tr>
                );
              })}
              {shown.length === 0 && (
                <tr><td colSpan={10} className="srv-empty">
                  {servers.length === 0
                    ? (data ? "No servers yet. Install the agent on a machine and it appears here." : "Loading…")
                    : "No servers match this search."}
                </td></tr>
              )}
            </tbody>
          </table>
        </div>
      </div>
    </>
  );
}
