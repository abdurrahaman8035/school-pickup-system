"""Input validation, file upload signature verification, and path traversal defenses."""

import os
import re
from typing import Optional, Set

_SAFE_SCHOOL_CODE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
_DANGEROUS_SVG_PATTERNS = re.compile(
    rb"(<\s*script|javascript\s*:|on\w+\s*=|<\s*iframe|<\s*object|<\s*embed)",
    re.IGNORECASE
)


def sanitize_school_code(code: Optional[str]) -> Optional[str]:
    """
    Validate and normalize a school code string so it cannot be used for
    open-redirect, path traversal, or header injection attacks.
    """
    if not code or not isinstance(code, str):
        return None
    cleaned = code.strip()
    if not cleaned or not _SAFE_SCHOOL_CODE_RE.match(cleaned):
        return None
    return cleaned.upper()


def verify_safe_target_path(base_dir: str, target_path: str) -> bool:
    """
    Ensure that target_path resolves strictly inside base_dir (CWE-22 Path Traversal defense).
    """
    real_base = os.path.realpath(base_dir)
    real_target = os.path.realpath(target_path)
    return real_target.startswith(real_base + os.sep)


def validate_uploaded_file_bytes(
    filename: str,
    content: bytes,
    allowed_extensions: Set[str],
    max_size_bytes: int,
    max_size_label: str = "5MB",
    item_label: str = "File"
) -> Optional[str]:
    """
    Perform defense-in-depth validation on uploaded file bytes:
    1. Reject null bytes or empty filenames.
    2. Enforce allowed extension whitelist.
    3. Reject empty (0-byte) or oversized payloads.
    4. Block disguised executables/scripts (PE/MZ, ELF, PHP, HTML/JS).
    5. Verify magic file signatures for PNG, JPEG, GIF, WEBP, PDF, and SVG.
    Returns None if valid, or a descriptive error string if rejected.
    """
    if not filename or "\x00" in filename:
        return "Invalid filename."

    ext = os.path.splitext(filename.strip())[1].lower()
    if ext not in allowed_extensions:
        allowed_str = ", ".join(sorted(allowed_extensions))
        return f"Unsupported file format '{ext}'. Allowed: {allowed_str}"

    if not content or len(content) == 0:
        return f"{item_label} cannot be empty."

    if len(content) > max_size_bytes:
        return f"{item_label} exceeds maximum allowed size of {max_size_label}."

    # Block disguised binary executables or server scripts regardless of extension
    if content.startswith(b"MZ") or content.startswith(b"\x7fELF") or content.startswith(b"<?php"):
        return f"Malicious or executable file content rejected for {item_label}."

    # Verify magic bytes per extension
    if ext == ".png":
        if not content.startswith(b"\x89PNG\r\n\x1a\n"):
            return f"Invalid PNG file signature for {item_label}."
    elif ext in (".jpg", ".jpeg"):
        if not content.startswith(b"\xff\xd8\xff"):
            return f"Invalid JPEG file signature for {item_label}."
    elif ext == ".gif":
        if not (content.startswith(b"GIF87a") or content.startswith(b"GIF89a")):
            return f"Invalid GIF file signature for {item_label}."
    elif ext == ".webp":
        if not (len(content) >= 12 and content.startswith(b"RIFF") and content[8:12] == b"WEBP"):
            return f"Invalid WEBP file signature for {item_label}."
    elif ext == ".pdf":
        if not content.startswith(b"%PDF-"):
            return f"Invalid PDF document signature for {item_label}."
    elif ext == ".svg":
        if _DANGEROUS_SVG_PATTERNS.search(content):
            return f"Unsafe SVG content containing scripts or event handlers is not allowed."
        if b"<svg" not in content.lower():
            return f"Invalid SVG file content for {item_label}."

    return None
