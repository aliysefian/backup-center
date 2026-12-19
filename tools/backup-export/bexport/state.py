"""Per-source run state (last start / success / failure) in `state/`, root-only. Only sanitized categories ever leave this directory (see status.py)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .util import atomic_write


def path(state_dir: Path, source_id: str) -> Path:
    return state_dir / "sources" / f"{source_id}.json"


def load(state_dir: Path, source_id: str) -> dict[str, Any]:
    try:
        return json.loads(path(state_dir, source_id).read_text())
    except (FileNotFoundError, ValueError):
        return {}


def update(state_dir: Path, source_id: str, **changes: Any) -> dict[str, Any]:
    d = load(state_dir, source_id)
    d.update(changes)
    atomic_write(path(state_dir, source_id), json.dumps(d, indent=1, sort_keys=True), 0o600)
    return d
