import { describe, expect, it } from "vitest";
import { glyphOf, nodeSymbol } from "./topologyIcons";

const svgOf = (s: string) => decodeURIComponent(s.replace("image://data:image/svg+xml;charset=utf-8,", ""));

describe("topology node icons", () => {
  it("maps types to icons, unknown types to the generic machine", () => {
    expect(glyphOf("rds")).toBe("database");
    expect(glyphOf("nvr")).toBe("dvr");
    expect(glyphOf("toaster")).toBe("machine");
  });

  it("draws the tile in the fill colour with the status ring", () => {
    const svg = svgOf(nodeSymbol("router", "#123456", "#ff0000", 3));
    expect(svg).toContain('fill="#123456"');
    expect(svg).toContain('stroke="#ff0000" stroke-width="3"');
    expect(svg).toContain("<rect");
  });

  it("uses round tiles for networks and caches each look", () => {
    expect(svgOf(nodeSymbol("subnet", "#0f0", "#000", 1))).toContain("<circle");
    expect(nodeSymbol("server", "#abc", "#def", 2)).toBe(nodeSymbol("server", "#abc", "#def", 2));
  });
});
