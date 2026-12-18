import * as React from "react";
import { Link, useNavigate } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, Check, ChevronLeft, ChevronRight, Loader2, Save, Search } from "lucide-react";
import { api, fieldErrors } from "@/api/client";
import { createSource, discoverApplications, isActiveState, updateSource, useJob, useSources, useStorage } from "@/api/queries";
import type { DiscoveredInstall, Source } from "@/api/types";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Checkbox } from "@/components/ui/checkbox";
import { Input, Textarea } from "@/components/ui/input";
import { Field } from "@/components/field";
import { Pill } from "@/components/status";
import { ErrorPanel } from "@/components/error-panel";
import { ScheduleTimes } from "@/components/schedule-times";
import { useToast } from "@/components/ui/toast";
import { HostKeyDiscovery } from "@/features/sources/HostKeyDiscovery";
import { ConnectionTest } from "@/features/sources/ConnectionTest";
import { listTimezones } from "@/features/sources/schema";
import { formatBytes } from "@/lib/format";
import { cn } from "@/lib/utils";
import { SKIP_COMPONENTS, STEPS, applyDiscovery, buildBody, emptyDraft, fromSource, stepErrors, type Draft } from "./gitlabDraft";

interface Repo {
  id: string;
  name: string;
  enabled: boolean;
  assignments: Record<string, string[]>;
}

function Check1({ id, label, checked, onChange, hint, disabled }: { id: string; label: React.ReactNode; checked: boolean; onChange: (v: boolean) => void; hint?: React.ReactNode; disabled?: boolean }) {
  return (
    <div className="flex items-start gap-2">
      <Checkbox id={id} checked={checked} disabled={disabled} onCheckedChange={(c) => onChange(c === true)} className="mt-0.5" />
      <label htmlFor={id} className="text-xs">
        {label}
        {hint && <span className="block text-[11px] text-muted-foreground">{hint}</span>}
      </label>
    </div>
  );
}

const Select = ({ className, ...p }: React.SelectHTMLAttributes<HTMLSelectElement>) => (
  <select className={cn("h-8 w-full rounded-md border border-input bg-card px-2 text-[13px] shadow-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring", className)} {...p} />
);

/** Read-only discovery on the host of a saved source. Nothing on the host is modified. */
function DiscoveryPanel({ sourceId, onPick, picked }: { sourceId: string; onPick: (i: DiscoveredInstall) => void; picked?: string }) {
  const [jobId, setJobId] = React.useState<string>();
  const start = useMutation({ mutationFn: () => discoverApplications(sourceId), onSuccess: (j) => setJobId(j.id) });
  const job = useJob(jobId);
  const j = job.data;
  const running = !!jobId && (!j || isActiveState(j.state));
  const found = ((j?.result as { installations?: DiscoveredInstall[] } | null)?.installations ?? []) as DiscoveredInstall[];
  return (
    <div className="space-y-2 rounded-md border bg-muted/30 p-2.5" data-testid="discovery">
      <div className="flex flex-wrap items-center gap-2">
        <Button size="sm" variant="outline" disabled={running || start.isPending} onClick={() => { setJobId(undefined); start.mutate(); }}>
          {running || start.isPending ? <Loader2 className="animate-spin" /> : <Search />} Discover GitLab on this server
        </Button>
        <span className="text-[11px] text-muted-foreground">Read-only: it lists containers and reads GitLab's version and settings. Nothing is changed.</span>
      </div>
      {start.isError && <ErrorPanel error={start.error} compact />}
      {j && j.state === "FAILED" && <ErrorPanel error={new Error(String(j.error?.message ?? "Discovery failed"))} compact />}
      {j && j.state === "COMPLETED" && found.length === 0 && <p className="text-xs text-warning">No GitLab container was found. Configure the installation manually below.</p>}
      {found.map((i) => (
        <div key={i.container_id} className="space-y-1 rounded border bg-card p-2 text-xs" data-testid="discovered-install">
          <div className="flex flex-wrap items-center gap-1.5">
            <span className="font-medium">{i.container}</span>
            <Pill>{i.edition} {i.version ?? "version unknown"}</Pill>
            <Pill tone={i.state === "running" ? "success" : "warning"}>{i.state}{i.health ? ` · ${i.health}` : ""}</Pill>
            <Pill>{i.deployment_type}</Pill>
          </div>
          <p className="text-muted-foreground">
            image {i.image} · backups in <code>{i.backup_path}</code> ({i.backup_path_source}) · {i.disk.free_bytes != null ? `${formatBytes(i.disk.free_bytes)} free` : "free space unknown"} · {i.existing_backups.length} existing archive{i.existing_backups.length === 1 ? "" : "s"}
          </p>
          {i.incomplete.length > 0 && <p className="text-warning">Could not read: {i.incomplete.join("; ")}. Complete these fields manually.</p>}
          <Button size="sm" variant={picked === i.container_id ? "secondary" : "default"} onClick={() => onPick(i)}>{picked === i.container_id ? <><Check /> Selected</> : "Use this installation"}</Button>
        </div>
      ))}
    </div>
  );
}

export function GitLabWizard({ source }: { source?: Source }) {
  const isEdit = !!source;
  const navigate = useNavigate();
  const qc = useQueryClient();
  const { toast } = useToast();
  const sources = useSources();
  const storage = useStorage();
  const repos = useQuery({ queryKey: ["offsite-repos"], queryFn: () => api.get<Repo[]>("/offsite/repositories") });
  const [step, setStep] = React.useState(0);
  const [d, setD] = React.useState<Draft>(() => (source ? fromSource(source) : emptyDraft()));
  const [savedId, setSavedId] = React.useState<string | undefined>(source?.id);
  const [errors, setErrors] = React.useState<Record<string, string>>({});
  const [saveError, setSaveError] = React.useState<unknown>(null);
  const [secrets, setSecrets] = React.useState(source?.secrets ?? {});
  const timezones = React.useMemo(listTimezones, []);
  const upd = (patch: Partial<Draft>) => setD((x) => ({ ...x, ...patch }));
  const hostSource = (sources.data ?? []).find((s) => s.id === d.hostSourceId);
  const editing = !!savedId;

  const pickServer = (id: string) => {
    const s = (sources.data ?? []).find((x) => x.id === id);
    if (!s) return upd({ hostSourceId: "" });
    const c = s.config.ssh;
    upd({ hostSourceId: id, ssh: { host: c.host, port: c.port, username: c.username, remote_tmp_dir: c.remote_tmp_dir, connect_timeout: c.connect_timeout } });
  };

  const validate = (i: number) => {
    const e = stepErrors(i, d, editing);
    setErrors(e);
    return Object.keys(e).length === 0;
  };
  const next = () => validate(step) && setStep((s) => Math.min(s + 1, STEPS.length - 1));
  const goTo = (i: number) => {
    if (i <= step) return setStep(i);
    for (let j = step; j < i; j++) {
      if (!validate(j)) return setStep(j);
    }
    setStep(i);
  };

  const save = useMutation({
    mutationFn: async (enabled: boolean) => {
      const body = buildBody(d, { enabled, hostSource: d.serverMode === "existing" && !savedId ? hostSource : undefined });
      const saved = savedId ? await updateSource(savedId, body) : await createSource(body);
      // add this source to the chosen offsite repositories (assignments of other sources are kept)
      for (const id of d.repositories) {
        const r = (repos.data ?? []).find((x) => x.id === id);
        if (r) await api.patch(`/offsite/repositories/${id}`, { assignments: { ...Object.fromEntries(Object.entries(r.assignments).filter(([, v]) => v.length)), [saved.id]: ["*"] } });
      }
      return saved;
    },
    onSuccess: (s) => {
      setSaveError(null);
      setSavedId(s.id);
      setSecrets(s.secrets);
      upd({ private_key: "", known_hosts: "" });
      void qc.invalidateQueries({ queryKey: ["sources"] });
      void qc.invalidateQueries({ queryKey: ["applications"] });
      toast({ variant: "success", title: `${s.name} saved`, description: s.enabled ? "Enabled." : "Saved as disabled; run the preflight checks, then enable it." });
    },
    onError: (e) => {
      setSaveError(e);
      const fe = fieldErrors(e);
      if (Object.keys(fe).length) setErrors(Object.fromEntries(Object.entries(fe).map(([k, v]) => [k.split(".").pop() ?? k, v])));
    },
  });

  const issues: string[] = [];
  if (d.repositories.length === 0 && !(repos.data ?? []).some((r) => r.assignments[savedId ?? ""]?.length)) issues.push("No offsite repository is assigned: every copy of this backup lives on this one backup server.");
  if (d.extra_files.trim()) issues.push("The compose/environment files you listed may contain secrets; they are stored in the encrypted configuration archive and can only be downloaded by administrators with an explicit confirmation.");
  if (d.consistency === "quiesce_workers") issues.push("Maintenance mode is on: GitLab's web and API (puma) and background jobs (sidekiq) are stopped while the backup is generated and always restored afterwards.");
  const deps = d.discovered?.external_dependencies ?? [];
  const unprotected = deps.filter((x) => x.coverage !== "native" && !d.acknowledged.includes(x.id));
  if (unprotected.length) issues.push(`${unprotected.length} external dependenc${unprotected.length === 1 ? "y is" : "ies are"} not covered by this backup: ${unprotected.map((x) => x.name).join(", ")}.`);
  if (d.strategy === "default") issues.push("Default strategy: GitLab may report 'file changed as we read it' on busy instances. Choose the copy strategy if backups fail for that reason (needs extra temporary disk space).");

  return (
    <form onSubmit={(e) => e.preventDefault()} noValidate className="space-y-3" aria-label={isEdit ? "Edit GitLab backup" : "Add GitLab backup"}>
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
        <CardHeader>
          <CardTitle>{STEPS[step].label}</CardTitle>
          <span className="text-[11px] text-muted-foreground">Step {step + 1} of {STEPS.length}</span>
        </CardHeader>
        <CardContent className="space-y-3">
          {step === 0 && (
            <>
              <div className="grid gap-3 sm:grid-cols-2">
                <Field label="Source ID" htmlFor="gl-id" required error={errors.id} hint="Permanent identifier, e.g. gitlab-prod">
                  <Input id="gl-id" disabled={editing} value={d.id} onChange={(e) => upd({ id: e.target.value })} aria-invalid={!!errors.id} />
                </Field>
                <Field label="Display name" htmlFor="gl-name" required error={errors.name}>
                  <Input id="gl-name" value={d.name} onChange={(e) => upd({ name: e.target.value })} aria-invalid={!!errors.name} />
                </Field>
              </div>
              {!isEdit && !savedId && (
                <div className="space-y-2 rounded-md border p-2.5">
                  <div className="flex flex-wrap gap-4">
                    <label className="flex items-center gap-1.5 text-xs"><input type="radio" name="server-mode" checked={d.serverMode === "existing"} onChange={() => upd({ serverMode: "existing" })} /> Use a registered server</label>
                    <label className="flex items-center gap-1.5 text-xs"><input type="radio" name="server-mode" checked={d.serverMode === "new"} onChange={() => upd({ serverMode: "new", hostSourceId: "" })} /> New server</label>
                  </div>
                  {d.serverMode === "existing" && (
                    <Field label="Registered server" htmlFor="gl-host-source" required error={errors.hostSourceId} hint="Reuses that source's SSH user, key and pinned host key. The key itself is never shown or copied.">
                      <Select id="gl-host-source" value={d.hostSourceId} onChange={(e) => pickServer(e.target.value)}>
                        <option value="">Choose a server…</option>
                        {(sources.data ?? []).filter((s) => s.secrets.private_key_present && s.secrets.known_hosts_present).map((s) => <option key={s.id} value={s.id}>{s.name} · {s.config.ssh.username}@{s.config.ssh.host}</option>)}
                      </Select>
                    </Field>
                  )}
                </div>
              )}
              {(d.serverMode === "new" || editing) && (
                <div className="grid gap-3 sm:grid-cols-2">
                  <Field label="SSH host" htmlFor="gl-host" required error={errors.host}>
                    <Input id="gl-host" disabled={editing} value={d.ssh.host} onChange={(e) => upd({ ssh: { ...d.ssh, host: e.target.value } })} />
                  </Field>
                  <Field label="SSH port" htmlFor="gl-port" required error={errors.port}>
                    <Input id="gl-port" type="number" disabled={editing} value={d.ssh.port} onChange={(e) => upd({ ssh: { ...d.ssh, port: Number(e.target.value) } })} />
                  </Field>
                  <Field label="SSH username" htmlFor="gl-user" required error={errors.username} hint="Must be allowed to run docker (root-equivalent on that host).">
                    <Input id="gl-user" autoComplete="off" value={d.ssh.username} onChange={(e) => upd({ ssh: { ...d.ssh, username: e.target.value } })} />
                  </Field>
                  <Field label="Remote temp directory" htmlFor="gl-tmp" error={errors.remote_tmp_dir} hint="Private per-run directories are created here.">
                    <Input id="gl-tmp" className="font-mono" value={d.ssh.remote_tmp_dir} onChange={(e) => upd({ ssh: { ...d.ssh, remote_tmp_dir: e.target.value } })} />
                  </Field>
                </div>
              )}
              {d.serverMode === "existing" && !editing && d.hostSourceId && <p className="text-xs text-muted-foreground">Connecting as <code>{d.ssh.username}@{d.ssh.host}:{d.ssh.port}</code> with the credentials of “{hostSource?.name}”.</p>}
              {d.serverMode === "new" && (
                <>
                  <Field label={<>SSH private key {editing && (secrets.private_key_present ? <Pill tone="success" className="ml-1">stored ✓</Pill> : <Pill className="ml-1">not set</Pill>)}</>} htmlFor="gl-key" required={!editing} error={errors.private_key}
                    hint={editing ? "Leave empty to keep the stored key." : "Paste an OpenSSH/PEM private key (no passphrase). It is stored write-only."}>
                    <Textarea id="gl-key" spellCheck={false} autoComplete="off" className="font-mono text-xs" rows={4} placeholder="-----BEGIN OPENSSH PRIVATE KEY-----" value={d.private_key} onChange={(e) => upd({ private_key: e.target.value })} aria-invalid={!!errors.private_key} />
                  </Field>
                  <Field label={<>Trusted host key (known_hosts) {editing && (secrets.known_hosts_present ? <Pill tone="success" className="ml-1">stored ✓</Pill> : <Pill className="ml-1">not set</Pill>)}</>} htmlFor="gl-kh" required={!editing} error={errors.known_hosts}
                    hint="Strict host key checking is always on. Discover the key below and confirm its fingerprint with the server, or paste known_hosts lines.">
                    <Textarea id="gl-kh" spellCheck={false} className="font-mono text-xs" rows={3} placeholder="host ssh-ed25519 AAAA…" value={d.known_hosts} onChange={(e) => upd({ known_hosts: e.target.value })} aria-invalid={!!errors.known_hosts} />
                  </Field>
                  <HostKeyDiscovery host={d.ssh.host} port={d.ssh.port} onUse={(line) => upd({ known_hosts: line })} />
                </>
              )}
            </>
          )}

          {step === 1 && (
            <>
              {(savedId || (d.serverMode === "existing" && d.hostSourceId)) ? (
                <DiscoveryPanel sourceId={savedId ?? d.hostSourceId} picked={d.discovered?.container_id} onPick={(i) => { setD((x) => applyDiscovery(x, i)); setErrors({}); }} />
              ) : (
                <p className="rounded-md border bg-muted/30 p-2.5 text-xs text-muted-foreground">Discovery needs a saved connection. Configure the installation manually below; after saving (it can stay disabled) you can run discovery from the Edit page.</p>
              )}
              <div className="grid gap-3 sm:grid-cols-2">
                <Field label="Deployment" htmlFor="gl-deploy" hint="docker: `docker exec`. docker-compose: `docker compose exec -T`.">
                  <Select id="gl-deploy" value={d.deployment} onChange={(e) => upd({ deployment: e.target.value as Draft["deployment"] })}>
                    <option value="docker">Docker (standalone container)</option>
                    <option value="docker-compose">Docker Compose</option>
                  </Select>
                </Field>
                {d.deployment === "docker" ? (
                  <Field label="Container name" htmlFor="gl-container" required error={errors.container}>
                    <Input id="gl-container" className="font-mono" value={d.container} onChange={(e) => upd({ container: e.target.value })} aria-invalid={!!errors.container} />
                  </Field>
                ) : (
                  <>
                    <Field label="Compose file (on the server)" htmlFor="gl-cf" required error={errors.compose_file}>
                      <Input id="gl-cf" className="font-mono" placeholder="/opt/gitlab/docker-compose.yml" value={d.compose_file} onChange={(e) => upd({ compose_file: e.target.value })} aria-invalid={!!errors.compose_file} />
                    </Field>
                    <Field label="Compose service" htmlFor="gl-cs" required error={errors.compose_service}>
                      <Input id="gl-cs" className="font-mono" value={d.compose_service} onChange={(e) => upd({ compose_service: e.target.value })} aria-invalid={!!errors.compose_service} />
                    </Field>
                    <Field label="Compose project (optional)" htmlFor="gl-cp" error={errors.compose_project}>
                      <Input id="gl-cp" className="font-mono" value={d.compose_project} onChange={(e) => upd({ compose_project: e.target.value })} />
                    </Field>
                    <Field label="Project directory (optional)" htmlFor="gl-cd" error={errors.compose_project_directory}>
                      <Input id="gl-cd" className="font-mono" value={d.compose_project_directory} onChange={(e) => upd({ compose_project_directory: e.target.value })} />
                    </Field>
                  </>
                )}
                <Field label="Backup directory (inside the container)" htmlFor="gl-bp" error={errors.backup_path} hint="gitlab_rails['backup_path']; discovery reads it from gitlab.rb.">
                  <Input id="gl-bp" className="font-mono" value={d.backup_path} onChange={(e) => upd({ backup_path: e.target.value })} aria-invalid={!!errors.backup_path} />
                </Field>
                <Field label="Configuration directory (inside the container)" htmlFor="gl-cfgp" error={errors.config_path} hint="Holds gitlab.rb, gitlab-secrets.json, ssl/, trusted-certs/ and the SSH host keys.">
                  <Input id="gl-cfgp" className="font-mono" value={d.config_path} onChange={(e) => upd({ config_path: e.target.value })} aria-invalid={!!errors.config_path} />
                </Field>
              </div>
            </>
          )}

          {step === 2 && (
            <>
              <Field label="Backup strategy" htmlFor="gl-strategy" hint="copy (STRATEGY=copy) avoids 'file changed as we read it' on busy instances but needs up to the data size in extra temporary disk space.">
                <Select id="gl-strategy" value={d.strategy} onChange={(e) => upd({ strategy: e.target.value as Draft["strategy"] })}>
                  <option value="default">default (stream)</option>
                  <option value="copy">copy (recommended for busy instances)</option>
                </Select>
              </Field>
              <fieldset className="space-y-1.5">
                <legend className="text-xs font-medium">Components to skip (SKIP=)</legend>
                <p className="text-[11px] text-muted-foreground">Everything is included by default. Skipped components are recorded in the manifest and are not recoverable from this backup.</p>
                <div className="grid gap-1.5 sm:grid-cols-3">
                  {SKIP_COMPONENTS.map((c) => <Check1 key={c} id={`skip-${c}`} label={c} checked={d.skip.includes(c)} onChange={(v) => upd({ skip: v ? [...d.skip, c] : d.skip.filter((x) => x !== c) })} />)}
                </div>
              </fieldset>
              <Check1 id="gl-config" label="Capture configuration and secrets (gitlab.rb, gitlab-secrets.json, certificates, SSH host keys)" checked={d.include_config} onChange={(v) => upd({ include_config: v })} hint="GitLab's own backup does not contain them. Without gitlab-secrets.json a restored GitLab cannot decrypt stored secrets." />
              <Field label="Extra host files (one absolute path per line)" htmlFor="gl-extra" error={errors.extra_files} hint="Compose file, .env, anything else needed to rebuild the container. Archived with the configuration.">
                <Textarea id="gl-extra" rows={3} className="font-mono text-xs" value={d.extra_files} onChange={(e) => upd({ extra_files: e.target.value })} />
              </Field>
              <Field label="Consistency" htmlFor="gl-cons" hint="GitLab stays online by default. Maintenance mode is explicit and always restores the services, even after a failure.">
                <Select id="gl-cons" value={d.consistency} onChange={(e) => upd({ consistency: e.target.value as Draft["consistency"] })}>
                  <option value="none">Keep GitLab online (application-native backup)</option>
                  <option value="quiesce_workers">Maintenance window: stop puma + sidekiq during the backup</option>
                </Select>
              </Field>
              <Check1 id="gl-rm" label="Remove the generated archive from GitLab's backup directory after it is durably stored" checked={d.remove_remote_artifact} onChange={(v) => upd({ remove_remote_artifact: v })} hint="Never removed before the snapshot is stored and verified." />
              <div className="space-y-1.5">
                <h2>External dependencies</h2>
                {deps.length === 0 ? (
                  <p className="text-xs text-muted-foreground">{d.discovered ? "No external PostgreSQL, Redis, object storage, registry storage or runners were detected in GitLab's configuration." : "Run discovery on the previous step to analyse GitLab's configuration. Each backup's manifest lists the dependencies it does not cover."}</p>
                ) : (
                  <ul className="divide-y rounded-md border text-xs" aria-label="External dependencies">
                    {deps.map((x) => (
                      <li key={x.id} className="space-y-1 px-2.5 py-1.5">
                        <div className="flex flex-wrap items-center gap-2">
                          <span className="font-medium">{x.name}</span>
                          <Pill tone={x.coverage === "native" ? "success" : x.coverage === "unknown" ? "warning" : "danger"}>{x.coverage === "native" ? "included in the native backup" : x.coverage === "unknown" ? "coverage unknown" : "NOT covered"}</Pill>
                        </div>
                        <p className="text-muted-foreground">{x.note}</p>
                        {x.coverage !== "native" && <Check1 id={`ack-${x.id}`} label="This is protected by another backup" checked={d.acknowledged.includes(x.id)} onChange={(v) => upd({ acknowledged: v ? [...d.acknowledged, x.id] : d.acknowledged.filter((a) => a !== x.id) })} />}
                      </li>
                    ))}
                  </ul>
                )}
                <p className="text-[11px] text-muted-foreground">Acknowledging only silences the warning; Backup Center does not verify the other backup.</p>
              </div>
            </>
          )}

          {step === 3 && (
            <>
              <p className="text-xs">Backups are stored in the local, encrypted restic repository of this backup server ({storage.data?.mode ?? "…"}). {storage.data?.filesystem ? <>Free space: <strong>{formatBytes(storage.data.filesystem.free)}</strong> of {formatBytes(storage.data.filesystem.total)}.</> : null}</p>
              <p className="rounded-md border border-warning/40 bg-warning-soft p-2 text-xs">GitLab archives are large and change between runs, so restic deduplicates them poorly: plan for roughly one full archive per retained snapshot. This is not measured here; check the Storage page after the first runs.</p>
              <div className="space-y-1">
                <h2>Offsite repositories (optional)</h2>
                {(repos.data ?? []).length === 0 ? <p className="text-xs text-muted-foreground">No offsite repository exists yet. Add one under <Link className="underline" to="/storage/repositories">Repositories</Link>, then assign this source to it.</p> : (repos.data ?? []).map((r) => (
                  <Check1 key={r.id} id={`repo-${r.id}`} label={<>{r.name} {!r.enabled && <Pill>disabled</Pill>}</>} checked={d.repositories.includes(r.id) || !!r.assignments[savedId ?? ""]?.length}
                    disabled={!!r.assignments[savedId ?? ""]?.length} onChange={(v) => upd({ repositories: v ? [...d.repositories, r.id] : d.repositories.filter((x) => x !== r.id) })}
                    hint="Replicated after the local backup is verified. A replication failure never affects the local backup." />
                ))}
              </div>
            </>
          )}

          {step === 4 && (
            <>
              <div className="grid gap-3 sm:grid-cols-2">
                <Field label="Daily backup times" htmlFor="sch-time-0" required error={errors.times}><ScheduleTimes value={d.times} onChange={(times) => upd({ times })} /></Field>
                <Field label="Timezone" htmlFor="gl-tz">
                  <Select id="gl-tz" value={d.timezone} onChange={(e) => upd({ timezone: e.target.value })}>{timezones.map((z) => <option key={z} value={z}>{z}</option>)}</Select>
                </Field>
                <Field label="RPO (hours)" htmlFor="gl-rpo" error={errors.rpo_hours} hint="Maximum acceptable age of the newest backup. Empty = global default.">
                  <Input id="gl-rpo" inputMode="numeric" value={d.rpo_hours} onChange={(e) => upd({ rpo_hours: e.target.value })} />
                </Field>
              </div>
              <div className="grid gap-3 sm:grid-cols-4">
                {(["daily", "weekly", "monthly", "yearly"] as const).map((k) => (
                  <Field key={k} label={`Keep ${k}`} htmlFor={`gl-ret-${k}`} error={errors[`retention_${k}`]}>
                    <Input id={`gl-ret-${k}`} type="number" min={0} value={d.retention[k]} onChange={(e) => upd({ retention: { ...d.retention, [k]: Number(e.target.value) } })} />
                  </Field>
                ))}
              </div>
              <p className="text-[11px] text-muted-foreground">The last known-good backup and pinned backups are always kept; a failed run never removes the previous good backup.</p>
            </>
          )}

          {step === 5 && (
            <>
              <p className="text-xs text-muted-foreground">The checks run on the server through the worker (credentials never reach the browser). Blocking problems must be fixed; warnings do not stop a backup.</p>
              {!savedId ? (
                <Button disabled={save.isPending} onClick={() => { if (validate(0) && validate(1)) save.mutate(false); }}>
                  {save.isPending ? <Loader2 className="animate-spin" /> : <Save />} Save (disabled) and run checks
                </Button>
              ) : (
                <ConnectionTest sourceId={savedId} canTest />
              )}
            </>
          )}

          {step === 6 && (
            <>
              <dl className="grid gap-x-6 gap-y-1.5 text-xs sm:grid-cols-2" data-testid="review">
                <dt className="text-muted-foreground">Source</dt><dd>{d.name} <code>({d.id})</code></dd>
                <dt className="text-muted-foreground">Server</dt><dd className="font-mono">{d.ssh.username}@{d.ssh.host}:{d.ssh.port}</dd>
                <dt className="text-muted-foreground">Installation</dt><dd>{d.deployment === "docker" ? `docker exec ${d.container}` : `docker compose exec ${d.compose_service}`}{d.discovered ? ` · ${d.discovered.edition} ${d.discovered.version ?? ""}` : ""}</dd>
                <dt className="text-muted-foreground">Strategy</dt><dd>{d.strategy}{d.skip.length ? ` · skipping ${d.skip.join(", ")}` : ""}</dd>
                <dt className="text-muted-foreground">Consistency</dt><dd>{d.consistency === "none" ? "GitLab stays online" : "Maintenance window (puma + sidekiq stopped)"}</dd>
                <dt className="text-muted-foreground">Configuration & secrets</dt><dd>{d.include_config ? "captured" : "NOT captured"}</dd>
                <dt className="text-muted-foreground">Schedule</dt><dd>{d.times.join(", ")} {d.timezone}</dd>
                <dt className="text-muted-foreground">Retention</dt><dd>{d.retention.daily} daily · {d.retention.weekly} weekly · {d.retention.monthly} monthly · {d.retention.yearly} yearly</dd>
                <dt className="text-muted-foreground">Offsite</dt><dd>{d.repositories.length ? `${d.repositories.length} repositor${d.repositories.length === 1 ? "y" : "ies"}` : "none"}</dd>
              </dl>
              {issues.length > 0 && (
                <div className="rounded-md border border-warning/40 bg-warning-soft p-2.5 text-xs" role="status">
                  <p className="mb-1 flex items-center gap-1 font-medium text-warning"><AlertTriangle className="h-3.5 w-3.5" /> Review before enabling</p>
                  <ul className="list-disc space-y-0.5 pl-4">{issues.map((i) => <li key={i}>{i}</li>)}</ul>
                </div>
              )}
              <Check1 id="gl-enable" label="Enable this source and its schedule" checked={d.enabled} onChange={(v) => upd({ enabled: v })} hint="Unticked: it is saved disabled and only runs when you start it." />
              <p className="text-[11px] text-muted-foreground">This feature never stops GitLab unless you chose the maintenance window. A completed transfer is reported separately from a verified, restorable backup: until a restore verification passes, the backup is shown as not proven restorable.</p>
            </>
          )}
        </CardContent>
      </Card>

      {saveError != null && <ErrorPanel error={saveError} title="Could not save" />}
      <div className="flex items-center justify-between">
        <Button variant="outline" disabled={step === 0} onClick={() => setStep((s) => Math.max(0, s - 1))}><ChevronLeft /> Back</Button>
        <div className="flex items-center gap-2">
          {savedId && step === STEPS.length - 1 && <Button variant="ghost" onClick={() => navigate("/applications")}>Done</Button>}
          {step < STEPS.length - 1 ? (
            <Button onClick={next}>Next <ChevronRight /></Button>
          ) : (
            <Button disabled={save.isPending} onClick={() => { if ([0, 1, 2, 4].every((i) => validate(i))) save.mutate(d.enabled); }}>
              {save.isPending ? <Loader2 className="animate-spin" /> : <Save />} {savedId ? "Save changes" : "Save"}
            </Button>
          )}
        </div>
      </div>
    </form>
  );
}
