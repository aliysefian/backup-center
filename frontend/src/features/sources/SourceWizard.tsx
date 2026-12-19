import * as React from "react";
import { useNavigate } from "react-router-dom";
import { useFieldArray, useForm, type FieldPath, type Resolver } from "react-hook-form";
import { zodResolver } from "@hookform/resolvers/zod";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Check, ChevronLeft, ChevronRight, Loader2, Plus, Save, ShieldCheck, Trash2 } from "lucide-react";
import { createSource, updateSource } from "@/api/queries";
import { fieldErrors } from "@/api/client";
import type { Source } from "@/api/types";
import { Button } from "@/components/ui/button";
import { Input, Textarea } from "@/components/ui/input";
import { Checkbox } from "@/components/ui/checkbox";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { useToast } from "@/components/ui/toast";
import { Field } from "@/components/field";
import { ScheduleTimes } from "@/components/schedule-times";
import { ErrorPanel } from "@/components/error-panel";
import { Pill } from "@/components/status";
import { cn } from "@/lib/utils";
import { HostKeyDiscovery } from "./HostKeyDiscovery";
import { StandardSshWarning } from "@/features/export/StandardSshWarning";
import { ConnectionTest } from "./ConnectionTest";
import { STEPS, backendPathToField, buildSourceIn, defaultValues, fromSource, listTimezones, makeSourceSchema, newDatabase, newDirectory, stepOfField, type SourceFormValues } from "./schema";

type P = FieldPath<SourceFormValues>;

const NativeSelect = React.forwardRef<HTMLSelectElement, React.SelectHTMLAttributes<HTMLSelectElement>>(({ className, ...p }, ref) => (
  <select ref={ref} className={cn("h-8 w-full rounded-md border border-input bg-card px-2 text-[13px] shadow-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring", className)} {...p} />
));
NativeSelect.displayName = "NativeSelect";

function Check1({ id, label, checked, onChange, hint }: { id: string; label: string; checked: boolean; onChange: (v: boolean) => void; hint?: string }) {
  return (
    <div className="flex items-start gap-2">
      <Checkbox id={id} checked={checked} onCheckedChange={(c) => onChange(c === true)} className="mt-0.5" />
      <label htmlFor={id} className="text-xs">
        {label}
        {hint && <span className="block text-[11px] text-muted-foreground">{hint}</span>}
      </label>
    </div>
  );
}

function Stored({ present }: { present?: boolean }) {
  return present ? <Pill tone="success" className="ml-1">stored ✓</Pill> : <Pill className="ml-1">not set</Pill>;
}

export function SourceWizard({ source }: { source?: Source }) {
  const isEdit = !!source;
  const navigate = useNavigate();
  const qc = useQueryClient();
  const { toast } = useToast();
  const [step, setStep] = React.useState(0);
  const [savedId, setSavedId] = React.useState<string | undefined>(source?.id);
  const [secrets, setSecrets] = React.useState<Source["secrets"]>(source?.secrets ?? {});
  const [testOk, setTestOk] = React.useState<boolean | null>(null);
  const [saveError, setSaveError] = React.useState<unknown>(null);
  const editingRef = React.useRef(isEdit);

  const resolver = React.useCallback<Resolver<SourceFormValues>>((v, c, o) => zodResolver(makeSourceSchema(editingRef.current))(v, c, o) as ReturnType<Resolver<SourceFormValues>>, []);
  const form = useForm<SourceFormValues>({ resolver, defaultValues: source ? fromSource(source) : defaultValues, mode: "onTouched" });
  const { register, control, watch, setValue, formState } = form;
  const dbs = useFieldArray({ control, name: "pg.databases" });
  const dirs = useFieldArray({ control, name: "directories" });
  const errors = formState.errors;
  const err = (p: string): string | undefined => {
    const e = p.split(".").reduce<unknown>((o, k) => (o && typeof o === "object" ? (o as Record<string, unknown>)[k] : undefined), errors);
    return e && typeof e === "object" && "message" in e ? String((e as { message: unknown }).message) : undefined;
  };
  const num = (p: P) => register(p, { valueAsNumber: true });

  const pgEnabled = watch("pgEnabled");
  const pgMode = watch("pg.mode");
  const cmode = watch("consistency.mode");
  const sshHost = watch("ssh.host");
  const sshPort = watch("ssh.port");
  const saveDisabled = watch("saveDisabled");
  const timezones = React.useMemo(listTimezones, []);

  React.useEffect(() => {
    if (!formState.isDirty || savedId) return;
    const h = (e: BeforeUnloadEvent) => e.preventDefault();
    window.addEventListener("beforeunload", h);
    return () => window.removeEventListener("beforeunload", h);
  }, [formState.isDirty, savedId]);

  const validateStep = (i: number) => form.trigger(STEPS[i].fields as unknown as P[]);
  const next = async () => {
    if (await validateStep(step)) setStep((s) => Math.min(s + 1, STEPS.length - 1));
  };
  const goTo = async (i: number) => {
    if (i <= step) return setStep(i);
    for (let j = step; j < i; j++) {
      if (!(await validateStep(j))) return setStep(j);
    }
    setStep(i);
  };

  const save = useMutation({
    mutationFn: async (enabledOverride?: boolean) => {
      const v = form.getValues();
      const body = buildSourceIn(v, { enabled: enabledOverride ?? !v.saveDisabled });
      return editingRef.current ? updateSource(v.id, body) : createSource(body);
    },
    onSuccess: (s) => {
      setSaveError(null);
      setSavedId(s.id);
      setSecrets(s.secrets);
      editingRef.current = true;
      form.reset({ ...form.getValues(), private_key: "", known_hosts: "", postgres_password: "", saveDisabled: !s.enabled });
      void qc.invalidateQueries({ queryKey: ["sources"] });
      void qc.invalidateQueries({ queryKey: ["dashboard"] });
      toast({ variant: "success", title: `Source ${s.name} saved`, description: s.enabled ? "Enabled." : "Saved as disabled; test the connection, then enable it." });
    },
    onError: (e) => {
      setSaveError(e);
      const fe = fieldErrors(e);
      let first = Infinity;
      for (const [k, msg] of Object.entries(fe)) {
        const name = backendPathToField(k);
        if (!name) continue;
        form.setError(name as P, { type: "server", message: msg });
        first = Math.min(first, stepOfField(name));
      }
      if (Number.isFinite(first)) setStep(first);
    },
  });

  const onSave = async (enabled?: boolean) => {
    const ok = await form.trigger();
    if (!ok) {
      const bad = Object.keys(form.formState.errors)[0];
      setStep(stepOfField(bad ?? "id"));
      return;
    }
    save.mutate(enabled);
  };

  const preview = React.useMemo(() => {
    if (step !== STEPS.length - 1) return null;
    const v = form.getValues();
    const b = buildSourceIn(v, { enabled: !v.saveDisabled });
    return { config: b.config, secrets: { private_key: b.private_key ? "will be uploaded (write-only)" : undefined, known_hosts: b.known_hosts ? "will be uploaded" : undefined, postgres_password: b.postgres_password ? "will be uploaded (write-only)" : undefined } };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [step, savedId, formState.isDirty]);

  const rootErr = err("directories");

  return (
    <form onSubmit={(e) => e.preventDefault()} noValidate className="space-y-3" aria-label={isEdit ? "Edit source" : "Add source"}>
      <nav aria-label="Wizard steps">
        <ol className="flex flex-wrap gap-1">
          {STEPS.map((s, i) => (
            <li key={s.key}>
              <button
                type="button"
                onClick={() => void goTo(i)}
                aria-current={i === step ? "step" : undefined}
                className={cn("flex items-center gap-1.5 rounded-md border px-2.5 py-1 text-xs font-medium focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring", i === step ? "border-primary bg-primary/10 text-foreground" : "bg-card text-muted-foreground hover:bg-accent")}
              >
                <span className={cn("flex h-4 w-4 items-center justify-center rounded-full text-[10px]", i < step ? "bg-primary text-primary-foreground" : "bg-muted")}>{i < step ? <Check className="h-3 w-3" /> : i + 1}</span>
                {s.label}
              </button>
            </li>
          ))}
        </ol>
      </nav>

      <Card>
        <CardHeader>
          <CardTitle>{STEPS[step].label}</CardTitle>
          <span className="text-[11px] text-muted-foreground">Step {step + 1} of {STEPS.length}</span>
        </CardHeader>
        <CardContent className="space-y-3">
          {step === 0 && (
            <>
              <div className="grid gap-3 sm:grid-cols-2">
                <Field label="Source ID" htmlFor="id" required error={err("id")} hint="Permanent identifier, e.g. production-01">
                  <Input id="id" disabled={!!savedId} aria-invalid={!!err("id")} {...register("id")} />
                </Field>
                <Field label="Display name" htmlFor="name" required error={err("name")}>
                  <Input id="name" aria-invalid={!!err("name")} {...register("name")} />
                </Field>
                <div className="sm:col-span-2"><StandardSshWarning compact /></div>
                <Field label="SSH host" htmlFor="ssh-host" required error={err("ssh.host")}>
                  <Input id="ssh-host" placeholder="203.0.113.10 or server.example.com" aria-invalid={!!err("ssh.host")} {...register("ssh.host")} />
                </Field>
                <div className="grid grid-cols-2 gap-3">
                  <Field label="SSH port" htmlFor="ssh-port" required error={err("ssh.port")}>
                    <Input id="ssh-port" type="number" aria-invalid={!!err("ssh.port")} {...num("ssh.port")} />
                  </Field>
                  <Field label="Connect timeout (s)" htmlFor="ssh-timeout" error={err("ssh.connect_timeout")}>
                    <Input id="ssh-timeout" type="number" {...num("ssh.connect_timeout")} />
                  </Field>
                </div>
                <Field label="SSH username" htmlFor="ssh-user" required error={err("ssh.username")}>
                  <Input id="ssh-user" autoComplete="off" aria-invalid={!!err("ssh.username")} {...register("ssh.username")} />
                </Field>
                <Field label="Remote temp directory" htmlFor="ssh-tmp" error={err("ssh.remote_tmp_dir")} hint="Per-job staging directories are created below this path on the server.">
                  <Input id="ssh-tmp" className="font-mono" {...register("ssh.remote_tmp_dir")} />
                </Field>
              </div>
              <Field
                label={<>SSH private key {isEdit || savedId ? <Stored present={secrets.private_key_present} /> : null}</>}
                htmlFor="private_key"
                required={!isEdit}
                error={err("private_key")}
                hint={isEdit || savedId ? "Leave empty to keep the stored key. Paste a new key only to replace it. Keys are write-only and never shown." : "Paste an OpenSSH/PEM private key of a read-only backup user. It is stored write-only."}
              >
                <Textarea id="private_key" spellCheck={false} autoComplete="off" className="font-mono text-xs" rows={4} placeholder={isEdit ? "•••••• (stored, hidden)" : "-----BEGIN OPENSSH PRIVATE KEY-----"} aria-invalid={!!err("private_key")} {...register("private_key")} />
              </Field>
              <Field
                label={<>Trusted host key (known_hosts) {isEdit || savedId ? <Stored present={secrets.known_hosts_present} /> : null}</>}
                htmlFor="known_hosts"
                required={!isEdit}
                error={err("known_hosts")}
                hint="Strict host key checking is always on. Discover the key below and confirm its fingerprint, or paste known_hosts lines."
              >
                <Textarea id="known_hosts" spellCheck={false} className="font-mono text-xs" rows={3} placeholder={isEdit ? "Leave empty to keep the stored host key" : "host ssh-ed25519 AAAA…"} aria-invalid={!!err("known_hosts")} {...register("known_hosts")} />
              </Field>
              <HostKeyDiscovery host={sshHost} port={sshPort} onUse={(line) => setValue("known_hosts", line, { shouldDirty: true, shouldValidate: true })} />
            </>
          )}

          {step === 1 && (
            <>
              <Check1 id="pgEnabled" label="Back up PostgreSQL databases from this server" checked={pgEnabled} onChange={(c) => { setValue("pgEnabled", c, { shouldDirty: true }); if (!c) dbs.replace([]); }} />
              {pgEnabled && (
                <>
                  <div className="grid gap-3 sm:grid-cols-3">
                    <Field label="Connection mode" htmlFor="pg-mode" hint={pgMode === "host" ? "pg_dump runs on the server against a local/host PostgreSQL." : pgMode === "docker" ? "Runs docker exec in the named container." : "Connects through an SSH tunnel."}>
                      <NativeSelect id="pg-mode" {...register("pg.mode")}>
                        <option value="host">host</option>
                        <option value="docker">docker</option>
                        <option value="tunnel">tunnel</option>
                      </NativeSelect>
                    </Field>
                    <Field label="PostgreSQL host" htmlFor="pg-host" error={err("pg.host")}>
                      <Input id="pg-host" {...register("pg.host")} />
                    </Field>
                    <Field label="Port" htmlFor="pg-port" error={err("pg.port")}>
                      <Input id="pg-port" type="number" {...num("pg.port")} />
                    </Field>
                    <Field label="PostgreSQL username" htmlFor="pg-user" required error={err("pg.username")}>
                      <Input id="pg-user" autoComplete="off" aria-invalid={!!err("pg.username")} {...register("pg.username")} />
                    </Field>
                    {pgMode === "docker" && (
                      <Field label="Docker container" htmlFor="pg-container" required error={err("pg.docker_container")}>
                        <Input id="pg-container" aria-invalid={!!err("pg.docker_container")} {...register("pg.docker_container")} />
                      </Field>
                    )}
                    <Field label="Compression (0-9)" htmlFor="pg-comp" error={err("pg.compression")}>
                      <Input id="pg-comp" type="number" {...num("pg.compression")} />
                    </Field>
                    <Field label={<>PostgreSQL password {isEdit || savedId ? <Stored present={secrets.postgres_password_present} /> : null}</>} htmlFor="pg-pass" hint={isEdit || savedId ? "Leave empty to keep the stored password." : "Write-only. Leave empty if the user authenticates without a password."}>
                      <Input id="pg-pass" type="password" autoComplete="new-password" placeholder={isEdit ? "•••••• (stored, hidden)" : ""} {...register("postgres_password")} />
                    </Field>
                  </div>
                  <Check1 id="pg-globals" label="Include global objects (roles, tablespaces)" checked={watch("pg.backup_globals")} onChange={(c) => setValue("pg.backup_globals", c, { shouldDirty: true })} />
                  <div className="space-y-2">
                    <div className="flex items-center justify-between">
                      <h2>Databases</h2>
                      <Button size="sm" variant="outline" onClick={() => dbs.append(newDatabase())}>
                        <Plus /> Add database
                      </Button>
                    </div>
                    {dbs.fields.length === 0 && <p className="text-xs text-muted-foreground">No databases yet. Add at least one database (or use directories only).</p>}
                    {dbs.fields.map((f, i) => (
                      <div key={f.id} className="space-y-2 rounded-md border p-2.5" data-testid="db-row">
                        <div className="flex flex-wrap items-end gap-3">
                          <Field className="min-w-[10rem] flex-1" label="Database name" htmlFor={`db-${i}`} required error={err(`pg.databases.${i}.name`)}>
                            <Input id={`db-${i}`} aria-invalid={!!err(`pg.databases.${i}.name`)} {...register(`pg.databases.${i}.name`)} />
                          </Field>
                          <Check1 id={`db-en-${i}`} label="Enabled" checked={watch(`pg.databases.${i}.enabled`)} onChange={(c) => setValue(`pg.databases.${i}.enabled`, c, { shouldDirty: true })} />
                          <Check1 id={`db-req-${i}`} label="Required" checked={watch(`pg.databases.${i}.required`)} onChange={(c) => setValue(`pg.databases.${i}.required`, c, { shouldDirty: true })} hint="Failure fails the job" />
                          <Button variant="ghost" size="icon" aria-label={`Remove database ${i + 1}`} onClick={() => dbs.remove(i)}>
                            <Trash2 />
                          </Button>
                        </div>
                        <Field label="Required tables (one per line, schema.table)" htmlFor={`db-tab-${i}`} hint="Checked after the restore test (application-level verification).">
                          <Textarea id={`db-tab-${i}`} rows={2} className="font-mono text-xs" {...register(`pg.databases.${i}.required_tables`)} />
                        </Field>
                      </div>
                    ))}
                  </div>
                </>
              )}
              {!pgEnabled && <p className="text-xs text-muted-foreground">PostgreSQL backup is off. This source will only back up directories.</p>}
            </>
          )}

          {step === 2 && (
            <div className="space-y-2">
              <div className="flex items-center justify-between">
                <p className="text-xs text-muted-foreground">Remote directories are copied read-only and verified with SHA-256.</p>
                <Button size="sm" variant="outline" onClick={() => dirs.append(newDirectory())}>
                  <Plus /> Add directory
                </Button>
              </div>
              {rootErr && <p role="alert" className="text-xs text-danger">{rootErr}</p>}
              {dirs.fields.length === 0 && <p className="text-xs text-muted-foreground">No directories yet.</p>}
              {dirs.fields.map((f, i) => (
                <div key={f.id} className="space-y-2 rounded-md border p-2.5" data-testid="dir-row">
                  <div className="grid gap-3 sm:grid-cols-[1fr_2fr_auto]">
                    <Field label="Name" htmlFor={`dir-n-${i}`} required error={err(`directories.${i}.name`)}>
                      <Input id={`dir-n-${i}`} aria-invalid={!!err(`directories.${i}.name`)} {...register(`directories.${i}.name`)} />
                    </Field>
                    <Field label="Remote path" htmlFor={`dir-p-${i}`} required error={err(`directories.${i}.remote_path`)}>
                      <Input id={`dir-p-${i}`} className="font-mono" placeholder="/var/www/media/" aria-invalid={!!err(`directories.${i}.remote_path`)} {...register(`directories.${i}.remote_path`)} />
                    </Field>
                    <div className="flex items-end">
                      <Button variant="ghost" size="icon" aria-label={`Remove directory ${i + 1}`} onClick={() => dirs.remove(i)}>
                        <Trash2 />
                      </Button>
                    </div>
                  </div>
                  <details className="text-xs">
                    <summary className="cursor-pointer font-medium">Advanced options</summary>
                    <div className="mt-2 grid gap-3 sm:grid-cols-2">
                      <Check1 id={`dir-req-${i}`} label="Required" checked={watch(`directories.${i}.required`)} onChange={(c) => setValue(`directories.${i}.required`, c, { shouldDirty: true })} />
                      <Check1 id={`dir-inc-${i}`} label="Incremental transfer" checked={watch(`directories.${i}.incremental`)} onChange={(c) => setValue(`directories.${i}.incremental`, c, { shouldDirty: true })} />
                      <Field label="Symlinks" htmlFor={`dir-sl-${i}`}>
                        <NativeSelect id={`dir-sl-${i}`} {...register(`directories.${i}.symlinks`)}>
                          <option value="skip">skip</option>
                          <option value="preserve_safe">preserve_safe</option>
                          <option value="copy_safe">copy_safe</option>
                        </NativeSelect>
                      </Field>
                      <Field label="Bandwidth limit (KiB/s)" htmlFor={`dir-bw-${i}`} error={err(`directories.${i}.bandwidth_limit_kbps`)} hint="Empty = unlimited">
                        <Input id={`dir-bw-${i}`} inputMode="numeric" {...register(`directories.${i}.bandwidth_limit_kbps`)} />
                      </Field>
                      <Field className="sm:col-span-2" label="Exclude patterns (one per line)" htmlFor={`dir-ex-${i}`}>
                        <Textarea id={`dir-ex-${i}`} rows={2} className="font-mono text-xs" {...register(`directories.${i}.excludes`)} />
                      </Field>
                      <div className="sm:col-span-2 border-t pt-2 font-medium">Completeness checks</div>
                      <Field label="Minimum files" htmlFor={`dir-xmf-${i}`} error={err(`directories.${i}.exp_min_files`)} hint="Empty = no check">
                        <Input id={`dir-xmf-${i}`} inputMode="numeric" {...register(`directories.${i}.exp_min_files`)} />
                      </Field>
                      <Field label="Minimum bytes" htmlFor={`dir-xmb-${i}`} error={err(`directories.${i}.exp_min_bytes`)} hint="Empty = no check">
                        <Input id={`dir-xmb-${i}`} inputMode="numeric" {...register(`directories.${i}.exp_min_bytes`)} />
                      </Field>
                      <Field label="Max shrink vs previous backup (%)" htmlFor={`dir-xsh-${i}`} error={err(`directories.${i}.exp_max_shrink_percent`)} hint="Flags a backup with much less data than the last one">
                        <Input id={`dir-xsh-${i}`} inputMode="numeric" {...register(`directories.${i}.exp_max_shrink_percent`)} />
                      </Field>
                      <Field label="If a check fails" htmlFor={`dir-xac-${i}`} hint="Warn keeps the backup but retention will not prune older data because of it">
                        <NativeSelect id={`dir-xac-${i}`} {...register(`directories.${i}.exp_action`)}>
                          <option value="warn">Warn (flag the snapshot)</option>
                          <option value="fail">Fail (quarantine, do not publish)</option>
                        </NativeSelect>
                      </Field>
                      <Field className="sm:col-span-2" label="Required paths (one per line, relative to the directory)" htmlFor={`dir-xrp-${i}`} error={err(`directories.${i}.exp_required_paths`)}>
                        <Textarea id={`dir-xrp-${i}`} rows={2} className="font-mono text-xs" {...register(`directories.${i}.exp_required_paths`)} />
                      </Field>
                      <Check1 id={`dir-xae-${i}`} label="Directory may be empty" checked={watch(`directories.${i}.exp_allow_empty`)} onChange={(c) => setValue(`directories.${i}.exp_allow_empty`, c, { shouldDirty: true })} />
                    </div>
                  </details>
                </div>
              ))}
              <div className="space-y-2 rounded-md border p-2.5" data-testid="docker-section">
                <Check1 id="docker-en" label="Back up Docker containers, volumes and compose files" checked={watch("dockerEnabled")} onChange={(c) => setValue("dockerEnabled", c, { shouldDirty: true })} hint="The SSH user needs access to the Docker socket (root-equivalent); see docs/SECURITY.md." />
                {watch("dockerEnabled") && (
                  <div className="grid gap-3 sm:grid-cols-2">
                    <Field label="Containers (one per line)" htmlFor="dk-c" error={err("docker.containers")} hint="Their named volumes, bind mounts and config are discovered automatically">
                      <Textarea id="dk-c" rows={3} className="font-mono text-xs" {...register("docker.containers")} />
                    </Field>
                    <Field label="Extra named volumes (one per line)" htmlFor="dk-v">
                      <Textarea id="dk-v" rows={3} className="font-mono text-xs" {...register("docker.volumes")} />
                    </Field>
                    <Field label="Compose / env files (absolute paths, one per line)" htmlFor="dk-cf" error={err("docker.compose_files")}>
                      <Textarea id="dk-cf" rows={2} className="font-mono text-xs" {...register("docker.compose_files")} />
                    </Field>
                    <Field label="Never back up these bind paths (one per line)" htmlFor="dk-ex">
                      <Textarea id="dk-ex" rows={2} className="font-mono text-xs" {...register("docker.exclude_bind_paths")} />
                    </Field>
                    <Check1 id="dk-iv" label="Archive volumes of the containers" checked={watch("docker.include_volumes")} onChange={(c) => setValue("docker.include_volumes", c, { shouldDirty: true })} />
                    <Check1 id="dk-ib" label="Include bind-mounted directories" checked={watch("docker.include_bind_mounts")} onChange={(c) => setValue("docker.include_bind_mounts", c, { shouldDirty: true })} />
                    <Check1 id="dk-ic" label="Save container configuration (docker inspect)" checked={watch("docker.include_config")} onChange={(c) => setValue("docker.include_config", c, { shouldDirty: true })} />
                    <Field label="Helper image (must exist on the host)" htmlFor="dk-img" error={err("docker.helper_image")}>
                      <Input id="dk-img" className="font-mono" {...register("docker.helper_image")} />
                    </Field>
                    <Field label="Consistency while copying" htmlFor="dk-cons" error={err("docker.consistency")} hint="pause freezes processes; stop causes downtime. Containers are always resumed afterwards.">
                      <NativeSelect id="dk-cons" {...register("docker.consistency")}>
                        <option value="none">none (live copy)</option>
                        <option value="pause">pause containers</option>
                        <option value="stop">stop containers</option>
                      </NativeSelect>
                    </Field>
                  </div>
                )}
              </div>
            </div>
          )}

          {step === 3 && (
            <div className="grid gap-3 sm:grid-cols-2">
              <div className="sm:col-span-2">
                <Check1 id="sch-en" label="Run on a schedule" checked={watch("schedule.enabled")} onChange={(c) => setValue("schedule.enabled", c, { shouldDirty: true })} />
              </div>
              <Field label="Backup times (HH:MM, 24h)" htmlFor="sch-time-0" error={err("schedule.times")} hint="Runs every day at each time listed, e.g. 03:00 and 15:00 for two backups per day.">
                <ScheduleTimes value={watch("schedule.times")} onChange={(t) => setValue("schedule.times", t, { shouldDirty: true, shouldValidate: true })} />
              </Field>
              <Field label="Timezone (IANA)" htmlFor="sch-tz" error={err("schedule.timezone")} hint="The schedule is evaluated in this timezone, not the browser's.">
                <Input id="sch-tz" list="tz-list" aria-invalid={!!err("schedule.timezone")} {...register("schedule.timezone")} />
                <datalist id="tz-list">
                  {timezones.map((t) => <option key={t} value={t} />)}
                </datalist>
              </Field>
              <Field label="Recovery point objective (hours)" htmlFor="obj-rpo" error={err("objectives.rpo_hours")} hint="Alert and mark at risk when the newest verified backup is older than this. Empty = the global freshness threshold.">
                <Input id="obj-rpo" inputMode="numeric" {...register("objectives.rpo_hours")} />
              </Field>
              <Field label="Recovery time objective (minutes)" htmlFor="obj-rto" error={err("objectives.rto_minutes")} hint="Compared with the measured restore-test duration. Empty = not tracked.">
                <Input id="obj-rto" inputMode="numeric" {...register("objectives.rto_minutes")} />
              </Field>
              <Field label="If a run was missed" htmlFor="sch-mf">
                <NativeSelect id="sch-mf" {...register("schedule.misfire_policy")}>
                  <option value="run_once">Run once when back online</option>
                  <option value="skip">Skip</option>
                </NativeSelect>
              </Field>
            </div>
          )}

          {step === 4 && (
            <div className="space-y-4">
              <section className="space-y-2">
                <h2>Retention (snapshots kept)</h2>
                <p className="text-[11px] text-muted-foreground">Hourly keeps the newest snapshot of each of the last N hours that have one, for sources backed up several times a day. Leave 0 to keep one per day.</p>
                <div className="grid grid-cols-2 gap-3 sm:grid-cols-5">
                  {(["hourly", "daily", "weekly", "monthly", "yearly"] as const).map((k) => (
                    <Field key={k} label={k[0].toUpperCase() + k.slice(1)} htmlFor={`ret-${k}`} error={err(`retention.${k}`)}>
                      <Input id={`ret-${k}`} type="number" {...num(`retention.${k}`)} />
                    </Field>
                  ))}
                </div>
                <p className="text-[11px] text-muted-foreground">Retention is previewed before anything is removed (Storage page). Pinned snapshots are always kept.</p>
              </section>
              <section className="space-y-2">
                <h2>Verification policy</h2>
                <p className="text-[11px] text-muted-foreground">SHA-256 verification of transferred files is always on. A database restore test proves the dump loads; it does not validate production roles or privileges.</p>
                <div className="grid gap-2 sm:grid-cols-2">
                  <Check1 id="v-restore" label="Restore-test databases in the isolated restore database" checked={watch("verification.database_restore_test")} onChange={(c) => setValue("verification.database_restore_test", c, { shouldDirty: true })} />
                  <Check1 id="v-arch" label="Verify archives" checked={watch("verification.verify_archives")} onChange={(c) => setValue("verification.verify_archives", c, { shouldDirty: true })} />
                  <Check1 id="v-count" label="Verify file count" checked={watch("verification.verify_file_count")} onChange={(c) => setValue("verification.verify_file_count", c, { shouldDirty: true })} />
                  <Check1 id="v-size" label="Verify file size" checked={watch("verification.verify_file_size")} onChange={(c) => setValue("verification.verify_file_size", c, { shouldDirty: true })} />
                  <Check1 id="v-unstable" label="Fail when files change during transfer" hint="Otherwise the job completes with warnings" checked={watch("verification.fail_on_unstable")} onChange={(c) => setValue("verification.fail_on_unstable", c, { shouldDirty: true })} />
                  <Field label="Retries for unstable files" htmlFor="v-retries" error={err("verification.max_unstable_retries")}>
                    <Input id="v-retries" type="number" {...num("verification.max_unstable_retries")} />
                  </Field>
                </div>
              </section>
              <section className="space-y-2">
                <h2>Consistency</h2>
                <Field label="Consistency mode" htmlFor="c-mode" hint={cmode === "best_effort" ? "Files may change during transfer; unstable files produce warnings." : "Hook commands run on the production server. One argument per line; the executable must be an absolute path."}>
                  <NativeSelect id="c-mode" className="max-w-xs" {...register("consistency.mode")}>
                    <option value="best_effort">best_effort</option>
                    <option value="write_freeze">write_freeze</option>
                    <option value="filesystem_snapshot">filesystem_snapshot</option>
                  </NativeSelect>
                </Field>
                {cmode === "write_freeze" && (
                  <div className="grid gap-3 sm:grid-cols-2">
                    <Field label="Freeze command" htmlFor="c-freeze" error={err("consistency.freeze_command")}><Textarea id="c-freeze" rows={3} className="font-mono text-xs" {...register("consistency.freeze_command")} /></Field>
                    <Field label="Unfreeze command" htmlFor="c-unfreeze" error={err("consistency.unfreeze_command")}><Textarea id="c-unfreeze" rows={3} className="font-mono text-xs" {...register("consistency.unfreeze_command")} /></Field>
                  </div>
                )}
                {cmode === "filesystem_snapshot" && (
                  <div className="grid gap-3 sm:grid-cols-2">
                    <Field label="Snapshot command" htmlFor="c-snap" error={err("consistency.snapshot_command")}><Textarea id="c-snap" rows={3} className="font-mono text-xs" {...register("consistency.snapshot_command")} /></Field>
                    <Field label="Release command" htmlFor="c-rel" error={err("consistency.snapshot_release_command")}><Textarea id="c-rel" rows={3} className="font-mono text-xs" {...register("consistency.snapshot_release_command")} /></Field>
                  </div>
                )}
              </section>
            </div>
          )}

          {step === 5 && (
            <div className="space-y-3">
              <dl className="grid gap-x-4 gap-y-1 text-xs sm:grid-cols-[10rem_1fr]">
                <dt className="text-muted-foreground">Source</dt><dd>{watch("name")} <code className="font-mono">({watch("id")})</code></dd>
                <dt className="text-muted-foreground">SSH</dt><dd className="font-mono">{watch("ssh.username")}@{sshHost}:{sshPort}</dd>
                <dt className="text-muted-foreground">PostgreSQL</dt><dd>{pgEnabled ? `${pgMode} · ${dbs.fields.length} database(s)` : "not backed up"}</dd>
                <dt className="text-muted-foreground">Directories</dt><dd>{dirs.fields.length}</dd>
                <dt className="text-muted-foreground">Schedule</dt><dd>{watch("schedule.enabled") ? `${watch("schedule.times").join(", ")} ${watch("schedule.timezone")}` : "manual only"}</dd>
                <dt className="text-muted-foreground">Secrets</dt>
                <dd className="flex flex-wrap gap-1">
                  <span>private key <Stored present={secrets.private_key_present || !!watch("private_key")} /></span>
                  <span>host key <Stored present={secrets.known_hosts_present || !!watch("known_hosts")} /></span>
                  {pgEnabled && <span>postgres password <Stored present={secrets.postgres_password_present || !!watch("postgres_password")} /></span>}
                </dd>
              </dl>
              <Check1 id="save-disabled" label="Save disabled until tested" hint="A disabled source is never scheduled or run, but can be tested." checked={saveDisabled} onChange={(c) => setValue("saveDisabled", c, { shouldDirty: true })} />
              <details className="text-xs">
                <summary className="cursor-pointer font-medium">Configuration preview (secrets are never shown)</summary>
                <pre className="mt-2 max-h-72 overflow-auto rounded-md border bg-muted/40 p-2 font-mono text-[11px]" data-testid="config-preview">{JSON.stringify(preview, null, 2)}</pre>
              </details>
              {saveError != null && <ErrorPanel error={saveError} title="Could not save source" />}
              <div className="flex flex-wrap gap-2">
                <Button onClick={() => void onSave()} disabled={save.isPending}>
                  {save.isPending ? <Loader2 className="animate-spin" /> : <Save />} {savedId ? "Save changes" : "Save source"}
                </Button>
                {savedId && saveDisabled && testOk && (
                  <Button variant="outline" onClick={() => void onSave(true)} disabled={save.isPending}>
                    <ShieldCheck /> Enable source
                  </Button>
                )}
                {savedId && <Button variant="secondary" onClick={() => navigate("/sources")}>Finish</Button>}
              </div>
              <div className="border-t pt-3">
                <h2 className="mb-2">Connection test</h2>
                <ConnectionTest sourceId={savedId ?? ""} canTest={!!savedId && !formState.isDirty} onResult={setTestOk} />
                {savedId && formState.isDirty && <p className="mt-1 text-xs text-warning">You have unsaved changes; save before testing.</p>}
              </div>
            </div>
          )}
        </CardContent>
      </Card>

      {saveError != null && step !== 5 && <ErrorPanel error={saveError} title="Could not save source" />}

      <div className="flex justify-between">
        <Button variant="outline" disabled={step === 0} onClick={() => setStep((s) => s - 1)}>
          <ChevronLeft /> Back
        </Button>
        <div className="flex gap-2">
          <Button variant="ghost" onClick={() => navigate("/sources")}>{savedId ? "Close" : "Cancel"}</Button>
          {step < STEPS.length - 1 && (
            <Button onClick={() => void next()}>
              Next <ChevronRight />
            </Button>
          )}
        </div>
      </div>
    </form>
  );
}
