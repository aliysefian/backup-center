"""Infrastructure inventory: stable identities, idempotent upsert, lifecycle (present / missing) and discovery diffs.

Identity rules (never the container id, which changes whenever a container is recreated):
  compose project   cp/<project>
  compose service   svc/<project>/<service>
  compose container ct/<project>/<service>/<n>        n = com.docker.compose.container-number (scaled services keep separate records)
  standalone        ct/standalone/<container name>
  volume            vol/<name>
  PostgreSQL        pg/<container identity without the ct/ prefix>      (several instances on one server stay separate)
  database          <pg key>/db/<database name>
A resource that is no longer found becomes `missing` (history is kept); nothing is ever deleted, and nothing that references a resource
(backup sources, groups) is touched.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import InfraResource, InfraServer
from ..models.base import utcnow
from ..providers.infrastructure.docker import Container, Inventory, safe_part

KIND_PROJECT, KIND_SERVICE, KIND_CONTAINER, KIND_VOLUME, KIND_PG, KIND_DB = "compose_project", "service", "container", "volume", "pg_instance", "pg_database"
# sections of `attrs` owned by other writers (PostgreSQL discovery, administrators) that docker discovery must never overwrite
DOCKER, PG = "docker", "pg"


@dataclass
class Desired:
    key: str
    kind: str
    name: str
    parent_key: str | None
    docker: dict[str, Any]


def container_key(c: Container) -> str:
    if c.compose and c.compose.get("project") and not c.compose.get("oneoff"):
        n = c.compose.get("number") or 1
        return f"ct/{safe_part(c.compose['project'])}/{safe_part(c.compose.get('service') or c.name)}/{n}"
    return f"ct/standalone/{safe_part(c.name)}"


def pg_key(c: Container) -> str:
    return "pg/" + container_key(c)[3:]


def fingerprint(data: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(data, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()


_VOLATILE = ("id", "state", "health", "status_text", "created", "started_at", "containers", "running", "probe")


def stable(data: dict[str, Any]) -> dict[str, Any]:
    """The part of a record whose change is a *configuration change* (recreating a container or stopping it is not)."""
    return {k: v for k, v in data.items() if k not in _VOLATILE}


def build_desired(inv: Inventory, probes: dict[str, dict[str, Any]] | None = None) -> list[Desired]:
    """Turn a parsed inventory into stable-keyed records."""
    probes = probes or {}
    out: list[Desired] = []
    projects: dict[str, dict[str, Any]] = {}
    services: dict[tuple[str, str], dict[str, Any]] = {}
    for p in inv.compose_projects:
        if p.get("name"):
            projects[p["name"]] = {"working_dir": None, "config_files": list(p.get("config_files") or []), "compose_status": p.get("status"), "services": set(), "containers": 0, "running": 0}
    for c in inv.containers:
        ck = container_key(c)
        parent = None
        if c.compose and c.compose.get("project") and not c.compose.get("oneoff"):
            proj, svc = c.compose["project"], c.compose.get("service") or c.name
            pr = projects.setdefault(proj, {"working_dir": None, "config_files": [], "compose_status": None, "services": set(), "containers": 0, "running": 0})
            pr["working_dir"] = pr["working_dir"] or c.compose.get("working_dir")
            pr["config_files"] = sorted(set(pr["config_files"]) | set(c.compose.get("config_files") or []))
            pr["services"].add(svc)
            pr["containers"] += 1
            pr["running"] += c.state == "running"
            sv = services.setdefault((proj, svc), {"replicas": 0, "running": 0, "images": set(), "image_digests": set()})
            sv["replicas"] += 1
            sv["running"] += c.state == "running"
            sv["images"].add(c.image)
            sv["image_digests"].update(c.image_digests)
            parent = f"svc/{safe_part(proj)}/{safe_part(svc)}"
        out.append(Desired(ck, KIND_CONTAINER, c.name, parent, {
            "id": c.id[:12], "image": c.image, "image_digests": c.image_digests, "state": c.state, "health": c.health, "created": c.created, "started_at": c.started_at,
            "restart_policy": c.restart_policy, "compose": c.compose, "standalone": c.compose is None, "mounts": c.mounts, "networks": c.networks, "ports": c.ports,
            "env_names": c.env_names, "hints": c.hints, "labels": c.labels,
        }))  # fmt: skip
        if c.pg_signals:
            probe = probes.get(c.name) or {}
            out.append(Desired(pg_key(c), KIND_PG, c.name, parent or ck, {
                "container": c.name, "container_key": ck, "signals": c.pg_signals, "image": c.image, "state": c.state, "probe": probe,
                "tools": probe.get("tools", {}), "hints": c.hints, "compose": c.compose and {"project": c.compose.get("project"), "service": c.compose.get("service")},
            }))  # fmt: skip
    for (proj, svc), sv in services.items():
        out.append(Desired(f"svc/{safe_part(proj)}/{safe_part(svc)}", KIND_SERVICE, svc, f"cp/{safe_part(proj)}", {
            "project": proj, "service": svc, "replicas": sv["replicas"], "running": sv["running"], "images": sorted(sv["images"]), "image_digests": sorted(sv["image_digests"]),
        }))  # fmt: skip
    for name, pr in projects.items():
        out.append(Desired(f"cp/{safe_part(name)}", KIND_PROJECT, name, None, {
            "project": name, "working_dir": pr["working_dir"], "config_files": pr["config_files"], "services": sorted(pr["services"]), "compose_status": pr["compose_status"],
            "containers": pr["containers"], "running": pr["running"],
        }))  # fmt: skip
    for v in inv.volumes:
        if v.get("name"):
            parent = f"cp/{safe_part(v['compose_project'])}" if v.get("compose_project") else None
            out.append(Desired(f"vol/{safe_part(v['name'])}", KIND_VOLUME, v["name"], parent, {"volume": v["name"], "driver": v.get("driver"), "compose_project": v.get("compose_project"), "compose_volume": v.get("compose_volume")}))
    return out


def ensure_server(s: Session, server_id: str, name: str, connection_source_id: str) -> InfraServer:
    row = s.get(InfraServer, server_id)
    if row is None:
        row = InfraServer(id=server_id, name=name, connection_source_id=connection_source_id, policy={}, discovery={"scheduled": False, "interval_hours": 24})
        s.add(row)
        s.flush()
    return row


def apply_inventory(s: Session, server_id: str, desired: list[Desired], *, now: datetime | None = None) -> dict[str, Any]:
    """Idempotent upsert. Returns the discovery diff: added, removed (became missing), reappeared, image_changed, mounts_changed, changed."""
    now = now or utcnow()
    existing = {r.key: r for r in s.scalars(select(InfraResource).where(InfraResource.server_id == server_id))}
    seen: set[str] = set()
    diff: dict[str, list[dict[str, Any]]] = {"added": [], "removed": [], "reappeared": [], "image_changed": [], "mounts_changed": [], "changed": []}
    for d in desired:
        seen.add(d.key)
        row = existing.get(d.key)
        fp = fingerprint(stable(d.docker))
        entry = {"key": d.key, "kind": d.kind, "name": d.name}
        if row is None:
            s.add(InfraResource(server_id=server_id, key=d.key, kind=d.kind, parent_key=d.parent_key, name=d.name, attrs={DOCKER: d.docker}, fingerprint=fp, first_seen_at=now, last_seen_at=now, changed_at=now))
            diff["added"].append(entry)
            continue
        attrs = dict(row.attrs or {})
        old = attrs.get(DOCKER) or {}
        if row.status == "missing":
            row.status, row.missing_since = "present", None
            diff["reappeared"].append(entry)
        if row.fingerprint != fp:
            if old.get("image") != d.docker.get("image") or old.get("image_digests") != d.docker.get("image_digests") or old.get("images") != d.docker.get("images"):
                diff["image_changed"].append({**entry, "from": old.get("image") or old.get("images"), "to": d.docker.get("image") or d.docker.get("images")})
            elif old.get("mounts") != d.docker.get("mounts"):
                diff["mounts_changed"].append(entry)
            else:
                diff["changed"].append(entry)
            row.fingerprint, row.changed_at = fp, now
        attrs[DOCKER] = d.docker  # only the section owned by Docker discovery
        row.attrs, row.name, row.parent_key, row.last_seen_at = attrs, d.name, d.parent_key, now
    for key, row in existing.items():
        if key not in seen and row.status == "present" and row.kind != KIND_DB:
            row.status, row.missing_since, row.changed_at = "missing", now, now
            diff["removed"].append({"key": key, "kind": row.kind, "name": row.name})
    s.flush()
    return {k: v for k, v in diff.items()} | {"counts": {k: len(v) for k, v in diff.items()}}


def pg_section(row: InfraResource) -> dict[str, Any]:
    return dict((row.attrs or {}).get(PG) or {})


def set_pg_section(row: InfraResource, **fields: Any) -> None:
    attrs = dict(row.attrs or {})
    attrs[PG] = {**pg_section(row), **fields}
    row.attrs = attrs  # reassign: JSON columns do not track in-place changes


def tree(s: Session, server_id: str, *, include_missing: bool = True) -> dict[str, Any]:
    """Nested view: compose projects -> services -> containers, standalone containers, volumes, PostgreSQL instances (+ databases)."""
    rows = list(s.scalars(select(InfraResource).where(InfraResource.server_id == server_id).order_by(InfraResource.key)))
    if not include_missing:
        rows = [r for r in rows if r.status == "present"]

    def node(r: InfraResource) -> dict[str, Any]:
        return {"id": r.id, "key": r.key, "kind": r.kind, "name": r.name, "status": r.status, "excluded": r.excluded, "parent_key": r.parent_key, "first_seen_at": r.first_seen_at,
                "last_seen_at": r.last_seen_at, "changed_at": r.changed_at, "missing_since": r.missing_since, **{DOCKER: (r.attrs or {}).get(DOCKER, {}), PG: (r.attrs or {}).get(PG, {})}}

    by_parent: dict[str | None, list[dict[str, Any]]] = {}
    nodes = {r.key: node(r) for r in rows}
    for r in rows:
        by_parent.setdefault(r.parent_key, []).append(nodes[r.key])
    projects = []
    for pr in (n for n in nodes.values() if n["kind"] == KIND_PROJECT):
        svcs = []
        for sv in by_parent.get(pr["key"], []):
            if sv["kind"] == KIND_SERVICE:
                svcs.append({**sv, "containers": [c for c in by_parent.get(sv["key"], []) if c["kind"] == KIND_CONTAINER], "postgres": [c for c in by_parent.get(sv["key"], []) if c["kind"] == KIND_PG]})
        projects.append({**pr, "services": svcs, "volumes": [v for v in by_parent.get(pr["key"], []) if v["kind"] == KIND_VOLUME]})
    standalone = [n for n in nodes.values() if n["kind"] == KIND_CONTAINER and n["parent_key"] is None]
    for st in standalone:
        st["postgres"] = [c for c in by_parent.get(st["key"], []) if c["kind"] == KIND_PG]
    pgs = []
    for n in nodes.values():
        if n["kind"] == KIND_PG:
            pgs.append({**n, "databases": by_parent.get(n["key"], [])})
    return {"server_id": server_id, "compose_projects": projects, "standalone": standalone, "volumes": [n for n in nodes.values() if n["kind"] == KIND_VOLUME],
            "postgres_instances": pgs, "counts": {k: sum(1 for n in nodes.values() if n["kind"] == k and n["status"] == "present") for k in (KIND_PROJECT, KIND_SERVICE, KIND_CONTAINER, KIND_VOLUME, KIND_PG, KIND_DB)}}
