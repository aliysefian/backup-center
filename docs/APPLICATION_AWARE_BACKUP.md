# Application-aware backups (GitLab)

Backup Center can back up an application with **the application's own backup tool** instead of copying its live data files. The first provider is **GitLab** (Community and Enterprise Edition) running in **Docker** or **Docker Compose** on a server reached over SSH. GitLab keeps running by default; nothing is stopped unless you choose the maintenance window explicitly.

Why not just back up the Docker volumes? A live copy of PostgreSQL and Gitaly files changes while it is read. That produces "file changed as we read it" errors, repeated retries, and a database copy that may not be recoverable. GitLab's `gitlab-backup create` produces a consistent set of dumps and archives (see [what it does and does not guarantee](#4-consistency-and-trust-model)). Existing Docker-volume sources keep working; this feature is additive and both can coexist.

Contents: [1 Quick start](#1-quick-start) · [2 How it works](#2-how-it-works) · [3 Field reference](#3-field-reference) · [4 Consistency and trust model](#4-consistency-and-trust-model) · [5 Retry, resume and locking](#5-retry-resume-and-locking) · [6 Configuration, secrets and dependencies](#6-configuration-secrets-and-dependencies) · [7 Storage and retention](#7-storage-and-retention) · [8 Verification and restore](#8-verification-and-restore) · [9 Hooks](#9-hooks) · [10 UI, API and notifications](#10-ui-api-and-notifications) · [11 Permissions and security](#11-permissions-and-security) · [12 Troubleshooting](#12-troubleshooting) · [13 Upgrade and rollback](#13-upgrade-and-rollback) · [14 Limitations and testing status](#14-limitations-and-testing-status)

## 1. Quick start

1. **Prepare the GitLab server.** An SSH user that can run `docker` (this is root-equivalent on that host, see [section 11](#11-permissions-and-security)), plus `flock`, `setsid`, `nohup`, `sha256sum`, `tar`, `df` and `rsync`. Create the key and pin the host key as in [SSH_SETUP.md](SSH_SETUP.md).
2. **Add the source.** *Sources → Add application backup* (or *Applications → Add GitLab backup*). The wizard has seven steps: server, GitLab installation (with **Discover**), scope and dependencies, storage destination, schedule and retention, preflight checks, review.
3. **Run the preflight checks** (wizard step 6, or *Sources → Test connection*). Blocking problems (missing container, no `gitlab-backup`, not enough disk) must be fixed; warnings do not stop a backup.
4. **Run one backup by hand** (*Sources → Run*) and open the job: the *Backup execution* timeline shows every stage.
5. **Open the snapshot.** It shows *Application-native* (consistency) and *Structure verified* (verification). It is **not** "restore verified" until you run a restore verification ([section 8](#8-verification-and-restore)).
6. Enable the schedule, assign an offsite repository ([OFFSITE_STORAGE.md](OFFSITE_STORAGE.md)) and keep a copy of `secrets/restic_password`, `secrets/manifest_signing_key` and `secrets/offsite_key` off the server.

A YAML example is in [BACKUP_CONFIGURATION.md](BACKUP_CONFIGURATION.md#application-gitlab).

## 2. How it works

```mermaid
flowchart LR
    UI[Web UI / CLI / API] --> Q[(Durable job queue)]
    S[Scheduler] --> Q
    Q --> W[Worker]
    W --> O[Application runner<br/>stage checkpoints]
    O --> P[Provider registry]
    P --> G[GitLab provider]
    P -.future.-> X[Other application providers]
    G -- SSH --> H[(GitLab host<br/>docker exec gitlab-backup create)]
    O --> T[rsync transfer<br/>resumable]
    T --> V[Verification<br/>SHA-256, tar structure,<br/>backup_information.yml]
    V --> C[Existing storage commit<br/>restic, signed manifest, retention]
    C --> R[Optional offsite S3 replication]
```

The provider only knows GitLab. Scheduling, the queue, SSH, rsync, restic, signed manifests, retention, notifications and offsite replication are the **existing** components; the new code adds the provider contract, the stage engine and the GitLab specifics.

### Execution stages

Every run is one job with nine persisted stages (*Jobs → job → Backup execution*):

| Stage | What happens |
| --- | --- |
| `preflight` | Local storage and tools, SSH, Docker, container running and healthy, `gitlab-backup` present, backup directory writable, source disk space, no other GitLab backup running, remote lock free. Always re-run. |
| `lock` | Reconciles leftovers of earlier runs of this source (a still-running generation blocks this run; a finished or dead one is cleaned), reads GitLab's version, edition and settings, creates the private execution directory on the host. |
| `generate` | Starts `gitlab-backup create BACKUP=<execution name> CRON=1 [STRATEGY=copy] [SKIP=...]` **detached** from SSH (`nohup setsid`, under a remote `flock`) and waits for it. |
| `artifacts` | Identifies *exactly* the archive named after this execution (`<name>_gitlab_backup.tar`), checks that its size is stable, computes SHA-256 on the host. If the SSH user cannot read GitLab's backup directory the archive is copied with `docker cp` into the private directory. |
| `config` | Captures the configuration archive (`/etc/gitlab` without `config_backup`), the `docker inspect` output and any extra host files; records row counts from GitLab's database for later restore validation. |
| `transfer` | `rsync --partial` pulls each artifact; SHA-256 is recomputed locally per artifact and checkpointed. |
| `verify` | Archive structure and content checks ([section 8](#8-verification-and-restore)). |
| `commit` | The existing storage commit: encrypted restic repository, signed manifest, snapshot record. |
| `cleanup` | Only now are the generated archive and the private execution directory removed on the host. A failure here never fails the backup. |

```mermaid
stateDiagram-v2
    [*] --> preflight
    preflight --> lock
    lock --> generate
    generate --> artifacts: exit 0 and archive exists
    generate --> failed: gitlab-backup failed
    artifacts --> config
    config --> transfer
    transfer --> transfer: transient failure, backoff
    transfer --> verify
    verify --> commit
    verify --> quarantined: checksum or structure invalid
    commit --> cleanup
    cleanup --> [*]
```

The job states shown elsewhere in the UI (`PREFLIGHT`, `SOURCE_PREPARATION`, `FILE_TRANSFER`, `ARCHIVE_VERIFICATION`, `REPOSITORY_COMMIT`) are unchanged. The stage table is stored separately (`application_executions`), so the existing "one active job per source" rule and every existing page keep working.

### What is stored

A GitLab snapshot is an ordinary snapshot in the same inventory as every other backup. Its payload is:

```
gitlab/gitlab-backup.tar        the native GitLab archive
gitlab/gitlab-config.tar        /etc/gitlab: gitlab.rb, gitlab-secrets.json, ssl/, trusted-certs/, SSH host keys   (contains secrets)
gitlab/container-inspect.json   docker inspect output: image, mounts, environment                                  (contains secrets)
gitlab/host-files.tar           extra files you listed (compose file, .env)                                       (contains secrets)
manifest.json, manifest.sig, checksums.sha256, backup-report.json, verification.json
```

## 3. Field reference

These are the fields of the `application` section of a source (`type: gitlab`). In the wizard each one is a form field; in YAML/API it is the same name. An application source **cannot also** contain `postgresql`, `directories` or `docker`: create a separate source.

### Server (wizard step 1) and `ssh`

| Field | Meaning |
| --- | --- |
| Source ID (`id`) | Permanent identifier (`[a-z0-9][a-z0-9_-]*`). Used in storage paths; cannot be changed later. |
| Display name (`name`) | Label in the UI. |
| Registered server / New server | *Registered server* reuses the SSH user, key and pinned host key of an existing source (only file paths are copied, never the key). *New server* takes host, port, user, private key and trusted host key. |
| SSH host / port / username | The GitLab host. The user must be allowed to run `docker`. |
| Remote temp directory (`ssh.remote_tmp_dir`) | Where private per-run directories (`bc-<job id>`) and the lock file (`bc-gitlab-<source>.lock`) are created on the host. Default `/var/tmp`. |
| SSH private key | OpenSSH/PEM key **without passphrase**; write-only, stored as a `0600` file, never shown again. |
| Trusted host key (`known_hosts`) | Strict host-key checking is always on. Use *Discover host key* and confirm the fingerprint out of band. |

### GitLab installation (wizard step 2)

| Field | Default | Meaning |
| --- | --- | --- |
| `deployment` | `docker` | `docker`: `docker exec <container> …`. `docker-compose`: `docker compose … exec -T <service> …`. |
| `container` | none | Container name (deployment `docker`). |
| `compose_file` | none | Absolute path of the compose file on the host (deployment `docker-compose`). |
| `compose_service` | none | Service name inside that compose file, usually `gitlab`. |
| `compose_project` | none | Optional compose project name (`-p`). |
| `compose_project_directory` | none | Optional `--project-directory`. |
| `backup_path` | `/var/opt/gitlab/backups` | Directory **inside the container** where GitLab writes the archive (`gitlab_rails['backup_path']`). Not the host path. Discovery reads it from `gitlab.rb`. |
| `config_path` | `/etc/gitlab` | Directory inside the container with `gitlab.rb`, `gitlab-secrets.json`, `ssl/`, `trusted-certs/` and the SSH host keys. |

**Discover** lists GitLab containers on the host and reads, **read-only**: image, edition (CE/EE), version, health, compose project/service/working directory, mounts, `backup_path`, free disk space in it, existing archives, external dependencies and GitLab Runner containers. Nothing on the host is modified. If a value cannot be read, the wizard says so and you fill it in manually.

### Scope and dependencies (wizard step 3)

| Field | Default | Meaning |
| --- | --- | --- |
| `strategy` | `default` | `default` streams data with tar; on a busy instance GitLab can fail with *file changed as we read it*. `copy` (`STRATEGY=copy`) copies data to a temporary location first: reliable, but needs extra temporary disk space on the host. |
| `skip` | `[]` | Components **excluded** from the native backup (`SKIP=`): `db`, `uploads`, `builds`, `artifacts`, `lfs`, `terraform_state`, `registry`, `pages`, `repositories`, `packages`, `ci_secure_files`, `external_diffs`. Recorded in the manifest. |
| `include_config` | `true` | Capture `gitlab.rb`, `gitlab-secrets.json`, certificates, SSH host keys. GitLab's own backup does **not** contain them; without `gitlab-secrets.json` a restored GitLab cannot decrypt stored secrets. |
| `extra_files` | `[]` | Absolute host paths archived with the configuration (compose file, `.env`). |
| `consistency` | `none` | `none`: GitLab stays online. `quiesce_workers`: **explicit maintenance mode**: `puma` and `sidekiq` are stopped for the generation window and always restarted (also after a failure, a cancel or a crash; see [section 5](#5-retry-resume-and-locking)). |
| `remove_remote_artifact` | `true` | Remove the generated archive from GitLab's backup directory **after** the snapshot is durably stored. |
| `acknowledged_dependencies` | `[]` | External dependencies you state are protected by another backup. Only silences the warning; Backup Center does not verify that other backup. |
| `capture_inventory` | `true` | Read-only counts of users/projects/issues/merge requests and a few project paths from GitLab's database, recorded in the manifest so a restore verification can check the amount of restored data. Set to `false` if project paths must not appear in the manifest. |

### Schedule, retention and objectives (wizard step 5)

These are the normal source fields; see [BACKUP_CONFIGURATION.md](BACKUP_CONFIGURATION.md#schedule). `schedule.times`/`timezone` choose when it runs, `retention.daily/weekly/monthly/yearly` how many backups are kept (the last known-good and pinned backups are always kept), `objectives.rpo_hours` the maximum acceptable age of the newest backup.

### Timeouts and retries

| Field | Default | Meaning |
| --- | --- | --- |
| `backup_timeout_seconds` | 21600 (6 h) | How long to wait for GitLab to finish. On expiry the run stops **without** killing GitLab; the generation keeps running and is reconciled by the next run. |
| `transfer_timeout_seconds` | 21600 | Time limit of one transfer/`docker cp` attempt. Expiry is a transient failure: only the transfer is retried. |
| `stage_retry_attempts` | 3 | Attempts per stage inside one run (transient failures only). |
| `stage_retry_base_seconds` | 30 | First backoff; doubles per attempt, capped at 10 minutes. |

### Hooks and restore verification

See [section 9](#9-hooks) (`hooks`) and [section 8](#8-verification-and-restore) (`restore_verification`).

## 4. Consistency and trust model

Three different questions are answered separately and never merged:

| Question | Where you see it |
| --- | --- |
| Did the transfer arrive intact? | SHA-256 per artifact (source vs backup server), job resource matrix |
| How consistent was the backup *generation*? | **Consistency class** |
| How far has it been proven recoverable? | **Verification class** |

**Consistency class** (`consistency_class`):

| Value | Meaning |
| --- | --- |
| `UNKNOWN` | No guarantee recorded. All snapshots created before this feature keep it; nothing is reclassified. |
| `LIVE_FILE_COPY` | Files were copied while the application kept writing (classic best-effort backups). |
| `CRASH_CONSISTENT` | Reserved for a snapshot mechanism that really provides it. Not assigned by the GitLab provider. |
| `APPLICATION_NATIVE` | Generated by GitLab's own tool while GitLab kept running. **Not an atomic snapshot** across PostgreSQL, Gitaly repositories, uploads and the other components. |
| `APPLICATION_QUIESCED` | Same tool, but in the explicit maintenance mode (`puma` and `sidekiq` stopped) and restored afterwards. Still not an atomic snapshot of external dependencies. |

**Verification class** (`verification_class`): `NOT_VERIFIED` → `CHECKSUM_VERIFIED` (transfer bit-exact) → `STRUCTURE_VERIFIED` (archive structure and content checked) → `RESTORE_VERIFIED` (restored into an isolated GitLab and validated). `VERIFICATION_FAILED` if a restore verification failed. **Only `RESTORE_VERIFIED` is ever shown in green.** A successful checksum is never treated as proof of application consistency.

The signed manifest records the class, `"atomic_snapshot": false`, the application version/edition, artifact sizes and checksums, configuration coverage, external dependencies, skipped components, the recovery inventory, stage statistics (attempts, reuse) and the recovery requirements. It contains no secret values.

## 5. Retry, resume and locking

The problem this solves: restarting a large backup from the beginning on every hiccup. The cause and the fix are documented in [application-aware-backup-audit.md](application-aware-backup-audit.md#2-why-live-docker-backups-restart-or-repeat-root-cause).

```mermaid
sequenceDiagram
    participant W as Worker
    participant DB as Stage checkpoints
    participant H as GitLab host
    W->>H: start gitlab-backup (detached, flock)
    H-->>W: SSH connection lost
    Note over W,H: backup keeps running on the host
    W->>DB: generate = running
    W->>H: reconnect, read pid/exit files + docker top
    H-->>W: finished, exit 0, archive complete
    W->>DB: generate = completed
    W->>H: rsync artifact (connection drops)
    W->>DB: transfer = failed, retry reason recorded
    Note over W: worker restarts
    W->>DB: load execution, generate/artifacts/config completed
    W->>H: validate archive still present (REUSED)
    W->>H: rsync resumes the partial file
    W->>W: verify, commit, cleanup
```

* **One execution per job.** Retries, worker restarts and a graceful shutdown re-enter the same execution. Completed stages are validated and **reused** (shown as *Reused* in the timeline); their results are not regenerated. If the archive is gone, only then is the stage run again.
* **Transient failures are retried inside the stage** with exponential backoff (SSH loss, rsync exit 10/12/30/35/255, timeouts). Permanent failures (GitLab exited non-zero, a hook failed, invalid configuration) are **not** retried automatically; a failed native backup is never repeated blindly.
* **The generation survives SSH loss.** It runs under `nohup setsid`, writes `pid` and (atomically) `exit` files in a private directory and holds a `flock`. On reconnect the run reads those files, checks the process (PID plus its command line, to survive PID reuse) and asks the container (`docker top`) whether a backup with this execution's name is still running. A killed `docker exec` client while GitLab keeps going is **followed**, not restarted. If the process is gone without a result, a complete archive (`tar -tf` succeeds) is **reused**; otherwise the partial archive is removed and the backup is generated again.
* **Unknown never means "start again".** If the launch could not be confirmed, the run waits 120 s; if the state is still unknown it stops with `remote_state_unknown` instead of risking two simultaneous GitLab backups.
* **Locking.** Inside Backup Center the existing rule "one active job per source" applies (database-enforced). On the host a `flock` (per source) is held by the detached process itself, and preflight refuses to start while any other `gitlab:backup` process is running in the container. The kernel releases the lock when the process dies, so there is no stale lock to clean up; a lost SSH connection never releases or overrides a lock by itself.
* **Maintenance mode is crash-safe.** Which services were stopped is recorded *before* stopping them. They are restarted as soon as the generation ends, and again in the failure path; a later run restores services left stopped by a crashed run.
* **Cancellation.** Cancelling stops waiting; a generation already running on the host is left alone (never killed mid-write) and reconciled by the next run.
* **Safe cleanup.** The archive inside GitLab's backup directory is only removed after the snapshot is stored and verified. After a failed run only the private execution directory is removed; the archive stays in GitLab's own backup directory and expires with `gitlab_rails['backup_keep_time']`. Keep that in mind on a small disk.

## 6. Configuration, secrets and dependencies

GitLab's backup does not contain `gitlab.rb`, `gitlab-secrets.json`, TLS keys and certificates, SSH host keys, Redis data (queued jobs), object storage contents, Mattermost data or global server hooks. Backup Center therefore captures the configuration separately (`include_config`) and reports what is still missing:

* After each run the manifest and the *Applications* page list **external dependencies** with a coverage value: `native` (data is included in the native backup), `not_covered` (needs its own backup) or `unknown`. Detected from `gitlab.rb` and `GITLAB_OMNIBUS_CONFIG`: external PostgreSQL, external Redis, object storage, Container Registry storage (filesystem vs S3/GCS/Azure), custom repository storage, remote backup upload, GitLab Runner containers on the same host.
* The registry metadata database and runner configuration are **not** claimed to be covered unless shown as `native`.
* Only a fixed list of keys is read from the configuration; values of credential-like keys are replaced by `<redacted>`, and the raw configuration text is never stored or logged.
* The three configuration artifacts are flagged *contains secrets*. They are stored encrypted (restic) and can only be downloaded or exported by an **administrator** with an explicit acknowledgement (`acknowledge_sensitive=true`; the UI asks for confirmation); both are audited (`snapshot.download_sensitive`). With `storage_mode: filesystem` they would be stored unencrypted, which the wizard and the job warn about.
* Missing `gitlab-secrets.json` or `gitlab.rb` in the archive raises the *configuration backup incomplete* event, a job warning, and makes the snapshot **Not ready** in the recovery-readiness view.

## 7. Storage and retention

* GitLab snapshots use the **same** local restic repository, signed manifests, retention planner and offsite replication as every other backup. A replication failure after a successful local commit is shown separately and never affects the local backup.
* A failed run creates no snapshot, so it can never replace or remove the previous good backup; retention always keeps the newest verified snapshot and anything pinned.
* **Capacity.** The native archive is one large file that changes between runs, so restic deduplicates it poorly. This is not measured here; plan for about one full archive per retained backup plus the one being created plus about 30 % headroom, and check *Storage* after the first runs. For example with 16 GB of storage and a 2 GB archive, `retention.daily: 3` and the other counts at `0` is realistic; with a 4 GB archive it is not.
* On a small disk lower the free-space reserve (`MIN_FREE_BYTES` and `MIN_FREE_PERCENT` in `.env`, defaults 5 GiB and 5 %; a backup refuses to start below the larger of the two; run `docker compose up -d` afterwards) carefully, and assign an offsite repository so older points live there.

## 8. Verification and restore

**Level 1 – artifact integrity (automatic).** SHA-256 on the host and again on the backup server for every artifact, size check, the archive is listed with `tar -tf` (a truncated archive fails), member names are checked for absolute paths and `..`, the manifest is complete and signed. Nothing is extracted to disk.

**Level 2 – recovery readiness (automatic, read-only).** `backup_information.yml` is read from the archive (version, creation time, skipped components) and compared with the version found before the backup; `db/database.sql.gz` must be present unless skipped; configuration coverage and external dependencies are evaluated. *Snapshots → snapshot → Application recovery* (API `GET /snapshots/{id}/recovery-readiness`) shows **Ready**, **Recoverable with gaps** or **Not ready**, the prerequisites and the version-specific recovery commands (exact image tag such as `gitlab/gitlab-ce:17.5.2-ce.0`). The commands follow GitLab's documented restore procedure: same version and edition, secrets restored first, stop `puma` and `sidekiq`, `gitlab-backup restore BACKUP=<name>`, `gitlab-ctl reconfigure && restart`, `gitlab:check`, `gitlab:doctor:secrets`. Check them against the documentation of your exact GitLab version before a real recovery.

**Level 3 – restore verification (optional, administrator).** Restores the backup into a **throwaway GitLab on a separate host** and validates it:

```mermaid
flowchart TD
    A[Admin starts verification] --> B{Restore host differs from production?<br/>different source, host and Docker engine ID}
    B -- no --> X[Refuse]
    B -- yes --> C[Materialize snapshot, push artifacts to restore host]
    C --> D[Create volumes, install gitlab-secrets.json]
    D --> E[Start exact-version GitLab: --network none, memory limit, no published ports]
    E --> F[Copy archive, stop puma/sidekiq, gitlab-backup restore]
    F --> G[reconfigure, restart]
    G --> H[Validate: secrets decrypt, row counts within the range seen in production, sample projects exist, gitlab:check informational]
    H --> I[Record duration, mark RESTORE_VERIFIED or VERIFICATION_FAILED]
    I --> J[Remove container, volumes, work directory]
```

* Configure it with `application.restore_verification`: `host_source` (another registered source that is the restore host), `work_dir`, `image` (override, e.g. a registry mirror), `pull_image`, `memory`, `cpus`, `startup_timeout_seconds`, `restore_timeout_seconds`, `min_free_gb`, `sample_projects`. Run it from the snapshot page (*Run restore verification*) or `POST /snapshots/{id}/application-restore-test`.
* **Isolation** is enforced by the code, not by convention: production is never the target; `--network none` prevents outgoing e-mail, webhooks, CI/CD, integrations and any route to production databases or object storage; only objects named `bc-restore-<id>` are created and removed; production credentials never leave the worker (only the backup's own `gitlab-secrets.json` is placed in the throwaway container).
* It needs real resources (several GB of RAM, disk of about three times the archive plus `min_free_gb`, minutes to hours). If it is not configured or fails to run, the UI says the backup has **not been restore verified**; the dashboard shows such a source as *Unproven*, never green.
* It validates the restore, the secrets and the amount of data. It does not prove that every project, CI pipeline or integration works. The observed duration is the measured restore time (RTO).
* Automatic recovery into production is deliberately **not** part of this feature.

## 9. Hooks

Optional administrator-defined commands run on the **GitLab host** at lifecycle events: `before_backup`, `after_generation`, `before_transfer`, `after_verification`, `on_failure`, `on_cancel`, `after_storage`. Prefer the built-in predefined operation (`consistency: quiesce_workers`) over custom commands.

```yaml
application:
  type: gitlab
  container: gitlab
  hooks:
    before_backup:
      - name: notify-start
        argv: ["/usr/local/bin/notify.sh", "gitlab backup starting"]
        timeout_seconds: 30        # 1-3600, default 60
        on_failure: warn           # fail (default) | warn
```

Rules: `argv` is a list (never a shell string) whose first element is an absolute path; at most 5 uniquely named hooks per event; only administrators can save a source, so untrusted users cannot define hooks. Each hook has a time limit and its exit code is checked (`on_failure: fail` stops the run before generation or transfer; `on_failure`, `on_cancel` and `after_storage` hooks can only warn). Output is passed through the secret redaction. Every execution is written to the audit log (`hook.execute`). A hook runs once per execution; a resumed run does not repeat it.

## 10. UI, API and notifications

**UI.** *Applications* (dashboard: last native backup, backup age against RPO, last verified backup, last restore verification, restore readiness, missing dependencies, local storage, offsite replication, duration trend, retry frequency), *Sources → Add application backup* (the wizard), *Jobs → job → Backup execution* (stage timeline with attempts, retry reason, reuse, artifacts; there is no invented progress percentage for GitLab's own backup, only elapsed time; the transfer shows real bytes), *Snapshots → snapshot* (consistency and verification chips, recovery readiness).

**API** (all under `/api/v1`):

| Endpoint | Role | Purpose |
| --- | --- | --- |
| `GET /applications` | viewer | Dashboard data |
| `GET /jobs/{id}/execution` | viewer | Stage timeline (404 for classic jobs) |
| `POST /sources/{id}/applications/discover` | operator | Read-only discovery job on that host |
| `GET /snapshots/{id}/recovery-readiness` | viewer | Level 2 report and instructions |
| `POST /snapshots/{id}/application-restore-test` | admin | Level 3 restore verification job |
| `GET /snapshots/{id}/download?acknowledge_sensitive=true` | admin | Secret-bearing artifacts need the acknowledgement |
| `POST /snapshots/{id}/export`, `POST /recovery` (`acknowledge_sensitive`) | admin | Same rule for exports |

Snapshots now carry `consistency_class`, `verification_class` and `application`.

**Notification events** (Settings → Notifications; informational ones are off by default): `app_backup_started`, `app_generation_failed`, `app_transfer_interrupted`, `app_transfer_resumed`, `app_remote_state_unknown`, `app_config_incomplete`, `app_dependency_missing`, `app_restore_verification_failed`, plus the existing `backup_failed`, `low_storage`, `checksum_mismatch`, `missing_backup` (RPO) and `offsite_replication_failed`. There is one notification per execution and event, never one per retry, and a run that already sent a specific event does not also send the generic `backup_failed`.

## 11. Permissions and security

| Where | What is needed | Why it matters |
| --- | --- | --- |
| GitLab host, SSH user | Member of the `docker` group (or root) and the tools listed in [section 1](#1-quick-start) | Docker access is **root-equivalent** on that host. Use a dedicated user, restrict the key to the backup server's address (`from="…"`), and treat the private key as a root credential. |
| Backup Center roles | viewer: read dashboards, timelines, readiness. operator: run/test/discover. admin: create or change sources and hooks, restore verification, downloads and exports of secret-bearing files | See the matrix in [SECURITY.md](SECURITY.md#4-rbac-matrix). |
| Restore host | A separate server with Docker, registered as its own source | Never the production host or its Docker engine; enforced. |

Implementation safeguards: all remote commands are argument lists or `shlex`-quoted and every name and path is validated (container and compose names, absolute paths without `..`, generated backup names `bc` + 12 hex digits); deletion on the host only touches the run's own `bc-<job id>` directory and its own named archive; SSH host keys are always verified; archives are never extracted to disk; secrets and credential-like configuration values are redacted from logs, API responses, the UI and the manifest; the Docker socket is **not** mounted into any Backup Center container.

## 12. Troubleshooting

| Symptom / error code | Cause and fix |
| --- | --- |
| Preflight `gitlab container`: not found | Wrong container or compose service name. Run **Discover**, or `docker ps` on the host. |
| Preflight `backup directory … writable` fails | `backup_path` is the path **inside** the container, not the host path; check `gitlab_rails['backup_path']`. |
| Preflight `source disk space` | Free space in the backup directory is below 1.3 × the last backup. Free space, move `backup_path`, or lower the archive size (`skip`). |
| `no other GitLab backup running` fails | A backup (cron, manual, or an earlier run) is still running in the container. Wait for it. |
| `remote_backup_active` | The remote lock or an earlier execution of this source is still generating. The next scheduled run retries; nothing is started twice. |
| `gitlab_backup_failed` | `gitlab-backup` exited non-zero; the log tail is in the job error. *file changed as we read it* → set `strategy: copy`. Disk full → free space. Not retried automatically. |
| `remote_state_unknown` | The start could not be confirmed and no result was found. Check the host (`docker top <container>`, `ls <backup_path>`) and run again when no backup is running. Backup Center never guesses. |
| `generate` stage "still running after N s" | GitLab needs longer than `backup_timeout_seconds`. Raise it; the process was not killed and the next run follows it. |
| `checksum_mismatch` (job *Quarantined*) | Transfer corruption (retried once). Check the network/disk on both sides. Quarantined data is never published. |
| `archive_invalid` | The archive is truncated, lacks `backup_information.yml` or the database dump, or has unsafe member names. Investigate on the host; keep the quarantined copy. |
| `hook_failed` | A hook returned non-zero or timed out; see the log (output is redacted). Set `on_failure: warn` for non-essential hooks. |
| *Configuration backup is incomplete* | `gitlab-secrets.json` or `gitlab.rb` is missing from `config_path`. Fix the path or the mount and run again. |
| Download returns 409 | The file contains secrets; confirm in the UI or pass `acknowledge_sensitive=true`. |
| Restore verification: *shares its Docker engine with production* | The restore host must be a different machine. Register another server as a source and use it as `host_source`. |
| Snapshot shows *Not verified* / dashboard *Unproven* | Expected until a restore verification passes. |
| The archive stays in GitLab's backup directory after a failure | By design (it may be the only copy). It expires with `backup_keep_time`; remove it manually if needed. |

## 13. Upgrade and rollback

Migration **0008** is additive: a new `application_executions` table and three columns on `snapshots` (`consistency_class` default `UNKNOWN`, `verification_class` default `NOT_VERIFIED`, `application`). Existing sources, jobs, schedules, repositories, retention policies and snapshots are untouched and stay `UNKNOWN`/`NOT_VERIFIED`; nothing is converted automatically and existing Docker-volume sources are **not** turned into GitLab sources (create a new application source and disable the old one when you are ready).

```bash
docker compose exec worker backup-center admin backup-metadata      # copy the result off the host
git pull && docker compose up -d --build                            # the init service runs the migration
docker compose exec worker backup-center admin metadata-status
```

Then run **Test connection**, one manual backup and open its timeline. **Rollback:** stop the stack, restore the pre-upgrade `metadata.db`, start the previous image; `downgrade()` refuses on purpose. An older image rejects a source that has an `application` section, so disable or delete GitLab sources first. Details: [UPGRADE_NOTES.md](UPGRADE_NOTES.md#0008-application-aware-backups).

## 14. Limitations and testing status

* **Not an atomic snapshot** of GitLab's components, and never claimed to be. Use the maintenance window if you need writers stopped.
* **Tested here:** unit and integration tests against a stand-in GitLab container (real Docker, `docker exec`/`cp`/`top`, `flock`, detached processes, killed wrapper, killed docker client, two-attempt resume), the stage engine, the API, the wizard and the dashboard. The isolated restore verification is tested for orchestration with a stand-in image.
* **Not yet tested here:** a run against a **real GitLab** (CE/EE), including its exact archive naming, `gitlab-psql`/`gitlab-rails runner` behaviour and a real restore. Before relying on a source, run the checklist: generate a backup on a disposable GitLab with users, projects, commits, issues, merge requests and uploads; run a restore verification on a separate host; compare. The GitLab behaviours used (`BACKUP=<name>` → `<name>_gitlab_backup.tar`, `STRATEGY=copy`, `CRON=1`, same version and edition for restore, secrets restored first) are those in GitLab's backup and restore documentation.
* **External dependencies** (external PostgreSQL server, Redis, object storage, registry on object storage, runners) are reported, not backed up.
* Only the GitLab provider exists; the provider contract is generic but no other provider is implemented.
* The generated archive is a single large file: restic deduplicates it poorly, there is no incremental GitLab backup, and each retained backup costs about one full archive.
* Direct restore into production is intentionally out of scope.
