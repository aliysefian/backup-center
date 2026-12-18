import * as React from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, ChevronLeft, ChevronRight, Download, FileText, Folder, FolderOpen, Home, Pin, PinOff, ShieldCheck, TestTube2, Upload, Search, XCircle, CheckCircle2 } from "lucide-react";
import { exportSnapshot, pinSnapshot, useCompare, useSnapshot, useSnapshotFiles, useSnapshotInventory, useSnapshotManifest, useSnapshotReport, useSnapshots, verifySnapshot } from "@/api/queries";
import { ApiError, api } from "@/api/client";
import type { Job } from "@/api/types";
import { useAuth } from "@/lib/auth";
import { useDebounced } from "@/hooks/useDebounced";
import { useDocumentTitle } from "@/hooks/useDocumentTitle";
import { PageHeader } from "@/components/page-header";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/input";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { SimpleSelect } from "@/components/ui/simple-select";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { Pill } from "@/components/status";
import { CopyButton } from "@/components/copy-button";
import { ConfirmDialog } from "@/components/confirm-dialog";
import { EmptyState } from "@/components/empty-state";
import { ErrorPanel } from "@/components/error-panel";
import { DefaultSkeleton } from "@/components/query-state";
import { Time } from "@/components/time";
import { useToast } from "@/components/ui/toast";
import { formatBytes, formatDateTime, formatNumber, humanize, shortId } from "@/lib/format";
import { cn } from "@/lib/utils";
import { VerificationChips } from "./chips";
import { ReadinessPanel } from "@/features/applications/ReadinessPanel";
import { ConsistencyChip, VerificationClassChip } from "@/features/applications/classes";
import { snapshotStatusTone } from "./SnapshotsList";

function Inventory({ snapshotId }: { snapshotId: string }) {
  const inv = useSnapshotInventory(snapshotId);
  if (!inv.data) return null;
  const d = inv.data;
  return (
    <div data-testid="snapshot-inventory">
      <h2 className="mb-1 mt-4">Contents</h2>
      <p className="text-xs">{formatNumber(d.indexed_files)} files, {formatBytes(d.logical_size)} · <Link className="text-primary hover:underline" to={`?tab=files`}>Browse files</Link></p>
      {d.resources.length === 0 ? (
        <p className="text-xs text-warning">No files are recorded for this snapshot.</p>
      ) : (
        <ul className="mt-1 divide-y rounded-md border text-xs">
          {d.resources.map((r) => {
            const e = r.expected;
            const exp = e ? [e.min_files != null && `at least ${formatNumber(e.min_files)} files`, e.min_bytes != null && `at least ${formatBytes(e.min_bytes)}`, e.max_shrink_percent != null && `no more than ${e.max_shrink_percent}% smaller than before`, e.required_paths?.length && `must contain ${e.required_paths.join(", ")}`, e.allow_empty && "may be empty"].filter(Boolean) : [];
            return (
              <li key={r.name} className="px-2 py-1" data-testid={`resource-${r.name}`}>
                <div className="flex items-center justify-between gap-2">
                  <span className="font-mono">{r.name}</span>
                  <span className="text-muted-foreground">observed {formatNumber(r.files)} files · {formatBytes(r.bytes)}</span>
                </div>
                {(r.previous || exp.length > 0) && (
                  <p className="text-[11px] text-muted-foreground">
                    {r.previous && <>previous snapshot {formatNumber(r.previous.files)} files · {formatBytes(r.previous.bytes)}{r.previous.files > 0 && r.files !== r.previous.files ? ` (${r.files > r.previous.files ? "+" : ""}${Math.round(((r.files - r.previous.files) / r.previous.files) * 100)}% files)` : ""}</>}
                    {r.previous && exp.length > 0 && " · "}
                    {exp.length > 0 && <>expected (current configuration, {e?.action ?? "warn"}): {exp.join("; ")}</>}
                  </p>
                )}
              </li>
            );
          })}
        </ul>
      )}
      {d.expectations && (
        <div role="alert" className={`mt-2 rounded-md border p-2 text-xs ${d.expectations.status === "suspect" ? "border-danger/40 bg-danger/5 text-danger" : "border-warning/40"}`}>
          <p className="font-medium">{d.expectations.status === "suspect" ? "Completeness checks flagged this snapshot: retention ignores it as a basis for pruning." : "Completeness note"}</p>
          <ul className="list-disc pl-4">{d.expectations.findings.map((f, i) => <li key={i}>{f.message}</li>)}</ul>
        </div>
      )}
      <p className="mt-1 max-w-2xl text-xs text-muted-foreground">{d.storage_note}</p>
    </div>
  );
}

export default function SnapshotDetailView() {
  const { id } = useParams();
  const [sp, setSp] = useSearchParams();
  const navigate = useNavigate();
  const qc = useQueryClient();
  const { can } = useAuth();
  const { toast } = useToast();
  const q = useSnapshot(id);
  const replicas = useQuery({ queryKey: ["offsite-jobs", id], queryFn: () => api.get<{ items: { repository_id: string; state: string; result: { immutable?: boolean } | null }[] }>("/offsite/jobs", { snapshot_id: id }), enabled: !!id, refetchInterval: 10000 });
  const destinations = useQuery({ queryKey: ["offsite-repositories"], queryFn: () => api.get<{ id: string; name: string }[]>("/offsite/repositories") });
  const tab = sp.get("tab") ?? "summary";
  const [exportOpen, setExportOpen] = React.useState(false);
  const [exportPaths, setExportPaths] = React.useState("");
  useDocumentTitle(id ? `Snapshot ${shortId(id)}` : "Snapshot");

  const fail = (title: string) => (e: unknown) =>
    toast({ variant: "error", title, description: e instanceof ApiError ? `${e.message}${e.correlationId ? ` (ref ${e.correlationId})` : ""}` : String(e) });
  const toJob = (j: Job) => {
    void qc.invalidateQueries({ queryKey: ["jobs"] });
    navigate(`/jobs/${j.id}`);
  };
  const pin = useMutation({
    mutationFn: (p: boolean) => pinSnapshot(id!, p),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ["snapshot", id] });
      void qc.invalidateQueries({ queryKey: ["snapshots"] });
    },
    onError: fail("Could not change pin"),
  });
  const verify = useMutation({ mutationFn: (restore: boolean) => verifySnapshot(id!, restore), onSuccess: toJob, onError: fail("Could not start verification") });
  const exp = useMutation({
    mutationFn: () => exportSnapshot(id!, exportPaths.split("\n").map((s) => s.trim()).filter(Boolean)),
    onSuccess: toJob,
    onError: (e) => {
      setExportOpen(false);
      fail("Could not start export")(e);
    },
  });

  if (q.isPending) return <DefaultSkeleton rows={6} />;
  if (q.isError) return <ErrorPanel error={q.error} onRetry={() => void q.refetch()} />;
  const s = q.data;
  const expired = s.status === "expired";

  return (
    <div className="space-y-3">
      <Link to="/snapshots" className="inline-flex items-center gap-1 text-xs text-muted-foreground hover:text-foreground">
        <ArrowLeft className="h-3 w-3" /> Snapshots
      </Link>
      <PageHeader
        title={
          <span className="flex flex-wrap items-center gap-2">
            {s.source_id} · {formatDateTime(s.created_at)}
            <Pill tone={snapshotStatusTone(s.status)}>{humanize(s.status)}</Pill>
            {s.pinned && <Pill><Pin /> Pinned</Pill>}
          </span>
        }
        description={
          <span className="inline-flex items-center gap-0.5 font-mono">
            {s.id}
            <CopyButton value={s.id} label="Copy snapshot ID" />
          </span>
        }
        actions={
          <>
            {can("operator") && (
              <>
                <Button variant="outline" disabled={expired || verify.isPending} onClick={() => verify.mutate(false)}>
                  <ShieldCheck /> Verify SHA-256
                </Button>
                <Button variant="outline" disabled={expired || verify.isPending} onClick={() => verify.mutate(true)}>
                  <TestTube2 /> Restore test
                </Button>
                <Button variant="outline" disabled={pin.isPending} onClick={() => pin.mutate(!s.pinned)}>
                  {s.pinned ? <PinOff /> : <Pin />} {s.pinned ? "Unpin" : "Pin"}
                </Button>
              </>
            )}
            {can("admin") && (
              <Button variant="outline" disabled={expired} onClick={() => setExportOpen(true)}>
                <Upload /> Export
              </Button>
            )}
          </>
        }
      />
      <Tabs value={tab} onValueChange={(t) => setSp((p) => { const n = new URLSearchParams(p); n.set("tab", t); if (t !== "compare") n.delete("other"); return n; }, { replace: true })}>
        <TabsList>
          <TabsTrigger value="summary">Summary</TabsTrigger>
          <TabsTrigger value="files">Files</TabsTrigger>
          <TabsTrigger value="manifest">Manifest</TabsTrigger>
          <TabsTrigger value="report">Report</TabsTrigger>
          <TabsTrigger value="compare">Compare</TabsTrigger>
        </TabsList>
        <TabsContent value="summary">
          <Card>
            <CardContent>
              <dl className="grid gap-x-6 gap-y-2 text-xs sm:grid-cols-2 lg:grid-cols-3">
                <KV k="Created"><Time value={s.created_at} /> <span className="text-muted-foreground">({formatDateTime(s.created_at)})</span></KV>
                <KV k="Logical size">{formatBytes(s.logical_size)}</KV>
                <KV k="Files">{formatNumber(s.file_count)}</KV>
                <KV k="Consistency mode">{humanize(s.consistency_mode)}</KV>
                <KV k="Storage mode">{s.storage_mode}</KV>
                <KV k="Restic snapshot">{s.restic_snapshot_id ?? "—"}</KV>
                <KV k="Source"><Link className="text-primary hover:underline" to="/sources">{s.source_id}</Link></KV>
                <KV k="Job"><Link className="font-mono text-primary hover:underline" to={`/jobs/${s.job_id}`}>{shortId(s.job_id)}</Link></KV>
              </dl>
              <Inventory snapshotId={s.id} />
              <h2 className="mb-1 mt-4">Verification</h2>
              <VerificationChips snapshot={s} />
              {s.application && (
                <p className="mt-1 flex flex-wrap items-center gap-1.5" data-testid="snapshot-classes">
                  <ConsistencyChip value={s.consistency_class} />
                  <VerificationClassChip value={s.verification_class} />
                </p>
              )}
              <h2 className="mb-1 mt-4">Destinations</h2>
              <p className="text-xs">Local storage · {expired ? "expired" : "verified"}</p>
              {(replicas.data?.items ?? []).map((r) => <p key={r.repository_id} className="text-xs">{destinations.data?.find((d) => d.id === r.repository_id)?.name ?? r.repository_id} · {r.state === "COMPLETED" ? `read-back verified · ${r.result?.immutable ? "retention verified" : "immutability unverified"}` : r.state}</p>)}
              <p className="mt-2 max-w-2xl text-xs text-muted-foreground">
                “Not tested” means the check was not run for this snapshot; it is not a pass. Use Verify SHA-256 or Restore test to prove recoverability. A restore test validates that databases load, not production roles or privileges.
              </p>
            </CardContent>
          </Card>
          {s.application && <div className="mt-3"><ReadinessPanel snapshot={s} /></div>}
        </TabsContent>
        <TabsContent value="files">
          <FileBrowser snapshotId={s.id} canDownload={can("admin")} onExportPath={(p) => { setExportPaths((cur) => (cur ? `${cur}\n${p}` : p)); setExportOpen(true); }} canExport={can("admin")} />
        </TabsContent>
        <TabsContent value="manifest">{tab === "manifest" && <ManifestTab id={s.id} />}</TabsContent>
        <TabsContent value="report">{tab === "report" && <ReportTab id={s.id} />}</TabsContent>
        <TabsContent value="compare">{tab === "compare" && <CompareTab snapshotId={s.id} sourceId={s.source_id} other={sp.get("other") ?? ""} onOther={(o) => setSp((p) => { const n = new URLSearchParams(p); n.set("other", o); return n; }, { replace: true })} />}</TabsContent>
      </Tabs>

      <ConfirmDialog
        open={exportOpen}
        onOpenChange={setExportOpen}
        title="Export snapshot to the recovery directory"
        description="Writes a verified copy to the host recovery directory. Leave the list empty to export the entire snapshot."
        confirmLabel="Start export"
        loading={exp.isPending}
        onConfirm={() => exp.mutate()}
      >
        <div className="space-y-1">
          <label htmlFor="export-paths" className="text-xs font-medium">Paths to export (one per line, optional)</label>
          <Textarea id="export-paths" value={exportPaths} onChange={(e) => setExportPaths(e.target.value)} placeholder="databases/appdb.dump" />
        </div>
      </ConfirmDialog>
    </div>
  );
}

/** Application configuration archives hold gitlab-secrets.json, keys and environment files: the API requires an explicit acknowledgement. */
const isSensitivePath = (p: string | undefined) => /^gitlab\/(gitlab-config\.tar|container-inspect\.json|host-files\.tar)$/.test(p ?? "");

function KV({ k, children }: { k: string; children: React.ReactNode }) {
  return (
    <div>
      <dt className="text-muted-foreground">{k}</dt>
      <dd className="font-medium">{children}</dd>
    </div>
  );
}

function FileBrowser({ snapshotId, canDownload, canExport, onExportPath }: { snapshotId: string; canDownload: boolean; canExport: boolean; onExportPath: (p: string) => void }) {
  const [prefix, setPrefix] = React.useState("");
  const [search, setSearch] = React.useState("");
  const [page, setPage] = React.useState(1);
  const dq = useDebounced(search, 300);
  const q = useSnapshotFiles(snapshotId, prefix, dq, page);
  const parts = prefix ? prefix.split("/") : [];
  const go = (p: string) => {
    setPrefix(p);
    setPage(1);
  };
  const total = q.data?.total ?? 0;
  const pages = Math.max(1, Math.ceil(total / 200));
  return (
    <Card>
      <CardHeader className="flex-wrap">
        <nav aria-label="Breadcrumb" className="flex min-w-0 flex-wrap items-center gap-1 text-xs">
          <button className="inline-flex items-center gap-1 rounded px-1 hover:bg-accent" onClick={() => go("")}>
            <Home className="h-3 w-3" /> root
          </button>
          {parts.map((p, i) => (
            <React.Fragment key={i}>
              <span className="text-muted-foreground">/</span>
              <button className="rounded px-1 hover:bg-accent" onClick={() => go(parts.slice(0, i + 1).join("/"))}>
                {p}
              </button>
            </React.Fragment>
          ))}
        </nav>
        <div className="relative w-full sm:w-64">
          <Search className="pointer-events-none absolute left-2 top-2 h-4 w-4 text-muted-foreground" />
          <Input aria-label="Search files" placeholder="Search paths" className="pl-7" value={search} onChange={(e) => { setSearch(e.target.value); setPage(1); }} />
        </div>
      </CardHeader>
      {q.isPending ? (
        <div className="p-3"><DefaultSkeleton rows={6} /></div>
      ) : q.isError ? (
        <div className="p-3"><ErrorPanel error={q.error} onRetry={() => void q.refetch()} /></div>
      ) : q.data.items.length === 0 ? (
        <EmptyState icon={FolderOpen} title={dq ? "No files match your search" : "This folder is empty"} description={q.data.empty_reason} />
      ) : (
        <>
          <Table>
            <TableHeader>
              <TableRow className="hover:bg-transparent">
                <TableHead>Name</TableHead>
                <TableHead className="text-right">Size</TableHead>
                <TableHead className="hidden sm:table-cell">SHA-256</TableHead>
                <TableHead className="w-24 text-right">Actions</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {q.data.items.map((e) => {
                const full = e.type === "dir" ? (prefix ? `${prefix}/${e.name}` : e.name) : (e.path ?? e.name);
                return (
                  <TableRow key={e.name} data-testid="file-row">
                    <TableCell>
                      {e.type === "dir" ? (
                        <button className="inline-flex items-center gap-1.5 font-medium text-primary hover:underline" onClick={() => go(full)}>
                          <Folder className="h-4 w-4" /> {e.name}
                          <span className="font-normal text-muted-foreground">({formatNumber(e.files)} files)</span>
                        </button>
                      ) : (
                        <span className="inline-flex items-center gap-1.5">
                          <FileText className="h-4 w-4 text-muted-foreground" /> {e.name}
                        </span>
                      )}
                    </TableCell>
                    <TableCell className="text-right tabular-nums">{formatBytes(e.size)}</TableCell>
                    <TableCell className="hidden font-mono text-[11px] text-muted-foreground sm:table-cell">{e.sha256 ? <span title={e.sha256}>{e.sha256.slice(0, 16)}…</span> : "—"}</TableCell>
                    <TableCell className="text-right">
                      {e.type === "file" && canDownload && e.path && (
                        <a className={cn("inline-flex h-7 w-7 items-center justify-center rounded-md hover:bg-accent")} href={`/api/v1/snapshots/${snapshotId}/download?path=${encodeURIComponent(e.path)}${isSensitivePath(e.path) ? "&acknowledge_sensitive=true" : ""}`} onClick={(ev) => { if (isSensitivePath(e.path) && !window.confirm("This file contains secrets (configuration, certificates, credentials). The download is audited. Continue?")) ev.preventDefault(); }} aria-label={`Download ${e.name}`} title="Download">
                          <Download className="h-4 w-4" />
                        </a>
                      )}
                      {canExport && (
                        <Button variant="ghost" size="icon" className="h-7 w-7" aria-label={`Export ${e.name}`} title="Add to export" onClick={() => onExportPath(full)}>
                          <Upload className="h-4 w-4" />
                        </Button>
                      )}
                    </TableCell>
                  </TableRow>
                );
              })}
            </TableBody>
          </Table>
          <div className="flex items-center justify-between border-t px-3 py-2 text-xs text-muted-foreground">
            <span>{total} entries</span>
            <div className="flex items-center gap-1">
              <Button size="icon" variant="ghost" aria-label="Previous page" disabled={page <= 1} onClick={() => setPage(page - 1)}><ChevronLeft /></Button>
              <span>Page {page} of {pages}</span>
              <Button size="icon" variant="ghost" aria-label="Next page" disabled={page >= pages} onClick={() => setPage(page + 1)}><ChevronRight /></Button>
            </div>
          </div>
        </>
      )}
    </Card>
  );
}

function Unavailable({ error, what }: { error: unknown; what: string }) {
  if (error instanceof ApiError && (error.status === 410 || error.status === 404)) {
    return <EmptyState icon={XCircle} title={`${what} is not available`} description={error.status === 410 ? `The ${what.toLowerCase()} is missing on storage. This may indicate the snapshot was removed or the storage is not mounted. (ref ${error.correlationId ?? "n/a"})` : `No ${what.toLowerCase()} was found for this snapshot.`} />;
  }
  return <ErrorPanel error={error} />;
}

function ManifestTab({ id }: { id: string }) {
  const q = useSnapshotManifest(id);
  if (q.isPending) return <DefaultSkeleton rows={4} />;
  if (q.isError) return <Unavailable error={q.error} what="Manifest" />;
  const text = JSON.stringify(q.data.manifest, null, 2);
  const ok = q.data.signature_valid;
  return (
    <div className="space-y-2">
      <div role={ok ? "status" : "alert"} data-testid="signature-state" data-valid={String(ok)} className={cn("flex items-center gap-2 rounded-md border p-2.5", ok ? "border-success/40 bg-success-soft text-success" : "border-danger/40 bg-danger-soft text-danger")}>
        {ok ? <CheckCircle2 className="h-4 w-4" /> : <XCircle className="h-4 w-4" />}
        <span className="font-medium">{ok ? "Manifest signature valid" : "Manifest signature INVALID — the manifest may have been tampered with"}</span>
      </div>
      <Card>
        <CardHeader>
          <CardTitle>manifest.json</CardTitle>
          <CopyButton value={text} label="Copy manifest" />
        </CardHeader>
        <pre className="max-h-[32rem] overflow-auto p-3 font-mono text-[12px] leading-5">{text}</pre>
      </Card>
    </div>
  );
}

function ReportTab({ id }: { id: string }) {
  const q = useSnapshotReport(id);
  if (q.isPending) return <DefaultSkeleton rows={4} />;
  if (q.isError) return <Unavailable error={q.error} what="Report" />;
  const text = JSON.stringify(q.data, null, 2);
  return (
    <Card>
      <CardHeader>
        <CardTitle>backup-report.json</CardTitle>
        <CopyButton value={text} label="Copy report" />
      </CardHeader>
      <pre className="max-h-[32rem] overflow-auto p-3 font-mono text-[12px] leading-5">{text}</pre>
    </Card>
  );
}

function CompareTab({ snapshotId, sourceId, other, onOther }: { snapshotId: string; sourceId: string; other: string; onOther: (o: string) => void }) {
  const list = useSnapshots({ source_id: sourceId, page_size: 200 });
  const cmp = useCompare(snapshotId, other || undefined);
  const options = (list.data?.items ?? []).filter((x) => x.id !== snapshotId).map((x) => ({ value: x.id, label: `${formatDateTime(x.created_at)} · ${shortId(x.id)}` }));
  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-end gap-2">
        <div className="space-y-1">
          <span className="block text-[11px] font-medium text-muted-foreground">Compare this snapshot with</span>
          <SimpleSelect aria-label="Compare with" className="w-72" value={other || undefined} onChange={onOther} options={options} placeholder={list.isPending ? "Loading…" : options.length ? "Choose a snapshot" : "No other snapshots"} />
        </div>
      </div>
      {!other ? (
        <EmptyState title="Choose a snapshot to compare" description="Shows files added, removed or changed (by SHA-256) going from this snapshot to the selected one." />
      ) : cmp.isPending ? (
        <DefaultSkeleton rows={4} />
      ) : cmp.isError ? (
        <ErrorPanel error={cmp.error} />
      ) : (
        <div className="space-y-3">
          <div className="flex flex-wrap gap-2" data-testid="compare-counts">
            <Pill tone="success">Added {cmp.data.counts.added}</Pill>
            <Pill tone="danger">Removed {cmp.data.counts.removed}</Pill>
            <Pill tone="warning">Changed {cmp.data.counts.changed}</Pill>
            <Pill>Unchanged {cmp.data.counts.unchanged}</Pill>
          </div>
          {(["added", "removed", "changed"] as const).map((k) => (
            <Card key={k}>
              <CardHeader>
                <CardTitle>{humanize(k)} ({cmp.data.counts[k]})</CardTitle>
              </CardHeader>
              <CardContent>
                {cmp.data[k].length === 0 ? (
                  <p className="text-xs text-muted-foreground">None</p>
                ) : (
                  <ul className="max-h-60 overflow-auto font-mono text-[12px]">
                    {cmp.data[k].map((p) => (
                      <li key={p} className="break-all">{p}</li>
                    ))}
                  </ul>
                )}
                {cmp.data.counts[k] > cmp.data[k].length && <p className="mt-2 text-xs text-warning">List truncated: showing the first {cmp.data[k].length} of {cmp.data.counts[k]}.</p>}
              </CardContent>
            </Card>
          ))}
        </div>
      )}
    </div>
  );
}
