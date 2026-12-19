"""Backup generators. Each exposes `generate(ctx) -> Result`: it writes finished artifacts into `ctx.staging` and returns what the manifest needs."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..config import Config
from ..manifest import Artifact


@dataclass
class Ctx:
    cfg: Config
    export_id: str
    staging: Path
    deadline: float  # time.monotonic() value after which the run is aborted
    log: logging.Logger
    _t0: float = field(default_factory=time.monotonic)

    def remaining(self) -> float:
        return self.deadline - time.monotonic()


@dataclass
class Result:
    artifacts: list[Artifact]
    consistency: dict[str, Any]
    metadata: dict[str, Any]
    warnings: list[str] = field(default_factory=list)
    verification: dict[str, Any] = field(default_factory=dict)
