"""Backup generators. Each exposes `generate(ctx) -> Result`: it writes finished artifacts into `ctx.staging` and returns what the manifest needs."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from pathlib import Path
from collections.abc import Callable
from typing import Any

from ..config import Config
from ..manifest import Artifact

STAGES = 7  # validate, preflight, resolve, run the backup, collect, manifest + checksums, publish


@dataclass
class Ctx:
    cfg: Config
    export_id: str
    staging: Path
    deadline: float  # time.monotonic() value after which the run is aborted
    log: logging.Logger
    source_id: str = ""
    _t0: float = field(default_factory=time.monotonic)

    def remaining(self) -> float:
        return self.deadline - time.monotonic()

    def stage(self, n: int, text: str) -> None:
        """One line per stage: `[n/7] text (elapsed)`. No percentages: the providers cannot report real progress, so none is invented."""
        from .. import state

        el = int(time.monotonic() - self._t0)
        self.log.info("[%d/%d] %s (elapsed %ds)", n, STAGES, text, el)
        if self.source_id:
            try:
                state.update(self.cfg.state_dir, self.source_id, current_stage={"n": n, "of": STAGES})
            except OSError:
                pass


@dataclass
class Result:
    artifacts: list[Artifact]
    consistency: dict[str, Any]
    metadata: dict[str, Any]
    warnings: list[str] = field(default_factory=list)
    verification: dict[str, Any] = field(default_factory=dict)
    # run only AFTER the export was published (best effort, logged): e.g. removing the provider's own copy of the backup. Never before: a failed publication must not lose the only copy.
    after_publish: list[Callable[[], None]] = field(default_factory=list)
