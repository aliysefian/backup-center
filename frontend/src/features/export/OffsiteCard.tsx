import * as React from "react";
import { Link } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/api/client";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Checkbox } from "@/components/ui/checkbox";
import { Button } from "@/components/ui/button";
import { Pill } from "@/components/status";
import { ErrorPanel } from "@/components/error-panel";
import { formatBytes } from "@/lib/format";

interface Repo { id: string; name: string; provider?: string; enabled: boolean; assignments: Record<string, string[]> }

/** New assignment map of a repository: this source added (copy every artifact) or removed, every other source untouched. */
export function withAssignment(current: Record<string, string[]>, sourceId: string, on: boolean): Record<string, string[]> {
  const rest = Object.fromEntries(Object.entries(current).filter(([k, v]) => k !== sourceId && v.length > 0));
  return on ? { ...rest, [sourceId]: ["*"] } : rest;
}

/** Copy the imported backups of one export source to an S3 repository (the same offsite replication every other source uses). */
export function OffsiteCard({ sourceId, snapshotIds, canAdmin }: { sourceId: string; snapshotIds: string[]; canAdmin: boolean }) {
  const qc = useQueryClient();
  const repos = useQuery({ queryKey: ["offsite-repos"], queryFn: () => api.get<Repo[]>("/offsite/repositories") });
  const [note, setNote] = React.useState<string | null>(null);
  const assign = useMutation({
    mutationFn: ({ repo, on }: { repo: Repo; on: boolean }) => api.patch<Repo>(`/offsite/repositories/${repo.id}`, { assignments: withAssignment(repo.assignments, sourceId, on) }),
    onSuccess: () => void qc.invalidateQueries({ queryKey: ["offsite-repos"] }),
  });
  const backfill = useMutation({
    mutationFn: async (repo: Repo) => {
      const preview = await api.post<{ count: number; logical_bytes: number }>("/offsite/backfill", { repository_id: repo.id, snapshot_ids: snapshotIds, confirm: false });
      if (!window.confirm(`Copy ${preview.count} already imported backup(s) (${formatBytes(preview.logical_bytes)}) to ${repo.name}?`)) return null;
      return api.post<{ queued: string[] }>("/offsite/backfill", { repository_id: repo.id, snapshot_ids: snapshotIds, confirm: true });
    },
    onSuccess: (r) => { if (r) setNote(`${r.queued.length} copy job(s) queued.`); },
  });
  const list = repos.data ?? [];
  return (
    <Card data-testid="offsite-card">
      <CardHeader><CardTitle>Copy to S3 (offsite)</CardTitle></CardHeader>
      <CardContent className="space-y-2 text-xs">
        <p>Every backup imported from this source is stored locally first, then copied, encrypted, to each repository ticked below, and read back and checked. A failed copy never fails the import. The copy is made by Backup Center: nothing about S3 is configured on the production server.</p>
        {list.length === 0 && <p className="text-muted-foreground">No repository yet. <Link className="text-primary underline" to="/storage/repositories">Add an S3 repository</Link> first (Storage, Repositories), then come back.</p>}
        <ul className="space-y-1">
          {list.map((r) => {
            const on = (r.assignments[sourceId] ?? []).length > 0;
            return (
              <li key={r.id} className="flex flex-wrap items-center gap-2" data-testid={`repo-${r.id}`}>
                <Checkbox aria-label={`Copy to ${r.name}`} checked={on} disabled={!canAdmin || assign.isPending} onCheckedChange={(v) => assign.mutate({ repo: r, on: v === true })} />
                <span className="font-medium">{r.name}</span>
                {!r.enabled && <Pill tone="warning">disabled</Pill>}
                {on && canAdmin && snapshotIds.length > 0 && r.enabled && <Button size="sm" variant="outline" disabled={backfill.isPending} onClick={() => backfill.mutate(r)}>Also copy the {snapshotIds.length} backup(s) already imported</Button>}
              </li>
            );
          })}
        </ul>
        {!canAdmin && <p className="text-muted-foreground">Only administrators can change this.</p>}
        {(assign.isError || backfill.isError) && <ErrorPanel error={assign.error ?? backfill.error} compact />}
        {note && <p role="status">{note}</p>}
        <p className="text-[11px] text-muted-foreground">New imports are copied automatically once the repository is ticked and enabled. Older imports are copied only if you ask. Keep the offsite key (secrets/offsite_key) somewhere independent of this host.</p>
      </CardContent>
    </Card>
  );
}
