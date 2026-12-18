"""Durable execution checkpoints and the stage runner.

One `ApplicationExecution` row per job records, for every stage, whether it completed, how often it ran, why it was retried
and whether a later attempt reused its result. The job queue still decides *when* a job runs; this module decides *what*
still has to be done, so a retry, a worker restart or a lost SSH connection resumes at the first unfinished stage and a
finished GitLab backup is never generated twice.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import datetime
from typing import Any

from sqlalchemy import select

from ...backup.pipeline import IntegrityFailure, PermanentFailure, TransientFailure
from ...core.db import session_scope
from ...core.logging import redact
from ...models import ApplicationExecution
from ...models.base import utcnow
from ...worker.context import JobCancelled, JobContext
from ..proc import Cancelled, CommandError

# stage names in execution order (the UI timeline renders exactly these)
STAGES = ("preflight", "lock", "generate", "artifacts", "config", "transfer", "verify", "commit", "cleanup")

PENDING, RUNNING, COMPLETED, FAILED, CANCELLED = "pending", "running", "completed", "failed", "cancelled"


class StageError(Exception):
    """Stage failure with an explicit classification. `transient` failures are retried inside the stage first."""

    transient = False
    code = "stage_failed"

    def __init__(self, msg: str, code: str | None = None):
        super().__init__(msg)
        if code:
            self.code = code


class TransientStageError(StageError):
    transient = True
    code = "transient"


class RemoteStateUnknown(PermanentFailure):
    """The remote generation cannot be proven running, finished or absent. Never resolved by starting another one."""

    def __init__(self, msg: str):
        super().__init__(msg, "remote_state_unknown")


def _iso(dt: datetime | None = None) -> str:
    return (dt or utcnow()).isoformat()


class ExecutionStore:
    """Thin persistence layer for ApplicationExecution (every call is its own short transaction)."""

    def __init__(self, execution_id: str, job_id: str, source_id: str, provider: str):
        self.id, self.job_id, self.source_id, self.provider = execution_id, job_id, source_id, provider

    def load_or_create(self) -> dict[str, Any]:
        with session_scope() as s:
            row = s.get(ApplicationExecution, self.id)
            if row is None:
                row = ApplicationExecution(id=self.id, job_id=self.job_id, source_id=self.source_id, provider=self.provider, stages={}, remote={}, artifacts=[], info={})
                s.add(row)
                s.flush()
            if row.status != "running":
                row.status = "running"  # a retried job resumes the same execution
            return self._dump(row)

    @staticmethod
    def _dump(row: ApplicationExecution) -> dict[str, Any]:
        return {"id": row.id, "status": row.status, "stages": dict(row.stages or {}), "remote": dict(row.remote or {}), "artifacts": list(row.artifacts or []), "info": dict(row.info or {})}

    def get(self) -> dict[str, Any]:
        with session_scope() as s:
            row = s.get(ApplicationExecution, self.id)
            assert row
            return self._dump(row)

    def stage(self, name: str) -> dict[str, Any]:
        return dict(self.get()["stages"].get(name) or {"status": PENDING, "attempts": 0})

    def update_stage(self, name: str, **fields: Any) -> dict[str, Any]:
        with session_scope() as s:
            row = s.get(ApplicationExecution, self.id)
            assert row
            stages = dict(row.stages or {})
            rec = dict(stages.get(name) or {"status": PENDING, "attempts": 0})
            rec.update(fields)
            stages[name] = rec
            row.stages = stages
            row.updated_at = utcnow()
            return rec

    def merge(self, column: str, **fields: Any) -> dict[str, Any]:
        assert column in ("remote", "info")
        with session_scope() as s:
            row = s.get(ApplicationExecution, self.id)
            assert row
            data = {**dict(getattr(row, column) or {}), **fields}
            setattr(row, column, data)
            row.updated_at = utcnow()
            return data

    def set_artifacts(self, artifacts: list[dict[str, Any]]) -> None:
        with session_scope() as s:
            row = s.get(ApplicationExecution, self.id)
            assert row
            row.artifacts = artifacts
            row.updated_at = utcnow()

    def mark(self, status: str, *, remote_cleaned: bool | None = None) -> None:
        with session_scope() as s:
            row = s.get(ApplicationExecution, self.id)
            if row:
                row.status = status
                if remote_cleaned is not None:
                    row.remote_cleaned = remote_cleaned
                row.updated_at = utcnow()


class StageRunner:
    def __init__(self, ctx: JobContext, store: ExecutionStore, *, attempts: int = 3, base_delay: float = 30.0, max_delay: float = 600.0, sleep: Callable[[float], None] | None = None):
        self.ctx, self.store = ctx, store
        self.attempts, self.base_delay, self.max_delay = attempts, base_delay, max_delay
        self._sleep = sleep

    def backoff(self, attempt: int) -> float:
        return float(min(self.base_delay * 2 ** max(attempt - 1, 0), self.max_delay))

    def _wait(self, seconds: float) -> None:
        if self._sleep:
            self._sleep(seconds)
            return
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            self.ctx.check_cancel()
            time.sleep(min(1.0, max(end - time.monotonic(), 0)))

    def run(
        self, name: str, fn: Callable[[], dict[str, Any] | None], *, reuse: Callable[[dict[str, Any]], bool] | None = None,
        job_state: str | None = None, attempts: int | None = None, retry: bool = True,
    ) -> dict[str, Any]:  # fmt: skip
        """Run one stage with checkpointing. `reuse(record)` decides whether a previously completed result is still valid.
        `retry=False` for stages that must never be repeated blindly (they classify and reconcile on their own)."""
        ctx = self.ctx
        rec = self.store.stage(name)
        if rec.get("status") == COMPLETED:
            if reuse is None or reuse(rec):
                rec = self.store.update_stage(name, reused=True, reuse_count=int(rec.get("reuse_count", 0)) + 1, last_reused_at=_iso())
                ctx.log("INFO", f"stage {name}: completed earlier, result reused")
                if job_state:
                    ctx.set_state(job_state)
                return rec
            ctx.log("WARNING", f"stage {name}: earlier result is no longer valid, running it again")
        if job_state:
            ctx.set_state(job_state)
        limit = max(1, attempts if attempts is not None else self.attempts) if retry else 1
        for n in range(1, limit + 1):
            ctx.check_cancel()
            t0 = time.monotonic()
            cur = self.store.update_stage(name, status=RUNNING, attempts=int(self.store.stage(name).get("attempts", 0)) + 1, started_at=_iso(), reused=False, error=None)
            try:
                detail = fn() or {}
            except (JobCancelled, Cancelled):
                self.store.update_stage(name, status=CANCELLED, finished_at=_iso())
                raise
            except (TransientStageError, CommandError, TransientFailure) as e:
                transient = isinstance(e, (TransientStageError, TransientFailure)) or bool(getattr(e, "transient", False))
                if not transient:
                    self._fail(name, e, code=getattr(e, "code", "command_failed"), transient=False)
                    raise PermanentFailure(redact(str(e)), "command_failed") from e
                msg = redact(str(e))[:1500]
                self.store.update_stage(name, last_retry_reason=msg, error={"code": getattr(e, "code", "transient"), "message": msg, "transient": True})
                if n >= limit:
                    self._fail(name, e, code="transient", transient=True)
                    raise TransientFailure(f"stage {name} failed after {n} attempt(s): {msg}") from e
                delay = self.backoff(n)
                ctx.log("WARNING", f"stage {name}: transient failure (attempt {n}/{limit}): {msg}; retrying in {int(delay)}s")
                self._wait(delay)
                continue
            except (PermanentFailure, IntegrityFailure) as e:
                self._fail(name, e, code=e.code, transient=False)
                raise
            except StageError as e:
                self._fail(name, e, code=e.code, transient=False)
                raise PermanentFailure(redact(str(e)), e.code) from e
            dur = round(time.monotonic() - t0, 2)
            done = self.store.update_stage(name, status=COMPLETED, finished_at=_iso(), duration_s=round(float(cur.get("duration_s", 0) or 0) + dur, 2), detail=detail, error=None)
            ctx.log("INFO", f"stage {name}: completed in {dur}s")
            return done
        raise AssertionError("unreachable")

    def _fail(self, name: str, e: BaseException, *, code: str, transient: bool) -> None:
        self.store.update_stage(name, status=FAILED, finished_at=_iso(), error={"code": code, "message": redact(str(e))[:1500], "transient": transient})


def executions_for_source(source_id: str, *, uncleaned_only: bool = False) -> list[dict[str, Any]]:
    """Executions of a source. `status` is "orphaned" for a row still marked running whose job already reached a terminal state
    (worker lost, retries exhausted): its remote leftovers must be reconciled and cleaned by the next run."""
    from ...models import TERMINAL_STATES, Job

    with session_scope() as s:
        q = select(ApplicationExecution).where(ApplicationExecution.source_id == source_id)
        if uncleaned_only:
            q = q.where(ApplicationExecution.remote_cleaned.is_(False))
        out = []
        for r in s.scalars(q.order_by(ApplicationExecution.created_at)):
            d = {**ExecutionStore._dump(r), "job_id": r.job_id, "remote_cleaned": r.remote_cleaned}
            if r.status == "running":
                state = s.scalar(select(Job.state).where(Job.id == r.job_id))
                if state is None or state in TERMINAL_STATES:
                    d["status"] = "orphaned"
            out.append(d)
        return out
