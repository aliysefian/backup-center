"""Infrastructure backup coverage: which discovered resource is protected by what, computed on demand from the REAL configuration of the
existing sources (never stored as a fact, never inferred from names).

Statuses: protected | partially_protected | not_protected | excluded | unsupported | unknown | not_applicable.
`method` says how: postgresql_logical | postgresql_classic | application:<type> | docker_volume | file_backup | compose_config.

Definitions used by the dashboard:
* a database is *protected* when a logical-backup source of its instance has it in scope (approved, or auto-included and not excluded),
  or a classic PostgreSQL source of the same container lists it, or an application provider covers the container (embedded database);
* a volume / bind mount is *protected* by a Docker source (volume or container mount) or a directory source covering its path; a PostgreSQL
  data volume that is only copied live is `partially_protected` with a note (logical backup is the recommended primary protection);
* a Compose project's configuration is *protected* when a compose_config source of that project lists every configuration file;
* coverage % = protected / (all resources of that kind - excluded - not_applicable).
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..core.config import ComposeConfigConfig, GitLabConfig, PostgresLogicalConfig, SourceConfig, get_settings
from ..models import InfraResource, InfraServer, Job, Snapshot, SnapshotFile, Source
from ..models.base import utcnow
from . import infrastructure as infra
from .jobs import server_key_of

NO_DATA_PREFIXES = ("/proc", "/sys", "/dev", "/run", "/var/run", "/etc/localtime", "/etc/timezone")
PG_DATA = ("/var/lib/postgresql", "/bitnami/postgresql")


def agg(statuses: list[str]) -> str:
    live = [x for x in statuses if x not in ("not_applicable",)]
    if not live:
        return "not_applicable"
    considered = [x for x in live if x != "excluded"]
    if not considered:
        return "excluded"
    if all(x == "protected" for x in considered):
        return "protected"
    if all(x in ("not_protected", "unsupported") for x in considered):
        return "not_protected"
    if all(x == "unknown" for x in considered):
        return "unknown"
    return "partially_protected"


def _cov(status: str, method: str | None = None, by: list[dict[str, Any]] | None = None, notes: list[str] | None = None, **extra: Any) -> dict[str, Any]:
    return {"status": status, "method": method, "by": by or [], "notes": notes or [], **extra}


def _src_ref(src: Source, cfg: SourceConfig, kind: str) -> dict[str, Any]:
    return {"source_id": src.id, "name": src.name, "kind": kind, "enabled": src.enabled}


def _container_name(row: InfraResource) -> str | None:
    d = (row.attrs or {}).get(infra.DOCKER) or {}
    return d.get("container") or row.name or None


def _last_backup(s: Session, source_id: str, resource: str | None = None) -> dict[str, Any] | None:
    snaps = s.scalars(select(Snapshot).where(Snapshot.source_id == source_id, Snapshot.status != "expired").order_by(Snapshot.created_at.desc()).limit(8)).all()
    for sn in snaps:
        if resource is not None and not s.scalar(select(SnapshotFile.id).where(SnapshotFile.snapshot_id == sn.id, SnapshotFile.resource == resource).limit(1)):
            continue
        return {"snapshot_id": sn.id, "at": sn.created_at, "verification_class": sn.verification_class, "status": sn.status, "partial": bool((sn.application or {}).get("partial"))}
    return None


def evaluate(s: Session, server_id: str) -> dict[str, Any]:
    server = s.get(InfraServer, server_id)
    if server is None:
        raise LookupError(server_id)
    conn = s.get(Source, server.connection_source_id)
    skey = server_key_of(conn.config) if conn else None
    st = get_settings()
    sources: list[tuple[Source, SourceConfig]] = []
    for src in s.scalars(select(Source)):
        if skey and server_key_of(src.config) == skey:
            try:
                sources.append((src, SourceConfig.from_stored(src.config)))
            except ValueError:
                continue
    rows = list(s.scalars(select(InfraResource).where(InfraResource.server_id == server_id, InfraResource.status == "present").order_by(InfraResource.key)))
    by_key = {r.key: r for r in rows}
    out: dict[str, dict[str, Any]] = {}

    # ---- helpers over the real source configuration
    logical = [(src, c.application) for src, c in sources if isinstance(c.application, PostgresLogicalConfig)]
    gitlab = [(src, c.application) for src, c in sources if isinstance(c.application, GitLabConfig)]
    compose_cfg = [(src, c.application) for src, c in sources if isinstance(c.application, ComposeConfigConfig)]
    classic_pg = [(src, c.postgresql) for src, c in sources if c.postgresql is not None]
    docker_src = [(src, c.docker) for src, c in sources if c.docker is not None]
    dir_src = [(src, d) for src, c in sources for d in c.directories]

    def instance_matches(app: PostgresLogicalConfig, inst: InfraResource) -> bool:
        if app.infra_resource_key:
            return app.infra_resource_key == inst.key
        d = (inst.attrs or {}).get(infra.DOCKER) or {}
        comp = d.get("compose") or {}
        if app.deployment == "docker":
            return bool(app.container) and app.container == d.get("container")
        return app.compose_service == comp.get("service") and (not app.compose_project or app.compose_project == comp.get("project"))

    def freshness(cfg_rpo: int, last: dict[str, Any] | None) -> dict[str, Any]:
        if not last:
            return {"last_backup_at": None, "age_seconds": None, "stale": None}
        age = (utcnow() - last["at"]).total_seconds()
        return {"last_backup_at": last["at"], "age_seconds": age, "stale": age > cfg_rpo * 3600, "verification_class": last["verification_class"], "partial": last["partial"]}

    # ---- databases and instances
    for r in rows:
        if r.kind != infra.KIND_DB:
            continue
        inst = by_key.get(r.parent_key or "")
        if r.excluded:
            out[r.key] = _cov("excluded", notes=["intentionally excluded"])
            continue
        hits: list[dict[str, Any]] = []
        method = None
        last = None
        rpo = st.freshness_hours
        for src, app in logical:
            if inst is not None and instance_matches(app, inst) and r.name not in app.exclude_databases and (r.name in app.databases or app.auto_include_new):
                hits.append(_src_ref(src, SourceConfig.from_stored(src.config), "postgresql_logical"))
                method = "postgresql_logical"
                lb = _last_backup(s, src.id, r.name)
                last = last or lb
                rpo = SourceConfig.from_stored(src.config).rpo_hours(st.freshness_hours)
        if not hits and inst is not None:
            cname = _container_name(inst)
            for src, pgc in classic_pg:
                if pgc.mode == "docker" and pgc.docker_container == cname and any(d.name == r.name and d.enabled for d in pgc.databases):
                    hits.append(_src_ref(src, SourceConfig.from_stored(src.config), "postgresql"))
                    method = "postgresql_classic"
                    last = last or _last_backup(s, src.id, r.name)
            for src, g in gitlab:
                if g.container == cname or (g.compose_service and g.compose_service == (((inst.attrs or {}).get(infra.DOCKER) or {}).get("compose") or {}).get("service")):
                    hits.append(_src_ref(src, SourceConfig.from_stored(src.config), "application:gitlab"))
                    method = "application:gitlab"
        if hits:
            f = freshness(rpo, last)
            notes = []
            if method == "postgresql_classic":
                notes.append("covered by a classic PostgreSQL source; the logical provider adds resumable per-database execution")
            out[r.key] = _cov("protected", method, hits, notes, **f)
        else:
            notes = ["not part of any backup source"]
            if inst is not None and _pg_volume_only(inst, docker_src, dir_src):
                notes.append("only the data volume is copied live: not a consistent database backup, use PostgreSQL logical backup")
            out[r.key] = _cov("not_protected", None, [], notes)
    for r in rows:
        if r.kind != infra.KIND_PG:
            continue
        kids = [out[k.key] for k in rows if k.parent_key == r.key and k.kind == infra.KIND_DB and k.key in out]
        if r.excluded:
            out[r.key] = _cov("excluded")
        elif kids:
            method = next((k["method"] for k in kids if k["method"]), None)
            out[r.key] = _cov(agg([k["status"] for k in kids]), method, _dedup([b for k in kids for b in k["by"]]))
        else:
            pgs = infra.pg_section(r)
            cname = _container_name(r)
            if any(g.container == cname for _s, g in gitlab if cname):
                out[r.key] = _cov("protected", "application:gitlab", [_src_ref(src, SourceConfig.from_stored(src.config), "application:gitlab") for src, g in gitlab if g.container == cname])
            else:
                out[r.key] = _cov("unknown", None, [], ["databases have not been discovered: only a confirmed instance can be assessed" if pgs.get("status") != "confirmed" else "no databases found"])

    # ---- volumes and persistent mounts
    def mount_cov(m: dict[str, Any], container_name: str, instance_protected: bool) -> dict[str, Any]:
        dest, src_path, vol = m.get("destination") or "", m.get("source") or "", m.get("name")
        if any((src_path or "").startswith(p) for p in NO_DATA_PREFIXES) or dest == "/var/run/docker.sock":
            return _cov("not_applicable")
        is_pg = any(dest.startswith(p) for p in PG_DATA)
        by: list[dict[str, Any]] = []
        method = None
        for src, dc in docker_src:
            sc = SourceConfig.from_stored(src.config)
            if m.get("type") == "volume" and vol and (vol in dc.volumes or (dc.include_volumes and container_name in dc.containers)):
                by.append(_src_ref(src, sc, "docker"))
                method = "docker_volume"
            if m.get("type") == "bind" and dc.include_bind_mounts and container_name in dc.containers and not any(src_path == e.rstrip("/") or src_path.startswith(e.rstrip("/") + "/") for e in dc.exclude_bind_paths):
                by.append(_src_ref(src, sc, "docker"))
                method = "docker_volume"
        if m.get("type") == "bind":
            for src, d in dir_src:
                base = d.remote_path.rstrip("/")
                if src_path == base or src_path.startswith(base + "/"):
                    by.append(_src_ref(src, SourceConfig.from_stored(src.config), "directories"))
                    method = method or "file_backup"
        if is_pg:
            if instance_protected:
                return _cov("protected", "postgresql_logical", [], ["PostgreSQL data is protected by logical backups of its databases"])
            if by:
                return _cov("partially_protected", method, by, ["live file copy of a PostgreSQL data directory is not a consistent backup: use PostgreSQL logical backup"])
            return _cov("not_protected", None, [], ["PostgreSQL data volume"])
        return _cov("protected" if by else "not_protected", method, by)

    for r in rows:
        if r.kind == infra.KIND_VOLUME:
            vname = ((r.attrs or {}).get(infra.DOCKER) or {}).get("volume")
            by = []
            method = None
            for src, dc in docker_src:
                if vname in dc.volumes:
                    by.append(_src_ref(src, SourceConfig.from_stored(src.config), "docker"))
                    method = "docker_volume"
            holders = [c for c in rows if c.kind == infra.KIND_CONTAINER and any(m.get("name") == vname for m in ((c.attrs or {}).get(infra.DOCKER) or {}).get("mounts", []))]
            for c in holders:
                for src, dc in docker_src:
                    if dc.include_volumes and c.name in dc.containers:
                        by.append(_src_ref(src, SourceConfig.from_stored(src.config), "docker"))
                        method = "docker_volume"
            holds_pg = any(any((m.get("destination") or "").startswith(p) for p in PG_DATA) for c in holders for m in ((c.attrs or {}).get(infra.DOCKER) or {}).get("mounts", []))
            if r.excluded:
                out[r.key] = _cov("excluded")
            elif holds_pg:
                pgk = [out[x.key] for x in rows if x.kind == infra.KIND_PG and _container_name(x) in {c.name for c in holders} and x.key in out]
                prot = bool(pgk) and all(k["status"] == "protected" for k in pgk)
                out[r.key] = _cov("protected" if prot else ("partially_protected" if by else "not_protected"), "postgresql_logical" if prot else method, _dedup(by),
                                  ["PostgreSQL data volume: protected through logical backups"] if prot else ["PostgreSQL data volume: a live file copy is not a consistent database backup"] if by else [])  # fmt: skip
            else:
                out[r.key] = _cov("protected" if by else "not_protected", method, _dedup(by))
    for r in rows:
        if r.kind != infra.KIND_CONTAINER:
            continue
        d = (r.attrs or {}).get(infra.DOCKER) or {}
        if r.excluded:
            out[r.key] = _cov("excluded")
            continue
        gl = [src for src, g in gitlab if g.container == r.name or (g.compose_service and g.compose_service == (d.get("compose") or {}).get("service") and (not g.compose_project or g.compose_project == (d.get("compose") or {}).get("project")))]
        if gl:
            out[r.key] = _cov("protected", "application:gitlab", [_src_ref(src, SourceConfig.from_stored(src.config), "application:gitlab") for src in gl])
            continue
        inst_protected = any(k["status"] == "protected" for x in rows if x.kind == infra.KIND_PG and x.parent_key and (x.attrs or {}).get(infra.DOCKER, {}).get("container_key") == r.key and (k := out.get(x.key)))
        ms = [mount_cov(m, r.name, inst_protected) for m in d.get("mounts", [])]
        ms = [m for m in ms if m["status"] != "not_applicable"]
        status = agg([m["status"] for m in ms]) if ms else "not_applicable"
        out[r.key] = _cov(status, next((m["method"] for m in ms if m["method"]), None), _dedup([b for m in ms for b in m["by"]]), [n for m in ms for n in m["notes"]][:3])
    for r in rows:
        if r.kind == infra.KIND_SERVICE:
            kids = [out[c.key] for c in rows if c.parent_key == r.key and c.kind == infra.KIND_CONTAINER and c.key in out]
            out[r.key] = _cov(agg([k["status"] for k in kids]) if kids else "unknown", None, _dedup([b for k in kids for b in k["by"]]))

    # ---- compose projects: configuration + everything inside
    for r in rows:
        if r.kind != infra.KIND_PROJECT:
            continue
        d = (r.attrs or {}).get(infra.DOCKER) or {}
        files = set(d.get("config_files") or [])
        chits = [(csrc, capp) for csrc, capp in compose_cfg if capp.project == d.get("project")]
        cfg_status, notes = "not_protected", ["the Compose configuration is not backed up"]
        cby: list[dict[str, Any]] = []
        if chits:
            listed = {f for _csrc, capp in chits for f in capp.config_files}
            cby = [_src_ref(csrc, SourceConfig.from_stored(csrc.config), "compose_config") for csrc, _capp in chits]
            if files and files <= listed:
                cfg_status, notes = "protected", []
            else:
                cfg_status, notes = "partially_protected", [f"configuration files not in the backup scope: {', '.join(sorted(files - listed))}"] if files else ["no configuration file was discovered for this project"]
        kids = [out[c.key] for c in rows if c.parent_key == r.key and c.kind == infra.KIND_SERVICE and c.key in out]
        vols = [out[c.key] for c in rows if c.parent_key == r.key and c.kind == infra.KIND_VOLUME and c.key in out]
        out[r.key] = _cov("excluded" if r.excluded else agg([k["status"] for k in kids + vols] + [cfg_status]), None, cby, notes, config=cfg_status)

    # ---- summary
    dbs = [r for r in rows if r.kind == infra.KIND_DB]
    def count(kind: str, status: str) -> int:
        return sum(1 for r in rows if r.kind == kind and out.get(r.key, {}).get("status") == status)

    def pct(kind: str) -> float | None:
        items = [out[r.key]["status"] for r in rows if r.kind == kind and r.key in out and out[r.key]["status"] not in ("excluded", "not_applicable")]
        return round(100 * sum(1 for x in items if x == "protected") / len(items), 1) if items else None

    covering = {b["source_id"] for v in out.values() for b in v["by"]}
    failing = []
    stale = 0
    restore_verified = 0
    for sid in covering:
        j = s.scalars(select(Job).where(Job.source_id == sid, Job.kind == "backup").order_by(Job.created_at.desc()).limit(1)).first()
        if j and j.state in ("FAILED", "QUARANTINED"):
            failing.append(sid)
        last = _last_backup(s, sid)
        owner = s.get(Source, sid)
        if last and owner:
            if (utcnow() - last["at"]).total_seconds() > SourceConfig.from_stored(owner.config).rpo_hours(st.freshness_hours) * 3600:
                stale += 1
            restore_verified += last["verification_class"] == "RESTORE_VERIFIED"
    summary = {
        "server_id": server_id, "compose_projects": sum(1 for r in rows if r.kind == infra.KIND_PROJECT), "postgres_instances": sum(1 for r in rows if r.kind == infra.KIND_PG), "databases": len(dbs),
        "protected_databases": count(infra.KIND_DB, "protected"), "unprotected_databases": count(infra.KIND_DB, "not_protected"), "excluded_databases": count(infra.KIND_DB, "excluded"),
        "partially_protected_projects": count(infra.KIND_PROJECT, "partially_protected"), "failed_sources": sorted(failing), "stale_backups": stale, "restore_verified_backups": restore_verified,
        "coverage_percent": {"databases": pct(infra.KIND_DB), "volumes": pct(infra.KIND_VOLUME), "compose_projects": pct(infra.KIND_PROJECT)},
        "definition": "coverage % = protected / (resources of that kind - excluded - not applicable); intentionally excluded resources are never counted as failures",
    }  # fmt: skip
    return {"resources": out, "summary": summary, "evaluated_at": utcnow(), "stale_after": str(timedelta(hours=st.freshness_hours))}


def _dedup(refs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen, out = set(), []
    for r in refs:
        k = (r["source_id"], r["kind"])
        if k not in seen:
            seen.add(k)
            out.append(r)
    return out


def _pg_volume_only(inst: InfraResource, docker_src: list[Any], dir_src: list[Any]) -> bool:
    d = (inst.attrs or {}).get(infra.DOCKER) or {}
    cname = _container_name(inst)
    return any(cname in dc.containers for _s, dc in docker_src) and bool(d)


def find_duplicates(s: Session, cfg: SourceConfig) -> list[dict[str, Any]]:
    """Databases of a new PostgreSQL logical source that another logical source of the SAME instance already covers (avoid double backups)."""
    app = cfg.application
    if not isinstance(app, PostgresLogicalConfig):
        return []
    my_key = server_key_of({"ssh": cfg.ssh.model_dump()})
    out = []
    for src in s.scalars(select(Source)):
        if src.id == cfg.id or server_key_of(src.config) != my_key:
            continue
        try:
            other = SourceConfig.from_stored(src.config).application
        except ValueError:
            continue
        if not isinstance(other, PostgresLogicalConfig):
            continue
        same_instance = bool(
            (app.infra_resource_key and app.infra_resource_key == other.infra_resource_key) or (app.container and app.container == other.container)
            or (app.compose_service and app.compose_service == other.compose_service and app.compose_project == other.compose_project)
        )
        if same_instance:
            both = sorted((set(app.databases) & set(other.databases)) - set(app.exclude_databases))
            if both or (app.auto_include_new and other.auto_include_new):
                out.append({"source_id": src.id, "name": src.name, "databases": both, "auto_include_new": bool(app.auto_include_new and other.auto_include_new)})
    return out
