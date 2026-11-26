"""
V3 Organisation-Scoped Snowflake SEQUENCE Ticket Numbering & Canonical TICKET_UID Service.

Uses Snowflake SEQUENCE exclusively (TEST_DB.<ORG_SCHEMA>.SEQ_TICKET_NUMBER.NEXTVAL)
with zero Redis, PostgreSQL, or local JSON counters.

Format: TYYYYMMDD.<seq>
  - Date prefix uses the organisation's configured timezone.
  - Sequence suffix is minimum 4 digits (zero-padded, expands naturally >= 10000).
  - Sequence increases monotonically per organisation and DOES NOT reset daily.
  - Idempotency keys ensure retries never allocate a duplicate ticket number.
"""

import threading
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Optional, Tuple
from zoneinfo import ZoneInfo

from src.security.tenant_context import TenantContext


@dataclass(frozen=True)
class AllocatedTicketIdentity:
    ticket_uid: str
    ticket_number: str
    organisation_id: str
    sequence_value: int
    created_utc: datetime


class TicketSequenceError(RuntimeError):
    """Raised when Snowflake sequence allocation fails (fail-closed, no JSON counter fallback)."""


class SnowflakeTicketNumberAllocator:
    """Allocates globally collision-safe TICKET_UID + per-org SEQ_TICKET_NUMBER ticket numbers."""

    def __init__(self, db_router: Optional[Any] = None, database: str = "TEST_DB"):
        self.db_router = db_router
        self.database = database
        self._lock = threading.Lock()
        # In-process idempotency cache complementing Snowflake IDEMPOTENCY_KEY persistence
        self._idempotency_cache: Dict[Tuple[str, str], AllocatedTicketIdentity] = {}

    @staticmethod
    def format_ticket_number(seq_value: int, org_timezone: str = "UTC", now_utc: Optional[datetime] = None) -> str:
        """Format TYYYYMMDD.NNNN where suffix is min 4 digits and expands naturally above 9999."""
        if seq_value < 0:
            raise ValueError("Sequence value must be non-negative")
        base_dt = now_utc or datetime.now(timezone.utc)
        try:
            tz = ZoneInfo(org_timezone or "UTC")
        except Exception:
            tz = timezone.utc
        local_dt = base_dt.astimezone(tz)
        date_prefix = local_dt.strftime("%Y%m%d")
        suffix = f"{seq_value:04d}" if seq_value < 10000 else str(seq_value)
        return f"T{date_prefix}.{suffix}"

    def allocate(
        self,
        ctx: TenantContext,
        *,
        org_timezone: str = "UTC",
        idempotency_key: Optional[str] = None,
        now_utc: Optional[datetime] = None,
        sequence_fetcher: Optional[Callable[[str, str], int]] = None,
    ) -> AllocatedTicketIdentity:
        """
        Allocate a canonical TICKET_UID and Snowflake-sequence TICKETNUMBER.

        Retries with the same `(ctx.organisation_id, idempotency_key)` return the
        original allocated pair without advancing `SEQ_TICKET_NUMBER`.
        """
        with self._lock:
            if idempotency_key:
                cached = self._idempotency_cache.get((ctx.organisation_id, idempotency_key))
                if cached:
                    return cached

                # Check Snowflake persisted idempotency record when connected
                if self.db_router and self.db_router.is_connected(ctx.organisation_id):
                    existing = self.db_router.execute_tenant_query(
                        ctx,
                        f"SELECT TICKET_UID, TICKETNUMBER FROM {self.database}.{ctx.schema}.CTTC_MOCK_TICKETS "
                        "WHERE IDEMPOTENCY_KEY = %s LIMIT 1",
                        (idempotency_key,),
                    )
                    if existing:
                        row = existing[0]
                        t_num = str(row["TICKETNUMBER"])
                        try:
                            seq_val = int(t_num.split(".")[-1])
                        except Exception:
                            seq_val = 0
                        alloc = AllocatedTicketIdentity(
                            ticket_uid=str(row["TICKET_UID"]),
                            ticket_number=t_num,
                            organisation_id=ctx.organisation_id,
                            sequence_value=seq_val,
                            created_utc=now_utc or datetime.now(timezone.utc),
                        )
                        self._idempotency_cache[(ctx.organisation_id, idempotency_key)] = alloc
                        return alloc

            seq_fqn = f"{self.database}.{ctx.schema}.SEQ_TICKET_NUMBER"
            if sequence_fetcher is not None:
                seq_val = int(sequence_fetcher(ctx.organisation_id, ctx.schema))
            elif self.db_router and self.db_router.is_connected(ctx.organisation_id):
                rows = self.db_router.execute_tenant_query(
                    ctx,
                    f"SELECT {seq_fqn}.NEXTVAL AS SEQ_VAL",
                )
                if not rows or rows[0].get("SEQ_VAL") is None:
                    raise TicketSequenceError(f"Failed to read {seq_fqn}.NEXTVAL")
                seq_val = int(rows[0]["SEQ_VAL"])
            else:
                raise TicketSequenceError(
                    f"Snowflake connection unavailable for {ctx.organisation_id} sequence {seq_fqn}; "
                    "failing closed (external/JSON counters disabled)."
                )

            now_dt = now_utc or datetime.now(timezone.utc)
            ticket_number = self.format_ticket_number(seq_val, org_timezone=org_timezone, now_utc=now_dt)
            ticket_uid = str(uuid.uuid4())
            alloc = AllocatedTicketIdentity(
                ticket_uid=ticket_uid,
                ticket_number=ticket_number,
                organisation_id=ctx.organisation_id,
                sequence_value=seq_val,
                created_utc=now_dt,
            )
            if idempotency_key:
                self._idempotency_cache[(ctx.organisation_id, idempotency_key)] = alloc
            return alloc
