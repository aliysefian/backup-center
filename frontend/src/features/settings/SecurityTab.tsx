import { useSettings } from "@/api/queries";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { QueryState } from "@/components/query-state";
import { Pill } from "@/components/status";
import { useToast } from "@/components/ui/toast";
import { ChangePasswordForm } from "@/pages/ChangePasswordPage";

export function SecurityTab() {
  const q = useSettings();
  const { toast } = useToast();
  return (
    <div className="grid gap-3 lg:grid-cols-2">
      <Card>
        <CardHeader><CardTitle>Session &amp; login (read-only)</CardTitle></CardHeader>
        <CardContent>
          <QueryState q={q}>
            {(s) => (
              <dl className="text-xs">
                {[
                  ["Session lifetime", `${s.security.session_hours} h`],
                  ["Secure cookie flag", s.security.cookie_secure ? <Pill tone="success">on</Pill> : <Pill tone="warning">off (HTTP)</Pill>],
                  ["Failed logins before lockout", String(s.security.login_max_attempts)],
                  ["Direct production restore", s.security.allow_production_restore ? "allowed by config" : "disabled"],
                ].map(([k, v], i) => (
                  <div key={i} className="flex justify-between gap-3 border-b py-1.5 last:border-0">
                    <dt className="text-muted-foreground">{k}</dt>
                    <dd className="font-medium">{v}</dd>
                  </div>
                ))}
              </dl>
            )}
          </QueryState>
          <p className="mt-2 text-[11px] text-muted-foreground">Cookies are HttpOnly and SameSite=Strict; state-changing requests carry a CSRF token. These values are set via environment variables.</p>
        </CardContent>
      </Card>
      <Card>
        <CardHeader><CardTitle>Change your password</CardTitle></CardHeader>
        <CardContent>
          <ChangePasswordForm onDone={() => toast({ variant: "success", title: "Password changed", description: "Other sessions were signed out." })} />
        </CardContent>
      </Card>
    </div>
  );
}
