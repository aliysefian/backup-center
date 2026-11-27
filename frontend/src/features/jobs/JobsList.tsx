import * as React from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { createColumnHelper, flexRender, getCoreRowModel, useReactTable } from "@tanstack/react-table";
import { Check, ChevronLeft, ChevronRight, ListChecks, X } from "lucide-react";
import { useJobs, useSources } from "@/api/queries";
import { ALL_STATES, type Job } from "@/api/types";
import { PageHeader } from "@/components/page-header";
import { Card } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { SimpleSelect } from "@/components/ui/simple-select";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { StatusBadge } from "@/components/status";
import { CopyButton } from "@/components/copy-button";
import { EmptyState } from "@/components/empty-state";
import { ErrorPanel } from "@/components/error-panel";
import { DefaultSkeleton } from "@/components/query-state";
import { Time } from "@/components/time";
import { useDocumentTitle } from "@/hooks/useDocumentTitle";
import { formatBytes, formatDateTime, formatDuration, humanize, parseDate, shortId } from "@/lib/format";

const ALL = "all";
const KINDS = ["backup", "verify", "restore_test", "repository_check", "export", "retention", "connection_test"];
const TRIGGERS = ["manual", "scheduled", "api", "retry"];
const col = createColumnHelper<Job>();

function duration(j: Job): number | null {
  const s = parseDate(j.started_at);
  if (!s) return null;
  const e = parseDate(j.finished_at);
  return ((e ? e.getTime() : Date.now()) - s.getTime()) / 1000;
}

export default function JobsList() {
  useDocumentTitle("Backup Jobs");
  const navigate = useNavigate();
  const [sp, setSp] = useSearchParams();
  const sources = useSources();
  const get = (k: string) => sp.get(k) ?? "";
  const states = get("state") ? get("state").split(",") : [];
  const page = Math.max(1, Number(get("page")) || 1);
  const set = (patch: Record<string, string | null>) => {
    const n = new URLSearchParams(sp);
    for (const [k, v] of Object.entries(patch)) {
      if (v === null || v === "" || v === ALL) n.delete(k);
      else n.set(k, v);
    }
    if (!("page" in patch)) n.delete("page");
    setSp(n, { replace: true });
  };
  const dayStart = (d: string) => (d ? new Date(`${d}T00:00:00`).toISOString() : undefined);
  const dayEnd = (d: string) => (d ? new Date(`${d}T23:59:59.999`).toISOString() : undefined);
  const query = { source_id: get("source_id"), state: get("state"), trigger: get("trigger"), kind: get("kind"), since: dayStart(get("since")), until: dayEnd(get("until")), page, page_size: 25 };
  const q = useJobs(query);
  const names = new Map((sources.data ?? []).map((s) => [s.id, s.name]));
  const filtered = !!(get("source_id") || get("state") || get("trigger") || get("kind") || get("since") || get("until"));

  const columns = React.useMemo(
    () => [
      col.accessor("source_id", { header: "Source", cell: (c) => <span className="font-medium">{names.get(c.getValue()) ?? c.getValue()}</span> }),
      col.accessor("id", {
        header: "Job ID",
        cell: (c) => (
          <span className="inline-flex items-center gap-0.5 font-mono text-xs">
            <Link to={`/jobs/${c.getValue()}`} className="text-primary hover:underline" onClick={(e) => e.stopPropagation()}>
              {shortId(c.getValue())}
            </Link>
            <span onClick={(e) => e.stopPropagation()}>
              <CopyButton value={c.getValue()} label="Copy job ID" />
            </span>
          </span>
        ),
      }),
      col.accessor("kind", { header: "Kind", cell: (c) => <span className="text-muted-foreground">{humanize(c.getValue())}</span> }),
      col.accessor("trigger", { header: "Trigger", cell: (c) => humanize(c.getValue()) }),
      col.accessor("started_at", { header: "Start", cell: (c) => <span title={formatDateTime(c.getValue() ?? c.row.original.created_at)}><Time value={c.getValue() ?? c.row.original.created_at} /></span> }),
      col.display({ id: "duration", header: "Duration", cell: (c) => <span className="tabular-nums">{formatDuration(duration(c.row.original))}</span> }),
      col.accessor("state", { header: "Status", cell: (c) => <StatusBadge kind="job" value={c.getValue()} /> }),
      col.accessor("size_bytes", { header: "Size", cell: (c) => <span className="tabular-nums">{formatBytes(c.getValue())}</span> }),
      col.accessor("integrity_status", { header: "Integrity", cell: (c) => <StatusBadge value={c.getValue()} /> }),
      col.accessor("restore_status", { header: "Restore test", cell: (c) => <StatusBadge value={c.getValue()} /> }),
    ],
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [sources.data],
  );
  const data = React.useMemo(() => q.data?.items ?? [], [q.data]);
  const table = useReactTable({ data, columns, getCoreRowModel: getCoreRowModel(), manualPagination: true, getRowId: (r) => r.id });
  const total = q.data?.total ?? 0;
  const pages = Math.max(1, Math.ceil(total / 25));

  return (
    <div>
      <PageHeader title="Backup Jobs" description="History of backup and maintenance jobs. Connection tests are hidden unless you filter by kind." />
      <Card className="mb-3 flex flex-wrap items-end gap-2 p-2.5" role="search" aria-label="Job filters">
        <Filter label="Source">
          <SimpleSelect aria-label="Source" className="w-40" value={get("source_id") || ALL} onChange={(v) => set({ source_id: v })} options={[{ value: ALL, label: "All sources" }, ...(sources.data ?? []).map((s) => ({ value: s.id, label: s.name }))]} />
        </Filter>
        <Filter label="Status">
          <DropdownMenu>
            <DropdownMenuTrigger asChild>
              <Button variant="outline" className="w-40 justify-between font-normal" aria-label="Status filter">
                {states.length === 0 ? "All statuses" : `${states.length} selected`}
              </Button>
            </DropdownMenuTrigger>
            <DropdownMenuContent className="max-h-72 overflow-auto">
              {ALL_STATES.map((s) => (
                <DropdownMenuItem key={s} onSelect={(e) => { e.preventDefault(); const n = states.includes(s) ? states.filter((x) => x !== s) : [...states, s]; set({ state: n.join(",") }); }}>
                  <span className="w-4">{states.includes(s) && <Check className="h-3.5 w-3.5" />}</span>
                  {humanize(s)}
                </DropdownMenuItem>
              ))}
            </DropdownMenuContent>
          </DropdownMenu>
        </Filter>
        <Filter label="Trigger">
          <SimpleSelect aria-label="Trigger" className="w-32" value={get("trigger") || ALL} onChange={(v) => set({ trigger: v })} options={[{ value: ALL, label: "Any trigger" }, ...TRIGGERS.map((t) => ({ value: t, label: humanize(t) }))]} />
        </Filter>
        <Filter label="Kind">
          <SimpleSelect aria-label="Kind" className="w-36" value={get("kind") || ALL} onChange={(v) => set({ kind: v })} options={[{ value: ALL, label: "Default (no tests)" }, ...KINDS.map((t) => ({ value: t, label: humanize(t) }))]} />
        </Filter>
        <Filter label="From">
          <Input type="date" aria-label="From date" className="w-36" value={get("since")} onChange={(e) => set({ since: e.target.value })} />
        </Filter>
        <Filter label="To">
          <Input type="date" aria-label="To date" className="w-36" value={get("until")} onChange={(e) => set({ until: e.target.value })} />
        </Filter>
        {filtered && (
          <Button variant="ghost" size="sm" onClick={() => setSp(new URLSearchParams(), { replace: true })}>
            <X /> Clear
          </Button>
        )}
      </Card>

      <Card>
        {q.isPending ? (
          <div className="p-3"><DefaultSkeleton rows={8} /></div>
        ) : q.isError ? (
          <div className="p-3"><ErrorPanel error={q.error} onRetry={() => void q.refetch()} /></div>
        ) : data.length === 0 ? (
          <EmptyState icon={ListChecks} title={filtered ? "No jobs match these filters" : "No jobs yet"} description={filtered ? "Adjust or clear the filters." : "Jobs appear here after the first backup runs. Start one from the Overview page."} action={filtered ? <Button variant="outline" onClick={() => setSp(new URLSearchParams(), { replace: true })}>Clear filters</Button> : undefined} />
        ) : (
          <Table>
            <TableHeader>
              {table.getHeaderGroups().map((hg) => (
                <TableRow key={hg.id} className="hover:bg-transparent">
                  {hg.headers.map((h) => (
                    <TableHead key={h.id}>{flexRender(h.column.columnDef.header, h.getContext())}</TableHead>
                  ))}
                </TableRow>
              ))}
            </TableHeader>
            <TableBody>
              {table.getRowModel().rows.map((r) => (
                <TableRow key={r.id} className="cursor-pointer" onClick={() => navigate(`/jobs/${r.original.id}`)} data-testid="job-row">
                  {r.getVisibleCells().map((c) => (
                    <TableCell key={c.id}>{flexRender(c.column.columnDef.cell, c.getContext())}</TableCell>
                  ))}
                </TableRow>
              ))}
            </TableBody>
          </Table>
        )}
        {data.length > 0 && (
          <div className="flex items-center justify-between border-t px-3 py-2 text-xs text-muted-foreground">
            <span>{total} jobs</span>
            <div className="flex items-center gap-1">
              <Button size="icon" variant="ghost" aria-label="Previous page" disabled={page <= 1} onClick={() => set({ page: String(page - 1) })}>
                <ChevronLeft />
              </Button>
              <span>Page {page} of {pages}</span>
              <Button size="icon" variant="ghost" aria-label="Next page" disabled={page >= pages} onClick={() => set({ page: String(page + 1) })}>
                <ChevronRight />
              </Button>
            </div>
          </div>
        )}
      </Card>
    </div>
  );
}

function Filter({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="space-y-1">
      <span className="block text-[11px] font-medium text-muted-foreground">{label}</span>
      {children}
    </div>
  );
}
