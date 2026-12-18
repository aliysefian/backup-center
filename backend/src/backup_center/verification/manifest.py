"""Versioned manifest, checksums.sha256 and tamper protection (HMAC-SHA256 signature)."""

from __future__ import annotations

import hashlib
import hmac
import json
from datetime import datetime
from pathlib import Path
from typing import Any

from ..core.config import get_settings

SCHEMA_VERSION = 1


def build_manifest(
    *, job_id: str, source_id: str, created_at: datetime, consistency_mode: str, guarantees: str, config_revision: int,
    files: list[dict[str, Any]], verification: dict[str, Any], resources: list[dict[str, Any]], storage_mode: str,
    warnings: list[str], extra: dict[str, Any] | None = None,
) -> dict[str, Any]:  # fmt: skip
    return {
        **(extra or {}),
        "schema_version": SCHEMA_VERSION,
        "job_id": job_id,
        "source_id": source_id,
        "created_at": created_at.isoformat(),
        "config_revision": config_revision,
        "consistency_mode": consistency_mode,
        "consistency_guarantees": guarantees,
        "storage_mode": storage_mode,
        "files": files,
        "resources": resources,
        "verification": verification,
        "warnings": warnings,
    }


def canonical(data: dict[str, Any]) -> bytes:
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def _key() -> bytes:
    p = get_settings().signing_key_file
    if p.exists():
        return p.read_bytes().strip()
    raise RuntimeError(f"manifest signing key missing: {p}")


def sign(data: dict[str, Any]) -> str:
    return hmac.new(_key(), canonical(data), hashlib.sha256).hexdigest()


def verify_signature(data: dict[str, Any], sig: str) -> bool:
    return hmac.compare_digest(sign(data), sig)


def write_manifest(dest_dir: Path, manifest: dict[str, Any]) -> str:
    """Write manifest.json, manifest.sig and checksums.sha256. Returns sha256 of manifest.json."""
    body = json.dumps(manifest, indent=1, sort_keys=True, ensure_ascii=False).encode()
    (dest_dir / "manifest.json").write_bytes(body)
    (dest_dir / "manifest.sig").write_text(sign(manifest) + "\n")
    lines = []
    for f in manifest["files"]:
        if f.get("destination_sha256"):
            lines.append(f"{f['destination_sha256']}  {f['path']}")
    (dest_dir / "checksums.sha256").write_text("\n".join(lines) + ("\n" if lines else ""))
    return hashlib.sha256(body).hexdigest()


def load_and_verify(dir_: Path) -> tuple[dict[str, Any], bool]:
    data = json.loads((dir_ / "manifest.json").read_text())
    sig = (dir_ / "manifest.sig").read_text().strip() if (dir_ / "manifest.sig").exists() else ""
    try:
        ok = bool(sig) and verify_signature(data, sig)
    except RuntimeError:
        ok = False
    return data, ok
