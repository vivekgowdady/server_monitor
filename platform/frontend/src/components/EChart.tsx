import * as echarts from "echarts/core";
import { BarChart, GaugeChart, LineChart, PieChart } from "echarts/charts";
import { GridComponent, LegendComponent, TooltipComponent } from "echarts/components";
import { SVGRenderer } from "echarts/renderers";
import { useEffect, useRef, useState } from "react";
import { fixZoomedPointer } from "../lib/zoomPointer";

echarts.use([BarChart, GaugeChart, LineChart, PieChart, GridComponent, LegendComponent, TooltipComponent, SVGRenderer]);

/** Read a design token (CSS variable) so charts follow the light/dark theme. */
export function token(name: string): string {
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim();
}

/** A colour for ECharts: a token ("--series-1") or a named gradient ("g:ocean" →
 *  --g-ocean-a [→ --g-ocean-m] → --g-ocean-b), drawn left → right (or bottom → top for bars) like the old charts. */
export function paint(color: string, dir: "h" | "v" = "h"): string | echarts.graphic.LinearGradient {
  if (!color.startsWith("g:")) return token(color) || color;
  const n = color.slice(2);
  const a = token(`--g-${n}-a`), m = token(`--g-${n}-m`), b = token(`--g-${n}-b`);
  const stops = m ? [{ offset: 0, color: a }, { offset: 0.5, color: m }, { offset: 1, color: b }]
                  : [{ offset: 0, color: a }, { offset: 1, color: b }];
  return dir === "v" ? new echarts.graphic.LinearGradient(0, 1, 0, 0, stops)    // bars: bottom → top
                     : new echarts.graphic.LinearGradient(0, 0, 1, 0, stops);
}

function useTheme(): string {
  const [t, setT] = useState(() => document.documentElement.getAttribute("data-theme") ?? "");
  useEffect(() => {
    const o = new MutationObserver(() => setT(document.documentElement.getAttribute("data-theme") ?? ""));
    o.observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
    return () => o.disconnect();
  }, []);
  return t;
}

/** Any ECharts option. `build` runs again when the theme changes. */
export default function EChart({ build, height = 200, deps, onClick }: {
  build: () => echarts.EChartsCoreOption; height?: number; deps: unknown[];
  /** Click on a data item (bar, slice, graph node…). */
  onClick?: (p: { dataType?: string; name?: string; data?: unknown }) => void;
}) {
  const ref = useRef<HTMLDivElement>(null);
  const click = useRef(onClick);
  click.current = onClick;
  const chart = useRef<echarts.ECharts | null>(null);
  const theme = useTheme();
  useEffect(() => {
    if (!ref.current) return;
    chart.current = echarts.init(ref.current, undefined, { renderer: "svg" });
    chart.current.on("click", (p) => click.current?.(p as { dataType?: string; name?: string; data?: unknown }));
    const ro = new ResizeObserver(() => chart.current?.resize());
    ro.observe(ref.current);
    const unfix = fixZoomedPointer(ref.current);
    return () => { unfix(); ro.disconnect(); chart.current?.dispose(); };
  }, []);
  useEffect(() => {
    chart.current?.setOption({ animation: false, textStyle: { fontFamily: "Inter, system-ui, sans-serif" }, ...build() }, true);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [theme, ...deps]);
  return <div ref={ref} style={{ height, width: "100%" }} />;
}
