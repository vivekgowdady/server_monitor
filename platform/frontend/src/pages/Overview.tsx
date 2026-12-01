import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import Icon from "../components/Icon";
import { api } from "../lib/api";
import { useAuth } from "../lib/auth";
import { fmtAgo } from "../lib/format";
import type { Incident, Summary } from "../lib/incidents";
import { SevBadge, StatusBadge } from "./Incidents";

type Overview = { servers_total: number; servers_online: number; servers_offline: number };

function Kpi({ label, value, sub, tone, icon, pct }: {
  label: string; value: string; sub: string; tone: string; icon: string; pct?: number;
}) {
  return (
    <div className={`kpi ${tone}`}>
      <div className="kpi-top">
        <span className="kpi-label">{label}</span>
        <span className="kpi-icon"><Icon name={icon} /></span>
      </div>
      <div className="kpi-value">{value}</div>
      <div className="kpi-sub">{sub}</div>
      {pct !== undefined && <div className="kpi-bar"><i style={{ width: `${Math.max(0, Math.min(100, pct))}%` }} /></div>}
    </div>
  );
}

export default function OverviewPage() {
  const { user } = useAuth();
  const [data, setData] = useState<Overview | null>(null);
  const [error, setError] = useState("");
  const [sum, setSum] = useState<Summary | null>(null);
  const [active, setActive] = useState<Incident[]>([]);

  useEffect(() => {
    let alive = true;
    const load = () =>
      api<Overview>("/overview")
        .then((d) => { if (alive) { setData(d); setError(""); } })
        .catch((e) => { if (alive) setError(e.message); });
    const loadIncidents = () => Promise.all([api<Summary>("/incidents/summary"), api<{ items: Incident[] }>("/incidents?status=active&limit=5")])
      .then(([s, l]) => { if (alive) { setSum(s); setActive(l.items); } }).catch(() => undefined);
    load(); loadIncidents();
    const t = setInterval(() => { load(); loadIncidents(); }, 15000);
    return () => { alive = false; clearInterval(t); };
  }, []);

  const total = data?.servers_total ?? 0;
  const onlinePct = total ? (100 * (data?.servers_online ?? 0)) / total : 0;

  return (
    <>
      <div className="page-header">
        <div>
          <h1>Dashboard</h1>
          <p>Welcome back, {user?.username}. Live infrastructure status, refreshed every 15 seconds.</p>
        </div>
      </div>

      {error && <div className="flash-messages"><div className="flash danger">{error}</div></div>}

      <div className="kpi-grid">
        <Kpi label="Servers" value={data ? String(total) : "–"} sub="Registered agents" tone="k-ocean" icon="servers" />
        <Kpi label="Online" value={data ? String(data.servers_online) : "–"} sub={`${onlinePct.toFixed(0)}% reporting`}
             tone="k-mint" icon="home" pct={onlinePct} />
        <Kpi label="Offline" value={data ? String(data.servers_offline) : "–"} sub="Not reporting"
             tone={data && data.servers_offline > 0 ? "k-red" : "k-violet"} icon="incident" />
        <Kpi label="Active incidents" value={sum ? String(sum.open + sum.acknowledged) : "–"}
             sub={sum ? `${sum.open} not acknowledged` : ""} tone={sum && sum.open > 0 ? "k-red" : "k-mint"} icon="bell" />
        <Kpi label="Critical + high" value={sum ? String(sum.by_severity.critical + sum.by_severity.high) : "–"}
             sub="need attention first" tone="k-sunset" icon="incident" />
        <Kpi label="Resolved (24h)" value={sum ? String(sum.resolved_24h) : "–"} sub="closed in the last day" tone="k-ocean" icon="home" />
      </div>

      <div className="panel">
        <div className="panel-head">
          <div>
            <div className="panel-title">Active incidents</div>
            <div className="panel-sub">Most urgent first</div>
          </div>
          <Link to="/incidents" className="btn btn-ghost btn-sm">All incidents</Link>
        </div>
        {active.length === 0 ? (
          <div className="empty-chart" style={{ minHeight: 120 }}><b>All clear</b>No active incidents right now.</div>
        ) : (
          <div className="table-wrap">
            <table>
              <tbody>
                {active.map((i) => (
                  <tr key={i.id}>
                    <td style={{ width: 110 }}><SevBadge s={i.severity} /></td>
                    <td><Link to={`/incidents/${i.id}`} style={{ fontWeight: 600, textDecoration: "none" }}>{i.title}</Link></td>
                    <td style={{ width: 130 }}><StatusBadge s={i.status} /></td>
                    <td className="hide-mobile text-muted" style={{ width: 120 }}>{fmtAgo(i.opened_at)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </>
  );
}
