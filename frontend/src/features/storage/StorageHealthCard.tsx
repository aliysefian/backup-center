import { AlertTriangle, CheckCircle2, Info, XCircle } from "lucide-react";
import { useStorageHealth } from "@/api/queries";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { ErrorPanel } from "@/components/error-panel";
import { DefaultSkeleton } from "@/components/query-state";
import { Pill } from "@/components/status";
import { formatBytes } from "@/lib/format";

export function StorageHealthCard() {
  const q = useStorageHealth();
  return (
    <Card data-testid="storage-health">
      <CardHeader>
        <CardTitle>Storage health</CardTitle>
        {q.data && <Pill tone={q.data.ok ? "success" : "danger"}>{q.data.ok ? "all locations present" : "problem found"}</Pill>}
      </CardHeader>
      <CardContent className="space-y-3">
        {q.isPending ? <DefaultSkeleton rows={3} /> : q.isError ? <ErrorPanel error={q.error} onRetry={() => void q.refetch()} /> : (
          <>
            <ul className="space-y-1.5" aria-label="Storage warnings">
              {q.data.warnings.map((w) => {
                const Icon = w.severity === "error" ? XCircle : w.severity === "warning" ? AlertTriangle : Info;
                return <li key={w.code + w.message} className="flex items-start gap-2 text-xs"><Icon className={`mt-0.5 h-4 w-4 shrink-0 ${w.severity === "error" ? "text-danger" : w.severity === "warning" ? "text-warning" : "text-muted-foreground"}`} aria-label={w.severity} />{w.message}</li>;
              })}
              {q.data.warnings.length === 0 && <li className="flex items-center gap-2 text-xs"><CheckCircle2 className="h-4 w-4 text-success" /> No single point of failure detected.</li>}
            </ul>
            <table className="w-full text-xs">
              <thead><tr className="text-left text-muted-foreground"><th>Location</th><th>Mount point</th><th>Marker</th><th className="text-right">Free</th></tr></thead>
              <tbody>
                {q.data.locations.map((l) => (
                  <tr key={l.name} className="border-t">
                    <td className="py-1">{l.name}<div className="break-all font-mono text-[11px] text-muted-foreground">{l.path}</div></td>
                    <td className="font-mono">{l.mount_point ?? "—"}</td>
                    <td>{l.marker ? "ok" : <span className="text-danger">missing</span>}</td>
                    <td className="text-right">{l.free != null && l.total ? `${formatBytes(l.free)} / ${formatBytes(l.total)}` : "—"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </>
        )}
      </CardContent>
    </Card>
  );
}
