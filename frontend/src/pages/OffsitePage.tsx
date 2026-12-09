import * as React from "react";
import { useQuery } from "@tanstack/react-query";
import { Cloud, Plus, RefreshCw, RotateCcw, ShieldCheck, TestTube2, X } from "lucide-react";
import { Link } from "react-router-dom";
import { api, errorMessage } from "@/api/client";
import { useSnapshots, useSources } from "@/api/queries";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { SimpleSelect } from "@/components/ui/simple-select";
import { PageHeader } from "@/components/page-header";
import { formatBytes, formatDuration } from "@/lib/format";
import { useAuth } from "@/lib/auth";
import { useDocumentTitle } from "@/hooks/useDocumentTitle";

type Repository = { id: string; name: string; provider: string; bucket: string; endpoint: string | null; region: string | null; prefix: string; addressing_style: string; enabled: boolean;
  require_immutability: boolean; min_retention_days: number; replication_time_utc: string | null; credentials_present: boolean; assignments: Record<string, string[]>; capabilities: Record<string, string>; last_checked_at: string | null };
type Job = { id: string; repository_id: string; snapshot_id: string; state: string; bytes_done: number; bytes_total: number; attempts: number; error: string | null; result: { immutable?: boolean } | null };
type Point = { repository_id: string; snapshot_id: string; source_id: string; created_at: string; immutable: boolean; artifacts: unknown[] };
type Recovery = { id: string; snapshot_id: string; repository_id: string; kind: string; state: string; finished_at: string | null; error: string | null; result: { restore_tests?: unknown[]; files?: number; verified_bytes?: number } | null };
type Stats = { lag_seconds: number; newest_copy_age_seconds: number | null; pending: number; failed: number; completed: number; logical_bytes: number; last_replication: string | null; last_verification: string | null; last_restore_test: string | null };
type Draft = { name: string; provider: string; bucket: string; endpoint: string; region: string; prefix: string; addressing_style: string;
  storage_class: string; server_side_encryption: string; kms_key_id: string; replication_time_utc: string; min_retention_days: number; access_key_id: string; secret_access_key: string; recovery_repository_id: string; assignments: Record<string, string[]>; require_immutability: boolean; enabled: boolean };
const empty: Draft = { name: "", provider: "aws", bucket: "", endpoint: "", region: "", prefix: "backup-center", addressing_style: "auto",
  storage_class: "", server_side_encryption: "none", kms_key_id: "", replication_time_utc: "", min_retention_days: 0, access_key_id: "", secret_access_key: "", recovery_repository_id: "", assignments: {}, require_immutability: false, enabled: false };

export default function OffsitePage() {
  useDocumentTitle("Storage & Repositories");
  const { can } = useAuth();
  const sources = useSources();
  const history = useSnapshots({ page_size: 100 });
  const repos = useQuery({ queryKey: ["offsite-repositories"], queryFn: () => api.get<Repository[]>("/offsite/repositories"), refetchInterval: 30000 });
  const jobs = useQuery({ queryKey: ["offsite-jobs"], queryFn: () => api.get<{ items: Job[] }>("/offsite/jobs"), refetchInterval: 5000 });
  const stats = useQuery({ queryKey: ["offsite-stats"], queryFn: () => api.get<Record<string, Stats>>("/offsite/stats"), refetchInterval: 10000 });
  const recovery = useQuery({ queryKey: ["cloud-recovery"], queryFn: () => api.get<Recovery[]>("/offsite/recovery"), refetchInterval: 5000 });
  const [selected, setSelected] = React.useState<string>("");
  const active = selected || repos.data?.[0]?.id || "";
  const points = useQuery({ queryKey: ["offsite-points", active], queryFn: () => api.get<{ items: Point[] }>(`/offsite/repositories/${active}/recovery-points`), enabled: !!active });
  const [draft, setDraft] = React.useState<Draft>(empty);
  const [step, setStep] = React.useState(0);
  const [adding, setAdding] = React.useState(false);
  const [editing, setEditing] = React.useState(false);
  const [editName, setEditName] = React.useState("");
  const [editAssignments, setEditAssignments] = React.useState<Record<string, string[]>>({});
  const [editImmutability, setEditImmutability] = React.useState(false);
  const [editStart, setEditStart] = React.useState("");
  const [editRetention, setEditRetention] = React.useState(0);
  const [editConn, setEditConn] = React.useState({ bucket: "", endpoint: "", region: "", prefix: "", addressing_style: "auto" });
  const [editAccess, setEditAccess] = React.useState("");
  const [editSecret, setEditSecret] = React.useState("");
  const [busy, setBusy] = React.useState(false);
  const [notice, setNotice] = React.useState("");
  const [backfillIds, setBackfillIds] = React.useState<string[]>([]);
  const [preview, setPreview] = React.useState<{ count: number; logical_bytes: number } | null>(null);
  const reload = async () => { await Promise.all([repos.refetch(), jobs.refetch(), stats.refetch(), recovery.refetch(), points.refetch()]); };
  async function act(run: () => Promise<unknown>, success: string) {
    setBusy(true); setNotice("");
    try { await run(); setNotice(success); await reload(); } catch (e) { setNotice(errorMessage(e)); } finally { setBusy(false); }
  }
  const current = repos.data?.find((r) => r.id === active);
  return (
    <div className="space-y-5">
      <PageHeader title={<span className="flex items-center gap-2"><Cloud className="h-5 w-5" />Storage &amp; Repositories</span>}
        description="Local backups are primary. Cloud copies are independently verified and may still be pending."
        actions={<div className="flex gap-2"><Button variant="outline" onClick={() => void reload()} aria-label="Refresh repositories"><RefreshCw /></Button>{can("admin") && <Button onClick={() => { setDraft(empty); setStep(0); setAdding(true); }}><Plus /> Add repository</Button>}</div>} />
      {notice && <p role="status" className="rounded border p-2 text-xs">{notice}</p>}
      {repos.isError && <p role="alert" className="text-danger">{errorMessage(repos.error)}</p>}
      <section aria-label="Storage repositories" className="divide-y border-y">
        <div className="flex flex-wrap items-center justify-between gap-2 py-3 text-sm"><strong>Local storage</strong><span>Primary repository · managed under <Link className="text-primary underline" to="/storage">Storage</Link></span></div>
        {(repos.data ?? []).map((r) => {
          const totals = stats.data?.[r.id];
          return <div key={r.id} className="flex flex-wrap items-center justify-between gap-3 py-3 text-sm">
            <div className="min-w-0"><button type="button" className="font-semibold text-primary hover:underline" onClick={() => setSelected(r.id)}>{r.name}</button>
              <p className="break-all text-xs text-muted-foreground">{r.provider.toUpperCase()} · {r.bucket} {r.endpoint && `· ${r.endpoint}`}</p><p className="text-xs text-muted-foreground">Last remote check: {totals?.last_verification ? new Date(totals.last_verification).toLocaleString() : "Not checked"} · Last isolated recovery: {totals?.last_restore_test ? new Date(totals.last_restore_test).toLocaleString() : "Not tested"}</p></div>
            <div className="flex flex-wrap items-center gap-3 text-xs"><span>{r.enabled ? "Replication enabled" : "Paused"}</span><span>{totals?.completed ?? 0} uploaded</span><span>{totals?.pending ?? 0} pending</span><span title="Age of the oldest local snapshot without a completed copy here">Lag {totals?.lag_seconds ? formatDuration(totals.lag_seconds) : "none"}</span><span>{totals?.failed ?? 0} failed</span>
              <span>{formatBytes(totals?.logical_bytes ?? 0)} logical</span>
              <span>{r.require_immutability && r.capabilities.object_lock === "supported" ? "Retention required" : "Immutability unverified"}</span>
              {can("admin") && <Button variant="outline" size="sm" disabled={busy} onClick={() => void act(() => api.patch(`/offsite/repositories/${r.id}`, { enabled: !r.enabled }), r.enabled ? "Replication paused" : "Replication enabled")}>{r.enabled ? "Pause" : "Enable"}</Button>}</div>
          </div>;
        })}
        {!repos.isPending && !repos.data?.length && <p className="py-4 text-sm text-muted-foreground">No offsite repositories configured.</p>}
      </section>
      {current && <section className="space-y-3" aria-label="Selected repository">
        <div className="flex flex-wrap items-center justify-between gap-2"><h2 className="text-base font-semibold">{current.name}</h2>{can("admin") && <div className="flex flex-wrap gap-2"><Button variant="outline" size="sm" onClick={() => { setEditName(current.name); setEditAssignments(current.assignments); setEditImmutability(current.require_immutability); setEditStart(current.replication_time_utc ?? ""); setEditRetention(current.min_retention_days); setEditConn({ bucket: current.bucket, endpoint: current.endpoint ?? "", region: current.region ?? "", prefix: current.prefix, addressing_style: current.addressing_style }); setEditAccess(""); setEditSecret(""); setEditing(true); }}>Edit</Button><Button variant="outline" size="sm" disabled={busy} onClick={() => void act(() => api.post(`/offsite/repositories/${current.id}/import`), "Signed recovery points imported into the catalog")}><RefreshCw /> Import catalog</Button><Button variant="outline" size="sm" disabled={busy} onClick={() => void act(() => api.post(`/offsite/repositories/${current.id}/test`), "Connection and available capabilities checked")}><TestTube2 /> Test connection</Button><Button variant="outline" size="sm" disabled={busy} onClick={() => { if (window.confirm(`Delete repository ${current.name}? Its queued jobs are removed. Objects already in the bucket are not touched.`)) void act(async () => { await api.delete(`/offsite/repositories/${current.id}`); setSelected(""); }, "Repository deleted"); }}>Delete</Button></div>}</div>
        <div className="flex flex-wrap gap-x-5 gap-y-1 text-xs text-muted-foreground"><span>Recovery repository ID: <code>{current.id}</code></span><span>Connection: {current.last_checked_at ? new Date(current.last_checked_at).toLocaleString() : "Not tested"}</span>
          {Object.entries(current.capabilities).map(([k, v]) => <span key={k}>{k.replaceAll("_", " ")}: {v}</span>)}</div>
        {points.isError && <p role="alert" className="text-danger">Remote catalog unavailable: {errorMessage(points.error)}</p>}
        <h3 className="text-sm font-semibold">Remote recovery points</h3>
        <div className="divide-y border-y">{(points.data?.items ?? []).map((p) => <div key={p.snapshot_id} className="flex flex-wrap items-center justify-between gap-2 py-2 text-xs">
          <div><span className="font-medium">{p.source_id}</span> · {new Date(p.created_at).toLocaleString()} <span className="font-mono text-muted-foreground">{p.snapshot_id}</span><p>{p.artifacts.length} artifacts · integrity verified at upload · {p.immutable ? "retention verified" : "immutability unverified"}</p></div>
          {can("operator") && <div className="flex gap-2"><Button variant="outline" size="sm" disabled={busy} onClick={() => void act(() => api.post("/offsite/verification", { repository_id: current.id, snapshot_id: p.snapshot_id }), "Remote read-back queued")}><TestTube2 /> Verify</Button><Button variant="outline" size="sm" disabled={busy} onClick={() => void act(() => api.post("/offsite/recovery", { repository_id: current.id, snapshot_id: p.snapshot_id }), "Isolated cloud recovery queued")}><ShieldCheck /> Recover</Button></div>}</div>)}
          {!points.isPending && !points.data?.items.length && <p className="py-3 text-xs text-muted-foreground">No signed, completed recovery points found.</p>}</div>
      </section>}
      {can("admin") && current && <section className="space-y-2 border-t pt-3"><h2 className="text-base font-semibold">Replicate existing snapshots</h2>
        <div className="max-h-40 space-y-1 overflow-auto">{(history.data?.items ?? []).map((s) => <label key={s.id} className="flex items-center gap-2 text-xs"><input type="checkbox" checked={backfillIds.includes(s.id)} onChange={(e) => { setBackfillIds(e.target.checked ? [...backfillIds, s.id] : backfillIds.filter((id) => id !== s.id)); setPreview(null); }} /><span className="font-mono">{s.id}</span> · {s.source_id} · {formatBytes(s.logical_size)}</label>)}</div>
        <div className="flex flex-wrap items-center gap-2"><Button variant="outline" size="sm" disabled={!backfillIds.length || busy || !current.enabled} onClick={() => void act(async () => { const p = await api.post<{ count: number; logical_bytes: number }>("/offsite/backfill", { repository_id: current.id, snapshot_ids: backfillIds }); setPreview(p); }, "Backfill preview ready")}>Preview backfill</Button>
          {preview && <><span className="text-xs">{preview.count} snapshots · {formatBytes(preview.logical_bytes)} logical</span><Button size="sm" disabled={busy} onClick={() => void act(async () => { await api.post("/offsite/backfill", { repository_id: current.id, snapshot_ids: backfillIds, confirm: true }); setPreview(null); setBackfillIds([]); }, "Selected snapshots queued")}>Start replication</Button></>}</div></section>}
      <section className="space-y-2"><h2 className="text-base font-semibold">Replication jobs</h2><div className="divide-y border-y">{(jobs.data?.items ?? []).map((j) => <div key={j.id} className="flex flex-wrap items-center justify-between gap-2 py-2 text-xs">
        <div><span className="font-medium">{repos.data?.find((r) => r.id === j.repository_id)?.name ?? j.repository_id}</span> · <Link to={`/snapshots/${j.snapshot_id}`} className="text-primary underline">{j.snapshot_id}</Link><p>{j.state} · {formatBytes(j.bytes_done)} / {formatBytes(j.bytes_total)} · attempt {j.attempts}{j.error && ` · ${j.error}`}</p></div>
        {can("operator") && (j.state === "FAILED" || j.state === "CANCELLED") && <Button size="sm" variant="outline" disabled={busy} onClick={() => void act(() => api.post(`/offsite/jobs/${j.id}/retry`), "Replication queued again")}><RotateCcw /> Retry</Button>}
        {can("admin") && ["QUEUED", "RETRY_WAIT", "UPLOADING", "VERIFYING"].includes(j.state) && <Button size="icon" variant="ghost" title="Cancel replication" aria-label="Cancel replication" disabled={busy} onClick={() => void act(() => api.post(`/offsite/jobs/${j.id}/cancel`), "Cancellation requested")}><X /></Button>}</div>)}
        {!jobs.isPending && !jobs.data?.items.length && <p className="py-3 text-xs text-muted-foreground">No replication jobs.</p>}</div></section>
      <section className="space-y-2"><h2 className="text-base font-semibold">Remote checks &amp; recovery</h2>{(recovery.data ?? []).map((r) => <p className="border-t py-2 text-xs" key={r.id}>{r.snapshot_id} · {r.kind === "VERIFY" ? "Integrity check" : "Isolated recovery"} · {r.state} {r.result?.files !== undefined && `· ${r.result.files} files`}{r.result?.verified_bytes !== undefined && `· ${formatBytes(r.result.verified_bytes)} read back`}{r.error && `· ${r.error}`}</p>)}</section>
      {editing && current && <div role="dialog" aria-modal="true" aria-label="Edit repository" className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-3"><div className="max-h-[90vh] w-full max-w-lg space-y-3 overflow-auto rounded-md border bg-background p-5 shadow-lg"><div className="flex items-center justify-between"><h2 className="text-base font-semibold">Edit {current.name}</h2><Button size="icon" variant="ghost" onClick={() => setEditing(false)} aria-label="Close"><X /></Button></div>
        <label className="block text-xs">Name<Input value={editName} onChange={(e) => setEditName(e.target.value)} /></label><h3 className="text-sm font-semibold">Assigned sources</h3>
        {(sources.data ?? []).map((s) => <label key={s.id} className="flex items-center gap-2 text-xs"><input type="checkbox" checked={!!editAssignments[s.id]?.length} onChange={(e) => setEditAssignments({ ...editAssignments, [s.id]: e.target.checked ? ["*"] : [] })} />{s.name} · all resources</label>)}
        <label className="flex items-center gap-2 text-xs"><input type="checkbox" checked={editImmutability} onChange={(e) => setEditImmutability(e.target.checked)} />Require verified Object Lock and versioning</label>
        {editImmutability && <label className="block text-xs">Minimum immutable days<Input type="number" min="0" max="3650" value={editRetention} onChange={(e) => setEditRetention(Number(e.target.value))} /></label>}
        <label className="block text-xs">Daily replication start UTC (optional)<Input type="time" value={editStart} onChange={(e) => setEditStart(e.target.value)} /></label>
        <label className="block text-xs">New access key ID (optional)<Input autoComplete="off" value={editAccess} onChange={(e) => setEditAccess(e.target.value)} /></label><label className="block text-xs">New secret key (optional)<Input type="password" autoComplete="new-password" value={editSecret} onChange={(e) => setEditSecret(e.target.value)} /></label>
        <h3 className="text-sm font-semibold">Connection</h3>
        {current.provider !== "aws" && <label className="block text-xs">Endpoint<Input value={editConn.endpoint} onChange={(e) => setEditConn({ ...editConn, endpoint: e.target.value })} /></label>}
        <label className="block text-xs">Region<Input value={editConn.region} onChange={(e) => setEditConn({ ...editConn, region: e.target.value })} /></label>
        <label className="block text-xs">Bucket<Input value={editConn.bucket} onChange={(e) => setEditConn({ ...editConn, bucket: e.target.value })} /></label>
        <label className="block text-xs">Prefix<Input value={editConn.prefix} onChange={(e) => setEditConn({ ...editConn, prefix: e.target.value })} /></label>
        <label className="block text-xs">Addressing<select className="block w-full rounded-md border bg-background p-2 text-sm" value={editConn.addressing_style} onChange={(e) => setEditConn({ ...editConn, addressing_style: e.target.value })}><option value="auto">auto</option><option value="path">path</option><option value="virtual">virtual</option></select></label>
        <p className="text-xs text-muted-foreground">Bucket, endpoint and prefix are locked once recovery points have been uploaded; add a new repository for a new destination.</p>
        <div className="flex justify-end gap-2 border-t pt-3"><Button variant="outline" onClick={() => setEditing(false)}>Cancel</Button><Button disabled={busy || !editName || (!!editAccess !== !!editSecret)} onClick={() => void act(async () => { await api.patch(`/offsite/repositories/${current.id}`, { name: editName, assignments: Object.fromEntries(Object.entries(editAssignments).filter(([, v]) => v.length)), require_immutability: editImmutability, min_retention_days: editImmutability ? editRetention : 0, replication_time_utc: editStart, ...editConn, endpoint: current.provider === "aws" ? undefined : editConn.endpoint, ...(editAccess ? { access_key_id: editAccess, secret_access_key: editSecret } : {}) }); setEditing(false); }, "Repository updated")}>Save changes</Button></div></div></div>}
      {adding && <div role="dialog" aria-modal="true" aria-label="Add offsite repository" className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-3"><div className="max-h-[90vh] w-full max-w-xl space-y-3 overflow-auto rounded-md border bg-background p-5 shadow-lg">
        <div className="flex items-center justify-between"><h2 className="text-base font-semibold">Add repository · {step + 1} of 3</h2><Button size="icon" variant="ghost" onClick={() => setAdding(false)} aria-label="Close"><X /></Button></div>
        {step === 0 && <div className="space-y-3"><label className="block text-xs">Provider<SimpleSelect value={draft.provider} onChange={(v) => setDraft({ ...draft, provider: v })} options={[{ value: "aws", label: "Amazon S3" }, { value: "parspack", label: "ParsPack S3" }, { value: "s3", label: "Other S3-compatible" }]} /></label><label className="block text-xs">Repository name<Input value={draft.name} onChange={(e) => setDraft({ ...draft, name: e.target.value })} /></label><label className="block text-xs">Bucket<Input value={draft.bucket} onChange={(e) => setDraft({ ...draft, bucket: e.target.value })} /></label><label className="block text-xs">{draft.provider === "aws" ? "AWS region" : "Signing region from provider"}<Input value={draft.region} onChange={(e) => setDraft({ ...draft, region: e.target.value })} /></label>
          {draft.provider !== "aws" && <label className="block text-xs">HTTPS endpoint from provider control panel<Input type="url" placeholder="https://..." value={draft.endpoint} onChange={(e) => setDraft({ ...draft, endpoint: e.target.value })} /></label>}
          <label className="block text-xs">Object prefix<Input value={draft.prefix} onChange={(e) => setDraft({ ...draft, prefix: e.target.value })} /></label><label className="block text-xs">Addressing style<SimpleSelect value={draft.addressing_style} onChange={(v) => setDraft({ ...draft, addressing_style: v })} options={[{ value: "auto", label: "Automatic" }, { value: "path", label: "Path-style" }, { value: "virtual", label: "Virtual-host-style" }]} /></label><label className="block text-xs">Storage class (optional; only if supported)<Input value={draft.storage_class} onChange={(e) => setDraft({ ...draft, storage_class: e.target.value.toUpperCase() })} placeholder="STANDARD" /></label><label className="block text-xs">Server-side encryption<SimpleSelect value={draft.server_side_encryption} onChange={(v) => setDraft({ ...draft, server_side_encryption: v })} options={[{ value: "none", label: "Provider default (client-side AES-GCM always enabled)" }, { value: "AES256", label: "S3 AES-256" }, ...(draft.provider === "aws" ? [{ value: "aws:kms", label: "AWS KMS" }] : [])]} /></label>{draft.server_side_encryption === "aws:kms" && <label className="block text-xs">KMS key ID (optional)<Input value={draft.kms_key_id} onChange={(e) => setDraft({ ...draft, kms_key_id: e.target.value })} /></label>}</div>}
        {step === 1 && <div className="space-y-3"><p className="text-xs text-muted-foreground">AWS can use the container credential chain. Other providers need repository credentials.</p><label className="block text-xs">Access key ID<Input autoComplete="off" value={draft.access_key_id} onChange={(e) => setDraft({ ...draft, access_key_id: e.target.value })} /></label><label className="block text-xs">Secret access key<Input type="password" autoComplete="new-password" value={draft.secret_access_key} onChange={(e) => setDraft({ ...draft, secret_access_key: e.target.value })} /></label>
          <h3 className="text-sm font-semibold">Source assignments</h3>{(sources.data ?? []).map((s) => <label key={s.id} className="flex items-center gap-2 text-xs"><input type="checkbox" checked={!!draft.assignments[s.id]} onChange={(e) => setDraft({ ...draft, assignments: { ...draft.assignments, [s.id]: e.target.checked ? ["*"] : [] } })} />{s.name} · all resources</label>)}</div>}
        {step === 2 && <div className="space-y-3 text-xs"><p>{draft.provider.toUpperCase()} · {draft.bucket} · {draft.region}</p><p>Selected workloads: {Object.values(draft.assignments).filter((v) => v.length).length}</p><label className="flex items-center gap-2"><input type="checkbox" checked={draft.require_immutability} onChange={(e) => setDraft({ ...draft, require_immutability: e.target.checked })} />Require verified Object Lock and versioning</label>{draft.require_immutability && <label className="block">Minimum immutable days<Input type="number" min="0" max="3650" value={draft.min_retention_days} onChange={(e) => setDraft({ ...draft, min_retention_days: Number(e.target.value) })} /></label>}<label className="block">Daily replication start UTC (optional)<Input type="time" value={draft.replication_time_utc} onChange={(e) => setDraft({ ...draft, replication_time_utc: e.target.value })} /></label><label className="block">Original repository ID (only when rebuilding after host loss)<Input value={draft.recovery_repository_id} onChange={(e) => setDraft({ ...draft, recovery_repository_id: e.target.value })} placeholder="UUID from independent recovery runbook" /></label><p className="text-muted-foreground">Encryption is always enabled. Save the repository, test its connection and capabilities, then enable replication. A repository without verified Object Lock is not immutable.</p></div>}
        <div className="flex justify-between gap-2 border-t pt-3"><Button variant="outline" disabled={step === 0 || busy} onClick={() => setStep(step - 1)}>Back</Button>{step < 2 ? <Button onClick={() => setStep(step + 1)}>Continue</Button> : <Button disabled={busy} onClick={() => void act(async () => { const body = { ...draft, min_retention_days: draft.require_immutability ? draft.min_retention_days : 0, replication_time_utc: draft.replication_time_utc || null, storage_class: draft.storage_class || null, server_side_encryption: draft.server_side_encryption === "none" ? null : draft.server_side_encryption, kms_key_id: draft.kms_key_id || null, recovery_repository_id: draft.recovery_repository_id || null, assignments: Object.fromEntries(Object.entries(draft.assignments).filter(([, v]) => v.length)), endpoint: draft.provider === "aws" ? null : draft.endpoint, access_key_id: draft.access_key_id || null, secret_access_key: draft.secret_access_key || null }; const r = await api.post<Repository>("/offsite/repositories", body); setSelected(r.id); setAdding(false); }, "Repository saved. Test its connection before enabling replication.")}>Save repository</Button>}</div>
      </div></div>}
    </div>
  );
}
