import { Link, useNavigate, useParams } from "react-router-dom";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, Pencil, Play, RotateCw, Trash2 } from "lucide-react";
import { deleteGroup, retryGroupRun, runGroup, useGroup, useGroupRuns } from "@/api/queries";
import { useAuth } from "@/lib/auth";
import { PageHeader } from "@/components/page-header";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { Pill, StatusBadge } from "@/components/status";
import { ErrorPanel } from "@/components/error-panel";
import { QueryState } from "@/components/query-state";
import { Time } from "@/components/time";
import { VerificationClassChip } from "@/features/applications/classes";
import { GroupChips } from "@/features/groups/status";
import { formatAge, humanize } from "@/lib/format";
import { useDocumentTitle } from "@/hooks/useDocumentTitle";

const CSTATE: Record<string, "success" | "danger" | "warning" | "info" | "neutral"> = { succeeded: "success", failed: "danger", partial: "warning", running: "info", pending: "neutral", skipped: "neutral", cancelled: "neutral" };

export default function GroupDetailPage() {
  const { id } = useParams();
  const navigate = useNavigate();
  const { can } = useAuth();
  const qc = useQueryClient();
  const q = useGroup(id);
  const runs = useGroupRuns(id);
  useDocumentTitle("Backup group");
  const inval = () => { void qc.invalidateQueries({ queryKey: ["group", id] }); void qc.invalidateQueries({ queryKey: ["group-runs", id] }); void qc.invalidateQueries({ queryKey: ["groups"] }); };
  const run = useMutation({ mutationFn: () => runGroup(id!), onSuccess: inval });
  const retry = useMutation({ mutationFn: (rid: string) => retryGroupRun(id!, rid), onSuccess: inval });
  const del = useMutation({ mutationFn: () => deleteGroup(id!), onSuccess: () => navigate("/groups") });
  return (
    <div className="space-y-3">
      <Link to="/groups" className="inline-flex items-center gap-1 text-xs text-muted-foreground hover:text-foreground"><ArrowLeft className="h-3 w-3" /> Backup groups</Link>
      <QueryState q={q}>
        {(g) => {
          const label = Object.fromEntries(g.components.map((c) => [c.id, c.label]));
          return (
            <>
              <PageHeader
                title={<span className="flex flex-wrap items-center gap-2">{g.name} <GroupChips g={g} /></span>}
                description={<>{g.description || "No description."} {g.compose_project && <>Compose project <code>{g.compose_project}</code>. </>}Next run <Time value={g.next_run_at} /> · last successful run <Time value={g.last_successful_run_at} /> · recovery readiness: <strong>{humanize(g.recovery_readiness)}</strong></>}
                actions={<>
                  {can("operator") && <Button disabled={run.isPending || g.execution === "RUNNING"} onClick={() => run.mutate()}><Play /> Run now</Button>}
                  {can("admin") && <Button variant="outline" asChild><Link to={`/groups/${g.id}/edit`}><Pencil /> Edit</Link></Button>}
                  {can("admin") && <Button variant="outline" disabled={del.isPending} onClick={() => { if (window.confirm("Delete this group? Sources, backups and their retention are not affected.")) del.mutate(); }}><Trash2 /> Delete</Button>}
                </>}
              />
              {(run.isError || retry.isError || del.isError) && <ErrorPanel error={run.error ?? retry.error ?? del.error} compact />}
              {g.coverage_gaps.length > 0 && <div className="rounded-md border border-danger/40 bg-danger-soft p-3 text-xs" role="alert"><p className="mb-1 font-medium text-danger">Coverage gaps</p><ul className="list-disc pl-4">{g.coverage_gaps.map((x) => <li key={x}>{x}</li>)}</ul></div>}
              <Card>
                <CardHeader><CardTitle>Components</CardTitle><span className="text-[11px] text-muted-foreground">{g.note}</span></CardHeader>
                <CardContent className="p-0">
                  <Table>
                    <TableHeader><TableRow><TableHead>#</TableHead><TableHead>Component</TableHead><TableHead>Role</TableHead><TableHead>Depends on</TableHead><TableHead>Last backup</TableHead><TableHead>Verification</TableHead><TableHead>Protection</TableHead></TableRow></TableHeader>
                    <TableBody>
                      {g.components.map((c) => (
                        <TableRow key={c.id} data-testid="group-component">
                          <TableCell>{c.position + 1}</TableCell>
                          <TableCell><span className="font-medium">{c.label}</span> {c.required ? <Pill tone="info">required</Pill> : <Pill>optional</Pill>}<div className="font-mono text-[11px] text-muted-foreground">{c.source_id} · {c.provider}</div></TableCell>
                          <TableCell>{humanize(c.role)}</TableCell>
                          <TableCell className="text-xs">{c.depends_on.map((x) => label[x]).join(", ") || "—"}</TableCell>
                          <TableCell>{c.last_snapshot_id ? <><Link className="text-primary hover:underline" to={`/snapshots/${c.last_snapshot_id}`}><Time value={c.last_backup_at} /></Link><span className="block text-[11px] text-muted-foreground">{formatAge(c.age_seconds)} old (RPO {c.rpo_hours} h){c.partial ? " · PARTIAL" : ""}</span></> : "never"}</TableCell>
                          <TableCell><VerificationClassChip value={c.verification_class} /></TableCell>
                          <TableCell>{!c.source_enabled ? <Pill tone="warning">source disabled</Pill> : c.protected ? <Pill tone="success">protected</Pill> : <Pill tone={c.required ? "danger" : "warning"}>{c.partial ? "partial" : c.stale ? "stale" : "not protected"}</Pill>}{c.last_job_state && <span className="ml-1"><StatusBadge kind="job" value={c.last_job_state} /></span>}</TableCell>
                        </TableRow>
                      ))}
                    </TableBody>
                  </Table>
                </CardContent>
              </Card>
              <Card>
                <CardHeader><CardTitle>Execution history</CardTitle></CardHeader>
                <CardContent className="space-y-2">
                  {(runs.data?.items ?? []).length === 0 && <p className="text-xs text-muted-foreground">No run yet.</p>}
                  {(runs.data?.items ?? []).map((r) => (
                    <div key={r.id} className="rounded border p-2 text-xs" data-testid="group-run">
                      <div className="flex flex-wrap items-center gap-2">
                        <Time value={r.started_at} /> <Pill tone={r.state === "SUCCESSFUL" ? "success" : r.state === "RUNNING" ? "info" : r.state === "PARTIALLY_SUCCESSFUL" ? "warning" : "danger"}>{humanize(r.state)}</Pill>
                        <span className="text-muted-foreground">{r.trigger}{r.retry_of ? " (retry)" : ""}{r.requested_by ? ` by ${r.requested_by}` : ""}</span>
                        {can("operator") && r.state !== "RUNNING" && r.state !== "SUCCESSFUL" && <Button size="sm" variant="outline" className="ml-auto" disabled={retry.isPending} onClick={() => retry.mutate(r.id)}><RotateCw /> Retry failed components</Button>}
                      </div>
                      <ul className="mt-1 flex flex-wrap gap-1.5">
                        {Object.entries(r.components).map(([cid, c]) => (
                          <li key={cid} className="rounded border px-1.5 py-0.5"><Pill tone={CSTATE[c.state] ?? "neutral"}>{c.state}</Pill> {label[cid] ?? cid}{c.reused ? " · reused" : ""}{c.adopted ? " · adopted a running backup" : ""}{c.job_id && <> · <Link className="text-primary underline" to={`/jobs/${c.job_id}`}>job</Link></>}{c.error && <span className="block text-danger">{c.error}</span>}</li>
                        ))}
                      </ul>
                      {r.summary && <p className="mt-1 text-muted-foreground">{r.summary}</p>}
                    </div>
                  ))}
                </CardContent>
              </Card>
            </>
          );
        }}
      </QueryState>
    </div>
  );
}
