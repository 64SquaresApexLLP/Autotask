"""
Security audit logging and central secret-redacting log filter.

Prevents credentials, bearer tokens, private keys, and sensitive prompts from
leaking into console/file logs while maintaining tenant-scoped security audit records.
"""

import logging
import re
import threading
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional


class SanitizingLogFilter(logging.Filter):
    """Logging filter that scrubs credentials, JWTs, private keys, and secrets."""

    _PATTERNS = [
        (re.compile(r"(Bearer\s+)[A-Za-z0-9\-_]+\.[A-Za-z0-9\-_]+\.[A-Za-z0-9\-_]+", re.IGNORECASE), r"\1[REDACTED_JWT]"),
        (re.compile(r"\beyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\b"), "[REDACTED_JWT]"),
        (re.compile(r"(['\"]?(?:password|passwd|pwd|secret|webhook_secret|app_password|private_key|refresh_token|access_token)['\"]?\s*[:=]\s*)(['\"]?)[^'\",\s\}\]]+\2", re.IGNORECASE), r"\1[REDACTED]"),
        (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.DOTALL), "[REDACTED_PRIVATE_KEY]"),
    ]

    @classmethod
    def sanitize_text(cls, value: str) -> str:
        text = str(value or "")
        for pat, repl in cls._PATTERNS:
            text = pat.sub(repl, text)
        return text

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            if isinstance(record.msg, str):
                record.msg = self.sanitize_text(record.msg)
            if record.args:
                if isinstance(record.args, dict):
                    record.args = {
                        k: (self.sanitize_text(v) if isinstance(v, str) else v)
                        for k, v in record.args.items()
                    }
                elif isinstance(record.args, tuple):
                    record.args = tuple(
                        self.sanitize_text(a) if isinstance(a, str) else a
                        for a in record.args
                    )
        except Exception:
            pass
        return True


def install_log_sanitization(root_logger: Optional[logging.Logger] = None) -> SanitizingLogFilter:
    """Attach SanitizingLogFilter idempotently to the target or root logger."""
    target = root_logger or logging.getLogger()
    for existing in target.filters:
        if isinstance(existing, SanitizingLogFilter):
            return existing
    log_filter = SanitizingLogFilter()
    target.addFilter(log_filter)
    for handler in target.handlers:
        if not any(isinstance(f, SanitizingLogFilter) for f in handler.filters):
            handler.addFilter(log_filter)
    return log_filter


class SecurityAuditLogger:
    """Tenant-aware in-process security audit store (Phase 3 adds Snowflake sink)."""

    _SENSITIVE_META_KEYS = {
        "password", "password_hash", "token", "access_token", "refresh_token",
        "secret", "private_key", "app_password", "authorization",
    }

    def __init__(self, max_events: int = 5000):
        self._lock = threading.Lock()
        self._events: List[Dict[str, Any]] = []
        self._max_events = max_events
        self._logger = logging.getLogger("autotask.security.audit")
        install_log_sanitization(self._logger)

    def _clean_metadata(self, metadata: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        cleaned: Dict[str, Any] = {}
        for k, v in (metadata or {}).items():
            if str(k).lower() in self._SENSITIVE_META_KEYS:
                cleaned[k] = "[REDACTED]"
            elif isinstance(v, str):
                cleaned[k] = SanitizingLogFilter.sanitize_text(v[:500])
            else:
                cleaned[k] = v
        return cleaned

    def record(
        self,
        *,
        action: str,
        outcome: str,
        organisation_id: Optional[str] = None,
        identity_id: Optional[str] = None,
        role: Optional[str] = None,
        target: Optional[str] = None,
        ip_address: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        event = {
            "audit_id": str(uuid.uuid4()),
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "organisation_id": organisation_id or "UNRESOLVED",
            "identity_id": identity_id or "ANONYMOUS",
            "role": role or "none",
            "action": action,
            "target": target or "",
            "outcome": outcome,
            "ip_address": ip_address or "",
            "metadata": self._clean_metadata(metadata),
        }
        with self._lock:
            self._events.append(event)
            if len(self._events) > self._max_events:
                self._events = self._events[-self._max_events:]

        level = logging.WARNING if outcome.upper() in ("DENIED", "REJECTED", "FAILED", "REVOKED", "REPLAY_DETECTED") else logging.INFO
        self._logger.log(
            level,
            "AUDIT org=%s actor=%s role=%s action=%s outcome=%s target=%s",
            event["organisation_id"],
            event["identity_id"],
            event["role"],
            event["action"],
            event["outcome"],
            event["target"],
        )
        return event

    def list_events(self, organisation_id: str, limit: int = 100) -> List[Dict[str, Any]]:
        """Return audit events strictly filtered to one organisation."""
        org_clean = str(organisation_id or "").strip().upper()
        with self._lock:
            matched = [e for e in self._events if str(e.get("organisation_id", "")).upper() == org_clean]
        return list(reversed(matched[-limit:]))
