"""Notifications (email / Telegram / webhook) with de-duplication and per-event policy."""

from __future__ import annotations

import json
import logging
import smtplib
from datetime import timedelta
from email.message import EmailMessage
from pathlib import Path
from typing import Any

import httpx

from ..core.config import get_settings
from ..core.db import session_scope
from ..core.logging import redact
from ..models import AlertState, Setting
from ..models.base import utcnow

log = logging.getLogger("notify")

EVENTS = {
    "backup_success": "info", "backup_failed": "error", "checksum_mismatch": "critical", "restore_failed": "critical",
    "missing_backup": "error", "low_storage": "warning", "source_unreachable": "error", "repository_corruption": "critical",
    "offsite_replication_failed": "error", "offsite_recovery_failed": "critical", "metadata_backup_stale": "error", "offsite_stale": "error",
    "repeated_warnings": "warning", "shrinking_backup": "error", "recovery_drill_failed": "error", "repository_check_failed": "error",
    # application-aware backups (info events are off by default)
    "export_overdue": "error", "export_generation_failed": "error", "export_sftp_failed": "error", "export_hostkey_mismatch": "error", "export_discovered": "info", "export_import_failed": "error",
    "export_checksum_mismatch": "error", "export_expired": "error", "export_artifact_missing": "error", "export_storage_pressure": "warning", "export_replication_failed": "error", "export_rpo_exceeded": "error",
    "app_backup_started": "info", "app_generation_failed": "error", "app_transfer_interrupted": "warning", "app_transfer_resumed": "info",
    # infrastructure discovery, PostgreSQL logical backup, groups, resource-aware scheduling (info events are off by default)
    "infra_new_postgres": "warning", "infra_new_unprotected_database": "warning", "infra_compose_changed": "info", "infra_postgres_unavailable": "error",
    "infra_discovery_failed": "warning", "pg_auth_failed": "error", "pg_insufficient_permissions": "error", "pg_backup_partial": "warning",
    "group_component_failed": "error", "resource_deferral": "info",
    "app_remote_state_unknown": "error", "app_config_incomplete": "warning", "app_dependency_missing": "warning", "app_restore_verification_failed": "critical",
}  # fmt: skip

DEFAULT_POLICY: dict[str, Any] = {
    "events": {k: (EVENTS[k] != "info") for k in EVENTS},
    "dedup_window_minutes": 360,
    "quiet_hours": {"enabled": False, "start": "22:00", "end": "07:00", "timezone": ""},  # critical alerts are never held back
    "escalate_after_minutes": 0,  # 0 = off; re-notify once when an error/critical alert stays unacknowledged this long
    "providers": {
        "email": {"enabled": False, "host": "", "port": 587, "starttls": True, "username": "", "password_file": "", "from": "", "to": []},
        "telegram": {"enabled": False, "bot_token_file": "", "chat_id": ""},
        "webhook": {"enabled": False, "url": "", "secret_file": ""},
    },
}


def load_policy() -> dict[str, Any]:
    with session_scope() as s:
        row = s.get(Setting, "notifications")
        val = row.value if row else {}
    pol = json.loads(json.dumps(DEFAULT_POLICY))
    pol["events"].update(val.get("events", {}))
    pol["dedup_window_minutes"] = val.get("dedup_window_minutes", pol["dedup_window_minutes"])
    pol["quiet_hours"].update(val.get("quiet_hours", {}))
    pol["escalate_after_minutes"] = val.get("escalate_after_minutes", pol["escalate_after_minutes"])
    for k, v in val.get("providers", {}).items():
        pol["providers"].setdefault(k, {}).update(v)
    return pol


def in_quiet_hours(pol: dict[str, Any], now: Any, default_tz: str = "UTC") -> bool:
    """True while the configured quiet window (local wall-clock, may wrap midnight) is open."""
    from datetime import time as dtime
    from zoneinfo import ZoneInfo

    q = pol.get("quiet_hours") or {}
    if not q.get("enabled"):
        return False
    try:
        local = now.astimezone(ZoneInfo(q.get("timezone") or default_tz)).time()
        start, end = dtime.fromisoformat(q["start"]), dtime.fromisoformat(q["end"])
    except (ValueError, KeyError, TypeError):
        return False
    return start <= local < end if start <= end else (local >= start or local < end)


def _extra(session: Any = None) -> dict[str, dict]:
    """Read acknowledgement / escalation state. Pass the caller's open session when there is one: SQLite has a single
    writer, so opening a second session while another holds the transaction would deadlock."""
    def read(s: Any) -> dict:
        row = s.get(Setting, "alert_extra")
        return dict(row.value) if row else {}

    if session is not None:
        val = read(session)
    else:
        with session_scope() as s:
            val = read(s)
    return {"acks": dict(val.get("acks", {})), "escalated": dict(val.get("escalated", {}))}


def _save_extra(extra: dict[str, dict]) -> None:
    with session_scope() as s:
        row = s.get(Setting, "alert_extra")
        if row:
            row.value = extra
        else:
            s.add(Setting(key="alert_extra", value=extra))


def acknowledge(key: str, actor: str) -> bool:
    """Operator took ownership of an active alert: it stays visible but is never escalated."""
    with session_scope() as s:
        st = s.get(AlertState, key)
        if not st or not st.active:
            return False
    extra = _extra()
    extra["acks"][key] = {"by": actor, "at": utcnow().isoformat()}
    _save_extra(extra)
    return True


def ack_info(key: str, session: Any = None) -> dict | None:
    return _extra(session)["acks"].get(key)


def _read(path: str) -> str:
    return Path(path).read_text().strip() if path else ""


def _send_email(c: dict, title: str, body: str) -> None:
    msg = EmailMessage()
    msg["Subject"], msg["From"], msg["To"] = title, c["from"], ", ".join(c["to"])
    msg.set_content(body)
    with smtplib.SMTP(c["host"], int(c["port"]), timeout=20) as smtp:
        if c.get("starttls"):
            smtp.starttls()
        if c.get("username"):
            smtp.login(c["username"], _read(c.get("password_file", "")))
        smtp.send_message(msg)


def _send_telegram(c: dict, title: str, body: str) -> None:
    token = _read(c["bot_token_file"])
    r = httpx.post(f"https://api.telegram.org/bot{token}/sendMessage", json={"chat_id": c["chat_id"], "text": f"{title}\n\n{body}"[:4000]}, timeout=20)
    r.raise_for_status()


def _send_webhook(c: dict, payload: dict) -> None:
    headers = {}
    if c.get("secret_file"):
        headers["X-Backup-Center-Secret"] = _read(c["secret_file"])
    r = httpx.post(c["url"], json=payload, headers=headers, timeout=20)
    r.raise_for_status()


def notify(event: str, title: str, body: str, *, source_id: str | None = None, dedup_key: str | None = None, force: bool = False) -> bool:
    """Returns True if a notification was dispatched (it may still fail per provider; failures are logged)."""
    pol = load_policy()
    if not pol["events"].get(event, True) and not force:
        return False
    sev = EVENTS.get(event, "error")
    key = dedup_key or f"{event}:{source_id or '-'}"
    now = utcnow()
    window = timedelta(minutes=int(pol["dedup_window_minutes"]))
    providers_on = any(v.get("enabled") for v in pol["providers"].values())
    quiet = sev != "critical" and not force and in_quiet_hours(pol, now, get_settings().timezone)
    extra = _extra() if (int(pol.get("escalate_after_minutes") or 0) and sev in ("error", "critical")) else None  # read before the write lock is taken
    escalated_now = False
    if sev == "info" and not providers_on:
        return False
    with session_scope() as s:
        st = s.get(AlertState, key)
        if sev != "info":
            if st is None:
                st = AlertState(dedup_key=key, last_sent_at=now, first_seen_at=now, title=title, severity=sev, count=0)
                s.add(st)
            elif not st.active:
                st.active, st.resolved_at, st.first_seen_at, st.count = True, None, now, 0
            st.last_sent_at, st.title, st.count = now, title, st.count + 1
            # The dedup window only runs while notifications are really sent. With no provider enabled the alert is
            # still recorded (dashboard) so that enabling a provider later notifies about an ongoing problem.
            if not providers_on:
                return False
            if quiet:
                return False  # recorded; notified_at stays unset so the next occurrence after the quiet period is delivered
            if st.notified_at is not None and now - st.notified_at < window and not force:
                if not _should_escalate(pol, key, extra, st.first_seen_at, now):
                    return False
                escalated_now = True
                title = f"ESCALATED (unacknowledged): {title}"
            st.notified_at = now
        elif not providers_on:
            return False
    if escalated_now and extra is not None:
        extra["escalated"][key] = now.isoformat()  # once per incident
        _save_extra(extra)
    _dispatch(pol, event, sev, title, body, source_id)
    return True


def _should_escalate(pol: dict[str, Any], key: str, extra: dict[str, dict] | None, first_seen: Any, now: Any) -> bool:
    after = int(pol.get("escalate_after_minutes") or 0)
    if extra is None or not after or first_seen is None or now - first_seen < timedelta(minutes=after):
        return False
    return key not in extra["acks"] and key not in extra["escalated"]


def resolve(dedup_key: str) -> None:
    with session_scope() as s:
        st = s.get(AlertState, dedup_key)
        if st and st.active:
            st.active, st.resolved_at, st.notified_at = False, utcnow(), None  # next occurrence is a new incident
            was_active = True
        else:
            was_active = False
    if was_active:
        extra = _extra()
        if dedup_key in extra["acks"] or dedup_key in extra["escalated"]:
            extra["acks"].pop(dedup_key, None)
            extra["escalated"].pop(dedup_key, None)
            _save_extra(extra)


def _dispatch(pol: dict, event: str, sev: str, title: str, body: str, source_id: str | None) -> None:
    body = redact(body)
    p = pol["providers"]
    tag = f"[Backup Center] {title}"
    for name, fn in (
        ("email", lambda: _send_email(p["email"], tag, body)),
        ("telegram", lambda: _send_telegram(p["telegram"], tag, body)),
        ("webhook", lambda: _send_webhook(p["webhook"], {"event": event, "severity": sev, "title": title, "message": body, "source_id": source_id, "ts": utcnow().isoformat()})),
    ):
        if p.get(name, {}).get("enabled"):
            try:
                fn()
            except Exception as e:  # noqa: BLE001
                log.error("notification via %s failed: %s", name, redact(str(e)))
