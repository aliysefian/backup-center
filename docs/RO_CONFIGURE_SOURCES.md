# Configure backup sources

**Where:** PRODUCTION SERVER. **File:** `/etc/backup-export/config.yaml` (root, mode 0600). Backup Center can propose a configuration in the wizard; only a production administrator installs it.

Every key is described in the [schema reference](REF_CONFIG_SCHEMA.md). Providers: [GitLab](TUTORIAL_GITLAB_READ_ONLY.md), [PostgreSQL in Compose](TUTORIAL_POSTGRESQL_READ_ONLY.md), [standalone PostgreSQL](PROVIDER_STANDALONE_POSTGRESQL.md), [files](PROVIDER_MULTIPLE_APPS.md).

## Enabled and disabled sources

Every source has `enabled` (default `true`). The shipped `config.example.yaml` keeps GitLab at `enabled: false` until you have reviewed it, and the installer copies that example to `/etc/backup-export/config.yaml` only if the file does not exist. **A source you copy from the example is therefore disabled until you change it.**

A disabled source is **not a failed source**:

| | Disabled | Failed |
|---|---|---|
| Cause | `enabled: false` | An error during a run |
| `backup-export run --source X` | refuses with the code `disabled` and records nothing | runs and records the failure |
| `backup-export run --all` | skips it with a notice | runs it |
| Timer | none is generated | exists |
| `validate-config` | `DISABLED (enabled: false)` | `enabled` |
| `doctor` | `[WARN] source X is DISABLED` | `[WARN]/[FAIL]` on the failing check |

See what is enabled at any time:

```bash [PRODUCTION SERVER]
sudo backup-export validate-config
grep -n -B2 'enabled:' /etc/backup-export/config.yaml
```

## Validate before you run

```bash [PRODUCTION SERVER]
sudo backup-export validate-config               # schema, ids, paths, enabled state of every source
sudo backup-export preflight --source {{source_id}}   # container resolves, tool exists, disk, atomic publication
```

`preflight` is what prevents the expensive surprise: it resolves the Compose service, checks the disk against the size of the last export, and **really renames a probe directory** from private staging into the exports tree (and, once units exist, does so inside the unit's own systemd sandbox).

## Several applications on one server

One configuration lists as many sources as you want, each with its own `id`, schedule and (optionally) retention. Ids must be unique across providers. See [several applications on one server](PROVIDER_MULTIPLE_APPS.md).

## Optional encryption

`encryption: {enabled: true, age_recipients: [age1…]}` encrypts every artifact before publication and fails closed if `age` is missing. Keep the private key off Backup Center. Backup Center can then verify ciphertext integrity only.

Next: [scheduling](RO_SCHEDULING.md).
