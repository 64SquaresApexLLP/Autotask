"""
CTTC AutoTask V3 — Fresh Onboarding & Provisioning Script for Organisation '64 Squares'.

Creates completely isolated tenant records for 64 Squares (ORG_64SQUARES) without copying
or migrating any existing CTTC users, technicians, admins, tickets, or credentials.
Every existing @64-squares.com account in CTTC remains mapped to CTTC.
"""

import argparse
import json
import os
import secrets
import sys
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.security.tenant_context import (
    ControlSessionStore,
    hash_password,
)


def build_64squares_seed_bundle(
    *,
    admin_password: Optional[str] = None,
    tech_password: Optional[str] = None,
    subscriber_password: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Build a fresh, isolated account/tenant seed payload for 64 Squares.
    Never reuses any CTTC identity, email, technician ID, or credential.
    """
    adm_pwd = admin_password or os.getenv("ORG64_ADMIN_INIT_PASSWORD") or secrets.token_urlsafe(18)
    tec_pwd = tech_password or os.getenv("ORG64_TECH_INIT_PASSWORD") or secrets.token_urlsafe(18)
    sub_pwd = subscriber_password or os.getenv("ORG64_USER_INIT_PASSWORD") or secrets.token_urlsafe(18)

    org_config = {
        "organisation_id": "64_SQUARES",
        "organisation_slug": "64squares",
        "display_name": "64 Squares",
        "schema_name": "ORG_64SQUARES",
        "reporting_schema_name": "ORG_64SQUARES_REPORTING",
        "timezone": "Asia/Kolkata",
        "features": {
            "core_ticketing": True,
            "chatbot": True,
            "analytics": True,
            "ont_truck_roll": False,
            "network_ontology": False,
            "company_kb_4130": False,
        },
        "status": "ACTIVE",
        "ticket_sequence_start": 1,
    }

    accounts = [
        {
            "identity_id": str(uuid.uuid5(uuid.NAMESPACE_DNS, "64squares:admin:ops_admin")),
            "organisation_id": "64_SQUARES",
            "role": "admin",
            "username": "ops64_admin",
            "email": "ops-admin@64squares-tenant.example",
            "full_name": "64 Squares Platform Admin",
            "role_entity_id": "ADM-64-001",
            "phone_number": "+91-000-000-0001",
            "password_hash": hash_password(adm_pwd),
            "must_change_password": True,
        },
        {
            "identity_id": str(uuid.uuid5(uuid.NAMESPACE_DNS, "64squares:tech:engineer1")),
            "organisation_id": "64_SQUARES",
            "role": "technician",
            "username": "tech64_priya",
            "email": "priya.ops@64squares-tenant.example",
            "full_name": "Priya Nair (64 Squares Support Engineer)",
            "role_entity_id": "TECH-64-01",
            "phone_number": "+91-000-000-0002",
            "skills": ["Cloud Infrastructure", "Incident Triage", "Network Diagnostics"],
            "specializations": ["SaaS Applications", "VPN", "Access Control"],
            "shift_start": "09:00",
            "shift_end": "17:00",
            "timezone": "Asia/Kolkata",
            "password_hash": hash_password(tec_pwd),
            "must_change_password": True,
        },
        {
            "identity_id": str(uuid.uuid5(uuid.NAMESPACE_DNS, "64squares:user:subscriber1")),
            "organisation_id": "64_SQUARES",
            "role": "user",
            "username": "user64_arjun",
            "email": "arjun.user@64squares-tenant.example",
            "full_name": "Arjun Mehta",
            "role_entity_id": "USR-64-001",
            "phone_number": "+91-000-000-0003",
            "password_hash": hash_password(sub_pwd),
            "must_change_password": True,
        },
    ]

    return {
        "organisation": org_config,
        "accounts": accounts,
        "excluded_cttc_tables": ["ONT_TRUCK_ROLL", "COMPANY_4130_DATA"],
    }


def apply_to_control_store(store: ControlSessionStore, bundle: Dict[str, Any]) -> None:
    """Register 64 Squares tenant metadata and accounts inside ControlSessionStore."""
    org = bundle["organisation"]
    store.register_organisation(
        organisation_id=org["organisation_id"],
        organisation_name=org["display_name"],
        data_schema=org["schema_name"],
        reporting_schema=org["reporting_schema_name"],
        features=dict(org["features"]),
        timezone_name=org["timezone"],
    )
    for acc in bundle["accounts"]:
        store.register_account(
            identity_id=acc["identity_id"],
            organisation_id=acc["organisation_id"],
            username=acc["username"],
            email=acc["email"],
            full_name=acc["full_name"],
            role=acc["role"],
            password_or_hash=acc["password_hash"],
            role_entity_id=acc["role_entity_id"],
            phone_number=acc["phone_number"],
        )


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Provision isolated 64 Squares tenant & initial accounts")
    parser.add_argument("--execute", action="store_true", help="Write 64 Squares org & accounts to live Snowflake DB")
    parser.add_argument("--output-json", default="", help="Optional summary output path (secrets/hashes omitted)")
    args = parser.parse_args(argv)

    bundle = build_64squares_seed_bundle()
    # Register into offline/local ControlSessionStore to verify end-to-end validity
    store = ControlSessionStore()
    apply_to_control_store(store, bundle)

    summary = {
        "status": "DRY_RUN_VALIDATED",
        "organisation": bundle["organisation"],
        "provisioned_accounts": [
            {
                "username": a["username"],
                "email": a["email"],
                "role": a["role"],
                "role_entity_id": a["role_entity_id"],
                "organisation_id": a["organisation_id"],
            }
            for a in bundle["accounts"]
        ],
    }

    if args.execute:
        try:
            import config
            from src.database.snowflake_db import SnowflakeConnection
            from src.services.snowflake_bootstrap import ensure_v3_snowflake_bootstrap

            db_name = getattr(config, "SF_DATABASE", os.getenv("SF_DATABASE", "TEST_DB"))
            conn = SnowflakeConnection(
                sf_account=getattr(config, "SF_ACCOUNT", ""),
                sf_user=getattr(config, "SF_USER", ""),
                sf_warehouse=getattr(config, "SF_WAREHOUSE", "COMPUTE_WH"),
                sf_database=db_name,
                sf_schema=getattr(config, "SF_SCHEMA", "PUBLIC"),
                sf_role=getattr(config, "SF_ROLE", "ACCOUNTADMIN"),
                sf_password=getattr(config, "SF_PASSWORD", None),
                sf_authenticator=getattr(config, "SF_AUTHENTICATOR", None),
                sf_passcode=getattr(config, "SF_PASSCODE", None),
                sf_private_key_file=getattr(config, "SF_PRIVATE_KEY_PATH", None),
                sf_private_key_pwd=getattr(config, "SF_PRIVATE_KEY_PWD", None),
            )
            if not conn.is_connected():
                summary["status"] = "BLOCKED_SNOWFLAKE_UNAVAILABLE"
                print(json.dumps(summary, indent=2))
                return 2

            summary["bootstrap_summary"] = ensure_v3_snowflake_bootstrap(
                conn,
                database=db_name,
                include_dev_64squares_accounts=True,
            )
            summary["status"] = summary["bootstrap_summary"]["status"]
        except Exception as exc:
            summary["status"] = "FAILED"
            summary["error"] = str(exc)
            print(json.dumps(summary, indent=2))
            return 1

    if args.output_json:
        out_path = Path(args.output_json)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")

    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
