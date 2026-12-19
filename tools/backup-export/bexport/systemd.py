"""Unit files generated from the reviewed local configuration. Written by `backup-export render-systemd`; enabling is an explicit administrator step."""

from __future__ import annotations

from .config import Config

HARDENING = """NoNewPrivileges=yes
PrivateTmp=yes
ProtectSystem=strict
ProtectHome=read-only
ProtectKernelTunables=yes
ProtectControlGroups=yes
RestrictSUIDSGID=yes
LockPersonality=yes
ReadWritePaths={rw}
Nice=10
IOSchedulingClass=idle
"""


def render(cfg: Config, exe: str = "/usr/local/sbin/backup-export") -> dict[str, str]:
    rw = f"{cfg.export_dir.parent} {cfg.staging_dir} {cfg.state_dir}"
    units: dict[str, str] = {}
    timeout = cfg.limits.max_execution_minutes * 60 + 300
    for sid in cfg.source_ids():
        from .runner import locate

        _, src = locate(cfg, sid)
        if not getattr(src, "enabled", True):
            continue
        units[f"backup-export-{sid}.service"] = f"""[Unit]
Description=Backup export of {sid}
After=docker.service network-online.target

[Service]
Type=oneshot
ExecStart={exe} run --source {sid}
TimeoutStartSec={timeout}
{HARDENING.format(rw=rw)}"""
        units[f"backup-export-{sid}.timer"] = f"""[Unit]
Description=Schedule of the backup export of {sid}

[Timer]
OnCalendar={src.schedule.on_calendar}
Persistent=true
RandomizedDelaySec={src.schedule.jitter_seconds}
Unit=backup-export-{sid}.service

[Install]
WantedBy=timers.target
"""
    units["backup-export-retention.service"] = f"""[Unit]
Description=Local retention of published backup exports

[Service]
Type=oneshot
ExecStart={exe} retention
{HARDENING.format(rw=rw)}"""
    units["backup-export-retention.timer"] = """[Unit]
Description=Daily local export retention

[Timer]
OnCalendar=*-*-* 04:15:00
Persistent=true
RandomizedDelaySec=600

[Install]
WantedBy=timers.target
"""
    units["backup-export-status.service"] = f"""[Unit]
Description=Publish the sanitized backup export status

[Service]
Type=oneshot
ExecStart={exe} status
{HARDENING.format(rw=rw)}"""
    units["backup-export-status.timer"] = """[Unit]
Description=Refresh the backup export status

[Timer]
OnCalendar=*:0/15
Persistent=true

[Install]
WantedBy=timers.target
"""
    return units
