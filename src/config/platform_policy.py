"""
Centralized Platform Policy for CTTC AutoTask.

Provides SLA targets, domain eligibility rules, ticket domain classification,
and two-tier resolution safety sanitization shared across agents, API endpoints,
reconciliation scripts, and regression suites.
"""

import re
from typing import Any, Dict, List, Optional, Tuple, Union


SLA_POLICY: Dict[str, float] = {
    "critical": 2.0,
    "high": 8.0,
    "medium": 24.0,
    "low": 48.0,
}

DOMAIN_ELIGIBILITY_RULES: Dict[str, Dict[str, Any]] = {
    "carrier_routing": {
        "allowed_roles": ["OLT / Network Engineer", "Office / NOC Technician", "Network Engineer"],
        "keywords": [
            "bgp", "evpn", "qinq", "mpls", "mx960", "mx304", "olt",
            "pe router", "routing", "core infrastructure", "vlan", "encapsulation",
        ],
        "fallback_queue": "TECH-ENG-01",
    },
    "ont_optical": {
        "allowed_roles": ["ONT Specialist", "OLT / Network Engineer", "Office / NOC Technician"],
        "keywords": [
            "ont", "optical", "tr-069", "acs", "provisioning", "dbm",
            "pon", "gpon", "xgpon", "calix", "fsan",
        ],
        "fallback_queue": "TECH-ONT-01",
    },
    "truck_roll_hardware": {
        "allowed_roles": ["Truck Roll Technician", "ONT Specialist"],
        "keywords": [
            "truck roll", "wiring", "wall wart", "power supply", "cpe",
            "patch cord", "field", "physical", "hardware", "splice", "cable",
        ],
        "fallback_queue": "TECH-TR-01",
    },
    "general_support": {
        "allowed_roles": [
            "Truck Roll Technician", "ONT Specialist",
            "Office / NOC Technician", "OLT / Network Engineer",
            "Technician", "L1 Support", "L2 Support", "Senior Technician",
        ],
        "keywords": [],
        "fallback_queue": "TECH-ENG-01",
    },
}

_PRIVILEGED_CLI_PATTERNS = [
    r"\bset\s+interfaces\b",
    r"\bcommit(\s+and-quit)?\b",
    r"\bconfigure\s+(terminal|exclusive|private)\b",
    r"\bssh\s+root@",
    r"\bsudo\b",
    r"\bjunos\b",
    r"\bmx960\b",
    r"\bmx304\b",
    r"\bcalix\s+cms\b",
    r"\bolt\s+compass\b",
]

_PHYSICAL_FIBER_PATTERNS = [
    r"\bsc/apc\b",
    r"\bpatch\s+cord\b",
    r"\bisopropyl\s+alcohol\b",
    r"\boptical\s+power\s+meter\b",
    r"\b400x\s+fiber\s+scope\b",
    r"\bdry\s+click-cleaner\b",
    r"\b90v\s+ac\b",
    r"\blaser\s+aperture\b",
]


def get_sla_target_hours(priority: Optional[str]) -> float:
    """Return SLA resolution target in hours for a priority label."""
    key = str(priority or "medium").strip().lower()
    return SLA_POLICY.get(key, SLA_POLICY["medium"])


def classify_ticket_domain(ticket_or_text: Union[str, Dict[str, Any]]) -> str:
    """Classify a ticket dict or combined text into a canonical operational domain."""
    if isinstance(ticket_or_text, dict):
        text = " ".join(
            str(ticket_or_text.get(k) or "")
            for k in ("TITLE", "title", "DESCRIPTION", "description", "TICKETCATEGORY", "ticket_category", "ISSUETYPE", "issue_type")
        ).lower()
    else:
        text = str(ticket_or_text or "").lower()

    for domain in ("carrier_routing", "ont_optical", "truck_roll_hardware"):
        if any(kw in text for kw in DOMAIN_ELIGIBILITY_RULES[domain]["keywords"]):
            return domain
    return "general_support"


def is_technician_domain_eligible(
    domain_or_tech: Union[str, Dict[str, Any]],
    role_or_domain: str,
    specializations: Optional[List[str]] = None,
) -> Tuple[bool, str]:
    """
    Evaluate whether a technician is eligible for a ticket domain.

    Supports both:
      - (domain: str, role: str, specializations: list)
      - (tech_dict: dict, domain: str)
    """
    if isinstance(domain_or_tech, dict):
        tech = domain_or_tech
        domain = str(role_or_domain or "general_support").strip().lower()
        role = str(tech.get("ROLE") or tech.get("role") or tech.get("technician_role") or "").strip()
        specs = tech.get("SPECIALIZATIONS") or tech.get("specializations") or []
    else:
        domain = str(domain_or_tech or "general_support").strip().lower()
        role = str(role_or_domain or "").strip()
        specs = specializations or []

    rule = DOMAIN_ELIGIBILITY_RULES.get(domain, DOMAIN_ELIGIBILITY_RULES["general_support"])
    allowed_roles = [r.lower() for r in rule["allowed_roles"]]
    role_l = role.lower()

    if role_l in allowed_roles or any(ar in role_l for ar in allowed_roles):
        return True, f"Role '{role}' is authorised for domain '{domain}'"

    if isinstance(specs, str):
        specs_list = [s.strip().lower() for s in specs.split(",") if s.strip()]
    else:
        specs_list = [str(s).strip().lower() for s in specs if str(s).strip()]

    if domain == "carrier_routing" and any(k in specs_list for k in ("bgp", "evpn", "routing", "olt", "core infrastructure")):
        if "truck roll" not in role_l and "ont specialist" not in role_l:
            return True, f"Specializations {specs_list} qualify for '{domain}'"

    return False, f"Role '{role}' is not in allowed roles {rule['allowed_roles']} for domain '{domain}'"


def inspect_resolution_safety(resolution_text: Optional[str], audience: str = "subscriber") -> Tuple[bool, List[str]]:
    """Inspect resolution notes for privileged CLI commands or unsafe physical steps."""
    text = str(resolution_text or "")
    if not text.strip() or str(audience or "").strip().lower() not in ("user", "subscriber", "customer"):
        return True, []

    violations: List[str] = []
    lowered = text.lower()
    # If already properly separated, inspect only the customer-visible part
    if "[Engineering & Operations Protocol]" in text:
        customer_part = text.split("[Engineering & Operations Protocol]")[0]
        lowered = customer_part.lower()

    for pat in _PRIVILEGED_CLI_PATTERNS:
        if re.search(pat, lowered):
            violations.append(f"privileged_cli:{pat}")
    for pat in _PHYSICAL_FIBER_PATTERNS:
        if re.search(pat, lowered):
            violations.append(f"unsafe_physical:{pat}")

    return len(violations) == 0, violations


def sanitize_customer_resolution(
    resolution_text: Optional[str],
    ticket_title: str = "",
    category: str = "",
    audience: str = "subscriber",
) -> str:
    """
    Preserve safe subscriber instructions unchanged and quarantine unsafe CLI/field
    operations behind an [Engineering & Operations Protocol] section.
    """
    raw = str(resolution_text or "").strip()
    if not raw:
        return raw

    if str(audience or "").strip().lower() not in ("user", "subscriber", "customer"):
        return raw

    if "[Customer Notice]" in raw and "[Engineering & Operations Protocol]" in raw:
        return raw

    is_safe, _ = inspect_resolution_safety(raw, audience="subscriber")
    if is_safe:
        return raw

    customer_notice = (
        "1. [Customer Notice]: Please verify device power and external Ethernet cable connections, "
        "or power-cycle only your indoor consumer router if safe to do so. Do not touch fiber-optic cabling "
        "or modify router/network equipment settings. A certified technician has been assigned to handle the technical remediation."
    )
    return f"{customer_notice}\n\n2. [Engineering & Operations Protocol]: {raw}"


def filter_resolution_for_role(resolution_text: Optional[str], role: str = "user") -> str:
    """Return customer-safe resolution text for subscribers and full text for staff."""
    raw = str(resolution_text or "")
    if not raw.strip():
        return raw

    role_l = str(role or "user").strip().lower()
    if role_l in ("technician", "developer", "admin", "super_admin"):
        return raw

    # Two-tier markers used across CTTC & LKB resolution agents
    if "[Engineering & Operations Protocol]" in raw:
        customer_part = raw.split("[Engineering & Operations Protocol]", 1)[0].strip()
        return customer_part

    for staff_marker in (
        "### 🔧 TECHNICIAN FIELD REMEDIATION",
        "### 💻 DEVELOPER ENGINEERING REMEDIATION",
    ):
        if staff_marker in raw:
            return raw.split(staff_marker, 1)[0].strip()

    sanitized = sanitize_customer_resolution(raw, audience="subscriber")
    if "[Engineering & Operations Protocol]" in sanitized:
        return sanitized.split("[Engineering & Operations Protocol]", 1)[0].strip()
    return sanitized


def validate_platform_policy() -> bool:
    """Validate required SLA, domain eligibility, and policy invariants at startup."""
    required_priorities = {"critical", "high", "medium", "low"}
    if not required_priorities.issubset(set(SLA_POLICY.keys())):
        raise ValueError("SLA_POLICY missing required priority keys")
    if any(v <= 0 for v in SLA_POLICY.values()):
        raise ValueError("SLA_POLICY hours must be positive")
    for domain in ("carrier_routing", "ont_optical", "truck_roll_hardware"):
        rule = DOMAIN_ELIGIBILITY_RULES.get(domain)
        if not rule or not rule.get("allowed_roles") or not rule.get("fallback_queue"):
            raise ValueError(f"Invalid domain eligibility rule for {domain}")
    return True
