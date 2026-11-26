"""
V3 Transactional Ticket Lifecycle, Historical UID Reconciliation, Tech-Scoped Workload
Recalculation, and Canonical Resolved Ever Analytics Service.
"""

import hashlib
import uuid
from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional, Tuple

from src.security.tenant_context import AuthorizationError, TenantContext

ACTIVE_WORKLOAD_EXCLUDED_STATUSES = {"resolved", "closed", "cancelled", "complete", "completed"}
ACTIVE_STATUSES = {"open", "in progress", "in_progress", "pending", "assigned", "escalated"}


class ConcurrencyConflictError(RuntimeError):
    """Raised when optimistic ROW_VERSION lock fails due to concurrent mutation."""


def compute_history_idempotency_key(
    *,
    organisation_id: str,
    ticket_uid: str,
    event_type: str,
    row_version_before: int,
    target_state: str,
    client_key: Optional[str] = None,
) -> str:
    """
    Generate a deterministic idempotency key stable across identical operation retries
    without relying on Snowflake's unenforced UNIQUE constraints.
    """
    raw = "|".join([
        organisation_id.strip().upper(),
        ticket_uid.strip(),
        event_type.strip().upper(),
        str(row_version_before),
        target_state.strip().lower(),
        (client_key or "").strip(),
    ])
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def reconcile_logical_tickets(
    active_rows: List[Dict[str, Any]],
    closed_rows: List[Dict[str, Any]],
    organisation_id: str = "CTTC",
) -> Tuple[List[Dict[str, Any]], Dict[str, str], List[Dict[str, Any]]]:
    """
    Reconcile active & closed ticket tables into one canonical TICKET_UID map and
    conflict-free unified ticket list.

    Fixes backend/main.py#L939 where reopened active tickets were suppressed if a row
    existed in CTTC_MOCK_CLOSED_TICKETS.
    Returns `(unified_tickets, ticket_uid_map, conflict_audit_rows)`.
    """
    uid_map: Dict[str, str] = {}
    conflicts: List[Dict[str, Any]] = []
    active_by_num: Dict[str, Dict[str, Any]] = {}
    closed_by_num: Dict[str, Dict[str, Any]] = {}

    def _norm(val: Any) -> str:
        return str(val or "").strip().upper()

    for row in active_rows or []:
        tnum = _norm(row.get("TICKETNUMBER") or row.get("ticket_number"))
        if tnum and tnum not in ("TICKETNUMBER", "NONE", "NULL"):
            active_by_num[tnum] = dict(row)

    for row in closed_rows or []:
        tnum = _norm(row.get("TICKETNUMBER") or row.get("ticket_number"))
        if tnum and tnum not in ("TICKETNUMBER", "NONE", "NULL"):
            closed_by_num[tnum] = dict(row)

    all_nums = sorted(set(active_by_num.keys()) | set(closed_by_num.keys()))
    unified: List[Dict[str, Any]] = []

    for tnum in all_nums:
        a = active_by_num.get(tnum)
        c = closed_by_num.get(tnum)

        existing_uid = (
            (a or {}).get("TICKET_UID")
            or (c or {}).get("TICKET_UID")
            or str(uuid.uuid5(uuid.NAMESPACE_DNS, f"{organisation_id}:{tnum}"))
        )
        uid_map[tnum] = str(existing_uid)

        if a and c:
            a_st = str(a.get("STATUS") or "").strip().lower()
            c_st = str(c.get("STATUS") or "").strip().lower()
            if a_st in ACTIVE_STATUSES and c_st in ACTIVE_WORKLOAD_EXCLUDED_STATUSES:
                # Reopened active ticket MUST win over stale closed archive row!
                merged = dict(a)
                merged["TICKET_UID"] = uid_map[tnum]
                merged["ORGANISATION_ID"] = organisation_id
                if not merged.get("CREATED_AT") and c.get("ORIGINAL_CREATED_AT"):
                    merged["CREATED_AT"] = c["ORIGINAL_CREATED_AT"]
                conflicts.append({
                    "ticket_number": tnum,
                    "ticket_uid": uid_map[tnum],
                    "resolution": "REOPENED_ACTIVE_SUPERSEDES_CLOSED",
                    "active_status": a.get("STATUS"),
                    "closed_status": c.get("STATUS"),
                })
                unified.append(merged)
            else:
                merged = dict(c)
                merged.update({k: v for k, v in a.items() if v is not None and v != ""})
                merged["TICKET_UID"] = uid_map[tnum]
                merged["ORGANISATION_ID"] = organisation_id
                if not merged.get("CREATED_AT") and c.get("ORIGINAL_CREATED_AT"):
                    merged["CREATED_AT"] = c["ORIGINAL_CREATED_AT"]
                conflicts.append({
                    "ticket_number": tnum,
                    "ticket_uid": uid_map[tnum],
                    "resolution": "COMPLETED_MERGED_SINGLE_LOGICAL_TICKET",
                    "active_status": a.get("STATUS"),
                    "closed_status": c.get("STATUS"),
                })
                unified.append(merged)
        elif a:
            row_out = dict(a)
            row_out["TICKET_UID"] = uid_map[tnum]
            row_out.setdefault("ORGANISATION_ID", organisation_id)
            unified.append(row_out)
        else:
            row_out = dict(c)  # type: ignore[arg-type]
            row_out["TICKET_UID"] = uid_map[tnum]
            row_out.setdefault("ORGANISATION_ID", organisation_id)
            if not row_out.get("CREATED_AT") and row_out.get("ORIGINAL_CREATED_AT"):
                row_out["CREATED_AT"] = row_out["ORIGINAL_CREATED_AT"]
            unified.append(row_out)

    return unified, uid_map, conflicts


def build_technician_workload_update_sql(
    database: str,
    org_schema: str,
    technician_ids: Iterable[str],
) -> Optional[Tuple[str, Tuple[Any, ...]]]:
    """
    Build technician-specific workload recalculation SQL inside `{org_schema}`.

    Counts ONLY eligible active assignments belonging to each affected technician ID
    (never org-wide total counts).
    """
    cleaned_ids = sorted({str(t).strip() for t in technician_ids if str(t or "").strip()})
    if not cleaned_ids:
        return None
    placeholders = ", ".join(["UPPER(TRIM(%s))"] * len(cleaned_ids))
    sql = f"""
        UPDATE {database}.{org_schema}.CTTC_MOCK_TECHNICIAN_DATA AS tech
        SET CURRENT_WORKLOAD = COALESCE((
            SELECT COUNT(DISTINCT tk.TICKET_UID)
            FROM {database}.{org_schema}.CTTC_MOCK_TICKETS AS tk
            WHERE UPPER(TRIM(tk.TECHNICIAN_ID)) = UPPER(TRIM(tech.TECHNICIAN_ID))
              AND COALESCE(tk.IS_DELETED, FALSE) = FALSE
              AND (
                  tk.STATUS IS NULL
                  OR LOWER(TRIM(tk.STATUS)) NOT IN ('resolved', 'closed', 'cancelled', 'complete', 'completed')
              )
        ), 0)
        WHERE UPPER(TRIM(tech.TECHNICIAN_ID)) IN ({placeholders})
    """
    return sql, tuple(cleaned_ids)


def build_transactional_ticket_mutation_statements(
    *,
    database: str,
    ctx: TenantContext,
    ticket_uid: str,
    ticket_number: str,
    expected_row_version: int,
    new_status: Optional[str] = None,
    previous_status: Optional[str] = None,
    new_tech_id: Optional[str] = None,
    new_tech_email: Optional[str] = None,
    previous_tech_id: Optional[str] = None,
    event_type: str = "STATUS_CHANGED",
    resolved_at_utc: Optional[str] = None,
    notes: str = "",
    client_idempotency_key: Optional[str] = None,
) -> List[Tuple[str, Tuple[Any, ...]]]:
    """
    Produce atomic SQL statements for Snowflake transaction execution:
      1. Optimistic-locked ticket update (`ROW_VERSION = ROW_VERSION + 1`)
      2. Idempotent `MERGE INTO TICKET_HISTORY` (`IDEMPOTENCY_KEY`)
      3. Technician-specific workload recalculation for affected tech IDs
    """
    schema = ctx.schema
    set_clauses = ["ROW_VERSION = ROW_VERSION + 1"]
    params: List[Any] = []
    if new_status is not None:
        set_clauses.append("STATUS = %s")
        params.append(new_status)
    if new_tech_id is not None:
        set_clauses.append("TECHNICIAN_ID = %s")
        params.append(new_tech_id)
    if new_tech_email is not None:
        set_clauses.append("TECHNICIANEMAIL = %s")
        params.append(new_tech_email)
    if resolved_at_utc is not None:
        set_clauses.append("RESOLVED_AT = COALESCE(RESOLVED_AT, %s)")
        params.append(resolved_at_utc)

    params.extend([ticket_uid, expected_row_version])
    update_ticket_sql = (
        f"UPDATE {database}.{schema}.CTTC_MOCK_TICKETS "
        f"SET {', '.join(set_clauses)} "
        "WHERE TICKET_UID = %s AND ROW_VERSION = %s"
    )

    idem_key = compute_history_idempotency_key(
        organisation_id=ctx.organisation_id,
        ticket_uid=ticket_uid,
        event_type=event_type,
        row_version_before=expected_row_version,
        target_state=f"{new_status or ''}:{new_tech_id or ''}",
        client_key=client_idempotency_key,
    )
    history_id = str(uuid.uuid4())
    merge_history_sql = f"""
        MERGE INTO {database}.{schema}.TICKET_HISTORY AS t
        USING (SELECT %s AS IDEMPOTENCY_KEY) AS s
        ON t.IDEMPOTENCY_KEY = s.IDEMPOTENCY_KEY
        WHEN NOT MATCHED THEN
            INSERT (
                HISTORY_ID, IDEMPOTENCY_KEY, ORGANISATION_ID, TICKET_UID, TICKETNUMBER,
                EVENT_TYPE, PREVIOUS_STATUS, NEW_STATUS, PREVIOUS_TECH_ID, NEW_TECH_ID,
                ACTOR_IDENTITY_ID, ACTOR_ROLE, RESOLVED_AT, EVIDENCE_SOURCE, NOTES
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'LIVE_WORKFLOW', %s)
    """
    merge_params = (
        idem_key,
        history_id,
        idem_key,
        ctx.organisation_id,
        ticket_uid,
        ticket_number,
        event_type,
        previous_status,
        new_status,
        previous_tech_id,
        new_tech_id,
        ctx.identity_id,
        ctx.role,
        resolved_at_utc,
        notes[:2000],
    )

    stmts: List[Tuple[str, Tuple[Any, ...]]] = [
        (update_ticket_sql, tuple(params)),
        (merge_history_sql, merge_params),
    ]

    wl_stmt = build_technician_workload_update_sql(
        database, schema, [x for x in (previous_tech_id, new_tech_id) if x]
    )
    if wl_stmt:
        stmts.append(wl_stmt)
    return stmts


def _parse_iso_dt(raw: Any) -> Optional[datetime]:
    if isinstance(raw, datetime):
        return raw.replace(tzinfo=None)
    if not raw:
        return None
    try:
        return datetime.fromisoformat(str(raw).strip().replace("Z", "").split("+")[0])
    except Exception:
        return None


def compute_resolved_ever_analytics(
    unified_tickets: List[Dict[str, Any]],
    history_rows: Optional[List[Dict[str, Any]]] = None,
    *,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Compute canonical V3 Resolved Ever metrics:
      - Total Tickets (respects creation-date cohort filter)
      - Resolved Ever – All Time (invariant under dashboard date filter)
      - Resolved Ever – Selected Period (creation-date cohort)
      - Resolution Rate (Selected-Period Resolved Ever / Selected-Period Total * 100)
      - Current Open / In Progress / Pending / Closed
      - Average Resolution Time (creation -> first verified resolution)
      - Resolutions Over Time (grouped by first verified resolution date)
      - Historical closed tickets lacking resolution evidence flagged as unverified_closed_count
    """
    history_rows = history_rows or []
    first_resolved_by_uid: Dict[str, datetime] = {}

    for h in history_rows:
        ev = str(h.get("EVENT_TYPE") or "").upper()
        new_st = str(h.get("NEW_STATUS") or "").strip().lower()
        src = str(h.get("EVIDENCE_SOURCE") or "LIVE_WORKFLOW").upper()
        if src not in ("LIVE_WORKFLOW", "MIGRATED_RESOLVED_AT"):
            continue
        if ev == "TICKET_RESOLVED" or new_st == "resolved":
            uid = str(h.get("TICKET_UID") or h.get("TICKETNUMBER") or "")
            ts = _parse_iso_dt(h.get("RESOLVED_AT") or h.get("EVENT_TIMESTAMP"))
            if uid and ts:
                if uid not in first_resolved_by_uid or ts < first_resolved_by_uid[uid]:
                    first_resolved_by_uid[uid] = ts

    start_dt = _parse_iso_dt(start_date) if start_date else None
    end_dt = _parse_iso_dt(end_date) if end_date else None

    seen_uids = set()
    resolved_ever_all_time_uids = set()
    cohort_uids = set()
    resolved_ever_cohort_uids = set()
    unverified_closed_uids = set()
    durations_hours: List[float] = []
    resolutions_over_time: Dict[str, int] = {}
    status_counts = {"open": 0, "in_progress": 0, "pending": 0, "closed": 0}

    for tk in unified_tickets or []:
        uid = str(tk.get("TICKET_UID") or tk.get("TICKETNUMBER") or "").strip()
        if not uid or uid in seen_uids:
            continue
        seen_uids.add(uid)

        status_l = str(tk.get("STATUS") or tk.get("status") or "Open").strip().lower()
        created_dt = _parse_iso_dt(tk.get("CREATED_AT") or tk.get("ORIGINAL_CREATED_AT") or tk.get("created_at"))
        verified_res_dt = first_resolved_by_uid.get(uid) or _parse_iso_dt(tk.get("RESOLVED_AT") or tk.get("resolved_at"))

        is_resolved_ever = verified_res_dt is not None or status_l == "resolved"
        if is_resolved_ever:
            resolved_ever_all_time_uids.add(uid)
            if verified_res_dt:
                day_key = verified_res_dt.strftime("%Y-%m-%d")
                resolutions_over_time[day_key] = resolutions_over_time.get(day_key, 0) + 1
        elif status_l == "closed":
            # Historical closed ticket with zero verified resolution evidence -> exclude & flag!
            unverified_closed_uids.add(uid)

        if status_l == "open":
            status_counts["open"] += 1
        elif status_l in ("in progress", "in_progress", "assigned"):
            status_counts["in_progress"] += 1
        elif status_l == "pending":
            status_counts["pending"] += 1
        elif status_l == "closed":
            status_counts["closed"] += 1

        in_cohort = True
        if start_dt and (not created_dt or created_dt < start_dt):
            in_cohort = False
        if end_dt and (not created_dt or created_dt > end_dt):
            in_cohort = False

        if in_cohort:
            cohort_uids.add(uid)
            if is_resolved_ever:
                resolved_ever_cohort_uids.add(uid)
                if created_dt and verified_res_dt and verified_res_dt >= created_dt:
                    durations_hours.append((verified_res_dt - created_dt).total_seconds() / 3600.0)

    total_cohort = len(cohort_uids)
    res_cohort = len(resolved_ever_cohort_uids)
    res_rate = round((res_cohort / total_cohort) * 100.0, 2) if total_cohort > 0 else 0.0
    avg_res_h = round(sum(durations_hours) / len(durations_hours), 2) if durations_hours else None

    return {
        "total_tickets": total_cohort,
        "resolved_ever_all_time": len(resolved_ever_all_time_uids),
        "resolved_ever_selected_period": res_cohort,
        "resolution_rate": res_rate,
        "current_open": status_counts["open"],
        "current_in_progress": status_counts["in_progress"],
        "current_pending": status_counts["pending"],
        "current_closed": status_counts["closed"],
        "average_resolution_hours": avg_res_h,
        "resolutions_over_time": [
            {"date": d, "resolved_count": c} for d, c in sorted(resolutions_over_time.items())
        ],
        "unverified_closed_count": len(unverified_closed_uids),
        "unverified_closed_ticket_uids": sorted(unverified_closed_uids),
    }
