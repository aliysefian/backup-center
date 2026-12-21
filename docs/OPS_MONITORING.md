# Monitoring and backup health

Keep three questions apart; they have different owners and different fixes.

| Question | Answer from | Healthy | Unhealthy means |
|---|---|---|---|
| Can Backup Center reach the server? | The **SFTP** chip (last connection observed by Backup Center) | SFTP reachable | Network, key or host-key problem. Says **nothing** about whether the server is backing up: production is shown as *unknown*, never failed |
| Is the production server producing exports on schedule? | **Exports on schedule / No new export / Server reports a failure** (newest export vs `expected_interval_hours`, and the server's own status document) | Exports on schedule | `No new export`: timers stopped or failing. `Server reports a failure`: the sanitized category the server published (e.g. `pg_auth_failed`) |
| Is Backup Center importing what was published? | **Up to date / Importing / Import lagging / Import failing** | Up to date | Backup Center storage, worker, or repeated download failures. Production is not affected |

## On Backup Center

*Read-only Export* lists every server and source with these chips; the source page shows the last generation (as **reported** by the server, with its age), the last successful import, pending and failed exports, the size of the latest export, and the transfer history.

Alerts (Settings → Notifications): `export_overdue`, `export_generation_failed`, `export_sftp_failed`, `export_hostkey_mismatch`, `export_import_failed` (exports waiting), `export_checksum_mismatch`, `export_expired`, `export_artifact_missing`, `export_storage_pressure` (reported by the server), `export_rpo_exceeded`, `export_discovered` (info). They are deduplicated, and `export_sftp_failed` is never worded as a production failure.

## On the production server

```bash [PRODUCTION SERVER]
systemctl list-timers 'backup-export-*'              # NEXT / LAST of every timer
sudo backup-export schedule                          # unit names and timer state of every source
sudo backup-export list                              # published exports
sudo backup-export doctor                            # grouped PASS / WARN / FAIL / SKIP
sudo journalctl -u backup-export-<source-id>.service --since today
```

What the server publishes for Backup Center (`exports/status/`): toolkit version, configured sources and their expected intervals, last start / success / failure with a **sanitized category**, export storage free %, storage pressure. Never credentials, paths or raw errors. Treat it as *what the server reported when*, not live health.

## Backup health in one glance

* Newest export older than `expected_interval_hours × 1.5 + 1 h` while the server is reachable → **No new export**.
* `doctor` `Scheduling` section: *newest export is on schedule*, *a successful export exists*, *last run*.
* Disk: `doctor` `Storage` section, and see [storage and retention](OPS_STORAGE_RETENTION.md).

## Weekly routine

1. Backup Center: no red chip; no export older than its interval.
2. Production: `sudo backup-export doctor` has no `[FAIL]`.
3. A restore verification passed recently for PostgreSQL; a GitLab rehearsal after each GitLab upgrade.
