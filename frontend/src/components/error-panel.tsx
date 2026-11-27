import { AlertCircle, RefreshCw } from "lucide-react";
import { ApiError } from "@/api/client";
import { Button } from "./ui/button";
import { CopyButton } from "./copy-button";
import { cn } from "@/lib/utils";

function hint(e: ApiError): string | null {
  switch (e.status) {
    case 0:
      return "The API is unreachable. Check that the backend container is running, then retry.";
    case 403:
      return "Your role does not allow this action. Ask an administrator if you need access.";
    case 409:
      return "The resource is in a conflicting state (for example a job is already running). Wait for it to finish or open the active job.";
    case 410:
      return "The data is no longer available on storage.";
    case 422:
      return "Some input was rejected. Fix the highlighted fields and try again.";
    case 429:
      return "Too many attempts. Wait a few minutes before trying again.";
    case 502:
    case 503:
    case 504:
      return "A dependency is unavailable. Retry shortly; if it persists, include the correlation ID when reporting the problem.";
    default:
      return null;
  }
}

/** Actionable error: message, hint, copyable correlation id and optional retry. */
export function ErrorPanel({ error, onRetry, title, className, compact }: { error: unknown; onRetry?: () => void; title?: string; className?: string; compact?: boolean }) {
  const e = error instanceof ApiError ? error : null;
  const message = e ? e.message : error instanceof Error ? error.message : "Unexpected error";
  const h = e ? hint(e) : null;
  const details = e && Array.isArray(e.details) ? (e.details as { loc?: (string | number)[]; msg?: string }[]) : null;
  return (
    <div role="alert" className={cn("rounded-md border border-danger/40 bg-danger-soft p-3 text-danger", className)}>
      <div className="flex items-start gap-2">
        <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" />
        <div className="min-w-0 flex-1 space-y-1">
          <p className="font-medium">{title ?? (compact ? message : "Something went wrong")}</p>
          {!compact && title === undefined && <p className="break-words text-foreground/90">{message}</p>}
          {title !== undefined && <p className="break-words text-foreground/90">{message}</p>}
          {details && details.length > 0 && (
            <ul className="list-disc space-y-0.5 pl-4 text-xs text-foreground/80">
              {details.slice(0, 8).map((d, i) => (
                <li key={i}>
                  {d.loc ? <code className="font-mono">{d.loc.filter((x) => x !== "body").join(".")}</code> : null} {d.msg}
                </li>
              ))}
            </ul>
          )}
          {h && <p className="text-xs text-muted-foreground">{h}</p>}
          {e?.correlationId && (
            <p className="flex items-center gap-1 text-xs text-muted-foreground">
              Correlation ID: <code className="font-mono text-foreground">{e.correlationId}</code>
              <CopyButton value={e.correlationId} label="Copy correlation ID" />
            </p>
          )}
        </div>
        {onRetry && (
          <Button size="sm" variant="outline" onClick={onRetry} className="shrink-0 bg-card text-foreground">
            <RefreshCw /> Retry
          </Button>
        )}
      </div>
    </div>
  );
}
