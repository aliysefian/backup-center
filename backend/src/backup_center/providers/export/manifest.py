"""Validation of an export manifest. A manifest is UNTRUSTED input (the production host may be misconfigured or hostile): every field is
checked and bounded, and no manifest value is ever used as a filesystem path or a command. A checksum in a manifest proves integrity of the
transfer, not the authenticity of its producer."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

SCHEMA_VERSION = 1
ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,62}\Z")
EXPORT_ID_RE = re.compile(r"^\d{8}T\d{6}Z-[0-9a-f]{8}\Z")
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,100}\Z")
SHA_RE = re.compile(r"^[0-9a-f]{64}\Z")
PROVIDERS = ("postgresql_logical", "gitlab", "files")
PROVIDER_DIR = {"postgresql_logical": "postgresql", "gitlab": "gitlab", "files": "files"}
KINDS = ("database_dump", "globals", "application_archive", "configuration", "files_archive")
MAX_ARTIFACTS = 64
MAX_WARNINGS = 50


class ManifestError(ValueError):
    """Carries a stable `code` for notifications and the catalog."""

    def __init__(self, code: str, msg: str):
        super().__init__(msg)
        self.code = code


@dataclass
class ArtifactInfo:
    name: str
    kind: str
    size: int
    sha256: str
    required: bool
    sensitive: bool
    encrypted: bool
    meta: dict[str, Any] = field(default_factory=dict)


@dataclass
class ExportManifest:
    export_id: str
    server_id: str
    source_id: str
    provider: str
    started_at: datetime
    completed_at: datetime
    consistency: dict[str, Any]
    artifacts: list[ArtifactInfo]
    metadata: dict[str, Any]
    warnings: list[str]
    verification: dict[str, Any]
    encryption: dict[str, Any]
    raw_sha256: str = ""

    @property
    def encrypted(self) -> bool:
        return bool(self.encryption.get("enabled"))


def _ts(v: Any, what: str) -> datetime:
    if not isinstance(v, str) or not re.match(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?(Z|[+-]\d{2}:\d{2})\Z", v):
        raise ManifestError("manifest_invalid", f"{what}: ISO-8601 timestamp expected")
    try:
        d = datetime.fromisoformat(v.replace("Z", "+00:00"))
    except ValueError as e:
        raise ManifestError("manifest_invalid", f"{what}: {e}") from e
    return d.astimezone(UTC)


def _small(d: Any, what: str, max_bytes: int = 16384) -> dict[str, Any]:
    if not isinstance(d, dict):
        raise ManifestError("manifest_invalid", f"{what}: object expected")
    if len(json.dumps(d)) > max_bytes:
        raise ManifestError("manifest_invalid", f"{what}: too large")
    return d


def parse(raw: bytes, *, max_bytes: int, expect_server: str | None = None, expect_source: str | None = None, expect_provider: str | None = None,
          expect_export_id: str | None = None, max_artifact_bytes: int = 2 << 40, now: datetime | None = None) -> ExportManifest:  # fmt: skip
    import hashlib

    if len(raw) > max_bytes:
        raise ManifestError("manifest_too_large", f"manifest is {len(raw)} bytes (limit {max_bytes})")
    try:
        doc = json.loads(raw)
    except (ValueError, RecursionError) as e:
        raise ManifestError("manifest_invalid", f"not valid JSON: {e}") from e
    if not isinstance(doc, dict):
        raise ManifestError("manifest_invalid", "a JSON object is expected")
    if doc.get("schema_version") != SCHEMA_VERSION:
        raise ManifestError("manifest_schema", f"unsupported schema_version {doc.get('schema_version')!r} (supported: {SCHEMA_VERSION})")
    if doc.get("status") != "completed":
        raise ManifestError("manifest_invalid", "status must be 'completed': only finished exports are importable")
    eid, sid, src, prov = doc.get("export_id"), doc.get("server_id"), doc.get("source_id"), doc.get("provider")
    if not isinstance(eid, str) or not EXPORT_ID_RE.match(eid):
        raise ManifestError("manifest_invalid", "export_id is malformed")
    if not isinstance(sid, str) or not ID_RE.match(sid):
        raise ManifestError("manifest_invalid", "server_id is malformed")
    if not isinstance(src, str) or not ID_RE.match(src):
        raise ManifestError("manifest_invalid", "source_id is malformed")
    if prov not in PROVIDERS:
        raise ManifestError("manifest_invalid", f"provider must be one of {PROVIDERS}")
    for what, want, have in (("export_id", expect_export_id, eid), ("server_id", expect_server, sid), ("source_id", expect_source, src), ("provider", expect_provider, prov)):
        if want is not None and want != have:
            raise ManifestError("manifest_mismatch", f"{what} is {have!r} but {want!r} was expected (the manifest does not belong to this source)")
    started, completed = _ts(doc.get("started_at"), "started_at"), _ts(doc.get("completed_at"), "completed_at")
    now = now or datetime.now(UTC)
    if completed < started or completed > now + timedelta(days=1):
        raise ManifestError("manifest_invalid", "timestamps are inconsistent")
    arts_raw = doc.get("artifacts")
    if not isinstance(arts_raw, list) or not arts_raw or len(arts_raw) > MAX_ARTIFACTS:
        raise ManifestError("manifest_invalid", f"artifacts: 1..{MAX_ARTIFACTS} entries expected")
    arts: list[ArtifactInfo] = []
    seen: set[str] = set()
    for a in arts_raw:
        if not isinstance(a, dict):
            raise ManifestError("manifest_invalid", "artifact entries must be objects")
        n = a.get("name")
        if not isinstance(n, str) or not NAME_RE.match(n) or n in ("manifest.json", "checksums.sha256") or n.startswith("."):
            raise ManifestError("manifest_invalid", f"artifact name {n!r} is not a plain, safe file name")
        if n in seen:
            raise ManifestError("manifest_invalid", f"duplicate artifact {n!r}")
        seen.add(n)
        size, sha, kind = a.get("size_bytes"), a.get("sha256"), a.get("kind", "application_archive")
        if isinstance(size, bool) or not isinstance(size, int) or size <= 0 or size > max_artifact_bytes:
            raise ManifestError("manifest_invalid", f"{n}: size_bytes out of range")
        if not isinstance(sha, str) or not SHA_RE.match(sha):
            raise ManifestError("manifest_invalid", f"{n}: sha256 malformed")
        if kind not in KINDS:
            raise ManifestError("manifest_invalid", f"{n}: unknown kind {kind!r}")
        meta = _small(a.get("meta", {}), f"{n}.meta", 4096)
        arts.append(ArtifactInfo(n, kind, size, sha, bool(a.get("required", True)), bool(a.get("sensitive", False)), bool(a.get("encrypted", False)), meta))
    warnings = doc.get("warnings", [])
    if not isinstance(warnings, list) or len(warnings) > MAX_WARNINGS or any(not isinstance(w, str) or len(w) > 400 for w in warnings):
        raise ManifestError("manifest_invalid", "warnings: a short list of short strings expected")
    cons = _small(doc.get("consistency", {}), "consistency")
    if not isinstance(cons.get("type"), str) or not re.match(r"^[A-Z_]{3,32}$", cons["type"]):
        raise ManifestError("manifest_invalid", "consistency.type is required")
    if not any(a.required for a in arts):
        raise ManifestError("manifest_invalid", "an export needs at least one required artifact")
    return ExportManifest(eid, sid, src, prov, started, completed, cons, arts, _small(doc.get("metadata", {}), "metadata", 65536), [str(w) for w in warnings],
                          _small(doc.get("verification", {}), "verification"), _small(doc.get("encryption", {}), "encryption"), hashlib.sha256(raw).hexdigest())  # fmt: skip


_CATEGORY = re.compile(r"[a-z_]{1,40}\Z")
_ISO = re.compile(r"\d{4}-\d{2}-\d{2}T[0-9:.]{8,15}(Z|[+-]\d{2}:\d{2})?\Z")
_VERSION = re.compile(r"[0-9A-Za-z.+-]{1,24}\Z")
_CALENDAR = re.compile(r"[A-Za-z0-9 :*,./-]{1,80}\Z")


def _int(v: Any, lo: int, hi: int, default: int | None = None) -> int | None:
    return v if isinstance(v, int) and not isinstance(v, bool) and lo <= v <= hi else default


def _iso(v: Any) -> str | None:
    return v if isinstance(v, str) and _ISO.match(v) else None


def _id(v: Any) -> str | None:
    return v if isinstance(v, str) and ID_RE.match(v) else None


def sanitize_status(kind: str, d: dict[str, Any]) -> dict[str, Any]:
    """The producer's status documents are TEXT FROM THE REMOTE SIDE that ends up in alerts, notifications and the UI: only known fields with validated
    shapes survive; everything else is dropped; categories are a closed alphabet (anything else becomes 'unknown')."""
    out: dict[str, Any] = {"schema_version": 1, "generated_at": _iso(d.get("generated_at")), "server_id": _id(d.get("server_id"))}
    items = [x for x in (d.get("sources") or []) if isinstance(x, dict)][:200]
    srcs: list[dict[str, Any]] = []
    for x in items:
        sid = _id(x.get("id"))
        if sid is None:
            continue
        if kind == "inventory":
            prov = x.get("provider")
            ret: dict[str, Any] = x["retention"] if isinstance(x.get("retention"), dict) else {}
            latest = x.get("latest_export_id")
            srcs.append({"id": sid, "provider": prov if prov in PROVIDERS else None, "enabled": bool(x.get("enabled", True)), "available_exports": _int(x.get("available_exports"), 0, 1_000_000, 0),
                         "latest_export_id": latest if isinstance(latest, str) and EXPORT_ID_RE.match(latest) else None,
                         "retention": {"minimum_age_hours": _int(ret.get("minimum_age_hours"), 0, 87600), "keep_last_successful": _int(ret.get("keep_last_successful"), 1, 1000)}})  # fmt: skip
        elif kind == "schedules":
            oc = x.get("on_calendar")
            srcs.append({"id": sid, "on_calendar": oc if isinstance(oc, str) and _CALENDAR.match(oc) else None, "expected_interval_hours": _int(x.get("expected_interval_hours"), 1, 2160, 24), "jitter_seconds": _int(x.get("jitter_seconds"), 0, 3600, 0)})
        else:
            cat = x.get("last_failure_category")
            st = x.get("last_status")
            ex = x.get("last_success_export_id")
            cs = x.get("current_stage") if isinstance(x.get("current_stage"), dict) else None
            srcs.append({"id": sid, "current_stage": {"n": _int(cs.get("n"), 1, 7), "of": 7} if cs and _int(cs.get("n"), 1, 7) else None, "last_start": _iso(x.get("last_start")), "last_status": st if st in ("running", "success", "failed") else None, "last_success": _iso(x.get("last_success")),
                         "last_success_export_id": ex if isinstance(ex, str) and EXPORT_ID_RE.match(ex) else None, "last_failure_at": _iso(x.get("last_failure_at")),
                         "last_failure_category": (cat if isinstance(cat, str) and _CATEGORY.match(cat) else "unknown") if cat is not None else None})  # fmt: skip
    out["sources"] = srcs
    if kind == "inventory":
        tv = d.get("toolkit_version")
        out["toolkit_version"] = tv if isinstance(tv, str) and _VERSION.match(tv) else None
    if kind == "health":
        stg: dict[str, Any] = d["storage"] if isinstance(d.get("storage"), dict) else {}
        pct = stg.get("export_free_percent")
        out["storage"] = {"export_free_percent": round(float(pct), 1) if isinstance(pct, (int, float)) and not isinstance(pct, bool) and 0 <= pct <= 100 else None,
                          "storage_pressure": bool(stg.get("storage_pressure")), "protected_bytes": _int(stg.get("protected_bytes"), 0, 1 << 62, 0)}  # fmt: skip
    return out


def parse_status_doc(raw: bytes, *, max_bytes: int = 262144, kind: str | None = None) -> dict[str, Any]:
    """A status document (inventory, schedules, health): a bounded JSON object with schema_version 1; with `kind` it is also reduced to validated fields."""
    if len(raw) > max_bytes:
        raise ManifestError("status_too_large", "status document too large")
    try:
        d = json.loads(raw)
    except (ValueError, RecursionError) as e:
        raise ManifestError("status_invalid", str(e)) from e
    if not isinstance(d, dict) or d.get("schema_version") != 1:
        raise ManifestError("status_invalid", "unsupported status document")
    return sanitize_status(kind, d) if kind else d
