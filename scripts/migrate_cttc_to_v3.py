"""
CTTC AutoTask V3 — Non-Destructive Multi-Organisation Data Migration & Reconciliation CLI.

Default mode is `--dry-run` (read-only audit + reconciliation summary).
`--execute` applies migrations v3_01..v3_04, populates TEST_DB.CONTROL identity tables
while preserving ALL existing CTTC accounts (including @64-squares.com emails mapped
strictly to CTTC), reconciles CTTC active & closed tickets via TICKET_UID without
fabricating missing RESOLVED_AT values, and seeds CTTC.SEQ_TICKET_NUMBER above MAX+1.
"""

import argparse
import csv
import json
import os
import re
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.services.snowflake_bootstrap import ensure_v3_snowflake_bootstrap, split_snowflake_sql_statements
from src.services.ticket_lifecycle_service import (
    ACTIVE_WORKLOAD_EXCLUDED_STATUSES,
    reconcile_logical_tickets,
)

# Accounts belonging strictly to CTTC even when their email ends with @64-squares.com
PRESERVED_CTTC_64SQUARES_ACCOUNTS = {
    "AnantL",
    "tech_anant",
    "admin",
    "anant.lad@64-squares.com",
    "admin@64-squares.com",
}


def compute_max_ticket_sequence_suffix(tickets: List[Dict[str, Any]]) -> int:
    """Return highest numeric suffix NNNN seen in CTTC ticket numbers (never resetting daily)."""
    max_seq = 0
    pattern = re.compile(r"^T\d{8}\.(\d+)$", re.IGNORECASE)
    for row in tickets or []:
        tnum = str(row.get("TICKETNUMBER") or row.get("ticket_number") or "").strip()
        m = pattern.match(tnum)
        if m:
            try:
                val = int(m.group(1))
                if val > max_seq:
                    max_seq = val
            except ValueError:
                continue
    return max_seq


def load_local_cttc_snapshot(project_root: Path = PROJECT_ROOT) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Load local CSV/JSON fallback snapshots for offline dry-run verification."""
    tickets: List[Dict[str, Any]] = []
    closed_tickets: List[Dict[str, Any]] = []
    admins: List[Dict[str, Any]] = []

    tickets_csv = project_root / "data" / "TICKETS.csv"
    if tickets_csv.exists():
        with open(tickets_csv, "r", encoding="utf-8") as fh:
            for row in csv.DictReader(fh):
                if row.get("TICKETNUMBER"):
                    tickets.append(dict(row))

    for candidate in (
        project_root / "snowflake_ontology_data" / "ADMIN_USERS.csv",
        project_root / "data" / "ADMIN_USERS.csv",
    ):
        if candidate.exists():
            with open(candidate, "r", encoding="utf-8") as fh:
                for row in csv.DictReader(fh):
                    admins.append(dict(row))
            break

    return tickets, closed_tickets, admins


def build_migration_plan(
    active_tickets: List[Dict[str, Any]],
    closed_tickets: List[Dict[str, Any]],
    admin_rows: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """
    Build a deterministic reconciliation & preservation plan without mutating source data.
    """
    unified, uid_map, conflicts = reconcile_logical_tickets(
        active_tickets, closed_tickets, organisation_id="CTTC"
    )
    max_seq = compute_max_ticket_sequence_suffix(unified)
    seed_start = max_seq + 1

    unverified_closed: List[str] = []
    history_backfill_rows: List[Dict[str, Any]] = []
    for row in unified:
        st = str(row.get("STATUS") or "").strip().lower()
        res_at = row.get("RESOLVED_AT") or row.get("resolved_at")
        uid = str(row.get("TICKET_UID") or "")
        tnum = str(row.get("TICKETNUMBER") or "")
        if res_at:
            history_backfill_rows.append({
                "TICKET_UID": uid,
                "TICKETNUMBER": tnum,
                "EVENT_TYPE": "TICKET_RESOLVED",
                "EVIDENCE_SOURCE": "MIGRATED_RESOLVED_AT",
                "RESOLVED_AT": str(res_at),
            })
        elif st in ACTIVE_WORKLOAD_EXCLUDED_STATUSES:
            unverified_closed.append(tnum)
            history_backfill_rows.append({
                "TICKET_UID": uid,
                "TICKETNUMBER": tnum,
                "EVENT_TYPE": "TICKET_CLOSED",
                "EVIDENCE_SOURCE": "HISTORICAL_UNVERIFIED",
                "RESOLVED_AT": None,
            })

    preserved_accounts: List[Dict[str, str]] = []
    for a in admin_rows or []:
        uname = str(a.get("USERNAME") or "").strip()
        email = str(a.get("EMAIL") or "").strip()
        preserved_accounts.append({
            "username": uname,
            "email": email,
            "organisation_id": "CTTC",
            "preserved_rule": "EXISTING_CTTC_ACCOUNT_NO_DOMAIN_MIGRATION",
        })

    return {
        "generated_utc": datetime.now(timezone.utc).isoformat(),
        "organisation_id": "CTTC",
        "active_input_count": len(active_tickets),
        "closed_input_count": len(closed_tickets),
        "unified_logical_tickets": len(unified),
        "uid_map_count": len(uid_map),
        "conflict_count": len(conflicts),
        "conflicts": conflicts,
        "max_existing_sequence": max_seq,
        "recommended_seq_ticket_number_start": seed_start,
        "unverified_closed_count": len(unverified_closed),
        "unverified_closed_tickets": unverified_closed,
        "history_backfill_count": len(history_backfill_rows),
        "preserved_cttc_accounts": preserved_accounts,
        "sql_files": [
            "migrations/v3_01_control_schema.sql",
            "migrations/v3_02_tenant_schemas.sql",
            "migrations/v3_03_rbac_service_identities.sql",
            "migrations/v3_04_reporting_views.sql",
        ],
    }


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="CTTC AutoTask V3 Migration & Reconciliation CLI")
    parser.add_argument("--execute", action="store_true", help="Execute migration DDL/DML on live Snowflake (requires registered SVC_USER_MIGRATOR keypair)")
    parser.add_argument("--output-json", default="", help="Optional path to write migration reconciliation report JSON")
    args = parser.parse_args(argv)

    active_rows, closed_rows, admin_rows = load_local_cttc_snapshot()

    live_conn = None
    live_error = None
    db_name = os.getenv("SF_DATABASE", "TEST_DB")
    sc_name = os.getenv("SF_SCHEMA", "CTTC")
    try:
        import config
        from src.database.snowflake_db import SnowflakeConnection

        db_name = getattr(config, "SF_DATABASE", db_name)
        sc_name = getattr(config, "SF_SCHEMA", sc_name)
        sf_user = os.getenv("SF_MIGRATOR_USER") or getattr(config, "SF_USER", "")
        sf_account = getattr(config, "SF_ACCOUNT", "")
        if sf_account and sf_user:
            live_conn = SnowflakeConnection(
                sf_account=sf_account,
                sf_user=sf_user,
                sf_warehouse=getattr(config, "SF_WAREHOUSE", "COMPUTE_WH"),
                sf_database=db_name,
                sf_schema=sc_name,
                sf_role=getattr(config, "SF_ROLE", "ACCOUNTADMIN"),
                sf_password=getattr(config, "SF_PASSWORD", None),
                sf_authenticator=getattr(config, "SF_AUTHENTICATOR", None),
                sf_passcode=getattr(config, "SF_PASSCODE", None),
                sf_private_key_file=getattr(config, "SF_PRIVATE_KEY_PATH", None),
                sf_private_key_pwd=getattr(config, "SF_PRIVATE_KEY_PWD", None),
            )
            if live_conn.is_connected():
                try:
                    active_rows = live_conn.execute_query(f"SELECT * FROM {db_name}.{sc_name}.CTTC_MOCK_TICKETS") or active_rows
                except Exception:
                    pass
                try:
                    closed_rows = live_conn.execute_query(f"SELECT * FROM {db_name}.{sc_name}.CTTC_MOCK_CLOSED_TICKETS") or closed_rows
                except Exception:
                    pass
                try:
                    admin_rows = live_conn.execute_query(f"SELECT * FROM {db_name}.{sc_name}.ADMIN_USERS") or admin_rows
                except Exception:
                    pass
    except Exception as exc:
        live_error = str(exc)

    plan = build_migration_plan(active_rows, closed_rows, admin_rows)
    plan["live_snowflake_connected"] = bool(live_conn and live_conn.is_connected())
    if live_error:
        plan["live_snowflake_error"] = live_error

    if args.execute:
        if not live_conn or not live_conn.is_connected():
            plan["execution_status"] = "BLOCKED_SNOWFLAKE_UNAVAILABLE"
            print(json.dumps(plan, indent=2))
            return 2

        try:
            boot_summary = ensure_v3_snowflake_bootstrap(live_conn, database=db_name)
            plan["bootstrap_summary"] = boot_summary
            rbac_warnings = []
            rbac_file = PROJECT_ROOT / "migrations" / "v3_03_rbac_service_identities.sql"
            if rbac_file.exists():
                rbac_sql = rbac_file.read_text(encoding="utf-8")
                if db_name.upper() != "TEST_DB":
                    rbac_sql = re.sub(r"\bTEST_DB\b", db_name.upper(), rbac_sql)
                for stmt in split_snowflake_sql_statements(rbac_sql):
                    try:
                        live_conn.execute_query(stmt)
                    except Exception as rbac_exc:
                        rbac_warnings.append(str(rbac_exc))
            if rbac_warnings:
                plan["rbac_warnings"] = rbac_warnings
            plan["execution_status"] = "EXECUTED" if not boot_summary.get("failed_statements") else "EXECUTED_WITH_WARNINGS"
        except Exception as exc:
            plan["execution_status"] = "FAILED"
            plan["execution_error"] = str(exc)
            print(json.dumps(plan, indent=2))
            return 1
    else:
        plan["execution_status"] = "DRY_RUN_ONLY"

    if args.output_json:
        out_path = Path(args.output_json)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(plan, indent=2), encoding="utf-8")

    print(json.dumps(plan, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
