from __future__ import annotations

import asyncio
from dataclasses import asdict, is_dataclass
from typing import Any, Mapping

from server.errors import ServerRuntimeError
from server.redaction import redact_sensitive_payload, redact_sensitive_text
from server.runtime_sessions import ServerSessionCatalog


def _normalize_provider(provider: str) -> str:
    normalized = str(provider or "").strip().lower()
    if not normalized:
        raise ServerRuntimeError("invalid_provider", "provider must not be empty")
    return normalized


def _run_login_check_sync(provider: str, username: str) -> Any:
    import utils.website.login as login_mod

    return login_mod.run_login_check(provider, username=username)


def _run_checkin_sync(provider: str) -> Any:
    import utils.website.account as account_mod

    return account_mod.run_checkin(provider)


def _run_fetch_favorites_sync(provider: str) -> tuple[bool, Any]:
    import utils.website.account as account_mod

    supported = account_mod.resolve_favorites_spec(provider) is not None
    books = account_mod.run_fetch_favorites(provider)
    return supported, books


def _json_compatible(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(k): _json_compatible(v) for k, v in value.items()}
    if isinstance(value, tuple):
        return [_json_compatible(item) for item in value]
    if isinstance(value, list):
        return [_json_compatible(item) for item in value]
    return value


def _serialize_favorite_book(catalog: ServerSessionCatalog, book: Any, fallback_idx: int) -> dict[str, Any]:
    if isinstance(book, Mapping):
        return _json_compatible(dict(book))
    book_key = catalog.book_key(book, fallback_idx)
    return catalog.book_dto(book, book_key)


async def check_account(provider: str, *, username: str = "") -> dict[str, Any]:
    normalized = _normalize_provider(provider)
    try:
        raw = await asyncio.to_thread(_run_login_check_sync, normalized, str(username or ""))
    except ServerRuntimeError:
        raise
    except Exception as exc:
        raise ServerRuntimeError(
            "account_check_failed",
            redact_sensitive_text(f"account check failed for {normalized}: {exc}"),
        ) from exc
    if not isinstance(raw, Mapping):
        raise ServerRuntimeError(
            "account_check_failed",
            f"unexpected account check result type for {normalized}: {type(raw).__name__}",
        )
    payload = _json_compatible(dict(raw))
    payload["provider"] = str(payload.get("provider") or normalized)
    status = str(payload.get("status") or "fail")
    payload["status"] = status
    payload["ok"] = bool(payload.get("ok")) if "ok" in payload else status == "pass"
    return redact_sensitive_payload(payload)


async def checkin_account(provider: str) -> dict[str, Any]:
    normalized = _normalize_provider(provider)
    try:
        raw = await asyncio.to_thread(_run_checkin_sync, normalized)
    except ServerRuntimeError:
        raise
    except Exception as exc:
        raise ServerRuntimeError(
            "account_checkin_failed",
            redact_sensitive_text(f"account checkin failed for {normalized}: {exc}"),
        ) from exc
    if isinstance(raw, Mapping):
        payload = _json_compatible(dict(raw))
    elif is_dataclass(raw):
        payload = _json_compatible(asdict(raw))
    else:
        raise ServerRuntimeError(
            "account_checkin_failed",
            f"unexpected account checkin result type for {normalized}: {type(raw).__name__}",
        )
    payload["provider"] = str(payload.get("provider") or normalized)
    payload["ok"] = bool(payload.get("ok", False))
    payload["already"] = bool(payload.get("already", False))
    payload["message"] = str(payload.get("message") or "")
    return redact_sensitive_payload(payload)


async def fetch_account_favorites(provider: str) -> dict[str, Any]:
    normalized = _normalize_provider(provider)
    try:
        supported, raw_books = await asyncio.to_thread(_run_fetch_favorites_sync, normalized)
    except ServerRuntimeError:
        raise
    except Exception as exc:
        raise ServerRuntimeError(
            "account_favorites_failed",
            redact_sensitive_text(f"account favorites fetch failed for {normalized}: {exc}"),
        ) from exc
    if not isinstance(raw_books, (list, tuple)):
        raise ServerRuntimeError(
            "account_favorites_failed",
            f"unexpected account favorites result type for {normalized}: {type(raw_books).__name__}",
        )
    catalog = ServerSessionCatalog()
    books = [_serialize_favorite_book(catalog, book, idx) for idx, book in enumerate(raw_books, start=1)]
    payload = {
        "provider": normalized,
        "supported": bool(supported),
        "count": len(books),
        "books": books,
    }
    return redact_sensitive_payload(payload)
