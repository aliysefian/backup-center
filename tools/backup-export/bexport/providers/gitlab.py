"""GitLab native backup: `gitlab-backup create BACKUP=<export id>` inside the approved container, then copy exactly that archive out.

The archive name is derived from this run's export id, so an older archive can never be picked up by mistake. GitLab is never stopped. The native backup
does not contain /etc/gitlab/gitlab-secrets.json or gitlab.rb: they are collected only from the configured list, and the secrets file only when
`include_secrets` is true (the artifact is then marked sensitive). External object storage and anything outside the backup are NOT included.
"""

from __future__ import annotations

import re
import tarfile

from .. import docker
from ..manifest import Artifact
from ..util import ExportError
from . import Ctx, Result

CONSISTENCY = {"type": "APPLICATION_NATIVE", "atomic_snapshot": False, "guarantee": "GitLab's own backup tool ran while GitLab kept running. It is not an atomic snapshot across components; external dependencies are not included."}  # fmt: skip
DEFAULT_CONFIG = ["/etc/gitlab/gitlab.rb"]
SECRETS = "/etc/gitlab/gitlab-secrets.json"
STALE_GLOB = "????????T??????Z-????????_gitlab_backup.tar"  # only archives THIS toolkit named after its export id; GitLab's own scheduled backups never match
SENSITIVE_PARTS = ("secrets", "/ssl", "ssh_host", "private", ".key", "id_rsa")


def sensitive_config(files: list[str], include_secrets: bool) -> bool:
    """TLS private keys, SSH host keys and gitlab-secrets.json make the configuration archive a credential: it is then marked sensitive."""
    return include_secrets or any(any(x in f.lower() for x in SENSITIVE_PARTS) for f in files)
BACKUP_DIR = "/var/opt/gitlab/backups"  # the default; a source can set backup_path


def generate_instance(ctx: Ctx, g) -> Result:
    ctx.stage(3, "Resolving the GitLab container")
    ct = docker.resolve(g.target)
    # leftovers of an earlier run whose publication failed: archives named by this toolkit and older than a day (never GitLab's own backups)
    docker.exec_run(ct, ["find", g.backup_path, "-maxdepth", "1", "-name", STALE_GLOB, "-mtime", "+0", "-delete"], timeout=60, deadline=ctx.deadline)
    rc, out, _ = docker.exec_run(ct, ["sh", "-c", "cat /opt/gitlab/version-manifest.txt 2>/dev/null | head -n 1; cat /opt/gitlab/embedded/service/gitlab-rails/VERSION 2>/dev/null"], timeout=60, deadline=ctx.deadline)
    lines = out.decode(errors="replace").splitlines()
    edition = "ee" if lines and "gitlab-ee" in lines[0] else ("ce" if lines and "gitlab-ce" in lines[0] else None)
    m = next((re.match(r"^(\d+\.\d+\.\d+)", x) for x in lines[1:] if re.match(r"^\d+\.\d+\.\d+", x)), None)
    version = m.group(1) if m else None
    bid = ctx.export_id
    skip = ",".join(g.skip)
    cmd = ["gitlab-backup", "create", f"BACKUP={bid}", "STRATEGY=copy", "CRON=1"] + ([f"SKIP={skip}"] if skip else [])
    ctx.stage(4, f"Running GitLab native backup (gitlab-backup create BACKUP={bid}); GitLab prints no progress, this can take minutes to hours")
    rc, _, err = docker.exec_run(ct, cmd, timeout=ctx.remaining(), deadline=ctx.deadline)
    if rc != 0:
        raise ExportError("gitlab_backup_failed", "gitlab-backup create failed: " + err.strip().splitlines()[-1][:200] if err.strip() else "gitlab-backup create failed")
    inner = f"{g.backup_path}/{bid}_gitlab_backup.tar"
    rc, _, _ = docker.exec_run(ct, ["test", "-s", inner], timeout=60, deadline=ctx.deadline)
    if rc != 0:
        raise ExportError("artifact_missing", "gitlab-backup reported success but the archive for this execution does not exist")
    ctx.stage(5, "Collecting the backup archive and the configuration files")
    final = ctx.staging / "gitlab-backup.tar"
    part = ctx.staging / "gitlab-backup.tar.partial"
    rc, _, err = docker.exec_run(ct, ["cat", inner], stdout_path=part, timeout=ctx.remaining(), deadline=ctx.deadline)
    if rc != 0 or not part.exists() or part.stat().st_size == 0:
        part.unlink(missing_ok=True)
        raise ExportError("artifact_copy_failed", "could not copy the GitLab archive out of the container", transient=True)
    try:
        with tarfile.open(part) as t:
            members = t.getnames()
    except tarfile.TarError as e:
        part.unlink(missing_ok=True)
        raise ExportError("archive_invalid", f"the GitLab archive is not a readable tar: {e}") from e
    if "backup_information.yml" not in members:
        part.unlink(missing_ok=True)
        raise ExportError("archive_invalid", "backup_information.yml is missing from the GitLab archive")
    part.rename(final)
    arts = [Artifact("gitlab-backup.tar", final, "application_archive", meta={"gitlab_version": version, "edition": edition, "members": len(members)})]
    warnings: list[str] = []
    files = list(g.config_files) or list(DEFAULT_CONFIG)
    if g.include_secrets:
        files.append(SECRETS)
    else:
        warnings.append("gitlab-secrets.json is NOT included (include_secrets is false): without it a restored GitLab cannot decrypt stored secrets")
    cfg_part = ctx.staging / "gitlab-config.tar.partial"
    rc, _, err = docker.exec_run(ct, ["tar", "-cf", "-", "-C", "/", *[f.lstrip("/") for f in files]], stdout_path=cfg_part, timeout=300, deadline=ctx.deadline)
    if rc != 0 or cfg_part.stat().st_size == 0:
        cfg_part.unlink(missing_ok=True)
        raise ExportError("config_capture_failed", "could not archive the GitLab configuration files: " + err.strip()[-150:])
    cfg_final = ctx.staging / "gitlab-config.tar"
    cfg_part.rename(cfg_final)
    arts.append(Artifact("gitlab-config.tar", cfg_final, "configuration", sensitive=sensitive_config(files, g.include_secrets), meta={"files": files}))
    # the in-container archive belongs to this execution only (named after it). It is removed AFTER the export is published, never before:
    # if publication failed it stays (and the next run removes it once it is a day old) instead of the backup being lost
    def drop_container_copy() -> None:
        docker.exec_run(ct, ["rm", "-f", "--", inner], timeout=60)
    return Result(arts, dict(CONSISTENCY), {"gitlab_version": version, "edition": edition, "external_dependencies": "data kept in external object storage, an external PostgreSQL or Redis, and anything outside the native backup (gitlab-secrets.json, TLS keys, host files) are not part of the archive",
                  "recovery_prerequisites": ["the same GitLab version and edition", "gitlab-secrets.json (only if include_secrets)", "gitlab.rb"]}, warnings, {"structure": [{"name": "gitlab-backup.tar", "check": "tar + backup_information.yml", "ok": True}], "restore_tested": False}, [drop_container_copy])  # fmt: skip
