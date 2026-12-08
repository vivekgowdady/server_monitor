/** Topology → Traffic: who each server talks to (inbound / outbound, public / private / fleet), from the agents' connection lists. */
import * as echarts from "echarts/core";
import { GraphChart } from "echarts/charts";
import { useCallback, useEffect, useMemo, useState } from "react";
import { Link } from "react-router-dom";
import EChart, { token } from "./EChart";
import { api } from "../lib/api";
import { fmtAgo, fmtKbs } from "../lib/format";
import { every } from "../lib/poll";

echarts.use([GraphChart]);

type SrvRef = { table_name: string; name: string };
export type TServer = SrvRef & { site: string; status: "up" | "down"; public_ip: string | null; ips: string[]; rx_kbs?: number; tx_kbs?: number };
type Peer = {
  ip: string; dir: "in" | "out"; kind: "public" | "private" | "link_local" | "other"; ports: number[]; services: string[]; procs: string[];
  conns: number; tx_bytes: number | null; rx_bytes: number | null; tx_kbs: number | null; rx_kbs: number | null;
  server: SrvRef | null; servers: string[];
};
type Flows = { collected_at: string; interval_s: number | null; metered: boolean; connections: number; peers: Peer[] };
type One = { servers: TServer[]; server: TServer; flows: Flows | null };
type Fleet = {
  servers: TServer[];
  links: { a: string; b: string; conns: number; bytes: number; services: string[] }[];
  outside: ({ table_name: string; collected_at: string; metered: boolean; interval_s: number | null } & Record<string, number | string | boolean | null>)[];
};

const KIND_COLOR: Record<string, string> = { fleet: "--green", private: "--accent", public: "--orange", other: "--series-6", link_local: "--series-6" };
const KIND_LABEL: Record<string, string> = { fleet: "Our server", private: "Private network", public: "Public internet", other: "Other", link_local: "Link-local" };
const kindOf = (p: Peer) => (p.server || p.servers.length ? "fleet" : p.kind);
const MAX_SIDE = 24;
const tip = () => ({ backgroundColor: token("--tooltip-bg"), borderWidth: 0, textStyle: { color: token("--tooltip-text") }, confine: true });
const rate = (p: Peer) => (p.tx_kbs ?? 0) + (p.rx_kbs ?? 0);
const portText = (p: Peer) => [...p.services, ...p.ports.filter((x) => !p.services.length || x >= 1024).map(String)].slice(0, 4).join(", ") || "—";

export default function TrafficTab({ server, onServer }: { server: string; onServer: (t: string) => void }) {
  const [one, setOne] = useState<One | null>(null);
  const [fleet, setFleet] = useState<Fleet | null>(null);
  const [err, setErr] = useState("");
  const [show, setShow] = useState<"all" | "public" | "private" | "fleet">("all");
  const load = useCallback(() => {
    const q = server ? `?server=${encodeURIComponent(server)}` : "";
    api<One | Fleet>(`/topology/traffic${q}`).then((r) => {
      if (server) { setOne(r as One); setFleet(null); } else { setFleet(r as Fleet); setOne(null); }
      setErr("");
    }).catch((e) => setErr(e.message || "network error"));
  }, [server]);
  useEffect(() => { load(); return every(load, 60000); }, [load]);
  const servers = one?.servers ?? fleet?.servers ?? [];

  return (
    <>
      <div className="panel" style={{ marginBottom: 14 }}>
        <div className="panel-head" style={{ marginBottom: 0, flexWrap: "wrap", gap: 10 }}>
          <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center" }}>
            <select className="an-select" value={server} onChange={(e) => onServer(e.target.value)} aria-label="Server">
              <option value="">All servers: who talks to whom</option>
              {servers.map((s) => <option key={s.table_name} value={s.table_name}>{s.name}{s.status === "down" ? " (offline)" : ""}</option>)}
            </select>
            {server && (["all", "public", "private", "fleet"] as const).map((k) => (
              <button key={k} type="button" className={`fchip${show === k ? " active" : ""}`} onClick={() => setShow(k)}>
                {k === "all" ? "Everything" : KIND_LABEL[k]}</button>))}
          </div>
          <div style={{ display: "flex", gap: 8, alignItems: "center" }}>
            <span className="text-muted" style={{ fontSize: 12 }}>From the agents' connection lists, every minute</span>
            <button type="button" className="btn btn-sm btn-ghost" onClick={load}>Refresh</button>
          </div>
        </div>
      </div>
      {err && <div className="flash-messages"><div className="flash danger">{err}</div></div>}
      {server ? (one ? <ServerTraffic d={one} show={show} onServer={onServer} /> : <Loading />)
        : fleet ? <FleetTraffic d={fleet} onServer={onServer} /> : <Loading />}
    </>
  );
}

const Loading = () => <div className="panel"><div className="empty-chart" style={{ minHeight: 140 }} role="status"><b>Loading traffic…</b></div></div>;

function NoData({ name }: { name?: string }) {
  return (
    <div className="panel"><div className="empty-chart" style={{ minHeight: 160 }}>
      <b>No connection data{name ? ` from ${name}` : ""} yet</b>
      <span>Agents send their connection list once a minute after they're updated to this version. Re-run the install command on the server
        (Agents page) and it appears within a couple of minutes. It can be switched off on a machine with <code>INFRAPULSE_FLOWS=0</code>.</span>
    </div></div>
  );
}

function ServerTraffic({ d, show, onServer }: { d: One; show: string; onServer: (t: string) => void }) {
  const me = d.server;
  const f = d.flows;
  const peers = useMemo(() => (f?.peers ?? []).filter((p) => show === "all" || kindOf(p) === show), [f, show]);
  if (!f) return <NoData name={me.name} />;
  const ins = peers.filter((p) => p.dir === "in"), outs = peers.filter((p) => p.dir === "out");
  const pub = f.peers.filter((p) => p.kind === "public" && !p.server);
  const sum = (xs: Peer[], k: "tx_kbs" | "rx_kbs") => xs.reduce((n, p) => n + (p[k] ?? 0), 0);
  return (
    <>
      <div className="kpi-grid">
        <div className="kpi k-ocean"><div className="kpi-top"><span className="kpi-label">Connections</span></div>
          <div className="kpi-value">{f.connections}</div><div className="kpi-sub">to {f.peers.length} addresses · {fmtAgo(f.collected_at)}</div></div>
        <div className="kpi k-mint"><div className="kpi-top"><span className="kpi-label">Inbound</span></div>
          <div className="kpi-value">{f.peers.filter((p) => p.dir === "in").length}</div>
          <div className="kpi-sub">{f.metered ? `${fmtKbs(sum(f.peers.filter((p) => p.dir === "in"), "rx_kbs"))} in` : "clients connecting here"}</div></div>
        <div className="kpi k-violet"><div className="kpi-top"><span className="kpi-label">Outbound</span></div>
          <div className="kpi-value">{f.peers.filter((p) => p.dir === "out").length}</div>
          <div className="kpi-sub">{f.metered ? `${fmtKbs(sum(f.peers.filter((p) => p.dir === "out"), "tx_kbs"))} out` : "services this server uses"}</div></div>
        <div className={`kpi ${pub.some((p) => p.dir === "in") ? "k-sunset" : "k-ocean"}`}><div className="kpi-top"><span className="kpi-label">Public addresses</span></div>
          <div className="kpi-value">{pub.length}</div><div className="kpi-sub">{pub.filter((p) => p.dir === "in").length} connecting in from the internet</div></div>
        <div className="kpi k-mint"><div className="kpi-top"><span className="kpi-label">Network now</span></div>
          <div className="kpi-value" style={{ fontSize: "1.3em" }}>↓ {fmtKbs(me.rx_kbs)}</div><div className="kpi-sub">↑ {fmtKbs(me.tx_kbs)} (all interfaces)</div></div>
        <div className="kpi k-violet"><div className="kpi-top"><span className="kpi-label">This server</span></div>
          <div className="kpi-value" style={{ fontSize: "1.1em", overflowWrap: "anywhere" }}>{me.public_ip ?? "—"}</div>
          <div className="kpi-sub">public IP · {me.ips.join(", ") || "no LAN IP"}</div></div>
      </div>
      {!f.metered && <div className="flash-messages"><div className="flash info">
        This machine reports connections but not bytes per connection (that needs Linux with <code>ss</code>). Lines are sized by the number of connections.</div></div>}

      <div className="panel" style={{ marginBottom: 16 }}>
        <div className="panel-head"><div><div className="panel-title">Traffic map · {me.name}</div>
          <div className="panel-sub">Left: who connects in. Right: what this server connects out to. Line width = traffic{f.metered ? "" : " (connections)"}. Click a server to open its map.</div></div>
          <div className="st-legend">{(["fleet", "private", "public"] as const).map((k) => <span key={k}><i style={{ background: `var(${KIND_COLOR[k]})` }} />{KIND_LABEL[k]}</span>)}</div></div>
        {ins.length + outs.length === 0 ? <div className="empty-chart" style={{ minHeight: 140 }}>No connections{show !== "all" ? " of this kind" : ""} right now.</div>
          : <FlowGraph me={me} ins={ins} outs={outs} metered={f.metered} onServer={onServer} />}
      </div>

      <div className="rep-grid">
        <PeerTable title="Inbound" sub="Clients connecting to this server's ports" rows={ins} metered={f.metered} onServer={onServer} />
        <PeerTable title="Outbound" sub="Services this server connects to" rows={outs} metered={f.metered} onServer={onServer} />
      </div>
    </>
  );
}

function FlowGraph({ me, ins, outs, metered, onServer }: { me: TServer; ins: Peer[]; outs: Peer[]; metered: boolean; onServer: (t: string) => void }) {
  const top = (xs: Peer[]) => [...xs].sort((a, b) => rate(b) - rate(a) || b.conns - a.conns);
  const side = (xs: Peer[]) => { const s = top(xs); return { shown: s.slice(0, MAX_SIDE), rest: s.slice(MAX_SIDE) }; };
  const L = side(ins), R = side(outs);
  const rows = Math.max(L.shown.length + (L.rest.length ? 1 : 0), R.shown.length + (R.rest.length ? 1 : 0), 1);
  const height = Math.max(320, rows * 30 + 60);
  const weight = (p: Peer) => (metered ? rate(p) : p.conns);
  const maxW = Math.max(1e-6, ...[...ins, ...outs].map(weight));
  const build = () => {
    const nodes: Record<string, unknown>[] = [{
      id: "me", name: me.name, x: 0, y: 0, symbolSize: 54, symbol: "roundRect",
      itemStyle: { color: token("--accent"), borderColor: token("--bg2"), borderWidth: 3 },
      label: { show: true, position: "bottom", color: token("--text"), fontWeight: 700, formatter: `${me.name}\n${me.public_ip ?? ""}` },
      tooltip: { formatter: `<b>${me.name}</b><br/>Public IP ${me.public_ip ?? "—"}<br/>${me.ips.join(", ")}` },
    }];
    const links: Record<string, unknown>[] = [];
    const place = (list: Peer[], rest: Peer[], x: number, dir: "in" | "out") => {
      const n = list.length + (rest.length ? 1 : 0);
      list.forEach((p, i) => {
        const id = `${dir}:${p.ip}`, k = kindOf(p), c = token(KIND_COLOR[k] ?? "--series-6");
        const label = p.server ? p.server.name : p.ip;
        nodes.push({
          id, name: label, x, y: (i - (n - 1) / 2) * 30, symbolSize: 14, value: p.server?.table_name ?? "",
          itemStyle: { color: c },
          label: { show: true, position: dir === "in" ? "left" : "right", color: token("--chart-text"), fontSize: 11,
                   formatter: `${label}${p.server ? "" : ` · ${portText(p)}`}` },
          tooltip: { formatter: [`<b>${label}</b>${p.server ? ` (${p.ip})` : ""}`, KIND_LABEL[k] + (p.servers.length ? `: shared by ${p.servers.join(", ")}` : ""),
                                 `${dir === "in" ? "Connects to port" : "Port"} ${p.ports.join(", ")}${p.services.length ? ` (${p.services.join(", ")})` : ""}`,
                                 p.procs.length ? `Program: ${p.procs.join(", ")}` : "", `${p.conns} connection${p.conns === 1 ? "" : "s"}`,
                                 metered ? `↓ ${fmtKbs(p.rx_kbs)} · ↑ ${fmtKbs(p.tx_kbs)}` : ""].filter(Boolean).join("<br/>") },
        });
        const w = 1 + (weight(p) / maxW) * 7;
        links.push({ source: dir === "in" ? id : "me", target: dir === "in" ? "me" : id,
                     lineStyle: { color: c, width: w, opacity: 0.55, curveness: 0.15 } });
      });
      if (rest.length) {
        const id = `${dir}:more`;
        nodes.push({ id, name: `+${rest.length} more`, x, y: (n - 1 - (n - 1) / 2) * 30, symbolSize: 10, itemStyle: { color: token("--series-6") },
                     label: { show: true, position: dir === "in" ? "left" : "right", color: token("--chart-text"), fontSize: 11 },
                     tooltip: { formatter: `${rest.length} more addresses (see the table)` } });
        links.push({ source: dir === "in" ? id : "me", target: dir === "in" ? "me" : id, lineStyle: { color: token("--series-6"), width: 1, opacity: 0.4 } });
      }
    };
    place(L.shown, L.rest, -320, "in");
    place(R.shown, R.rest, 320, "out");
    return {
      tooltip: { ...tip(), trigger: "item" },
      series: [{
        type: "graph", layout: "none", roam: true, data: nodes, links, edgeSymbol: ["none", "arrow"], edgeSymbolSize: 7,
        left: 170, right: 170, top: 20, bottom: 30, emphasis: { focus: "adjacency" },
      }],
    };
  };
  return (
    <div>
      <EChart height={height} deps={[me, ins, outs, metered]} build={build} onClick={pick(onServer)} />
      <div className="text-muted" style={{ fontSize: 12, display: "flex", gap: 8, flexWrap: "wrap" }}>
        {[...ins, ...outs].filter((p) => p.server).map((p) => p.server!).filter((s, i, a) => a.findIndex((x) => x.table_name === s.table_name) === i).map((s) => (
          <button key={s.table_name} type="button" className="btn btn-sm btn-ghost" onClick={() => onServer(s.table_name)}>Open {s.name} →</button>))}
      </div>
    </div>
  );
}

function PeerTable({ title, sub, rows, metered, onServer }: { title: string; sub: string; rows: Peer[]; metered: boolean; onServer: (t: string) => void }) {
  const sorted = [...rows].sort((a, b) => rate(b) - rate(a) || b.conns - a.conns);
  return (
    <div className="panel">
      <div className="panel-head"><div><div className="panel-title">{title} · {rows.length}</div><div className="panel-sub">{sub}</div></div></div>
      {!rows.length ? <div className="empty-chart" style={{ minHeight: 100 }}>None right now.</div> : (
        <div className="table-wrap"><table>
          <thead><tr><th>Address</th><th>Service</th><th className="hide-mobile">Program</th><th>Conn.</th>{metered && <><th>↓ In</th><th>↑ Out</th></>}</tr></thead>
          <tbody>{sorted.map((p) => (
            <tr key={p.dir + p.ip}>
              <td><span className="mono">{p.ip}</span>
                <div style={{ fontSize: 11, display: "flex", gap: 6, alignItems: "center" }}>
                  <i style={{ width: 8, height: 8, borderRadius: 2, display: "inline-block", background: `var(${KIND_COLOR[kindOf(p)]})` }} />
                  {p.server ? <button type="button" className="linkish" onClick={() => onServer(p.server!.table_name)}>{p.server.name}</button>
                    : <span className="text-muted">{KIND_LABEL[kindOf(p)]}{p.servers.length ? ` (${p.servers.join(", ")})` : ""}</span>}</div></td>
              <td>{portText(p)}</td>
              <td className="hide-mobile text-muted">{p.procs.join(", ") || "—"}</td>
              <td className="mono">{p.conns}</td>
              {metered && <><td className="mono">{fmtKbs(p.rx_kbs)}</td><td className="mono">{fmtKbs(p.tx_kbs)}</td></>}
            </tr>))}</tbody>
        </table></div>)}
    </div>
  );
}

function FleetTraffic({ d, onServer }: { d: Fleet; onServer: (t: string) => void }) {
  const reporting = new Set(d.outside.map((o) => o.table_name));
  if (!reporting.size) return <NoData />;
  const byT = new Map(d.servers.map((s) => [s.table_name, s]));
  const involved = d.servers.filter((s) => reporting.has(s.table_name) || d.links.some((l) => l.a === s.table_name || l.b === s.table_name));
  const maxB = Math.max(1, ...d.links.map((l) => l.bytes || l.conns));
  const num = (o: Fleet["outside"][number], k: string) => Number(o[k] ?? 0);
  const build = () => {
    const n = involved.length, R = 220;
    const nodes: Record<string, unknown>[] = involved.map((s, i) => ({
      id: s.table_name, name: s.name, value: s.table_name,
      x: Math.cos((2 * Math.PI * i) / Math.max(1, n) - Math.PI / 2) * R, y: Math.sin((2 * Math.PI * i) / Math.max(1, n) - Math.PI / 2) * R,
      symbol: "roundRect", symbolSize: 30, itemStyle: { color: token(s.status === "up" ? "--accent" : "--red") },
      label: { show: true, position: "bottom", color: token("--text"), fontSize: 11 },
      tooltip: { formatter: `<b>${s.name}</b><br/>${s.site} · public ${s.public_ip ?? "—"}<br/>${s.ips.join(", ")}<br/>Click for its traffic map` },
    }));
    nodes.push({ id: "internet", name: "Internet", x: 0, y: 0, symbol: "circle", symbolSize: 46, itemStyle: { color: token("--orange") },
                 label: { show: true, position: "inside", color: "#fff", fontWeight: 700, fontSize: 11 },
                 tooltip: { formatter: "Public addresses outside your servers" } });
    const links: Record<string, unknown>[] = d.links.map((l) => ({
      source: l.a, target: l.b, lineStyle: { color: token("--green"), width: 1.5 + ((l.bytes || l.conns) / maxB) * 6, opacity: 0.7, curveness: 0.2 },
      tooltip: { formatter: `${byT.get(l.a)?.name} ↔ ${byT.get(l.b)?.name}<br/>${l.conns} connections${l.services.length ? `<br/>${l.services.join(", ")}` : ""}` },
    }));
    for (const o of d.outside) {
      const peers = num(o, "public_peers");
      if (!peers) continue;
      links.push({ source: o.table_name, target: "internet", lineStyle: { color: token("--orange"), width: 1 + Math.min(6, peers / 4), opacity: 0.4, type: "dashed" },
                   tooltip: { formatter: `${byT.get(o.table_name)?.name}: ${peers} public addresses, ${num(o, "public_conns")} connections` } });
    }
    return { tooltip: { ...tip(), trigger: "item" },
             series: [{ type: "graph", layout: "none", roam: true, data: nodes, links, top: 30, bottom: 40, left: 60, right: 60, emphasis: { focus: "adjacency" } }] };
  };
  return (
    <>
      <div className="panel" style={{ marginBottom: 16 }}>
        <div className="panel-head"><div><div className="panel-title">Who talks to whom</div>
          <div className="panel-sub">Green lines: your servers connecting to each other. Orange dashed: connections to public internet addresses. Click a server for its own map.</div></div></div>
        <EChart height={520} deps={[d]} build={build} onClick={pick(onServer)} />
      </div>
      <div className="panel">
        <div className="panel-head"><div><div className="panel-title">Per server</div><div className="panel-sub">Latest connection list from each agent</div></div></div>
        <div className="table-wrap"><table>
          <thead><tr><th>Server</th><th>Public IP</th><th>Internet addresses</th><th>Private addresses</th><th className="hide-mobile">Talks to</th><th>Updated</th><th /></tr></thead>
          <tbody>{d.servers.map((s) => {
            const o = d.outside.find((x) => x.table_name === s.table_name);
            const talks = d.links.filter((l) => l.a === s.table_name || l.b === s.table_name).map((l) => byT.get(l.a === s.table_name ? l.b : l.a)?.name).filter(Boolean);
            return (
              <tr key={s.table_name}>
                <td><b>{s.name}</b><div className="text-muted" style={{ fontSize: 12 }}>{s.site}</div></td>
                <td className="mono">{s.public_ip ?? "—"}</td>
                <td>{o ? `${num(o, "public_peers")} (${num(o, "public_conns")} conn.)` : "—"}</td>
                <td>{o ? `${num(o, "private_peers")} (${num(o, "private_conns")} conn.)` : "—"}</td>
                <td className="hide-mobile">{talks.join(", ") || "—"}</td>
                <td className="text-muted">{o ? fmtAgo(String(o.collected_at)) : "no data (update agent)"}</td>
                <td style={{ textAlign: "right" }}><button type="button" className="btn btn-sm btn-ghost" onClick={() => onServer(s.table_name)}>Traffic map</button>
                  <Link to={`/servers/${s.table_name}`} className="btn btn-sm btn-ghost">Server</Link></td>
              </tr>);
          })}</tbody>
        </table></div>
      </div>
    </>
  );
}

/** Graph node click → open that server's map (nodes carry the table name as value). */
const pick = (onServer: (t: string) => void) => (p: { dataType?: string; data?: unknown }) => {
  const v = (p.data as { value?: string } | undefined)?.value;
  if (p.dataType === "node" && v) onServer(v);
};
