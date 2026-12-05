# Phase 1 implementation audit (December 3, 2026)

## Architecture and inventory

FastAPI (`backend/src/backup_center/api/app.py`) exposes versioned routes. SQLAlchemy uses
SQLite WAL and Alembic migrations `0001` through `0007`. The React/Vite frontend uses
Tailwind and existing UI components. Compose runs API, scheduler and worker against
persistent `data/`, `verified/`, `repositories/` and `secrets/` mounts. CI and local
tests use pytest, Ruff, frontend build and Playwright; live provider tests are opt-in.

The worker creates PostgreSQL dumps and remote directory copies over SSH/rsync, checks
hashes, archives and optional isolated database restore, then publishes signed manifests
and snapshots. Restic 0.20.0 stores encrypted per-source repositories when selected;
filesystem mode stores verified files directly. The scheduler and worker have durable
local jobs, leases, retry and heartbeat handling. Retention uses GFS with a last-good
hold, `restic forget`/`prune` and offsite-job holds. Auth has viewer/operator/admin
roles, audit logs, encrypted Restic data, HMAC-signed manifests, and file-based secrets.
Alerts use deduplication. Local re-verification and repository checks already exist.

The branch has S3 destinations, AES-GCM artifact uploads, signed remote completion
markers, a separate SQLite replication queue, retries, history selection, cloud-only
catalog import, full remote read-back and isolated recovery jobs, and a React storage
page. This is an **encrypted artifact archive** with individually authenticated files,
not an S3 Restic repository: it cannot use `restic check` or `restic copy` against the
offsite layout. There is no remote Restic snapshot ID; the remote recovery identity is
the signed local snapshot ID and its archive marker. Do not present this as a Restic
replica or expect Restic CLI to open the S3 prefix. The archive is recoverable using
the documented Backup Center recovery code and separately escrowed offsite key.

## Capability assessment

| Capability | State | Notes |
| --- | --- | --- |
| Local backup, verification, Restic, PostgreSQL and media | Already implemented | Both Restic and filesystem local modes. |
| S3 SDK, AWS/ParsPack/generic profiles, destination UI/API | Partially implemented | MinIO has no separate preset; custom endpoint allowlist required. No deletion of remote repositories. |
| Durable encrypted remote archive, backfill, retry, catalog import | Partially implemented | Per-source assignment, daily UTC start; no general policy engine or date-range backfill. |
| Remote read-back and isolated media/database recovery | Partially implemented | Real local-to-S3-to-PostgreSQL host-loss test is still outstanding. |
| Object Lock inspection and enforced bucket-default retention | Partially implemented | Depends on provider HEAD and permissions; no live provider acceptance or Object Lock integration test. |
| Remote Restic repository, native copy, remote snapshot mapping | Missing | Current format is an independent encrypted archive. Introducing another repository requires a separate compatibility/recovery design. |
| Full 3-2-1-1-0 evaluation and failure domains | Missing | UI must not claim policy compliance. |
| Separate administration and verification credentials | Requires architectural changes | One destination credential currently performs upload, read-back and recovery. |
| Live AWS and ParsPack feature validation | Blocked by external dependency | Dedicated accounts and test buckets/credentials required. |

## Data safety and decisions

Existing Restic repositories, snapshot IDs and verified directories do not need
conversion. Offsite jobs only read published snapshots; their objects use a new prefix.
Migrations `0003`-`0007` are additive; existing IDs and history remain in place. The
current implementation stores cloud metadata in the same SQLite database, with
independent signed remote markers for host-loss recovery. Offsite failures are caught
after local publication and do not change the local job result. Local retention holds
snapshots with unfinished replication jobs; disabling/cancelling jobs can release holds
and needs operator review. Restic maintenance runs independently from the remote archive
and must remain coordinated with local streaming reads; do not prune a snapshot being
replicated. Existing remote marker format version 1 remains readable. New markers pin
metadata versions and include a signature hash; old markers without these fields still
read the current metadata version. Protected status now requires inspection of the
marker, metadata and every artifact; this metadata inspection does not replace full
periodic authenticated data checks. A transient provider HEAD failure should surface
as an unavailable catalog, never be interpreted as an empty successful catalog.

No destructive migration or repository reinitialization is required. Do not apply a
default bucket lifecycle expiration to this archive. Old completion markers and the
secrets used to authenticate them must remain available during upgrade and rollback.

## Upgrade and rollback

Stop API/scheduler/worker, preserve a consistent SQLite backup using SQLite's online
backup API (or `sqlite3 data/metadata.db '.backup /secure/path/metadata.db'`), and
back up `data/secrets/`, `secrets/`, configuration, and the repository mounts. Test
reading the escrowed offsite key and repository IDs. Deploy the new image and run
Alembic upgrade before resuming the worker. Replication remains disabled until a
destination is explicitly enabled. To roll back application images after a schema
upgrade, stop services and restore the pre-upgrade metadata backup; destructive Alembic
downgrades are intentionally unavailable. Keep a second copy of the newer metadata DB
first: restoring the old DB hides new destinations/jobs and may require importing
remote signed markers later. Never delete or recreate bucket contents during rollback.

## Security and operational limitations

Custom HTTPS endpoints require explicit hostname approval; the DNS preflight is not a
substitute for an egress firewall. Credentials live in mode-0600 files on the data
volume; host access to that volume is privileged. Avoid logging SDK exception text.
The offsite key and repository ID must be escrowed independently of the original host.
Object Lock support and bucket defaults are discovered, not automatically enabled;
versioning alone is not immutability. Live AWS/ParsPack, separate writer/read-only
identities, Object Lock maintenance behavior, provider quotas and transfer timeouts
have not been certified. Full recovery needs a separately supplied PostgreSQL restore
environment and sufficient scratch space. Cloud-only recovery uses this application's
archive reader rather than a stock Restic binary. `OFFSITE_WORKERS` and
`OFFSITE_MAX_BPS` bound concurrency and bandwidth; large catalogs incur HEAD calls
for each recovery-critical object. Never claim a full application DR rehearsal based
only on a media test or S3 object read-back.

## Next implementation tasks

1. Rehearse a real temporary PostgreSQL and media backup through the existing pipeline,
   lose the local repository, and restore into a clean PostgreSQL container with only
   remote credentials. Record the results, not an assumed pass.
2. Coordinate local `forget`/`prune` with all active remote readers under a shared
   source lock; add an upgrade fixture from the previous release.
3. Add configurable policies, destination failure domains, stale-job alerts and
   protection evaluation without inventing a recoverability score.
4. Validate Object Lock and permission separation against isolated MinIO and dedicated
   AWS/ParsPack accounts. Document provider-specific results as they become available.
5. Add a recovery reader implementation independent of the original DB and runnable
   from the escrowed credentials; document its exact version compatibility.
