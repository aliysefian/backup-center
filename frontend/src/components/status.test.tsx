import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { StatusBadge, verifyDescriptor, protectionDescriptor, jobStateDescriptor } from "./status";

describe("StatusBadge", () => {
  it("never shows a success tone for anything but passed", () => {
    for (const s of ["failed", "pending", "not_tested", "not_applicable", "warning", "", "something-else"]) {
      expect(verifyDescriptor(s).tone, s).not.toBe("success");
    }
    expect(verifyDescriptor("passed").tone).toBe("success");
  });

  it("renders not_tested as neutral grey, pending as neutral, warning amber, failed red", () => {
    const { rerender } = render(<StatusBadge value="not_tested" />);
    expect(screen.getByText("Not tested")).toHaveAttribute("data-tone", "neutral");
    rerender(<StatusBadge value="pending" />);
    expect(screen.getByText("Pending")).toHaveAttribute("data-tone", "neutral");
    rerender(<StatusBadge value="warning" />);
    expect(screen.getByText("Warning")).toHaveAttribute("data-tone", "warning");
    rerender(<StatusBadge value="failed" />);
    expect(screen.getByText("Failed")).toHaveAttribute("data-tone", "danger");
    rerender(<StatusBadge value="passed" />);
    expect(screen.getByText("Passed")).toHaveAttribute("data-tone", "success");
  });

  it("protection: unproven is amber, never green; only protected is green", () => {
    expect(protectionDescriptor("unproven").tone).toBe("warning");
    expect(protectionDescriptor("at_risk").tone).toBe("danger");
    expect(protectionDescriptor("unprotected").tone).not.toBe("success");
    expect(protectionDescriptor("protected").tone).toBe("success");
  });

  it("job states: only COMPLETED is green; warnings amber; active info", () => {
    expect(jobStateDescriptor("COMPLETED").tone).toBe("success");
    expect(jobStateDescriptor("COMPLETED_WITH_WARNINGS").tone).toBe("warning");
    expect(jobStateDescriptor("FAILED").tone).toBe("danger");
    expect(jobStateDescriptor("QUEUED").tone).toBe("neutral");
    expect(jobStateDescriptor("FILE_TRANSFER").tone).toBe("info");
    expect(jobStateDescriptor("CANCELLED").tone).toBe("neutral");
  });

  it("includes a text label (not colour only)", () => {
    render(<StatusBadge kind="job" value="FILE_TRANSFER" />);
    expect(screen.getByText("File transfer")).toBeInTheDocument();
  });
});
