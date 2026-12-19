import * as React from "react";
import { Link, useNavigate } from "react-router-dom";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Boxes, ClipboardCheck, Download, Pencil, Play, Plus, PlugZap, Server, Trash2 } from "lucide-react";
import { deleteSource, runBackup, testSource, useSources } from "@/api/queries";
import type { Source } from "@/api/types";
import { useAuth } from "@/lib/auth";
import { formatRelative } from "@/lib/format";
import { PageHeader } from "@/components/page-header";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { StatusBadge, Pill } from "@/components/status";
import { EmptyState } from "@/components/empty-state";
import { ErrorPanel } from "@/components/error-panel";
import { QueryState } from "@/components/query-state";
import { ConfirmDialog } from "@/components/confirm-dialog";
import { Time } from "@/components/time";
import { Hint } from "@/components/ui/tooltip";
import { useToast } from "@/components/ui/toast";
import { useDocumentTitle } from "@/hooks/useDocumentTitle";
import { SetupCheck } from "@/features/sources/SetupCheck";

function SecretChips({ s }: { s: Source }) {
  const items: [string, boolean | undefined][] = [["key", s.secrets.private_key_present], ["host key", s.secrets.known_hosts_present]];
  if (s.config.postgresql) items.push(["pg password", s.secrets.postgres_password_present]);
  return (
    <div className="flex flex-wrap gap-1">
      {items.map(([n, ok]) => (
        <Pill key={n} tone={ok ? "success" : "warning"} className="text-[10px]">{n} {ok ? "stored ✓" : "missing"}</Pill>
      ))}
    </div>
  );
}

function failedChecks(s: Source) {
  return (s.health_detail?.checks ?? []).filter((c) => !c.ok);
}

export default function SourcesPage() {
  useDocumentTitle("Sources");
  const { can } = useAuth();
  const navigate = useNavigate();
  const qc = useQueryClient();
  const { toast } = useToast();
  const q = useSources();
  const [toDelete, setToDelete] = React.useState<Source | null>(null);
  const [setupFor, setSetupFor] = React.useState<Source | null>(null);
  const [actionError, setActionError] = React.useState<unknown>(null);
  const isAdmin = can("admin");
  const isOp = can("operator");

  const del = useMutation({
    mutationFn: (id: string) => deleteSource(id),
    onSuccess: () => { setToDelete(null); setActionError(null); void qc.invalidateQueries({ queryKey: ["sources"] }); toast({ variant: "success", title: "Source deleted" }); },
    onError: (e) => { setToDelete(null); setActionError(e); },
  });
  const run = useMutation({ mutationFn: (id: string) => runBackup(id), onSuccess: (j) => navigate(`/jobs/${j.id}`), onError: setActionError });
  const test = useMutation({ mutationFn: (id: string) => testSource(id), onSuccess: (j) => navigate(`/jobs/${j.id}`), onError: setActionError });

  return (
    <div>
      <PageHeader
        title="Sources"
        description="Production servers backed up over SSH."
        actions={isAdmin ? <><Button variant="outline" asChild><Link to="/sources/new/gitlab"><Boxes /> Add application backup</Link></Button><Button asChild><Link to="/sources/new"><Plus /> Add source</Link></Button></> : undefined}
      />
      {actionError != null && (
        <div className="mb-3">
          <ErrorPanel
            error={actionError}
            title="Action failed"
          />
          {(actionError as { status?: number }).status === 409 && <p className="mt-1 text-xs text-muted-foreground">A source with history cannot be deleted. Edit it and save it as disabled instead; its backups are kept.</p>}
        </div>
      )}
      <QueryState q={q}>
        {(sources) =>
          sources.length === 0 ? (
            <Card>
              <EmptyState
                icon={Server}
                title="No sources configured"
                description="Add a production server to start backing it up. The wizard guides you through connection, databases, directories, schedule and verification."
                action={isAdmin ? <Button asChild><Link to="/sources/new"><Plus /> Add source</Link></Button> : <p className="text-xs text-muted-foreground">Ask an administrator to add a source.</p>}
              />
            </Card>
          ) : (
            <Card>
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead>Source</TableHead>
                    <TableHead>Health</TableHead>
                    <TableHead>Schedule</TableHead>
                    <TableHead>Next run</TableHead>
                    <TableHead>Last backup</TableHead>
                    <TableHead>Resources</TableHead>
                    <TableHead>Secrets</TableHead>
                    <TableHead className="text-right">Actions</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {sources.map((s) => {
                    const sch = s.config.schedule;
                    const bad = failedChecks(s);
                    return (
                      <TableRow key={s.id} data-testid={`source-row-${s.id}`}>
                        <TableCell>
                          <div className="font-medium">{s.name}</div>
                          <div className="font-mono text-[11px] text-muted-foreground">{s.id} · {s.config.ssh.username}@{s.config.ssh.host}</div>
                          {!s.enabled && <Pill tone="neutral" className="mt-0.5">disabled</Pill>}
                        </TableCell>
                        <TableCell>
                          <Hint text={bad.length ? bad.map((c) => `${c.name}: ${c.detail}`).join("; ") : s.health_checked_at ? `Checked ${formatRelative(s.health_checked_at)}` : "Connection never tested"}>
                            <span tabIndex={0}><StatusBadge kind="health" value={s.health} /></span>
                          </Hint>
                        </TableCell>
                        <TableCell>{sch.enabled && s.enabled ? <span>{sch.times.join(", ")} <span className="text-muted-foreground">{sch.timezone}</span></span> : <span className="text-muted-foreground">manual only</span>}</TableCell>
                        <TableCell><Time value={s.enabled && sch.enabled ? s.next_run_at : null} tz={sch.timezone} /></TableCell>
                        <TableCell><Time value={s.last_verified_at} /></TableCell>
                        <TableCell className="whitespace-nowrap text-xs">{s.config.application ? <Pill tone="info">{({ gitlab: "GitLab", postgresql_logical: "PostgreSQL logical", compose_config: "Compose configuration", export_import: "Read-only export" } as Record<string, string>)[s.config.application.type] ?? s.config.application.type}</Pill> : <>{s.config.postgresql ? s.config.postgresql.databases.filter((d) => d.enabled).length : 0} DB · {s.config.directories.length} dir</>}</TableCell>
                        <TableCell><SecretChips s={s} /></TableCell>
                        <TableCell>
                          <div className="flex justify-end gap-1">
                            {s.config.ssh.mode === "read_only_export"
                              ? <Button size="icon" variant="ghost" aria-label={`Import available exports for ${s.name}`} title={isOp ? "Import available exports (the production server makes its own backups)" : "Requires operator role"} disabled={!isOp || !s.enabled || run.isPending} onClick={() => navigate(`/export/sources/${s.id}`)}><Download /></Button>
                              : <Button size="icon" variant="ghost" aria-label={`Run backup for ${s.name}`} title={isOp ? "Run backup" : "Requires operator role"} disabled={!isOp || !s.enabled || run.isPending} onClick={() => run.mutate(s.id)}><Play /></Button>}
                            <Button size="icon" variant="ghost" aria-label={`Test connection for ${s.name}`} title={isOp ? "Test connection" : "Requires operator role"} disabled={!isOp || test.isPending} onClick={() => test.mutate(s.id)}><PlugZap /></Button>
                            <Button size="icon" variant="ghost" aria-label={`Setup check for ${s.name}`} title="Preview coverage and review setup" onClick={() => setSetupFor(s)}><ClipboardCheck /></Button>
                            <Button size="icon" variant="ghost" aria-label={`Edit ${s.name}`} title={isAdmin ? "Edit" : "Requires admin role"} disabled={!isAdmin} onClick={() => navigate(s.config.ssh.mode === "read_only_export" ? `/export/sources/${s.id}` : `/sources/${s.id}/edit`)}><Pencil /></Button>
                            <Button size="icon" variant="ghost" aria-label={`Delete ${s.name}`} title={isAdmin ? "Delete" : "Requires admin role"} disabled={!isAdmin} onClick={() => setToDelete(s)}><Trash2 /></Button>
                          </div>
                        </TableCell>
                      </TableRow>
                    );
                  })}
                </TableBody>
              </Table>
            </Card>
          )
        }
      </QueryState>
      {setupFor && <SetupCheck sourceId={setupFor.id} name={setupFor.name} onClose={() => setSetupFor(null)} />}
      <ConfirmDialog
        open={!!toDelete}
        onOpenChange={(o) => !o && setToDelete(null)}
        title={`Delete ${toDelete?.name ?? "source"}?`}
        description="This removes the source configuration. Sources that already have jobs or snapshots cannot be deleted; disable them instead."
        confirmLabel="Delete source"
        destructive
        loading={del.isPending}
        onConfirm={() => toDelete && del.mutate(toDelete.id)}
      />
    </div>
  );
}
