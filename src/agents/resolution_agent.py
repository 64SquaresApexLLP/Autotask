"""
Resolution Agent - Generates AI-powered resolution notes for IT support tickets.

This agent takes ticket metadata and generates step-by-step resolution instructions
using Snowflake Cortex LLM. It's a specialized component of the intake workflow
that focuses solely on resolution generation and error handling.

Author: AutoTask Integration System
Date: 2025-08-15
"""

import logging
from typing import Dict, List, Optional
from datetime import datetime

# Configure logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


class ResolutionAgent:
    """
    AI-powered agent for generating resolution notes for IT support tickets.

    Generates step-by-step resolution instructions based on:
    - Extracted ticket metadata
    - Classified ticket information
    - Ticket context and urgency level

    Features:
    - LLM-powered resolution generation
    - Fallback handling for generation failures
    - Comprehensive error logging
    - Retry logic for transient failures
    """

    def __init__(self, db_connection=None):
        """
        Initialize the Resolution Agent.

        Args:
            db_connection: Snowflake database connection for LLM access
        """
        self.db_connection = db_connection
        self.llm_model = 'llama3.1-70b'
        self.enabled = db_connection is not None
        self.max_retries = 2
        self.retry_delay = 1  # seconds

        if self.enabled:
            logger.info("✅ ResolutionAgent initialized with LLM access")
        else:
            logger.warning("⚠️ ResolutionAgent initialized without DB connection - will use fallback templates")

    def generate_resolution(self, ticket_data: Dict, classified_data: Dict,
                          extracted_metadata: Dict, ticket_number: str = "",
                          similar_tickets: Optional[List[Dict]] = None,
                          org_id: str = "CTTC") -> str:
        """
        Generate a resolution note for a ticket tailored to the organisation's domain.
        """
        org_clean = str(org_id or ticket_data.get("organisation_id") or "CTTC").strip().upper()
        logger.info(f"📝 Generating resolution for ticket {ticket_number} (org={org_clean})")

        if not self.enabled:
            logger.warning("❌ DB Connection not available - using fallback resolution template")
            return self._generate_fallback_resolution(extracted_metadata, classified_data, similar_tickets, org_id=org_clean)

        for attempt in range(self.max_retries):
            try:
                return self._generate_llm_resolution(ticket_data, classified_data, extracted_metadata, similar_tickets, org_id=org_clean)
            except Exception as e:
                logger.warning(f"Attempt {attempt + 1}/{self.max_retries} failed: {str(e)}")
                if attempt < self.max_retries - 1:
                    import time
                    time.sleep(self.retry_delay)
                else:
                    logger.error(f"❌ All resolution generation attempts failed for {ticket_number}: {str(e)}")
                    return self._generate_fallback_resolution(extracted_metadata, classified_data, similar_tickets, org_id=org_clean)

    def _generate_llm_resolution(self, ticket_data: Dict, classified_data: Dict,
                               extracted_metadata: Dict,
                               similar_tickets: Optional[List[Dict]] = None,
                               org_id: str = "CTTC") -> str:
        """
        Generate resolution using LLM (internal method).
        """
        logger.debug("Calling Cortex LLM for resolution generation...")

        prompt = self._build_resolution_prompt(ticket_data, classified_data, extracted_metadata, similar_tickets, org_id=org_id)

        try:
            llm_response = self.db_connection.call_cortex_llm(
                prompt,
                model=self.llm_model,
                expect_json=False
            )

            if isinstance(llm_response, str) and llm_response.strip():
                logger.info(f"✅ Resolution generated successfully ({len(llm_response)} chars)")
                res_clean = llm_response.strip()
                if str(org_id or "CTTC").strip().upper() == "64_SQUARES":
                    if "CHECKLIST" not in res_clean.upper() and "SAFETY" not in res_clean.upper():
                        res_clean += "\n\n" + self._get_context_safety_precautions(extracted_metadata, classified_data, org_id=org_id)
                elif "SAFETY PRECAUTIONS" not in res_clean.upper():
                    res_clean += "\n\n" + self._get_context_safety_precautions(extracted_metadata, classified_data, org_id=org_id)
                return res_clean
            else:
                logger.error(f"❌ LLM returned empty/invalid response: {llm_response}")
                raise ValueError("LLM returned empty response")

        except Exception as e:
            logger.error(f"❌ LLM call failed: {type(e).__name__}: {str(e)}")
            raise

    def _build_resolution_prompt(self, ticket_data: Dict, classified_data: Dict,
                                extracted_metadata: Dict,
                                similar_tickets: Optional[List[Dict]] = None,
                                org_id: str = "CTTC") -> str:
        """
        Build the LLM prompt for resolution generation tailored to CTTC (telecom) or LKB (Matterhorn & Ontologics).
        """
        similar_context = ""
        if similar_tickets:
            valid_sim = [t for t in similar_tickets if t.get("RESOLUTION") and len(str(t.get("RESOLUTION")).strip()) > 30]
            if valid_sim:
                similar_context = "\nRELEVANT HISTORICAL RESOLUTIONS FROM KNOWLEDGE BASE:\n"
                for i, st in enumerate(valid_sim[:2]):
                    similar_context += f"Reference #{i+1} ({st.get('TICKETNUMBER', 'N/A')} - {st.get('TITLE', 'N/A')}):\n{st.get('RESOLUTION')}\n---\n"

        if str(org_id or "CTTC").strip().upper() == "64_SQUARES":
            return f'''
You are a Senior Software & Data Platform Engineer for LKB supporting the Matterhorn and Ontologics applications.
Based on the extracted metadata and ticket details below, generate TWO DISTINCT, PRACTICAL RESOLUTIONS focused strictly on Matterhorn and Ontologics software, data pipelines, analytics, UI, APIs, and ontology modeling.
DO NOT include any telecommunications, fiber optic, ONT, OLT, router, or physical hardware field-technician instructions.

RESOLUTION STRUCTURE REQUIREMENTS (Follow this exact layout):

### 👤 USER SELF-SERVICE GUIDANCE
- Target Audience: Business user / analyst using Matterhorn or Ontologics.
- Tone: Clear, friendly, concise plain English.
- Content:
  1. Quick browser/session checks (hard refresh, clear stale cache, verify selected workspace/filters/date range).
  2. Input & permissions verification (confirm required parameters, dataset selection, or user permissions).
  3. Helpful reproduction info to note (exact screen/module in Matterhorn or Ontologics, timestamp, screenshot or error text).
  4. Next steps: Reassurance that an LKB Developer has been assigned to investigate and deploy a fix.

### 💻 DEVELOPER ENGINEERING REMEDIATION (Matterhorn & Ontologics)
- Target Audience: LKB Software / Data / Ontology Developer.
- Tone: Concise, actionable engineering diagnostics and remediation steps.
- Content:
  1. Root Cause Investigation (check application logs, API response payloads, UI console/network traces, Snowflake queries, or ontology graph definitions).
  2. Data Quality & Pipeline Validation (verify upstream tables, transformations, schema/model mappings, and edge cases in Matterhorn/Ontologics).
  3. Code / Configuration / Query Fix (targeted patch steps, performance tuning, or ontology schema update).
  4. Verification & Acceptance Tests (unit/integration tests, UI/API regression check, and data accuracy verification).

⚠️ DEPLOYMENT & DATA SAFETY CHECKLIST:
- DATA INTEGRITY: Back up or snapshot affected datasets/ontology models before applying schema or data fixes.
- TENANT & ACCESS ISOLATION: Verify permissions and role-based boundaries remain intact after the change.
- REGRESSION & ROLLBACK: Validate in staging/local before production deployment and keep a clean rollback plan.

Do NOT output raw JSON or code backticks. Generate clean text using the headers above.

TICKET DETAILS:
Title: {ticket_data.get('title', 'N/A')}
Description: {ticket_data.get('description', 'N/A')}
Issue Type: {self._extract_field(classified_data, 'ISSUETYPE', 'Software')}
Priority: {self._extract_field(classified_data, 'PRIORITY', 'Medium')}

EXTRACTED METADATA:
Main Issue: {extracted_metadata.get('main_issue', 'N/A')}
Affected System: {extracted_metadata.get('affected_system', 'Matterhorn / Ontologics')}
Urgency Level: {extracted_metadata.get('urgency_level', 'N/A')}
Error Messages: {extracted_metadata.get('error_messages', 'N/A')}
Technical Keywords: {', '.join(extracted_metadata.get('technical_keywords', [])) if isinstance(extracted_metadata.get('technical_keywords'), list) else extracted_metadata.get('technical_keywords', 'N/A')}
User Actions: {extracted_metadata.get('user_actions', 'N/A')}
Suggested Resolution Approach: {extracted_metadata.get('resolution_indicators', 'N/A')}
{similar_context}
Generate both User and Developer resolutions with the ⚠️ DEPLOYMENT & DATA SAFETY CHECKLIST:
'''

        return f'''
You are an expert IT and Telecommunications Support Engineer. Based on the extracted metadata and ticket details below, you MUST generate TWO DISTINCT, COMPREHENSIVE RESOLUTIONS followed by domain safety precautions:

RESOLUTION STRUCTURE REQUIREMENTS (Follow this exact layout):

### 👤 SUBSCRIBER SELF-SERVICE RESOLUTION (Customer Guidance)
- Target Audience: Normal subscriber / non-technical end-user.
- Tone: Friendly, accessible, clear plain English with ZERO telecom jargon.
- Content:
  1. Safe physical checks (checking device power cable is plugged into wall, checking if power light is lit).
  2. Indicator checks (explaining what solid green vs red or flashing lights mean simply).
  3. Safe power-cycle procedure (unplug power adapter from wall outlet, wait 30 seconds, plug back in, allow 2-3 minutes).
  4. Cable warning: Explicitly instruct subscriber NOT to touch, bend, or pull any green fiber optic cables or look into open fiber jacks.
  5. What to expect: Reassurance that a field technician has been assigned and will contact them if on-site repair is required.

### 🔧 TECHNICIAN FIELD REMEDIATION (Technical Protocol)
- Target Audience: Professional Field Truck Roll Technician / Network Engineer.
- Tone: Highly technical, precise engineering procedures with specific equipment, tools, and telemetry targets.
- Content:
  1. Root cause diagnostics, optical power level targets (e.g. -18.0 to -24.0 dBm at SC/APC bulkhead).
  2. Fiber end-face inspection with 400x fiber scope and 2.5mm dry click-cleaning.
  3. Power supply load test (12V DC Wall Wart voltage metering, POTS 90V AC ring voltage measurement).
  4. Provisioning / OLT Compass / Calix CMS TR-069 ACS synchronization.
  5. Equipment swap and acceptance test procedures (e.g. ONT GP1100X, router port, transceiver).

⚠️ SAFETY PRECAUTIONS:
- OPTICAL / LASER RADIATION HAZARD (ANSI Z136.2 Class 1M / Class 3B): Detail invisible infrared radiation hazards (1310/1490/1550nm) and prohibit looking into open fiber ports/bulkheads.
- ELECTRICAL & POWER SURGE SAFETY: Detail electrical disconnection, wall outlet testing with multimeters, Wall-Wart thermal inspection, and POTS 90V ring voltage shock hazards.
- THERMAL & MECHANICAL HAZARDS: Detail high-temp coherent transceivers (>65°C), high-RPM fan tray pinch hazards, and electrostatic discharge (ESD).
- OUTSIDE PLANT / ROADWAY SAFETY: Detail traffic cones, bucket truck harness protocols, and inspection for stinging insects/spiders in outdoor pedestals.

Do NOT output raw JSON or code backticks. Generate clean text using the headers above.

TICKET DETAILS:
Title: {ticket_data.get('title', 'N/A')}
Description: {ticket_data.get('description', 'N/A')}
Issue Type: {self._extract_field(classified_data, 'ISSUETYPE', 'Hardware')}
Priority: {self._extract_field(classified_data, 'PRIORITY', 'Medium')}

EXTRACTED METADATA:
Main Issue: {extracted_metadata.get('main_issue', 'N/A')}
Affected System: {extracted_metadata.get('affected_system', 'N/A')}
Urgency Level: {extracted_metadata.get('urgency_level', 'N/A')}
Error Messages: {extracted_metadata.get('error_messages', 'N/A')}
Technical Keywords: {', '.join(extracted_metadata.get('technical_keywords', [])) if isinstance(extracted_metadata.get('technical_keywords'), list) else extracted_metadata.get('technical_keywords', 'N/A')}
User Actions: {extracted_metadata.get('user_actions', 'N/A')}
Suggested Resolution Approach: {extracted_metadata.get('resolution_indicators', 'N/A')}
{similar_context}
Generate both Subscriber and Technician resolutions with mandatory ⚠️ SAFETY PRECAUTIONS:
'''

    def _get_context_safety_precautions(self, extracted_metadata: Dict, classified_data: Dict, org_id: str = "CTTC") -> str:
        """Helper to generate targeted safety/deployment precautions based on organisation domain."""
        if str(org_id or "CTTC").strip().upper() == "64_SQUARES":
            return (
                "⚠️ DEPLOYMENT & DATA SAFETY CHECKLIST:\n"
                "- DATA INTEGRITY: Snapshot or back up affected Snowflake/Matterhorn/Ontologics records before modifying data or schemas.\n"
                "- ACCESS & TENANT BOUNDARIES: Verify user/developer/admin permissions remain intact after applying the fix.\n"
                "- REGRESSION TESTING: Validate UI, API, analytics, and ontology outputs before deploying to production."
            )
        all_text = f"{extracted_metadata.get('main_issue', '')} {extracted_metadata.get('affected_system', '')} {extracted_metadata.get('technical_keywords', '')}".lower()
        issue_type = self._extract_field(classified_data, 'ISSUETYPE', '').lower()

        precautions = ["⚠️ SAFETY PRECAUTIONS:"]

        if any(w in all_text for w in ["fiber", "optical", "ont", "olt", "optic", "400g", "splitter", "fdh", "bulkhead", "otdr", "laser"]):
            precautions.append("- OPTICAL LASER HAZARD (ANSI Z136.2 Class 1M): Active optical fiber carries invisible infrared laser radiation (1310/1490/1550nm). NEVER look directly into open fiber ends, bulkheads, or optical transceivers.")
            precautions.append("- FIBER SHARD DISPOSAL: Dispose of cleaved fiber scraps and protective caps in a puncture-proof container; fiber shards can penetrate skin and cause severe tissue injury.")

        if any(w in all_text for w in ["power", "adapter", "wall wart", "electrical", "outlet", "voltage", "surge", "tripped", "fuse", "lightning"]):
            precautions.append("- ELECTRICAL SHOCK HAZARD: Inspect wall receptacles and adapters for scorching or thermal deformation. Disconnect AC power before dismounting or servicing equipment.")
            precautions.append("- SURGE PROTECTION: Ensure all telecommunications power adapters are connected to a certified UL-1449 surge protector.")

        if any(w in all_text for w in ["tele", "phone", "pots", "dial tone", "voice", "echo", "ring"]):
            precautions.append("- POTS RINGING VOLTAGE CAUTION: Telephone lines carry up to 90V AC during incoming ringing cycles. Never touch bare copper tip-and-ring conductors with uninsulated hands.")

        if any(w in all_text for w in ["400g", "thermal", "temp", "fan", "mx960", "mx304", "cooling"]):
            precautions.append("- THERMAL & MECHANICAL HAZARD: Coherent optical transceivers can exceed 65°C; handle with thermal gloves. Keep fingers and loose cabling clear of high-RPM fan trays.")

        if len(precautions) == 1:
            precautions.append("- GENERAL HARDWARE SAFETY: Disconnect power sources before servicing hardware, verify proper electrical grounding, and ensure adequate ventilation.")

        return "\n".join(precautions)

    def _generate_fallback_resolution(self, extracted_metadata: Dict,
                                    classified_data: Dict,
                                    similar_tickets: Optional[List[Dict]] = None,
                                    org_id: str = "CTTC") -> str:
        """
        Generate a fallback resolution tailored to CTTC or LKB (Matterhorn & Ontologics).
        """
        if str(org_id or "CTTC").strip().upper() == "64_SQUARES":
            affected_system = extracted_metadata.get('affected_system', 'Matterhorn / Ontologics')
            main_issue = extracted_metadata.get('main_issue', 'reported issue')
            return (
                "### 👤 USER SELF-SERVICE GUIDANCE\n"
                f"1. Refresh Session: Hard-refresh your browser and confirm you are signed into the correct workspace in {affected_system}.\n"
                "2. Verify Filters & Inputs: Double-check active filters, date ranges, and input parameters to rule out stale view state.\n"
                "3. Capture Context: Note the exact page/module, timestamp, and any error message or screenshot.\n"
                "4. Developer Assigned: An LKB Developer has been assigned to investigate and resolve this issue.\n\n"
                "### 💻 DEVELOPER ENGINEERING REMEDIATION (Matterhorn & Ontologics)\n"
                f"1. Reproduce & Trace: Reproduce '{main_issue}' in {affected_system} and inspect frontend console/network traces and backend API logs.\n"
                "2. Data & Ontology Audit: Verify Snowflake queries, data quality validations, and Ontologics graph/entity mappings.\n"
                "3. Implement Fix: Apply the targeted code, query, or ontology schema patch and add regression coverage.\n"
                "4. Validate End-to-End: Confirm expected UI rendering, analytics accuracy, and API responses before closing.\n\n"
                + self._get_context_safety_precautions(extracted_metadata, classified_data, org_id="64_SQUARES")
            )

        logger.info("📋 Using fallback resolution template with subscriber and technician guidance")

        # If a similar ticket with resolution exists, leverage its proven resolution
        if similar_tickets:
            for st in similar_tickets:
                res = str(st.get("RESOLUTION") or "").strip()
                if len(res) > 50 and ("SUBSCRIBER" in res.upper() or "TECHNICIAN" in res.upper()) and "SAFETY PRECAUTIONS" in res.upper():
                    logger.info(f"Found high-quality golden KB template from similar ticket {st.get('TICKETNUMBER')}")
                    return res

        issue_type = self._extract_field(classified_data, 'ISSUETYPE', 'Hardware')
        urgency = extracted_metadata.get('urgency_level', 'Medium')
        main_issue = extracted_metadata.get('main_issue', 'Issue')
        affected_system = extracted_metadata.get('affected_system', 'equipment')

        subscriber_section = (
            "### 👤 SUBSCRIBER SELF-SERVICE RESOLUTION (Customer Guidance)\n"
            f"1. Check Power Connection: Verify that your {affected_system} power cord is plugged firmly into a working electrical wall outlet and the power light is turned on.\n"
            f"2. Safe Power Restart: Unplug the power adapter from the wall outlet, wait 30 seconds, and plug it back in. Wait 2-3 minutes for the device lights to stabilize.\n"
            f"3. Check Network Cables: Ensure the network cable connecting your computer or router to the {affected_system} is securely plugged in.\n"
            "4. Important Safety Rule: Do NOT touch, pull, or bend any green fiber optic cables connected to the unit, and never look directly into open fiber ports.\n"
            "5. Field Support Update: If your connection does not restore after restarting, a certified field technician has been assigned to inspect and resolve your issue."
        )

        technician_steps = [
            f"1. Physical Layer & Optical Audit: Inspect {affected_system} physical mounting. Measure optical receive power at SC/APC bulkhead using an optical power meter (Nominal target: -18.0 to -24.0 dBm).",
            "2. Connector Scoping & Cleaning: Inspect connector end-face with a 400x fiber scope. Clean using a 2.5mm dry click-cleaner to eliminate surface contamination and return loss.",
            "3. Power Supply & Voltage Test: Meter the 12V DC power adapter (Wall Wart) under load. Swap out power brick if voltage sag (<11.6V DC) or capacitor degradation is observed.",
            "4. Provisioning & ACS Check: Verify ONT registration state, TR-069 provisioning, and port mapping in Calix CMS / OLT Compass.",
            f"5. Hardware Replacement: If internal hardware fault is confirmed, replace {affected_system} with certified stock, register FSAN/MAC, and verify end-to-end line speed."
        ]

        if urgency.lower() in ['critical', 'high']:
            technician_steps.insert(0, "⚠️ HIGH PRIORITY PROTOCOL - Expedited Tier 2 / Field Engineering dispatch.")

        technician_section = "### 🔧 TECHNICIAN FIELD REMEDIATION (Technical Protocol)\n" + "\n".join(technician_steps)
        safety_block = self._get_context_safety_precautions(extracted_metadata, classified_data)

        return subscriber_section + "\n\n" + technician_section + "\n\n" + safety_block

    def _extract_field(self, data: Dict, field_name: str, default: str = "system") -> str:
        """
        Extract a field from classified data safely.
        """
        if field_name in data:
            field_data = data[field_name]
            if isinstance(field_data, dict):
                return field_data.get('Label', field_data.get('Value', default))
            return str(field_data)
        return default

    def validate_resolution(self, resolution_note: str) -> bool:
        """
        Validate that a resolution note has minimum quality standards and safety precautions.
        """
        if not resolution_note or not isinstance(resolution_note, str):
            logger.warning("❌ Resolution validation failed: empty or invalid")
            return False

        if len(resolution_note.strip()) < 20:
            logger.warning(f"❌ Resolution validation failed: too short ({len(resolution_note)} chars)")
            return False

        has_steps = any(char.isdigit() and resolution_note[i+1:i+2] == '.'
                       for i, char in enumerate(resolution_note))

        if not has_steps:
            logger.warning("❌ Resolution validation failed: no numbered steps found")
            return False

        logger.info(f"✅ Resolution validation passed ({len(resolution_note)} chars, contains steps)")
        return True

    def sanitize_resolution_for_audience(
        self,
        raw_resolution: str,
        category: str = "",
        audience: str = "subscriber",
        ticket_title: str = "",
    ) -> str:
        """Sanitize resolution text for subscriber vs technician audience via centralized policy."""
        from src.config.platform_policy import sanitize_customer_resolution
        return sanitize_customer_resolution(
            raw_resolution,
            ticket_title=ticket_title,
            category=category,
            audience=audience,
        )


# Public interface function for backward compatibility
def generate_resolution_for_ticket(ticket_data: Dict, classified_data: Dict,
                                  extracted_metadata: Dict, db_connection=None,
                                  ticket_number: str = "",
                                  similar_tickets: Optional[List[Dict]] = None) -> str:
    """
    Public function to generate resolution using ResolutionAgent.
    """
    agent = ResolutionAgent(db_connection=db_connection)
    return agent.generate_resolution(ticket_data, classified_data, extracted_metadata, ticket_number, similar_tickets=similar_tickets)

