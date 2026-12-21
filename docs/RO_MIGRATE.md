# Migrate from Standard SSH

The goal: remove the unrestricted command channel from Backup Center to this server, without losing a single recovery point and without an unprotected gap.

```mermaid
flowchart TD
  A["Standard SSH server, running"] --> B["Install the toolkit (does not touch the old backups)"]
  B --> C["Configure sources, run one export by hand"]
  C --> D["Register the server (read-only), import and verify the first export"]
  D --> E["Rehearse a restore"]
  E --> F["Administrator approves the migration"]
  F --> G["Disable the old central schedule (button in the checklist)"]
  G --> H["Revoke the old SSH access ON THE SERVER"]
  H --> I["security-complete"]
```

1. **Keep the old source running.** Do nothing to it yet.
2. Install and configure the toolkit ([install](RO_INSTALL_TOOLKIT.md), [configure](RO_CONFIGURE_SOURCES.md)). Avoid duplicate load: if both generate GitLab or PostgreSQL backups at the same time, schedule them hours apart.
3. In Backup Center register the server under a **new id** (for example `<old-id>-ro`): the old registration keeps its id. Approve the host key, test, discover, create import sources, import, verify.
4. Rehearse a restore ([verify and restore](RO_VERIFY_RESTORE.md)).
5. On the server page the **Migration** card tracks the steps: toolkit seen, first export imported, verified, recovery validated, approved, old schedules disabled, old access revoked. Computed steps cannot be ticked by hand; the others are your statement.
6. **Disable the old way**: *Disable the old way* next to each Standard SSH source of this host stops its schedule and runs and keeps its snapshots, history and offsite copies. It does **not** revoke anything on the server.
7. **Revoke the old access on the server**, yourself: remove only the obsolete Backup Center key from the SSH account the old source used (`~/.ssh/authorized_keys`), after the restore test succeeded. Do not remove your administrator keys. Backup Center cannot do this for you and does not claim to: the migration stays **not security-complete** until you confirm it.
8. Later, *Retire* (keeps everything) or *Delete* (refused while backups exist) the old registration.

Rolling back before step 7 is just re-enabling the old source.
