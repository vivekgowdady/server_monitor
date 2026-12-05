import { useEffect, useRef } from "react";

/**
 * Live updates from GET /api/events (server-sent events). One connection is
 * shared by every component; it opens with the first listener and closes with
 * the last, and is closed while the tab is hidden (pages refresh when it is
 * shown again, see lib/poll). Pages keep their timed refresh as a fallback,
 * so nothing breaks if the stream is blocked by a proxy.
 */
export type LiveEvent = "incidents";

type Listener = () => void;
const listeners = new Map<LiveEvent, Set<Listener>>();
let source: EventSource | null = null;

function count(): number {
  let n = 0;
  listeners.forEach((s) => { n += s.size; });
  return n;
}

function open() {
  if (source || typeof EventSource === "undefined" || (typeof document !== "undefined" && document.hidden)) return;
  source = new EventSource("/api/events", { withCredentials: true });
  (["incidents"] as LiveEvent[]).forEach((name) =>
    source!.addEventListener(name, () => listeners.get(name)?.forEach((fn) => fn())));
}

function close() {
  source?.close();
  source = null;
}

if (typeof document !== "undefined") {
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) close();
    else if (count() > 0) open();
  });
}

export function subscribe(event: LiveEvent, fn: Listener): () => void {
  if (!listeners.has(event)) listeners.set(event, new Set());
  listeners.get(event)!.add(fn);
  open();
  return () => {
    listeners.get(event)?.delete(fn);
    if (count() === 0) close();
  };
}

/** Call `fn` whenever `event` arrives. The latest `fn` is always used. */
export function useLive(event: LiveEvent, fn: () => void) {
  const ref = useRef(fn);
  ref.current = fn;
  useEffect(() => subscribe(event, () => ref.current()), [event]);
}
