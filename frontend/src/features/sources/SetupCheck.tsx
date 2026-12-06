import { useMutation, useQueryClient } from "@tanstack/react-query";
import { CheckCircle2, Loader2, XCircle, AlertTriangle } from "lucide-react";
import { confirmCoverage, previewSource, useSourceSetup } from "@/api/queries";
import type { SetupIssue } from "@/api/types";
import { useAuth } from "@/lib/auth";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { useToast } from "@/components/ui/toast";
import { ErrorPanel } from "@/components/error-panel";
import { DefaultSkeleton } from "@/components/query-state";
import { Pill } from "@/components/status";
import { formatBytes } from "@/lib/format";

function Issue({ i }: { i: SetupIssue }) {
  const Icon = i.severity === "error" ? XCircle : AlertTriangle;
  return (
    <li className="flex items-start gap-2 py-1">
      <Icon className={`mt-0.5 h-4 w-4 shrink-0 ${i.severity === "error" ? "text-danger" : "text-warning"}`} aria-label={i.severity} />
      <span className="text-xs">{i.message}</span>
    </li>
  );
}

/** Setup check: read-only preview of what a backup would capture, then an explicit confirmation of coverage. */
export function SetupCheck({ sourceId, name, onClose }: { sourceId: string; name: string; onClose: () => void }) {
  const { can } = useAuth();
  const { toast } = useToast();
  const qc = useQueryClient();
  const q = useSourceSetup(sourceId);
  const refresh = () => void qc.invalidateQueries({ queryKey: ["source-setup", sourceId] });
  const preview = useMutation({ mutationFn: () => previewSource(sourceId), onSuccess: refresh, onError: () => toast({ variant: "error", title: "Could not start the preview" }) });
  const confirm = useMutation({
    mutationFn: () => confirmCoverage(sourceId),
    onSuccess: () => { refresh(); void qc.invalidateQueries({ queryKey: ["dashboard"] }); toast({ variant: "success", title: "Coverage confirmed", description: name }); },
    onError: () => toast({ variant: "error", title: "Could not confirm coverage" }),
  });
  const d = q.data;
  const pv = d?.preview;
  const running = !!pv && ["QUEUED", "PREFLIGHT", "RUNNING"].includes(pv.state);
  const res = pv && !pv.stale ? pv.result : null;
  return (
    <Dialog open onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="max-w-2xl">
        <DialogHeader>
          <DialogTitle>Setup check: {name}</DialogTitle>
          <DialogDescription>Preview what a backup would capture before you rely on it. Nothing is copied; the source is only listed.</DialogDescription>
        </DialogHeader>
        {q.isPending ? <DefaultSkeleton rows={3} /> : q.isError ? <ErrorPanel error={q.error} onRetry={() => void q.refetch()} /> : d && (
          <div className="space-y-3" data-testid="setup-check">
            <div className="flex items-center gap-2 text-xs">
              {d.complete ? <Pill tone="success"><CheckCircle2 /> setup complete</Pill> : <Pill tone="warning">{d.issues.length} open item(s)</Pill>}
              {d.coverage_confirmed && <span className="text-muted-foreground">coverage confirmed by {d.coverage_confirmed.by}</span>}
            </div>
            {d.issues.length > 0 && <ul className="divide-y rounded-md border px-2" aria-label="Open items">{d.issues.map((i) => <Issue key={i.code} i={i} />)}</ul>}
            {can("operator") && (
              <Button size="sm" variant="outline" disabled={running || preview.isPending} onClick={() => preview.mutate()}>
                {running ? <><Loader2 className="animate-spin" /> Previewing…</> : "Run coverage preview"}
              </Button>
            )}
            {pv?.stale && <p className="text-xs text-warning">The source changed after the last preview: run it again.</p>}
            {res && (
              <div className="space-y-2" data-testid="preview-result">
                {res.issues.length > 0 && <ul className="divide-y rounded-md border px-2" aria-label="Preview findings">{res.issues.map((i, n) => <Issue key={n} i={i} />)}</ul>}
                <ul className="divide-y rounded-md border text-xs" aria-label="Directories">
                  {res.directories.map((x) => (
                    <li key={x.name} className="px-2 py-1.5">
                      <div className="flex justify-between gap-2"><span className="font-medium">{x.name} <span className="font-mono text-muted-foreground">{x.remote_path}</span></span>
                        <span>{x.error ? <span className="text-danger">unreadable</span> : `${(x.files ?? 0).toLocaleString()} files · ${formatBytes(x.bytes ?? 0)}`}</span></div>
                      {!!x.excluded_files && <p className="text-muted-foreground">{x.excluded_files.toLocaleString()} files ({formatBytes(x.excluded_bytes ?? 0)}) are excluded and will NOT be backed up.</p>}
                      {x.top_level && x.top_level.length > 0 && <p className="text-muted-foreground">Top level: {x.top_level.map((t) => `${t.name} (${t.files})`).join(", ")}</p>}
                    </li>
                  ))}
                  {res.databases.map((x) => <li key={x.name} className="flex justify-between px-2 py-1.5"><span>Database <span className="font-mono">{x.name}</span></span><span className={x.reachable ? "" : "text-danger"}>{x.reachable ? `reachable · ${x.server ?? ""}` : "unreachable"}</span></li>)}
                  {res.directories.length === 0 && res.databases.length === 0 && <li className="px-2 py-1.5 text-muted-foreground">Nothing to preview.</li>}
                </ul>
                {can("operator") && !d.coverage_confirmed && (
                  <Button size="sm" disabled={!res.ok || confirm.isPending} onClick={() => confirm.mutate()} title={res.ok ? undefined : "Fix the errors above first"}>
                    I have reviewed this: confirm coverage
                  </Button>
                )}
              </div>
            )}
          </div>
        )}
      </DialogContent>
    </Dialog>
  );
}
