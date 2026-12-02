"""
Main intake classification agent that orchestrates all modules.
This is the main class that provides the same interface as the original monolithic code.
"""

import json
import os
import re
import sys
import threading
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional

if hasattr(sys.stdout, 'reconfigure'):
    try:
        sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    except Exception:
        pass
if hasattr(sys.stderr, 'reconfigure'):
    try:
        sys.stderr.reconfigure(encoding='utf-8', errors='replace')
    except Exception:
        pass

from src.database import SnowflakeConnection
from src.data import DataManager
from src.processors import AIProcessor, TicketProcessor
from src.agents.notification_agent import NotificationAgent
from src.agents.assignment_agent import AssignmentAgentIntegration
from src.agents.resolution_agent import ResolutionAgent
from src.services.email_listener import EmailListenerService
from src.services.ticket_counter import SnowflakeTicketNumberAllocator, TicketSequenceError
from config import SF_DATABASE, SF_SCHEMA  # env-driven db/schema used to qualify SQL

# Cross-platform file locking mechanism
try:
    import fcntl
    HAS_FCNTL = True
except ImportError:
    HAS_FCNTL = False
    # Use threading.Lock as fallback for Windows
    _file_locks = {}
    _file_locks_lock = threading.Lock()


def _get_file_lock(filename: str) -> threading.Lock:
    """Get or create a file lock for cross-platform compatibility."""
    with _file_locks_lock:
        if filename not in _file_locks:
            _file_locks[filename] = threading.Lock()
        return _file_locks[filename]


class IntakeClassificationAgent:
    """
    An AI Agent for intake and classification of support tickets using Snowflake Cortex.
    This class orchestrates all the modular components to maintain the same functionality.
    """

    def __init__(self, sf_account: str = None, sf_user: str = None, sf_warehouse: str = None,
                 sf_database: str = None, sf_schema: str = None, sf_role: str = None,
                 data_ref_file: str = 'data/reference_data.txt', db_connection=None,
                 enable_email_monitoring: bool = False, webhook_url: str = "http://localhost:8001/webhooks/gmail/simple",
                 email_check_interval: int = 30):
        """
        Initializes the agent with Snowflake connection details and loads reference data.
        If db_connection is provided, use it; otherwise, create a new one.
        Uses SSO authentication for Snowflake connection.
        
        Args:
            sf_account: Snowflake account
            sf_user: Snowflake user
            sf_warehouse: Snowflake warehouse
            sf_database: Snowflake database
            sf_schema: Snowflake schema
            sf_role: Snowflake role
            data_ref_file: Reference data file path
            db_connection: Existing database connection
            enable_email_monitoring: Whether to start background email monitoring
            webhook_url: Webhook URL for email processing
            email_check_interval: Email check interval in seconds
        """
        if db_connection is not None:
            self.db_connection = db_connection
        else:
            self.db_connection = SnowflakeConnection(
                sf_account, sf_user, sf_warehouse,
                sf_database, sf_schema, sf_role
            )
        
        self.data_manager = DataManager(data_ref_file)
        self.ai_processor = AIProcessor(self.db_connection, self.data_manager.reference_data)
        self.ticket_processor = TicketProcessor(self.data_manager.reference_data)
        self.notification_agent = NotificationAgent(db_connection=self.db_connection)
        self.resolution_agent = ResolutionAgent(db_connection=self.db_connection)
        
        google_calendar_credentials_path = "credentials/google-calendar-credentials.json"
        self.assignment_agent = AssignmentAgentIntegration(
            self.db_connection,
            google_calendar_credentials_path=google_calendar_credentials_path
        )
        
        self.conn = self.db_connection.conn
        self.reference_data = self.data_manager.reference_data
        self.db_router = None
        self.ticket_allocator = SnowflakeTicketNumberAllocator(database=SF_DATABASE)
        
        # Initialize email monitoring service (optional)
        self.email_listener = None
        if enable_email_monitoring:
            try:
                self.email_listener = EmailListenerService(
                    webhook_url=webhook_url,
                    check_interval=email_check_interval
                )
                
                # Start email monitoring in background
                if self.email_listener.start_monitoring():
                    print("[EMAIL] Email monitoring started successfully")
                else:
                    print("[WARN] Email monitoring failed to start - continuing without email integration")
                    self.email_listener = None
            except Exception as e:
                print(f"[ERROR] Failed to initialize email monitoring: {e}")
                print("Continuing without email integration")
                self.email_listener = None
        else:
            print("[INFO] Email monitoring disabled")
        
        print("IntakeClassificationAgent initialized successfully")

    def generate_ticket_number(
        self,
        ticket_data: Dict,
        tenant_context=None,
        idempotency_key: Optional[str] = None,
    ) -> str:
        """
        Generate a unique ticket number in format TYYYYMMDD.NNNN.
        Uses Snowflake SEQUENCE (via SnowflakeTicketNumberAllocator) whenever a
        tenant DB router or Snowflake connection is available, never resetting daily.
        """
        if tenant_context is not None and self.db_router and self.db_router.is_connected(tenant_context.organisation_id):
            alloc = self.ticket_allocator.allocate(
                tenant_context,
                org_timezone=ticket_data.get("org_timezone", "UTC"),
                idempotency_key=idempotency_key,
            )
            ticket_data["ticket_uid"] = alloc.ticket_uid
            return alloc.ticket_number

        if tenant_context is not None and self.db_connection and self.db_connection.is_connected():
            def _fetch_sf_seq(_org_id: str, schema: str) -> int:
                rows = self.db_connection.execute_query(f"SELECT {SF_DATABASE}.{schema}.SEQ_TICKET_NUMBER.NEXTVAL AS NEXT_VAL")
                return int(rows[0]["NEXT_VAL"])

            alloc = self.ticket_allocator.allocate(
                tenant_context,
                org_timezone=ticket_data.get("org_timezone", "UTC"),
                idempotency_key=idempotency_key,
                sequence_fetcher=_fetch_sf_seq,
            )
            ticket_data["ticket_uid"] = alloc.ticket_uid
            return alloc.ticket_number

        if tenant_context is not None and tenant_context.organisation_id.upper() != "CTTC":
            raise TicketSequenceError(
                f"Snowflake SEQUENCE unavailable for organisation '{tenant_context.organisation_id}'"
            )

        now = datetime.now(timezone.utc)  # ticket-number date in UTC, same clock as CREATED_AT
        date_part = now.strftime("%Y%m%d")

        # Get next sequential number for today by checking database (legacy CTTC offline path only)
        sequence_number = self._get_next_sequence_number_for_date(date_part)

        # Generate ticket number: TYYYYMMDD.NNNN
        ticket_number = f"T{date_part}.{sequence_number:04d}"

        # Double-check uniqueness and retry if needed
        max_retries = 10
        for retry in range(max_retries):
            test_ticket_number = f"T{date_part}.{sequence_number + retry:04d}"
            if self._is_ticket_number_unique(test_ticket_number):
                print(f"Generated unique ticket number: {test_ticket_number}")
                return test_ticket_number
            else:
                print(f"Ticket number {test_ticket_number} already exists, trying next...")

        # If all retries failed, use timestamp-based approach
        timestamp_suffix = int(datetime.now().strftime("%H%M%S"))
        fallback_ticket_number = f"T{date_part}.{timestamp_suffix:04d}"
        print(f"Generated fallback ticket number: {fallback_ticket_number}")
        return fallback_ticket_number

    def _get_next_sequence_number_for_date(self, date_part: str) -> int:
        """
        Get the next sequential number for the given date by checking both TICKETS and CTTC_MOCK_CLOSED_TICKETS tables.
        Finds the highest sequence number for today and increments it.

        Args:
            date_part (str): Date in YYYYMMDD format

        Returns:
            int: Next sequential number for the date
        """
        max_attempts = 10

        for attempt in range(max_attempts):
            try:
                query = f"""
                WITH all_tickets AS (
                    SELECT TICKETNUMBER FROM {SF_DATABASE}.{SF_SCHEMA}.CTTC_MOCK_TICKETS WHERE TICKETNUMBER LIKE 'T{date_part}.%'
                    UNION ALL
                    SELECT TICKETNUMBER FROM {SF_DATABASE}.{SF_SCHEMA}.CTTC_MOCK_CLOSED_TICKETS WHERE TICKETNUMBER LIKE 'T{date_part}.%'
                )
                SELECT MAX(CAST(SUBSTRING(TICKETNUMBER, 11, 4) AS INTEGER)) as max_sequence
                FROM all_tickets
                WHERE TICKETNUMBER IS NOT NULL
                """

                result = self.db_connection.execute_query(query)

                if result and len(result) > 0 and result[0]['MAX_SEQUENCE'] is not None:
                    max_sequence = result[0]['MAX_SEQUENCE']
                    next_sequence = max_sequence + 1 + attempt
                    print(f"Found existing tickets for {date_part}, next sequence: {next_sequence}")
                else:
                    next_sequence = 1 + attempt
                    print(f"No existing tickets for {date_part}, starting with sequence: {next_sequence}")

                test_ticket_number = f"T{date_part}.{next_sequence:04d}"
                if self._is_ticket_number_unique(test_ticket_number):
                    return next_sequence
                else:
                    print(f"Ticket number {test_ticket_number} already exists, trying next...")
                    continue

            except Exception as e:
                print(f"Error querying database for sequence number (attempt {attempt + 1}): {e}")

        print("All database attempts failed, falling back to file-based sequence")
        return self._get_next_sequence_number_fallback(date_part)

    def _get_next_sequence_number_fallback(self, date_part: str) -> int:
        """
        Fallback method using file-based sequence tracking with cross-platform file locking.
        Used when database query fails.

        Args:
            date_part (str): Date in YYYYMMDD format

        Returns:
            int: Next sequential number
        """
        sequence_file = "data/ticket_sequence.json"
        max_attempts = 50

        for attempt in range(max_attempts):
            try:
                os.makedirs("data", exist_ok=True)

                # Cross-platform file locking
                file_lock = _get_file_lock(sequence_file) if not HAS_FCNTL else None
                
                if file_lock:
                    file_lock.acquire()

                try:
                    sequence_data = {}
                    if os.path.exists(sequence_file):
                        try:
                            with open(sequence_file, 'r') as f:
                                if HAS_FCNTL:
                                    fcntl.flock(f.fileno(), fcntl.LOCK_SH)
                                sequence_data = json.load(f)
                        except (json.JSONDecodeError, FileNotFoundError):
                            sequence_data = {}

                    current_sequence = sequence_data.get(date_part, 0)
                    next_sequence = current_sequence + 1

                    test_ticket_number = f"T{date_part}.{next_sequence:04d}"
                    if self._is_ticket_number_unique(test_ticket_number):
                        sequence_data[date_part] = next_sequence

                        try:
                            with open(sequence_file, 'w') as f:
                                if HAS_FCNTL:
                                    fcntl.flock(f.fileno(), fcntl.LOCK_EX)
                                json.dump(sequence_data, f, indent=2)
                        except Exception as e:
                            print(f"Warning: Could not save sequence file: {e}")

                        return next_sequence
                    else:
                        sequence_data[date_part] = next_sequence
                        try:
                            with open(sequence_file, 'w') as f:
                                if HAS_FCNTL:
                                    fcntl.flock(f.fileno(), fcntl.LOCK_EX)
                                json.dump(sequence_data, f, indent=2)
                        except Exception as e:
                            print(f"Warning: Could not save sequence file: {e}")

                        print(f"Ticket number {test_ticket_number} already exists, trying next...")
                        continue

                finally:
                    if file_lock:
                        file_lock.release()

            except Exception as e:
                print(f"Error in fallback sequence generation (attempt {attempt + 1}): {e}")

        # If all attempts failed, return a high number based on current time
        fallback_sequence = int(datetime.now().strftime("%H%M%S")) % 9999 + 1
        print(f"All fallback attempts failed, using timestamp-based sequence: {fallback_sequence}")
        return fallback_sequence

    def _is_ticket_unique_locally(self, ticket_number: str) -> bool:
        """Check ticket uniqueness in local files."""
        try:
            if os.path.exists("data/knowledgebase.json"):
                with open("data/knowledgebase.json", "r", encoding="utf-8") as f:
                    kb_data = json.load(f)
                    for item in kb_data:
                        if item.get("new_ticket", {}).get("ticket_number") == ticket_number:
                            return False

            if os.path.exists("data/TICKETS.csv"):
                import csv
                with open("data/TICKETS.csv", "r", encoding="utf-8") as f:
                    reader = csv.DictReader(f)
                    for row in reader:
                        if row.get("TICKETNUMBER") == ticket_number:
                            return False
            return True
        except Exception:
            return True

    def _is_ticket_number_unique(self, ticket_number: str) -> bool:
        """
        Check if a ticket number is unique across both TICKETS and CTTC_MOCK_CLOSED_TICKETS tables.
        """
        if not self.db_connection or not self.db_connection.is_connected():
            return self._is_ticket_unique_locally(ticket_number)

        try:
            # Check both TICKETS and CTTC_MOCK_CLOSED_TICKETS tables
            query = f"""
            SELECT COUNT(*) as count
            FROM (
                SELECT TICKETNUMBER FROM {SF_DATABASE}.{SF_SCHEMA}.CTTC_MOCK_TICKETS WHERE TICKETNUMBER = %s
                UNION ALL
                SELECT TICKETNUMBER FROM {SF_DATABASE}.{SF_SCHEMA}.CTTC_MOCK_CLOSED_TICKETS WHERE TICKETNUMBER = %s
            ) combined
            """

            result = self.db_connection.execute_query(query, (ticket_number, ticket_number))

            if result and len(result) > 0 and 'COUNT' in result[0]:
                count = result[0]['COUNT']
                return count == 0
            else:
                return self._is_ticket_unique_locally(ticket_number)

        except Exception as e:
            return self._is_ticket_unique_locally(ticket_number)

    def extract_metadata(self, title: str, description: str, model: str = 'llama3.1-70b', org_id: str = 'CTTC') -> Optional[Dict]:
        """
        Extracts structured metadata from the ticket title and description using LLM.
        """
        return self.ai_processor.extract_metadata(title, description, model, org_id=org_id)

    def find_similar_tickets(self, title: str, description: str, extracted_metadata: Dict, tenant_context=None) -> List[Dict]:
        """
        Searches the Snowflake database for similar tickets using Snowflake Cortex AI semantic similarity
        strictly within the caller's organisation schema inside SF_DATABASE.
        """
        print("Searching for similar tickets using Snowflake Cortex AI semantic similarity...")

        similar_tickets = self._find_similar_tickets_by_metadata(
            title=title,
            description=description,
            top_n=10,
            tenant_context=tenant_context,
        )

        if similar_tickets:
            print(f"Found {len(similar_tickets)} similar tickets based on semantic similarity")
        else:
            print("No similar tickets found based on semantic similarity")

        return similar_tickets

    def _find_similar_tickets_by_metadata(self, title: str, description: str,
                                       main_issue: str = "", affected_system: str = "",
                                       technical_keywords: str = "", error_messages: str = "",
                                       top_n: int = 10, tenant_context=None) -> List[Dict]:
        """
        Finds similar tickets using Snowflake Cortex AI semantic similarity matching within tenant_context.schema.
        """
        org_id = tenant_context.organisation_id if tenant_context is not None else "CTTC"
        target_schema = tenant_context.schema if tenant_context is not None else SF_SCHEMA
        if not self.db_connection.conn:
            if org_id != "CTTC":
                return []
            print("Not connected to Snowflake. Falling back to local knowledgebase.json...")
            return self._find_similar_tickets_local_kb(title, description, top_n)

        new_ticket_text = f"{title.strip()} {description.strip()}".strip()

        if not new_ticket_text:
            print("No ticket text provided for similarity search.")
            return []

        escaped_ticket_text = new_ticket_text.replace("'", "''")

        query = f"""
        SELECT
            TICKETNUMBER,
            TITLE,
            DESCRIPTION,
            ISSUETYPE,
            SUBISSUETYPE,
            PRIORITY,
            STATUS,
            RESOLUTION,
            VECTOR_COSINE_SIMILARITY(
                SNOWFLAKE.CORTEX.EMBED_TEXT_768(
                    'e5-base-v2',
                    COALESCE(TITLE, '') || ' ' || COALESCE(DESCRIPTION, '')
                ),
                SNOWFLAKE.CORTEX.EMBED_TEXT_768('e5-base-v2', '{escaped_ticket_text}')
            ) AS SIMILARITY_SCORE
        FROM (
            SELECT TICKETNUMBER, TITLE, DESCRIPTION, ISSUETYPE, SUBISSUETYPE, PRIORITY, STATUS, RESOLUTION
            FROM {SF_DATABASE}.{target_schema}.CTTC_MOCK_CLOSED_TICKETS
            WHERE TITLE IS NOT NULL AND DESCRIPTION IS NOT NULL
            UNION ALL
            SELECT TICKETNUMBER, TITLE, DESCRIPTION, ISSUETYPE, SUBISSUETYPE, PRIORITY, STATUS, RESOLUTION
            FROM {SF_DATABASE}.{target_schema}.CTTC_MOCK_TICKETS
            WHERE TITLE IS NOT NULL AND DESCRIPTION IS NOT NULL
        ) combined_tickets
        WHERE TRIM(TITLE) != ''
        AND TRIM(DESCRIPTION) != ''
        AND LENGTH(TRIM(TITLE || ' ' || DESCRIPTION)) > 10
        ORDER BY SIMILARITY_SCORE DESC
        LIMIT {min(top_n, 10)}
        """

        print(f"Searching for top {min(top_n, 10)} semantically similar tickets across active and closed knowledgebase...")
        print(f"New ticket text: '{new_ticket_text[:100]}{'...' if len(new_ticket_text) > 100 else ''}'")

        try:
            results = self.db_connection.execute_query(query)

            if results:
                print(f"Found {len(results)} similar tickets based on semantic similarity")

                # Log similarity scores for debugging
                for i, ticket in enumerate(results[:3]):
                    score = ticket.get('SIMILARITY_SCORE', 'N/A')
                    title_preview = ticket.get('TITLE', 'N/A')[:50]
                    if isinstance(score, (int, float)):
                        print(f"  #{i+1}: Score={score:.4f}, Title='{title_preview}...'")
                    else:
                        print(f"  #{i+1}: Score={score}, Title='{title_preview}...'")

                # Filter results by minimum similarity threshold
                min_similarity_threshold = 0.1
                filtered_results = []

                for ticket in results:
                    score = ticket.get('SIMILARITY_SCORE')
                    if isinstance(score, (int, float)) and score >= min_similarity_threshold:
                        filtered_results.append(ticket)
                    elif not isinstance(score, (int, float)):
                        # Include tickets where score couldn't be calculated
                        filtered_results.append(ticket)

                if filtered_results:
                    print(f"After filtering by similarity threshold ({min_similarity_threshold}): {len(filtered_results)} tickets")
                    return filtered_results
                else:
                    print(f"No tickets met minimum similarity threshold of {min_similarity_threshold}")
                    return self._find_similar_tickets_keyword_fallback(title, description, top_n, tenant_context=tenant_context)
            else:
                print("No similar tickets found using semantic similarity; trying keyword fallback...")
                return self._find_similar_tickets_keyword_fallback(title, description, top_n, tenant_context=tenant_context)

        except Exception as e:
            print(f"Error in semantic similarity search: {e}")
            print("Falling back to keyword-based similarity search...")
            return self._find_similar_tickets_keyword_fallback(title, description, top_n, tenant_context=tenant_context)

    def _find_similar_tickets_keyword_fallback(self, title: str, description: str, top_n: int = 10, tenant_context=None) -> List[Dict]:
        """
        Keyword-based similar-ticket search within caller's schema (local KB fallback is CTTC only).
        """
        org_id = tenant_context.organisation_id if tenant_context is not None else "CTTC"
        target_schema = tenant_context.schema if tenant_context is not None else SF_SCHEMA
        stopwords = {
            "the", "a", "an", "is", "are", "was", "were", "in", "on", "at", "to",
            "for", "of", "and", "or", "with", "my", "it", "this", "that", "not",
            "working", "issue", "problem", "please", "help"
        }
        text = f"{title} {description}".lower()
        words = [w.strip('.,!?"\'') for w in text.split()]
        keywords = [w for w in dict.fromkeys(words) if len(w) > 3 and w not in stopwords][:8]

        if not keywords:
            return self._find_similar_tickets_local_kb(title, description, top_n) if org_id == "CTTC" else []

        escaped_keywords = [kw.replace("'", "''") for kw in keywords]
        conditions = " OR ".join(
            f"TITLE ILIKE '%{kw}%' OR DESCRIPTION ILIKE '%{kw}%'"
            for kw in escaped_keywords
        )
        query = f"""
        SELECT TICKETNUMBER, TITLE, DESCRIPTION, ISSUETYPE, SUBISSUETYPE, PRIORITY, STATUS, RESOLUTION
        FROM (
            SELECT TICKETNUMBER, TITLE, DESCRIPTION, ISSUETYPE, SUBISSUETYPE, PRIORITY, STATUS, RESOLUTION
            FROM {SF_DATABASE}.{target_schema}.CTTC_MOCK_CLOSED_TICKETS
            WHERE TITLE IS NOT NULL AND DESCRIPTION IS NOT NULL
            UNION ALL
            SELECT TICKETNUMBER, TITLE, DESCRIPTION, ISSUETYPE, SUBISSUETYPE, PRIORITY, STATUS, RESOLUTION
            FROM {SF_DATABASE}.{target_schema}.CTTC_MOCK_TICKETS
            WHERE TITLE IS NOT NULL AND DESCRIPTION IS NOT NULL
        ) combined_tickets
        WHERE ({conditions})
        LIMIT {min(top_n, 10)}
        """

        try:
            results = self.db_connection.execute_query(query)
            if results:
                print(f"Keyword fallback found {len(results)} similar tickets in Snowflake")
                return results
            else:
                return self._find_similar_tickets_local_kb(title, description, top_n) if org_id == "CTTC" else []
        except Exception as e:
            print(f"Keyword fallback search query failed: {e}; reading local knowledge base...")
            return self._find_similar_tickets_local_kb(title, description, top_n) if org_id == "CTTC" else []

    def _find_similar_tickets_local_kb(self, title: str, description: str, top_n: int = 10) -> List[Dict]:
        """
        Local semantic/keyword retrieval over data/knowledgebase.json when Snowflake is unavailable or empty.
        """
        kb_path = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "data", "knowledgebase.json")
        if not os.path.exists(kb_path):
            kb_path = "data/knowledgebase.json"

        if not os.path.exists(kb_path):
            return []

        try:
            with open(kb_path, "r", encoding="utf-8") as f:
                kb_data = json.load(f)

            query_tokens = set(re.findall(r'\b[a-zA-Z0-9_-]{3,}\b', f"{title} {description}".lower()))
            scored = []

            for entry in kb_data:
                nt = entry.get("new_ticket", {})
                t_title = str(nt.get("title", ""))
                t_desc = str(nt.get("description", ""))
                t_tokens = set(re.findall(r'\b[a-zA-Z0-9_-]{3,}\b', f"{t_title} {t_desc}".lower()))

                if not t_tokens:
                    continue

                overlap = len(query_tokens & t_tokens)
                if overlap > 0:
                    score = overlap / float(len(query_tokens | t_tokens))
                    cd = nt.get("classified_data", {})
                    def get_f(k, d=""):
                        v = cd.get(k, {})
                        return v.get("Label", v.get("Value", d)) if isinstance(v, dict) else (v or d)

                    scored.append((score, {
                        "TICKETNUMBER": nt.get("ticket_number", ""),
                        "TITLE": t_title,
                        "DESCRIPTION": t_desc,
                        "ISSUETYPE": get_f("ISSUETYPE", "Hardware"),
                        "SUBISSUETYPE": get_f("SUBISSUETYPE", "Workstation"),
                        "PRIORITY": get_f("PRIORITY", nt.get("priority", "Medium")),
                        "STATUS": get_f("STATUS", "Resolved"),
                        "RESOLUTION": nt.get("resolution_note", ""),
                        "SIMILARITY_SCORE": score
                    }))

            scored.sort(key=lambda x: x[0], reverse=True)
            top_matches = [item[1] for item in scored[:top_n]]
            print(f"Local knowledgebase retrieval found {len(top_matches)} relevant tickets")
            return top_matches

        except Exception as e_kb:
            print(f"Error reading local knowledge base for similarity: {e_kb}")
            return []

    def classify_ticket(self, new_ticket_data: Dict, extracted_metadata: Dict,
                       similar_tickets: List[Dict], model: str = 'llama3.1-70b') -> Optional[Dict]:
        """
        Classifies the new ticket based on extracted metadata and similar tickets using LLM.
        """
        return self.ai_processor.classify_ticket(new_ticket_data, extracted_metadata, similar_tickets, model)

    def generate_resolution_note(self, ticket_data: Dict, classified_data: Dict,
                               extracted_metadata: Dict, ticket_number: str = "",
                               similar_tickets: Optional[List[Dict]] = None,
                               org_id: str = "CTTC") -> str:
        """
        Generates a resolution note via the ResolutionAgent (Cortex LLM with
        retry logic and template fallback).
        """
        return self.resolution_agent.generate_resolution(
            ticket_data, classified_data, extracted_metadata, ticket_number,
            similar_tickets=similar_tickets,
            org_id=org_id,
        )

    def process_new_ticket(self, ticket_name: str, ticket_description: str, ticket_title: str,
                          due_date: str, priority_initial: str, user_email: Optional[str] = None,
                          user_id: Optional[str] = None, phone_number: Optional[str] = None,
                          extract_model: str = 'llama3.1-70b', classify_model: str = 'llama3.1-70b',
                          tenant_context=None, idempotency_key: Optional[str] = None) -> Optional[Dict]:
        """
        Orchestrates the entire process for a new incoming ticket.
        Supports optional TenantContext for strict multi-organisation segregation.
        """
        org_id = tenant_context.organisation_id if tenant_context is not None else "CTTC"
        print(f"\n--- Processing New Ticket: '{ticket_title}' (org={org_id}) ---")

        creation_time = datetime.now(timezone.utc).replace(tzinfo=None)
        ticket_date = creation_time.strftime("%Y-%m-%d")
        ticket_time = creation_time.strftime("%H:%M:%S")

        # Ensure due_date is calculated from SLA if not provided
        if not due_date or not str(due_date).strip():
            p_days = {'critical': 1, 'high': 2, 'medium': 5, 'low': 7}.get(str(priority_initial or 'medium').lower(), 5)
            due_date = (creation_time + timedelta(days=p_days)).strftime("%Y-%m-%d")

        user_name_val = ticket_name or user_id or "Customer"
        default_domain_email = "customer@cttc.net" if org_id == "CTTC" else f"requester@{org_id.lower()}.invalid"
        user_email_val = user_email if user_email and user_email.strip() else default_domain_email

        new_ticket_raw = {
            "name": user_name_val,
            "description": ticket_description,
            "title": ticket_title,
            "date": ticket_date,
            "time": ticket_time,
            "due_date": due_date,
            "priority": priority_initial,
            "organisation_id": org_id,
        }

        # Generate unique ticket number (Snowflake SEQUENCE via TenantContext when connected)
        ticket_number = self.generate_ticket_number(
            new_ticket_raw,
            tenant_context=tenant_context,
            idempotency_key=idempotency_key,
        )

        # Extract metadata
        extracted_metadata = self.extract_metadata(ticket_title, ticket_description, model=extract_model, org_id=org_id)
        if not extracted_metadata:
            print("Failed to extract metadata. Aborting ticket processing.")
            return None
        
        print("Extracted Metadata:")
        print(json.dumps(extracted_metadata, indent=2))

        # Find similar tickets using semantic similarity within caller's schema
        similar_tickets = self.find_similar_tickets(
            ticket_title,
            ticket_description,
            extracted_metadata,
            tenant_context=tenant_context,
        )
        if similar_tickets:
            print(f"\nFound {len(similar_tickets)} similar tickets:")
            for i, ticket in enumerate(similar_tickets):
                issue_type_value = ticket.get('ISSUETYPE')
                issue_type_label = self.reference_data.get('issuetype', {}).get(str(issue_type_value)) if issue_type_value is not None else None
                issue_type_display = issue_type_label if issue_type_label else (str(issue_type_value) if issue_type_value is not None else 'N/A')
                priority_label = self.reference_data.get('priority', {}).get(str(ticket.get('PRIORITY')), 'N/A')
                print(f"  {i+1}. Title: {ticket.get('TITLE', 'N/A')}, Type: {issue_type_display}, Priority: {priority_label}")
        else:
            print("\nNo similar tickets found.")

        # Classify ticket
        classified_data = self.classify_ticket(new_ticket_raw, extracted_metadata, similar_tickets, model=classify_model)
        if not classified_data:
            print("Failed to classify ticket. Aborting ticket processing.")
            return None
        
        print("\nClassified Ticket Data:")
        print(json.dumps(classified_data, indent=2))

        # Generate resolution note
        print("\n--- Generating Resolution Note ---")
        resolution_note = self.generate_resolution_note(
            new_ticket_raw, classified_data, extracted_metadata,
            ticket_number=ticket_number, similar_tickets=similar_tickets, org_id=org_id
        )
        print("Generated Resolution Note:")
        try:
            print(resolution_note)
        except Exception:
            try:
                print(str(resolution_note).encode('ascii', errors='replace').decode('ascii'))
            except Exception:
                pass

        # Prepare final ticket data
        final_ticket_data = {
            **new_ticket_raw,
            "ticket_number": ticket_number,
            "user_email": user_email_val,
            "user_id": user_id if user_id and user_id.strip() else user_name_val,
            "phone_number": phone_number if phone_number and phone_number.strip() else "",
            "extracted_metadata": extracted_metadata,
            "classified_data": classified_data,
            "resolution_note": resolution_note,
            "similar_tickets": similar_tickets
        }

        # Process assignment after classification
        print("\n--- Processing Ticket Assignment ---")
        try:
            assignment_result = self.assignment_agent.process_ticket_assignment(
                {"new_ticket": final_ticket_data},
                tenant_context=tenant_context,
            )
            final_ticket_data["assignment_result"] = assignment_result.get("assignment_result", {})
            print("Assignment Result:")
            try:
                print(json.dumps(assignment_result, indent=2))
            except Exception:
                pass
        except Exception as e:
            print(f"❌ Assignment failed: {e}")
            if org_id == "CTTC":
                # Preserve legacy CTTC field technician routing only within CTTC
                issue_l = str(classified_data.get('ISSUETYPE', '')).lower()
                if 'hardware' in issue_l or 'modem' in issue_l:
                    fb_tech = "Aric Rowland"
                    fb_id = "TECH-TR-01"
                    fb_email = "aric.rowland@cttc.net"
                elif 'ont' in issue_l or 'optical' in issue_l:
                    fb_tech = "James Green"
                    fb_id = "TECH-ONT-01"
                    fb_email = "james.green@cttc.net"
                else:
                    fb_tech = "Ray Flores"
                    fb_id = "TECH-ENG-01"
                    fb_email = "ray.flores@cttc.net"

                final_ticket_data["assignment_result"] = {
                    "status": "Assigned",
                    "assigned_technician": fb_tech,
                    "technician_id": fb_id,
                    "technician_email": fb_email,
                    "error": str(e)
                }
            else:
                final_ticket_data["assignment_result"] = {
                    "status": "Unassigned",
                    "assigned_technician": None,
                    "technician_id": None,
                    "technician_email": None,
                    "admin_alert_required": True,
                    "reasoning": f"No eligible {org_id} technician available — manual admin review required",
                    "error": str(e),
                }

        # Send comprehensive notifications asynchronously in background
        def _send_notifications_async():
            try:
                if user_email and user_email.strip() and self.notification_agent:
                    self.notification_agent.send_ticket_confirmation(
                        user_email=user_email,
                        ticket_data=final_ticket_data,
                        ticket_number=ticket_number
                    )
                if self.notification_agent:
                    self.notification_agent.send_assignment_notifications(final_ticket_data)
            except Exception as e_notif:
                print(f"Background notification error: {e_notif}")

        import threading
        threading.Thread(target=_send_notifications_async, daemon=True).start()
        print(f"📧 Notification dispatch launched in background for #{ticket_number}")

        print(f"\n--- Ticket Processing Complete (#{ticket_number}) ---")
        return final_ticket_data

    def start_email_monitoring(self, webhook_url: str = "http://localhost:8001/webhooks/gmail/simple",
                              check_interval: int = 30) -> bool:
        """
        Start email monitoring service if not already running.
        
        Args:
            webhook_url: Webhook URL for email processing
            check_interval: Email check interval in seconds
            
        Returns:
            bool: True if monitoring started successfully
        """
        if self.email_listener and self.email_listener.is_running():
            print("Email monitoring already running")
            return True
        
        try:
            if not self.email_listener:
                self.email_listener = EmailListenerService(
                    webhook_url=webhook_url,
                    check_interval=check_interval
                )
            
            if self.email_listener.start_monitoring():
                print("Email monitoring started successfully")
                return True
            else:
                print("Failed to start email monitoring")
                return False
                
        except Exception as e:
            print(f"Error starting email monitoring: {e}")
            return False

    def stop_email_monitoring(self):
        """
        Stop email monitoring service gracefully.
        """
        if self.email_listener:
            self.email_listener.stop_monitoring()
            print("Email monitoring stopped")
        else:
            print("Email monitoring was not running")

    def get_email_monitoring_status(self) -> Dict:
        """
        Get status of email monitoring service.
        
        Returns:
            Dict: Email monitoring status information
        """
        if self.email_listener:
            return self.email_listener.get_status()
        else:
            return {
                "is_monitoring": False,
                "is_running": False,
                "email_address": None,
                "webhook_url": None,
                "check_interval": None,
                "processed_emails": 0,
                "consecutive_failures": 0,
                "has_app_password": False,
                "connected_to_gmail": False,
                "error": "Email listener not initialized"
            }

    def __del__(self):
        """
        Cleanup when agent is destroyed.
        """
        try:
            if hasattr(self, 'email_listener') and self.email_listener:
                self.email_listener.stop_monitoring()
        except:
            pass