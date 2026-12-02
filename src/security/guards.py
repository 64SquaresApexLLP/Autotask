"""
Shared FastAPI Security Dependencies, TenantContext Resolution, and Fail-Closed Guards.

Used by both backend/main.py and backend/chatbot/simple_router.py so authentication,
authoritative session revocation, organisation isolation, role-based access control,
rate limiting, and anti-spoofing checks share one source of truth.
"""

import hashlib
import hmac
import logging
import os
from typing import Any, Callable, Dict, Iterable, Optional

from fastapi import Depends, HTTPException, Request, WebSocket, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from src.config.platform_policy import filter_resolution_for_role
from src.security.audit import SecurityAuditLogger, install_log_sanitization
from src.security.rate_limiter import SlidingWindowRateLimiter
from src.security.tenant_context import (
    AuthenticationError,
    AuthorizationError,
    ControlSessionStore,
    SessionStoreUnavailableError,
    TenantContext,
)

install_log_sanitization()
logger = logging.getLogger("autotask.security.guards")

audit_logger = SecurityAuditLogger()
control_store = ControlSessionStore(audit_logger=audit_logger)
rate_limiter = SlidingWindowRateLimiter()
bearer_scheme = HTTPBearer(auto_error=False)

_ORG_SPOOF_KEYS = ("organisation_id", "organization_id", "org_id", "tenant_id", "schema", "schema_name")
_ORG_SPOOF_HEADERS = ("x-org-id", "x-organisation-id", "x-organization-id", "x-tenant-id", "x-schema-name")


def get_client_ip(request: Optional[Request]) -> str:
    if not request:
        return "unknown"
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def check_rate_limit(bucket: str, key_suffix: str, max_requests: int, window_seconds: int = 60) -> None:
    allowed, retry_after = rate_limiter.check(f"{bucket}:{key_suffix}", max_requests, window_seconds)
    if not allowed:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Rate limit exceeded. Please retry later.",
            headers={"Retry-After": str(retry_after)},
        )


def reject_org_spoofing(
    request: Request,
    expected_org_id: Optional[str] = None,
    body_payload: Optional[Dict[str, Any]] = None,
    ctx: Optional[TenantContext] = None,
) -> None:
    """
    Reject any client attempt to select, inject, or override organisation/schema via
    query parameters, custom headers, or JSON request bodies.
    """
    spoof_detected: Optional[str] = None

    for key in _ORG_SPOOF_KEYS:
        val = request.query_params.get(key)
        if val is not None and str(val).strip():
            if expected_org_id is None or str(val).strip().upper() != expected_org_id.upper():
                spoof_detected = f"query:{key}"
                break

    if not spoof_detected:
        for hdr in _ORG_SPOOF_HEADERS:
            val = request.headers.get(hdr)
            if val is not None and str(val).strip():
                if expected_org_id is None or str(val).strip().upper() != expected_org_id.upper():
                    spoof_detected = f"header:{hdr}"
                    break

    if not spoof_detected and isinstance(body_payload, dict):
        for key in _ORG_SPOOF_KEYS:
            val = body_payload.get(key)
            if val is not None and str(val).strip():
                if expected_org_id is None or str(val).strip().upper() != expected_org_id.upper():
                    spoof_detected = f"body:{key}"
                    break

    if spoof_detected:
        audit_logger.record(
            action="ORG_SPOOF_ATTEMPT",
            outcome="REJECTED",
            organisation_id=ctx.organisation_id if ctx else expected_org_id,
            identity_id=ctx.identity_id if ctx else None,
            role=ctx.role if ctx else None,
            target=str(request.url.path),
            ip_address=get_client_ip(request),
            metadata={"vector": spoof_detected},
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Client-supplied organisation or schema override is not permitted",
        )


async def get_tenant_context(
    request: Request,
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(bearer_scheme),
) -> TenantContext:
    """
    Mandatory FastAPI dependency for protected endpoints.

    Validates Bearer JWT, checks authoritative CONTROL session state (fail-closed 503),
    enforces API rate limit, and rejects client organisation spoofing.
    """
    if not credentials or not credentials.credentials:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication credentials were not provided",
            headers={"WWW-Authenticate": "Bearer"},
        )

    try:
        ctx = control_store.validate_access_token(credentials.credentials)
    except SessionStoreUnavailableError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc
    except AuthorizationError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=str(exc),
        ) from exc
    except AuthenticationError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=str(exc),
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc

    reject_org_spoofing(request, expected_org_id=ctx.organisation_id, ctx=ctx)

    api_limit = int(os.getenv("RATE_LIMIT_API_PER_MIN", "300"))
    check_rate_limit("api", f"{ctx.organisation_id}:{ctx.identity_id}", max_requests=api_limit, window_seconds=60)
    return ctx


def require_roles(*allowed_roles: str) -> Callable:
    """Create a FastAPI dependency enforcing server-side role permissions."""
    normalized = {r.strip().lower() for r in allowed_roles}

    async def _role_guard(ctx: TenantContext = Depends(get_tenant_context)) -> TenantContext:
        if ctx.role.lower() not in normalized:
            audit_logger.record(
                action="RBAC_DENIED",
                outcome="DENIED",
                organisation_id=ctx.organisation_id,
                identity_id=ctx.identity_id,
                role=ctx.role,
                metadata={"required_roles": sorted(normalized)},
            )
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Access requires one of roles: {', '.join(sorted(normalized))}",
            )
        return ctx

    return _role_guard


require_admin = require_roles("admin")
require_staff = require_roles("admin", "technician")


def require_org_feature(feature_key: str) -> Callable:
    """Create a FastAPI dependency enforcing organisation feature configuration server-side."""

    async def _feature_guard(ctx: TenantContext = Depends(get_tenant_context)) -> TenantContext:
        if not ctx.features.get(feature_key, False):
            audit_logger.record(
                action="ORG_FEATURE_DENIED",
                outcome="DENIED",
                organisation_id=ctx.organisation_id,
                identity_id=ctx.identity_id,
                role=ctx.role,
                target=feature_key,
            )
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Feature '{feature_key}' is not enabled for your organisation",
            )
        return ctx

    return _feature_guard


async def authenticate_websocket(websocket: WebSocket) -> Optional[TenantContext]:
    """
    Authenticate WebSocket connection prior to accept().

    Checks Authorization header, Sec-WebSocket-Protocol (`bearer,<token>`), or `token` query param.
    Closes connection with 1008 Policy Violation if missing/invalid/revoked, or 1013 if store unavailable.
    """
    raw_token: Optional[str] = None
    auth_hdr = websocket.headers.get("authorization")
    if auth_hdr and auth_hdr.lower().startswith("bearer "):
        raw_token = auth_hdr.split(" ", 1)[1].strip()
    elif websocket.query_params.get("token"):
        raw_token = websocket.query_params.get("token", "").strip()
    else:
        proto = websocket.headers.get("sec-websocket-protocol", "")
        parts = [p.strip() for p in proto.split(",") if p.strip()]
        if len(parts) >= 2 and parts[0].lower() == "bearer":
            raw_token = parts[1]

    if not raw_token:
        await websocket.close(code=1008, reason="Authentication required")
        return None

    try:
        ctx = control_store.validate_access_token(raw_token)
    except SessionStoreUnavailableError:
        await websocket.close(code=1013, reason="Session validation unavailable")
        return None
    except (AuthenticationError, AuthorizationError) as exc:
        await websocket.close(code=1008, reason=str(exc)[:100])
        return None

    for key in _ORG_SPOOF_KEYS:
        val = websocket.query_params.get(key)
        if val and val.strip().upper() != ctx.organisation_id:
            await websocket.close(code=1008, reason="Organisation override rejected")
            return None

    return ctx


def ticket_belongs_to_user(ticket: Dict[str, Any], ctx: TenantContext) -> bool:
    """Verify whether a ticket record belongs to the authenticated subscriber."""
    u_email = (ctx.email or "").strip().lower()
    u_name = (ctx.username or "").strip().lower()
    u_entity = (ctx.role_entity_id or "").strip().lower()
    t_email = str(ticket.get("USEREMAIL") or ticket.get("user_email") or "").strip().lower()
    t_uid = str(ticket.get("USERID") or ticket.get("USER_ID") or ticket.get("user_id") or "").strip().lower()

    if u_email and t_email and hmac.compare_digest(u_email, t_email):
        return True
    if u_name and t_uid and hmac.compare_digest(u_name, t_uid):
        return True
    if u_entity and t_uid and hmac.compare_digest(u_entity, t_uid):
        return True
    if u_name and t_email and hmac.compare_digest(u_name, t_email):
        return True
    return False


def ticket_belongs_to_org(ticket: Dict[str, Any], ctx: TenantContext) -> bool:
    """
    Verify record organisation tag matches TenantContext.

    Legacy migrated CTTC rows without an explicit ORGANISATION_ID tag are scoped
    to CTTC until Phase 3 schema migration completes; non-CTTC tenants never read untagged rows.
    """
    rec_org = str(ticket.get("ORGANISATION_ID") or ticket.get("organisation_id") or "").strip().upper()
    if not rec_org:
        return ctx.organisation_id == "CTTC"
    return rec_org == ctx.organisation_id


def _extract_lkb_developer_responses(resolution_text: Optional[str]) -> str:
    """Return ONLY explicit [Developer Response] lines for LKB clients; hide all AI-generated solutions."""
    raw = str(resolution_text or "").strip()
    if not raw:
        return ""
    lines = [line.strip() for line in raw.splitlines() if "[Developer Response]" in line]
    if not lines:
        return ""
    cleaned = [line.replace("[Developer Response]", "").strip() for line in lines]
    return "\n".join(cleaned)


def sanitize_ticket_for_context(ticket: Dict[str, Any], ctx: TenantContext) -> Dict[str, Any]:
    """Filter resolution notes for client/subscriber roles before returning API responses.
    - LKB (64_SQUARES) clients: AI-generated solutions are internal-only; expose ONLY explicit developer responses.
    - CTTC subscribers: preserve existing two-tier subscriber-safe filtering unchanged.
    """
    copy_t = dict(ticket)
    if ctx.role.lower() == "user":
        if ctx.organisation_id == "64_SQUARES":
            if "RESOLUTION" in copy_t:
                copy_t["RESOLUTION"] = _extract_lkb_developer_responses(copy_t.get("RESOLUTION"))
            if "resolution" in copy_t:
                copy_t["resolution"] = _extract_lkb_developer_responses(copy_t.get("resolution"))
        else:
            if "RESOLUTION" in copy_t and copy_t["RESOLUTION"]:
                copy_t["RESOLUTION"] = filter_resolution_for_role(copy_t["RESOLUTION"], role="user")
            if "resolution" in copy_t and copy_t["resolution"]:
                copy_t["resolution"] = filter_resolution_for_role(copy_t["resolution"], role="user")
    return copy_t


def verify_hmac_signature(payload: bytes, signature: Optional[str], secret: str) -> bool:
    """Verify mandatory HMAC-SHA256 webhook signature (zero test-signature bypasses)."""
    if not payload or not signature or not secret:
        return False
    sig = signature.strip()
    if sig.lower().startswith("sha256="):
        sig = sig[7:].strip()
    expected = hmac.new(secret.encode("utf-8"), payload, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected.lower(), sig.lower())
