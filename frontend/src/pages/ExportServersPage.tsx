import { Link } from "react-router-dom";
import { Plus, ShieldCheck } from "lucide-react";
import { useExportServers } from "@/api/queries";
import { useAuth } from "@/lib/auth";
import { PageHeader } from "@/components/page-header";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { EmptyState } from "@/components/empty-state";
import { QueryState } from "@/components/query-state";
import { Time } from "@/components/time";
import { EvaluationChips, reportedAge } from "@/features/export/status";
import { useDocumentTitle } from "@/hooks/useDocumentTitle";

export default function ExportServersPage() {
  useDocumentTitle("Read-only exports");
  const { can } = useAuth();
  const q = useExportServers();
  return (
    <div className="space-y-3">
      <PageHeader
        title="Read-only Backup Export"
        description="The production server generates its own backups and publishes the finished ones; Backup Center only downloads them over read-only SFTP. No command channel exists: a compromised Backup Center cannot run commands, reach Docker or change anything on the server."
        actions={can("admin") ? <Button asChild><Link to="/export/new"><Plus /> Register a server</Link></Button> : undefined}
      />
      <QueryState q={q}>
        {(d) =>
          d.items.length === 0 ? (
            <Card>
              <EmptyState icon={ShieldCheck} title="No read-only export servers" description={d.security_note} action={can("admin") ? <Button asChild><Link to="/export/new"><Plus /> Register a server</Link></Button> : undefined} />
            </Card>
          ) : (
            <div className="space-y-3">
              {d.items.map((s) => (
                <Card key={s.id} data-testid={`export-server-${s.id}`}>
                  <CardHeader className="flex-wrap">
                    <CardTitle><Link className="text-primary hover:underline" to={`/export/${s.id}`}>{s.name}</Link></CardTitle>
                    <span className="text-xs text-muted-foreground">{s.username}@{s.host}:{s.port} · SFTP only</span>
                    <span className="ml-auto text-[11px] text-muted-foreground">last SFTP connection <Time value={s.connection.last_connect_at} /> · status reported {reportedAge(s.reported.status_fetched_at ? (Date.now() - new Date(s.reported.status_fetched_at).getTime()) / 1000 : null)}</span>
                  </CardHeader>
                  <CardContent className="space-y-1.5 text-xs">
                    {!s.host_key_approved && <p className="text-warning">Host key not approved yet: finish the setup.</p>}
                    {s.sources.length === 0 && <p className="text-muted-foreground">No import sources yet. <Link className="text-primary underline" to={`/export/${s.id}/setup`}>Continue the setup</Link>.</p>}
                    <ul className="space-y-1">
                      {s.sources.map((x) => (
                        <li key={x.source_id} className="flex flex-wrap items-center gap-2">
                          <Link className="font-medium text-primary hover:underline" to={`/export/sources/${x.source_id}`}>{x.export_source_id}</Link>
                          <span className="text-muted-foreground">{x.provider}</span>
                          <EvaluationChips ev={x.evaluation} />
                          <span className="ml-auto text-muted-foreground">latest export <Time value={x.latest_export?.completed_at ?? null} /></span>
                        </li>
                      ))}
                    </ul>
                  </CardContent>
                </Card>
              ))}
              <p className="text-[11px] text-muted-foreground">{d.security_note}</p>
            </div>
          )
        }
      </QueryState>
    </div>
  );
}
