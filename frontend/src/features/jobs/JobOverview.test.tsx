import { describe, expect, it } from "vitest";
import { render, screen } from "@testing-library/react";
import { JobOverview, type OverviewJob } from "./JobOverview";

const base: OverviewJob = { state: "FILE_TRANSFER", bytes_done: 500, bytes_total: null, speed_bps: 1000, eta_seconds: null, attempt: 1, retry_count: 0 };

describe("JobOverview", () => {
  it("is indeterminate and hides ETA when total/eta unknown", () => {
    render(<JobOverview job={base} elapsedSeconds={30} />);
    const bar = screen.getByRole("progressbar");
    expect(bar).toHaveAttribute("data-indeterminate", "true");
    expect(bar).not.toHaveAttribute("aria-valuenow");
    expect(screen.queryByText("ETA")).not.toBeInTheDocument();
  });
  it("is determinate and shows ETA only when the API provides it", () => {
    render(<JobOverview job={{ ...base, bytes_total: 1000, eta_seconds: 90 }} elapsedSeconds={30} />);
    expect(screen.getByRole("progressbar")).toHaveAttribute("aria-valuenow", "50");
    expect(screen.getByText("ETA")).toBeInTheDocument();
    expect(screen.getByText("1m 30s")).toBeInTheDocument();
  });
  it("hides ETA for finished jobs", () => {
    render(<JobOverview job={{ ...base, state: "COMPLETED", bytes_total: 1000, eta_seconds: 5 }} elapsedSeconds={30} />);
    expect(screen.queryByText("ETA")).not.toBeInTheDocument();
  });
});
