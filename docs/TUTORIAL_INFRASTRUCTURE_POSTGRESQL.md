# Tutorial: protect a Docker Compose application with PostgreSQL

A complete walk-through, from an unprotected server to a verified, scheduled backup of a Compose application. The example
application is a project called `shop` with a PostgreSQL service `db` (databases `app` and `billing`), uploaded media in a
volume, and a Compose file at `/srv/shop/docker-compose.yml`. Replace the names with yours. Reference for every field:
[Infrastructure, PostgreSQL and Backup Groups](INFRASTRUCTURE_AND_POSTGRESQL.md).

```mermaid
flowchart TD
  A[1. Connection source exists and tests OK] --> B[2. Register server]
  B --> C[3. Discover]
  C --> D[4. Read coverage]
  D --> E[5. Create PostgreSQL backup source]
  E --> F[6. Run first backup manually]
  F --> G[7. Verify: structure, then isolated restore]
  G --> H[8. Back up Compose configuration]
  H --> I[9. Create Backup Group]
  I --> J[10. Schedule and server limits]
  J --> K[11. Monitor and rehearse recovery]
```

## Before you start
* Backup Center runs and you can log in as **admin** (operators can run things; only admins change configuration).
* An existing SSH **connection source** to the Docker host that passes *Test connection* (see [SSH setup](SSH_SETUP.md)). Its SSH user must be allowed to run `docker` (member of the `docker` group). Backup Center never needs root on the database.
* At least one **repository** with free space (see [Storage](STORAGE_CONFIGURATION.md)). For small disks, add an offsite repository first ([Offsite storage](OFFSITE_STORAGE.md)).
* A PostgreSQL role for backups. Create it once on the instance (do not use a superuser):
  ```sql
  CREATE ROLE backup_center LOGIN PASSWORD 'choose-a-long-random-password';
  GRANT pg_read_all_data TO backup_center;   -- PostgreSQL 14+; on older versions grant SELECT on the objects you dump
  ```
  If the container already trusts local connections (`trust`/`peer`), you can skip the password and choose authentication **none** later.

## Step 1. Register the server
1. Open **Infrastructure** in the left menu → **Register server**.
2. Give it a name (`prod1`) and choose the **connection source** from the list → **Register**.

The server only *references* the connection source; SSH keys and host keys are not copied.

## Step 2. Discover what runs there
Open the server panel and click **Discover**. A read-only job runs `docker` inspection commands over SSH. It cannot start, stop or change anything, and it may run while a backup of the same host is running.

```mermaid
sequenceDiagram
  actor You
  participant UI as Backup Center
  participant H as Docker host
  You->>UI: Discover
  UI->>H: docker ps / inspect / volume ls (read-only)
  H-->>UI: containers, labels, mounts, networks
  UI->>UI: stable keys, diff vs last run
  UI-->>You: tree + History (added / changed / missing)
```

You now see the tree: Compose project `shop` → services → containers, the PostgreSQL instance under `db`, its volumes, and standalone containers. Use **History** to see what each discovery changed. If a container is recreated it stays the *same* resource; one that disappears is shown as *missing*, never deleted.

Environment values are never stored, only variable names and a few hints (such as `POSTGRES_USER`).

## Step 3. Read the coverage
Each resource carries a chip:

| Chip | What to do |
|---|---|
| **Not protected** | Nothing backs it up: continue with this tutorial |
| **Partially protected** | Some databases are covered, others are not |
| **Protected** | A backup source includes it (this says "configured", not "restorable"; see Step 6) |
| **Excluded** | You marked it intentionally excluded; not counted as a failure |

The summary cards at the top show database coverage and unprotected databases. Mark things you really do not want (a scratch database) with **Exclude** so they stop counting.

## Step 4. Create the PostgreSQL backup
Click **Back up** on the instance (or **Add PostgreSQL backup**). The wizard has ten steps:

```mermaid
flowchart LR
  s1[Server] --> s2[Instance] --> s3[Credentials & discovery] --> s4[Database scope] --> s5[Global objects]
  s5 --> s6[Storage] --> s7[Schedule & retention] --> s8[Verification] --> s9[Preflight] --> s10[Review & save]
```

1. **Server**: choose `prod1`; set the source ID (`shop-postgres`) and name.
2. **PostgreSQL instance**: pre-filled from discovery (container or Compose service). Check it.
3. **Credentials & discovery**: enter the role `backup_center`. Authentication:
   * *none*: local trust/peer inside the container;
   * *password*: type the password once. It is write-only and sent over SSH stdin; it never appears in the UI, logs, API or process list;
   * *Docker secret file*: the path of the secret **inside the container**.
   Click **Discover databases**: the wizard connects (read-only), lists the databases, sizes, extensions and your permissions.
4. **Database scope**: tick `app` and `billing`. New databases created later are **not** included automatically unless you enable that option; they appear as *Not protected* so you notice them.
5. **Global objects**: keep roles/tablespaces on if you want to rebuild a server from scratch. Leave *role passwords* off unless you use a superuser and accept that the artifact then contains secrets.
6. **Storage destination**: choose the repositories to write to.
7. **Schedule & retention**: times, timezone, daily/weekly/monthly/yearly keep counts, RPO. The source is saved **disabled** and you confirm scheduling explicitly.
8. **Verification policy**: keep archive checks on.
9. **Preflight checks**: tools exist in the container, permissions per database, free disk, storage. Fix blocking items before continuing.
10. **Review & save**: the final summary. Save.

## Step 5. Run the first backup by hand
Open the source and click **Run backup** (or from the Infrastructure page). Follow it on the **Job** page; the **execution timeline** shows the stages and a table with **one row per database**:

```mermaid
stateDiagram-v2
  [*] --> Preflight
  Preflight --> Lock
  Lock --> Generate: one pg_dump per database
  Generate --> Artifacts
  Artifacts --> Config: instance.json
  Config --> Transfer: rsync pull (resumable)
  Transfer --> Verify: SHA-256 + pg_restore --list
  Verify --> Commit: restic snapshot
  Commit --> Cleanup: remote files removed only now
  Cleanup --> [*]
  Transfer --> Transfer: SSH lost, resumes
  Generate --> Generate: a finished dump is reused, never repeated
```

If SSH drops or the worker restarts, press nothing: the job resumes at the first unfinished stage. Each database's `pg_dump` ran **exactly once** (the table's *pg_dump runs* column shows it). If only some databases fail, the snapshot is marked **partial** and names them.

## Step 6. Verify that the backup can really be restored
A green checksum is not proof of recoverability. On the snapshot page:

| Level | What it proves | Class shown |
|---|---|---|
| 1 | The files are intact | Checksum verified |
| 2 | Each dump opens and lists its objects, matches the database and extensions | Structure verified |
| 3 | The tools, versions and secrets needed to restore exist | Recovery readiness |
| 4 | The dump restores into a throw-away PostgreSQL | **Restore verified** (the only green) |

Run **Level 4** on a non-production host with the *application restore test* (it uses the `restore-db` service). It restores the databases only, not the roles, and never touches production. Do this once now and then periodically.

## Step 7. Back up the Compose configuration
Databases are only half of recovery; you also need the file that defines how the application runs.
1. **Infrastructure → Back up Compose configuration** (or **Sources → New → Compose configuration**).
2. Choose the server and project `shop`, then list the **exact files**: `/srv/shop/docker-compose.yml` (and overrides).
3. Add an `.env` file only if you accept that it may hold secrets (the artifact is then marked sensitive and its download needs an acknowledgement). Directories are rejected on purpose.
4. Save, run once, check the snapshot lists the files and the metadata (images, digests, mounts, networks, variable **names**).

## Step 8. Tie it together with a Backup Group
A group answers "is the whole application protected?".

```mermaid
flowchart TD
  G(("Group shop")) --> C[Compose configuration]
  G --> P[PostgreSQL logical]
  P --> M[Media volume files]
  P -. depends on .-> C
```

1. On the project row in Infrastructure click **Create group** (or **Backup Groups → New group**). **Suggest from project** fills the components from what really covers the project.
2. Set each component's **role** (database, files, compose config), whether it is **required**, and what it **runs after**.
3. Optionally set *reuse a backup finished within N minutes* and a daily schedule for the group.
4. Save and **Run now**.

The group page shows protection (**Protected / Partially / Not protected**), **Stale** if a required backup is older than its RPO, and **Verification required** until the database components are restore-verified. If one component fails, **Retry failed components** re-runs only that one and reuses the snapshots that succeeded. The group has no retention of its own; each source keeps its own.

## Step 9. Schedule and protect the server
* Enable the source's schedule (the wizard asked you to confirm it) and the group's schedule if you want group runs.
* **Infrastructure → server → Policy** sets limits so backups do not hurt production:

| Setting | Use it to |
|---|---|
| Concurrent backups / database backups | Keep at most N running on this host |
| Backup window (`01:00`-`05:00`) | Start scheduled backups only at night (manual runs ignore it) |
| Load threshold + defer | Postpone when the host is busy |
| Bandwidth limit | Cap rsync transfer |
| Jitter | Spread simultaneous starts |
| Priority | Decide who goes first when jobs wait |

A deferred backup shows the reason on its job and starts later without using a retry; after *max deferral* it runs anyway so it is never starved.
* Optional: enable **scheduled discovery** so new databases and projects are noticed and you get notifications such as *new unprotected database*.

## Step 10. Monitor and rehearse
* **Infrastructure** summary: database coverage, unprotected databases, failed sources, stale backups.
* Notifications to configure: `infra_new_unprotected_database`, `pg_auth_failed`, `pg_insufficient_permissions`, `pg_backup_partial`, `group_component_failed`, `resource_deferral`.
* Rehearse recovery quarterly: Level 4 restore plus the manual procedure below.

### Manual recovery of one database (never directly into production)
```mermaid
flowchart LR
  S[Snapshot] --> X[Extract the artifacts] --> R[psql -f globals.sql on an EMPTY test server]
  R --> D[pg_restore --exit-on-error --create -d postgres app.dump]
  D --> V[Compare row counts with the manifest inventory]
  V --> O[Switch traffic only after you decide]
```
Remember: a logical backup restores each database **as of the moment its dump started**. There is no point-in-time recovery, and databases are not consistent with each other.

## Troubleshooting quick map
| You see | Likely cause | Fix |
|---|---|---|
| Server panel empty after Discover | SSH user cannot run `docker` | Add it to the `docker` group, re-run |
| Database stays *Not protected* | Not approved in the source | Edit the source, add it, or **Exclude** it |
| `pg_auth_failed` | Password rotated | Edit the source, re-enter the password |
| Partial snapshot | Role cannot read some objects | `GRANT pg_read_all_data`, fix RLS/ACLs |
| Backup *Deferred* | Window, load or limit | See the reason on the job; waits at most *max deferral* |
| Level 4 fails | Missing extension or version mismatch | Read the restore report, fix the restore host |
