import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { ProgressBar } from "./progress";

describe("ProgressBar", () => {
  it("is indeterminate when total is unknown", () => {
    render(<ProgressBar done={500} total={null} />);
    const bar = screen.getByRole("progressbar");
    expect(bar).toHaveAttribute("data-indeterminate", "true");
    expect(bar).not.toHaveAttribute("aria-valuenow");
  });

  it("treats total 0 as unknown", () => {
    render(<ProgressBar done={0} total={0} />);
    expect(screen.getByRole("progressbar")).toHaveAttribute("data-indeterminate", "true");
  });

  it("is determinate when total is known and clamps to 100", () => {
    const { rerender } = render(<ProgressBar done={25} total={100} />);
    expect(screen.getByRole("progressbar")).toHaveAttribute("aria-valuenow", "25");
    rerender(<ProgressBar done={300} total={100} />);
    expect(screen.getByRole("progressbar")).toHaveAttribute("aria-valuenow", "100");
  });

  it("does not animate when inactive and total unknown", () => {
    const { container } = render(<ProgressBar done={1} total={null} active={false} />);
    expect(container.querySelector(".animate-indeterminate")).toBeNull();
  });
});
