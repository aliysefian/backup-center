import * as React from "react";
import { Check, Loader2, Send } from "lucide-react";
import { putNotifications, qk, testNotification, useInvalidatingMutation, useNotifications } from "@/api/queries";
import type { NotificationPolicy } from "@/api/types";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Switch } from "@/components/ui/switch";
import { Label } from "@/components/ui/label";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { useToast } from "@/components/ui/toast";
import { ErrorPanel } from "@/components/error-panel";
import { QueryState } from "@/components/query-state";
import { Pill } from "@/components/status";
import { humanize } from "@/lib/format";

export interface NotifValues {
  events: Record<string, boolean>;
  dedup: string;
  quiet: { enabled: boolean; start: string; end: string; timezone: string };
  escalate: string;
  email: { enabled: boolean; host: string; port: string; starttls: boolean; username: string; from: string; to: string };
  telegram: { enabled: boolean; chat_id: string };
  webhook: { enabled: boolean; url: string };
  secrets: { email_password: string; telegram_bot_token: string; webhook_secret: string };
}

export function initialValues(p: NotificationPolicy): NotifValues {
  return {
    events: { ...p.events },
    dedup: String(p.dedup_window_minutes),
    quiet: { enabled: p.quiet_hours?.enabled ?? false, start: p.quiet_hours?.start ?? "22:00", end: p.quiet_hours?.end ?? "07:00", timezone: p.quiet_hours?.timezone ?? "" },
    escalate: String(p.escalate_after_minutes ?? 0),
    email: { enabled: p.providers.email.enabled, host: p.providers.email.host, port: String(p.providers.email.port), starttls: p.providers.email.starttls, username: p.providers.email.username, from: p.providers.email.from, to: p.providers.email.to.join(", ") },
    telegram: { enabled: p.providers.telegram.enabled, chat_id: p.providers.telegram.chat_id },
    webhook: { enabled: p.providers.webhook.enabled, url: p.providers.webhook.url },
    secrets: { email_password: "", telegram_bot_token: "", webhook_secret: "" },
  };
}

/** PUT /notifications body. Secrets are included ONLY when the user typed a value; *_file paths are never sent. */
export function buildNotificationBody(v: NotifValues): Record<string, unknown> {
  const secrets: Record<string, string> = {};
  for (const [k, val] of Object.entries(v.secrets)) if (val) secrets[k] = val;
  const body: Record<string, unknown> = {
    events: v.events,
    dedup_window_minutes: Number(v.dedup),
    quiet_hours: { enabled: v.quiet.enabled, start: v.quiet.start, end: v.quiet.end, timezone: v.quiet.timezone.trim() },
    escalate_after_minutes: Number(v.escalate),
    providers: {
      email: { enabled: v.email.enabled, host: v.email.host.trim(), port: Number(v.email.port), starttls: v.email.starttls, username: v.email.username.trim(), from: v.email.from.trim(), to: v.email.to.split(",").map((s) => s.trim()).filter(Boolean) },
      telegram: { enabled: v.telegram.enabled, chat_id: v.telegram.chat_id.trim() },
      webhook: { enabled: v.webhook.enabled, url: v.webhook.url.trim() },
    },
  };
  if (Object.keys(secrets).length) body.secrets = secrets;
  return body;
}

function Stored({ present }: { present: boolean }) {
  return present ? <Pill tone="success"><Check /> stored</Pill> : <Pill>not set</Pill>;
}

function SecretInput({ id, label, present, value, onChange }: { id: string; label: string; present: boolean; value: string; onChange: (v: string) => void }) {
  return (
    <div className="space-y-1">
      <div className="flex items-center gap-2"><Label htmlFor={id}>{label}</Label><Stored present={present} /></div>
      <Input id={id} type="password" autoComplete="new-password" placeholder={present ? "Leave empty to keep the stored value" : "Enter value"} value={value} onChange={(e) => onChange(e.target.value)} />
    </div>
  );
}

export function NotificationsForm({ policy, saving, error, onSave }: { policy: NotificationPolicy; saving?: boolean; error?: unknown; onSave: (body: Record<string, unknown>) => void }) {
  const [v, setV] = React.useState<NotifValues>(() => initialValues(policy));
  const pr = policy.providers;
  const dedupOk = /^\d+$/.test(v.dedup) && Number(v.dedup) >= 0;
  const set = <K extends keyof NotifValues>(k: K, patch: Partial<NotifValues[K]>) => setV((cur) => ({ ...cur, [k]: { ...(cur[k] as object), ...patch } }));
  const toggle = (id: string, label: string, checked: boolean, on: (c: boolean) => void) => (
    <div className="flex items-center gap-2"><Switch id={id} checked={checked} onCheckedChange={on} aria-label={label} /><Label htmlFor={id}>{label}</Label></div>
  );
  return (
    <form
      className="space-y-3"
      onSubmit={(e) => {
        e.preventDefault();
        onSave(buildNotificationBody(v));
      }}
    >
      <Card>
        <CardHeader><CardTitle>Events</CardTitle></CardHeader>
        <CardContent className="space-y-3">
          <div className="grid gap-2 sm:grid-cols-2">
            {Object.entries(policy.events_catalog).map(([ev, sev]) => (
              <div key={ev} className="flex items-center justify-between gap-2 rounded border px-2 py-1.5">
                <Label htmlFor={`ev-${ev}`}>{humanize(ev)} <span className="text-muted-foreground">({sev})</span></Label>
                <Switch id={`ev-${ev}`} checked={!!v.events[ev]} onCheckedChange={(c) => set("events", { [ev]: c })} aria-label={humanize(ev)} />
              </div>
            ))}
          </div>
          <div className="max-w-xs space-y-1">
            <Label htmlFor="dedup">Deduplication window (minutes)</Label>
            <Input id="dedup" inputMode="numeric" value={v.dedup} aria-invalid={!dedupOk} onChange={(e) => setV({ ...v, dedup: e.target.value })} />
            <p className="text-[11px] text-muted-foreground">Identical alerts within this window are sent once.</p>
          </div>
        </CardContent>
      </Card>

      <Card>
        <CardHeader><CardTitle>Quiet hours &amp; escalation</CardTitle></CardHeader>
        <CardContent className="grid gap-3 sm:grid-cols-2">
          <div className="sm:col-span-2">{toggle("qh-on", "Hold non-critical notifications during quiet hours", v.quiet.enabled, (c) => set("quiet", { enabled: c }))}</div>
          <div className="space-y-1"><Label htmlFor="qh-start">From</Label><Input id="qh-start" type="time" value={v.quiet.start} onChange={(e) => set("quiet", { start: e.target.value })} /></div>
          <div className="space-y-1"><Label htmlFor="qh-end">Until</Label><Input id="qh-end" type="time" value={v.quiet.end} onChange={(e) => set("quiet", { end: e.target.value })} /></div>
          <div className="space-y-1"><Label htmlFor="qh-tz">Timezone (IANA, empty = application timezone)</Label><Input id="qh-tz" value={v.quiet.timezone} onChange={(e) => set("quiet", { timezone: e.target.value })} /></div>
          <div className="space-y-1">
            <Label htmlFor="esc">Escalate after (minutes, 0 = off)</Label>
            <Input id="esc" inputMode="numeric" value={v.escalate} aria-invalid={!/^\d+$/.test(v.escalate)} onChange={(e) => setV({ ...v, escalate: e.target.value })} />
          </div>
          <p className="text-[11px] text-muted-foreground sm:col-span-2">Critical alerts are always sent. Held alerts stay on the dashboard and are sent when the quiet period ends. An error or critical alert that nobody acknowledges within the escalation time is sent once more, marked ESCALATED.</p>
        </CardContent>
      </Card>

      <Card>
        <CardHeader><CardTitle>Email (SMTP)</CardTitle>{toggle("em-on", "Enabled", v.email.enabled, (c) => set("email", { enabled: c }))}</CardHeader>
        <CardContent className="grid gap-3 sm:grid-cols-2">
          <div className="space-y-1"><Label htmlFor="em-host">SMTP host</Label><Input id="em-host" value={v.email.host} onChange={(e) => set("email", { host: e.target.value })} /></div>
          <div className="space-y-1"><Label htmlFor="em-port">Port</Label><Input id="em-port" inputMode="numeric" value={v.email.port} onChange={(e) => set("email", { port: e.target.value })} /></div>
          <div className="space-y-1"><Label htmlFor="em-user">Username</Label><Input id="em-user" autoComplete="off" value={v.email.username} onChange={(e) => set("email", { username: e.target.value })} /></div>
          <SecretInput id="em-pass" label="Password" present={!!pr.email.password_file} value={v.secrets.email_password} onChange={(x) => set("secrets", { email_password: x })} />
          <div className="space-y-1"><Label htmlFor="em-from">From</Label><Input id="em-from" value={v.email.from} onChange={(e) => set("email", { from: e.target.value })} /></div>
          <div className="space-y-1"><Label htmlFor="em-to">Recipients (comma separated)</Label><Input id="em-to" value={v.email.to} onChange={(e) => set("email", { to: e.target.value })} /></div>
          <div className="sm:col-span-2">{toggle("em-tls", "Use STARTTLS", v.email.starttls, (c) => set("email", { starttls: c }))}</div>
        </CardContent>
      </Card>

      <Card>
        <CardHeader><CardTitle>Telegram</CardTitle>{toggle("tg-on", "Enabled", v.telegram.enabled, (c) => set("telegram", { enabled: c }))}</CardHeader>
        <CardContent className="grid gap-3 sm:grid-cols-2">
          <SecretInput id="tg-token" label="Bot token" present={!!pr.telegram.bot_token_file} value={v.secrets.telegram_bot_token} onChange={(x) => set("secrets", { telegram_bot_token: x })} />
          <div className="space-y-1"><Label htmlFor="tg-chat">Chat ID</Label><Input id="tg-chat" value={v.telegram.chat_id} onChange={(e) => set("telegram", { chat_id: e.target.value })} /></div>
        </CardContent>
      </Card>

      <Card>
        <CardHeader><CardTitle>Webhook</CardTitle>{toggle("wh-on", "Enabled", v.webhook.enabled, (c) => set("webhook", { enabled: c }))}</CardHeader>
        <CardContent className="grid gap-3 sm:grid-cols-2">
          <div className="space-y-1"><Label htmlFor="wh-url">URL</Label><Input id="wh-url" type="url" value={v.webhook.url} onChange={(e) => set("webhook", { url: e.target.value })} /></div>
          <SecretInput id="wh-secret" label="Signing secret" present={!!pr.webhook.secret_file} value={v.secrets.webhook_secret} onChange={(x) => set("secrets", { webhook_secret: x })} />
        </CardContent>
      </Card>

      {error != null && <ErrorPanel error={error} compact />}
      <Button type="submit" disabled={!dedupOk || saving}>{saving && <Loader2 className="animate-spin" />} Save notifications</Button>
    </form>
  );
}

export function NotificationsTab() {
  const q = useNotifications();
  const { toast } = useToast();
  const save = useInvalidatingMutation((b: Record<string, unknown>) => putNotifications(b), [qk.notifications]);
  const test = useInvalidatingMutation(() => testNotification(), [qk.notifications]);
  return (
    <QueryState q={q}>
      {(d) => (
        <div className="space-y-3">
          <NotificationsForm
            // remount after save so typed secrets are cleared and stored flags refresh
            key={JSON.stringify(d.policy)}
            policy={d.policy}
            saving={save.isPending}
            error={save.error}
            onSave={(b) => save.mutate(b, { onSuccess: () => toast({ variant: "success", title: "Notification settings saved" }) })}
          />
          <Card>
            <CardHeader><CardTitle>Send a test</CardTitle></CardHeader>
            <CardContent className="space-y-2">
              <p className="text-xs text-muted-foreground">Sends a test message through all enabled providers using the <em>saved</em> settings.</p>
              <Button variant="outline" onClick={() => test.mutate(undefined)} disabled={test.isPending}><Send /> Send test notification</Button>
              {test.isError && <ErrorPanel error={test.error} compact />}
              {test.data && (
                test.data.dispatched
                  ? <p role="status" className="text-xs">Dispatched to at least one provider. Delivery is not confirmed by this check; verify the message arrived.</p>
                  : <p role="status" className="text-xs text-warning">Nothing was dispatched: no provider is enabled and configured, or delivery failed. Check provider settings and the worker logs.</p>
              )}
            </CardContent>
          </Card>
        </div>
      )}
    </QueryState>
  );
}
