"""Local PostgreSQL client tool selection and archive inspection."""

from __future__ import annotations

import re
from pathlib import Path

from ...core.config import get_settings
from ..proc import CommandError, run


def installed_majors() -> list[int]:
    root = get_settings().pg_bin_root
    if not root.is_dir():
        return []
    return sorted((int(p.name) for p in root.iterdir() if p.name.isdigit() and (p / "bin" / "pg_restore").exists()), reverse=True)


def client_dir(min_major: int = 0) -> Path:
    """Pick the newest installed client (pg_restore/pg_dump must be >= the version that wrote an archive)."""
    root = get_settings().pg_bin_root
    majors = installed_majors()
    if not majors:
        # fall back to PATH
        return Path("/usr/bin")
    best = majors[0]
    if best < min_major:
        raise CommandError(f"no PostgreSQL client >= {min_major} installed (have {majors})")
    return root / str(best) / "bin"


_HDR = {
    "dbname": re.compile(r"^;\s*dbname:\s*(.*)$", re.M),
    "server": re.compile(r"^;\s*Dumped from database version:\s*(.*)$", re.M),
    "tool": re.compile(r"^;\s*Dumped by pg_dump version:\s*(.*)$", re.M),
    "entries": re.compile(r"^;\s*TOC Entries:\s*(\d+)", re.M),
    "format": re.compile(r"^;\s*Archive created at.*$", re.M),
}


def list_archive(dump: Path, timeout: int = 600) -> dict:
    """`pg_restore --list` (structural verification). Returns parsed header metadata."""
    exe = client_dir() / "pg_restore"
    res = run([str(exe), "--list", str(dump)], timeout=timeout)
    if not res.ok:
        raise CommandError(f"pg_restore --list failed: {res.tail()}", res)
    out = res.stdout
    meta: dict = {"toc_entries": 0, "extensions": [], "schemas": [], "tables": []}
    if (m := _HDR["entries"].search(out)):
        meta["toc_entries"] = int(m.group(1))
    for k in ("dbname", "server", "tool"):
        if (m := _HDR[k].search(out)):
            meta[k] = m.group(1).strip()
    for line in out.splitlines():
        if line.startswith(";"):
            continue
        if m := re.match(r"^\d+; \d+ \d+ EXTENSION - (\S+)", line):
            meta["extensions"].append(m.group(1))
        elif m := re.match(r"^\d+; \d+ \d+ SCHEMA - (\S+)", line):
            meta["schemas"].append(m.group(1))
        elif m := re.match(r"^\d+; \d+ \d+ TABLE (\S+) (\S+)", line):
            meta["tables"].append(f"{m.group(1)}.{m.group(2)}")
    if meta["toc_entries"] == 0:
        raise CommandError("archive contains no TOC entries (empty dump)")
    mm = re.match(r"(\d+)", meta.get("tool", ""))
    meta["tool_major"] = int(mm.group(1)) if mm else 0
    sm = re.match(r"(\d+)", meta.get("server", ""))
    meta["server_major"] = int(sm.group(1)) if sm else 0
    return meta
