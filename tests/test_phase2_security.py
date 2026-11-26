"""
Phase 2 Comprehensive Security, Identity, TenantContext, and Regression Test Suite.

Executes offline against the FastAPI ASGI app via TestClient with controlled
test fixtures — zero live Snowflake writes required.
"""

import hashlib
import hmac
import logging
import os
import sys
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# Ensure offline deterministic tests do not hang attempting live Snowflake network calls at import time
from src.database.snowflake_db import SnowflakeConnection  # noqa: E402
SnowflakeConnection._connect_to_snowflake = lambda self: setattr(self, "conn", None)  # type: ignore[method-assign]

from backend.main import app  # noqa: E402
from src.config.platform_policy import (  # noqa: E402
    DOMAIN_ELIGIBILITY_RULES,
    classify_ticket_domain,
    filter_resolution_for_role,
    is_technician_domain_eligible,
    sanitize_customer_resolution,
    validate_platform_policy,
)
from src.security.audit import SanitizingLogFilter  # noqa: E402
from src.security.guards import audit_logger, control_store, rate_limiter  # noqa: E402
from src.security.tenant_context import verify_stored_password  # noqa: E402

client = TestClient(app)


@pytest.fixture(autouse=True)
def reset_security_state():
    """Ensure clean authoritative store & rate limiter between tests."""
    control_store.set_available(True)
    control_store.activate_organisation("CTTC")
    rate_limiter.reset()
    yield
    control_store.set_available(True)
    control_store.activate_organisation("CTTC")
    rate_limiter.reset()


def _login(username: str, password: str, role: str = "user", extra: dict = None):
    payload = {"username": username, "password": password, "role": role}
    if extra:
        payload.update(extra)
    return client.post("/auth/login", json=payload)


# ---------------------------------------------------------------------------
# 1. Policy & Platform Regression Fixes
# ---------------------------------------------------------------------------

def test_platform_policy_module_restored():
    assert validate_platform_policy() is True
    assert classify_ticket_domain("EVPN QinQ BGP mismatch on MX960") == "carrier_routing"
    ok_eng, _ = is_technician_domain_eligible("carrier_routing", "OLT / Network Engineer", [])
    ok_ont, _ = is_technician_domain_eligible("carrier_routing", "ONT Specialist", [])
    assert ok_eng is True
    assert ok_ont is False
    assert DOMAIN_ELIGIBILITY_RULES["carrier_routing"]["fallback_queue"] == "TECH-ENG-01"

    unsafe = "Run 'set interfaces ge-0/0/0 unit 100' and 'commit' on Junos."
    assert "[Engineering & Operations Protocol]" in sanitize_customer_resolution(unsafe, audience="subscriber")
    assert "set interfaces" not in filter_resolution_for_role(
        "1. [Customer Notice]: Engineer dispatched.\n2. [Engineering & Operations Protocol]: set interfaces ge-0/0/0",
        role="user",
    )


# ---------------------------------------------------------------------------
# 2. Unauthenticated API Rejection
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "method,path",
    [
        ("GET", "/auth/me"),
        ("POST", "/auth/logout"),
        ("GET", "/tickets"),
        ("GET", "/tickets/T20261015.0001"),
        ("GET", "/tickets/closed"),
        ("GET", "/tickets/count"),
        ("GET", "/tickets/statistics"),
        ("GET", "/tickets/stats"),
        ("POST", "/tickets"),
        ("POST", "/tickets/T20261015.0001/assign"),
        ("PATCH", "/tickets/T20261015.0001/status"),
        ("PATCH", "/tickets/T20261015.0001"),
        ("POST", "/tickets/T20261015.0001/escalate"),
        ("POST", "/tickets/T20261015.0001/email-customer"),
        ("POST", "/api/tickets/send-reminder"),
        ("GET", "/technicians"),
        ("GET", "/users"),
        ("GET", "/analytics"),
        ("GET", "/analytics/mttr"),
        ("GET", "/ontology/topology"),
        ("GET", "/ontology/full-graph"),
        ("GET", "/admin/users"),
        ("GET", "/admin/admin-users"),
        ("GET", "/admin/technicians"),
        ("GET", "/admin/reports/master-tickets"),
        ("GET", "/admin/reports/wider-mttr"),
        ("GET", "/admin/reports/ont-truck-roll/kpi-summary"),
        ("GET", "/admin/audit-logs"),
        ("GET", "/debug/snowflake-tables"),
        ("GET", "/chatbot/tickets/my"),
        ("GET", "/chatbot/tickets/search?q=fiber"),
        ("GET", "/chatbot/tickets/T20261015.0001"),
        ("POST", "/chatbot/chat"),
        ("GET", "/chatbot/debug"),
    ],
)
def test_unauthenticated_endpoints_rejected(method, path):
    kwargs = {"json": {"message": "hi", "title": "t", "description": "d", "status": "Open"}} if method in ("POST", "PATCH") else {}
    resp = client.request(method, path, **kwargs)
    assert resp.status_code == 401, f"{method} {path} returned {resp.status_code}"


# ---------------------------------------------------------------------------
# 3. Invalid Credentials, Bypass Removal & CTTC Legacy Account Preservation
# ---------------------------------------------------------------------------

def test_generic_password_bypasses_removed():
    bypass_candidates = [
        ("user", "password123", "user"),
        ("user", "TechPass001!", "user"),
        ("user", "UserPass001!", "user"),
        ("user", "admin", "user"),
        ("user", "Autotask@123456", "user"),
        ("admin", "password", "admin"),
        ("admin", "tech123", "admin"),
        ("Ruchir", "password", "technician"),
        ("TECH-TR-01", "password123", "technician"),
        ("AnantL", "password123", "user"),
    ]
    for uname, pwd, role in bypass_candidates:
        r = _login(uname, pwd, role)
        assert r.status_code in (401, 403), f"Bypass succeeded for {uname}/{pwd}!"

    assert verify_stored_password("password123", "$2b$12$invalid") is False
    assert verify_stored_password("TechPass001!", "different_secret") is False


def test_existing_cttc_accounts_preserved_including_64squares_domain():
    # Legacy @64-squares.com accounts remain mapped exclusively to CTTC
    r_sub = _login("AnantL", "Autotask@123456", role="user")
    assert r_sub.status_code == 200
    assert r_sub.json()["user"]["organisation_id"] == "CTTC"
    assert r_sub.json()["user"]["role"] == "user"

    r_tech = _login("tech_anant", "Autotask@123456", role="technician")
    assert r_tech.status_code == 200
    assert r_tech.json()["user"]["organisation_id"] == "CTTC"
    assert r_tech.json()["user"]["role"] == "technician"

    # Disambiguate shared email via role selector without merging accounts blindly
    r_email_tech = _login("anant.lad@64-squares.com", "Autotask@123456", role="technician")
    assert r_email_tech.status_code == 200
    assert r_email_tech.json()["user"]["username"] == "tech_anant"

    # Existing CTTC standard accounts continue working
    assert _login("user", "password", "user").status_code == 200
    assert _login("Ruchir", "password123", "technician").status_code == 200
    assert _login("admin", "admin", "admin").status_code == 200


# ---------------------------------------------------------------------------
# 4. Role Escalation & Organisation Spoofing Prevention
# ---------------------------------------------------------------------------

def test_role_escalation_rejected():
    # Subscriber attempting to log in as admin or technician
    assert _login("user", "password", role="admin").status_code == 403
    assert _login("user", "password", role="technician").status_code == 403

    # Admin without technician role assignment cannot impersonate technician at login
    assert _login("admin", "admin", role="technician").status_code == 403

    user_token = _login("user", "password", role="user").json()["access_token"]
    headers = {"Authorization": f"Bearer {user_token}"}

    # Subscriber blocked from staff/admin endpoints
    assert client.post("/tickets/T20261015.0001/assign", json={"technician_id": "TECH-ENG-01"}, headers=headers).status_code == 403
    assert client.patch("/tickets/T20261015.0001/status", json={"status": "Closed"}, headers=headers).status_code == 403
    assert client.get("/admin/users", headers=headers).status_code == 403
    assert client.get("/technicians", headers=headers).status_code == 403


def test_organisation_spoofing_rejected():
    # Spoofing via organisation_id/org_id/schema keys rejected fail-closed
    r_spoof_login = _login("user", "password", role="user", extra={"organisation_id": "ORG_64SQUARES"})
    assert r_spoof_login.status_code == 403

    # Mismatched login organisation selector rejected fail-closed (no cross-org escalation)
    assert _login("user", "password", role="user", extra={"selected_organisation": "64_SQUARES"}).status_code == 403
    assert _login("AnantL", "Autotask@123456", role="user", extra={"selected_organisation": "64_SQUARES"}).status_code == 403
    assert _login("ops64_admin", "Org64Admin!2026", role="admin", extra={"selected_organisation": "CTTC"}).status_code == 403

    # Public non-sensitive organisation selector endpoint lists active tenants
    org_list_resp = client.get("/auth/organisations")
    assert org_list_resp.status_code == 200
    org_map = {o["organisation_id"]: o["organisation_name"] for o in org_list_resp.json()["organisations"]}
    assert "CTTC" in org_map and "64_SQUARES" in org_map
    assert org_map["64_SQUARES"] == "LKB"

    # Valid LKB local/dev login works with selected_organisation="64_SQUARES"
    sq_login = _login("ops64_admin", "Org64Admin!2026", role="admin", extra={"selected_organisation": "64_SQUARES"})
    assert sq_login.status_code == 200
    assert sq_login.json()["user"]["organisation_id"] == "64_SQUARES"
    assert sq_login.json()["user"]["organisation_name"] == "LKB"
    assert sq_login.json()["user"]["features"]["ont_truck_roll"] is False

    token = _login("admin", "admin", role="admin").json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    # Spoofing via query param, header, or body rejected
    assert client.get("/tickets?org_id=ORG_64SQUARES", headers=headers).status_code == 403
    assert client.get("/tickets", headers={**headers, "X-Org-ID": "ORG_64SQUARES"}).status_code == 403
    assert client.get("/auth/me?schema=ORG_64SQUARES", headers=headers).status_code == 403


# ---------------------------------------------------------------------------
# 5. Session Revocation, Refresh Rotation, Replay Detection & Fail-Closed 503
# ---------------------------------------------------------------------------

def test_refresh_rotation_and_replay_detection():
    login_data = _login("user", "password", role="user").json()
    acc1 = login_data["access_token"]
    ref1 = login_data["refresh_token"]

    # First refresh rotates ref1 -> ref2
    ref_resp = client.post("/auth/refresh", json={"refresh_token": ref1})
    assert ref_resp.status_code == 200
    ref2 = ref_resp.json()["refresh_token"]
    acc2 = ref_resp.json()["access_token"]
    assert ref2 != ref1
    assert client.get("/auth/me", headers={"Authorization": f"Bearer {acc2}"}).status_code == 200

    # Replaying consumed ref1 triggers immediate replay detection & revokes entire family + access tokens!
    replay_resp = client.post("/auth/refresh", json={"refresh_token": ref1})
    assert replay_resp.status_code == 401
    assert client.get("/auth/me", headers={"Authorization": f"Bearer {acc2}"}).status_code == 401
    assert client.get("/auth/me", headers={"Authorization": f"Bearer {acc1}"}).status_code == 401
    assert client.post("/auth/refresh", json={"refresh_token": ref2}).status_code == 401


def test_session_revocation_logout_suspension_and_fail_closed():
    login_data = _login("user", "password", role="user").json()
    headers = {"Authorization": f"Bearer {login_data['access_token']}"}
    assert client.get("/auth/me", headers=headers).status_code == 200

    # Logout revokes immediately
    assert client.post("/auth/logout", headers=headers).status_code == 200
    assert client.get("/auth/me", headers=headers).status_code == 401

    # Account suspension invalidates active session immediately
    tok2 = _login("user1", "password123", role="user").json()["access_token"]
    h2 = {"Authorization": f"Bearer {tok2}"}
    ident_id = control_store.validate_access_token(tok2).identity_id
    control_store.suspend_identity(ident_id)
    assert client.get("/auth/me", headers=h2).status_code == 401
    # Re-enable user1 cleanly for subsequent tests
    control_store.identities[ident_id]["is_active"] = True

    # Organisation suspension invalidates immediately
    tok3 = _login("user", "password", role="user").json()["access_token"]
    control_store.suspend_organisation("CTTC")
    assert client.get("/auth/me", headers={"Authorization": f"Bearer {tok3}"}).status_code == 401
    control_store.activate_organisation("CTTC")

    # Authoritative session store unavailable -> fail closed with 503 (never accept unverified JWT)
    tok4 = _login("user", "password", role="user").json()["access_token"]
    control_store.set_available(False)
    assert client.get("/auth/me", headers={"Authorization": f"Bearer {tok4}"}).status_code == 503


# ---------------------------------------------------------------------------
# 6. Subscriber Ticket Isolation & Cross-Tenant Filtering
# ---------------------------------------------------------------------------

def test_subscriber_ticket_isolation_and_resolution_sanitization():
    user_token = _login("user", "password", role="user").json()["access_token"]
    headers = {"Authorization": f"Bearer {user_token}"}

    sample_tickets = [
        {
            "TICKETNUMBER": "T20261124.0001",
            "TITLE": "Own ticket",
            "STATUS": "Resolved",
            "USEREMAIL": "user@example.com",
            "USERID": "user",
            "ORGANISATION_ID": "CTTC",
            "RESOLUTION": "1. [Customer Notice]: Restart Wi-Fi.\n2. [Engineering & Operations Protocol]: ssh root@pe1 commit",
        },
        {
            "TICKETNUMBER": "T20261124.0002",
            "TITLE": "Victim ticket",
            "STATUS": "Open",
            "USEREMAIL": "victim@example.com",
            "USERID": "victim",
            "ORGANISATION_ID": "CTTC",
            "RESOLUTION": "Secret internal notes",
        },
        {
            "TICKETNUMBER": "T20261124.0003",
            "TITLE": "Other org ticket",
            "STATUS": "Open",
            "USEREMAIL": "user@example.com",
            "USERID": "user",
            "ORGANISATION_ID": "ORG_TEST_ISOLATION",
            "RESOLUTION": "Cross tenant data",
        },
    ]

    with patch("backend.main.get_all_tickets_realtime", return_value=sample_tickets):
        # Spoofed user_email rejected
        assert client.get("/tickets?user_email=victim@example.com", headers=headers).status_code == 403

        # Own ticket list strictly scoped + internal protocol stripped
        res = client.get("/tickets", headers=headers)
        assert res.status_code == 200
        rows = res.json()
        assert len(rows) == 1
        assert rows[0]["TICKETNUMBER"] == "T20261124.0001"
        assert "ssh root@pe1" not in rows[0]["RESOLUTION"]

        # Closed list isolated
        res_closed = client.get("/tickets/closed", headers=headers)
        assert res_closed.status_code == 200
        assert len(res_closed.json()) == 1

        # Cross-user direct lookup -> 403
        with patch("backend.main.snowflake_conn", None):
            assert client.get("/tickets/T20261124.0002", headers=headers).status_code == 403
            # Cross-org direct lookup -> 404
            assert client.get("/tickets/T20261124.0003", headers=headers).status_code == 404


# ---------------------------------------------------------------------------
# 7. Admin Protection, Feature Gating, WebSockets, Webhooks, CORS, Rate Limit & Logs
# ---------------------------------------------------------------------------

def test_admin_credential_endpoint_disabled_and_audit_logs_scoped():
    admin_token = _login("admin", "admin", role="admin").json()["access_token"]
    tech_token = _login("Ruchir", "password123", role="technician").json()["access_token"]

    assert client.get("/admin/technician-credentials", headers={"Authorization": f"Bearer {tech_token}"}).status_code == 403
    assert client.get("/admin/technician-credentials", headers={"Authorization": f"Bearer {admin_token}"}).status_code == 410

    audit_resp = client.get("/admin/audit-logs", headers={"Authorization": f"Bearer {admin_token}"})
    assert audit_resp.status_code == 200
    assert audit_resp.json()["organisation_id"] == "CTTC"


def test_org_feature_gating_blocks_unauthorised_features():
    # Register a test tenant with ont_truck_roll and network_ontology disabled
    control_store.register_organisation(
        organisation_id="ORG_TEST_NO_ONT",
        organisation_name="Test Org",
        data_schema="ORG_TEST_NO_ONT",
        reporting_schema="ORG_TEST_NO_ONT_REPORTING",
        features={"ont_truck_roll": False, "network_ontology": False},
    )
    control_store.register_account(
        organisation_id="ORG_TEST_NO_ONT",
        username="testorg_admin",
        email="admin@testorg.invalid",
        full_name="Test Org Admin",
        role="admin",
        password_or_hash="StrongTestPass!99",
    )
    tok = _login("testorg_admin", "StrongTestPass!99", role="admin").json()["access_token"]
    h = {"Authorization": f"Bearer {tok}"}

    assert client.get("/ontology/topology", headers=h).status_code == 403
    assert client.get("/admin/reports/ont-truck-roll/kpi-summary", headers=h).status_code == 403


def test_websocket_authentication_enforced():
    from starlette.websockets import WebSocketDisconnect

    # Unauthenticated WS rejected before accept
    for ws_path in ("/ws", "/chatbot/ws"):
        with pytest.raises(WebSocketDisconnect) as exc:
            with client.websocket_connect(ws_path):
                pass
        assert exc.value.code == 1008

    # Authenticated WS accepted & scoped to org
    tok = _login("Ruchir", "password123", role="technician").json()["access_token"]
    with client.websocket_connect(f"/chatbot/ws?token={tok}") as ws:
        ws.send_text("hello router check")
        data = ws.receive_json()
        assert data["organisation_id"] == "CTTC"
        assert "response" in data


def test_mandatory_webhook_hmac_verification():
    body = (
        b'{"ticket_id":"AT-100","title":"Link down","description":"ONT optical loss",'
        b'"due_date":"2026-11-30","priority":"High","requester_email":"sub@cttc.net","requester_name":"Customer"}'
    )
    secret = "unit-test-webhook-secret"

    with patch("backend.main.WEBHOOK_SECRET", secret), patch("backend.main.intake_agent", None):
        # Missing signature -> 401
        r1 = client.post("/webhooks/autotask/inbound", content=body, headers={"Content-Type": "application/json"})
        assert r1.status_code == 401

        # Legacy test-signature backdoor -> 401
        r2 = client.post(
            "/webhooks/autotask/inbound",
            content=body,
            headers={"Content-Type": "application/json", "X-Autotask-Signature": "sha256=test-signature"},
        )
        assert r2.status_code == 401

        # Gmail webhook missing signature -> 401
        r3 = client.post("/webhooks/gmail/simple", content=body, headers={"Content-Type": "application/json"})
        assert r3.status_code == 401

        # Valid HMAC signature -> passes signature guard (reaches 503 because intake_agent mocked None)
        sig = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
        r4 = client.post(
            "/webhooks/autotask/inbound",
            content=body,
            headers={"Content-Type": "application/json", "X-Autotask-Signature": f"sha256={sig}"},
        )
        assert r4.status_code == 503


def test_cors_allowlist_and_rate_limiting_and_log_sanitization():
    # CORS: allowed origin passes, evil origin blocked
    ok_cors = client.options("/health", headers={"Origin": "http://localhost:5173", "Access-Control-Request-Method": "GET"})
    assert ok_cors.headers.get("access-control-allow-origin") == "http://localhost:5173"

    bad_cors = client.options("/health", headers={"Origin": "https://attacker.example", "Access-Control-Request-Method": "GET"})
    assert "access-control-allow-origin" not in bad_cors.headers

    # Log filter scrubs JWTs, passwords, and private keys
    sample_log = "Authorization: Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.abcdef123456.sig1234567890 password=MySecret123!"
    cleaned = SanitizingLogFilter.sanitize_text(sample_log)
    assert "eyJhbGci" not in cleaned
    assert "MySecret123!" not in cleaned
    assert "[REDACTED_JWT]" in cleaned
    assert "[REDACTED]" in cleaned

    # Login rate limit enforced cleanly
    with patch("backend.main.RATE_LIMIT_LOGIN_PER_MIN", 3):
        for _ in range(3):
            client.post("/auth/login", json={"username": "rate_probe", "password": "bad", "role": "user"})
        r_limited = client.post("/auth/login", json={"username": "rate_probe", "password": "bad", "role": "user"})
        assert r_limited.status_code == 429
