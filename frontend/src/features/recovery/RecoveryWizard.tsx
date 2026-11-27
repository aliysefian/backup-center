import * as React from "react";
import { Link } from "react-router-dom";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, ArrowLeft, ArrowRight, Check, Info, Loader2, Lock, Play, ShieldCheck } from "lucide-react";
import { startRecovery, useSnapshots, useSources, validateRecovery } from "@/api/queries";
import type { Job, RecoveryValidation, Snapshot } from "@/api/types";
import { useAuth } from "@/lib/auth";
import { cn } from "@/lib/utils";
import { formatBytes, formatDateTime, formatNumber, shortId } from "@/lib/format";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { ErrorPanel } from "@/components/error-panel";
import { EmptyState } from "@/components/empty-state";
import { DefaultSkeleton } from "@/components/query-state";
import { StatusBadge } from "@/components/status";
import { SnapshotTree } from "./SnapshotTree";

export const STEPS = ["Source", "Snapshot", "Resources", "Destination", "Validate", "Review", "Execute"] as const;
type Mode = "export" | "restore_test";

export function RestoreTestDisclaimer() {
  return (
    <div className="flex gap-2 rounded-md border border-info/40 bg-info-soft p-2.5 text-xs" data-testid="restore-test-disclaimer">
      <Info className="mt-0.5 h-4 w-4 shrink-0 text-info" />
      <p>
        A restore test validates that the backup is <strong>loadable</strong>: data is restored into an isolated database and checked there. It does{" "}
        <strong>not</strong> validate production roles, privileges or extensions on the production server.
      </p>
    </div>
  );
}

export function RecoveryWizard({ initialSourceId }: { initialSourceId?: string }) {
  const { can } = useAuth();
  const qc = useQueryClient();
  const isAdmin = can("admin");
  const canRun = can("operator");
  const [step, setStep] = React.useState(0);
  const [sourceId, setSourceId] = React.useState(initialSourceId ?? "");
  const [snapshotId, setSnapshotId] = React.useState("");
  const [whole, setWhole] = React.useState(true);
  const [selected, setSelected] = React.useState<string[]>([]);
  const [mode, setMode] = React.useState<Mode>(isAdmin ? "export" : "restore_test");
  const [validation, setValidation] = React.useState<RecoveryValidation | null>(null);
  const [job, setJob] = React.useState<Job | null>(null);

  const sources = useSources();
  const snaps = useSnapshots({ source_id: sourceId, page_size: 50 });
  const resources = whole ? [] : selected;

  const invalidate = () => setValidation(null);
  const validate = useMutation({ mutationFn: () => validateRecovery({ snapshot_id: snapshotId, resources, mode }), onSuccess: setValidation });
  const execute = useMutation({
    mutationFn: () => startRecovery({ snapshot_id: snapshotId, resources, mode }),
    onSuccess: (j) => {
      setJob(j);
      void qc.invalidateQueries({ queryKey: ["recovery"] });
      void qc.invalidateQueries({ queryKey: ["jobs"] });
    },
  });

  const snapshot = snaps.data?.items.find((s) => s.id === snapshotId);

  const gate: Record<number, boolean> = {
    0: !!sourceId,
    1: !!snapshotId,
    2: whole || selected.length > 0,
    3: mode === "restore_test" || isAdmin,
    4: !!validation?.ok,
    5: true,
    6: !!validation?.ok,
  };

  if (!canRun) {
    return (
      <Card>
        <CardContent>
          <EmptyState icon={Lock} title="Operator role required" description="Viewers can see past recovery requests but cannot validate or start a recovery." />
        </CardContent>
      </Card>
    );
  }

  if (job) {
    return (
      <Card data-testid="recovery-result">
        <CardHeader>
          <CardTitle>Recovery requested</CardTitle>
          <StatusBadge kind="job" value={job.state} />
        </CardHeader>
        <CardContent className="space-y-3">
          <dl className="grid grid-cols-[8rem_1fr] gap-y-1 text-xs">
            <dt className="text-muted-foreground">Job</dt>
            <dd className="font-mono">{shortId(job.id, 12)}</dd>
            <dt className="text-muted-foreground">Mode</dt>
            <dd>{mode === "export" ? "Export to host recovery directory" : "Restore test (isolated)"}</dd>
            <dt className="text-muted-foreground">Snapshot</dt>
            <dd className="font-mono">{shortId(snapshotId, 12)}</dd>
            <dt className="text-muted-foreground">Resources</dt>
            <dd>{whole ? "Entire snapshot" : resources.join(", ")}</dd>
            {mode === "export" && validation && (
              <>
                <dt className="text-muted-foreground">Destination</dt>
                <dd className="break-all font-mono">{validation.destination}</dd>
              </>
            )}
          </dl>
          {mode === "restore_test" && <RestoreTestDisclaimer />}
          <div className="flex gap-2">
            <Button asChild>
              <Link to={`/jobs/${job.id}`}>Open job and follow progress</Link>
            </Button>
            <Button variant="outline" onClick={() => { setJob(null); setStep(0); setValidation(null); }}>
              New recovery
            </Button>
          </div>
        </CardContent>
      </Card>
    );
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle>New recovery</CardTitle>
      </CardHeader>
      <CardContent className="space-y-4">
        <ol className="flex flex-wrap gap-1.5" aria-label="Recovery steps">
          {STEPS.map((s, i) => (
            <li key={s} aria-current={i === step ? "step" : undefined}
              className={cn("flex items-center gap-1.5 rounded-full border px-2.5 py-0.5 text-xs", i === step ? "border-primary bg-primary/10 font-medium text-primary" : i < step ? "text-foreground" : "text-muted-foreground")}>
              {i < step ? <Check className="h-3 w-3 text-success" /> : <span className="font-mono text-[10px]">{i + 1}</span>}
              {s}
            </li>
          ))}
        </ol>

        <div className="min-h-[10rem]" data-testid={`step-${STEPS[step].toLowerCase()}`}>
          {step === 0 && (
            sources.isPending ? <DefaultSkeleton rows={3} /> : sources.isError ? <ErrorPanel error={sources.error} onRetry={() => void sources.refetch()} /> :
            sources.data.length === 0 ? <EmptyState title="No sources configured" description="Add a source before planning a recovery." /> : (
              <fieldset className="space-y-1.5">
                <legend className="mb-1 text-xs font-medium">Select source</legend>
                {sources.data.map((s) => (
                  <label key={s.id} className={cn("flex cursor-pointer items-center gap-2 rounded-md border p-2", sourceId === s.id && "border-primary bg-primary/5")}>
                    <input type="radio" name="source" checked={sourceId === s.id} onChange={() => { setSourceId(s.id); setSnapshotId(""); setSelected([]); invalidate(); }} />
                    <span className="font-medium">{s.name}</span>
                    <span className="font-mono text-xs text-muted-foreground">{s.id}</span>
                  </label>
                ))}
              </fieldset>
            )
          )}

          {step === 1 && (
            snaps.isPending ? <DefaultSkeleton rows={4} /> : snaps.isError ? <ErrorPanel error={snaps.error} onRetry={() => void snaps.refetch()} /> :
            snaps.data.items.length === 0 ? <EmptyState title="No snapshots for this source" description="Run a backup first; recovery needs a verified snapshot." /> : (
              <fieldset className="space-y-1.5">
                <legend className="mb-1 text-xs font-medium">Select snapshot</legend>
                {snaps.data.items.map((s: Snapshot) => (
                  <label key={s.id} className={cn("flex cursor-pointer flex-wrap items-center gap-2 rounded-md border p-2", snapshotId === s.id && "border-primary bg-primary/5")}>
                    <input type="radio" name="snapshot" checked={snapshotId === s.id} onChange={() => { setSnapshotId(s.id); setSelected([]); invalidate(); }} />
                    <span>{formatDateTime(s.created_at)}</span>
                    <span className="font-mono text-xs text-muted-foreground">{shortId(s.id)}</span>
                    <span className="text-xs text-muted-foreground">{formatBytes(s.logical_size)} · {formatNumber(s.file_count)} files</span>
                    <StatusBadge value={s.verification.restore_test_status ?? "not_tested"} title="Restore test status" />
                  </label>
                ))}
              </fieldset>
            )
          )}

          {step === 2 && (
            <div className="space-y-3">
              <fieldset className="space-y-1">
                <legend className="mb-1 text-xs font-medium">Scope</legend>
                <label className="flex items-center gap-2"><input type="radio" name="scope" checked={whole} onChange={() => { setWhole(true); invalidate(); }} /> Whole snapshot (all databases and directories)</label>
                <label className="flex items-center gap-2"><input type="radio" name="scope" checked={!whole} onChange={() => { setWhole(false); invalidate(); }} /> Selected databases / directories / paths</label>
              </fieldset>
              {!whole && (
                <>
                  <p className="text-xs text-muted-foreground">Top level shows <code>databases</code> and each synced directory. Select whole folders or drill in to pick individual paths.</p>
                  <SnapshotTree snapshotId={snapshotId} selected={selected} onChange={(s) => { setSelected(s); invalidate(); }} />
                  <p className="text-xs" data-testid="selection-count">{selected.length} path{selected.length === 1 ? "" : "s"} selected{selected.length > 0 && <>: <span className="font-mono">{selected.join(", ")}</span></>}</p>
                </>
              )}
            </div>
          )}

          {step === 3 && (
            <fieldset className="space-y-2">
              <legend className="mb-1 text-xs font-medium">Destination</legend>
              <label className={cn("flex items-start gap-2 rounded-md border p-2", mode === "export" && "border-primary bg-primary/5", !isAdmin && "opacity-60")}>
                <input type="radio" name="mode" className="mt-1" checked={mode === "export"} disabled={!isAdmin} onChange={() => { setMode("export"); invalidate(); }} />
                <span>
                  <span className="font-medium">Export to host recovery directory</span> <span className="text-xs text-muted-foreground">(default)</span>
                  <span className="block text-xs text-muted-foreground">Files are copied to <code>&lt;BACKUP_ROOT&gt;/recovery/&lt;request-id&gt;/</code> on the backup host. Nothing is written to production.</span>
                  {!isAdmin && <span className="block text-xs text-warning">Exports require the admin role.</span>}
                </span>
              </label>
              <label className={cn("flex items-start gap-2 rounded-md border p-2", mode === "restore_test" && "border-primary bg-primary/5")}>
                <input type="radio" name="mode" className="mt-1" checked={mode === "restore_test"} onChange={() => { setMode("restore_test"); invalidate(); }} />
                <span>
                  <span className="font-medium">Restore test</span>
                  <span className="block text-xs text-muted-foreground">Restores databases into the isolated restore-db service and runs checks. Operator role.</span>
                </span>
              </label>
              <label className="flex items-start gap-2 rounded-md border border-dashed p-2 opacity-60" aria-disabled="true">
                <input type="radio" name="mode" className="mt-1" disabled checked={false} readOnly aria-label="Direct production restore" />
                <span>
                  <span className="font-medium">Direct production restore</span> <span className="rounded bg-muted px-1 text-[10px] uppercase text-muted-foreground">unavailable</span>
                  <span className="block text-xs text-muted-foreground">Intentionally not available: it is disabled by configuration and the backend does not implement it. Export the data and restore it with your runbook instead.</span>
                </span>
              </label>
              {mode === "restore_test" && <RestoreTestDisclaimer />}
            </fieldset>
          )}

          {step === 4 && (
            <div className="space-y-3">
              <p className="text-xs text-muted-foreground">Validation checks the selection against the snapshot index and free space. It does not copy any data.</p>
              <Button onClick={() => validate.mutate()} disabled={validate.isPending}>
                {validate.isPending ? <Loader2 className="animate-spin" /> : <ShieldCheck />} {validation ? "Validate again" : "Validate selection"}
              </Button>
              {validate.isError && <ErrorPanel error={validate.error} />}
              {validation && (
                <div className={cn("rounded-md border p-3", validation.ok ? "border-success/40 bg-success-soft" : "border-danger/40 bg-danger-soft")} data-testid="validation-result">
                  <p className="mb-1 flex items-center gap-1.5 font-medium">
                    {validation.ok ? <><Check className="h-4 w-4 text-success" /> Selection is valid</> : <><AlertTriangle className="h-4 w-4 text-danger" /> Validation failed</>}
                  </p>
                  <dl className="grid grid-cols-[8rem_1fr] gap-y-0.5 text-xs">
                    <dt className="text-muted-foreground">Files</dt><dd>{formatNumber(validation.files)}</dd>
                    <dt className="text-muted-foreground">Size</dt><dd>{formatBytes(validation.bytes)}</dd>
                    <dt className="text-muted-foreground">Free space</dt><dd>{formatBytes(validation.free_bytes)}</dd>
                    <dt className="text-muted-foreground">Destination</dt><dd className="break-all font-mono">{validation.destination}</dd>
                  </dl>
                  {validation.issues.length > 0 && <ul className="mt-2 list-disc pl-4 text-xs">{validation.issues.map((i) => <li key={i}>{i}</li>)}</ul>}
                </div>
              )}
            </div>
          )}

          {step === 5 && (
            <dl className="grid grid-cols-[8rem_1fr] gap-y-1.5 text-xs" data-testid="review">
              <dt className="text-muted-foreground">Source</dt><dd>{sources.data?.find((s) => s.id === sourceId)?.name ?? sourceId}</dd>
              <dt className="text-muted-foreground">Snapshot</dt><dd>{snapshot ? `${formatDateTime(snapshot.created_at)} (${shortId(snapshot.id)})` : shortId(snapshotId)}</dd>
              <dt className="text-muted-foreground">Resources</dt><dd className="break-all">{whole ? "Entire snapshot" : resources.join(", ")}</dd>
              <dt className="text-muted-foreground">Mode</dt><dd>{mode === "export" ? "Export to host recovery directory" : "Restore test (isolated database)"}</dd>
              <dt className="text-muted-foreground">Destination</dt><dd className="break-all font-mono">{mode === "export" ? validation?.destination : "isolated restore-db (nothing written to production)"}</dd>
              <dt className="text-muted-foreground">Volume</dt><dd>{validation ? `${formatNumber(validation.files)} files, ${formatBytes(validation.bytes)}` : "—"}</dd>
            </dl>
          )}

          {step === 6 && (
            <div className="space-y-3">
              {mode === "restore_test" && <RestoreTestDisclaimer />}
              <p className="text-xs text-muted-foreground">
                This creates a background job. {mode === "export" ? "Selected files are exported to the host recovery directory." : "Databases are restored into an isolated instance and verified."} You will be taken to the job for live progress.
              </p>
              {execute.isError && <ErrorPanel error={execute.error} />}
              <Button onClick={() => execute.mutate()} disabled={!validation?.ok || execute.isPending}>
                {execute.isPending ? <Loader2 className="animate-spin" /> : <Play />} Execute {mode === "export" ? "export" : "restore test"}
              </Button>
              {!validation?.ok && <p className="text-xs text-warning">Execute is blocked until validation passes.</p>}
            </div>
          )}
        </div>

        <div className="flex justify-between border-t pt-3">
          <Button variant="outline" disabled={step === 0} onClick={() => setStep(step - 1)}>
            <ArrowLeft /> Back
          </Button>
          {step < STEPS.length - 1 && (
            <Button onClick={() => setStep(step + 1)} disabled={!gate[step]}>
              Next <ArrowRight />
            </Button>
          )}
        </div>
      </CardContent>
    </Card>
  );
}
