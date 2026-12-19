import { keepPreviousData, useMutation, useQuery, useQueryClient, type UseQueryOptions } from "@tanstack/react-query";
import { api } from "./client";
import type {
  AppSettings, AuditEntry, Compare, Dashboard, FileListing, Incident, ObjectivesHistory, SourceSetup, StorageHealth, SnapshotInventory, Integrity, Job, JobDetail, JobLog, Manifest, Notifications, Page,
  RecoveryRequest, RecoveryValidation, RetentionPreview, ScheduleRow, Snapshot, Source, SourceIn, Storage, User, HostKey, ScheduleConfig,
  AppOverviewItem, ExecutionDetail, Readiness, InfraServer, InfraTree, InfraCoverage, InfraSummary, InfraRun, PgInstanceDetail, GroupOverview, GroupRun, ServerPolicy,
  ExportServer, ExportSetup, ExportRegistered, ExportSourceDetail, ExportMigration,
} from "./types";
import { ACTIVE_STATES } from "./types";

type Q = Record<string, string | number | boolean | null | undefined>;

export const qk = {
  dashboard: ["dashboard"] as const,
  sources: ["sources"] as const,
  source: (id: string) => ["sources", id] as const,
  jobs: (f: Q) => ["jobs", f] as const,
  job: (id: string) => ["job", id] as const,
  snapshots: (f: Q) => ["snapshots", f] as const,
  snapshot: (id: string) => ["snapshot", id] as const,
  integrity: ["integrity"] as const,
  recovery: ["recovery"] as const,
  storage: ["storage"] as const,
  schedules: ["schedules"] as const,
  settings: ["settings"] as const,
  notifications: ["notifications"] as const,
  users: ["users"] as const,
  audit: (f: Q) => ["audit", f] as const,
};

export const isActiveState = (s: string) => (ACTIVE_STATES as readonly string[]).includes(s);

export const useDashboard = () => useQuery({ queryKey: qk.dashboard, queryFn: () => api.get<Dashboard>("/dashboard"), refetchInterval: 15000 });
export const useSources = () => useQuery({ queryKey: qk.sources, queryFn: () => api.get<Source[]>("/sources") });
export const useSource = (id: string | undefined) => useQuery({ queryKey: qk.source(id ?? ""), queryFn: () => api.get<Source>(`/sources/${id}`), enabled: !!id });
export const useJobs = (f: Q) =>
  useQuery({ queryKey: qk.jobs(f), queryFn: () => api.get<Page<Job>>("/jobs", f), placeholderData: keepPreviousData, refetchInterval: 10000 });
export const useJob = (id: string | undefined, opts?: Partial<UseQueryOptions<JobDetail>>) =>
  useQuery({
    queryKey: qk.job(id ?? ""),
    queryFn: () => api.get<JobDetail>(`/jobs/${id}`),
    enabled: !!id,
    refetchInterval: (q) => (q.state.data && !isActiveState(q.state.data.state) && q.state.data.state !== "INTERRUPTED" ? false : 3000),
    ...opts,
  });
export const useSnapshots = (f: Q) => useQuery({ queryKey: qk.snapshots(f), queryFn: () => api.get<Page<Snapshot>>("/snapshots", f), placeholderData: keepPreviousData });
export const useSnapshot = (id: string | undefined) => useQuery({ queryKey: qk.snapshot(id ?? ""), queryFn: () => api.get<Snapshot>(`/snapshots/${id}`), enabled: !!id });
export const useSnapshotManifest = (id: string | undefined, enabled = true) =>
  useQuery({ queryKey: ["snapshot", id, "manifest"], queryFn: () => api.get<Manifest>(`/snapshots/${id}/manifest`), enabled: !!id && enabled, retry: false });
export const useSnapshotReport = (id: string | undefined, enabled = true) =>
  useQuery({ queryKey: ["snapshot", id, "report"], queryFn: () => api.get<Record<string, unknown>>(`/snapshots/${id}/report`), enabled: !!id && enabled, retry: false });
export const useSourceSetup = (id: string | undefined, enabled = true) =>
  useQuery({ queryKey: ["source-setup", id], queryFn: () => api.get<SourceSetup>(`/sources/${id}/setup`), enabled: !!id && enabled, refetchInterval: (q) => (q.state.data?.preview && ["QUEUED", "PREFLIGHT", "RUNNING"].includes(q.state.data.preview.state) ? 3000 : false) });
export const previewSource = (id: string) => api.post<Job>(`/sources/${id}/preview`);
export const confirmCoverage = (id: string) => api.post<{ revision: number }>(`/sources/${id}/coverage/confirm`);
export const useStorageHealth = () => useQuery({ queryKey: ["storage-health"], queryFn: () => api.get<StorageHealth>("/storage/health") });
export const useObjectivesHistory = (sourceId: string | undefined, days = 30) =>
  useQuery({ queryKey: ["objectives-history", sourceId, days], queryFn: () => api.get<ObjectivesHistory>(`/sources/${sourceId}/objectives/history`, { days }), enabled: !!sourceId });
export const useSnapshotInventory = (id: string | undefined) =>
  useQuery({ queryKey: ["snapshot", id, "inventory"], queryFn: () => api.get<SnapshotInventory>(`/snapshots/${id}/inventory`), enabled: !!id });

export const useSnapshotFiles = (id: string | undefined, prefix: string, q: string, page = 1, enabled = true) =>
  useQuery({
    queryKey: ["snapshot", id, "files", prefix, q, page],
    queryFn: () => api.get<FileListing>(`/snapshots/${id}/files`, { prefix, q, page, page_size: 200 }),
    enabled: !!id && enabled,
    placeholderData: keepPreviousData,
  });
export const useCompare = (a: string | undefined, b: string | undefined) =>
  useQuery({ queryKey: ["compare", a, b], queryFn: () => api.get<Compare>(`/snapshots/${a}/compare/${b}`), enabled: !!a && !!b && a !== b, retry: false });
export const useIntegrity = () => useQuery({ queryKey: qk.integrity, queryFn: () => api.get<Integrity>("/integrity"), refetchInterval: 20000 });
export const useRecovery = () => useQuery({ queryKey: qk.recovery, queryFn: () => api.get<Page<RecoveryRequest>>("/recovery", { page_size: 50 }) });
export const useStorage = () => useQuery({ queryKey: qk.storage, queryFn: () => api.get<Storage>("/storage"), refetchInterval: 60000 });
export const useRetentionPreview = (sourceId: string | undefined) =>
  useQuery({ queryKey: ["retention-preview", sourceId], queryFn: () => api.get<RetentionPreview>("/storage/retention/preview", { source_id: sourceId }), enabled: !!sourceId, retry: false });
export const useSchedules = () => useQuery({ queryKey: qk.schedules, queryFn: () => api.get<ScheduleRow[]>("/schedules") });
export const useSettings = () => useQuery({ queryKey: qk.settings, queryFn: () => api.get<AppSettings>("/settings") });
export const useNotifications = (enabled = true) => useQuery({ queryKey: qk.notifications, queryFn: () => api.get<Notifications>("/notifications"), enabled });
export const useUsers = (enabled = true) => useQuery({ queryKey: qk.users, queryFn: () => api.get<User[]>("/users"), enabled });
export const useAudit = (f: Q, enabled = true) =>
  useQuery({
    queryKey: qk.audit(f),
    queryFn: () => api.get<{ items: AuditEntry[]; total: number; page: number; page_size: number }>("/audit", f),
    placeholderData: keepPreviousData,
    enabled,
  });
export const useJobLogsHistory = (id: string | undefined, level: string, q: string) =>
  useQuery({
    queryKey: ["job-logs", id, level, q],
    queryFn: () => api.get<{ items: JobLog[]; has_more: boolean }>(`/jobs/${id}/logs`, { level, q, limit: 5000 }),
    enabled: !!id,
  });

/* mutations */
export function useInvalidatingMutation<TVars, TRes>(fn: (v: TVars) => Promise<TRes>, keys: (readonly unknown[])[]) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: fn,
    onSuccess: () => {
      for (const k of keys) void qc.invalidateQueries({ queryKey: k });
    },
  });
}

export const runBackup = (sourceId: string) => api.post<Job>(`/sources/${sourceId}/run`);
export const testSource = (sourceId: string) => api.post<Job>(`/sources/${sourceId}/test`);
export const discoverHostKey = (host: string, port: number) => api.post<{ host: string; port: number; keys: HostKey[] }>("/sources/discover-host-key", { host, port });
export const createSource = (b: SourceIn) => api.post<Source>("/sources", b);
export const updateSource = (id: string, b: SourceIn) => api.put<Source>(`/sources/${id}`, b);
export const deleteSource = (id: string) => api.delete<void>(`/sources/${id}`);
export const cancelJob = (id: string) => api.post<Job>(`/jobs/${id}/cancel`);
export const retryJob = (id: string) => api.post<Job>(`/jobs/${id}/retry`);
export const pinSnapshot = (id: string, pinned: boolean) => api.post<Snapshot>(`/snapshots/${id}/pin`, {}, { pinned });
export const verifySnapshot = (id: string, restore_test: boolean) => api.post<Job>(`/snapshots/${id}/verify`, { restore_test });
export const exportSnapshot = (id: string, resources: string[]) => api.post<Job>(`/snapshots/${id}/export`, { resources });
export const repositoryCheck = (source_id: string, level: "metadata" | "sampled" | "full") => api.post<Job>("/integrity/repository-check", { source_id, level });
export const validateRecovery = (b: { snapshot_id: string; resources: string[]; mode: string }) => api.post<RecoveryValidation>("/recovery/validate", b);
export const startRecovery = (b: { snapshot_id: string; resources: string[]; mode: string }) => api.post<Job>("/recovery", b);
export const applyRetention = (source_id: string | null, prune = true) =>
  api.post<{ jobs: string[]; skipped_busy: string[] }>("/storage/retention/apply", { source_id, prune, confirm: true });
export const putSchedule = (id: string, s: ScheduleConfig) => api.put<{ source_id: string; next_run_at: string | null }>(`/schedules/${id}`, s);
export const putSettings = (defaults: Record<string, unknown>) => api.put<{ ok: boolean }>("/settings", { defaults });
export const useIncidents = (enabled = true) => useQuery({ queryKey: ["incidents"], queryFn: () => api.get<Incident[]>("/incidents"), enabled, refetchInterval: 30000 });
export const ackAlert = (key: string) => api.post<{ ok: boolean }>("/alerts/ack", { key });
export const putNotifications = (b: Record<string, unknown>) => api.put<{ ok: boolean }>("/notifications", b);
export const testNotification = () => api.post<{ dispatched: boolean }>("/notifications/test");
export const createUser = (b: { username: string; password: string; role: string }) => api.post<User>("/users", b);
export const patchUser = (id: string, b: { role?: string; active?: boolean; password?: string }) => api.patch<User>(`/users/${id}`, b);
export const changePassword = (b: { current_password: string; new_password: string }) => api.post<void>("/auth/change-password", b);

/* application-aware backups */
export const useApplications = () => useQuery({ queryKey: ["applications"], queryFn: () => api.get<{ items: AppOverviewItem[] }>("/applications"), refetchInterval: 15000 });
/** Stage timeline of an application job; 404 (a classic job) resolves to null instead of an error. */
export const useExecution = (jobId: string | undefined, active: boolean) =>
  useQuery({
    queryKey: ["execution", jobId],
    queryFn: async () => {
      try {
        return await api.get<ExecutionDetail>(`/jobs/${jobId}/execution`);
      } catch (e) {
        if ((e as { status?: number }).status === 404) return null;
        throw e;
      }
    },
    enabled: !!jobId,
    refetchInterval: active ? 3000 : false,
  });
export const useReadiness = (snapshotId: string | undefined, enabled = true) =>
  useQuery({ queryKey: ["snapshot", snapshotId, "readiness"], queryFn: () => api.get<Readiness>(`/snapshots/${snapshotId}/recovery-readiness`), enabled: !!snapshotId && enabled, retry: false });
export const discoverApplications = (sourceId: string) => api.post<Job>(`/sources/${sourceId}/applications/discover`);
export const startApplicationRestoreTest = (snapshotId: string) => api.post<Job>(`/snapshots/${snapshotId}/application-restore-test`);

/* infrastructure, PostgreSQL, groups */
export const useInfraSummary = () => useQuery({ queryKey: ["infra-summary"], queryFn: () => api.get<InfraSummary>("/infrastructure/summary"), refetchInterval: 30000 });
export const useInfraServers = () => useQuery({ queryKey: ["infra-servers"], queryFn: () => api.get<{ items: InfraServer[] }>("/infrastructure/servers"), refetchInterval: 20000 });
export const useInfraTree = (id: string | undefined, enabled = true) => useQuery({ queryKey: ["infra-tree", id], queryFn: () => api.get<InfraTree>(`/infrastructure/servers/${id}/tree`), enabled: !!id && enabled });
export const useInfraCoverage = (id: string | undefined, enabled = true) => useQuery({ queryKey: ["infra-coverage", id], queryFn: () => api.get<InfraCoverage>(`/infrastructure/servers/${id}/coverage`), enabled: !!id && enabled });
export const useInfraRuns = (id: string | undefined, enabled = true) => useQuery({ queryKey: ["infra-runs", id], queryFn: () => api.get<{ items: InfraRun[] }>(`/infrastructure/servers/${id}/runs`), enabled: !!id && enabled });
export const usePgInstance = (resourceId: string | undefined) => useQuery({ queryKey: ["pg-instance", resourceId], queryFn: () => api.get<PgInstanceDetail>(`/infrastructure/resources/${resourceId}/postgres`), enabled: !!resourceId });
export const registerServer = (b: { id?: string; name: string; connection_source_id: string }) => api.post<InfraServer>("/infrastructure/servers", b);
export const patchServer = (id: string, b: { name?: string; policy?: ServerPolicy; discovery_scheduled?: boolean; discovery_interval_hours?: number }) => api.patch<InfraServer>(`/infrastructure/servers/${id}`, b);
export const discoverServer = (id: string) => api.post<Job>(`/infrastructure/servers/${id}/discover`);
export const patchResource = (id: string, excluded: boolean) => api.patch<{ id: string; excluded: boolean }>(`/infrastructure/resources/${id}`, { excluded });
export const discoverDatabases = (sourceId: string) => api.post<Job>(`/sources/${sourceId}/applications/discover`);
export const useGroups = () => useQuery({ queryKey: ["groups"], queryFn: () => api.get<{ items: GroupOverview[] }>("/groups"), refetchInterval: 15000 });
export const useGroup = (id: string | undefined) => useQuery({ queryKey: ["group", id], queryFn: () => api.get<GroupOverview>(`/groups/${id}`), enabled: !!id, refetchInterval: 10000 });
export const useGroupRuns = (id: string | undefined) => useQuery({ queryKey: ["group-runs", id], queryFn: () => api.get<{ items: GroupRun[] }>(`/groups/${id}/runs`), enabled: !!id, refetchInterval: 10000 });
export const saveGroup = (id: string | null, b: Record<string, unknown>) => (id ? api.put<GroupOverview>(`/groups/${id}`, b) : api.post<GroupOverview>("/groups", b));
export const deleteGroup = (id: string) => api.delete<void>(`/groups/${id}`);
export const runGroup = (id: string) => api.post<GroupRun>(`/groups/${id}/run`);
export const retryGroupRun = (id: string, runId: string) => api.post<GroupRun>(`/groups/${id}/runs/${runId}/retry`);

// ---------------------------------------------------------------------------------------------- Read-only Backup Export
export const useExportServers = () => useQuery({ queryKey: ["export-servers"], queryFn: () => api.get<{ items: ExportServer[]; security_note: string }>("/export/servers"), refetchInterval: 20000 });
export const useExportServer = (id: string | undefined) => useQuery({ queryKey: ["export-server", id], queryFn: () => api.get<ExportServer>(`/export/servers/${id}`), enabled: !!id, refetchInterval: 20000 });
export const useExportSetup = (id: string | undefined, enabled = true) => useQuery({ queryKey: ["export-setup", id], queryFn: () => api.get<ExportSetup>(`/export/servers/${id}/setup`), enabled: !!id && enabled });
export const useExportSource = (id: string | undefined) => useQuery({ queryKey: ["export-source", id], queryFn: () => api.get<ExportSourceDetail>(`/export/sources/${id}`), enabled: !!id, refetchInterval: 15000 });
export const useExportMigration = (id: string | undefined) => useQuery({ queryKey: ["export-migration", id], queryFn: () => api.get<ExportMigration>(`/export/servers/${id}/migration`), enabled: !!id });
export const registerExportServer = (body: { id: string; name: string; host: string; port: number; username: string; production_server_id?: string; discovery_interval_minutes?: number; allowed_from?: string }) => api.post<ExportRegistered>("/export/servers", body);
export const scanExportHostKey = (id: string) => api.post<{ keys: { type: string; fingerprint: string }[]; approved: boolean; how_to_verify: string }>(`/export/servers/${id}/hostkey/scan`);
export const approveExportHostKey = (id: string, fingerprint: string, replace = false) => api.post<{ approved: boolean }>(`/export/servers/${id}/hostkey/approve`, { fingerprint, replace });
export const exportConfigTemplate = (id: string, body: { postgresql: Record<string, unknown>[]; gitlab: Record<string, unknown>[]; files: Record<string, unknown>[] }) => api.post<{ yaml: string }>(`/export/servers/${id}/config-template`, body);
export const exportTestConnection = (id: string) => api.post<Job>(`/export/servers/${id}/test`);
export const exportDiscoverServer = (id: string) => api.post<Job>(`/export/servers/${id}/discover`);
export const createExportSources = (id: string, ids: string[]) => api.post<{ created: string[]; already_existed: string[] }>(`/export/servers/${id}/sources`, { export_source_ids: ids });
export const exportDiscoverSource = (id: string) => api.post<Job>(`/export/sources/${id}/discover`);
export const exportImportSource = (id: string) => api.post<Job>(`/export/sources/${id}/import`);
export const retryExport = (catalogId: string) => api.post<Job>(`/export/catalog/${catalogId}/retry`);
export const setExportMigration = (id: string, body: { recovery_validated?: boolean; admin_approved?: boolean; legacy_credentials_revoked?: boolean }) => api.put<ExportMigration>(`/export/servers/${id}/migration`, body);
export const disableLegacySource = (serverId: string, sourceId: string, disabled: boolean) => api.post<{ source_id: string; enabled: boolean; note: string }>(`/export/servers/${serverId}/legacy/${sourceId}/disable`, { disabled });
export const retireExportServer = (id: string) => api.post<{ retired: boolean; disabled_sources: string[]; note: string }>(`/export/servers/${id}/retire`);
export const deleteExportServer = (id: string) => api.delete<{ deleted: boolean; sources: string[]; note: string }>(`/export/servers/${id}`);
