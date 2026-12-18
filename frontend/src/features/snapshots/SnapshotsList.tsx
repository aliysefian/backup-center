import * as React from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { ChevronLeft, ChevronRight, GitCompare, Camera, Pin } from "lucide-react";
import { useSnapshots, useSources } from "@/api/queries";
import type { Snapshot } from "@/api/types";
import { PageHeader } from "@/components/page-header";
import { Card, CardHeader, CardTitle } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import { SimpleSelect } from "@/components/ui/simple-select";
import { Pill } from "@/components/status";
import { EmptyState } from "@/components/empty-state";
import { ErrorPanel } from "@/components/error-panel";
import { DefaultSkeleton } from "@/components/query-state";
import { useDocumentTitle } from "@/hooks/useDocumentTitle";
import { formatBytes, formatNumber, formatTime, humanize, parseDate, shortId } from "@/lib/format";
import { ConsistencyChip, VerificationClassChip } from "@/features/applications/classes";
import { VerificationChips } from "./chips";

const ALL = "all";

export function snapshotStatusTone(status: string) {
  return ["quarantined", "failed", "corrupt"].includes(status) ? "danger" : "neutral";
}

export default function SnapshotsList() {
  useDocumentTitle("Snapshots");
  const navigate = useNavigate();
  const [sp, setSp] = useSearchParams();
  const sources = useSources();
  const source = sp.get("source_id") ?? "";
  const expired = sp.get("expired") === "1";
  const page = Math.max(1, Number(sp.get("page")) || 1);
  const q = useSnapshots({ source_id: source, include_expired: expired, page, page_size: 50 });
  const [sel, setSel] = React.useState<string[]>([]);
  const names = new Map((sources.data ?? []).map((s) => [s.id, s.name]));
  const upd = (patch: Record<string, string | null>) => {
    const n = new URLSearchParams(sp);
    for (const [k, v] of Object.entries(patch)) {
      if (!v || v === ALL) n.delete(k);
      else n.set(k, v);
    }
    if (!("page" in patch)) n.delete("page");
    setSp(n, { replace: true });
    setSel([]);
  };

  const items = React.useMemo(() => q.data?.items ?? [], [q.data]);
  const groups = React.useMemo(() => {
    const bySource = new Map<string, Map<string, Snapshot[]>>();
    for (const s of items) {
      const d = parseDate(s.created_at);
      const day = d ? new Intl.DateTimeFormat(undefined, { dateStyle: "full" }).format(d) : "Unknown date";
      const m = bySource.get(s.source_id) ?? new Map<string, Snapshot[]>();
      m.set(day, [...(m.get(day) ?? []), s]);
      bySource.set(s.source_id, m);
    }
    return [...bySource.entries()];
  }, [items]);

  const selected = items.filter((s) => sel.includes(s.id));
  const canCompare = selected.length === 2 && selected[0].source_id === selected[1].source_id;
  const toggle = (s: Snapshot) => setSel((cur) => (cur.includes(s.id) ? cur.filter((x) => x !== s.id) : [...cur, s.id].slice(-2)));
  const total = q.data?.total ?? 0;
  const pages = Math.max(1, Math.ceil(total / 50));

  return (
    <div>
      <PageHeader
        title="Snapshots"
        description="Verified backup snapshots grouped by source and day."
        actions={
          <Button
            variant="outline"
            disabled={!canCompare}
            title={canCompare ? undefined : "Select two snapshots of the same source"}
            onClick={() => {
              const [a, b] = [...selected].sort((x, y) => x.created_at.localeCompare(y.created_at));
              navigate(`/snapshots/${a.id}?tab=compare&other=${b.id}`);
            }}
          >
            <GitCompare /> Compare selected ({selected.length}/2)
          </Button>
        }
      />
      <Card className="mb-3 flex flex-wrap items-end gap-3 p-2.5">
        <div className="space-y-1">
          <span className="block text-[11px] font-medium text-muted-foreground">Source</span>
          <SimpleSelect aria-label="Source" className="w-48" value={source || ALL} onChange={(v) => upd({ source_id: v })} options={[{ value: ALL, label: "All sources" }, ...(sources.data ?? []).map((s) => ({ value: s.id, label: s.name }))]} />
        </div>
        <div className="flex items-center gap-1.5 pb-1.5">
          <Switch id="expired" checked={expired} onCheckedChange={(c) => upd({ expired: c ? "1" : null })} />
          <Label htmlFor="expired">Include expired</Label>
        </div>
      </Card>

      {q.isPending ? (
        <DefaultSkeleton rows={6} />
      ) : q.isError ? (
        <ErrorPanel error={q.error} onRetry={() => void q.refetch()} />
      ) : items.length === 0 ? (
        <Card>
          <EmptyState icon={Camera} title="No snapshots" description="Snapshots are created when a backup completes and passes its verification stages." />
        </Card>
      ) : (
        <div className="space-y-4">
          {groups.map(([sid, days]) => (
            <Card key={sid}>
              <CardHeader>
                <CardTitle>{names.get(sid) ?? sid}</CardTitle>
                <span className="text-xs text-muted-foreground">{[...days.values()].reduce((n, d) => n + d.length, 0)} snapshots on this page</span>
              </CardHeader>
              {[...days.entries()].map(([day, snaps]) => (
                <div key={day}>
                  <div className="border-b bg-muted/40 px-3 py-1 text-[11px] font-semibold uppercase tracking-wide text-muted-foreground">{day}</div>
                  <ul>
                    {snaps.map((s) => (
                      <li key={s.id} className="flex flex-wrap items-center gap-x-3 gap-y-1 border-b px-3 py-2 last:border-0 hover:bg-muted/30" data-testid="snapshot-row">
                        <Checkbox checked={sel.includes(s.id)} onCheckedChange={() => toggle(s)} aria-label={`Select snapshot ${shortId(s.id)} for comparison`} />
                        <Link to={`/snapshots/${s.id}`} className="inline-flex min-w-[9rem] items-center gap-1.5 font-medium text-primary hover:underline">
                          {formatTime(s.created_at)}
                          <span className="font-mono text-xs font-normal text-muted-foreground">{shortId(s.id)}</span>
                          {s.pinned && <Pin className="h-3.5 w-3.5 text-muted-foreground" aria-label="Pinned" />}
                        </Link>
                        <span className="w-20 tabular-nums">{formatBytes(s.logical_size)}</span>
                        <span className="w-24 tabular-nums text-muted-foreground">{formatNumber(s.file_count)} files</span>
                        <Pill tone={snapshotStatusTone(s.status)}>{humanize(s.status)}</Pill>
                        <VerificationChips snapshot={s} only={["sha256", "archive", "restore"]} />
                        {s.application && <><ConsistencyChip value={s.consistency_class} /><VerificationClassChip value={s.verification_class} /></>}
                        <span className="ml-auto text-xs text-muted-foreground">{humanize(s.consistency_mode)}</span>
                      </li>
                    ))}
                  </ul>
                </div>
              ))}
            </Card>
          ))}
          <div className="flex items-center justify-between text-xs text-muted-foreground">
            <span>{total} snapshots</span>
            <div className="flex items-center gap-1">
              <Button size="icon" variant="ghost" aria-label="Previous page" disabled={page <= 1} onClick={() => upd({ page: String(page - 1) })}>
                <ChevronLeft />
              </Button>
              <span>Page {page} of {pages}</span>
              <Button size="icon" variant="ghost" aria-label="Next page" disabled={page >= pages} onClick={() => upd({ page: String(page + 1) })}>
                <ChevronRight />
              </Button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
