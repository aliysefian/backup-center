import * as React from "react";
import { Link } from "react-router-dom";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Database, Layers, Plus, Search, Server } from "lucide-react";
import { registerServer, useInfraServers, useInfraSummary, useSources } from "@/api/queries";
import { useAuth } from "@/lib/auth";
import { PageHeader } from "@/components/page-header";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Field } from "@/components/field";
import { EmptyState } from "@/components/empty-state";
import { ErrorPanel } from "@/components/error-panel";
import { QueryState } from "@/components/query-state";
import { StandardSshWarning } from "@/features/export/StandardSshWarning";
import { useDocumentTitle } from "@/hooks/useDocumentTitle";
import { ServerPanel } from "@/features/infrastructure/ServerPanel";
import { SummaryCards } from "@/features/infrastructure/SummaryCards";

function RegisterDialog({ open, onOpenChange }: { open: boolean; onOpenChange: (o: boolean) => void }) {
  const qc = useQueryClient();
  const sources = useSources();
  const [name, setName] = React.useState("");
  const [src, setSrc] = React.useState("");
  const m = useMutation({
    mutationFn: () => registerServer({ name, connection_source_id: src }),
    onSuccess: () => { void qc.invalidateQueries({ queryKey: ["infra-servers"] }); void qc.invalidateQueries({ queryKey: ["infra-summary"] }); onOpenChange(false); setName(""); setSrc(""); },
  });
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Register a server</DialogTitle>
          <DialogDescription>A server uses the SSH user, key and pinned host key of an existing source, so no credential is copied. Discovery is read-only: it lists Docker containers, volumes and Compose projects.</DialogDescription>
        </DialogHeader>
        <Field label="Name" htmlFor="srv-name" required><Input id="srv-name" value={name} onChange={(e) => setName(e.target.value)} placeholder="Production 01" /></Field>
        <Field label="Connection source" htmlFor="srv-src" required hint="Its SSH user must be allowed to run docker (root-equivalent on that host).">
          <select id="srv-src" className="h-8 w-full rounded-md border border-input bg-card px-2 text-[13px]" value={src} onChange={(e) => setSrc(e.target.value)}>
            <option value="">Choose a source…</option>
            {(sources.data ?? []).map((s) => <option key={s.id} value={s.id}>{s.name} · {s.config.ssh.username}@{s.config.ssh.host}</option>)}
          </select>
        </Field>
        {m.isError && <ErrorPanel error={m.error} compact />}
        <DialogFooter>
          <Button variant="outline" onClick={() => onOpenChange(false)}>Cancel</Button>
          <Button disabled={!name || !src || m.isPending} onClick={() => m.mutate()}>Register</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

export default function InfrastructurePage() {
  useDocumentTitle("Infrastructure");
  const { can } = useAuth();
  const summary = useInfraSummary();
  const servers = useInfraServers();
  const [q, setQ] = React.useState("");
  const [reg, setReg] = React.useState(false);
  return (
    <div className="space-y-3">
      <StandardSshWarning />
      <PageHeader
        title="Infrastructure"
        description="Docker servers, Compose projects, PostgreSQL instances and what protects them. Discovery is read-only; coverage is computed from the real backup configuration."
        actions={
          <>
            <Button variant="outline" asChild><Link to="/groups"><Layers /> Backup groups</Link></Button>
            {can("admin") && <Button variant="outline" asChild><Link to="/sources/new/postgresql"><Database /> Add PostgreSQL backup</Link></Button>}
            {can("admin") && <Button variant="outline" asChild><Link to="/sources/new/compose"><Layers /> Back up Compose configuration</Link></Button>}
            {can("admin") && <Button onClick={() => setReg(true)}><Plus /> Register server</Button>}
          </>
        }
      />
      {summary.data && <SummaryCards d={summary.data} />}
      <div className="relative max-w-sm">
        <Search className="pointer-events-none absolute left-2 top-2 h-4 w-4 text-muted-foreground" />
        <Input aria-label="Search infrastructure" className="pl-8" placeholder="Filter by name, image or key…" value={q} onChange={(e) => setQ(e.target.value)} />
      </div>
      <QueryState q={servers}>
        {(d) =>
          d.items.length === 0 ? (
            <Card><EmptyState icon={Server} title="No servers registered" description="Register a server to discover its Docker Compose projects, containers, volumes and PostgreSQL instances, and to see which of them are backed up." action={can("admin") ? <Button onClick={() => setReg(true)}><Plus /> Register server</Button> : undefined} /></Card>
          ) : (
            <div className="space-y-3">{d.items.map((s) => <ServerPanel key={s.id} server={s} q={q} />)}</div>
          )
        }
      </QueryState>
      <RegisterDialog open={reg} onOpenChange={setReg} />
    </div>
  );
}
