import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import type { ObjectivesHistory } from "@/api/types";
import { ObjectivesChart } from "./ObjectivesChart";

const base: ObjectivesHistory = {
  source_id: "s", days: 3, rpo_hours: 30, rto_minutes: 10,
  daily: [
    { date: "2026-01-01", worst_age_hours: 24, snapshots: 1, met: true },
    { date: "2026-01-02", worst_age_hours: 50, snapshots: 0, met: false },
    { date: "2026-01-03", worst_age_hours: null, snapshots: 0, met: null },
  ],
  restores: [{ at: "2026-01-02T03:00:00Z", kind: "restore_test", status: "passed", duration_seconds: 900, met: false }],
};

describe("ObjectivesChart", () => {
  it("reports missed days, over-target restores and never draws unknown days as a pass", () => {
    render(<ObjectivesChart h={base} />);
    expect(screen.getByText(/missed on 1 of 2 days/)).toBeInTheDocument();
    expect(screen.getByText(/over target/)).toBeInTheDocument();
    const bars = screen.getByRole("img").querySelectorAll('div[title^="2026-"]');
    expect(bars[2].firstElementChild?.className).toContain("border-dashed");
    expect(bars[2].firstElementChild?.className).not.toContain("bg-success");
  });

  it("handles a source with no backups or restores", () => {
    render(<ObjectivesChart h={{ ...base, daily: [{ date: "2026-01-01", worst_age_hours: null, snapshots: 0, met: null }], restores: [], rto_minutes: null }} />);
    expect(screen.getByText(/no backups in this period/)).toBeInTheDocument();
    expect(screen.getByText(/No restore test or drill/)).toBeInTheDocument();
    expect(screen.getByText(/no target set/)).toBeInTheDocument();
  });
});
