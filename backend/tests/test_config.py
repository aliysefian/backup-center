import pytest
from conftest import SRC_YAML
from pydantic import ValidationError

from backup_center.core.config import SourceConfig
from backup_center.core.paths import UnsafePathError, find_escaping_symlinks, safe_join


def mk(**over):
    d = {**SRC_YAML, **over}
    return SourceConfig.model_validate(d)


def test_valid_example():
    c = mk()
    assert [d.name for d in c.enabled_databases()] == ["bookdb", "bookdb_new"]
    assert c.directories[0].remote_path == "/var/www/media/"


@pytest.mark.parametrize("host", ["-oProxyCommand=evil", "a b", "x;rm", ""])
def test_rejects_bad_hosts(host):
    with pytest.raises(ValidationError):
        mk(ssh={**SRC_YAML["ssh"], "host": host})


def test_strict_host_key_cannot_be_disabled():
    with pytest.raises(ValidationError):
        mk(ssh={**SRC_YAML["ssh"], "strict_host_key_checking": False})


@pytest.mark.parametrize("p", ["relative/path", "/a/../etc", "/", "/ok\n/bad"])
def test_rejects_bad_remote_paths(p):
    with pytest.raises(ValidationError):
        mk(directories=[{"name": "x", "remote_path": p}])


def test_rejects_unknown_fields_and_duplicates():
    with pytest.raises(ValidationError):
        mk(bogus=1)
    with pytest.raises(ValidationError):
        mk(directories=[{"name": "a", "remote_path": "/a"}, {"name": "a", "remote_path": "/b"}])
    with pytest.raises(ValidationError):
        mk(postgresql={"username": "u", "databases": [{"name": "x"}, {"name": "x"}]})


def test_db_name_injection_rejected():
    with pytest.raises(ValidationError):
        mk(postgresql={"username": "u", "databases": [{"name": "x; drop database y"}]})


def test_validation_query_must_be_select():
    ok = {"name": "n", "queries": [{"name": "q", "sql": "select 1"}]}
    mk(postgresql={"username": "u", "databases": [ok]})
    for bad in ("delete from t", "select 1; drop table t", "update t set a=1"):
        with pytest.raises(ValidationError):
            mk(postgresql={"username": "u", "databases": [{"name": "n", "queries": [{"name": "q", "sql": bad}]}]})


def test_hooks_need_absolute_path_and_complete_pair():
    with pytest.raises(ValidationError):
        mk(consistency={"mode": "write_freeze", "freeze_command": ["freeze"], "unfreeze_command": ["/bin/true"]})
    with pytest.raises(ValidationError):
        mk(consistency={"mode": "write_freeze", "freeze_command": ["/bin/true"]})


def test_media_reference_must_point_to_known_dir():
    with pytest.raises(ValidationError):
        mk(postgresql={"username": "u", "databases": [{"name": "n", "media_references": [{"name": "r", "query": "select path from t", "directory": "nope"}]}]})


def test_safe_join(tmp_path):
    (tmp_path / "a").mkdir()
    assert safe_join(tmp_path, "a/b.txt") == (tmp_path / "a" / "b.txt").resolve()
    for bad in ("../x", "a/../../x", "/etc/passwd", "a\\b", "a\x00b", ""):
        with pytest.raises(UnsafePathError):
            safe_join(tmp_path, bad)


def test_safe_join_blocks_symlink_escape(tmp_path):
    (tmp_path / "root").mkdir()
    (tmp_path / "secret").write_text("x")
    (tmp_path / "root" / "link").symlink_to(tmp_path / "secret")
    with pytest.raises(UnsafePathError):
        safe_join(tmp_path / "root", "link")
    assert find_escaping_symlinks(tmp_path / "root") == ["link"]


def test_stored_legacy_configuration_still_loads():
    """Fields removed in later versions must not break configuration already stored in the database."""
    raw = {**SRC_YAML, "postgresql": {**SRC_YAML["postgresql"], "sequential": True}, "directories": [{"name": "m", "remote_path": "/m", "symlinks": "copy_safe"}]}
    cfg = SourceConfig.from_stored(raw)
    assert cfg.directories[0].symlinks == "skip"
    with pytest.raises(ValidationError):
        SourceConfig.model_validate(raw)  # strict for new input


def test_directory_expectations_defaults_and_validation():
    import pytest as _pt

    from backup_center.core.config import DirectoryConfig

    d = DirectoryConfig(name="media", remote_path="/srv/media")
    assert d.expectations.action == "warn" and d.expectations.min_files is None and d.expectations.allow_empty is False
    d = DirectoryConfig(name="media", remote_path="/srv/media", expectations={"required_paths": ["/uploads/", "db.sqlite"], "max_shrink_percent": 30, "action": "fail"})
    assert d.expectations.required_paths == ["uploads", "db.sqlite"]
    with _pt.raises(ValueError):
        DirectoryConfig(name="media", remote_path="/srv/media", expectations={"required_paths": ["../etc"]})
    with _pt.raises(ValueError):
        DirectoryConfig(name="media", remote_path="/srv/media", expectations={"max_shrink_percent": 0})
