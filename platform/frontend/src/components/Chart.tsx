import * as echarts from "echarts/core";
import { LineChart } from "echarts/charts";
import { GridComponent, LegendComponent, MarkLineComponent, TooltipComponent } from "echarts/components";
import { CanvasRenderer, SVGRenderer } from "echarts/renderers";
import { useEffect, useRef, useState } from "react";
import { fixZoomedPointer } from "../lib/zoomPointer";

echarts.use([LineChart, GridComponent, TooltipComponent, LegendComponent, MarkLineComponent, CanvasRenderer, SVGRenderer]);

/** Label steps for the time axis, in ms: 1, 2, 5, 10, 15, 30 min, 1, 2, 3, 6, 12 h, 1, 2, 7 days. */
const STEPS = [1, 2, 5, 10, 15, 30, 60, 120, 180, 360, 720, 1440, 2880, 10080].map((m) => m * 60000);

export type Series = {
  name: string;
  /** [epoch ms, value | null] — null breaks the line (outage). */
  data: [number, number | null][];
  /** CSS token, e.g. "--series-1" or a gradient name "g:ocean". */
  color: string;
  area?: boolean;
  dashed?: boolean;
};

/** Read the design tokens so charts match light/dark like the rest of the app. */
function css(name: string): string {
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim();
}

function useThemeKey(): string {
  const [key, setKey] = useState(() => document.documentElement.getAttribute("data-theme") ?? "");
  useEffect(() => {
    const obs = new MutationObserver(() => setKey(document.documentElement.getAttribute("data-theme") ?? ""));
    obs.observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
    return () => obs.disconnect();
  }, []);
  return key;
}

function resolve(color: string): { line: string; fill: echarts.graphic.LinearGradient } {
  if (color.startsWith("g:")) {
    const a = css(`--g-${color.slice(2)}-a`), b = css(`--g-${color.slice(2)}-b`);
    return {
      line: a,
      fill: new echarts.graphic.LinearGradient(0, 0, 0, 1, [
        { offset: 0, color: a + "55" }, { offset: 1, color: b + "05" },
      ]),
    };
  }
  const c = css(color) || color;
  return {
    line: c,
    fill: new echarts.graphic.LinearGradient(0, 0, 0, 1, [{ offset: 0, color: c + "40" }, { offset: 1, color: c + "05" }]),
  };
}

export default function Chart({ series, height = 240, unit = "", max, thresholds, valueFormat, svg = false, legend = true }: {
  series: Series[];
  height?: number;
  unit?: string;
  max?: number;
  thresholds?: number[];
  valueFormat?: (v: number) => string;
  /** SVG renders crisply when printed / saved as PDF. */
  svg?: boolean;
  legend?: boolean;
}) {
  const ref = useRef<HTMLDivElement>(null);
  const chart = useRef<echarts.ECharts | null>(null);
  const theme = useThemeKey();

  useEffect(() => {
    if (!ref.current) return;
    chart.current = echarts.init(ref.current, undefined, { renderer: svg ? "svg" : "canvas" });
    const ro = new ResizeObserver(() => chart.current?.resize());
    ro.observe(ref.current);
    const unfix = fixZoomedPointer(ref.current);
    return () => { unfix(); ro.disconnect(); chart.current?.dispose(); chart.current = null; };
  }, [svg]);

  useEffect(() => {
    if (!chart.current) return;
    const text = css("--chart-text"), grid = css("--chart-grid");
    const fmt = valueFormat ?? ((v: number) => `${v.toFixed(1)}${unit}`);
    const warnColor = css("--yellow"), critColor = css("--red");
    // ECharts treats splitNumber as a hint only and put a label every 2 minutes on wide charts; a minimum gap
    // between labels (time span ÷ how many fit) keeps them readable at any width.
    const ticks = Math.max(3, Math.floor((ref.current?.clientWidth ?? 600) / 110));
    let t0 = Infinity, t1 = -Infinity;
    for (const s of series) for (const [t] of s.data) { if (t < t0) t0 = t; if (t > t1) t1 = t; }
    const minInterval = t1 > t0 ? (t1 - t0) / ticks : undefined;
    // ECharts still ticks every minute or two on wide charts, so only label ticks on a round step that fits.
    const step = STEPS.find((m) => m >= (minInterval ?? 0)) ?? STEPS[STEPS.length - 1];
    const timeLabel = (v: number) => {
      const d = new Date(v), local = v - d.getTimezoneOffset() * 60000;
      const mod = local % step;
      if (mod > 1000 && step - mod > 1000) return "";
      const midnight = local % 86400000 < 1000;
      return step >= 86400000 || midnight ? d.toLocaleDateString(undefined, { day: "numeric", month: "short" })
        : d.toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit", hour12: false });
    };
    chart.current.setOption({
      animation: false,
      grid: { left: 8, right: 16, top: legend && series.length > 1 ? 30 : 12, bottom: 8, containLabel: true },
      legend: legend && series.length > 1 ? { top: 0, right: 0, textStyle: { color: text }, icon: "roundRect", itemWidth: 10, itemHeight: 10 } : undefined,
      tooltip: {
        trigger: "axis",
        backgroundColor: css("--tooltip-bg"), borderWidth: 0,
        textStyle: { color: css("--tooltip-text"), fontSize: 12 },
        valueFormatter: (v: unknown) => (typeof v === "number" ? fmt(v) : "no data"),
      },
      xAxis: {
        type: "time", axisLine: { lineStyle: { color: grid } }, axisTick: { show: false },
        // Fewer ticks on narrow charts (phones, graph grids) so time and date labels don't run into each other.
        splitNumber: ticks, minInterval,
        axisLabel: { color: text, hideOverlap: true, formatter: timeLabel }, splitLine: { show: false },
      },
      yAxis: {
        type: "value", min: 0, max,
        axisLabel: { color: text, formatter: (v: number) => fmt(v) },
        splitLine: { lineStyle: { color: grid } },
      },
      series: series.map((s, i) => {
        const c = resolve(s.color);
        return {
          name: s.name, type: "line", data: s.data, showSymbol: false, connectNulls: false,
          smooth: 0.2, lineStyle: { width: s.dashed ? 1.5 : 2, color: c.line, type: s.dashed ? "dashed" : "solid" }, itemStyle: { color: c.line },
          areaStyle: s.area ? { color: c.fill } : undefined,
          markLine: i === 0 && thresholds?.length ? {
            silent: true, symbol: "none", label: { show: false },
            data: thresholds.slice(0, 2).map((y, k) => ({ yAxis: y, lineStyle: { color: k ? critColor : warnColor, type: "dashed", width: 1 } })),
          } : undefined,
        };
      }),
    }, true);
  }, [series, theme, unit, max, thresholds, valueFormat, legend]);

  return <div ref={ref} style={{ height, width: "100%" }} />;
}
