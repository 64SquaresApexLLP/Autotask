"""
Central AISecurityGateway — Mandatory Security Boundary for All AI Operations.

Every AI classification, assignment skill analysis, resolution recommendation,
semantic search, and chatbot prompt passes through:
  1. Principal & TenantContext validation
  2. Role & operation authorization
  3. Pre-retrieval tenant, active-document, and subscriber ownership filtering
  4. Prompt-injection defense & instruction/data framing
  5. Exclusive Snowflake Cortex execution (no external AI providers)
  6. Output validation & subscriber redaction
  7. Redacted AI security audit logging
"""

from typing import Any, Callable, Dict, List, Optional

from src.ai.audit_logger import AIAuditLogger
from src.ai.context_authorizer import ContextAuthorizer
from src.ai.cortex_client import CortexClient, CortexUnavailableError
from src.ai.output_validator import OutputValidator
from src.ai.prompt_guard import PromptGuard, PromptInjectionDetected
from src.security.tenant_context import AuthorizationError, TenantContext


class AISecurityGateway:
    """Unified V3 AI security gateway enforcing tenant isolation around Snowflake Cortex."""

    def __init__(
        self,
        *,
        cortex_client: Optional[CortexClient] = None,
        authorizer: Optional[ContextAuthorizer] = None,
        prompt_guard: Optional[PromptGuard] = None,
        output_validator: Optional[OutputValidator] = None,
        ai_audit: Optional[AIAuditLogger] = None,
    ):
        self.cortex = cortex_client or CortexClient()
        self.authorizer = authorizer or ContextAuthorizer()
        self.prompt_guard = prompt_guard or PromptGuard()
        self.output_validator = output_validator or OutputValidator()
        self.ai_audit = ai_audit or AIAuditLogger()

    def execute(
        self,
        principal: Dict[str, Any],
        tenant_context: TenantContext,
        operation: str,
        payload: Dict[str, Any],
        *,
        fallback_fn: Optional[Callable[[], str]] = None,
        disallowed_org_markers: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        """Authorize, guard, execute on Snowflake Cortex, validate output, and audit."""
        if not tenant_context or not tenant_context.organisation_id or not tenant_context.identity_id:
            raise AuthorizationError("Valid TenantContext is required for AI execution")

        self.authorizer.authorize_operation(tenant_context, operation)

        # Pre-filter any supplied context records (tickets / KB docs) by org, active state, and role
        raw_tickets = payload.get("similar_tickets") or []
        raw_kb = payload.get("kb_documents") or []
        authorised_tickets = self.authorizer.filter_records(tenant_context, raw_tickets, record_type="ticket")
        authorised_kb = self.authorizer.filter_records(tenant_context, raw_kb, record_type="kb")

        user_input = str(payload.get("untrusted_input") or payload.get("prompt_data") or "")
        try:
            self.prompt_guard.assert_safe(user_input)
        except PromptInjectionDetected as exc:
            self.ai_audit.log_operation(
                ctx=tenant_context,
                operation=operation,
                model=payload.get("model") or self.cortex.default_model,
                retrieved_count=len(authorised_tickets) + len(authorised_kb),
                outcome="REJECTED",
                reason="prompt_injection_detected",
            )
            raise exc

        system_instructions = str(payload.get("system_instructions") or "Follow authorised IT support workflow.")
        framed_prompt = self.prompt_guard.frame_untrusted_context(system_instructions, user_input)
        chosen_model = str(payload.get("model") or self.cortex.default_model)

        try:
            raw_output = self.cortex.complete(tenant_context, framed_prompt, model=chosen_model)
            used_fallback = False
        except CortexUnavailableError:
            if fallback_fn is None:
                self.ai_audit.log_operation(
                    ctx=tenant_context,
                    operation=operation,
                    model=chosen_model,
                    retrieved_count=len(authorised_tickets) + len(authorised_kb),
                    outcome="FAILED",
                    reason="cortex_unavailable_no_external_fallback",
                )
                raise
            raw_output = fallback_fn()
            used_fallback = True
            chosen_model = "deterministic_non_llm"

        sanitized_output, violations = self.output_validator.validate_and_sanitize(
            tenant_context,
            raw_output,
            disallowed_org_markers=disallowed_org_markers,
        )
        if any(v.startswith("cross_org_marker:") for v in violations):
            self.ai_audit.log_operation(
                ctx=tenant_context,
                operation=operation,
                model=chosen_model,
                retrieved_count=len(authorised_tickets) + len(authorised_kb),
                outcome="REJECTED",
                reason=";".join(violations),
            )
            raise AuthorizationError("Generated output failed cross-organisation safety check")

        self.ai_audit.log_operation(
            ctx=tenant_context,
            operation=operation,
            model=chosen_model,
            retrieved_count=len(authorised_tickets) + len(authorised_kb),
            outcome="FALLBACK" if used_fallback else "SUCCESS",
            reason=";".join(violations) if violations else "",
        )
        return {
            "output": sanitized_output,
            "model": chosen_model,
            "used_fallback": used_fallback,
            "authorised_tickets": authorised_tickets,
            "authorised_kb": authorised_kb,
            "violations": violations,
        }
