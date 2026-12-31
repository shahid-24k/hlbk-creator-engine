"""Structured system logging service (sanitizes secrets)."""
from __future__ import annotations

import json
import re
from typing import Any

from sqlalchemy.orm import Session

from app.models import SystemLog

_SECRET_PATTERNS = [
    re.compile(r"(token|secret|password|key|authorization)\s*[:=]\s*[^\s,;]+", re.IGNORECASE),
    re.compile(r"Bearer\s+[A-Za-z0-9\-_\.]+", re.IGNORECASE),
]


def sanitize_text(text: str) -> str:
    """Redact any accidental credential-like strings before persisting logs."""
    result = text
    for pattern in _SECRET_PATTERNS:
        result = pattern.sub("[REDACTED]", result)
    return result


def log_event(
    db: Session,
    level: str,
    component: str,
    message: str,
    details: dict[str, Any] | None = None,
) -> SystemLog:
    """Persist a sanitized structured log entry."""
    entry = SystemLog(
        level=level.upper(),
        component=component,
        message=sanitize_text(message),
        details_json=sanitize_text(json.dumps(details or {}, default=str)),
    )
    db.add(entry)
    db.flush()
    return entry
