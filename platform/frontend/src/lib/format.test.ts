import { afterEach, describe, expect, it, vi } from "vitest";
import { fmtAgo, fmtDuration, fmtKbs, fmtMb, fmtPct, level } from "./format";
import { fmtMinutes, subjectLink, type Incident } from "./incidents";

describe("format helpers", () => {
  afterEach(() => vi.useRealTimers());

  it("formats durations at each scale", () => {
    expect(fmtDuration(null)).toBe("—");
    expect(fmtDuration(42)).toBe("42s");
    expect(fmtDuration(125)).toBe("2m 5s");
    expect(fmtDuration(3725)).toBe("1h 2m");
    expect(fmtDuration(90000)).toBe("1d 1h");
    expect(fmtDuration(-5)).toBe("0s");
  });

  it("formats time since", () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date("2026-12-05T12:00:00Z"));
    expect(fmtAgo(null)).toBe("never");
    expect(fmtAgo("2026-12-05T11:59:58Z")).toBe("just now");
    expect(fmtAgo("2026-12-05T11:00:00Z")).toBe("1h 0m ago");
    expect(fmtAgo("not a date")).toBe("—");
  });

  it("formats sizes, rates and percentages", () => {
    expect(fmtPct(12.345, 1)).toBe("12.3%");
    expect(fmtMb(512)).toBe("512 MB");
    expect(fmtMb(2048)).toBe("2.0 GB");
    expect(fmtKbs(500)).toBe("500.0 KB/s");
    expect(fmtKbs(2048)).toBe("2.0 MB/s");
    expect(fmtKbs(3 * 1024 * 1024)).toBe("3.0 GB/s");
  });

  it("picks a threshold level", () => {
    expect(level(50, [70, 90])).toBe("ok");
    expect(level(70, [70, 90])).toBe("warn");
    expect(level(95, [70, 90])).toBe("crit");
    expect(level(null, [70, 90])).toBe("ok");
  });
});

describe("incident helpers", () => {
  const base = { server_table: null, hospital_id: null } as unknown as Incident;

  it("links each source to its page", () => {
    expect(subjectLink({ ...base, source: "server", server_table: "machine_a" })).toBe("/servers/machine_a");
    expect(subjectLink({ ...base, source: "dvr", hospital_id: 7 })).toBe("/dvr/7");
    expect(subjectLink({ ...base, source: "server" })).toBeNull();
    expect(subjectLink({ ...base, source: "network" })).toBe("/network/snmp");
  });

  it("formats minutes", () => {
    expect(fmtMinutes(45)).toBe("45m");
    expect(fmtMinutes(125)).toBe("2h 5m");
    expect(fmtMinutes(60 * 26)).toBe("1d 2h");
  });
});
