# Storage, disk usage and retention

## Where the bytes are

| Place | Where | Holds | Cleaned by |
|---|---|---|---|
| **GitLab native backup directory** | Inside the GitLab container (`/var/opt/gitlab/backups`, normally a host volume) | `<export-id>_gitlab_backup.tar` while a run is in progress | The toolkit, **after a successful publication**. After a failed publication it stays (it is the only copy of that run) and a later run removes it once it is a day old. Only archives the toolkit named itself are ever touched; GitLab's own scheduled backups never are |
| **Private staging** | `/var/lib/backup-export/private-staging/<export-id>` (root, 0700) | The export being built (a second copy of the archive) | The run itself: on success it becomes the published export by `rename` (no copy); on failure it is deleted. A leftover from a killed run is removed by `backup-export retention` once it is older than twice `max_execution_minutes` |
| **Published exports** | `/var/lib/backup-export/sftp-root/exports/<provider>/<source>/<export-id>` | What Backup Center downloads | `backup-export retention` (daily timer), per the retention rule |
| **Temporary files** | `.partial` files in staging; `.probe-*` (removed at once); `.deleting-*` during a delete | Nothing you need | The toolkit |
| **Backup Center storage** | Backup Center server | Every imported snapshot (restic or filesystem) | Backup Center retention (daily/weekly/monthly/yearly) |
| **Offsite (S3)** | Your bucket | Encrypted copies of imported snapshots | Offsite retention |

A published export is built in staging and **renamed** into place: there is no second copy on the production server after publication, apart from the exports you keep.

### Retention on the server

An export is deleted only if it is **both** older than `minimum_age_hours` (default 72) **and** not among the newest `keep_last_successful` (default 3) of its source. So at least three exports and at least 72 hours are always kept, whatever Backup Center does or says; Backup Center cannot delete anything and its acknowledgements are never consulted. If the protected exports alone exceed `max_export_bytes`, the server **defers new exports** (`storage_pressure`) and tells Backup Center, instead of deleting protected data. The longest Backup Center outage the server tolerates is about `minimum_age_hours`, or more if it keeps more exports and has the disk.

## Inspect safely

```bash [PRODUCTION SERVER]
df -h /var/lib/backup-export                                          # free space on the one filesystem
findmnt -T /var/lib/backup-export                                     # which mount it is on
sudo du -sh /var/lib/backup-export/private-staging /var/lib/backup-export/sftp-root/exports
sudo du -sh /var/lib/backup-export/sftp-root/exports/*/* | sort -h    # size per source
sudo backup-export retention --dry-run                                # what retention WOULD delete: changes nothing
```

```bash [PRODUCTION SERVER]
docker exec {{container}} df -h /var/opt/gitlab/backups               # the GitLab side
docker exec {{container}} ls -lh /var/opt/gitlab/backups
docker system df                                                      # Docker's own usage
```

**Do not delete export directories, staging directories or archives by hand** to free space: you can remove the only copy, or an export Backup Center has not imported yet. Lower `keep_last_successful` consciously, add disk, or let `backup-export retention` do it.

## How much disk do I need?

```component capacity
```

Assumptions of the calculator, stated plainly: sizes are what you enter (a GitLab backup changes size over time: use your largest recent one with a margin); Backup Center storage is shown **without** deduplication (restic usually uses less; filesystem mode uses this much); the in-progress copy exists only for GitLab (PostgreSQL and file exports stream straight into staging). The numbers are estimates, not guarantees.

Peak on the production server during a GitLab run = in-container archive + staging copy + the exports already kept. Steady state = the exports kept.
