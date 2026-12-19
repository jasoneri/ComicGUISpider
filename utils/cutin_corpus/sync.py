"""Dual-tier remote manifest sync manager for cutin_resident.db and cutin_live.db."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import threading
import time
from urllib.parse import urlsplit

import httpx
from loguru import logger

from utils.website.core import Cache
from utils.website.preprocess import (
    DB_CACHE_TTL_HOURS,
    ReleaseAssetCache,
    build_release_http_client,
    file_sha256,
)
from variables import ASSETS_FALLBACK, GITHUB_CUTIN_LIVE_BASE, VER

from .store import CutinCorpusStore

LIVE_TTL_HOURS = 84  # Twice per week (3.5 days)
MANIFEST_ASSET_NAME = "cutin_manifest.json"
RESIDENT_ASSET_NAME = "cutin_resident.db"
LIVE_ASSET_NAME = "cutin_live.db"


def _is_https_asset_url(url: object) -> bool:
    """Return True iff *url* is a syntactically clean https:// URL."""
    if not isinstance(url, str):
        return False
    raw = url.strip()
    if not raw or any(ch == "\\" or ord(ch) <= 0x20 or ord(ch) == 0x7F for ch in raw):
        return False
    try:
        parts = urlsplit(raw)
    except ValueError:
        return False
    return parts.scheme.lower() == "https" and bool(parts.hostname)


@dataclass(frozen=True, slots=True)
class SyncOutcome:
    checked: bool
    manifest_ok: bool = False
    resident_ready: bool = False
    resident_cache_hit: bool = False
    live_ready: bool = False
    live_cache_hit: bool = False
    error: str | None = None


class CorpusSyncManager:
    """Coordinate VER-triggered resident updates and 84h live updates via cutin_manifest.json."""

    LIVE_TTL_HOURS = LIVE_TTL_HOURS

    def __init__(
        self,
        store: CutinCorpusStore | None = None,
        *,
        manifest_urls: tuple[str, ...] | None = None,
        resident_urls: tuple[str, ...] | None = None,
        live_urls: tuple[str, ...] | None = None,
        client_ver: str | None = None,
        timeout: float = 10.0,
    ):
        self.store = store or CutinCorpusStore(client_ver=client_ver)
        self._manifest_urls_override = manifest_urls
        self._resident_urls_override = resident_urls
        self._live_urls_override = live_urls
        self._client_ver_override = client_ver
        self.timeout = float(timeout)
        self._cancelled = False
        self._cancel_lock = threading.Lock()
        self._active_loop: asyncio.AbstractEventLoop | None = None
        self._active_task: asyncio.Task | None = None

    @property
    def client_ver(self) -> str:
        return str(self._client_ver_override if self._client_ver_override is not None else VER)

    def cancel(self) -> None:
        with self._cancel_lock:
            self._cancelled = True
            loop = self._active_loop
            task = self._active_task
        if loop is not None and task is not None and not loop.is_closed():
            try:
                loop.call_soon_threadsafe(task.cancel)
            except RuntimeError as exc:
                logger.debug(f"[cutin_sync] cancel signal skipped (loop closed): {exc}")

    def reset_cancel(self) -> None:
        with self._cancel_lock:
            self._cancelled = False

    @staticmethod
    def _default_cutin_urls(asset_name: str) -> tuple[str, ...]:
        clean = asset_name.lstrip("/")
        return (
            f"{GITHUB_CUTIN_LIVE_BASE.rstrip('/')}/{clean}",
            f"{ASSETS_FALLBACK.rstrip('/')}/{clean}",
        )

    def _resolve_manifest_urls(self) -> tuple[str, ...]:
        if self._manifest_urls_override is not None:
            return tuple(self._manifest_urls_override)
        return self._default_cutin_urls(MANIFEST_ASSET_NAME)

    def _resolve_resident_urls(self) -> tuple[str, ...]:
        if self._resident_urls_override is not None:
            return tuple(self._resident_urls_override)
        return self._default_cutin_urls(RESIDENT_ASSET_NAME)

    def _resolve_live_urls(self) -> tuple[str, ...]:
        if self._live_urls_override is not None:
            return tuple(self._live_urls_override)
        return self._default_cutin_urls(LIVE_ASSET_NAME)

    def _is_live_missing_or_expired(self) -> bool:
        live_path = self.store.live_db_path
        if not live_path.is_file() or live_path.stat().st_size <= 0:
            return True
        return Cache._is_expired(live_path, self.LIVE_TTL_HOURS)

    def should_check_manifest(self, *, force: bool = False) -> bool:
        if force:
            return True
        last_ver = self.store.get_sync_state("last_cgs_ver")
        if last_ver != self.client_ver:
            return True
        if (
            self.store.get_sync_state("resident_in_manifest") == "1"
            and (
                not self.store.resident_db_path.is_file()
                or self.store.resident_db_path.stat().st_size <= 0
            )
        ):
            return True
        if self._is_live_missing_or_expired():
            return True
        return False

    @staticmethod
    def _build_default_client() -> httpx.AsyncClient:
        return build_release_http_client(retries=1)

    async def _fetch_manifest(self, client: httpx.AsyncClient) -> tuple[dict | None, str | None]:
        errors: list[str] = []
        for url in self._resolve_manifest_urls():
            if self._cancelled:
                return None, "cancelled"
            try:
                resp = await client.get(url, follow_redirects=True, timeout=self.timeout)
                resp.raise_for_status()
                payload = resp.json()
                if not isinstance(payload, dict):
                    raise ValueError("manifest payload is not a JSON object")
                return payload, None
            except Exception as exc:
                errors.append(f"{url}: {exc}")
        return None, "; ".join(errors) if errors else "no manifest URLs"

    async def sync(
        self,
        *,
        force: bool = False,
        data_client: httpx.AsyncClient | None = None,
    ) -> SyncOutcome:
        """Perform non-fatal dual-tier sync; always soft-fails silently to logs when offline/404."""
        self._cancelled = False
        if not self.should_check_manifest(force=force):
            return SyncOutcome(
                checked=False,
                manifest_ok=False,
                resident_ready=self.store.resident_db_path.is_file(),
                resident_cache_hit=True,
                live_ready=self.store.live_db_path.is_file(),
                live_cache_hit=True,
            )

        owns_client = data_client is None
        client = data_client if data_client is not None else self._build_default_client()
        loop = asyncio.get_running_loop()
        task = asyncio.current_task()
        with self._cancel_lock:
            self._active_loop = loop
            self._active_task = task
        try:
            manifest, err = await self._fetch_manifest(client)
            self.store.set_sync_state("last_manifest_check_ts", str(int(time.time())))
            if manifest is None:
                logger.debug(f"[cutin_sync] manifest unavailable (soft-fail): {err}")
                return SyncOutcome(
                    checked=True,
                    manifest_ok=False,
                    resident_ready=self.store.resident_db_path.is_file(),
                    live_ready=self.store.live_db_path.is_file(),
                    error=err,
                )

            if self._cancelled:
                return SyncOutcome(checked=True, manifest_ok=True, error="cancelled")

            resident_ready = self.store.resident_db_path.is_file()
            resident_cache_hit = False
            live_ready = self.store.live_db_path.is_file()
            live_cache_hit = False

            # --- Tier 1: resident (VER bump or SHA change, optional in manifest) ---
            res_entry = manifest.get("resident")
            if isinstance(res_entry, dict):
                self.store.set_sync_state("resident_in_manifest", "1")
                remote_sha = str(res_entry.get("sha256") or "").strip().lower() or None
                explicit_url = str(res_entry.get("url") or "").strip()
                fallback_url = str(res_entry.get("fallback_url") or "").strip()
                if explicit_url and not _is_https_asset_url(explicit_url):
                    logger.debug(f"[cutin_sync] ignoring non-https resident url: {explicit_url!r}")
                    explicit_url = ""
                if fallback_url and not _is_https_asset_url(fallback_url):
                    logger.debug(f"[cutin_sync] ignoring non-https resident fallback_url: {fallback_url!r}")
                    fallback_url = ""
                local_sha = self.store.get_sync_state("resident_sha256")
                ver_changed = self.store.get_sync_state("last_cgs_ver") != self.client_ver
                need_resident = (
                    force
                    or ver_changed
                    or (not self.store.resident_db_path.is_file())
                    or bool(remote_sha and remote_sha != local_sha)
                )
                if need_resident and not self._cancelled:
                    res_urls = self._resolve_resident_urls()
                    if explicit_url and explicit_url not in res_urls:
                        res_urls = (explicit_url, *res_urls)
                    asset = ReleaseAssetCache(
                        name="cutin_resident",
                        db_path=self.store.resident_db_path,
                        download_urls=res_urls,
                        extra_fallback_urls=(fallback_url,) if fallback_url else (),
                        data_client=client,
                        timeout=int(max(5, self.timeout)),
                        cache_ttl_hours=DB_CACHE_TTL_HOURS,
                        expected_sha256=remote_sha,
                        verify_sqlite=True,
                    )
                    res_result = await asset.ensure(force=force)
                    resident_ready = res_result.ready
                    resident_cache_hit = res_result.cache_hit
                    if res_result.ready:
                        self.store.set_sync_state("last_cgs_ver", self.client_ver)
                        try:
                            self.store.set_sync_state("resident_sha256", file_sha256(self.store.resident_db_path))
                        except OSError as exc:
                            logger.warning(f"[cutin_sync] failed to persist resident_sha256: {exc}")
                    else:
                        logger.debug(f"[cutin_sync] resident download skipped/failed: {res_result.errors}")
            else:
                self.store.set_sync_state("resident_in_manifest", "0")
                if self.store.get_sync_state("last_cgs_ver") != self.client_ver:
                    self.store.set_sync_state("last_cgs_ver", self.client_ver)

            # --- Tier 2: live (84h TTL or SHA change) ---
            live_entry = manifest.get("live")
            if isinstance(live_entry, dict) and not self._cancelled:
                remote_sha = str(live_entry.get("sha256") or "").strip().lower() or None
                explicit_url = str(live_entry.get("url") or "").strip()
                fallback_url = str(live_entry.get("fallback_url") or "").strip()
                if explicit_url and not _is_https_asset_url(explicit_url):
                    logger.debug(f"[cutin_sync] ignoring non-https live url: {explicit_url!r}")
                    explicit_url = ""
                if fallback_url and not _is_https_asset_url(fallback_url):
                    logger.debug(f"[cutin_sync] ignoring non-https live fallback_url: {fallback_url!r}")
                    fallback_url = ""
                local_sha = self.store.get_sync_state("live_sha256")
                need_live = (
                    force
                    or self._is_live_missing_or_expired()
                    or bool(remote_sha and remote_sha != local_sha)
                )
                if need_live:
                    live_urls = self._resolve_live_urls()
                    if explicit_url and explicit_url not in live_urls:
                        live_urls = (explicit_url, *live_urls)
                    asset = ReleaseAssetCache(
                        name="cutin_live",
                        db_path=self.store.live_db_path,
                        download_urls=live_urls,
                        extra_fallback_urls=(fallback_url,) if fallback_url else (),
                        data_client=client,
                        timeout=int(max(5, self.timeout)),
                        cache_ttl_hours=self.LIVE_TTL_HOURS,
                        expected_sha256=remote_sha,
                        verify_sqlite=True,
                    )
                    live_result = await asset.ensure(force=force)
                    live_ready = live_result.ready
                    live_cache_hit = live_result.cache_hit
                    if live_result.ready:
                        try:
                            self.store.set_sync_state("live_sha256", file_sha256(self.store.live_db_path))
                        except OSError as exc:
                            logger.warning(f"[cutin_sync] failed to persist live_sha256: {exc}")
                    else:
                        logger.debug(f"[cutin_sync] live download skipped/failed: {live_result.errors}")

            return SyncOutcome(
                checked=True,
                manifest_ok=True,
                resident_ready=resident_ready,
                resident_cache_hit=resident_cache_hit,
                live_ready=live_ready,
                live_cache_hit=live_cache_hit,
            )
        except asyncio.CancelledError:
            if not self._cancelled:
                raise
            return SyncOutcome(
                checked=True,
                manifest_ok=False,
                resident_ready=self.store.resident_db_path.is_file(),
                live_ready=self.store.live_db_path.is_file(),
                error="cancelled",
            )
        except Exception as exc:
            logger.debug(f"[cutin_sync] unexpected soft-fail during sync: {exc}")
            return SyncOutcome(
                checked=True,
                manifest_ok=False,
                resident_ready=self.store.resident_db_path.is_file(),
                live_ready=self.store.live_db_path.is_file(),
                error=str(exc),
            )
        finally:
            with self._cancel_lock:
                self._active_loop = None
                self._active_task = None
            if owns_client:
                await asyncio.shield(client.aclose())
