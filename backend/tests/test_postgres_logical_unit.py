"""PostgreSQL logical provider: configuration, scope policy, safe addressing, failure classification (no Docker needed)."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from backup_center.core.config import ComposeConfigConfig, PostgresLogicalConfig, ServerPolicy, SourceConfig
from backup_center.providers.application.detached import EXIT_EMPTY
from backup_center.providers.application.postgresql import sql

SSH = {"host": "h.example.com", "username": "ali", "private_key_path": "/tmp/k", "known_hosts_path": "/tmp/kh"}  # noqa: S108


def cfg(**over) -> PostgresLogicalConfig:
    return PostgresLogicalConfig.model_validate({"type": "postgresql_logical", "container": "pg", "username": "bk", **over})


def found(*names: str, no_connect: tuple[str, ...] = ()) -> list[sql.DbInfo]:
    return [sql.DbInfo(n, 1000, "owner", "UTF8", "C", "C", n not in no_connect) for n in names]


# ---------------------------------------------------------------------------------------------- configuration
def test_source_with_postgres_logical_validates_and_is_exclusive():
    c = SourceConfig.model_validate({"id": "pg", "name": "PG", "ssh": SSH, "application": {"type": "postgresql_logical", "container": "pg", "username": "bk", "databases": ["a"]}})
    assert isinstance(c.application, PostgresLogicalConfig) and c.application.auto_include_new is False and c.application.globals_role_passwords is False
    with pytest.raises(ValidationError):
        SourceConfig.model_validate({"id": "pg", "name": "PG", "ssh": SSH, "directories": [{"name": "d", "remote_path": "/srv/d/"}], "application": {"type": "postgresql_logical", "container": "pg", "username": "bk"}})


@pytest.mark.parametrize("bad", [
    {"username": "x; drop"}, {"container": "a b"}, {"deployment": "docker-compose", "container": None, "compose_service": "db"},  # compose file missing
    {"databases": ["a", "a"]}, {"databases": ["a\nb"]}, {"databases": [""]}, {"databases": ["x" * 64]}, {"databases": ["a"], "exclude_databases": ["a"]},
    {"auth": "container_file"}, {"container_password_file": "relative/secret"}, {"host": "-oProxyCommand=x"}, {"compression": 12}, {"lock_wait_timeout_seconds": 0},
])
def test_rejects_unsafe_or_inconsistent_values(bad):
    with pytest.raises(ValidationError):
        cfg(**bad)


@pytest.mark.parametrize("name", ["plain", "with space", "we'ird \\ db", "host=evil.example.invalid dbname=postgres", "postgresql://u@evil/db", "日本語", "-leading-dash"])
def test_any_ordinary_database_name_is_accepted_as_data(name):
    assert cfg(databases=[name]).databases == [name]


@pytest.mark.parametrize("name,expect", [
    ("plain", "dbname='plain' application_name=backup-center connect_timeout=15"),
    ("we'ird \\ db", "dbname='we\\'ird \\\\ db' application_name=backup-center connect_timeout=15"),
    ("host=evil.example.invalid dbname=postgres", "dbname='host=evil.example.invalid dbname=postgres' application_name=backup-center connect_timeout=15"),
])
def test_database_names_travel_as_one_quoted_conninfo_value(name, expect):
    assert sql.conninfo(name) == expect  # libpq cannot read the name as extra parameters


def test_other_providers_and_compose_config_validate():
    c = ComposeConfigConfig.model_validate({"type": "compose_config", "project": "sport", "config_files": ["/srv/sport/compose.yml", "/srv/sport/compose.override.yml"], "env_files": ["/srv/sport/.env"]})
    assert c.include_metadata is True
    with pytest.raises(ValidationError):
        ComposeConfigConfig.model_validate({"type": "compose_config", "project": "sport", "config_files": ["/srv/sport/"]})  # directories are not accepted
    with pytest.raises(ValidationError):
        ComposeConfigConfig.model_validate({"type": "compose_config", "project": "x y"})


def test_server_policy_rules():
    assert ServerPolicy().max_per_instance == 1
    with pytest.raises(ValidationError):
        ServerPolicy(defer_on_high_load=True)  # needs a threshold
    with pytest.raises(ValidationError):
        ServerPolicy(window_start="01:00")  # needs window_end
    with pytest.raises(ValidationError):
        ServerPolicy(max_concurrent_backups=0)
    assert ServerPolicy(window_start="01:00", window_end="05:00", window_timezone="Asia/Tehran", max_concurrent_backups=2).window_end == "05:00"


# ---------------------------------------------------------------------------------------------- scope policy
def test_scope_includes_only_approved_databases_by_default():
    s = sql.compute_scope(found("app", "reports", "postgres"), cfg(databases=["app"]))
    assert s.selected == ["app"] and s.new_unprotected == ["postgres", "reports"] and s.missing_approved == []


def test_auto_include_new_must_be_enabled_explicitly():
    s = sql.compute_scope(found("app", "reports", "postgres"), cfg(databases=["app"], auto_include_new=True))
    assert s.selected == ["app", "postgres", "reports"] and s.new_unprotected == []


def test_excluded_databases_are_never_selected_and_never_flagged():
    s = sql.compute_scope(found("app", "scratch"), cfg(databases=["app"], exclude_databases=["scratch"], auto_include_new=True))
    assert s.selected == ["app"] and s.excluded == ["scratch"] and s.new_unprotected == []


def test_postgres_database_is_a_normal_database_not_assumed_disposable():
    assert sql.compute_scope(found("postgres"), cfg()).new_unprotected == ["postgres"]
    assert sql.compute_scope(found("postgres"), cfg(databases=["postgres"])).selected == ["postgres"]


def test_missing_and_inaccessible_databases_are_reported():
    s = sql.compute_scope(found("app", "locked", no_connect=("locked",)), cfg(databases=["app", "gone", "locked"]))
    assert s.selected == ["app"] and s.missing_approved == ["gone"] and s.inaccessible == ["locked"]


# ---------------------------------------------------------------------------------------------- parsing and classification
def test_database_rows_parse_and_ignore_malformed_lines():
    rows = sql.SEP.join(["app", "123456", "owner", "UTF8", "en_US.utf8", "en_US.utf8", "t"]) + "\nbroken line\n" + sql.SEP.join(["x", "", "o", "UTF8", "C", "C", "f"])
    dbs = sql.parse_databases(rows)
    assert [(d.name, d.size_bytes, d.can_connect) for d in dbs] == [("app", 123456, True), ("x", None, False)]


@pytest.mark.parametrize("log,code", [
    ('FATAL:  password authentication failed for user "bk"', "pg_auth_failed"),
    ('pg_dump: error: query failed: ERROR:  permission denied for table users', "pg_insufficient_permissions"),
    ("pg_dump: error: query would be affected by row-level security policy for table", "pg_insufficient_permissions"),
    ('FATAL:  database "gone" does not exist', "pg_database_missing"),
    ("pg_dump: error: could not obtain lock on table", "pg_lock_timeout"),
    ("pg_dump: error: could not write to output file: No space left on device", "pg_no_space"),
    ("psql: error: connection to server on socket failed: Connection refused", "pg_unavailable"),
    ("something else entirely", "pg_dump_failed"),
])
def test_failure_classification(log, code):
    assert sql.classify_failure(log) == code


def test_staging_estimate_is_conservative_and_not_the_database_size():
    gib = 1024**3
    assert sql.estimate_staging_bytes([10 * gib, None], 6) > 10 * gib  # never below the database size (margin + metadata)
    assert sql.estimate_staging_bytes([10 * gib], 0) > 1.5 * 10 * gib  # uncompressed dumps can be larger than the heap
    assert sql.estimate_staging_bytes([], 6) >= 64 * 1024 * 1024
    assert EXIT_EMPTY == 98
