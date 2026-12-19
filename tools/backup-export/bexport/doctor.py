"""Security validation of the installed controls. Each result says whether it was VERIFIED on this host or only reported/skipped:
a successful SFTP login proves none of these."""

from __future__ import annotations

import grp
import os
import pwd
import stat
import subprocess
from dataclasses import dataclass
from pathlib import Path

from .config import Config

BAD_GROUPS = {"docker", "sudo", "wheel", "adm", "root", "disk", "shadow", "lxd", "admin"}
NOLOGIN = ("/usr/sbin/nologin", "/sbin/nologin", "/bin/false", "/usr/bin/false")


@dataclass
class Check:
    name: str
    ok: bool
    detail: str = ""
    evidence: str = "verified"  # verified | skipped

    def as_dict(self) -> dict:
        return {"name": self.name, "ok": self.ok, "detail": self.detail, "evidence": self.evidence}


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
        r = subprocess.run(["sshd", "-T", "-C", f"user={user},host=localhost,addr=127.0.0.1"], capture_output=True, text=True, timeout=20, check=False)  # noqa: S603,S607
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


def run(cfg: Config, user: str = "backup-export", *, check_sshd: bool = True) -> list[Check]:
    out: list[Check] = []
    try:
        pw = pwd.getpwnam(user)
    except KeyError:
        return [Check("export account exists", False, f"user {user} not found")]
    uid, gids = user_ids(user)
    out.append(Check("export account exists", True, f"uid {uid}"))
    out.append(Check("no interactive shell", pw.pw_shell in NOLOGIN, pw.pw_shell))
    try:
        shadow = next((ln.split(":")[1] for ln in Path("/etc/shadow").read_text().splitlines() if ln.startswith(user + ":")), None)
        out.append(Check("password disabled", shadow is not None and shadow[:1] in ("!", "*"), "locked" if shadow and shadow[:1] in ("!", "*") else "a usable password hash is set"))
    except OSError:
        out.append(Check("password disabled", False, "cannot read /etc/shadow (run as root)", "skipped"))
    names = {grp.getgrgid(g).gr_name for g in gids}
    bad = sorted(names & BAD_GROUPS)
    out.append(Check("no privileged group membership", not bad, f"groups: {sorted(names)}" + (f"; privileged: {bad}" if bad else "")))
    try:
        r = subprocess.run(["sudo", "-n", "-l", "-U", user], capture_output=True, text=True, timeout=20, check=False)  # noqa: S603,S607
        txt = (r.stdout + r.stderr).lower()
        out.append(Check("no sudo access", "not allowed" in txt or "may not run sudo" in txt, txt.strip()[:120]))
    except (OSError, subprocess.TimeoutExpired):
        out.append(Check("no sudo access", True, "sudo is not installed", "skipped"))
    sftp_root = cfg.export_dir.parent
    prob = chain_problems(sftp_root)
    out.append(Check("chroot directory chain is root-owned and not group/other writable", not prob, "; ".join(prob) or str(sftp_root)))
    w = tree_writable(cfg.export_dir, uid, gids)
    out.append(Check("export tree not writable by the export user", not w, ", ".join(w[:3]) or "no path is writable or owned by it"))
    open_paths = world_accessible(cfg.export_dir)
    out.append(Check("published exports are not readable by other local users", not open_paths, ", ".join(open_paths[:3]) or "readable only by root and the export group (strict modes)"))
    for label, p in (("private staging", cfg.staging_dir), ("credentials", cfg.credentials_dir), ("state", cfg.state_dir), ("configuration", Path("/etc/backup-export"))):
        if not p.exists():
            out.append(Check(f"{label} inaccessible to the export user", True, f"{p} does not exist yet", "skipped"))
            continue
        chain = [p, *p.parents]
        blocked = any(not can_traverse_or_read(os.stat(c), uid, gids) for c in chain) or not can_traverse_or_read(os.stat(p), uid, gids)
        out.append(Check(f"{label} inaccessible to the export user", blocked, str(p)))
    for label, p in (("toolkit directory", Path("/usr/local/libexec/backup-export")), ("systemd units", Path("/etc/systemd/system"))):
        if p.exists():
            bad_w = [str(x) for x in ([p, *p.glob("backup-export*")] if label == "systemd units" else [p, *p.rglob("*")]) if can_write(os.lstat(x), uid, gids)]
            out.append(Check(f"{label} not writable by the export user", not bad_w, ", ".join(bad_w[:3]) or str(p)))
    if check_sshd:
        eff = sshd_effective(user)
        if eff is None:
            out.append(Check("sshd effective configuration", False, "sshd -T failed or sshd is not installed", "skipped"))
        else:
            fc = eff.get("forcecommand", "")
            out.append(Check("forced command is read-only internal-sftp", fc.startswith("internal-sftp") and " -R" in " " + fc, fc))
            out.append(Check("chroot is configured", eff.get("chrootdirectory", "none") not in ("none", ""), eff.get("chrootdirectory", "none")))
            for k, v in EXPECTED_SSHD.items():
                out.append(Check(f"sshd {k} = {v}", eff.get(k) == v, f"{eff.get(k)}"))
            akf = eff.get("authorizedkeysfile", "")
            ok_keys = True
            for f in akf.split():
                f = f.replace("%u", user)
                if f.startswith("/") and os.path.exists(f):
                    st = os.stat(f)
                    ok_keys &= st.st_uid == 0 and not st.st_mode & 0o022
            out.append(Check("authorized_keys is root-controlled", ok_keys and akf.startswith("/"), akf))
    return out
