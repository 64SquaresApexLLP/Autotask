"""Tenant-aware Snowflake table name resolver.

- ORG_64SQUARES (LKB): LKB_TICKETS, LKB_CLOSED_TICKETS, LKB_TECHNICIAN_DATA, LKB_USER_DATA
- CTTC / PUBLIC:       CTTC_MOCK_TICKETS, CTTC_MOCK_CLOSED_TICKETS, CTTC_MOCK_TECHNICIAN_DATA, CTTC_MOCK_USER_DATA
"""

import re

_LKB_TABLE_MAP = {
    "CTTC_MOCK_TICKETS": "LKB_TICKETS",
    "CTTC_MOCK_CLOSED_TICKETS": "LKB_CLOSED_TICKETS",
    "CTTC_MOCK_TECHNICIAN_DATA": "LKB_TECHNICIAN_DATA",
    "CTTC_MOCK_USER_DATA": "LKB_USER_DATA",
    "TICKETS": "LKB_TICKETS",
    "CLOSED_TICKETS": "LKB_CLOSED_TICKETS",
    "TECHNICIAN_DATA": "LKB_TECHNICIAN_DATA",
    "USER_DATA": "LKB_USER_DATA",
}

_CTTC_TABLE_MAP = {
    "CTTC_MOCK_TICKETS": "CTTC_MOCK_TICKETS",
    "CTTC_MOCK_CLOSED_TICKETS": "CTTC_MOCK_CLOSED_TICKETS",
    "CTTC_MOCK_TECHNICIAN_DATA": "CTTC_MOCK_TECHNICIAN_DATA",
    "CTTC_MOCK_USER_DATA": "CTTC_MOCK_USER_DATA",
    "TICKETS": "CTTC_MOCK_TICKETS",
    "CLOSED_TICKETS": "CTTC_MOCK_CLOSED_TICKETS",
    "TECHNICIAN_DATA": "CTTC_MOCK_TECHNICIAN_DATA",
    "USER_DATA": "CTTC_MOCK_USER_DATA",
}

_ORG64_REWRITE_PATTERNS = [
    (
        re.compile(r"\b(ORG_64SQUARES)\s*\.\s*CTTC_MOCK_CLOSED_TICKETS\b", re.IGNORECASE),
        r"\1.LKB_CLOSED_TICKETS",
    ),
    (
        re.compile(r"\b(ORG_64SQUARES)\s*\.\s*CTTC_MOCK_TICKETS\b", re.IGNORECASE),
        r"\1.LKB_TICKETS",
    ),
    (
        re.compile(r"\b(ORG_64SQUARES)\s*\.\s*CTTC_MOCK_TECHNICIAN_DATA\b", re.IGNORECASE),
        r"\1.LKB_TECHNICIAN_DATA",
    ),
    (
        re.compile(r"\b(ORG_64SQUARES)\s*\.\s*CTTC_MOCK_USER_DATA\b", re.IGNORECASE),
        r"\1.LKB_USER_DATA",
    ),
]


def tenant_table(schema_name: str, logical_or_legacy_table: str) -> str:
    """Return physical Snowflake table name for the given tenant schema."""
    schema_clean = str(schema_name or "").strip().upper()
    tbl_clean = str(logical_or_legacy_table or "").strip().upper()
    if schema_clean == "ORG_64SQUARES":
        return _LKB_TABLE_MAP.get(tbl_clean, tbl_clean)
    return _CTTC_TABLE_MAP.get(tbl_clean, tbl_clean)


def rewrite_org64_table_names(sql: str) -> str:
    """Rewrite ORG_64SQUARES.CTTC_MOCK_* references to ORG_64SQUARES.LKB_*."""
    if not sql or "ORG_64SQUARES" not in sql.upper():
        return sql
    out = sql
    for pat, repl in _ORG64_REWRITE_PATTERNS:
        out = pat.sub(repl, out)
    return out
