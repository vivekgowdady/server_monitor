import { describe, expect, it } from "vitest";
import { busiestFlows, crowdScale, LARGE_GRAPH, liveState, showsLabel, type Flow, type GEdge, circularLayout, filterByStatus, filterByType, filterLinks, trafficFlows, forceLayout, gridLayout, hierarchyLayout, loadPrefs, metricLines, overlayLevel, overlayText, overlayValue, parents, savePrefs, sizeScale, summarize, topBy, type GNode, type Status } from "./topology";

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
    const layers = { links: false, status: true, flow: false, flowText: true, addresses: true, minimap: false };
    savePrefs({ layout: "manual", size: "lg", labels: false, overlay: "cpu", positions: { a: [1, 2] }, layers }, store);
    expect(loadPrefs(store)).toEqual({ layout: "manual", size: "lg", labels: false, overlay: "cpu", positions: { a: [1, 2] }, layers });
    mem.set("infrapulse.topology", JSON.stringify({ layout: "spiral", size: 9, labels: "yes", overlay: "heat", positions: { a: [1], b: [1, NaN], c: [3, 4] } }));
    expect(loadPrefs(store)).toMatchObject({ layout: "force", size: "md", labels: true, overlay: "status", positions: { c: [3, 4] },
      layers: { links: true, flow: true, flowText: false, minimap: true } });
    mem.set("infrapulse.topology", "{not json");
    expect(loadPrefs(store).layout).toBe("force");
  });
  it("scales node sizes from Medium", () => {
    expect(sizeScale("md")).toBe(1);
    expect(sizeScale("xl")).toBeCloseTo(72 / 44);
  });
});

describe("metric overlays", () => {
  const m = (id: string, metrics: GNode["metrics"]): GNode => ({ ...n(id, "server", "up"), metrics });
  const ns = [m("a", { cpu: 30, rx_kbs: 10 }), m("b", { cpu: 95, tx_kbs: 2048 }), m("c", {}), n("d", "router", "up"), m("e", { cpu: 70 })];
  it("reads only measured values", () => {
    expect(overlayValue(ns[0].metrics, "cpu")).toBe(30);
    expect(overlayValue(ns[2].metrics, "cpu")).toBeNull();
    expect(overlayValue(undefined, "cpu")).toBeNull();
    expect(overlayValue(ns[1].metrics, "traffic")).toBe(2048);       // in + out; a missing side counts as 0 only when the other exists
    expect(overlayValue(ns[2].metrics, "traffic")).toBeNull();
  });
  it("grades against the zones", () => {
    expect(overlayLevel(30, "cpu")).toBe("ok");
    expect(overlayLevel(70, "cpu")).toBe("warn");
    expect(overlayLevel(95, "cpu")).toBe("crit");
    expect(overlayLevel(5000, "traffic")).toBe("ok");                // no zones for traffic
    expect(overlayLevel(null, "loss")).toBe("ok");
  });
  it("formats values", () => {
    expect(overlayText(42.4, "cpu")).toBe("42%");
    expect(overlayText(0.5, "loss")).toBe("0.5%");
    expect(overlayText(3.25, "latency")).toBe("3.3 ms");
    expect(overlayText(2048, "traffic")).toBe("2.0 MB/s");
  });
  it("ranks the top nodes, skipping unmeasured ones", () => {
    expect(topBy(ns, "cpu", 2).map((x) => x.node.id)).toEqual(["b", "e"]);
    expect(topBy(ns, "cpu").length).toBe(3);
    expect(topBy(ns, "status")).toEqual([]);
  });
});

describe("metricLines", () => {
  it("lists only measured readings", () => {
    expect(metricLines(undefined)).toEqual([]);
    expect(metricLines({ at: "x" })).toEqual([]);
    expect(metricLines({ cpu: 42.4, disk: 91, rx_kbs: 10, uptime_secs: 3700 })).toEqual(["CPU 42% · Disk 91%", "In 10.0 KB/s", "Up 1h 1m"]);
    expect(metricLines({ latency_ms: 3.25, loss_pct: 0 })).toEqual(["Latency 3.3 ms · Loss 0%"]);
    expect(metricLines({ connections: 12, max_connections: 100, tps: 3.5 })).toEqual(["Connections 12/100 · 3.5 tps"]);
  });
});

describe("forceLayout", () => {
  const dist = (p: Map<string, [number, number]>, a: string, b: string) => Math.hypot(p.get(a)![0] - p.get(b)![0], p.get(a)![1] - p.get(b)![1]);
  it("places every node at a finite spot, connected nodes nearer than the rest, none on top of another", () => {
    const pos = forceLayout(nodes, edges, 800, 600);
    expect(pos.size).toBe(nodes.length);
    expect([...pos.values()].every(([x, y]) => isFinite(x) && isFinite(y))).toBe(true);
    const linked = edges.map((e) => dist(pos, e.source, e.target));
    const ids = nodes.map((x) => x.id);
    const all = ids.flatMap((a, i) => ids.slice(i + 1).map((b) => dist(pos, a, b)));
    expect(linked.reduce((a, b) => a + b) / linked.length).toBeLessThan(all.reduce((a, b) => a + b) / all.length);
    expect(Math.min(...all)).toBeGreaterThan(25);
  });
  it("gives the same picture every time", () => {
    expect([...forceLayout(nodes, edges, 800, 600)]).toEqual([...forceLayout(nodes, edges, 800, 600)]);
  });
  it("handles empty and single-node maps", () => {
    expect(forceLayout([], [], 800, 600).size).toBe(0);
    expect(forceLayout([n("hub", "hub")], [], 800, 600).size).toBe(1);
  });
  it("lays out a 400-node network quickly", () => {
    const big = [n("hub", "hub"), ...Array.from({ length: 399 }, (_, i) => n(`d${i}`, "server"))];
    const bigEdges = big.slice(1).map((x, i) => ({ source: i < 20 ? "hub" : `d${i % 20}`, target: x.id }));
    const t0 = performance.now();
    const pos = forceLayout(big, bigEdges, 1200, 620);
    expect(pos.size).toBe(400);
    expect(performance.now() - t0).toBeLessThan(3000);
  });
});

describe("circularLayout", () => {
  it("puts every node on one circle", () => {
    const pos = circularLayout(nodes, edges, 800, 600);
    const radii = [...pos.values()].map(([x, y]) => Math.hypot(x, y));
    expect(pos.size).toBe(nodes.length);
    expect(Math.max(...radii) - Math.min(...radii)).toBeLessThan(1);
  });
});

describe("type and link filters", () => {
  it("keeps devices of the chosen types with their path", () => {
    expect(filterByType(nodes, edges, new Set(["router"])).nodes.map((x) => x.id).sort()).toEqual(["dev:rtr", "hub", "site:A"]);
    expect(filterByType(nodes, edges, new Set()).nodes).toHaveLength(nodes.length);
  });
  it("keeps the matching links' ends", () => {
    const es = [...edges.map((e) => ({ ...e, kind: "site", status: null as string | null })),
      { source: "srv:1", target: "pub", kind: "wan", status: null }, { source: "hub", target: "site:B", kind: "uplink", status: "down" }];
    const ns = [...nodes, n("pub", "public-ip")];
    expect(filterLinks(ns, es, "wan").nodes.map((x) => x.id).sort()).toEqual(["hub", "pub", "site:A", "srv:1"]);
    expect(filterLinks(ns, es, "failed").nodes.map((x) => x.id).sort()).toEqual(["hub", "site:B"]);
    expect(filterLinks(ns, es, "lan").nodes.map((x) => x.id)).toEqual(["hub"]);
    expect(filterLinks(ns, es, "all").nodes).toHaveLength(ns.length);
  });
});

describe("trafficFlows", () => {
  const ns = [n("hub", "hub"), n("site:A", "site"), { ...n("srv", "server", "up"), metrics: { rx_kbs: 2000, tx_kbs: 10 } },
    { ...n("cam", "camera", "up"), metrics: { rx_kbs: 1, tx_kbs: 80 } }, { ...n("idle", "server", "up"), metrics: { rx_kbs: 0, tx_kbs: 0.1 } },
    n("net", "subnet")];
  const es = [{ source: "hub", target: "site:A" }, { source: "site:A", target: "srv" }, { source: "srv", target: "net" },
    { source: "net", target: "cam" }, { source: "site:A", target: "idle" }];
  const f = trafficFlows(ns, es);
  it("puts each device's traffic on its link toward the core only", () => {
    expect([...f.keys()].sort()).toEqual(["net>cam", "site:A>srv"]);
  });
  it("runs downloads toward the device and uploads away from it, faster for more traffic", () => {
    expect(f.get("site:A>srv")).toMatchObject({ dir: 1, ms: 700 });           // 2 MB/s in, device is the link's target
    expect(f.get("net>cam")).toMatchObject({ dir: -1, ms: 1400 });            // camera mostly sending
    expect(f.get("site:A>srv")!.text).toBe("↓ 2.0 MB/s ↑ 10.0 KB/s");
  });
});

describe("large maps", () => {
  const flow = (kbs: number): Flow => ({ dir: 1, kbs, ms: 1400, text: `${kbs}` });
  it("animates only the busiest links", () => {
    const flows = new Map([["a>b", flow(5)], ["c>d", flow(900)], ["e>f", flow(60)], ["g>h", flow(2000)]]);
    expect(busiestFlows(flows, 10)).toBe(flows);
    expect([...busiestFlows(flows, 2).keys()]).toEqual(["g>h", "c>d"]);
  });
  it("labels the main nodes only, but always the focused ones", () => {
    const big = LARGE_GRAPH + 10, huge = 3 * LARGE_GRAPH;
    expect(showsLabel(n("s", "site"), huge, false)).toBe(true);
    expect(showsLabel(n("v", "server"), big, false)).toBe(true);
    expect(showsLabel(n("v", "server"), huge, false)).toBe(false);
    expect(showsLabel(n("c", "camera"), big, false)).toBe(false);
    expect(showsLabel(n("c", "camera"), big, true)).toBe(true);
    expect(showsLabel(n("c", "camera"), 50, false)).toBe(true);
    expect(showsLabel(n("net", "subnet"), 50, false)).toBe(true);
    expect(showsLabel(n("net", "subnet"), 100, false)).toBe(false);
  });
});

describe("liveState", () => {
  const t0 = new Date("2026-12-05T10:00:00Z");
  it("is live after a recent refresh, stale after two missed ones, offline when the last one failed", () => {
    expect(liveState(null, false, t0.getTime())).toBe("live");
    expect(liveState(t0, false, t0.getTime() + 40000)).toBe("live");
    expect(liveState(t0, false, t0.getTime() + 70000)).toBe("stale");
    expect(liveState(t0, true, t0.getTime() + 1000)).toBe("offline");
  });
});

describe("crowdScale / large force layout", () => {
  it("leaves small maps alone and shrinks crowded ones, within limits", () => {
    expect(crowdScale(100, 1360, 580)).toBe(1);
    const s = crowdScale(2000, 1360, 580);
    expect(s).toBeGreaterThan(0.3);
    expect(s).toBeLessThan(1);
    expect(crowdScale(100000, 1360, 580)).toBe(0.3);
  });
  it("lays out a large network compactly, in the canvas's shape, without overlaps piling up", () => {
    const nodes: GNode[] = [n("hub", "hub")], edges: GEdge[] = [];
    for (let i = 0; nodes.length < LARGE_GRAPH + 100; i++) {
      nodes.push(n(`net${i}`, "subnet")); edges.push({ source: "hub", target: `net${i}` });
      for (let k = 0; k < 9; k++) { nodes.push(n(`d${i}.${k}`, "camera")); edges.push({ source: `net${i}`, target: `d${i}.${k}` }); }
    }
    const p = forceLayout(nodes, edges, 1360, 580);
    expect(p.size).toBe(nodes.length);
    const xs = [...p.values()].map((q) => q[0]), ys = [...p.values()].map((q) => q[1]);
    const aspect = (Math.max(...xs) - Math.min(...xs)) / (Math.max(...ys) - Math.min(...ys));
    expect(aspect).toBeGreaterThan(1.6);                           // wide, like the canvas, not a strip or a ball
    expect(aspect).toBeLessThan(3.5);
    const spots = new Set([...p.values()].map(([x, y]) => `${Math.round(x / 5)},${Math.round(y / 5)}`));
    expect(spots.size).toBeGreaterThan(nodes.length * 0.95);        // nodes spread out, not stacked
    expect(forceLayout(nodes, edges, 1360, 580)).toEqual(p);        // deterministic
  });
});
