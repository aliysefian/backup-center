import { describe, expect, it } from "vitest";
import { capacity } from "./capacity";

const base = { provider: "gitlab" as const, sizeGb: 10, perDay: 1, keepLast: 3, minAgeHours: 72, centralDaily: 7, centralWeekly: 4, centralMonthly: 6, centralYearly: 1, offsite: true, offsiteCopies: 14 };

describe("capacity estimate", () => {
  it("keeps the larger of keep_last_successful and the exports younger than the minimum age", () => {
    expect(capacity(base).keptOnServer).toBe(3);
    expect(capacity({ ...base, perDay: 4 }).keptOnServer).toBe(12); // 4 a day x 3 days
  });
  it("GitLab peak includes the native archive in the container and the export being built; PostgreSQL has no container copy", () => {
    expect(capacity(base)).toMatchObject({ serverSteady: 30, serverPeak: 50, inContainerCopy: 10 });
    expect(capacity({ ...base, provider: "postgresql" })).toMatchObject({ serverSteady: 30, serverPeak: 40, inContainerCopy: 0 });
  });
  it("central and offsite are worst cases without deduplication, offsite optional", () => {
    expect(capacity(base).centralWorstCase).toBe(180);
    expect(capacity(base).offsiteWorstCase).toBe(140);
    expect(capacity({ ...base, offsite: false }).offsiteWorstCase).toBe(0);
  });
  it("states its assumptions", () => expect(capacity(base).assumptions.join(" ")).toMatch(/without deduplication|WITHOUT deduplication/i));
});
