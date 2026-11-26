"""
Phase 3 & 6 Automated Verification Suite:
Snowflake Multi-Tenant Routing, Sequence Ticket Numbering, Lifecycle Transactions,
Historical Reconciliation, Workload Recalculation, and Canonical Resolved Ever Analytics.
"""

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
import pytest

from fastapi.testclient import TestClient

from src.database.snowflake_db import SnowflakeConnection, TenantSnowflakeRouter
SnowflakeConnection._connect_to_snowflake = lambda self: setattr(self, "conn", None)  # type: ignore[method-assign]

from backend.main import app, control_store
from src.agents.assignment_agent import AssignmentAgentIntegration
from src.security.tenant_context import TenantContext, hash_password
from src.services.ticket_counter import (
    SnowflakeTicketNumberAllocator,
    TicketSequenceError,
)
from src.services.ticket_lifecycle_service import (
    build_transactional_ticket_mutation_statements,
    compute_history_idempotency_key,
    compute_resolved_ever_analytics,
    reconcile_logical_tickets,
)
from src.utils.workload_monitor import RealTimeWorkloadMonitor
from src.services.snowflake_bootstrap import ensure_v3_snowflake_bootstrap, split_snowflake_sql_statements

client = TestClient(app)


def _make_ctx(org_id: str, schema: str, role: str = "admin", identity_id: str = "adm-1") -> TenantContext:
    return TenantContext(
        organisation_id=org_id,
        organisation_name=org_id,
        schema=schema,
        reporting_schema=f"{schema}_REPORTING",
        identity_id=identity_id,
        role=role,
        role_entity_id=f"{org_id}-ENT-1",
        username=f"{org_id.lower()}_user",
        email=f"{org_id.lower()}@example.com",
    )


def test_snowflake_sequence_format_monotonic_non_resetting_and_idempotent():
    allocator = SnowflakeTicketNumberAllocator(database="TEST_DB")
    ctx_cttc = _make_ctx("CTTC", "CTTC")
    ctx_64 = _make_ctx("64_SQUARES", "ORG_64SQUARES")

    seq_state = {"CTTC": 9998, "ORG_64SQUARES": 0}

    def fake_fetcher(org_id: str, schema: str) -> int:
        assert schema in seq_state
        seq_state[schema] += 1
        return seq_state[schema]

    day1 = datetime(2026, 11, 24, 23, 55, tzinfo=timezone.utc)
    day2 = datetime(2026, 11, 25, 0, 5, tzinfo=timezone.utc)

    t1 = allocator.allocate(ctx_cttc, org_timezone="UTC", idempotency_key="req-1", now_utc=day1, sequence_fetcher=fake_fetcher)
    assert t1.ticket_number == "T20261124.9999"

    # Retrying identical idempotency key does NOT consume sequence or create duplicate
    t1_retry = allocator.allocate(ctx_cttc, org_timezone="UTC", idempotency_key="req-1", now_utc=day1, sequence_fetcher=fake_fetcher)
    assert t1_retry.ticket_number == t1.ticket_number
    assert t1_retry.ticket_uid == t1.ticket_uid
    assert seq_state["CTTC"] == 9999

    # Day rolls over -> sequence expands cleanly past 9999 without daily reset
    t2 = allocator.allocate(ctx_cttc, org_timezone="UTC", idempotency_key="req-2", now_utc=day2, sequence_fetcher=fake_fetcher)
    assert t2.ticket_number == "T20261125.10000"

    # Org-local timezone affects date prefix only, while 64 Squares has independent sequence starting at 1
    s1 = allocator.allocate(ctx_64, org_timezone="Asia/Kolkata", idempotency_key="sq-1", now_utc=day1, sequence_fetcher=fake_fetcher)
    assert s1.ticket_number == "T20261125.0001"
    assert s1.ticket_uid != t1.ticket_uid


def test_ticket_allocator_fails_closed_when_snowflake_unavailable():
    allocator = SnowflakeTicketNumberAllocator(db_router=None)
    ctx_64 = _make_ctx("64_SQUARES", "ORG_64SQUARES")
    with pytest.raises(TicketSequenceError):
        allocator.allocate(ctx_64)


def test_tenant_snowflake_router_blocks_cross_schema_sql_and_fails_closed():
    router = TenantSnowflakeRouter(database="TEST_DB")
    cttc_conn = MagicMock()
    cttc_conn.is_connected.return_value = True
    cttc_conn.execute_query.return_value = [{"CNT": 1}]
    router.register_tenant_connection("CTTC", "CTTC", cttc_conn)

    ctx_cttc = _make_ctx("CTTC", "CTTC")
    ctx_64 = _make_ctx("64_SQUARES", "ORG_64SQUARES")

    assert router.execute_tenant_query(ctx_cttc, "SELECT 1 FROM TEST_DB.CTTC.CTTC_MOCK_TICKETS") == [{"CNT": 1}]

    with pytest.raises(PermissionError, match="Cross-tenant SQL reference blocked"):
        router.execute_tenant_query(ctx_cttc, "SELECT * FROM TEST_DB.ORG_64SQUARES.CTTC_MOCK_TICKETS")

    with pytest.raises(ConnectionError):
        router.execute_tenant_query(ctx_64, "SELECT 1")


def test_reconcile_logical_tickets_fixes_reopened_suppression_and_flags_conflicts():
    active = [
        {"TICKETNUMBER": "T20261015.0010", "STATUS": "Open", "TITLE": "Reopened fiber drop"},
        {"TICKETNUMBER": "T20261015.0011", "STATUS": "Resolved", "RESOLVED_AT": "2026-10-16T10:00:00Z"},
    ]
    closed = [
        {"TICKETNUMBER": "T20261015.0010", "STATUS": "Closed", "ORIGINAL_CREATED_AT": "2026-10-15T09:00:00Z"},
        {"TICKETNUMBER": "T20261015.0012", "STATUS": "Closed", "ORIGINAL_CREATED_AT": "2026-10-14T08:00:00Z"},
    ]
    unified, uid_map, conflicts = reconcile_logical_tickets(active, closed, organisation_id="CTTC")

    by_num = {r["TICKETNUMBER"]: r for r in unified}
    # Reopened active ticket must supersede stale closed record cleanly
    assert by_num["T20261015.0010"]["STATUS"] == "Open"
    assert by_num["T20261015.0010"]["CREATED_AT"] == "2026-10-15T09:00:00Z"
    assert len(uid_map) == 3
    assert any(c["resolution"] == "REOPENED_ACTIVE_SUPERSEDES_CLOSED" for c in conflicts)


def test_resolved_ever_analytics_cohort_invariant_and_excludes_unverified_closed():
    tickets = [
        # Resolved in Oct before selected Nov range, later reopened or closed
        {
            "TICKET_UID": "uid-1",
            "TICKETNUMBER": "T20261001.0001",
            "STATUS": "Closed",
            "CREATED_AT": "2026-10-01T10:00:00",
            "RESOLVED_AT": "2026-10-02T10:00:00",
        },
        # Created & resolved in Nov
        {
            "TICKET_UID": "uid-2",
            "TICKETNUMBER": "T20261110.0002",
            "STATUS": "Resolved",
            "CREATED_AT": "2026-11-10T10:00:00",
            "RESOLVED_AT": "2026-11-10T14:00:00",
        },
        # Historical closed ticket WITHOUT any verified resolution timestamp/event
        {
            "TICKET_UID": "uid-3",
            "TICKETNUMBER": "T20261111.0003",
            "STATUS": "Closed",
            "CREATED_AT": "2026-11-11T09:00:00",
        },
        # Currently Open in Nov
        {
            "TICKET_UID": "uid-4",
            "TICKETNUMBER": "T20261112.0004",
            "STATUS": "Open",
            "CREATED_AT": "2026-11-12T09:00:00",
        },
    ]

    all_period = compute_resolved_ever_analytics(tickets)
    nov_only = compute_resolved_ever_analytics(tickets, start_date="2026-11-01T00:00:00", end_date="2026-11-30T23:59:59")

    assert all_period["resolved_ever_all_time"] == 2
    assert nov_only["resolved_ever_all_time"] == 2  # Invariant under date range filter
    assert nov_only["total_tickets"] == 3
    assert nov_only["resolved_ever_selected_period"] == 1
    assert nov_only["resolution_rate"] == 33.33
    assert nov_only["unverified_closed_count"] == 1
    assert nov_only["unverified_closed_ticket_uids"] == ["uid-3"]


def test_technician_workload_sql_and_transactional_mutation_scope_and_idempotency():
    ctx = _make_ctx("64_SQUARES", "ORG_64SQUARES")
    stmts = build_transactional_ticket_mutation_statements(
        database="TEST_DB",
        ctx=ctx,
        ticket_uid="uid-99",
        ticket_number="T20261124.0001",
        expected_row_version=2,
        new_status="Resolved",
        previous_status="Open",
        new_tech_id="TECH-64-01",
        previous_tech_id="TECH-64-02",
        event_type="TICKET_RESOLVED",
        resolved_at_utc="2026-11-24T12:00:00Z",
    )
    assert len(stmts) == 3
    assert "TEST_DB.ORG_64SQUARES.CTTC_MOCK_TICKETS" in stmts[0][0]
    assert "ROW_VERSION = ROW_VERSION + 1" in stmts[0][0]
    assert "MERGE INTO TEST_DB.ORG_64SQUARES.TICKET_HISTORY" in stmts[1][0]
    # Workload recalculation must filter explicitly by affected technician IDs (never org-wide)
    wl_sql, wl_params = stmts[2]
    assert "WHERE UPPER(TRIM(tk.TECHNICIAN_ID)) = UPPER(TRIM(tech.TECHNICIAN_ID))" in wl_sql
    assert "UPPER(TRIM(tech.TECHNICIAN_ID)) IN" in wl_sql
    assert set(wl_params) == {"TECH-64-01", "TECH-64-02"}

    # Idempotency key stability check across retries vs version increment
    k1 = compute_history_idempotency_key(organisation_id="64_SQUARES", ticket_uid="uid-99", event_type="TICKET_RESOLVED", row_version_before=2, target_state="Resolved:TECH-64-01")
    k2 = compute_history_idempotency_key(organisation_id="64_SQUARES", ticket_uid="uid-99", event_type="TICKET_RESOLVED", row_version_before=2, target_state="Resolved:TECH-64-01")
    k3 = compute_history_idempotency_key(organisation_id="64_SQUARES", ticket_uid="uid-99", event_type="TICKET_RESOLVED", row_version_before=3, target_state="Resolved:TECH-64-01")
    assert k1 == k2 != k3


def test_assignment_agent_non_cttc_no_eligible_tech_returns_unassigned_admin_alert():
    fake_db = MagicMock()
    fake_db.is_connected.return_value = False
    fake_db.conn = None

    agent = AssignmentAgentIntegration(db_connection=fake_db)
    ctx_64 = _make_ctx("64_SQUARES", "ORG_64SQUARES")
    res = agent.process_ticket_assignment(
        {"new_ticket": {"ticket_number": "T20261124.0001", "title": "VPN down", "description": "Cannot reach VPN"}},
        tenant_context=ctx_64,
    )

    info = res["assignment_result"]
    assert info["status"] == "Unassigned"
    assert info["technician_id"] is None
    assert info["assigned_technician"] is None
    assert info["admin_alert_required"] is True


def test_cross_org_manual_assignment_rejected_404():
    control_store.register_organisation(
        organisation_id="64_SQUARES",
        organisation_name="64 Squares",
        data_schema="ORG_64SQUARES",
        reporting_schema="ORG_64SQUARES_REPORTING",
        status="ACTIVE",
    )
    control_store.register_account(
        organisation_id="64_SQUARES",
        username="ops64_test_adm",
        email="ops64_test@64squares-tenant.example",
        full_name="64Sq Test Admin",
        role="admin",
        password_or_hash=hash_password("AdminPass!123"),
        role_entity_id="ADM-64-TEST",
    )
    adm_ctx = control_store.authenticate(username="ops64_test_adm", password="AdminPass!123", requested_role="admin")
    tok = control_store.issue_token_pair(adm_ctx)["access_token"]

    mock_sf = MagicMock()
    mock_sf.is_connected.return_value = True
    # Simulated query in TEST_DB.ORG_64SQUARES returns empty for a CTTC technician ID (TECH-TR-01)
    mock_sf.execute_query.return_value = []

    with patch("backend.main.snowflake_conn", mock_sf):
        resp = client.post(
            "/tickets/T20261124.0001/assign",
            json={"technician_id": "TECH-TR-01"},
            headers={"Authorization": f"Bearer {tok}"},
        )
    assert resp.status_code == 404
    called_sql = mock_sf.execute_query.call_args[0][0]
    assert ".ORG_64SQUARES.CTTC_MOCK_TECHNICIAN_DATA" in called_sql


def test_workload_monitor_respects_distributed_lease():
    mock_agent = MagicMock()
    mock_agent.refresh_all_technician_workloads.return_value = {"a@b.com": 2}
    ctx_64 = _make_ctx("64_SQUARES", "ORG_64SQUARES")

    # Lease denied -> skipped cleanly
    mon_denied = RealTimeWorkloadMonitor(mock_agent, lease_acquirer=lambda key, holder, ttl: False)
    assert mon_denied.refresh_organisation_workloads(ctx_64) == {}
    mock_agent.refresh_all_technician_workloads.assert_not_called()

    # Lease acquired -> runs scoped refresh
    mon_ok = RealTimeWorkloadMonitor(mock_agent, lease_acquirer=lambda key, holder, ttl: True)
    assert mon_ok.refresh_organisation_workloads(ctx_64) == {"a@b.com": 2}
    mock_agent.refresh_all_technician_workloads.assert_called_once()


def test_snowflake_v3_startup_bootstrap_runs_non_destructive_ddl_views_and_seeds():
    from pathlib import Path

    # Disconnected -> graceful skip
    disc = MagicMock()
    disc.is_connected.return_value = False
    assert ensure_v3_snowflake_bootstrap(disc)["status"] == "SKIPPED_DISCONNECTED"

    # Stored procedures inside v3_01_control_schema.sql must stay intact when split
    v3_01 = Path(r"C:\Autotask\migrations\v3_01_control_schema.sql").read_text(encoding="utf-8")
    stmts = split_snowflake_sql_statements(v3_01)
    proc_stmts = [s for s in stmts if "SP_UPDATE_SESSION_STATE" in s]
    assert len(proc_stmts) == 1 and "$$" in proc_stmts[0] and "RETURN 'OK';" in proc_stmts[0]

    # Connected -> creates missing schemas/tables, CREATE OR REPLACE views/procs, and MERGEs 64 Squares accounts
    conn = MagicMock()
    conn.is_connected.return_value = True
    summary = ensure_v3_snowflake_bootstrap(conn, database="TEST_DB", include_dev_64squares_accounts=True, recreate_64squares_dev=False)

    assert summary["status"] == "COMPLETED"
    assert summary["seeded_accounts"] == ["ops64_admin", "tech64_priya", "user64_arjun"]
    sql_calls = [c[0][0] for c in conn.execute_query.call_args_list]
    assert any("CREATE SCHEMA IF NOT EXISTS TEST_DB.ORG_64SQUARES" in s for s in sql_calls)
    assert any("CREATE OR REPLACE VIEW TEST_DB.ORG_64SQUARES_REPORTING.VW_UNIFIED_TICKETS" in s for s in sql_calls)
    assert any("MERGE INTO TEST_DB.ORG_64SQUARES.ADMIN_USERS" in s for s in sql_calls)
    assert not any("CREATE OR REPLACE TABLE" in s.upper() for s in sql_calls)


def test_same_database_different_schemas_for_cttc_and_64squares():
    cttc_ctx = control_store.authenticate(username="admin", password="admin", requested_role="admin")
    sq_ctx = control_store.authenticate(username="ops64_admin", password="Org64Admin!2026", requested_role="admin")
    assert cttc_ctx.schema == "CTTC"
    assert sq_ctx.schema == "ORG_64SQUARES"

    cttc_tok = control_store.issue_token_pair(cttc_ctx)["access_token"]
    sq_tok = control_store.issue_token_pair(sq_ctx)["access_token"]

    mock_sf = MagicMock()
    mock_sf.is_connected.return_value = True
    mock_sf.execute_query.return_value = []

    with patch("backend.main.snowflake_conn", mock_sf), patch("backend.chatbot.simple_router.snowflake_conn", mock_sf):
        client.get("/tickets/count", headers={"Authorization": f"Bearer {cttc_tok}"})
        cttc_sqls = [c[0][0] for c in mock_sf.execute_query.call_args_list]
        mock_sf.execute_query.reset_mock()

        client.get("/tickets/count", headers={"Authorization": f"Bearer {sq_tok}"})
        client.get("/technicians", headers={"Authorization": f"Bearer {sq_tok}"})
        client.get("/users", headers={"Authorization": f"Bearer {sq_tok}"})
        client.get("/chatbot/tickets/my", headers={"Authorization": f"Bearer {sq_tok}"})
        sq_sqls = [c[0][0] for c in mock_sf.execute_query.call_args_list]

    assert any(".CTTC.CTTC_MOCK_TICKETS" in s for s in cttc_sqls)
    assert not any(".ORG_64SQUARES." in s for s in cttc_sqls)
    assert any(".ORG_64SQUARES.CTTC_MOCK_TICKETS" in s for s in sq_sqls)
    assert any(".ORG_64SQUARES.CTTC_MOCK_TECHNICIAN_DATA" in s for s in sq_sqls)
    assert any(".ORG_64SQUARES.CTTC_MOCK_USER_DATA" in s for s in sq_sqls)
    assert not any(".CTTC." in s for s in sq_sqls)


def test_admin_create_technician_writes_org_64squares_and_surfaces_persistence_status():
    sq_ctx = control_store.authenticate(username="ops64_admin", password="Org64Admin!2026", requested_role="admin")
    sq_tok = control_store.issue_token_pair(sq_ctx)["access_token"]

    # 1) When Snowflake is disconnected, returns explicit snowflake_persisted=False (never hides offline DB)
    with patch("backend.main.snowflake_conn", None):
        r_off = client.post(
            "/admin/technicians",
            json={
                "username": "tech64_offline_check",
                "password": "StrongPass!123",
                "full_name": "Offline Check",
                "email": "offline.check@64squares-tenant.example",
            },
            headers={"Authorization": f"Bearer {sq_tok}"},
        )
    assert r_off.status_code == 200
    assert r_off.json()["snowflake_persisted"] is False
    assert "Snowflake not updated" in r_off.json()["message"]

    # 2) When Snowflake is connected, writes directly into ORG_64SQUARES.CTTC_MOCK_TECHNICIAN_DATA and CONTROL
    mock_sf = MagicMock()
    mock_sf.is_connected.return_value = True
    mock_cur = MagicMock()
    mock_sf.conn.cursor.return_value.__enter__.return_value = mock_cur

    with patch("backend.main.snowflake_conn", mock_sf):
        r_on = client.post(
            "/admin/technicians",
            json={
                "username": "tech64_online_check",
                "password": "StrongPass!123",
                "full_name": "Online Check",
                "email": "online.check@64squares-tenant.example",
            },
            headers={"Authorization": f"Bearer {sq_tok}"},
        )
    assert r_on.status_code == 200
    assert r_on.json()["snowflake_persisted"] is True
    executed_sqls = [call[0][0] for call in mock_cur.execute.call_args_list]
    assert any(".ORG_64SQUARES.CTTC_MOCK_TECHNICIAN_DATA" in sql for sql in executed_sqls)
    assert any(".CONTROL.USER_IDENTITIES" in sql for sql in executed_sqls)


