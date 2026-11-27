import * as React from "react";
import { useForm } from "react-hook-form";
import { zodResolver } from "@hookform/resolvers/zod";
import { z } from "zod";
import { KeyRound, Plus, Users } from "lucide-react";
import { createUser, patchUser, qk, useInvalidatingMutation, useUsers } from "@/api/queries";
import type { User } from "@/api/types";
import { useAuth } from "@/lib/auth";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Switch } from "@/components/ui/switch";
import { Label } from "@/components/ui/label";
import { SimpleSelect } from "@/components/ui/simple-select";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { useToast } from "@/components/ui/toast";
import { Field } from "@/components/field";
import { ErrorPanel } from "@/components/error-panel";
import { EmptyState } from "@/components/empty-state";
import { DefaultSkeleton } from "@/components/query-state";
import { Time } from "@/components/time";
import { Pill } from "@/components/status";

export const userCreateSchema = z.object({
  username: z.string().regex(/^[A-Za-z0-9_.-]{3,64}$/, "3-64 characters: letters, digits, . _ -"),
  password: z.string().min(12, "Use at least 12 characters").max(256),
  role: z.enum(["viewer", "operator", "admin"]),
});
export type UserCreateValues = z.infer<typeof userCreateSchema>;
export const resetPasswordSchema = z.object({ password: z.string().min(12, "Use at least 12 characters").max(256) });

const ROLES = [{ value: "viewer", label: "Viewer" }, { value: "operator", label: "Operator" }, { value: "admin", label: "Admin" }];

export function CreateUserForm({ onSubmit, error, pending }: { onSubmit: (v: UserCreateValues) => void; error?: unknown; pending?: boolean }) {
  const form = useForm<UserCreateValues>({ resolver: zodResolver(userCreateSchema), defaultValues: { username: "", password: "", role: "viewer" } });
  const { errors } = form.formState;
  return (
    <form onSubmit={form.handleSubmit(onSubmit)} className="space-y-3" noValidate aria-label="Create user">
      {error != null && <ErrorPanel error={error} compact />}
      <Field label="Username" htmlFor="nu-name" error={errors.username?.message}>
        <Input id="nu-name" autoComplete="off" aria-invalid={!!errors.username} {...form.register("username")} />
      </Field>
      <Field label="Initial password" htmlFor="nu-pass" error={errors.password?.message} hint="The user must change it at first sign-in.">
        <Input id="nu-pass" type="password" autoComplete="new-password" aria-invalid={!!errors.password} {...form.register("password")} />
      </Field>
      <div className="space-y-1">
        <Label htmlFor="nu-role">Role</Label>
        <SimpleSelect id="nu-role" value={form.watch("role")} onChange={(v) => form.setValue("role", v as UserCreateValues["role"])} options={ROLES} />
      </div>
      <DialogFooter><Button type="submit" disabled={pending}>Create user</Button></DialogFooter>
    </form>
  );
}

function ResetPassword({ user, onClose }: { user: User; onClose: () => void }) {
  const { toast } = useToast();
  const m = useInvalidatingMutation((password: string) => patchUser(user.id, { password }), [qk.users]);
  const form = useForm({ resolver: zodResolver(resetPasswordSchema), defaultValues: { password: "" } });
  const { errors } = form.formState;
  return (
    <Dialog open onOpenChange={(o) => !o && onClose()}>
      <DialogContent>
        <DialogHeader><DialogTitle>Reset password: {user.username}</DialogTitle><DialogDescription>The user will be required to change it at next sign-in.</DialogDescription></DialogHeader>
        <form noValidate className="space-y-3" onSubmit={form.handleSubmit((v) => m.mutate(v.password, { onSuccess: () => { toast({ variant: "success", title: "Password reset" }); onClose(); } }))}>
          {m.isError && <ErrorPanel error={m.error} compact />}
          <Field label="New password" htmlFor="rp-pass" error={errors.password?.message}>
            <Input id="rp-pass" type="password" autoComplete="new-password" aria-invalid={!!errors.password} {...form.register("password")} />
          </Field>
          <DialogFooter><Button variant="outline" onClick={onClose}>Cancel</Button><Button type="submit" disabled={m.isPending}>Reset password</Button></DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

export function UsersTab() {
  const { user: me } = useAuth();
  const { toast } = useToast();
  const q = useUsers();
  const [creating, setCreating] = React.useState(false);
  const [resetting, setResetting] = React.useState<User | null>(null);
  const [rowError, setRowError] = React.useState<unknown>(null);
  const create = useInvalidatingMutation((v: UserCreateValues) => createUser(v), [qk.users]);
  const patch = useInvalidatingMutation((a: { id: string; body: { role?: string; active?: boolean } }) => patchUser(a.id, a.body), [qk.users]);
  const apply = (id: string, body: { role?: string; active?: boolean }) => {
    setRowError(null);
    patch.mutate({ id, body }, { onError: (e) => setRowError(e) });
  };
  return (
    <div className="space-y-3">
      <div className="flex justify-end">
        <Button onClick={() => { create.reset(); setCreating(true); }}><Plus /> New user</Button>
      </div>
      {rowError != null && <ErrorPanel error={rowError} compact />}
      {q.isPending ? <DefaultSkeleton /> : q.isError ? <ErrorPanel error={q.error} onRetry={() => void q.refetch()} /> : q.data.length === 0 ? (
        <EmptyState icon={Users} title="No users" />
      ) : (
        <div className="rounded-lg border bg-card">
          <Table>
            <TableHeader><TableRow><TableHead>Username</TableHead><TableHead>Role</TableHead><TableHead>Active</TableHead><TableHead>Last sign-in</TableHead><TableHead>Flags</TableHead><TableHead className="w-10" /></TableRow></TableHeader>
            <TableBody>
              {q.data.map((u) => {
                const self = u.id === me?.id;
                return (
                  <TableRow key={u.id}>
                    <TableCell className="font-medium">{u.username} {self && <span className="text-xs text-muted-foreground">(you)</span>}</TableCell>
                    <TableCell className="w-40">
                      <SimpleSelect aria-label={`Role for ${u.username}`} value={u.role} disabled={self} options={ROLES} onChange={(r) => apply(u.id, { role: r })} />
                    </TableCell>
                    <TableCell><Switch checked={u.active} disabled={self} aria-label={`Active: ${u.username}`} onCheckedChange={(c) => apply(u.id, { active: c })} /></TableCell>
                    <TableCell><Time value={u.last_login_at} /></TableCell>
                    <TableCell>{u.must_change_password && <Pill tone="warning">must change password</Pill>}</TableCell>
                    <TableCell><Button size="icon" variant="ghost" aria-label={`Reset password for ${u.username}`} onClick={() => setResetting(u)}><KeyRound /></Button></TableCell>
                  </TableRow>
                );
              })}
            </TableBody>
          </Table>
        </div>
      )}
      <Dialog open={creating} onOpenChange={setCreating}>
        <DialogContent>
          <DialogHeader><DialogTitle>New user</DialogTitle><DialogDescription>Viewer: read only. Operator: run and verify. Admin: configuration, exports, users.</DialogDescription></DialogHeader>
          <CreateUserForm pending={create.isPending} error={create.error} onSubmit={(v) => create.mutate(v, { onSuccess: () => { toast({ variant: "success", title: "User created", description: v.username }); setCreating(false); } })} />
        </DialogContent>
      </Dialog>
      {resetting && <ResetPassword user={resetting} onClose={() => setResetting(null)} />}
    </div>
  );
}
