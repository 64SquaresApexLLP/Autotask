"""
Inbound Email & Webhook Attachment Security Guard (Phase 5 / SEC-08).

Secures existing inbound webhook and email image/file attachment handling:
  - Strict MIME-type & file-extension allowlists
  - Maximum file size enforcement
  - Safe path traversal-free naming inside org-scoped storage (`attachments/<org_id>/`)
  - Malware scanner hook interface
  - Per-download TenantContext & ticket ownership authorisation check
"""

import mimetypes
import os
import re
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, Optional

from src.security.guards import ticket_belongs_to_org, ticket_belongs_to_user
from src.security.tenant_context import AuthorizationError, TenantContext

ALLOWED_ATTACHMENT_MIMES = {
    "image/png",
    "image/jpeg",
    "image/jpg",
    "image/webp",
    "image/bmp",
    "image/tiff",
    "application/pdf",
    "text/plain",
    "text/csv",
}

ALLOWED_ATTACHMENT_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tiff", ".pdf", ".txt", ".csv"}
MAX_ATTACHMENT_BYTES = int(os.getenv("MAX_ATTACHMENT_BYTES", str(10 * 1024 * 1024)))  # 10 MB default


class AttachmentSecurityError(ValueError):
    """Raised when an inbound attachment fails MIME, extension, size, or malware checks."""


@dataclass(frozen=True)
class StoredAttachmentMeta:
    attachment_id: str
    organisation_id: str
    ticket_number: str
    safe_filename: str
    storage_relpath: str
    mime_type: str
    size_bytes: int


class AttachmentSecurityGuard:
    """Enforces MIME, size, extension, malware hook, and org-scoped access on attachments."""

    def __init__(
        self,
        base_storage_dir: Optional[str] = None,
        malware_scanner: Optional[Callable[[bytes, str], bool]] = None,
    ):
        root = base_storage_dir or os.path.join(
            os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
            "data",
            "attachments",
        )
        self.base_dir = Path(root).resolve()
        self.malware_scanner = malware_scanner

    def validate_and_prepare(
        self,
        ctx: TenantContext,
        *,
        ticket_number: str,
        original_filename: str,
        content_bytes: bytes,
        declared_mime: Optional[str] = None,
    ) -> StoredAttachmentMeta:
        if not ctx or not ctx.organisation_id:
            raise AuthorizationError("TenantContext required to store attachment")

        raw_name = os.path.basename(original_filename or "attachment")
        ext = Path(raw_name).suffix.lower()
        if ext not in ALLOWED_ATTACHMENT_EXTS:
            raise AttachmentSecurityError(f"File extension '{ext}' is not permitted")

        size = len(content_bytes or b"")
        if size <= 0 or size > MAX_ATTACHMENT_BYTES:
            raise AttachmentSecurityError(f"Attachment size {size} bytes exceeds limit ({MAX_ATTACHMENT_BYTES})")

        guessed_mime, _ = mimetypes.guess_type(raw_name)
        mime_clean = (declared_mime or guessed_mime or "application/octet-stream").split(";")[0].strip().lower()
        if mime_clean not in ALLOWED_ATTACHMENT_MIMES:
            raise AttachmentSecurityError(f"MIME type '{mime_clean}' is not permitted")

        # Basic magic-byte validation for images/PDFs so spoofed executable extensions fail
        if ext == ".pdf" and not content_bytes.startswith(b"%PDF-"):
            raise AttachmentSecurityError("File header does not match declared PDF format")
        if ext == ".png" and not content_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
            raise AttachmentSecurityError("File header does not match declared PNG format")

        if self.malware_scanner and not self.malware_scanner(content_bytes, raw_name):
            raise AttachmentSecurityError("Attachment rejected by malware scanner")

        safe_org = re.sub(r"[^A-Z0-9_]", "_", ctx.organisation_id.upper())
        safe_ticket = re.sub(r"[^A-Za-z0-9._-]", "_", ticket_number or "UNASSIGNED")
        att_id = str(uuid.uuid4())
        safe_name = f"{att_id}{ext}"
        relpath = f"{safe_org}/{safe_ticket}/{safe_name}"

        return StoredAttachmentMeta(
            attachment_id=att_id,
            organisation_id=ctx.organisation_id,
            ticket_number=ticket_number,
            safe_filename=safe_name,
            storage_relpath=relpath,
            mime_type=mime_clean,
            size_bytes=size,
        )

    def authorize_download(self, ctx: TenantContext, meta: StoredAttachmentMeta, ticket_record: Dict[str, Any]) -> Path:
        """Enforce tenant isolation + subscriber ticket ownership before returning storage path."""
        if meta.organisation_id != ctx.organisation_id or not ticket_belongs_to_org(ticket_record, ctx):
            raise AuthorizationError("Cross-organisation attachment access denied")
        if ctx.role.lower() == "user" and not ticket_belongs_to_user(ticket_record, ctx):
            raise AuthorizationError("Subscriber is not authorised to access this ticket attachment")

        target = (self.base_dir / meta.storage_relpath).resolve()
        org_root = (self.base_dir / re.sub(r"[^A-Z0-9_]", "_", ctx.organisation_id.upper())).resolve()
        if org_root not in target.parents:
            raise AuthorizationError("Invalid attachment storage path")
        return target
