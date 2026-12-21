# Import backups into Backup Center

**Where:** BACKUP CENTER UI, as an administrator (operators can discover and import).

```mermaid
flowchart TD
  A["scheduler: every 30 min per source"] --> B["export discovery: read-only SFTP listing"]
  B --> C{"new completed export?"}
  C -- no --> Z["nothing to do"]
  C -- yes --> D["read manifest (bounded), validate"]
  D --> E{"valid, right server and source?"}
  E -- no --> R["Rejected: never imported, never trusted again"]
  E -- yes --> F["Waiting for import"]
  F --> G["import job: oldest first"]
  G --> H["download (resumable), SHA-256, structure check"]
  H --> I["stored in the one backup catalog; optional S3 copy"]
```

## First setup

*Read-only Export → your server*: **Approve the host key** (fingerprint read on the server), **Test SFTP**, **Discover exports**, tick the sources and **Create import sources**, then **Import now**. The wizard (`Setup instructions`) walks the same steps.

## States of an export

| State | Meaning |
|---|---|
| Waiting for import | Completed on the server, not imported yet |
| Importing | A job is downloading it |
| Imported | Stored; shows the snapshot |
| Failed | Checksum mismatch or the published export changed; *Retry download* |
| Expired on the server | Removed by the server's retention before it was imported; not retryable |
| Rejected | The manifest failed validation; never retried |
| Skipped | `import_policy: latest_only` skipped an older export |

## Automatic imports

You configure nothing: each import source looks for new exports at its `discovery_interval_minutes` (default 30) and imports every export exactly once, oldest first, each as its own snapshot dated when the **server finished** it. After a Backup Center outage the backlog imports itself.

## Three separate statements

The page keeps apart: **SFTP** (what Backup Center observed), **exports on schedule / no new export / server reports a failure** (what the production server did; an unreachable server is *unknown*, never failed), and **up to date / import lagging** (what was imported).

## Copy to S3

On the source page, *Copy to S3 (offsite)*: tick a repository to copy every future import; *Also copy the N backups already imported* backfills. See [offsite storage](OFFSITE_STORAGE.md).

## What Backup Center cannot do

Run a command, reach Docker, trigger or change a backup, read credentials, or write or delete anything on the production server. There is no "run backup on the server" action.
