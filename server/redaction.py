from __future__ import annotations

import re
from typing import Any, Mapping, Sequence

REDACTED = "<redacted>"
SENSITIVE_KEY_PARTS: tuple[str, ...] = (
    "token",
    "authorization",
    "password",
    "secret",
    "cookie",
    "cookies",
)

_SENSITIVE_CONTAINER_RE = re.compile(
    r"""(?i)(\b(?:set-cookie|cookies?|[a-z0-9_-]*(?:token|authorization|password|secret)[a-z0-9_-]*)\b\s*[:=]\s*|["'][^"'\r\n]*(?:set-cookie|cookies?|token|authorization|password|secret)[^"'\r\n]*["']\s*:\s*)(?:\{[^{}\r\n]*\}|\[[^\[\]\r\n]*\])"""
)
_QUOTED_SENSITIVE_PAIR_RE = re.compile(
    r"""(?i)(["'][^"'\r\n]*(?:set-cookie|cookies?|token|authorization|password|secret)[^"'\r\n]*["']\s*:\s*)(["'])(?!<redacted>\2)(?:\\.|[^\\])*?\2"""
)
_AUTH_SCHEME_RE = re.compile(r"(?i)\b(bearer|basic|digest)\s+(?!<redacted>)[^\s,;\"'\}]+")
_COOKIE_HEADER_RE = re.compile(
    r"(?i)\b(set-cookie|cookies?)\s*([:=])\s*(?!<redacted>)[^\r\n\"'\}]+"
)
_SENSITIVE_ASSIGNMENT_RE = re.compile(
    r"(?i)\b([a-z0-9_-]*(?:token|authorization|password|secret)[a-z0-9_-]*)\s*([:=])\s*(?!<redacted>|(?:bearer|basic|digest)\s+<redacted>)[^\s,;\"'\}]+"
)


def is_sensitive_key(
    key: str,
    *,
    sensitive_key_parts: Sequence[str] = SENSITIVE_KEY_PARTS,
) -> bool:
    lowered = str(key).lower()
    return any(part in lowered for part in sensitive_key_parts)


def redact_sensitive_text(text: str) -> str:
    value = str(text)
    if not value:
        return value
    value = _SENSITIVE_CONTAINER_RE.sub(rf"\1{REDACTED}", value)
    value = _QUOTED_SENSITIVE_PAIR_RE.sub(rf"\1\2{REDACTED}\2", value)
    value = _AUTH_SCHEME_RE.sub(rf"\1 {REDACTED}", value)
    value = _COOKIE_HEADER_RE.sub(lambda match: f"{match.group(1)}{match.group(2)}{' ' if match.group(2) == ':' else ''}{REDACTED}", value)
    value = _SENSITIVE_ASSIGNMENT_RE.sub(lambda match: f"{match.group(1)}{match.group(2)}{' ' if match.group(2) == ':' else ''}{REDACTED}", value)
    return value


def redact_sensitive_payload(
    value: Any,
    *,
    sensitive_key_parts: Sequence[str] = SENSITIVE_KEY_PARTS,
) -> Any:
    if hasattr(value, "model_dump"):
        value = value.model_dump()
    if isinstance(value, Mapping):
        lowered_map = {str(k).lower(): k for k in value.keys()}
        is_named_sensitive_header = (
            "name" in lowered_map
            and "value" in lowered_map
            and is_sensitive_key(
                str(value.get(lowered_map["name"]) or ""),
                sensitive_key_parts=sensitive_key_parts,
            )
        )
        redacted: dict[str, Any] = {}
        for key, item in value.items():
            key_text = str(key)
            if is_sensitive_key(key_text, sensitive_key_parts=sensitive_key_parts):
                redacted[key_text] = REDACTED
            elif is_named_sensitive_header and key_text.lower() == "value":
                redacted[key_text] = REDACTED
            else:
                redacted[key_text] = redact_sensitive_payload(
                    item, sensitive_key_parts=sensitive_key_parts
                )
        return redacted
    if isinstance(value, list):
        return [
            redact_sensitive_payload(item, sensitive_key_parts=sensitive_key_parts)
            for item in value
        ]
    if isinstance(value, tuple):
        return tuple(
            redact_sensitive_payload(item, sensitive_key_parts=sensitive_key_parts)
            for item in value
        )
    if isinstance(value, str):
        return redact_sensitive_text(value)
    return value
