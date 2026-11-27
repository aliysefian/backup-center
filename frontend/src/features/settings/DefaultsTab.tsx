import * as React from "react";
import { useSettings, putSettings, qk, useInvalidatingMutation } from "@/api/queries";
import type { AppSettings } from "@/api/types";
import { useAuth } from "@/lib/auth";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Switch } from "@/components/ui/switch";
import { Label } from "@/components/ui/label";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { useToast } from "@/components/ui/toast";
import { ErrorPanel } from "@/components/error-panel";
import { QueryState } from "@/components/query-state";

const KEYS = ["daily", "weekly", "monthly", "yearly"] as const;

/** Merge edited values into the existing defaults object so unknown keys survive the PUT. */
export function buildDefaults(existing: AppSettings["defaults"], retention: Record<string, number>, restoreTest: boolean): Record<string, unknown> {
  return {
    ...existing,
    retention: { ...(existing.retention ?? {}), ...retention },
    verification: { ...(existing.verification ?? {}), database_restore_test: restoreTest },
  };
}

function Form({ s }: { s: AppSettings }) {
  const { can } = useAuth();
  const { toast } = useToast();
  const admin = can("admin");
  const [ret, setRet] = React.useState<Record<string, string>>(() => Object.fromEntries(KEYS.map((k) => [k, String(s.defaults.retention?.[k] ?? "")])));
  const [rt, setRt] = React.useState(Boolean(s.defaults.verification?.database_restore_test ?? s.runtime.restore_test_enabled));
  const m = useInvalidatingMutation((d: Record<string, unknown>) => putSettings(d), [qk.settings]);
  const invalid = KEYS.some((k) => !/^\d+$/.test(ret[k]));
  return (
    <form
      className="space-y-3"
      onSubmit={(e) => {
        e.preventDefault();
        const r = Object.fromEntries(KEYS.map((k) => [k, Number(ret[k])]));
        m.mutate(buildDefaults(s.defaults, r, rt), { onSuccess: () => toast({ variant: "success", title: "Defaults saved" }) });
      }}
    >
      <p className="text-xs text-muted-foreground">Defaults are applied to newly created sources. Existing sources keep their own retention and verification policy.</p>
      <Card>
        <CardHeader><CardTitle>Retention (snapshots kept)</CardTitle></CardHeader>
        <CardContent className="grid grid-cols-2 gap-3 sm:grid-cols-4">
          {KEYS.map((k) => (
            <div key={k} className="space-y-1">
              <Label htmlFor={`ret-${k}`} className="capitalize">{k}</Label>
              <Input id={`ret-${k}`} inputMode="numeric" disabled={!admin} value={ret[k]} aria-invalid={!/^\d+$/.test(ret[k])} onChange={(e) => setRet({ ...ret, [k]: e.target.value })} />
            </div>
          ))}
        </CardContent>
      </Card>
      <Card>
        <CardHeader><CardTitle>Verification</CardTitle></CardHeader>
        <CardContent className="flex items-center gap-2">
          <Switch id="def-rt" checked={rt} disabled={!admin} onCheckedChange={setRt} aria-label="Database restore test by default" />
          <Label htmlFor="def-rt">Run a database restore test after each backup</Label>
        </CardContent>
      </Card>
      {m.isError && <ErrorPanel error={m.error} compact />}
      {admin ? <Button type="submit" disabled={invalid || m.isPending}>Save defaults</Button> : <p className="text-xs text-muted-foreground">Read-only: editing defaults requires the admin role.</p>}
    </form>
  );
}

export function DefaultsTab() {
  const q = useSettings();
  return <QueryState q={q}>{(s) => <Form s={s} />}</QueryState>;
}
