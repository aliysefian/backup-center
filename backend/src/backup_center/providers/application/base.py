"""Provider contract for application-aware backups.

A provider knows how to ask an application for its *own* consistent backup (instead of copying live data files) and how to
describe what that backup does and does not cover. Orchestration (stage checkpoints, retry, transfer, verification, storage
commit) is generic and lives in `runner.py`; providers only implement the application-specific steps.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import StrEnum
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel

from ...backup.preflight import Check, blocking  # one Check type for classic and application preflight

if TYPE_CHECKING:
    from pathlib import Path

    from ...core.config import Settings, SourceConfig
    from ...worker.context import JobContext
    from ..ssh.client import SSHClient
    from .stages import ExecutionStore


class ConsistencyClass(StrEnum):
    """What guarantee the backup *generation* gave. Never inferred from a successful checksum."""

    UNKNOWN = "UNKNOWN"
    LIVE_FILE_COPY = "LIVE_FILE_COPY"
    CRASH_CONSISTENT = "CRASH_CONSISTENT"  # only when a snapshot (or equivalent) mechanism provided it
    APPLICATION_NATIVE = "APPLICATION_NATIVE"  # the application's own backup tool, application kept running
    APPLICATION_QUIESCED = "APPLICATION_QUIESCED"  # the application's own tool with writers stopped by an explicit maintenance mode
    DATABASE_LOGICAL = "DATABASE_LOGICAL"  # pg_dump snapshot of each database: consistent per database, NOT across databases, no point-in-time recovery


class VerificationClass(StrEnum):
    NOT_VERIFIED = "NOT_VERIFIED"
    CHECKSUM_VERIFIED = "CHECKSUM_VERIFIED"
    STRUCTURE_VERIFIED = "STRUCTURE_VERIFIED"
    RESTORE_VERIFIED = "RESTORE_VERIFIED"
    VERIFICATION_FAILED = "VERIFICATION_FAILED"


# ordering used to report the strongest level that was actually reached
VERIFICATION_RANK = {v: i for i, v in enumerate(VerificationClass)} | {VerificationClass.VERIFICATION_FAILED: -1}


@dataclass(frozen=True)
class ProviderCapabilities:
    key: str
    display_name: str
    config_model: type[BaseModel]
    deployment_types: tuple[str, ...]
    consistency_classes: tuple[ConsistencyClass, ...]  # classes this provider can produce
    verification_methods: tuple[str, ...]  # human readable, shown in the UI and the docs
    supports_discovery: bool = True
    supports_resume: bool = True  # generation survives SSH loss and is reconciled, transfer resumes


@dataclass
class RemoteArtifact:
    """An artifact that exists on the production host and is ready to be pulled (never one that is still being written)."""

    name: str  # file name inside the execution directory, e.g. gitlab-backup.tar
    kind: str  # application_archive | configuration
    remote_dir: str  # directory on the host that rsync may read
    remote_name: str  # file inside remote_dir
    size: int
    sha256: str  # computed on the source side
    meta: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {"name": self.name, "kind": self.kind, "remote_dir": self.remote_dir, "remote_name": self.remote_name, "size": self.size, "sha256": self.sha256, "meta": self.meta}

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> RemoteArtifact:
        return cls(d["name"], d["kind"], d["remote_dir"], d["remote_name"], int(d["size"]), d["sha256"], dict(d.get("meta") or {}))


@dataclass
class VerificationReport:
    """Result of the provider's own checks on the *transferred* artifacts."""

    structure_ok: bool
    checks: list[dict[str, Any]] = field(default_factory=list)
    facts: dict[str, Any] = field(default_factory=dict)  # e.g. application version found inside the archive
    failures: list[str] = field(default_factory=list)
    # artifact name -> reason, for artifacts that failed verification individually. A provider that tolerates partial results
    # (several independent database dumps) keeps the others; otherwise any entry fails the whole verification.
    failed_artifacts: dict[str, str] = field(default_factory=dict)


@dataclass
class ProviderContext:
    job: JobContext
    cfg: SourceConfig
    app: Any  # the validated provider section (cfg.application)
    ssh: SSHClient
    store: ExecutionStore
    settings: Settings
    execution_id: str
    job_dir: Path  # local staging directory of this execution (staging/<source>/<job-id>)
    remote_dir: str  # private directory on the host for this execution

    def log(self, level: str, msg: str) -> None:
        self.job.log(level, msg)

    def warn(self, msg: str) -> None:
        self.job.warn(msg)


class ApplicationBackupProvider(ABC):
    capabilities: ProviderCapabilities
    subdir = "app"  # directory inside the snapshot payload
    display_name = "Application"
    # True for a provider that never runs anything on the production host (Read-only Backup Export): the runner then uses `fetch` instead of rsync,
    # skips every remote probe and never removes remote data.
    read_only = False

    def subdir_for(self, ctx: ProviderContext) -> str:
        return self.subdir

    def select_work(self, ctx: ProviderContext) -> bool:
        """Read-only providers: decide (and persist) what this execution imports. False = nothing to do (the job ends successfully without a snapshot)."""
        return True

    def fetch(self, ctx: ProviderContext, a: RemoteArtifact, dest: Path, on_progress: Any, bwlimit_kbps: int | None) -> None:
        """Read-only providers: bring one published artifact to `dest` (a resumable, read-only transfer)."""
        raise NotImplementedError

    def snapshot_time(self, ctx: ProviderContext) -> Any:
        """The time of the DATA when it differs from the job start (an imported export); None keeps the job start."""
        return None

    def failed(self, ctx: ProviderContext, e: BaseException, permanent: bool) -> None:
        """Called once when an execution ends in failure (permanent) or is interrupted (not permanent)."""
        return None

    def own_name(self, execution_id: str) -> str | None:
        """Name of this execution's own generation on the host (so a resumed run is not blocked by its own process)."""
        return None

    def resource_for(self, a: RemoteArtifact) -> tuple[str, str]:
        """(job resource kind, resource name) of an artifact, shown in the verification matrix."""
        return ("application" if a.kind == "application_archive" else "appconfig", a.name)

    def tolerates_failure(self, a: RemoteArtifact) -> bool:
        """True when this artifact can fail on its own (an independent database dump) without invalidating the others."""
        return False

    def tidy_remote(self, ctx: ProviderContext) -> None:
        """After a permanent failure: remove what is safe to remove on the host. Must never touch a still-running generation."""
        return None

    def partial_message(self, ctx: ProviderContext) -> str | None:
        """A message when the execution succeeded only partially (some required components failed); None when it is complete."""
        return None

    @abstractmethod
    def discover(self, ssh: SSHClient, hint: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        """Read-only discovery of installations on a host. Must never modify the host."""

    @abstractmethod
    def validate(self, cfg: SourceConfig) -> list[str]:
        """Static configuration validation beyond the schema. Returns error messages."""

    @abstractmethod
    def preflight(self, ssh: SSHClient, cfg: SourceConfig, settings: Settings, *, own_name: str | None = None, resuming: bool = False) -> list[Check]:
        """Everything that must be true before a backup starts; blocking vs warning is reported per check. Read-only.
        `own_name` identifies this execution's own generation (so a resumed run is not blocked by itself); `resuming` skips the
        checks that only matter before generation (the archive already exists)."""

    @abstractmethod
    def prepare(self, ctx: ProviderContext) -> dict[str, Any]:
        """Create the private remote execution directory and take the remote-side lock reservation. Idempotent."""

    @abstractmethod
    def create_backup(self, ctx: ProviderContext) -> dict[str, Any]:
        """Ask the application to generate its backup. Idempotent and reconciling: if a generation for this execution is
        already running or finished on the host, it is waited for / reused and never started a second time."""

    @abstractmethod
    def discover_artifacts(self, ctx: ProviderContext) -> list[RemoteArtifact]:
        """Identify exactly the artifact(s) produced by *this* execution and make them readable for transfer."""

    @abstractmethod
    def capture_configuration(self, ctx: ProviderContext) -> list[RemoteArtifact]:
        """Capture the configuration and secrets the application backup does not contain."""

    def validate_reuse(self, ctx: ProviderContext, stage: str, record: dict[str, Any]) -> bool:
        """Whether a stage result recorded by an earlier attempt is still valid (artifact still there, unchanged size, ...).
        Return False to run the stage again; the default trusts the checkpoint."""
        return True

    def recovery_inventory(self, ctx: ProviderContext) -> dict[str, Any]:
        """Read-only facts about the live application (row counts, sample project paths) recorded for later restore validation.
        Optional: an empty dict means 'not available'."""
        return {}

    @abstractmethod
    def verify(self, ctx: ProviderContext, local: dict[str, Path]) -> VerificationReport:
        """Structural verification of the transferred artifacts (checksums were already compared by the runner)."""

    @abstractmethod
    def describe(self, ctx: ProviderContext) -> dict[str, Any]:
        """Application, consistency, configuration coverage, external dependencies and recovery requirements for the manifest."""

    @abstractmethod
    def cleanup(self, ctx: ProviderContext, *, committed: bool) -> None:
        """Release what this execution holds. Remote artifacts may only be removed when `committed` (durably stored)."""


__all__ = ["ApplicationBackupProvider", "Check", "ConsistencyClass", "ProviderCapabilities", "ProviderContext", "RemoteArtifact", "VerificationClass", "VerificationReport", "blocking"]
