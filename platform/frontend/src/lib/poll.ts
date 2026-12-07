import { useEffect } from "react";

/**
 * setInterval for polling the API, but paused while the browser tab is
 * hidden: a dashboard left open in a background tab would otherwise keep
 * querying the server all day. When the tab is shown again and a tick was
 * skipped, `fn` runs at once so the page is never stale. Doesn't call `fn`
 * immediately (callers already load once). Returns the cleanup function.
 */
export function every(fn: () => unknown, ms: number): () => void {
  let last = Date.now();
  const run = () => { last = Date.now(); fn(); };
  const t = setInterval(() => { if (!document.hidden) run(); }, ms);
  const onVisible = () => { if (!document.hidden && Date.now() - last >= ms) run(); };
  document.addEventListener("visibilitychange", onVisible);
  return () => { clearInterval(t); document.removeEventListener("visibilitychange", onVisible); };
}

/**
 * `fn` once, `ms` after the last of a burst of calls (e.g. a run of live events), with `cancel` for unmounting.
 */
export function debounce(fn: () => unknown, ms: number): (() => void) & { cancel: () => void } {
  let t: ReturnType<typeof setTimeout> | undefined;
  const call = () => { clearTimeout(t); t = setTimeout(() => { t = undefined; fn(); }, ms); };
  return Object.assign(call, { cancel: () => clearTimeout(t) });
}

/**
 * Run `fn` now and then every `ms` (see `every`). `fn` should be stable
 * (useCallback): a new function restarts the timer.
 */
export function usePoll(fn: () => unknown, ms: number): void {
  useEffect(() => {
    fn();
    return every(fn, ms);
  }, [fn, ms]);
}
