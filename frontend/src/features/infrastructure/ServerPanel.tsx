import * as React from "react";
import { Link } from "react-router-dom";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Boxes, ChevronDown, ChevronRight, Database, HardDrive, History, Loader2, RefreshCw, Server, Settings2 } from "lucide-react";
import { discoverServer, patchResource, useInfraCoverage, useInfraRuns, useInfraTree } from "@/api/queries";
import type { Coverage, InfraNode, InfraServer, InfraTree } from "@/api/types";
import { useAuth } from "@/lib/auth";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Pill, StatusBadge } from "@/components/status";
import { Time } from "@/components/time";
import { ErrorPanel } from "@/components/error-panel";
import { formatBytes, humanize } from "@/lib/format";
import { cn } from "@/lib/utils";
import { CoverageChip, MethodText } from "./coverage";
import { PolicyDialog } from "./PolicyDialog";

export function matches(n: InfraNode, q: string): boolean {
  if (!q) return true;
  const hay = [n.name, n.key, n.docker?.image, ...(n.docker?.images ?? [])].filter(Boolean).join(" ").toLowerCase();
  return hay.includes(q.toLowerCase());
}

function Missing({ n }: { n: InfraNode }) {
  return n.status === "missing" ? <Pill tone="warning" className="ml-1">missing since <Time value={n.missing_since} /></Pill> : null;
}

function Row({ n, cov, children, icon, link, actions }: { n: InfraNode; cov: Record<string, Coverage>; children?: React.ReactNode; icon?: React.ReactNode; link?: string; actions?: React.ReactNode }) {
  const c = cov[n.key];
  return (
    <div className={cn("flex flex-wrap items-center gap-x-2 gap-y-1 py-1", n.status === "missing" && "opacity-60")} data-testid={`infra-${n.kind}`} data-key={n.key}>
      {icon}
      {link ? <Link to={link} className="font-medium text-primary hover:underline">{n.name}</Link> : <span className="font-medium">{n.name}</span>}
      <Missing n={n} />
      {children}
      <span className="ml-auto flex items-center gap-1.5">
        <MethodText coverage={c} />
        <CoverageChip coverage={n.excluded ? { status: "excluded", method: null, by: [], notes: ["intentionally excluded"] } : c} />
        {actions}
      </span>
    </div>
  );
}

function ExcludeButton({ n }: { n: InfraNode }) {
  const { can } = useAuth();
  const qc = useQueryClient();
  const m = useMutation({ mutationFn: () => patchResource(n.id, !n.excluded), onSuccess: () => { void qc.invalidateQueries({ queryKey: ["infra-tree"] }); void qc.invalidateQueries({ queryKey: ["infra-coverage"] }); void qc.invalidateQueries({ queryKey: ["infra-summary"] }); } });
  if (!can("admin")) return null;
  return <Button size="sm" variant="ghost" className="h-6 px-1.5 text-[11px]" disabled={m.isPending} onClick={() => m.mutate()}>{n.excluded ? "Include" : "Exclude"}</Button>;
}

function Tree({ tree, cov, q, server }: { tree: InfraTree; cov: Record<string, Coverage>; q: string; server: InfraServer }) {
  const { can } = useAuth();
  const stateChip = (n: InfraNode) => <StatusBadge kind="health" value={n.docker?.state === "running" ? (n.docker?.health === "unhealthy" ? "degraded" : "ok") : "unreachable"} title={`${n.docker?.state ?? ""} ${n.docker?.health ?? ""}`} />;
  const pgLink = (pg: InfraNode) => `/infrastructure/${server.id}/postgres/${pg.id}`;
  return (
    <div className="space-y-3" data-testid="infra-tree">
      {tree.compose_projects.map((p) => {
        const services = p.services.filter((sv) => matches(sv, q) || matches(p, q) || sv.containers.some((c) => matches(c, q)));
        if (!services.length && !matches(p, q)) return null;
        return (
          <details key={p.key} open className="rounded-md border" data-testid="compose-project">
            <summary className="flex cursor-pointer flex-wrap items-center gap-2 px-2.5 py-1.5">
              <Boxes className="h-4 w-4 text-muted-foreground" />
              <span className="font-semibold">{p.name}</span>
              <Pill>Compose project</Pill>
              <Missing n={p} />
              <span className="text-[11px] text-muted-foreground">{(p.docker.config_files ?? []).map((f) => f.split("/").pop()).join(", ")}{p.docker.working_dir ? ` · ${p.docker.working_dir}` : ""}</span>
              <span className="ml-auto flex items-center gap-1.5">
                <span className="text-[11px] text-muted-foreground">configuration:</span>
                <CoverageChip coverage={cov[p.key] ? { ...cov[p.key], status: cov[p.key].config ?? "unknown" } : undefined} />
                <CoverageChip coverage={n_excl(p) ?? cov[p.key]} />
                {can("admin") && <Button asChild size="sm" variant="ghost" className="h-6 px-1.5 text-[11px]"><Link to={`/groups/new?server=${server.id}&project=${encodeURIComponent(p.name)}`}>Create group</Link></Button>}
                <ExcludeButton n={p} />
              </span>
            </summary>
            <div className="divide-y border-t px-2.5">
              {services.map((sv) => (
                <div key={sv.key} className="py-1" data-testid="infra-service">
                  <Row n={sv} cov={cov} icon={<Server className="h-3.5 w-3.5 text-muted-foreground" />}>
                    <span className="text-xs text-muted-foreground">{sv.docker.replicas} replica(s) · {(sv.docker.images ?? []).join(", ")}</span>
                  </Row>
                  <div className="ml-5">
                    {sv.containers.map((c) => (
                      <Row key={c.key} n={c} cov={cov} actions={<ExcludeButton n={c} />}>
                        {stateChip(c)}
                        <span className="font-mono text-[11px] text-muted-foreground" title={(c.docker.image_digests ?? []).join("\n")}>{c.docker.image}</span>
                      </Row>
                    ))}
                    {sv.postgres.map((pg) => (
                      <Row key={pg.key} n={pg} cov={cov} icon={<Database className="h-3.5 w-3.5 text-info" />} link={pgLink(pg)} actions={<ExcludeButton n={pg} />}>
                        <Pill tone={pg.pg?.status === "confirmed" ? "success" : "warning"}>{pg.pg?.status === "confirmed" ? `PostgreSQL ${String(pg.pg.server_version ?? "").replace("PostgreSQL ", "").split(" ")[0]}` : "PostgreSQL (suspected)"}</Pill>
                      </Row>
                    ))}
                  </div>
                </div>
              ))}
              {p.volumes.map((v) => (
                <Row key={v.key} n={v} cov={cov} icon={<HardDrive className="h-3.5 w-3.5 text-muted-foreground" />} actions={<ExcludeButton n={v} />}>
                  <Pill>volume</Pill>
                </Row>
              ))}
            </div>
          </details>
        );
      })}
      {tree.standalone.filter((n) => matches(n, q)).length > 0 && (
        <details open className="rounded-md border" data-testid="standalone">
          <summary className="cursor-pointer px-2.5 py-1.5 font-semibold">Standalone containers <span className="font-normal text-muted-foreground">({tree.standalone.length})</span></summary>
          <div className="divide-y border-t px-2.5">
            {tree.standalone.filter((n) => matches(n, q)).map((c) => (
              <div key={c.key}>
                <Row n={c} cov={cov} actions={<ExcludeButton n={c} />}>
                  {stateChip(c)}
                  <span className="font-mono text-[11px] text-muted-foreground">{c.docker.image}</span>
                </Row>
                {c.postgres.map((pg) => (
                  <div key={pg.key} className="ml-5">
                    <Row n={pg} cov={cov} icon={<Database className="h-3.5 w-3.5 text-info" />} link={pgLink(pg)} actions={<ExcludeButton n={pg} />}>
                      <Pill tone={pg.pg?.status === "confirmed" ? "success" : "warning"}>{pg.pg?.status === "confirmed" ? "PostgreSQL" : "PostgreSQL (suspected)"}</Pill>
                    </Row>
                  </div>
                ))}
              </div>
            ))}
          </div>
        </details>
      )}
      {tree.volumes.filter((v) => !v.parent_key && matches(v, q)).length > 0 && (
        <details className="rounded-md border" data-testid="volumes">
          <summary className="cursor-pointer px-2.5 py-1.5 font-semibold">Volumes outside Compose projects</summary>
          <div className="divide-y border-t px-2.5">
            {tree.volumes.filter((v) => !v.parent_key && matches(v, q)).map((v) => <Row key={v.key} n={v} cov={cov} actions={<ExcludeButton n={v} />} />)}
          </div>
        </details>
      )}
    </div>
  );
}

function n_excl(n: InfraNode): Coverage | undefined {
  return n.excluded ? { status: "excluded", method: null, by: [], notes: ["intentionally excluded"] } : undefined;
}

function History_({ server, open, onOpenChange }: { server: InfraServer; open: boolean; onOpenChange: (o: boolean) => void }) {
  const q = useInfraRuns(server.id, open);
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-h-[85vh] overflow-y-auto sm:max-w-3xl">
        <DialogHeader>
          <DialogTitle>Discovery history: {server.name}</DialogTitle>
          <DialogDescription>What each discovery found. Missing resources are kept (marked missing); nothing is ever deleted automatically.</DialogDescription>
        </DialogHeader>
        {q.isError && <ErrorPanel error={q.error} compact />}
        <ul className="space-y-2 text-xs">
          {(q.data?.items ?? []).map((r) => (
            <li key={r.id} className="rounded border p-2" data-testid="discovery-run">
              <div className="flex flex-wrap items-center gap-2">
                <Time value={r.started_at} /> <Pill tone={r.status === "completed" ? "success" : r.status === "failed" ? "danger" : "neutral"}>{r.status}</Pill>
                {r.counts && Object.entries(r.counts).filter(([, v]) => v > 0).map(([k, v]) => <Pill key={k} tone={k === "removed" ? "warning" : "info"}>{humanize(k)}: {v}</Pill>)}
                {r.job_id && <Link className="ml-auto text-primary underline" to={`/jobs/${r.job_id}`}>job</Link>}
              </div>
              {r.error && <p className="mt-1 text-danger">{r.error}</p>}
              {r.warnings.map((w) => <p key={w} className="mt-1 text-warning">{w}</p>)}
              {r.diff && ["added", "removed", "image_changed", "mounts_changed", "reappeared"].map((k) => (r.diff?.[k]?.length ? <p key={k} className="mt-1"><strong>{humanize(k)}:</strong> {r.diff[k].map((x) => x.name).slice(0, 12).join(", ")}</p> : null))}
            </li>
          ))}
          {q.data && q.data.items.length === 0 && <li className="text-muted-foreground">No discovery has run yet.</li>}
        </ul>
      </DialogContent>
    </Dialog>
  );
}

export function ServerPanel({ server, q }: { server: InfraServer; q: string }) {
  const { can } = useAuth();
  const qc = useQueryClient();
  const [open, setOpen] = React.useState(true);
  const [hist, setHist] = React.useState(false);
  const [pol, setPol] = React.useState(false);
  const tree = useInfraTree(server.id, open);
  const cov = useInfraCoverage(server.id, open);
  const disc = useMutation({ mutationFn: () => discoverServer(server.id), onSuccess: () => void qc.invalidateQueries({ queryKey: ["infra-servers"] }) });
  const c = server.counts;
  return (
    <Card data-testid={`server-${server.id}`}>
      <CardHeader className="flex-wrap gap-y-1">
        <button className="flex items-center gap-1.5 text-left" onClick={() => setOpen((o) => !o)} aria-expanded={open} aria-label={`${open ? "Collapse" : "Expand"} ${server.name}`}>
          {open ? <ChevronDown className="h-4 w-4" /> : <ChevronRight className="h-4 w-4" />}
          <CardTitle>{server.name}</CardTitle>
        </button>
        <span className="font-mono text-[11px] text-muted-foreground">{server.username}@{server.host}:{server.port}</span>
        {server.discovery.docker?.server_version && <Pill>Docker {server.discovery.docker.server_version}</Pill>}
        <Pill>{c.compose_project ?? 0} projects</Pill><Pill>{c.container ?? 0} containers</Pill><Pill>{c.pg_instance ?? 0} PostgreSQL</Pill><Pill>{c.volume ?? 0} volumes</Pill>
        {server.missing > 0 && <Pill tone="warning">{server.missing} missing</Pill>}
        <span className="ml-auto flex flex-wrap items-center gap-1.5 text-xs text-muted-foreground">
          {server.last_discovery_status === "failed" ? <Pill tone="danger">last discovery failed</Pill> : null}
          Discovered <Time value={server.last_discovery_at} />
          <Button size="sm" variant="outline" onClick={() => setHist(true)}><History /> History</Button>
          {can("admin") && <Button size="sm" variant="outline" onClick={() => setPol(true)}><Settings2 /> Policy</Button>}
          {can("operator") && <Button size="sm" disabled={disc.isPending} onClick={() => disc.mutate()}>{disc.isPending ? <Loader2 className="animate-spin" /> : <RefreshCw />} Discover now</Button>}
        </span>
      </CardHeader>
      {open && (
        <CardContent className="space-y-2">
          {disc.isSuccess && <p className="text-xs text-muted-foreground" role="status">Discovery started: <Link className="text-primary underline" to={`/jobs/${disc.data.id}`}>view job</Link></p>}
          {disc.isError && <ErrorPanel error={disc.error} compact />}
          {tree.isError && <ErrorPanel error={tree.error} onRetry={() => void tree.refetch()} compact />}
          {tree.data && (tree.data.compose_projects.length + tree.data.standalone.length + tree.data.volumes.length === 0) && (
            <p className="text-xs text-muted-foreground">Nothing discovered yet. Run discovery to read this server's Docker inventory (read-only).</p>
          )}
          {tree.data && <Tree tree={tree.data} cov={cov.data?.resources ?? {}} q={q} server={server} />}
        </CardContent>
      )}
      <History_ server={server} open={hist} onOpenChange={setHist} />
      <PolicyDialog server={server} open={pol} onOpenChange={setPol} />
      <span className="hidden">{formatBytes(0)}</span>
    </Card>
  );
}
