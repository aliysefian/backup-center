import * as React from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, Check, ChevronLeft, ChevronRight, Loader2, Play, Save, Search } from "lucide-react";
import { api, fieldErrors } from "@/api/client";
import { createSource, discoverDatabases, isActiveState, runBackup, updateSource, useInfraServers, useInfraTree, useJob, useSources, useStorage } from "@/api/queries";
import type { InfraNode, PgDiscovery, Source } from "@/api/types";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { Field } from "@/components/field";
import { Pill } from "@/components/status";
import { ErrorPanel } from "@/components/error-panel";
import { ScheduleTimes } from "@/components/schedule-times";
import { useToast } from "@/components/ui/toast";
import { ConnectionTest } from "@/features/sources/ConnectionTest";
import { listTimezones } from "@/features/sources/schema";
import { formatBytes } from "@/lib/format";
import { useAuth } from "@/lib/auth";
import { cn } from "@/lib/utils";
import { STEPS, applyInstance, buildBody, emptyDraft, fromSource, stepErrors, type PgDraft } from "./pgDraft";

const Sel = ({ className, ...p }: React.SelectHTMLAttributes<HTMLSelectElement>) => (
  <select className={cn("h-8 w-full rounded-md border border-input bg-card px-2 text-[13px] shadow-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring", className)} {...p} />
);

function Tick({ id, label, checked, onChange, hint, disabled }: { id: string; label: React.ReactNode; checked: boolean; onChange: (v: boolean) => void; hint?: React.ReactNode; disabled?: boolean }) {
  return (
    <div className="flex items-start gap-2">
      <Checkbox id={id} checked={checked} disabled={disabled} onCheckedChange={(c) => onChange(c === true)} className="mt-0.5" />
      <label htmlFor={id} className="text-xs">{label}{hint && <span className="block text-[11px] text-muted-foreground">{hint}</span>}</label>
    </div>
  );
}

export function PostgresWizard({ source }: { source?: Source }) {
  const isEdit = !!source;
  const navigate = useNavigate();
  const qc = useQueryClient();
  const { toast } = useToast();
  const { can } = useAuth();
  const [sp] = useSearchParams();
  const servers = useInfraServers();
  const sources = useSources();
  const storage = useStorage();
  const repos = useQuery({ queryKey: ["offsite-repos"], queryFn: () => api.get<{ id: string; name: string; enabled: boolean; assignments: Record<string, string[]> }[]>("/offsite/repositories") });
  const [step, setStep] = React.useState(0);
  const [d, setD] = React.useState<PgDraft>(() => (source ? fromSource(source) : { ...emptyDraft(), serverId: sp.get("server") ?? "" }));
  const [savedId, setSavedId] = React.useState<string | undefined>(source?.id);
  const [errors, setErrors] = React.useState<Record<string, string>>({});
  const [saveError, setSaveError] = React.useState<unknown>(null);
  const [firstRun, setFirstRun] = React.useState<string | null>(null);
  const timezones = React.useMemo(listTimezones, []);
  const upd = (patch: Partial<PgDraft>) => setD((x) => ({ ...x, ...patch }));
  const server = (servers.data?.items ?? []).find((s) => s.id === d.serverId);
  const connection = isEdit ? source : (sources.data ?? []).find((s) => s.id === server?.connection_source_id);
  const tree = useInfraTree(d.serverId || undefined, !!d.serverId);
  const instances = tree.data?.postgres_instances ?? [];
  const editing = !!savedId;

  const projectOf = (inst: InfraNode): InfraNode | null => {
    const proj = (inst.docker.compose as { project?: string } | null | undefined)?.project;
    return (tree.data?.compose_projects ?? []).find((p) => p.name === proj) ?? null;
  };
  React.useEffect(() => {  // arriving from the instance page: ?instance=<key> pre-selects it
    const key = sp.get("instance");
    const inst = instances.find((i) => i.key === key);
    if (inst && d.infra_resource_key !== inst.key && !isEdit) setD((x) => applyInstance(x, inst, projectOf(inst)));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [instances.length]);

  const validate = (i: number) => {
    const e = stepErrors(i, d, editing);
    setErrors(e);
    return Object.keys(e).length === 0;
  };
  const next = () => validate(step) && setStep((s) => Math.min(s + 1, STEPS.length - 1));
  const goTo = (i: number) => {
    if (i <= step) return setStep(i);
    for (let j = step; j < i; j++) if (!validate(j)) return setStep(j);
    setStep(i);
  };

  const save = useMutation({
    mutationFn: async (enabled: boolean) => {
      const body = buildBody(d, { enabled, server, connection });
      const saved = savedId ? await updateSource(savedId, body) : await createSource(body);
      for (const id of d.repositories) {
        const r = (repos.data ?? []).find((x) => x.id === id);
        if (r) await api.patch(`/offsite/repositories/${id}`, { assignments: { ...Object.fromEntries(Object.entries(r.assignments).filter(([, v]) => v.length)), [saved.id]: ["*"] } });
      }
      return saved;
    },
    onSuccess: (s) => {
      setSaveError(null);
      setSavedId(s.id);
      upd({ password: "" });
      void qc.invalidateQueries({ queryKey: ["sources"] });
      void qc.invalidateQueries({ queryKey: ["infra-summary"] });
      void qc.invalidateQueries({ queryKey: ["applications"] });
      toast({ variant: "success", title: `${s.name} saved`, description: s.enabled ? "Enabled." : "Saved as disabled." });
    },
    onError: (e) => {
      setSaveError(e);
      const fe = fieldErrors(e);
      if (Object.keys(fe).length) setErrors(Object.fromEntries(Object.entries(fe).map(([k, v]) => [k.split(".").pop() ?? k, v])));
    },
  });

  // step 3: save a DISABLED source with the credentials, then read the catalog read-only
  const [jobId, setJobId] = React.useState<string>();
  const disc = useMutation({
    mutationFn: async () => {
      const saved = await save.mutateAsync(false);
      return discoverDatabases(saved.id);
    },
    onSuccess: (j) => setJobId(j.id),
  });
  // the connection test runs against the SAVED source: write the current choices (databases, globals, ...) first, keeping an existing source's enabled flag
  const syncedRef = React.useRef<string>("");
  const wantSync = step === 8 && !!savedId;
  const draftKey = JSON.stringify([d.databases, d.exclude_databases, d.auto_include_new, d.globals_enabled, d.globals_role_passwords, d.compression, d.verify_archives, d.times, d.retention, d.rpo_hours]);
  React.useEffect(() => {
    if (!wantSync || syncedRef.current === draftKey || save.isPending) return;
    if (![0, 1, 2, 3].every((i) => Object.keys(stepErrors(i, d, editing)).length === 0)) return;
    syncedRef.current = draftKey;
    save.mutate(isEdit ? !!source?.enabled : false);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [wantSync, draftKey]);
  const job = useJob(jobId);
  const running = !!jobId && (!job.data || isActiveState(job.data.state));
  const result = job.data?.state === "COMPLETED" ? (job.data.result as unknown as PgDiscovery) : null;
  React.useEffect(() => {
    if (result && !d.discovery) {
      const approved = d.databases.length ? d.databases : result.databases.filter((x) => x.name !== "postgres" && x.can_connect && !d.exclude_databases.includes(x.name)).map((x) => x.name);
      setD((x) => ({ ...x, discovery: result, databases: approved }));
    }
  }, [result, d.discovery, d.databases, d.exclude_databases]);

  const dbs = d.discovery?.databases ?? [];
  const toggleDb = (name: string, on: boolean) => upd({ databases: on ? [...new Set([...d.databases, name])] : d.databases.filter((n) => n !== name), exclude_databases: on ? d.exclude_databases.filter((n) => n !== name) : d.exclude_databases });
  const issues: string[] = [];
  if (d.repositories.length === 0) issues.push("No offsite repository is assigned: every copy of this backup lives on this one backup server.");
  if (!d.discovery) issues.push("Databases were not discovered: the scope is the one you typed, and database permissions were not checked.");
  const notReady = dbs.filter((x) => d.databases.includes(x.name) && x.backup_ready === false);
  if (notReady.length) issues.push(`${notReady.length} selected database(s) cannot be backed up completely with this account: ${notReady.map((x) => x.name).join(", ")}.`);
  if (d.auto_include_new) issues.push("New databases will be included automatically without review.");
  if (d.globals_role_passwords) issues.push("Role password hashes are included: the globals artifact is as sensitive as the passwords themselves.");

  return (
    <form onSubmit={(e) => e.preventDefault()} noValidate className="space-y-3" aria-label={isEdit ? "Edit PostgreSQL backup" : "Add PostgreSQL backup"}>
      <nav aria-label="Wizard steps">
        <ol className="flex flex-wrap gap-1">
          {STEPS.map((s, i) => (
            <li key={s.key}>
              <button type="button" onClick={() => goTo(i)} aria-current={i === step ? "step" : undefined}
                className={cn("flex items-center gap-1.5 rounded-md border px-2.5 py-1 text-xs font-medium focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring", i === step ? "border-primary bg-primary/10 text-foreground" : "bg-card text-muted-foreground hover:bg-accent")}>
                <span className={cn("flex h-4 w-4 items-center justify-center rounded-full text-[10px]", i < step ? "bg-primary text-primary-foreground" : "bg-muted")}>{i < step ? <Check className="h-3 w-3" /> : i + 1}</span>
                {s.label}
              </button>
            </li>
          ))}
        </ol>
      </nav>
      <Card>
        <CardHeader><CardTitle>{STEPS[step].label}</CardTitle><span className="text-[11px] text-muted-foreground">Step {step + 1} of {STEPS.length}</span></CardHeader>
        <CardContent className="space-y-3">
          {step === 0 && (
            <>
              <div className="grid gap-3 sm:grid-cols-2">
                <Field label="Source ID" htmlFor="pg-id" required error={errors.id} hint="Permanent identifier, e.g. sport-postgres"><Input id="pg-id" disabled={editing} value={d.id} onChange={(e) => upd({ id: e.target.value })} aria-invalid={!!errors.id} /></Field>
                <Field label="Display name" htmlFor="pg-name" required error={errors.name}><Input id="pg-name" value={d.name} onChange={(e) => upd({ name: e.target.value })} aria-invalid={!!errors.name} /></Field>
              </div>
              {!isEdit && (
                <Field label="Registered server" htmlFor="pg-server" required error={errors.serverId} hint={<>Uses that server's SSH user, key and pinned host key. Register servers on the <Link className="underline" to="/infrastructure">Infrastructure</Link> page.</>}>
                  <Sel id="pg-server" value={d.serverId} onChange={(e) => upd({ serverId: e.target.value })}>
                    <option value="">Choose a server…</option>
                    {(servers.data?.items ?? []).map((s) => <option key={s.id} value={s.id}>{s.name} · {s.username}@{s.host}</option>)}
                  </Sel>
                </Field>
              )}
              {isEdit && <p className="text-xs text-muted-foreground">Server connection: <code>{source?.config.ssh.username}@{source?.config.ssh.host}:{source?.config.ssh.port}</code> (change it by creating a new source).</p>}
            </>
          )}

          {step === 1 && (
            <>
              <p className="text-xs text-muted-foreground">Instances found by discovery on this server. A discovered instance is only <em>suspected</em> until a successful catalog query confirms it (next step).</p>
              {tree.isPending && d.serverId && <p className="text-xs text-muted-foreground">Loading…</p>}
              {instances.length === 0 && d.serverId && !tree.isPending && <p className="rounded-md border bg-muted/30 p-2 text-xs">No PostgreSQL container was discovered. Run discovery on the Infrastructure page, or enter the instance manually below.</p>}
              <ul className="space-y-1.5" aria-label="Discovered PostgreSQL instances">
                {instances.map((i) => (
                  <li key={i.key} className="flex flex-wrap items-center gap-2 rounded border p-2 text-xs">
                    <span className="font-medium">{i.name}</span>
                    <Pill tone={i.pg?.status === "confirmed" ? "success" : "warning"}>{i.pg?.status === "confirmed" ? "confirmed" : "suspected"}</Pill>
                    <span className="text-muted-foreground">{(i.docker.signals ?? []).join(", ")}{(i.docker.compose as { project?: string } | null)?.project ? ` · compose ${(i.docker.compose as { project?: string }).project}` : ""}</span>
                    <Button size="sm" variant={d.infra_resource_key === i.key ? "secondary" : "default"} className="ml-auto" onClick={() => setD((x) => applyInstance(x, i, projectOf(i)))}>{d.infra_resource_key === i.key ? <><Check /> Selected</> : "Use this instance"}</Button>
                  </li>
                ))}
              </ul>
              <div className="grid gap-3 sm:grid-cols-2">
                <Field label="Deployment" htmlFor="pg-dep"><Sel id="pg-dep" value={d.deployment} onChange={(e) => upd({ deployment: e.target.value as PgDraft["deployment"] })}><option value="docker">Docker container</option><option value="docker-compose">Docker Compose service</option></Sel></Field>
                {d.deployment === "docker" ? (
                  <Field label="Container name" htmlFor="pg-container" required error={errors.container}><Input id="pg-container" className="font-mono" value={d.container} onChange={(e) => upd({ container: e.target.value })} /></Field>
                ) : (
                  <>
                    <Field label="Compose file (on the server)" htmlFor="pg-cf" required error={errors.compose_file}><Input id="pg-cf" className="font-mono" value={d.compose_file} onChange={(e) => upd({ compose_file: e.target.value })} /></Field>
                    <Field label="Compose service" htmlFor="pg-cs" required error={errors.compose_service}><Input id="pg-cs" className="font-mono" value={d.compose_service} onChange={(e) => upd({ compose_service: e.target.value })} /></Field>
                    <Field label="Compose project (optional)" htmlFor="pg-cp" error={errors.compose_project}><Input id="pg-cp" className="font-mono" value={d.compose_project} onChange={(e) => upd({ compose_project: e.target.value })} /></Field>
                  </>
                )}
              </div>
            </>
          )}

          {step === 2 && (
            <>
              <div className="grid gap-3 sm:grid-cols-2">
                <Field label="PostgreSQL role" htmlFor="pg-user" required error={errors.username} hint="A dedicated backup role is recommended; see the documentation for the privileges it needs."><Input id="pg-user" autoComplete="off" value={d.username} onChange={(e) => upd({ username: e.target.value })} aria-invalid={!!errors.username} /></Field>
                <Field label="Authentication" htmlFor="pg-auth">
                  <Sel id="pg-auth" value={d.auth} onChange={(e) => upd({ auth: e.target.value as PgDraft["auth"] })}>
                    <option value="none">Unix socket / trust (no password)</option>
                    <option value="password_file">Password (stored write-only)</option>
                    <option value="container_file">Docker secret file inside the container</option>
                  </Sel>
                </Field>
                {d.auth === "password_file" && <Field label="Password" htmlFor="pg-pw" required={!editing} error={errors.password} hint={editing ? "Leave empty to keep the stored password. It is sent over SSH stdin and never appears in a command line." : "Write-only. Never shown again."}><Input id="pg-pw" type="password" autoComplete="new-password" value={d.password} onChange={(e) => upd({ password: e.target.value })} /></Field>}
                {d.auth === "container_file" && <Field label="Secret path inside the container" htmlFor="pg-cpf" required error={errors.container_password_file}><Input id="pg-cpf" className="font-mono" placeholder="/run/secrets/postgres_password" value={d.container_password_file} onChange={(e) => upd({ container_password_file: e.target.value })} /></Field>}
                <Field label="Host inside the container (optional)" htmlFor="pg-host" error={errors.host} hint="Empty = Unix socket. Some images trust 127.0.0.1 and require a password for other addresses."><Input id="pg-host" value={d.host} onChange={(e) => upd({ host: e.target.value })} /></Field>
                <Field label="Port" htmlFor="pg-port" error={errors.port}><Input id="pg-port" type="number" value={d.port} onChange={(e) => upd({ port: Number(e.target.value) })} /></Field>
              </div>
              <div className="flex flex-wrap items-center gap-2">
                <Button disabled={disc.isPending || running || !can("admin")} onClick={() => { if (validate(0) && validate(1) && validate(2)) { setD((x) => ({ ...x, discovery: null })); disc.mutate(); } }}>
                  {disc.isPending || running ? <Loader2 className="animate-spin" /> : <Search />} Validate credentials and discover databases
                </Button>
                <span className="text-[11px] text-muted-foreground">Saves the source <strong>disabled</strong> and reads the catalog read-only. Nothing is changed in PostgreSQL.</span>
              </div>
              {(disc.isError || save.isError) && <ErrorPanel error={disc.error ?? save.error} compact />}
              {job.data?.state === "FAILED" && <ErrorPanel error={new Error(String(job.data.error?.message ?? "Discovery failed"))} title="Discovery failed: the instance stays 'suspected'" />}
              {d.discovery && (
                <div className="rounded-md border bg-success-soft/40 p-2 text-xs" role="status" data-testid="pg-confirmed">
                  <strong>Instance confirmed.</strong> {d.discovery.instance.server_version.split(",")[0]} · client {d.discovery.instance.client_version} · role {d.discovery.instance.user} ({d.discovery.instance.superuser ? "superuser" : "not a superuser"}{d.discovery.instance.bypass_rls ? ", bypasses row-level security" : ""}) · {d.discovery.databases.length} accessible database(s)
                  {d.discovery.instance.unsupported_names > 0 && <span className="block text-warning">{d.discovery.instance.unsupported_names} database name(s) with control characters are skipped.</span>}
                </div>
              )}
            </>
          )}

          {step === 3 && (
            <>
              <p className="text-xs text-muted-foreground">Choose which databases are backed up. Each one becomes its own artifact (independent verification, retention and recovery). Template databases are never listed; <code>postgres</code> is a normal database and is only included when you tick it.</p>
              {!d.discovery && <p className="rounded-md border border-warning/40 bg-warning-soft p-2 text-xs">No discovery result: go back to the previous step to read the database list, or type database names below.</p>}
              {dbs.length > 0 && (
                <>
                  <div className="flex flex-wrap gap-2">
                    <Button size="sm" variant="outline" onClick={() => upd({ databases: dbs.filter((x) => x.can_connect && x.name !== "postgres" && !d.exclude_databases.includes(x.name)).map((x) => x.name) })}>All except postgres</Button>
                    <Button size="sm" variant="outline" onClick={() => upd({ databases: dbs.filter((x) => x.can_connect && !d.exclude_databases.includes(x.name)).map((x) => x.name) })}>All accessible</Button>
                    <Button size="sm" variant="ghost" onClick={() => upd({ databases: [] })}>None</Button>
                  </div>
                  <ul className="divide-y rounded-md border text-xs" aria-label="Databases">
                    {dbs.map((x) => (
                      <li key={x.name} className="flex flex-wrap items-center gap-x-3 gap-y-1 px-2.5 py-1.5" data-testid="pg-db">
                        <Checkbox aria-label={`Back up ${x.name}`} checked={d.databases.includes(x.name)} disabled={!x.can_connect} onCheckedChange={(c) => toggleDb(x.name, c === true)} />
                        <span className="font-medium">{x.name}</span>
                        <span className="text-muted-foreground">{x.size_bytes != null ? formatBytes(x.size_bytes) : "size unknown"} · {x.owner} · {x.encoding} · {x.collate}</span>
                        {x.extensions.filter((e) => e !== "plpgsql").length > 0 && <Pill>{x.extensions.filter((e) => e !== "plpgsql").join(", ")}</Pill>}
                        {!x.can_connect ? <Pill tone="warning">no CONNECT privilege</Pill> : x.backup_ready === false ? <Pill tone="danger" className="whitespace-normal">cannot be backed up completely: {x.problems.join("; ")}</Pill> : x.backup_ready ? <Pill tone="success">backup-ready</Pill> : null}
                        <label className="ml-auto flex items-center gap-1.5"><Checkbox aria-label={`Exclude ${x.name}`} checked={d.exclude_databases.includes(x.name)} onCheckedChange={(c) => upd({ exclude_databases: c === true ? [...new Set([...d.exclude_databases, x.name])] : d.exclude_databases.filter((n) => n !== x.name), databases: c === true ? d.databases.filter((n) => n !== x.name) : d.databases })} /> exclude</label>
                      </li>
                    ))}
                  </ul>
                </>
              )}
              {dbs.length === 0 && <Field label="Database names (one per line)" htmlFor="pg-dbtext" error={errors.databases}><textarea id="pg-dbtext" className="min-h-[72px] w-full rounded-md border border-input bg-card px-2.5 py-1.5 font-mono text-xs" value={d.databases.join("\n")} onChange={(e) => upd({ databases: e.target.value.split("\n").map((x) => x.trim()).filter(Boolean) })} /></Field>}
              {errors.databases && <p role="alert" className="text-xs text-danger">{errors.databases}</p>}
              <Tick id="pg-auto" checked={d.auto_include_new} onChange={(v) => upd({ auto_include_new: v })} label="Automatically include databases created later" hint="Off by default: a new database is reported as unprotected until an administrator approves it. Turn this on only if every future database should be backed up without review." />
            </>
          )}

          {step === 4 && (
            <>
              <Tick id="pg-glob" checked={d.globals_enabled} onChange={(v) => upd({ globals_enabled: v })} label="Back up global objects (roles, role memberships, tablespaces)" hint="pg_dumpall --globals-only, once per instance (not once per database). Without it, ownership and permissions cannot be restored automatically." />
              {d.globals_enabled && <Tick id="pg-glob-pw" checked={d.globals_role_passwords} onChange={(v) => upd({ globals_role_passwords: v })} label="Include role password hashes" hint="Needs a superuser. The artifact then contains credentials; keep this off unless a recovery policy requires it." />}
              <p className="rounded-md border bg-muted/30 p-2 text-xs">Database dumps and the globals are taken one after another, so they are <strong>not</strong> a single atomic snapshot. A restore needs the roles first (globals), then each database.</p>
            </>
          )}

          {step === 5 && (
            <>
              <p className="text-xs">Backups go to the encrypted local repository of this backup server ({storage.data?.mode ?? "…"}){storage.data?.filesystem ? <>. Free: <strong>{formatBytes(storage.data.filesystem.free)}</strong> of {formatBytes(storage.data.filesystem.total)}.</> : "."}</p>
              <p className="rounded-md border border-warning/40 bg-warning-soft p-2 text-xs">Every run is a new logical dump of each database. PostgreSQL custom-format dumps are compressed and deduplicate poorly: plan for about one full set of dumps per retained backup. Logical backups are not incremental.</p>
              <div className="space-y-1">
                <h2>Offsite repositories (optional)</h2>
                {(repos.data ?? []).length === 0 ? <p className="text-xs text-muted-foreground">None configured. <Link className="underline" to="/storage/repositories">Add one</Link> and assign this source later.</p> : (repos.data ?? []).map((r) => (
                  <Tick key={r.id} id={`pgrepo-${r.id}`} label={<>{r.name} {!r.enabled && <Pill>disabled</Pill>}</>} checked={d.repositories.includes(r.id) || !!r.assignments[savedId ?? ""]?.length} disabled={!!r.assignments[savedId ?? ""]?.length}
                    onChange={(v) => upd({ repositories: v ? [...d.repositories, r.id] : d.repositories.filter((x) => x !== r.id) })} hint="Replicated after the local backup is verified; a replication failure never affects the local backup." />
                ))}
              </div>
            </>
          )}

          {step === 6 && (
            <>
              <div className="grid gap-3 sm:grid-cols-2">
                <Field label="Daily backup times" htmlFor="sch-time-0" required error={errors.times}><ScheduleTimes value={d.times} onChange={(times) => upd({ times })} /></Field>
                <Field label="Timezone" htmlFor="pg-tz"><Sel id="pg-tz" value={d.timezone} onChange={(e) => upd({ timezone: e.target.value })}>{timezones.map((z) => <option key={z} value={z}>{z}</option>)}</Sel></Field>
                <Field label="RPO (hours)" htmlFor="pg-rpo" error={errors.rpo_hours} hint="Maximum acceptable age of the newest backup. Empty = global default."><Input id="pg-rpo" inputMode="numeric" value={d.rpo_hours} onChange={(e) => upd({ rpo_hours: e.target.value })} /></Field>
                <Field label="Dump compression (0-9)" htmlFor="pg-comp"><Input id="pg-comp" type="number" min={0} max={9} value={d.compression} onChange={(e) => upd({ compression: Number(e.target.value) })} /></Field>
              </div>
              <div className="grid gap-3 sm:grid-cols-4">
                {(["daily", "weekly", "monthly", "yearly"] as const).map((k) => <Field key={k} label={`Keep ${k}`} htmlFor={`pg-ret-${k}`} error={errors[`retention_${k}`]}><Input id={`pg-ret-${k}`} type="number" min={0} value={d.retention[k]} onChange={(e) => upd({ retention: { ...d.retention, [k]: Number(e.target.value) } })} /></Field>)}
              </div>
              <p className="text-[11px] text-muted-foreground">The last known-good backup and pinned backups are always kept. A failed run never removes the previous good backup.</p>
            </>
          )}

          {step === 7 && (
            <>
              <Tick id="pg-verify" checked={d.verify_archives} onChange={(v) => upd({ verify_archives: v })} label="Check every dump with pg_restore --list after transfer" hint="Detects truncated or corrupt archives and checks that each dump belongs to the expected database. It does not prove the database can be restored." />
              <p className="rounded-md border bg-muted/30 p-2 text-xs">Always on: SHA-256 comparison between the server and the backup server. <strong>Optional, on demand:</strong> from a snapshot, <em>Run restore verification</em> restores each database into the isolated restore database and validates it (roles and permissions are not part of that check). Until then a backup is shown as <em>not proven restorable</em>.</p>
            </>
          )}

          {step === 8 && (
            <>
              <p className="text-xs text-muted-foreground">The checks run on the server through the worker. They verify SSH, Docker, the container, client tools and version compatibility, authentication, database permissions, free staging space and the selected scope.</p>
              {savedId ? (<>
                {stepErrors(3, d, editing).databases && <p role="alert" className="text-xs text-warning">{stepErrors(3, d, editing).databases} (step 4). The checks below use what is saved.</p>}
                {save.isPending && <p className="text-xs text-muted-foreground" role="status">Saving your choices before the checks…</p>}
                <ConnectionTest sourceId={savedId} canTest={!save.isPending} />
              </>) : <p className="text-xs text-warning">Validate the credentials in step 3 first: that saves the source (disabled) so the checks can run.</p>}
            </>
          )}

          {step === 9 && (
            <>
              <dl className="grid gap-x-6 gap-y-1.5 text-xs sm:grid-cols-2" data-testid="review">
                <dt className="text-muted-foreground">Source</dt><dd>{d.name} <code>({d.id})</code></dd>
                <dt className="text-muted-foreground">Instance</dt><dd>{d.deployment === "docker" ? `docker exec ${d.container}` : `docker compose exec ${d.compose_service}`}{d.discovery ? ` · ${d.discovery.instance.server_version.split(",")[0]}` : ""}</dd>
                <dt className="text-muted-foreground">Role / authentication</dt><dd>{d.username} · {d.auth === "none" ? "socket / trust" : d.auth === "password_file" ? "password (stored write-only)" : "Docker secret"}</dd>
                <dt className="text-muted-foreground">Databases</dt><dd>{d.databases.length ? d.databases.join(", ") : "none approved"}{d.auto_include_new ? " + new databases automatically" : ""}</dd>
                <dt className="text-muted-foreground">Global objects</dt><dd>{d.globals_enabled ? (d.globals_role_passwords ? "included, with role password hashes" : "included, without password hashes") : "not backed up"}</dd>
                <dt className="text-muted-foreground">Schedule</dt><dd>{d.times.join(", ")} {d.timezone}</dd>
                <dt className="text-muted-foreground">Retention</dt><dd>{d.retention.daily} daily · {d.retention.weekly} weekly · {d.retention.monthly} monthly · {d.retention.yearly} yearly</dd>
                <dt className="text-muted-foreground">Offsite</dt><dd>{d.repositories.length ? `${d.repositories.length} repositor${d.repositories.length === 1 ? "y" : "ies"}` : "none"}</dd>
              </dl>
              {issues.length > 0 && <div className="rounded-md border border-warning/40 bg-warning-soft p-2.5 text-xs" role="status"><p className="mb-1 flex items-center gap-1 font-medium text-warning"><AlertTriangle className="h-3.5 w-3.5" /> Review</p><ul className="list-disc space-y-0.5 pl-4">{issues.map((i) => <li key={i}>{i}</li>)}</ul></div>}
              <Tick id="pg-confirm" checked={d.confirmSchedule} onChange={(v) => upd({ confirmSchedule: v })} label="I confirm: enable this source and its schedule now" hint="Unticked, it is saved disabled and only runs when you start it. A production schedule is never enabled without this confirmation." />
              <p className="text-[11px] text-muted-foreground">Logical backups only: no WAL archiving, no point-in-time recovery, no physical backup. PostgreSQL is not paused, stopped or reconfigured.</p>
              {firstRun && <p className="text-xs" role="status">First backup started: <Link className="text-primary underline" to={`/jobs/${firstRun}`}>view job</Link></p>}
            </>
          )}
        </CardContent>
      </Card>
      {saveError != null && <ErrorPanel error={saveError} title="Could not save" />}
      <div className="flex items-center justify-between">
        <Button variant="outline" disabled={step === 0} onClick={() => setStep((s) => Math.max(0, s - 1))}><ChevronLeft /> Back</Button>
        <div className="flex items-center gap-2">
          {step < STEPS.length - 1 ? (
            <Button onClick={next}>Next <ChevronRight /></Button>
          ) : (
            <>
              <Button disabled={save.isPending} onClick={() => { if ([0, 1, 2, 3, 6].every((i) => validate(i))) save.mutate(d.confirmSchedule); }}>{save.isPending ? <Loader2 className="animate-spin" /> : <Save />} {savedId ? "Save changes" : "Save"}</Button>
              {savedId && can("operator") && <Button variant="outline" onClick={() => { void runBackup(savedId).then((j) => setFirstRun(j.id)); }}><Play /> Run first backup</Button>}
              {savedId && <Button variant="ghost" onClick={() => navigate("/infrastructure")}>Done</Button>}
            </>
          )}
        </div>
      </div>
    </form>
  );
}
