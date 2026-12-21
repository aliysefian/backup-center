# CLI reference: `backup-export`

> Generated from the real command-line parser of toolkit 1.1.0 (`python3 tools/backup-export/gen_reference.py`). Every command below exists; nothing is described that the program does not accept.

All commands run on the **PRODUCTION SERVER**, as root (`sudo`). The configuration file defaults to `/etc/backup-export/config.yaml` (override with `--config` or `BACKUP_EXPORT_CONFIG`).

```text
usage: backup-export [-h] [--config CONFIG] [--version]
                     {validate-config,run,preflight,probe-publish,retention,status,list,schedule,doctor,render-systemd}
                     ...

backup-export: local backup producer. Runs, publishes, and exits. It listens
on nothing and accepts no remote input.

positional arguments:
  {validate-config,run,preflight,probe-publish,retention,status,list,schedule,doctor,render-systemd}
    validate-config     validate the configuration and list every source with
                        its enabled state
    run                 generate and publish one export now
    preflight           check that a run would succeed, including publication
                        in the systemd sandbox, before any backup starts
    probe-publish       (internal) test the atomic publication in the current
                        environment
    retention           apply the local retention policy
    status              publish the sanitized status documents
    list                list published exports
    schedule            show the unit names and timer state of every source
    doctor              diagnose the installation, grouped by area (PASS /
                        WARN / FAIL / SKIP)
    render-systemd      write service and timer units (does not enable them)
                        and print the exact commands to enable them

options:
  -h, --help            show this help message and exit
  --config CONFIG
  --version             show program's version number and exit
```

## backup-export validate-config

After every edit of the configuration. Lists every source with its enabled state, so a disabled source is visible before anything runs.

```text
usage: backup-export validate-config [-h]

options:
  -h, --help  show this help message and exit
```

Exit status: 0 valid; 2 invalid configuration.

## backup-export run

To make an export now, by hand. Prefer `systemctl start --no-block backup-export-<source-id>.service` when you want the real systemd sandbox (what the timer will use).

```text
usage: backup-export run [-h]
                         (--source SOURCE | --provider {postgresql_logical,gitlab,files} | --all)

options:
  -h, --help            show this help message and exit
  --source SOURCE
  --provider {postgresql_logical,gitlab,files}
  --all
```

Exit status: 0 published; 1 failed or refused; 75 transient (busy, timeout), safe to retry.

## backup-export preflight

Before the first run and after any change to units or mounts. Fails fast on what would fail at the END of a long backup, including publication inside the systemd sandbox.

```text
usage: backup-export preflight [-h] [--source SOURCE] [--no-sandbox]

options:
  -h, --help       show this help message and exit
  --source SOURCE
  --no-sandbox     skip the transient-unit sandbox test
```

Exit status: 0 no FAIL; 1 at least one FAIL.

## backup-export probe-publish

Internal: the sandbox test calls it inside a transient unit. Safe to run by hand.

```text
usage: backup-export probe-publish [-h] --source SOURCE

options:
  -h, --help       show this help message and exit
  --source SOURCE
```

Exit status: 0 publication works here; 3 it does not (the error code is printed).

## backup-export retention

Daily from its timer. `--dry-run` shows what would be deleted.

```text
usage: backup-export retention [-h] [--dry-run]

options:
  -h, --help  show this help message and exit
  --dry-run
```

Exit status: 0.

## backup-export status

From its 15-minute timer; publishes the sanitized status documents Backup Center reads.

```text
usage: backup-export status [-h]

options:
  -h, --help  show this help message and exit
```

Exit status: 0.

## backup-export list

To see which exports are published.

```text
usage: backup-export list [-h]

options:
  -h, --help  show this help message and exit
```

Exit status: 0.

## backup-export schedule

To see the exact unit and timer names of every configured source and their state.

```text
usage: backup-export schedule [-h] [--json]

options:
  -h, --help  show this help message and exit
  --json
```

Exit status: 0.

## backup-export doctor

After installation, after an upgrade, and whenever something looks wrong. Grouped by area; `--source` narrows the source-specific checks.

```text
usage: backup-export doctor [-h] [--user USER] [--source SOURCE] [--no-sshd]
                            [--json]

options:
  -h, --help       show this help message and exit
  --user USER
  --source SOURCE
  --no-sshd
  --json
```

Exit status: 0 no FAIL; 1 at least one FAIL.

## backup-export render-systemd

After every change of the configuration that adds, removes or re-schedules a source. Prints the exact commands to enable the generated timers.

```text
usage: backup-export render-systemd [-h] [--output OUTPUT]

options:
  -h, --help       show this help message and exit
  --output OUTPUT
```

Exit status: 0.
