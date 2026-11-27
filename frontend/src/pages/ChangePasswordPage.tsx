import * as React from "react";
import { Navigate, useNavigate } from "react-router-dom";
import { useForm } from "react-hook-form";
import { zodResolver } from "@hookform/resolvers/zod";
import { z } from "zod";
import { KeyRound, Loader2 } from "lucide-react";
import { useAuth } from "@/lib/auth";
import { changePassword } from "@/api/queries";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Field } from "@/components/field";
import { ErrorPanel } from "@/components/error-panel";
import { useDocumentTitle } from "@/hooks/useDocumentTitle";

export const passwordSchema = z
  .object({
    current_password: z.string().min(1, "Current password is required"),
    new_password: z.string().min(12, "Use at least 12 characters").max(256),
    confirm: z.string(),
  })
  .refine((v) => v.new_password === v.confirm, { path: ["confirm"], message: "Passwords do not match" })
  .refine((v) => v.new_password !== v.current_password, { path: ["new_password"], message: "New password must differ from the current one" });
export type PasswordValues = z.infer<typeof passwordSchema>;

export function ChangePasswordForm({ onDone }: { onDone: () => void }) {
  const [error, setError] = React.useState<unknown>(null);
  const form = useForm<PasswordValues>({ resolver: zodResolver(passwordSchema), defaultValues: { current_password: "", new_password: "", confirm: "" } });
  const { errors, isSubmitting } = form.formState;
  const submit = form.handleSubmit(async (v) => {
    setError(null);
    try {
      await changePassword({ current_password: v.current_password, new_password: v.new_password });
      form.reset();
      onDone();
    } catch (e) {
      setError(e);
    }
  });
  return (
    <form onSubmit={submit} noValidate className="space-y-3" aria-label="Change password">
      {error != null && <ErrorPanel error={error} compact />}
      <Field label="Current password" htmlFor="cp-current" error={errors.current_password?.message}>
        <Input id="cp-current" type="password" autoComplete="current-password" aria-invalid={!!errors.current_password} {...form.register("current_password")} />
      </Field>
      <Field label="New password" htmlFor="cp-new" error={errors.new_password?.message} hint="At least 12 characters; the server also rejects weak or common passwords.">
        <Input id="cp-new" type="password" autoComplete="new-password" aria-invalid={!!errors.new_password} {...form.register("new_password")} />
      </Field>
      <Field label="Confirm new password" htmlFor="cp-confirm" error={errors.confirm?.message}>
        <Input id="cp-confirm" type="password" autoComplete="new-password" aria-invalid={!!errors.confirm} {...form.register("confirm")} />
      </Field>
      <Button type="submit" disabled={isSubmitting}>
        {isSubmitting && <Loader2 className="animate-spin" />} Change password
      </Button>
    </form>
  );
}

export function ChangePasswordPage() {
  useDocumentTitle("Change password");
  const { user, loading, refresh, logout } = useAuth();
  const navigate = useNavigate();
  if (loading) return null;
  if (!user) return <Navigate to="/login" replace />;
  return (
    <div className="flex min-h-screen items-center justify-center bg-background p-4">
      <div className="w-full max-w-sm space-y-3 rounded-lg border bg-card p-5 shadow-sm">
        <div className="flex items-center gap-2">
          <KeyRound className="h-4 w-4 text-primary" aria-hidden />
          <h1 className="text-base">Change your password</h1>
        </div>
        {user.must_change_password && <p className="text-xs text-muted-foreground">You must set a new password before you can use Backup Center.</p>}
        <ChangePasswordForm
          onDone={async () => {
            await refresh();
            navigate("/", { replace: true });
          }}
        />
        <Button
          variant="link"
          size="sm"
          className="px-0"
          onClick={async () => {
            await logout();
            navigate("/login");
          }}
        >
          Sign out
        </Button>
      </div>
    </div>
  );
}
