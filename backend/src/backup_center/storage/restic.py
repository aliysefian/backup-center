"""Thin, safe wrapper around the restic CLI (encrypted, deduplicated repositories)."""

from __future__ import annotations

import json
import os
import subprocess
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

from ..core.config import Settings
from ..providers.proc import CmdResult, CommandError, run


@dataclass
class Restic:
    repo: Path
    settings: Settings

    @property
    def env(self) -> dict[str, str]:
        cache = self.settings.data_dir / "restic-cache"
        cache.mkdir(parents=True, exist_ok=True)
        return {
            "RESTIC_REPOSITORY": str(self.repo),
            "RESTIC_PASSWORD_FILE": str(self.settings.restic_password_file),
            "RESTIC_CACHE_DIR": str(cache),
        }

    def _run(self, args: list[str], *, timeout: float | None = 3600, check: bool = True, cwd: str | None = None,
             should_cancel: Callable[[], bool] | None = None, on_line: Callable[[str, str], None] | None = None) -> CmdResult:  # fmt: skip
        res = run(["restic", *args], env=self.env, timeout=timeout,
                  cwd=cwd, should_cancel=should_cancel, on_line=on_line)  # fmt: skip
        if check and not res.ok:
            raise CommandError(f"restic {args[0]} failed (exit {res.returncode}): {res.tail()}", res)
        return res

    def exists(self) -> bool:
        return (self.repo / "config").exists()

    def init(self) -> None:
        self.repo.mkdir(parents=True, exist_ok=True, mode=0o700)
        if not self.exists():
            self._run(["init"], timeout=120)

    def backup(self, path: Path, *, host: str, tags: list[str], time_iso: str | None = None,
               should_cancel: Callable[[], bool] | None = None, on_line: Callable[[str, str], None] | None = None) -> dict:  # fmt: skip
        args = ["backup", "--json", "--host", host, "--read-concurrency=2"]
        for t in tags:
            args += ["--tag", t]
        if time_iso:
            args += ["--time", time_iso]
        args += ["--", str(path)]
        res = self._run(args, timeout=None, should_cancel=should_cancel, on_line=on_line)
        summary: dict = {}
        for line in res.stdout.splitlines():
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            if obj.get("message_type") == "summary":
                summary = obj
        if not summary.get("snapshot_id"):
            raise CommandError("restic backup produced no snapshot id", res)
        return summary

    def snapshots(self) -> list[dict]:
        res = self._run(["snapshots", "--json"], timeout=300)
        return json.loads(res.stdout or "[]")

    def snapshot_exists(self, snap_id: str) -> bool:
        res = self._run(["snapshots", "--json", snap_id], check=False, timeout=300)
        return res.ok and bool(json.loads(res.stdout or "[]"))

    def check(self, level: str, subset: str = "10%", should_cancel: Callable[[], bool] | None = None) -> CmdResult:
        """level: metadata (structure+index only) | sampled (read-data-subset) | full (read-data)."""
        args = ["check"]
        if level == "sampled":
            args += [f"--read-data-subset={subset}"]
        elif level == "full":
            args += ["--read-data"]
        elif level != "metadata":
            raise ValueError(level)
        return self._run(args, timeout=None, check=False, should_cancel=should_cancel)

    def forget(self, ids: list[str]) -> CmdResult:
        if not ids:
            raise ValueError("refusing to run forget without explicit snapshot ids")
        return self._run(["forget", *ids], timeout=1800)

    def prune(self, dry_run: bool = False) -> CmdResult:
        return self._run(["prune", *(["--dry-run"] if dry_run else [])], timeout=None)

    def stats(self, mode: str = "raw-data") -> dict:
        res = self._run(["stats", "--json", "--mode", mode], timeout=1800, check=False)
        return json.loads(res.stdout) if res.ok and res.stdout.strip() else {}

    def restore(self, snap_id: str, target: Path, include: list[str] | None = None,
                should_cancel: Callable[[], bool] | None = None) -> CmdResult:  # fmt: skip
        args = ["restore", snap_id, "--target", str(target), "--verify"]
        for i in include or []:
            args += ["--include", i]
        return self._run(args, timeout=None, should_cancel=should_cancel)

    def dump_stream(self, snap_id: str, abs_path: str) -> Iterator[bytes]:
        """Stream one file out of a snapshot (used for downloads)."""
        env = {"PATH": os.environ.get("PATH", ""), **self.env}
        p = subprocess.Popen(["restic", "dump", "--no-lock", snap_id, abs_path], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env)  # noqa: S603
        exhausted = False
        try:
            assert p.stdout
            while chunk := p.stdout.read(1024 * 1024):
                yield chunk
            exhausted = True
        finally:
            if not exhausted and p.poll() is None:
                p.terminate()
            result = p.wait()
        if result != 0:
            raise RuntimeError(f"restic dump failed (exit {result})")
