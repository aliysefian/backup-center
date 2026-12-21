# Recover from a failed backup

A failed run **never publishes a partial export**: it either completes and is renamed into place in one step, or it publishes nothing. So "recovering" means finding the cause and running again; existing exports are never affected.

## 1. Find what failed

```bash [PRODUCTION SERVER]
sudo backup-export doctor --source {{source_id}}                          # WARN/FAIL with an action
systemctl status {{unit_service}}                                         # last result of the unit
sudo journalctl -u {{unit_service}} -n 100 --no-pager | grep -E '\[[0-9]/7\]|failed|\[[a-z_]+\]'
```

The journal shows the stage reached (`[n/7]`) and a **stable code** with a link: `… failed: <code>: … | [<code>] … Details: …?section=<code>`. Look the code up in the [troubleshooting center](TROUBLESHOOTING_EXPORT.md).

| Reached | What it means |
|---|---|
| Stopped at 1/7 or 2/7 | Nothing was done: configuration, disabled source, disk, or publication compatibility (the cheap checks) |
| Failed in 3/7–5/7 | The provider failed. Private staging was deleted. For GitLab the in-container archive of this run stays until a later run removes it (a day old) |
| Failed at 6/7–7/7 | Manifest or publication failed; nothing is visible in `exports/` |
| `Export … published` | Generation **and** publication completed. If Backup Center shows a problem now, it is an import problem |

## 2. What state is left

* **Published exports:** untouched. A failed run adds nothing.
* **Private staging:** the run's directory is deleted on failure. A killed process (power loss, `kill -9`) can leave one; `backup-export retention` removes it once it is older than twice `max_execution_minutes`.
* **GitLab container archive:** kept after a failed publication; removed after the next successful run or when it is a day old (names match `<export-id>_gitlab_backup.tar` only).
* **Status:** `last_status: failed` with a sanitized category, which Backup Center shows as *Server reports a failure*; it clears at the next success.

## 3. Fix and retry

```bash [PRODUCTION SERVER]
sudo backup-export preflight --source {{source_id}}      # confirms the cause is gone, before the long part
sudo systemctl start --no-block {{unit_service}}         # or: sudo backup-export run --source {{source_id}}
sudo journalctl -u {{unit_service}} -f
```

A run is safe to repeat: ids are unique and nothing is overwritten. If it says `busy` (status 75) another run of the source is active; wait.

## 4. Backup Center side

| Symptom | Action |
|---|---|
| Export *Failed* (checksum mismatch, export changed) | *Retry download* on the export row. If the server's own copy fails `sha256sum -c`, that export is corrupt; the next one is new |
| Export *Expired on the server* | Not retryable: the server's retention removed it. Raise `keep_last_successful` / `minimum_age_hours` or import more often |
| Export *Rejected* | The manifest failed validation (often `server_id` differs from the registered one). Fix the cause; the next export is new |
| *Import lagging* | Production is fine; fix Backup Center storage or worker and the backlog imports itself, oldest first |
