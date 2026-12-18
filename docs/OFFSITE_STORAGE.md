# Offsite S3 repositories

## Architecture and upgrade

Local snapshots remain primary. On completion, the existing worker creates one independent SQLite replication job for each enabled repository assigned to the source. It streams each signed-manifest artifact through AES-256-GCM into S3, reads the encrypted object back, authenticates/decrypts it and compares SHA-256 with the local manifest. `complete.json` is written last and signed with the offsite key; only verified completion markers appear in remote discovery. Each installation gets a stable ID in `data/offsite_installation_id`. Remote keys follow `<prefix>/repository-v1/installations/<installation-id>/backups/<snapshot-id>/`.

Migrations `0003` and `0004` add tables; `0005` adds a task kind with a default for existing jobs; `0006` adds optional S3 upload options; `0007` adds per-repository schedule and immutable minimum. Existing snapshot identifiers, local files, directories, and retention policies are unchanged. Repositories are disabled by default; historical copies are **not** uploaded automatically. Take a consistent backup of `data/metadata.db` and escrow the new `secrets/offsite_key` before updating. Roll back application images only after restoring the old metadata DB backup; migrations deliberately refuse destructive downgrade. Do not remove the mounted backup directories or run `docker compose down --volumes`.

After updating code, run `./infrastructure/scripts/init-storage.sh` to generate the offsite key if absent. Store `secrets/offsite_key` independently from this host. Run `docker compose up -d --build` during an approved maintenance window. Add a repository in **Storage & Repositories**, test the connection, assign sources, and enable replication. A cloud failure never fails the local backup. Retention protects snapshots with unresolved cloud jobs or missing jobs for enabled assignments. Monitor local free space while destinations are down.

## Providers

| Capability | AWS S3 | ParsPack | Generic S3 |
| --- | --- | --- | --- |
| SDK upload, multipart, GET, list | Implemented; live validation pending | Implemented through boto3; live validation pending | Implemented through boto3; provider validation pending |
| Authenticated client-side encryption and streamed read-back | Implemented | Implemented | Implemented |
| Versioning, Object Lock, lifecycle, bucket encryption inspection | S3 API inspection (subject to IAM) | Inspected if offered; no support assumed | Inspected if offered; no support assumed |
| Immutable policy | Enforced only when versioning and bucket default Object Lock retention are visible and object retention is verified | Same checks; unverified until real account test | Same checks; unverified until real account test |
| Provider-specific billing/storage usage | Not supplied | Not supplied | Not supplied |

For AWS use a private bucket in the chosen region. Prefer the standard boto3 credential chain (short-lived role credentials); static credentials are optional. An optional storage class and S3 AES-256 or AWS KMS server-side encryption can be selected at creation; mandatory client-side AES-GCM is applied first. Check that the selected class supports immediate read-back and restore (archival classes can block reads), and grant the writer KMS permissions when applicable. The writer needs bucket HEAD and configuration inspection; object Put/Get/Head/List, multipart upload and abort, and version-specific Get where applicable. Deny `DeleteObject`, `DeleteObjectVersion`, `BypassGovernanceRetention`, and bucket policy/retention changes to the writer. Grant a separate recovery reader Get/List/GetObjectVersion and a separate administrator role for lifecycle and deletion. Configure versioning and Object Lock/default retention with the storage administrator before selecting *Require verified Object Lock*; enabling compliance mode is irreversible for the retained duration. No bucket policy is changed by Backup Center. Audit policy, cost of reads during read-back, multipart uploads, request fees and independent key escrow.

For ParsPack, follow the official [cloud connection guide](https://docs.parspack.com/cloud-storage/how-to-connect-to-the-cloud/): create a private bucket and access credentials in the cloud storage control panel; copy the Access Key, Secret Key and **exact** Endpoint URL from the access management screen. Enter them in **Add repository > ParsPack S3**; enter the provider's signing region as supplied by its control panel or support. Choose path or virtual-host addressing according to the actual endpoint. The published guide describes using a standard S3 SDK with those three connection values; it does not establish this application's support for Object Lock, storage classes, multipart, versioning, or the signing region. Test connection and perform a dedicated-prefix upload/read-back and restore before relying on this destination. Do not copy a sample endpoint from another account. Generic S3 uses the same fields and SDK path.

Custom endpoints require HTTPS, valid TLS certificates, and an exact hostname in `S3_ALLOWED_ENDPOINTS` in `.env`, for example `S3_ALLOWED_ENDPOINTS=storage.example.com`. Private endpoints additionally require `private:storage.example.com` in that list. Apply outbound network/firewall rules to prevent DNS rebinding or access to metadata and internal networks: application-level DNS prechecks are not atomic with the SDK connection. Bucket names and object prefixes are validated. Credentials are stored in mode-0600 files under the protected data volume, excluded from API responses. The offsite key is a Docker secret; losing it makes all cloud artifacts irrecoverable. Rotate repository credentials with the edit API; replacing the offsite encryption key requires re-encrypting all existing objects and is not automated.

## Replication and retention

Select historical snapshot IDs on the repository page, preview their logical size, then confirm backfill. The job key `(repository, snapshot)` is unique; repeat requests do not create duplicate jobs. A failed transfer is retried with bounded exponential jitter; a worker restart requeues expired leases. Each attempt writes a distinct artifact key; uncommitted attempt objects are not recovery points. SDK multipart uploads restart after interruption. An administrator can preview multipart uploads older than two days with `POST /api/v1/offsite/repositories/<id>/multipart-cleanup` and abort them using `?confirm=true`; this only covers the current installation's backup prefix, and refuses while a transfer is active. The writer needs `ListBucketMultipartUploads` and `AbortMultipartUpload` for this operation. There is no automatic cloud deletion or cloud retention schedule; configure provider lifecycle with a separate administrator and ensure it cannot remove the only recovery copy or a retained locked version. Local and cloud retention are independent. Canceling a failed cloud job releases the local retention hold; inspect other recovery points first. No remote object's ciphertext is modified when a repository is disabled.

The repository page shows logical uploaded bytes and job progress, not physical provider usage. `upload_download`, checksum API, and multipart capabilities remain *unknown* until a real compatibility test; an SDK connection test only inspects the bucket. No ETag is used as a checksum. A per-repository UTC start time can delay newly queued copies until the next daily start; jobs continue retrying outside that start time. When required, each artifact and manifest must show Object Lock protection at least the configured minimum number of days at upload. The scheduler queues a full remote read-back after seven days and an isolated restore after thirty days for the most recent recovery point per enabled repository; results are stored as durable jobs. `OFFSITE_MAX_BPS` optionally limits encrypted upload throughput in bytes per second **per transfer** (zero means unlimited); `OFFSITE_WORKERS` runs one to four parallel cloud transfers per worker container (default one). Keep SQLite contention and recovery database capacity in mind when raising concurrency. Multipart resume state and automatic cloud deletion are not yet implemented. Do not claim RPO, RTO, or immutable protection for untested providers.

Set `OFFSITE_WORKERS=0` in Compose `.env` (or `BC_OFFSITE_WORKERS=0` directly in the worker environment) to pause cloud transfers and remote checks without stopping local backups. Pending cloud jobs remain in SQLite. New completion markers pin the S3 versions of the manifest and signature, so a later object overwrite does not redirect recovery; older markers remain readable but lack version pinning for metadata. Catalog discovery now HEAD-checks each referenced object and reports immutability only while retention is visible on the marker, metadata and every artifact. These checks do not read object contents; scheduled or manual full remote read-back still provides data verification. A point with missing recovery-critical objects is excluded from discovery; a retention-expired point can still be recovered but is shown as unverified/expired protection.

Monthly scheduled recovery tests discard their restored scratch files after verification and retain only the result in metadata. Operator-started recoveries keep their files for inspection and download; remove those files when no longer needed. Scheduled tests still need scratch space equal to the selected artifacts while they run.

**Lag and staleness.** `GET /offsite/stats` (and the Repositories page) report `lag_seconds`, the age of the oldest local snapshot that has no completed copy in that repository, and `newest_copy_age_seconds`. The scheduler raises `offsite_stale` when a repository with assigned sources has no completed copy newer than twice the largest `objectives.rpo_hours` of those sources (default 2 x `FRESHNESS_HOURS`); a new repository gets that long for its first copy. Every `RECOVER` job is recorded as a `recovery_drill` (outcome, duration, databases restored); a failed latest drill marks the source `at_risk`.

## Cloud-only disaster recovery

1. Prepare a fresh host with a private recovery network, this code and an isolated restore-db. Retrieve `secrets/offsite_key` from independent escrow. Obtain the provider bucket, endpoint, region, prefix, repository credentials and repository ID from your independent runbook. Do not reuse compromised production credentials.
2. Run `./infrastructure/scripts/init-storage.sh` for new local storage, then replace the generated `secrets/offsite_key` with the escrowed key **before** starting services. Start the new Compose stack and create an admin login.
3. Configure the repository, including its **original repository ID** in the recovery field of the add wizard. The signed remote marker binds this ID; a newly generated ID cannot enumerate old markers as valid recovery points. Record the ID, bucket, endpoint, region and prefix in an independently retained recovery runbook when creating a repository.
4. Open **Storage & Repositories**, discover signed complete recovery points, and import the remote catalog. Select a point and start an isolated cloud recovery. The worker streams, authenticates, and verifies each artifact, and runs an isolated PostgreSQL restore test for database dumps. Review `recovery/<job-id>/RECOVERY-REPORT.json` and the restored files. No live production database is modified.
5. Rebuild a replacement production environment using the verified PostgreSQL dump and media files from the recovery directory, following [RESTORE_GUIDE.md](RESTORE_GUIDE.md). Validate the application's database/schema and file references before cutover. Production restore requires separate operator approval.

Do not certify bare-metal recovery without rehearsing it with the real provider and recovery credentials. If the repository ID or offsite key is lost, the signed remote catalog cannot be authenticated.

## Validation and troubleshooting

Run `make test` and `cd frontend && npm run build`. The backend tests include a Moto S3 multipart upload, a full boto3 upload/discovery/media recovery cycle, and a simulated signed-marker catalog-free media recovery; they do not prove AWS or ParsPack account compatibility. Configure a dedicated test bucket/prefix with separate credentials for real-provider validation. A failed test connection may mean invalid credentials, bucket permissions, DNS, endpoint allowlist, TLS, or unsupported S3 inspection APIs. A failed replication job remains in the queue, while the verified local snapshot remains available. Check the job's error class and retry after correcting the condition; never disable TLS verification.

## Cloudflare R2 (generic S3)

R2 works through **Add repository → Generic S3**. Offsite copies are in addition to the local backup; they do not reduce the space needed locally.

1. In `.env` allow the host (hostname only, no scheme, no bucket) and restart: `S3_ALLOWED_ENDPOINTS=<account-id>.r2.cloudflarestorage.com`, then `docker compose up -d`.
2. In Cloudflare create an **R2 API token** with Object Read & Write on the bucket. You get an Access Key ID and a Secret Access Key; the Zone ID, Account ID and the `cfat_…` API token value are **not** used by Backup Center.
3. Fill the form:

| Field | Value |
| --- | --- |
| Endpoint | `https://<account-id>.r2.cloudflarestorage.com` (origin only: **no** `/bucket` path; HTTPS is mandatory because the credentials and data travel over it) |
| Bucket | the bucket name |
| Region | `auto` |
| Object prefix | e.g. `backup-center` (a folder inside the bucket) |
| Addressing style | Automatic (use *path* if the test fails) |
| Storage class | empty |
| Access Key ID / Secret Access Key | from the token; write-only |

4. Save, **Test connection**, tick the sources to replicate, enable. Escrow `secrets/offsite_key`: without it the cloud copies cannot be decrypted. If a secret was ever pasted somewhere public, delete that token in Cloudflare and create a new one.
