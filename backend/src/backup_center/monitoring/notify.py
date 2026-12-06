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

from ..core.db import session_scope
from ..core.logging import redact
from ..models import AlertState, Setting
from ..models.base import utcnow

log = logging.getLogger("notify")

EVENTS = {
    "backup_success": "info", "backup_failed": "error", "checksum_mismatch": "critical", "restore_failed": "critical",
    "missing_backup": "error", "low_storage": "warning", "source_unreachable": "error", "repository_corruption": "critical",
    "offsite_replication_failed": "error", "offsite_recovery_failed": "critical", "metadata_backup_stale": "error", "offsite_stale": "error",
}  # fmt: skip

DEFAULT_POLICY: dict[str, Any] = {
    "events": {k: (k != "backup_success") for k in EVENTS},
    "dedup_window_minutes": 360,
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
    for k, v in val.get("providers", {}).items():
        pol["providers"].setdefault(k, {}).update(v)
    return pol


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
            if st.notified_at is not None and now - st.notified_at < window and not force:
                return False
            st.notified_at = now
        elif not providers_on:
            return False
    _dispatch(pol, event, sev, title, body, source_id)
    return True


def resolve(dedup_key: str) -> None:
    with session_scope() as s:
        st = s.get(AlertState, dedup_key)
        if st and st.active:
            st.active, st.resolved_at, st.notified_at = False, utcnow(), None  # next occurrence is a new incident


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
