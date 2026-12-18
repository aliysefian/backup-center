import * as React from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { patchServer } from "@/api/queries";
import type { InfraServer, ServerPolicy } from "@/api/types";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Checkbox } from "@/components/ui/checkbox";
import { Field } from "@/components/field";
import { ErrorPanel } from "@/components/error-panel";

type NumKey = Exclude<keyof ServerPolicy, "window_start" | "window_end" | "window_timezone" | "defer_on_high_load">;
type Draft = Record<NumKey, string> & { window_start: string; window_end: string; window_timezone: string; defer_on_high_load: boolean };
const KEYS: { key: NumKey; label: string; hint: string; step?: string }[] = [
  { key: "max_concurrent_backups", label: "Max concurrent backups", hint: "Running backup jobs against this server. Empty = no limit (the global limit still applies)." },
  { key: "max_concurrent_database_backups", label: "Max concurrent database backups", hint: "PostgreSQL backups at the same time." },
  { key: "max_concurrent_transfers", label: "Max concurrent transfers", hint: "Best effort: waits for a free slot before transferring." },
  { key: "max_per_instance", label: "Max dumps per PostgreSQL instance", hint: "Default 1: databases of one instance are dumped one after another." },
  { key: "min_free_disk_percent", label: "Minimum free disk (%)", hint: "Free space on the server's staging filesystem; below it the backup is deferred.", step: "any" },
  { key: "max_transfer_bandwidth_mbps", label: "Transfer bandwidth limit (Mbit/s)", hint: "Applied to rsync transfers. Empty = unlimited.", step: "any" },
  { key: "load_threshold", label: "Load threshold (1-min load per CPU)", hint: "Used when 'defer on high load' is on.", step: "any" },
  { key: "max_deferral_minutes", label: "Maximum deferral (minutes)", hint: "After this a deferred backup runs anyway: it is never starved." },
  { key: "jitter_seconds", label: "Start jitter (seconds)", hint: "Random delay added to scheduled starts on this server." },
  { key: "priority", label: "Priority (-10..10)", hint: "Higher runs first when several jobs wait." },
];

export function toDraft(p: ServerPolicy): Draft {
  const d = {} as Draft;
  for (const k of KEYS) d[k.key] = p[k.key] == null ? "" : String(p[k.key]);
  d.window_start = p.window_start ?? "";
  d.window_end = p.window_end ?? "";
  d.window_timezone = p.window_timezone ?? "";
  d.defer_on_high_load = !!p.defer_on_high_load;
  return d;
}

export function toPolicy(d: Draft): ServerPolicy {
  const out: Record<string, unknown> = {};
  for (const k of KEYS) if (d[k.key].trim() !== "") out[k.key] = Number(d[k.key]);
  if (d.window_start && d.window_end) Object.assign(out, { window_start: d.window_start, window_end: d.window_end, ...(d.window_timezone ? { window_timezone: d.window_timezone } : {}) });
  if (d.defer_on_high_load) out.defer_on_high_load = true;
  return out as ServerPolicy;
}

export function PolicyDialog({ server, open, onOpenChange }: { server: InfraServer; open: boolean; onOpenChange: (o: boolean) => void }) {
  const qc = useQueryClient();
  const [d, setD] = React.useState<Draft>(() => toDraft(server.policy));
  React.useEffect(() => { if (open) setD(toDraft(server.policy)); }, [open, server.policy]);
  const save = useMutation({
    mutationFn: () => patchServer(server.id, { policy: toPolicy(d) }),
    onSuccess: () => { void qc.invalidateQueries({ queryKey: ["infra-servers"] }); onOpenChange(false); },
  });
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-h-[90vh] overflow-y-auto sm:max-w-2xl">
        <DialogHeader>
          <DialogTitle>Backup policy: {server.name}</DialogTitle>
          <DialogDescription>
            Limits how hard Backup Center works on this server. Nothing is changed on the server itself. Empty fields mean "no limit". A backup is deferred (not failed, no retry used) while a condition is not met, never longer than the maximum deferral.
          </DialogDescription>
        </DialogHeader>
        <div className="grid gap-3 sm:grid-cols-2">
          {KEYS.map((k) => (
            <Field key={k.key} label={k.label} htmlFor={`pol-${k.key}`} hint={k.hint}>
              <Input id={`pol-${k.key}`} type="number" step={k.step ?? "1"} value={d[k.key]} onChange={(e) => setD({ ...d, [k.key]: e.target.value })} />
            </Field>
          ))}
          <div className="flex items-start gap-2 sm:col-span-2">
            <Checkbox id="pol-defer" checked={d.defer_on_high_load} onCheckedChange={(c) => setD({ ...d, defer_on_high_load: c === true })} className="mt-0.5" />
            <label htmlFor="pol-defer" className="text-xs">Defer scheduled backups while the server is loaded<span className="block text-[11px] text-muted-foreground">Needs a load threshold. Manual runs are never deferred.</span></label>
          </div>
          <Field label="Backup window start" htmlFor="pol-ws" hint="Scheduled backups only start inside the window (manual runs are exempt).">
            <Input id="pol-ws" type="time" value={d.window_start} onChange={(e) => setD({ ...d, window_start: e.target.value })} />
          </Field>
          <Field label="Backup window end" htmlFor="pol-we">
            <Input id="pol-we" type="time" value={d.window_end} onChange={(e) => setD({ ...d, window_end: e.target.value })} />
          </Field>
          <Field label="Window timezone" htmlFor="pol-wz" hint="IANA name, e.g. Asia/Tehran. Empty = the application timezone.">
            <Input id="pol-wz" value={d.window_timezone} onChange={(e) => setD({ ...d, window_timezone: e.target.value })} />
          </Field>
        </div>
        {save.isError && <ErrorPanel error={save.error} compact />}
        <DialogFooter>
          <Button variant="outline" onClick={() => onOpenChange(false)}>Cancel</Button>
          <Button disabled={save.isPending} onClick={() => save.mutate()}>Save policy</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
