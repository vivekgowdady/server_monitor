import { describe, expect, it } from "vitest";
import { addNew, diagramFileName, offered, toDiagram, type DiagramTopo } from "./diagram";
import { autosaveRecord, editorInfo, switchOwner } from "./diagramEditor";

const node = (id: string, type: string, name: string, detail = "", engine?: string) => ({ id, type, name, detail, engine });
const topo: DiagramTopo = {
  sites: [
    { name: "HQ", nodes: [{ type: "server", name: "web" }, { type: "switch", name: "core" }, { type: "camera", name: "gate" }] },
    { name: "Branch", nodes: [{ type: "camera", name: "gate" }] }],
  graph: {
    nodes: [node("hub", "hub", "InfraPulse"), node("site:HQ", "site", "HQ"), node("net:10.0.0.0/24", "subnet", "10.0.0.0/24"), node("pub:203.0.113.5", "public-ip", "203.0.113.5"),
      node("srv:web", "server", "web", "online"), node("srv:bare", "server", "bare", "offline"), node("dev:1", "switch", "core", "10.0.0.2 · 4/4 replies"),
      node("dev:2", "camera", "gate", "10.0.0.9:554 · ok"), node("dev:3", "toaster", "odd", "odd.local · no reply"), node("db:1", "database", "orders", "postgres · 10.0.0.5:5432", "postgres"),
      node("db:2", "database", "far", "mysql · db.example.com:3306", "mysql")],
    edges: [{ source: "hub", target: "site:HQ", kind: "uplink" }, { source: "site:HQ", target: "srv:web", kind: "site" }, { source: "srv:web", target: "net:10.0.0.0/24", kind: "lan" },
      { source: "srv:web", target: "pub:203.0.113.5", kind: "wan" }, { source: "net:10.0.0.0/24", target: "dev:1", kind: "device" }, { source: "net:10.0.0.0/24", target: "dev:2", kind: "device" },
      { source: "srv:web", target: "db:1", kind: "database" }, { source: "site:HQ", target: "db:2", kind: "database" },
      { source: "dev:1", target: "srv:web", kind: "lldp", label: "LLDP · Gi0/1 ↔ eth0" }, { source: "srv:web", target: "dev:1", kind: "lldp", label: "LLDP · eth0 ↔ Gi0/1" }] },
  servers: [
    { id: "srv:web", site: "HQ", hostname: "web01", public_ip: "203.0.113.5", os: "Ubuntu 24.04", pm2: 1, containers: 3,
      nets: [{ iface: "eth0", ip: "10.0.0.5", net: "10.0.0.0/24", private: true }] },
    { id: "srv:bare", site: "Unassigned", hostname: null, public_ip: null, os: null, pm2: 0, containers: 0, nets: [] }],
};

describe("toDiagram", () => {
  const d = toDiagram(topo, new Date("2026-12-24T10:00:00Z"));
  const get = (id: string) => d.nodes.find((n) => n.id === id)!;

  it("keeps devices and leaves out the map's own helper nodes", () => {
    expect(d.nodes.filter((n) => n.kind === "device" || n.kind === "item").map((n) => n.id).sort())
      .toEqual(["db:1", "db:2", "dev:1", "dev:2", "dev:3", "srv:bare", "srv:web"]);
  });
  it("describes a server with what is known about it", () => {
    expect(get("srv:web")).toMatchObject({ role: "server", ip: "10.0.0.5", os: "Ubuntu 24.04", vlan: "net:10.0.0.0/24", tags: ["HQ"] });
    expect(get("srv:web").services!.map((s) => s.note)).toEqual(["1 app", "3 containers"]);
    expect(get("srv:web").fields).toContainEqual({ name: "Public IP", value: "203.0.113.5" });
    expect(get("srv:bare")).not.toHaveProperty("ip");
  });
  it("reads device addresses, and doesn't guess a site or address", () => {
    expect(get("dev:2").ip).toBe("10.0.0.9");
    expect(get("dev:2").tags).toBeUndefined();             // "gate" exists at two sites
    expect(get("dev:3")).toMatchObject({ role: "other", type: "device" });
    expect(get("dev:3").ip).toBeUndefined();
  });
  it("puts a database inside its server, or on a card of its own", () => {
    expect(get("db:1")).toMatchObject({ kind: "item", parent: "srv:web", note: "postgres" });
    expect(get("db:2")).toMatchObject({ kind: "device", type: "database" });
  });
  it("draws a cable once, only from LLDP, between ports that exist", () => {
    expect(d.links).toHaveLength(1);
    for (const end of [d.links[0].a, d.links[0].b]) expect(get(end.node).ports!.map((p) => p.id)).toContain(end.port);
  });
  it("has unique ids, known parents and known networks, and downloads no icons", () => {
    const ids = d.nodes.map((n) => n.id);
    expect(new Set(ids).size).toBe(ids.length);
    for (const n of d.nodes) {
      if (n.parent) expect(ids).toContain(n.parent);
      for (const v of [n.vlan, ...(n.ports ?? []).map((p) => p.untagged)]) if (v) expect(d.vlans.map((x) => x.id)).toContain(v);
      for (const i of n.icons ?? []) expect(i).toMatch(/^glyph-/);
    }
  });
  it("copes with an empty fleet", () => {
    expect(toDiagram({ sites: [], graph: { nodes: [], edges: [] }, servers: [] }).nodes.map((n) => n.kind)).toEqual(["title", "legend"]);
  });
  it("names the file by date", () => expect(diagramFileName(new Date("2026-12-24T10:00:00Z"))).toBe("infrapulse-2026-12-24.homelab.json"));
});

describe("addNew", () => {
  const without = (...ids: string[]): DiagramTopo => ({ ...topo, graph: { nodes: topo.graph.nodes.filter((n) => !ids.includes(n.id)),
    edges: topo.graph.edges.filter((e) => !ids.includes(e.source) && !ids.includes(e.target)) } });
  const now = toDiagram(topo);

  it("adds a new device with its cable, and keeps edits", () => {
    const old = toDiagram(without("dev:1"));
    const edited = { ...old, nodes: old.nodes.map((n) => (n.id === "srv:web" ? { ...n, name: "renamed", x: 50 } : n)) };
    const r = addNew(edited, now, offered(old));
    expect(r.added).toEqual(["core"]);
    expect(r.diagram.nodes.find((n) => n.id === "srv:web")).toMatchObject({ name: "renamed", x: 50 });
    expect(r.diagram.links).toHaveLength(1);
    expect(addNew(r.diagram, now, r.known).changed).toBe(false);
  });
  it("doesn't bring back what someone deleted, nor point at it", () => {
    const d = { ...now, nodes: now.nodes.filter((n) => n.id !== "dev:2"), links: [] };
    expect(addNew(d, now, offered(now))).toMatchObject({ added: [], changed: false });
    const old = toDiagram(without("dev:2"));
    const r = addNew({ ...old, vlans: [] }, now, offered(old));      // its network was deleted
    expect(r.added).toEqual(["gate"]);
    expect(r.diagram.nodes.find((n) => n.id === "dev:2")).not.toHaveProperty("vlan");
  });
  it("adds a server together with the database inside it", () =>
    expect(addNew(toDiagram(without("srv:web", "db:1")), now, offered(toDiagram(without("srv:web", "db:1")))).added.sort()).toEqual(["orders", "web"]));
  it("doesn't lay a second cable into a port someone wired by hand", () => {
    const old = toDiagram(without("dev:1"));
    const own = { id: "mine", kind: "cable" as const, a: { node: "srv:web", port: "eth0" }, b: { node: "x", port: "1" }, speed: "" };
    expect(addNew({ ...old, links: [own] }, now, offered(old)).diagram.links).toEqual([own]);
  });
  it("leaves someone's own drawing alone", () => {
    const own = { ...now, nodes: [{ kind: "device", id: "mine" }], links: [] };
    expect(addNew(own, now, offered(toDiagram(without("dev:1"))))).toMatchObject({ added: [], changed: false });
  });
});

describe("hosted editor", () => {
  const answer = (body: string, ok = true) => (async () => ({ ok, json: async () => JSON.parse(body) })) as unknown as typeof fetch;
  it("is found by its version file, not by the app's fallback page", async () => {
    expect(await editorInfo(answer('{"version":"0.6.1"}'))).toEqual({ version: "0.6.1" });
    expect(await editorInfo(answer("<!doctype html>"))).toBeNull();
    expect(await editorInfo(answer("{}", false))).toBeNull();
  });
  it("saves in the editor's own format", () => {
    const r = JSON.parse(autosaveRecord(toDiagram(topo), "x.homelab.json"));
    expect(r).toMatchObject({ FileName: "x.homelab.json", Dirty: true });
    expect(JSON.parse(r.Project).schemaVersion).toBe(3);
  });
  it("gives each account of a shared browser its own diagram and loses none", () => {
    expect(switchOwner(1, 1, "A", null)).toEqual({ keep: null, open: "A" });
    expect(switchOwner(1, 2, "A", "B")).toEqual({ keep: { key: "infrapulse-autosave-1", value: "A" }, open: "B" });
    expect(switchOwner(1, 2, "A", null).open).toBeNull();
    expect(switchOwner(1, 2, null, "B")).toEqual({ keep: null, open: "B" });
    expect(switchOwner(null, 2, "old", null)).toEqual({ keep: null, open: "old" });
  });
});
