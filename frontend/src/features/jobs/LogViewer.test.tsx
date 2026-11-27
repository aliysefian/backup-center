import { describe, expect, it } from "vitest";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { LogViewer } from "./LogViewer";
import { filterLogs, mergeLog } from "@/hooks/useJobStream";
import type { JobLog } from "@/api/types";

const logs: JobLog[] = [
  { id: 1, ts: "2026-11-27T00:00:01Z", level: "INFO", message: "starting preflight" },
  { id: 2, ts: "2026-11-27T00:00:02Z", level: "WARNING", message: "slow link detected" },
  { id: 3, ts: "2026-11-27T00:00:03Z", level: "ERROR", message: "checksum mismatch in media" },
  { id: 4, ts: "2026-11-27T00:00:04Z", level: "INFO", message: "retrying media" },
];

describe("filterLogs", () => {
  it("filters by level and text (case-insensitive)", () => {
    expect(filterLogs(logs, ["ERROR"], "").map((l) => l.id)).toEqual([3]);
    expect(filterLogs(logs, ["INFO", "ERROR"], "MEDIA").map((l) => l.id)).toEqual([3, 4]);
    expect(filterLogs(logs, [], "slow").map((l) => l.id)).toEqual([2]);
  });
});

describe("mergeLog", () => {
  it("drops duplicates replayed after reconnect and keeps order", () => {
    let cur: JobLog[] = [];
    for (const l of logs) cur = mergeLog(cur, l);
    const again = mergeLog(cur, logs[1]);
    expect(again).toBe(cur);
    const out = mergeLog(cur, { id: 0, ts: "", level: "INFO", message: "early" });
    expect(out.map((l) => l.id)).toEqual([0, 1, 2, 3, 4]);
  });
});

describe("LogViewer", () => {
  it("toggles levels and searches", async () => {
    const user = userEvent.setup();
    render(<LogViewer logs={logs} status="open" />);
    const log = screen.getByRole("log");
    expect(within(log).getAllByText(/./, { selector: "span.min-w-0" })).toHaveLength(4);
    await user.click(screen.getByRole("button", { name: "INFO" }));
    expect(within(log).queryByText("starting preflight")).not.toBeInTheDocument();
    expect(within(log).getByText("slow link detected")).toBeInTheDocument();
    await user.type(screen.getByLabelText("Search logs"), "checksum");
    expect(within(log).getByText("checksum mismatch in media")).toBeInTheDocument();
    expect(within(log).queryByText("slow link detected")).not.toBeInTheDocument();
    expect(screen.getByTestId("stream-status")).toHaveAttribute("data-status", "open");
  });
  it("shows reconnecting status", () => {
    render(<LogViewer logs={[]} status="reconnecting" />);
    expect(screen.getByText("Reconnecting…")).toBeInTheDocument();
  });
});
