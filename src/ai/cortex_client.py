"""
Centralized Snowflake Cortex Client (Exclusive AI Provider for CTTC AutoTask V3).

All Cortex COMPLETE and EMBED_TEXT_768 / VECTOR_COSINE_SIMILARITY calls route
through this module using parameterized SQL and tenant-bound DB connections.
Zero external AI providers or unrestricted SQL execution are permitted.
"""

import logging
from typing import Any, Dict, List, Optional

from src.security.tenant_context import TenantContext

logger = logging.getLogger("autotask.ai.cortex")


class CortexUnavailableError(RuntimeError):
    """Raised when Snowflake Cortex cannot serve an AI operation (no external fallback)."""


class CortexClient:
    """Tenant-aware wrapper over Snowflake Cortex LLM and vector embedding functions."""

    APPROVED_LLM_MODELS = {"llama3.1-70b", "llama3.3-70b", "mistral-7b", "snowflake-arctic"}
    APPROVED_EMBED_MODELS = {"e5-base-v2"}

    def __init__(self, db_router: Optional[Any] = None, default_model: str = "llama3.1-70b", database: str = "TEST_DB"):
        self.db_router = db_router
        self.database = database
        self.default_model = default_model if default_model in self.APPROVED_LLM_MODELS else "llama3.1-70b"

    def complete(
        self,
        ctx: TenantContext,
        prompt: str,
        *,
        model: Optional[str] = None,
    ) -> str:
        """Execute SNOWFLAKE.CORTEX.COMPLETE with parameterized inputs under tenant DB context."""
        chosen_model = model or self.default_model
        if chosen_model not in self.APPROVED_LLM_MODELS:
            raise ValueError(f"Model '{chosen_model}' is not an approved Snowflake Cortex model")

        if not self.db_router or not self.db_router.is_connected(ctx.organisation_id):
            raise CortexUnavailableError("Snowflake Cortex unavailable (database disconnected)")

        rows = self.db_router.execute_tenant_query(
            ctx,
            "SELECT SNOWFLAKE.CORTEX.COMPLETE(%s, %s) AS LLM_RESPONSE",
            (chosen_model, prompt),
        )
        if not rows:
            raise CortexUnavailableError("Empty response from Snowflake Cortex COMPLETE")

        raw = rows[0].get("LLM_RESPONSE")
        if raw is None:
            raise CortexUnavailableError("Null response from Snowflake Cortex COMPLETE")
        return str(raw).strip()

    def semantic_ticket_search(
        self,
        ctx: TenantContext,
        query_text: str,
        *,
        limit: int = 5,
        subscriber_only_filter: Optional[Dict[str, str]] = None,
        embed_model: str = "e5-base-v2",
    ) -> List[Dict[str, Any]]:
        """
        Execute tenant-scoped semantic ticket similarity inside `{ctx.schema}` via Cortex EMBED_TEXT_768.

        Authorisation predicates (tenant schema, non-deleted, and subscriber ownership
        when caller is a subscriber) are injected BEFORE vector similarity ranking.
        """
        if embed_model not in self.APPROVED_EMBED_MODELS:
            raise ValueError(f"Embedding model '{embed_model}' is not approved")

        if not self.db_router or not self.db_router.is_connected(ctx.organisation_id):
            raise CortexUnavailableError("Snowflake Cortex vector search unavailable")

        extra_where = ""
        params: List[Any] = [embed_model, query_text]
        if subscriber_only_filter:
            extra_where = " AND (LOWER(USEREMAIL) = LOWER(%s) OR UPPER(USERID) = UPPER(%s))"
            params.extend([
                subscriber_only_filter.get("email", ""),
                subscriber_only_filter.get("user_id", ""),
            ])

        params.append(int(limit))
        sql = f"""
            SELECT TICKETNUMBER, TITLE, DESCRIPTION, TICKETCATEGORY, ISSUETYPE,
                   SUBISSUETYPE, PRIORITY, STATUS, RESOLUTION,
                   VECTOR_COSINE_SIMILARITY(
                       SNOWFLAKE.CORTEX.EMBED_TEXT_768('{embed_model}', COALESCE(TITLE, '') || ' ' || COALESCE(DESCRIPTION, '')),
                       SNOWFLAKE.CORTEX.EMBED_TEXT_768(%s, %s)
                   ) AS SIMILARITY_SCORE
            FROM {self.database}.{ctx.schema}.CTTC_MOCK_TICKETS
            WHERE COALESCE(IS_DELETED, FALSE) = FALSE
              {extra_where}
            ORDER BY SIMILARITY_SCORE DESC
            LIMIT %s
        """
        return self.db_router.execute_tenant_query(ctx, sql, tuple(params)) or []
