from __future__ import annotations

import os
from pathlib import Path

import pytest

SRC_YAML = {
    "id": "prod-test",
    "name": "Test Production",
    "ssh": {"host": "prod.example.com", "port": 22, "username": "backup-reader", "private_key_path": "/tmp/k", "known_hosts_path": "/tmp/kh"},
    "postgresql": {"username": "bu", "databases": [{"name": "bookdb"}, {"name": "bookdb_new"}]},
    "directories": [{"name": "media", "remote_path": "/var/www/media/"}, {"name": "existing-backups", "remote_path": "/var/backups/app/"}],
}


@pytest.fixture()
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    root = tmp_path / "root"
    dirs = {"data": "data", "staging": "staging", "verified": "verified", "quarantine": "quarantine", "repositories": "repositories", "recovery": "recovery", "exports": "exports", "logs": "logs"}
    for k, v in dirs.items():
        (root / v).mkdir(parents=True)
        (root / v / ".backup-center-marker").write_text("x")
        monkeypatch.setenv(f"BC_{k.upper()}_DIR", str(root / v))
    secrets = tmp_path / "secrets"
    secrets.mkdir()
    (secrets / "sign").write_text("test-signing-key")
    (secrets / "restic").write_text("pw")
    monkeypatch.setenv("BC_SIGNING_KEY_FILE", str(secrets / "sign"))
    monkeypatch.setenv("BC_RESTIC_PASSWORD_FILE", str(secrets / "restic"))
    monkeypatch.setenv("BC_TIMEZONE", "Asia/Tehran")
    monkeypatch.setenv("BC_MIN_FREE_BYTES", "1")
    monkeypatch.setenv("BC_MIN_FREE_PERCENT", "0")
    from backup_center.core import config, db

    config.reset_settings_cache()
    db.reset_db_cache()
    from backup_center.services import bootstrap

    bootstrap.run_migrations(config.get_settings())
    yield config.get_settings()
    db.get_engine().dispose()
    config.reset_settings_cache()
    db.reset_db_cache()


@pytest.fixture()
def source(env):
    from backup_center.core.config import SourceConfig
    from backup_center.core.db import session_scope
    from backup_center.services.sources import upsert_source

    cfg = SourceConfig.model_validate(SRC_YAML)
    with session_scope() as s:
        upsert_source(s, cfg, "test")
    return cfg


@pytest.fixture()
def client(env):
    from fastapi.testclient import TestClient

    from backup_center.api.app import create_app
    from backup_center.core.db import session_scope
    from backup_center.models import User
    from backup_center.security import auth

    with session_scope() as s:
        for name, role in (("admin", "admin"), ("op", "operator"), ("viewer", "viewer")):
            s.add(User(username=name, password_hash=auth.hash_password("correct-horse-battery"), role=role))
    with TestClient(create_app()) as c:
        yield c


def login(client, user: str, password: str = "correct-horse-battery") -> dict:
    r = client.post("/api/v1/auth/login", json={"username": user, "password": password})
    assert r.status_code == 200, r.text
    return {"X-CSRF-Token": r.json()["csrf_token"]}


os.environ.setdefault("BC_COOKIE_SECURE", "false")
