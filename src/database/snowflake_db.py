"""
Database connection module for TeamLogic-AutoTask application.
Handles Snowflake connections and basic database operations only.
Business logic has been moved to appropriate agent files.
"""

import os
import threading
import snowflake.connector
import re
import json
from typing import List, Dict, Optional
from src.database.tenant_tables import rewrite_org64_table_names


def resolve_private_key_path(explicit: str = None) -> Optional[str]:
    """Return an absolute path to the RSA private key (.p8) for key-pair auth.

    Resolution order:
      1. explicit path passed by the caller
      2. SF_PRIVATE_KEY_PATH / SNOWFLAKE_PRIVATE_KEY_PATH env vars
      3. <project_root>/rsa_key.p8 if it exists

    Relative paths are resolved against the project root (the Autotask/ directory).
    """
    project_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    path = explicit or os.getenv('SF_PRIVATE_KEY_PATH') or os.getenv('SNOWFLAKE_PRIVATE_KEY_PATH') or ''
    path = (path or '').strip()

    if not path:
        fallback = os.path.join(project_root, 'rsa_key.p8')
        return fallback if os.path.exists(fallback) else None

    path = os.path.expanduser(path)
    if not os.path.isabs(path):
        path = os.path.join(project_root, path)
    return path


class SnowflakeConnection:
    """
    Manages Snowflake database connections and basic operations.

    This class is responsible for:
    - Establishing and managing Snowflake connections
    - Executing SQL queries
    - Calling Snowflake Cortex LLM services
    - Connection health checks and reconnection

    Business logic methods have been moved to appropriate agent files:
    - Similarity search methods -> IntakeClassificationAgent
    - Resolution generation -> Future NoteAgent
    - Assignment logic -> AssignmentAgent
    """

    def __init__(self, sf_account: str, sf_user: str, sf_warehouse: str,
                 sf_database: str, sf_schema: str, sf_role: str,
                 sf_password: str = None, sf_authenticator: str = None,
                 sf_passcode: str = None,
                 sf_private_key_file: str = None, sf_private_key_pwd: str = None):
        """
        Initialize Snowflake connection parameters.

        Args:
            sf_account (str): Snowflake account identifier
            sf_user (str): Snowflake username
            sf_warehouse (str): Snowflake warehouse to use
            sf_database (str): Snowflake database to use
            sf_schema (str): Snowflake schema to use
            sf_role (str): Snowflake role to use
            sf_password (str, optional): Password, used only when authenticator is not
                'keypair'/'externalbrowser'. Leave empty when using key-pair auth.
            sf_authenticator (str): 'keypair' (RSA key-pair, no password/TOTP),
                'externalbrowser' for SSO, or 'snowflake'/'username_password_mfa' for
                username/password (+ optional TOTP passcode).
            sf_passcode (str, optional): MFA/TOTP passcode, only needed for password auth.
            sf_private_key_file (str, optional): Path to the PKCS#8 RSA private key (.p8).
            sf_private_key_pwd (str, optional): Passphrase for the private key, if encrypted.
        """
        import os
        self.sf_account = sf_account
        self.sf_user = sf_user
        self.sf_warehouse = sf_warehouse
        self.sf_database = sf_database
        self.sf_schema = sf_schema
        self.sf_role = sf_role
        self.sf_password = sf_password
        self.sf_authenticator = sf_authenticator or os.getenv('SF_AUTHENTICATOR', os.getenv('SNOWFLAKE_AUTHENTICATOR', 'keypair'))
        self.sf_passcode = sf_passcode
        self.sf_private_key_file = resolve_private_key_path(sf_private_key_file)
        self.sf_private_key_pwd = sf_private_key_pwd or os.getenv('SF_PRIVATE_KEY_PWD') or os.getenv('SNOWFLAKE_PRIVATE_KEY_PWD') or None
        self.conn = None
        self._reconnect_lock = threading.Lock()

        self._connect_to_snowflake()

    def _connect_to_snowflake(self):
        """Establishes a connection to Snowflake.

        Authentication modes:
        - 'keypair': RSA key-pair auth (private_key_file). No password, no MFA/TOTP prompts.
        - 'snowflake' / 'username_password_mfa': username/password with optional TOTP passcode.
        - 'externalbrowser': browser SSO.
        """
        try:
            # Determine authenticator
            auth = (self.sf_authenticator or os.getenv('SF_AUTHENTICATOR') or 'keypair').strip().lower()
            if auth in ('keypair', 'key_pair', 'snowflake_jwt', 'jwt', 'rsa'):
                auth = 'keypair'
            if auth not in ('snowflake', 'username_password_mfa', 'externalbrowser', 'keypair'):
                auth = 'keypair'

            # Resolve RSA private key for key-pair authentication
            private_key_file = self.sf_private_key_file or resolve_private_key_path()

            use_keypair = False
            if auth == 'keypair':
                if private_key_file and os.path.exists(private_key_file):
                    use_keypair = True
                elif self.sf_password:
                    # Graceful fallback during migration — key-pair not ready yet.
                    print(f"[WARNING] Key-pair auth configured but private key not found at: {private_key_file}. "
                          f"Falling back to password (MFA may be prompted).")
                # else: no key file and no password → connect will fail below with a clear error.
            elif private_key_file and os.path.exists(private_key_file) and not self.sf_password:
                # Convenience: auto-use key-pair whenever the .p8 key exists and no password set.
                use_keypair = True

            connection_params = {
                'user': self.sf_user,
                'account': self.sf_account,
                'warehouse': self.sf_warehouse,
                'database': self.sf_database,
                'schema': self.sf_schema,
                'role': self.sf_role,
                # All timestamps are stored and compared in UTC, whatever the
                # account/user TIMEZONE default is (Snowflake's is America/Los_Angeles).
                'session_parameters': {'TIMEZONE': 'UTC'},
                # Keep Snowflake master session alive across idle periods (>4h)
                'client_session_keep_alive': True,
            }

            if use_keypair:
                # Key-pair (RSA/JWT) auth — authenticator stays 'snowflake', the connector
                # signs a JWT with private_key_file. No password and no MFA/TOTP required.
                connection_params['authenticator'] = 'snowflake'
                connection_params['private_key_file'] = private_key_file
                if self.sf_private_key_pwd:
                    connection_params['private_key_file_pwd'] = self.sf_private_key_pwd
                auth_label = 'keypair'
            elif auth == 'externalbrowser':
                connection_params['authenticator'] = 'externalbrowser'
                connection_params['client_request_mfa_token'] = True
                connection_params['client_store_temporary_credential'] = True
                auth_label = 'externalbrowser'
            else:
                connection_params['authenticator'] = 'snowflake'
                connection_params['client_request_mfa_token'] = True
                connection_params['client_store_temporary_credential'] = True
                if self.sf_password:
                    connection_params['password'] = self.sf_password
                auth_label = auth or 'snowflake'

                # Passcode for TOTP / MFA
                passcode = self.sf_passcode or os.getenv('SF_PASSCODE') or os.getenv('SNOWFLAKE_PASSCODE')
                if passcode:
                    connection_params['passcode'] = str(passcode).strip()
                else:
                    # Allows passcode appended to password or cached token
                    connection_params['passcode_in_password'] = False

            self.conn = snowflake.connector.connect(**connection_params)
            print(f"[SUCCESS] Connected to Snowflake (authenticator: {auth_label}).")
        except Exception as e:
            error_msg = str(e)
            print(f"[ERROR] Connecting to Snowflake: {e}")

            if "JWT" in error_msg or "retrieval of external token" in error_msg:
                print("[ERROR] Authentication: The JWT signed with your private key was rejected.")
                print("[HINT ] Key-pair auth requires the RSA public key to be registered on the Snowflake user:")
                print("[HINT ]   ALTER USER <user> SET RSA_PUBLIC_KEY='<contents of rsa_key.pub, base64 body only>';")
                print("[HINT ] Run: python scripts/setup_keypair_auth.py --register")
            elif "MFA with TOTP is required" in error_msg:
                print("[MFA] Snowflake MFA required: Enter your 6-digit TOTP code in SF_PASSCODE.")
            elif "Failed to connect to DB" in error_msg:
                print("[ERROR] Connection: Check your network connection and Snowflake account details.")
            elif "Authentication failed" in error_msg:
                print("[ERROR] Authentication: Please check your credentials.")

            self.conn = None

    def _can_auto_reconnect(self) -> bool:
        auth = (self.sf_authenticator or '').strip().lower()
        return auth != 'externalbrowser'

    def reconnect(self):
        """Thread-safe reconnect to Snowflake."""
        with self._reconnect_lock:
            if self.conn:
                try:
                    self.conn.close()
                except Exception:
                    pass
                self.conn = None
            self._connect_to_snowflake()
            return self.conn is not None

    def is_connected(self, auto_reconnect: bool = True) -> bool:
        """Check if the connection is still active, auto-reconnecting if session expired."""
        if self.conn:
            try:
                with self.conn.cursor() as cur:
                    cur.execute("SELECT 1")
                return True
            except Exception:
                pass
        if auto_reconnect and self._can_auto_reconnect():
            print("[INFO] Snowflake session inactive/expired; attempting automatic reconnect...")
            if self.reconnect() and self.conn:
                try:
                    with self.conn.cursor() as cur:
                        cur.execute("SELECT 1")
                    return True
                except Exception:
                    return False
        return False

    @staticmethod
    def _is_connection_error(exc: Exception) -> bool:
        msg = str(exc).lower()
        return any(
            token in msg
            for token in (
                "390114",
                "08003",
                "250001",
                "authentication token has expired",
                "connection is closed",
                "connection aborted",
                "connection reset",
                "unexpected eof",
                "broken pipe",
                "session no longer exists",
            )
        )

    def execute_query(self, query: str, params: Optional[tuple] = None) -> List[Dict]:
        """
        Executes a SQL query on Snowflake and returns the results.
        Automatically reconnects and retries once if the Snowflake session expired or dropped.
        """
        if not self.conn and self._can_auto_reconnect():
            self.reconnect()
        if not self.conn:
            print("Not connected to Snowflake. Please check connection.")
            return []

        query = rewrite_org64_table_names(query)
        for attempt in range(2):
            try:
                with self.conn.cursor(snowflake.connector.DictCursor) as cur:
                    cur.execute(query, params)
                    return cur.fetchall()
            except Exception as e:
                if attempt == 0 and self._can_auto_reconnect() and self._is_connection_error(e):
                    print(f"[INFO] Snowflake connection lost ({e}); reconnecting and retrying query...")
                    if self.reconnect():
                        continue
                print(f"Error executing Snowflake query: {e}")
                return []
        return []

    def call_cortex_llm(self, prompt_text: str, model: str = 'llama3.1-70b', expect_json: bool = True):
        """
        Calls the Snowflake Cortex LLM (CORTEX_COMPLETE) with the given prompt
        using parameterized SQL (never string interpolation on prompt text).
        """
        if not self.conn:
            print("Cannot call LLM: Not connected to Snowflake.")
            return None

        approved_models = {'llama3.1-70b', 'llama3.3-70b', 'mistral-7b', 'snowflake-arctic'}
        if model not in approved_models:
            raise ValueError(f"Unapproved Cortex model: {model}")

        import re
        import json

        query = "SELECT SNOWFLAKE.CORTEX.COMPLETE(%s, %s) AS LLM_RESPONSE"
        print(f"Calling Snowflake Cortex LLM with model: {model}...")
        results = self.execute_query(query, (model, prompt_text))

        if results and len(results) > 0 and 'LLM_RESPONSE' in results[0] and results[0]['LLM_RESPONSE']:
            response_str = results[0]['LLM_RESPONSE']

            if not expect_json:
                # Return raw text response
                return response_str.strip()

            try:
                # Extract JSON block from LLM response
                match = re.search(r'```json\\s*(\\{[\\s\\S]*?\\})\\s*```', response_str)
                if not match:
                    match = re.search(r'```\\s*(\\{[\\s\\S]*?\\})\\s*```', response_str)
                if match:
                    response_str = match.group(1)
                else:
                    # Try to find the first { ... } block
                    match = re.search(r'(\{[\s\S]*\})', response_str)
                    if match:
                        response_str = match.group(1)

                # Clean JSON by removing comments
                response_str = self._clean_json_response(response_str)
                return json.loads(response_str)
            except json.JSONDecodeError as e:
                print(f"Error decoding LLM response JSON: {e}")
                print(f"Raw LLM response: {results[0]['LLM_RESPONSE']}")
                return None
        return None

    def _clean_json_response(self, json_str: str) -> str:
        """
        Clean JSON response by removing comments and fixing common issues.

        Args:
            json_str (str): Raw JSON string that may contain comments

        Returns:
            str: Cleaned JSON string
        """
        # Remove single-line comments (// comment)
        json_str = re.sub(r'//.*?(?=\n|$)', '', json_str)

        # Remove multi-line comments (/* comment */)
        json_str = re.sub(r'/\*.*?\*/', '', json_str, flags=re.DOTALL)

        # Remove trailing commas before closing braces/brackets
        json_str = re.sub(r',\s*([}\]])', r'\1', json_str)

        return json_str.strip()

    def close_connection(self):
        """Close the Snowflake connection."""
        if self.conn:
            self.conn.close()
            print("Snowflake connection closed.")


class TenantSnowflakeRouter:
    """
    Fail-closed Snowflake connection broker separating per-organisation service identities
    (SVC_USER_CONTROL, SVC_USER_CTTC, SVC_USER_64SQUARES) and enforcing schema allowlists.
    """

    _SCHEMA_RE = re.compile(r"^[A-Z][A-Z0-9_]{1,63}$")

    def __init__(self, database: str = "TEST_DB", control_schema: str = "CONTROL"):
        self.database = database
        self.control_schema = control_schema
        self._connections: Dict[str, SnowflakeConnection] = {}
        self._allowed_schemas: Dict[str, str] = {"CTTC": "CTTC", "ORG_64SQUARES": "ORG_64SQUARES"}

    def register_tenant_connection(self, organisation_id: str, schema_name: str, conn: SnowflakeConnection) -> None:
        org_clean = organisation_id.strip().upper()
        schema_clean = schema_name.strip().upper()
        if not self._SCHEMA_RE.match(schema_clean):
            raise ValueError(f"Invalid Snowflake schema identifier: {schema_name}")
        self._allowed_schemas[org_clean] = schema_clean
        self._connections[org_clean] = conn

    def is_connected(self, organisation_id: str) -> bool:
        org_clean = str(organisation_id or "").strip().upper()
        conn = self._connections.get(org_clean)
        return bool(conn and conn.is_connected())

    def _validate_tenant_binding(self, ctx) -> SnowflakeConnection:
        org_clean = ctx.organisation_id.strip().upper()
        schema_clean = ctx.schema.strip().upper()
        if not self._SCHEMA_RE.match(schema_clean):
            raise ValueError("Invalid tenant schema")
        expected = self._allowed_schemas.get(org_clean)
        if expected and expected != schema_clean:
            raise PermissionError(f"Schema '{schema_clean}' does not match registered tenant '{org_clean}'")
        conn = self._connections.get(org_clean)
        if not conn or not conn.is_connected():
            raise ConnectionError(f"Snowflake connection unavailable for organisation '{org_clean}'")
        return conn

    def execute_tenant_query(self, ctx, query: str, params=None) -> List[Dict]:
        conn = self._validate_tenant_binding(ctx)
        # Guard against querying another tenant's schema explicitly in SQL
        disallowed = {s for o, s in self._allowed_schemas.items() if o != ctx.organisation_id.upper()}
        upper_sql = query.upper()
        for other_schema in disallowed:
            if f"{self.database.upper()}.{other_schema}." in upper_sql:
                raise PermissionError(f"Cross-tenant SQL reference blocked: {other_schema}")
        return conn.execute_query(query, params)

    def execute_transaction(self, ctx, statements: List[tuple]) -> None:
        """Execute a sequence of `(sql, params)` atomically inside a Snowflake transaction."""
        conn = self._validate_tenant_binding(ctx)
        raw_conn = conn.conn
        if not raw_conn:
            raise ConnectionError("Snowflake connection unavailable for transaction")
        prev_autocommit = getattr(raw_conn, "autocommit", True)
        try:
            raw_conn.autocommit(False)
            with raw_conn.cursor() as cur:
                for sql, params in statements:
                    cur.execute(sql, params)
            raw_conn.commit()
        except Exception:
            try:
                raw_conn.rollback()
            except Exception:
                pass
            raise
        finally:
            try:
                raw_conn.autocommit(prev_autocommit)
            except Exception:
                pass