import { AlertTriangle } from "lucide-react";
import { useSettings } from "@/api/queries";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { QueryState } from "@/components/query-state";
import { Pill } from "@/components/status";
import { CopyButton } from "@/components/copy-button";

function Row({ k, v }: { k: string; v: React.ReactNode }) {
  return (
    <div className="flex items-center justify-between gap-3 border-b py-1.5 last:border-0">
      <dt className="text-muted-foreground">{k}</dt>
      <dd className="text-right font-medium">{v}</dd>
    </div>
  );
}

export function ApplicationTab() {
  const q = useSettings();
  return (
    <QueryState q={q}>
      {(s) => (
        <div className="space-y-3">
          <div role="note" className="flex gap-2 rounded-md border border-warning/40 bg-warning-soft p-3 text-xs">
            <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-warning" />
            <p>
              <strong>Infrastructure settings cannot be changed from the UI.</strong> <code>BACKUP_ROOT</code>, the storage mode and the published port are defined in Compose / <code>.env</code>. Edit them there and restart the containers.
            </p>
          </div>
          <div className="grid gap-3 lg:grid-cols-2">
            <Card>
              <CardHeader><CardTitle>Application</CardTitle></CardHeader>
              <CardContent>
                <dl className="text-xs">
                  <Row k="Default timezone" v={s.application.timezone} />
                  <Row k="Default schedule" v={s.application.default_schedule} />
                  <Row k="Demo mode" v={s.application.demo_mode ? <Pill tone="warning">enabled</Pill> : "off"} />
                </dl>
              </CardContent>
            </Card>
            <Card>
              <CardHeader><CardTitle>Runtime (read-only)</CardTitle></CardHeader>
              <CardContent>
                <dl className="text-xs">
                  <Row k="Max parallel jobs" v={s.runtime.max_parallel_jobs} />
                  <Row k="Retry attempts" v={s.runtime.retry_attempts} />
                  <Row k="Restore test enabled" v={s.runtime.restore_test_enabled ? "yes" : "no"} />
                  <Row k="Freshness threshold" v={`${s.runtime.freshness_hours} h`} />
                </dl>
              </CardContent>
            </Card>
          </div>
          <Card>
            <CardHeader><CardTitle>Infrastructure</CardTitle><Pill tone="warning">requires restart</Pill></CardHeader>
            <CardContent className="space-y-3">
              {s.infrastructure.map((i) => (
                <div key={i.key} className="space-y-0.5 border-b pb-2 last:border-0 last:pb-0">
                  <div className="flex flex-wrap items-center gap-2">
                    <code className="font-mono font-semibold">{i.key}</code>
                    <code className="rounded bg-muted px-1.5 py-0.5 font-mono text-xs">{i.value}</code>
                    <CopyButton value={i.value} label={`Copy ${i.key}`} />
                    {i.requires_restart && <Pill tone="warning">container restart</Pill>}
                  </div>
                  <p className="text-xs text-muted-foreground">{i.note}</p>
                </div>
              ))}
            </CardContent>
          </Card>
        </div>
      )}
    </QueryState>
  );
}
