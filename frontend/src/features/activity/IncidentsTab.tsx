import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { CheckCircle2, ShieldAlert } from "lucide-react";
import { ackAlert, useIncidents } from "@/api/queries";
import { useAuth } from "@/lib/auth";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { useToast } from "@/components/ui/toast";
import { DefaultSkeleton } from "@/components/query-state";
import { ErrorPanel } from "@/components/error-panel";
import { EmptyState } from "@/components/empty-state";
import { Pill, type Tone } from "@/components/status";
import { Time } from "@/components/time";
import { humanize } from "@/lib/format";

const sev = (s: string): Tone => (s === "critical" || s === "error" ? "danger" : s === "warning" ? "warning" : "neutral");

export function IncidentsTab() {
  const { can } = useAuth();
  const { toast } = useToast();
  const qc = useQueryClient();
  const q = useIncidents(true);
  const ack = useMutation({
    mutationFn: ackAlert,
    onSuccess: () => void qc.invalidateQueries({ queryKey: ["incidents"] }),
    onError: () => toast({ variant: "error", title: "Could not acknowledge the alert" }),
  });
  if (q.isPending) return <DefaultSkeleton />;
  if (q.isError) return <ErrorPanel error={q.error} onRetry={() => void q.refetch()} />;
  if (q.data.length === 0) return <EmptyState icon={CheckCircle2} title="No open incidents" description="Active alerts appear here with the failed stage, the last good copy and what to check next." />;
  return (
    <div className="space-y-3" data-testid="incidents">
      {q.data.map((i) => (
        <Card key={i.key}>
          <CardHeader className="flex-wrap">
            <CardTitle className="flex items-center gap-2"><ShieldAlert className="h-4 w-4" />{i.title}</CardTitle>
            <div className="flex items-center gap-2">
              <Pill tone={sev(i.severity)}>{i.severity}</Pill>
              {i.acknowledged ? <Pill tone="info">acknowledged by {i.acknowledged.by}</Pill> : can("operator") && (
                <Button size="sm" variant="outline" disabled={ack.isPending} onClick={() => ack.mutate(i.key)}>Acknowledge</Button>
              )}
            </div>
          </CardHeader>
          <CardContent className="space-y-1.5 text-xs">
            <p className="text-muted-foreground">{humanize(i.event)} · {i.source_name ?? "system"} · since <Time value={i.since} /> · seen {i.count}×</p>
            {i.failed_job && (
              <p>
                Last failure: <Link className="font-mono text-primary hover:underline" to={`/jobs/${i.failed_job.id}`}>{i.failed_job.id.slice(0, 8)}</Link> ({i.failed_job.kind}, {i.failed_job.state.toLowerCase()})
                {i.failed_job.stage && <> at stage <span className="font-medium">{humanize(i.failed_job.stage)}</span></>}
                {i.failed_job.error_code && <> · <span className="font-mono">{i.failed_job.error_code}</span></>}
                {i.failed_job.message && <span className="block break-words text-muted-foreground">{i.failed_job.message}</span>}
              </p>
            )}
            {i.last_good_snapshot ? (
              <p>Last good copy: <Link className="font-mono text-primary hover:underline" to={`/snapshots/${i.last_good_snapshot.id}`}>{i.last_good_snapshot.id.slice(0, 8)}</Link> from <Time value={i.last_good_snapshot.created_at} /></p>
            ) : i.source_id ? <p className="text-warning">No snapshot of this source exists.</p> : null}
            <p className="rounded-md border bg-muted/50 p-2"><span className="font-medium">Next check:</span> {i.next_check}</p>
          </CardContent>
        </Card>
      ))}
    </div>
  );
}
