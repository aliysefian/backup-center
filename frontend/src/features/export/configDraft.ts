/** Draft of the proposed local configuration: what the administrator tells the wizard; the server renders the YAML and the production side validates it again. */
export interface PgRow { id: string; project: string; service: string; username: string; databases: string; credential_ref: string }
export interface FileRow { id: string; path: string }
export interface GitlabRow { id: string; project: string; service: string }
export interface ConfigDraft { postgresql: PgRow[]; files: FileRow[]; gitlab: GitlabRow[] }

export const emptyConfigDraft = (): ConfigDraft => ({ postgresql: [], files: [], gitlab: [] });
export const ID_RE = /^[a-z0-9][a-z0-9_-]{0,62}$/;
const NAME_RE = /^[A-Za-z0-9][A-Za-z0-9_.-]{0,62}$/;
const FORBIDDEN = ["/etc/shadow", "/etc/gshadow", "/root", "/proc", "/sys", "/dev", "/run/docker.sock", "/var/run/docker.sock"];

export function configErrors(d: ConfigDraft): string[] {
  const out: string[] = [];
  const ids = [...d.postgresql.map((x) => x.id), ...d.files.map((x) => x.id), ...d.gitlab.map((x) => x.id)];
  if (ids.length === 0) out.push("Add at least one source");
  if (new Set(ids).size !== ids.length) out.push("Source ids must be unique");
  for (const p of d.postgresql) {
    if (!ID_RE.test(p.id)) out.push(`PostgreSQL ${p.id || "(new)"}: id must be lower-case letters, digits, - and _`);
    if (!NAME_RE.test(p.project) || !NAME_RE.test(p.service)) out.push(`PostgreSQL ${p.id}: Compose project and service are required`);
    if (splitDatabases(p.databases).length === 0) out.push(`PostgreSQL ${p.id}: list the databases explicitly (none are included automatically)`);
    if (p.credential_ref && !NAME_RE.test(p.credential_ref)) out.push(`PostgreSQL ${p.id}: credential file name is invalid`);
  }
  for (const f of d.files) {
    if (!ID_RE.test(f.id)) out.push(`Files ${f.id || "(new)"}: invalid id`);
    if (!f.path.startsWith("/") || f.path.split("/").includes("..") || f.path.split("/").length < 3 || FORBIDDEN.some((x) => f.path === x || f.path.startsWith(`${x}/`))) out.push(`Files ${f.id}: ${f.path || "(empty)"} is not an allowed source (use the application's own absolute path; system secrets and the Docker socket are refused)`);
  }
  for (const g of d.gitlab) if (!ID_RE.test(g.id) || !NAME_RE.test(g.project) || !NAME_RE.test(g.service)) out.push(`GitLab ${g.id || "(new)"}: id, Compose project and service are required`);
  return out;
}

export const splitDatabases = (s: string): string[] => s.split(/[\n,]/).map((x) => x.trim()).filter(Boolean);

export function toRequest(d: ConfigDraft) {
  return {
    postgresql: d.postgresql.map((p) => ({ id: p.id, deployment: "docker-compose", project: p.project, service: p.service, username: p.username || "backup_user", databases: splitDatabases(p.databases), globals_backup: true, ...(p.credential_ref ? { credential_ref: p.credential_ref } : {}) })),
    gitlab: d.gitlab.map((g) => ({ id: g.id, project: g.project, service: g.service })),
    files: d.files.map((f) => ({ id: f.id, path: f.path })),
  };
}
