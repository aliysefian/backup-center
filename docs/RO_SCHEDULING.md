# Configure systemd scheduling

**Where:** PRODUCTION SERVER. The toolkit generates the units from the configuration; enabling them is your explicit step.

```bash [PRODUCTION SERVER]
sudo backup-export render-systemd
```

It writes the units and prints the exact commands for **your** source ids. They are:

```bash [PRODUCTION SERVER]
sudo systemctl daemon-reload
sudo systemctl enable --now {{unit_timer}} backup-export-retention.timer backup-export-status.timer
systemctl list-timers 'backup-export-*'
```

Unit names are always `backup-export-<source-id>.service` and `.timer` for the ids in `config.yaml` ([systemd units](REF_SYSTEMD.md)). A disabled source gets none. If `systemctl` says a unit does not exist, you typed an id that is not configured: `sudo backup-export schedule` lists the real names.

## Manual or scheduled?

| Use | When |
|---|---|
| `sudo backup-export run --source {{source_id}}` | The very first run, to watch it; a one-off export. It runs in your shell, **not** in the unit's sandbox |
| `sudo systemctl start --no-block {{unit_service}}` | A manual run under the **real sandbox** the timer uses; do this once before trusting the schedule. `--no-block` returns your prompt; follow with `sudo journalctl -u {{unit_service}} -f` |
| The timer | Everything after that |

Enabling a timer **schedules** the next run; it does not run one now. `systemctl list-timers` shows NEXT and LAST.

## Schedule, jitter, limits

`schedule.on_calendar` is a systemd `OnCalendar` expression (default `*-*-* 02:30:00`), `jitter_seconds` becomes `RandomizedDelaySec` (default 300), timers are `Persistent=true` (a run missed while the server was off happens at boot). `expected_interval_hours` tells Backup Center how often to expect an export. `limits.max_execution_minutes` bounds a run; the unit's `TimeoutStartSec` is that plus five minutes. A second run of the **same** source exits at once with status 75 (retry later). A run of **another** source waits up to 30 minutes for a free backup slot, then exits with 75; `max_concurrent_backups` (default 1) is the number of slots.

## Always inside the same sandbox

Each run starts with a **preflight**: it validates the source, checks disk and tests atomic publication *inside the service*. A predictable failure appears at stage 2/7, seconds in, instead of after the backup. See the [stage log](TUTORIAL_GITLAB_READ_ONLY.md#step-8-run-the-first-backup).

## After you change the configuration

Add, remove, rename or re-schedule a source, then `sudo backup-export validate-config && sudo backup-export render-systemd`, run the printed commands, and `sudo backup-export doctor`. Removing a source does not delete its exports; local retention does that later.
