import { describe, expect, it } from "vitest";
import type { GNode, Status } from "./topology";
import { availability, clean, columnsFor, defaultWidgets, deviceRows, duplicate, KINDS, kpi, loadWidgets, mainReading, move, newWidget,
  problemRows, resetWidget, saveWidgets, toCsv, topRows, typeCounts, type Widget } from "./widgets";

const n = (id: string, type: string, status: Status, metrics?: GNode["metrics"]): GNode => ({ id, type, status, name: id, detail: "", metrics });
const nodes = [n("hub", "hub", "up"), n("site:A", "site", "up"), n("net", "subnet", "unknown"),
  n("s1", "server", "up", { cpu: 91 }), n("s2", "server", "down", { cpu: 20 }), n("c1", "camera", "warning", { latency_ms: 150, loss_pct: 2 }),
  n("c2", "camera", "up", { latency_ms: 4 }), n("r1", "router", "unknown")];
const ctx = { nodes, edges: [{ source: "hub", target: "site:A" }], alerts: 3 };

describe("widget catalogue and layout", () => {
  it("creates widgets at their default size with a title", () => {
    const w = newWidget("devices");
    expect([w.w, w.h]).toEqual(KINDS.devices.def);
    expect(w.title).toBe("Device table");
    expect(newWidget("top", { reading: "latency" }).title).toBe("Top Latency");
    expect(newWidget("kpi", { kpi: "alerts" }).title).toBe("Open alerts");
  });
  it("gives every default widget a unique id and a valid size", () => {
    const list = defaultWidgets();
    expect(new Set(list.map((w) => w.id)).size).toBe(list.length);
    expect(list.every((w) => clean(w).w === w.w && clean(w).h === w.h)).toBe(true);
  });
  it("keeps sizes and settings inside the kind's limits", () => {
    const w = clean({ id: "x", kind: "kpi", title: " ", w: 9, h: 0, kpi: "nonsense" as never, count: 9999, refresh: 7, warn: NaN });
    expect([w.w, w.h]).toEqual([4, 1]);
    expect(w.kpi).toBe("online");
    expect(w.title).toBe("Online");
    expect(w.count).toBe(200);
    expect(w.refresh).toBe(30);
    expect("warn" in w).toBe(false);
  });
  it("moves by dragging onto another widget or by steps", () => {
    const list = ["a", "b", "c", "d"].map((id) => ({ ...newWidget("kpi"), id }));
    expect(move(list, "a", "c").map((w) => w.id)).toEqual(["b", "c", "a", "d"]);
    expect(move(list, "d", "a").map((w) => w.id)).toEqual(["d", "a", "b", "c"]);
    expect(move(list, "b", 1).map((w) => w.id)).toEqual(["a", "c", "b", "d"]);
    expect(move(list, "a", -1)).toEqual(list);
    expect(move(list, "zz", "a")).toBe(list);
  });
  it("duplicates right after the original with a new id", () => {
    const list = [newWidget("health"), newWidget("status")];
    const out = duplicate(list, list[0].id);
    expect(out).toHaveLength(3);
    expect(out[1].id).not.toBe(list[0].id);
    expect(out[1].title).toBe("Network health (copy)");
  });
  it("resets size and settings but keeps the id", () => {
    const w: Widget = { ...newWidget("top", { reading: "disk" }), w: 6, h: 8, title: "Mine", count: 20 };
    const r = resetWidget(w);
    expect([r.id, r.w, r.h, r.title, r.count, r.reading]).toEqual([w.id, 4, 4, "Top Disk", 5, "disk"]);
  });
  it("saves and loads, falling back to defaults on bad data but keeping an empty list", () => {
    const mem = new Map<string, string>();
    const store = { getItem: (k: string) => mem.get(k) ?? null, setItem: (k: string, v: string) => void mem.set(k, v) };
    expect(loadWidgets(store).length).toBe(defaultWidgets().length);
    const list = [newWidget("devices", { title: "All" })];
    saveWidgets(list, store);
    expect(loadWidgets(store)).toEqual(list.map(clean));
    saveWidgets([], store);
    expect(loadWidgets(store)).toEqual([]);
    mem.set("infrapulse.topology.widgets", JSON.stringify([{ id: "a", kind: "evil" }, { kind: "kpi" }, { id: "k", kind: "kpi", w: 1, h: 1 }]));
    expect(loadWidgets(store).map((w) => [w.id, w.w])).toEqual([["k", 2]]);
    mem.set("infrapulse.topology.widgets", "{oops");
    expect(loadWidgets(store).length).toBe(defaultWidgets().length);
  });
  it("picks grid columns by width", () => {
    expect([1400, 1000, 700, 400].map(columnsFor)).toEqual([12, 8, 6, 2]);
  });
});

describe("widget data", () => {
  it("counts KPIs from devices only", () => {
    expect(kpi("devices", ctx).value).toBe("5");
    expect(kpi("online", ctx)).toMatchObject({ value: "2", sub: "of 5 devices" });
    expect(kpi("offline", ctx)).toMatchObject({ value: "1", level: "crit" });
    expect(kpi("warning", ctx).level).toBe("warn");
    expect(kpi("alerts", ctx)).toMatchObject({ value: "3", level: "crit" });
    expect(kpi("alerts", { ...ctx, alerts: null }).value).toBe("—");
    expect(kpi("connections", ctx).value).toBe("1");
  });
  it("works out availability from devices with a known state", () => {
    expect(availability(nodes)).toBe(50);                       // 2 up of 4 known (the unknown router doesn't count)
    expect(availability([n("x", "router", "unknown")])).toBeNull();
    expect(kpi("availability", ctx)).toMatchObject({ value: "50%", level: "crit" });
  });
  it("counts device types, largest first", () => {
    expect(typeCounts(nodes)).toEqual([{ type: "camera", count: 2 }, { type: "server", count: 2 }, { type: "router", count: 1 }]);
  });
  it("ranks top readings with the usual zones or overrides", () => {
    expect(topRows(nodes, "cpu", 5).map((r) => [r.node.id, r.text, r.level])).toEqual([["s1", "91%", "crit"], ["s2", "20%", "ok"]]);
    expect(topRows(nodes, "cpu", 5, 10, 95).map((r) => r.level)).toEqual(["warn", "warn"]);
    expect(topRows(nodes, "latency", 1).map((r) => r.node.id)).toEqual(["c1"]);
  });
  it("lists problems offline first and the device table problems first", () => {
    expect(problemRows(nodes, 10).map((x) => x.id)).toEqual(["s2", "c1"]);
    expect(deviceRows(nodes, 10).map((x) => x.id)).toEqual(["s2", "c1", "r1", "c2", "s1"]);
    expect(deviceRows(nodes, 2)).toHaveLength(2);
  });
  it("picks a main reading per device", () => {
    expect(mainReading(nodes[3])).toBe("CPU 91%");
    expect(mainReading(nodes[5])).toBe("150 ms · loss 2%");
    expect(mainReading(nodes[7])).toBe("");
  });
  it("writes CSV that spreadsheets can't run as a formula", () => {
    expect(toCsv(["a", "b"], [["x,y", 'say "hi"'], ["=1+1", -5], [null, "@cmd"]]))
      .toBe('a,b\r\n"x,y","say ""hi"""\r\n\'=1+1,-5\r\n,\'@cmd');
  });
});
