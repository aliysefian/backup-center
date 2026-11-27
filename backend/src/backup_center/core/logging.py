"""Structured JSON logging with secret redaction."""

from __future__ import annotations

import contextvars
import json
import logging
import re
import sys
from datetime import UTC, datetime

correlation_id: contextvars.ContextVar[str] = contextvars.ContextVar("correlation_id", default="-")

_PATTERNS = [
    re.compile(r"(?i)(password|passwd|pgpassword|secret|token|api[_-]?key)(\s*[=:]\s*)([^\s,;\"']+)"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.S),
    re.compile(r"(?i)(authorization:\s*bearer\s+)([^\s]+)"),
    re.compile(r"(?i)(://[^:/\s]+:)([^@\s]+)(@)"),
]


def redact(text: str) -> str:
    text = _PATTERNS[1].sub("[REDACTED PRIVATE KEY]", text)
    text = _PATTERNS[0].sub(lambda m: f"{m.group(1)}{m.group(2)}[REDACTED]", text)
    text = _PATTERNS[2].sub(lambda m: f"{m.group(1)}[REDACTED]", text)
    text = _PATTERNS[3].sub(lambda m: f"{m.group(1)}[REDACTED]{m.group(3)}", text)
    return text


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "msg": redact(record.getMessage()),
            "correlation_id": correlation_id.get(),
        }
        for k in ("job_id", "source_id", "component"):
            if hasattr(record, k):
                payload[k] = getattr(record, k)
        if record.exc_info:
            payload["exc"] = redact(self.formatException(record.exc_info))
        return json.dumps(payload, ensure_ascii=False)


def setup_logging(component: str, level: str = "INFO") -> None:
    h = logging.StreamHandler(sys.stdout)
    h.setFormatter(JsonFormatter())
    root = logging.getLogger()
    root.handlers[:] = [h]
    root.setLevel(level)
    logging.getLogger("uvicorn.access").handlers[:] = [h]
    logging.LoggerAdapter(root, {"component": component})
