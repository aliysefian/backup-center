import { describe, expect, it } from "vitest";
import { formatBytes, formatDuration, formatRelative, formatSpeed, parseDate, percent } from "./format";

describe("format", () => {
  it("formats bytes", () => {
    expect(formatBytes(0)).toBe("0 B");
    expect(formatBytes(1536)).toBe("1.5 KiB");
    expect(formatBytes(5 * 1024 ** 3)).toBe("5.0 GiB");
    expect(formatBytes(null)).toBe("—");
  });
  it("formats durations", () => {
    expect(formatDuration(5)).toBe("5s");
    expect(formatDuration(125)).toBe("2m 5s");
    expect(formatDuration(3700)).toBe("1h 1m");
    expect(formatDuration(null)).toBe("—");
  });
  it("formats speed only when known", () => {
    expect(formatSpeed(null)).toBe("—");
    expect(formatSpeed(2048)).toBe("2.0 KiB/s");
  });
  it("treats zone-less timestamps as UTC", () => {
    expect(parseDate("2026-11-27T10:00:00")?.toISOString()).toBe("2026-11-27T10:00:00.000Z");
    expect(parseDate("2026-11-27T10:00:00+02:00")?.toISOString()).toBe("2026-11-27T08:00:00.000Z");
    expect(parseDate("garbage")).toBeNull();
  });
  it("formats relative time", () => {
    const now = new Date("2026-11-27T12:00:00Z");
    expect(formatRelative("2026-11-27T10:00:00Z", now)).toMatch(/2 hours ago/);
    expect(formatRelative("2026-11-28T12:00:00Z", now)).toMatch(/tomorrow|in 1 day/);
  });
  it("percent is null without a total", () => {
    expect(percent(5, null)).toBeNull();
    expect(percent(5, 0)).toBeNull();
    expect(percent(5, 10)).toBe(50);
  });
});
