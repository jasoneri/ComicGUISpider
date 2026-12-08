from __future__ import annotations

from typing import Any, Sequence

from utils.log_redaction import (
    REDACTED,
    SENSITIVE_KEY_PARTS,
    is_sensitive_key,
    redact_sensitive_payload as _redact_sensitive_payload,
    redact_sensitive_text,
)


def redact_sensitive_payload(
    value: Any,
    *,
    sensitive_key_parts: Sequence[str] = SENSITIVE_KEY_PARTS,
) -> Any:
    if hasattr(value, "model_dump"):
        value = value.model_dump()
    return _redact_sensitive_payload(
        value,
        sensitive_key_parts=sensitive_key_parts,
    )


__all__ = [
    "REDACTED",
    "SENSITIVE_KEY_PARTS",
    "is_sensitive_key",
    "redact_sensitive_payload",
    "redact_sensitive_text",
]
