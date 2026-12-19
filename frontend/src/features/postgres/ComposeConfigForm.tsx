import * as React from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Loader2, Save } from "lucide-react";
import { createSource, updateSource, useInfraServers, useInfraTree, useSources } from "@/api/queries";
import type { ComposeConfigApp, Source } from "@/api/types";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Checkbox } from "@/components/ui/checkbox";
import { Input, Textarea } from "@/components/ui/input";
import { Field } from "@/components/field";
import { ErrorPanel } from "@/components/error-panel";
import { ScheduleTimes } from "@/components/schedule-times";
import { listTimezones } from "@/features/sources/schema";

const lines = (t: string) => t.split("\n").map((x) => x.trim()).filter(Boolean);
const ID_RE = /^[a-z0-9][a-z0-9_-]{0,62}$/;

export function composeErrors(d: { id: string; name: string; serverId: string; project: string; files: string[]; env: string; extra: string }, editing: boolean): Record<string, string> {
  const e: Record<string, string> = {};
  if (!ID_RE.test(d.id)) e.id = "Lower-case letters, digits, - and _";
  if (!d.name.trim()) e.name = "Required";
  if (!editing && !d.serverId) e.serverId = "Choose a registered server";
  if (!d.project) e.project = "Choose the Compose project";
  for (const [k, list] of [["files", d.files], ["env", lines(d.env)], ["extra", lines(d.extra)]] as const) {
    const bad = list.find((p) => !p.startsWith("/") || p.endsWith("/") || p.split("/").includes(".."));
    if (bad) e[k] = `Absolute FILE path required (directories are not accepted): ${bad}`;
  }
  return e;
}

/** Compose configuration backup: an explicit, reviewed list of files plus sanitised deployment metadata (never the whole project directory). */
export function ComposeConfigForm({ source }: { source?: Source }) {
  const navigate = useNavigate();
  const qc = useQueryClient();
  const [sp] = useSearchParams();
  const app = source?.config.application as ComposeConfigApp | undefined;
  const servers = useInfraServers();
  const sources = useSources();
  const [d, setD] = React.useState({
    id: source?.id ?? "", name: source?.name ?? "", serverId: sp.get("server") ?? "", project: app?.project ?? sp.get("project") ?? "", files: app?.config_files ?? [] as string[],
    env: (app?.env_files ?? []).join("\n"), extra: (app?.extra_files ?? []).join("\n"), metadata: app?.include_metadata ?? true,
    times: source?.config.schedule.times ?? ["02:00"], timezone: source?.config.schedule.timezone ?? "UTC", daily: source?.config.retention.daily ?? 7, enabled: source?.enabled ?? false,
  });
  const [errors, setErrors] = React.useState<Record<string, string>>({});
  const upd = (p: Partial<typeof d>) => setD((x) => ({ ...x, ...p }));
  const tree = useInfraTree(d.serverId || undefined, !!d.serverId);
  const project = tree.data?.compose_projects.find((p) => p.name === d.project);
  const discovered = project?.docker.config_files ?? [];
  const server = (servers.data?.items ?? []).find((s) => s.id === d.serverId);
  const connection = source ?? (sources.data ?? []).find((s) => s.id === server?.connection_source_id);
  const timezones = React.useMemo(listTimezones, []);
  React.useEffect(() => { if (project && d.files.length === 0 && !app) setD((x) => ({ ...x, files: [...(project.docker.config_files ?? [])] })); }, [project, app, d.files.length]);

  const save = useMutation({
    mutationFn: async () => {
      const c = connection!.config.ssh;
      const body = {
        config: {
          id: d.id, name: d.name.trim(), enabled: d.enabled,
          ssh: { host: c.host, port: c.port, username: c.username, strict_host_key_checking: true, connect_timeout: c.connect_timeout, remote_tmp_dir: c.remote_tmp_dir, private_key_path: c.private_key_path, known_hosts_path: c.known_hosts_path },
          application: { ...(app ?? {}), type: "compose_config", project: d.project, infra_resource_key: `cp/${d.project}`, config_files: d.files, env_files: lines(d.env), extra_files: lines(d.extra), include_metadata: d.metadata },
          schedule: { enabled: true, times: d.times, timezone: d.timezone, misfire_policy: "run_once" }, retention: { daily: d.daily, weekly: 4, monthly: 6, yearly: 1 },
        },
      };
      return source ? updateSource(source.id, body) : createSource(body);
    },
    onSuccess: () => { void qc.invalidateQueries({ queryKey: ["sources"] }); void qc.invalidateQueries({ queryKey: ["infra-summary"] }); navigate("/infrastructure"); },
  });
  return (
    <form onSubmit={(e) => e.preventDefault()} className="space-y-3" aria-label="Compose configuration backup">
      <Card>
        <CardHeader><CardTitle>Compose configuration backup</CardTitle></CardHeader>
        <CardContent className="space-y-3">
          <div className="grid gap-3 sm:grid-cols-2">
            <Field label="Source ID" htmlFor="cc-id" required error={errors.id}><Input id="cc-id" disabled={!!source} value={d.id} onChange={(e) => upd({ id: e.target.value })} /></Field>
            <Field label="Display name" htmlFor="cc-name" required error={errors.name}><Input id="cc-name" value={d.name} onChange={(e) => upd({ name: e.target.value })} /></Field>
            {!source && <Field label="Registered server" htmlFor="cc-server" required error={errors.serverId}>
              <select id="cc-server" className="h-8 w-full rounded-md border border-input bg-card px-2 text-[13px]" value={d.serverId} onChange={(e) => upd({ serverId: e.target.value, project: "" })}><option value="">Choose…</option>{(servers.data?.items ?? []).map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}</select>
            </Field>}
            <Field label="Compose project" htmlFor="cc-project" required error={errors.project}>
              <select id="cc-project" className="h-8 w-full rounded-md border border-input bg-card px-2 text-[13px]" value={d.project} onChange={(e) => upd({ project: e.target.value, files: [] })}>
                <option value="">Choose…</option>{d.project && !project && <option value={d.project}>{d.project}</option>}{(tree.data?.compose_projects ?? []).map((p) => <option key={p.key} value={p.name}>{p.name}</option>)}
              </select>
            </Field>
          </div>
          <div>
            <p className="mb-1 text-xs font-medium">Configuration files (compose files and overrides discovered for the project)</p>
            {discovered.length === 0 && d.files.length === 0 && <p className="text-xs text-muted-foreground">Select a project to see its files, or run discovery first.</p>}
            {[...new Set([...discovered, ...d.files])].map((f) => (
              <label key={f} className="flex items-center gap-2 py-0.5 text-xs"><Checkbox checked={d.files.includes(f)} onCheckedChange={(c) => upd({ files: c === true ? [...d.files, f] : d.files.filter((x) => x !== f) })} aria-label={`Include ${f}`} /><code>{f}</code></label>
            ))}
            {errors.files && <p role="alert" className="text-xs text-danger">{errors.files}</p>}
          </div>
          <Field label="Environment files you approve (one absolute path per line)" htmlFor="cc-env" error={errors.env} hint="May contain secrets: stored in the encrypted repository, flagged as sensitive, downloads need an explicit acknowledgement. Nothing is added automatically."><Textarea id="cc-env" rows={2} className="font-mono text-xs" value={d.env} onChange={(e) => upd({ env: e.target.value })} /></Field>
          <Field label="Other approved configuration files (one per line)" htmlFor="cc-extra" error={errors.extra}><Textarea id="cc-extra" rows={2} className="font-mono text-xs" value={d.extra} onChange={(e) => upd({ extra: e.target.value })} /></Field>
          <div className="flex items-start gap-2"><Checkbox id="cc-meta" checked={d.metadata} onCheckedChange={(c) => upd({ metadata: c === true })} className="mt-0.5" /><label htmlFor="cc-meta" className="text-xs">Record deployment metadata<span className="block text-[11px] text-muted-foreground">Images, tags, digests, mounts, networks and environment variable <em>names</em>. Variable values are never read or stored. The project directory is never copied and the configuration is never rendered (no secret expansion).</span></label></div>
          <div className="grid gap-3 sm:grid-cols-3">
            <Field label="Daily backup times" htmlFor="sch-time-0"><ScheduleTimes value={d.times} onChange={(times) => upd({ times })} /></Field>
            <Field label="Timezone" htmlFor="cc-tz"><select id="cc-tz" className="h-8 w-full rounded-md border border-input bg-card px-2 text-[13px]" value={d.timezone} onChange={(e) => upd({ timezone: e.target.value })}>{timezones.map((z) => <option key={z} value={z}>{z}</option>)}</select></Field>
            <Field label="Keep daily" htmlFor="cc-keep"><Input id="cc-keep" type="number" min={0} value={d.daily} onChange={(e) => upd({ daily: Number(e.target.value) })} /></Field>
          </div>
          <div className="flex items-start gap-2"><Checkbox id="cc-en" checked={d.enabled} onCheckedChange={(c) => upd({ enabled: c === true })} className="mt-0.5" /><label htmlFor="cc-en" className="text-xs">Enable the schedule now<span className="block text-[11px] text-muted-foreground">Unticked, it is saved disabled.</span></label></div>
          {save.isError && <ErrorPanel error={save.error} title="Could not save" />}
          <Button disabled={save.isPending || !connection} onClick={() => { const e = composeErrors({ ...d, files: d.files }, !!source); setErrors(e); if (Object.keys(e).length === 0) save.mutate(); }}>{save.isPending ? <Loader2 className="animate-spin" /> : <Save />} {source ? "Save changes" : "Save"}</Button>
        </CardContent>
      </Card>
    </form>
  );
}
