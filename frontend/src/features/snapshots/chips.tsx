import type { Snapshot, VerifyStatus } from "@/api/types";
import { Chip, verifyDescriptor } from "@/components/status";

function fromBool(b: unknown): VerifyStatus {
  return b === true ? "passed" : b === false ? "failed" : "not_tested";
}

export function snapshotVerification(s: Pick<Snapshot, "verification">): { key: string; label: string; status: VerifyStatus }[] {
  const v = s.verification ?? {};
  const restore = (v.restore_test_status as VerifyStatus | undefined) ?? (v.restore_test_passed === true ? "passed" : "not_tested");
  return [
    { key: "transfer", label: "Transfer", status: fromBool(v.transfer_complete) },
    { key: "sha256", label: "SHA-256", status: fromBool(v.checksum_passed) },
    { key: "archive", label: "Archive", status: fromBool(v.archive_valid) },
    { key: "restore", label: "Restore test", status: restore },
  ];
}

/** Verification chips; absent/untested data is neutral grey, never green. */
export function VerificationChips({ snapshot, only }: { snapshot: Pick<Snapshot, "verification">; only?: string[] }) {
  return (
    <span className="inline-flex flex-wrap gap-1" data-testid="verification-chips">
      {snapshotVerification(snapshot)
        .filter((c) => !only || only.includes(c.key))
        .map((c) => {
          const d = verifyDescriptor(c.status);
          return <Chip key={c.key} d={{ ...d, label: `${c.label}: ${d.label}` }} />;
        })}
    </span>
  );
}
