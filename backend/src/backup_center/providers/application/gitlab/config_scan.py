"""Read-only analysis of GitLab's configuration text (gitlab.rb and GITLAB_OMNIBUS_CONFIG).

Only a fixed list of keys is looked at, and only booleans, hostnames and storage types are kept. Credentials, tokens and
passwords are never copied: the raw text is discarded after parsing and never logged or stored.
"""

from __future__ import annotations

import re
from typing import Any

_ASSIGN = re.compile(r"^\s*([A-Za-z_]\w*(?:\[['\"][^'\"]+['\"]\])+)\s*=\s*(.+?)\s*$")
_KEYPART = re.compile(r"\[['\"]([^'\"]+)['\"]\]")

TRACKED = {
    "gitlab_rails['backup_path']", "gitlab_rails['backup_keep_time']", "gitlab_rails['backup_archive_permissions']",
    "gitlab_rails['db_host']", "postgresql['enable']", "redis['enable']", "gitlab_rails['redis_host']",
    "gitlab_rails['object_store']['enabled']", "gitlab_rails['uploads_object_store_enabled']", "gitlab_rails['artifacts_object_store_enabled']",
    "gitlab_rails['lfs_object_store_enabled']", "gitlab_rails['packages_object_store_enabled']", "registry_external_url", "registry['enable']",
    "gitlab_rails['registry_enabled']", "gitlab_rails['registry_path']", "gitaly['enable']", "gitlab_rails['backup_upload_connection']",
    "pages_external_url", "gitlab_rails['external_diffs_object_store_enabled']", "gitlab_rails['terraform_state_object_store_enabled']",
}
SECRET_WORDS = ("password", "secret", "token", "key", "credential", "connection")  # `*_connection` hashes embed access keys


def _unquote(v: str) -> str:
    v = v.split(" #")[0].strip()
    if len(v) >= 2 and v[0] == v[-1] and v[0] in "'\"":
        return v[1:-1]
    return v


def _norm_key(raw: str) -> str:
    parts = _KEYPART.findall(raw)
    base = raw.split("[", 1)[0]
    return base + "".join(f"['{p}']" for p in parts)


def parse_settings(text: str) -> dict[str, Any]:
    """Active (non-comment) assignments of tracked keys; booleans become bool, everything else a short string.
    Values of keys that look like credentials are replaced by '<redacted>' (they are only ever used as present/absent)."""
    out: dict[str, Any] = {}
    for line in text.splitlines():
        if line.lstrip().startswith("#"):
            continue
        m = _ASSIGN.match(line)
        if not m:
            m2 = re.match(r"^\s*(registry_external_url|pages_external_url|external_url)\s+(.+?)\s*$", line)  # Omnibus allows `key 'value'`
            if m2:
                out[m2.group(1)] = _unquote(m2.group(2))
            continue
        key = _norm_key(m.group(1))
        if key not in TRACKED:
            continue
        val = _unquote(m.group(2))
        if any(w in key.lower() for w in SECRET_WORDS):
            out[key] = "<redacted>"
        elif val.lower() in ("true", "false"):
            out[key] = val.lower() == "true"
        else:
            out[key] = val[:200]
    for m in re.finditer(r"^\s*(registry_external_url|pages_external_url)\s*=?\s*['\"]([^'\"]+)['\"]", text, re.MULTILINE):
        out.setdefault(m.group(1), m.group(2))
    # nested hash form: registry['storage'] = { 's3' => {...} } -> only the storage *type* is kept
    for m in re.finditer(r"registry\['storage'\]\s*=\s*\{([^}]*)\}", text, re.DOTALL):
        body = m.group(1)
        for kind in ("s3", "gcs", "azure", "swift", "filesystem"):
            if re.search(rf"['\"]?{kind}['\"]?\s*(=>|:)", body):
                out["registry['storage']"] = kind
                break
    if re.search(r"git_data_dirs\s*\(", text):
        out["git_data_dirs"] = True
    if re.search(r"^\s*gitlab_rails\['repositories_storages'\]", text, re.MULTILINE) and re.search(r"gitaly_address", text):
        out["external_gitaly"] = bool(re.search(r"gitaly_address['\"]?\s*(=>|:)\s*['\"](tcp|tls)://", text))
    return out


def _is_local(host: str | None) -> bool:
    return not host or host in ("localhost", "127.0.0.1", "::1") or host.startswith("/")


def external_dependencies(settings: dict[str, Any], skip: list[str], runners_detected: list[str]) -> list[dict[str, Any]]:
    """What the native backup does NOT make recoverable by itself. `coverage` is one of:
    native (the native backup includes the data), not_covered (needs its own backup), unknown (could not be determined)."""
    deps: list[dict[str, Any]] = []

    def add(dep_id: str, name: str, coverage: str, evidence: str, note: str) -> None:
        deps.append({"id": dep_id, "name": name, "coverage": coverage, "evidence": evidence, "note": note})

    db_host = settings.get("gitlab_rails['db_host']")
    if settings.get("postgresql['enable']") is False or (db_host and not _is_local(str(db_host))):
        add("external-postgresql", "External PostgreSQL", "native" if "db" not in skip else "not_covered",
            f"db_host={db_host}" if db_host else "postgresql['enable']=false",
            "The native backup dumps the database over the configured connection; the database server itself (version, roles, extensions, HA setup) is not covered.")
    redis_host = settings.get("gitlab_rails['redis_host']")
    if settings.get("redis['enable']") is False or (redis_host and not _is_local(str(redis_host))):
        add("external-redis", "External Redis", "not_covered", f"redis_host={redis_host}" if redis_host else "redis['enable']=false",
            "Redis data (queued background jobs, cache, sessions) is never part of the GitLab backup.")
    object_store = [k for k in settings if "object_store" in k and settings[k] is True]
    if object_store:
        add("object-storage", "Object storage", "not_covered", ", ".join(sorted(object_store))[:300],
            "Objects kept in object storage (artifacts, uploads, LFS, packages, ...) are not included in the native backup; back up the bucket with the storage provider's tools.")
    if settings.get("registry_external_url") or settings.get("registry['enable']") is True or settings.get("gitlab_rails['registry_enabled']") is True:
        storage = settings.get("registry['storage']", "filesystem (assumed)")
        if storage in ("s3", "gcs", "azure", "swift"):
            add("registry-storage", "Container Registry storage", "not_covered", f"registry storage={storage}", "Registry blobs live in external object storage and are not part of the native backup.")
        else:
            add("registry-storage", "Container Registry storage", "native" if "registry" not in skip else "not_covered", f"registry storage={storage}",
                "Filesystem registry data is a native backup component; it is skipped when 'registry' is in SKIP.")
    if settings.get("git_data_dirs") or settings.get("external_gitaly"):
        add("external-repository-storage", "External / custom repository storage", "unknown", "git_data_dirs or remote gitaly_address configured",
            "Repository storage outside the default Gitaly location was detected; coverage by the native backup could not be verified.")
    if settings.get("gitlab_rails['backup_upload_connection']") == "<redacted>":
        add("backup-upload", "Remote backup upload", "unknown", "backup_upload_connection configured", "GitLab itself is configured to upload backups; Backup Center does not manage or verify that copy.")
    for r in runners_detected:
        add(f"runner-{re.sub(r'[^a-z0-9]+', '-', r.lower()).strip('-')[:30]}", f"GitLab Runner ({r})", "not_covered", f"container {r}",
            "GitLab Runner configuration and caches are not part of the GitLab backup.")
    return deps
