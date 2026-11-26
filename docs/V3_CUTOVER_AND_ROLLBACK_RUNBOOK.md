# CTTC AutoTask V3 — Snowflake Cutover & Rollback Runbook

## 1. Prerequisites & Pre-Flight Checks (Currently Blocking Live DB Execution)

1. **Keypair Authentication Setup**:
   - Rotate and remove any committed `.gmail_app_password`, `rsa_key.p8`, and `rsa_key.pub` files from Git history (`git rm --cached ...`) and store private keys in OS secret manager / host-only volume (`chmod 600`).
   - Register the rotated `RSA_PUBLIC_KEY` on Snowflake service identities:
     - `SVC_USER_CONTROL`
     - `SVC_USER_CTTC`
     - `SVC_USER_64SQUARES`
     - `SVC_USER_MIGRATOR` (offline/deployment only)
   - Verify live connectivity before cutover:
     ```bash
     python scripts/migrate_cttc_to_v3.py
     ```
     Must confirm `"live_snowflake_connected": true` (resolving prior `390144 (28000): JWT token is invalid` failure).

## 2. Schema Migration & Backfill Sequence (Zero CTTC Disruption)

1. **Dry-Run Reconciliation Audit**:
   ```bash
   python scripts/migrate_cttc_to_v3.py --output-json reports/v3_dryrun_audit.json
   ```
   - Inspect `conflicts`, `unverified_closed_count`, and `recommended_seq_ticket_number_start`.
   - Confirm all existing CTTC accounts (including `AnantL`, `tech_anant`, `admin` with `@64-squares.com` emails) remain mapped to `ORGANISATION_ID = 'CTTC'`.

2. **Apply Idempotent DDL & Backfill**:
   - Run `migrations/v3_01_control_schema.sql` (`CONTROL.ORGANISATIONS`, `USER_IDENTITIES`, `USER_IDENTITY_ALIASES`, `USER_ORG_MEMBERSHIPS`, `USER_ORG_ROLES`, `USER_SESSIONS`, `SECURITY_AUDIT_LOGS`, `AI_AUDIT_LOGS`).
   - Run `migrations/v3_02_tenant_schemas.sql` (`CTTC` additive evolution + `ORG_64SQUARES` fresh isolation tables + per-org `SEQ_TICKET_NUMBER`).
   - Run `migrations/v3_03_rbac_service_identities.sql` (least-privilege grants; runtime identities hold ZERO `CREATE SCHEMA`/`ALTER` or cross-schema `SELECT`).
   - Run `migrations/v3_04_reporting_views.sql` (`CTTC_REPORTING`, `ORG_64SQUARES_REPORTING` PII-redacted / aggregated views).

3. **Seed CTTC Sequence Strictly Above Historical Max**:
   ```sql
   -- Set CTTC.SEQ_TICKET_NUMBER start dynamically above max(NNNN) from active + closed tables
   CREATE OR REPLACE SEQUENCE TEST_DB.CTTC.SEQ_TICKET_NUMBER START = <recommended_seq_ticket_number_start> INCREMENT = 1;
   ```

4. **Provision Fresh 64 Squares Tenant**:
   ```bash
   python scripts/provision_64squares.py --execute --output-json reports/64squares_provisioning.json
   ```

## 3. Cutover Verification Gates

- Existing CTTC login without organisation selector works (`AnantL`, `tech_anant`, `admin`, `T001`).
- CTTC existing tickets, workflows, Cortex resolution, and ONT Truck Roll views remain functional.
- `64 Squares` login routes strictly to `ORG_64SQUARES` and receives `403` on CTTC-only features (`ONT_TRUCK_ROLL`, `COMPANY_KB_4130`).
- New tickets use `SEQ_TICKET_NUMBER.NEXTVAL` and pass cross-tenant SQL tests.
- Historical closed tickets without verified `RESOLVED_AT` remain visible as `unverified_closed_count` without fabricated timestamps.

## 4. Rollback Procedure

1. Keep pre-cutover Snowflake clones (`TEST_DB.CTTC_BACKUP_V2`) created via `CREATE SCHEMA TEST_DB.CTTC_BACKUP_V2 CLONE TEST_DB.CTTC;`.
2. Switch API deployment to maintenance mode, restore previous environment config (`SF_SCHEMA=CTTC`), and revoke newly created `ORG_64SQUARES` API tokens in `CONTROL.USER_SESSIONS`.
3. Never drop `TEST_DB.CTTC` during rollback; any newly created CTTC tickets allocated under V3 `SEQ_TICKET_NUMBER` are forward-compatible (`TYYYYMMDD.NNNN`) and retained intact.
