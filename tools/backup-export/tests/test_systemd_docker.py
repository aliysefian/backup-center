"""The toolkit under REAL systemd (BC_DOCKER_TESTS=1): a privileged container whose PID 1 is systemd (image bxit-systemd:1, built here once, needs network).

Reproduces the production failure (separate ReadWritePaths entries are separate mounts: rename(2) fails with EXDEV although it is one disk), proves the
preflight finds it BEFORE any expensive work, and walks the documented workflow with the exact commands the toolkit prints. Never run against production."""

from __future__ import annotations

import os
import subprocess
import uuid
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(os.environ.get("BC_DOCKER_TESTS") != "1", reason="set BC_DOCKER_TESTS=1")
TOOLKIT = Path(__file__).resolve().parents[1]
IMAGE = "bxit-systemd:1"
DOCKERFILE = """FROM ubuntu:24.04
ENV container=docker DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends systemd systemd-sysv dbus openssh-server openssh-client python3 python3-yaml sudo ca-certificates tar util-linux passwd procps iproute2 && rm -rf /var/lib/apt/lists/*
RUN systemctl mask getty.target console-getty.service systemd-logind.service
STOPSIGNAL SIGRTMIN+3
CMD ["/sbin/init"]
"""
CONFIG = """version: 1
server_id: sd-test
files:
  sources:
    - {id: media, path: /srv/app/media, schedule: {on_calendar: "*-*-* 03:30:00", expected_interval_hours: 24}}
    - {id: docs, path: /srv/app/docs}
retention: {minimum_age_hours: 72, keep_last_successful: 3}
"""


def sh(*a: str, check: bool = True, timeout: int = 600, stdin: str | None = None) -> subprocess.CompletedProcess:
    r = subprocess.run(list(a), capture_output=True, text=True, timeout=timeout, input=stdin)
    if check and r.returncode:
        raise RuntimeError(f"{' '.join(a[:6])}: {(r.stdout + r.stderr)[-800:]}")
    return r


def dx(ct: str, script: str, check: bool = True) -> subprocess.CompletedProcess:
    return sh("docker", "exec", ct, "bash", "-c", script, check=check)


@pytest.fixture(scope="module")
def sd(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("sd")
    if sh("docker", "image", "inspect", IMAGE, check=False).returncode:
        subprocess.run(["docker", "build", "-q", "-t", IMAGE, "-"], input=DOCKERFILE, text=True, capture_output=True, check=True, timeout=900)
    name = f"bxit-sd-{uuid.uuid4().hex[:6]}"
    sh("docker", "run", "-d", "--name", name, "--privileged", "--cgroupns=host", "-v", "/sys/fs/cgroup:/sys/fs/cgroup:rw", "--tmpfs", "/run", "--tmpfs", "/run/lock", IMAGE)
    try:
        for _ in range(60):
            if dx(name, "systemctl is-system-running", check=False).stdout.strip() in ("running", "degraded"):
                break
            subprocess.run(["sleep", "1"])
        key = tmp / "k"
        sh("ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key))
        sh("docker", "cp", str(TOOLKIT), f"{name}:/src")
        sh("docker", "cp", f"{key}.pub", f"{name}:/tmp/k.pub")
        dx(name, "mkdir -p /srv/app/media /srv/app/docs && head -c 300000 /dev/urandom > /srv/app/media/blob && echo hi > /srv/app/docs/a.txt && systemctl enable --now ssh")
        out = dx(name, "cd /src && ./install.sh --pubkey-file /tmp/k.pub 2>&1", check=False)
        assert out.returncode == 0, out.stdout
        sh("docker", "exec", "-i", name, "bash", "-c", "cat > /etc/backup-export/config.yaml", stdin=CONFIG)
        yield name
    finally:
        subprocess.run(["docker", "rm", "-f", "-v", name], capture_output=True)


def test_a_disabled_source_is_named_before_anything_runs_and_is_not_a_failure(sd):
    dx(sd, "sed -i 's/{id: docs, path: \\/srv\\/app\\/docs}/{id: docs, enabled: false, path: \\/srv\\/app\\/docs}/' /etc/backup-export/config.yaml")
    v = dx(sd, "backup-export validate-config 2>&1")
    assert "docs" in v.stdout and "DISABLED" in v.stdout and "media" in v.stdout and "enabled" in v.stdout and "1 source(s) disabled: docs" in v.stdout
    r = dx(sd, "backup-export run --source docs 2>&1", check=False)
    assert r.returncode == 1 and "disabled" in r.stdout and "enabled: false" in r.stdout and "troubleshooting-export?section=disabled" in r.stdout
    assert dx(sd, "backup-export list").stdout.strip() == ""  # nothing was attempted
    a = dx(sd, "backup-export run --provider files --source-not-used 2>&1", check=False)  # an unknown flag is an argparse error, not a crash
    assert a.returncode == 2
    allr = dx(sd, "backup-export run --all 2>&1")
    assert "skipping docs: disabled" in allr.stdout and "Export " in allr.stdout and "[7/7] Publishing" in allr.stdout
    dx(sd, "sed -i 's/{id: docs, enabled: false,/{id: docs,/' /etc/backup-export/config.yaml && rm -rf /var/lib/backup-export/sftp-root/exports/files/* /var/lib/backup-export/state/sources")


def test_the_production_failure_is_reproduced_found_by_preflight_before_any_work_and_fixed_by_rendering_again(sd):
    # the OLD layout: one ReadWritePaths entry per directory = three separate mounts inside the service
    old = """[Unit]
Description=old-style unit

[Service]
Type=oneshot
ExecStart=/usr/local/sbin/backup-export run --source media
NoNewPrivileges=yes
PrivateTmp=yes
ProtectSystem=strict
ProtectHome=read-only
ReadWritePaths=/var/lib/backup-export/sftp-root /var/lib/backup-export/private-staging /var/lib/backup-export/state
"""
    sh("docker", "exec", "-i", sd, "bash", "-c", "cat > /etc/systemd/system/backup-export-media.service", stdin=old)
    dx(sd, "systemctl daemon-reload; rm -f /var/lib/backup-export/state/sources/media.json")
    r = dx(sd, "systemctl start backup-export-media.service", check=False)
    assert r.returncode != 0
    log = dx(sd, "journalctl -u backup-export-media.service --no-pager -o cat").stdout
    # found in stage 2, i.e. before the archive was even started
    assert "[2/7] Checking disk space and publication compatibility" in log and "publish_cross_mount" in log and "[4/7]" not in log, log
    assert "troubleshooting-export?section=publish_cross_mount" in log
    assert dx(sd, "backup-export list").stdout.strip() == ""
    # the doctor says so, with the action, and names the failing check
    doc = dx(sd, "backup-export doctor --source media --no-sshd 2>&1", check=False)
    assert doc.returncode == 1
    assert "[FAIL] media: one writable path in the unit" in doc.stdout and "[FAIL] media: atomic publication inside the systemd sandbox" in doc.stdout
    assert "[PASS] media: atomic publication works in this shell" in doc.stdout  # a plain shell hides the problem: that is why the sandbox test exists
    # render again: ONE shared writable parent
    rr = dx(sd, "backup-export render-systemd 2>&1")
    assert "sudo systemctl enable --now backup-export-media.timer" in rr.stdout and "systemctl list-timers 'backup-export-*'" in rr.stdout
    assert "ReadWritePaths=/var/lib/backup-export\n" in dx(sd, "cat /etc/systemd/system/backup-export-media.service").stdout
    doc2 = dx(sd, "systemctl daemon-reload; backup-export doctor --source media --no-sshd 2>&1", check=False)
    assert "[PASS] media: one writable path in the unit" in doc2.stdout and "[PASS] media: atomic publication inside the systemd sandbox" in doc2.stdout


def test_the_printed_commands_work_verbatim_and_the_scheduled_run_publishes_with_stage_logging(sd):
    dx(sd, "rm -f /var/lib/backup-export/state/sources/media.json")
    out = dx(sd, "backup-export render-systemd 2>&1").stdout
    cmds = [ln.strip().split("   #")[0].strip() for ln in out.splitlines() if ln.strip().startswith(("sudo systemctl", "systemctl list-timers"))]
    assert cmds[0] == "sudo systemctl daemon-reload" and "enable --now" in cmds[1]
    for c in cmds[:3]:
        dx(sd, c.replace("sudo ", "") + " >/dev/null")  # enable --now (timers) and list-timers: exactly as printed
    timers = dx(sd, "systemctl list-timers 'backup-export-*' --no-pager").stdout
    assert "backup-export-media.timer" in timers and "backup-export-retention.timer" in timers and "backup-export-status.timer" in timers
    assert "backup-export-gitlab" not in timers  # no unit for a name that is not in the configuration
    # enabling a timer did not run a backup
    assert dx(sd, "backup-export list").stdout.strip() == ""
    dx(sd, "systemctl start backup-export-media.service")  # the same under the real sandbox
    log = dx(sd, "journalctl -u backup-export-media.service --no-pager -o cat").stdout
    for n in range(1, 8):
        assert f"[{n}/7]" in log, log
    assert "Backup generation AND publication are complete; Backup Center has not imported it yet" in log
    listing = dx(sd, "backup-export list").stdout.split()
    assert listing[0] == "media" and listing[1][:2] == "20"
    exp = f"/var/lib/backup-export/sftp-root/exports/files/media/{listing[1]}"
    assert dx(sd, f"stat -c '%a %U:%G' {exp} {exp}/manifest.json").stdout.split() == ["750", "root:backup-export", "640", "root:backup-export"]
    assert dx(sd, f"cd {exp} && sha256sum -c checksums.sha256 >/dev/null && echo ok").stdout.strip() == "ok"
    sched = dx(sd, "backup-export schedule").stdout
    assert "backup-export-media.service" in sched and "backup-export-media.timer" in sched and "enabled/active" in sched
    st = dx(sd, "cat /var/lib/backup-export/sftp-root/exports/status/health.json").stdout
    assert '"last_status": "success"' in st and "current_stage" not in st.replace('"current_stage": null', "")


def test_doctor_groups_results_by_area_and_exit_code_follows_failures_only(sd):
    r = dx(sd, "backup-export doctor 2>&1", check=False)
    for area in ("== Installation ==", "== Configuration ==", "== Providers ==", "== SSH security ==", "== Filesystem ==", "== Publication ==", "== systemd ==", "== Storage ==", "== Scheduling =="):
        assert area in r.stdout, area
    assert r.returncode == 0 and "0 failed" in r.stdout, r.stdout
    for line in r.stdout.splitlines():
        if line.startswith("["):
            assert line.split("]")[0] in ("[PASS", "[WARN", "[FAIL", "[SKIP")
    # a warning does not fail the run
    dx(sd, "systemctl disable --now backup-export-media.timer >/dev/null 2>&1")
    w = dx(sd, "backup-export doctor --source media --no-sshd 2>&1", check=False)
    assert w.returncode == 0 and "[WARN] media: timer enabled and active" in w.stdout and "Action: sudo systemctl enable --now backup-export-media.timer" in w.stdout
    dx(sd, "systemctl enable --now backup-export-media.timer >/dev/null 2>&1")


def test_the_unit_names_in_the_output_come_from_the_configured_source_ids_only(sd):
    dx(sd, "sed -i 's/{id: media,/{id: photos-main,/' /etc/backup-export/config.yaml")
    try:
        out = dx(sd, "backup-export render-systemd 2>&1").stdout
        assert "backup-export-photos-main.timer" in out and "backup-export-media.timer" not in out.split("Nothing is enabled yet")[1]
        assert dx(sd, "test -f /etc/systemd/system/backup-export-photos-main.service && echo yes").stdout.strip() == "yes"
    finally:
        dx(sd, "sed -i 's/{id: photos-main,/{id: media,/' /etc/backup-export/config.yaml && backup-export render-systemd >/dev/null && rm -f /etc/systemd/system/backup-export-photos-main.* && systemctl daemon-reload")


# ------------------------------------------------------------------------------------------------ upgrading a REAL existing installation
def _old_release(tag: str, dest: Path) -> Path:
    """The toolkit exactly as released under a tag (git archive), not a re-creation of it."""
    repo = TOOLKIT.parents[1]
    if subprocess.run(["git", "-C", str(repo), "rev-parse", "--verify", "-q", tag], capture_output=True).returncode:  # noqa: S603, S607
        pytest.skip(f"tag {tag} is not available in this checkout")
    dest.mkdir(parents=True)
    arc = subprocess.run(["git", "-C", str(repo), "archive", f"{tag}:tools/backup-export"], capture_output=True, check=True).stdout  # noqa: S603, S607
    subprocess.run(["tar", "-x", "-C", str(dest)], input=arc, check=True)  # noqa: S603, S607
    return dest


def test_upgrading_the_released_1_0_0_reproduces_its_failure_keeps_everything_and_fixes_it(tmp_path):
    old = _old_release("export-v1.0.0", tmp_path / "old")
    if sh("docker", "image", "inspect", IMAGE, check=False).returncode:
        pytest.skip("image not built yet (run the other tests of this module first)")
    name = f"bxit-up-{uuid.uuid4().hex[:6]}"
    sh("docker", "run", "-d", "--name", name, "--privileged", "--cgroupns=host", "-v", "/sys/fs/cgroup:/sys/fs/cgroup:rw", "--tmpfs", "/run", "--tmpfs", "/run/lock", IMAGE)
    try:
        for _ in range(60):
            if dx(name, "systemctl is-system-running", check=False).stdout.strip() in ("running", "degraded"):
                break
            subprocess.run(["sleep", "1"])  # noqa: S603, S607
        key = tmp_path / "k"
        sh("ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key))
        sh("docker", "cp", str(old), f"{name}:/old")
        sh("docker", "cp", str(TOOLKIT), f"{name}:/new")
        sh("docker", "cp", f"{key}.pub", f"{name}:/tmp/k.pub")
        dx(name, "mkdir -p /srv/app/media && head -c 400000 /dev/urandom > /srv/app/media/blob && systemctl enable --now ssh")
        assert dx(name, "cd /old && ./install.sh --pubkey-file /tmp/k.pub 2>&1", check=False).returncode == 0
        assert dx(name, "backup-export --version").stdout.strip() == "1.0.0"
        sh("docker", "exec", "-i", name, "bash", "-c", "cat > /etc/backup-export/config.yaml", stdin=CONFIG.replace("    - {id: docs, path: /srv/app/docs}\n", ""))
        dx(name, "backup-export render-systemd >/dev/null && systemctl daemon-reload")
        # 1.0.0's own units: the real production failure, under the real sandbox, AFTER the work was done
        r = dx(name, "systemctl start backup-export-media.service", check=False)
        log = dx(name, "journalctl -u backup-export-media.service --no-pager -o cat").stdout
        assert r.returncode != 0 and "Invalid cross-device link" in log and "OSError" in log, log
        # a manual run (no sandbox) works and leaves a real export that must survive the upgrade
        e1 = dx(name, "backup-export run --source media 2>/dev/null").stdout.strip().splitlines()[-1]
        before = dx(name, "cd /var/lib/backup-export/sftp-root/exports/files/media/" + e1 + " && sha256sum * | sha256sum; sha256sum /etc/backup-export/config.yaml /etc/ssh/authorized_keys/backup-export").stdout
        # upgrade exactly as documented
        up = dx(name, "cd /new && ./install.sh 2>&1", check=False)
        assert up.returncode == 0, up.stdout
        assert "backup-export validate-config" in up.stdout and "render-systemd" in up.stdout and "do not create it by hand" in up.stdout
        assert dx(name, "backup-export --version").stdout.strip() == "1.1.0"
        after = dx(name, "cd /var/lib/backup-export/sftp-root/exports/files/media/" + e1 + " && sha256sum * | sha256sum; sha256sum /etc/backup-export/config.yaml /etc/ssh/authorized_keys/backup-export").stdout
        assert after == before  # the export, the configuration and the key were not touched
        # the OLD unit is still there: the new doctor says so and says how to fix it
        doc = dx(name, "backup-export doctor --source media --no-sshd 2>&1", check=False)
        assert doc.returncode == 1 and "[FAIL] media: one writable path in the unit" in doc.stdout and "[FAIL] media: atomic publication inside the systemd sandbox" in doc.stdout
        # and the new preflight refuses to start the long work under that unit
        r2 = dx(name, "systemctl start backup-export-media.service", check=False)
        log2 = dx(name, "journalctl -u backup-export-media.service --since '-1min' --no-pager -o cat").stdout
        assert r2.returncode != 0 and "publish_cross_mount" in log2 and "[4/7]" not in log2
        # regenerate the units as the upgrade notes say
        dx(name, "backup-export render-systemd >/dev/null && systemctl daemon-reload")
        assert dx(name, "backup-export doctor --source media --no-sshd 2>&1", check=False).returncode == 0
        dx(name, "systemctl start backup-export-media.service")
        listed = dx(name, "backup-export list").stdout.split()
        assert listed.count("media") == 2 and e1 in listed  # the old export AND a new one
    finally:
        subprocess.run(["docker", "rm", "-f", "-v", name], capture_output=True)  # noqa: S603, S607
