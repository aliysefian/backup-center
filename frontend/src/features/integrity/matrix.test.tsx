import { render, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { IntegrityMatrix, VerificationHistory, levelLabel } from "./matrix";
import type { MatrixRow } from "@/api/types";

const row = (over: Partial<MatrixRow>): MatrixRow => ({ kind: "database", name: "app", required: true, transfer: "passed", sha256: "passed", archive: "passed", restore: "not_tested", application: "pending", details: {}, ...over });

describe("IntegrityMatrix", () => {
  it("never renders a success tone for not_tested / pending", () => {
    render(<IntegrityMatrix rows={[row({})]} />);
    const tr = screen.getByText("app").closest("tr")!;
    const chips = within(tr).getAllByText(/Passed|Not tested|Pending/);
    for (const c of chips) {
      const tone = c.closest("[data-tone]")!.getAttribute("data-tone");
      if (/Not tested|Pending/.test(c.textContent ?? "")) expect(tone).toBe("neutral");
      else expect(tone).toBe("success");
    }
    expect(within(tr).getByText("Not tested")).toBeInTheDocument();
  });
});

describe("levelLabel", () => {
  it("states the exact repository check level", () => {
    expect(levelLabel("repository_check", "metadata")).toMatch(/data not read/);
    expect(levelLabel("repository_check", "sampled")).toMatch(/subset/);
    expect(levelLabel("repository_check", "full")).toMatch(/^Full/);
    expect(levelLabel("repository_check", null)).toBe("Level not recorded");
  });
  it("does not say full for sampled history rows", () => {
    render(<VerificationHistory items={[{ id: 1, kind: "repository_check", level: "sampled", status: "passed", snapshot_id: null, started_at: null, finished_at: null, details: { subset: "10%" } }]} />);
    expect(screen.getByTestId("level-label").textContent).not.toMatch(/Full/);
    expect(screen.getByText("(10%)")).toBeInTheDocument();
  });
});
