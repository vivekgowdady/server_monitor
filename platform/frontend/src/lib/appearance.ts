/**
 * Appearance (per browser): theme, accent colour, zoom, density, text size,
 * navigation layout, content width, motion. Zoom applies only inside the app
 * (Layout marks <html data-app>), never to the sign-in or privacy pages. Applied as attributes on <html> so plain CSS
 * (styles/appearance.css) does the work; index.html applies the stored choice
 * before first paint so nothing flashes.
 */
import { useSyncExternalStore } from "react";

export type Appearance = {
  theme: "dark" | "light" | "system";
  accent: string;                                   // key of ACCENTS
  density: "compact" | "comfortable" | "spacious";
  text: "small" | "medium" | "large";
  nav: "top" | "side";
  sideCollapsed: boolean;
  width: "full" | "centered";
  motion: "full" | "reduced";
  corners: "rounded" | "square";
  scale: "70" | "80" | "90" | "100" | "110";        // % zoom of the signed-in app
  topTabs: string[] | null;                         // page paths shown as top tabs, in order; null = the standard set
};

export const DEFAULTS: Appearance = {
  theme: "system", accent: "sky", density: "comfortable", text: "medium", nav: "side", sideCollapsed: false,
  width: "full", motion: "full", corners: "rounded", scale: "80", topTabs: null,
};

/** [label, dark-theme colour, light-theme colour] */
export const ACCENTS: Record<string, [string, string, string]> = {
  sky: ["Sky (default)", "#38b0f8", "#0a74c2"],
  indigo: ["Indigo", "#818cf8", "#4f46e5"],
  violet: ["Violet", "#a78bfa", "#7c3aed"],
  emerald: ["Emerald", "#34d399", "#047857"],
  teal: ["Teal", "#2dd4bf", "#0f766e"],
  amber: ["Amber", "#fbbf24", "#b45309"],
  orange: ["Orange", "#fb923c", "#c2410c"],
  rose: ["Rose", "#fb7185", "#e11d48"],
};

const KEY = "ipAppearance";
const listeners = new Set<() => void>();
let current: Appearance = read();

function read(): Appearance {
  let saved: Partial<Appearance> = {};
  try { saved = JSON.parse(localStorage.getItem(KEY) || "{}"); } catch { /* private mode or bad JSON */ }
  if (!saved.theme) {                                // carry the older light / dark choice over
    try { const t = localStorage.getItem("rmTheme"); if (t === "light" || t === "dark") saved.theme = t; } catch { /* ignore */ }
  }
  return { ...DEFAULTS, ...saved };
}

const systemDark = () => !window.matchMedia || !window.matchMedia("(prefers-color-scheme: light)").matches;
export const resolvedTheme = (a: Appearance = current): "dark" | "light" =>
  a.theme === "system" ? (systemDark() ? "dark" : "light") : a.theme;

export function apply(a: Appearance = current): void {
  const root = document.documentElement;
  const theme = resolvedTheme(a);
  root.setAttribute("data-theme", theme);
  root.setAttribute("data-density", a.density);
  root.setAttribute("data-text", a.text);
  root.setAttribute("data-nav", a.nav);
  root.setAttribute("data-side", a.sideCollapsed ? "collapsed" : "open");
  root.setAttribute("data-width", a.width);
  root.setAttribute("data-motion", a.motion);
  root.setAttribute("data-corners", a.corners);
  root.setAttribute("data-scale", a.scale);
  const acc = ACCENTS[a.accent] ?? ACCENTS.sky;
  if (a.accent === "sky") {
    root.style.removeProperty("--accent");
    root.style.removeProperty("--accent-soft");
  } else {
    const c = theme === "dark" ? acc[1] : acc[2];
    root.style.setProperty("--accent", c);
    root.style.setProperty("--accent-soft", `color-mix(in srgb, ${c} ${theme === "dark" ? 16 : 13}%, transparent)`);
  }
}

export function setAppearance(patch: Partial<Appearance>): void {
  current = { ...current, ...patch };
  try {
    localStorage.setItem(KEY, JSON.stringify(current));
    if (current.theme !== "system") localStorage.setItem("rmTheme", current.theme);
  } catch { /* private mode */ }
  apply(current);
  listeners.forEach((l) => l());
}

export function resetAppearance(): void {
  try { localStorage.removeItem(KEY); } catch { /* ignore */ }
  current = { ...DEFAULTS };
  setAppearance({});
}

export function useAppearance(): Appearance {
  return useSyncExternalStore((cb) => { listeners.add(cb); return () => listeners.delete(cb); }, () => current);
}

// Follow the OS when the theme is "system".
if (typeof window !== "undefined" && window.matchMedia) {
  window.matchMedia("(prefers-color-scheme: light)").addEventListener?.("change", () => {
    if (current.theme === "system") { apply(current); listeners.forEach((l) => l()); }
  });
}
