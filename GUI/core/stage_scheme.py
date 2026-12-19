"""Offline ``cgs-stage://`` URL scheme registration and handler for L2D/Cut-in hosts.

Critical Qt6 WebEngine lifecycle constraint
-------------------------------------------
``QWebEngineUrlScheme.registerScheme()`` **MUST** be called *before* the
``QApplication`` (or ``QCoreApplication``) instance is constructed and before
any QtWebEngine module initializes Chromium. Registering after ``QApplication``
exists causes Chromium to ignore the custom scheme silently, breaking offline
stage asset loading.

Entry-point wiring (e.g. ``CGS.py`` before ``QApplication(sys.argv)``)::

    from GUI.core.stage_scheme import register_stage_scheme

    register_stage_scheme()
    app = QApplication(sys.argv)

Design guarantees (spec red lines 3 & 4):
- Zero local HTTP ports, zero ``file://`` cross-origin errors, zero runtime
  network access.
- Strict path-traversal containment within configured local stage/asset roots.
- Statically guarantees ``html,body{background:transparent;margin:0;overflow:hidden}``
  in initial HTML responses so Chromium never flashes an opaque frame or
  triggers the post-load transparent CSS ghosting bug.
"""

from __future__ import annotations

import mimetypes
import re
from pathlib import Path
from typing import Callable, Mapping

from loguru import logger
from PySide6.QtCore import QBuffer, QByteArray, QCoreApplication, QIODevice, QObject, QUrl
from PySide6.QtWebEngineCore import (
    QWebEngineProfile,
    QWebEngineUrlRequestInterceptor,
    QWebEngineUrlRequestJob,
    QWebEngineUrlScheme,
    QWebEngineUrlSchemeHandler,
)

from utils.config import ori_path

STAGE_SCHEME = "cgs-stage"
STAGE_APP_HOST = "app"
STAGE_ASSETS_HOST = "assets"
STAGE_BASE_URL = f"{STAGE_SCHEME}://{STAGE_APP_HOST}/"
STAGE_ENTRY_URL = f"{STAGE_BASE_URL}index.html"
CUTIN_ENTRY_URL = f"{STAGE_BASE_URL}cutin.html"

DEFAULT_STAGE_DIR = ori_path.joinpath("GUI", "src", "l2d_stage")
DEFAULT_ASSETS_DIR = ori_path.joinpath("assets", "stage")

TRANSPARENT_BASE_CSS = "html,body{background:transparent;margin:0;overflow:hidden}"
_TRANSPARENT_STYLE_TAG = f"<style data-cgs-transparent>{TRANSPARENT_BASE_CSS}</style>"

TRANSPARENT_BOOTSTRAP_HTML = (
    "<!DOCTYPE html>"
    "<html lang=\"en\">"
    "<head>"
    "<meta charset=\"utf-8\">"
    "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">"
    f"{_TRANSPARENT_STYLE_TAG}"
    "</head>"
    "<body data-cgs-webgl=\"premultipliedAlpha:true;backgroundAlpha:0;clearBeforeRender:true\">"
    "<canvas id=\"cgs-stage-canvas\"></canvas>"
    "</body>"
    "</html>"
)

_EXTRA_MIME_TYPES: dict[str, bytes] = {
    ".html": b"text/html; charset=utf-8",
    ".htm": b"text/html; charset=utf-8",
    ".js": b"application/javascript; charset=utf-8",
    ".mjs": b"application/javascript; charset=utf-8",
    ".css": b"text/css; charset=utf-8",
    ".json": b"application/json; charset=utf-8",
    ".atlas": b"text/plain; charset=utf-8",
    ".skel": b"application/octet-stream",
    ".wasm": b"application/wasm",
    ".png": b"image/png",
    ".webp": b"image/webp",
    ".svg": b"image/svg+xml",
    ".webm": b"video/webm",
}

_HEAD_OPEN_RE = re.compile(r"<head\b[^>]*>", re.IGNORECASE)
_SCHEME_REGISTERED = False


def build_stage_url_scheme() -> QWebEngineUrlScheme:
    """Create the ``QWebEngineUrlScheme`` descriptor for ``cgs-stage://``."""
    scheme = QWebEngineUrlScheme(STAGE_SCHEME.encode("ascii"))
    scheme.setSyntax(QWebEngineUrlScheme.Syntax.Host)
    scheme.setFlags(
        QWebEngineUrlScheme.Flag.SecureScheme
        | QWebEngineUrlScheme.Flag.LocalScheme
        | QWebEngineUrlScheme.Flag.LocalAccessAllowed
        | QWebEngineUrlScheme.Flag.CorsEnabled
        | QWebEngineUrlScheme.Flag.FetchApiAllowed
    )
    return scheme


def is_stage_scheme_registered() -> bool:
    """Return True if ``cgs-stage://`` has already been registered with QtWebEngine."""
    if _SCHEME_REGISTERED:
        return True
    existing = QWebEngineUrlScheme.schemeByName(STAGE_SCHEME.encode("ascii"))
    return bytes(existing.name()) == STAGE_SCHEME.encode("ascii")


def register_stage_scheme(
    *,
    strict: bool = False,
    app_instance_getter: Callable[[], object] | None = None,
    registrar: Callable[[QWebEngineUrlScheme], None] | None = None,
) -> QWebEngineUrlScheme:
    """Register ``cgs-stage://`` before ``QApplication`` construction.

    Parameters
    ----------
    strict:
        When True and a ``QCoreApplication``/``QApplication`` instance already
        exists before registration, raises ``RuntimeError`` instead of logging
        a warning.
    app_instance_getter / registrar:
        Testability seams for verifying pre-``QApplication`` registration order
        without mutating global Qt state.
    """
    global _SCHEME_REGISTERED

    using_default_seams = app_instance_getter is None and registrar is None
    if using_default_seams and is_stage_scheme_registered():
        return QWebEngineUrlScheme.schemeByName(STAGE_SCHEME.encode("ascii"))

    get_app = app_instance_getter or QCoreApplication.instance
    if get_app() is not None:
        message = (
            f"Custom scheme '{STAGE_SCHEME}://' must be registered before "
            "QApplication is constructed."
        )
        if strict:
            raise RuntimeError(message)
        logger.warning(message)

    scheme = build_stage_url_scheme()
    register_fn = registrar or QWebEngineUrlScheme.registerScheme
    register_fn(scheme)
    if using_default_seams:
        _SCHEME_REGISTERED = True
    return scheme


def ensure_transparent_initial_html(html: str) -> str:
    """Ensure *html* statically inlines the transparent root CSS before load.

    Spec red line 4 requires ``html,body{background:transparent;margin:0;overflow:hidden}``
    to exist in the initial HTML document rather than being mutated post-load via JS.
    """
    text = str(html or "").strip()
    if not text:
        return TRANSPARENT_BOOTSTRAP_HTML
    if TRANSPARENT_BASE_CSS in text:
        return text
    match = _HEAD_OPEN_RE.search(text)
    if match is not None:
        return f"{text[:match.end()]}{_TRANSPARENT_STYLE_TAG}{text[match.end():]}"
    return f"{_TRANSPARENT_STYLE_TAG}{text}"


def guess_stage_mime_type(path: Path) -> bytes:
    """Resolve the HTTP Content-Type bytes for an offline stage asset."""
    suffix = path.suffix.casefold()
    if suffix in _EXTRA_MIME_TYPES:
        return _EXTRA_MIME_TYPES[suffix]
    guessed, _encoding = mimetypes.guess_type(path.name)
    if guessed:
        return guessed.encode("ascii")
    return b"application/octet-stream"


class StageOfflineInterceptor(QWebEngineUrlRequestInterceptor):
    """Hard offline firewall for stage pages: blocks all non-``cgs-stage://`` requests."""

    def __init__(self, parent: QObject | None = None, *, allowed_schemes: tuple[str, ...] = (STAGE_SCHEME, "data")):
        super().__init__(parent)
        self._allowed_schemes = frozenset(s.casefold() for s in allowed_schemes)

    def interceptRequest(self, info) -> None:  # noqa: N802 (Qt override)
        scheme = str(info.requestUrl().scheme() or "").casefold()
        if scheme not in self._allowed_schemes:
            logger.warning(f"[stage_scheme] blocked non-offline request: {info.requestUrl().toString()}")
            info.block(True)


class StageSchemeHandler(QWebEngineUrlSchemeHandler):
    """Offline ``QWebEngineUrlSchemeHandler`` serving local stage and asset files.

    URL mapping:
    - ``cgs-stage://app/<relpath>`` -> ``stage_dir / <relpath>``
      (also aliases ``cgs-stage://app/assets/<relpath>`` -> ``assets_dir / <relpath>``
      when not found inside ``stage_dir``)
    - ``cgs-stage://assets/<relpath>`` -> ``assets_dir / <relpath>``
    - Any path traversal outside the mapped root is rejected with ``RequestDenied``.
    - Missing entry HTML (``index.html`` / ``cutin.html``) falls back to
      ``TRANSPARENT_BOOTSTRAP_HTML`` when ``fallback_bootstrap_html`` is enabled
      so transparent hosts never show an opaque Chromium error page.
    """

    def __init__(
        self,
        parent: QObject | None = None,
        *,
        stage_dir: Path | str | None = None,
        assets_dir: Path | str | None = None,
        extra_roots: Mapping[str, Path | str] | None = None,
        fallback_bootstrap_html: str | None = TRANSPARENT_BOOTSTRAP_HTML,
    ):
        super().__init__(parent)
        self._stage_dir = Path(stage_dir) if stage_dir is not None else DEFAULT_STAGE_DIR
        self._assets_dir = Path(assets_dir) if assets_dir is not None else DEFAULT_ASSETS_DIR
        roots: dict[str, Path] = {
            STAGE_APP_HOST: self._stage_dir,
            "stage": self._stage_dir,
            STAGE_ASSETS_HOST: self._assets_dir,
        }
        if extra_roots:
            for host, root in extra_roots.items():
                normalized = str(host or "").strip().casefold()
                if normalized:
                    roots[normalized] = Path(root)
        self._roots = roots
        self._fallback_bootstrap_html = (
            ensure_transparent_initial_html(fallback_bootstrap_html)
            if fallback_bootstrap_html is not None
            else None
        )

    @property
    def stage_dir(self) -> Path:
        return self._stage_dir

    @property
    def assets_dir(self) -> Path:
        return self._assets_dir

    def _safe_join(self, root: Path, rel_parts: list[str]) -> Path | None:
        resolved_root = root.resolve()
        candidate = resolved_root.joinpath(*rel_parts).resolve()
        if not candidate.is_relative_to(resolved_root):
            return None
        return candidate

    def resolve_request_path(self, url: QUrl | str) -> tuple[Path | None, QWebEngineUrlRequestJob.Error | None]:
        """Resolve a ``cgs-stage://`` URL to a safe local file path or Qt error."""
        qurl = url if isinstance(url, QUrl) else QUrl(str(url))
        if str(qurl.scheme() or "").casefold() != STAGE_SCHEME:
            return None, QWebEngineUrlRequestJob.Error.RequestDenied

        host = str(qurl.host() or STAGE_APP_HOST).strip().casefold()
        root = self._roots.get(host)
        if root is None:
            return None, QWebEngineUrlRequestJob.Error.UrlNotFound

        raw_path = str(qurl.path() or "").lstrip("/")
        if not raw_path:
            raw_path = "index.html"

        parts = [segment for segment in raw_path.split("/") if segment not in ("", ".")]
        if any(segment == ".." or "\\" in segment for segment in parts):
            return None, QWebEngineUrlRequestJob.Error.RequestDenied

        target = self._safe_join(root, parts)
        if target is None:
            return None, QWebEngineUrlRequestJob.Error.RequestDenied

        if target.is_file():
            return target, None

        # Convenience alias: cgs-stage://app/assets/<...> -> assets_dir/<...>
        if host in (STAGE_APP_HOST, "stage") and parts and parts[0] == STAGE_ASSETS_HOST and len(parts) > 1:
            asset_target = self._safe_join(self._assets_dir, parts[1:])
            if asset_target is None:
                return None, QWebEngineUrlRequestJob.Error.RequestDenied
            if asset_target.is_file():
                return asset_target, None

        return None, QWebEngineUrlRequestJob.Error.UrlNotFound

    def resolve_initial_html(self, url: QUrl | str = STAGE_ENTRY_URL) -> str:
        """Resolve and verify the transparent initial HTML for *url* prior to load."""
        target, error = self.resolve_request_path(url)
        if error is None and target is not None and target.suffix.casefold() in (".html", ".htm"):
            return ensure_transparent_initial_html(target.read_text(encoding="utf-8"))
        if self._fallback_bootstrap_html is not None:
            return self._fallback_bootstrap_html
        return TRANSPARENT_BOOTSTRAP_HTML

    def _reply_bytes(self, job, content_type: bytes, payload: bytes) -> None:
        buf = QBuffer(job)
        buf.setData(QByteArray(payload))
        buf.open(QIODevice.OpenModeFlag.ReadOnly)
        job.reply(QByteArray(content_type), buf)

    def requestStarted(self, job) -> None:  # noqa: N802 (Qt override)
        request_url = job.requestUrl()
        target, error = self.resolve_request_path(request_url)
        if error is not None or target is None:
            if (
                error == QWebEngineUrlRequestJob.Error.UrlNotFound
                and self._fallback_bootstrap_html is not None
                and str(request_url.path() or "").lstrip("/") in ("", "index.html", "cutin.html")
            ):
                self._reply_bytes(
                    job,
                    b"text/html; charset=utf-8",
                    self._fallback_bootstrap_html.encode("utf-8"),
                )
                return
            job.fail(error or QWebEngineUrlRequestJob.Error.UrlNotFound)
            return

        payload = target.read_bytes()
        mime_type = guess_stage_mime_type(target)
        if target.suffix.casefold() in (".html", ".htm"):
            html = ensure_transparent_initial_html(payload.decode("utf-8"))
            payload = html.encode("utf-8")
        self._reply_bytes(job, mime_type, payload)


def install_stage_scheme_handler(
    profile: QWebEngineProfile,
    *,
    stage_dir: Path | str | None = None,
    assets_dir: Path | str | None = None,
    extra_roots: Mapping[str, Path | str] | None = None,
    parent: QObject | None = None,
    install_offline_interceptor: bool = True,
) -> StageSchemeHandler:
    """Install ``StageSchemeHandler`` (and optional offline firewall) on *profile*."""
    handler_parent = parent if parent is not None else profile
    handler = StageSchemeHandler(
        parent=handler_parent,
        stage_dir=stage_dir,
        assets_dir=assets_dir,
        extra_roots=extra_roots,
    )
    profile.installUrlSchemeHandler(QByteArray(STAGE_SCHEME.encode("ascii")), handler)
    if install_offline_interceptor and hasattr(profile, "setUrlRequestInterceptor"):
        interceptor = StageOfflineInterceptor(parent=handler_parent)
        profile.setUrlRequestInterceptor(interceptor)
        setattr(handler, "_offline_interceptor", interceptor)
    return handler


def create_stage_profile(
    parent: QObject | None = None,
    *,
    stage_dir: Path | str | None = None,
    assets_dir: Path | str | None = None,
    extra_roots: Mapping[str, Path | str] | None = None,
) -> tuple[QWebEngineProfile, StageSchemeHandler]:
    """Build an off-the-record ``QWebEngineProfile`` bound to ``cgs-stage://``."""
    profile = QWebEngineProfile(parent)
    profile.setHttpCacheType(QWebEngineProfile.HttpCacheType.MemoryHttpCache)
    profile.setPersistentCookiesPolicy(QWebEngineProfile.PersistentCookiesPolicy.NoPersistentCookies)
    handler = install_stage_scheme_handler(
        profile,
        stage_dir=stage_dir,
        assets_dir=assets_dir,
        extra_roots=extra_roots,
        parent=profile,
    )
    return profile, handler
