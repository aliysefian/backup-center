import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it } from "vitest";
import { RetentionSummary } from "./RetentionSummary";

const base = { removed: ["a".repeat(36)], kept: 14, pruned: false, maintenance: true };

describe("RetentionSummary", () => {
  it("labels retention as maintenance and names the backup it followed", () => {
    render(
      <MemoryRouter>
        <RetentionSummary result={{ ...base, reclaimed_logical_bytes: 2048, removed_details: [{ id: "a".repeat(36), created_at: "2026-11-01T03:00:00Z", logical_size: 2048, only_copy: false }],
          preceding_backup: { job_id: "job-77", finished_at: "2026-12-05T03:10:00Z", trigger: "scheduled", snapshot_id: "snap-1", state: "COMPLETED" } }} />
      </MemoryRouter>,
    );
    expect(screen.getByText("maintenance")).toBeInTheDocument();
    expect(screen.getByText(/did not create a backup/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "job-77" })).toHaveAttribute("href", "/jobs/job-77");
    expect(screen.getByText("a".repeat(36))).toBeInTheDocument(); // full id, not shortened
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("warns when expired snapshots had no offsite copy and when no backup preceded", () => {
    render(
      <MemoryRouter>
        <RetentionSummary result={{ ...base, removed_details: [{ id: "b".repeat(36), created_at: "2026-11-01T03:00:00Z", logical_size: 1, only_copy: true }], preceding_backup: null }} />
      </MemoryRouter>,
    );
    expect(screen.getByRole("alert")).toHaveTextContent("1 expired snapshot(s) had no offsite copy");
    expect(screen.getByText("No successful backup of this source was found.")).toBeInTheDocument();
  });
});
