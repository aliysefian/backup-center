import * as React from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Check, ChevronLeft, ChevronRight, Download, Loader2, Plus, Trash2 } from "lucide-react";
import { approveExportHostKey, createExportSources, exportConfigTemplate, exportDiscoverServer, exportImportSource, isActiveState, registerExportServer, scanExportHostKey, useExportServer, useExportSetup, useJob } from "@/api/queries";
import { useAuth } from "@/lib/auth";
import { PageHeader } from "@/components/page-header";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { Field } from "@/components/field";
import { CopyButton } from "@/components/copy-button";
import { ErrorPanel } from "@/components/error-panel";
import { ConnectionTest } from "@/features/sources/ConnectionTest";
import { configErrors, emptyConfigDraft, toRequest, type ConfigDraft } from "@/features/export/configDraft";
import { useDocumentTitle } from "@/hooks/useDocumentTitle";

export const STEPS = ["Register the server", "SSH key", "Install on the server", "Proposed configuration", "Approve the host key", "Test SFTP", "Discover exports", "Import the first backup"] as const;

function Cmd({ text }: { text: string }) {
  return <div className="flex items-start gap-1"><pre className="flex-1 overflow-x-auto rounded bg-muted p-2 font-mono text-[11px]">{text}</pre><CopyButton value={text} label="Copy" /></div>;
}

export default function ExportWizardPage() {
  const { serverId } = useParams();
  useDocumentTitle("Register a read-only export server");
  const { can } = useAuth();
  const navigate = useNavigate();
  const qc = useQueryClient();
  const [step, setStep] = React.useState(serverId ? 1 : 0);
  const srv = useExportServer(serverId);
  const setup = useExportSetup(serverId, !!serverId && can("admin"));
  const [f, setF] = React.useState({ id: "", name: "", host: "", port: 22, username: "backup-export", production_server_id: "", allowed_from: "" });
  const reg = useMutation({
    mutationFn: () => registerExportServer({ id: f.id.trim(), name: f.name.trim(), host: f.host.trim(), port: f.port, username: f.username.trim(), ...(f.production_server_id ? { production_server_id: f.production_server_id.trim() } : {}), ...(f.allowed_from ? { allowed_from: f.allowed_from.trim() } : {}) }),
    onSuccess: (r) => { void qc.invalidateQueries({ queryKey: ["export-servers"] }); navigate(`/export/${r.server_id}/setup`); setStep(1); },
  });
  const regErrors: Record<string, string> = {};
  if (!/^[a-z0-9][a-z0-9_-]{0,39}$/.test(f.id)) regErrors.id = "Lower-case letters, digits, - and _";
  if (!f.name.trim()) regErrors.name = "Required";
  if (!/^[A-Za-z0-9.-]+$/.test(f.host) || f.host.startsWith("-")) regErrors.host = "A host name or IP address";

  const [cfg, setCfg] = React.useState<ConfigDraft>(emptyConfigDraft());
  const [yamlText, setYamlText] = React.useState("");
  const tpl = useMutation({ mutationFn: () => exportConfigTemplate(serverId!, toRequest(cfg)), onSuccess: (r) => setYamlText(r.yaml) });
  const cfgErrs = configErrors(cfg);

  const [scan, setScan] = React.useState<{ type: string; fingerprint: string }[] | null>(null);
  const [typed, setTyped] = React.useState("");
  const doScan = useMutation({ mutationFn: () => scanExportHostKey(serverId!), onSuccess: (r) => setScan(r.keys) });
  const approve = useMutation({ mutationFn: (replace: boolean) => approveExportHostKey(serverId!, typed.trim(), replace), onSuccess: () => { void qc.invalidateQueries({ queryKey: ["export-server", serverId] }); } });

  const [jobId, setJobId] = React.useState<string>();
  const disc = useMutation({ mutationFn: () => exportDiscoverServer(serverId!), onSuccess: (j) => setJobId(j.id) });
  const job = useJob(jobId);
  const running = !!jobId && (!job.data || isActiveState(job.data.state));
  const [pick, setPick] = React.useState<string[]>([]);
  const make = useMutation({ mutationFn: () => createExportSources(serverId!, pick), onSuccess: () => { void qc.invalidateQueries({ queryKey: ["export-server", serverId] }); setPick([]); } });
  const imp = useMutation({ mutationFn: (id: string) => exportImportSource(id) });

  const s = srv.data;
  const inventory = s?.inventory?.sources ?? [];
  if (!can("admin")) return <div className="p-4 text-sm">Only administrators can register servers.</div>;
  return (
    <div className="mx-auto max-w-3xl space-y-3">
      <PageHeader title="Read-only Backup Export: setup" description="The production server will generate its own backups; Backup Center only downloads the finished ones over read-only SFTP. Nothing in this wizard asks for administrator credentials of the production server." />
      <ol className="flex flex-wrap gap-1 text-[11px]" aria-label="Setup steps">
        {STEPS.map((t, i) => (
          <li key={t}><button type="button" disabled={i > 0 && !serverId} onClick={() => setStep(i)} className={`rounded-full border px-2 py-0.5 ${i === step ? "border-primary bg-primary/10 font-medium" : "text-muted-foreground"}`} aria-current={i === step ? "step" : undefined}>{i + 1}. {t}</button></li>
        ))}
      </ol>
      <Card>
        <CardHeader><CardTitle>{STEPS[step]}</CardTitle><span className="text-[11px] text-muted-foreground">Step {step + 1} of {STEPS.length}</span></CardHeader>
        <CardContent className="space-y-3 text-xs">
          {step === 0 && (
            <>
              <div className="grid gap-3 sm:grid-cols-2">
                <Field label="Server id" htmlFor="x-id" required error={regErrors.id} hint="Permanent identifier, e.g. prod1"><Input id="x-id" value={f.id} onChange={(e) => setF({ ...f, id: e.target.value })} /></Field>
                <Field label="Name" htmlFor="x-name" required error={regErrors.name}><Input id="x-name" value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} /></Field>
                <Field label="Host name or IP" htmlFor="x-host" required error={regErrors.host}><Input id="x-host" value={f.host} onChange={(e) => setF({ ...f, host: e.target.value })} /></Field>
                <Field label="SSH port" htmlFor="x-port"><Input id="x-port" type="number" value={f.port} onChange={(e) => setF({ ...f, port: Number(e.target.value) })} /></Field>
                <Field label="Export account" htmlFor="x-user" hint="The dedicated, shell-less account the installer creates"><Input id="x-user" value={f.username} onChange={(e) => setF({ ...f, username: e.target.value })} /></Field>
                <Field label="server_id in the toolkit configuration" htmlFor="x-psid" hint="Defaults to the server id above; it must match /etc/backup-export/config.yaml"><Input id="x-psid" value={f.production_server_id} onChange={(e) => setF({ ...f, production_server_id: e.target.value })} /></Field>
                <Field label="Pin the key to this address (optional)" htmlFor="x-from" hint="The address Backup Center connects from, e.g. 203.0.113.10. Recommended."><Input id="x-from" value={f.allowed_from} onChange={(e) => setF({ ...f, allowed_from: e.target.value })} /></Field>
              </div>
              {reg.isError && <ErrorPanel error={reg.error} compact />}
              <Button disabled={Object.keys(regErrors).length > 0 || reg.isPending} onClick={() => reg.mutate()}>{reg.isPending ? <Loader2 className="animate-spin" /> : <Plus />} Register and generate a key</Button>
            </>
          )}
          {step === 1 && setup.data && (
            <>
              <p>A key pair was generated for <strong>this server only</strong>. The private key stays in Backup Center (it is never shown). Only the public key goes to the production server.</p>
              <div><p className="font-medium">Public key</p><Cmd text={setup.data.public_key} /></div>
              <p>Fingerprint: <code>{setup.data.key_fingerprint}</code></p>
              <p className="text-muted-foreground">Even if this key is stolen, the production server only allows read-only SFTP inside a locked directory for it: no commands, no Docker, no uploads, no deletions.</p>
            </>
          )}
          {step === 2 && setup.data && (
            <ol className="space-y-2">
              {setup.data.steps.map((st, i) => <li key={st.title}><p className="font-medium">{i + 1}. {st.title}</p><Cmd text={st.commands.join("\n")} />{st.note && <p className="text-muted-foreground">{st.note}</p>}</li>)}
            </ol>
          )}
          {step === 3 && (
            <>
              <p>Tell the wizard what the production server should back up. It proposes a configuration file; <strong>you</strong> review it and install it on the server. Backup Center never uploads or applies it.</p>
              <ConfigBuilder value={cfg} onChange={setCfg} />
              {cfgErrs.length > 0 && <ul className="list-disc pl-4 text-warning">{cfgErrs.map((e) => <li key={e}>{e}</li>)}</ul>}
              {tpl.isError && <ErrorPanel error={tpl.error} compact />}
              <Button disabled={cfgErrs.length > 0 || tpl.isPending} onClick={() => tpl.mutate()}>Generate the proposed configuration</Button>
              {yamlText && <div className="space-y-1"><Cmd text={yamlText} /><Button size="sm" variant="outline" onClick={() => { const a = document.createElement("a"); a.href = URL.createObjectURL(new Blob([yamlText], { type: "text/yaml" })); a.download = "config.yaml"; a.click(); }}><Download /> Download config.yaml</Button></div>}
            </>
          )}
          {step === 4 && (
            <>
              <p>Backup Center never trusts a server it has not been told to trust. Read the host key fingerprint <strong>on the production server</strong> and type it here:</p>
              <Cmd text="ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub" />
              <div className="flex flex-wrap items-center gap-2"><Button variant="outline" disabled={doScan.isPending} onClick={() => doScan.mutate()}>Show what the server presents now</Button>{scan && <span>{scan.length === 0 ? "no host key presented" : scan.map((k) => `${k.type} ${k.fingerprint}`).join(" · ")}</span>}</div>
              <Field label="Fingerprint you verified on the server" htmlFor="x-fp" hint="SHA256:… The server is trusted only if it presents exactly this key."><Input id="x-fp" value={typed} onChange={(e) => setTyped(e.target.value)} /></Field>
              {s?.host_key_approved && <p className="text-success">A host key is already approved. Approving again replaces it and is audited.</p>}
              {approve.isError && <ErrorPanel error={approve.error} compact />}
              {approve.isSuccess && <p className="flex items-center gap-1 text-success"><Check className="h-3 w-3" /> Host key approved.</p>}
              <Button disabled={!/^SHA256:/.test(typed.trim()) || approve.isPending} onClick={() => approve.mutate(!!s?.host_key_approved)}>Approve this host key</Button>
            </>
          )}
          {step === 5 && s && (
            <>
              <p>Tests SFTP authentication, the pinned host key, the export directory and the published status. No command is run on the server.</p>
              <ConnectionTest sourceId={s.connection_source_id} canTest={s.host_key_approved} />
              {!s.host_key_approved && <p className="text-warning">Approve the host key first (step 5).</p>}
            </>
          )}
          {step === 6 && (
            <>
              <p>Reads what the server published: its inventory and the finished exports. Nothing is generated or changed on the server.</p>
              <Button disabled={disc.isPending || running || !s?.host_key_approved} onClick={() => disc.mutate()}>{running ? <Loader2 className="animate-spin" /> : null} Discover exports now</Button>
              {job.data && !running && <p>{job.data.state === "COMPLETED" ? "Discovery finished." : <span className="text-danger">Discovery {job.data.state.toLowerCase()}.</span>}</p>}
              {inventory.length === 0 ? <p className="text-muted-foreground">No inventory yet: run the toolkit on the server (`backup-export run --source …`, then `backup-export status`).</p> : (
                <ul className="space-y-1">
                  {inventory.map((x) => {
                    const done = s?.sources.some((y) => y.export_source_id === x.id);
                    return <li key={x.id} className="flex items-center gap-2">{done ? <Check className="h-3 w-3 text-success" /> : <Checkbox aria-label={`Import ${x.id}`} checked={pick.includes(x.id)} onCheckedChange={(v) => setPick(v === true ? [...pick, x.id] : pick.filter((y) => y !== x.id))} />}<span className="font-medium">{x.id}</span><span className="text-muted-foreground">{x.provider} · {x.available_exports} export(s) available</span></li>;
                  })}
                </ul>
              )}
              {make.isError && <ErrorPanel error={make.error} compact />}
              {pick.length > 0 && <Button disabled={make.isPending} onClick={() => make.mutate()}>Create import sources ({pick.length})</Button>}
            </>
          )}
          {step === 7 && (
            <>
              <p>Import the first completed export of each source. Backup Center downloads it, verifies its checksum and structure, and stores it like any other backup.</p>
              {(s?.sources ?? []).length === 0 && <p className="text-muted-foreground">No import sources yet (step 7).</p>}
              <ul className="space-y-1">
                {(s?.sources ?? []).map((x) => <li key={x.source_id} className="flex items-center gap-2"><Link className="font-medium text-primary underline" to={`/export/sources/${x.source_id}`}>{x.export_source_id}</Link><Button size="sm" disabled={imp.isPending || x.evaluation.pending === 0} onClick={() => imp.mutate(x.source_id)}>Import now</Button><span className="text-muted-foreground">{x.evaluation.pending} waiting</span></li>)}
              </ul>
              {imp.isError && <ErrorPanel error={imp.error} compact />}
              {serverId && <Button variant="outline" asChild><Link to={`/export/${serverId}`}>Go to the server page</Link></Button>}
            </>
          )}
        </CardContent>
      </Card>
      <div className="flex justify-between">
        <Button variant="outline" disabled={step === 0} onClick={() => setStep((x) => Math.max(0, x - 1))}><ChevronLeft /> Back</Button>
        {step > 0 && step < STEPS.length - 1 && <Button onClick={() => setStep((x) => x + 1)}>Next <ChevronRight /></Button>}
      </div>
    </div>
  );
}

function ConfigBuilder({ value, onChange }: { value: ConfigDraft; onChange: (d: ConfigDraft) => void }) {
  const set = <K extends keyof ConfigDraft>(k: K, v: ConfigDraft[K]) => onChange({ ...value, [k]: v });
  return (
    <div className="space-y-3">
      <section aria-label="PostgreSQL">
        <div className="flex items-center justify-between"><h3 className="font-medium">PostgreSQL (Docker Compose)</h3><Button size="sm" variant="outline" onClick={() => set("postgresql", [...value.postgresql, { id: "", project: "", service: "postgres", username: "backup_user", databases: "", credential_ref: "" }])}><Plus /> Add instance</Button></div>
        {value.postgresql.map((p, i) => (
          <div key={i} className="mt-1 grid gap-2 rounded border p-2 sm:grid-cols-3" data-testid="cfg-pg">
            {(["id", "project", "service", "username", "credential_ref"] as const).map((k) => <Input key={k} aria-label={`PostgreSQL ${i + 1} ${k}`} placeholder={k} value={p[k]} onChange={(e) => set("postgresql", value.postgresql.map((x, j) => (j === i ? { ...x, [k]: e.target.value } : x)))} />)}
            <Input aria-label={`PostgreSQL ${i + 1} databases`} placeholder="databases, comma separated (explicit)" value={p.databases} onChange={(e) => set("postgresql", value.postgresql.map((x, j) => (j === i ? { ...x, databases: e.target.value } : x)))} />
            <Button size="icon" variant="ghost" aria-label={`Remove PostgreSQL ${i + 1}`} onClick={() => set("postgresql", value.postgresql.filter((_, j) => j !== i))}><Trash2 /></Button>
          </div>
        ))}
      </section>
      <section aria-label="Files">
        <div className="flex items-center justify-between"><h3 className="font-medium">Approved files and directories</h3><Button size="sm" variant="outline" onClick={() => set("files", [...value.files, { id: "", path: "" }])}><Plus /> Add path</Button></div>
        {value.files.map((x, i) => (
          <div key={i} className="mt-1 flex gap-2" data-testid="cfg-file">
            <Input aria-label={`Files ${i + 1} id`} placeholder="id" value={x.id} onChange={(e) => set("files", value.files.map((y, j) => (j === i ? { ...y, id: e.target.value } : y)))} />
            <Input aria-label={`Files ${i + 1} path`} placeholder="/opt/app/media" value={x.path} onChange={(e) => set("files", value.files.map((y, j) => (j === i ? { ...y, path: e.target.value } : y)))} />
            <Button size="icon" variant="ghost" aria-label={`Remove files ${i + 1}`} onClick={() => set("files", value.files.filter((_, j) => j !== i))}><Trash2 /></Button>
          </div>
        ))}
      </section>
      <section aria-label="GitLab">
        <div className="flex items-center justify-between"><h3 className="font-medium">GitLab (Docker Compose)</h3><Button size="sm" variant="outline" onClick={() => set("gitlab", [...value.gitlab, { id: "", project: "", service: "gitlab" }])}><Plus /> Add GitLab</Button></div>
        {value.gitlab.map((g, i) => (
          <div key={i} className="mt-1 flex gap-2">
            {(["id", "project", "service"] as const).map((k) => <Input key={k} aria-label={`GitLab ${i + 1} ${k}`} placeholder={k} value={g[k]} onChange={(e) => set("gitlab", value.gitlab.map((y, j) => (j === i ? { ...y, [k]: e.target.value } : y)))} />)}
            <Button size="icon" variant="ghost" aria-label={`Remove GitLab ${i + 1}`} onClick={() => set("gitlab", value.gitlab.filter((_, j) => j !== i))}><Trash2 /></Button>
          </div>
        ))}
      </section>
    </div>
  );
}
