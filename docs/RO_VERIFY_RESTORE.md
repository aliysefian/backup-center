# Verify and restore

## What each level proves

| Level | Proves | Done by | Class shown |
|---|---|---|---|
| Checksum | The bytes Backup Center stored equal what the server published (SHA-256 of every artifact) | Backup Center, on import | `CHECKSUM_VERIFIED` |
| Archive structure | PostgreSQL: `pg_restore --list` works and names the right database. GitLab: a readable tar with `backup_information.yml`. Files: a readable tar | Backup Center, on import | `STRUCTURE_VERIFIED` |
| Metadata | Version, edition, consistency, extensions and the producer's warnings are recorded in the signed manifest | Automatic | (in the manifest) |
| **Restore** | **The data can really be restored** | PostgreSQL: Backup Center on request (isolated restore database). GitLab and files: **you**, by rehearsal | `RESTORE_VERIFIED` (PostgreSQL only) |

Only `RESTORE_VERIFIED` is shown as proven recoverable. An imported GitLab export never gets it automatically. If the producer encrypted the export, Backup Center verifies ciphertext integrity only; structure and restore need your recovery key.

## PostgreSQL

**BACKUP CENTER UI** → snapshot → *Run restore verification*. Each dump is restored into the isolated `restore-db` service with `--exit-on-error`, the temporary databases are dropped, and the result is recorded. Roles (globals) are **not** part of this check, and the report says so. Manual recovery on an **empty** target:

```bash [ADMIN WORKSTATION]
# files from the snapshot: <db>.dump, globals.sql
psql -U postgres -f globals.sql                          # roles first, if you backed them up
pg_restore --exit-on-error --create -d postgres <db>.dump   # or: -d newdb ; --jobs N for large dumps
```

No point-in-time recovery; databases are consistent individually, not across each other.

## GitLab

Restore only works into the **same version and edition**. The manifest records both. Full rehearsal procedure: [GitLab tutorial, step 11](TUTORIAL_GITLAB_READ_ONLY.md#step-11-verify-recoverability). Do it on an isolated host with no outbound mail, and again after every GitLab upgrade. The archive does not contain `gitlab.rb` or `gitlab-secrets.json` unless the toolkit's configuration archive was enabled for them.

## Files

```bash [ADMIN WORKSTATION]
mkdir /restore && tar -xzf <source>.tar.gz -C /restore    # compare with the manifest's file count and sizes
```

These are live copies and are not application-consistent.

## Disaster: the production server is gone

1. Provision a server with the **same OS and application versions**.
2. Download the newest verified snapshot from Backup Center (Recovery), with its configuration archive and manifest.
3. Restore as above into a **new** instance first; switch traffic only after you checked it.
4. Rebuild the toolkit installation ([install](RO_INSTALL_TOOLKIT.md)) and register the server again (a new key pair is generated).

If Backup Center itself is gone: [disaster recovery](DISASTER_RECOVERY.md). The production server's own exports (default: the last three, at least 72 hours) are an independent copy.
