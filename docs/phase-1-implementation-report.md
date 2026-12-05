# Phase 1 implementation report (December 3, 2026)

## 1. Executive summary

This branch already contained an offsite encrypted S3 artifact archive. This increment
strengthens catalog integrity, versioned metadata recovery, retry accounting and
scheduled restore cleanup. **The full Phase 1 definition of done is not met.**

## 2. Initial findings

See [phase-1-implementation-audit.md](phase-1-implementation-audit.md). Local backup
jobs, verified manifests, SQLite migrations, Restic, signed markers, AWS/ParsPack/generic
S3 configuration, replication jobs, cloud verification and a frontend page predate this
increment. The remote format is an encrypted artifact archive, not a Restic repository.

## 3. Implemented capabilities

Signed remote points now require HEAD access to every referenced artifact and metadata
object before discovery; expired protection is reported as unverified. New markers pin
the manifest and signature S3 version IDs and record the signature checksum. Recovery
and verification use those versions. Reconciled jobs report their actual logical bytes.
`BC_OFFSITE_WORKERS=0` pauses cloud workers. Scheduled recovery jobs discard scratch
data after testing; manual recovery jobs still retain files for operators.

## 4. Reused capabilities

Existing boto3 provider, AES-GCM stream encryption, HMAC marker, signed local manifest,
SQLite job lease, cloud-only catalog discovery, isolated PostgreSQL restore helper and
React offsite page were reused. No new service, format version or migration was added.

## 5. Architectural decisions

Keep the existing archive layout and marker version 1. Metadata version IDs and hashes
are optional fields for compatibility with historical markers. HEAD checks prove object
presence and visible retention only; full read-back is a separate verification job.

## 6. Files

Changed: `backend/src/backup_center/services/{offsite,cloud_recovery}.py`,
`backend/src/backup_center/{scheduler/service,core/config,storage/s3,worker/runner}.py`,
`frontend/src/pages/OffsitePage.tsx`, `README.md`, `docs/OFFSITE_STORAGE.md`.
Added: `backend/tests/test_offsite_point_safety.py`,
this report and the audit. Pre-existing unrelated edits in `README.md`,
`backend/tests/test_offsite.py`, `frontend/src/pages/OffsitePage.test.tsx`,
`roadmap.md` and `docs/OFFSITE_STORAGE.md` were preserved.

## 7. Database migration

None in this increment; existing additive revisions `0003`-`0007` hold offsite state.
Temporary scheduled test intent is stored in the existing job result field.

## 8. Data preservation evidence

The test suite includes an upgrade from schema `0002` that retains a historical snapshot.
The new test deletes local snapshot files and rows after uploading to a versioned mock
S3 bucket, overwrites the current manifest object, and recovers using the pinned remote
version. No existing repository or customer database was altered by these tests.

## 9. Security

Metadata version pinning limits overwrite-related recovery failure; catalog inspection
avoids reporting an absent artifact as a recoverable point. No secrets were added to
API payloads or logs. Writer/verifier permission separation and live Object Lock remain
open work.

## 10. Tests and results

`cd backend && ../.venv/bin/pytest -q`: passed (two opt-in live-provider tests skipped);
`cd frontend && npm test -- --run`: 84 passed; `cd frontend && npm run build`: passed;
`make lint` (Ruff and mypy): passed; `git diff --check`: passed. The new tests exercise retention expiry,
missing artifacts, versioned recovery after local data loss, reconciliation accounting
and temporary recovery cleanup. Ordinary CI skips two opt-in real-provider tests.

## 11-14. Provider and immutability compatibility

| Provider | SDK integration | Live acceptance | Object Lock / retention |
| --- | --- | --- | --- |
| AWS S3 | Implemented, Moto tested | Not executed | Discovery implemented; live behavior unvalidated |
| ParsPack | Generic S3 adapter implemented | Not executed | Unknown until capability probe and real acceptance |
| Generic S3 / MinIO | Adapter implemented | MinIO service test not executed | Unknown until isolated Object Lock test |

Versioning and Object Lock are distinct. A signed marker with `immutable=true` is shown
as protected only while the marker, manifest, signature and every artifact report live
retention. There is no proof yet that ordinary writer credentials cannot delete locked
objects on a real provider or that the provider supports the configuration. Compliance
mode is never automatically enabled.

## 15. Remote-only recovery

Implemented and tested for a media artifact against Moto with local data and SQLite
snapshot rows removed and the current manifest overwritten. This test is **not** a
MinIO, AWS or ParsPack acceptance test. A real PostgreSQL and media recovery from the
existing SSH backup pipeline with an isolated target instance has **not** been run.
Do not treat this as full disaster recovery certification.

## 16-17. Deployment and rollback

Back up SQLite using the SQLite backup API, escrow `secrets/offsite_key`, preserve
repository IDs and persistent volumes, then deploy as usual. Set
`OFFSITE_WORKERS=0` in Compose `.env` (or `BC_OFFSITE_WORKERS=0` in the worker environment) to temporarily pause cloud jobs. Restart with the
normal worker count to resume pending work. For a schema rollback, stop containers and
restore the metadata DB backup; never run destructive Alembic downgrade or delete
remote objects. See [OFFSITE_STORAGE.md](OFFSITE_STORAGE.md) for cloud-only recovery.

## 18-19. Known limitations and blockers

No native remote Restic repository, provider-independent archive reader, policy engine,
failure-domain evaluation, storage usage provider API, dedicated MinIO service test,
Object Lock write test, or full host-loss PostgreSQL acceptance scenario. Live AWS and
ParsPack validation requires dedicated external accounts and isolated buckets. Large
catalogs incur one HEAD per referenced object; manual recovery results require operator
cleanup. Restic 0.20.0 is pinned in the Docker image but was not available on the host
for a native repository-copy experiment.

## 20. Recommended next phase

Execute the mandatory PostgreSQL+media host-loss rehearsal in a disposable Compose
stack with a real S3-compatible service, then validate Object Lock and least-privilege
identities against dedicated provider buckets before adding compliance claims to UI.
