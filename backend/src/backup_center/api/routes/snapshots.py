from __future__ import annotations

import json
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ...core.config import SourceConfig, get_settings
from ...core.db import get_session
from ...models import AuditLog, Job, RecoveryRequest, Snapshot, SnapshotFile, Source
from ...schemas.api import ExportIn, JobOut, Page, SnapshotOut, VerifyIn
from ...security import auth
from ...services import application as appsvc
from ...services import jobs as jobsvc
from ...services import snapshots as snapsvc
from ..deps import paginate

router = APIRouter(tags=["snapshots"])
DB = Annotated[Session, Depends(get_session)]


def _get(s: Session, snap_id: str) -> Snapshot:
    snap = s.get(Snapshot, snap_id)
    if not snap:
        raise HTTPException(404, "snapshot not found")
    return snap


@router.get("/snapshots", response_model=Page[SnapshotOut])
def list_snapshots(s: DB, p: auth.Viewer, source_id: str | None = None, include_expired: bool = False, page: int = Query(1, ge=1), page_size: int = Query(50, ge=1, le=200)) -> Page[SnapshotOut]:
    q = select(Snapshot).order_by(Snapshot.created_at.desc())
    if source_id:
        q = q.where(Snapshot.source_id == source_id)
    if not include_expired:
        q = q.where(Snapshot.status != "expired")
    rows, total = paginate(s, q, page, page_size)
    return Page(items=[SnapshotOut.model_validate(r) for r in rows], total=total, page=page, page_size=page_size)


@router.get("/snapshots/{snap_id}", response_model=SnapshotOut)
def get_snapshot(snap_id: str, s: DB, p: auth.Viewer) -> Snapshot:
    return _get(s, snap_id)


@router.get("/snapshots/{snap_id}/manifest")
def manifest(snap_id: str, s: DB, p: auth.Viewer) -> dict:
    snap = _get(s, snap_id)
    try:
        data, sig_ok = snapsvc.load_manifest(get_settings(), snap)
    except FileNotFoundError as e:
        raise HTTPException(410, "manifest missing on storage") from e
    data = {**data, "files": f"{len(data['files'])} files (see /files)"}
    return {"manifest": data, "signature_valid": sig_ok}


@router.get("/snapshots/{snap_id}/report")
def report(snap_id: str, s: DB, p: auth.Viewer) -> dict:
    snap = _get(s, snap_id)
    f = snapsvc.snapshot_dir(get_settings(), snap) / "backup-report.json"
    if not f.exists():
        raise HTTPException(404, "report not found")
    return json.loads(f.read_text())


@router.get("/snapshots/{snap_id}/files")
def browse(snap_id: str, s: DB, p: auth.Viewer, prefix: str = "", q: str | None = None, page: int = Query(1, ge=1), page_size: int = Query(200, ge=1, le=1000)) -> dict:
    """Directory-style browsing of the snapshot's recorded files (from the verified manifest index)."""
    _get(s, snap_id)
    prefix = prefix.strip("/")
    if ".." in prefix.split("/") or "\x00" in prefix:
        raise HTTPException(422, "invalid prefix")
    like = (prefix + "/" if prefix else "")
    stmt = select(SnapshotFile.path, SnapshotFile.size_bytes, SnapshotFile.sha256).where(SnapshotFile.snapshot_id == snap_id)
    if like:
        stmt = stmt.where(SnapshotFile.path.startswith(like, autoescape=True))
    if q:
        stmt = stmt.where(SnapshotFile.path.ilike(f"%{q}%", escape="\\"))
    entries: dict[str, dict] = {}
    for path, size, sha in s.execute(stmt.order_by(SnapshotFile.path)).yield_per(2000):
        rest = path[len(like):]
        name, sep, _ = rest.partition("/")
        if sep:
            e = entries.setdefault(name, {"name": name, "type": "dir", "size": 0, "files": 0})
            e["size"] += size
            e["files"] += 1
        else:
            entries[name] = {"name": name, "type": "file", "size": size, "sha256": sha, "path": path}
    ordered = sorted(entries.values(), key=lambda e: (e["type"] != "dir", e["name"]))
    total = len(ordered)
    out = {"prefix": prefix, "items": ordered[(page - 1) * page_size : page * page_size], "total": total, "page": page, "page_size": page_size}
    if total == 0:
        out["empty_reason"] = _empty_reason(s, snap_id, prefix, q)
    return out


def _empty_reason(s: Session, snap_id: str, prefix: str, q: str | None) -> str:
    """Say why a browse or search found nothing, so an empty result is never mistaken for a lost backup."""
    indexed = s.scalar(select(func.count()).select_from(SnapshotFile).where(SnapshotFile.snapshot_id == snap_id)) or 0
    if indexed == 0:
        return "This snapshot has no indexed files. The index is built from the signed manifest when the backup is published; a snapshot that captured nothing, or whose index was lost, shows nothing here. Check its manifest and report."
    if q:
        return f"No path among the {indexed} indexed files contains '{q}'. Search matches file paths (case-insensitive substring), not file contents, and only inside the current folder when one is open."
    return f"Nothing is recorded under '{prefix}' in this snapshot ({indexed} files are indexed elsewhere)."


@router.get("/snapshots/{snap_id}/inventory")
def inventory(snap_id: str, s: DB, p: auth.Viewer) -> dict:
    """Top-level contents of a snapshot (databases and each directory) with file counts and sizes."""
    snap = _get(s, snap_id)
    rows = s.execute(select(SnapshotFile.resource, func.count(), func.coalesce(func.sum(SnapshotFile.size_bytes), 0)).where(SnapshotFile.snapshot_id == snap_id).group_by(SnapshotFile.resource).order_by(SnapshotFile.resource)).all()
    resources: list[dict[str, Any]] = [{"name": r, "files": int(n), "bytes": int(b)} for r, n, b in rows]
    prev_id = s.scalar(select(Snapshot.id).where(Snapshot.source_id == snap.source_id, Snapshot.created_at < snap.created_at, Snapshot.status != "expired").order_by(Snapshot.created_at.desc()))
    prev = {}
    if prev_id:
        prev = {r: (int(n), int(b)) for r, n, b in s.execute(select(SnapshotFile.resource, func.count(), func.coalesce(func.sum(SnapshotFile.size_bytes), 0)).where(SnapshotFile.snapshot_id == prev_id).group_by(SnapshotFile.resource))}
    src = s.get(Source, snap.source_id)
    dirs = {d.name: d for d in SourceConfig.from_stored(src.config).directories} if src else {}
    for r in resources:
        before = prev.get(r["name"])
        r["previous"] = {"files": before[0], "bytes": before[1]} if before else None
        dcfg = dirs.get(r["name"])
        r["expected"] = (dcfg.expectations.model_dump(exclude_defaults=True) or None) if dcfg else None  # only what the operator configured
    return {
        "expectations": (snap.verification or {}).get("expectations"), "previous_snapshot_id": prev_id,
        "snapshot_id": snap.id, "storage_mode": snap.storage_mode, "file_count": snap.file_count, "logical_size": snap.logical_size,
        "indexed_files": sum(r["files"] for r in resources), "resources": resources,
        "storage_note": (
            "Content is stored deduplicated and encrypted in the restic repository under repositories/; the verified/ directory only holds the signed manifest, checksums and reports for this snapshot."
            if snap.storage_mode == "restic" else "Files are stored as plain files under verified/ for this snapshot."
        ),
    }


def _sensitive_paths(snap: Snapshot) -> set[str]:
    """Files the manifest flags as secret-bearing (application configuration archives). Empty for classic snapshots."""
    if not snap.application:
        return set()
    try:
        data, _ok = snapsvc.load_manifest(get_settings(), snap)
    except FileNotFoundError:
        return {"gitlab/gitlab-config.tar", "gitlab/container-inspect.json", "gitlab/host-files.tar", "compose/compose-files.tar"}  # fail closed
    return {a.get("path") or f"gitlab/{a['name']}" for a in data.get("artifacts", []) if a.get("sensitive")}


@router.get("/snapshots/{snap_id}/download")
def download(snap_id: str, path: str, request: Request, s: DB, p: auth.Admin, acknowledge_sensitive: bool = False) -> StreamingResponse:
    snap = _get(s, snap_id)
    entry = snapsvc.file_entry(s, snap_id, path)  # only files recorded in the verified manifest can be downloaded
    if entry is None:
        raise HTTPException(404, "file not part of this snapshot")
    sensitive = _sensitive_paths(snap)
    if entry.path in sensitive:
        # configuration archives hold gitlab-secrets.json, TLS keys and environment files: an explicit, audited acknowledgement is required
        if not acknowledge_sensitive:
            raise HTTPException(409, "this file contains secrets (configuration / credentials). Repeat the request with acknowledge_sensitive=true to confirm; the download is audited.")
        s.add(AuditLog(actor=p.name, action="snapshot.download_sensitive", target=f"{snap_id}:{entry.path}", ip=auth.client_ip(request)))
    try:
        stream, size = snapsvc.open_file_stream(get_settings(), snap, entry.path)
    except (FileNotFoundError, ValueError) as e:
        raise HTTPException(410, "file unavailable on storage") from e
    s.add(AuditLog(actor=p.name, action="snapshot.download", target=f"{snap_id}:{entry.path}", ip=auth.client_ip(request)))
    s.commit()
    name = entry.path.rsplit("/", 1)[-1].replace('"', "")
    headers = {"Content-Disposition": f'attachment; filename="{name}"', "X-Content-Type-Options": "nosniff"}
    if size is not None:
        headers["Content-Length"] = str(size)
    return StreamingResponse(stream, media_type="application/octet-stream", headers=headers)


@router.post("/snapshots/{snap_id}/pin", response_model=SnapshotOut)
def pin(snap_id: str, request: Request, s: DB, p: auth.Operator, pinned: bool = True) -> Snapshot:
    snap = _get(s, snap_id)
    snap.pinned = pinned
    auth.audit(s, p.name, "snapshot.pin" if pinned else "snapshot.unpin", snap_id, ip=auth.client_ip(request))
    return snap


@router.post("/snapshots/{snap_id}/verify", response_model=JobOut, status_code=202)
def verify(snap_id: str, body: VerifyIn, request: Request, s: DB, p: auth.Operator) -> Job:
    snap = _get(s, snap_id)
    kind = "restore_test" if body.restore_test else "verify"
    if body.restore_test and snap.application:
        # an application-aware backup is restored by its provider (PostgreSQL: the isolated restore-db service), never by the generic database restore test
        src = s.get(Source, snap.source_id)
        cfg = SourceConfig.from_stored(src.config) if src else None
        if cfg is not None and cfg.application is not None and cfg.application.type == "postgresql_logical":
            if p.role != "admin":
                raise HTTPException(403, "restore verification of an application backup needs the admin role")
            kind = "app_restore_test"
    try:
        job = jobsvc.enqueue(s, snap.source_id, kind=kind, trigger="api", params={"snapshot_id": snap_id}, requested_by=p.name)
    except jobsvc.ActiveJobExists as e:
        raise HTTPException(409, f"a job is already active for this source ({e.job_id})") from e
    auth.audit(s, p.name, "snapshot.verify", snap_id, {"restore_test": body.restore_test}, auth.client_ip(request))
    return job


@router.post("/snapshots/{snap_id}/export", response_model=JobOut, status_code=202)
def export(snap_id: str, body: ExportIn, request: Request, s: DB, p: auth.Admin) -> Job:
    snap = _get(s, snap_id)
    for r in body.resources:
        if ".." in r.split("/") or r.startswith("/") or "\x00" in r:
            raise HTTPException(422, f"invalid resource path {r!r}")
    sensitive = _sensitive_paths(snap)
    if not body.acknowledge_sensitive and appsvc.export_needs_ack(sensitive, body.resources):
        raise HTTPException(409, "this export includes secret-bearing files (configuration / credentials): repeat with acknowledge_sensitive=true to confirm; the export is audited")
    req = RecoveryRequest(snapshot_id=snap_id, source_id=snap.source_id, resources=body.resources, mode="export", requested_by=p.name)
    s.add(req)
    s.flush()
    try:
        job = jobsvc.enqueue(s, snap.source_id, kind="export", trigger="api", params={"snapshot_id": snap_id, "resources": body.resources, "request_id": req.id}, requested_by=p.name)
    except jobsvc.ActiveJobExists as e:
        raise HTTPException(409, f"a job is already active for this source ({e.job_id})") from e
    req.job_id = job.id
    auth.audit(s, p.name, "snapshot.export", snap_id, {"resources": body.resources, "request": req.id, "sensitive_acknowledged": body.acknowledge_sensitive and bool(sensitive)}, auth.client_ip(request))
    return job


@router.get("/snapshots/{snap_id}/compare/{other_id}")
def compare(snap_id: str, other_id: str, s: DB, p: auth.Viewer) -> dict:
    _get(s, snap_id)
    _get(s, other_id)

    def load(i: str) -> dict[str, tuple[int, str | None]]:
        return {r[0]: (r[1], r[2]) for r in s.execute(select(SnapshotFile.path, SnapshotFile.size_bytes, SnapshotFile.sha256).where(SnapshotFile.snapshot_id == i))}

    a, b = load(snap_id), load(other_id)
    added = sorted(set(b) - set(a))
    removed = sorted(set(a) - set(b))
    changed = sorted(k for k in set(a) & set(b) if a[k][1] != b[k][1])
    return {"from": snap_id, "to": other_id, "added": added[:500], "removed": removed[:500], "changed": changed[:500],
            "counts": {"added": len(added), "removed": len(removed), "changed": len(changed), "unchanged": len(set(a) & set(b)) - len(changed)}}  # fmt: skip
