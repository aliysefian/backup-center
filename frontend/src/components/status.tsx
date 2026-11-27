import type { LucideIcon } from "lucide-react";
import { AlertTriangle, Ban, CheckCircle2, CircleDashed, CircleHelp, Clock, Loader2, MinusCircle, RotateCw, ShieldAlert, ShieldCheck, ShieldQuestion, XCircle, Unplug } from "lucide-react";
import { cva } from "class-variance-authority";
import { cn } from "@/lib/utils";
import { humanize } from "@/lib/format";
import { ACTIVE_STATES } from "@/api/types";

export type Tone = "success" | "warning" | "danger" | "info" | "neutral";

const badge = cva("inline-flex items-center gap-1 whitespace-nowrap rounded border px-1.5 py-0.5 text-[11px] font-medium leading-4 [&_svg]:size-3 [&_svg]:shrink-0", {
  variants: {
    tone: {
      success: "border-success/30 bg-success-soft text-success",
      warning: "border-warning/30 bg-warning-soft text-warning",
      danger: "border-danger/30 bg-danger-soft text-danger",
      info: "border-info/30 bg-info-soft text-info",
      neutral: "border-border bg-muted text-muted-foreground",
    },
    dashed: { true: "border-dashed", false: "" },
  },
  defaultVariants: { tone: "neutral", dashed: false },
});

interface Descriptor {
  tone: Tone;
  label: string;
  icon: LucideIcon;
  spin?: boolean;
  dashed?: boolean;
}

/** Verification statuses. ONLY "passed" is ever green; unknown/untested states are neutral. */
export function verifyDescriptor(status: string | null | undefined): Descriptor {
  switch (status) {
    case "passed":
      return { tone: "success", label: "Passed", icon: CheckCircle2 };
    case "failed":
      return { tone: "danger", label: "Failed", icon: XCircle };
    case "warning":
      return { tone: "warning", label: "Warning", icon: AlertTriangle };
    case "pending":
      return { tone: "neutral", label: "Pending", icon: Clock };
    case "not_applicable":
      return { tone: "neutral", label: "N/A", icon: MinusCircle, dashed: true };
    case "not_tested":
      return { tone: "neutral", label: "Not tested", icon: CircleDashed, dashed: true };
    default:
      return { tone: "neutral", label: status ? humanize(status) : "Unknown", icon: CircleHelp, dashed: true };
  }
}

export function jobStateDescriptor(state: string): Descriptor {
  switch (state) {
    case "COMPLETED":
      return { tone: "success", label: "Completed", icon: CheckCircle2 };
    case "COMPLETED_WITH_WARNINGS":
      return { tone: "warning", label: "Completed with warnings", icon: AlertTriangle };
    case "FAILED":
      return { tone: "danger", label: "Failed", icon: XCircle };
    case "QUARANTINED":
      return { tone: "danger", label: "Quarantined", icon: ShieldAlert };
    case "CANCELLED":
      return { tone: "neutral", label: "Cancelled", icon: Ban };
    case "INTERRUPTED":
      return { tone: "warning", label: "Interrupted", icon: AlertTriangle };
    case "RETRYING":
      return { tone: "warning", label: "Retrying", icon: RotateCw, spin: true };
    case "QUEUED":
      return { tone: "neutral", label: "Queued", icon: Clock };
    default:
      if ((ACTIVE_STATES as readonly string[]).includes(state)) return { tone: "info", label: humanize(state), icon: Loader2, spin: true };
      return { tone: "neutral", label: humanize(state), icon: CircleHelp };
  }
}

export function protectionDescriptor(p: string): Descriptor {
  switch (p) {
    case "protected":
      return { tone: "success", label: "Protected", icon: ShieldCheck };
    case "unproven":
      return { tone: "warning", label: "Unproven", icon: ShieldQuestion };
    case "at_risk":
      return { tone: "danger", label: "At risk", icon: ShieldAlert };
    case "unprotected":
      return { tone: "danger", label: "Unprotected", icon: ShieldAlert, dashed: true };
    default:
      return { tone: "neutral", label: humanize(p), icon: CircleHelp };
  }
}

export function healthDescriptor(h: string | null | undefined): Descriptor {
  switch (h) {
    case "ok":
      return { tone: "success", label: "Reachable", icon: CheckCircle2 };
    case "degraded":
      return { tone: "warning", label: "Degraded", icon: AlertTriangle };
    case "unreachable":
      return { tone: "danger", label: "Unreachable", icon: Unplug };
    default:
      return { tone: "neutral", label: h && h !== "unknown" ? humanize(h) : "Not tested", icon: CircleDashed, dashed: true };
  }
}

export function Chip({ d, className, title }: { d: Descriptor; className?: string; title?: string }) {
  const Icon = d.icon;
  return (
    <span className={cn(badge({ tone: d.tone, dashed: d.dashed }), className)} data-tone={d.tone} title={title}>
      <Icon className={d.spin ? "animate-spin" : undefined} aria-hidden />
      {d.label}
    </span>
  );
}

type Kind = "verify" | "job" | "protection" | "health";
export function StatusBadge({ kind = "verify", value, className, title }: { kind?: Kind; value: string | null | undefined; className?: string; title?: string }) {
  const d = kind === "verify" ? verifyDescriptor(value) : kind === "job" ? jobStateDescriptor(value ?? "") : kind === "protection" ? protectionDescriptor(value ?? "") : healthDescriptor(value);
  return (
    <span data-status={value ?? ""} className="inline-flex">
      <Chip d={d} className={className} title={title} />
    </span>
  );
}

export function Pill({ tone = "neutral", children, className }: { tone?: Tone; children: React.ReactNode; className?: string }) {
  return (
    <span className={cn(badge({ tone }), className)} data-tone={tone}>
      {children}
    </span>
  );
}

/** Colour used by the history heat-map and charts, derived from the same tones. */
export const toneVar: Record<Tone, string> = {
  success: "hsl(var(--success))",
  warning: "hsl(var(--warning))",
  danger: "hsl(var(--danger))",
  info: "hsl(var(--info))",
  neutral: "hsl(var(--muted-foreground))",
};
