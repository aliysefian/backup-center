import * as React from "react";
import { useForm } from "react-hook-form";
import { zodResolver } from "@hookform/resolvers/zod";
import { z } from "zod";
import { CalendarClock, Pencil } from "lucide-react";
import { putSchedule, qk, useInvalidatingMutation, useSchedules } from "@/api/queries";
import type { ScheduleRow } from "@/api/types";
import { useAuth } from "@/lib/auth";
import { formatDateTime } from "@/lib/format";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Switch } from "@/components/ui/switch";
import { Label } from "@/components/ui/label";
import { SimpleSelect } from "@/components/ui/simple-select";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { useToast } from "@/components/ui/toast";
import { Field } from "@/components/field";
import { ScheduleTimes } from "@/components/schedule-times";
import { ErrorPanel } from "@/components/error-panel";
import { EmptyState } from "@/components/empty-state";
import { DefaultSkeleton } from "@/components/query-state";
import { Pill } from "@/components/status";

export function validTimezone(tz: string): boolean {
  try {
    new Intl.DateTimeFormat(undefined, { timeZone: tz });
    return true;
  } catch {
    return false;
  }
}

export const scheduleSchema = z.object({
  enabled: z.boolean(),
  times: z.array(z.string().regex(/^([01]\d|2[0-3]):[0-5]\d$/, "Use HH:MM (24h)")).min(1, "Add at least one time").max(24, "At most 24 times per day")
    .refine((t) => new Set(t).size === t.length, "Duplicate time"),
  timezone: z.string().min(1, "Timezone is required").refine(validTimezone, "Unknown timezone (use an IANA name such as Europe/Berlin)"),
  misfire_policy: z.enum(["run_once", "skip"]),
});
type Values = z.infer<typeof scheduleSchema>;

function tzList(): string[] {
  const f = (Intl as unknown as { supportedValuesOf?: (k: string) => string[] }).supportedValuesOf;
  return f ? f("timeZone") : [];
}

function EditDialog({ row, onClose }: { row: ScheduleRow; onClose: () => void }) {
  const { toast } = useToast();
  const m = useInvalidatingMutation((v: Values) => putSchedule(row.source_id, v), [qk.schedules, qk.sources, qk.dashboard]);
  const form = useForm<Values>({ resolver: zodResolver(scheduleSchema), defaultValues: { ...row.schedule } });
  const { errors } = form.formState;
  const zones = React.useMemo(tzList, []);
  const submit = form.handleSubmit((v) =>
    m.mutate(v, {
      onSuccess: () => { toast({ variant: "success", title: "Schedule saved", description: row.name }); onClose(); },
    }),
  );
  return (
    <Dialog open onOpenChange={(o) => !o && onClose()}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Edit schedule: {row.name}</DialogTitle>
          <DialogDescription>Times are interpreted in the selected timezone.</DialogDescription>
        </DialogHeader>
        <form onSubmit={submit} className="space-y-3" noValidate>
          {m.isError && <ErrorPanel error={m.error} compact />}
          <div className="flex items-center gap-2">
            <Switch id="sch-enabled" checked={form.watch("enabled")} onCheckedChange={(c) => form.setValue("enabled", c)} aria-label="Schedule enabled" />
            <Label htmlFor="sch-enabled">Scheduled backups enabled</Label>
          </div>
          <Field label="Times (HH:MM)" htmlFor="sch-time-0" error={errors.times?.message ?? errors.times?.find?.((e) => e)?.message}>
            <ScheduleTimes value={form.watch("times")} onChange={(t) => form.setValue("times", t, { shouldDirty: true, shouldValidate: form.formState.isSubmitted })} />
          </Field>
          <Field label="Timezone" htmlFor="sch-tz" error={errors.timezone?.message}>
            <Input id="sch-tz" list="tz-list" aria-invalid={!!errors.timezone} {...form.register("timezone")} />
            <datalist id="tz-list">{zones.map((z) => <option key={z} value={z} />)}</datalist>
          </Field>
          <div className="space-y-1">
            <Label htmlFor="sch-misfire">Missed run policy</Label>
            <SimpleSelect id="sch-misfire" value={form.watch("misfire_policy")} onChange={(v) => form.setValue("misfire_policy", v as Values["misfire_policy"])}
              options={[{ value: "run_once", label: "Run once when back online" }, { value: "skip", label: "Skip missed runs" }]} />
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={onClose}>Cancel</Button>
            <Button type="submit" disabled={m.isPending}>Save schedule</Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

export function SchedulesTab() {
  const { can } = useAuth();
  const q = useSchedules();
  const [editing, setEditing] = React.useState<ScheduleRow | null>(null);
  if (q.isPending) return <DefaultSkeleton />;
  if (q.isError) return <ErrorPanel error={q.error} onRetry={() => void q.refetch()} />;
  if (q.data.length === 0) return <EmptyState icon={CalendarClock} title="No sources scheduled" description="Create a source first; each source has its own schedule." />;
  return (
    <div className="space-y-2">
      {!can("admin") && <p className="text-xs text-muted-foreground">Read-only: editing schedules requires the admin role.</p>}
      <div className="rounded-lg border bg-card">
        <Table>
          <TableHeader>
            <TableRow><TableHead>Source</TableHead><TableHead>State</TableHead><TableHead>Times</TableHead><TableHead>Timezone</TableHead><TableHead>Next run</TableHead><TableHead>Missed runs</TableHead><TableHead className="w-10" /></TableRow>
          </TableHeader>
          <TableBody>
            {q.data.map((r) => (
              <TableRow key={r.source_id}>
                <TableCell className="font-medium">{r.name}</TableCell>
                <TableCell>{r.enabled ? <Pill tone="info">Scheduled</Pill> : <Pill>Disabled</Pill>}</TableCell>
                <TableCell className="font-mono">{r.schedule.times.join(", ")}</TableCell>
                <TableCell>{r.schedule.timezone}</TableCell>
                <TableCell>
                  {r.next_run_at && r.enabled ? (
                    <div>
                      <div>{formatDateTime(r.next_run_at)} <span className="text-[11px] text-muted-foreground">(your time)</span></div>
                      <div className="text-[11px] text-muted-foreground">{formatDateTime(r.next_run_at, r.schedule.timezone)} {r.schedule.timezone}</div>
                    </div>
                  ) : "—"}
                </TableCell>
                <TableCell>{r.schedule.misfire_policy === "run_once" ? "Run once" : "Skip"}</TableCell>
                <TableCell>
                  {can("admin") && <Button size="icon" variant="ghost" aria-label={`Edit schedule for ${r.name}`} onClick={() => setEditing(r)}><Pencil /></Button>}
                </TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      </div>
      {editing && <EditDialog row={editing} onClose={() => setEditing(null)} />}
    </div>
  );
}
