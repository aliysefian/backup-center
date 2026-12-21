/** Storage capacity estimate for Read-only Backup Export. Plain arithmetic on the numbers the reader enters; every assumption is stated next to the result. */
export interface CapacityInputs {
  provider: "gitlab" | "postgresql" | "files";
  sizeGb: number; // size of ONE export (use your largest recent one)
  perDay: number; // exports per day
  keepLast: number; // keep_last_successful
  minAgeHours: number; // minimum_age_hours
  centralDaily: number; centralWeekly: number; centralMonthly: number; centralYearly: number; // Backup Center retention
  offsite: boolean;
  offsiteCopies: number; // snapshots kept offsite
}
export interface CapacityResult {
  keptOnServer: number;
  serverSteady: number;
  serverPeak: number;
  inContainerCopy: number;
  centralWorstCase: number;
  offsiteWorstCase: number;
  assumptions: string[];
}
export function capacity(i: CapacityInputs): CapacityResult {
  // an export is kept if it is among the newest keepLast OR younger than minAgeHours: the larger of the two counts
  const young = Math.ceil((i.minAgeHours / 24) * i.perDay);
  const keptOnServer = Math.max(i.keepLast, young);
  const inContainerCopy = i.provider === "gitlab" ? i.sizeGb : 0; // GitLab's archive exists in its backup directory while the run is in progress
  const serverSteady = keptOnServer * i.sizeGb;
  // peak: the kept exports + the one being built in staging + (GitLab) the native archive still in the container
  const serverPeak = serverSteady + i.sizeGb + inContainerCopy;
  const central = i.centralDaily + i.centralWeekly + i.centralMonthly + i.centralYearly;
  return {
    keptOnServer, serverSteady, serverPeak, inContainerCopy,
    centralWorstCase: central * i.sizeGb,
    offsiteWorstCase: i.offsite ? i.offsiteCopies * i.sizeGb : 0,
    assumptions: [
      "Every export is assumed to be as large as the size you entered. Real sizes drift: use the largest recent one and add a margin.",
      "Backup Center storage is shown WITHOUT deduplication (the worst case). restic usually needs less; filesystem mode needs this much.",
      "Production peak counts the exports kept, the export being built in private staging, and for GitLab the native archive that exists in the container until publication succeeds.",
      "Published exports are renamed out of staging, not copied, so there is no extra copy after publication.",
      "Offsite is shown as the snapshots you choose to keep there, again without deduplication.",
    ],
  };
}
export const fmtGb = (n: number) => (n >= 1000 ? `${(n / 1000).toFixed(2)} TB` : `${n.toFixed(n < 10 ? 1 : 0)} GB`);
