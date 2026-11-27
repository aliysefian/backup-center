# Storage configuration

All persistent state lives under one host directory, `BACKUP_ROOT`, bind-mounted into the containers. This page covers the layout, dedicated-disk mounting, the missing-mount fail-safe, permissions, capacity and the two storage modes.

## 1. Layout

| Directory | Container path | Content | Written by |
| --- | --- | --- | --- |
| `data/` | `/app/data` | `metadata.db` (+ `-wal`, `-shm`), `secrets/` (uploaded SSH keys, known_hosts, PG passwords, notification secrets), `restic-cache/`, `initial_admin_password` (first start only), `demo_fault` (demo) | api, worker, scheduler, init |
| `staging/` | `/backups/staging` | `<source>/<job_id>/` job work trees; `<source>/_mirror/<directory>/` persistent plaintext rsync mirrors | worker (scheduler removes expired job trees) |
| `verified/` | `/backups/verified` | published snapshots `<source>/YYYY/MM/DD/HHMMSS-<job_id>/` (metadata only in restic mode, full content in filesystem mode) | worker |
| `repositories/` | `/backups/repositories` | restic repositories, `<source_id>/` each | worker |
| `quarantine/` | `/backups/quarantine` | failed-integrity job trees `<source>/<job_id>/` with `FAILURE.json` | worker |
| `recovery/` | `/backups/recovery` | exports `<request_id>/`, `.scratch/` temporary restores | worker |
| `logs/` | `/app/logs` | mounted but unused; logs go to container stdout as JSON | |
| `exports/` | (not mounted) | created by `init-storage.sh` for historical reasons; not used by Compose | |

Secrets (`restic_password`, `manifest_signing_key`, `restore_db_password`, `sources/`) are in `./secrets`, outside `BACKUP_ROOT`.

## 2. Mounting a dedicated disk

Use a dedicated filesystem so that "the disk is full" or "the disk is missing" cannot affect the operating system, and so that backups are not written to the root filesystem by accident.

```bash
sudo mkfs.ext4 -L bc-backup /dev/disk/by-id/<your-disk>-part1
sudo blkid /dev/disk/by-id/<your-disk>-part1            # note the UUID
sudo mkdir -p /srv/backup-center
sudo chattr +i /srv/backup-center                       # BEFORE mounting: nothing can be created in the bare mountpoint
```

`/etc/fstab`:

```
UUID=<uuid-from-blkid>  /srv/backup-center  ext4  defaults,noatime  0  2
```

```bash
sudo mount /srv/backup-center
mountpoint /srv/backup-center
```

Choices for the fstab options:

* Without `nofail` a missing disk drops the machine to emergency mode at boot (loud, safe). With `nofail` the machine boots without the disk and the marker fail-safe below is what protects you; combine it with the systemd `RequiresMountsFor=` drop-in for Docker from [PRODUCTION_SETUP.md](PRODUCTION_SETUP.md#1-host-and-storage).
* Use a local filesystem. SQLite in WAL mode (`data/metadata.db`) is not safe on NFS/SMB. Hard links and atomic `rename` also require a POSIX filesystem. ext4 or XFS are typical choices; repositories and mirrors can contain very many small files, so make sure the filesystem has enough inodes.

Then set `.env`:

```
BACKUP_ROOT=/srv/backup-center
REQUIRE_MOUNTPOINT=true
```

and run `./infrastructure/scripts/init-storage.sh` (`REQUIRE_MOUNTPOINT` is listed in `.env.example`, default `false`). With `REQUIRE_MOUNTPOINT=true` the script exits with "BACKUP_ROOT=... is not a mount point" unless the disk is mounted. (`REQUIRE_MOUNTPOINT` is read only by this script, not by the containers.)

If the new filesystem root is owned by root, run the script with `sudo` (it chowns the subdirectories to `BC_UID:BC_GID` from `.env`) or `chown` the mount root yourself first.

## 3. The `.backup-center-marker` fail-safe

`infrastructure/scripts/init-storage.sh` creates a file `.backup-center-marker` in each of `data`, `staging`, `verified`, `quarantine`, `repositories`, `logs`, `exports` and `recovery`. **Only this script (an operator action on the host) creates markers; no container ever does.** The marker is on the disk, so it disappears together with the disk.

At runtime (`storage/layout.py: check_storage`, setting `BC_REQUIRE_STORAGE_MARKERS`, default true):

* the worker preflight fails the job before touching anything: `storage: <dir>: marker .backup-center-marker missing in <path> (storage not initialised, or the host mount is not available)`;
* `GET /api/v1/readiness` returns 503 with `"storage": false`;
* the `init` service fails at the end with `storage not ready: ... Run ./infrastructure/scripts/init-storage.sh on the host (and make sure the disk is mounted)` and exits non-zero, so api, worker and scheduler do not start;
* the Storage page shows the mount error.

Thus a missing mount causes failed jobs and alerts, instead of silently filling the root filesystem with a fresh, empty backup tree.

Honest limits of this mechanism:

1. The marker proves that `init-storage.sh` was run against *that* directory, not that a disk is mounted there. If you ran `init-storage.sh` while the disk was **not** mounted, the directories and markers were created on the root filesystem and the fail-safe is defeated. This is why `REQUIRE_MOUNTPOINT=true` (script aborts unless `BACKUP_ROOT` is a mount point) and `chattr +i` on the bare mountpoint are recommended.
2. If the directories are missing (disk not mounted), Docker creates them as `root`, the `init` container has no markers to find (it never creates them) and fails with `storage not ready`.
3. The marker does not detect a mount of the *wrong* disk that also contains markers.
4. The scheduler's `low_storage` alert ("Backup storage unavailable") fires if `verified/` cannot be stat'ed, and again when free space is low. Low free space does **not** stop `init` or fail `/readiness`; it blocks backup jobs in preflight and is reported by the dashboard and alerts.

## 4. Same-filesystem requirement (atomic publication)

Publication is one `rename(2)` from `staging/...` (or `verified/.tmp-...`) to `verified/...`. `rename` is atomic only within one filesystem. The code enforces this:

* `init-storage.sh` exits with "staging and verified are on different filesystems";
* `check_storage` (every job preflight and the readiness probe) reports "staging and verified directories are on different filesystems (atomic publication impossible)";
* `atomic_publish` refuses a cross-device rename.

Also keep `repositories/` and `quarantine/` on the same disk for capacity accounting, and so that moves to quarantine are cheap renames rather than copies. In filesystem mode, hard-linked snapshots (see below) also need `staging` and `verified` on one filesystem; otherwise files are copied.

## 5. Permissions and uid

* All application containers run as `BC_UID:BC_GID` (default 1000:1000), read-only root filesystem, no capabilities. The image is built with these ids (`docker compose build` uses them as build args), so change them in `.env` and rebuild.
* Each directory under `BACKUP_ROOT` must be owned by that uid and is created with mode `0700`; `init-storage.sh` refuses if the owner differs. Other host users cannot read backups; use `sudo` or the same uid to inspect them.
* `init-storage.sh` run as a non-root user requires `BC_UID` to equal your own uid. Run it with `sudo` to choose another uid; then `./secrets` is chowned as well.
* Source credential files in `./secrets/sources/` must be readable by that uid; the SSH private key must not be group/world accessible.

## 6. Capacity and free-space rules

Space consumers:

| Consumer | Size |
| --- | --- |
| `staging/<source>/_mirror` | one full copy of each synced directory (plaintext, always present) |
| `staging/<source>/<job>` | databases (compressed dumps) plus hard links to the mirror; removed after commit and immediately when a job is cancelled; kept for failed jobs for `BC_FAILED_STAGING_DAYS` (7), then removed by the scheduler |
| `repositories/` (restic) | deduplicated, compressed history of dumps and files |
| `verified/` (filesystem mode) | each snapshot's dumps plus hard links to changed/unchanged mirror files |
| `recovery/.scratch` | during a re-verification of a restic snapshot the whole snapshot is restored here temporarily; during restore tests the dumps and referenced media are restored; exports leave a full copy in `recovery/<id>/` |
| `quarantine/` | never cleaned automatically |

Rule of thumb: plan for at least mirror size + repository size + (largest snapshot size for scratch) + free-space reserve.

Preflight requires free space of at least

```
max(BC_MIN_FREE_BYTES (5 GiB), BC_MIN_FREE_PERCENT (5 %) of the filesystem) + 1.25 x logical size of the previous snapshot of that source
```

otherwise the job fails with `insufficient free space: <free> bytes free, need >= <needed>` before anything is written. The scheduler raises a `low_storage` notification when free space falls below the reserve. To change the limits see [PRODUCTION_SETUP.md](PRODUCTION_SETUP.md#6-changing-settings-not-exposed-in-env).

## 7. Storage modes

Set `STORAGE_MODE` in `.env` (applies to new snapshots; every snapshot remembers the mode it was created in).

| | `restic` (default) | `filesystem` |
| --- | --- | --- |
| Format | encrypted, deduplicated restic repository per source in `repositories/<source_id>` (password: `secrets/restic_password`) | plain directories in `verified/<source>/YYYY/MM/DD/HHMMSS-<job_id>/` |
| `verified/` content | metadata only (`manifest.json`, `manifest.sig`, `checksums.sha256`, `verification.json`, `snapshot.json`, `backup-report.json`) | metadata plus the data (`databases/`, one directory per synced tree) |
| Dedup | content-defined chunking | hard links for unchanged files; dumps not deduplicated |
| Repository check | restic `check` at metadata/sampled/full depth | full SHA-256 re-hash of every file of every snapshot (only the "full" level exists) |
| Retention | `restic forget <ids>` then `restic prune` | `rm -r` of the snapshot directory (no prune step) |
| Recovery without the app | restic + password | `cp`/`sha256sum` |
| Risk | lose the password, lose everything | no encryption at rest |

Do not switch modes casually: retention prunes a restic repository only when the **current** mode is `restic`, and repository checks run per the current mode.

Snapshot publication, quarantine and the full flow are described in [ARCHITECTURE.md](ARCHITECTURE.md#10-storage-modes-and-atomic-publication).

## 8. Quarantine

When integrity verification fails (checksum mismatch, invalid dump, restore-test failure, or unstable files with `fail_on_unstable`), the job's work tree is **moved** to `quarantine/<source>/<job_id>/` together with `FAILURE.json` (`job_id`, `code`, `message`, `at`, `size`), and the job ends `QUARANTINED`. Nothing is published.

Nothing removes quarantined data. The scheduler's cleanup deletes only staging job trees older than `BC_FAILED_STAGING_DAYS` (7); the scheduler and api mount `quarantine/` read-only. Purge manually after diagnosis:

```bash
# on the host, as the owner of BACKUP_ROOT (BC_UID), or with sudo
rm -rf "$BACKUP_ROOT/quarantine/<source_id>/<job_id>"

# or from the worker container (the only service that mounts quarantine/ read-write)
docker compose exec worker rm -rf /backups/quarantine/<source_id>/<job_id>
```

Check what is there with `du -sh "$BACKUP_ROOT"/quarantine/*/*` or the Storage page (quarantine bytes).

## 9. Marker and mount checks you can run

```bash
mountpoint "$BACKUP_ROOT"
ls -la "$BACKUP_ROOT"/*/.backup-center-marker
stat -c '%d %n' "$BACKUP_ROOT/staging" "$BACKUP_ROOT/verified"      # device numbers must match
df -h "$BACKUP_ROOT"
curl -s localhost:8080/api/v1/readiness
```
