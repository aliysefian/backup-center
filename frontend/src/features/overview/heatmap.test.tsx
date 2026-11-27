import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { Heatmap, buildDays, dayTone } from "./heatmap";

describe("dayTone", () => {
  it("is empty without jobs", () => {
    expect(dayTone(undefined)).toBe("empty");
    expect(dayTone({})).toBe("empty");
  });
  it("uses the worst state of the day", () => {
    expect(dayTone({ COMPLETED: 2, FAILED: 1 })).toBe("danger");
    expect(dayTone({ COMPLETED: 1, COMPLETED_WITH_WARNINGS: 1 })).toBe("warning");
    expect(dayTone({ COMPLETED: 1 })).toBe("success");
  });
  it("does not paint cancelled or running days green", () => {
    expect(dayTone({ CANCELLED: 1 })).toBe("neutral");
    expect(dayTone({ FILE_TRANSFER: 1 })).toBe("info");
  });
});

describe("Heatmap", () => {
  const today = new Date("2026-11-27T12:00:00Z");
  it("builds 120 consecutive days ending today", () => {
    const d = buildDays({}, 120, today);
    expect(d).toHaveLength(120);
    expect(d[119].date).toBe("2026-11-27");
    expect(d[0].date).toBe("2026-07-31");
  });
  it("renders accessible labels and a legend", () => {
    render(<Heatmap calendar={{ "2026-11-26": { FAILED: 1 }, "2026-11-27": { COMPLETED: 1 } }} today={today} />);
    expect(screen.getAllByRole("listitem").filter((e) => e.hasAttribute("data-tone"))).toHaveLength(120);
    expect(screen.getByLabelText("2026-11-26: 1 failed")).toHaveAttribute("data-tone", "danger");
    expect(screen.getByLabelText("2026-11-27: 1 completed")).toHaveAttribute("data-tone", "success");
    expect(screen.getByLabelText("Legend")).toBeInTheDocument();
  });
});
