/** Logic of the interactive Read-only Backup Export guide: inputs, validation, live command and configuration generation. No DOM, so it is unit-tested. */

export interface GuideInputs {
  serverId: string; // id in Backup Center, e.g. prod1
  host: string; // production server address
  centerIp: string; // address Backup Center connects from (pins the key)
  wantPostgres: boolean;
  wantGitlab: boolean;
  wantFiles: boolean;
  pgId: string;
  pgProject: string;
  pgService: string;
  pgRole: string;
  pgDatabases: string; // comma separated, explicit
  gitlabProject: string;
  gitlabService: string;
  filesId: string;
  filesPath: string;
}

export const defaults: GuideInputs = {
  serverId: "prod1", host: "", centerIp: "", wantPostgres: true, wantGitlab: false, wantFiles: false,
  pgId: "app-db", pgProject: "app", pgService: "postgres", pgRole: "backup_user", pgDatabases: "app",
  gitlabProject: "gitlab", gitlabService: "gitlab", filesId: "app-media", filesPath: "/opt/app/media",
};

const ID = /^[a-z0-9][a-z0-9_-]{0,62}$/;
const NAME = /^[A-Za-z0-9][A-Za-z0-9_.-]{0,62}$/;
const HOST = /^[A-Za-z0-9]([A-Za-z0-9.-]{0,251}[A-Za-z0-9])?$/;
const ADDR = /^[0-9a-fA-F:.]{2,45}(\/\d{1,3})?$/;
const FORBIDDEN = ["/etc/shadow", "/etc/gshadow", "/root", "/proc", "/sys", "/dev", "/run/docker.sock", "/var/run/docker.sock"];

export const splitList = (s: string): string[] => s.split(/[\n,]/).map((x) => x.trim()).filter(Boolean);

export function pathProblem(p: string): string | null {
  if (!p.startsWith("/") || p.split("/").includes("..")) return "an absolute path without '..'";
  if (p.split("/").length < 3) return "too broad: use the application's own directory or file";
  if (FORBIDDEN.some((f) => p === f || p.startsWith(`${f}/`)) || /\.ssh\/|id_(rsa|ed25519|ecdsa)|\.docker\/config\.json/.test(p)) return "system secrets, SSH keys and the Docker socket are never backed up";
  return null;
}

/** Field -> message. Empty when everything needed so far is valid. */
export function errors(i: GuideInputs): Record<string, string> {
  const e: Record<string, string> = {};
  if (!ID.test(i.serverId)) e.serverId = "lower-case letters, digits, - and _";
  if (i.host && !HOST.test(i.host)) e.host = "a host name or IP address";
  if (i.centerIp && !ADDR.test(i.centerIp)) e.centerIp = "an IP address or CIDR, e.g. 203.0.113.10";
  if (!i.wantPostgres && !i.wantGitlab && !i.wantFiles) e.what = "choose at least one thing to back up";
  if (i.wantPostgres) {
    if (!ID.test(i.pgId)) e.pgId = "lower-case letters, digits, - and _";
    if (!NAME.test(i.pgProject)) e.pgProject = "the Compose project name";
    if (!NAME.test(i.pgService)) e.pgService = "the Compose service name";
    if (!/^[A-Za-z_][A-Za-z0-9_$.-]{0,62}$/.test(i.pgRole)) e.pgRole = "a PostgreSQL role name";
    const dbs = splitList(i.pgDatabases);
    if (dbs.length === 0) e.pgDatabases = "list the databases explicitly: none are included automatically";
    else if (dbs.some((d) => d.length > 63 || /[\u0000-\u001f]/.test(d))) e.pgDatabases = "invalid database name";
  }
  if (i.wantGitlab) {
    if (!NAME.test(i.gitlabProject)) e.gitlabProject = "the Compose project name";
    if (!NAME.test(i.gitlabService)) e.gitlabService = "the Compose service name";
  }
  if (i.wantFiles) {
    if (!ID.test(i.filesId)) e.filesId = "lower-case letters, digits, - and _";
    const pp = pathProblem(i.filesPath);
    if (pp) e.filesPath = pp;
  }
  const ids = [i.wantPostgres && i.pgId, i.wantFiles && i.filesId, i.wantGitlab && "gitlab-production"].filter(Boolean);
  if (new Set(ids).size !== ids.length) e.pgId = "source ids must be unique";
  return e;
}

/** The proposed /etc/backup-export/config.yaml for these inputs (same schema the toolkit validates). */
export function configYaml(i: GuideInputs): string {
  const L: string[] = ["version: 1", `server_id: ${i.serverId}`, ""];
  if (i.wantPostgres) {
    L.push("postgresql:", "  instances:", `    - id: ${i.pgId}`, "      deployment: docker-compose", `      project: ${i.pgProject}`, `      service: ${i.pgService}`, `      username: ${i.pgRole}`,
      `      databases: [${splitList(i.pgDatabases).map((d) => JSON.stringify(d)).join(", ")}]   # explicit: nothing is ever included automatically`,
      "      globals_backup: true                    # roles, without password hashes", `      credential_ref: ${i.pgId}              # file /etc/backup-export/credentials/${i.pgId}`,
      "      schedule: {on_calendar: \"*-*-* 00/6:00:00\", expected_interval_hours: 6}", "");
  }
  if (i.wantGitlab) {
    L.push("gitlab:", "  instances:", "    - id: gitlab-production", "      enabled: false                          # review, then switch on", "      deployment: docker-compose", `      project: ${i.gitlabProject}`, `      service: ${i.gitlabService}`,
      "      config_files: [/etc/gitlab/gitlab.rb]", "      include_secrets: false                  # true adds gitlab-secrets.json (marks the artifact sensitive)", "");
  }
  if (i.wantFiles) L.push("files:", "  sources:", `    - id: ${i.filesId}`, `      path: ${i.filesPath}`, "");
  L.push("retention: {minimum_age_hours: 72, keep_last_successful: 3}", "limits: {max_concurrent_backups: 1, min_free_disk_percent: 20, max_execution_minutes: 180}");
  return L.join("\n") + "\n";
}

export function sourceIds(i: GuideInputs): string[] {
  return [i.wantPostgres && i.pgId, i.wantGitlab && "gitlab-production", i.wantFiles && i.filesId].filter(Boolean) as string[];
}

export interface Step {
  id: string;
  title: string;
  where: "Backup Center" | "Production server" | "Both";
  intro: string;
  commands?: string[];
  config?: boolean;
  expect?: string;
  ifItFails?: string[];
  check: string; // what the reader confirms before moving on
}

const PH = (v: string, fallback: string) => v || fallback;

export function steps(i: GuideInputs): Step[] {
  const first = sourceIds(i)[0] ?? "<source-id>";
  const from = i.centerIp ? ` --from-ip ${i.centerIp}` : " --from-ip <BACKUP_CENTER_IP>";
  const cred = i.wantPostgres ? [`sudo install -m 0600 /dev/null /etc/backup-export/credentials/${i.pgId}`, `sudoedit /etc/backup-export/credentials/${i.pgId}   # put the password of role ${i.pgRole}, nothing else`] : [];
  return [
    { id: "register", title: "Register the server", where: "Backup Center",
      intro: `Open Read-only Export > Register a server. Use server id "${i.serverId}", host "${PH(i.host, "<server address>")}", account backup-export, and pin the key to ${PH(i.centerIp, "Backup Center's address")}. A key pair is generated for this server only; the private key never leaves Backup Center.`,
      expect: "The wizard shows a public key (ssh-ed25519 …) and its fingerprint (SHA256:…).", check: "I have the public key and saved it as /tmp/backup-center.pub on the server",
      ifItFails: ["409: a server with this id exists; pick another id.", "422: the id must be lower-case letters, digits, - and _."] },
    { id: "download", title: "Download and verify the toolkit", where: "Production server",
      intro: "Get the toolkit: build it on a trusted machine (git clone, then bash tools/backup-export/release.sh dist, and copy the two files to the server), or download them from the repository's Releases page once a release has been published. Verify before you run anything as root. There is no curl | bash step.",
      commands: ["# on a trusted machine: bash tools/backup-export/release.sh dist && scp dist/backup-export-1.0.1.tar.gz* you@server:/tmp/", "cd /tmp && sha256sum -c backup-export-1.0.1.tar.gz.sha256", "tar xzf backup-export-1.0.1.tar.gz && cd backup-export-1.0.1"], expect: "backup-export-1.0.1.tar.gz: OK", check: "the checksum matched",
      ifItFails: ["FAILED: the file is corrupt or not the release. Do not install it; download again."] },
    { id: "install", title: "Install it", where: "Production server",
      intro: "The installer creates the shell-less backup-export account, the locked-down directories, the toolkit, and the restricted OpenSSH configuration. It validates sshd first and reloads it only if valid. It schedules nothing and touches no container.",
      commands: [`sudo ./install.sh --pubkey-file /tmp/backup-center.pub${from}`], expect: "installed the key (fingerprint: SHA256:…), then the diagnostics (all PASS).",
      ifItFails: ["sshd rejected the configuration: it restored the previous state and did not reload; read the message above it.", "Missing dependency: apt install openssh-server python3 python3-yaml.", "No 'Include /etc/ssh/sshd_config.d': add that line, then re-run (nothing was changed)."], check: "the installer finished without ERROR" },
    { id: "config", title: "Tell the server what to back up", where: "Production server",
      intro: "Save this as /etc/backup-export/config.yaml (root, mode 0600). It is generated from the values on the left; review every line. Backup Center never writes this file.",
      config: true, commands: [...cred, "sudo backup-export validate-config"], expect: "ok: server …, N PostgreSQL, … source(s)",
      ifItFails: ["configuration error: … names the exact field.", "A file path is refused when it is a system secret, an SSH key or the Docker socket."], check: "validate-config says ok" },
    { id: "run", title: "Make the first export by hand", where: "Production server",
      intro: "Run one export now to see the whole path work before anything is scheduled. The application stays online.",
      commands: [`sudo backup-export run --source ${first}`, "sudo backup-export list"], expect: "a line with the export id, e.g. 20261219T010000Z-3fa9c2d1",
      ifItFails: ["pg_auth_failed: wrong password in the credential file.", "pg_insufficient_permissions: GRANT pg_read_all_data TO the role.", "container_not_running: check the Compose project and service names."], check: "the export was listed" },
    { id: "schedule", title: "Schedule it and prove the controls", where: "Production server",
      intro: "Generate the timers from the reviewed config and enable them yourself. Then run the doctor: a successful login proves none of the security controls, the doctor checks them on the host.",
      commands: ["sudo backup-export render-systemd && sudo systemctl daemon-reload", `sudo systemctl enable --now backup-export-${first}.timer backup-export-retention.timer backup-export-status.timer`, "sudo backup-export doctor"], expect: "every line [PASS]", check: "doctor passes",
      ifItFails: ["[FAIL] … names the control that is missing; fix it and re-run the doctor."] },
    { id: "hostkey", title: "Approve the server's host key", where: "Both",
      intro: "Backup Center trusts only a key you verified. Read the fingerprint on the server, then type it into the wizard (step 5).",
      commands: ["ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub"], expect: "256 SHA256:… (ED25519): paste that fingerprint in the wizard; it must match what the wizard shows the server presents.", check: "I compared the fingerprint myself",
      ifItFails: ["'nothing was trusted': the server presented a different key than the one you typed. Stop and find out why."] },
    { id: "test", title: "Test, discover and import", where: "Backup Center",
      intro: "Test SFTP (key, host key, export directory, published status), then Discover exports, create the import sources, and import the first backup. Open the snapshot: checksum and structure are verified automatically.",
      expect: "a snapshot dated when the server finished the export, with verification STRUCTURE_VERIFIED.", check: "the first backup was imported",
      ifItFails: ["SFTP unreachable: network or the address pin; this says nothing about production.", "Host key mismatch: never approve it before verifying on the server.", "No inventory: run `sudo backup-export status` on the server."] },
    { id: "restore", title: "Rehearse a restore (PostgreSQL)", where: "Backup Center",
      intro: "On the snapshot page run the restore verification: it restores each dump into the isolated restore database. Only RESTORE_VERIFIED means the backup is proven restorable (databases only, not roles).",
      expect: "verification class RESTORE_VERIFIED", check: "the restore verification passed" },
  ];
}

/** Replaces the placeholders the reader has not filled in with visible markers, so a copied command is never silently wrong. */
export function missing(i: GuideInputs): string[] {
  const m: string[] = [];
  if (!i.host) m.push("the server address");
  if (!i.centerIp) m.push("Backup Center's address (recommended: pins the key)");
  return m;
}
