"""Manifest of one published export (schema_version 1). Never contains credentials."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from .util import ExportError, iso, sha256_file

SCHEMA_VERSION = 1


@dataclass
class Artifact:
    name: str
    path: Path
    kind: str  # database_dump | globals | application_archive | configuration | files_archive
    required: bool = True
    sensitive: bool = False
    encrypted: bool = False
    meta: dict[str, Any] = field(default_factory=dict)


def build(*, export_id: str, server_id: str, source_id: str, provider: str, started: datetime, completed: datetime, consistency: dict[str, Any], artifacts: list[Artifact],
          metadata: dict[str, Any], warnings: list[str], verification: dict[str, Any], encryption: dict[str, Any]) -> dict[str, Any]:  # fmt: skip
    arts = []
    for a in artifacts:
        if not a.path.is_file() or a.path.stat().st_size == 0:
            raise ExportError("artifact_missing", f"artifact {a.name} is missing or empty")
        arts.append({"name": a.name, "kind": a.kind, "size_bytes": a.path.stat().st_size, "sha256": sha256_file(a.path), "required": a.required, "sensitive": a.sensitive,
                     "encrypted": a.encrypted, **({"meta": a.meta} if a.meta else {})})  # fmt: skip
    return {
        "schema_version": SCHEMA_VERSION, "export_id": export_id, "server_id": server_id, "source_id": source_id, "provider": provider, "status": "completed",
        "started_at": iso(started), "completed_at": iso(completed), "consistency": consistency, "artifacts": arts, "metadata": metadata, "warnings": warnings,
        "verification": verification, "encryption": encryption,
    }  # fmt: skip


def checksums_text(manifest: dict[str, Any]) -> str:
    """`sha256sum -c` compatible file (two spaces), so an administrator can verify an export with standard tools."""
    return "".join(f"{a['sha256']}  {a['name']}\n" for a in manifest["artifacts"])
