import * as React from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, BookOpen, Search, Trash2 } from "lucide-react";
import { createExportSources, deleteExportServer, disableLegacySource, exportDiscoverServer, retireExportServer, exportTestConnection, setExportMigration, useExportMigration, useExportServer } from "@/api/queries";
import { useAuth } from "@/lib/auth";
import { PageHeader } from "@/components/page-header";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Checkbox } from "@/components/ui/checkbox";
import { Chip, Pill } from "@/components/status";
import { ErrorPanel } from "@/components/error-panel";
import { QueryState } from "@/components/query-state";
import { Time } from "@/components/time";
import { COVERAGE, CONNECTION, EvaluationChips, reportedAge } from "@/features/export/status";
import { formatBytes, humanize } from "@/lib/format";
import { useDocumentTitle } from "@/hooks/useDocumentTitle";

export default function ExportServerPage() {
  const { serverId } = useParams();
  useDocumentTitle("Read-only export server");
  const { can } = useAuth();
  const qc = useQueryClient();
  const q = useExportServer(serverId);
  const mig = useExportMigration(serverId);
  const refresh = () => { void qc.invalidateQueries({ queryKey: ["export-server", serverId] }); void qc.invalidateQueries({ queryKey: ["export-migration", serverId] }); };
  const discover = useMutation({ mutationFn: () => exportDiscoverServer(serverId!), onSuccess: refresh });
  const test = useMutation({ mutationFn: () => exportTestConnection(serverId!), onSuccess: refresh });
  const [pick, setPick] = React.useState<string[]>([]);
  const make = useMutation({ mutationFn: () => createExportSources(serverId!, pick), onSuccess: () => { setPick([]); refresh(); } });
  const navigate = useNavigate();
  const [notice, setNotice] = React.useState<string | null>(null);
  const retire = useMutation({ mutationFn: () => retireExportServer(serverId!), onSuccess: (r) => { setNotice(`Retired: ${r.disabled_sources.length} source(s) disabled, every imported backup kept. ${r.note}`); refresh(); } });
  const remove = useMutation({ mutationFn: () => deleteExportServer(serverId!), onSuccess: (r) => { void qc.invalidateQueries({ queryKey: ["export-servers"] }); void qc.invalidateQueries({ queryKey: ["sources"] }); window.alert(r.note); navigate("/export"); } });
  const legacy = useMutation({ mutationFn: (v: { id: string; disabled: boolean }) => disableLegacySource(serverId!, v.id, v.disabled), onSuccess: (r) => { setNotice(r.note); refresh(); void qc.invalidateQueries({ queryKey: ["sources"] }); } });
  const ack = useMutation({ mutationFn: (b: Parameters<typeof setExportMigration>[1]) => setExportMigration(serverId!, b), onSuccess: refresh });
  return (
    <div className="space-y-3">
      <Link to="/export" className="inline-flex items-center gap-1 text-xs text-muted-foreground hover:text-foreground"><ArrowLeft className="h-3 w-3" /> Read-only exports</Link>
      <QueryState q={q}>
        {(s) => (
          <>
            <PageHeader
              title={<span className="flex flex-wrap items-center gap-2">{s.name} <Pill tone="success">READ_ONLY_EXPORT</Pill></span>}
              description={<>{s.username}@{s.host}:{s.port} · SFTP only, no remote command, no fallback to SSH · key <code>{s.key_fingerprint ?? "—"}</code></>}
              actions={<>
                {can("operator") && <Button variant="outline" disabled={test.isPending} onClick={() => test.mutate()}>Test connection</Button>}
                {can("operator") && <Button disabled={discover.isPending} onClick={() => discover.mutate()}><Search /> Discover exports now</Button>}
                {can("admin") && <Button variant="outline" asChild><Link to={`/export/${s.id}/setup`}><BookOpen /> Setup instructions</Link></Button>}
                {can("admin") && <Button variant="outline" disabled={retire.isPending} title="Stop using this server; every imported backup and the history are kept" onClick={() => { if (window.confirm("Retire this server? Its sources are disabled; imported backups and history are kept. Remove the key on the production server too.")) retire.mutate(); }}>Retire</Button>}
                {can("admin") && <Button variant="outline" disabled={remove.isPending} title="Delete the registration (refused while a job runs or imported backups exist)" onClick={() => { if (window.confirm("Delete this registration, its import sources and its stored key? Nothing on the production server is changed.")) remove.mutate(); }}><Trash2 /> Delete</Button>}
              </>}
            />
            {notice && <p role="status" className="rounded-md border bg-muted/30 p-2 text-xs">{notice}</p>}
            {(discover.isError || test.isError || make.isError || ack.isError || retire.isError || remove.isError || legacy.isError) && <ErrorPanel error={discover.error ?? test.error ?? make.error ?? ack.error ?? retire.error ?? remove.error ?? legacy.error} compact />}
            <Card>
              <CardHeader><CardTitle>Connection and what the server reported</CardTitle></CardHeader>
              <CardContent className="grid gap-x-6 gap-y-1.5 text-xs sm:grid-cols-2">
                <div><span className="text-muted-foreground">Last SFTP connection (observed by Backup Center): </span><Time value={s.connection.last_connect_at} /> <Chip d={CONNECTION[s.connection.host_key_state === "mismatch" ? "hostkey_mismatch" : s.connection.last_connect_ok == null ? "never" : s.connection.last_connect_ok ? "ok" : "failing"]} /></div>
                {s.connection.error && <div className="text-danger">{s.connection.error}</div>}
                <div><span className="text-muted-foreground">Last inventory update: </span><Time value={s.reported.status_fetched_at} /> ({reportedAge(s.reported.status_fetched_at ? (Date.now() - new Date(s.reported.status_fetched_at).getTime()) / 1000 : null)})</div>
                <div><span className="text-muted-foreground">Toolkit version: </span>{s.inventory?.toolkit_version ?? "not reported"}</div>
                <div><span className="text-muted-foreground">Host key: </span>{s.host_key_approved ? "approved" : <span className="text-warning">not approved yet</span>}</div>
                <div><span className="text-muted-foreground">Local export storage free (reported): </span>{s.health?.storage?.export_free_percent != null ? `${s.health.storage.export_free_percent}%` : "—"}{s.health?.storage?.storage_pressure && <span className="ml-1 text-danger">storage pressure</span>}</div>
                <p className="col-span-full text-[11px] text-muted-foreground">{s.reported.note}. A server that cannot be reached is shown as <em>unknown</em>, never as failed.</p>
              </CardContent>
            </Card>
            <Card>
              <CardHeader><CardTitle>Export sources</CardTitle></CardHeader>
              <CardContent className="space-y-2 text-xs">
                {(s.coverage?.sources ?? []).length === 0 && <p className="text-muted-foreground">The server has not published an inventory yet. Run the toolkit on it, then <em>Discover exports now</em>.</p>}
                <ul className="space-y-1.5">
                  {(s.coverage?.sources ?? []).map((c) => {
                    const mine = s.sources.find((x) => x.export_source_id === c.export_source_id);
                    const sched = s.schedules?.sources?.find((x) => x.id === c.export_source_id);
                    const inv = s.inventory?.sources?.find((x) => x.id === c.export_source_id);
                    return (
                      <li key={c.export_source_id} className="flex flex-wrap items-center gap-2 rounded border p-2" data-testid="export-source-row">
                        {c.source_id ? <Link className="font-medium text-primary hover:underline" to={`/export/sources/${c.source_id}`}>{c.export_source_id}</Link> : <span className="font-medium">{c.export_source_id}</span>}
                        <span className="text-muted-foreground">{humanize(c.provider ?? "")}</span>
                        <Chip d={COVERAGE[c.status]} />
                        {mine && <EvaluationChips ev={mine.evaluation} />}
                        <span className="ml-auto text-muted-foreground">{sched ? `expected every ${sched.expected_interval_hours} h` : ""}{inv?.retention ? ` · local retention ≥ ${inv.retention.minimum_age_hours} h, last ${inv.retention.keep_last_successful}` : ""}</span>
                        {!c.source_id && can("admin") && <label className="flex items-center gap-1"><Checkbox aria-label={`Import ${c.export_source_id}`} checked={pick.includes(c.export_source_id)} onCheckedChange={(v) => setPick(v === true ? [...pick, c.export_source_id] : pick.filter((x) => x !== c.export_source_id))} /> import</label>}
                      </li>
                    );
                  })}
                </ul>
                {pick.length > 0 && <Button size="sm" disabled={make.isPending} onClick={() => make.mutate()}>Create import sources ({pick.length})</Button>}
                <p className="text-[11px] text-muted-foreground">{s.coverage?.note}</p>
                {s.sources.length > 0 && <p className="text-[11px] text-muted-foreground">Latest sizes: {s.sources.map((x) => `${x.export_source_id} ${x.last_snapshot ? formatBytes(x.last_snapshot.size_bytes) : "—"}`).join(" · ")}</p>}
              </CardContent>
            </Card>
            <MigrationCard serverId={s.id} state={mig.data} canAdmin={can("admin")} onAck={(b) => ack.mutate(b)} onLegacy={(id, disabled) => legacy.mutate({ id, disabled })} />
          </>
        )}
      </QueryState>
    </div>
  );
}

export function MigrationCard({ serverId, state, canAdmin, onAck, onLegacy }: { serverId: string; state: ReturnType<typeof useExportMigration>["data"]; canAdmin: boolean; onAck: (b: Parameters<typeof setExportMigration>[1]) => void; onLegacy?: (sourceId: string, disabled: boolean) => void }) {
  if (!state) return null;
  const ACK: Record<string, "recovery_validated" | "admin_approved" | "legacy_credentials_revoked"> = { recovery_validated: "recovery_validated", admin_approved: "admin_approved", legacy_credentials_revoked: "legacy_credentials_revoked" };
  return (
    <Card data-testid={`migration-${serverId}`}>
      <CardHeader><CardTitle>Migration from standard SSH</CardTitle><Pill tone={state.security_complete ? "success" : "warning"}>{state.security_complete ? "security-complete" : "not security-complete"}</Pill></CardHeader>
      <CardContent className="space-y-2 text-xs">
        <ol className="space-y-1">
          {state.steps.map((st) => (
            <li key={st.key} className="flex flex-wrap items-center gap-2" data-testid={`migration-step-${st.key}`}>
              <span aria-hidden>{st.done ? "✓" : "○"}</span>
              <span className={st.done ? "" : "text-muted-foreground"}>{st.label}</span>
              <span className="text-[11px] text-muted-foreground">({st.verified_by})</span>
              {ACK[st.key] && canAdmin && <Button size="sm" variant="ghost" className="ml-auto h-6 text-[11px]" onClick={() => onAck({ [ACK[st.key]]: !st.done })}>{st.done ? "Undo" : "Confirm"}</Button>}
            </li>
          ))}
        </ol>
        {state.legacy_sources.length > 0 && (
          <div className="rounded border p-2">
            <p className="font-medium">Standard SSH sources on this host</p>
            <ul className="list-disc pl-4">{state.legacy_sources.map((l) => <li key={l.source_id}><Link className="text-primary underline" to={`/sources/${l.source_id}/edit`}>{l.name}</Link> — {l.schedule_enabled ? <span className="text-warning">still scheduled</span> : "not scheduled"}{canAdmin && onLegacy && <Button size="sm" variant="ghost" className="ml-2 h-6 text-[11px]" onClick={() => onLegacy(l.source_id, l.enabled)}>{l.enabled ? "Disable the old way" : "Enable again"}</Button>}</li>)}</ul>
          </div>
        )}
        <p className="text-[11px] text-muted-foreground">{state.note}</p>
      </CardContent>
    </Card>
  );
}
