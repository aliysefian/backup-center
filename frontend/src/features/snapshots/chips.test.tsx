import { describe, expect, it } from "vitest";
import { render, screen } from "@testing-library/react";
import { VerificationChips, snapshotVerification } from "./chips";

describe("VerificationChips", () => {
  it("never renders success for untested/absent data", () => {
    const { container } = render(<VerificationChips snapshot={{ verification: { restore_test_status: "not_tested" } }} />);
    expect(container.querySelectorAll('[data-tone="success"]')).toHaveLength(0);
    expect(screen.getByText("Restore test: Not tested")).toHaveAttribute("data-tone", "neutral");
  });
  it("shows green only for passed and red for failed", () => {
    const v = snapshotVerification({ verification: { transfer_complete: true, checksum_passed: false, archive_valid: true, restore_test_status: "passed" } });
    expect(v.map((x) => x.status)).toEqual(["passed", "failed", "passed", "passed"]);
    const { container } = render(<VerificationChips snapshot={{ verification: { checksum_passed: false } }} />);
    expect(container.querySelectorAll('[data-tone="danger"]')).toHaveLength(1);
  });
});
