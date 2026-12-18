"""Compose configuration provider: archives the files an administrator listed (compose files, overrides, approved env/config files) and
records sanitised deployment metadata (images, tags, digests, mounts, networks, environment variable NAMES).

Never done here: copying the project directory, rendering the configuration (`docker compose config` would expand secrets), running
`docker compose up`, reading environment variable values, following symbolic links out of the listed paths.
"""

from __future__ import annotations

import json
import shlex
import tarfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ....core.config import ComposeConfigConfig, Settings, SourceConfig
from ...infrastructure import docker as dk
from ...proc import run
from ...ssh.client import SSHClient
from .. import detached
from ..base import ApplicationBackupProvider, Check, ConsistencyClass, ProviderCapabilities, ProviderContext, RemoteArtifact, VerificationReport
from ..stages import StageError

MAX_FILE_BYTES = 5 * 1024 * 1024
KIND_FILES, KIND_META = "compose_files", "compose_metadata"
GUARANTEE = (
    "Copy of the listed configuration files taken at one moment, plus sanitised deployment metadata read with docker inspect. Environment "
    "variable values are never recorded and the Compose configuration is not rendered. Nothing was started, stopped or modified. Files not "
    "listed (application configuration, secrets, certificates) are not part of this backup."
)


class ComposeConfigProvider(ApplicationBackupProvider):
    subdir = "compose"
    display_name = "Compose configuration"
    capabilities = ProviderCapabilities(
        key="compose_config", display_name="Docker Compose configuration", config_model=ComposeConfigConfig, deployment_types=("docker-compose",),
        consistency_classes=(ConsistencyClass.LIVE_FILE_COPY,), verification_methods=("sha256 source vs destination", "tar structure and member names", "sanitised metadata check"),
    )  # fmt: skip

    def _app(self, cfg: SourceConfig) -> ComposeConfigConfig:
        app = cfg.application
        assert isinstance(app, ComposeConfigConfig)
        return app

    def _files(self, app: ComposeConfigConfig) -> list[str]:
        return sorted({*app.config_files, *app.env_files, *app.extra_files})

    def discover(self, ssh: SSHClient, hint: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        return []  # projects come from the infrastructure inventory

    def validate(self, cfg: SourceConfig) -> list[str]:
        return []

    def resource_for(self, a: RemoteArtifact) -> tuple[str, str]:
        return ("appconfig", a.name)

    # ------------------------------------------------------------------------------------------------ preflight
    def preflight(self, ssh: SSHClient, cfg: SourceConfig, settings: Settings, *, own_name: str | None = None, resuming: bool = False) -> list[Check]:
        app = self._app(cfg)
        out: list[Check] = []
        for t in ("tar", "sha256sum", "rsync", "stat", "df"):
            r = ssh.exec_shell(f"command -v {t}", check=False, timeout=30)
            out.append(Check(f"remote tool: {t}", r.ok, r.stdout.strip() or "not found"))
        for f in self._files(app):
            q = shlex.quote(f)
            r = ssh.exec_shell(f"if [ -L {q} ]; then echo symlink; elif [ -f {q} ] && [ -r {q} ]; then stat -c %s {q}; else echo missing; fi", check=False, timeout=30)
            v = r.stdout.strip()
            if v == "missing":
                out.append(Check(f"file {f}", False, "not found, not a regular file, or not readable"))
            elif v == "symlink":
                out.append(Check(f"file {f}", False, "is a symbolic link: it would be stored as a link, not as the file it points to; list the real path", "warning"))
            elif v.isdigit() and int(v) > MAX_FILE_BYTES:
                out.append(Check(f"file {f}", False, f"{int(v) // 1024} KiB exceeds the {MAX_FILE_BYTES // 1024} KiB limit for configuration files"))
            else:
                out.append(Check(f"file {f}", True, f"{v} bytes"))
        if app.include_metadata:
            r = ssh.exec(["docker", "ps", "-a", "--filter", f"label=com.docker.compose.project={app.project}", "--format", "{{.ID}}"], check=False, timeout=60)
            ids = r.stdout.split()
            out.append(Check("compose project containers", bool(ids), f"{len(ids)} container(s) of project {app.project}" if ids else f"none found for project {app.project!r}: the deployment metadata would be empty", "error" if r.ok and not ids else "warning"))
        return out

    # ------------------------------------------------------------------------------------------------ generation
    def prepare(self, ctx: ProviderContext) -> dict[str, Any]:
        from ..gitlab import remote as glr

        glr.ensure_dir(ctx.ssh, ctx.remote_dir)
        return {"remote_dir": ctx.remote_dir}

    def create_backup(self, ctx: ProviderContext) -> dict[str, Any]:
        """Idempotent and fast: rebuilt from scratch whenever a file is missing (nothing long-running, so no detached process is needed)."""
        app: ComposeConfigConfig = ctx.app
        ssh, d = ctx.ssh, ctx.remote_dir
        files = self._files(app)
        if files:
            rel = [f.lstrip("/") for f in files]
            ssh.exec_shell(f"umask 077; tar -C / --no-recursion -cf {shlex.quote(d + '/compose-files.tar.partial')} -- {' '.join(shlex.quote(r) for r in rel)} && mv {shlex.quote(d + '/compose-files.tar.partial')} {shlex.quote(d + '/compose-files.tar')}", timeout=300)
        meta = self._metadata(ctx, app) if app.include_metadata else None
        if meta is not None:
            ssh.exec_shell(f"umask 077; cat > {shlex.quote(d + '/deployment-metadata.json')}", stdin=json.dumps(meta, indent=1, sort_keys=True, default=str), timeout=60)
        ctx.store.merge("info", compose={"files": files, "services": [s["name"] for s in (meta or {}).get("services", [])], "generated_at": datetime.now(UTC).isoformat()})
        return {"files": len(files), "metadata": meta is not None}

    def _metadata(self, ctx: ProviderContext, app: ComposeConfigConfig) -> dict[str, Any]:
        ssh = ctx.ssh
        ids = ssh.exec(["docker", "ps", "-a", "--no-trunc", "--filter", f"label=com.docker.compose.project={app.project}", "--format", "{{.ID}}"], timeout=60).stdout.split()
        raws = json.loads(ssh.exec(["docker", "inspect", "--type", "container", *ids], timeout=120).stdout or "[]") if ids else []
        images = sorted({r.get("Image", "") for r in raws if r.get("Image")})
        info: dict[str, dict[str, Any]] = {}
        if images:
            res = ssh.exec(["docker", "image", "inspect", *images], check=False, timeout=120)
            if res.ok:
                info = {i.get("Id", ""): i for i in json.loads(res.stdout or "[]")}
        containers = [dk.parse_container(r, info) for r in raws]
        services: dict[str, dict[str, Any]] = {}
        for c in containers:
            name = (c.compose or {}).get("service") or c.name
            sv = services.setdefault(name, {"name": name, "containers": [], "images": set(), "digests": set(), "mounts": [], "networks": set(), "ports": set(), "env_variable_names": set()})
            sv["containers"].append({"name": c.name, "state": c.state, "health": c.health, "restart_policy": c.restart_policy})
            sv["images"].add(c.image)
            sv["digests"].update(c.image_digests)
            sv["networks"].update(c.networks)
            sv["ports"].update(c.ports)
            sv["env_variable_names"].update(c.env_names)  # names only: dk.parse_container already dropped every value outside a short non-secret allow-list
            for m in c.mounts:
                if m not in sv["mounts"]:
                    sv["mounts"].append(m)
        return {
            "schema": 1, "project": app.project, "captured_at": datetime.now(UTC).isoformat(), "config_files": self._files(app),
            "services": [{**sv, "images": sorted(sv["images"]), "digests": sorted(sv["digests"]), "networks": sorted(sv["networks"]), "ports": sorted(sv["ports"]), "env_variable_names": sorted(sv["env_variable_names"])} for sv in services.values()],
            "note": "environment variable values are never recorded; the Compose configuration is not rendered",
        }  # fmt: skip

    def discover_artifacts(self, ctx: ProviderContext) -> list[RemoteArtifact]:
        app: ComposeConfigConfig = ctx.app
        out: list[RemoteArtifact] = []
        names = (["compose-files.tar"] if self._files(app) else []) + (["deployment-metadata.json"] if app.include_metadata else [])
        for n in names:
            path = f"{ctx.remote_dir}/{n}"
            r = ctx.ssh.exec_shell(f"stat -c %s {shlex.quote(path)}", check=False, timeout=30)
            if not r.ok or not r.stdout.strip().isdigit() or int(r.stdout.strip()) <= 0:
                raise StageError(f"{n} was not produced", "compose_artifact_missing")
            tar_art = n.endswith(".tar")
            out.append(RemoteArtifact(n, KIND_FILES if tar_art else KIND_META, ctx.remote_dir, n, int(r.stdout.strip()), detached.sha256(ctx.ssh, path), {"sensitive": tar_art}))
        return out

    def capture_configuration(self, ctx: ProviderContext) -> list[RemoteArtifact]:
        return []

    def validate_reuse(self, ctx: ProviderContext, stage: str, record: dict[str, Any]) -> bool:
        if stage in ("generate", "artifacts"):
            for n in (["compose-files.tar"] if self._files(ctx.app) else []) + (["deployment-metadata.json"] if ctx.app.include_metadata else []):
                if not ctx.ssh.exec_shell(f"test -s {shlex.quote(ctx.remote_dir + '/' + n)}", check=False, timeout=30).ok:
                    return False
        return True

    # ------------------------------------------------------------------------------------------------ verification
    def verify(self, ctx: ProviderContext, local: dict[str, Path]) -> VerificationReport:
        app: ComposeConfigConfig = ctx.app
        rep = VerificationReport(structure_ok=True)
        rep.facts["application_checked"] = False
        t = local.get("compose-files.tar")
        if t is not None:
            res = run(["tar", "-tf", str(t)], timeout=120)
            if not res.ok:
                rep.failed_artifacts["compose-files.tar"] = f"tar cannot read the archive: {res.tail(300)}"
            else:
                members = [m.strip().lstrip("./") for m in res.stdout.splitlines() if m.strip()]
                bad = [m for m in members if m.startswith("/") or ".." in m.split("/")]
                want = {f.lstrip("/") for f in self._files(app)}
                if bad:
                    rep.failed_artifacts["compose-files.tar"] = f"unsafe member names: {bad[:3]}"
                elif want - set(members):
                    rep.failed_artifacts["compose-files.tar"] = f"listed files missing from the archive: {sorted(want - set(members))[:5]}"
                else:
                    with tarfile.open(t) as tf:
                        specials = [m.name for m in tf.getmembers() if not m.isfile()]
                    if specials:
                        rep.failed_artifacts["compose-files.tar"] = f"the archive contains non-regular entries: {specials[:3]}"
            rep.checks.append({"name": "compose files archive", "ok": "compose-files.tar" not in rep.failed_artifacts, "detail": rep.failed_artifacts.get("compose-files.tar", f"{len(self._files(app))} file(s)")})
        m = local.get("deployment-metadata.json")
        if m is not None:
            try:
                doc = json.loads(m.read_text())
                if doc.get("schema") != 1 or "services" not in doc:
                    raise ValueError("unexpected structure")
                if any(k in json.dumps(doc) for k in ('"Env"', '"env":')):
                    raise ValueError("environment values are present")
                rep.checks.append({"name": "deployment metadata", "ok": True, "detail": f"{len(doc['services'])} service(s)"})
            except ValueError as e:
                rep.failed_artifacts["deployment-metadata.json"] = str(e)
                rep.checks.append({"name": "deployment metadata", "ok": False, "detail": str(e)})
        rep.structure_ok = not rep.failed_artifacts
        if rep.failed_artifacts:
            rep.failures = [f"{k}: {v}" for k, v in rep.failed_artifacts.items()]
        return rep

    # ------------------------------------------------------------------------------------------------ manifest data
    def describe(self, ctx: ProviderContext) -> dict[str, Any]:
        app: ComposeConfigConfig = ctx.app
        info = ctx.store.get()["info"].get("compose") or {}
        return {
            "application": {"name": "Docker Compose project", "project": app.project, "version": None, "edition": None, "deployment_type": "docker-compose", "services": info.get("services", [])},
            "consistency_class": ConsistencyClass.LIVE_FILE_COPY.value, "atomic_snapshot": False, "guarantee": GUARANTEE, "external_dependencies": [],
            "manifest_extra": {"compose": {"project": app.project, "files": info.get("files", []), "env_files": list(app.env_files), "metadata_included": app.include_metadata}},
            "recovery_requirements": [
                "Restore the listed files to their original paths (or adjust paths) before running `docker compose up`.",
                "deployment-metadata.json lists the exact image tags and digests that were running; pull those, not just the tags.",
                "Secrets referenced by the configuration (environment values, Docker secrets) are not part of this backup unless the files were listed explicitly.",
            ],
        }  # fmt: skip

    def tidy_remote(self, ctx: ProviderContext) -> None:
        from ..gitlab import remote as glr

        glr.remove_exec_dir(ctx.ssh, ctx.remote_dir)
        ctx.store.mark(ctx.store.get()["status"], remote_cleaned=True)

    def cleanup(self, ctx: ProviderContext, *, committed: bool) -> None:
        if committed:
            self.tidy_remote(ctx)
            ctx.store.mark("completed", remote_cleaned=True)

