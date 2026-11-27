import { describe, expect, it } from "vitest";
import { computeStages } from "./stages";

const st = (job: Parameters<typeof computeStages>[0]) => Object.fromEntries(computeStages(job).map((s) => [s.state, s.status]));

describe("computeStages", () => {
  it("marks earlier stages done, current active, later pending", () => {
    const m = st({ state: "FILE_TRANSFER", stage_durations: { PREFLIGHT: 1, DATABASE_BACKUP: 10 }, transitions: [] });
    expect(m.PREFLIGHT).toBe("done");
    expect(m.DATABASE_BACKUP).toBe("done");
    expect(m.FILE_TRANSFER).toBe("current");
    expect(m.CHECKSUM_VERIFICATION).toBe("pending");
  });
  it("highlights the failed stage from the last transition", () => {
    const m = st({
      state: "FAILED",
      stage_durations: {},
      transitions: [
        { from: null, to: "QUEUED", at: "", note: null },
        { from: "QUEUED", to: "PREFLIGHT", at: "", note: null },
        { from: "PREFLIGHT", to: "DATABASE_BACKUP", at: "", note: null },
        { from: "DATABASE_BACKUP", to: "FAILED", at: "", note: null },
      ],
    });
    expect(m.DATABASE_BACKUP).toBe("failed");
    expect(m.PREFLIGHT).toBe("done");
    expect(m.FILE_TRANSFER).toBe("pending");
  });
  it("completed jobs show all visited stages done and unvisited ones skipped", () => {
    const m = st({ state: "COMPLETED", stage_durations: { PREFLIGHT: 1, REPOSITORY_COMMIT: 2 }, transitions: [] });
    expect(m.PREFLIGHT).toBe("done");
    expect(m.FILE_TRANSFER).toBe("skipped");
    expect(m.REPOSITORY_COMMIT).toBe("done");
  });
  it("cancelled is stopped, not failed", () => {
    const m = st({ state: "CANCELLED", stage_durations: { PREFLIGHT: 1, FILE_TRANSFER: 3 }, transitions: [] });
    expect(m.FILE_TRANSFER).toBe("stopped");
  });
});
