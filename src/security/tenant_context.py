"""
Central TenantContext, Multi-Role Identity Directory, and Fail-Closed Session Store.

Implements the V3 CONTROL architecture:
  - ORGANISATIONS
  - USER_IDENTITIES
  - USER_IDENTITY_ALIASES
  - USER_ORGANISATION_MEMBERSHIPS
  - USER_ROLE_ASSIGNMENTS
  - AUTH_REFRESH_FAMILIES

Preserves all existing CTTC accounts (including @64-squares.com accounts) strictly
within CTTC, rejects frontend-supplied org/role overrides, enforces bcrypt/constant-time
credential checks without generic bypasses, supports refresh-token rotation + replay
detection, and fails closed (HTTP 503) when authoritative validation is unavailable.
"""

import csv
import hmac
import logging
import os
import re
import secrets
import threading
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple

import bcrypt
from jose import JWTError, jwt

from src.security.audit import SecurityAuditLogger

logger = logging.getLogger("autotask.security.tenant_context")

VALID_ROLES = {"admin", "technician", "user"}
_INSECURE_SECRET_MARKERS = {
    "",
    "your-secret-key-change-in-production",
    "changeme",
    "secret",
}
_SCHEMA_RE = re.compile(r"^[A-Z][A-Z0-9_]{1,63}$")


class SessionStoreUnavailableError(RuntimeError):
    """Raised when authoritative CONTROL session validation is unavailable (HTTP 503)."""


class AuthenticationError(ValueError):
    """Raised when credentials or tokens are invalid/expired/revoked (HTTP 401)."""


class AuthorizationError(PermissionError):
    """Raised when identity lacks permission, role, org access, or feature (HTTP 403)."""


@dataclass(frozen=True)
class TenantContext:
    """Server-resolved immutable security & tenant boundary context."""

    organisation_id: str
    organisation_name: str
    schema: str
    reporting_schema: str
    identity_id: str
    role: str
    role_entity_id: str
    permissions_scope: str = ""
    features: Dict[str, bool] = field(default_factory=dict)
    token_version: int = 1
    jti: str = ""
    family_id: str = ""
    username: str = ""
    email: str = ""
    full_name: str = ""
    phone_number: str = ""
    technician_role: str = ""


def resolve_jwt_secret() -> str:
    """
    Resolve JWT signing secret securely.

    In production, fails startup if JWT_SECRET_KEY is missing or uses known insecure defaults.
    In non-production environments, generates a strong ephemeral secret if unset.
    """
    env = os.getenv("ENVIRONMENT", os.getenv("APP_ENV", "development")).strip().lower()
    raw = os.getenv("JWT_SECRET_KEY", "").strip()
    if raw and raw.lower() not in _INSECURE_SECRET_MARKERS:
        if env == "production" and len(raw) < 32:
            raise RuntimeError("JWT_SECRET_KEY must be at least 32 characters in production")
        return raw

    if env == "production":
        raise RuntimeError(
            "Startup aborted: JWT_SECRET_KEY is missing or uses an insecure default in production."
        )

    # Generate process-stable ephemeral key for dev/test when none is configured
    ephemeral = secrets.token_urlsafe(48)
    os.environ["JWT_SECRET_KEY"] = ephemeral
    logger.warning("JWT_SECRET_KEY not configured; generated ephemeral runtime signing key for non-production mode.")
    return ephemeral


def hash_password(plain_password: str) -> str:
    """Hash a plaintext password using bcrypt."""
    if not plain_password:
        raise ValueError("Password cannot be empty")
    salt = bcrypt.gensalt(rounds=12)
    return bcrypt.hashpw(plain_password.encode("utf-8"), salt).decode("utf-8")


def verify_stored_password(input_password: str, stored_hash_or_pwd: str) -> bool:
    """
    Verify input password against stored bcrypt hash or exact legacy plaintext credential.

    Security rule: Zero generic/wildcard fallback passwords are accepted.
    """
    if not input_password or not stored_hash_or_pwd:
        return False
    inp = input_password.strip()
    stored = stored_hash_or_pwd.strip()
    if not inp or not stored:
        return False

    if stored.startswith(("$2b$", "$2a$", "$2y$")):
        try:
            return bcrypt.checkpw(inp.encode("utf-8"), stored.encode("utf-8"))
        except Exception:
            return False

    return hmac.compare_digest(inp.encode("utf-8"), stored.encode("utf-8"))


class ControlSessionStore:
    """
    Authoritative CONTROL identity, organisation, role, and session state manager.

    Maintains V3 CONTROL entities cleanly and supports live Snowflake directory
    lookups when Snowflake is connected, while never failing open when unavailable.
    """

    def __init__(
        self,
        *,
        audit_logger: Optional[SecurityAuditLogger] = None,
        access_ttl_minutes: int = 60,
        refresh_ttl_days: int = 7,
        algorithm: str = "HS256",
        project_root: Optional[str] = None,
    ):
        self._lock = threading.RLock()
        self.audit = audit_logger or SecurityAuditLogger()
        self.algorithm = algorithm
        self.access_ttl_minutes = access_ttl_minutes
        self.refresh_ttl_days = refresh_ttl_days
        self._secret_key = resolve_jwt_secret()
        self._available = True
        self._db_authenticator: Optional[Callable[[str, str, str], Optional[Dict[str, Any]]]] = None
        self._project_root = project_root or os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

        # V3 CONTROL structures
        self.organisations: Dict[str, Dict[str, Any]] = {}
        self.org_configs: Dict[str, Dict[str, Any]] = {}
        self.identities: Dict[str, Dict[str, Any]] = {}
        # Mapping (normalised_alias, role_or_any) -> List[identity_id]
        self.aliases: List[Dict[str, Any]] = []
        self.memberships: Dict[Tuple[str, str], Dict[str, Any]] = {}
        self.role_assignments: Dict[Tuple[str, str, str], Dict[str, Any]] = {}
        self.refresh_families: Dict[str, Dict[str, Any]] = {}
        self.used_refresh_jtis: Dict[str, str] = {}

        self._seed_cttc_baseline()

    def set_secret_key(self, secret: str) -> None:
        self._secret_key = secret

    def set_available(self, available: bool) -> None:
        """Toggle authoritative store availability (used for fail-closed DB outage verification)."""
        with self._lock:
            self._available = bool(available)

    def is_available(self) -> bool:
        with self._lock:
            return self._available

    def _require_available(self) -> None:
        if not self.is_available():
            raise SessionStoreUnavailableError("Authoritative CONTROL session store is unavailable")

    def set_db_authenticator(self, fn: Optional[Callable[[str, str, str], Optional[Dict[str, Any]]]]) -> None:
        """Optional hook to verify credentials against Snowflake tenant tables."""
        self._db_authenticator = fn

    def register_organisation(
        self,
        *,
        organisation_id: str,
        organisation_name: str,
        data_schema: str,
        reporting_schema: str,
        status: str = "ACTIVE",
        features: Optional[Dict[str, bool]] = None,
        webhook_secret: Optional[str] = None,
        timezone_name: str = "UTC",
    ) -> None:
        org_id = organisation_id.strip().upper()
        schema_clean = data_schema.strip().upper()
        rep_clean = reporting_schema.strip().upper()
        if not _SCHEMA_RE.match(schema_clean) or not _SCHEMA_RE.match(rep_clean):
            raise ValueError("Invalid Snowflake schema identifier")

        with self._lock:
            self.organisations[org_id] = {
                "organisation_id": org_id,
                "organisation_name": organisation_name,
                "schema": schema_clean,
                "reporting_schema": rep_clean,
                "status": status.upper(),
            }
            self.org_configs[org_id] = {
                "organisation_id": org_id,
                "features": dict(features or {"ont_truck_roll": False, "network_ontology": False}),
                "webhook_secret": webhook_secret or os.getenv("WEBHOOK_SECRET", ""),
                "timezone": timezone_name,
            }

    def register_account(
        self,
        *,
        identity_id: Optional[str] = None,
        organisation_id: str,
        username: str,
        email: str,
        full_name: str,
        role: str,
        password_or_hash: str,
        role_entity_id: Optional[str] = None,
        phone_number: str = "",
        technician_role: str = "",
        permissions_scope: str = "",
        extra_aliases: Optional[List[Tuple[str, str]]] = None,
        allow_shared_email_across_roles: bool = False,
        is_active: bool = True,
    ) -> str:
        """
        Register an identity, aliases, organisation membership, and role assignment.

        Enforces unique login aliases on new accounts unless explicitly migrating
        legacy CTTC multi-account entries separated by role.
        """
        org_id = organisation_id.strip().upper()
        role_l = role.strip().lower()
        if role_l not in VALID_ROLES:
            raise ValueError(f"Unsupported role '{role}'")
        if org_id not in self.organisations:
            raise ValueError(f"Unknown organisation '{org_id}'")

        uname_norm = (username or "").strip().lower()
        email_norm = (email or "").strip().lower()
        entity_id = (role_entity_id or username).strip()

        with self._lock:
            if not allow_shared_email_across_roles:
                for al in self.aliases:
                    if not al["is_active"]:
                        continue
                    if uname_norm and al["normalised_alias"] == uname_norm and al["identity_id"] != identity_id:
                        raise ValueError(f"Duplicate login alias '{uname_norm}'")
                    if email_norm and al["normalised_alias"] == email_norm and al["identity_id"] != identity_id:
                        raise ValueError(f"Duplicate email alias '{email_norm}'")

            iid = identity_id or f"id-{uuid.uuid4()}"
            if iid not in self.identities:
                self.identities[iid] = {
                    "identity_id": iid,
                    "primary_login": username.strip(),
                    "primary_email": email.strip(),
                    "display_name": full_name or username,
                    "is_active": is_active,
                    "token_version": 1,
                }

            self.memberships[(iid, org_id)] = {
                "identity_id": iid,
                "organisation_id": org_id,
                "membership_status": "ACTIVE" if is_active else "SUSPENDED",
            }

            stored_hash = (
                password_or_hash
                if password_or_hash.startswith(("$2b$", "$2a$", "$2y$"))
                else hash_password(password_or_hash)
            )
            self.role_assignments[(iid, org_id, role_l)] = {
                "identity_id": iid,
                "organisation_id": org_id,
                "role": role_l,
                "role_entity_id": entity_id,
                "permissions_scope": permissions_scope,
                "is_active": is_active,
                "password_hash": stored_hash,
                "username": username.strip(),
                "email": email.strip(),
                "full_name": full_name or username,
                "phone_number": phone_number or "",
                "technician_role": technician_role or ("Technician" if role_l == "technician" else ""),
            }

            def _add_alias(alias_type: str, val: str, is_primary: bool = False):
                norm = (val or "").strip().lower()
                if not norm:
                    return
                for existing in self.aliases:
                    if existing["identity_id"] == iid and existing["normalised_alias"] == norm and existing["alias_type"] == alias_type:
                        return
                self.aliases.append({
                    "alias_id": str(uuid.uuid4()),
                    "identity_id": iid,
                    "organisation_id": org_id,
                    "alias_type": alias_type,
                    "normalised_alias": norm,
                    "is_primary": is_primary,
                    "is_active": is_active,
                })

            _add_alias("USERNAME", username, is_primary=True)
            _add_alias("EMAIL", email, is_primary=False)
            if entity_id and entity_id.lower() != uname_norm:
                _add_alias("LEGACY_ID", entity_id, is_primary=False)
            for a_type, a_val in (extra_aliases or []):
                _add_alias(a_type, a_val, is_primary=False)

            return iid

    def _seed_cttc_baseline(self) -> None:
        """
        Populate CTTC organisation and existing CTTC accounts/CSVs without generic bypasses.

        All existing accounts—including @64-squares.com legacy entries—remain mapped
        exclusively to CTTC.
        """
        self.register_organisation(
            organisation_id="CTTC",
            organisation_name="CTTC",
            data_schema="CTTC",
            reporting_schema="CTTC_REPORTING",
            status="ACTIVE",
            features={"ont_truck_roll": True, "network_ontology": True},
            webhook_secret=os.getenv("WEBHOOK_SECRET", ""),
            timezone_name="America/Chicago",
        )

        # Preserve baseline demo/operational CTTC accounts with exact individual credentials (hashed)
        legacy_cttc = [
            ("id-cttc-admin", "admin", "admin@example.com", "Admin User", "admin", "admin", "adm-000", "", "", "ALL_SYSTEMS", False),
            ("id-cttc-user", "user", "user@example.com", "Demo User", "user", "password", "user", "", "", "", False),
            ("id-cttc-user1", "user1", "user1@example.com", "Demo User 1", "user", "password123", "user1", "", "", "", False),
            # Preserve AnantL (user) and tech_anant (technician) as separate CTTC identities without blind merging
            ("id-cttc-anant-user", "AnantL", "anant.lad@64-squares.com", "Anant Lad", "user", "Autotask@123456", "AnantL", "+1-555-0103", "", "", True),
            ("id-cttc-anant-tech", "tech_anant", "anant.lad@64-squares.com", "Anant Lad (Technician)", "technician", "Autotask@123456", "tech-004", "+1-555-0450", "Senior Technician", "", True),
            ("id-cttc-venkat", "venkatehp12", "venkatehp12@gmail.com", "Venkatesh P", "user", "xuzzbgdwqwzrklrj", "venkatehp12@gmail.com", "+1-555-0104", "", "", True),
            ("id-cttc-tech", "tech", "tech@example.com", "Demo Technician", "technician", "password", "tech", "", "L1 Support", "", False),
            ("id-cttc-tech1", "tech1", "tech1@example.com", "Alex Smith", "technician", "password123", "tech1", "", "L2 Support", "", False),
            ("id-cttc-technician", "technician", "technician@example.com", "Support Technician", "technician", "password", "technician", "", "Senior Technician", "", False),
        ]
        for iid, uname, email, fname, role, pwd, eid, phone, tech_role, scope, shared in legacy_cttc:
            self.register_account(
                identity_id=iid,
                organisation_id="CTTC",
                username=uname,
                email=email,
                full_name=fname,
                role=role,
                password_or_hash=pwd,
                role_entity_id=eid,
                phone_number=phone,
                technician_role=tech_role,
                permissions_scope=scope,
                allow_shared_email_across_roles=shared,
            )

        # Load CTTC technician CSV
        tech_csv = os.path.join(self._project_root, "data", "CTTC_MOCK_TECHNICIAN_DATA.csv")
        if os.path.exists(tech_csv):
            try:
                with open(tech_csv, "r", encoding="utf-8") as f:
                    for row in csv.DictReader(f):
                        t_id = (row.get("TECHNICIAN_ID") or "").strip()
                        t_email = (row.get("EMAIL") or "").strip()
                        t_pass = (row.get("PASSWORD_HASH") or row.get("TECHNICIAN_PASSWORD") or row.get("PASSWORD") or "").strip()
                        t_name = (row.get("NAME") or "").strip()
                        t_role = (row.get("ROLE") or "Technician").strip()
                        if t_id and t_pass:
                            self.register_account(
                                identity_id=f"id-cttc-tech-{t_id.lower()}",
                                organisation_id="CTTC",
                                username=t_id,
                                email=t_email,
                                full_name=t_name,
                                role="technician",
                                password_or_hash=t_pass,
                                role_entity_id=t_id,
                                phone_number=(row.get("PHONE") or "").strip(),
                                technician_role=t_role,
                                allow_shared_email_across_roles=True,
                            )
            except Exception as ex:
                logger.warning("Failed reading CTTC technician CSV during baseline seed: %s", ex)

        # Load CTTC admin CSV (preserving existing ADMIN_USERS.csv entries inside CTTC)
        admin_csv = os.path.join(self._project_root, "snowflake_ontology_data", "ADMIN_USERS.csv")
        if os.path.exists(admin_csv):
            try:
                with open(admin_csv, "r", encoding="utf-8") as f:
                    for row in csv.DictReader(f):
                        a_id = (row.get("ADMIN_ID") or "").strip()
                        a_uname = (row.get("USERNAME") or "").strip()
                        a_email = (row.get("EMAIL") or "").strip()
                        a_name = (row.get("FULL_NAME") or a_uname).strip()
                        a_perms = (row.get("PERMISSIONS_SCOPE") or "").strip()
                        a_status = (row.get("STATUS") or "ACTIVE").strip().upper()
                        a_pass = (row.get("PASSWORD_HASH") or row.get("PASSWORD") or ("admin" if a_uname == "admin" else "")).strip()
                        if a_uname and a_pass:
                            target_iid = "id-cttc-admin" if a_uname.lower() == "admin" else f"id-cttc-adm-{a_uname.lower()}"
                            self.register_account(
                                identity_id=target_iid,
                                organisation_id="CTTC",
                                username=a_uname,
                                email=a_email,
                                full_name=a_name,
                                role="admin",
                                password_or_hash=a_pass,
                                role_entity_id=a_id or a_uname,
                                permissions_scope=a_perms,
                                is_active=(a_status == "ACTIVE"),
                                allow_shared_email_across_roles=True,
                            )
            except Exception as ex:
                logger.warning("Failed reading CTTC admin CSV during baseline seed: %s", ex)

        # Register LKB isolated tenant schema (ORG_64SQUARES) and features
        self.register_organisation(
            organisation_id="64_SQUARES",
            organisation_name="LKB",
            data_schema="ORG_64SQUARES",
            reporting_schema="ORG_64SQUARES_REPORTING",
            status="ACTIVE",
            features={
                "core_ticketing": True,
                "chatbot": True,
                "analytics": True,
                "ont_truck_roll": False,
                "network_ontology": False,
                "company_kb_4130": False,
            },
            webhook_secret=os.getenv("ORG64_WEBHOOK_SECRET", os.getenv("WEBHOOK_SECRET", "")),
            timezone_name="Asia/Kolkata",
        )

        # Seed local/dev LKB accounts only outside production (unless ORG64_DEV_BOOTSTRAP=true)
        env_mode = os.getenv("ENVIRONMENT", os.getenv("APP_ENV", "development")).strip().lower()
        if env_mode != "production" or os.getenv("ORG64_DEV_BOOTSTRAP", "").strip().lower() == "true":
            dev_64squares = [
                (
                    str(uuid.uuid5(uuid.NAMESPACE_DNS, "64squares:admin:ops_admin")),
                    "ops64_admin",
                    "ops-admin@64squares-tenant.example",
                    "LKB Platform Admin",
                    "admin",
                    os.getenv("ORG64_ADMIN_INIT_PASSWORD") or "Org64Admin!2026",
                    "ADM-64-001",
                    "+91-000-000-0001",
                    "",
                    "ALL_ORG_SYSTEMS",
                ),
                (
                    str(uuid.uuid5(uuid.NAMESPACE_DNS, "64squares:tech:engineer1")),
                    "tech64_priya",
                    "priya.ops@64squares-tenant.example",
                    "Priya Nair (LKB Developer)",
                    "technician",
                    os.getenv("ORG64_TECH_INIT_PASSWORD") or "Org64Tech!2026",
                    "TECH-64-01",
                    "+91-000-000-0002",
                    "Matterhorn & Ontologics Developer",
                    "",
                ),
                (
                    str(uuid.uuid5(uuid.NAMESPACE_DNS, "64squares:user:subscriber1")),
                    "user64_arjun",
                    "arjun.user@64squares-tenant.example",
                    "Arjun Mehta",
                    "user",
                    os.getenv("ORG64_USER_INIT_PASSWORD") or "Org64User!2026",
                    "USR-64-001",
                    "+91-000-000-0003",
                    "",
                    "",
                ),
            ]
            for iid, uname, email, fname, role, pwd, eid, phone, tech_role, scope in dev_64squares:
                self.register_account(
                    identity_id=iid,
                    organisation_id="64_SQUARES",
                    username=uname,
                    email=email,
                    full_name=fname,
                    role=role,
                    password_or_hash=pwd,
                    role_entity_id=eid,
                    phone_number=phone,
                    technician_role=tech_role,
                    permissions_scope=scope,
                    allow_shared_email_across_roles=False,
                )

    def _resolve_candidates(self, login_input: str, requested_role: str) -> List[Tuple[Dict[str, Any], Dict[str, Any]]]:
        norm = (login_input or "").strip().lower()
        role_l = (requested_role or "user").strip().lower()
        if not norm:
            return []

        matched_iids: List[str] = []
        for al in self.aliases:
            if al["is_active"] and al["normalised_alias"] == norm:
                if al["identity_id"] not in matched_iids:
                    matched_iids.append(al["identity_id"])

        results: List[Tuple[Dict[str, Any], Dict[str, Any]]] = []
        for iid in matched_iids:
            ident = self.identities.get(iid)
            if not ident:
                continue
            for (r_iid, r_org, r_role), assign in self.role_assignments.items():
                if r_iid == iid and r_role == role_l:
                    results.append((ident, assign))
        return results

    def authenticate(
        self,
        *,
        username: str,
        password: str,
        requested_role: str,
        ip_address: Optional[str] = None,
        selected_organisation: Optional[str] = None,
    ) -> TenantContext:
        """
        Authenticate user credentials strictly against CONTROL + authorised role records.

        Rejects requested_role mismatches, suspended accounts/orgs, generic bypasses,
        and untrusted overrides.
        """
        self._require_available()
        u_clean = (username or "").strip()
        p_clean = (password or "").strip()
        role_l = (requested_role or "user").strip().lower()
        if role_l == "developer":
            role_l = "technician"

        if not u_clean or not p_clean:
            raise AuthenticationError("Incorrect username or password")
        if role_l not in VALID_ROLES:
            raise AuthorizationError(f"Invalid role '{requested_role}'")

        db_fallback_reason: Optional[str] = None
        fallback_matched_assign: Optional[Dict[str, Any]] = None
        other_role_matched = False

        with self._lock:
            # First check if username resolves to any identity at all (for clearer role-denial vs unknown-user distinction)
            norm = u_clean.lower()
            any_alias_iids = {
                al["identity_id"]
                for al in self.aliases
                if al["is_active"] and al["normalised_alias"] == norm
            }

            candidates = self._resolve_candidates(u_clean, role_l)
            if len(candidates) > 1 and selected_organisation:
                sel_clean = selected_organisation.strip().upper()
                narrowed = [c for c in candidates if c[1]["organisation_id"] == sel_clean]
                if len(narrowed) >= 1:
                    candidates = narrowed

            if len(candidates) > 1:
                self.audit.record(
                    action="AUTH_LOGIN",
                    outcome="REJECTED",
                    target=u_clean,
                    role=role_l,
                    ip_address=ip_address,
                    metadata={"reason": "ambiguous_identity_collision"},
                )
                raise AuthenticationError("Ambiguous account identifier; sign in with unique username")

            if len(candidates) == 1:
                ident, assign = candidates[0]
                org_id = assign["organisation_id"]
                org = self.organisations.get(org_id)
                membership = self.memberships.get((ident["identity_id"], org_id))

                if not ident["is_active"] or not assign["is_active"]:
                    self.audit.record(
                        action="AUTH_LOGIN",
                        outcome="DENIED",
                        organisation_id=org_id,
                        identity_id=ident["identity_id"],
                        role=role_l,
                        ip_address=ip_address,
                        metadata={"reason": "account_disabled"},
                    )
                    raise AuthenticationError("Account is disabled or suspended")

                if not org or org["status"] != "ACTIVE" or not membership or membership["membership_status"] != "ACTIVE":
                    self.audit.record(
                        action="AUTH_LOGIN",
                        outcome="DENIED",
                        organisation_id=org_id,
                        identity_id=ident["identity_id"],
                        role=role_l,
                        ip_address=ip_address,
                        metadata={"reason": "organisation_or_membership_inactive"},
                    )
                    raise AuthenticationError("Organisation membership is suspended")

                if verify_stored_password(p_clean, assign["password_hash"]):
                    cfg = self.org_configs.get(org_id, {})
                    ctx = TenantContext(
                        organisation_id=org_id,
                        organisation_name=org["organisation_name"],
                        schema=org["schema"],
                        reporting_schema=org["reporting_schema"],
                        identity_id=ident["identity_id"],
                        role=role_l,
                        role_entity_id=assign["role_entity_id"],
                        permissions_scope=assign.get("permissions_scope", ""),
                        features=dict(cfg.get("features", {})),
                        token_version=ident["token_version"],
                        username=assign["username"],
                        email=assign["email"],
                        full_name=assign["full_name"],
                        phone_number=assign.get("phone_number", ""),
                        technician_role=assign.get("technician_role", ""),
                    )
                    self.audit.record(
                        action="AUTH_LOGIN",
                        outcome="SUCCESS",
                        organisation_id=org_id,
                        identity_id=ident["identity_id"],
                        role=role_l,
                        ip_address=ip_address,
                    )
                    return ctx

                # In-memory seed/cache password did not match; allow authoritative Snowflake DB check before failing
                db_fallback_reason = "password_mismatch"
                fallback_matched_assign = assign
            elif any_alias_iids:
                for iid in any_alias_iids:
                    ident = self.identities.get(iid)
                    if not ident or not ident["is_active"]:
                        continue
                    for (r_iid, r_org, _r_role), assign in self.role_assignments.items():
                        if r_iid == iid and assign["is_active"] and verify_stored_password(p_clean, assign["password_hash"]):
                            other_role_matched = True
                            fallback_matched_assign = assign
                            break
                    if other_role_matched:
                        break
                db_fallback_reason = "role_mismatch" if other_role_matched else "unknown_user"
            else:
                db_fallback_reason = "unknown_user"

        # Live Snowflake fallback across active tenant schemas (runs when unknown in memory OR
        # when memory CSV/dev seed differs from Snowflake table credentials / role split)
        if self._db_authenticator:
            try:
                db_user = self._db_authenticator(u_clean, p_clean, role_l, selected_organisation=selected_organisation)
            except TypeError:
                db_user = self._db_authenticator(u_clean, p_clean, role_l)
            if db_user:
                if db_user.get("role_mismatch"):
                    self.audit.record(
                        action="AUTH_ROLE_ESCALATION_BLOCKED",
                        outcome="REJECTED",
                        organisation_id=str(db_user.get("organisation_id") or selected_organisation or "CTTC").strip().upper(),
                        role=role_l,
                        ip_address=ip_address,
                        target=u_clean,
                        metadata={"requested_role": role_l, "actual_role": db_user.get("actual_role")},
                    )
                    raise AuthorizationError(f"User is not authorised for role '{role_l}'")
                org_id = str(db_user.get("organisation_id") or selected_organisation or "CTTC").strip().upper()
                if org_id not in self.organisations:
                    raise AuthorizationError(f"Unknown organisation '{org_id}'")
                target_iid = (
                    fallback_matched_assign["identity_id"]
                    if (db_fallback_reason == "password_mismatch" and fallback_matched_assign and fallback_matched_assign.get("organisation_id") == org_id)
                    else f"id-sf-{org_id.lower()}-{role_l}-{db_user['username'].lower()}"
                )
                iid = self.register_account(
                    identity_id=target_iid,
                    organisation_id=org_id,
                    username=db_user["username"],
                    email=db_user.get("email") or "",
                    full_name=db_user.get("full_name") or db_user["username"],
                    role=db_user["role"],
                    password_or_hash=p_clean,
                    role_entity_id=db_user.get("role_entity_id") or db_user["username"],
                    phone_number=db_user.get("phone_number") or "",
                    technician_role=db_user.get("technician_role") or "",
                    permissions_scope=db_user.get("permissions_scope") or "",
                    allow_shared_email_across_roles=True,
                )
                self.audit.record(
                    action="AUTH_LOGIN",
                    outcome="SUCCESS",
                    organisation_id=org_id,
                    identity_id=iid,
                    role=db_user["role"],
                    ip_address=ip_address,
                )
                return self.build_context_for_identity(iid, org_id, db_user["role"])

        if db_fallback_reason == "role_mismatch" and fallback_matched_assign:
            self.audit.record(
                action="AUTH_ROLE_ESCALATION_BLOCKED",
                outcome="REJECTED",
                organisation_id=fallback_matched_assign.get("organisation_id", ""),
                identity_id=fallback_matched_assign.get("identity_id", ""),
                role=role_l,
                ip_address=ip_address,
                metadata={"requested_role": role_l, "actual_role": fallback_matched_assign.get("role", "")},
            )
            raise AuthorizationError(f"User is not authorised for role '{role_l}'")

        if db_fallback_reason == "password_mismatch" and fallback_matched_assign:
            self.audit.record(
                action="AUTH_LOGIN",
                outcome="FAILED",
                organisation_id=fallback_matched_assign.get("organisation_id", ""),
                identity_id=fallback_matched_assign.get("identity_id", ""),
                role=role_l,
                ip_address=ip_address,
                metadata={"reason": "invalid_password"},
            )
            raise AuthenticationError("Incorrect username or password")

        self.audit.record(
            action="AUTH_LOGIN",
            outcome="FAILED",
            target=u_clean,
            role=role_l,
            ip_address=ip_address,
            metadata={"reason": "unknown_user"},
        )
        raise AuthenticationError("Incorrect username or password")

    def build_context_for_identity(
        self,
        identity_id: str,
        organisation_id: str,
        role: str,
        *,
        jti: str = "",
        family_id: str = "",
    ) -> TenantContext:
        self._require_available()
        with self._lock:
            ident = self.identities.get(identity_id)
            org = self.organisations.get(organisation_id)
            membership = self.memberships.get((identity_id, organisation_id))
            assign = self.role_assignments.get((identity_id, organisation_id, role))
            if not ident or not ident["is_active"]:
                raise AuthenticationError("Identity inactive or missing")
            if not org or org["status"] != "ACTIVE":
                raise AuthenticationError("Organisation suspended or missing")
            if not membership or membership["membership_status"] != "ACTIVE":
                raise AuthenticationError("Organisation membership suspended")
            if not assign or not assign["is_active"]:
                raise AuthorizationError("Role assignment inactive or removed")

            cfg = self.org_configs.get(organisation_id, {})
            return TenantContext(
                organisation_id=organisation_id,
                organisation_name=org["organisation_name"],
                schema=org["schema"],
                reporting_schema=org["reporting_schema"],
                identity_id=identity_id,
                role=role,
                role_entity_id=assign["role_entity_id"],
                permissions_scope=assign.get("permissions_scope", ""),
                features=dict(cfg.get("features", {})),
                token_version=ident["token_version"],
                jti=jti,
                family_id=family_id,
                username=assign["username"],
                email=assign["email"],
                full_name=assign["full_name"],
                phone_number=assign.get("phone_number", ""),
                technician_role=assign.get("technician_role", ""),
            )

    def issue_token_pair(self, ctx: TenantContext) -> Dict[str, Any]:
        """Issue access + rotating refresh token pair bound to CONTROL refresh family."""
        self._require_available()
        now = datetime.now(timezone.utc)
        family_id = ctx.family_id or f"fam-{uuid.uuid4()}"
        access_jti = f"acc-{uuid.uuid4()}"
        refresh_jti = f"ref-{uuid.uuid4()}"

        with self._lock:
            ident = self.identities.get(ctx.identity_id)
            if not ident or not ident["is_active"]:
                raise AuthenticationError("Identity is inactive")
            token_version = ident["token_version"]
            refresh_exp = now + timedelta(days=self.refresh_ttl_days)
            self.refresh_families[family_id] = {
                "family_id": family_id,
                "identity_id": ctx.identity_id,
                "organisation_id": ctx.organisation_id,
                "role": ctx.role,
                "active_jti": refresh_jti,
                "revoked": False,
                "expires_at": refresh_exp,
            }

        base_claims = {
            "sub": ctx.username,
            "identity_id": ctx.identity_id,
            "org_id": ctx.organisation_id,
            "role": ctx.role,
            "role_entity_id": ctx.role_entity_id,
            "token_version": token_version,
            "family_id": family_id,
            "email": ctx.email,
            "full_name": ctx.full_name,
            "phone_number": ctx.phone_number,
            "technician_role": ctx.technician_role,
        }

        access_claims = {
            **base_claims,
            "type": "access",
            "jti": access_jti,
            "exp": now + timedelta(minutes=self.access_ttl_minutes),
        }
        refresh_claims = {
            **base_claims,
            "type": "refresh",
            "jti": refresh_jti,
            "exp": refresh_exp,
        }

        return {
            "access_token": jwt.encode(access_claims, self._secret_key, algorithm=self.algorithm),
            "refresh_token": jwt.encode(refresh_claims, self._secret_key, algorithm=self.algorithm),
            "token_type": "bearer",
            "expires_in": self.access_ttl_minutes * 60,
        }

    def validate_access_token(self, token: str) -> TenantContext:
        """
        Decode JWT and perform authoritative validation against CONTROL state.

        Fail-closed: raises SessionStoreUnavailableError (503) if store unavailable.
        """
        self._require_available()
        try:
            payload = jwt.decode(token, self._secret_key, algorithms=[self.algorithm])
        except JWTError as exc:
            raise AuthenticationError("Invalid or expired access token") from exc

        if payload.get("type") != "access":
            raise AuthenticationError("Invalid token type")

        identity_id = payload.get("identity_id")
        org_id = payload.get("org_id")
        role = payload.get("role")
        tok_ver = payload.get("token_version")
        family_id = payload.get("family_id", "")

        if not identity_id or not org_id or not role:
            raise AuthenticationError("Token missing authoritative tenant identity claims")

        with self._lock:
            ident = self.identities.get(identity_id)
            if not ident or not ident["is_active"]:
                raise AuthenticationError("Account is disabled or revoked")
            if tok_ver != ident["token_version"]:
                raise AuthenticationError("Session has been revoked")
            fam = self.refresh_families.get(family_id) if family_id else None
            if fam and fam.get("revoked"):
                raise AuthenticationError("Session family has been revoked")

        return self.build_context_for_identity(
            identity_id,
            org_id,
            role,
            jti=payload.get("jti", ""),
            family_id=family_id,
        )

    def rotate_refresh_token(self, refresh_token: str, ip_address: Optional[str] = None) -> Dict[str, Any]:
        """Rotate refresh token with immediate replay detection & family revocation."""
        self._require_available()
        try:
            payload = jwt.decode(refresh_token, self._secret_key, algorithms=[self.algorithm])
        except JWTError as exc:
            raise AuthenticationError("Invalid or expired refresh token") from exc

        if payload.get("type") != "refresh":
            raise AuthenticationError("Invalid token type")

        family_id = payload.get("family_id")
        presented_jti = payload.get("jti")
        identity_id = payload.get("identity_id")
        org_id = payload.get("org_id")
        role = payload.get("role")
        tok_ver = payload.get("token_version")

        if not family_id or not presented_jti or not identity_id or not org_id or not role:
            raise AuthenticationError("Malformed refresh token")

        with self._lock:
            fam = self.refresh_families.get(family_id)
            if not fam:
                raise AuthenticationError("Unknown refresh token family")

            if fam["revoked"] or presented_jti != fam["active_jti"] or presented_jti in self.used_refresh_jtis:
                # Replay attack or revoked family detected: revoke family & bump token_version!
                fam["revoked"] = True
                ident = self.identities.get(identity_id)
                if ident:
                    ident["token_version"] += 1
                self.audit.record(
                    action="REFRESH_TOKEN_REPLAY_DETECTED",
                    outcome="REPLAY_DETECTED",
                    organisation_id=org_id,
                    identity_id=identity_id,
                    role=role,
                    ip_address=ip_address,
                    metadata={"family_id": family_id},
                )
                raise AuthenticationError("Refresh token replay detected; session revoked")

            ident = self.identities.get(identity_id)
            if not ident or tok_ver != ident["token_version"]:
                raise AuthenticationError("Session revoked")

            self.used_refresh_jtis[presented_jti] = family_id

        ctx = self.build_context_for_identity(identity_id, org_id, role, family_id=family_id)
        return self.issue_token_pair(ctx)

    def revoke_session(self, ctx: TenantContext) -> None:
        """Immediately revoke caller session & active refresh family."""
        self._require_available()
        with self._lock:
            if ctx.family_id and ctx.family_id in self.refresh_families:
                self.refresh_families[ctx.family_id]["revoked"] = True
            ident = self.identities.get(ctx.identity_id)
            if ident:
                ident["token_version"] += 1
        self.audit.record(
            action="AUTH_LOGOUT",
            outcome="REVOKED",
            organisation_id=ctx.organisation_id,
            identity_id=ctx.identity_id,
            role=ctx.role,
        )

    def suspend_identity(self, identity_id: str) -> None:
        with self._lock:
            ident = self.identities.get(identity_id)
            if ident:
                ident["is_active"] = False
                ident["token_version"] += 1
            for fam in self.refresh_families.values():
                if fam["identity_id"] == identity_id:
                    fam["revoked"] = True

    def suspend_organisation(self, organisation_id: str) -> None:
        org_id = organisation_id.strip().upper()
        with self._lock:
            if org_id in self.organisations:
                self.organisations[org_id]["status"] = "SUSPENDED"
            for fam in self.refresh_families.values():
                if fam["organisation_id"] == org_id:
                    fam["revoked"] = True

    def activate_organisation(self, organisation_id: str) -> None:
        org_id = organisation_id.strip().upper()
        with self._lock:
            if org_id in self.organisations:
                self.organisations[org_id]["status"] = "ACTIVE"

    def remove_role_assignment(self, identity_id: str, organisation_id: str, role: str) -> None:
        org_id = organisation_id.strip().upper()
        role_l = role.strip().lower()
        with self._lock:
            key = (identity_id, org_id, role_l)
            if key in self.role_assignments:
                self.role_assignments[key]["is_active"] = False
            ident = self.identities.get(identity_id)
            if ident:
                ident["token_version"] += 1

    def get_webhook_secret(self, organisation_id: str) -> str:
        org_id = organisation_id.strip().upper()
        with self._lock:
            cfg = self.org_configs.get(org_id, {})
            return cfg.get("webhook_secret") or os.getenv("WEBHOOK_SECRET", "")
