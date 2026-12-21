"""Unit tests of the production-side toolkit: configuration, publication, files provider, retention, status. No Docker, no root."""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml
from bexport import config, publish, retention, runner, state, status
from bexport.manifest import Artifact, build, checksums_text
from bexport.util import ExportError, new_export_id, now, redact

EXAMPLE = Path(__file__).resolve().parents[1] / "config" / "config.example.yaml"


def raw(**over):
    d = yaml.safe_load(EXAMPLE.read_text())
    d.update(over)
    return d


def cfg_for(tmp: Path, **over) -> config.Config:
    d = raw(**over)
    d["export"] = {"directory": str(tmp / "sftp-root" / "exports"), "staging_directory": str(tmp / "staging"), "state_directory": str(tmp / "state"), "credentials_directory": str(tmp / "cred")}
    return config.parse(d)


# ------------------------------------------------------------------------------------------------ configuration
def test_example_configuration_is_valid():
    c = config.load(EXAMPLE)
    assert c.server_id == "production-01" and [p.id for p in c.postgresql] == ["sport-db", "task-db"] and c.postgresql[0].target.project == "sport-production"


@pytest.mark.parametrize("mut,msg", [
    (lambda d: d.update(bogus=1), "unknown key"),
    (lambda d: d.update(version=2), "version"),
    (lambda d: d["postgresql"]["instances"][0].update(databases=[]), "non-empty"),
    (lambda d: d["postgresql"]["instances"][0].update(databases=["a\nb"]), "non-empty"),
    (lambda d: d["postgresql"]["instances"][0].update(credential_ref="../../etc/shadow"), "credential_ref"),
    (lambda d: d["postgresql"]["instances"][0].update(password="x"), "unknown key"),
    (lambda d: d["postgresql"]["instances"][0].update(host="-oProxyCommand=x"), "host"),
    (lambda d: d["postgresql"]["instances"][1].update(id="sport-db"), "duplicate"),
    (lambda d: d["files"]["sources"][0].update(path="/etc/shadow"), "not an allowed"),
    (lambda d: d["files"]["sources"][0].update(path="/home/u/.ssh/id_ed25519"), "not an allowed"),
    (lambda d: d["files"]["sources"][0].update(path="/var"), "too broad"),
    (lambda d: d["files"]["sources"][0].update(path="/opt/../etc"), "absolute path"),
    (lambda d: d["files"]["sources"][0].update(path="/var/run/docker.sock"), "not an allowed"),
    (lambda d: d["export"].update(staging_directory="/var/lib/backup-export/sftp-root/exports/staging"), "staging"),
    (lambda d: d.update(encryption={"enabled": True, "age_recipients": []}), "age"),
    (lambda d: d.update(encryption={"enabled": True, "age_recipients": ["AGE-SECRET-KEY-1ABC"]}), "age"),
    (lambda d: d["limits"].update(max_concurrent_backups=0), "integer"),
])
def test_configuration_is_strict(mut, msg):
    d = raw()
    mut(d)
    with pytest.raises(config.ConfigError, match=msg):
        config.parse(d)


def test_no_automatic_database_inclusion_and_no_secret_fields_exist():
    fields = {f for f in config.PgInstance.__dataclass_fields__}
    assert "password" not in fields and "auto_include" not in " ".join(fields)


# ------------------------------------------------------------------------------------------------ publication
def staged(tmp_path: Path, files: dict[str, bytes]) -> tuple[Path, list[Artifact]]:
    st = publish.new_staging(tmp_path / "staging", new_export_id())
    arts = []
    for n, data in files.items():
        (st / n).write_bytes(data)
        arts.append(Artifact(n, st / n, "database_dump"))
    return st, arts


def manifest_for(st: Path, arts: list[Artifact], eid: str):
    return build(export_id=eid, server_id="s", source_id="src", provider="postgresql_logical", started=now(), completed=now(), consistency={"type": "DATABASE_LOGICAL"}, artifacts=arts,
                 metadata={}, warnings=[], verification={}, encryption={"enabled": False})  # fmt: skip


def test_publication_is_atomic_complete_and_never_overwrites(tmp_path):
    exp = tmp_path / "sftp-root" / "exports"
    exp.mkdir(parents=True)
    st, arts = staged(tmp_path, {"a.dump": b"x" * 100, "b.dump": b"y" * 50})
    (st / "stray.tmp").write_bytes(b"not in manifest")
    eid = st.name
    m = manifest_for(st, arts, eid)
    dest = publish.publish(st, exp, "postgresql", "src", eid, m)
    assert not st.exists() and dest == exp / "postgresql" / "src" / eid
    assert sorted(p.name for p in dest.iterdir()) == ["a.dump", "b.dump", "checksums.sha256", "manifest.json"]  # the unlisted file never reaches the export tree
    assert all(oct(p.stat().st_mode & 0o777) == "0o644" for p in dest.iterdir()) and oct(dest.stat().st_mode & 0o777) == "0o755"
    assert json.loads((dest / "manifest.json").read_text())["artifacts"][0]["sha256"] in checksums_text(m)
    st2, arts2 = staged(tmp_path, {"a.dump": b"z"})
    with pytest.raises(ExportError, match="already exists"):
        publish.publish(st2, exp, "postgresql", "src", eid, manifest_for(st2, arts2, eid))
    assert (dest / "a.dump").read_bytes() == b"x" * 100  # untouched


def test_publication_refuses_missing_or_empty_artifacts(tmp_path):
    exp = tmp_path / "e"
    exp.mkdir()
    st, arts = staged(tmp_path, {"a.dump": b""})
    with pytest.raises(ExportError, match="missing or empty"):
        manifest_for(st, arts, st.name)
    st, arts = staged(tmp_path, {"a.dump": b"x"})
    m = manifest_for(st, arts, st.name)
    (st / "a.dump").unlink()
    with pytest.raises(ExportError, match="missing from staging"):
        publish.publish(st, exp, "postgresql", "src", st.name, m)
    assert not any((exp / "postgresql" / "src").glob("*")) if (exp / "postgresql").exists() else True  # nothing half-published


def test_staging_is_private(tmp_path):
    st = publish.new_staging(tmp_path / "staging", "x")
    assert oct(st.stat().st_mode & 0o777) == "0o700" and oct((tmp_path / "staging").stat().st_mode & 0o777) == "0o700"


# ------------------------------------------------------------------------------------------------ files provider
def run_files(tmp_path, srcdir, **kw):
    c = cfg_for(tmp_path, files={"sources": [{"id": "media", "path": str(srcdir), **kw}]}, postgresql={"instances": []}, gitlab={"instances": []})
    return c, runner.run_source(c, "media", wait_for_slot=1)


def test_files_export_skips_outside_links_and_special_files_and_records_it(tmp_path):
    src = tmp_path / "app" / "media"
    (src / "sub").mkdir(parents=True)
    (src / "a.txt").write_text("hello")
    (src / "sub" / "b.txt").write_text("world")
    secret = tmp_path / "outside.txt"
    secret.write_text("TOP SECRET")
    os.symlink(secret, src / "escape")
    os.symlink("a.txt", src / "inside")
    os.mkfifo(src / "pipe")
    c, eid = run_files(tmp_path, src)
    d = c.export_dir / "files" / "media" / eid
    m = json.loads((d / "manifest.json").read_text())
    import tarfile

    names = tarfile.open(d / "media.tar.gz").getnames()
    assert "media/a.txt" in names and "media/sub/b.txt" in names and "media/inside" in names
    assert "media/escape" not in names and "media/pipe" not in names
    assert not any(b"TOP SECRET" in tarfile.open(d / "media.tar.gz").extractfile(n).read() for n in names if tarfile.open(d / "media.tar.gz").getmember(n).isfile())
    assert m["consistency"]["type"] == "LIVE_FILE_COPY" and any("outside the approved path" in w for w in m["warnings"]) and any("FIFO" in w for w in m["warnings"])
    assert m["verification"]["restore_tested"] is False


def test_files_export_fails_on_an_unreadable_file_and_publishes_nothing(tmp_path):
    if os.geteuid() == 0:
        pytest.skip("root reads everything")
    src = tmp_path / "app" / "media"
    src.mkdir(parents=True)
    f = src / "locked"
    f.write_text("x")
    f.chmod(0)
    try:
        c = cfg_for(tmp_path, files={"sources": [{"id": "media", "path": str(src)}]}, postgresql={"instances": []}, gitlab={"instances": []})
        with pytest.raises(ExportError) as e:
            runner.run_source(c, "media", wait_for_slot=1)
        assert e.value.category == "unreadable_file"
        assert not list(c.export_dir.glob("files/media/*")) and not any(c.staging_dir.iterdir())  # nothing published, staging cleaned
        assert state.load(c.state_dir, "media")["last_failure"]["category"] == "unreadable_file"
    finally:
        f.chmod(0o600)


def test_files_source_that_is_a_symlink_or_missing_is_refused(tmp_path):
    real = tmp_path / "app" / "real"
    real.mkdir(parents=True)
    link = tmp_path / "app" / "link"
    os.symlink(real, link)
    c = cfg_for(tmp_path, files={"sources": [{"id": "media", "path": str(link)}]}, postgresql={"instances": []}, gitlab={"instances": []})
    with pytest.raises(ExportError, match="symbolic link"):
        runner.run_source(c, "media", wait_for_slot=1)
    c2 = cfg_for(tmp_path, files={"sources": [{"id": "media", "path": str(tmp_path / "app" / "nope")}]}, postgresql={"instances": []}, gitlab={"instances": []})
    with pytest.raises(ExportError, match="does not exist"):
        runner.run_source(c2, "media", wait_for_slot=1)


def test_single_file_source_and_disabled_and_unknown_sources(tmp_path):
    f = tmp_path / "app" / "compose.yml"
    f.parent.mkdir()
    f.write_text("services: {}")
    c, eid = run_files(tmp_path, f)
    assert (c.export_dir / "files" / "media" / eid / "media.tar.gz").is_file()
    with pytest.raises(ExportError, match="not configured"):
        runner.run_source(c, "nope")


# ------------------------------------------------------------------------------------------------ safety
def test_preflight_refuses_low_disk_and_storage_pressure(tmp_path, monkeypatch):
    src = tmp_path / "app" / "m"
    src.mkdir(parents=True)
    (src / "a").write_text("x")
    c = cfg_for(tmp_path, files={"sources": [{"id": "media", "path": str(src)}]}, postgresql={"instances": []}, gitlab={"instances": []}, limits={"min_free_disk_percent": 90})
    with pytest.raises(ExportError) as e:
        runner.run_source(c, "media", wait_for_slot=1)
    assert e.value.category == "low_disk"
    c2 = cfg_for(tmp_path, files={"sources": [{"id": "media", "path": str(src)}]}, postgresql={"instances": []}, gitlab={"instances": []}, retention={"minimum_age_hours": 72, "keep_last_successful": 3, "max_export_bytes": 1})
    run_files(tmp_path, src)  # one export exists (default limits)
    with pytest.raises(ExportError) as e2:
        runner.run_source(c2, "media", wait_for_slot=1)
    assert e2.value.category == "storage_pressure"
    assert len(list(c2.export_dir.glob("files/media/*"))) == 1  # the protected export was NOT deleted to make room


def test_a_second_run_of_the_same_source_does_not_overlap(tmp_path):
    c = cfg_for(tmp_path)
    with runner._flock(c.state_dir / "locks" / "source-sport-db.lock"):
        with pytest.raises(ExportError) as e:
            with runner._flock(c.state_dir / "locks" / "source-sport-db.lock"):
                pass
        assert e.value.category == "busy"


def test_secrets_are_redacted():
    assert "hunter2" not in redact("pg_dump: password=hunter2 failed", "hunter2")
    assert "abc" not in redact("PGPASSWORD=abc and token: abc")


# ------------------------------------------------------------------------------------------------ retention
def fake_export(root: Path, src: str, hours_ago: float, size: int = 10) -> str:
    t = datetime.now(UTC) - timedelta(hours=hours_ago)
    eid = t.strftime("%Y%m%dT%H%M%SZ") + "-" + os.urandom(4).hex()
    d = root / "postgresql" / src / eid
    d.mkdir(parents=True)
    (d / "manifest.json").write_text("{}")
    (d / "a.dump").write_bytes(b"x" * size)
    return eid


def test_retention_keeps_recent_and_last_n_and_deletes_only_what_is_both_old_and_surplus(tmp_path):
    c = cfg_for(tmp_path)
    c.export_dir.mkdir(parents=True)
    ids = {h: fake_export(c.export_dir, "sport-db", h) for h in (1, 10, 80, 100, 200, 300)}
    res = retention.apply(c)
    left = {p.name for p in (c.export_dir / "postgresql" / "sport-db").iterdir()}
    # keep_last_successful=3 -> 1h, 10h, 80h protected; minimum age 72h protects the first two as well; 100h, 200h, 300h are old AND surplus
    assert left == {ids[1], ids[10], ids[80]} and len(res["deleted"]) == 3


def test_retention_never_deletes_a_young_export_even_when_there_are_many(tmp_path):
    c = cfg_for(tmp_path)
    c.export_dir.mkdir(parents=True)
    for h in range(1, 9):
        fake_export(c.export_dir, "sport-db", h)
    assert retention.apply(c)["deleted"] == []  # extended central outage: everything is younger than minimum_age_hours


def test_retention_per_source_rule_and_pressure_flag(tmp_path):
    c = cfg_for(tmp_path)
    c.export_dir.mkdir(parents=True)
    for h in (1, 2, 3, 4):
        fake_export(c.export_dir, "sport-db", h, size=1000)
    c.retention.max_export_bytes = 500
    res = retention.apply(c)
    assert res["storage_pressure"] is True and res["deleted"] == []  # protected exports are reported, never silently deleted


def test_retention_dry_run_changes_nothing_and_cleans_interrupted_deletions(tmp_path):
    c = cfg_for(tmp_path)
    c.export_dir.mkdir(parents=True)
    for h in (100, 200, 300, 400, 500):
        fake_export(c.export_dir, "sport-db", h)
    assert len(retention.apply(c, dry_run=True)["deleted"]) == 2 and len(list((c.export_dir / "postgresql" / "sport-db").iterdir())) == 5
    leftover = c.export_dir / "postgresql" / "sport-db" / ".deleting-x"
    leftover.mkdir()
    assert retention.apply(c)["cleaned_partials"] == 1 and not leftover.exists()


def test_listing_ignores_unpublished_and_hidden_directories(tmp_path):
    c = cfg_for(tmp_path)
    c.export_dir.mkdir(parents=True)
    fake_export(c.export_dir, "sport-db", 1)
    (c.export_dir / "postgresql" / "sport-db" / ".tmp-partial").mkdir()
    (c.export_dir / "postgresql" / "sport-db" / "20260101T000000Z-deadbeef").mkdir()  # no manifest: not complete
    assert len(retention.list_exports(c.export_dir)) == 1


# ------------------------------------------------------------------------------------------------ status
def test_status_documents_are_sanitized(tmp_path):
    c = cfg_for(tmp_path)
    c.export_dir.mkdir(parents=True)
    fake_export(c.export_dir, "sport-db", 1)
    state.update(c.state_dir, "sport-db", last_status="failed", last_failure={"category": "pg_auth_failed", "at": "2026-01-01T00:00:00+00:00"}, last_error="password authentication failed for user backup_user SECRETDETAIL")
    status.write(c)
    text = "".join((c.export_dir / "status" / n).read_text() for n in ("inventory.json", "schedules.json", "health.json"))
    assert "SECRETDETAIL" not in text and "credential" not in text.lower() and str(tmp_path) not in text  # no raw errors, no credential names, no filesystem paths
    h = json.loads((c.export_dir / "status" / "health.json").read_text())
    s = next(x for x in h["sources"] if x["id"] == "sport-db")
    assert s["last_failure_category"] == "pg_auth_failed"
    inv = json.loads((c.export_dir / "status" / "inventory.json").read_text())
    assert next(x for x in inv["sources"] if x["id"] == "sport-db")["available_exports"] == 1
    assert not list((c.export_dir / "status").glob(".tmp-*"))  # written atomically


def test_systemd_units_are_generated_from_the_configuration_and_hardened(tmp_path):
    from bexport import systemd

    units = systemd.render(cfg_for(tmp_path))
    assert "backup-export-sport-db.timer" in units and "backup-export-gitlab-production.timer" not in units  # disabled sources get no timer
    t = units["backup-export-sport-db.timer"]
    assert "Persistent=true" in t and "RandomizedDelaySec=300" in t and "OnCalendar=*-*-* 00/6:00:00" in t
    s = units["backup-export-sport-db.service"]
    assert "NoNewPrivileges=yes" in s and "TimeoutStartSec=" in s and "ExecStart=/usr/local/sbin/backup-export run --source sport-db" in s
    assert not any("ExecStart" in v and "nc " in v for v in units.values())  # nothing listens on a network


# ------------------------------------------------------------------------------------------------ pg_restore --list
LISTING = """;
; Archive created at 2026-12-19 11:48:05 UTC
;     dbname: {db}
;     TOC Entries: {n}
;     Compression: gzip
;
; Selected TOC Entries:
;
{rows}"""


def test_listing_check_accepts_empty_databases_and_rejects_wrong_or_missing_headers():
    from bexport.providers.postgresql import check_listing

    assert check_listing(LISTING.format(db="empty", n=4, rows=""), "empty") == 0  # a real, empty database is valid
    assert check_listing(LISTING.format(db="app", n=9, rows="215; 1259 16385 TABLE public t sport\n"), "app") == 1
    with pytest.raises(ExportError, match="different database"):
        check_listing(LISTING.format(db="other", n=4, rows=""), "app")
    with pytest.raises(ExportError, match="header"):
        check_listing("garbage", "app")
    with pytest.raises(ExportError, match="header"):
        check_listing(LISTING.format(db="app", n=0, rows=""), "app")


# ------------------------------------------------------------------------------------------------ encryption (age), systemd, release
AGE_STUB = """#!/bin/sh
# stand-in for `age`: records the recipients and writes a recognisable ciphertext (the real tool is not installed in CI)
out=""; recips=""
while [ $# -gt 0 ]; do case "$1" in -r) recips="$recips $2"; shift 2;; -o) out="$2"; shift 2;; *) in="$1"; shift;; esac; done
printf 'AGE-ENCRYPTED recipients:%s\\n' "$recips" > "$out"; cat "$in" >> "$out"
"""
RECIPIENT = "age1" + "q" * 58


def test_encryption_marks_artifacts_and_never_publishes_plaintext(tmp_path, monkeypatch):
    stub = tmp_path / "bin" / "age"
    stub.parent.mkdir()
    stub.write_text(AGE_STUB)
    stub.chmod(0o755)
    monkeypatch.setenv("PATH", f"{stub.parent}:{os.environ['PATH']}")
    src = tmp_path / "app" / "m"
    src.mkdir(parents=True)
    (src / "a").write_text("SECRET-PLAINTEXT")
    c = cfg_for(tmp_path, files={"sources": [{"id": "media", "path": str(src)}]}, postgresql={"instances": []}, gitlab={"instances": []}, encryption={"enabled": True, "age_recipients": [RECIPIENT]})
    eid = runner.run_source(c, "media", wait_for_slot=1)
    d = c.export_dir / "files" / "media" / eid
    m = json.loads((d / "manifest.json").read_text())
    assert [a["name"] for a in m["artifacts"]] == ["media.tar.gz.age"] and m["artifacts"][0]["encrypted"] is True
    assert m["encryption"]["enabled"] is True and m["encryption"]["structure_verified_before_encryption"] is True and "recovery private key" in m["encryption"]["note"]
    assert not list(d.glob("*.tar.gz")) and sorted(p.name for p in d.iterdir()) == ["checksums.sha256", "manifest.json", "media.tar.gz.age"]  # no plaintext in the export tree
    import hashlib

    assert hashlib.sha256((d / "media.tar.gz.age").read_bytes()).hexdigest() == m["artifacts"][0]["sha256"]  # the checksum is of the ciphertext


def test_encryption_fails_closed_without_the_age_binary(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", "/nonexistent")
    src = tmp_path / "app" / "m"
    src.mkdir(parents=True)
    (src / "a").write_text("x")
    c = cfg_for(tmp_path, files={"sources": [{"id": "media", "path": str(src)}]}, postgresql={"instances": []}, gitlab={"instances": []}, encryption={"enabled": True, "age_recipients": [RECIPIENT]})
    with pytest.raises(ExportError) as e:
        runner.run_source(c, "media", wait_for_slot=1)
    assert e.value.category == "encryption_unavailable" and not list(c.export_dir.glob("files/media/*"))  # nothing is published unencrypted


def test_generated_systemd_units_pass_systemd_analyze_verify(tmp_path):
    import shutil
    import subprocess

    from bexport import systemd

    if not shutil.which("systemd-analyze"):
        pytest.skip("systemd-analyze not available")
    exe = Path(__file__).resolve().parents[1] / "backup-export"
    units = systemd.render(cfg_for(tmp_path), exe=str(exe))
    d = tmp_path / "units"
    d.mkdir()
    for n, t in units.items():
        (d / n).write_text(t)
    r = subprocess.run(["systemd-analyze", "verify", *[str(d / n) for n in units]], capture_output=True, text=True, timeout=60)
    problems = [ln for ln in (r.stdout + r.stderr).splitlines() if ln and not any(x in ln for x in ("docker.service", "network-online", "Failed to load", "marked executable"))]
    assert not [ln for ln in problems if "OnCalendar" in ln or "Unknown key" in ln or "Invalid" in ln or "Unknown section" in ln], problems


def test_release_package_is_reproducible_and_verifiable(tmp_path):
    import hashlib
    import subprocess

    root = Path(__file__).resolve().parents[1]
    outs = []
    for i in (1, 2):
        out = tmp_path / f"d{i}"
        r = subprocess.run(["bash", str(root / "release.sh"), str(out)], capture_output=True, text=True, timeout=120)
        assert r.returncode == 0, r.stderr
        outs.append(out)
    a, b = (next(o.glob("*.tar.gz")) for o in outs)
    assert hashlib.sha256(a.read_bytes()).hexdigest() == hashlib.sha256(b.read_bytes()).hexdigest()  # byte-identical: anyone can rebuild and compare
    assert subprocess.run(["sha256sum", "-c", a.name + ".sha256"], cwd=a.parent, capture_output=True).returncode == 0
    import tarfile

    names = tarfile.open(a).getnames()
    assert any(n.endswith("/install.sh") for n in names) and any(n.endswith("/bexport/runner.py") for n in names) and not any("tests" in n or "__pycache__" in n for n in names)


# ------------------------------------------------------------------------------------------------ permissions of the export tree
def test_permission_modes_are_strict_only_when_they_can_be_applied():
    from bexport import perms

    dmode, fmode, gid = perms.modes("no-such-group-xyz")
    assert (dmode, fmode, gid) == (0o755, 0o644, None)  # not root / no group: falls back, and doctor reports it
    assert perms.DIR_STRICT == 0o750 and perms.FILE_STRICT == 0o640 and not perms.DIR_STRICT & 0o007 and not perms.FILE_STRICT & 0o007


def test_doctor_finds_paths_any_local_user_can_read(tmp_path):
    from bexport import doctor

    root = tmp_path / "exports"
    (root / "a").mkdir(parents=True)
    f = root / "a" / "x.dump"
    f.write_text("d")
    for p in (root, root / "a"):
        p.chmod(0o750)
    f.chmod(0o640)
    assert doctor.world_accessible(root) == []
    f.chmod(0o644)
    assert doctor.world_accessible(root) == [str(f)]
    (root / "a").chmod(0o751)
    assert str(root / "a") in doctor.world_accessible(root)


def test_a_trailing_newline_is_not_part_of_an_identifier():
    from bexport import config as c

    for rx, ok in ((c.ID_RE, "abc"), (c.NAME_RE, "a.b"), (c.CRED_RE, "cred")):
        assert rx.match(ok) and not rx.match(ok + "\n")
    d = raw()
    d["postgresql"]["instances"][0]["username"] = "backup\n"
    with pytest.raises(config.ConfigError):
        config.parse(d)


def test_release_is_identical_wherever_the_output_goes_and_never_contains_itself(tmp_path):
    """Regression: writing the archive inside the tree being archived made the second build differ (it contained the first build's directory)."""
    import hashlib
    import shutil
    import subprocess

    root = Path(__file__).resolve().parents[1]
    inside = root / "dist-test-a"
    inside2 = root / "dist-test-b"
    try:
        sums = []
        for out in (inside, inside2, tmp_path / "outside"):
            r = subprocess.run(["bash", str(root / "release.sh"), str(out)], capture_output=True, text=True, timeout=120, cwd=tmp_path)
            assert r.returncode == 0, r.stderr
            sums.append(hashlib.sha256(next(out.glob("*.tar.gz")).read_bytes()).hexdigest())
        assert len(set(sums)) == 1, sums  # inside the tree, in a second directory inside the tree, outside: all byte-identical
        import tarfile

        assert not any("dist" in n for n in tarfile.open(next(inside2.glob("*.tar.gz"))).getnames())
        rel = subprocess.run(["bash", str(root / "release.sh"), "relative-out"], capture_output=True, text=True, timeout=120, cwd=tmp_path)
        assert rel.returncode == 0 and (tmp_path / "relative-out").is_dir()  # a relative output directory is relative to where YOU run it
    finally:
        shutil.rmtree(inside, ignore_errors=True)
        shutil.rmtree(inside2, ignore_errors=True)


# ------------------------------------------------------------------------------------------------ one writable mount for publication
def test_units_make_one_shared_parent_writable_so_the_publication_rename_stays_on_one_mount(tmp_path):
    """Regression (seen on a real server): separate ReadWritePaths entries are separate mounts and rename(2) failed with EXDEV."""
    from bexport import systemd

    units = systemd.render(cfg_for(tmp_path))
    paths = {ln.split("=", 1)[1] for u in units.values() for ln in u.splitlines() if ln.startswith("ReadWritePaths=")}
    assert paths == {str(tmp_path)}  # exactly ONE path, the parent of exports, staging and state
    assert all(len(p.split()) == 1 for p in paths)


def test_units_refuse_a_layout_without_a_dedicated_parent(tmp_path):
    from bexport import systemd

    c = cfg_for(tmp_path)
    c.export_dir, c.staging_dir, c.state_dir = Path("/var/lib/a/exports"), Path("/var/lib/b/staging"), Path("/var/lib/c/state")
    with pytest.raises(ValueError, match="one dedicated directory"):
        systemd.render(c)
    c.export_dir, c.staging_dir, c.state_dir = Path("/var/lib/backup-export/sftp-root/exports"), Path("/var/lib/backup-export/private-staging"), Path("/var/lib/backup-export/state")
    assert "ReadWritePaths=/var/lib/backup-export\n" in systemd.render(c)["backup-export-sport-db.service"]


def test_a_cross_mount_rename_is_reported_with_the_fix_and_publishes_nothing(tmp_path, monkeypatch):
    import errno

    exp = tmp_path / "sftp-root" / "exports"
    exp.mkdir(parents=True)
    st, arts = staged(tmp_path, {"a.dump": b"x"})
    real = os.rename

    def exdev(a, b):
        if str(a) == str(st):
            raise OSError(errno.EXDEV, "Invalid cross-device link")
        return real(a, b)

    monkeypatch.setattr(os, "rename", exdev)
    with pytest.raises(ExportError) as e:
        publish.publish(st, exp, "postgresql", "src", st.name, manifest_for(st, arts, st.name))
    assert e.value.category == "publish_cross_mount" and "render-systemd" in str(e.value)
    assert not (exp / "postgresql" / "src" / st.name).exists()


# ------------------------------------------------------------------------------------------------ enabled flag on every kind of source, disabled-source behaviour
def test_every_source_kind_supports_enabled_and_a_disabled_one_is_reported_not_failed(tmp_path):
    d = raw()
    d["files"]["sources"][0]["enabled"] = False
    d["postgresql"]["instances"][0]["enabled"] = False
    c = config.parse(d)
    assert c.files[0].enabled is False and c.postgresql[0].enabled is False and c.files[1].enabled is True
    c2 = cfg_for(tmp_path, files={"sources": [{"id": "media", "enabled": False, "path": str(tmp_path / "app" / "m")}]}, postgresql={"instances": []}, gitlab={"instances": []})
    with pytest.raises(ExportError) as e:
        runner.run_source(c2, "media", wait_for_slot=1)
    assert e.value.category == "disabled" and "enabled: false" in str(e.value) and "Nothing failed" in str(e.value)
    assert state.load(c2.state_dir, "media").get("last_failure") is None  # a disabled source is not a failed source: nothing is recorded
    from bexport import doctor

    res = doctor._configuration(c2, None)
    assert any(r.status == "WARN" and "DISABLED" in r.name for r in res) and not any(r.status == "FAIL" for r in res)


def test_the_probe_creates_its_directories_with_the_export_tree_permissions_and_leaves_no_trace(tmp_path, monkeypatch):
    """Regression: the probe (run by the doctor/installer) left default-umask directories in the export tree, visible to other local users."""
    from bexport import perms, publish

    applied: list[str] = []
    real = perms.apply
    monkeypatch.setattr(perms, "apply", lambda p, *, is_dir, name=perms.GROUP: (applied.append(str(p)), real(p, is_dir=is_dir, name=name))[1])
    exp, stg = tmp_path / "sftp-root" / "exports", tmp_path / "staging"
    res = publish.probe(exp, stg, "files", "media")
    assert res["result"] == "atomic rename works"
    assert str(exp / "files" / "media") in applied and str(exp / "files") in applied and str(exp) in applied
    assert [p.name for p in (exp / "files" / "media").iterdir()] == [] and not list(stg.iterdir())  # no probe directory left behind, in either place
    assert retention.list_exports(exp) == []  # and it is never an export


def test_probe_reports_permission_problems_with_a_stable_code(tmp_path):
    if os.geteuid() == 0:
        pytest.skip("root ignores permissions")
    from bexport import publish

    exp = tmp_path / "exports"
    exp.mkdir()
    exp.chmod(0o500)
    try:
        with pytest.raises(ExportError) as e:
            publish.probe(exp, tmp_path / "staging", "files", "media")
        assert e.value.category == "publish_permission"
    finally:
        exp.chmod(0o700)


def test_concurrent_publication_of_the_same_export_id_has_one_winner_and_never_a_partial_export(tmp_path):
    import threading

    exp = tmp_path / "exports"
    exp.mkdir()
    results: list[str] = []
    eid = "20261221T000000Z-aaaaaaaa"
    stagings = []
    for i in range(6):
        st = tmp_path / "staging" / f"s{i}"
        st.mkdir(parents=True, mode=0o700)
        (st / "a.dump").write_bytes(b"x" * (1000 + i))
        arts = [Artifact("a.dump", st / "a.dump", "database_dump")]
        stagings.append((st, manifest_for(st, arts, eid)))
    seen_partial: list[str] = []
    stop = threading.Event()

    def watcher():
        while not stop.is_set():
            d = exp / "files" / "src" / eid
            if d.exists() and not (d / "manifest.json").exists():
                seen_partial.append("directory visible without a manifest")

    t = threading.Thread(target=watcher)
    t.start()

    def go(st, m):
        try:
            publish.publish(st, exp, "files", "src", eid, m)
            results.append("ok")
        except ExportError as e:
            results.append(e.category)
        except OSError:
            results.append("oserror")

    ths = [threading.Thread(target=go, args=a) for a in stagings]
    [x.start() for x in ths]
    [x.join() for x in ths]
    stop.set()
    t.join()
    assert results.count("ok") == 1, results
    assert set(results) <= {"ok", "publish_exists", "oserror"}
    assert not seen_partial
    final = exp / "files" / "src" / eid
    assert sorted(p.name for p in final.iterdir()) == ["a.dump", "checksums.sha256", "manifest.json"]  # complete, one winner's files only


def test_a_failed_run_leaves_no_staging_directory_and_no_export(tmp_path, monkeypatch):
    from bexport import publish as pub

    src = tmp_path / "app" / "m"
    src.mkdir(parents=True)
    (src / "a").write_text("x")
    c = cfg_for(tmp_path, files={"sources": [{"id": "media", "path": str(src)}]}, postgresql={"instances": []}, gitlab={"instances": []})

    def boom(*a, **k):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(pub.os, "rename", boom)
    with pytest.raises(ExportError) as e:
        runner.run_source(c, "media", wait_for_slot=1)
    assert e.value.category in ("internal", "publish_probe_failed", "publish_permission")
    assert not list(c.staging_dir.glob("2*")) and retention.list_exports(c.export_dir) == []  # no half export, and the private staging was cleaned


def test_insufficient_space_is_refused_before_any_work_using_the_last_export_size(tmp_path):
    src = tmp_path / "app" / "m"
    src.mkdir(parents=True)
    (src / "a").write_text("x")
    c = cfg_for(tmp_path, files={"sources": [{"id": "media", "path": str(src)}]}, postgresql={"instances": []}, gitlab={"instances": []})
    state.update(c.state_dir, "media", last_success={"export_id": "20261221T000000Z-aaaaaaaa", "at": "2026-12-21T00:00:00+00:00", "bytes": 10**15})
    with pytest.raises(ExportError) as e:
        runner.run_source(c, "media", wait_for_slot=1)
    assert e.value.category == "low_disk" and "last export" in str(e.value)
    assert not list(c.export_dir.glob("files/media/2*")) and not list(c.staging_dir.glob("2*"))


def test_every_error_code_raised_in_the_code_is_in_the_registry():
    import re as _re

    from bexport import errors

    root = Path(__file__).resolve().parents[1] / "bexport"
    used = set()
    for f in root.rglob("*.py"):
        used |= set(_re.findall(r'ExportError\(\s*"([a-z_]+)"', f.read_text()))
    assert used - {"timeout"} <= set(errors.CODES) | {"timeout"}, sorted(used - set(errors.CODES))
    assert set(errors.CODES) >= used
    assert all(errors.docs_url(c).endswith(f"section={c}") for c in errors.CODES)


def test_gitlab_backup_path_is_configurable_and_validated():
    d = raw()
    d["gitlab"]["instances"][0]["backup_path"] = "/data/backups"
    assert config.parse(d).gitlab[0].backup_path == "/data/backups"
    assert config.parse(raw()).gitlab[0].backup_path == "/var/opt/gitlab/backups"
    for bad in ("relative", "/data/../etc", "/x\ny"):
        d["gitlab"]["instances"][0]["backup_path"] = bad
        with pytest.raises(config.ConfigError, match="backup_path"):
            config.parse(d)
