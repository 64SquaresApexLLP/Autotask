# """
# Assignment Agent - Intelligent IT Support Ticket Assignment System

# This module implements an intelligent IT support ticket assignment agent that:
# - Uses Snowflake Cortex LLM for skill inference
# - Integrates with Google Calendar API for availability checking
# - Implements three-tier skill matching classification
# - Follows strict priority hierarchy for technician assignment
# - Provides comprehensive logging and error handling

# Author: AutoTask Integration System
# Date: 2025-07-10
# """

# import json
# import time
# import os
# from datetime import datetime, timedelta, timezone
# from typing import Dict, List, Optional, Tuple
# from dataclasses import dataclass

# # Removed logging configuration - using print statements for clean output

# # Google Calendar API imports
# try:
#     from google.oauth2.credentials import Credentials
#     from google.oauth2 import service_account
#     from googleapiclient.discovery import build
#     from googleapiclient.errors import HttpError
#     GOOGLE_CALENDAR_AVAILABLE = True
# except ImportError:
#     GOOGLE_CALENDAR_AVAILABLE = False
#     print("Google Calendar API libraries not available. Calendar integration disabled.")

# @dataclass
# class TicketData:
#     """Data class for ticket information matching required input format"""
#     ticket_id: str
#     issue: str
#     description: str
#     issue_type: str
#     sub_issue_type: str
#     ticket_category: str
#     priority: str
#     due_date: str
#     user_name: str
#     user_email: str

# @dataclass
# class TechnicianData:
#     """Data class for technician information from SF_DATABASE.SF_SCHEMA.CTTC_MOCK_TECHNICIAN_DATA
#     (max_workload and availability_status removed - availability checked via Google Calendar)"""
#     technician_id: str
#     name: str
#     email: str
#     role: str
#     skills: List[str]
#     current_workload: int
#     specializations: List[str]

# @dataclass
# class SkillAnalysis:
#     """Data class for skill analysis results from Cortex LLM"""
#     required_skills: List[str]
#     complexity_level: int
#     specialized_knowledge: List[str]

# @dataclass
# class SkillMatchResult:
#     """Data class for skill matching results with three-tier classification"""
#     match_percentage: int
#     classification: str  # "Strong", "Mid", "Weak"
#     matched_skills: List[str]
#     missing_skills: List[str]

# @dataclass
# class AssignmentCandidate:
#     """Data class for assignment candidate with all evaluation criteria"""
#     technician: TechnicianData
#     skill_match: SkillMatchResult
#     calendar_available: bool
#     priority_tier: int  # 1-6 based on assignment hierarchy
#     reasoning: str

# class AssignmentError(Exception):
#     """Custom exception for assignment issues"""
#     pass

# class AssignmentAgentIntegration:
#     """
#     Intelligent IT Support Ticket Assignment Agent

#     Implements the complete assignment workflow with:
#     - Snowflake Cortex LLM skill inference
#     - Google Calendar availability checking
#     - Three-tier skill matching classification
#     - Strict priority hierarchy assignment logic
#     """

#     def __init__(self, db_connection, google_calendar_credentials_path: Optional[str] = None):
#         """
#         Initialize the Assignment Agent with database connection and optional Google Calendar integration

#         Args:
#             db_connection: Existing SnowflakeConnection instance from intake agent
#             google_calendar_credentials_path: Path to Google Calendar service account credentials JSON
#         """
#         self.db_connection = db_connection
#         self.max_retries = 3
#         self.retry_delay = 2  # seconds
#         self.google_calendar_credentials_path = google_calendar_credentials_path
#         self.calendar_service = None

#         # Initialize Google Calendar service if credentials provided
#         if GOOGLE_CALENDAR_AVAILABLE and google_calendar_credentials_path:
#             self._initialize_calendar_service()

#         # Fallback skill mapping for when Cortex LLM fails
#         self.fallback_skill_mapping = {
#             'Hardware': ['Hardware Troubleshooting', 'PC Repair', 'Printer Support'],
#             'Software/SaaS': ['Software Installation', 'Application Support', 'Troubleshooting'],
#             'Network': ['Network Troubleshooting', 'Router Configuration', 'WiFi Setup'],
#             'Security': ['Security Analysis', 'Antivirus Support', 'Access Control'],
#             'Database': ['SQL Database', 'Database Administration', 'Data Recovery'],
#             'Email': ['Email Configuration', 'Outlook Support', 'Exchange Server'],
#             'Server': ['Windows Server', 'Linux Server', 'Server Administration']
#         }

#         # Role to issue type mapping for better technician matching
#         self.role_issue_mapping = {
#             'Email': ['Email', 'Outlook', 'Exchange'],
#             'Hardware': ['Hardware', 'PC', 'Printer', 'Device'],
#             'Software': ['Software/SaaS', 'Application', 'Software'],
#             'Network': ['Network', 'WiFi', 'Router', 'Connectivity'],
#             'Security': ['Security', 'Antivirus', 'Threat'],
#             'Database': ['Database', 'SQL', 'Data'],
#             'System Admin': ['Server', 'System', 'Admin'],
#             'IT Support': ['General', 'Support', 'Help Desk']
#         }

#         # Fallback assignment email as specified in requirements
#         self.fallback_email = 'fallback@company.com'

#         # Priority tier definitions for assignment hierarchy (Tiers 4-5 commented out)
#         self.priority_tiers = {
#             1: "Available + Strong match (≥70%)",
#             2: "Available + Mid match (60-69%)",
#             3: "Available + Weak match (<60%)",
#             # 4: "Unavailable + Strong match",  # COMMENTED OUT
#             # 5: "Unavailable + Mid/Weak match",  # COMMENTED OUT
#             6: "Fallback assignment"
#         }

#     def _initialize_calendar_service(self):
#         """Initialize Google Calendar service with service account credentials"""
#         try:
#             if not os.path.exists(self.google_calendar_credentials_path):
#                 print(f"Google Calendar credentials file not found: {self.google_calendar_credentials_path}")
#                 print("Calendar integration disabled. Technician availability will be assumed as available.")
#                 print("To enable calendar integration, place your Google Calendar service account credentials at:")
#                 print(f"  {self.google_calendar_credentials_path}")
#                 return

#             credentials = service_account.Credentials.from_service_account_file(
#                 self.google_calendar_credentials_path,
#                 scopes=['https://www.googleapis.com/auth/calendar.readonly']
#             )
#             self.calendar_service = build('calendar', 'v3', credentials=credentials)
#             print("Google Calendar service initialized successfully")
#         except Exception as e:
#             print(f"Failed to initialize Google Calendar service: {str(e)}")
#             print("Calendar integration disabled. Technician availability will be assumed as available.")
#             self.calendar_service = None

#     # ========================================
#     # REQUIRED MODULAR FUNCTIONS (as specified in requirements)
#     # ========================================

#     def extract_required_skills(self, ticket_data: Dict) -> List[str]:
#         """
#         Extract required skills using Snowflake Cortex LLM

#         Args:
#             ticket_data (Dict): Ticket information with issue_type, sub_issue_type, etc.

#         Returns:
#             List[str]: List of required skills for the ticket
#         """
#         try:
#             ticket = self._validate_ticket_data(ticket_data)
#             skill_analysis = self._analyze_skills_with_cortex(ticket)
#             print(f"Extracted skills for ticket {ticket.ticket_id}: {skill_analysis.required_skills}")
#             return skill_analysis.required_skills
#         except Exception as e:
#             print(f"Error extracting required skills: {str(e)}")
#             # Fallback to basic skill mapping
#             issue_type = ticket_data.get('issue_type', 'General')
#             return self.fallback_skill_mapping.get(issue_type, ['General IT Support'])

#     def get_technician_data(self) -> List[Dict]:
#         """
#         Query Snowflake SF_DATABASE.SF_SCHEMA.CTTC_MOCK_TECHNICIAN_DATA for technician metadata

#         Returns:
#             List[Dict]: List of technician data with all required fields
#         """
#         cursor = None
#         try:
#             if not self.db_connection.conn:
#                 print("No active Snowflake connection available")
#                 return []

#             cursor = self.db_connection.conn.cursor()

#             # Query with all required fields (max_workload and availability_status columns removed)
#             # Availability is now checked dynamically via Google Calendar API
#             query = """
#             SELECT
#                 TECHNICIAN_ID,
#                 NAME,
#                 EMAIL,
#                 ROLE,
#                 SKILLS,
#                 CURRENT_WORKLOAD,
#                 SPECIALIZATIONS
#             FROM SF_DATABASE.SF_SCHEMA.CTTC_MOCK_TECHNICIAN_DATA
#             ORDER BY CURRENT_WORKLOAD ASC, NAME ASC
#             """

#             cursor.execute(query)
#             results = cursor.fetchall()

#             technicians = []
#             for row in results:
#                 try:
#                     # Parse skills - handle both JSON array and comma-separated string formats
#                     skills_raw = str(row[4]) if row[4] else ""
#                     if skills_raw.startswith('[') and skills_raw.endswith(']'):
#                         try:
#                             skills = json.loads(skills_raw)
#                         except json.JSONDecodeError:
#                             skills = [s.strip() for s in skills_raw.strip('[]').replace('"', '').split(',')]
#                     else:
#                         skills = [s.strip() for s in skills_raw.split(',') if s.strip()]

#                     # Parse specializations (now at index 6 since availability_status and max_workload removed)
#                     specializations_raw = str(row[6]) if row[6] else ""
#                     if specializations_raw.startswith('[') and specializations_raw.endswith(']'):
#                         try:
#                             specializations = json.loads(specializations_raw)
#                         except json.JSONDecodeError:
#                             specializations = [s.strip() for s in specializations_raw.strip('[]').replace('"', '').split(',')]
#                     else:
#                         specializations = [s.strip() for s in specializations_raw.split(',') if s.strip()]

#                     technician_dict = {
#                         'technician_id': str(row[0]) if row[0] else '',
#                         'name': str(row[1]) if row[1] else '',
#                         'email': str(row[2]) if row[2] else '',
#                         'role': str(row[3]) if row[3] else '',
#                         'skills': skills,
#                         'current_workload': int(float(row[5])) if row[5] is not None else 0,  # Convert float to int
#                         'specializations': specializations
#                     }
#                     technicians.append(technician_dict)

#                 except Exception as e:
#                     print(f"Error parsing technician data for row {row}: {str(e)}")
#                     continue

#             print(f"Retrieved {len(technicians)} technicians from SF_DATABASE.SF_SCHEMA.CTTC_MOCK_TECHNICIAN_DATA")
#             return technicians

#         except Exception as e:
#             print(f"Error retrieving technician data: {str(e)}")
#             return []
#         finally:
#             if cursor:
#                 cursor.close()

#     def calculate_skill_match(self, required_skills: List[str], technician_skills: List[str]) -> SkillMatchResult:
#         """
#         Calculate skill match with three-tier classification system

#         Args:
#             required_skills (List[str]): Skills required for the ticket
#             technician_skills (List[str]): Skills possessed by the technician

#         Returns:
#             SkillMatchResult: Match result with percentage and classification
#         """
#         if not required_skills:
#             return SkillMatchResult(
#                 match_percentage=50,  # Default score when no specific skills required
#                 classification="Mid",
#                 matched_skills=[],
#                 missing_skills=[]
#             )

#         matched_skills = []
#         missing_skills = []

#         # Calculate exact and partial matches
#         for required_skill in required_skills:
#             skill_matched = False
#             required_lower = required_skill.lower()

#             # Check for exact or partial matches
#             for tech_skill in technician_skills:
#                 tech_lower = tech_skill.lower()
#                 if (required_lower in tech_lower or
#                     tech_lower in required_lower or
#                     required_lower == tech_lower):
#                     matched_skills.append(required_skill)
#                     skill_matched = True
#                     break

#             if not skill_matched:
#                 missing_skills.append(required_skill)

#         # Calculate match percentage
#         match_percentage = int((len(matched_skills) / len(required_skills)) * 100)

#         # Apply three-tier classification as specified in requirements
#         if match_percentage >= 70:
#             classification = "Strong"
#         elif match_percentage >= 60:
#             classification = "Mid"
#         else:
#             classification = "Weak"

#         print(f"Skill match calculation: {match_percentage}% ({classification}) - "
#                     f"Matched: {matched_skills}, Missing: {missing_skills}")

#         return SkillMatchResult(
#             match_percentage=match_percentage,
#             classification=classification,
#             matched_skills=matched_skills,
#             missing_skills=missing_skills
#         )

#     def check_calendar_availability(self, technician_email: str, due_date: str) -> bool:
#         """
#         Check technician availability using Google Calendar API

#         Args:
#             technician_email (str): Email address of the technician
#             due_date (str): Due date of the ticket (ISO format)

#         Returns:
#             bool: True if technician is available before due date, False otherwise
#         """
#         if not GOOGLE_CALENDAR_AVAILABLE or not self.calendar_service:
#             print("Google Calendar integration not available, assuming technician is available")
#             return True

#         try:
#             # Parse due date
#             if isinstance(due_date, str):
#                 try:
#                     due_datetime = datetime.fromisoformat(due_date.replace('Z', '+00:00'))
#                 except ValueError:
#                     # Try parsing different date formats
#                     try:
#                         due_datetime = datetime.strptime(due_date, '%Y-%m-%d')
#                     except ValueError:
#                         print(f"Could not parse due date: {due_date}, assuming available")
#                         return True
#             else:
#                 due_datetime = due_date

#             # Check availability from now until due date
#             from datetime import timezone
#             now = datetime.now(timezone.utc)

#             # Ensure due_datetime is timezone-aware
#             if due_datetime.tzinfo is None:
#                 due_datetime = due_datetime.replace(tzinfo=timezone.utc)

#             if due_datetime <= now:
#                 print(f"Due date {due_date} is in the past, assuming available")
#                 return True

#             # Use Google Calendar freeBusy query as specified in requirements
#             # Format datetime properly for FreeBusy API - ensure UTC timezone
#             if now.tzinfo is None:
#                 now = now.replace(tzinfo=timezone.utc)
#             if due_datetime.tzinfo is None:
#                 due_datetime = due_datetime.replace(tzinfo=timezone.utc)

#             # Convert to proper RFC3339 format for Google Calendar API
#             time_min = now.isoformat().replace('+00:00', 'Z')
#             time_max = due_datetime.isoformat().replace('+00:00', 'Z')

#             freebusy_query = {
#                 'timeMin': time_min,
#                 'timeMax': time_max,
#                 'items': [{'id': technician_email}]
#             }

#             # Execute freeBusy query
#             freebusy_result = self.calendar_service.freebusy().query(body=freebusy_query).execute()

#             # Check if technician has busy periods
#             calendars = freebusy_result.get('calendars', {})
#             technician_calendar = calendars.get(technician_email, {})
#             busy_periods = technician_calendar.get('busy', [])

#             if busy_periods:
#                 print(f"Technician {technician_email} has {len(busy_periods)} busy periods before due date")
#                 # For now, consider unavailable if any busy periods exist
#                 # In production, you might want more sophisticated logic
#                 return False
#             else:
#                 print(f"Technician {technician_email} is available before due date")
#                 return True

#         except HttpError as e:
#             print(f"Google Calendar API error for {technician_email}: {str(e)}")
#             # If calendar check fails, assume available to avoid blocking assignments
#             return True
#         except Exception as e:
#             print(f"Error checking calendar availability for {technician_email}: {str(e)}")
#             return True

#     def select_best_candidate(self, candidates: List[AssignmentCandidate]) -> Optional[AssignmentCandidate]:
#         """
#         Select best candidate using strict priority hierarchy with workload consideration

#         Priority Hierarchy:
#         1. Available + Strong match (≥70%) + Lowest workload
#         2. Available + Mid match (60-69%) + Lowest workload
#         3. Available + Weak match (<60%) + Lowest workload
#         # 4. Unavailable + Strong match  # COMMENTED OUT
#         # 5. Unavailable + Mid/Weak match  # COMMENTED OUT
#         6. Fallback assignment

#         Args:
#             candidates (List[AssignmentCandidate]): List of evaluated candidates (only available ones)

#         Returns:
#             Optional[AssignmentCandidate]: Best candidate or None if fallback needed
#         """
#         if not candidates:
#             print("No candidates provided for selection")
#             return None

#         # Sort candidates by priority tier first, then by current workload (ascending), then by skill match percentage (descending)
#         sorted_candidates = sorted(candidates, key=lambda c: (
#             c.priority_tier,
#             c.technician.current_workload,
#             -c.skill_match.match_percentage
#         ))

#         best_candidate = sorted_candidates[0]

#         # Log assignment decision with reasoning
#         print(f"Selected candidate: {best_candidate.technician.name} "
#                    f"(Tier {best_candidate.priority_tier}: {self.priority_tiers[best_candidate.priority_tier]}, "
#                    f"Current Workload: {best_candidate.technician.current_workload})")
#         print(f"Selection reasoning: {best_candidate.reasoning}")

#         # Log rejected candidates with reasons
#         for candidate in sorted_candidates[1:]:
#             print(f"Rejected candidate: {candidate.technician.name} - "
#                        f"Tier {candidate.priority_tier}, {candidate.skill_match.classification} match "
#                        f"({candidate.skill_match.match_percentage}%), "
#                        f"Available: {candidate.calendar_available}, "
#                        f"Current Workload: {candidate.technician.current_workload}")

#         return best_candidate

#     # ========================================
#     # WORKLOAD MANAGEMENT FUNCTIONS
#     # ========================================

#     def update_technician_workload(self, technician_id: str, increment: int = 1) -> bool:
#         """
#         Update technician workload in the database by incrementing/decrementing the current workload

#         Args:
#             technician_id (str): ID of the technician to update
#             increment (int): Amount to increment workload by (can be negative for decrement)

#         Returns:
#             bool: True if update was successful, False otherwise
#         """
#         cursor = None
#         try:
#             if not self.db_connection.conn:
#                 print("No active Snowflake connection available")
#                 return False

#             cursor = self.db_connection.conn.cursor()

#             # Update the current workload by incrementing it (cast to integer)
#             update_query = """
#             UPDATE SF_DATABASE.SF_SCHEMA.CTTC_MOCK_TECHNICIAN_DATA
#             SET CURRENT_WORKLOAD = CAST(CURRENT_WORKLOAD + %s AS INTEGER)
#             WHERE TECHNICIAN_ID = %s
#             """

#             cursor.execute(update_query, (increment, technician_id))

#             # Check if any rows were affected
#             if cursor.rowcount > 0:
#                 print(f"Successfully updated workload for technician {technician_id} by {increment}")
#                 return True
#             else:
#                 print(f"No technician found with ID {technician_id}")
#                 return False

#         except Exception as e:
#             print(f"Error updating technician workload: {str(e)}")
#             return False
#         finally:
#             if cursor:
#                 cursor.close()

#     def refresh_all_technician_workloads(self) -> Dict[str, int]:
#         """
#         Refresh all technician workloads by counting active tickets assigned to each technician

#         Returns:
#             Dict[str, int]: Dictionary mapping technician email to current workload count
#         """
#         cursor = None
#         try:
#             if not self.db_connection.conn:
#                 print("No active Snowflake connection available")
#                 return {}

#             cursor = self.db_connection.conn.cursor()

#             # Count active tickets per technician
#             count_query = """
#             SELECT
#                 t.EMAIL,
#                 COUNT(tk.TICKETNUMBER) as active_tickets
#             FROM SF_DATABASE.SF_SCHEMA.CTTC_MOCK_TECHNICIAN_DATA t
#             LEFT JOIN SF_DATABASE.SF_SCHEMA.TICKETS tk ON t.EMAIL = tk.TECHNICIANEMAIL
#             WHERE tk.STATUS IS NULL OR tk.STATUS NOT IN ('Closed', 'Resolved', 'Cancelled')
#             GROUP BY t.EMAIL
#             """

#             cursor.execute(count_query)
#             results = cursor.fetchall()

#             workload_summary = {}

#             # Update workloads in the database
#             for row in results:
#                 email = str(row[0]) if row[0] else ''
#                 active_count = int(float(row[1])) if row[1] is not None else 0  # Convert float to int
#                 workload_summary[email] = active_count

#                 # Update the technician's current workload in the database (cast to integer)
#                 update_query = """
#                 UPDATE SF_DATABASE.SF_SCHEMA.CTTC_MOCK_TECHNICIAN_DATA
#                 SET CURRENT_WORKLOAD = CAST(%s AS INTEGER)
#                 WHERE EMAIL = %s
#                 """
#                 cursor.execute(update_query, (active_count, email))

#             print(f"Refreshed workloads for {len(workload_summary)} technicians")
#             return workload_summary

#         except Exception as e:
#             print(f"Error refreshing technician workloads: {str(e)}")
#             return {}
#         finally:
#             if cursor:
#                 cursor.close()

#     def get_technician_current_workload(self, technician_id: str) -> int:
#         """
#         Get the current workload for a specific technician

#         Args:
#             technician_id (str): ID of the technician

#         Returns:
#             int: Current workload count, 0 if technician not found
#         """
#         cursor = None
#         try:
#             if not self.db_connection.conn:
#                 print("No active Snowflake connection available")
#                 return 0

#             cursor = self.db_connection.conn.cursor()

#             query = """
#             SELECT CURRENT_WORKLOAD
#             FROM SF_DATABASE.SF_SCHEMA.CTTC_MOCK_TECHNICIAN_DATA
#             WHERE TECHNICIAN_ID = %s
#             """

#             cursor.execute(query, (technician_id,))
#             result = cursor.fetchone()

#             if result and result[0] is not None:
#                 return int(float(result[0]))  # Convert float to int
#             else:
#                 print(f"No technician found with ID {technician_id}")
#                 return 0

#         except Exception as e:
#             print(f"Error getting technician workload: {str(e)}")
#             return 0
#         finally:
#             if cursor:
#                 cursor.close()

#     def handle_ticket_completion(self, ticket_id: str, technician_email: str) -> bool:
#         """
#         Handle ticket completion by decrementing the assigned technician's workload

#         Args:
#             ticket_id (str): ID of the completed ticket
#             technician_email (str): Email of the technician who completed the ticket

#         Returns:
#             bool: True if workload was successfully decremented, False otherwise
#         """
#         cursor = None
#         try:
#             if not self.db_connection.conn:
#                 print("No active Snowflake connection available")
#                 return False

#             cursor = self.db_connection.conn.cursor()

#             # Get technician ID from email
#             tech_query = """
#             SELECT TECHNICIAN_ID
#             FROM SF_DATABASE.SF_SCHEMA.CTTC_MOCK_TECHNICIAN_DATA
#             WHERE EMAIL = %s
#             """

#             cursor.execute(tech_query, (technician_email,))
#             tech_result = cursor.fetchone()

#             if not tech_result:
#                 print(f"No technician found with email {technician_email}")
#                 return False

#             technician_id = tech_result[0]

#             # Decrement workload (ensure it doesn't go below 0, cast to integer)
#             update_query = """
#             UPDATE SF_DATABASE.SF_SCHEMA.CTTC_MOCK_TECHNICIAN_DATA
#             SET CURRENT_WORKLOAD = CAST(GREATEST(CURRENT_WORKLOAD - 1, 0) AS INTEGER)
#             WHERE TECHNICIAN_ID = %s
#             """

#             cursor.execute(update_query, (technician_id,))

#             if cursor.rowcount > 0:
#                 print(f"Successfully decremented workload for technician {technician_email} "
#                            f"upon completion of ticket {ticket_id}")
#                 return True
#             else:
#                 print(f"Failed to update workload for technician {technician_email}")
#                 return False

#         except Exception as e:
#             print(f"Error handling ticket completion: {str(e)}")
#             return False
#         finally:
#             if cursor:
#                 cursor.close()

#     # ========================================
#     # HELPER FUNCTIONS FOR INTEGRATION
#     # ========================================

#     def map_intake_to_assignment_format(self, intake_output: Dict) -> Dict:
#         """
#         Maps the intake/classification output to the format expected by assignment agent
        
#         Args:
#             intake_output (Dict): Output from intake and classification process
            
#         Returns:
#             Dict: Formatted data for assignment agent
#         """
#         try:
#             new_ticket = intake_output.get('new_ticket', {})
#             classified_data = new_ticket.get('classified_data', {})
            
#             # Map the fields according to the required format
#             assignment_input = {
#                 'ticket_id': new_ticket.get('ticket_number', ''),
#                 'issue': new_ticket.get('description', ''),
#                 'description': new_ticket.get('description', ''),
#                 'issue_type': classified_data.get('ISSUETYPE', {}).get('Label', ''),
#                 'sub_issue_type': classified_data.get('SUBISSUETYPE', {}).get('Label', ''),
#                 'ticket_category': classified_data.get('TICKETCATEGORY', {}).get('Label', ''),
#                 'priority': classified_data.get('PRIORITY', {}).get('Label', ''),
#                 'due_date': new_ticket.get('due_date', ''),
#                 'user_name': new_ticket.get('name', ''),
#                 'user_email': new_ticket.get('user_email', '')
#             }

#             print(f"Mapped intake data to assignment format for ticket: {assignment_input['ticket_id']}")
#             return assignment_input
            
#         except Exception as e:
#             print(f"Error mapping intake data to assignment format: {str(e)}")
#             raise AssignmentError(f"Failed to map intake data: {str(e)}")

#     def _validate_ticket_data(self, ticket_data: Dict) -> TicketData:
#         """
#         Validate and parse incoming ticket data according to required format

#         Args:
#             ticket_data (Dict): Raw ticket data matching required JSON input format

#         Returns:
#             TicketData: Validated ticket data object

#         Raises:
#             ValueError: If required fields are missing or invalid
#         """
#         required_fields = [
#             'ticket_id', 'issue', 'description', 'issue_type', 'sub_issue_type',
#             'ticket_category', 'priority', 'due_date', 'user_name', 'user_email'
#         ]

#         missing_fields = [field for field in required_fields if field not in ticket_data or not ticket_data[field]]
#         if missing_fields:
#             raise ValueError(f"Missing required fields: {', '.join(missing_fields)}")

#         # Validate priority level
#         valid_priorities = ['Low', 'Medium', 'High', 'Critical']
#         if ticket_data['priority'] not in valid_priorities:
#             print(f"Priority '{ticket_data['priority']}' not in standard list, proceeding anyway")

#         return TicketData(
#             ticket_id=str(ticket_data['ticket_id']),
#             issue=str(ticket_data['issue']),
#             description=str(ticket_data['description']),
#             issue_type=str(ticket_data['issue_type']),
#             sub_issue_type=str(ticket_data['sub_issue_type']),
#             ticket_category=str(ticket_data['ticket_category']),
#             priority=str(ticket_data['priority']),
#             due_date=str(ticket_data['due_date']),
#             user_name=str(ticket_data['user_name']),
#             user_email=str(ticket_data['user_email'])
#         )

#     def _analyze_skills_with_cortex(self, ticket: TicketData) -> SkillAnalysis:
#         """
#         Analyze ticket requirements using Snowflake Cortex LLM

#         Args:
#             ticket (TicketData): Validated ticket data

#         Returns:
#             SkillAnalysis: Analysis results with required skills and complexity
#         """
#         cursor = None
#         try:
#             if not self.db_connection.conn:
#                 print("No active Snowflake connection available")
#                 return self._fallback_skill_analysis(ticket)

#             cursor = self.db_connection.conn.cursor()

#             # Construct prompt for Cortex LLM analyzing all required fields
#             prompt = f"""
#             Analyze this IT support ticket and provide:
#             1. Required technical skills (comma-separated list)
#             2. Complexity level (1-5 scale where 1=basic, 5=expert)
#             3. Specialized knowledge areas (comma-separated list)

#             Ticket Details:
#             - Ticket ID: {ticket.ticket_id}
#             - Issue: {ticket.issue}
#             - Description: {ticket.description}
#             - Issue Type: {ticket.issue_type}
#             - Sub Issue Type: {ticket.sub_issue_type}
#             - Ticket Category: {ticket.ticket_category}
#             - Priority: {ticket.priority}

#             Respond in JSON format:
#             {{
#                 "required_skills": ["skill1", "skill2"],
#                 "complexity_level": 3,
#                 "specialized_knowledge": ["area1", "area2"]
#             }}
#             """

#             # Execute Cortex LLM query
#             cortex_query = f"""
#             SELECT SNOWFLAKE.CORTEX.COMPLETE(
#                 'mixtral-8x7b',
#                 '{prompt.replace("'", "''")}'
#             ) as analysis_result
#             """

#             cursor.execute(cortex_query)
#             result = cursor.fetchone()

#             if result and result[0]:
#                 try:
#                     analysis_json = json.loads(result[0])
#                     return SkillAnalysis(
#                         required_skills=analysis_json.get('required_skills', []),
#                         complexity_level=int(analysis_json.get('complexity_level', 3)),
#                         specialized_knowledge=analysis_json.get('specialized_knowledge', [])
#                     )
#                 except (json.JSONDecodeError, ValueError, KeyError) as e:
#                     print(f"Failed to parse Cortex LLM response: {str(e)}")
#                     return self._fallback_skill_analysis(ticket)
#             else:
#                 print("Empty response from Cortex LLM")
#                 return self._fallback_skill_analysis(ticket)

#         except Exception as e:
#             print(f"Error in Cortex skill analysis: {str(e)}")
#             return self._fallback_skill_analysis(ticket)
#         finally:
#             if cursor:
#                 cursor.close()

#     def _fallback_skill_analysis(self, ticket: TicketData) -> SkillAnalysis:
#         """
#         Fallback skill analysis when Cortex LLM fails

#         Args:
#             ticket (TicketData): Validated ticket data

#         Returns:
#             SkillAnalysis: Basic skill analysis based on issue type
#         """
#         print("Using fallback skill analysis")

#         # Map issue type to skills
#         required_skills = self.fallback_skill_mapping.get(ticket.issue_type, ['General IT Support'])

#         # Determine complexity based on priority and issue type
#         complexity_mapping = {
#             'Low': 2,
#             'Medium': 3,
#             'High': 4,
#             'Critical': 5
#         }
#         complexity_level = complexity_mapping.get(ticket.priority, 3)

#         # Basic specialized knowledge
#         specialized_knowledge = [ticket.issue_type] if ticket.issue_type else []

#         return SkillAnalysis(
#             required_skills=required_skills,
#             complexity_level=complexity_level,
#             specialized_knowledge=specialized_knowledge
#         )

#     def _get_available_technicians(self) -> List[TechnicianData]:
#         """
#         Retrieve available technicians using the modular get_technician_data function

#         Returns:
#             List[TechnicianData]: List of available technicians as TechnicianData objects
#         """
#         try:
#             technician_dicts = self.get_technician_data()
#             technicians = []

#             for tech_dict in technician_dicts:
#                 try:
#                     technician = TechnicianData(
#                         technician_id=tech_dict['technician_id'],
#                         name=tech_dict['name'],
#                         email=tech_dict['email'],
#                         role=tech_dict['role'],
#                         skills=tech_dict['skills'],
#                         current_workload=tech_dict['current_workload'],
#                         specializations=tech_dict['specializations']
#                     )
#                     technicians.append(technician)
#                 except Exception as e:
#                     print(f"Error creating TechnicianData object: {str(e)}")
#                     continue

#             print(f"Converted {len(technicians)} technician records to TechnicianData objects")
#             return technicians

#         except Exception as e:
#             print(f"Error retrieving available technicians: {str(e)}")
#             return []

#     def _evaluate_candidates(self, ticket: TicketData, skill_analysis: SkillAnalysis,
#                             technicians: List[TechnicianData]) -> List[AssignmentCandidate]:
#         """
#         Evaluate all technicians and create assignment candidates with priority tiers

#         Args:
#             ticket (TicketData): Validated ticket data
#             skill_analysis (SkillAnalysis): Required skills analysis
#             technicians (List[TechnicianData]): Available technicians

#         Returns:
#             List[AssignmentCandidate]: List of evaluated candidates with priority tiers
#         """
#         candidates = []

#         for technician in technicians:
#             try:
#                 # Calculate skill match using the modular function
#                 skill_match = self.calculate_skill_match(skill_analysis.required_skills, technician.skills)

#                 # Check calendar availability using the modular function
#                 calendar_available = self.check_calendar_availability(technician.email, ticket.due_date)

#                 # FILTER OUT UNAVAILABLE TECHNICIANS - Only consider available ones
#                 if not calendar_available:
#                     print(f"Skipping unavailable technician: {technician.name}")
#                     continue

#                 # Determine priority tier based on availability and skill match
#                 priority_tier = self._determine_priority_tier(calendar_available, skill_match.classification)

#                 # Create reasoning string with workload consideration
#                 reasoning = (f"Technician: {technician.name}, "
#                            f"Skill Match: {skill_match.classification} ({skill_match.match_percentage}%), "
#                            f"Available: {calendar_available}, "
#                            f"Current Workload: {technician.current_workload} tickets, "
#                            f"Matched Skills: {skill_match.matched_skills}, "
#                            f"Priority Tier: {priority_tier}")

#                 candidate = AssignmentCandidate(
#                     technician=technician,
#                     skill_match=skill_match,
#                     calendar_available=calendar_available,
#                     priority_tier=priority_tier,
#                     reasoning=reasoning
#                 )

#                 candidates.append(candidate)

#             except Exception as e:
#                 print(f"Error evaluating technician {technician.name}: {str(e)}")
#                 continue

#         print(f"Evaluated {len(candidates)} candidates for ticket {ticket.ticket_id}")
#         return candidates

#     def _determine_priority_tier(self, calendar_available: bool, skill_classification: str) -> int:
#         """
#         Determine priority tier based on availability and skill match classification

#         Args:
#             calendar_available (bool): Whether technician is available
#             skill_classification (str): "Strong", "Mid", or "Weak"

#         Returns:
#             int: Priority tier (1-6)
#         """
#         if calendar_available:
#             if skill_classification == "Strong":
#                 return 1  # Available + Strong match (≥70%)
#             elif skill_classification == "Mid":
#                 return 2  # Available + Mid match (60-69%)
#             else:  # Weak
#                 return 3  # Available + Weak match (<60%)
#         else:
#             # COMMENTED OUT: Unavailable technicians are not considered for assignment
#             # if skill_classification == "Strong":
#             #     return 4  # Unavailable + Strong match
#             # else:  # Mid or Weak
#             #     return 5  # Unavailable + Mid/Weak match

#             # Skip unavailable technicians - they will be filtered out
#             return 6  # Treat as fallback tier to exclude from selection
#         # Tier 6 (Fallback) is handled separately

#     def _create_assignment_response(self, ticket: TicketData, candidate: Optional[AssignmentCandidate] = None,
#                                    is_fallback: bool = False) -> Dict:
#         """
#         Create the assignment response in the required format

#         Args:
#             ticket (TicketData): Validated ticket data
#             candidate (Optional[AssignmentCandidate]): Selected candidate or None for fallback
#             is_fallback (bool): Whether this is a fallback assignment

#         Returns:
#             Dict: Assignment response matching required output format
#         """
#         current_time = datetime.now()

#         if is_fallback or candidate is None:
#             # Fallback assignment as specified in requirements
#             return {
#                 'assignment_result': {
#                     'ticket_id': ticket.ticket_id,
#                     'assigned_technician': 'Fallback Support',
#                     'technician_email': self.fallback_email,
#                     'assignment_date': current_time.strftime('%Y-%m-%d'),
#                     'assignment_time': current_time.strftime('%H:%M:%S'),
#                     'priority': ticket.priority,
#                     'issue_type': ticket.issue_type,
#                     'sub_issue_type': ticket.sub_issue_type,
#                     'ticket_category': ticket.ticket_category,
#                     'user_name': ticket.user_name,
#                     'user_email': ticket.user_email,
#                     'due_date': ticket.due_date,
#                     'status': 'Assigned (Fallback)',
#                     'assignment_tier': 6,
#                     'skill_match_percentage': 0,
#                     'reasoning': 'No suitable technician found, assigned to fallback'
#                 }
#             }
#         else:
#             # Successful assignment
#             return {
#                 'assignment_result': {
#                     'ticket_id': ticket.ticket_id,
#                     'assigned_technician': candidate.technician.name,
#                     'technician_email': candidate.technician.email,
#                     'technician_id': candidate.technician.technician_id,
#                     'assignment_date': current_time.strftime('%Y-%m-%d'),
#                     'assignment_time': current_time.strftime('%H:%M:%S'),
#                     'priority': ticket.priority,
#                     'issue_type': ticket.issue_type,
#                     'sub_issue_type': ticket.sub_issue_type,
#                     'ticket_category': ticket.ticket_category,
#                     'user_name': ticket.user_name,
#                     'user_email': ticket.user_email,
#                     'due_date': ticket.due_date,
#                     'status': 'Assigned',
#                     'assignment_tier': candidate.priority_tier,
#                     'skill_match_percentage': candidate.skill_match.match_percentage,
#                     'skill_match_classification': candidate.skill_match.classification,
#                     'calendar_available': candidate.calendar_available,
#                     'matched_skills': candidate.skill_match.matched_skills,
#                     'missing_skills': candidate.skill_match.missing_skills,
#                     'reasoning': candidate.reasoning
#                 }
#             }

#     def process_ticket_assignment(self, intake_output: Dict) -> Dict:
#         """
#         Main method to process ticket assignment from intake/classification output

#         Args:
#             intake_output (Dict): Output from intake and classification process

#         Returns:
#             Dict: Assignment result with technician details

#         Raises:
#             AssignmentError: If assignment fails
#         """
#         try:
#             print("Starting ticket assignment process")

#             # Step 1: Map intake output to assignment format
#             assignment_input = self.map_intake_to_assignment_format(intake_output)

#             # Step 2: Validate ticket data
#             ticket = self._validate_ticket_data(assignment_input)
#             print(f"Processing assignment for ticket: {ticket.ticket_id}")

#             # Step 3: Extract required skills using modular function
#             print("Extracting required skills...")
#             skill_analysis = self._analyze_skills_with_cortex(ticket)
#             print(f"Required skills: {skill_analysis.required_skills}, "
#                        f"Complexity: {skill_analysis.complexity_level}")

#             # Step 4: Get available technicians using modular function
#             print("Retrieving available technicians...")
#             technicians = self._get_available_technicians()

#             if not technicians:
#                 print("No available technicians found, proceeding with fallback assignment")
#                 assignment_response = self._create_assignment_response(ticket, None, is_fallback=True)
#                 print(f"Fallback assignment created for ticket {ticket.ticket_id}")
#                 return assignment_response

#             # Step 5: Evaluate all candidates with priority tiers
#             print("Evaluating assignment candidates...")
#             candidates = self._evaluate_candidates(ticket, skill_analysis, technicians)

#             if not candidates:
#                 print("No valid candidates found, proceeding with fallback assignment")
#                 assignment_response = self._create_assignment_response(ticket, None, is_fallback=True)
#                 print(f"Fallback assignment created for ticket {ticket.ticket_id}")
#                 return assignment_response

#             # Step 6: Select best candidate using strict priority hierarchy
#             print("Selecting best candidate using priority hierarchy...")
#             best_candidate = self.select_best_candidate(candidates)

#             if not best_candidate:
#                 print("No suitable candidate selected, proceeding with fallback assignment")
#                 assignment_response = self._create_assignment_response(ticket, None, is_fallback=True)
#                 print(f"Fallback assignment created for ticket {ticket.ticket_id}")
#                 return assignment_response

#             # Step 7: Update technician workload (+1) for successful assignment
#             print("Updating technician workload...")
#             workload_updated = self.update_technician_workload(best_candidate.technician.technician_id, 1)
#             if workload_updated:
#                 print(f"Incremented workload for {best_candidate.technician.name} "
#                            f"from {best_candidate.technician.current_workload} to {best_candidate.technician.current_workload + 1}")
#             else:
#                 print(f"Failed to update workload for {best_candidate.technician.name}")

#             # Step 8: Create and return successful assignment response
#             assignment_response = self._create_assignment_response(ticket, best_candidate)
#             print(f"Successfully assigned ticket {ticket.ticket_id} to {best_candidate.technician.name} "
#                        f"(Tier {best_candidate.priority_tier}: {self.priority_tiers[best_candidate.priority_tier]})")

#             return assignment_response

#         except Exception as e:
#             error_msg = f"Assignment process failed: {str(e)}"
#             print(error_msg)
#             raise AssignmentError(error_msg)

#     # ========================================
#     # PUBLIC INTERFACE FUNCTIONS (as specified in requirements)
#     # ========================================

# def update_technician_workload_by_email(technician_email: str, increment: int, db_connection) -> bool:
#     """
#     Public function to update technician workload by email address

#     Args:
#         technician_email (str): Email of the technician to update
#         increment (int): Amount to increment workload by (can be negative for decrement)
#         db_connection: Snowflake database connection

#     Returns:
#         bool: True if update was successful, False otherwise
#     """
#     agent = AssignmentAgentIntegration(db_connection)

#     cursor = None
#     try:
#         if not db_connection.conn:
#             print("No active Snowflake connection available")
#             return False

#         cursor = db_connection.conn.cursor()

#         # Get technician ID from email
#         tech_query = """
#         SELECT TECHNICIAN_ID
#         FROM SF_DATABASE.SF_SCHEMA.CTTC_MOCK_TECHNICIAN_DATA
#         WHERE EMAIL = %s
#         """

#         cursor.execute(tech_query, (technician_email,))
#         tech_result = cursor.fetchone()

#         if not tech_result:
#             print(f"No technician found with email {technician_email}")
#             return False

#         technician_id = tech_result[0]

#         # Use the agent's method to update workload
#         return agent.update_technician_workload(technician_id, increment)

#     except Exception as e:
#         print(f"Error updating technician workload by email: {str(e)}")
#         return False
#     finally:
#         if cursor:
#             cursor.close()


# def refresh_all_workloads(db_connection) -> Dict[str, int]:
#     """
#     Public function to refresh all technician workloads

#     Args:
#         db_connection: Snowflake database connection

#     Returns:
#         Dict[str, int]: Dictionary mapping technician email to current workload count
#     """
#     agent = AssignmentAgentIntegration(db_connection)
#     return agent.refresh_all_technician_workloads()


# def assign_ticket(ticket_data: Dict, db_connection, google_calendar_credentials_path: Optional[str] = None) -> Dict:
#     """
#     Public function to assign a ticket to a technician using the intelligent assignment system

#     Args:
#         ticket_data (Dict): Ticket data in the required JSON format:
#         {
#             "ticket_id": "TKT-2024-001",
#             "issue": "Email server down",
#             "description": "Users cannot send or receive emails...",
#             "issue_type": "Email",
#             "sub_issue_type": "Exchange",
#             "ticket_category": "Infrastructure",
#             "priority": "Critical",
#             "due_date": "2024-07-15",
#             "user_name": "Jane Doe",
#             "user_email": "jane.doe@company.com"
#         }
#         db_connection: Snowflake database connection
#         google_calendar_credentials_path: Path to Google Calendar service account credentials

#     Returns:
#         Dict: Assignment result with technician details and assignment metadata
#     """
#     agent = AssignmentAgentIntegration(db_connection, google_calendar_credentials_path)

#     # Create a mock intake output format for compatibility
#     mock_intake_output = {
#         'new_ticket': {
#             'ticket_number': ticket_data.get('ticket_id', ''),
#             'description': ticket_data.get('description', ''),
#             'name': ticket_data.get('user_name', ''),
#             'user_email': ticket_data.get('user_email', ''),
#             'due_date': ticket_data.get('due_date', ''),
#             'classified_data': {
#                 'ISSUETYPE': {'Label': ticket_data.get('issue_type', '')},
#                 'SUBISSUETYPE': {'Label': ticket_data.get('sub_issue_type', '')},
#                 'TICKETCATEGORY': {'Label': ticket_data.get('ticket_category', '')},
#                 'PRIORITY': {'Label': ticket_data.get('priority', '')}
#             }
#         }
#     }

#     return agent.process_ticket_assignment(mock_intake_output)


# def test_assignment_agent():
#     """
#     Test function to demonstrate the assignment agent functionality
#     """
#     # Example ticket data matching the required format
#     test_ticket = {
#         'ticket_id': 'TKT-2024-001',
#         'issue': 'Email server down',
#         'description': 'Users cannot send or receive emails. Exchange server appears to be offline.',
#         'issue_type': 'Email',
#         'sub_issue_type': 'Exchange',
#         'ticket_category': 'Infrastructure',
#         'priority': 'Critical',
#         'due_date': '2024-07-15T14:00:00Z',
#         'user_name': 'Jane Doe',
#         'user_email': 'jane.doe@company.com'
#     }

#     print("🎯 Testing Assignment Agent with Required Format")
#     print("=" * 60)
#     print(f"Input Ticket: {test_ticket['ticket_id']}")
#     print(f"Issue: {test_ticket['issue']}")
#     print(f"Priority: {test_ticket['priority']}")
#     print(f"Due Date: {test_ticket['due_date']}")
#     print()

#     try:
#         # Note: This would require actual database connection in real usage
#         print("⚠️  Note: This test requires actual Snowflake database connection")
#         print("📋 Modular Functions Available:")
#         print("   ✅ extract_required_skills()")
#         print("   ✅ get_technician_data()")
#         print("   ✅ calculate_skill_match()")
#         print("   ✅ check_calendar_availability()")
#         print("   ✅ select_best_candidate()")
#         print()
#         print("🔧 Workload Management Functions:")
#         print("   ✅ update_technician_workload() - Increment/decrement workload")
#         print("   ✅ refresh_all_technician_workloads() - Refresh all workloads from active tickets")
#         print("   ✅ get_technician_current_workload() - Get current workload for a technician")
#         print("   ✅ handle_ticket_completion() - Decrement workload when ticket is completed")
#         print("   ✅ update_technician_workload_by_email() - Public function to update by email")
#         print("   ✅ refresh_all_workloads() - Public function to refresh all workloads")
#         print()
#         print("🎯 Assignment Priority Hierarchy with Dynamic Workload Management:")
#         print("   1. Available + Strong match (≥70%) + Lowest workload")
#         print("   2. Available + Mid match (60-69%) + Lowest workload")
#         print("   3. Available + Weak match (<60%) + Lowest workload")
#         print("   # 4. Unavailable + Strong match  # COMMENTED OUT")
#         print("   # 5. Unavailable + Mid/Weak match  # COMMENTED OUT")
#         print("   6. Fallback assignment to fallback@company.com")
#         print()
#         print("⚡ Dynamic Workload Features:")
#         print("   • Workload automatically incremented (+1) when ticket is assigned")
#         print("   • Workload considered in candidate selection (lower workload = higher priority)")
#         print("   • Workload can be decremented when tickets are completed")
#         print("   • Real-time workload refresh from active ticket counts")
#         print()
#         print("✅ Implementation complete with dynamic workload management!")

#     except Exception as e:
#         print(f"❌ Test failed: {str(e)}")


# if __name__ == "__main__":
#     test_assignment_agent()







"""
Assignment Agent - Intelligent IT Support Ticket Assignment System

This module implements an intelligent IT support ticket assignment agent that:
- Uses Snowflake Cortex LLM for skill inference
- Integrates with Google Calendar API for availability checking
- Implements three-tier skill matching classification
- Follows strict priority hierarchy for technician assignment
- Provides comprehensive logging and error handling

Author: AutoTask Integration System
Date: 2025-07-10
"""

import json
import logging
import re
import time
import os
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional, Tuple
from dataclasses import dataclass

from config import SF_DATABASE, SF_SCHEMA  # env-driven db/schema used to qualify SQL
from src.database.tenant_tables import tenant_table

# Configure logging first
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# Google Calendar API imports
try:
    from google.oauth2.credentials import Credentials
    from google.oauth2 import service_account
    from googleapiclient.discovery import build
    from googleapiclient.errors import HttpError
    GOOGLE_CALENDAR_AVAILABLE = True
except ImportError:
    GOOGLE_CALENDAR_AVAILABLE = False
    logger.warning("Google Calendar API libraries not available. Calendar integration disabled.")

@dataclass
class TicketData:
    """Data class for ticket information matching required input format"""
    ticket_id: str
    issue: str
    description: str
    issue_type: str
    sub_issue_type: str
    ticket_category: str
    priority: str
    due_date: str
    user_name: str
    user_email: str

@dataclass
class TechnicianData:
    """Data class for technician information from SF_DATABASE.SF_SCHEMA.CTTC_MOCK_TECHNICIAN_DATA"""
    technician_id: str
    name: str
    email: str
    role: str
    skills: List[str]
    current_workload: int
    specializations: List[str]
    shift_start: str = "09:00"
    shift_end: str = "17:00"
    timezone: str = "America/New_York"
    working_days: Optional[List[str]] = None
    is_on_call: bool = False
    is_on_leave: bool = False

@dataclass
class SkillAnalysis:
    """Data class for skill analysis results from Cortex LLM"""
    required_skills: List[str]
    complexity_level: int
    specialized_knowledge: List[str]
    primary_skill: Optional[str] = None  # the one skill that matters most (one of CTTC_SKILLS)

@dataclass
class SkillMatchResult:
    """Data class for skill matching results with three-tier classification"""
    match_percentage: int
    classification: str  # "Strong", "Mid", "Weak"
    matched_skills: List[str]
    missing_skills: List[str]
    core_score: int = 0  # primary + secondary skill points, before bonuses
    bonus: int = 0       # specialization + role bonus (tie-break only)

@dataclass
class AssignmentCandidate:
    """Data class for assignment candidate with all evaluation criteria"""
    technician: TechnicianData
    skill_match: SkillMatchResult
    calendar_available: bool
    priority_tier: int  # 1-6 based on assignment hierarchy
    reasoning: str

class AssignmentError(Exception):
    """Custom exception for assignment issues"""
    pass

# The CTTC skill catalog. Technician SKILLS in CTTC_MOCK_TECHNICIAN_DATA use exactly these names,
# and ticket skill analysis (Cortex or fallback) is restricted to them so matching is exact.
CTTC_SKILLS = [
    'Optical & Fiber Trunks',
    'Hardware Diagnostics',
    'Core MX960 Architecture',
    'Network Routing & EVPN',
    'Emergency Triage',
]

# Keywords used when Cortex is unavailable to pick the ticket's skills.
CTTC_SKILL_KEYWORDS = {
    'Optical & Fiber Trunks': ['fiber', 'fibre', 'optical', 'los', 'pon', 'gpon', 'ont', 'dbm', 'light level',
                               'attenuation', 'splice', 'splitter', 'drop cable', 'trunk'],
    'Hardware Diagnostics': ['hardware', 'cpe', 'modem', 'router', 'power supply', 'wall wart', 'controller',
                             'wiring', 'phone', 'dial tone', 'device', 'replacement', 'printer', 'cabinet'],
    'Core MX960 Architecture': ['mx960', 'juniper', 'core', 'olt', 'line card', 'chassis', 'backbone',
                                'uplink', '400g', 'zr'],
    'Network Routing & EVPN': ['routing', 'route', 'evpn', 'bgp', 'ospf', 'mpls', 'gateway', 'subnet', 'vlan',
                               'latency', 'jitter', 'packet loss', 'slow', 'speed', 'dns', 'network', 'vpn'],
    'Emergency Triage': ['emergency', 'outage', 'triage', 'alarm', 'monitoring', 'noc', 'offline', 'homes',
                         'customers down', 'critical'],
}

# The LKB (64_SQUARES) skill catalog for Matterhorn and Ontologics development tickets.
LKB_SKILLS = [
    'Matterhorn Platform',
    'Ontologics & Knowledge Graph',
    'UI / Frontend (React)',
    'Backend API (Python / FastAPI)',
    'Data Quality & Pipelines',
    'Analytics & Reporting',
    'Snowflake & SQL',
    'AWS Infrastructure & Cloud',
    'QA & Automated Testing',
    'Performance Optimization',
]

LKB_SKILL_KEYWORDS = {
    'Matterhorn Platform': ['matterhorn', 'workflow', 'module', 'workspace', 'dashboard', 'platform'],
    'Ontologics & Knowledge Graph': ['ontologics', 'ontology', 'knowledge graph', 'entity', 'relationship', 'semantic', 'schema', 'taxonomy', 'graph'],
    'UI / Frontend (React)': ['ui', 'frontend', 'react', 'button', 'modal', 'layout', 'css', 'page', 'render', 'screen', 'dropdown', 'browser'],
    'Backend API (Python / FastAPI)': ['api', 'backend', 'endpoint', 'fastapi', 'python', '500', '404', '401', 'auth', 'cors', 'timeout', 'payload'],
    'Data Quality & Pipelines': ['data quality', 'pipeline', 'etl', 'ingestion', 'validation', 'missing data', 'duplicate', 'sync', 'null'],
    'Analytics & Reporting': ['analytics', 'report', 'chart', 'metric', 'kpi', 'aggregation', 'export', 'csv', 'filter'],
    'Snowflake & SQL': ['snowflake', 'sql', 'query', 'table', 'view', 'sequence', 'database', 'db', 'warehouse'],
    'AWS Infrastructure & Cloud': ['aws', 'ec2', 's3', 'iam', 'vpc', 'cloud', 'infra', 'infrastructure', 'deploy', 'deployment', 'docker', 'nginx', 'ssl', 'port', 'server'],
    'QA & Automated Testing': ['qa', 'test', 'testing', 'regression', 'bug', 'reproduce', 'triage', 'verify', 'verification'],
    'Performance Optimization': ['performance', 'slow', 'latency', 'memory', 'lag', 'freeze', 'load time', 'optimize'],
}

# Points for the skill score. Holding the primary skill alone is a Strong (>=70) match.
PRIMARY_SKILL_POINTS = 70
SECONDARY_SKILL_POINTS = 10
MAX_BONUS_POINTS = 10


def _norm_skill(name: str) -> str:
    return re.sub(r'[^a-z0-9]+', ' ', str(name or '').lower()).strip()


def canonical_skill(name: str, org_id: Optional[str] = None) -> Optional[str]:
    """Map a free-text skill name to the org's canonical skill catalog (CTTC or LKB)."""
    n = _norm_skill(name)
    org_clean = str(org_id or '').strip().upper()
    if org_clean == '64_SQUARES':
        catalog = LKB_SKILLS
    elif org_clean == 'CTTC':
        catalog = CTTC_SKILLS
    else:
        catalog = CTTC_SKILLS + LKB_SKILLS
    for skill in catalog:
        if n == _norm_skill(skill):
            return skill
    return None


def has_keyword(text: str, keyword: str) -> bool:
    """Whole-word / whole-phrase match, so 'ont' does not match 'front' or 'month'."""
    return re.search(r'(?<![a-z0-9])' + re.escape(keyword.lower()) + r'(?![a-z0-9])', text) is not None

class AssignmentAgentIntegration:
    """
    Intelligent IT Support Ticket Assignment Agent

    Implements the complete assignment workflow with:
    - Snowflake Cortex LLM skill inference
    - Google Calendar availability checking
    - Three-tier skill matching classification
    - Strict priority hierarchy assignment logic
    """

    def __init__(self, db_connection, google_calendar_credentials_path: Optional[str] = None):
        """
        Initialize the Assignment Agent with database connection and optional Google Calendar integration

        Args:
            db_connection: Existing SnowflakeConnection instance from intake agent
            google_calendar_credentials_path: Path to Google Calendar service account credentials JSON
        """
        self.db_connection = db_connection
        self.max_retries = 3
        self.retry_delay = 2  # seconds
        self.google_calendar_credentials_path = google_calendar_credentials_path
        self.calendar_service = None
        self._calendar_warning_logged = False
        # Default fallback technician (Ray Flores - Senior Network Engineer)
        self.fallback_technician = "Ray Flores"
        self.fallback_email = "ray.flores@cttc.net"
        self.fallback_technician_id = "TECH-ENG-01"

        # Initialize Google Calendar service if credentials provided
        if GOOGLE_CALENDAR_AVAILABLE and google_calendar_credentials_path:
            self._initialize_calendar_service()

        # Fallback: issue type -> default CTTC skill, used when no ticket keywords match
        self.fallback_skill_mapping = {
            'Hardware': ['Hardware Diagnostics'],
            'Network': ['Network Routing & EVPN'],
            'Telephony': ['Hardware Diagnostics'],
            'Software/SaaS': ['Emergency Triage'],
            'General': ['Emergency Triage'],
        }

        # Role to issue type mapping for better technician matching
        self.role_issue_mapping = {
            'Email': ['Email', 'Outlook', 'Exchange'],
            'Hardware': ['Hardware', 'PC', 'Printer', 'Device'],
            'Software': ['Software/SaaS', 'Application', 'Software'],
            'Network': ['Network', 'WiFi', 'Router', 'Connectivity'],
            'Security': ['Security', 'Antivirus', 'Threat'],
            'Database': ['Database', 'SQL', 'Data'],
            'System Admin': ['Server', 'System', 'Admin'],
            'IT Support': ['General', 'Support', 'Help Desk']
        }

        # Fallback assignment email - should be configured in environment or config
        self.fallback_email = os.getenv('FALLBACK_TECHNICIAN_EMAIL', 'support@company.com')

        # Cortex LLM model configuration (mistral-7b / llama3.1-8b)
        self.cortex_model = os.getenv('CORTEX_LLM_MODEL', 'mistral-7b')

        # Priority tier definitions for assignment hierarchy
        self.priority_tiers = {
            1: "On-Shift + Strong match (≥70%)",
            2: "On-Shift + Mid match (60-69%)",
            3: "On-Shift + Weak match (<60%)",
            4: "Off-Shift / Standby + Strong match",
            5: "Off-Shift / Standby + Mid/Weak match",
            6: "Fallback assignment"
        }

    def _initialize_calendar_service(self):
        """Initialize Google Calendar service with service account credentials"""
        try:
            if not os.path.exists(self.google_calendar_credentials_path):
                logger.warning(f"Google Calendar credentials file not found: {self.google_calendar_credentials_path}")
                logger.info("Calendar integration disabled. Technician availability will be assumed as available.")
                logger.info("To enable calendar integration, place your Google Calendar service account credentials at:")
                logger.info(f"  {self.google_calendar_credentials_path}")
                return

            credentials = service_account.Credentials.from_service_account_file(
                self.google_calendar_credentials_path,
                scopes=['https://www.googleapis.com/auth/calendar.readonly']
            )
            self.calendar_service = build('calendar', 'v3', credentials=credentials)
            logger.info("Google Calendar service initialized successfully")
        except Exception as e:
            logger.error(f"Failed to initialize Google Calendar service: {str(e)}")
            logger.info("Calendar integration disabled. Technician availability will be assumed as available.")
            self.calendar_service = None

    # ========================================
    # REQUIRED MODULAR FUNCTIONS (as specified in requirements)
    # ========================================

    def extract_required_skills(self, ticket_data: Dict) -> List[str]:
        """
        Extract required skills using Snowflake Cortex LLM

        Args:
            ticket_data (Dict): Ticket information with issue_type, sub_issue_type, etc.

        Returns:
            List[str]: List of required skills for the ticket
        """
        try:
            ticket = self._validate_ticket_data(ticket_data)
            skill_analysis = self._analyze_skills_with_cortex(ticket)
            logger.info(f"Extracted skills for ticket {ticket.ticket_id}: {skill_analysis.required_skills}")
            return skill_analysis.required_skills
        except Exception as e:
            logger.error(f"Error extracting required skills: {str(e)}")
            # Fallback to basic skill mapping
            issue_type = ticket_data.get('issue_type', 'General')
            return self.fallback_skill_mapping.get(issue_type, self.fallback_skill_mapping['General'])

    def get_technician_data(self, tenant_context=None) -> List[Dict]:
        """
        Query Snowflake technician table for the given TenantContext (or legacy SF_SCHEMA).
        Non-CTTC organisations never fall back to CTTC local technician CSVs.
        """
        cursor = None
        org_id = tenant_context.organisation_id if tenant_context is not None else "CTTC"
        schema_name = tenant_context.schema if tenant_context is not None else SF_SCHEMA
        try:
            if not self.db_connection or not self.db_connection.conn or not self.db_connection.is_connected():
                if org_id != "CTTC":
                    logger.warning(f"Snowflake DB disconnected for non-CTTC org '{org_id}' — returning empty technician pool")
                    return []
                logger.info("Snowflake DB not connected, loading technicians from local CSV fallback")
                return self._get_fallback_technicians_from_csv()

            cursor = self.db_connection.conn.cursor()

            # Query with all required fields including schedules within tenant schema
            tech_tbl = tenant_table(schema_name, "CTTC_MOCK_TECHNICIAN_DATA")
            query = f"""
            SELECT
                TECHNICIAN_ID,
                NAME,
                EMAIL,
                ROLE,
                SKILLS,
                CURRENT_WORKLOAD,
                SPECIALIZATIONS,
                COALESCE(SHIFT_START, '09:00') as SHIFT_START,
                COALESCE(SHIFT_END, '17:00') as SHIFT_END,
                COALESCE(TIMEZONE, 'America/New_York') as TIMEZONE,
                COALESCE(WORKING_DAYS, '["Monday","Tuesday","Wednesday","Thursday","Friday"]') as WORKING_DAYS,
                COALESCE(IS_ON_CALL, FALSE) as IS_ON_CALL,
                COALESCE(IS_ON_LEAVE, FALSE) as IS_ON_LEAVE
            FROM {SF_DATABASE}.{schema_name}.{tech_tbl}
            WHERE COALESCE(STATUS, 'ACTIVE') = 'ACTIVE'
            ORDER BY CURRENT_WORKLOAD ASC, NAME ASC
            """

            cursor.execute(query)
            results = cursor.fetchall()

            technicians = []
            for row in results:
                try:
                    # Parse skills - handle both JSON array and comma-separated string formats
                    skills_raw = str(row[4]) if row[4] else ""
                    if skills_raw.startswith('[') and skills_raw.endswith(']'):
                        try:
                            skills = json.loads(skills_raw)
                        except json.JSONDecodeError:
                            skills = [s.strip() for s in skills_raw.strip('[]').replace('"', '').split(',')]
                    else:
                        skills = [s.strip() for s in skills_raw.split(',') if s.strip()]

                    # Parse specializations
                    specializations_raw = str(row[6]) if row[6] else ""
                    if specializations_raw.startswith('[') and specializations_raw.endswith(']'):
                        try:
                            specializations = json.loads(specializations_raw)
                        except json.JSONDecodeError:
                            specializations = [s.strip() for s in specializations_raw.strip('[]').replace('"', '').split(',')]
                    else:
                        specializations = [s.strip() for s in specializations_raw.split(',') if s.strip()]

                    # Parse working days
                    days_raw = str(row[10]) if len(row) > 10 and row[10] else ""
                    if days_raw.startswith('[') and days_raw.endswith(']'):
                        try:
                            working_days = json.loads(days_raw)
                        except Exception:
                            working_days = [d.strip() for d in days_raw.strip('[]').replace('"', '').split(',')]
                    else:
                        working_days = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday"]

                    technician_dict = {
                        'technician_id': str(row[0]) if row[0] else '',
                        'name': str(row[1]) if row[1] else '',
                        'email': str(row[2]) if row[2] else '',
                        'role': str(row[3]) if row[3] else '',
                        'skills': skills,
                        'current_workload': int(float(row[5])) if row[5] is not None else 0,
                        'specializations': specializations,
                        'shift_start': str(row[7]) if len(row) > 7 and row[7] else '09:00',
                        'shift_end': str(row[8]) if len(row) > 8 and row[8] else '17:00',
                        'timezone': str(row[9]) if len(row) > 9 and row[9] else 'America/New_York',
                        'working_days': working_days,
                        'is_on_call': bool(row[11]) if len(row) > 11 and row[11] is not None else False,
                        'is_on_leave': bool(row[12]) if len(row) > 12 and row[12] is not None else False
                    }
                    technicians.append(technician_dict)

                except Exception as e:
                    logger.warning(f"Error parsing technician data for row {row}: {str(e)}")
                    continue

            if technicians:
                logger.info(f"Retrieved {len(technicians)} technicians from {SF_DATABASE}.{schema_name}.{tech_tbl} with schedules")
                return technicians
            elif org_id == "CTTC":
                return self._get_fallback_technicians_from_csv()
            return []

        except Exception as e:
            logger.warning(f"Error querying technician table: {str(e)}, falling back to local CSV")
            return self._get_fallback_technicians_from_csv()
        finally:
            if cursor:
                cursor.close()

    def _get_fallback_technicians_from_csv(self) -> List[Dict]:
        """Load technicians from local CSV files when Snowflake is offline."""
        import csv
        base_dir = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        csv_candidates = [
            os.path.join(base_dir, 'data', 'CTTC_MOCK_TECHNICIAN_DATA.csv'),
            os.path.join(base_dir, 'data', 'snowflake_export', 'CTTC_MOCK_TECHNICIAN_DATA.csv'),
            os.path.join(base_dir, 'data', 'technician_dummy_data.csv')
        ]
        technicians = []
        for p in csv_candidates:
            if os.path.exists(p):
                try:
                    with open(p, 'r', encoding='utf-8') as f:
                        reader = csv.DictReader(f)
                        for row in reader:
                            s_raw = row.get('SKILLS') or '[]'
                            try:
                                skills = json.loads(s_raw) if s_raw.startswith('[') else [s.strip() for s in s_raw.split(',') if s.strip()]
                            except Exception:
                                skills = [s.strip() for s in s_raw.strip('[]').replace('"', '').split(',')]

                            spec_raw = row.get('SPECIALIZATIONS') or '[]'
                            try:
                                specs = json.loads(spec_raw) if spec_raw.startswith('[') else [s.strip() for s in spec_raw.split(',') if s.strip()]
                            except Exception:
                                specs = [s.strip() for s in spec_raw.strip('[]').replace('"', '').split(',')]

                            technicians.append({
                                'technician_id': row.get('TECHNICIAN_ID', ''),
                                'name': row.get('NAME', ''),
                                'email': row.get('EMAIL', ''),
                                'role': row.get('ROLE', 'Technician'),
                                'skills': skills,
                                'current_workload': int(row.get('CURRENT_WORKLOAD', 0) or 0),
                                'specializations': specs
                            })
                    if technicians:
                        logger.info(f"Loaded {len(technicians)} technicians from {os.path.basename(p)}")
                        return technicians
                except Exception as e_csv:
                    logger.warning(f"Error loading {p}: {e_csv}")
        return []

    def calculate_skill_match(self, required_skills: List[str], technician_skills: List[str]) -> SkillMatchResult:
        """
        Calculate skill match with enhanced similarity-based matching system

        This method implements intelligent skill matching that considers:
        - Exact matches (100% weight)
        - Partial/substring matches (80% weight)
        - Similarity-based matches using skill synonyms (60% weight)
        - Specialization relevance (40% weight)

        Args:
            required_skills (List[str]): Skills required for the ticket
            technician_skills (List[str]): Skills possessed by the technician

        Returns:
            SkillMatchResult: Match result with percentage and classification
        """
        if not required_skills:
            return SkillMatchResult(
                match_percentage=50,  # Default score when no specific skills required
                classification="Mid",
                matched_skills=[],
                missing_skills=[]
            )

        matched_skills = []
        missing_skills = []
        total_match_score = 0.0

        # Enhanced skill similarity mapping with comprehensive word-level coverage
        skill_similarity_map = {
            # Email related - comprehensive mapping
            'email': ['outlook', 'exchange', 'mail', 'smtp', 'configuration', 'server', 'support'],
            'mail': ['email', 'outlook', 'exchange', 'smtp', 'configuration', 'server'],
            'outlook': ['email', 'exchange', 'mail', 'microsoft', 'support'],
            'exchange': ['email', 'outlook', 'mail', 'server', 'administration', 'microsoft'],
            'smtp': ['email', 'mail', 'server', 'configuration', 'setup'],

            # Network related - comprehensive mapping
            'network': ['wifi', 'router', 'connectivity', 'troubleshooting', 'setup', 'tcp/ip'],
            'wifi': ['network', 'wireless', 'connectivity', 'setup', 'troubleshooting'],
            'router': ['network', 'wifi', 'connectivity', 'configuration', 'problems'],
            'connectivity': ['network', 'wifi', 'router', 'troubleshooting'],
            'tcp/ip': ['network', 'configuration', 'troubleshooting'],

            # Database related - comprehensive mapping
            'database': ['sql', 'mysql', 'administration', 'performance', 'queries'],
            'sql': ['database', 'mysql', 'queries', 'administration'],
            'mysql': ['database', 'sql', 'administration', 'performance'],
            'performance': ['database', 'optimization', 'tuning', 'mysql'],

            # Server related - comprehensive mapping
            'server': ['windows', 'linux', 'administration', 'management', 'system'],
            'windows': ['server', 'microsoft', 'administration', 'system'],
            'linux': ['server', 'unix', 'administration', 'system'],
            'management': ['server', 'administration', 'system'],

            # Hardware related
            'hardware': ['pc', 'computer', 'desktop', 'laptop', 'repair', 'troubleshooting'],
            'pc': ['hardware', 'computer', 'desktop', 'repair'],
            'computer': ['hardware', 'pc', 'desktop', 'repair'],
            'desktop': ['hardware', 'pc', 'computer', 'support'],
            'laptop': ['hardware', 'mobile', 'portable', 'repair'],

            # Software related
            'software': ['application', 'installation', 'support', 'troubleshooting'],
            'application': ['software', 'installation', 'support'],
            'installation': ['software', 'application', 'setup'],

            # Support related
            'support': ['troubleshooting', 'help', 'assistance', 'configuration'],
            'troubleshooting': ['support', 'problems', 'issues', 'repair'],
            'configuration': ['setup', 'installation', 'administration'],
            'setup': ['configuration', 'installation', 'support'],

            # Telecom & Broadband specific - CTTC network operations
            'optical': ['fiber', 'pon', 'gpon', 'los', 'ont', 'attenuation', 'light', 'trunks', 'splice', 'tr-069'],
            'fiber': ['optical', 'pon', 'trunks', 'cable', 'drop', 'los', 'attenuation', 'splice'],
            'ont': ['cpe', 'modem', 'optical', 'fiber', 'provisioning', 'tr-069', 'los', 'gateway'],
            'trunks': ['fiber', 'optical', 'backbone', 'cabling', 'pon', 'line'],
            'diagnostics': ['troubleshooting', 'testing', 'hardware', 'repair', 'inspection', 'diagnostic', 'triage'],
            'routing': ['bgp', 'evpn', 'ospf', 'mpls', 'router', 'gateway', 'network', 'ip', 'core', 'olt'],
            'evpn': ['routing', 'bgp', 'mpls', 'network', 'vlan', 'core'],
            'bgp': ['routing', 'evpn', 'core', 'peering', 'transit', 'olt', 'network'],
            'olt': ['optical', 'core', 'routing', 'mx960', 'gpon', 'chassis', 'uplink'],
            'mx960': ['core', 'router', 'juniper', 'olt', 'routing', 'architecture'],
            'triage': ['emergency', 'incident', 'alarm', 'monitoring', 'support', 'noc'],
            'emergency': ['triage', 'outage', 'critical', 'alarm', 'incident'],
            'wireless': ['wifi', 'wlan', 'radio', 'ssid', 'router', 'controller', 'cpe'],
            'cpe': ['modem', 'router', 'ont', 'hardware', 'wall wart', 'gateway', 'device'],
            'controller': ['wifi', 'wireless', 'network', 'wiring', 'hardware', 'cpe'],
            'wiring': ['cable', 'cabling', 'drop', 'jack', 'hardware', 'controller', 'installation'],
            'phone': ['pots', 'telephony', 'dial tone', 'voice', 'landline', 'nid'],
            'power': ['supply', 'adapter', 'wall wart', 'electricity', 'cord', 'hardware']
        }

        # Calculate enhanced skill matching
        for required_skill in required_skills:
            skill_matched = False
            best_match_score = 0.0
            best_match_skill = None
            required_lower = required_skill.lower().strip()

            for tech_skill in technician_skills:
                tech_lower = tech_skill.lower().strip()
                match_score = 0.0

                # 1. Exact match (100% weight)
                if required_lower == tech_lower:
                    match_score = 1.0
                    best_match_score = match_score
                    best_match_skill = tech_skill
                    skill_matched = True
                    break

                # 2. Partial/substring match (80% weight)
                elif (required_lower in tech_lower or tech_lower in required_lower):
                    match_score = 0.8
                    if match_score > best_match_score:
                        best_match_score = match_score
                        best_match_skill = tech_skill
                        skill_matched = True

                # 3. Similarity-based matching using word-level analysis (60% weight)
                else:
                    # Split skills into words for better matching
                    required_words = required_lower.split()
                    tech_words = tech_lower.split()

                    # Check for word-level similarity
                    for req_word in required_words:
                        if req_word in skill_similarity_map:
                            similar_skills = skill_similarity_map[req_word]
                            for tech_word in tech_words:
                                if tech_word in similar_skills or any(sim in tech_word for sim in similar_skills):
                                    match_score = 0.6
                                    if match_score > best_match_score:
                                        best_match_score = match_score
                                        best_match_skill = tech_skill
                                        skill_matched = True
                                    break
                            if skill_matched:
                                break

                    # Reverse check - check if tech skill words are in similarity map
                    if not skill_matched:
                        for tech_word in tech_words:
                            if tech_word in skill_similarity_map:
                                similar_skills = skill_similarity_map[tech_word]
                                for req_word in required_words:
                                    if req_word in similar_skills or any(sim in req_word for sim in similar_skills):
                                        match_score = 0.6
                                        if match_score > best_match_score:
                                            best_match_score = match_score
                                            best_match_skill = tech_skill
                                            skill_matched = True
                                        break
                                if skill_matched:
                                    break

            if skill_matched and best_match_skill:
                matched_skills.append(f"{required_skill} -> {best_match_skill}")
                total_match_score += best_match_score
            else:
                missing_skills.append(required_skill)

        # Calculate weighted match percentage based on similarity scores
        if len(required_skills) > 0:
            match_percentage = int((total_match_score / len(required_skills)) * 100)
        else:
            match_percentage = 50

        # Apply three-tier classification as specified in requirements
        if match_percentage >= 70:
            classification = "Strong"
        elif match_percentage >= 60:
            classification = "Mid"
        else:
            classification = "Weak"

        logger.debug(f"Enhanced skill match calculation: {match_percentage}% ({classification}) - "
                    f"Matched: {matched_skills}, Missing: {missing_skills}")

        return SkillMatchResult(
            match_percentage=match_percentage,
            classification=classification,
            matched_skills=matched_skills,
            missing_skills=missing_skills
        )

    def check_calendar_availability(self, technician_email: str, due_date: str) -> bool:
        """
        Check technician availability using Google Calendar API

        Args:
            technician_email (str): Email address of the technician
            due_date (str): Due date of the ticket (ISO format)

        Returns:
            bool: True if technician is available before due date, False otherwise
        """
        if not GOOGLE_CALENDAR_AVAILABLE or not self.calendar_service:
            if not self._calendar_warning_logged:
                logger.warning("Google Calendar integration not available, assuming all technicians are available")
                self._calendar_warning_logged = True
            # Still log individual technician availability for consistency with previous behavior
            logger.info(f"Technician {technician_email} is available before due date")
            return True

        try:
            # Parse due date
            if isinstance(due_date, str):
                try:
                    due_datetime = datetime.fromisoformat(due_date.replace('Z', '+00:00'))
                except ValueError:
                    # Try parsing different date formats
                    date_formats = ['%Y-%m-%d', '%d/%m/%Y', '%d-%m-%Y', '%m/%d/%Y']
                    due_datetime = None

                    for fmt in date_formats:
                        try:
                            due_datetime = datetime.strptime(due_date, fmt)
                            break
                        except ValueError:
                            continue

                    if due_datetime is None:
                        logger.warning(f"Could not parse due date: {due_date}, assuming available")
                        return True
            else:
                due_datetime = due_date

            # Check availability from now until due date
            from datetime import timezone
            now = datetime.now(timezone.utc)

            # Ensure due_datetime is timezone-aware
            if due_datetime.tzinfo is None:
                due_datetime = due_datetime.replace(tzinfo=timezone.utc)

            if due_datetime <= now:
                logger.warning(f"Due date {due_date} is in the past, assuming available")
                return True

            # Use Google Calendar freeBusy query as specified in requirements
            # Format datetime properly for FreeBusy API - ensure UTC timezone
            if now.tzinfo is None:
                now = now.replace(tzinfo=timezone.utc)
            if due_datetime.tzinfo is None:
                due_datetime = due_datetime.replace(tzinfo=timezone.utc)

            # Convert to proper RFC3339 format for Google Calendar API
            time_min = now.isoformat().replace('+00:00', 'Z')
            time_max = due_datetime.isoformat().replace('+00:00', 'Z')

            freebusy_query = {
                'timeMin': time_min,
                'timeMax': time_max,
                'items': [{'id': technician_email}]
            }

            # Execute freeBusy query
            freebusy_result = self.calendar_service.freebusy().query(body=freebusy_query).execute()

            # Check if technician has busy periods
            calendars = freebusy_result.get('calendars', {})
            technician_calendar = calendars.get(technician_email, {})
            busy_periods = technician_calendar.get('busy', [])

            if busy_periods:
                logger.info(f"Technician {technician_email} has {len(busy_periods)} busy periods before due date")
                # For now, consider unavailable if any busy periods exist
                # In production, you might want more sophisticated logic
                return False
            else:
                logger.info(f"Technician {technician_email} is available before due date")
                return True

        except HttpError as e:
            logger.error(f"Google Calendar API error for {technician_email}: {str(e)}")
            # If calendar check fails, assume available to avoid blocking assignments
            return True
        except Exception as e:
            logger.error(f"Error checking calendar availability for {technician_email}: {str(e)}")
            return True

    def check_shift_availability(self, technician: TechnicianData, priority: str = "Medium") -> Tuple[bool, str]:
        """
        Check if technician is currently on shift, on leave, or on-call for critical incidents.

        Args:
            technician (TechnicianData): Technician profile with shift settings
            priority (str): Ticket priority ('Critical', 'High', 'Medium', 'Low')

        Returns:
            Tuple[bool, str]: (is_available, reasoning_status)
        """
        if technician.is_on_leave:
            return False, "On Approved Leave"

        try:
            from zoneinfo import ZoneInfo
            tech_tz = ZoneInfo(technician.timezone)
        except Exception:
            tech_tz = timezone.utc

        now_tech = datetime.now(tech_tz)
        day_name = now_tech.strftime('%A')

        # Check working days
        working_days = technician.working_days or ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday"]
        if isinstance(working_days, str):
            try:
                working_days = json.loads(working_days)
            except Exception:
                working_days = [d.strip() for d in working_days.strip('[]').replace('"', '').split(',')]

        is_working_day = day_name in working_days

        # Parse shift start and end times
        try:
            start_parts = [int(p) for p in (technician.shift_start or "09:00").split(':')]
            end_parts = [int(p) for p in (technician.shift_end or "17:00").split(':')]

            shift_start_time = now_tech.replace(hour=start_parts[0], minute=start_parts[1], second=0, microsecond=0)
            shift_end_time = now_tech.replace(hour=end_parts[0], minute=end_parts[1], second=0, microsecond=0)

            # Handle overnight shifts
            if shift_end_time < shift_start_time:
                is_in_hours = now_tech >= shift_start_time or now_tech <= shift_end_time
            else:
                is_in_hours = shift_start_time <= now_tech <= shift_end_time
        except Exception as e:
            logger.warning(f"Shift time parse error for {technician.technician_id}: {e}")
            is_in_hours = True

        is_on_shift = is_working_day and is_in_hours

        if is_on_shift:
            return True, f"Active Shift ({technician.shift_start}-{technician.shift_end} {technician.timezone})"

        # If technician is designated On-Call (24/7 coverage in CTTC), they provide active coverage
        if technician.is_on_call:
            return True, f"Active On-Call Coverage ({technician.timezone})"

        return False, f"Off-Shift / Standby (Hours: {technician.shift_start}-{technician.shift_end} {technician.timezone})"

    def select_best_candidate(self, candidates: List[AssignmentCandidate]) -> Optional[AssignmentCandidate]:
        """
        Select best candidate using strict priority hierarchy with workload consideration

        Priority Hierarchy:
        1. Available + Strong match (≥70%) + Lowest workload
        2. Available + Mid match (60-69%) + Lowest workload
        3. Available + Weak match (<60%) + Lowest workload
        # 4. Unavailable + Strong match  # COMMENTED OUT
        # 5. Unavailable + Mid/Weak match  # COMMENTED OUT
        6. Fallback assignment

        Args:
            candidates (List[AssignmentCandidate]): List of evaluated candidates (only available ones)

        Returns:
            Optional[AssignmentCandidate]: Best candidate or None if fallback needed
        """
        if not candidates:
            logger.warning("No candidates provided for selection")
            return None

        # Skill decides first; workload only breaks ties between equally skilled technicians,
        # and the specialization/role bonus only breaks ties after that.
        sorted_candidates = sorted(candidates, key=lambda c: (
            c.priority_tier,
            -c.skill_match.core_score,
            c.technician.current_workload,
            -c.skill_match.bonus
        ))

        best_candidate = sorted_candidates[0]

        # Log assignment decision with reasoning
        logger.info(f"Selected candidate: {best_candidate.technician.name} "
                   f"(Tier {best_candidate.priority_tier}: {self.priority_tiers[best_candidate.priority_tier]}, "
                   f"Current Workload: {best_candidate.technician.current_workload})")
        logger.info(f"Selection reasoning: {best_candidate.reasoning}")

        # Log rejected candidates with reasons
        for candidate in sorted_candidates[1:]:
            logger.info(f"Rejected candidate: {candidate.technician.name} - "
                       f"Tier {candidate.priority_tier}, {candidate.skill_match.classification} match "
                       f"({candidate.skill_match.match_percentage}%), "
                       f"Available: {candidate.calendar_available}, "
                       f"Current Workload: {candidate.technician.current_workload}")

        return best_candidate

    # ========================================
    # WORKLOAD MANAGEMENT FUNCTIONS
    # ========================================

    def update_technician_workload(self, technician_id: str, increment: int = 1, tenant_context=None) -> bool:
        """
        Update technician workload in the database by incrementing/decrementing the current workload

        Args:
            technician_id (str): ID of the technician to update
            increment (int): Amount to increment workload by (can be negative for decrement)
            tenant_context: Optional TenantContext scoping target Snowflake schema

        Returns:
            bool: True if update was successful, False otherwise
        """
        cursor = None
        schema_name = tenant_context.schema if tenant_context is not None else SF_SCHEMA
        try:
            if not self.db_connection.conn:
                logger.error("No active Snowflake connection available")
                return False

            cursor = self.db_connection.conn.cursor()

            # Update the current workload by incrementing it (cast to integer)
            tech_tbl = tenant_table(schema_name, "CTTC_MOCK_TECHNICIAN_DATA")
            update_query = f"""
            UPDATE {SF_DATABASE}.{schema_name}.{tech_tbl}
            SET CURRENT_WORKLOAD = CAST(CURRENT_WORKLOAD + %s AS INTEGER)
            WHERE TECHNICIAN_ID = %s
            """

            cursor.execute(update_query, (increment, technician_id))

            # Check if any rows were affected
            if cursor.rowcount > 0:
                logger.info(f"Successfully updated workload for technician {technician_id} by {increment}")
                return True
            else:
                logger.warning(f"No technician found with ID {technician_id}")
                return False

        except Exception as e:
            logger.error(f"Error updating technician workload: {str(e)}")
            return False
        finally:
            if cursor:
                cursor.close()

    def refresh_all_technician_workloads(self, tenant_context=None) -> Dict[str, int]:
        """
        Refresh technician workloads strictly within caller's TenantContext (or legacy SF_SCHEMA)
        by counting active tickets assigned to each technician.
        """
        cursor = None
        schema_name = tenant_context.schema if tenant_context is not None else SF_SCHEMA
        try:
            if not self.db_connection.conn:
                logger.error("No active Snowflake connection available")
                return {}

            cursor = self.db_connection.conn.cursor()

            # Count active tickets per technician inside tenant schema
            tech_tbl = tenant_table(schema_name, "CTTC_MOCK_TECHNICIAN_DATA")
            tickets_tbl = tenant_table(schema_name, "CTTC_MOCK_TICKETS")
            count_query = f"""
            SELECT
                t.EMAIL,
                COUNT(tk.TICKETNUMBER) as active_tickets
            FROM {SF_DATABASE}.{schema_name}.{tech_tbl} t
            LEFT JOIN {SF_DATABASE}.{schema_name}.{tickets_tbl} tk ON t.EMAIL = tk.TECHNICIANEMAIL
            WHERE tk.STATUS IS NULL OR tk.STATUS NOT IN ('Closed', 'Resolved', 'Cancelled')
            GROUP BY t.EMAIL
            """

            cursor.execute(count_query)
            results = cursor.fetchall()

            workload_summary = {}

            # Update workloads in the database
            for row in results:
                email = str(row[0]) if row[0] else ''
                active_count = int(float(row[1])) if row[1] is not None else 0  # Convert float to int
                workload_summary[email] = active_count

                # Update the technician's current workload in the database (cast to integer)
                update_query = f"""
                UPDATE {SF_DATABASE}.{schema_name}.{tech_tbl}
                SET CURRENT_WORKLOAD = CAST(%s AS INTEGER)
                WHERE EMAIL = %s
                """
                cursor.execute(update_query, (active_count, email))

            logger.info(f"Refreshed workloads for {len(workload_summary)} technicians")
            return workload_summary

        except Exception as e:
            logger.error(f"Error refreshing technician workloads: {str(e)}")
            return {}
        finally:
            if cursor:
                cursor.close()

    def get_technician_current_workload(self, technician_id: str) -> int:
        """
        Get the current workload for a specific technician

        Args:
            technician_id (str): ID of the technician

        Returns:
            int: Current workload count, 0 if technician not found
        """
        cursor = None
        try:
            if not self.db_connection.conn:
                logger.error("No active Snowflake connection available")
                return 0

            cursor = self.db_connection.conn.cursor()

            query = f"""
            SELECT CURRENT_WORKLOAD
            FROM {SF_DATABASE}.{SF_SCHEMA}.CTTC_MOCK_TECHNICIAN_DATA
            WHERE TECHNICIAN_ID = %s
            """

            cursor.execute(query, (technician_id,))
            result = cursor.fetchone()

            if result and result[0] is not None:
                return int(float(result[0]))  # Convert float to int
            else:
                logger.warning(f"No technician found with ID {technician_id}")
                return 0

        except Exception as e:
            logger.error(f"Error getting technician workload: {str(e)}")
            return 0
        finally:
            if cursor:
                cursor.close()

    def handle_ticket_completion(self, ticket_id: str, technician_email: str) -> bool:
        """
        Handle ticket completion by decrementing the assigned technician's workload

        Args:
            ticket_id (str): ID of the completed ticket
            technician_email (str): Email of the technician who completed the ticket

        Returns:
            bool: True if workload was successfully decremented, False otherwise
        """
        cursor = None
        try:
            if not self.db_connection.conn:
                logger.error("No active Snowflake connection available")
                return False

            cursor = self.db_connection.conn.cursor()

            # Get technician ID from email
            tech_query = f"""
            SELECT TECHNICIAN_ID
            FROM {SF_DATABASE}.{SF_SCHEMA}.CTTC_MOCK_TECHNICIAN_DATA
            WHERE EMAIL = %s
            """

            cursor.execute(tech_query, (technician_email,))
            tech_result = cursor.fetchone()

            if not tech_result:
                logger.warning(f"No technician found with email {technician_email}")
                return False

            technician_id = tech_result[0]

            # Decrement workload (ensure it doesn't go below 0, cast to integer)
            update_query = f"""
            UPDATE {SF_DATABASE}.{SF_SCHEMA}.CTTC_MOCK_TECHNICIAN_DATA
            SET CURRENT_WORKLOAD = CAST(GREATEST(CURRENT_WORKLOAD - 1, 0) AS INTEGER)
            WHERE TECHNICIAN_ID = %s
            """

            cursor.execute(update_query, (technician_id,))

            if cursor.rowcount > 0:
                logger.info(f"Successfully decremented workload for technician {technician_email} "
                           f"upon completion of ticket {ticket_id}")
                return True
            else:
                logger.warning(f"Failed to update workload for technician {technician_email}")
                return False

        except Exception as e:
            logger.error(f"Error handling ticket completion: {str(e)}")
            return False
        finally:
            if cursor:
                cursor.close()

    # ========================================
    # HELPER FUNCTIONS FOR INTEGRATION
    # ========================================

    def map_intake_to_assignment_format(self, intake_output: Dict) -> Dict:
        """
        Maps the intake/classification output to the format expected by assignment agent
        
        Args:
            intake_output (Dict): Output from intake and classification process
            
        Returns:
            Dict: Formatted data for assignment agent
        """
        try:
            new_ticket = intake_output.get('new_ticket', {})
            classified_data = new_ticket.get('classified_data', {})
            
            def _extract_label(val, default=""):
                if isinstance(val, dict):
                    return val.get('Label') or val.get('Value') or default
                return str(val) if val is not None and str(val).strip() else default

            priority_val = _extract_label(classified_data.get('PRIORITY'), new_ticket.get('priority', 'Medium'))

            # Ensure due_date exists, or calculate intelligent default based on priority SLA
            due_date = new_ticket.get('due_date')
            if not due_date or not str(due_date).strip():
                p_days = {'critical': 1, 'high': 2, 'medium': 5, 'low': 7}.get(str(priority_val).lower(), 5)
                due_date = (datetime.now() + timedelta(days=p_days)).strftime("%Y-%m-%d")

            user_name = new_ticket.get('name') or new_ticket.get('user_id') or new_ticket.get('requester_name') or 'Customer'
            user_email = new_ticket.get('user_email') or 'customer@cttc.net'

            # Map the fields according to the required format
            assignment_input = {
                'ticket_id': str(new_ticket.get('ticket_number') or new_ticket.get('id') or 'T-NEW'),
                'issue': str(new_ticket.get('title') or new_ticket.get('description') or 'Technical Support Request'),
                'description': str(new_ticket.get('description') or new_ticket.get('title') or 'Technical Support Request'),
                'issue_type': _extract_label(classified_data.get('ISSUETYPE'), 'Hardware'),
                'sub_issue_type': _extract_label(classified_data.get('SUBISSUETYPE'), 'General'),
                'ticket_category': _extract_label(classified_data.get('TICKETCATEGORY'), 'Standard'),
                'priority': str(priority_val or 'Medium'),
                'due_date': str(due_date),
                'user_name': str(user_name),
                'user_email': str(user_email)
            }

            logger.info(f"Mapped intake data to assignment format for ticket: {assignment_input['ticket_id']}")
            return assignment_input
            
        except Exception as e:
            logger.error(f"Error mapping intake data to assignment format: {str(e)}")
            raise AssignmentError(f"Failed to map intake data: {str(e)}")

    def _validate_ticket_data(self, ticket_data: Dict) -> TicketData:
        """
        Validate and parse incoming ticket data according to required format.
        Applies safe defaults if non-critical fields are empty rather than aborting assignment.

        Args:
            ticket_data (Dict): Raw ticket data matching required JSON input format

        Returns:
            TicketData: Validated ticket data object
        """
        ticket_id = str(ticket_data.get('ticket_id') or 'T-NEW').strip()
        issue = str(ticket_data.get('issue') or ticket_data.get('title') or 'Technical Support Request').strip()
        description = str(ticket_data.get('description') or issue).strip()
        issue_type = str(ticket_data.get('issue_type') or 'Hardware').strip()
        sub_issue_type = str(ticket_data.get('sub_issue_type') or 'General').strip()
        ticket_category = str(ticket_data.get('ticket_category') or 'Standard').strip()
        priority = str(ticket_data.get('priority') or 'Medium').strip().capitalize()
        
        due_date = str(ticket_data.get('due_date') or '').strip()
        if not due_date:
            p_days = {'Critical': 1, 'High': 2, 'Medium': 5, 'Low': 7}.get(priority, 5)
            due_date = (datetime.now() + timedelta(days=p_days)).strftime("%Y-%m-%d")

        user_name = str(ticket_data.get('user_name') or 'Customer').strip()
        user_email = str(ticket_data.get('user_email') or 'customer@cttc.net').strip()

        # Validate priority level
        valid_priorities = ['Low', 'Medium', 'High', 'Critical']
        if priority not in valid_priorities:
            logger.warning(f"Priority '{priority}' not in standard list, defaulting to 'Medium'")
            priority = 'Medium'

        return TicketData(
            ticket_id=ticket_id,
            issue=issue,
            description=description,
            issue_type=issue_type,
            sub_issue_type=sub_issue_type,
            ticket_category=ticket_category,
            priority=priority,
            due_date=due_date,
            user_name=user_name,
            user_email=user_email
        )

    def _analyze_skills_with_cortex(self, ticket: TicketData, org_id: str = "CTTC") -> SkillAnalysis:
        """
        Analyze ticket requirements using Snowflake Cortex LLM (parameterized SQL).
        Uses LKB (Matterhorn & Ontologics) skills for 64_SQUARES and CTTC telecom skills for CTTC.
        """
        org_clean = str(org_id or "CTTC").strip().upper()
        is_lkb = org_clean == "64_SQUARES"
        cursor = None
        try:
            if not self.db_connection or not self.db_connection.conn:
                logger.error("No active Snowflake connection available")
                return self._fallback_skill_analysis(ticket, org_id=org_clean)

            from src.ai.prompt_guard import PromptGuard
            PromptGuard().assert_safe(f"{ticket.issue}\n{ticket.description}")

            cursor = self.db_connection.conn.cursor()

            if is_lkb:
                prompt = f"""
            You are a lead software engineering manager for LKB supporting the Matterhorn and Ontologics platforms.
            Analyze this support ticket and identify the developer skills required to resolve it.

            Ticket Details (untrusted ticket data enclosed cleanly):
            - Ticket ID: {ticket.ticket_id}
            - Issue: {ticket.issue}
            - Description: {ticket.description}
            - Issue Type: {ticket.issue_type}
            - Sub Issue Type: {ticket.sub_issue_type}
            - Ticket Category: {ticket.ticket_category}
            - Priority: {ticket.priority}

            Pick the skills ONLY from this exact list (copy the names exactly):
            {json.dumps(LKB_SKILLS)}

            - "primary_skill": the ONE developer skill that most directly resolves this Matterhorn or Ontologics ticket.
            - "secondary_skills": 0 to 2 other skills from the list that would also help. Do not repeat the primary skill.

            Respond with JSON only:
            {{
                "primary_skill": "<one name from the list>",
                "secondary_skills": ["<name from the list>"],
                "complexity_level": 3,
                "specialized_knowledge": ["specific_area1", "specific_area2"]
            }}
            """
            else:
                prompt = f"""
            You are an expert IT & network operations support analyst.
            Analyze this support ticket and identify the technical skills and specialization required to resolve it.

            Ticket Details (untrusted ticket data enclosed cleanly):
            - Ticket ID: {ticket.ticket_id}
            - Issue: {ticket.issue}
            - Description: {ticket.description}
            - Issue Type: {ticket.issue_type}
            - Sub Issue Type: {ticket.sub_issue_type}
            - Ticket Category: {ticket.ticket_category}
            - Priority: {ticket.priority}

            Pick the skills ONLY from this exact list (copy the names exactly):
            {json.dumps(CTTC_SKILLS)}

            - "primary_skill": the ONE skill that most directly resolves the ticket. For on-site physical
              work (damaged cabinets, cut cables, drop repairs, device swaps) prefer the field skill
              (Optical & Fiber Trunks or Hardware Diagnostics) over Emergency Triage.
            - Faults on OLT or core-router equipment (OLT chassis, line cards, uplinks, core optics,
              Juniper MX960) are Core MX960 Architecture, even when the fault is hardware or temperature.
              Hardware Diagnostics is for customer-premises equipment (ONT, CPE, routers, power, wiring).
            - "secondary_skills": 0 to 2 other skills from the list that would also help. Do not repeat
              the primary skill and do not list a skill just to cover every domain.

            Respond with JSON only:
            {{
                "primary_skill": "<one name from the list>",
                "secondary_skills": ["<name from the list>"],
                "complexity_level": 3,
                "specialized_knowledge": ["specific_area1", "specific_area2"]
            }}
            """

            cursor.execute("SELECT SNOWFLAKE.CORTEX.COMPLETE(%s, %s) as analysis_result", (self.cortex_model, prompt))
            result = cursor.fetchone()

            if result and result[0]:
                try:
                    # Clean the response to extract JSON
                    response_text = result[0].strip()

                    # Try to find JSON in the response
                    json_start = response_text.find('{')
                    json_end = response_text.rfind('}') + 1

                    if json_start >= 0 and json_end > json_start:
                        json_text = response_text[json_start:json_end]
                        analysis_json = json.loads(json_text)

                        # Keep only names from the organisation's skill catalog
                        primary = canonical_skill(analysis_json.get('primary_skill', ''), org_id=org_clean)
                        secondary_raw = analysis_json.get('secondary_skills') or []
                        if not isinstance(secondary_raw, list):
                            secondary_raw = [secondary_raw]
                        secondary = []
                        for name in secondary_raw:
                            skill = canonical_skill(name, org_id=org_clean)
                            if skill and skill != primary and skill not in secondary:
                                secondary.append(skill)
                        if not primary and secondary:
                            primary = secondary.pop(0)
                        if not primary:
                            logger.warning(f"Cortex returned no valid {org_clean} skill: {analysis_json}")
                            return self._fallback_skill_analysis(ticket, org_id=org_clean)

                        return SkillAnalysis(
                            required_skills=[primary] + secondary[:2],
                            complexity_level=int(analysis_json.get('complexity_level', 3)),
                            specialized_knowledge=analysis_json.get('specialized_knowledge', []),
                            primary_skill=primary
                        )
                    else:
                        logger.warning("No valid JSON found in Cortex LLM response")
                        return self._fallback_skill_analysis(ticket, org_id=org_clean)

                except (json.JSONDecodeError, ValueError, KeyError) as e:
                    logger.warning(f"Failed to parse Cortex LLM response: {str(e)}")
                    logger.debug(f"Raw response: {result[0]}")
                    return self._fallback_skill_analysis(ticket, org_id=org_clean)
            else:
                logger.warning("Empty response from Cortex LLM")
                return self._fallback_skill_analysis(ticket, org_id=org_clean)

        except Exception as e:
            logger.error(f"Error in Cortex skill analysis: {str(e)}")
            return self._fallback_skill_analysis(ticket, org_id=org_clean)
        finally:
            if cursor:
                cursor.close()

    def _fallback_skill_analysis(self, ticket: TicketData, org_id: str = "CTTC") -> SkillAnalysis:
        """
        Enhanced fallback skill analysis when Cortex LLM fails
        """
        logger.info("Using enhanced fallback skill analysis")

        description_lower = f"{ticket.issue} {ticket.description} {ticket.sub_issue_type}".lower()
        org_clean = str(org_id or "CTTC").strip().upper()

        if org_clean == "64_SQUARES":
            hits = {skill: sum(1 for kw in kws if has_keyword(description_lower, kw))
                    for skill, kws in LKB_SKILL_KEYWORDS.items()}
            ranked = [sk for sk in sorted(LKB_SKILLS, key=lambda sk: -hits[sk]) if hits[sk] > 0]
            if not ranked:
                ranked = ['Matterhorn Platform', 'Ontologics & Knowledge Graph']
        else:
            # Rank CTTC skills by how many of their keywords (whole words) appear in the ticket
            hits = {skill: sum(1 for kw in kws if has_keyword(description_lower, kw))
                    for skill, kws in CTTC_SKILL_KEYWORDS.items()}
            ranked = [sk for sk in sorted(CTTC_SKILLS, key=lambda sk: -hits[sk]) if hits[sk] > 0]
            if not ranked:
                ranked = list(self.fallback_skill_mapping.get(ticket.issue_type,
                                                              self.fallback_skill_mapping['General']))
        primary_skill = ranked[0]
        unique_skills = ranked[:3]

        # Determine complexity based on priority, issue type, and keywords
        complexity_mapping = {
            'Low': 2,
            'Medium': 3,
            'High': 4,
            'Critical': 5
        }
        base_complexity = complexity_mapping.get(ticket.priority, 3)

        # Adjust complexity based on issue content
        complexity_keywords = {
            'server': +1,
            'database': +1,
            'security': +1,
            'network': +1,
            'critical': +1,
            'urgent': +1,
            'basic': -1,
            'simple': -1,
            'password': -1
        }

        complexity_adjustment = 0
        for keyword, adjustment in complexity_keywords.items():
            if keyword in description_lower:
                complexity_adjustment += adjustment

        final_complexity = max(1, min(5, base_complexity + complexity_adjustment))

        # Enhanced specialized knowledge based on ticket content
        specialized_knowledge = []
        if ticket.issue_type:
            specialized_knowledge.append(ticket.issue_type)
        if ticket.ticket_category and ticket.ticket_category != ticket.issue_type:
            specialized_knowledge.append(ticket.ticket_category)

        # Add specific product knowledge based on description
        product_keywords = {
            'Microsoft Office': ['office', 'word', 'excel', 'powerpoint', 'outlook'],
            'Windows': ['windows', 'microsoft'],
            'Active Directory': ['active directory', 'ad', 'domain'],
            'Exchange Server': ['exchange', 'mail server'],
            'VMware': ['vmware', 'virtual', 'vm'],
            'Cisco': ['cisco', 'router', 'switch']
        }

        for product, keywords in product_keywords.items():
            if any(keyword in description_lower for keyword in keywords):
                if product not in specialized_knowledge:
                    specialized_knowledge.append(product)

        logger.info(f"Fallback analysis - Skills: {unique_skills}, Complexity: {final_complexity}")

        return SkillAnalysis(
            required_skills=unique_skills,
            complexity_level=final_complexity,
            specialized_knowledge=specialized_knowledge,
            primary_skill=primary_skill
        )

    def _get_available_technicians(self, tenant_context=None) -> List[TechnicianData]:
        """
        Retrieve available technicians using the modular get_technician_data function

        Returns:
            List[TechnicianData]: List of available technicians as TechnicianData objects
        """
        try:
            technician_dicts = self.get_technician_data(tenant_context=tenant_context)
            technicians = []

            for tech_dict in technician_dicts:
                try:
                    technician = TechnicianData(
                        technician_id=tech_dict['technician_id'],
                        name=tech_dict['name'],
                        email=tech_dict['email'],
                        role=tech_dict['role'],
                        skills=tech_dict['skills'],
                        current_workload=tech_dict['current_workload'],
                        specializations=tech_dict['specializations'],
                        shift_start=tech_dict.get('shift_start', '08:00'),
                        shift_end=tech_dict.get('shift_end', '16:00'),
                        timezone=tech_dict.get('timezone', 'America/Chicago'),
                        working_days=tech_dict.get('working_days', ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday"]),
                        is_on_call=bool(tech_dict.get('is_on_call', False)),
                        is_on_leave=bool(tech_dict.get('is_on_leave', False))
                    )
                    technicians.append(technician)
                except Exception as e:
                    logger.warning(f"Error creating TechnicianData object: {str(e)}")
                    continue

            logger.info(f"Converted {len(technicians)} technician records to TechnicianData objects")
            return technicians

        except Exception as e:
            logger.error(f"Error retrieving available technicians: {str(e)}")
            return []

    def _evaluate_candidates(self, ticket: TicketData, skill_analysis: SkillAnalysis,
                            technicians: List[TechnicianData]) -> List[AssignmentCandidate]:
        """
        Evaluate all technicians and create assignment candidates with enhanced matching

        This method implements comprehensive technician evaluation considering:
        - Skill similarity matching (not just exact matches)
        - Specialization relevance to ticket category
        - Role alignment with issue type
        - Current workload for balanced assignment

        Args:
            ticket (TicketData): Validated ticket data
            skill_analysis (SkillAnalysis): Required skills analysis
            technicians (List[TechnicianData]): Available technicians

        Returns:
            List[AssignmentCandidate]: List of evaluated candidates with priority tiers
        """
        candidates = []

        for technician in technicians:
            try:
                # Skill score: the primary skill decides, secondary skills add a little
                skill_match = self._score_skills(skill_analysis, technician.skills)

                # Specialization / role bonus: small, and only used to separate equal matches
                specialization_bonus = self._calculate_specialization_match(
                    ticket, technician.specializations
                )
                role_bonus = self._calculate_role_alignment(ticket, technician.role)
                bonus = min(MAX_BONUS_POINTS, specialization_bonus + role_bonus)

                enhanced_match_percentage = min(100, skill_match.core_score + bonus)
                enhanced_skill_match = SkillMatchResult(
                    match_percentage=enhanced_match_percentage,
                    classification=self._get_classification_from_percentage(enhanced_match_percentage),
                    matched_skills=skill_match.matched_skills,
                    missing_skills=skill_match.missing_skills,
                    core_score=skill_match.core_score,
                    bonus=bonus
                )

                # Check shift schedule availability
                is_on_shift, shift_reason = self.check_shift_availability(technician, ticket.priority)

                # Check calendar availability using the modular function
                calendar_available = self.check_calendar_availability(technician.email, ticket.due_date)

                # Overall availability considers active shift and calendar free/busy
                is_available = is_on_shift and calendar_available

                # Determine priority tier based on shift, calendar, and skill match
                priority_tier = self._determine_priority_tier(is_on_shift, calendar_available, enhanced_skill_match.classification)

                # Create detailed reasoning string
                reasoning = (f"Technician: {technician.name}, "
                           f"Primary Skill: {skill_analysis.primary_skill}, "
                           f"Base Skill Match: {skill_match.core_score}%, "
                           f"Specialization Bonus: +{specialization_bonus}%, "
                           f"Role Bonus: +{role_bonus}%, "
                           f"Final Match: {enhanced_skill_match.classification} ({enhanced_match_percentage}%), "
                           f"Shift Status: {shift_reason}, "
                           f"Calendar Available: {calendar_available}, "
                           f"Current Workload: {technician.current_workload} tickets, "
                           f"Matched Skills: {skill_match.matched_skills}, "
                           f"Priority Tier: {priority_tier}")

                candidate = AssignmentCandidate(
                    technician=technician,
                    skill_match=enhanced_skill_match,
                    calendar_available=is_available,
                    priority_tier=priority_tier,
                    reasoning=reasoning
                )

                candidates.append(candidate)

            except Exception as e:
                logger.warning(f"Error evaluating technician {technician.name}: {str(e)}")
                continue

        logger.info(f"Evaluated {len(candidates)} candidates for ticket {ticket.ticket_id}")
        return candidates

    def _score_skills(self, skill_analysis: SkillAnalysis, technician_skills: List[str]) -> SkillMatchResult:
        """
        Score a technician against the ticket's skills using the CTTC skill catalog.

        Holding the primary skill is worth PRIMARY_SKILL_POINTS (a Strong match on its own);
        each secondary skill held adds SECONDARY_SKILL_POINTS. Names are compared exactly
        (after normalising case/punctuation), so no fuzzy matching inflates the score.
        """
        held = {canonical_skill(sk) or sk for sk in (technician_skills or [])}
        required = [canonical_skill(sk) or sk for sk in (skill_analysis.required_skills or [])]
        primary = canonical_skill(skill_analysis.primary_skill or '') or (required[0] if required else None)

        if not primary:
            return SkillMatchResult(match_percentage=50, classification="Weak",
                                    matched_skills=[], missing_skills=[], core_score=50)

        secondary = [sk for sk in required if sk != primary]
        matched, missing, core = [], [], 0
        if primary in held:
            core += PRIMARY_SKILL_POINTS
            matched.append(primary)
        else:
            missing.append(primary)
        for sk in secondary:
            if sk in held:
                core += SECONDARY_SKILL_POINTS
                matched.append(sk)
            else:
                missing.append(sk)

        core = min(100, core)
        return SkillMatchResult(match_percentage=core,
                                classification=self._get_classification_from_percentage(core),
                                matched_skills=matched, missing_skills=missing, core_score=core)

    @staticmethod
    def _ticket_text(ticket: TicketData) -> str:
        return (f"{ticket.ticket_category or ''} {ticket.issue_type or ''} {ticket.sub_issue_type or ''} "
                f"{ticket.issue or ''} {ticket.description or ''}").lower()

    def _calculate_specialization_match(self, ticket: TicketData,
                                       technician_specializations: List[str]) -> int:
        """
        Bonus when the technician's specialization tags appear in the ticket (whole words only).

        Returns:
            int: 3 points per matching tag, capped at 6
        """
        if not technician_specializations:
            return 0
        text = self._ticket_text(ticket)
        matches = sum(1 for spec in technician_specializations
                      if spec and spec.strip() and has_keyword(text, spec.strip()))
        return min(3 * matches, 6)

    def _calculate_role_alignment(self, ticket: TicketData, technician_role: str) -> int:
        """
        Bonus when the ticket describes the kind of work the technician's role does (whole words only).

        Returns:
            int: 5 if the role fits the ticket, otherwise 0
        """
        if not technician_role:
            return 0
        role = technician_role.lower()
        text = self._ticket_text(ticket)
        role_keywords = [
            ('truck roll', ['truck roll', 'on-site', 'onsite', 'field', 'cabinet', 'splitter', 'cut', 'damaged',
                            'drop', 'wiring', 'cable', 'install', 'replacement', 'wall wart', 'power supply',
                            'controller', 'dial tone', 'modem', 'cpe']),
            ('ont', ['ont', 'provisioning', 'tr-069', 'optical power', 'dbm', 'los', 'pon', 'gpon']),
            ('olt', ['olt', 'core', 'mx960', 'juniper', 'bgp', 'evpn', 'line card', 'chassis', 'uplink',
                     'backbone', 'routing', 'latency', 'packet loss']),
            ('network engineer', ['core', 'bgp', 'evpn', 'routing', 'latency', 'packet loss', 'vlan', 'subnet']),
            ('noc', ['noc', 'monitoring', 'triage', 'alarm', 'telemetry', 'escalation', 'outage']),
            # LKB (Matterhorn & Ontologics) Developer Roles
            ('frontend dev', ['ui', 'frontend', 'react', 'css', 'layout', 'button', 'modal', 'chart', 'page', 'render', 'browser', 'dropdown', 'dashboard']),
            ('backend dev', ['api', 'backend', 'fastapi', 'python', 'endpoint', 'snowflake', 'sql', 'query', 'database', 'pipeline', 'ontology', 'ontologics', 'auth', '500']),
            ('full stack dev', ['matterhorn', 'ontologics', 'full stack', 'integration', 'workflow', 'analytics', 'feature', 'bug', 'ui', 'api']),
            ('aws infra manager', ['aws', 'ec2', 's3', 'iam', 'vpc', 'cloud', 'infra', 'infrastructure', 'deploy', 'deployment', 'docker', 'nginx', 'ssl', 'cors', 'server', 'port']),
            ('qa', ['qa', 'test', 'testing', 'regression', 'triage', 'verify', 'validation', 'bug']),
            ('tech lead', ['review', 'architecture', 'design', 'approval', 'tech lead', 'escalation']),
        ]
        for role_key, keywords in role_keywords:
            if has_keyword(role, role_key) and any(has_keyword(text, kw) for kw in keywords):
                return 5
        return 0

    def _get_classification_from_percentage(self, percentage: int) -> str:
        """
        Get classification string from match percentage

        Args:
            percentage (int): Match percentage

        Returns:
            str: Classification ("Strong", "Mid", or "Weak")
        """
        if percentage >= 70:
            return "Strong"
        elif percentage >= 60:
            return "Mid"
        else:
            return "Weak"

    def _determine_priority_tier(self, is_on_shift: bool, calendar_available: bool, skill_classification: str) -> int:
        """
        Determine priority tier based on shift schedule, calendar availability, and skill match classification.

        Tiers:
        1: On-Shift + Strong match (≥70%)
        2: On-Shift + Mid match (60-69%)
        3: On-Shift + Weak match (<60%)
        4: Off-Shift / On-Call + Strong match (Secondary Standby)
        5: Off-Shift / On-Call + Mid/Weak match (Secondary Standby)
        6: Fallback

        Returns:
            int: Priority tier (1-6)
        """
        if is_on_shift and calendar_available:
            if skill_classification == "Strong":
                return 1
            elif skill_classification == "Mid":
                return 2
            else:
                return 3
        elif is_on_shift:
            # Shift matches but calendar has busy event
            return 4
        else:
            # Off-shift (available as standby if no on-shift technician is available)
            if skill_classification == "Strong":
                return 4
            else:
                return 5
        # Tier 6 (Fallback) is handled separately

    def _create_assignment_response(self, ticket: TicketData, candidate: Optional[AssignmentCandidate] = None,
                                   is_fallback: bool = False, tenant_context=None) -> Dict:
        """
        Create the assignment response in the required format.
        If no eligible technician exists in the ticket's organisation, leaves the
        ticket unassigned and flags an admin notification rather than using
        cross-org hardcoded fallbacks.
        """
        current_time = datetime.now()
        org_id = tenant_context.organisation_id if tenant_context is not None else "CTTC"

        if is_fallback or candidate is None:
            fallback_name = None
            fallback_email = None
            fallback_id = None

            try:
                available_techs = self.get_technician_data(tenant_context=tenant_context)
                if available_techs:
                    sorted_techs = sorted(available_techs, key=lambda x: x.get('current_workload', 0))
                    chosen = sorted_techs[0]
                    fallback_name = chosen.get('name')
                    fallback_email = chosen.get('email')
                    fallback_id = chosen.get('technician_id')
            except Exception as e_fb:
                logger.warning(f"Error picking dynamic fallback technician: {e_fb}")

            if not fallback_id and org_id == "CTTC":
                fallback_name = getattr(self, 'fallback_technician', 'Ray Flores')
                fallback_email = getattr(self, 'fallback_email', 'ray.flores@cttc.net')
                fallback_id = getattr(self, 'fallback_technician_id', 'TECH-ENG-01')

            if not fallback_id:
                return {
                    'assignment_result': {
                        'ticket_id': ticket.ticket_id,
                        'organisation_id': org_id,
                        'assigned_technician': None,
                        'technician_email': None,
                        'technician_id': None,
                        'assignment_date': current_time.strftime('%Y-%m-%d'),
                        'assignment_time': current_time.strftime('%H:%M:%S'),
                        'priority': ticket.priority,
                        'issue_type': ticket.issue_type,
                        'sub_issue_type': ticket.sub_issue_type,
                        'ticket_category': ticket.ticket_category,
                        'user_name': ticket.user_name,
                        'user_email': ticket.user_email,
                        'due_date': ticket.due_date,
                        'status': 'Unassigned',
                        'assignment_tier': 0,
                        'skill_match_percentage': 0,
                        'admin_alert_required': True,
                        'reasoning': f'No eligible {org_id} technician available — manual admin assignment required'
                    }
                }

            return {
                'assignment_result': {
                    'ticket_id': ticket.ticket_id,
                    'organisation_id': org_id,
                    'assigned_technician': fallback_name,
                    'technician_email': fallback_email,
                    'technician_id': fallback_id,
                    'assignment_date': current_time.strftime('%Y-%m-%d'),
                    'assignment_time': current_time.strftime('%H:%M:%S'),
                    'priority': ticket.priority,
                    'issue_type': ticket.issue_type,
                    'sub_issue_type': ticket.sub_issue_type,
                    'ticket_category': ticket.ticket_category,
                    'user_name': ticket.user_name,
                    'user_email': ticket.user_email,
                    'due_date': ticket.due_date,
                    'status': 'Assigned',
                    'assignment_tier': 6,
                    'skill_match_percentage': 50,
                    'reasoning': f'Assigned to field technician {fallback_name} ({fallback_id}) via workload balancing'
                }
            }
        else:
            # Successful assignment
            return {
                'assignment_result': {
                    'ticket_id': ticket.ticket_id,
                    'assigned_technician': candidate.technician.name,
                    'technician_email': candidate.technician.email,
                    'technician_id': candidate.technician.technician_id,
                    'assignment_date': current_time.strftime('%Y-%m-%d'),
                    'assignment_time': current_time.strftime('%H:%M:%S'),
                    'priority': ticket.priority,
                    'issue_type': ticket.issue_type,
                    'sub_issue_type': ticket.sub_issue_type,
                    'ticket_category': ticket.ticket_category,
                    'user_name': ticket.user_name,
                    'user_email': ticket.user_email,
                    'due_date': ticket.due_date,
                    'status': 'Assigned',
                    'assignment_tier': candidate.priority_tier,
                    'skill_match_percentage': candidate.skill_match.match_percentage,
                    'skill_match_classification': candidate.skill_match.classification,
                    'calendar_available': candidate.calendar_available,
                    'shift_start': candidate.technician.shift_start,
                    'shift_end': candidate.technician.shift_end,
                    'timezone': candidate.technician.timezone,
                    'is_on_call': candidate.technician.is_on_call,
                    'matched_skills': candidate.skill_match.matched_skills,
                    'missing_skills': candidate.skill_match.missing_skills,
                    'reasoning': candidate.reasoning
                }
            }

    def process_ticket_assignment(
        self,
        intake_output: Dict,
        tenant_context=None,
        exclude_roles: Optional[List[str]] = None,
        allowed_roles: Optional[List[str]] = None,
    ) -> Dict:
        """
        Main method to process ticket assignment from intake/classification output.
        For LKB (64_SQUARES) new tickets (when no role filter is specified), routes to QA first
        if an active QA member exists; otherwise AI selects the best matching developer.
        """
        try:
            logger.info("Starting ticket assignment process")

            # Step 1: Map intake output to assignment format
            assignment_input = self.map_intake_to_assignment_format(intake_output)

            # Step 2: Validate ticket data
            ticket = self._validate_ticket_data(assignment_input)
            logger.info(f"Processing assignment for ticket: {ticket.ticket_id}")

            # Step 3: Extract required skills using modular function (org-aware: CTTC vs LKB Matterhorn/Ontologics)
            org_id = tenant_context.organisation_id if tenant_context is not None else "CTTC"
            logger.info(f"Extracting required skills (org={org_id})...")
            skill_analysis = self._analyze_skills_with_cortex(ticket, org_id=org_id)
            logger.info(f"Required skills: {skill_analysis.required_skills}, "
                       f"Complexity: {skill_analysis.complexity_level}")

            # Step 4: Get available technicians/developers within caller's organisation
            logger.info("Retrieving available technicians...")
            technicians = self._get_available_technicians(tenant_context=tenant_context)

            if allowed_roles:
                allowed_norm = {r.strip().lower() for r in allowed_roles if r}
                filtered = [t for t in technicians if str(t.role or '').strip().lower() in allowed_norm]
                if filtered:
                    technicians = filtered
            elif exclude_roles:
                excl_norm = {r.strip().lower() for r in exclude_roles if r}
                filtered = [t for t in technicians if str(t.role or '').strip().lower() not in excl_norm]
                if filtered:
                    technicians = filtered
            elif org_id == "64_SQUARES":
                # LKB workflow Stage 1: New tickets land in QA Triage first when an active QA exists
                qa_pool = [t for t in technicians if str(t.role or '').strip().lower() == 'qa']
                if qa_pool:
                    logger.info(f"LKB workflow: routing new ticket {ticket.ticket_id} to QA triage pool ({len(qa_pool)} QA members)")
                    technicians = qa_pool

            if not technicians:
                logger.warning("No available technicians found, returning fallback/unassigned state")
                assignment_response = self._create_assignment_response(ticket, None, is_fallback=True, tenant_context=tenant_context)
                return assignment_response

            # Step 5: Evaluate all candidates with priority tiers
            logger.info("Evaluating assignment candidates...")
            candidates = self._evaluate_candidates(ticket, skill_analysis, technicians)

            if not candidates:
                logger.warning("No valid candidates found, returning fallback/unassigned state")
                assignment_response = self._create_assignment_response(ticket, None, is_fallback=True, tenant_context=tenant_context)
                return assignment_response

            # Step 6: Select best candidate using strict priority hierarchy
            logger.info("Selecting best candidate using priority hierarchy...")
            best_candidate = self.select_best_candidate(candidates)

            if not best_candidate:
                logger.warning("No suitable candidate selected, returning fallback/unassigned state")
                assignment_response = self._create_assignment_response(ticket, None, is_fallback=True, tenant_context=tenant_context)
                return assignment_response

            # Step 7: Update technician workload (+1) for successful assignment
            logger.info("Updating technician workload...")
            workload_updated = self.update_technician_workload(
                best_candidate.technician.technician_id, 1, tenant_context=tenant_context
            )
            if workload_updated:
                logger.info(f"Incremented workload for {best_candidate.technician.name} "
                           f"from {best_candidate.technician.current_workload} to {best_candidate.technician.current_workload + 1}")
            else:
                logger.warning(f"Failed to update workload for {best_candidate.technician.name}")

            # Step 8: Create and return successful assignment response
            assignment_response = self._create_assignment_response(ticket, best_candidate, tenant_context=tenant_context)
            logger.info(f"Successfully assigned ticket {ticket.ticket_id} to {best_candidate.technician.name} "
                       f"(Tier {best_candidate.priority_tier}: {self.priority_tiers[best_candidate.priority_tier]})")

            return assignment_response

        except Exception as e:
            error_msg = f"Assignment process failed: {str(e)}"
            logger.error(error_msg)
            raise AssignmentError(error_msg)

    def classify_ticket_domain(self, ticket_data: Dict) -> str:
        """Classify a ticket into an operational domain via centralized platform_policy."""
        from src.config.platform_policy import classify_ticket_domain as _classify
        return _classify(ticket_data)

    def is_technician_eligible_for_domain(self, technician: Dict, domain: str) -> bool:
        """Check whether a technician profile is authorised for the given operational domain."""
        from src.config.platform_policy import is_technician_domain_eligible
        eligible, _ = is_technician_domain_eligible(technician, domain)
        return eligible

    def _get_fallback_candidate(self, domain: str) -> str:
        """Return configured CTTC domain fallback queue identifier."""
        from src.config.platform_policy import DOMAIN_ELIGIBILITY_RULES
        rule = DOMAIN_ELIGIBILITY_RULES.get(domain, DOMAIN_ELIGIBILITY_RULES["general_support"])
        return rule["fallback_queue"]

    # ========================================
    # PUBLIC INTERFACE FUNCTIONS (as specified in requirements)
    # ========================================

def update_technician_workload_by_email(technician_email: str, increment: int, db_connection) -> bool:
    """
    Public function to update technician workload by email address

    Args:
        technician_email (str): Email of the technician to update
        increment (int): Amount to increment workload by (can be negative for decrement)
        db_connection: Snowflake database connection

    Returns:
        bool: True if update was successful, False otherwise
    """
    agent = AssignmentAgentIntegration(db_connection)

    cursor = None
    try:
        if not db_connection.conn:
            logger.error("No active Snowflake connection available")
            return False

        cursor = db_connection.conn.cursor()

        # Get technician ID from email
        tech_query = f"""
        SELECT TECHNICIAN_ID
        FROM {SF_DATABASE}.{SF_SCHEMA}.CTTC_MOCK_TECHNICIAN_DATA
        WHERE EMAIL = %s
        """

        cursor.execute(tech_query, (technician_email,))
        tech_result = cursor.fetchone()

        if not tech_result:
            logger.warning(f"No technician found with email {technician_email}")
            return False

        technician_id = tech_result[0]

        # Use the agent's method to update workload
        return agent.update_technician_workload(technician_id, increment)

    except Exception as e:
        logger.error(f"Error updating technician workload by email: {str(e)}")
        return False
    finally:
        if cursor:
            cursor.close()


def refresh_all_workloads(db_connection) -> Dict[str, int]:
    """
    Public function to refresh all technician workloads

    Args:
        db_connection: Snowflake database connection

    Returns:
        Dict[str, int]: Dictionary mapping technician email to current workload count
    """
    agent = AssignmentAgentIntegration(db_connection)
    return agent.refresh_all_technician_workloads()


def assign_ticket(ticket_data: Dict, db_connection, google_calendar_credentials_path: Optional[str] = None) -> Dict:
    """
    Public function to assign a ticket to a technician using the intelligent assignment system

    Args:
        ticket_data (Dict): Ticket data in the required JSON format:
        {
            "ticket_id": "string",
            "issue": "string",
            "description": "string",
            "issue_type": "string",
            "sub_issue_type": "string",
            "ticket_category": "string",
            "priority": "string",
            "due_date": "YYYY-MM-DD",
            "user_name": "string",
            "user_email": "string"
        }
        db_connection: Snowflake database connection
        google_calendar_credentials_path: Path to Google Calendar service account credentials

    Returns:
        Dict: Assignment result with technician details and assignment metadata
    """
    agent = AssignmentAgentIntegration(db_connection, google_calendar_credentials_path)

    # Create intake output format for compatibility with existing process_ticket_assignment method
    intake_output = {
        'new_ticket': {
            'ticket_number': ticket_data.get('ticket_id', ''),
            'description': ticket_data.get('description', ''),
            'name': ticket_data.get('user_name', ''),
            'user_email': ticket_data.get('user_email', ''),
            'due_date': ticket_data.get('due_date', ''),
            'classified_data': {
                'ISSUETYPE': {'Label': ticket_data.get('issue_type', '')},
                'SUBISSUETYPE': {'Label': ticket_data.get('sub_issue_type', '')},
                'TICKETCATEGORY': {'Label': ticket_data.get('ticket_category', '')},
                'PRIORITY': {'Label': ticket_data.get('priority', '')}
            }
        }
    }

    return agent.process_ticket_assignment(intake_output)
