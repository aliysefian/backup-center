import * as React from "react";
import { Navigate, useLocation, useNavigate } from "react-router-dom";
import { useForm } from "react-hook-form";
import { zodResolver } from "@hookform/resolvers/zod";
import { z } from "zod";
import { Database, Loader2 } from "lucide-react";
import { useAuth } from "@/lib/auth";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Field } from "@/components/field";
import { ErrorPanel } from "@/components/error-panel";
import { useDocumentTitle } from "@/hooks/useDocumentTitle";

export const loginSchema = z.object({
  username: z.string().trim().min(1, "Username is required").max(64),
  password: z.string().min(1, "Password is required").max(256),
});
type Values = z.infer<typeof loginSchema>;

export function LoginPage() {
  useDocumentTitle("Sign in");
  const { user, loading, login } = useAuth();
  const navigate = useNavigate();
  const loc = useLocation();
  const from = (loc.state as { from?: string } | null)?.from ?? "/";
  const [error, setError] = React.useState<unknown>(null);
  const form = useForm<Values>({ resolver: zodResolver(loginSchema), defaultValues: { username: "", password: "" } });

  if (!loading && user) return <Navigate to={user.must_change_password ? "/change-password" : from} replace />;

  const onSubmit = form.handleSubmit(async (v) => {
    setError(null);
    try {
      const u = await login(v.username, v.password);
      navigate(u.must_change_password ? "/change-password" : from, { replace: true });
    } catch (e) {
      setError(e);
      form.setValue("password", "");
    }
  });

  const { errors, isSubmitting } = form.formState;
  return (
    <div className="flex min-h-screen items-center justify-center bg-background p-4">
      <div className="w-full max-w-sm">
        <div className="mb-5 flex items-center justify-center gap-2">
          <Database className="h-6 w-6 text-primary" aria-hidden />
          <span className="text-lg font-semibold tracking-tight">Backup Center</span>
        </div>
        <form onSubmit={onSubmit} noValidate className="space-y-3 rounded-lg border bg-card p-5 shadow-sm" aria-label="Sign in">
          <h1 className="text-base">Sign in</h1>
          {error != null && <ErrorPanel error={error} compact />}
          <Field label="Username" htmlFor="username" error={errors.username?.message}>
            <Input id="username" autoComplete="username" autoFocus aria-invalid={!!errors.username} {...form.register("username")} />
          </Field>
          <Field label="Password" htmlFor="password" error={errors.password?.message}>
            <Input id="password" type="password" autoComplete="current-password" aria-invalid={!!errors.password} {...form.register("password")} />
          </Field>
          <Button type="submit" className="w-full" disabled={isSubmitting}>
            {isSubmitting && <Loader2 className="animate-spin" />} Sign in
          </Button>
        </form>
      </div>
    </div>
  );
}
