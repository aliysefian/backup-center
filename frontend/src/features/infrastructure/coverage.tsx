import { CircleDashed, CircleHelp, MinusCircle, ShieldAlert, ShieldCheck, ShieldQuestion } from "lucide-react";
import type { Coverage, CoverageStatus } from "@/api/types";
import { Chip } from "@/components/status";
import { humanize } from "@/lib/format";

type D = Parameters<typeof Chip>[0]["d"];

export const COVERAGE: Record<CoverageStatus, D> = {
  protected: { tone: "success", label: "Protected", icon: ShieldCheck },
  partially_protected: { tone: "warning", label: "Partially protected", icon: ShieldQuestion },
  not_protected: { tone: "danger", label: "Not protected", icon: ShieldAlert },
  excluded: { tone: "neutral", label: "Excluded", icon: MinusCircle, dashed: true },
  unsupported: { tone: "neutral", label: "Unsupported", icon: CircleHelp, dashed: true },
  unknown: { tone: "neutral", label: "Unknown", icon: CircleHelp, dashed: true },
  not_applicable: { tone: "neutral", label: "No persistent data", icon: CircleDashed, dashed: true },
};

export const METHOD: Record<string, string> = {
  postgresql_logical: "PostgreSQL logical backup",
  postgresql_classic: "PostgreSQL (classic source)",
  docker_volume: "Docker volume backup",
  file_backup: "File backup",
  "application:gitlab": "GitLab native backup",
  compose_config: "Compose configuration backup",
};

/** Coverage is configuration-derived ("a backup source includes this"); verification of the backup itself is shown separately. */
export function CoverageChip({ coverage }: { coverage: Coverage | undefined | null }) {
  if (!coverage) return <Chip d={COVERAGE.unknown} />;
  const how = [coverage.method ? (METHOD[coverage.method] ?? humanize(coverage.method)) : null, ...coverage.by.map((b) => b.name), ...coverage.notes].filter(Boolean).join(" · ");
  return <Chip d={COVERAGE[coverage.status] ?? COVERAGE.unknown} title={how || undefined} />;
}

export function MethodText({ coverage }: { coverage: Coverage | undefined | null }) {
  if (!coverage || coverage.by.length === 0) return null;
  return (
    <span className="text-[11px] text-muted-foreground">
      {coverage.method ? (METHOD[coverage.method] ?? humanize(coverage.method)) : ""} · {coverage.by.map((b) => b.name).join(", ")}
    </span>
  );
}
