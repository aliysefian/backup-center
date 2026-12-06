import * as React from "react";
import { Link, useNavigate } from "react-router-dom";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { FlaskConical, RefreshCw, ShieldCheck } from "lucide-react";
import { repositoryCheck, useIntegrity, useObjectivesHistory, verifySnapshot } from "@/api/queries";
import { ApiError } from "@/api/client";
import type { IntegritySource, Job } from "@/api/types";
import { PageHeader } from "@/components/page-header";
import { QueryState } from "@/components/query-state";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { SimpleSelect } from "@/components/ui/simple-select";
import { useToast } from "@/components/ui/toast";
import { StatusBadge, verifyDescriptor } from "@/components/status";
import { EmptyState } from "@/components/empty-state";
import { Time } from "@/components/time";
import { IntegrityMatrix, VerificationHistory } from "@/features/integrity/matrix";
import { ObjectivesChart } from "@/features/integrity/ObjectivesChart";
import { useAuth } from "@/lib/auth";
import { shortId } from "@/lib/format";
import { useDocumentTitle } from "@/hooks/useDocumentTitle";

const LEVELS = [
  { n: 1, name: "Transfer", text: "Bytes arrived completely from the source (sizes and file counts match). Says nothing about content." },
  { n: 2, name: "SHA-256", text: "Every file hash in the verified copy matches the hash recorded at transfer. Detects corruption and tampering of stored files." },
  { n: 3, name: "Archive", text: "Database dumps and archives are structurally readable (for example pg_restore can list them)." },
  { n: 4, name: "DB restore", text: "The dump was actually restored into an isolated database. Proves loadability, not production roles, privileges or extensions beyond those checked." },
  { n: 5, name: "Application consistency", text: "Configured schemas, tables, row counts, queries and media references hold in the restored copy." },
  { n: 6, name: "Repository integrity", text: "The backup repository itself is healthy. Depth matters: metadata only, a sampled subset, or full data read." },
];
const LEGEND: { s: string; text: string }[] = [
  { s: "passed", text: "Check ran and succeeded" },
  { s: "failed", text: "Check ran and failed" },
  { s: "warning", text: "Succeeded with caveats" },
  { s: "pending", text: "Not finished yet" },
  { s: "not_tested", text: "Never run: unknown, not safe" },
  { s: "not_applicable", text: "Does not apply to this resource" },
];

function Explainer() {
  return (
    <Card>
      <CardHeader><CardTitle>What each verification level proves</CardTitle></CardHeader>
      <CardContent className="space-y-3">
        <ol className="grid gap-x-6 gap-y-1.5 md:grid-cols-2">
          {LEVELS.map((l) => (
            <li key={l.n} className="text-xs">
              <span className="font-semibold">{l.n}. {l.name}.</span> <span className="text-muted-foreground">{l.text}</span>
            </li>
          ))}
        </ol>
        <ul aria-label="Status legend" className="flex flex-wrap gap-x-4 gap-y-1.5 border-t pt-2">
          {LEGEND.map((l) => (
            <li key={l.s} className="flex items-center gap-1.5 text-[11px] text-muted-foreground">
              <StatusBadge value={l.s} title={verifyDescriptor(l.s).label} /> {l.text}
            </li>
          ))}
        </ul>
      </CardContent>
    </Card>
  );
}

function SourceIntegrity({ src }: { src: IntegritySource }) {
  const { can } = useAuth();
  const navigate = useNavigate();
  const qc = useQueryClient();
  const { toast } = useToast();
  const [level, setLevel] = React.useState<"metadata" | "sampled" | "full">("metadata");
  const op = can("operator");
  const done = (j: Job) => {
    void qc.invalidateQueries({ queryKey: ["integrity"] });
    navigate(`/jobs/${j.id}`);
  };
  const fail = (e: unknown) => toast({ variant: "error", title: "Could not start check", description: e instanceof ApiError ? `${e.message}${e.correlationId ? ` (ref ${e.correlationId})` : ""}` : String(e) });
  const verify = useMutation({ mutationFn: (rt: boolean) => verifySnapshot(src.snapshot_id!, rt), onSuccess: done, onError: fail });
  const repo = useMutation({ mutationFn: () => repositoryCheck(src.source_id, level), onSuccess: done, onError: fail });
  const busy = verify.isPending || repo.isPending;
  const repoChecks = src.verifications.filter((v) => v.kind === "repository_check");
  const other = src.verifications.filter((v) => v.kind !== "repository_check");
  const roleHint = op ? undefined : "Requires operator role";

  return (
    <Card aria-label={`Integrity of ${src.source_name}`}>
      <CardHeader className="flex-wrap">
        <div className="min-w-0">
          <CardTitle>{src.source_name}</CardTitle>
          <p className="text-[11px] text-muted-foreground">
            {src.snapshot_id ? (<>Latest verified snapshot <Link to={`/snapshots/${src.snapshot_id}`} className="font-mono hover:underline">{shortId(src.snapshot_id)}</Link> · checked <Time value={src.checked_at} /></>) : "No verified snapshot yet"}
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <Button size="sm" variant="outline" disabled={!op || !src.snapshot_id || busy} title={roleHint} onClick={() => verify.mutate(false)}>
            <RefreshCw /> Re-verify latest (SHA-256)
          </Button>
          <Button size="sm" variant="outline" disabled={!op || !src.snapshot_id || busy} title={roleHint} onClick={() => verify.mutate(true)}>
            <FlaskConical /> Restore test
          </Button>
          <div className="flex items-center gap-1">
            <SimpleSelect
              aria-label={`Repository check level for ${src.source_name}`}
              className="h-7 w-28 text-xs"
              value={level}
              onChange={(v) => setLevel(v as typeof level)}
              disabled={!op}
              options={[{ value: "metadata", label: "Metadata" }, { value: "sampled", label: "Sampled" }, { value: "full", label: "Full" }]}
            />
            <Button size="sm" variant="outline" disabled={!op || busy} title={roleHint} onClick={() => repo.mutate()}>
              <ShieldCheck /> Repository check
            </Button>
          </div>
        </div>
      </CardHeader>
      {src.matrix.length === 0 ? (
        <EmptyState title="No verification results" description="Run a backup to produce a verified snapshot. Until then nothing is proven for this source." />
      ) : (
        <IntegrityMatrix rows={src.matrix} />
      )}
      <div className="space-y-3 border-t p-3">
        <ObjectivesSection sourceId={src.source_id} />
        <div>
          <h2 className="mb-1">Repository checks</h2>
          {repoChecks.length === 0 ? (
            <p className="text-xs text-muted-foreground">Repository integrity has never been checked.</p>
          ) : (
            <VerificationHistory items={repoChecks} />
          )}
        </div>
        {other.length > 0 && (
          <div>
            <h2 className="mb-1">Snapshot verifications</h2>
            <VerificationHistory items={other} />
          </div>
        )}
      </div>
    </Card>
  );
}

function ObjectivesSection({ sourceId }: { sourceId: string }) {
  const q = useObjectivesHistory(sourceId, 30);
  if (!q.data) return null;
  return (
    <div>
      <h2 className="mb-1">Recovery objectives, last 30 days</h2>
      <ObjectivesChart h={q.data} />
    </div>
  );
}

export default function IntegrityPage() {
  useDocumentTitle("Integrity");
  const q = useIntegrity();
  return (
    <>
      <PageHeader title="Integrity Center" description="What has actually been verified, per resource and per level. Anything not run is shown as unknown." />
      <div className="space-y-3">
        <Explainer />
        <QueryState q={q}>
          {(d) =>
            d.sources.length === 0 ? (
              <EmptyState title="No sources" description="Add a source and run a backup to see verification results." />
            ) : (
              d.sources.map((s) => <SourceIntegrity key={s.source_id} src={s} />)
            )
          }
        </QueryState>
      </div>
    </>
  );
}
