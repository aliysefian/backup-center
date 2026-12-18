"""Pure helpers for the PostgreSQL provider: safe database addressing, catalog queries and their parsing, backup scope policy.

Database names are DATA. They are never interpolated into SQL and never passed as a bare `--dbname` argument (a name such as
`host=attacker.example dbname=x` would be parsed by libpq as connection parameters): they always travel as one quoted conninfo value.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from ....core.config import PostgresLogicalConfig

SEP = "\x1f"  # field separator for psql output: cannot occur in names (control characters are rejected / filtered)

LIST_DATABASES_SQL = (
    "SELECT d.datname, CASE WHEN has_database_privilege(d.oid, 'CONNECT') THEN pg_database_size(d.oid) END, pg_get_userbyid(d.datdba), "
    "pg_encoding_to_char(d.encoding), d.datcollate, d.datctype, has_database_privilege(d.oid, 'CONNECT') "
    "FROM pg_database d WHERE d.datallowconn AND NOT d.datistemplate AND d.datname !~ '[[:cntrl:]]' ORDER BY d.datname"
)
HIDDEN_DATABASES_SQL = "SELECT count(*) FROM pg_database d WHERE d.datallowconn AND NOT d.datistemplate AND d.datname ~ '[[:cntrl:]]'"
ROLE_SQL = "SELECT rolsuper, rolbypassrls, rolcreaterole FROM pg_roles WHERE rolname = current_user"
EXTENSIONS_SQL = "SELECT extname, extversion FROM pg_extension ORDER BY extname"
ROLES_LIST_SQL = "SELECT rolname, rolsuper, rolcanlogin FROM pg_roles WHERE rolname !~ '^pg_' ORDER BY rolname"
SERVER_SQL = "SELECT current_setting('server_version_num'), version(), current_setting('server_encoding')"
# objects the backup role cannot read: every count must be zero, otherwise the dump would fail or be incomplete
PERMISSION_SQL = (
    "SELECT "
    "(SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace WHERE c.relkind IN ('r','p','m') AND n.nspname !~ '^pg_' "
    " AND n.nspname <> 'information_schema' AND NOT has_table_privilege(c.oid, 'SELECT')), "
    "(SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace WHERE c.relkind = 'S' AND n.nspname !~ '^pg_' "
    " AND n.nspname <> 'information_schema' AND NOT (CASE WHEN c.relkind = 'S' THEN has_sequence_privilege(c.oid, 'SELECT') ELSE true END)), "
    "(SELECT count(*) FROM pg_namespace n WHERE n.nspname !~ '^pg_' AND n.nspname <> 'information_schema' AND NOT has_schema_privilege(n.oid, 'USAGE')), "
    "(SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace WHERE c.relrowsecurity AND n.nspname !~ '^pg_' "
    " AND NOT (SELECT rolsuper OR rolbypassrls FROM pg_roles WHERE rolname = current_user) "
    " AND (c.relforcerowsecurity OR NOT pg_has_role(current_user, c.relowner, 'USAGE'))), "
    "(SELECT count(*) FROM pg_largeobject_metadata)"
)


def conninfo(dbname: str) -> str:
    """One libpq connection string carrying only the database name (single-quoted, `\\` and `'` escaped)."""
    esc = dbname.replace("\\", "\\\\").replace("'", "\\'")
    return f"dbname='{esc}' application_name=backup-center connect_timeout=15"


@dataclass
class DbInfo:
    name: str
    size_bytes: int | None
    owner: str
    encoding: str
    collate: str
    ctype: str
    can_connect: bool


def parse_rows(text: str, columns: int) -> list[list[str]]:
    rows = []
    for ln in text.splitlines():
        parts = ln.split(SEP)
        if len(parts) == columns:
            rows.append(parts)
    return rows


def parse_databases(text: str) -> list[DbInfo]:
    out = []
    for r in parse_rows(text, 7):
        out.append(DbInfo(r[0], int(r[1]) if r[1].isdigit() else None, r[2], r[3], r[4], r[5], r[6] == "t"))
    return out


@dataclass
class Scope:
    selected: list[str] = field(default_factory=list)  # to back up, sorted
    new_unprotected: list[str] = field(default_factory=list)  # exist, not approved, not excluded, auto-include off
    missing_approved: list[str] = field(default_factory=list)  # approved but not found (dropped? renamed? no access?)
    excluded: list[str] = field(default_factory=list)
    inaccessible: list[str] = field(default_factory=list)  # found but the backup role cannot connect

    def as_dict(self) -> dict[str, Any]:
        return {"selected": self.selected, "new_unprotected": self.new_unprotected, "missing_approved": self.missing_approved, "excluded": self.excluded, "inaccessible": self.inaccessible}


def compute_scope(found: list[DbInfo], cfg: PostgresLogicalConfig) -> Scope:
    """What this run backs up. A database created later is protected automatically ONLY when `auto_include_new` is on; otherwise it is
    reported as unprotected and left out. `postgres` is a normal database: it is included only when approved or auto-included."""
    s = Scope()
    names = {d.name: d for d in found}
    approved, excluded = set(cfg.databases), set(cfg.exclude_databases)
    s.excluded = sorted(n for n in names if n in excluded)
    for n in sorted(names):
        if n in excluded:
            continue
        if not names[n].can_connect:
            s.inaccessible.append(n)
            continue
        if n in approved or cfg.auto_include_new:
            s.selected.append(n)
        else:
            s.new_unprotected.append(n)
    s.missing_approved = sorted(n for n in approved if n not in names)
    return s


_FAILURES = [
    (re.compile(r"password authentication failed|no password supplied|authentication failed|peer authentication failed|no pg_hba\.conf entry|SASL", re.I), "pg_auth_failed"),
    (re.compile(r"permission denied|must be superuser|must be owner|insufficient privilege|row-level security|query would be affected", re.I), "pg_insufficient_permissions"),
    (re.compile(r"database .* does not exist", re.I), "pg_database_missing"),
    (re.compile(r"lock timeout|canceling statement due to lock|could not obtain lock", re.I), "pg_lock_timeout"),
    (re.compile(r"No space left on device|disk full", re.I), "pg_no_space"),
    (re.compile(r"could not connect|connection refused|server closed the connection|the database system is (starting up|shutting down|in recovery)|terminating connection", re.I), "pg_unavailable"),
]


def classify_failure(log_tail: str) -> str:
    for rx, code in _FAILURES:
        if rx.search(log_tail):
            return code
    return "pg_dump_failed"


def estimate_staging_bytes(sizes: list[int | None], compression: int) -> int:
    """Conservative: the dump of a database is not its on-disk size. Uncompressed dumps can be larger than the heap, compressed ones are
    usually much smaller; plan for the full size (x1.5 without compression), a 5 % margin and 64 MiB for globals and metadata."""
    base = sum(s or 0 for s in sizes)
    return int(base * (1.5 if compression == 0 else 1.0) * 1.05) + 64 * 1024 * 1024
