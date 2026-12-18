import { Link } from "react-router-dom";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Layers, Play, Plus } from "lucide-react";
import { runGroup, useGroups } from "@/api/queries";
import { useAuth } from "@/lib/auth";
import { PageHeader } from "@/components/page-header";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { EmptyState } from "@/components/empty-state";
import { ErrorPanel } from "@/components/error-panel";
import { QueryState } from "@/components/query-state";
import { Time } from "@/components/time";
import { GroupChips } from "@/features/groups/status";
import { useDocumentTitle } from "@/hooks/useDocumentTitle";

export default function GroupsPage() {
  useDocumentTitle("Backup groups");
  const { can } = useAuth();
  const qc = useQueryClient();
  const q = useGroups();
  const run = useMutation({ mutationFn: (id: string) => runGroup(id), onSuccess: () => void qc.invalidateQueries({ queryKey: ["groups"] }) });
  return (
    <div className="space-y-3">
      <PageHeader title="Backup groups" description="The recoverable components of an application (databases, media, configuration) tracked together. A group coordinates its components; it does not make them transactionally consistent with each other." actions={can("admin") ? <Button asChild><Link to="/groups/new"><Plus /> New group</Link></Button> : undefined} />
      {run.isError && <ErrorPanel error={run.error} compact />}
      <QueryState q={q}>
        {(d) =>
          d.items.length === 0 ? (
            <Card><EmptyState icon={Layers} title="No backup groups yet" description="Group the sources that make up one application (for example its PostgreSQL backup, its media files and its Compose configuration) to see whether the whole application is protected." action={can("admin") ? <Button asChild><Link to="/groups/new"><Plus /> New group</Link></Button> : undefined} /></Card>
          ) : (
            <div className="space-y-3">
              {d.items.map((g) => (
                <Card key={g.id} data-testid={`group-${g.id}`}>
                  <CardHeader className="flex-wrap">
                    <CardTitle><Link className="text-primary hover:underline" to={`/groups/${g.id}`}>{g.name}</Link></CardTitle>
                    <GroupChips g={g} />
                    <span className="ml-auto flex items-center gap-2 text-xs text-muted-foreground">Next run <Time value={g.next_run_at} />{can("operator") && <Button size="sm" disabled={run.isPending || g.execution === "RUNNING"} onClick={() => run.mutate(g.id)}><Play /> Run now</Button>}</span>
                  </CardHeader>
                  <CardContent className="space-y-1.5 text-xs">
                    <ul className="flex flex-wrap gap-1.5">
                      {g.components.map((c) => <li key={c.id} className={`rounded border px-2 py-0.5 ${c.protected ? "" : "border-danger/40 bg-danger-soft"}`}>{c.label} <span className="text-muted-foreground">({c.role}{c.required ? "" : ", optional"})</span> {c.protected ? "✓" : "✗"}</li>)}
                    </ul>
                    {g.coverage_gaps.length > 0 && <p className="text-danger">Gaps: {g.coverage_gaps.join(" · ")}</p>}
                  </CardContent>
                </Card>
              ))}
            </div>
          )
        }
      </QueryState>
    </div>
  );
}
