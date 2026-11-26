"""
Four-Tier Data Classification Governance (Phase 5).

Defines Public, Internal, Confidential, and Restricted data classes with field-level
redaction helpers so passwords, tokens, keys, and secrets never enter API responses,
AI prompts, or logs.
"""

from enum import Enum
from typing import Any, Dict


class DataClassification(str, Enum):
    PUBLIC = "Public"
    INTERNAL = "Internal"
    CONFIDENTIAL = "Confidential"
    RESTRICTED = "Restricted"


FIELD_CLASSIFICATION: Dict[str, DataClassification] = {
    "password": DataClassification.RESTRICTED,
    "password_hash": DataClassification.RESTRICTED,
    "technician_password": DataClassification.RESTRICTED,
    "user_password": DataClassification.RESTRICTED,
    "admin_password": DataClassification.RESTRICTED,
    "access_token": DataClassification.RESTRICTED,
    "refresh_token": DataClassification.RESTRICTED,
    "private_key": DataClassification.RESTRICTED,
    "webhook_secret": DataClassification.RESTRICTED,
    "app_password": DataClassification.RESTRICTED,
    "useremail": DataClassification.CONFIDENTIAL,
    "user_email": DataClassification.CONFIDENTIAL,
    "phonenumber": DataClassification.CONFIDENTIAL,
    "phone_number": DataClassification.CONFIDENTIAL,
    "technicianemail": DataClassification.CONFIDENTIAL,
    "description": DataClassification.CONFIDENTIAL,
    "resolution": DataClassification.INTERNAL,
}


def strip_restricted_fields(record: Dict[str, Any]) -> Dict[str, Any]:
    """Return a shallow copy with all Restricted fields removed."""
    return {
        k: v
        for k, v in (record or {}).items()
        if FIELD_CLASSIFICATION.get(str(k).strip().lower()) != DataClassification.RESTRICTED
    }
