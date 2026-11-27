import { PIPELINE, type JobDetail } from "@/api/types";

export type StageStatus = "done" | "current" | "failed" | "stopped" | "retrying" | "pending" | "skipped";
export interface Stage {
  state: string;
  status: StageStatus;
  duration: number | null;
}

type StageInput = Pick<JobDetail, "state" | "stage_durations" | "transitions">;

/** Maps the job state + recorded transitions onto the fixed pipeline for the stepper. */
export function computeStages(job: StageInput): Stage[] {
  const pipe = PIPELINE as readonly string[];
  const durations = job.stage_durations ?? {};
  const visited = new Set<string>([...Object.keys(durations), ...(job.transitions ?? []).map((t) => t.to)].filter((s) => pipe.includes(s)));
  const idxOf = (s: string) => pipe.indexOf(s);
  const terminalOk = job.state === "COMPLETED" || job.state === "COMPLETED_WITH_WARNINGS";
  let currentIdx = idxOf(job.state);
  const abnormal = ["FAILED", "QUARANTINED", "CANCELLED", "INTERRUPTED", "RETRYING"].includes(job.state);
  if (abnormal) {
    // last pipeline stage that was actually reached
    const reached = [...(job.transitions ?? [])].reverse().map((t) => t.to).find((s) => pipe.includes(s));
    const fromDur = [...visited].map(idxOf).sort((a, b) => b - a)[0];
    currentIdx = reached ? idxOf(reached) : (fromDur ?? -1);
  }
  const filterSkipped = visited.size > 1;
  return pipe.map((state, i): Stage => {
    const duration = durations[state] ?? null;
    let status: StageStatus;
    if (terminalOk) status = !filterSkipped || visited.has(state) || state === "QUEUED" ? "done" : "skipped";
    else if (i === currentIdx) {
      status = job.state === "FAILED" || job.state === "QUARANTINED" ? "failed" : job.state === "CANCELLED" || job.state === "INTERRUPTED" ? "stopped" : job.state === "RETRYING" ? "retrying" : "current";
    } else if (i < currentIdx) status = filterSkipped && !visited.has(state) && state !== "QUEUED" ? "skipped" : "done";
    else status = "pending";
    return { state, status, duration };
  });
}
