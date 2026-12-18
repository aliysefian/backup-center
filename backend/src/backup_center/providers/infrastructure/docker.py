"""Docker / Compose discovery on a remote host. Strictly read-only: `docker version|info|ps|inspect|volume ls|image inspect` and
`docker compose ls`. Nothing is created, started, stopped or pulled.

Container environment values are never stored: only the *names* of variables, plus a short allow-list of non-secret hints
(PostgreSQL user/database/port and the *path* of file-based credentials). Passwords and every other value are dropped at parse time.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

from ..proc import CommandError
from ..ssh.client import SSHClient

COMPOSE_LABELS = {
    "project": "com.docker.compose.project", "service": "com.docker.compose.service", "working_dir": "com.docker.compose.project.working_dir",
    "config_files": "com.docker.compose.project.config_files", "number": "com.docker.compose.container-number", "oneoff": "com.docker.compose.oneoff",
    "version": "com.docker.compose.version",
}
KEEP_LABEL_PREFIXES = ("com.docker.compose.", "org.opencontainers.image.")
# values that may be read from the container environment (never secrets)
ENV_HINTS = ("POSTGRES_USER", "POSTGRES_DB", "POSTGRES_PORT", "PGPORT", "PGUSER", "PGDATABASE", "POSTGRES_INITDB_ARGS")
ENV_FILE_REFS = ("POSTGRES_PASSWORD_FILE", "POSTGRES_USER_FILE", "POSTGRES_DB_FILE")  # the value is a path inside the container, not a secret
_PG_IMAGE = re.compile(r"(^|/)(postgres|postgresql|postgis|timescaledb|pgvector|citus|crunchy-postgres|cloudnative-pg)(:|$|-|/)", re.IGNORECASE)
_SAFE_NAME = re.compile(r"[^A-Za-z0-9_.-]+")


@dataclass
class Container:
    id: str
    name: str
    image: str
    image_id: str
    image_digests: list[str]
    state: str
    status_text: str
    health: str | None
    created: str | None
    started_at: str | None
    restart_policy: str | None
    compose: dict[str, Any] | None
    mounts: list[dict[str, Any]]
    networks: list[str]
    ports: list[str]
    env_names: list[str]
    hints: dict[str, str]
    labels: dict[str, str]
    pg_signals: list[str] = field(default_factory=list)


@dataclass
class Inventory:
    docker: dict[str, Any]
    containers: list[Container]
    volumes: list[dict[str, Any]]
    compose_projects: list[dict[str, Any]]
    warnings: list[str]


def safe_part(s: str) -> str:
    return _SAFE_NAME.sub("_", s).strip("._-")[:100] or "x"


def parse_container(raw: dict[str, Any], image_info: dict[str, dict[str, Any]] | None = None) -> Container:
    """Normalise one `docker inspect` object. Pure function (unit-tested with recorded output)."""
    cfg, st, hc = raw.get("Config") or {}, raw.get("State") or {}, raw.get("HostConfig") or {}
    labels_all = cfg.get("Labels") or {}
    labels = {k: v for k, v in labels_all.items() if k.startswith(KEEP_LABEL_PREFIXES)}
    compose = None
    if labels_all.get(COMPOSE_LABELS["project"]):
        files = [f for f in str(labels_all.get(COMPOSE_LABELS["config_files"], "")).split(",") if f]
        number = labels_all.get(COMPOSE_LABELS["number"])
        compose = {
            "project": labels_all[COMPOSE_LABELS["project"]], "service": labels_all.get(COMPOSE_LABELS["service"], ""),
            "working_dir": labels_all.get(COMPOSE_LABELS["working_dir"]), "config_files": files,
            "number": int(str(number)) if str(number or "").isdigit() else None, "oneoff": str(labels_all.get(COMPOSE_LABELS["oneoff"], "False")).lower() == "true",
        }
    mounts = [
        {"type": m.get("Type"), "source": m.get("Source"), "destination": m.get("Destination"), "name": m.get("Name"), "rw": bool(m.get("RW", True))}
        for m in raw.get("Mounts") or []
    ]
    env_names: list[str] = []
    hints: dict[str, str] = {}
    for item in cfg.get("Env") or []:
        k, _, v = str(item).partition("=")
        env_names.append(k)
        if k in ENV_HINTS or k in ENV_FILE_REFS:
            hints[k] = v[:200]  # allow-listed, non-secret
    nets = sorted(((raw.get("NetworkSettings") or {}).get("Networks") or {}).keys())
    ports = sorted(f"{p}" for p in ((raw.get("NetworkSettings") or {}).get("Ports") or cfg.get("ExposedPorts") or {}).keys())
    image_id = raw.get("Image", "")
    info = (image_info or {}).get(image_id, {})
    c = Container(
        id=str(raw.get("Id", "")), name=str(raw.get("Name", "")).lstrip("/"), image=str(cfg.get("Image", "")), image_id=image_id,
        image_digests=sorted(info.get("RepoDigests") or []), state=str(st.get("Status") or ("running" if st.get("Running") else "exited")),
        status_text=str(st.get("Status", "")), health=(st.get("Health") or {}).get("Status"), created=raw.get("Created"), started_at=st.get("StartedAt"),
        restart_policy=(hc.get("RestartPolicy") or {}).get("Name") or None, compose=compose, mounts=mounts, networks=nets, ports=ports,
        env_names=sorted(set(env_names)), hints=hints, labels=labels,
    )  # fmt: skip
    c.pg_signals = pg_signals(c)
    return c


def pg_signals(c: Container) -> list[str]:
    """Why this container looks like PostgreSQL. Not conclusive: an instance is only *confirmed* by a successful catalog query."""
    out: list[str] = []
    if _PG_IMAGE.search(c.image):
        out.append("image")
    if any(p.startswith("5432/") for p in c.ports):
        out.append("port 5432")
    if any(n.startswith("POSTGRES_") or n in ("PGDATA", "PGUSER", "PGPORT") for n in c.env_names):
        out.append("environment")
    if any((m.get("destination") or "").startswith("/var/lib/postgresql") or (m.get("destination") or "").startswith("/bitnami/postgresql") for m in c.mounts):
        out.append("data mount")
    if c.labels.get("org.opencontainers.image.title", "").lower().startswith("postgres") or "postgres" in c.labels.get("org.opencontainers.image.source", "").lower():
        out.append("image label")
    return out


def _lines_json(text: str) -> list[dict[str, Any]]:
    out = []
    for ln in text.splitlines():
        ln = ln.strip()
        if ln.startswith("{"):
            try:
                out.append(json.loads(ln))
            except ValueError:
                continue
    return out


def collect(ssh: SSHClient) -> Inventory:
    """Run the read-only discovery commands. A failure of an optional step becomes a warning, a missing Docker daemon an error."""
    warnings: list[str] = []
    try:
        ver = ssh.exec(["docker", "version", "--format", "{{json .}}"], timeout=60).stdout
        info = ssh.exec(["docker", "info", "--format", "{{json .}}"], timeout=60).stdout
    except CommandError as e:
        raise CommandError(f"Docker is not reachable by the SSH user: {str(e)[:300]}", transient=e.transient) from e
    try:
        v = json.loads(ver)
        i = json.loads(info)
    except ValueError as e:
        raise CommandError("unexpected output from docker version/info") from e
    docker = {
        "server_version": (v.get("Server") or {}).get("Version"), "api_version": (v.get("Server") or {}).get("APIVersion"), "engine_id": i.get("ID"),
        "name": i.get("Name"), "containers": i.get("Containers"), "running": i.get("ContainersRunning"), "images": i.get("Images"),
        "storage_driver": i.get("Driver"), "operating_system": i.get("OperatingSystem"), "compose_plugin": None,
    }
    ids = [d.get("ID", "") for d in _lines_json(ssh.exec(["docker", "ps", "-a", "--no-trunc", "--format", "{{json .}}"], timeout=60).stdout)]
    ids = [i for i in ids if re.fullmatch(r"[0-9a-f]{12,64}", i)]
    raws: list[dict[str, Any]] = []
    for n in range(0, len(ids), 40):
        raws += json.loads(ssh.exec(["docker", "inspect", "--type", "container", *ids[n : n + 40]], timeout=120).stdout or "[]")
    image_ids = sorted({r.get("Image", "") for r in raws if r.get("Image")})
    image_info: dict[str, dict[str, Any]] = {}
    for n in range(0, len(image_ids), 40):
        res = ssh.exec(["docker", "image", "inspect", *image_ids[n : n + 40]], check=False, timeout=120)
        if res.ok:
            for im in json.loads(res.stdout or "[]"):
                image_info[im.get("Id", "")] = im
        else:
            warnings.append("image digests could not be read")
            break
    containers = [parse_container(r, image_info) for r in raws]
    volumes: list[dict[str, Any]] = []
    vl = ssh.exec(["docker", "volume", "ls", "--format", "{{json .}}"], check=False, timeout=60)
    if vl.ok:
        names = [d.get("Name", "") for d in _lines_json(vl.stdout)]
        for n in range(0, len(names), 40):
            vi = ssh.exec(["docker", "volume", "inspect", *names[n : n + 40]], check=False, timeout=120)
            if vi.ok:
                for d in json.loads(vi.stdout or "[]"):
                    lab = d.get("Labels") or {}
                    volumes.append({"name": d.get("Name"), "driver": d.get("Driver"), "scope": d.get("Scope"), "compose_project": lab.get("com.docker.compose.project"), "compose_volume": lab.get("com.docker.compose.volume"), "created": d.get("CreatedAt")})
    else:
        warnings.append("volumes could not be listed")
    projects: list[dict[str, Any]] = []
    cl = ssh.exec(["docker", "compose", "ls", "--all", "--format", "json"], check=False, timeout=60)
    if cl.ok:
        docker["compose_plugin"] = True
        try:
            projects = [{"name": p.get("Name"), "status": p.get("Status"), "config_files": [f for f in str(p.get("ConfigFiles", "")).split(",") if f]} for p in json.loads(cl.stdout or "[]")]
        except ValueError:
            warnings.append("docker compose ls returned unexpected output")
    else:
        docker["compose_plugin"] = False
        warnings.append("the docker compose plugin is not available: projects are derived from container labels only")
    return Inventory(docker=docker, containers=containers, volumes=volumes, compose_projects=projects, warnings=warnings)


def probe_postgres(ssh: SSHClient, container: str) -> dict[str, Any]:
    """Safe, credential-free probes inside a running container: which client tools exist and whether the server accepts connections."""
    out: dict[str, Any] = {"tools": {}, "ready": None, "server_version_hint": None}
    script = "for t in pg_dump pg_restore psql pg_dumpall pg_isready postgres; do command -v $t >/dev/null 2>&1 && echo \"$t=$($t --version 2>/dev/null | head -n1)\"; done"
    r = ssh.exec(["docker", "exec", container, "sh", "-c", script], check=False, timeout=60)
    if r.ok:
        for ln in r.stdout.splitlines():
            k, _, v = ln.partition("=")
            if k:
                out["tools"][k] = v.strip()
    if "pg_isready" in out["tools"]:
        rr = ssh.exec(["docker", "exec", container, "pg_isready", "-q"], check=False, timeout=30)
        out["ready"] = rr.returncode == 0
    return out
