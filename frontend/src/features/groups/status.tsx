import { AlertTriangle, CheckCircle2, CircleDashed, Clock, Loader2, ShieldAlert, ShieldCheck, ShieldQuestion, XCircle } from "lucide-react";
import type { GroupExecution, GroupProtection } from "@/api/types";
import { Chip } from "@/components/status";

type D = Parameters<typeof Chip>[0]["d"];

export const PROTECTION: Record<GroupProtection, D> = {
  PROTECTED: { tone: "success", label: "Protected", icon: ShieldCheck },
  PARTIALLY_PROTECTED: { tone: "warning", label: "Partially protected", icon: ShieldQuestion },
  NOT_PROTECTED: { tone: "danger", label: "Not protected", icon: ShieldAlert },
};
export const EXECUTION: Record<GroupExecution, D> = {
  RUNNING: { tone: "info", label: "Running", icon: Loader2, spin: true },
  SUCCESSFUL: { tone: "success", label: "Successful", icon: CheckCircle2 },
  PARTIALLY_SUCCESSFUL: { tone: "warning", label: "Partially successful", icon: AlertTriangle },
  FAILED: { tone: "danger", label: "Failed", icon: XCircle },
  CANCELLED: { tone: "neutral", label: "Cancelled", icon: XCircle },
  NOT_RUN: { tone: "neutral", label: "Not run yet", icon: CircleDashed, dashed: true },
};

export function GroupChips({ g }: { g: { protection: GroupProtection; execution: GroupExecution; stale: boolean; verification_required: boolean } }) {
  return (
    <span className="inline-flex flex-wrap items-center gap-1" data-testid="group-chips">
      <Chip d={PROTECTION[g.protection]} />
      <Chip d={EXECUTION[g.execution] ?? EXECUTION.NOT_RUN} />
      {g.stale && <Chip d={{ tone: "warning", label: "Stale", icon: Clock }} title="A required component's newest backup is older than its RPO" />}
      {g.verification_required && <Chip d={{ tone: "warning", label: "Verification required", icon: ShieldQuestion, dashed: true }} title="Protected, but the database components have not been proven restorable" />}
    </span>
  );
}
