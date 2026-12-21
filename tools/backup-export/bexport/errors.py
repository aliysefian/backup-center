"""Stable error codes of the toolkit and where each is explained.

The code is the `ExportError.category` (it appears in logs, in the status documents as a sanitized category, and in Backup Center). Every code has a
section in the troubleshooting center; the command line prints that link next to the error. A test keeps this registry, the code and the documentation consistent.
"""

from __future__ import annotations

DOCS = "https://aliysefian.github.io/backup-center/#/docs/troubleshooting-export"

# code: (area, short meaning, is a retry safe/useful without changing anything)
CODES: dict[str, tuple[str, str, bool]] = {
    "disabled": ("configuration", "the source is switched off in the local configuration (enabled: false)", False),
    "unknown_source": ("configuration", "the source id is not in the configuration", False),
    "config_invalid": ("configuration", "the configuration file is not valid", False),
    "source_missing": ("filesystem", "the configured path does not exist", False),
    "unsafe_source": ("filesystem", "the configured path is a symbolic link or otherwise unsafe", False),
    "unreadable_file": ("filesystem", "a file inside the approved path cannot be read", False),
    "container_not_running": ("docker", "no running container for the configured Compose project/service or container name", False),
    "ambiguous_container": ("docker", "the Compose service runs several replicas", False),
    "docker_unavailable": ("docker", "the Docker CLI failed", True),
    "credential_missing": ("providers", "the credential file named by credential_ref does not exist", False),
    "credential_unsafe": ("providers", "the credential file is a symlink, group/world readable or not owned by root", False),
    "pg_auth_failed": ("providers", "PostgreSQL rejected the password", False),
    "pg_insufficient_permissions": ("providers", "the backup role lacks a privilege", False),
    "pg_database_missing": ("providers", "a configured database does not exist", False),
    "pg_unreachable": ("providers", "PostgreSQL did not accept the connection", True),
    "pg_client_too_old": ("providers", "pg_dump in the container is older than the server", False),
    "pg_dump_failed": ("providers", "pg_dump failed", True),
    "gitlab_backup_failed": ("providers", "gitlab-backup create failed", True),
    "config_capture_failed": ("providers", "the GitLab configuration files could not be archived", False),
    "artifact_copy_failed": ("providers", "the archive could not be copied out of the container", True),
    "artifact_missing": ("providers", "an expected artifact does not exist or is empty", True),
    "archive_invalid": ("integrity", "an archive failed its structure check", True),
    "encryption_unavailable": ("providers", "encryption is enabled but `age` is not installed", False),
    "encryption_failed": ("providers", "age failed", True),
    "low_disk": ("storage", "not enough free disk space for the export", False),
    "staging_full": ("storage", "private staging exceeds max_staging_bytes", False),
    "storage_pressure": ("storage", "protected exports alone exceed max_export_bytes", False),
    "busy": ("concurrency", "another run of this source (or all backup slots) is active", True),
    "timeout": ("concurrency", "a command exceeded the execution deadline", True),
    "publish_cross_mount": ("publication", "staging and the export tree are on different mounts (EXDEV)", False),
    "publish_cross_device": ("publication", "staging and the export tree are on different filesystems", False),
    "publish_permission": ("publication", "the producer may not write where it must publish", False),
    "publish_exists": ("publication", "an export with this id already exists", False),
    "publish_probe_failed": ("publication", "the publication test failed in this environment", False),
    "internal": ("internal", "an unexpected error; the log has the traceback", False),
}


def docs_url(code: str) -> str:
    return f"{DOCS}?section={code}"


def describe(code: str) -> str:
    area, meaning, _ = CODES.get(code, ("internal", "unknown error code", False))
    return f"[{code}] {meaning} ({area}). Details: {docs_url(code)}"
