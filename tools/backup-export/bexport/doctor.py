"""Diagnostics of the installed toolkit, grouped by area. Each result is PASS, WARN (works, but look), FAIL (will not work or is unsafe) or SKIP (could not be
checked here, with the reason). A successful SFTP login proves none of the security controls: they are checked on the host, not assumed.

Nothing here weakens a control to obtain a PASS. FAIL results carry an action (what to run, or which troubleshooting section to read)."""

from __future__ import annotations

import grp
import os
import pwd
import shutil
import stat
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from . import VERSION, errors, publish, retention, state
from .config import Config
from .runner import locate

BAD_GROUPS = {"docker", "sudo", "wheel", "adm", "root", "disk", "shadow", "lxd", "admin"}
NOLOGIN = ("/usr/sbin/nologin", "/sbin/nologin", "/bin/false", "/usr/bin/false")
UNIT_DIR = Path("/etc/systemd/system")
CATEGORIES = ["Installation", "Configuration", "Providers", "SSH security", "Filesystem", "Publication", "systemd", "Storage", "Scheduling"]
PASS, WARN, FAIL, SKIP = "PASS", "WARN", "FAIL", "SKIP"


@dataclass
class Check:
    name: str
    status: str
    detail: str = ""
    category: str = "Installation"
    action: str = ""
    extra: dict = field(default_factory=dict)

    @property
    def ok(self) -> bool:  # kept for callers that only care about pass/fail
        return self.status != FAIL

    def as_dict(self) -> dict:
        return {"name": self.name, "status": self.status, "detail": self.detail, "category": self.category, "action": self.action}


def P(cat: str, name: str, detail: str = "") -> Check:
    return Check(name, PASS, detail, cat)


def W(cat: str, name: str, detail: str = "", action: str = "") -> Check:
    return Check(name, WARN, detail, cat, action)


def F(cat: str, name: str, detail: str = "", action: str = "") -> Check:
    return Check(name, FAIL, detail, cat, action)


def S(cat: str, name: str, detail: str = "") -> Check:
    return Check(name, SKIP, detail, cat)


def okfail(cat: str, name: str, ok: bool, detail: str = "", action: str = "") -> Check:
    return P(cat, name, detail) if ok else F(cat, name, detail, action)


# ------------------------------------------------------------------------------------------------ pure helpers (unit-tested)
def can_write(st: os.stat_result, uid: int, gids: set[int]) -> bool:
    m = st.st_mode
    return bool((st.st_uid == uid and m & 0o200) or (st.st_gid in gids and m & 0o020) or m & 0o002)


def can_traverse_or_read(st: os.stat_result, uid: int, gids: set[int]) -> bool:
    m = st.st_mode
    if st.st_uid == uid:
        return bool(m & 0o500)
    if st.st_gid in gids:
        return bool(m & 0o050)
    return bool(m & 0o005)


def chain_problems(path: Path) -> list[str]:
    """OpenSSH requires every component of a ChrootDirectory to be root-owned and not group/other writable."""
    bad = []
    p = path.resolve()
    for part in [p, *p.parents]:
        st = os.stat(part)
        if st.st_uid != 0 or st.st_mode & 0o022:
            bad.append(f"{part} (owner {st.st_uid}, mode {oct(stat.S_IMODE(st.st_mode))})")
    return bad


def user_ids(user: str) -> tuple[int, set[int]]:
    pw = pwd.getpwnam(user)
    return pw.pw_uid, set(os.getgrouplist(user, pw.pw_gid))


def tree_writable(root: Path, uid: int, gids: set[int]) -> list[str]:
    bad = []
    for dp, dns, fns in os.walk(root):
        for n in [*dns, *fns, ""]:
            p = Path(dp) / n if n else Path(dp)
            st = os.lstat(p)
            if st.st_uid == uid or can_write(st, uid, gids):
                bad.append(str(p))
    return bad


def world_accessible(root: Path) -> list[str]:
    """Paths of the export tree that ANY local user can read or enter (mode bits for 'other')."""
    bad = []
    for dp, dns, fns in os.walk(root):
        for n in [*dns, *fns, ""]:
            q = Path(dp) / n if n else Path(dp)
            if os.lstat(q).st_mode & 0o007:
                bad.append(str(q))
    return bad


def sshd_effective(user: str) -> dict[str, str] | None:
    try:
        r = subprocess.run(["sshd", "-T", "-C", f"user={user},host=localhost,addr=127.0.0.1"], capture_output=True, text=True, timeout=20, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if r.returncode != 0:
        return None
    out: dict[str, str] = {}
    for line in r.stdout.splitlines():
        k, _, v = line.partition(" ")
        out[k.lower()] = v.strip()
    return out


EXPECTED_SSHD = {"passwordauthentication": "no", "kbdinteractiveauthentication": "no", "disableforwarding": "yes", "allowtcpforwarding": "no", "permittty": "no", "x11forwarding": "no",
                 "allowagentforwarding": "no", "permittunnel": "no", "permituserrc": "no", "authenticationmethods": "publickey"}  # fmt: skip


def unit_properties(text: str) -> dict[str, list[str]]:
    """The [Service] settings of a generated unit as key -> values (only what a test of the sandbox needs)."""
    out: dict[str, list[str]] = {}
    in_service = False
    for ln in text.splitlines():
        ln = ln.strip()
        if ln.startswith("["):
            in_service = ln == "[Service]"
        elif in_service and "=" in ln and not ln.startswith("#"):
            k, _, v = ln.partition("=")
            out.setdefault(k, []).append(v)
    return out


SANDBOX_KEYS = ("NoNewPrivileges", "PrivateTmp", "ProtectSystem", "ProtectHome", "ProtectKernelTunables", "ProtectControlGroups", "RestrictSUIDSGID", "LockPersonality", "ReadWritePaths")


def sandbox_args(text: str) -> list[str]:
    """`systemd-run -p ...` arguments that give a transient unit the SAME sandbox as the generated service."""
    props = unit_properties(text)
    args: list[str] = []
    for k in SANDBOX_KEYS:
        for v in props.get(k, []):
            args += ["-p", f"{k}={v}"]
    return args


def systemd_available() -> bool:
    return os.geteuid() == 0 and Path("/run/systemd/system").is_dir() and shutil.which("systemd-run") is not None


def sandbox_probe(unit: Path, exe: str, config: str, source_id: str) -> tuple[bool, str]:
    """Runs the publication probe in a transient unit with the generated unit's sandbox: the environment the timer will really use."""
    args = sandbox_args(unit.read_text())
    cmd = ["systemd-run", "--quiet", "--wait", "--collect", "--pipe", *args, exe, "--config", config, "probe-publish", "--source", source_id]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=90, check=False)
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, f"could not run the sandbox test: {e}"
    return r.returncode == 0, (r.stdout + r.stderr).strip()[-400:]


def timer_state(name: str) -> tuple[str, str]:
    """(is-enabled, is-active) of a unit, '-' if systemctl is unavailable."""
    if not shutil.which("systemctl"):
        return "-", "-"
    def one(arg: str) -> str:
        r = subprocess.run(["systemctl", arg, name], capture_output=True, text=True, timeout=20, check=False)
        return (r.stdout.strip() or r.stderr.strip() or "-").splitlines()[0]
    return one("is-enabled"), one("is-active")


# ------------------------------------------------------------------------------------------------ the checks
def run(cfg: Config, user: str = "backup-export", *, check_sshd: bool = True, source: str | None = None, exe: str = "/usr/local/sbin/backup-export", config_path: str = "/etc/backup-export/config.yaml",
        unit_dir: Path = UNIT_DIR) -> list[Check]:  # fmt: skip
    out: list[Check] = []
    out += _installation(cfg, user)
    out += _configuration(cfg, source)
    out += _providers(cfg, source)
    if check_sshd:
        out += _ssh(cfg, user)
    out += _filesystem(cfg, user)
    out += _publication(cfg, source, exe, config_path, unit_dir)
    out += _systemd(cfg, source, unit_dir)
    out += _storage(cfg, source)
    out += _scheduling(cfg, source)
    return out


def _sources(cfg: Config, source: str | None) -> list[str]:
    ids = [source] if source else cfg.source_ids()
    return ids


def _installation(cfg: Config, user: str) -> list[Check]:
    c = "Installation"
    out = [P(c, "toolkit version", VERSION)]
    try:
        pw = pwd.getpwnam(user)
    except KeyError:
        return [*out, F(c, "export account exists", f"user {user} not found", "run `sudo ./install.sh --pubkey-file <key>`: the installer creates the account (do not create it by hand)")]
    uid, gids = user_ids(user)
    out.append(P(c, "export account exists", f"uid {uid}"))
    out.append(okfail(c, "no interactive shell", pw.pw_shell in NOLOGIN, pw.pw_shell, "usermod --shell /usr/sbin/nologin " + user))
    try:
        shadow = next((ln.split(":")[1] for ln in Path("/etc/shadow").read_text().splitlines() if ln.startswith(user + ":")), None)
        locked = shadow is not None and shadow[:1] in ("!", "*")
        out.append(okfail(c, "password disabled", locked, "locked" if locked else "a usable password hash is set", f"usermod -p '*' {user}"))
    except OSError:
        out.append(S(c, "password disabled", "cannot read /etc/shadow (run as root)"))
    names = {grp.getgrgid(g).gr_name for g in gids}
    bad = sorted(names & BAD_GROUPS)
    out.append(okfail(c, "no privileged group membership", not bad, f"groups: {sorted(names)}" + (f"; privileged: {bad}" if bad else ""), f"gpasswd -d {user} <group>"))
    try:
        r = subprocess.run(["sudo", "-n", "-l", "-U", user], capture_output=True, text=True, timeout=20, check=False)
        txt = (r.stdout + r.stderr).lower()
        out.append(okfail(c, "no sudo access", "not allowed" in txt or "may not run sudo" in txt, txt.strip()[:120], f"remove {user} from /etc/sudoers and /etc/sudoers.d"))
    except (OSError, subprocess.TimeoutExpired):
        out.append(S(c, "no sudo access", "sudo is not installed"))
    for label, p in (("toolkit directory", Path("/usr/local/libexec/backup-export")), ("systemd units", UNIT_DIR)):
        if p.exists():
            targets = [p, *p.glob("backup-export*")] if label == "systemd units" else [p, *p.rglob("*")]
            bad_w = [str(x) for x in targets if can_write(os.lstat(x), uid, gids)]
            out.append(okfail(c, f"{label} not writable by the export user", not bad_w, ", ".join(bad_w[:3]) or str(p), "chown -R root:root " + str(p)))
    return out


def _configuration(cfg: Config, source: str | None) -> list[Check]:
    c = "Configuration"
    out: list[Check] = []
    for sid in _sources(cfg, source):
        try:
            prov, src = locate(cfg, sid)
        except Exception:  # noqa: BLE001
            out.append(F(c, f"source {sid}", "not in the configuration", errors.describe("unknown_source")))
            continue
        if getattr(src, "enabled", True):
            out.append(P(c, f"source {sid} is enabled", prov))
        else:
            out.append(W(c, f"source {sid} is DISABLED", f"`enabled: false` in the configuration: no timer is generated for it and `run` refuses it ({prov})", "set `enabled: true` and run `backup-export validate-config`, or leave it off on purpose"))
    if not cfg.source_ids():
        out.append(W(c, "no sources configured", "the configuration lists no PostgreSQL, GitLab or files source", "add one (see config.example.yaml)"))
    return out


def _providers(cfg: Config, source: str | None) -> list[Check]:
    c = "Providers"
    out: list[Check] = []
    from . import docker
    from .providers.postgresql import read_credential
    from .util import ExportError
    from .util import run as runcmd

    for sid in _sources(cfg, source):
        try:
            prov, src = locate(cfg, sid)
        except Exception:  # noqa: BLE001
            continue
        if not getattr(src, "enabled", True):
            out.append(S(c, f"{sid}: provider checks", "source is disabled"))
            continue
        if prov == "files":
            p = Path(src.path)  # type: ignore[union-attr]
            out.append(okfail(c, f"{sid}: path exists and is not a symbolic link", p.exists() and not p.is_symlink(), str(p), errors.describe("source_missing")))
            continue
        if not shutil.which(docker.DOCKER):
            out.append(F(c, f"{sid}: Docker CLI available", f"{docker.DOCKER} not found", errors.describe("docker_unavailable")))
            continue
        try:
            ct = docker.resolve(src.target)  # type: ignore[union-attr]
            out.append(P(c, f"{sid}: container resolved and running", ct[:12]))
        except ExportError as e:
            out.append(F(c, f"{sid}: container resolved and running", str(e), errors.describe(e.category)))
            continue
        tool = "gitlab-backup" if prov == "gitlab" else "pg_dump"
        rc, _, _ = runcmd(docker.exec_argv(ct, ["sh", "-c", f"command -v {tool}"]), timeout=30)
        out.append(okfail(c, f"{sid}: {tool} exists in the container", rc == 0, tool, "check the image and the service name"))
        if prov == "postgresql_logical":
            try:
                read_credential(cfg.credentials_dir, src.credential_ref)  # type: ignore[union-attr]
                out.append(P(c, f"{sid}: credential file", "present and private" if src.credential_ref else "none configured (trust/peer authentication)"))  # type: ignore[union-attr]
            except ExportError as e:
                out.append(F(c, f"{sid}: credential file", str(e), errors.describe(e.category)))
    return out


def _ssh(cfg: Config, user: str) -> list[Check]:
    c = "SSH security"
    out: list[Check] = []
    try:
        uid, gids = user_ids(user)
    except KeyError:
        return out
    prob = chain_problems(cfg.export_dir.parent)
    out.append(okfail(c, "chroot directory chain is root-owned and not group/other writable", not prob, "; ".join(prob) or str(cfg.export_dir.parent), "chown root and chmod go-w every directory of the chroot path"))
    w = tree_writable(cfg.export_dir, uid, gids)
    out.append(okfail(c, "export tree not writable by the export user", not w, ", ".join(w[:3]) or "no path is writable or owned by it", "chown -R root:backup-export + chmod 0750/0640 on the export tree"))
    open_paths = world_accessible(cfg.export_dir)
    out.append(okfail(c, "published exports are not readable by other local users", not open_paths, ", ".join(open_paths[:3]) or "readable only by root and the export group (strict modes)", "chgrp -R backup-export; chmod -R o-rwx on the export tree"))
    eff = sshd_effective(user)
    if eff is None:
        return [*out, S(c, "sshd effective configuration", "sshd -T failed or sshd is not installed")]
    fc = eff.get("forcecommand", "")
    out.append(okfail(c, "forced command is read-only internal-sftp", fc.startswith("internal-sftp") and " -R" in " " + fc, fc, "re-run install.sh: the drop-in is missing or overridden by another Match block"))
    out.append(okfail(c, "chroot is configured", eff.get("chrootdirectory", "none") not in ("none", ""), eff.get("chrootdirectory", "none"), "re-run install.sh"))
    for k, v in EXPECTED_SSHD.items():
        out.append(okfail(c, f"sshd {k} = {v}", eff.get(k) == v, f"{eff.get(k)}", "re-run install.sh"))
    akf = eff.get("authorizedkeysfile", "")
    ok_keys = True
    for f in akf.split():
        f = f.replace("%u", user)
        if f.startswith("/") and os.path.exists(f):
            st = os.stat(f)
            ok_keys &= st.st_uid == 0 and not st.st_mode & 0o022
    out.append(okfail(c, "authorized_keys is root-controlled", ok_keys and akf.startswith("/"), akf, "chown root:root + chmod 0644 on the authorized_keys file"))
    return out


def _filesystem(cfg: Config, user: str) -> list[Check]:
    c = "Filesystem"
    out: list[Check] = []
    try:
        uid, gids = user_ids(user)
    except KeyError:
        return out
    for label, p in (("private staging", cfg.staging_dir), ("credentials", cfg.credentials_dir), ("state", cfg.state_dir), ("configuration", Path("/etc/backup-export"))):
        if not p.exists():
            out.append(S(c, f"{label} inaccessible to the export user", f"{p} does not exist yet"))
            continue
        chain = [p, *p.parents]
        blocked = any(not can_traverse_or_read(os.stat(x), uid, gids) for x in chain) or not can_traverse_or_read(os.stat(p), uid, gids)
        out.append(okfail(c, f"{label} inaccessible to the export user", blocked, str(p), f"chmod 0700 {p} (root only)"))
    try:
        common = os.path.commonpath([str(cfg.export_dir.parent), str(cfg.staging_dir), str(cfg.state_dir)])
        out.append(P(c, "export tree, staging and state share one parent", common) if common not in ("/", "/var", "/var/lib") else F(c, "export tree, staging and state share one parent", f"only common parent: {common}", "put them under one dedicated directory (default /var/lib/backup-export)"))
    except ValueError:
        out.append(F(c, "export tree, staging and state share one parent", "no common parent", "put them under one dedicated directory"))
    return out


def _publication(cfg: Config, source: str | None, exe: str, config_path: str, unit_dir: Path) -> list[Check]:
    c = "Publication"
    out: list[Check] = []
    from .runner import PROVIDER_DIR
    from .util import ExportError

    for sid in _sources(cfg, source):
        try:
            prov, src = locate(cfg, sid)
        except Exception:  # noqa: BLE001
            continue
        if not getattr(src, "enabled", True):
            continue
        try:
            publish.probe(cfg.export_dir, cfg.staging_dir, PROVIDER_DIR[prov], sid)
            out.append(P(c, f"{sid}: atomic publication works in this shell", "staging -> exports rename succeeded"))
        except ExportError as e:
            out.append(F(c, f"{sid}: atomic publication works in this shell", f"staging -> exports: {e}", errors.describe(e.category)))
            continue
        unit = unit_dir / f"backup-export-{sid}.service"
        if not unit.is_file():
            out.append(S(c, f"{sid}: atomic publication inside the systemd sandbox", f"{unit.name} has not been generated yet (backup-export render-systemd)"))
        elif not systemd_available():
            out.append(S(c, f"{sid}: atomic publication inside the systemd sandbox", "needs root and systemd (systemd-run) on this host"))
        else:
            ok, msg = sandbox_probe(unit, exe, config_path, sid)
            out.append(P(c, f"{sid}: atomic publication inside the systemd sandbox", "the unit's own sandbox: rename succeeded") if ok else
                       F(c, f"{sid}: atomic publication inside the systemd sandbox", msg or "failed", "run `backup-export render-systemd && systemctl daemon-reload`; " + errors.describe("publish_cross_mount")))  # fmt: skip
    return out


def _systemd(cfg: Config, source: str | None, unit_dir: Path) -> list[Check]:
    c = "systemd"
    out: list[Check] = []
    for sid in _sources(cfg, source):
        try:
            prov, src = locate(cfg, sid)
        except Exception:  # noqa: BLE001
            continue
        if not getattr(src, "enabled", True):
            continue
        svc, tmr = unit_dir / f"backup-export-{sid}.service", unit_dir / f"backup-export-{sid}.timer"
        if not svc.is_file():
            out.append(W(c, f"{sid}: units generated", f"{svc.name} does not exist", "run `sudo backup-export render-systemd && sudo systemctl daemon-reload`"))
            continue
        rw = unit_properties(svc.read_text()).get("ReadWritePaths", [])
        paths = [p for v in rw for p in v.split()]
        out.append(okfail(c, f"{sid}: one writable path in the unit", len(paths) == 1, " ".join(paths) or "none", "an old unit lists several ReadWritePaths (separate mounts break the atomic rename): run `sudo backup-export render-systemd && sudo systemctl daemon-reload`"))
        if not tmr.is_file():
            out.append(W(c, f"{sid}: timer generated", f"{tmr.name} does not exist", "run `sudo backup-export render-systemd && sudo systemctl daemon-reload`"))
            continue
        en, act = timer_state(tmr.name)
        if en == "-":
            out.append(S(c, f"{sid}: timer enabled", "systemctl is not available"))
        elif en == "enabled" and act == "active":
            out.append(P(c, f"{sid}: timer enabled and active", tmr.name))
        else:
            out.append(W(c, f"{sid}: timer enabled and active", f"{tmr.name} is {en}/{act}", f"sudo systemctl enable --now {tmr.name}"))
    return out


def _storage(cfg: Config, source: str | None) -> list[Check]:
    c = "Storage"
    out: list[Check] = []
    if cfg.staging_dir.is_dir():
        du = shutil.disk_usage(cfg.staging_dir)
        pct = du.free * 100 / du.total
        out.append(okfail(c, "free disk space", pct >= cfg.limits.min_free_disk_percent, f"{pct:.0f}% free ({du.free // 2**30} GiB), the limit is {cfg.limits.min_free_disk_percent}%", "free space or move /var/lib/backup-export to a bigger disk"))
        for sid in _sources(cfg, source):
            last = ((state.load(cfg.state_dir, sid).get("last_success") or {}).get("bytes") or 0)
            if last:
                out.append(okfail(c, f"{sid}: room for another export", du.free >= last * 1.2, f"last export {last // 2**20} MiB, free {du.free // 2**20} MiB", errors.describe("low_disk")))
    r = retention.apply(cfg, dry_run=True) if cfg.export_dir.is_dir() else {"storage_pressure": False}
    out.append(okfail(c, "no storage pressure", not r["storage_pressure"], "protected exports fit within max_export_bytes", errors.describe("storage_pressure")))
    return out


def _scheduling(cfg: Config, source: str | None) -> list[Check]:
    c = "Scheduling"
    out: list[Check] = []
    from datetime import UTC, datetime

    for sid in _sources(cfg, source):
        try:
            _, src = locate(cfg, sid)
        except Exception:  # noqa: BLE001
            continue
        if not getattr(src, "enabled", True):
            continue
        st = state.load(cfg.state_dir, sid)
        ls = (st.get("last_success") or {}).get("at")
        lf = st.get("last_failure") or {}
        if st.get("last_status") == "failed":
            out.append(W(c, f"{sid}: last run", f"failed ({lf.get('category')})", errors.describe(str(lf.get("category", "internal")))))
        if not ls:
            out.append(W(c, f"{sid}: a successful export exists", "none yet", f"sudo backup-export run --source {sid}"))
            continue
        age_h = (datetime.now(UTC) - datetime.fromisoformat(ls)).total_seconds() / 3600
        limit = src.schedule.expected_interval_hours * 1.5 + 1  # type: ignore[union-attr]
        out.append(okfail(c, f"{sid}: newest export is on schedule", age_h <= limit, f"{age_h:.0f} h old, expected every {src.schedule.expected_interval_hours} h", "check the timer (`systemctl list-timers 'backup-export-*'`) and `journalctl -u backup-export-" + sid + ".service`") if age_h <= limit else
                   W(c, f"{sid}: newest export is on schedule", f"{age_h:.0f} h old, expected every {src.schedule.expected_interval_hours} h", f"check `systemctl list-timers 'backup-export-*'` and `journalctl -u backup-export-{sid}.service`"))  # type: ignore[union-attr]  # fmt: skip
    return out
