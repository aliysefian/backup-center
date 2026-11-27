import { BellOff } from "lucide-react";
import { useNotifications } from "@/api/queries";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { DefaultSkeleton } from "@/components/query-state";
import { ErrorPanel } from "@/components/error-panel";
import { EmptyState } from "@/components/empty-state";
import { Pill, type Tone } from "@/components/status";
import { Time } from "@/components/time";

const sev = (s: string): Tone => (s === "critical" || s === "error" ? "danger" : s === "warning" ? "warning" : "neutral");

export function AlertsTab() {
  const q = useNotifications(true);
  if (q.isPending) return <DefaultSkeleton />;
  if (q.isError) return <ErrorPanel error={q.error} onRetry={() => void q.refetch()} />;
  const alerts = q.data.alerts;
  if (alerts.length === 0) return <EmptyState icon={BellOff} title="No alerts recorded" description="Alerts raised by failed backups, storage or integrity problems appear here." />;
  return (
    <div className="rounded-lg border bg-card">
      <Table>
        <TableHeader><TableRow><TableHead>Alert</TableHead><TableHead>Severity</TableHead><TableHead>State</TableHead><TableHead>Occurrences</TableHead><TableHead>Last sent</TableHead></TableRow></TableHeader>
        <TableBody>
          {alerts.map((a) => (
            <TableRow key={a.key}>
              <TableCell><div className="font-medium">{a.title}</div><div className="font-mono text-[11px] text-muted-foreground">{a.key}</div></TableCell>
              <TableCell><Pill tone={sev(a.severity)}>{a.severity}</Pill></TableCell>
              <TableCell><Pill tone={a.active ? "warning" : "neutral"}>{a.active ? "Active" : "Resolved"}</Pill></TableCell>
              <TableCell>{a.count}</TableCell>
              <TableCell><Time value={a.last_sent_at} /></TableCell>
            </TableRow>
          ))}
        </TableBody>
      </Table>
    </div>
  );
}
