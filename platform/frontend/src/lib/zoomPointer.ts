/**
 * ECharts reads the mouse position from event.offsetX / offsetY. Inside a CSS-zoomed page (Appearance → Zoom)
 * those don't match the chart's own coordinates, so hovering pointed at the wrong data point. This listens on
 * the chart's container in the capture phase (before ECharts) and, only when the container is drawn at a
 * different scale than its layout size, replaces offsetX / offsetY with the position in chart coordinates.
 */
const EVENTS = ["mousemove", "mousedown", "mouseup", "click", "dblclick", "contextmenu", "wheel", "mousewheel",
  "mouseover", "mouseout", "pointermove", "pointerdown", "pointerup", "pointerover", "pointerout"];

export function fixZoomedPointer(el: HTMLElement): () => void {
  const fix = (e: Event) => {
    const m = e as MouseEvent;
    if (typeof m.clientX !== "number") return;
    const r = el.getBoundingClientRect();
    const z = el.offsetWidth ? r.width / el.offsetWidth : 1;     // on-screen size ÷ layout size = effective zoom
    if (!z || Math.abs(z - 1) < 0.001) return;                    // not zoomed: leave the browser's values
    Object.defineProperty(e, "offsetX", { configurable: true, value: (m.clientX - r.left) / z });
    Object.defineProperty(e, "offsetY", { configurable: true, value: (m.clientY - r.top) / z });
  };
  EVENTS.forEach((t) => el.addEventListener(t, fix, { capture: true, passive: true }));
  return () => EVENTS.forEach((t) => el.removeEventListener(t, fix, { capture: true }));
}
