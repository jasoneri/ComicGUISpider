# -*- coding: utf-8 -*-
from __future__ import annotations

import ast
from dataclasses import dataclass
import json
import re

from variables import COOKIES_SUPPORT

SITE_AUTH_KEYS: dict[str, tuple[str, ...]] = {
    "ehentai": ("ipb_member_id", "ipb_pass_hash", "igneous"),
    "jm": ("AVS",),
    "nhentai": ("csrftoken", "sessionid"),
    "manhuagui": ("country", "isAdult"),
    "dm5": ("isAdult",),
    "mangabz": ("mangabz_cookie_enable",),
    "comicabc": (),
}

_CURL_COOKIE_HEADER_RE = re.compile(r"""(?:-H|--header)\s+['"]cookie\s*:\s*([^'"]+)['"]""", re.IGNORECASE)
_CURL_COOKIE_FLAG_RE = re.compile(r"""(?:-b|--cookie)\s+['"]([^'"]+)['"]""")


@dataclass(frozen=True, slots=True)
class CookieDiagnosis:
    site: str
    parsed: dict[str, str]
    present_key_fields: tuple[str, ...]
    missing_key_fields: tuple[str, ...]
    status: str  # "ok" | "missing" | "empty"
    summary: str


def site_key_fields(site: str) -> tuple[str, ...]:
    normalized = str(site or "").strip().lower()
    ordered = list(SITE_AUTH_KEYS.get(normalized, ()))
    for key in sorted(COOKIES_SUPPORT.get(normalized, set())):
        if key not in ordered:
            ordered.append(key)
    return tuple(ordered)


def mask_cookie_value(value: str) -> str:
    text = str(value or "")
    if not text:
        return ""
    if len(text) <= 4:
        return "*" * len(text)
    if len(text) <= 8:
        return f"{text[:2]}...{text[-2:]}"
    return f"{text[:4]}...{text[-4:]}"


def _normalize_cookie_dict(raw: dict) -> dict[str, str]:
    result: dict[str, str] = {}
    for key, val in raw.items():
        k = str(key or "").strip()
        if not k:
            continue
        result[k] = "" if val is None else str(val).strip()
    return result


def _parse_header_pairs(header_text: str) -> dict[str, str]:
    body = header_text.strip()
    if body.lower().startswith("cookie:"):
        body = body.split(":", 1)[1].strip()
    result: dict[str, str] = {}
    for segment in re.split(r"[;\r\n]+", body):
        item = segment.strip()
        if not item or "=" not in item:
            continue
        key, val = item.split("=", 1)
        k = key.strip().strip("'\"")
        v = val.strip().strip("'\"")
        if k and not any(ch.isspace() for ch in k):
            result[k] = v
    return result


def _parse_netscape_lines(text: str) -> dict[str, str]:
    result: dict[str, str] = {}
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        parts = raw_line.rstrip("\r\n").split("\t")
        if len(parts) >= 7:
            key = parts[5].strip()
            val = parts[6].strip()
            if key:
                result[key] = val
    return result


def parse_cookies_text(raw: str) -> dict[str, str]:
    text = str(raw or "").strip()
    if not text:
        return {}

    if text.lower().startswith("curl "):
        match = _CURL_COOKIE_HEADER_RE.search(text) or _CURL_COOKIE_FLAG_RE.search(text)
        if match:
            parsed = _parse_header_pairs(match.group(1))
            if parsed:
                return parsed

    body = re.sub(r"^\s*cookies\s*=\s*", "", text)
    if body.startswith("{") and body.endswith("}"):
        try:
            obj = json.loads(body)
            if isinstance(obj, dict):
                return _normalize_cookie_dict(obj)
        except json.JSONDecodeError:
            pass
        try:
            obj = ast.literal_eval(body)
            if isinstance(obj, dict):
                return _normalize_cookie_dict(obj)
        except (SyntaxError, ValueError):
            pass

    if "\t" in text:
        netscape = _parse_netscape_lines(text)
        if netscape:
            return netscape

    header_pairs = _parse_header_pairs(text)
    if header_pairs:
        return header_pairs

    raise ValueError("无法识别 Cookie 格式（支持 Header k=v; k2=v2 / Netscape / JSON / dict）")


def diagnose_cookies(site: str, cookies: dict[str, str] | None) -> CookieDiagnosis:
    normalized_site = str(site or "").strip().lower()
    data = _normalize_cookie_dict(cookies or {})
    keys = site_key_fields(normalized_site)
    present = tuple(k for k in keys if data.get(k))
    missing = tuple(k for k in keys if not data.get(k))

    if not data:
        hint = f"（需 {', '.join(keys)}）" if keys else ""
        return CookieDiagnosis(
            site=normalized_site, parsed=data, present_key_fields=(), missing_key_fields=keys,
            status="empty", summary=f"未配置{hint}",
        )
    if missing:
        return CookieDiagnosis(
            site=normalized_site, parsed=data, present_key_fields=present, missing_key_fields=missing,
            status="missing", summary=f"缺关键键: {', '.join(missing)}",
        )
    return CookieDiagnosis(
        site=normalized_site, parsed=data, present_key_fields=present, missing_key_fields=(),
        status="ok", summary=f"已就绪 ({len(data)} 项)",
    )


def format_cookies_for_edit(cookies: dict[str, str]) -> str:
    data = _normalize_cookie_dict(cookies)
    if not data:
        return ""
    lines = [f"{k!r}: {v!r}," for k, v in data.items()]
    return "{\n" + "\n".join(lines) + "\n}"
