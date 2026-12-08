#!/usr/bin/python
# -*- coding: utf-8 -*-
"""Single source of truth for text, payload, loguru sink, and stdlib logging redaction.

Covers:
- Proxy addresses (including credentialed URLs & IPv6), preserving non-proxy hostnames.
- Cookie / Set-Cookie headers, cookie/cookies mappings and inline pairs.
- Authorization / Proxy-Authorization / Bearer / Basic / Digest / API key headers.
- Passwords (WebDAV, generic, prefixed/suffixed) and tokens/secrets (Discord, auth, client).
- Structured payloads (dicts, HAR-style `{name, value}` headers, Pydantic models, lists/tuples).

Consumers:
- loguru file sinks: ``redacting_sink(path, **file_kwargs)``
- stdlib logging (Scrapy/Twisted): ``install_stdlib_record_redaction()``
- ``utils.server_control`` and ``server.redaction`` (which delegates cleanly here)
"""
from __future__ import annotations

import logging
import re
import traceback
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

# 键值之间允许的引号/空白（分隔符后的引号归属 val 分支，避免吞掉开引号造成半截泄漏）
_GAP = r"(?P<gap>[\s'\"]*[=:][\s]*)"

# ---- server_control 原有 4 条正则（扩展引号/JSON 形态 Authorization: Bearer，保持幂等）----
_BEARER_WITH_AUTH_RE = re.compile(
    r"(?i)([\"']?(?:Proxy-)?Authorization[\"']?\s*[:=]\s*[\"']?Bearer\s+)(?!" + re.escape(REDACTED) + r")[^\s\"',|}\]]+"
)
_BEARER_RE = re.compile(r"(?i)(Bearer\s+)[A-Za-z0-9._~+\-/=_]{16,}")
_JSON_TOKEN_DQ_RE = re.compile(r'(?i)("token"\s*:\s*")[^"]+(")')
_JSON_TOKEN_SQ_RE = re.compile(r"(?i)('token'\s*:\s*')[^']+(')")

# 代理地址带凭据：http://user:pass@host:port / user:pass@host:port /
# http://user:pass@[2001:db8::1]:9090（M1：主机段含括号 IPv6）
# 语义：剥凭据、保留 scheme/host/port（R4 的「留主机」适用于非 proxy 位置的
# 普通 URL，如 traceback 里的请求地址；proxy 位置的值由 _PROXY_KV_RE 整值脱敏）
_CRED_URL_RE = re.compile(
    r"(?<![A-Za-z0-9._%+\-])"
    r"(?P<scheme>(?:[A-Za-z][A-Za-z0-9+.\-]{1,9}:)?(?://)?)"
    r"(?P<netloc>[A-Za-z0-9._%+\-]{1,64}:[^\s/'\"<>,;|]{1,128}@(?:[A-Za-z0-9.\-]+|\[[0-9A-Fa-f:.]+\])(?:\:\d{1,5})?)"
)

# Cookie / Set-Cookie 头：值整段脱敏，头名保留
_COOKIE_HEADER_RE = re.compile(
    r"(?i)(?<![A-Za-z0-9_\-])(?P<key>(?:set-)?cookie)(?![A-Za-z0-9_\-])"
    r"(?P<gap>\s*:\s*)"
    r"(?!\s*[\"']?" + re.escape(REDACTED) + r")"
    r"[^\r\n]+"
)

# cookies / set-cookie / *_cookies 字典、列表、引号值或裸键值
_COOKIES_KV_RE = re.compile(
    r"(?i)(?<![A-Za-z0-9_\-])(?P<key>(?:[a-z0-9_-]*[-_])?(?:set[-_])?cookies?)(?![A-Za-z0-9_\-])"
    + _GAP
    + r"(?!\s*[\"']?" + re.escape(REDACTED) + r")"
    r"(?P<val>\{[^{}]*\}|\[[^\]]*\]|'[^']*'|\"[^\"]*\"|[^\r\n|},]+)"
)

# Authorization / Proxy-Authorization / X-Api-Key 任意值（Bearer 已由前面的规则处理；
# 未加引号的值贪婪到行尾，覆盖 "Basic xxx" / "Digest xxx" 这类两段式）
_AUTH_KV_RE = re.compile(
    r"(?i)(?<![A-Za-z0-9_\-])(?P<key>proxy-authorization|authorization|x-api-key|rv[-_]backend[-_]secret|x[-_]secret)(?![A-Za-z0-9_\-])"
    + _GAP
    + r"(?!\s*[\"']?(?:Bearer\b|" + re.escape(REDACTED) + r"))"
    r"(?P<val>\"[^\"]*\"|'[^']*'|[^\r\n]+)"
)

# 密码（WebDAV 及任意 *password*/*passwd*/pwd 键值）
_PASSWORD_KV_RE = re.compile(
    r"(?i)(?<![A-Za-z0-9_\-])(?P<key>[a-z0-9_-]*(?:password|passwd)|pwd)(?![A-Za-z0-9_\-])"
    + _GAP
    + r"(?!\s*[\"']?" + re.escape(REDACTED) + r")"
    r"(?P<val>\"[^\"]*\"|'[^']*'|[^\s,|}\]]+)"
)

# token / secret / api_key 键值（未加引号的值 ≥8 位 tokenish；引号值或容器值全覆盖）
_TOKEN_KV_RE = re.compile(
    r"(?i)(?<![A-Za-z0-9_\-])(?P<key>[a-z0-9_-]*(?:token|secret)|api_?key)(?![A-Za-z0-9_\-])"
    + _GAP
    + r"(?!\s*[\"']?" + re.escape(REDACTED) + r")"
    r"(?P<val>\{[^{}]*\}|\[[^\]]*\]|\"[^\"]*\"|'[^']*'|[A-Za-z0-9._+*/=\-]{8,})"
)

# proxy / proxies 键值：整值脱敏，统一口径（M2 主线裁定）——无论 scheme、有无凭据、
# 是否 IPv6，一律 <redacted>，占位符后不得残留值的任何部分；字典/列表形态同规则。
_PROXY_KV_RE = re.compile(
    r"(?i)(?<![A-Za-z0-9_\-])(?P<key>proxies|proxy)(?![A-Za-z0-9_\-])"
    + _GAP
    + r"(?P<val>\"[^\"]*\"|'[^']*'"
    r"|\{[^{}]*\}"
    r"|\[(?:[^\[\]]|\[[^\[\]]*\])*\](?![^\s|},)\];])"
    r"|[^'\"\s|},);]+)"
)


def _kv_repl(match: "re.Match[str]") -> str:
    val = match.group("val")
    key, gap = match.group("key"), match.group("gap")
    if val == REDACTED:
        return match.group(0)
    if len(val) >= 2 and val[0] == val[-1] and val[0] in "'\"":
        if val[1:-1] == REDACTED:
            return match.group(0)
        return f"{key}{gap}{val[0]}{REDACTED}{val[-1]}"
    return f"{key}{gap}{REDACTED}"


def _proxy_kv_repl(match: "re.Match[str]") -> str:
    val = match.group("val")
    key, gap = match.group("key"), match.group("gap")
    if val == REDACTED:
        return match.group(0)
    if len(val) >= 2 and val[0] == val[-1] and val[0] in "'\"":
        if val[1:-1] == REDACTED:
            return match.group(0)
        return f"{key}{gap}{val[0]}{REDACTED}{val[-1]}"
    if val.startswith("[") and val.endswith("]"):
        if val[1:-1] == REDACTED:
            return match.group(0)
        return f"{key}{gap}[{REDACTED}]"
    if val.startswith("{") and val.endswith("}"):
        if val[1:-1] == REDACTED:
            return match.group(0)
        return f"{key}{gap}{{{REDACTED}}}"
    return f"{key}{gap}{REDACTED}"


def _cred_url_repl(match: "re.Match[str]") -> str:
    netloc = match.group("netloc")
    host = netloc.rsplit("@", 1)[1]
    return f"{match.group('scheme')}{host}"


# 有序规则表：先具体（旧规则/结构化形态），后兜底；proxy 整值脱敏排在
# 凭据剥离之后——带凭据的 URL 已被上一条剥成 host:port，这里直接整值替换
_REDACTION_RULES: tuple[tuple["re.Pattern[str]", object], ...] = (
    (_BEARER_WITH_AUTH_RE, r"\1" + REDACTED),
    (_BEARER_RE, r"\1" + REDACTED),
    (_JSON_TOKEN_DQ_RE, r"\1" + REDACTED + r"\2"),
    (_JSON_TOKEN_SQ_RE, r"\1" + REDACTED + r"\2"),
    (_CRED_URL_RE, _cred_url_repl),
    (_COOKIE_HEADER_RE, r"\g<key>\g<gap>" + REDACTED),
    (_COOKIES_KV_RE, _kv_repl),
    (_AUTH_KV_RE, _kv_repl),
    (_PASSWORD_KV_RE, _kv_repl),
    (_TOKEN_KV_RE, _kv_repl),
    (_PROXY_KV_RE, _proxy_kv_repl),
)


def is_sensitive_key(
    key: str,
    *,
    sensitive_key_parts: Sequence[str] = SENSITIVE_KEY_PARTS,
) -> bool:
    """Return True when a mapping/header key contains any sensitive key substring."""
    lowered = str(key).lower()
    return any(part in lowered for part in sensitive_key_parts)


def redact_sensitive_text(text: str) -> str:
    """Redact sensitive tokens, cookies, credentials, and proxies from text; idempotent."""
    if not text:
        return ""
    value = str(text)
    for pattern, repl in _REDACTION_RULES:
        value = pattern.sub(repl, value)
    return value


def redact_sensitive_payload(
    value: Any,
    *,
    sensitive_key_parts: Sequence[str] = SENSITIVE_KEY_PARTS,
) -> Any:
    """Recursively redact sensitive keys, HAR-style `{name, value}` headers, and string leaves."""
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


class RedactingSink:
    """包装文件 sink：写入前对整行（含 loguru 渲染的异常堆栈）统一脱敏。

    ``message.record`` 透传给内层 sink，loguru FileSink 的时间式轮转不受影响。
    """

    def __init__(self, inner):
        self._inner = inner

    def write(self, message):
        record = getattr(message, "record", None)
        text = str(message)
        redacted = redact_sensitive_text(text)
        if redacted != text:
            if record is not None:
                redacted_message = message.__class__(redacted)
                redacted_message.record = record
                message = redacted_message
            else:
                message = redacted
        return self._inner.write(message)

    def __getattr__(self, item):
        return getattr(self._inner, item)


def redacting_sink(path, **file_kwargs) -> RedactingSink:
    """构造带脱敏的 loguru 文件 sink。

    内层直接用 loguru 的 FileSink（rotation/retention 等行为与
    ``logger.add(path, **file_kwargs)`` 一致）。FileSink 位于 loguru 私有
    模块（0.7.x），loguru 升级时需复核此导入。
    """
    from loguru._file_sink import FileSink

    return RedactingSink(FileSink(str(path), **file_kwargs))


_stdlib_factory_installed = False


def install_stdlib_record_redaction() -> None:
    """stdlib logging 记录工厂脱敏（幂等）。

    在 record 生成期把 msg/args 合并成整行并脱敏，异常堆栈转存为已脱敏的
    exc_text。位于任何 handler 之下，Scrapy 每次 crawl 重建 root handler
    也不受影响。
    """
    global _stdlib_factory_installed
    if _stdlib_factory_installed:
        return
    _stdlib_factory_installed = True
    previous_factory = logging.getLogRecordFactory()

    def redacting_factory(*args, **kwargs):
        record = previous_factory(*args, **kwargs)
        try:
            message = record.getMessage()
        except Exception:
            # msg/args 不匹配是既有问题：保持原语义，让 Formatter.format
            # 走 handleError 暴露，工厂期不改变行为。
            return record
        record.msg = redact_sensitive_text(message)
        record.args = ()
        exc_info = record.exc_info
        if exc_info and exc_info[0] is not None:
            record.exc_text = redact_sensitive_text(
                "".join(traceback.format_exception(*exc_info))
            )
            record.exc_info = None
        return record

    logging.setLogRecordFactory(redacting_factory)
