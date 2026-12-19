# -*- coding: utf-8 -*-
from __future__ import annotations

from dataclasses import dataclass
import logging
import time
from typing import TYPE_CHECKING, Callable

from variables import Spider

if TYPE_CHECKING:
    import httpx

_logger = logging.getLogger(__name__)

OK_THRESHOLD_MS = 700
WARN_THRESHOLD_MS = 1600
JITTER_WARN_THRESHOLD_MS = 400

SITE_DEFAULT_PROBE_URLS: dict[int, str] = {
    int(Spider.MANGA_COPY): "https://www.2026copy.com",
    int(Spider.JM): "https://18comic.vip",
    int(Spider.WNACG): "https://www.wnacg.com",
    int(Spider.EHENTAI): "https://e-hentai.org",
    int(Spider.MANGABZ): "https://www.mangabz.com",
    int(Spider.HITOMI): "https://hitomi.la",
    int(Spider.H_COMIC): "https://h-comic.com",
    int(Spider.NHENTAI): "https://nhentai.net",
    int(Spider.JESTFUL): "https://jestful.net",
    int(Spider.MANHUAGUI): "https://www.manhuagui.com",
    int(Spider.DM5): "https://www.dm5.com",
    int(Spider.COMICABC): "https://www.8comic.com",
    int(Spider.MH1234): "https://m.wmh1234.com",
    int(Spider.JCOMIC): "https://jcomic.net",
    int(Spider.RUMANHUA): "https://www.rumanhua2.com",
    int(Spider.MANGADEX): "https://mangadex.org",
}


@dataclass(frozen=True, slots=True)
class LatencyResult:
    site_index: int
    target_url: str
    status: str  # "ok" | "warn" | "degraded" | "bad" | "idle"
    latency_ms: int | None
    via_proxy: bool
    error: str = ""
    loss_rate: float = 0.0
    jitter_ms: int = 0
    samples: int = 1

    @property
    def display_text(self) -> str:
        if self.status == "idle":
            return ""
        if self.latency_ms is None or (self.status == "bad" and self.error and self.loss_rate >= 1.0):
            return "● 超时" if self.error == "timeout" else "● 不可达"
        if self.loss_rate > 0.0:
            loss_pct = int(round(self.loss_rate * 100))
            return f"🟡 丢包 {loss_pct}%"
        return f"● {self.latency_ms}ms"

    @property
    def tooltip_text(self) -> str:
        if self.status == "idle":
            return ""
        mode = "代理" if self.via_proxy else "直连"
        parts = [f"模式: {mode}"]
        if self.latency_ms is not None:
            parts.append(f"延迟: {self.latency_ms}ms")
        else:
            parts.append("状态: 超时" if self.error == "timeout" else "状态: 不可达")
        if self.jitter_ms > 0:
            parts.append(f"抖动: {self.jitter_ms}ms")
        loss_pct = int(round(max(0.0, self.loss_rate) * 100))
        parts.append(f"丢包率: {loss_pct}%")
        if self.status == "degraded" and self.error:
            parts.append(f"受限: {self.error}")
        return " | ".join(parts)

    @property
    def summary_text(self) -> str:
        return self.tooltip_text


def classify_latency(
    latency_ms: int | None, *, ok: bool = True, loss_rate: float = 0.0, jitter_ms: int = 0
) -> str:
    if not ok or latency_ms is None or latency_ms < 0 or loss_rate >= 1.0:
        return "bad"
    if latency_ms > WARN_THRESHOLD_MS or loss_rate > 0.5:
        return "bad"
    if loss_rate > 0.0 or latency_ms >= OK_THRESHOLD_MS or jitter_ms >= JITTER_WARN_THRESHOLD_MS:
        return "warn"
    return "ok"


def normalize_probe_url(raw: str | None) -> str:
    value = str(raw or "").strip().rstrip("/")
    if not value:
        return ""
    if value.startswith(("http://", "https://")):
        return value
    return f"https://{value}"


def resolve_site_probe_url(site_index: int, *, gui_site_runtime=None) -> str:
    idx = int(site_index)
    if idx == int(Spider.HITOMI):
        return SITE_DEFAULT_PROBE_URLS[int(Spider.HITOMI)]
    candidates: list[str] = []
    if gui_site_runtime is not None:
        peek = getattr(gui_site_runtime, "peek_cached_domain", None)
        if callable(peek):
            if cached := peek():
                candidates.append(str(cached))
        provider = getattr(gui_site_runtime, "provider", None)
        if provider is not None and getattr(provider, "domain", None):
            candidates.append(str(provider.domain))
        reqer = getattr(gui_site_runtime, "reqer", None)
        if reqer is not None and getattr(reqer, "domain", None):
            candidates.append(str(reqer.domain))
        provider_cls = getattr(gui_site_runtime, "provider_cls", None)
        if provider_cls is not None:
            if getattr(provider_cls, "domain", None):
                candidates.append(str(provider_cls.domain))
            pub = getattr(provider_cls, "publish_urls", None)
            if isinstance(pub, (list, tuple)) and pub:
                candidates.append(str(pub[0]))
    if default_url := SITE_DEFAULT_PROBE_URLS.get(idx):
        candidates.append(default_url)
    for item in candidates:
        url = normalize_probe_url(item)
        if url:
            return url
    return ""


def resolve_site_probe_verify(site_index: int, *, gui_site_runtime=None) -> bool | None:
    """Resolve provider TLS verify override (e.g. verify=False) for site latency probing."""
    provider_cls = getattr(gui_site_runtime, "provider_cls", None) if gui_site_runtime is not None else None
    if provider_cls is None:
        return None
    html_verify = getattr(provider_cls, "preview_html_verify", None)
    if html_verify is not None:
        return bool(html_verify)
    transport_cfg_fn = getattr(provider_cls, "preview_transport_config", None)
    if callable(transport_cfg_fn):
        cfg = transport_cfg_fn() or {}
        if isinstance(cfg, dict) and cfg.get("verify") is not None:
            return bool(cfg["verify"])
    return None


def build_proxy_url(proxies) -> str | None:
    if not proxies:
        return None
    if isinstance(proxies, str):
        items = [p.strip() for p in proxies.split(",") if p.strip()]
    else:
        items = [str(p or "").strip() for p in proxies if str(p or "").strip()]
    if not items:
        return None
    first = items[0]
    if "://" not in first:
        return f"http://{first}"
    return first


def probe_site_latency(
    site_index: int,
    url: str,
    *,
    proxy: str | None = None,
    timeout: float = 4.0,
    samples: int = 2,
    verify: object = None,
    requester: Callable[..., object] | None = None,
    client_factory: Callable[..., httpx.Client] | None = None,
) -> LatencyResult:
    target = normalize_probe_url(url)
    via_proxy = bool(proxy)
    total_samples = max(1, int(samples or 1))
    if not target:
        return LatencyResult(
            site_index=site_index, target_url="", status="bad", latency_ms=None,
            via_proxy=via_proxy, error="no_url", loss_rate=1.0, jitter_ms=0, samples=total_samples,
        )
    import httpx
    from utils import get_httpx_verify

    latencies: list[int] = []
    timeouts = 0
    last_error = ""
    shield_error = ""
    degraded_error = ""
    last_failed_elapsed: int | None = None

    def _record_sample(elapsed_ms: int, status_code: int) -> None:
        nonlocal last_error, shield_error, degraded_error, last_failed_elapsed
        if status_code >= 500:
            last_error = f"http_{status_code}"
            last_failed_elapsed = elapsed_ms
        elif status_code == 403:
            shield_error = "http_403"
            latencies.append(elapsed_ms)
        elif status_code == 429:
            degraded_error = "http_429"
            latencies.append(elapsed_ms)
        else:
            latencies.append(elapsed_ms)

    def _timed_probe_request(
        send_head: Callable[[], object],
        send_get_range: Callable[[], object],
        use_get_range: bool,
    ) -> tuple[int, int, bool]:
        t0 = time.perf_counter()
        if use_get_range:
            resp = send_get_range()
        else:
            resp = send_head()
            if int(getattr(resp, "status_code", 200)) == 405:
                use_get_range = True
                t0 = time.perf_counter()
                resp = send_get_range()
        elapsed_ms = max(1, int(round((time.perf_counter() - t0) * 1000)))
        return elapsed_ms, int(getattr(resp, "status_code", 200)), use_get_range

    def _run_one(sample_fn: Callable[[], tuple[int, int]]) -> None:
        nonlocal timeouts, last_error
        try:
            elapsed_ms, status_code = sample_fn()
            _record_sample(elapsed_ms, status_code)
        except (httpx.TimeoutException, TimeoutError):
            timeouts += 1
            last_error = "timeout"
        except (httpx.HTTPError, httpx.InvalidURL, ValueError, OSError) as exc:
            last_error = type(exc).__name__

    def _run_curl_probe() -> bool:
        nonlocal timeouts, last_error
        try:
            from curl_cffi import requests as curl_requests
            from curl_cffi.curl import CurlError
            from curl_cffi.requests.exceptions import RequestException
        except ImportError:
            return False

        curl_session = None
        for profile in ("chrome146", "chrome"):
            session_kw: dict[str, object] = {
                "impersonate": profile,
                "timeout": timeout,
                "verify": False if verify is None else bool(verify),
            }
            if proxy:
                session_kw["proxy"] = proxy
            try:
                curl_session = curl_requests.Session(**session_kw)
                break
            except (CurlError, RequestException, ValueError, TypeError, OSError) as exc:
                _logger.debug("curl_cffi session init failed for profile=%s: %s", profile, exc)
                curl_session = None
        if curl_session is None:
            return False

        def _is_curl_timeout(exc: BaseException) -> bool:
            msg = str(exc).lower()
            return (
                isinstance(exc, TimeoutError)
                or getattr(exc, "code", None) == 28
                or "timed out" in msg
                or "timeout" in msg
            )

        use_get_range = False
        if hasattr(curl_session, "headers") and isinstance(getattr(curl_session, "headers", None), dict):
            curl_session.headers.setdefault("Referer", target)
        try:
            for _ in range(total_samples):
                try:
                    elapsed_ms, code, use_get_range = _timed_probe_request(
                        lambda: curl_session.head(target, allow_redirects=True),
                        lambda: curl_session.get(target, headers={"Range": "bytes=0-0"}, allow_redirects=True),
                        use_get_range,
                    )
                    _record_sample(elapsed_ms, code)
                except (CurlError, RequestException, TimeoutError, OSError, ValueError) as exc:
                    if not use_get_range and isinstance(exc, (CurlError, RequestException)) and not _is_curl_timeout(exc):
                        try:
                            use_get_range = True
                            t0 = time.perf_counter()
                            resp = curl_session.get(target, headers={"Range": "bytes=0-0"}, allow_redirects=True)
                            elapsed_ms = max(1, int(round((time.perf_counter() - t0) * 1000)))
                            _record_sample(elapsed_ms, int(getattr(resp, "status_code", 200)))
                            continue
                        except (CurlError, RequestException, TimeoutError, OSError, ValueError) as fallback_exc:
                            exc = fallback_exc
                    if _is_curl_timeout(exc):
                        timeouts += 1
                        last_error = "timeout"
                    else:
                        last_error = type(exc).__name__
        finally:
            try:
                curl_session.close()
            except (CurlError, RequestException, OSError, RuntimeError) as exc:
                _logger.debug("curl_session.close failed for %s: %s", target, exc)
        return True

    if requester is not None:
        def _req_sample() -> tuple[int, int]:
            t0 = time.perf_counter()
            resp = requester(target)
            if isinstance(resp, (int, float)):
                return max(1, int(round(resp))), 200
            elapsed = max(1, int(round((time.perf_counter() - t0) * 1000)))
            return elapsed, int(getattr(resp, "status_code", 200))

        for _ in range(total_samples):
            _run_one(_req_sample)
    elif client_factory is None and int(site_index) in (int(Spider.JM), int(Spider.WNACG)) and _run_curl_probe():
        pass
    else:
        factory = client_factory or httpx.Client
        kwargs = {"timeout": timeout, "follow_redirects": True, "verify": get_httpx_verify() if verify is None else verify}
        if proxy:
            kwargs["proxy"] = proxy
        try:
            with factory(**kwargs) as client:
                use_get_range = False

                def _cli_sample() -> tuple[int, int]:
                    nonlocal use_get_range
                    elapsed, code, use_get_range = _timed_probe_request(
                        lambda: client.head(target),
                        lambda: client.get(target, headers={"Range": "bytes=0-0"}),
                        use_get_range,
                    )
                    return elapsed, code

                for _ in range(total_samples):
                    _run_one(_cli_sample)
        except (httpx.TimeoutException, TimeoutError):
            return LatencyResult(
                site_index=site_index, target_url=target, status="bad", latency_ms=None,
                via_proxy=via_proxy, error="timeout", loss_rate=1.0, jitter_ms=0, samples=total_samples,
            )
        except (httpx.HTTPError, httpx.InvalidURL, ValueError, OSError) as exc:
            return LatencyResult(
                site_index=site_index, target_url=target, status="bad", latency_ms=None,
                via_proxy=via_proxy, error=type(exc).__name__, loss_rate=1.0, jitter_ms=0, samples=total_samples,
            )

    failed = total_samples - len(latencies)
    loss_rate = round(failed / total_samples, 4)
    if not latencies:
        err = "timeout" if timeouts == failed and timeouts > 0 else (last_error or "unreachable")
        return LatencyResult(
            site_index=site_index, target_url=target, status="bad", latency_ms=last_failed_elapsed,
            via_proxy=via_proxy, error=err, loss_rate=1.0, jitter_ms=0, samples=total_samples,
        )
    if len(latencies) >= 3:
        warm = latencies[1:]
        avg_ms = max(1, int(round(sum(warm) / len(warm))))
        jitter_ms = int(max(warm) - min(warm))
    elif len(latencies) == 2:
        if latencies[0] > latencies[1]:
            avg_ms = max(1, int(latencies[1]))
            jitter_ms = 0
        else:
            avg_ms = max(1, int(round(sum(latencies) / 2)))
            jitter_ms = int(latencies[1] - latencies[0])
    else:
        avg_ms = max(1, int(latencies[0]))
        jitter_ms = 0
    status = classify_latency(avg_ms, ok=True, loss_rate=loss_rate, jitter_ms=jitter_ms)
    if degraded_error and status != "bad":
        status = "degraded"
    final_error = last_error if failed else (degraded_error or shield_error)
    return LatencyResult(
        site_index=site_index, target_url=target, status=status, latency_ms=avg_ms,
        via_proxy=via_proxy, error=final_error, loss_rate=loss_rate, jitter_ms=jitter_ms, samples=total_samples,
    )
