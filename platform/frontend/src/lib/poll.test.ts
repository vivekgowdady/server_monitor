import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { every } from "./poll";

// Minimal stand-in for `document` (tests run in Node): visibility + events.
class FakeDoc extends EventTarget { hidden = false; }
let doc: FakeDoc;
const setHidden = (h: boolean) => { doc.hidden = h; doc.dispatchEvent(new Event("visibilitychange")); };

beforeEach(() => { vi.useFakeTimers(); doc = new FakeDoc(); vi.stubGlobal("document", doc); });
afterEach(() => { vi.useRealTimers(); vi.unstubAllGlobals(); });

describe("every", () => {
  it("ticks like setInterval while visible", () => {
    const fn = vi.fn();
    const stop = every(fn, 1000);
    vi.advanceTimersByTime(3000);
    expect(fn).toHaveBeenCalledTimes(3);
    stop();
    vi.advanceTimersByTime(3000);
    expect(fn).toHaveBeenCalledTimes(3);
  });

  it("skips ticks while hidden and catches up once when shown", () => {
    const fn = vi.fn();
    const stop = every(fn, 1000);
    setHidden(true);
    vi.advanceTimersByTime(10000);
    expect(fn).not.toHaveBeenCalled();
    setHidden(false);
    expect(fn).toHaveBeenCalledTimes(1);
    stop();
  });

  it("doesn't refetch on show when the last fetch is recent", () => {
    const fn = vi.fn();
    const stop = every(fn, 10000);
    vi.advanceTimersByTime(2000);
    setHidden(true);
    setHidden(false);
    expect(fn).not.toHaveBeenCalled();
    stop();
  });

  it("stops listening for visibility after cleanup", () => {
    const fn = vi.fn();
    every(fn, 1000)();
    setHidden(true);
    vi.advanceTimersByTime(5000);
    setHidden(false);
    expect(fn).not.toHaveBeenCalled();
  });
});
