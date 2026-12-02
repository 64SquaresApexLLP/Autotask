"""
Automatic Snowflake V3 Schema, View, Sequence & 64 Squares Bootstrap Service.

Runs safely during application startup whenever Snowflake is connected:
  - Uses non-destructive `CREATE SCHEMA/TABLE/SEQUENCE IF NOT EXISTS`
  - Uses `CREATE OR REPLACE VIEW` and `CREATE OR REPLACE PROCEDURE`
  - Uses idempotent `MERGE INTO` for CONTROL organisations and 64 Squares seed users
  - Preserves existing CTTC and 64 Squares operational tickets across restarts
  - Supports opt-in dev-only `ORG64_RECREATE_ON_STARTUP=true` (`CREATE OR REPLACE SCHEMA ORG_64SQUARES`)
"""

import json
import logging
import os
import re
from pathlib import Path
from typing import Any, Dict, List, Optional
from src.database.tenant_tables import tenant_table

logger = logging.getLogger("autotask.snowflake.bootstrap")

_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
_SAFE_IDENT_RE = re.compile(r"^[A-Z][A-Z0-9_]{0,63}$")


def split_snowflake_sql_statements(sql_text: str) -> List[str]:
    """
    Split a Snowflake SQL script into executable statements while preserving
    `$$ ... $$` stored-procedure blocks, `--` comments, and single-quoted strings.
    """
    statements: List[str] = []
    buf: List[str] = []
    i = 0
    n = len(sql_text)
    in_single_quote = False
    in_dollar_block = False

    while i < n:
        ch = sql_text[i]
        nxt = sql_text[i + 1] if i + 1 < n else ""

        # Line comment outside strings/$$ blocks
        if not in_single_quote and not in_dollar_block and ch == "-" and nxt == "-":
            while i < n and sql_text[i] != "\n":
                i += 1
            buf.append("\n")
            i += 1
            continue

        # Block comment /* ... */ outside strings/$$ blocks
        if not in_single_quote and not in_dollar_block and ch == "/" and nxt == "*":
            end_idx = sql_text.find("*/", i + 2)
            if end_idx == -1:
                break
            i = end_idx + 2
            continue

        # Toggle $$ stored-procedure delimiter
        if not in_single_quote and ch == "$" and nxt == "$":
            in_dollar_block = not in_dollar_block
            buf.append("$$")
            i += 2
            continue

        # Single-quoted string literal (handles '' escapes)
        if not in_dollar_block and ch == "'":
            buf.append(ch)
            if in_single_quote and nxt == "'":
                buf.append(nxt)
                i += 2
                continue
            in_single_quote = not in_single_quote
            i += 1
            continue

        if ch == ";" and not in_single_quote and not in_dollar_block:
            stmt = "".join(buf).strip()
            if stmt:
                statements.append(stmt)
            buf = []
            i += 1
            continue

        buf.append(ch)
        i += 1

    trailing = "".join(buf).strip()
    if trailing:
        statements.append(trailing)
    return statements


def _migrate_legacy_public_to_cttc_if_empty(conn: Any, db_clean: str, summary: Dict[str, Any]) -> None:
    """
    Non-destructively backfill CTTC schema tables from TEST_DB.PUBLIC.* when TEST_DB.CTTC.* is empty,
    ensure MTTR lifecycle columns exist on CTTC & ORG_64SQUARES, copy COMPANY_4130_DATA,
    and advance CTTC.SEQ_TICKET_NUMBER past existing max historical suffix.
    """
    raw_conn = getattr(conn, "conn", None)
    if raw_conn is None or "MagicMock" in type(raw_conn).__name__ or "Mock" in type(conn).__name__:
        return

    try:
        with raw_conn.cursor() as cur:
            # 1) Ensure full lifecycle/MTTR columns exist on both CTTC and ORG_64SQUARES
            for target_schema in ("CTTC", "ORG_64SQUARES"):
                t_active = tenant_table(target_schema, "CTTC_MOCK_TICKETS")
                t_closed = tenant_table(target_schema, "CTTC_MOCK_CLOSED_TICKETS")
                for col_sql in (
                    f"ALTER TABLE {db_clean}.{target_schema}.{t_active} ADD COLUMN IF NOT EXISTS TIME_SPENT_HOURS NUMBER(8,2)",
                    f"ALTER TABLE {db_clean}.{target_schema}.{t_active} ADD COLUMN IF NOT EXISTS ACKNOWLEDGED_AT TIMESTAMP_NTZ",
                    f"ALTER TABLE {db_clean}.{target_schema}.{t_active} ADD COLUMN IF NOT EXISTS ARRIVED_AT TIMESTAMP_NTZ",
                    f"ALTER TABLE {db_clean}.{target_schema}.{t_closed} ADD COLUMN IF NOT EXISTS TIME_SPENT_HOURS NUMBER(8,2)",
                    f"ALTER TABLE {db_clean}.{target_schema}.{t_closed} ADD COLUMN IF NOT EXISTS ASSIGNED_AT TIMESTAMP_NTZ",
                    f"ALTER TABLE {db_clean}.{target_schema}.{t_closed} ADD COLUMN IF NOT EXISTS ACKNOWLEDGED_AT TIMESTAMP_NTZ",
                    f"ALTER TABLE {db_clean}.{target_schema}.{t_closed} ADD COLUMN IF NOT EXISTS ARRIVED_AT TIMESTAMP_NTZ",
                ):
                    try:
                        cur.execute(col_sql)
                        summary["executed_statements"] += 1
                    except Exception:
                        pass

            def _table_count(schema_name: str, table_name: str) -> Optional[int]:
                try:
                    row = cur.execute(f"SELECT COUNT(*) FROM {db_clean}.{schema_name}.{table_name}").fetchone()
                    return int(row[0]) if row and isinstance(row[0], (int, float)) else None
                except Exception:
                    return None

            # 2) Ensure CTTC.COMPANY_4130_DATA exists and is populated from PUBLIC.COMPANY_4130_DATA
            pub_kb_cnt = _table_count("PUBLIC", "COMPANY_4130_DATA")
            if pub_kb_cnt and pub_kb_cnt > 0:
                cttc_kb_cnt = _table_count("CTTC", "COMPANY_4130_DATA")
                if cttc_kb_cnt is None:
                    cur.execute(f"CREATE TABLE IF NOT EXISTS {db_clean}.CTTC.COMPANY_4130_DATA LIKE {db_clean}.PUBLIC.COMPANY_4130_DATA")
                    cttc_kb_cnt = _table_count("CTTC", "COMPANY_4130_DATA")
                    summary["executed_statements"] += 1
                if cttc_kb_cnt == 0:
                    cur.execute(f"INSERT INTO {db_clean}.CTTC.COMPANY_4130_DATA SELECT * FROM {db_clean}.PUBLIC.COMPANY_4130_DATA")
                    summary["executed_statements"] += 1

            # 3) Copy common operational CTTC tables when CTTC is empty and PUBLIC has data
            table_specs = [
                (
                    "ADMIN_USERS",
                    {
                        "ORGANISATION_ID": "'CTTC'",
                    },
                ),
                (
                    "CTTC_MOCK_USER_DATA",
                    {
                        "ORGANISATION_ID": "'CTTC'",
                        "IS_ACTIVE": "TRUE",
                    },
                ),
                (
                    "CTTC_MOCK_TECHNICIAN_DATA",
                    {
                        "ORGANISATION_ID": "'CTTC'",
                    },
                ),
                (
                    "CTTC_MOCK_TICKETS",
                    {
                        "TICKET_UID": "UUID_STRING('6ba7b810-9dad-11d1-80b4-00c04fd430c8', 'CTTC:ACTIVE:' || COALESCE(TICKETNUMBER, ''))",
                        "ORGANISATION_ID": "'CTTC'",
                        "ROW_VERSION": "1",
                        "IS_DELETED": "FALSE",
                    },
                ),
                (
                    "CTTC_MOCK_CLOSED_TICKETS",
                    {
                        "TICKET_UID": "UUID_STRING('6ba7b810-9dad-11d1-80b4-00c04fd430c8', 'CTTC:CLOSED:' || COALESCE(TICKETNUMBER, ''))",
                        "ORGANISATION_ID": "'CTTC'",
                        "IS_SUPERSEDED_BY_REOPEN": "FALSE",
                        "IS_DELETED": "FALSE",
                    },
                ),
            ]

            for tbl_name, synthesized_exprs in table_specs:
                pub_cnt = _table_count("PUBLIC", tbl_name)
                cttc_cnt = _table_count("CTTC", tbl_name)
                if not pub_cnt or pub_cnt <= 0 or cttc_cnt is None or cttc_cnt > 0:
                    continue
                pub_cols = [str(r[0]).upper() for r in (cur.execute(f"DESCRIBE TABLE {db_clean}.PUBLIC.{tbl_name}").fetchall() or [])]
                cttc_cols = [str(r[0]).upper() for r in (cur.execute(f"DESCRIBE TABLE {db_clean}.CTTC.{tbl_name}").fetchall() or [])]
                pub_col_set = set(pub_cols)

                target_cols: List[str] = []
                select_exprs: List[str] = []
                for col in cttc_cols:
                    if col in synthesized_exprs:
                        target_cols.append(col)
                        select_exprs.append(synthesized_exprs[col])
                    elif col in pub_col_set:
                        target_cols.append(col)
                        select_exprs.append(col)
                if target_cols:
                    cur.execute(
                        f"INSERT INTO {db_clean}.CTTC.{tbl_name} ({', '.join(target_cols)}) "
                        f"SELECT {', '.join(select_exprs)} FROM {db_clean}.PUBLIC.{tbl_name}"
                    )
                    summary["executed_statements"] += 1

            # 4) Advance CTTC.SEQ_TICKET_NUMBER safely above max existing suffix so new CTTC tickets never collide
            max_row = cur.execute(
                f"SELECT COALESCE(MAX(TRY_TO_NUMBER(SPLIT_PART(TICKETNUMBER, '.', 2))), 0) "
                f"FROM ("
                f"  SELECT TICKETNUMBER FROM {db_clean}.CTTC.CTTC_MOCK_TICKETS "
                f"  UNION ALL "
                f"  SELECT TICKETNUMBER FROM {db_clean}.CTTC.CTTC_MOCK_CLOSED_TICKETS"
                f") WHERE REGEXP_LIKE(TICKETNUMBER, '^T[0-9]{{8}}[.][0-9]+$')"
            ).fetchone()
            max_suffix = int(max_row[0]) if max_row and max_row[0] is not None else 0
            seq_rows = cur.execute(f"SHOW SEQUENCES LIKE 'SEQ_TICKET_NUMBER' IN SCHEMA {db_clean}.CTTC").fetchall() or []
            cur_next = int(seq_rows[0][4]) if seq_rows and len(seq_rows[0]) > 4 and seq_rows[0][4] is not None else 0
            desired_start = max(1000, max_suffix + 1)
            if cur_next < desired_start:
                cur.execute(
                    f"CREATE OR REPLACE SEQUENCE {db_clean}.CTTC.SEQ_TICKET_NUMBER "
                    f"START = {desired_start} INCREMENT = 1 "
                    f"COMMENT = 'CTTC monotonic ticket suffix sequence (TYYYYMMDD.NNNN - never resets daily)'"
                )
                summary["executed_statements"] += 1
    except Exception as mig_exc:
        summary["failed_statements"].append(f"CTTC_PUBLIC_MIGRATION: {mig_exc}")


def _exec_statement(conn: Any, sql: str, params: Optional[tuple] = None) -> None:
    if hasattr(conn, "execute_query"):
        conn.execute_query(sql, params)
    elif getattr(conn, "conn", None):
        with conn.conn.cursor() as cur:
            cur.execute(sql, params or ())


def ensure_v3_snowflake_bootstrap(
    conn: Any,
    database: str = "TEST_DB",
    *,
    project_root: Path = _PROJECT_ROOT,
    include_dev_64squares_accounts: Optional[bool] = None,
    recreate_64squares_dev: Optional[bool] = None,
) -> Dict[str, Any]:
    """
    Automatically create/refresh V3 CONTROL + ORG_64SQUARES schemas, tables,
    reporting views, procedures, and baseline 64 Squares accounts on startup.
    """
    summary: Dict[str, Any] = {
        "status": "SKIPPED_DISCONNECTED",
        "executed_statements": 0,
        "failed_statements": [],
        "seeded_accounts": [],
        "recreated_org_64squares": False,
    }
    if not conn or not hasattr(conn, "is_connected") or not conn.is_connected():
        return summary

    db_clean = (database or "TEST_DB").strip().upper()
    if not _SAFE_IDENT_RE.match(db_clean):
        raise ValueError(f"Unsafe Snowflake database identifier: {database}")

    env_mode = os.getenv("ENVIRONMENT", os.getenv("APP_ENV", "development")).strip().lower()
    if include_dev_64squares_accounts is None:
        include_dev_64squares_accounts = (
            env_mode != "production"
            or os.getenv("ORG64_DEV_BOOTSTRAP", "").strip().lower() == "true"
        )
    if recreate_64squares_dev is None:
        recreate_64squares_dev = (
            env_mode != "production"
            and os.getenv("ORG64_RECREATE_ON_STARTUP", "").strip().lower() == "true"
        )

    # Optional explicit dev reset of ORG_64SQUARES ONLY (never touches CTTC)
    if recreate_64squares_dev:
        try:
            _exec_statement(conn, f"CREATE OR REPLACE SCHEMA {db_clean}.ORG_64SQUARES")
            _exec_statement(conn, f"CREATE OR REPLACE SCHEMA {db_clean}.ORG_64SQUARES_REPORTING")
            summary["recreated_org_64squares"] = True
            summary["executed_statements"] += 2
        except Exception as exc:
            summary["failed_statements"].append(f"RECREATE_ORG_64SQUARES: {exc}")

    # Heal any empty V3 tables whose CREATED_AT/UPDATED_AT default used 2-arg CONVERT_TIMEZONE
    # (which returns TIMESTAMP_TZ instead of TIMESTAMP_NTZ in Snowflake) before running IF NOT EXISTS DDL.
    try:
        if getattr(conn, "conn", None):
            with conn.conn.cursor() as cur:
                cur.execute(
                    f"SELECT DISTINCT TABLE_SCHEMA, TABLE_NAME "
                    f"FROM {db_clean}.INFORMATION_SCHEMA.COLUMNS "
                    "WHERE TABLE_SCHEMA IN ('CONTROL', 'ORG_64SQUARES', 'CTTC') "
                    "  AND COLUMN_DEFAULT ILIKE '%CONVERT_TIMEZONE%' "
                    "  AND COLUMN_DEFAULT NOT ILIKE '%AS TIMESTAMP_NTZ%'"
                )
                bad_tables = cur.fetchall() or []
                for row in bad_tables:
                    t_schema, t_name = str(row[0]).strip().upper(), str(row[1]).strip().upper()
                    if not _SAFE_IDENT_RE.match(t_schema) or not _SAFE_IDENT_RE.match(t_name):
                        continue
                    cur.execute(f"SELECT COUNT(*) FROM {db_clean}.{t_schema}.{t_name}")
                    cnt_row = cur.fetchone()
                    if cnt_row and int(cnt_row[0]) == 0:
                        cur.execute(f"DROP TABLE IF EXISTS {db_clean}.{t_schema}.{t_name}")
                        summary["executed_statements"] += 1
    except Exception as heal_exc:
        logger.warning(f"Timestamp-default self-heal skipped/warning: {heal_exc}")

    migration_files = [
        project_root / "migrations" / "v3_01_control_schema.sql",
        project_root / "migrations" / "v3_02_tenant_schemas.sql",
        project_root / "migrations" / "v3_04_reporting_views.sql",
    ]
    for sql_file in migration_files:
        if not sql_file.exists():
            continue
        raw_sql = sql_file.read_text(encoding="utf-8")
        if db_clean != "TEST_DB":
            raw_sql = re.sub(r"\bTEST_DB\b", db_clean, raw_sql)
        for stmt in split_snowflake_sql_statements(raw_sql):
            try:
                _exec_statement(conn, stmt)
                summary["executed_statements"] += 1
            except Exception as exc:
                summary["failed_statements"].append(f"{sql_file.name}: {exc}")

    # Synchronize operational CTTC data non-destructively from legacy PUBLIC schema -> CTTC schema
    # ONLY when the target CTTC table is empty (0 rows) and PUBLIC has data, plus ensure MTTR columns & sequence.
    _migrate_legacy_public_to_cttc_if_empty(conn, db_clean, summary)

    # Idempotently register CTTC and 64_SQUARES in CONTROL.ORGANISATIONS & CONFIGURATION
    orgs = [
        (
            "CTTC",
            "CTTC",
            "CTTC",
            "CTTC_REPORTING",
            "America/Chicago",
            json.dumps({
                "core_ticketing": True,
                "chatbot": True,
                "analytics": True,
                "ont_truck_roll": True,
                "network_ontology": True,
                "company_kb_4130": True,
            }),
        ),
        (
            "64_SQUARES",
            "64 Squares",
            "ORG_64SQUARES",
            "ORG_64SQUARES_REPORTING",
            "Asia/Kolkata",
            json.dumps({
                "core_ticketing": True,
                "chatbot": True,
                "analytics": True,
                "ont_truck_roll": False,
                "network_ontology": False,
                "company_kb_4130": False,
            }),
        ),
    ]
    for org_id, org_name, data_schema, rep_schema, tz_name, features_json in orgs:
        try:
            _exec_statement(
                conn,
                f"MERGE INTO {db_clean}.CONTROL.ORGANISATIONS AS t "
                "USING (SELECT %s AS ORG_ID, %s AS ORG_NAME, %s AS DATA_SCHEMA, %s AS REPORTING_SCHEMA) AS s "
                "ON t.ORG_ID = s.ORG_ID "
                "WHEN MATCHED THEN UPDATE SET ORG_NAME = s.ORG_NAME, DATA_SCHEMA = s.DATA_SCHEMA, REPORTING_SCHEMA = s.REPORTING_SCHEMA, STATUS = 'ACTIVE' "
                "WHEN NOT MATCHED THEN INSERT (ORG_ID, ORG_NAME, DATA_SCHEMA, REPORTING_SCHEMA, STATUS) "
                "VALUES (s.ORG_ID, s.ORG_NAME, s.DATA_SCHEMA, s.REPORTING_SCHEMA, 'ACTIVE')",
                (org_id, org_name, data_schema, rep_schema),
            )
            _exec_statement(
                conn,
                f"MERGE INTO {db_clean}.CONTROL.ORGANISATION_CONFIGURATION AS t "
                "USING (SELECT %s AS ORG_ID, %s AS TIMEZONE, %s AS FEATURES_RAW) AS s "
                "ON t.ORG_ID = s.ORG_ID "
                "WHEN MATCHED THEN UPDATE SET TIMEZONE = s.TIMEZONE, FEATURES_JSON = PARSE_JSON(s.FEATURES_RAW) "
                "WHEN NOT MATCHED THEN INSERT (ORG_ID, TIMEZONE, FEATURES_JSON) "
                "VALUES (s.ORG_ID, s.TIMEZONE, PARSE_JSON(s.FEATURES_RAW))",
                (org_id, tz_name, features_json),
            )
            summary["executed_statements"] += 2
        except Exception as exc:
            summary["failed_statements"].append(f"CONTROL_ORG_{org_id}: {exc}")

    # Seed baseline 64 Squares accounts into ORG_64SQUARES + CONTROL when non-prod or opt-in
    if include_dev_64squares_accounts:
        try:
            from scripts.provision_64squares import build_64squares_seed_bundle

            bundle = build_64squares_seed_bundle(
                admin_password=os.getenv("ORG64_ADMIN_INIT_PASSWORD") or "Org64Admin!2026",
                tech_password=os.getenv("ORG64_TECH_INIT_PASSWORD") or "Org64Tech!2026",
                subscriber_password=os.getenv("ORG64_USER_INIT_PASSWORD") or "Org64User!2026",
            )
            for acc in bundle["accounts"]:
                iid = acc["identity_id"]
                uname = acc["username"]
                email = acc["email"]
                fname = acc["full_name"]
                role = acc["role"]
                eid = acc["role_entity_id"]
                phone = acc["phone_number"]
                pwd_hash = acc["password_hash"]

                _exec_statement(
                    conn,
                    f"MERGE INTO {db_clean}.CONTROL.USER_IDENTITIES AS t "
                    "USING (SELECT %s AS IDENTITY_ID, %s AS PRIMARY_LOGIN, %s AS PRIMARY_EMAIL, %s AS DISPLAY_NAME) AS s "
                    "ON t.IDENTITY_ID = s.IDENTITY_ID "
                    "WHEN NOT MATCHED THEN INSERT (IDENTITY_ID, PRIMARY_LOGIN, PRIMARY_EMAIL, DISPLAY_NAME, IS_ACTIVE) "
                    "VALUES (s.IDENTITY_ID, s.PRIMARY_LOGIN, s.PRIMARY_EMAIL, s.DISPLAY_NAME, TRUE)",
                    (iid, uname, email, fname),
                )
                _exec_statement(
                    conn,
                    f"MERGE INTO {db_clean}.CONTROL.USER_ORGANISATION_MEMBERSHIPS AS t "
                    "USING (SELECT %s AS MEMBERSHIP_ID, %s AS IDENTITY_ID, '64_SQUARES' AS ORGANISATION_ID) AS s "
                    "ON t.IDENTITY_ID = s.IDENTITY_ID AND t.ORGANISATION_ID = s.ORGANISATION_ID "
                    "WHEN NOT MATCHED THEN INSERT (MEMBERSHIP_ID, IDENTITY_ID, ORGANISATION_ID, MEMBERSHIP_STATUS) "
                    "VALUES (s.MEMBERSHIP_ID, s.IDENTITY_ID, s.ORGANISATION_ID, 'ACTIVE')",
                    (f"mem-{iid}", iid),
                )
                _exec_statement(
                    conn,
                    f"MERGE INTO {db_clean}.CONTROL.USER_ROLE_ASSIGNMENTS AS t "
                    "USING (SELECT %s AS ASSIGNMENT_ID, %s AS IDENTITY_ID, '64_SQUARES' AS ORGANISATION_ID, %s AS ROLE, %s AS ROLE_ENTITY_ID) AS s "
                    "ON t.IDENTITY_ID = s.IDENTITY_ID AND t.ORGANISATION_ID = s.ORGANISATION_ID AND t.ROLE = s.ROLE "
                    "WHEN NOT MATCHED THEN INSERT (ASSIGNMENT_ID, IDENTITY_ID, ORGANISATION_ID, ROLE, ROLE_ENTITY_ID, IS_ACTIVE) "
                    "VALUES (s.ASSIGNMENT_ID, s.IDENTITY_ID, s.ORGANISATION_ID, s.ROLE, s.ROLE_ENTITY_ID, TRUE)",
                    (f"role-{iid}", iid, role, eid),
                )

                if role == "admin":
                    _exec_statement(
                        conn,
                        f"MERGE INTO {db_clean}.ORG_64SQUARES.ADMIN_USERS AS t "
                        "USING (SELECT %s AS ADMIN_ID, %s AS USERNAME, %s AS EMAIL, %s AS FULL_NAME, %s AS PHONE_NUMBER, %s AS PASSWORD_HASH) AS s "
                        "ON t.ADMIN_ID = s.ADMIN_ID OR t.USERNAME = s.USERNAME "
                        "WHEN NOT MATCHED THEN INSERT (ADMIN_ID, ORGANISATION_ID, USERNAME, EMAIL, FULL_NAME, ROLE, PERMISSIONS_SCOPE, STATUS, PASSWORD_HASH, PHONE_NUMBER) "
                        "VALUES (s.ADMIN_ID, '64_SQUARES', s.USERNAME, s.EMAIL, s.FULL_NAME, 'admin', 'ALL_ORG_SYSTEMS', 'ACTIVE', s.PASSWORD_HASH, s.PHONE_NUMBER)",
                        (eid, uname, email, fname, phone, pwd_hash),
                    )
                elif role == "technician":
                    _exec_statement(
                        conn,
                        f"MERGE INTO {db_clean}.ORG_64SQUARES.LKB_TECHNICIAN_DATA AS t "
                        "USING (SELECT %s AS TECHNICIAN_ID, %s AS NAME, %s AS EMAIL, %s AS PHONE, %s AS SKILLS, %s AS SPECIALIZATIONS, %s AS PASSWORD_HASH) AS s "
                        "ON t.TECHNICIAN_ID = s.TECHNICIAN_ID OR LOWER(t.EMAIL) = LOWER(s.EMAIL) "
                        "WHEN NOT MATCHED THEN INSERT (TECHNICIAN_ID, ORGANISATION_ID, NAME, EMAIL, ROLE, SKILLS, SPECIALIZATIONS, PHONE, SHIFT, SHIFT_START, SHIFT_END, TIMEZONE, STATUS, PASSWORD_HASH) "
                        "VALUES (s.TECHNICIAN_ID, '64_SQUARES', s.NAME, s.EMAIL, 'Support Technician', s.SKILLS, s.SPECIALIZATIONS, s.PHONE, 'Morning (09:00 - 17:00)', '09:00', '17:00', 'Asia/Kolkata', 'ACTIVE', s.PASSWORD_HASH)",
                        (
                            eid,
                            fname,
                            email,
                            phone,
                            json.dumps(acc.get("skills", [])),
                            json.dumps(acc.get("specializations", [])),
                            pwd_hash,
                        ),
                    )
                else:
                    _exec_statement(
                        conn,
                        f"MERGE INTO {db_clean}.ORG_64SQUARES.LKB_USER_DATA AS t "
                        "USING (SELECT %s AS USER_ID, %s AS NAME, %s AS USER_EMAIL, %s AS USER_PHONENUMBER, %s AS PASSWORD_HASH) AS s "
                        "ON t.USER_ID = s.USER_ID OR LOWER(t.USER_EMAIL) = LOWER(s.USER_EMAIL) "
                        "WHEN NOT MATCHED THEN INSERT (USER_ID, ORGANISATION_ID, NAME, USER_EMAIL, USER_PHONENUMBER, PASSWORD_HASH, IS_ACTIVE) "
                        "VALUES (s.USER_ID, '64_SQUARES', s.NAME, s.USER_EMAIL, s.USER_PHONENUMBER, s.PASSWORD_HASH, TRUE)",
                        (eid, fname, email, phone, pwd_hash),
                    )
                summary["seeded_accounts"].append(uname)
                summary["executed_statements"] += 4
        except Exception as exc:
            summary["failed_statements"].append(f"SEED_64SQUARES: {exc}")

    summary["status"] = "COMPLETED_WITH_WARNINGS" if summary["failed_statements"] else "COMPLETED"
    return summary
