import { describe, expect, it } from "vitest";
import { filterByStatus, gridLayout, hierarchyLayout, loadPrefs, parents, savePrefs, sizeScale, summarize, type GNode, type Status } from "./topology";

const n = (id: string, type: string, status: Status = "unknown"): GNode => ({ id, type, status, name: id, detail: "" });
// hub → site A → server 1 → subnet → camera (down); site A → router (up); site B → server 2 (warning); lone device not linked
const nodes = [n("hub", "hub", "up"), n("site:A", "site"), n("site:B", "site"), n("srv:1", "server", "up"), n("net:1", "subnet"),
  n("dev:cam", "camera", "down"), n("dev:rtr", "router", "up"), n("srv:2", "server", "warning"), n("dev:lone", "switch", "up")];
const edges = [{ source: "site:A", target: "hub" }, { source: "hub", target: "site:B" }, { source: "site:A", target: "srv:1" },
  { source: "srv:1", target: "net:1" }, { source: "net:1", target: "dev:cam" }, { source: "site:A", target: "dev:rtr" }, { source: "site:B", target: "srv:2" }];

describe("parents", () => {
  it("follows edges in either direction from the hub", () => {
    const p = parents(nodes, edges);
    expect(p.get("site:A")).toBe("hub");
    expect(p.get("dev:cam")).toBe("net:1");
    expect(p.has("hub")).toBe(false);
    expect(p.has("dev:lone")).toBe(false);
  });
  it("is empty without a hub", () => {
    expect(parents([n("a", "server")], []).size).toBe(0);
  });
});

describe("hierarchyLayout", () => {
  const pos = hierarchyLayout(nodes, edges, 800, 600);
  it("places every node", () => expect(pos.size).toBe(nodes.length));
  it("puts each hop one row lower", () => {
    const y = (id: string) => pos.get(id)![1];
    expect(y("hub")).toBe(0);
    expect(y("site:A")).toBeGreaterThan(y("hub"));
    expect(y("srv:1")).toBeGreaterThan(y("site:A"));
    expect(y("dev:cam")).toBeGreaterThan(y("net:1"));
  });
  it("puts nodes not linked to the hub on the last row", () => {
    expect(pos.get("dev:lone")![1]).toBe(Math.max(...[...pos.values()].map((p) => p[1])));
  });
});

describe("gridLayout", () => {
  it("gives every node its own cell", () => {
    const pos = gridLayout(nodes, 800);
    expect(new Set([...pos.values()].map((p) => p.join())).size).toBe(nodes.length);
  });
});

describe("filterByStatus", () => {
  it("keeps everything when nothing is chosen", () => {
    expect(filterByStatus(nodes, edges, new Set()).nodes).toHaveLength(nodes.length);
  });
  it("keeps matching devices and their path to the hub", () => {
    const r = filterByStatus(nodes, edges, new Set<Status>(["down"]));
    expect(r.nodes.map((x) => x.id).sort()).toEqual(["dev:cam", "hub", "net:1", "site:A", "srv:1"]);
    expect(r.edges.every((e) => r.nodes.some((x) => x.id === e.source) && r.nodes.some((x) => x.id === e.target))).toBe(true);
  });
  it("never matches structural nodes on their own", () => {
    const r = filterByStatus(nodes, edges, new Set<Status>(["unknown"]));
    expect(r.nodes.map((x) => x.id)).toEqual(["hub"]);
  });
  it("keeps a matching device that isn't linked to the hub", () => {
    expect(filterByStatus(nodes, edges, new Set<Status>(["up"])).nodes.map((x) => x.id)).toContain("dev:lone");
  });
});

describe("summarize", () => {
  it("counts devices by status, not sites or networks", () => {
    expect(summarize(nodes, edges)).toEqual({ devices: 5, connections: 7, up: 3, down: 1, warning: 1, unknown: 0 });
  });
});

describe("prefs", () => {
  it("round-trips and rejects bad values", () => {
    const mem = new Map<string, string>();
    const store = { getItem: (k: string) => mem.get(k) ?? null, setItem: (k: string, v: string) => void mem.set(k, v) };
    expect(loadPrefs(store).layout).toBe("force");
    savePrefs({ layout: "manual", size: "lg", labels: false, positions: { a: [1, 2] } }, store);
    expect(loadPrefs(store)).toEqual({ layout: "manual", size: "lg", labels: false, positions: { a: [1, 2] } });
    mem.set("infrapulse.topology", JSON.stringify({ layout: "spiral", size: 9, labels: "yes", positions: { a: [1], b: [1, NaN], c: [3, 4] } }));
    expect(loadPrefs(store)).toEqual({ layout: "force", size: "md", labels: true, positions: { c: [3, 4] } });
    mem.set("infrapulse.topology", "{not json");
    expect(loadPrefs(store).layout).toBe("force");
  });
  it("scales node sizes from Medium", () => {
    expect(sizeScale("md")).toBe(1);
    expect(sizeScale("xl")).toBeCloseTo(72 / 44);
  });
});
