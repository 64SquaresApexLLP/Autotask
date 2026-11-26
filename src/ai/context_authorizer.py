"""
Context Authorizer for AI Operations.

Enforces tenant isolation, role boundaries, subscriber ownership, active/deleted
document lifecycle filters, and data-classification redaction BEFORE any data is
ranked or passed to Snowflake Cortex.
"""

from typing import Any, Dict, List

from src.config.platform_policy import filter_resolution_for_role
from src.security.guards import ticket_belongs_to_org, ticket_belongs_to_user
from src.security.tenant_context import AuthorizationError, TenantContext

_STAFF_OPERATIONS = {
    "assignment_skill_analysis",
    "ai_operational_analytics",
    "technician_resolution",
    "chatbot_staff_search",
}

_RESTRICTED_KEYS = {
    "password", "password_hash", "technician_password", "user_password",
    "admin_password", "token", "access_token", "refresh_token", "secret",
    "private_key", "app_password",
}


class ContextAuthorizer:
    """Filters candidate records and enforces role/org scope pre-retrieval."""

    def authorize_operation(self, ctx: TenantContext, operation: str) -> None:
        role_l = ctx.role.lower()
        if operation in _STAFF_OPERATIONS and role_l not in ("admin", "technician"):
            raise AuthorizationError(f"Role '{ctx.role}' is not authorised for AI operation '{operation}'")

    def filter_records(
        self,
        ctx: TenantContext,
        records: List[Dict[str, Any]],
        *,
        record_type: str = "ticket",
    ) -> List[Dict[str, Any]]:
        """Keep only active, non-deleted, org-authorised and role-authorised records."""
        authorised: List[Dict[str, Any]] = []
        role_l = ctx.role.lower()

        for rec in records or []:
            if rec.get("IS_DELETED") is True or rec.get("is_deleted") is True:
                continue
            if rec.get("IS_ACTIVE") is False or rec.get("is_active") is False:
                continue
            if not ticket_belongs_to_org(rec, ctx):
                continue
            if record_type == "ticket" and role_l == "user" and not ticket_belongs_to_user(rec, ctx):
                continue

            cleaned = {
                k: v for k, v in rec.items()
                if str(k).lower() not in _RESTRICTED_KEYS
            }
            if record_type == "ticket" and role_l == "user":
                if cleaned.get("RESOLUTION"):
                    cleaned["RESOLUTION"] = filter_resolution_for_role(cleaned["RESOLUTION"], role="user")
                if cleaned.get("resolution"):
                    cleaned["resolution"] = filter_resolution_for_role(cleaned["resolution"], role="user")
            elif record_type == "kb" and role_l == "user":
                aud = str(cleaned.get("AUDIENCE") or cleaned.get("audience") or "public").strip().lower()
                if aud in ("technician", "internal_noc", "admin"):
                    continue
            authorised.append(cleaned)

        return authorised
