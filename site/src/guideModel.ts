/** One validated state for the interactive setup guide AND the documentation pages: every command, unit name and configuration file is derived from it.
 *  No DOM here: it is unit-tested, including against the real CLI (docs/_cli.json, generated from the toolkit's own parser). Only non-sensitive values are ever held:
 *  no passwords, no private keys, no tokens. */
import placeholders from "../../docs/_placeholders.json";

export type Context = "PRODUCTION SERVER" | "BACKUP CENTER SERVER" | "BACKUP CENTER UI" | "ADMIN WORKSTATION" | "INSIDE CONTAINER";
export type Provider = "gitlab" | "postgresql" | "postgresql-standalone" | "files";
export const PROVIDERS: { id: Provider; label: string; blurb: string; docs: string }[] = [
  { id: "gitlab", label: "GitLab (Docker Compose)", blurb: "GitLab's own native backup, run by the toolkit inside the container. No database credentials.", docs: "tutorial-gitlab-read-only" },
  { id: "postgresql", label: "PostgreSQL (Docker Compose)", blurb: "pg_dump of the databases you list, run inside the container. Needs a backup role.", docs: "tutorial-postgresql-read-only" },
  { id: "postgresql-standalone", label: "PostgreSQL (standalone container)", blurb: "A container started with docker run (no Compose labels).", docs: "provider-standalone-postgresql" },
  { id: "files", label: "Application files", blurb: "An approved directory or file, archived as a live copy.", docs: "provider-multiple-apps" },
];
export const TOOLKIT_VERSION: string = placeholders.shared.toolkit_version;

export interface Inputs {
  provider: Provider;
  server_id: string;
  prod_host: string;
  bc_ip: string;
  ssh_port: string;
  pin_key: boolean;
  source_id: string;
  compose_project: string;
  compose_service: string;
  container: string;
  pg_role: string;
  pg_databases: string;
  files_path: string;
  calendar: "daily" | "every6h" | "every12h" | "custom";
  custom_calendar: string;
  keep_last: number;
  min_age_hours: number;
  max_minutes: number;
  include_secrets: boolean;
  extra_gitlab: string[]; // optional config paths inside the container
  enabled: boolean;
}

const bucket = (p: Provider): "gitlab" | "postgresql" | "files" => (p === "gitlab" ? "gitlab" : p === "files" ? "files" : "postgresql");
type Bucket = Record<string, string>;
const P = placeholders as unknown as { shared: Bucket; gitlab: Bucket; postgresql: Bucket; files: Bucket };

export function defaultsFor(provider: Provider): Inputs {
  const b = P[bucket(provider)];
  return {
    provider, server_id: P.shared.server_id, prod_host: "", bc_ip: "", ssh_port: P.shared.ssh_port, pin_key: true,
    source_id: b.source_id, compose_project: b.compose_project ?? "", compose_service: b.compose_service ?? "", container: b.container ?? "", pg_role: P.postgresql.pg_role, pg_databases: P.postgresql.pg_databases,
    files_path: P.files.files_path, calendar: "daily", custom_calendar: "*-*-* 02:30:00", keep_last: 3, min_age_hours: 72, max_minutes: provider === "gitlab" ? 360 : 180, include_secrets: false, extra_gitlab: [], enabled: true,
  };
}

/** Switching provider replaces the provider-specific values with that provider's examples (never leaves another provider's names behind). */
export function withProvider(i: Inputs, provider: Provider): Inputs {
  const d = defaultsFor(provider);
  return { ...d, server_id: i.server_id, prod_host: i.prod_host, bc_ip: i.bc_ip, ssh_port: i.ssh_port, pin_key: i.pin_key, calendar: i.calendar, custom_calendar: i.custom_calendar, keep_last: i.keep_last, min_age_hours: i.min_age_hours };
}

export const SCHEDULES: Record<Inputs["calendar"], { label: string; on_calendar: string; interval: number }> = {
  daily: { label: "Every day at 02:30", on_calendar: "*-*-* 02:30:00", interval: 24 },
  every12h: { label: "Every 12 hours", on_calendar: "*-*-* 00/12:00:00", interval: 12 },
  every6h: { label: "Every 6 hours", on_calendar: "*-*-* 00/6:00:00", interval: 6 },
  custom: { label: "Custom (systemd OnCalendar)", on_calendar: "", interval: 24 },
};
export const onCalendar = (i: Inputs) => (i.calendar === "custom" ? i.custom_calendar : SCHEDULES[i.calendar].on_calendar);
export const intervalHours = (i: Inputs) => SCHEDULES[i.calendar].interval;

/** Names that systemd will really have: always derived from the configured source id. */
export function units(i: Inputs) {
  return { service: `backup-export-${i.source_id}.service`, timer: `backup-export-${i.source_id}.timer`, all_timers: `backup-export-${i.source_id}.timer backup-export-retention.timer backup-export-status.timer` };
}
export function docVars(i: Inputs): Record<string, string> {
  const u = units(i);
  return { ...Object.fromEntries(Object.entries(i).filter(([, v]) => typeof v === "string")) as Record<string, string>, unit_service: u.service, unit_timer: u.timer, toolkit_version: TOOLKIT_VERSION };
}

const ID = /^[a-z0-9][a-z0-9_-]{0,62}$/;
const NAME = /^[A-Za-z0-9][A-Za-z0-9_.-]{0,62}$/;
const HOST = /^[A-Za-z0-9]([A-Za-z0-9.-]{0,251}[A-Za-z0-9])?$/;
const ADDR = /^[0-9a-fA-F:.]{2,45}(\/\d{1,3})?$/;
const FORBIDDEN = ["/etc/shadow", "/etc/gshadow", "/root", "/proc", "/sys", "/dev", "/run/docker.sock", "/var/run/docker.sock"];
const CAL = /^[A-Za-z0-9 :*,./-]{1,80}$/;

export const splitList = (s: string): string[] => s.split(/[\n,]/).map((x) => x.trim()).filter(Boolean);

export function pathProblem(p: string): string | null {
  if (!p.startsWith("/") || p.split("/").includes("..")) return "an absolute path without '..'";
  if (p.split("/").length < 3) return "too broad: use the application's own directory or file";
  if (FORBIDDEN.some((f) => p === f || p.startsWith(`${f}/`)) || /\.ssh\/|id_(rsa|ed25519|ecdsa)|\.docker\/config\.json/.test(p)) return "system secrets, SSH keys and the Docker socket are never backed up";
  return null;
}

/** Field -> message; empty when what the current stage needs is valid. */
export function errors(i: Inputs): Record<string, string> {
  const e: Record<string, string> = {};
  if (!ID.test(i.server_id)) e.server_id = "lower-case letters, digits, - and _";
  if (i.prod_host && !HOST.test(i.prod_host)) e.prod_host = "a host name or IP address";
  if (i.bc_ip && !ADDR.test(i.bc_ip)) e.bc_ip = "an IP address or CIDR, e.g. 203.0.113.10";
  if (!/^\d{1,5}$/.test(i.ssh_port) || Number(i.ssh_port) < 1 || Number(i.ssh_port) > 65535) e.ssh_port = "1-65535";
  if (!ID.test(i.source_id)) e.source_id = "lower-case letters, digits, - and _ (it names the units: backup-export-<id>.timer)";
  if (i.provider === "gitlab" || i.provider === "postgresql") {
    if (!NAME.test(i.compose_project)) e.compose_project = "the Compose project (docker compose ls)";
    if (!NAME.test(i.compose_service)) e.compose_service = "the Compose service name";
  }
  if (i.provider === "postgresql-standalone" && !NAME.test(i.container)) e.container = "the container name (docker ps)";
  if (i.provider === "postgresql" || i.provider === "postgresql-standalone") {
    if (!/^[A-Za-z_][A-Za-z0-9_$.-]{0,62}$/.test(i.pg_role)) e.pg_role = "a PostgreSQL role name";
    const dbs = splitList(i.pg_databases);
    if (dbs.length === 0) e.pg_databases = "list the databases explicitly: none are included automatically";
    else if (dbs.some((d) => d.length > 63 || /[\u0000-\u001f]/.test(d))) e.pg_databases = "invalid database name";
  }
  if (i.provider === "files") {
    const pp = pathProblem(i.files_path);
    if (pp) e.files_path = pp;
  }
  if (i.calendar === "custom" && !CAL.test(i.custom_calendar)) e.custom_calendar = "a systemd OnCalendar expression, e.g. *-*-* 02:30:00";
  if (!Number.isInteger(i.keep_last) || i.keep_last < 1 || i.keep_last > 1000) e.keep_last = "1 or more";
  if (!Number.isInteger(i.min_age_hours) || i.min_age_hours < 0) e.min_age_hours = "0 or more";
  if (!Number.isInteger(i.max_minutes) || i.max_minutes < 1 || i.max_minutes > 1440) e.max_minutes = "1-1440";
  return e;
}

export function missing(i: Inputs): string[] {
  const m: string[] = [];
  if (!i.prod_host) m.push("the production server's address");
  if (!i.bc_ip) m.push("Backup Center's address (pins the key)");
  return m;
}

const pathList = (l: string[]) => `[${l.join(", ")}]`;

/** The proposed /etc/backup-export/config.yaml. `enabled` is explicit on every source. Same schema the toolkit validates. */
export function configYaml(i: Inputs): string {
  const L: string[] = ["version: 1", `server_id: ${i.server_id}`, ""];
  const sched = `      schedule: {on_calendar: "${onCalendar(i)}", expected_interval_hours: ${intervalHours(i)}}`;
  if (i.provider === "gitlab") {
    const files = ["/etc/gitlab/gitlab.rb", ...i.extra_gitlab];
    L.push("gitlab:", "  instances:", `    - id: ${i.source_id}`, `      enabled: ${i.enabled}`, "      deployment: docker-compose", `      project: ${i.compose_project}`, `      service: ${i.compose_service}`,
      `      config_files: ${pathList(files)}          # paths INSIDE the container`, `      include_secrets: ${i.include_secrets}              # true adds gitlab-secrets.json and marks the archive sensitive`, sched, "");
  } else if (i.provider === "postgresql" || i.provider === "postgresql-standalone") {
    const dbs = splitList(i.pg_databases).map((d) => JSON.stringify(d)).join(", ");
    L.push("postgresql:", "  instances:", `    - id: ${i.source_id}`, `      enabled: ${i.enabled}`);
    if (i.provider === "postgresql") L.push("      deployment: docker-compose", `      project: ${i.compose_project}`, `      service: ${i.compose_service}`);
    else L.push("      deployment: docker", `      container: ${i.container}`);
    L.push(`      username: ${i.pg_role}`, `      databases: [${dbs}]          # explicit: nothing is ever added automatically`, "      globals_backup: true                     # roles, without password hashes",
      `      credential_ref: ${i.source_id}                  # file /etc/backup-export/credentials/${i.source_id} (root, 0600)`, sched, "");
  } else {
    L.push("files:", "  sources:", `    - id: ${i.source_id}`, `      enabled: ${i.enabled}`, `      path: ${i.files_path}`, sched.replace("      schedule", "      schedule"), "");
  }
  L.push(`retention: {minimum_age_hours: ${i.min_age_hours}, keep_last_successful: ${i.keep_last}}`, `limits: {max_concurrent_backups: 1, min_free_disk_percent: 20, max_execution_minutes: ${i.max_minutes}}`);
  return L.join("\n") + "\n";
}

// ------------------------------------------------------------------------------------------------ stages
export type Block =
  | { kind: "commands"; ctx: Context; lines: string[]; note?: string; file?: string }
  | { kind: "yaml"; ctx: Context; file: string; body: string }
  | { kind: "ui"; ctx: Context; steps: string[] }
  | { kind: "output"; body: string }
  | { kind: "note"; tone: "info" | "warning"; text: string };
export interface Stage {
  id: string;
  title: string;
  objective: string;
  fields: ("provider" | "servers" | "deployment" | "ssh" | "config")[];
  blocks: Block[];
  verify: string;
  fails: { code: string; text: string }[];
  docs: { label: string; slug: string; section?: string }[];
}

export function parseDockerLabels(text: string): { container: string; project: string; service: string; image: string }[] {
  const out = [];
  for (const ln of text.split("\n")) {
    const c = ln.split(/\t| {2,}/).map((x) => x.trim());
    if (c.length >= 3 && c[0] && NAME.test(c[0])) out.push({ container: c[0], project: c[1] ?? "", service: c[2] ?? "", image: c[3] ?? "" });
  }
  return out;
}

export function stages(i: Inputs): Stage[] {
  const u = units(i);
  const from = i.pin_key ? ` --from-ip ${i.bc_ip || "<BACKUP_CENTER_IP>"}` : "";
  const host = i.prod_host || "<PRODUCTION_ADDRESS>";
  const isPg = i.provider === "postgresql" || i.provider === "postgresql-standalone";
  const ct = i.provider === "postgresql-standalone" ? i.container : i.provider === "files" ? "" : i.container;
  const cred = isPg ? [`sudo install -m 0600 /dev/null /etc/backup-export/credentials/${i.source_id}`, `sudoedit /etc/backup-export/credentials/${i.source_id}      # the password of ${i.pg_role}, nothing else`] : [];
  const yaml = configYaml(i);
  const provLabel = PROVIDERS.find((p) => p.id === i.provider)!;
  const labelCmd = `docker ps --format '{{.Names}}\\t{{.Label "com.docker.compose.project"}}\\t{{.Label "com.docker.compose.service"}}\\t{{.Image}}'`;
  const resolveHint = isPg && i.provider === "postgresql" ? "docker exec -it " + (ct || "<container>") + " psql -U postgres -c \"CREATE ROLE " + i.pg_role + " LOGIN PASSWORD '<a-long-random-password>'\"" : "";
  return [
    { id: "provider", title: "Choose the provider", objective: "Pick what the production server should back up. Only the questions for that provider are asked.", fields: ["provider"],
      blocks: [{ kind: "note", tone: "info", text: provLabel.blurb + (i.provider === "gitlab" ? " GitLab needs no database role and no database password." : "") }],
      verify: "I chose the provider", fails: [], docs: [{ label: "Choose your backup architecture", slug: "start-choose-architecture" }, { label: provLabel.label, slug: provLabel.docs }] },
    { id: "servers", title: "Describe the two servers", objective: "Name the production server and Backup Center's address. The PRODUCTION SERVER runs the application and the toolkit; Backup Center only downloads.", fields: ["servers"],
      blocks: [{ kind: "ui", ctx: "BACKUP CENTER UI", steps: ["Open Read-only Export, then Register a server", `Server id ${i.server_id}, Host ${host}, SSH port ${i.ssh_port}, Export account backup-export`, i.pin_key ? `Pin the key to ${i.bc_ip || "<BACKUP_CENTER_IP>"} (the address your production server sees Backup Center connect from; with Docker or NAT, the host's public address)` : "Key pinning is off: any address may use the key if it is stolen (not recommended)", "Copy the public key it shows: you save it on the production server in step 5"] },
        { kind: "note", tone: "info", text: "The private key stays in Backup Center and is never shown. The client key identifies Backup Center to the server; the host key (step 10) identifies the server to Backup Center." }],
      verify: "the server is registered and I copied the public key", fails: [{ code: "key_rejected", text: "Backup Center says the server rejected the key" }, { code: "hostkey_mismatch", text: "host key mismatch" }], docs: [{ label: "SSH and SFTP", slug: "ro-ssh-sftp" }] },
    { id: "deployment", title: "Identify the application deployment", objective: "Find the real names Docker uses. Guessing project and service names is a common mistake.", fields: ["deployment"],
      blocks: i.provider === "files" ? [{ kind: "commands", ctx: "PRODUCTION SERVER", lines: [`ls -ld ${i.files_path}`, `findmnt -T ${i.files_path}`] }, { kind: "note", tone: "warning", text: "Never point a files source at a live database volume: use the PostgreSQL provider. A files export is a live copy and not application-consistent." }]
        : [{ kind: "commands", ctx: "PRODUCTION SERVER", lines: ["docker compose ls", labelCmd], note: "Read the Compose project and service from the labels. A standalone container (no Compose) has none: use its name." },
          ...(i.provider === "gitlab" ? [{ kind: "commands" as const, ctx: "PRODUCTION SERVER" as const, lines: [`docker inspect -f '{{.State.Health.Status}}' ${ct}`, `docker exec ${ct} cat /opt/gitlab/embedded/service/gitlab-rails/VERSION`, `docker exec ${ct} head -1 /opt/gitlab/version-manifest.txt`], note: "Write the version and edition down: a restore only works into the same version and edition." }] : []),
          ...(resolveHint ? [{ kind: "commands" as const, ctx: "INSIDE CONTAINER" as const, lines: [resolveHint, `docker exec -it ${ct || "<container>"} psql -U postgres -c "GRANT pg_read_all_data TO ${i.pg_role}"`], note: "Create a dedicated backup role once (PostgreSQL 14+). Never use a superuser. Type the real password yourself; this guide never asks for it." }] : [])],
      verify: "I know the real project/service (or container) names", fails: [{ code: "compose_project_not_found", text: "no running container for the project/service" }], docs: [{ label: "Identify the deployment", slug: provLabel.docs }] },
    { id: "ssh", title: "SSH security", objective: "Understand what the installer creates, and that you do not create the account by hand.", fields: ["ssh"],
      blocks: [{ kind: "note", tone: "info", text: "The installer creates the backup-export account itself: no password, shell /usr/sbin/nologin, no sudo, not in the docker group, its own group only. It is used only for restricted, read-only SFTP in a chroot. The root-owned toolkit makes the backups through systemd; Backup Center only downloads." },
        { kind: "commands", ctx: "PRODUCTION SERVER", lines: ["id backup-export", "getent passwd backup-export", "groups backup-export", "sudo backup-export doctor --no-sshd"], note: "Run these after installing (step 5). Expected: one group, /usr/sbin/nologin, no [FAIL]." }],
      verify: "I understand the account is created by the installer", fails: [{ code: "privileged_account", text: "the account has a shell or privileged groups" }], docs: [{ label: "SSH and SFTP", slug: "ro-ssh-sftp" }, { label: "Security controls", slug: "ref-security-controls" }] },
    { id: "install", title: "Install the toolkit", objective: "Get a verified package and install it. No curl | bash. GitLab and your containers are not touched.", fields: [],
      blocks: [{ kind: "commands", ctx: "ADMIN WORKSTATION", lines: ["git clone https://github.com/aliysefian/backup-center && cd backup-center", `git checkout export-v${TOOLKIT_VERSION}`, "bash tools/backup-export/release.sh dist", `scp dist/backup-export-${TOOLKIT_VERSION}.tar.gz dist/backup-export-${TOOLKIT_VERSION}.tar.gz.sha256 you@${host}:/tmp/`], note: "Or download both files from the repository's Releases page once export-v" + TOOLKIT_VERSION + " is published." },
        { kind: "commands", ctx: "PRODUCTION SERVER", lines: ["sudo tee /tmp/backup-center.pub >/dev/null   # paste the public key from step 2, then Ctrl-D", "cd /tmp", `sha256sum -c backup-export-${TOOLKIT_VERSION}.tar.gz.sha256`, `tar xzf backup-export-${TOOLKIT_VERSION}.tar.gz && cd backup-export-${TOOLKIT_VERSION}`, `sudo ./install.sh --pubkey-file /tmp/backup-center.pub${from}`] },
        { kind: "output", body: `backup-export-${TOOLKIT_VERSION}.tar.gz: OK` }],
      verify: "the checksum was OK and the installer finished without ERROR", fails: [{ code: "key_rejected", text: "sshd rejected the configuration (the installer restored the previous state)" }], docs: [{ label: "Install the toolkit", slug: "ro-install-toolkit" }] },
    { id: "config", title: "Generate and review the configuration", objective: "Review the generated file, then save it on the production server. Every source says enabled explicitly.", fields: ["config"],
      blocks: [...(cred.length ? [{ kind: "commands" as const, ctx: "PRODUCTION SERVER" as const, lines: cred, note: "The password lives only in this root-only file, never in config.yaml and never in this guide." }] : []),
        { kind: "yaml", ctx: "PRODUCTION SERVER", file: "/etc/backup-export/config.yaml", body: yaml },
        { kind: "commands", ctx: "PRODUCTION SERVER", lines: ["sudo backup-export validate-config"] },
        { kind: "output", body: `ok: server ${i.server_id}, ${isPg ? 1 : 0} PostgreSQL, ${i.provider === "gitlab" ? 1 : 0} GitLab, ${i.provider === "files" ? 1 : 0} file source(s)\n  ${i.source_id.padEnd(28)} ${(i.provider === "gitlab" ? "gitlab" : i.provider === "files" ? "files" : "postgresql_logical").padEnd(20)} ${i.enabled ? "enabled" : "DISABLED (enabled: false): no timer, `run` refuses it"}` }],
      verify: "validate-config lists the source as enabled", fails: [{ code: "config_invalid", text: "configuration error: unknown key" }, { code: "disabled", text: "the source is disabled" }], docs: [{ label: "Configuration schema", slug: "ref-config-schema" }, { label: "Configure sources", slug: "ro-configure-sources" }] },
    { id: "validate", title: "Validate and diagnose", objective: "Find predictable failures in the first second, not at the end of a long backup.", fields: [],
      blocks: [{ kind: "commands", ctx: "PRODUCTION SERVER", lines: ["sudo backup-export validate-config", `sudo backup-export preflight --source ${i.source_id}`, `sudo backup-export doctor --source ${i.source_id}`], note: "preflight tests the Compose resolution, the tool, the disk, and that the atomic publication rename works (also inside the systemd sandbox once units exist)." }],
      verify: "no [FAIL] in preflight", fails: [{ code: "container_not_running", text: "container not running" }, { code: "publish_cross_mount", text: "Invalid cross-device link / EXDEV" }, { code: "low_disk", text: "insufficient disk space" }], docs: [{ label: "Doctor and diagnostics", slug: "ops-diagnostics" }] },
    { id: "run", title: "Run the first backup", objective: "Make one export now and watch the seven stages. Generation done, publication done, import done and restore tested are four different things.", fields: [],
      blocks: [{ kind: "commands", ctx: "PRODUCTION SERVER", lines: [`sudo backup-export run --source ${i.source_id}`, "sudo backup-export list"], note: "By hand, in your terminal. After step 9 you can do the same under the real systemd sandbox: sudo systemctl start --no-block " + u.service },
        { kind: "output", body: "INFO [1/7] Validating source configuration\nINFO [2/7] Checking disk space and publication compatibility\nINFO [3/7] Resolving the container\nINFO [4/7] Running the backup\nINFO [5/7] Collecting the backup and the configuration files\nINFO [6/7] Generating manifest and checksums\nINFO [7/7] Publishing the completed export\nINFO Export <id> published ... Backup generation AND publication are complete; Backup Center has not imported it yet" }],
      verify: "the last line says published and list shows the export", fails: [{ code: "disabled", text: "<source> is disabled" }, { code: "gitlab_backup_failed", text: "gitlab-backup create failed" }, { code: "pg_auth_failed", text: "PostgreSQL authentication failed" }, { code: "busy", text: "another run holds the lock" }], docs: [{ label: "Failed backup recovery", slug: "ops-failed-backup-recovery" }] },
    { id: "schedule", title: "Configure scheduling", objective: "Generate the systemd units from the configuration; the printed commands carry your exact source id. Enabling a timer schedules the next run, it does not run one now.", fields: [],
      blocks: [{ kind: "commands", ctx: "PRODUCTION SERVER", lines: ["sudo backup-export render-systemd"], note: "Writes the units and prints the commands below for your source id." },
        { kind: "commands", ctx: "PRODUCTION SERVER", lines: ["sudo systemctl daemon-reload", `sudo systemctl enable --now ${u.all_timers}`, "systemctl list-timers 'backup-export-*'", `sudo systemctl start --no-block ${u.service}`, `sudo journalctl -u ${u.service} -f`, "sudo backup-export schedule", "sudo backup-export doctor"] },
        { kind: "note", tone: "info", text: `Units: ${u.service} (one run), ${u.timer} (when), backup-export-retention.{service,timer} (daily), backup-export-status.{service,timer} (every 15 minutes).` }],
      verify: "list-timers shows my timer and doctor has no FAIL", fails: [{ code: "timer_unit_missing", text: "Unit file … .timer does not exist" }, { code: "service_failed", text: "service failed" }], docs: [{ label: "systemd units", slug: "ref-systemd" }, { label: "Scheduling", slug: "ro-scheduling" }] },
    { id: "import", title: "Connect Backup Center and import", objective: "Approve the host key by a fingerprint you read on the server, then test, discover and import.", fields: [],
      blocks: [{ kind: "commands", ctx: "PRODUCTION SERVER", lines: ["ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub"], note: "Read this on the server. This is the host key (the server's identity), not the client key from step 2." },
        { kind: "ui", ctx: "BACKUP CENTER UI", steps: ["Approve the host key: type the SHA256:... fingerprint you just read", "Test SFTP", "Discover exports", `Tick ${i.source_id}, then Create import sources`, "Import now; open the snapshot", "Automatic imports need no setup: new exports are looked for every 30 minutes"] },
        { kind: "note", tone: "info", text: "Backup Center can list and download completed exports. It cannot run a command, reach Docker, trigger a backup, or change or delete anything on the server." }],
      verify: "the first export was imported", fails: [{ code: "key_rejected", text: "the server rejected the export key" }, { code: "hostkey_mismatch", text: "host key mismatch" }, { code: "sftp_unreachable", text: "SFTP connection failed" }, { code: "no_exports_discovered", text: "no exports discovered" }], docs: [{ label: "Import backups", slug: "ro-import" }] },
    { id: "recovery", title: "Verify recoverability", objective: "An import proves the file arrived intact, not that it restores. Only a restore proves that.", fields: [],
      blocks: i.provider === "gitlab"
        ? [{ kind: "note", tone: "warning", text: "Backup Center never labels an imported GitLab export restore-verified. Rehearse on an isolated host with the exact version and edition from the manifest, no outbound mail, then log in and open a project." },
          { kind: "commands", ctx: "ADMIN WORKSTATION", lines: ["# follow the GitLab restore rehearsal in the tutorial (step 11)", "docker exec gitlab-rehearsal gitlab-backup restore BACKUP=<export-id>", "docker exec gitlab-rehearsal gitlab-rake gitlab:check SANITIZE=true"] }]
        : isPg ? [{ kind: "ui", ctx: "BACKUP CENTER UI", steps: ["Open the snapshot, then Run restore verification (isolated restore database, databases only)", "Only the class RESTORE_VERIFIED means proven restorable"] }]
          : [{ kind: "commands", ctx: "ADMIN WORKSTATION", lines: ["mkdir /restore && tar -xzf " + i.source_id + ".tar.gz -C /restore"], note: "Files are live copies, not application-consistent." }],
      verify: "a restore succeeded for this backup", fails: [{ code: "gitlab_version_mismatch", text: "GitLab version mismatch" }], docs: [{ label: "Verify and restore", slug: "ro-verify-restore" }] },
  ];
}

export function allCommands(stage: Stage): string[] {
  return stage.blocks.flatMap((b) => (b.kind === "commands" ? b.lines : []));
}

/** Names accepted by the real CLI, from docs/_cli.json (generated from the toolkit's own parser). */
export function commandProblems(lines: string[], cli: { commands: Record<string, { flags: string[] }> }): string[] {
  const bad: string[] = [];
  for (const ln of lines) {
    const m = /^(?:sudo\s+)?backup-export\s+(.*)$/.exec(ln.split("   #")[0].trim());
    if (!m) continue;
    const toks = m[1].split(/\s+/).filter(Boolean);
    const cmd = toks.find((t) => !t.startsWith("--"));
    if (!cmd || !(cmd in cli.commands)) { bad.push(ln); continue; }
    for (const t of toks) if (t.startsWith("--") && !cli.commands[cmd].flags.includes(t)) bad.push(ln);
  }
  return bad;
}
