import * as React from "react";
import { ChevronDown, ChevronRight, History } from "lucide-react";
import { useAudit } from "@/api/queries";
import { Input } from "@/components/ui/input";
import { Button } from "@/components/ui/button";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { DefaultSkeleton } from "@/components/query-state";
import { ErrorPanel } from "@/components/error-panel";
import { EmptyState } from "@/components/empty-state";
import { CopyButton } from "@/components/copy-button";
import { Time } from "@/components/time";
import { useDebounced } from "@/hooks/useDebounced";

const PAGE_SIZE = 50;

export function AuditTab() {
  const [action, setAction] = React.useState("");
  const [actor, setActor] = React.useState("");
  const [page, setPage] = React.useState(1);
  const [open, setOpen] = React.useState<Set<number>>(new Set());
  const a = useDebounced(action.trim(), 300);
  const u = useDebounced(actor.trim(), 300);
  React.useEffect(() => setPage(1), [a, u]);
  const q = useAudit({ action: a, actor: u, page, page_size: PAGE_SIZE });
  const pages = q.data ? Math.max(1, Math.ceil(q.data.total / PAGE_SIZE)) : 1;
  const toggle = (id: number) => setOpen((s) => { const n = new Set(s); if (n.has(id)) n.delete(id); else n.add(id); return n; });

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap gap-2">
        <Input className="w-56" placeholder="Action prefix (e.g. source.)" aria-label="Filter by action prefix" value={action} onChange={(e) => setAction(e.target.value)} />
        <Input className="w-44" placeholder="Actor (exact)" aria-label="Filter by actor" value={actor} onChange={(e) => setActor(e.target.value)} />
      </div>
      {q.isPending ? <DefaultSkeleton /> : q.isError ? <ErrorPanel error={q.error} onRetry={() => void q.refetch()} /> : q.data.items.length === 0 ? (
        <EmptyState icon={History} title="No audit entries" description={a || u ? "No entries match the filters." : "Actions performed in Backup Center will appear here."} />
      ) : (
        <div className="rounded-lg border bg-card">
          <Table>
            <TableHeader>
              <TableRow><TableHead className="w-6" /><TableHead>Time</TableHead><TableHead>Actor</TableHead><TableHead>Action</TableHead><TableHead>Target</TableHead><TableHead>IP</TableHead><TableHead>Correlation</TableHead></TableRow>
            </TableHeader>
            <TableBody>
              {q.data.items.map((e) => {
                const isOpen = open.has(e.id);
                return (
                  <React.Fragment key={e.id}>
                    <TableRow>
                      <TableCell>
                        <button aria-label={isOpen ? "Hide details" : "Show details"} aria-expanded={isOpen} onClick={() => toggle(e.id)} className="rounded p-0.5 hover:bg-accent">
                          {isOpen ? <ChevronDown className="h-4 w-4" /> : <ChevronRight className="h-4 w-4" />}
                        </button>
                      </TableCell>
                      <TableCell><Time value={e.ts} relative={false} /></TableCell>
                      <TableCell>{e.actor}</TableCell>
                      <TableCell className="font-mono text-xs">{e.action}</TableCell>
                      <TableCell className="max-w-[14rem] truncate font-mono text-xs" title={e.target ?? ""}>{e.target ?? "—"}</TableCell>
                      <TableCell className="font-mono text-xs">{e.ip ?? "—"}</TableCell>
                      <TableCell>{e.correlation_id ? <span className="flex items-center font-mono text-xs">{e.correlation_id.slice(0, 10)}<CopyButton value={e.correlation_id} label="Copy correlation ID" /></span> : "—"}</TableCell>
                    </TableRow>
                    {isOpen && (
                      <TableRow>
                        <TableCell />
                        <TableCell colSpan={6}>
                          <pre className="max-h-48 overflow-auto rounded bg-muted p-2 font-mono text-xs">{e.detail ? JSON.stringify(e.detail, null, 2) : "No additional detail"}</pre>
                        </TableCell>
                      </TableRow>
                    )}
                  </React.Fragment>
                );
              })}
            </TableBody>
          </Table>
          <div className="flex items-center justify-between border-t px-3 py-2 text-xs text-muted-foreground">
            <span>{q.data.total} entries · page {page} of {pages}</span>
            <span className="flex gap-1">
              <Button size="sm" variant="outline" disabled={page <= 1} onClick={() => setPage(page - 1)}>Previous</Button>
              <Button size="sm" variant="outline" disabled={page >= pages} onClick={() => setPage(page + 1)}>Next</Button>
            </span>
          </div>
        </div>
      )}
    </div>
  );
}
