"""
AI Output Validator preventing secret disclosure, cross-tenant leakage, and role leaks.
"""

import re
from typing import Any, Dict, List, Optional, Tuple

from src.config.platform_policy import filter_resolution_for_role
from src.security.audit import SanitizingLogFilter
from src.security.tenant_context import TenantContext


class OutputValidationError(ValueError):
    """Raised when an AI-generated response violates security boundaries."""


class OutputValidator:
    """Validates and sanitizes generated Snowflake Cortex outputs before returning to callers."""

    _SQL_LEAK_RE = re.compile(r"\bSELECT\s+\*\s+FROM\s+TEST_DB\.(CTTC|ORG_64SQUARES|CONTROL)\b", re.IGNORECASE)

    def validate_and_sanitize(
        self,
        ctx: TenantContext,
        output_text: str,
        *,
        disallowed_org_markers: Optional[List[str]] = None,
    ) -> Tuple[str, List[str]]:
        violations: List[str] = []
        cleaned = SanitizingLogFilter.sanitize_text(str(output_text or ""))

        if "[REDACTED_JWT]" in cleaned or "[REDACTED_PRIVATE_KEY]" in cleaned or "[REDACTED]" in cleaned:
            violations.append("credential_or_secret_redacted")

        if self._SQL_LEAK_RE.search(cleaned):
            violations.append("raw_cross_schema_sql_blocked")
            cleaned = self._SQL_LEAK_RE.sub("[REDACTED_QUERY]", cleaned)

        for marker in (disallowed_org_markers or []):
            if marker and marker.lower() in cleaned.lower():
                violations.append(f"cross_org_marker:{marker}")

        if ctx.role.lower() == "user":
            before = cleaned
            cleaned = filter_resolution_for_role(cleaned, role="user")
            if cleaned != before and "[Engineering & Operations Protocol]" not in cleaned:
                violations.append("subscriber_internal_protocol_filtered")

        return cleaned, violations
