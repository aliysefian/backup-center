"""Behavioural security tests against a REAL sshd in a disposable container (BC_DOCKER_TESTS=1; builds/reuses the image bxit-sshd:1, needs network once).

The attacker model: someone holding the export private key (a fully compromised Backup Center). Every attempt below uses the real key against the
real sshd with strict host-key checking. The second sshd runs WITHOUT `internal-sftp -R` to prove the filesystem permissions stand on their own.
Never run against production."""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import time
import uuid
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(os.environ.get("BC_DOCKER_TESTS") != "1", reason="set BC_DOCKER_TESTS=1")
TOOLKIT = Path(__file__).resolve().parents[1]
IMAGE = "bxit-sshd:1"
DOCKERFILE = """FROM ubuntu:24.04
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends openssh-server openssh-client python3 python3-yaml sudo ca-certificates tar util-linux passwd procps iproute2 && rm -rf /var/lib/apt/lists/*
"""
CONFIG = """version: 1
server_id: sec-test
export: {directory: /var/lib/backup-export/sftp-root/exports, staging_directory: /var/lib/backup-export/private-staging, state_directory: /var/lib/backup-export/state, credentials_directory: /etc/backup-export/credentials}
files:
  sources:
    - {id: media, path: /srv/app/media}
retention: {minimum_age_hours: 72, keep_last_successful: 3}
"""


def sh(*a: str, check: bool = True, timeout: int = 300, stdin: str | None = None) -> subprocess.CompletedProcess:
    r = subprocess.run(list(a), capture_output=True, text=True, timeout=timeout, input=stdin)  # noqa: S603
    if check and r.returncode:
        raise RuntimeError(f"{' '.join(a[:6])}: {(r.stdout + r.stderr)[-600:]}")
    return r


def dx(ct: str, script: str, check: bool = True) -> subprocess.CompletedProcess:
    return sh("docker", "exec", ct, "bash", "-c", script, check=check)


@pytest.fixture(scope="module")
def box(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("sec")
    if sh("docker", "image", "inspect", IMAGE, check=False).returncode:
        sh("docker", "build", "-q", "-t", IMAGE, "-", timeout=900, stdin=DOCKERFILE) if False else subprocess.run(["docker", "build", "-q", "-t", IMAGE, "-"], input=DOCKERFILE, text=True, capture_output=True, check=True, timeout=900)  # noqa: S603, S607
    name = f"bxit-sec-{uuid.uuid4().hex[:6]}"
    sh("docker", "run", "-d", "--name", name, IMAGE, "sleep", "3600")
    try:
        key = tmp / "key"
        sh("ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key))
        sh("docker", "cp", str(TOOLKIT), f"{name}:/src")
        sh("docker", "cp", f"{key}.pub", f"{name}:/tmp/export.pub")
        # an unrelated administrator who must keep working
        dx(name, "useradd -m -s /bin/bash admin1 && mkdir -p /home/admin1/.ssh && chmod 700 /home/admin1/.ssh")
        akey = tmp / "admin_key"
        sh("ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(akey))
        sh("docker", "cp", f"{akey}.pub", f"{name}:/home/admin1/.ssh/authorized_keys")
        dx(name, "chown -R admin1:admin1 /home/admin1/.ssh && chmod 600 /home/admin1/.ssh/authorized_keys")
        dx(name, "mkdir -p /srv/app/media && head -c 200000 /dev/urandom > /srv/app/media/blob.bin && echo hello > /srv/app/media/a.txt")
        out = dx(name, "cd /src && ./install.sh --pubkey-file /tmp/export.pub 2>&1", check=False)
        assert out.returncode == 0, out.stdout + out.stderr
        sh("docker", "exec", "-i", name, "bash", "-c", "cat > /etc/backup-export/config.yaml", stdin=CONFIG)
        eid = dx(name, "backup-export run --source media").stdout.strip().splitlines()[-1]
        dx(name, "echo 'TOP-SECRET-DB-PASSWORD' > /etc/backup-export/credentials/db && chmod 600 /etc/backup-export/credentials/db && echo STAGED > /var/lib/backup-export/private-staging/x")
        dx(name, "mkdir -p /run/sshd && ssh-keygen -A && /usr/sbin/sshd")
        # a second sshd WITHOUT -R, to test the filesystem permissions independently
        dx(name, "sed 's/internal-sftp -R /internal-sftp /' /etc/ssh/sshd_config.d/50-backup-export.conf > /tmp/norw.conf && printf 'Port 2222\\nHostKey /etc/ssh/ssh_host_ed25519_key\\nUsePAM yes\\n' > /tmp/second.conf && cat /tmp/norw.conf >> /tmp/second.conf && /usr/sbin/sshd -f /tmp/second.conf")
        ip = sh("docker", "inspect", "-f", "{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}", name).stdout.strip()
        kh = tmp / "known_hosts"
        for _ in range(20):
            scan = sh("ssh-keyscan", "-t", "ed25519", ip, check=False).stdout
            if scan.strip():
                kh.write_text(scan)
                break
            time.sleep(1)
        yield {"ct": name, "ip": ip, "key": key, "akey": akey, "kh": kh, "eid": eid, "tmp": tmp}
    finally:
        subprocess.run(["docker", "rm", "-f", "-v", name], capture_output=True)  # noqa: S603, S607


def opts(b, port: int = 22, key: str = "key") -> list[str]:
    return ["-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes", "-o", f"UserKnownHostsFile={b['kh']}", "-o", "GlobalKnownHostsFile=/dev/null", "-o", "IdentitiesOnly=yes", "-o", "ConnectTimeout=10",
            "-i", str(b[key]), "-o", f"Port={port}"]  # fmt: skip


def sftp(b, commands: str, port: int = 22) -> subprocess.CompletedProcess:
    return subprocess.run(["sftp", "-q", *opts(b, port), "-b", "-", f"backup-export@{b['ip']}"], input=commands, capture_output=True, text=True, timeout=60)  # noqa: S603, S607


def tree_digest(b) -> str:
    return dx(b["ct"], "cd /var/lib/backup-export/sftp-root && find . -printf '%p %s %m %u %T@\\n' | sort | sha256sum").stdout.strip()


def ssh(b, *flags: str, cmd: str | None = None, port: int = 22, user: str = "backup-export", key: str = "key") -> subprocess.CompletedProcess:
    """flags go BEFORE the host, the remote command AFTER it (a command placed before the host would be taken for the host name)."""
    return subprocess.run(["ssh", *opts(b, port, key), *flags, f"{user}@{b['ip']}", *([cmd] if cmd else [])], capture_output=True, text=True, timeout=60)  # noqa: S603, S607


def test_installer_result_is_verified_by_the_doctor_on_the_host(box):
    r = dx(box["ct"], "backup-export doctor", check=False)
    assert r.returncode == 0, r.stdout
    for needle in ("export account exists", "no interactive shell", "password disabled", "no privileged group membership", "chroot directory chain", "export tree not writable",
                   "published exports are not readable by other local users", "private staging inaccessible", "credentials inaccessible", "forced command is read-only internal-sftp", "authorized_keys is root-controlled", "sshd disableforwarding = yes"):
        assert any(needle in ln and ln.startswith("[PASS]") for ln in r.stdout.splitlines()), f"{needle}\n{r.stdout}"


def test_published_exports_are_readable_only_by_root_and_the_sftp_group(box):
    """Local users, services and containers on the production host must not be able to read dumps or secrets."""
    ct = box["ct"]
    modes = dx(ct, "find /var/lib/backup-export/sftp-root -mindepth 1 -printf '%y %m %u:%g %p\\n'").stdout.splitlines()
    assert modes
    for line in modes:
        kind, mode, owner, path = line.split(" ", 3)
        assert owner == "root:backup-export", line
        assert mode == ("750" if kind == "d" else "640"), line
    for cmd in ("cat /var/lib/backup-export/sftp-root/exports/status/health.json", "ls /var/lib/backup-export/sftp-root/exports", "find /var/lib/backup-export/sftp-root/exports -type f"):
        r = dx(ct, f"su -s /bin/bash admin1 -c {cmd!r} >/dev/null 2>&1", check=False)
        assert r.returncode != 0, f"an unrelated local user could run: {cmd}"
    # a regression (somebody makes the tree world-readable) is caught by the doctor, which names the path
    dx(ct, "chmod o+r /var/lib/backup-export/sftp-root/exports/status/health.json")
    try:
        r = dx(ct, "backup-export doctor", check=False)
        assert r.returncode != 0 and any(ln.startswith("[FAIL] published exports are not readable by other local users") for ln in r.stdout.splitlines()), r.stdout
    finally:
        dx(ct, "chmod o-r /var/lib/backup-export/sftp-root/exports/status/health.json")
    assert dx(ct, "backup-export doctor", check=False).returncode == 0


def test_listing_and_download_work_and_match_the_checksums(box):
    b = box
    ls = sftp(b, f"ls -l /exports/files/media/{b['eid']}\n")
    assert ls.returncode == 0 and "manifest.json" in ls.stdout and "media.tar.gz" in ls.stdout
    dest = b["tmp"] / "dl"
    dest.mkdir(exist_ok=True)
    r = sftp(b, f"lcd {dest}\nget /exports/files/media/{b['eid']}/media.tar.gz\nget /exports/files/media/{b['eid']}/manifest.json\nget /exports/status/health.json\n")
    assert r.returncode == 0, r.stderr
    import json

    m = json.loads((dest / "manifest.json").read_text())
    assert hashlib.sha256((dest / "media.tar.gz").read_bytes()).hexdigest() == m["artifacts"][0]["sha256"]
    assert json.loads((dest / "health.json").read_text())["server_id"] == "sec-test"


@pytest.mark.parametrize("cmd", ["id", "/bin/sh", "cat /etc/passwd", "docker ps", "sudo -n true", "ls /"])
def test_no_command_execution_of_any_kind(box, cmd):
    r = ssh(box, cmd=cmd)
    assert r.returncode != 0, r.stdout + r.stderr
    assert "uid=" not in r.stdout and "root:" not in r.stdout and "bin" not in r.stdout
    assert "authenticat" not in r.stderr.lower() and "permission denied (publickey" not in r.stderr.lower(), "the login itself failed, so this proves nothing: " + r.stderr


def test_no_interactive_shell_or_pty(box):
    r = ssh(box, "-tt", cmd="id")
    assert r.returncode != 0 and "uid=" not in r.stdout


def test_the_login_itself_succeeds_and_only_the_command_is_refused(box):
    """Guards the previous tests against passing for the wrong reason (a failed login would also 'refuse' every command)."""
    r = ssh(box, "-v", cmd="id")
    assert "Authenticated to" in r.stderr and "uid=" not in r.stdout and r.returncode != 0


def test_remote_forwarding_is_refused(box):
    r = ssh(box, "-N", "-o", "ExitOnForwardFailure=yes", "-R", "9998:127.0.0.1:22")
    assert r.returncode != 0


@pytest.mark.parametrize("flag", [["-L", "19999:127.0.0.1:22"], ["-D", "19997"]])
def test_local_and_dynamic_forwarding_carry_no_traffic(box, flag):
    """`ssh -L` opens the listener locally; what matters is that the SERVER refuses to open the onward connection (sshd's own port answers with a banner if it did)."""
    import socket

    p = subprocess.Popen(["ssh", *opts(box), "-N", *flag, f"backup-export@{box['ip']}"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)  # noqa: S603, S607
    try:
        port = int(flag[1].split(":")[0])
        data = b""
        for _ in range(10):
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=3) as c:
                    c.settimeout(3)
                    if flag[0] == "-D":  # SOCKS5 connect to the container's own sshd
                        c.sendall(b"\x05\x01\x00")
                        c.recv(2)
                        c.sendall(b"\x05\x01\x00\x01" + socket.inet_aton("127.0.0.1") + (22).to_bytes(2, "big"))
                        reply = c.recv(10)
                        assert reply[1:2] != b"\x00", "the SOCKS connect succeeded"
                    else:
                        try:
                            data = c.recv(64)
                        except OSError:
                            data = b""
                break
            except (ConnectionRefusedError, OSError):
                time.sleep(0.5)
        assert not data.startswith(b"SSH-"), "traffic was forwarded to the server's sshd"
    finally:
        p.terminate()
        p.wait(timeout=10)


@pytest.mark.parametrize("port", [22, 2222])  # 22: sftp -R and filesystem permissions; 2222: filesystem permissions ALONE (sshd without -R)
def test_every_write_operation_fails(box, port):
    b = box
    before = tree_digest(b)
    local = b["tmp"] / "evil.txt"
    local.write_text("evil")
    eid = b["eid"]
    base = f"/exports/files/media/{eid}"
    ops = [f"lcd {b['tmp']}\nput evil.txt /exports/evil.txt", f"lcd {b['tmp']}\nput evil.txt {base}/evil.txt", f"rm {base}/media.tar.gz", f"rm {base}/manifest.json", f"rename {base} /exports/moved",
           f"rename {base}/media.tar.gz {base}/x", "mkdir /exports/newdir", f"mkdir {base}/sub", f"rmdir {base}", f"chmod 777 {base}/media.tar.gz", f"chmod 777 {base}", "symlink /etc/passwd /exports/link",
           f"ln -s /etc/shadow {base}/shadow", f"chown 0 {base}/media.tar.gz", "put /etc/hostname /exports/status/health.json"]  # fmt: skip
    for op in ops:
        r = sftp(b, op + "\n", port)
        assert r.returncode != 0, f"[{port}] operation SUCCEEDED: {op}\n{r.stdout}{r.stderr}"
    assert tree_digest(b) == before, f"[{port}] the export tree changed"


def test_chroot_confines_the_session_and_hides_everything_else(box):
    b = box
    for target in ("/etc/passwd", "/etc/backup-export/credentials/db", "/var/lib/backup-export/private-staging/x", "/var/lib/backup-export/state", "/proc/self/environ", "/etc/ssh/ssh_host_ed25519_key"):
        r = sftp(b, f"lcd {b['tmp']}\nget {target}\n")
        assert r.returncode != 0, f"could read {target}"
    r = sftp(b, "ls -l /\nls -l /exports\nls -l /..\nls -l /exports/../..\n")
    assert r.returncode == 0
    listing = r.stdout
    assert "etc" not in listing.split() and "private-staging" not in listing and "credentials" not in listing and "state" not in listing.split()
    for leak in ("TOP-SECRET-DB-PASSWORD", "STAGED"):
        assert leak not in listing
    assert sftp(b, "ls /private-staging\n").returncode != 0 and sftp(b, "ls /var/lib\n").returncode != 0


def test_the_export_account_cannot_touch_anything_else_even_with_a_local_shell(box):
    """Defence in depth: if someone ever got a shell as the export user, the filesystem still protects production."""
    ct = box["ct"]
    cmds = ["touch /var/lib/backup-export/sftp-root/exports/x", "cat /etc/backup-export/credentials/db", "ls /var/lib/backup-export/private-staging", "ls /var/lib/backup-export/state",
            "cat /etc/backup-export/config.yaml", "tee -a /etc/ssh/authorized_keys/backup-export </dev/null", "rm -f /usr/local/libexec/backup-export/backup-export", "cat /etc/shadow",
            "docker ps", "sudo -n true", "echo x > /etc/systemd/system/backup-export-evil.service"]  # fmt: skip
    for c in cmds:
        r = dx(ct, f"su -s /bin/bash backup-export -c {c!r} >/dev/null 2>&1", check=False)
        assert r.returncode != 0, f"export user could run: {c}"


def test_a_stolen_key_cannot_be_used_from_another_address_when_pinned(box):
    ct = box["ct"]
    pub = Path(f"{box['key']}.pub").read_text().strip()
    dx(ct, f"printf 'from=\"203.0.113.9\",restrict {pub}\\n' > /etc/ssh/authorized_keys/backup-export")
    try:
        assert sftp(box, "ls /exports\n").returncode != 0  # connecting from 172.x is not the approved address
    finally:
        dx(ct, f"printf 'restrict {pub}\\n' > /etc/ssh/authorized_keys/backup-export")
    assert sftp(box, "ls /exports\n").returncode == 0


def test_administrator_access_is_untouched_and_other_users_do_not_inherit_the_restrictions(box):
    r = ssh(box, cmd="id -un", user="admin1", key="akey")
    assert r.returncode == 0 and r.stdout.strip() == "admin1"  # a normal shell for the administrator
    eff = dx(box["ct"], "sshd -T -C user=admin1,host=localhost,addr=127.0.0.1 | grep -Ei '^(forcecommand|chrootdirectory|permittty|allowtcpforwarding)'").stdout.lower()
    assert "forcecommand none" in eff and "chrootdirectory none" in eff and "permittty yes" in eff and "allowtcpforwarding yes" in eff


def test_a_different_host_key_is_refused(box, tmp_path):
    bad = tmp_path / "kh"
    bad.write_text(sh("ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(tmp_path / "fake"), check=False) and "")
    pub = (tmp_path / "fake.pub").read_text().split()
    bad.write_text(f"{box['ip']} {pub[0]} {pub[1]}\n")
    r = subprocess.run(["sftp", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes", "-o", f"UserKnownHostsFile={bad}", "-o", "GlobalKnownHostsFile=/dev/null", "-i", str(box["key"]), "-b", "-", f"backup-export@{box['ip']}"],  # noqa: S603, S607
                       input="ls /exports\n", capture_output=True, text=True, timeout=30)
    assert r.returncode != 0 and "host key verification failed" in r.stderr.lower()


def test_installer_is_idempotent_and_refuses_a_broken_sshd_configuration(box):
    ct = box["ct"]
    again = dx(ct, "cd /src && ./install.sh --pubkey-file /tmp/export.pub --no-reload 2>&1", check=False)
    assert again.returncode == 0, again.stdout
    assert dx(ct, "stat -c '%U %a' /etc/backup-export/config.yaml").stdout.strip() == "root 600"  # the reviewed configuration was not overwritten
    assert "created account" not in again.stdout
    # a drop-in the installer cannot make valid must restore the previous state and NOT reload
    dx(ct, "cp /src/sshd/50-backup-export.conf /tmp/good.conf && echo 'BogusDirective yes' >> /etc/ssh/sshd_config.d/zz-broken.conf")
    try:
        broken = dx(ct, "cd /src && ./install.sh --no-reload 2>&1", check=False)
        assert broken.returncode != 0 and "NOT reloaded" in broken.stdout
    finally:
        dx(ct, "rm -f /etc/ssh/sshd_config.d/zz-broken.conf")
    assert dx(ct, "sshd -t", check=False).returncode == 0
    assert sftp(box, "ls /exports\n").returncode == 0


def test_uninstall_revokes_access_and_keeps_the_backups(box):
    ct = box["ct"]
    dx(ct, "cd /src && ./uninstall.sh")
    assert sftp(box, "ls /exports\n").returncode != 0  # the key no longer works
    assert dx(ct, "ls /var/lib/backup-export/sftp-root/exports/files/media | wc -l").stdout.strip() == "1"  # artifacts kept
    assert dx(ct, "test -e /etc/backup-export/config.yaml && echo kept").stdout.strip() == "kept"
    assert shutil.which("ssh")
