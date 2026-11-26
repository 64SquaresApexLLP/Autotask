"""AI-specific Security Audit Logger emitting redacted metadata only."""

from typing import Optional

from src.security.audit import SecurityAuditLogger
from src.security.guards import audit_logger as _shared_audit_logger
from src.security.tenant_context import TenantContext


class AIAuditLogger:
    """Logs AI inference and retrieval events without persisting raw sensitive prompts."""

    def __init__(self, base_logger: Optional[SecurityAuditLogger] = None):
        self.base = base_logger or _shared_audit_logger

    def log_operation(
        self,
        *,
        ctx: TenantContext,
        operation: str,
        model: str,
        retrieved_count: int,
        outcome: str,
        reason: str = "",
    ) -> None:
        self.base.record(
            action=f"AI_{operation.upper()}",
            outcome=outcome,
            organisation_id=ctx.organisation_id,
            identity_id=ctx.identity_id,
            role=ctx.role,
            target=operation,
            metadata={
                "model": model,
                "retrieved_count": retrieved_count,
                "reason": reason,
            },
        )
