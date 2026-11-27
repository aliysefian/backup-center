import * as React from "react";
import { useMutation } from "@tanstack/react-query";
import { AlertTriangle, CheckCircle2, Loader2, PlugZap, XCircle } from "lucide-react";
import { testSource, isActiveState, useJob } from "@/api/queries";
import { Button } from "@/components/ui/button";
import { ErrorPanel } from "@/components/error-panel";
import { Link } from "react-router-dom";
import type { ConnectionCheck } from "@/api/types";

export function CheckList({ checks }: { checks: ConnectionCheck[] }) {
  return (
    <ul className="divide-y rounded-md border" aria-label="Connection checks">
      {checks.map((c) => {
        const warn = !c.ok && c.severity === "warning";
        return (
          <li key={c.name} className="flex items-start gap-2 px-2.5 py-1.5" data-ok={c.ok} data-testid="check-item">
            {c.ok ? <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0 text-success" /> : warn ? <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-warning" /> : <XCircle className="mt-0.5 h-4 w-4 shrink-0 text-danger" />}
            <div className="min-w-0">
              <p className="font-medium">{c.name}</p>
              <p className="break-words text-xs text-muted-foreground">{c.detail}</p>
            </div>
          </li>
        );
      })}
    </ul>
  );
}

/** Starts a connection-test job for a SAVED source and polls it until terminal. */
export function ConnectionTest({ sourceId, canTest, onResult }: { sourceId: string; canTest: boolean; onResult?: (ok: boolean) => void }) {
  const [jobId, setJobId] = React.useState<string | undefined>();
  const start = useMutation({ mutationFn: () => testSource(sourceId), onSuccess: (j) => setJobId(j.id) });
  const job = useJob(jobId);
  const j = job.data;
  const running = !!jobId && (!j || isActiveState(j.state));
  const done = j && !isActiveState(j.state);
  const checks = j?.result?.checks ?? [];
  const cb = React.useRef(onResult);
  React.useEffect(() => { cb.current = onResult; }, [onResult]);
  React.useEffect(() => {
    if (done) cb.current?.(!!j?.result?.ok && j.state === "COMPLETED");
  }, [done, j?.result?.ok, j?.state]);
  return (
    <div className="space-y-2">
      <Button variant="outline" disabled={!canTest || running || start.isPending} onClick={() => { setJobId(undefined); start.mutate(); }}>
        {running || start.isPending ? <Loader2 className="animate-spin" /> : <PlugZap />} Test connection
      </Button>
      {!canTest && <p className="text-xs text-muted-foreground">Save the source first (it can stay disabled) to test the connection.</p>}
      {start.isError && <ErrorPanel error={start.error} compact />}
      {job.isError && <ErrorPanel error={job.error} onRetry={() => void job.refetch()} compact />}
      {running && <p className="text-xs text-muted-foreground" role="status">Running connection test{j ? ` (${j.state.toLowerCase().replace(/_/g, " ")})` : ""}…</p>}
      {done && (
        <div className="space-y-2" data-testid="test-result">
          {checks.length > 0 ? <CheckList checks={checks} /> : null}
          {j.state === "COMPLETED" && j.result?.ok ? (
            <p className="text-xs text-success">All required checks passed.</p>
          ) : (
            <ErrorPanel
              error={new Error(j.error && typeof j.error.message === "string" ? j.error.message : "The connection test did not pass. Review the failed checks above.")}
              title="Connection test failed"
            />
          )}
          <Link className="text-xs text-primary underline" to={`/jobs/${j.id}`}>View job log</Link>
        </div>
      )}
    </div>
  );
}
