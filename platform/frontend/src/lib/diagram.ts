// The monitored network as a homelab-diagram project file (https://github.com/Goblinmine/homelab-diagram, format 3).
// Only what InfraPulse knows goes in: cables come from LLDP neighbours, never guessed. Positions are left out, so
// the editor arranges the cards. Icons are the editor's built-in glyphs, so opening a file downloads nothing.

export type DiagramTopo = {
  sites: { name: string; nodes: { type: string; name: string }[] }[];
  graph: {
    nodes: { id: string; type: string; name: string; detail: string; engine?: string }[];
    edges: { source: string; target: string; kind: string; label?: string }[];
  };
  servers: { id: string; site: string; hostname: string | null; public_ip: string | null; os: string | null;
    nets: { iface: string; ip: string; net: string; private: boolean }[]; pm2: number; containers: number }[];
};
type Field = { name: string; value: string; show?: boolean };
type DPort = { id: string; label: string; untagged?: string };
export type DNode = { kind: string; id: string; name?: string; parent?: string; role?: string; type?: string; ip?: string; os?: string;
  vlan?: string; icons?: string[]; ports?: DPort[]; services?: { icon: string; name: string; note: string }[]; note?: string; tags?: string[]; fields?: Field[] };
export type DLink = { id: string; kind: "cable"; a: { node: string; port: string }; b: { node: string; port: string }; speed: string };
export type Diagram = { schemaVersion: 3; meta: { title: string; labels: string[] }; redaction: Record<string, boolean>;
  vlans: { id: string; name: string; subnet: string; color: string }[]; nodes: DNode[]; links: DLink[] };

/** InfraPulse type → how the editor arranges the card, the text on its tab, and its icon. */
const KIND: Record<string, [role: string, tab: string, icon: string]> = {
  server: ["server", "server", "glyph-server"], router: ["firewall", "router", "glyph-router"], firewall: ["firewall", "firewall", "glyph-shield"],
  switch: ["switch", "switch", "glyph-switch"], access_point: ["ap", "access point", "glyph-antenna"], ups: ["ups", "UPS", "glyph-ups"],
  ec2: ["cloud", "EC2", "glyph-cloud"], rds: ["cloud", "RDS", "glyph-cloud"], database: ["other", "database", "glyph-pool"],
  dvr: ["other", "DVR", "glyph-hdd"], nvr: ["other", "NVR", "glyph-hdd"], camera: ["other", "camera", "glyph-nic"], printer: ["other", "printer", "glyph-nic"],
};
const COLORS = ["#58a6ff", "#3fb950", "#f0883e", "#bc8cff", "#39c5cf", "#e3b341", "#f778ba", "#a5d6ff"];
const IPV4 = /(?:^|[\s·])((?:\d{1,3}\.){3}\d{1,3})(?=$|[\s:·])/;

export function toDiagram(topo: DiagramTopo, now = new Date()): Diagram {
  const { nodes, edges } = topo.graph;
  const byId = new Map(nodes.map((n) => [n.id, n]));
  const servers = new Map(topo.servers.map((s) => [s.id, s]));
  const subnets = nodes.filter((n) => n.type === "subnet");
  const vlans = subnets.map((n, i) => ({ id: n.id, name: n.name, subnet: n.name, color: COLORS[i % COLORS.length] }));

  // Which site a device belongs to; a name used at two sites stays without one rather than getting the wrong one.
  const siteOf = new Map<string, string | null>();
  for (const s of topo.sites) for (const n of s.nodes) {
    const k = `${n.type}|${n.name}`;
    siteOf.set(k, siteOf.has(k) && siteOf.get(k) !== s.name ? null : s.name);
  }
  const neighbour = (id: string, ok: (type: string) => boolean) => {
    for (const e of edges) {
      const o = e.target === id ? byId.get(e.source) : e.source === id ? byId.get(e.target) : undefined;
      if (o && e.kind !== "lldp" && ok(o.type)) return o.id;
    }
    return undefined;
  };

  const out = new Map<string, DNode>();
  for (const n of nodes) {
    if (["hub", "site", "cloud-region", "subnet", "public-ip"].includes(n.type)) continue;
    if (n.type === "database") {
      const host = neighbour(n.id, (t) => t === "server" || t === "ec2" || t === "rds");
      if (host) {
        out.set(n.id, { kind: "item", id: n.id, parent: host, name: n.name, type: "DB", icons: ["glyph-pool"], ...(n.engine ? { note: n.engine } : {}) });
        continue;
      }
    }
    const [role, tab, icon] = KIND[n.type] ?? ["other", "device", "glyph-nic"];
    const srv = servers.get(n.id);
    const lan = srv?.nets.find((x) => x.private);
    const vlan = lan ? `net:${lan.net}` : neighbour(n.id, (t) => t === "subnet");
    const ip = srv ? lan?.ip ?? srv.public_ip ?? undefined : IPV4.exec(n.detail)?.[1];
    const site = srv?.site ?? siteOf.get(`${n.type}|${n.name}`) ?? undefined;
    const fields: Field[] = [];
    if (site) fields.push({ name: "Site", value: site, show: true });
    if (srv?.hostname && srv.hostname !== n.name) fields.push({ name: "Hostname", value: srv.hostname });
    if (srv?.public_ip && srv.public_ip !== ip) fields.push({ name: "Public IP", value: srv.public_ip });
    if (n.type === "database") fields.push({ name: "Address", value: n.detail });
    const ports: DPort[] = [];
    for (const x of srv?.nets ?? []) if (x.iface && !ports.some((p) => p.id === x.iface))
      ports.push({ id: x.iface, label: x.iface, ...(byId.has(`net:${x.net}`) ? { untagged: `net:${x.net}` } : {}) });
    const services = [
      ...(srv?.pm2 ? [{ icon: "glyph-app", name: "PM2", note: `${srv.pm2} app${srv.pm2 === 1 ? "" : "s"}` }] : []),
      ...(srv?.containers ? [{ icon: "glyph-docker", name: "Docker", note: `${srv.containers} container${srv.containers === 1 ? "" : "s"}` }] : [])];
    out.set(n.id, { kind: "device", id: n.id, role, name: n.name, type: tab, icons: [icon],
      ...(ip ? { ip } : {}), ...(srv?.os ? { os: srv.os } : {}), ...(vlan && byId.has(vlan) ? { vlan } : {}),
      ...(ports.length ? { ports } : {}), ...(services.length ? { services } : {}), ...(site ? { tags: [site] } : {}), ...(fields.length ? { fields } : {}) });
  }

  // LLDP says which port is wired to which: real cables. A port takes one cable, so a second report of one is skipped.
  const links: DLink[] = [];
  const used = new Set<string>();
  const port = (id: string, name: string) => {
    const d = out.get(id)!;
    d.ports ??= [];
    if (!d.ports.some((p) => p.id === name)) d.ports.push({ id: name, label: name });
    return { node: id, port: name };
  };
  for (const e of edges) {
    if (e.kind !== "lldp" || out.get(e.source)?.kind !== "device" || out.get(e.target)?.kind !== "device") continue;
    const [pa, pb] = (e.label ?? "").replace(/^LLDP · /, "").split(" ↔ ").map((x) => x.trim());
    const a = pa || "?", b = pb || "?", ka = `${e.source}|${a}`, kb = `${e.target}|${b}`;
    if (used.has(ka) || used.has(kb)) continue;
    used.add(ka).add(kb);
    links.push({ id: `lldp:${[ka, kb].sort().join("|")}`, kind: "cable", a: port(e.source, a), b: port(e.target, b), speed: "" });
  }

  return {
    schemaVersion: 3,
    meta: { title: "InfraPulse network", labels: [`Exported ${now.toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric" })}`] },
    redaction: { domain: true, ssidNames: true, fields: true, publicIps: true },
    vlans,
    nodes: [{ kind: "title", id: "title" }, ...(vlans.length ? [{ kind: "vlanTable", id: "networks" }] : []), { kind: "legend", id: "legend" }, ...out.values()],
    links,
  };
}

/** Everything InfraPulse put in a diagram, by id: what it has offered once, it doesn't add again after someone deletes it. */
export const offered = (d: Diagram) => [...d.vlans.map((v) => v.id), ...d.nodes.filter((n) => n.kind === "device" || n.kind === "item").map((n) => n.id), ...d.links.map((l) => l.id)];

/**
 * Add what is monitored now but wasn't offered before to a saved diagram, and change nothing else in it: moved, renamed
 * and deleted things stay as they are. A diagram without anything of InfraPulse's (someone's own drawing) is left alone.
 */
export function addNew(saved: Diagram, now: Diagram, known: string[]): { diagram: Diagram; added: string[]; known: string[]; changed: boolean } {
  const seen = new Set(known);
  const nodes = [...(saved.nodes ?? [])], links = [...(saved.links ?? [])], vlans = [...(saved.vlans ?? [])];
  if (!nodes.some((n) => seen.has(n.id))) return { diagram: saved, added: [], known, changed: false };
  const fresh = (id: string, have: { id: string }[]) => !seen.has(id) && !have.some((x) => x.id === id);
  for (const v of now.vlans) if (fresh(v.id, vlans)) { vlans.push(v); seen.add(v.id); }
  const net = (id?: string) => (id && vlans.some((v) => v.id === id) ? id : undefined);
  const added: string[] = [];
  for (const n of [...now.nodes].sort((a, b) => Number(a.kind === "item") - Number(b.kind === "item"))) {
    if ((n.kind !== "device" && n.kind !== "item") || !fresh(n.id, nodes) || (n.parent && !nodes.some((x) => x.id === n.parent))) continue;
    const { vlan, ports, ...rest } = n;
    nodes.push({ ...rest, ...(net(vlan) ? { vlan } : {}),
      ...(ports ? { ports: ports.map(({ untagged, ...p }) => (net(untagged) ? { ...p, untagged } : p)) } : {}) });
    seen.add(n.id);
    added.push(n.name ?? n.id);
  }
  let cables = 0;
  for (const l of now.links) {
    if (!fresh(l.id, links)) continue;
    const ends = [l.a, l.b].map((e) => ({ e, i: nodes.findIndex((n) => n.id === e.node) }));
    const taken = links.some((x) => [x.a, x.b].some((p) => [l.a, l.b].some((q) => p.node === q.node && p.port === q.port)));
    if (taken || ends.some((x) => x.i < 0)) continue;
    for (const { e, i } of ends) if (!nodes[i].ports?.some((p) => p.id === e.port))
      nodes[i] = { ...nodes[i], ports: [...(nodes[i].ports ?? []), { id: e.port, label: e.port }] };
    links.push(l); seen.add(l.id); cables++;
  }
  return { diagram: { ...saved, vlans, nodes, links }, added, known: [...seen], changed: added.length > 0 || cables > 0 || vlans.length > (saved.vlans ?? []).length };
}

export const diagramFileName = (now = new Date()) => `infrapulse-${now.toISOString().slice(0, 10)}.homelab.json`;

export function downloadDiagram(topo: DiagramTopo) {
  const url = URL.createObjectURL(new Blob([JSON.stringify(toDiagram(topo), null, 2)], { type: "application/json" }));
  const a = document.createElement("a");
  a.href = url; a.download = diagramFileName(); document.body.appendChild(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
