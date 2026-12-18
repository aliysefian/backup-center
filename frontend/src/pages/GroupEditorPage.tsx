import * as React from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Loader2, Plus, Save, Trash2, Wand2 } from "lucide-react";
import { api } from "@/api/client";
import { saveGroup, useGroup, useInfraCoverage, useInfraTree, useSources } from "@/api/queries";
import type { InfraCoverage } from "@/api/types";
import { PageHeader } from "@/components/page-header";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { Field } from "@/components/field";
import { ErrorPanel } from "@/components/error-panel";
import { ScheduleTimes } from "@/components/schedule-times";
import { useDocumentTitle } from "@/hooks/useDocumentTitle";

const ROLES = ["database", "files", "compose_config", "application", "other"];
interface Comp { source_id: string; label: string; role: string; required: boolean; depends_on: string[] }

export function roleFor(method: string | null, kind: string): string {
  if (kind === "postgresql_logical" || kind === "postgresql" || method === "postgresql_logical") return "database";
  if (kind === "compose_config" || method === "compose_config") return "compose_config";
  if (kind.startsWith("application") || (method ?? "").startsWith("application")) return "application";
  return "files";
}

/** Components that already protect something of a Compose project: derived from the coverage of its resources (real configuration, not names). */
export function suggest(cov: InfraCoverage | undefined, prefixes: string[]): Comp[] {
  const seen = new Map<string, Comp>();
  for (const [key, v] of Object.entries(cov?.resources ?? {})) {
    if (!prefixes.some((p) => key === p || key.startsWith(p))) continue;
    for (const b of v.by) if (!seen.has(b.source_id)) seen.set(b.source_id, { source_id: b.source_id, label: b.name, role: roleFor(v.method, b.kind), required: true, depends_on: [] });
  }
  return [...seen.values()].sort((a, b) => ROLES.indexOf(a.role) - ROLES.indexOf(b.role));
}

export default function GroupEditorPage() {
  const { id } = useParams();
  const [sp] = useSearchParams();
  const navigate = useNavigate();
  const qc = useQueryClient();
  const sources = useSources();
  const existing = useGroup(id);
  useDocumentTitle(id ? "Edit backup group" : "New backup group");
  const server = sp.get("server") ?? "";
  const project = sp.get("project") ?? "";
  const tree = useInfraTree(server || undefined, !!server);
  const cov = useInfraCoverage(server || undefined, !!server);
  const [d, setD] = React.useState({ id: id ?? "", name: project ? `${project}` : "", description: "", enabled: true, scheduleOn: false, times: ["03:00"], timezone: "UTC", reuse: 0, server_id: server, compose_project: project });
  const [comps, setComps] = React.useState<Comp[]>([]);
  const upd = (p: Partial<typeof d>) => setD((x) => ({ ...x, ...p }));
  React.useEffect(() => {
    const g = existing.data;
    if (!g) return;
    setD({ id: g.id, name: g.name, description: g.description, enabled: g.enabled, scheduleOn: !!g.schedule.enabled, times: g.schedule.times ?? ["03:00"], timezone: g.schedule.timezone ?? "UTC", reuse: g.options.reuse_recent_minutes ?? 0, server_id: g.server_id ?? "", compose_project: g.compose_project ?? "" });
    const byId = Object.fromEntries(g.components.map((c) => [c.id, c.source_id]));
    setComps(g.components.map((c) => ({ source_id: c.source_id, label: c.label, role: c.role, required: c.required, depends_on: c.depends_on.map((x) => byId[x]) })));
  }, [existing.data]);
  const doSuggest = () => {
    const proj = tree.data?.compose_projects.find((p) => p.name === project);
    const prefixes = proj ? [proj.key, ...proj.services.flatMap((s) => [s.key, ...s.containers.map((c) => c.key), ...s.postgres.flatMap((p) => [p.key, ...(tree.data?.postgres_instances.find((i) => i.key === p.key)?.databases.map((x) => x.key) ?? [])])]), ...proj.volumes.map((v) => v.key)] : [];
    setComps((cur) => [...cur, ...suggest(cov.data, prefixes).filter((s) => !cur.some((c) => c.source_id === s.source_id))]);
  };
  const body = () => ({
    id: d.id, name: d.name, description: d.description, server_id: d.server_id || null, compose_project: d.compose_project || null, enabled: d.enabled, reuse_recent_minutes: d.reuse,
    schedule: d.scheduleOn ? { enabled: true, times: d.times, timezone: d.timezone, misfire_policy: "run_once" } : null,
    components: comps.map((c) => ({ source_id: c.source_id, label: c.label || undefined, role: c.role, required: c.required, depends_on: c.depends_on })),
  });
  const save = useMutation({ mutationFn: () => saveGroup(id ?? null, body()), onSuccess: (g) => { void qc.invalidateQueries({ queryKey: ["groups"] }); navigate(`/groups/${g.id}`); } });
  const free = (sources.data ?? []).filter((s) => !comps.some((c) => c.source_id === s.id));
  const [add, setAdd] = React.useState("");
  void api;
  return (
    <div className="mx-auto max-w-4xl space-y-3">
      <PageHeader title={id ? "Edit backup group" : "New backup group"} description={<>Components reference existing sources; nothing is duplicated. <Link to="/groups" className="underline">Back to groups</Link></>} />
      <Card>
        <CardContent className="space-y-3 pt-3">
          <div className="grid gap-3 sm:grid-cols-2">
            <Field label="Group ID" htmlFor="g-id" required><Input id="g-id" disabled={!!id} value={d.id} onChange={(e) => upd({ id: e.target.value })} placeholder="sport-production" /></Field>
            <Field label="Name" htmlFor="g-name" required><Input id="g-name" value={d.name} onChange={(e) => upd({ name: e.target.value })} /></Field>
            <Field label="Description" htmlFor="g-desc"><Input id="g-desc" value={d.description} onChange={(e) => upd({ description: e.target.value })} /></Field>
            <Field label="Reuse a backup finished within (minutes)" htmlFor="g-reuse" hint="0 = always run. A component whose source already completed a backup that recently is reused instead of backed up again."><Input id="g-reuse" type="number" min={0} value={d.reuse} onChange={(e) => upd({ reuse: Number(e.target.value) })} /></Field>
          </div>
          <div className="flex items-start gap-2"><Checkbox id="g-sched" checked={d.scheduleOn} onCheckedChange={(c) => upd({ scheduleOn: c === true })} className="mt-0.5" /><label htmlFor="g-sched" className="text-xs">Run this group on a schedule<span className="block text-[11px] text-muted-foreground">Components with their own schedule keep it; a running backup of the same source is adopted, never duplicated.</span></label></div>
          {d.scheduleOn && <Field label="Daily times" htmlFor="sch-time-0"><ScheduleTimes value={d.times} onChange={(times) => upd({ times })} /></Field>}
          <div className="flex items-center justify-between"><h2>Components</h2><div className="flex gap-2">{server && project && <Button size="sm" variant="outline" onClick={doSuggest}><Wand2 /> Suggest from project {project}</Button>}</div></div>
          {comps.length === 0 && <p className="text-xs text-muted-foreground">No components yet. A group needs at least one. Create missing sources first: <Link className="underline" to="/sources/new/postgresql">PostgreSQL</Link> · <Link className="underline" to="/sources/new/compose">Compose configuration</Link> · <Link className="underline" to="/sources/new">files</Link>.</p>}
          <ul className="space-y-2">
            {comps.map((c, i) => (
              <li key={c.source_id} className="space-y-2 rounded-md border p-2.5 text-xs" data-testid="editor-component">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="w-6 text-muted-foreground">{i + 1}.</span>
                  <Input aria-label={`Label of ${c.source_id}`} className="max-w-[16rem]" value={c.label} onChange={(e) => setComps(comps.map((x, j) => (j === i ? { ...x, label: e.target.value } : x)))} />
                  <code className="text-muted-foreground">{c.source_id}</code>
                  <select aria-label={`Role of ${c.source_id}`} className="h-8 rounded-md border border-input bg-card px-2" value={c.role} onChange={(e) => setComps(comps.map((x, j) => (j === i ? { ...x, role: e.target.value } : x)))}>{ROLES.map((r) => <option key={r}>{r}</option>)}</select>
                  <label className="flex items-center gap-1.5"><Checkbox checked={c.required} onCheckedChange={(v) => setComps(comps.map((x, j) => (j === i ? { ...x, required: v === true } : x)))} aria-label={`${c.source_id} is required`} /> required</label>
                  <Button size="icon" variant="ghost" aria-label={`Remove ${c.source_id}`} className="ml-auto" onClick={() => setComps(comps.filter((_, j) => j !== i).map((x) => ({ ...x, depends_on: x.depends_on.filter((s) => s !== c.source_id) })))}><Trash2 /></Button>
                </div>
                {i > 0 && (
                  <div className="flex flex-wrap items-center gap-2"><span className="text-muted-foreground">runs after:</span>
                    {comps.filter((_, j) => j !== i).map((o) => <label key={o.source_id} className="flex items-center gap-1"><Checkbox checked={c.depends_on.includes(o.source_id)} onCheckedChange={(v) => setComps(comps.map((x, j) => (j === i ? { ...x, depends_on: v === true ? [...x.depends_on, o.source_id] : x.depends_on.filter((s) => s !== o.source_id) } : x)))} aria-label={`${c.source_id} depends on ${o.source_id}`} /> {o.label || o.source_id}</label>)}
                  </div>
                )}
              </li>
            ))}
          </ul>
          <div className="flex items-center gap-2">
            <select aria-label="Add a source" className="h-8 rounded-md border border-input bg-card px-2 text-xs" value={add} onChange={(e) => setAdd(e.target.value)}><option value="">Add a source…</option>{free.map((s) => <option key={s.id} value={s.id}>{s.name} ({s.id})</option>)}</select>
            <Button size="sm" variant="outline" disabled={!add} onClick={() => { const s = (sources.data ?? []).find((x) => x.id === add); if (s) { setComps([...comps, { source_id: s.id, label: s.name, role: s.config.application?.type === "postgresql_logical" || s.config.postgresql ? "database" : s.config.application?.type === "compose_config" ? "compose_config" : s.config.application ? "application" : "files", required: true, depends_on: [] }]); setAdd(""); } }}><Plus /> Add</Button>
          </div>
          {save.isError && <ErrorPanel error={save.error} title="Could not save" />}
          <Button disabled={save.isPending || !d.id || !d.name || comps.length === 0} onClick={() => save.mutate()}>{save.isPending ? <Loader2 className="animate-spin" /> : <Save />} Save group</Button>
        </CardContent>
      </Card>
    </div>
  );
}
