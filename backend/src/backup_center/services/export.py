"""Read-only Backup Export: catalog of published exports, last reported status, and what is pending.

Backup Center only READS: it lists and downloads completed exports over SFTP. It never starts, modifies or deletes anything on the production
server. The catalog is the dedupe record (an export is imported exactly once); the backup catalog itself is the ordinary snapshot table.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..core.config import ExportImportConfig, SourceConfig
from ..models import ACTIVE_STATES, ExportCatalog, ExportStatus, Job, Snapshot, Source
from ..models.base import utcnow
from ..providers.export import manifest as mf
from ..providers.export.sftp import AuthRejected, HostKeyMismatch, RemoteMissing, SftpClient

PENDING_STATES = ("discovered",)
MAX_ATTEMPTS = 5


class NothingToImport(Exception):
    """No completed export is waiting: the job ends successfully without a snapshot."""


def export_app(cfg: SourceConfig) -> ExportImportConfig | None:
    return cfg.application if cfg.application is not None and cfg.application.type == "export_import" else None  # type: ignore[return-value]


def source_dir(app: ExportImportConfig) -> str:
    assert app.export_source_id and app.export_provider
    return f"/exports/{mf.PROVIDER_DIR[app.export_provider]}/{app.export_source_id}"


# ------------------------------------------------------------------------------------------------ connection and status
def status_row(s: Session, source_id: str) -> ExportStatus:
    row = s.get(ExportStatus, source_id)
    if row is None:
        row = ExportStatus(source_id=source_id, inventory={}, schedules={}, health={}, migration={})
        s.add(row)
    return row


def record_connection(s: Session, source_id: str, error: BaseException | None) -> None:
    row = status_row(s, source_id)
    row.last_connect_at = utcnow()
    row.last_connect_ok = error is None
    if error is None:
        row.last_connect_error, row.host_key_state = None, "ok"
    elif isinstance(error, HostKeyMismatch):
        row.last_connect_error, row.host_key_state = "host key mismatch", "mismatch"
    elif isinstance(error, AuthRejected):
        row.last_connect_error = "the server rejected the export key"
    else:
        row.last_connect_error = str(error)[:300]


def fetch_status(client: SftpClient, app: ExportImportConfig) -> dict[str, Any]:
    """The sanitized status documents the producer publishes. They are what the server REPORTED, possibly long ago."""
    out: dict[str, Any] = {}
    for name in ("inventory", "schedules", "health"):
        try:
            out[name] = mf.parse_status_doc(client.read_small(f"/exports/status/{name}.json", 262144), kind=name)
        except RemoteMissing:
            continue
        except (ValueError, mf.ManifestError):
            continue
    return out


def store_status(s: Session, source_id: str, docs: dict[str, Any]) -> None:
    row = status_row(s, source_id)
    row.status_fetched_at = utcnow()
    for k in ("inventory", "schedules", "health"):
        if k in docs:
            setattr(row, k, docs[k])
    gen = (docs.get("health") or docs.get("inventory") or {}).get("generated_at")
    if isinstance(gen, str):  # already validated as an ISO timestamp by sanitize_status
        try:
            row.status_generated_at = datetime.fromisoformat(gen.replace("Z", "+00:00")).astimezone(UTC)
        except ValueError:
            pass


# ------------------------------------------------------------------------------------------------ catalog
def list_export_ids(client: SftpClient, app: ExportImportConfig) -> list[str]:
    entries = client.ls(source_dir(app))
    ids = sorted((e.name for e in entries if e.is_dir and mf.EXPORT_ID_RE.match(e.name)), reverse=True)  # newest first; hidden/partial directories never match
    return ids[: app.max_exports_listed]


def refresh_catalog(s: Session, source_id: str, cfg: SourceConfig, client: SftpClient) -> dict[str, int]:
    """Discover new completed exports. Idempotent: re-running creates no duplicate rows. An export whose manifest changed after it was first seen
    is REJECTED (published exports are immutable); one that vanished before it was imported is marked expired."""
    app = export_app(cfg)
    assert app is not None and app.export_source_id and app.export_provider
    ids = list_export_ids(client, app)
    known = {r.export_id: r for r in s.scalars(select(ExportCatalog).where(ExportCatalog.source_id == source_id))}
    new = changed = 0
    now = utcnow()
    for eid in ids:
        row = known.get(eid)
        if row is not None:
            row.last_seen_at = now
            continue
        base = f"{source_dir(app)}/{eid}"
        try:
            raw = client.read_small(f"{base}/manifest.json", app.max_manifest_bytes)
            m = mf.parse(raw, max_bytes=app.max_manifest_bytes, expect_server=app.server_id, expect_source=app.export_source_id, expect_provider=app.export_provider, expect_export_id=eid, max_artifact_bytes=app.max_artifact_bytes)
            s.add(ExportCatalog(source_id=source_id, export_source_id=app.export_source_id, export_id=eid, server_id=m.server_id, provider=m.provider, manifest_sha256=m.raw_sha256, state="discovered",
                                completed_at=m.completed_at, size_bytes=sum(a.size for a in m.artifacts), artifact_count=len(m.artifacts), first_seen_at=now, last_seen_at=now))  # fmt: skip
            new += 1
        except RemoteMissing:
            continue  # the directory exists but has no manifest yet / any more: not a completed export
        except (mf.ManifestError, ValueError) as e:
            code = e.code if isinstance(e, mf.ManifestError) else "manifest_too_large"
            s.add(ExportCatalog(source_id=source_id, export_source_id=app.export_source_id, export_id=eid, server_id=app.server_id or "", provider=app.export_provider, manifest_sha256="0" * 64, state="rejected",
                                completed_at=now, first_seen_at=now, last_seen_at=now, error_code=code[:40], error=str(e)[:500]))  # fmt: skip
            changed += 1
    gone = 0
    present = set(ids)
    for eid, row in known.items():
        if eid not in present and row.state in ("discovered", "failed", "importing"):
            row.state, row.error_code, row.error = "expired", "remote_artifact_expired", "the export was removed by the production server's local retention before it was imported"
            gone += 1
    if app.import_policy == "latest_only":
        pend = sorted((r for r in s.scalars(select(ExportCatalog).where(ExportCatalog.source_id == source_id, ExportCatalog.state == "discovered")).all()), key=lambda r: r.export_id)
        for r in pend[:-1]:
            r.state, r.error = "skipped", "import_policy latest_only: a newer export exists"
    s.flush()
    return {"listed": len(ids), "new": new, "rejected": changed, "expired": gone}


def active_job(s: Session, source_id: str) -> Job | None:
    return s.scalars(select(Job).where(Job.source_id == source_id, Job.state.in_(ACTIVE_STATES), Job.kind == "backup")).first()


def next_pending(s: Session, source_id: str, job_id: str | None = None) -> ExportCatalog | None:
    """Oldest export that is still to be imported. A row left 'importing' by a job that is gone (crash) is picked up again; the job that owns it keeps it."""
    rows = s.scalars(select(ExportCatalog).where(ExportCatalog.source_id == source_id, ExportCatalog.state.in_(("discovered", "importing"))).order_by(ExportCatalog.export_id)).all()
    for r in rows:
        if r.state == "importing" and r.job_id and r.job_id != job_id:
            j = s.get(Job, r.job_id)
            if j is not None and j.state in ACTIVE_STATES:
                continue  # another job is importing it right now
        if r.attempts >= MAX_ATTEMPTS and r.job_id != job_id:
            r.state, r.error_code = "failed", r.error_code or "too_many_attempts"
            continue
        return r
    return None


def pending_count(s: Session, source_id: str) -> int:
    return int(s.scalar(select(func.count()).select_from(ExportCatalog).where(ExportCatalog.source_id == source_id, ExportCatalog.state.in_(("discovered", "importing")))) or 0)


def claim(row: ExportCatalog, job_id: str) -> None:
    if row.job_id != job_id:
        row.attempts += 1
    row.state, row.job_id = "importing", job_id


def mark_failed(s: Session, source_id: str, export_id: str, code: str, message: str, *, permanent: bool) -> None:
    row = s.scalars(select(ExportCatalog).where(ExportCatalog.source_id == source_id, ExportCatalog.export_id == export_id)).first()
    if row:
        row.state = "failed" if permanent else "discovered"
        row.error_code, row.error = code[:40], message[:500]


def mark_imported(s: Session, source_id: str, export_id: str, job_id: str) -> str | None:
    row = s.scalars(select(ExportCatalog).where(ExportCatalog.source_id == source_id, ExportCatalog.export_id == export_id)).first()
    snap = s.scalar(select(Snapshot.id).where(Snapshot.job_id == job_id))
    if row and snap:
        row.state, row.snapshot_id, row.imported_at, row.error, row.error_code = "imported", snap, utcnow(), None, None
    return snap


def reset_for_retry(s: Session, catalog_id: str) -> ExportCatalog | None:
    row = s.get(ExportCatalog, catalog_id)
    if row and row.state in ("failed", "expired", "rejected"):
        if row.state == "rejected":
            return None  # a rejected manifest is never trusted again
        row.state, row.attempts, row.error, row.error_code, row.job_id = "discovered", 0, None, None, None
        return row
    return row


# ------------------------------------------------------------------------------------------------ scheduler hook
def enqueue_pending_imports(s: Session) -> list[str]:
    """Scheduler tick: a source with completed exports waiting and no active job gets one import job (each job imports exactly one export, oldest first)."""
    from . import jobs as jobsvc

    started: list[str] = []
    for src in s.scalars(select(Source).where(Source.enabled.is_(True))).all():
        raw = (src.config or {}).get("application")
        if not isinstance(raw, dict) or raw.get("type") != "export_import" or not raw.get("export_source_id"):
            continue
        if pending_count(s, src.id) == 0 or active_job(s, src.id) is not None:
            continue
        try:
            jobsvc.enqueue(s, src.id, kind="backup", trigger="export_chain", params={}, requested_by="scheduler")
            started.append(src.id)
        except jobsvc.ActiveJobExists:
            continue
    return started


def enqueue_due_discoveries(s: Session, now: datetime | None = None) -> list[str]:
    """Scheduler tick: look for newly published exports at each source's discovery interval (a read-only SFTP listing; nothing is generated or changed on the host).
    A failed look also counts, so an unreachable server is retried at the interval, not on every tick."""
    from . import jobs as jobsvc

    now = now or utcnow()
    out: list[str] = []
    for src in s.scalars(select(Source).where(Source.enabled.is_(True))).all():
        raw = (src.config or {}).get("application")
        if not isinstance(raw, dict) or raw.get("type") != "export_import" or not raw.get("export_source_id"):
            continue
        interval = timedelta(minutes=int(raw.get("discovery_interval_minutes") or 30))
        st = s.get(ExportStatus, src.id)
        last = st.last_connect_at if st else None
        if last is not None and (now - (last.replace(tzinfo=UTC) if last.tzinfo is None else last)) < interval:
            continue
        if s.scalars(select(Job).where(Job.source_id == src.id, Job.state.in_(ACTIVE_STATES))).first() is not None:
            continue  # an import or a discovery is already looking
        try:
            jobsvc.enqueue(s, src.id, kind="export_discovery", trigger="scheduled", params={}, requested_by="scheduler")
            out.append(src.id)
        except jobsvc.ActiveJobExists:
            continue
    return out


# ------------------------------------------------------------------------------------------------ evaluation
@dataclass
class Evaluation:
    generation: str  # ok | overdue | failed_reported | unknown
    importing: str  # ok | lagging | failing | idle
    last_export_at: datetime | None
    last_imported_export_at: datetime | None
    pending: int
    failed: int
    expected_interval_hours: int
    reported_last_success: str | None
    reported_failure: str | None
    status_age_seconds: float | None
    connection: str  # ok | failing | hostkey_mismatch | never

    def as_dict(self) -> dict[str, Any]:
        d = dict(self.__dict__)
        for k in ("last_export_at", "last_imported_export_at"):
            d[k] = d[k].isoformat() if d[k] else None
        return d


def expected_interval(s: Session, source_id: str, app: ExportImportConfig) -> int:
    st = s.get(ExportStatus, source_id)
    for x in ((st.schedules or {}).get("sources") or []) if st else []:
        if isinstance(x, dict) and x.get("id") == app.export_source_id and isinstance(x.get("expected_interval_hours"), int):
            return max(1, min(24 * 90, x["expected_interval_hours"]))
    return app.expected_interval_hours


def evaluate(s: Session, source_id: str, cfg: SourceConfig, now: datetime | None = None) -> Evaluation:
    """Separates three things that must never be conflated: what the production server REPORTED, what Backup Center OBSERVED (connection), and what was IMPORTED.
    An unreachable server is 'unknown', never 'production failed'."""
    app = export_app(cfg)
    assert app is not None
    now = now or datetime.now(UTC)
    interval = expected_interval(s, source_id, app)
    grace = timedelta(hours=interval * 1.5 + 1)
    rows = s.scalars(select(ExportCatalog).where(ExportCatalog.source_id == source_id, ExportCatalog.state != "rejected")).all()
    last_export = max((r.completed_at for r in rows), default=None)
    imported = [r.completed_at for r in rows if r.state == "imported"]
    last_imp = max(imported, default=None)
    pending = sum(1 for r in rows if r.state in ("discovered", "importing"))
    failed = sum(1 for r in rows if r.state in ("failed",))
    st = s.get(ExportStatus, source_id)
    conn = "never"
    if st and st.last_connect_at:
        conn = "hostkey_mismatch" if st.host_key_state == "mismatch" else ("ok" if st.last_connect_ok else "failing")
    health = next((x for x in ((st.health or {}).get("sources") or []) if isinstance(x, dict) and x.get("id") == app.export_source_id), {}) if st else {}
    reported_failure = health.get("last_failure_category") if health.get("last_status") == "failed" else None
    ref = (last_export.replace(tzinfo=UTC) if last_export and last_export.tzinfo is None else last_export)
    if ref is not None and now - ref <= grace:
        gen = "ok"
    elif conn != "ok":
        gen = "unknown"  # cannot tell: no recent successful look at the server
    elif reported_failure:
        gen = "failed_reported"
    else:
        gen = "overdue"
    li = (last_imp.replace(tzinfo=UTC) if last_imp and last_imp.tzinfo is None else last_imp)
    if pending == 0:
        imp = "idle" if li else "idle"
    elif failed and not any(r.state in ("discovered", "importing") for r in rows):
        imp = "failing"
    else:
        oldest_pending = min((r.completed_at for r in rows if r.state in ("discovered", "importing")), default=None)
        op = oldest_pending.replace(tzinfo=UTC) if oldest_pending and oldest_pending.tzinfo is None else oldest_pending
        imp = "lagging" if op and now - op > timedelta(hours=2) else "ok"
    age = (now - st.status_fetched_at.replace(tzinfo=UTC)).total_seconds() if st and st.status_fetched_at else None
    return Evaluation(gen, imp, last_export, last_imp, pending, failed, interval, health.get("last_success"), reported_failure, age, conn)


def evaluation_json(ev: Evaluation) -> str:
    return json.dumps(ev.as_dict())
