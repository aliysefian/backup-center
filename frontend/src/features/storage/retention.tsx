import * as React from "react";
import { useNavigate } from "react-router-dom";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Trash2 } from "lucide-react";
import { applyRetention, useRetentionPreview } from "@/api/queries";
import type { Source } from "@/api/types";
import { ApiError } from "@/api/client";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { SimpleSelect } from "@/components/ui/simple-select";
import { useToast } from "@/components/ui/toast";
import { ErrorPanel } from "@/components/error-panel";
import { ConfirmDialog } from "@/components/confirm-dialog";
import { Skeleton } from "@/components/ui/skeleton";
import { Pill } from "@/components/status";
import { Time } from "@/components/time";
import { useAuth } from "@/lib/auth";
import { formatBytes } from "@/lib/format";

export function RetentionCard({ sources }: { sources: Source[] }) {
  const { can } = useAuth();
  const [sel, setSel] = React.useState<string | undefined>(sources[0]?.id);
  const [confirm, setConfirm] = React.useState(false);
  const navigate = useNavigate();
  const qc = useQueryClient();
  const { toast } = useToast();
  const id = sel ?? sources[0]?.id;
  const pv = useRetentionPreview(id);
  const apply = useMutation({
    mutationFn: () => applyRetention(id!),
    onSuccess: (r) => {
      setConfirm(false);
      void qc.invalidateQueries({ queryKey: ["storage"] });
      void qc.invalidateQueries({ queryKey: ["retention-preview"] });
      if (r.jobs.length === 1) navigate(`/jobs/${r.jobs[0]}`);
      else toast({ title: r.skipped_busy.length ? "Retention not started" : "Retention queued", description: r.skipped_busy.length ? `Source is busy: ${r.skipped_busy.join(", ")}` : undefined });
    },
    onError: (e) => {
      setConfirm(false);
      toast({ variant: "error", title: "Retention failed to start", description: e instanceof ApiError ? `${e.message}${e.correlationId ? ` (ref ${e.correlationId})` : ""}` : String(e) });
    },
  });

  if (sources.length === 0) return null;
  const d = pv.data;
  return (
    <Card>
      <CardHeader className="flex-wrap">
        <CardTitle>Retention</CardTitle>
        <SimpleSelect aria-label="Source for retention preview" className="h-7 w-52" value={id} onChange={setSel} options={sources.map((s) => ({ value: s.id, label: s.name }))} />
      </CardHeader>
      <CardContent className="space-y-3">
        {pv.isPending ? <Skeleton className="h-24" /> : pv.isError ? <ErrorPanel error={pv.error} onRetry={() => void pv.refetch()} /> : d && (
          <>
            <p className="text-xs">
              Policy: <span className="font-medium">{d.policy.hourly ? `${d.policy.hourly} hourly, ` : ""}{d.policy.daily} daily, {d.policy.weekly} weekly, {d.policy.monthly} monthly, {d.policy.yearly} yearly</span>. Pinned snapshots are always kept.
            </p>
            <p className="rounded-md border bg-muted/50 p-2 text-xs text-muted-foreground">Dry run only. {d.note}</p>
            {(d.warnings ?? []).map((w) => <p key={w} role="alert" className="rounded-md border border-danger/40 bg-danger/5 p-2 text-xs font-medium text-danger">{w}</p>)}
            {d.suspect_snapshots && d.suspect_snapshots.length > 0 && (
              <p className="text-xs text-warning">{d.suspect_snapshots.length} snapshot(s) were flagged by completeness checks and are ignored as a basis for pruning.</p>
            )}
            {d.blocked && <p role="alert" className="text-xs font-medium text-warning">Blocked: {d.blocked_reason}</p>}
            <div className="grid gap-3 md:grid-cols-2">
              <div>
                <h2 className="mb-1">Would keep ({d.keep.length})</h2>
                <ul className="max-h-48 divide-y overflow-auto rounded-md border text-xs">
                  {d.keep.length === 0 && <li className="p-2 text-muted-foreground">Nothing</li>}
                  {d.keep.map((k) => (
                    <li key={k.id} className="flex items-center justify-between gap-2 px-2 py-1">
                      <span className="min-w-0"><span className="break-all font-mono" title={k.id}>{k.id}</span> <Time value={k.created_at} /></span>
                      <span className="flex flex-wrap justify-end gap-1">{k.reasons.map((r) => <Pill key={r}>{r}</Pill>)}{(k.offsite ?? []).length > 0 && <Pill tone="info">offsite: {k.offsite!.join(", ")}</Pill>}</span>
                    </li>
                  ))}
                </ul>
              </div>
              <div>
                <h2 className="mb-1">Would remove ({d.remove.length})</h2>
                <ul className="max-h-48 divide-y overflow-auto rounded-md border text-xs">
                  {d.remove.length === 0 && <li className="p-2 text-muted-foreground">Nothing to remove</li>}
                  {d.remove.map((r) => (
                    <li key={r.id} className="flex items-center justify-between gap-2 px-2 py-1">
                      <span className="min-w-0"><span className="break-all font-mono" title={r.id}>{r.id}</span> <Time value={r.created_at} /></span>
                      <span className="flex flex-wrap items-center justify-end gap-1 text-muted-foreground">
                        {formatBytes(r.logical_size)}
                        {r.only_copy ? <Pill tone="danger">no offsite copy</Pill> : <Pill tone="success">offsite: {(r.offsite ?? []).join(", ")}</Pill>}
                      </span>
                    </li>
                  ))}
                </ul>
              </div>
            </div>
            <p className="text-xs text-muted-foreground">
              Logical size of removed snapshots: {formatBytes(d.reclaim_logical_bytes)}.{" "}
              {d.reclaim_physical_estimate_bytes !== null ? `Estimated physical space reclaimed: ${formatBytes(d.reclaim_physical_estimate_bytes)}.` : "Physical space reclaimed is only known after pruning."}
            </p>
            {can("admin") ? (
              <Button variant="destructive" size="sm" disabled={d.blocked || d.remove.length === 0 || apply.isPending} onClick={() => setConfirm(true)}>
                <Trash2 /> Apply retention…
              </Button>
            ) : (
              <p className="text-[11px] text-muted-foreground">Applying retention requires the admin role.</p>
            )}
          </>
        )}
      </CardContent>
      <ConfirmDialog
        open={confirm}
        onOpenChange={setConfirm}
        title="Apply retention policy?"
        destructive
        confirmLabel={`Delete ${d?.remove.length ?? 0} snapshot(s)`}
        loading={apply.isPending}
        onConfirm={() => apply.mutate()}
        description={<p>This permanently expires {d?.remove.length ?? 0} snapshot(s) of this source and prunes unreferenced data. It cannot be undone. Review the dry run above first.</p>}
      />
    </Card>
  );
}
