"""Qt6 transparent WebEngine stage host (Track A) and click-through Cut-in overlay (Track B).

Provides:
- ``CgsL2dStageWidget``: stacks over the existing static ``sleepLabel`` poster
  via ``QStackedLayout.StackAll``, mounts WebEngine after a 250ms post-setup
  delay so T+0 startup stays unblocked, cross-fades in over 300ms using
  ``QGraphicsOpacityEffect``, and seamlessly degrades to ``sleepLabel`` on
  WebEngine init failure or ``reducedMotion=True``.
- ``CgsCutinOverlay``: frameless transparent overlay covering the main window
  with ``WA_TransparentForMouseEvents=True`` (100% click-through) and
  ``NoFocus`` so search/card clicks are never blocked.

Both hosts enforce Spec Red Line 4's transparency trio strictly BEFORE any
``setUrl`` call:
  1. ``Qt.WidgetAttribute.WA_TranslucentBackground`` on host and web view;
  2. ``QWebEnginePage.setBackgroundColor(QColor(Qt.GlobalColor.transparent))``;
  3. Initial HTML statically inlines
     ``html,body{background:transparent;margin:0;overflow:hidden}``.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import re
import sys
import threading
import time
from typing import TYPE_CHECKING, Callable, Optional
from urllib.parse import parse_qs, urlsplit

from loguru import logger
from PySide6.QtCore import (
    QAbstractAnimation,
    QEasingCurve,
    QEvent,
    QObject,
    QPoint,
    QPropertyAnimation,
    QRect,
    QTimer,
    QUrl,
    Qt,
    Signal,
)
from PySide6.QtGui import QColor, QCursor, QGuiApplication
from PySide6.QtWidgets import (
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QLabel,
    QStackedLayout,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import ImageLabel, IndeterminateProgressRing, ProgressRing
from shiboken6 import delete as shiboken_delete, isValid

from GUI.core.stage_settings import StageSettings, stage_settings
from GUI.core.theme import theme_mgr
from GUI.uic.qfluent.components.cutin_bubble import MascotBubbleSurfaceMixin
from utils import conf
from utils.config import ori_path
from utils.core import ManagedAsset, detect_system_http_proxies
from utils.i18n import t

if TYPE_CHECKING:
    from GUI.core.stage_scheme import StageSchemeHandler

STAGE_ENTRY_URL = "cgs-stage://app/index.html"
CUTIN_ENTRY_URL = "cgs-stage://app/cutin.html"
TRANSPARENT_BASE_CSS = "html,body{background:transparent;margin:0;overflow:hidden}"
_TRANSPARENT_STYLE_TAG = f"<style data-cgs-transparent>{TRANSPARENT_BASE_CSS}</style>"
_HEAD_OPEN_RE = re.compile(r"<head\b[^>]*>", re.IGNORECASE)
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


def ensure_transparent_initial_html(html: str) -> str:
    """Pure-Python equivalent of ``stage_scheme.ensure_transparent_initial_html`` (no QtWebEngine import)."""
    text = str(html or "").strip()
    if not text:
        return TRANSPARENT_BOOTSTRAP_HTML
    if TRANSPARENT_BASE_CSS in text:
        return text
    match = _HEAD_OPEN_RE.search(text)
    if match is not None:
        return f"{text[:match.end()]}{_TRANSPARENT_STYLE_TAG}{text[match.end():]}"
    return f"{_TRANSPARENT_STYLE_TAG}{text}"


_SLEEP_PET_IMPORT_LOCK = threading.Lock()

DEFAULT_MOUNT_DELAY_MS = 250
DEFAULT_FADE_IN_MS = 300
GAZE_POLL_INTERVAL_MS = 33  # ~30 Hz throttled gaze sampling
HEADPAT_WINDOW_SECONDS = 1.8
HEADPAT_COMBO_THRESHOLD = 5

WebViewFactory = Callable[[QWidget, StageSettings], tuple[QWidget, object]]


def _resolve_native_manifest_path() -> Path | None:
    """Return ``tools/sleep_pet/protocol/rig_manifest.json`` when manifest and local sprites exist."""
    candidate = Path(ori_path).joinpath("tools", "sleep_pet", "protocol", "rig_manifest.json")
    if candidate.is_file() and candidate.parent.parent.joinpath("assets", "sprites", "head.png").is_file():
        return candidate
    return None


def _read_manifest_atlas_info(manifest_path: Path) -> tuple[str, str] | None:
    """Return ``(asset_name, expected_sha256)`` if *manifest_path* defines a valid atlas block."""
    try:
        raw = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(raw, dict):
        return None
    atlas = raw.get("atlas")
    if not isinstance(atlas, dict):
        return None
    rects = atlas.get("rects")
    if not isinstance(rects, dict) or not rects:
        return None
    asset_name = str(atlas.get("asset_name") or "").strip()
    if not asset_name:
        return None
    sha256 = str(atlas.get("sha256") or "").strip().lower()
    return asset_name, sha256


def _build_atlas_http_client(*, proxies: list[str] | None = None):
    from utils.website.preprocess import build_release_http_client

    return build_release_http_client(proxies=proxies, retries=1)


def _suppress_native_pet_builtin_bubble(pet: QWidget) -> None:
    """Disable sleep_pet's built-in '喵~' floating bubble so CutinDialogueBubble is the sole voice."""
    setter = getattr(pet, "set_builtin_bubble_enabled", None)
    if callable(setter):
        setter(False)
    elif hasattr(pet, "_show_builtin_bubble"):
        pet._show_builtin_bubble = False

    def _noop_bubble(*_args, **_kwargs) -> None:
        return None

    if hasattr(pet, "_paint_embedded_bubble"):
        pet._paint_embedded_bubble = _noop_bubble
    if hasattr(pet, "_paint_meow_bubble"):
        pet._paint_meow_bubble = _noop_bubble


def _load_sleep_pet_module():
    """Import ``tools/sleep_pet/desktop_pet.py`` lazily and thread-safely."""
    pet_root = Path(ori_path).joinpath("tools", "sleep_pet")
    pet_file = pet_root.joinpath("desktop_pet.py")
    if not pet_file.is_file():
        raise FileNotFoundError(f"Missing sleep_pet implementation: {pet_file}")
    mod_name = "cgs_sleep_pet_desktop_pet"
    with _SLEEP_PET_IMPORT_LOCK:
        module = sys.modules.get(mod_name)
        if module is None:
            pet_root_str = str(pet_root)
            added_path = pet_root_str not in sys.path
            if added_path:
                sys.path.insert(0, pet_root_str)
            try:
                spec = importlib.util.spec_from_file_location(mod_name, str(pet_file))
                if spec is None or spec.loader is None:
                    raise ImportError(f"Failed to load spec for {pet_file}")
                module = importlib.util.module_from_spec(spec)
                sys.modules[mod_name] = module
                try:
                    spec.loader.exec_module(module)
                except Exception:
                    sys.modules.pop(mod_name, None)
                    raise
            finally:
                if added_path and pet_root_str in sys.path:
                    sys.path.remove(pet_root_str)
    return module


def _load_sleep_pet_widget_class():
    """Return ``SleepPetWidget`` from ``tools/sleep_pet/desktop_pet.py`` lazily."""
    return _load_sleep_pet_module().SleepPetWidget


def _default_web_view_factory(parent: QWidget, _settings: StageSettings) -> tuple[QWidget, object]:
    """Lazily construct a real Qt6 WebEngine view/page bound to ``cgs-stage://``."""
    from PySide6.QtWebEngineCore import QWebEnginePage, QWebEngineSettings
    from PySide6.QtWebEngineWidgets import QWebEngineView

    from GUI.core.stage_scheme import create_stage_profile, is_stage_scheme_registered, register_stage_scheme

    if not is_stage_scheme_registered():
        register_stage_scheme()
    # Keep profile unparented so teardown always deletes QWebEnginePage before QWebEngineProfile.
    profile, _handler = create_stage_profile(parent=None)
    view = QWebEngineView(parent)
    page = QWebEnginePage(profile, view)
    view.setPage(page)
    setattr(view, "_stage_profile", profile)
    setattr(view, "_stage_scheme_handler", _handler)

    web_settings = view.settings()
    web_settings.setAttribute(QWebEngineSettings.WebAttribute.JavascriptEnabled, True)
    web_settings.setAttribute(QWebEngineSettings.WebAttribute.WebGLEnabled, True)
    web_settings.setAttribute(QWebEngineSettings.WebAttribute.PlaybackRequiresUserGesture, False)
    web_settings.setAttribute(QWebEngineSettings.WebAttribute.LocalContentCanAccessRemoteUrls, False)
    web_settings.setAttribute(QWebEngineSettings.WebAttribute.LocalContentCanAccessFileUrls, False)
    return view, page


def _dispose_web_view_objects(view: object | None, page: object | None, profile: object | None) -> None:
    """Destroy QWebEnginePage before QWebEngineProfile to avoid Chromium profile-release leaks."""
    if page is not None and isinstance(page, QObject) and isValid(page):
        if hasattr(page, "setUrlRequestInterceptor"):
            page.setUrlRequestInterceptor(None)
        page.setParent(None)
        shiboken_delete(page)
    if view is not None:
        if isinstance(view, QObject) and isValid(view):
            shiboken_delete(view)
        elif hasattr(view, "deleteLater"):
            view.deleteLater()
    if profile is not None and isinstance(profile, QObject) and isValid(profile):
        if hasattr(profile, "setUrlRequestInterceptor"):
            profile.setUrlRequestInterceptor(None)
        if hasattr(profile, "removeAllUrlSchemeHandlers"):
            profile.removeAllUrlSchemeHandlers()
        profile.setParent(None)
        shiboken_delete(profile)


def _teardown_stage_web_view(layout, view: object | None, page: object | None, *, defer: bool = False) -> None:
    profile = getattr(view, "_stage_profile", None) if view is not None else None
    if view is not None:
        if hasattr(view, "_stage_profile"):
            setattr(view, "_stage_profile", None)
        if hasattr(view, "_stage_scheme_handler"):
            setattr(view, "_stage_scheme_handler", None)
        if isinstance(view, QWidget) and isValid(view):
            layout.removeWidget(view)
            view.hide()
            view.setParent(None)
        elif hasattr(view, "hide"):
            view.hide()
    if defer:
        QTimer.singleShot(0, lambda v=view, p=page, pr=profile: _dispose_web_view_objects(v, p, pr))
    else:
        _dispose_web_view_objects(view, page, profile)


def _resolve_stage_asset_url_path(url: str, *, scheme_handler: StageSchemeHandler | None = None) -> Path | None:
    raw = str(url or "").strip()
    if not raw:
        return None
    if scheme_handler is not None:
        target, err = scheme_handler.resolve_request_path(QUrl(raw))
        return target if err is None and target is not None else None
    parts = urlsplit(raw)
    if parts.scheme.lower() != "cgs-stage":
        return None
    host = (parts.hostname or "").lower()
    root_map = {
        "assets": Path(ori_path).joinpath("assets", "stage"),
        "app": Path(ori_path).joinpath("GUI", "src", "l2d_stage"),
    }
    root = root_map.get(host)
    if root is None:
        return None
    rel = parts.path.lstrip("/")
    if not rel:
        return None
    try:
        resolved_root = root.resolve()
        candidate = (resolved_root / rel).resolve()
    except OSError:
        return None
    if not candidate.is_relative_to(resolved_root):
        return None
    return candidate


def _resolve_initial_html(
    target_url: str,
    *,
    scheme_handler: StageSchemeHandler | None = None,
    initial_html: str | None = None,
) -> str:
    if initial_html is not None:
        return ensure_transparent_initial_html(initial_html)
    if scheme_handler is not None:
        return scheme_handler.resolve_initial_html(target_url)
    return TRANSPARENT_BOOTSTRAP_HTML


def apply_transparency_trio(
    host_widget: QWidget,
    web_view: QWidget,
    page: object,
    *,
    initial_html: str | None = None,
) -> str:
    """Enforce Spec Red Line 4's transparency trio strictly BEFORE ``setUrl``.

    1. ``WA_TranslucentBackground`` on both *host_widget* and *web_view*.
    2. ``page.setBackgroundColor(QColor(Qt.GlobalColor.transparent))``.
    3. Verified initial HTML statically inlining
       ``html,body{background:transparent;margin:0;overflow:hidden}``.
    """
    host_widget.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
    host_widget.setAutoFillBackground(False)

    web_view.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
    if hasattr(web_view, "setAutoFillBackground"):
        web_view.setAutoFillBackground(False)
    if hasattr(web_view, "setStyleSheet"):
        web_view.setStyleSheet("background: transparent;")

    transparent = QColor(Qt.GlobalColor.transparent)
    page.setBackgroundColor(transparent)

    verified_html = ensure_transparent_initial_html(initial_html or TRANSPARENT_BOOTSTRAP_HTML)
    if TRANSPARENT_BASE_CSS not in verified_html:
        raise ValueError("Initial stage HTML must inline transparent root CSS before load")

    attach_initial_html = getattr(page, "registerInitialHtml", None)
    if callable(attach_initial_html):
        attach_initial_html(verified_html)

    return verified_html


def _load_stage_url(web_view: QWidget, page: object, target_url: str) -> None:
    qurl = QUrl(target_url)
    if hasattr(page, "setUrl") and callable(page.setUrl):
        page.setUrl(qurl)
    else:
        web_view.setUrl(qurl)


def _run_page_js(page: object | None, script: str) -> bool:
    if page is None:
        return False
    runner = getattr(page, "runJavaScript", None)
    if not callable(runner):
        return False
    runner(script)
    return True


class _WindowActivityFilter(QObject):
    """Throttle native L2D stage when unfocused-but-visible, pause to 0fps only when hidden/minimized."""

    def __init__(self, owner: "CgsL2dStageWidget"):
        super().__init__(owner)
        self._owner = owner

    def eventFilter(self, obj, event):  # noqa: N802 (Qt override)
        etype = event.type()
        if etype == QEvent.Type.WindowDeactivate:
            self._owner._window_active = False
            is_minimized = bool(obj.windowState() & Qt.WindowState.WindowMinimized)
            if self._owner.native_pet is not None and not is_minimized and obj.isVisible():
                self._owner.set_ambient_throttled(True)
            else:
                self._owner.set_paused(True)
        elif etype == QEvent.Type.Hide:
            self._owner.set_paused(True)
        elif etype == QEvent.Type.WindowStateChange:
            is_minimized = bool(obj.windowState() & Qt.WindowState.WindowMinimized)
            self._owner.set_paused(is_minimized or not obj.isVisible())
        elif etype == QEvent.Type.WindowActivate:
            self._owner._window_active = True
            is_minimized = bool(obj.windowState() & Qt.WindowState.WindowMinimized)
            if not is_minimized:
                self._owner.set_ambient_throttled(False)
                self._owner.set_paused(False)
        elif etype == QEvent.Type.Show:
            is_minimized = bool(obj.windowState() & Qt.WindowState.WindowMinimized)
            if not is_minimized:
                self._owner.set_ambient_throttled(not self._owner._window_active)
                self._owner.set_paused(False)
        return False


class _OverlayGeometryFilter(QObject):
    """Keep ``CgsCutinOverlay`` equal-sized and aligned with its parent main window."""

    def __init__(self, overlay: "CgsCutinOverlay"):
        super().__init__(overlay)
        self._overlay = overlay

    def eventFilter(self, obj, event):  # noqa: N802 (Qt override)
        etype = event.type()
        if etype in (QEvent.Type.Resize, QEvent.Type.Move, QEvent.Type.Show):
            self._overlay.sync_to_parent()
        elif etype == QEvent.Type.Hide and self._overlay.isWindow():
            self._overlay.hide()
        return False


class _AtlasRelay(QObject):
    """Unparented signal relay so background decode/download workers never emit on a destroyed QWidget."""

    progress = Signal(int, int, int)
    preloaded = Signal(int, object, object)
    preload_cache_miss = Signal(int, str, str, str, str)
    preload_failed = Signal(int, str, object)
    ready = Signal(int, str, str, object)
    failed = Signal(int, str)
    finished = Signal(int)


class _AtlasProgressSink:
    """Throttled ReleaseAssetCache progress adapter forwarding bytes to GUI relay."""

    def __init__(self, relay: _AtlasRelay, alive_box: list[bool], is_stopped, *, generation: int = 0):
        self._relay = relay
        self._alive_box = alive_box
        self._is_stopped = is_stopped
        self._generation = int(generation)
        self._downloaded = 0
        self._total = 0
        self._last_emit_bytes = -1
        self._last_emit_pct = -1
        self._last_emit_ts = 0.0

    def _can_emit(self) -> bool:
        return bool(self._alive_box[0] and not self._is_stopped())

    def _emit(self, *, force: bool = False) -> None:
        if not self._can_emit():
            return
        now = time.monotonic()
        pct = int(self._downloaded * 100 / self._total) if self._total > 0 else -1
        if not force:
            enough_bytes = (self._downloaded - self._last_emit_bytes) >= 65536
            enough_time = (now - self._last_emit_ts) >= 0.08
            pct_step = pct >= 0 and pct != self._last_emit_pct
            if not (enough_bytes or enough_time or pct_step):
                return
        self._last_emit_bytes = self._downloaded
        self._last_emit_pct = pct
        self._last_emit_ts = now
        self._relay.progress.emit(self._downloaded, self._total, self._generation)

    def download_reset(self, label: str = "") -> None:
        self._downloaded = 0
        self._total = 0
        self._last_emit_bytes = -1
        self._last_emit_pct = -1
        self._last_emit_ts = 0.0
        self._emit(force=True)

    def download_start(self, label: str = "", total_bytes: int = 0) -> None:
        self._downloaded = 0
        self._total = max(0, int(total_bytes or 0))
        self._emit(force=True)

    def download_advance(self, chunk_len: int, label: str = "", total_bytes: int = 0) -> None:
        if total_bytes:
            self._total = max(0, int(total_bytes))
        self._downloaded += max(0, int(chunk_len or 0))
        force = self._total > 0 and self._downloaded >= self._total
        self._emit(force=force)

    def download_finish(self, label: str = "") -> None:
        if self._total > 0:
            self._downloaded = max(self._downloaded, self._total)
        self._emit(force=True)


class _LoaderContainerFilter(QObject):
    """Keep the stage download pill anchored to its container's top-right corner."""

    def __init__(self, loader: "_L2dStageLoader"):
        super().__init__(loader)
        self._loader = loader

    def eventFilter(self, obj, event):  # noqa: N802
        if event.type() in (QEvent.Type.Resize, QEvent.Type.Show):
            self._loader.reposition()
        return False


class _L2dStageLoader(QWidget):
    """Compact non-blocking loading pill overlaid on ``sleepWidget`` while fetching atlas."""

    def __init__(self, container: QWidget):
        super().__init__(container)
        self.setObjectName("l2dStageLoader")
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(8, 4, 9, 4)
        layout.setSpacing(6)

        self.indeterminate_ring = IndeterminateProgressRing(self, start=False)
        self.indeterminate_ring.setFixedSize(16, 16)
        self.indeterminate_ring.setStrokeWidth(2)

        self.progress_ring = ProgressRing(self, useAni=False)
        self.progress_ring.setFixedSize(16, 16)
        self.progress_ring.setStrokeWidth(2)
        self.progress_ring.setTextVisible(False)
        self.progress_ring.setRange(0, 100)
        self.progress_ring.setValue(0)
        self.progress_ring.hide()

        self.label = QLabel(t("L2D 加载中"), self)
        self.label.setObjectName("l2dStageLoaderLabel")

        layout.addWidget(self.indeterminate_ring)
        layout.addWidget(self.progress_ring)
        layout.addWidget(self.label)

        self._apply_theme()
        theme_cb = self._apply_theme
        theme_mgr.subscribe(theme_cb)
        self.destroyed.connect(lambda _obj=None, cb=theme_cb: theme_mgr.unsubscribe(cb))
        self.hide()

    def _apply_theme(self, _theme=None) -> None:
        is_dark = bool(getattr(theme_mgr, "is_dark", False))
        if is_dark:
            bg = "rgba(24, 26, 32, 214)"
            border = "rgba(255, 255, 255, 0.16)"
            fg = "#f1f5f9"
        else:
            bg = "rgba(255, 255, 255, 228)"
            border = "rgba(15, 23, 42, 0.14)"
            fg = "#1f2328"
        self.setStyleSheet(
            f"#l2dStageLoader {{ background: {bg}; border: 1px solid {border}; border-radius: 12px; }}"
            f"#l2dStageLoaderLabel {{ color: {fg}; font-size: 11px; font-weight: 600; background: transparent; }}"
        )

    def show_progress(self, downloaded_bytes: int, total_bytes: int) -> None:
        if total_bytes > 0:
            pct = max(0, min(100, int(downloaded_bytes * 100 / total_bytes)))
            self.indeterminate_ring.stop()
            self.indeterminate_ring.hide()
            self.progress_ring.setValue(pct)
            self.progress_ring.show()
            self.label.setText(t("L2D %s%%", pct))
        else:
            self.progress_ring.hide()
            self.indeterminate_ring.show()
            self.indeterminate_ring.start()
            self.label.setText(t("L2D 加载中"))
        self.adjustSize()
        self.reposition()
        self.show()
        self.raise_()

    def hide_loader(self) -> None:
        self.indeterminate_ring.stop()
        self.hide()

    def reposition(self) -> None:
        parent = self.parentWidget()
        if parent is None:
            return
        self.adjustSize()
        margin = 6
        x = max(margin, parent.width() - self.width() - margin)
        y = margin
        self.move(x, y)


class CgsL2dStageWidget(MascotBubbleSurfaceMixin, QWidget):
    """Track A L2D stage host stacked over static ``sleepLabel`` via ``QStackedLayout.StackAll``."""

    stage_ready = Signal()
    atlas_download_started = Signal()
    atlas_download_progress = Signal(int, int)
    degraded_to_static = Signal(str)
    headpat_combo_triggered = Signal(int)
    mascot_clicked = Signal(str)

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        settings: StageSettings | None = None,
        stage_url: str = STAGE_ENTRY_URL,
        mount_delay_ms: int = DEFAULT_MOUNT_DELAY_MS,
        fade_in_ms: int = DEFAULT_FADE_IN_MS,
        web_view_factory: WebViewFactory | None = None,
        scheme_handler: StageSchemeHandler | None = None,
        initial_html: str | None = None,
        gaze_poll_ms: int = GAZE_POLL_INTERVAL_MS,
        use_native_pet: bool = True,
    ):
        super().__init__(parent)
        self.setObjectName("cgsL2dStageWidget")
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setAutoFillBackground(False)

        self._settings = settings or stage_settings
        self._stage_url = str(stage_url or STAGE_ENTRY_URL)
        self._mount_delay_ms = max(0, int(mount_delay_ms))
        self._fade_in_ms = max(0, int(fade_in_ms))
        self._use_native_pet = bool(use_native_pet) and (web_view_factory is None)
        self._web_view_factory = web_view_factory or _default_web_view_factory
        self._scheme_handler = scheme_handler
        self._custom_initial_html = initial_html
        self._initial_html = ""
        self._gaze_poll_ms = max(16, int(gaze_poll_ms))

        self._inner_layout = QVBoxLayout(self)
        self._inner_layout.setContentsMargins(0, 0, 0, 0)
        self._inner_layout.setSpacing(0)

        self._container: QWidget | None = None
        self._sleep_label: ImageLabel | None = None
        self._stacked_layout: QStackedLayout | None = None
        self._native_pet: QWidget | None = None
        self._web_view: QWidget | None = None
        self._web_page: object | None = None
        self._window_target: QWidget | None = None
        self._window_filter: _WindowActivityFilter | None = None

        self._opacity_effect: QGraphicsOpacityEffect | None = None
        self._fade_anim: QPropertyAnimation | None = None

        self._mount_timer = QTimer(self)
        self._mount_timer.setSingleShot(True)
        self._mount_timer.timeout.connect(self._mount_webengine_now)

        self._gaze_timer = QTimer(self)
        self._gaze_timer.setInterval(self._gaze_poll_ms)
        self._gaze_timer.timeout.connect(self._sample_cursor_gaze)

        self._headpat_timestamps: list[float] = []
        self._is_live = False
        self._is_paused = False
        self._window_active = True
        self._is_ambient_throttled = False
        self._degrade_reason: str | None = None
        self._last_error: Exception | None = None
        self._atlas_fetching = False
        self._native_preloading = False
        self._splash_active = False
        self._mount_generation = 0
        self._cached_preloaded_assets = None
        self._cached_preloaded_key: tuple[str, str | None] | None = None
        self._atlas_downloaded_bytes = 0
        self._atlas_total_bytes = 0
        self._stage_loader: _L2dStageLoader | None = None
        self._loader_filter: _LoaderContainerFilter | None = None
        self._closed = False
        self._alive_box = [True]
        self._active_workers_box = [0]
        self._relay_lock = threading.Lock()
        self._web_objs_box: list[object | None] = [None, None, None]
        self._atlas_relay = _AtlasRelay()
        self._atlas_relay.progress.connect(self._on_sleep_pet_atlas_progress, Qt.ConnectionType.QueuedConnection)
        self._atlas_relay.preloaded.connect(self._on_native_preload_ready, Qt.ConnectionType.QueuedConnection)
        self._atlas_relay.preload_cache_miss.connect(self._on_native_preload_cache_miss, Qt.ConnectionType.QueuedConnection)
        self._atlas_relay.preload_failed.connect(self._on_native_preload_failed, Qt.ConnectionType.QueuedConnection)
        self._atlas_relay.ready.connect(self._on_sleep_pet_atlas_ready, Qt.ConnectionType.QueuedConnection)
        self._atlas_relay.failed.connect(self._on_sleep_pet_atlas_failed, Qt.ConnectionType.QueuedConnection)
        self._atlas_relay.finished.connect(self._on_sleep_pet_atlas_finished, Qt.ConnectionType.QueuedConnection)

        def _mark_destroyed(
            *_args,
            box=self._alive_box,
            workers_box=self._active_workers_box,
            lock=self._relay_lock,
            relay=self._atlas_relay,
            web_box=self._web_objs_box,
        ):
            view, page, profile = web_box[0], web_box[1], web_box[2]
            web_box[0] = web_box[1] = web_box[2] = None
            _dispose_web_view_objects(view, page, profile)
            with lock:
                box[0] = False
                should_delete = workers_box[0] <= 0
            if should_delete and isValid(relay):
                relay.deleteLater()

        self.destroyed.connect(_mark_destroyed)

        self.hide()

    @property
    def settings(self) -> StageSettings:
        return self._settings

    @property
    def mount_delay_ms(self) -> int:
        return self._mount_delay_ms

    @property
    def initial_html(self) -> str:
        return self._initial_html

    @property
    def stacked_layout(self) -> QStackedLayout | None:
        return self._stacked_layout

    @property
    def fallback_label(self) -> ImageLabel | None:
        return self._sleep_label

    @property
    def web_view(self) -> QWidget | None:
        return self._web_view

    @property
    def web_page(self) -> object | None:
        return self._web_page

    @property
    def is_live(self) -> bool:
        return self._is_live

    @property
    def is_paused(self) -> bool:
        return self._is_paused

    @property
    def is_ambient_throttled(self) -> bool:
        return self._is_ambient_throttled

    @property
    def is_degraded(self) -> bool:
        return self._degrade_reason is not None

    @property
    def degrade_reason(self) -> str | None:
        return self._degrade_reason

    @property
    def last_error(self) -> Exception | None:
        return self._last_error

    @property
    def is_atlas_fetching(self) -> bool:
        return self._atlas_fetching

    @property
    def is_native_preloading(self) -> bool:
        return self._native_preloading

    def set_splash_active(self, active: bool) -> None:
        """Hold 60fps pet ticks while SplashScreen covers the window; resume cleanly once finished."""
        flag = bool(active)
        if self._splash_active == flag:
            return
        self._splash_active = flag
        pet = self._native_pet
        if pet is not None and isValid(pet) and hasattr(pet, "set_paused"):
            pet.set_paused(flag or self._is_paused)

    @property
    def atlas_downloaded_bytes(self) -> int:
        return self._atlas_downloaded_bytes

    @property
    def atlas_total_bytes(self) -> int:
        return self._atlas_total_bytes

    @property
    def native_pet(self) -> QWidget | None:
        return self._native_pet

    @property
    def current_state(self) -> str | None:
        if self._native_pet is not None and hasattr(self._native_pet, "current_state"):
            return self._native_pet.current_state
        return None

    @property
    def active_widget(self) -> QWidget | None:
        if self._is_live and self._native_pet is not None:
            return self._native_pet
        if self._is_live and self._web_view is not None:
            return self._web_view
        return self._sleep_label

    def _resolve_mount_targets(
        self,
        parent_widget: QWidget,
        sleep_label: ImageLabel | None,
    ) -> tuple[QWidget, ImageLabel, QWidget]:
        container = getattr(parent_widget, "sleepWidget", None)
        if not isinstance(container, QWidget):
            container = parent_widget

        label = sleep_label
        if label is None:
            candidate = getattr(parent_widget, "sleepLabel", None)
            if isinstance(candidate, ImageLabel):
                label = candidate
        if label is None:
            label = container.findChild(ImageLabel, "sleepLabel") or container.findChild(ImageLabel)
        if label is None:
            label = ImageLabel(container)
            label.setObjectName("sleepLabel")
            label.show()

        window_target = parent_widget.window() or parent_widget
        return container, label, window_target

    def _ensure_stacked_layout(self, container: QWidget, sleep_label: ImageLabel) -> QStackedLayout:
        existing_layout = container.layout()
        if isinstance(existing_layout, QStackedLayout):
            stacked = existing_layout
        elif existing_layout is None:
            stacked = QStackedLayout(container)
            stacked.setObjectName("sleepWidgetStackedLayout")
            stacked.setContentsMargins(0, 0, 0, 0)
        else:
            host = QWidget(container)
            host.setObjectName("sleepWidgetStackHost")
            host.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
            stacked = QStackedLayout(host)
            stacked.setContentsMargins(0, 0, 0, 0)
            existing_layout.addWidget(host)

        stacked.setStackingMode(QStackedLayout.StackingMode.StackAll)
        if stacked.indexOf(sleep_label) < 0:
            stacked.addWidget(sleep_label)
        if stacked.indexOf(self) < 0:
            stacked.addWidget(self)
        sleep_label.show()
        return stacked

    def mount(
        self,
        parent_widget: QWidget,
        *,
        sleep_label: ImageLabel | None = None,
        delay_ms: int | None = None,
    ) -> QWidget:
        """Attach to *parent_widget* (or its ``sleepWidget``) and schedule delayed WebEngine mount.

        Returns the active widget (``sleepLabel`` static ``ImageLabel`` when
        degraded or waiting for the 250ms delayed mount).
        """
        container, label, window_target = self._resolve_mount_targets(parent_widget, sleep_label)
        self._container = container
        self._sleep_label = label
        self._stacked_layout = self._ensure_stacked_layout(container, label)
        self._attach_window_filter(window_target)

        if not self._settings.stage_enabled:
            return self._degrade("disabled")
        if self._settings.reduced_motion:
            return self._degrade("reduced_motion")

        effective_delay = self._mount_delay_ms if delay_ms is None else max(0, int(delay_ms))
        self._mount_timer.stop()
        if effective_delay > 0:
            self._mount_timer.start(effective_delay)
            return label
        return self._mount_webengine_now()

    def mount_now(self) -> QWidget:
        """Cancel any pending mount timer and execute WebEngine mount immediately."""
        self._mount_timer.stop()
        return self._mount_webengine_now()

    def _attach_window_filter(self, window_target: QWidget) -> None:
        if self._window_target is window_target and self._window_filter is not None:
            return
        if self._window_target is not None and self._window_filter is not None:
            self._window_target.removeEventFilter(self._window_filter)
        self._window_target = window_target
        self._window_filter = _WindowActivityFilter(self)
        window_target.installEventFilter(self._window_filter)

    def _degrade(self, reason: str, error: Exception | None = None, *, defer_teardown: bool = False) -> ImageLabel:
        self._mount_generation += 1
        self._native_preloading = False
        self._atlas_fetching = False
        self._mount_timer.stop()
        self._gaze_timer.stop()
        self._stop_fade_animation()
        self._hide_stage_loader()
        self._teardown_native_pet()
        self._teardown_web_view(defer=defer_teardown)

        self._is_live = False
        self._is_ambient_throttled = False
        self._degrade_reason = reason
        self._last_error = error
        if error is not None:
            logger.warning(f"[l2d_stage_host] falling back to static sleepLabel ({reason}): {error!r}")

        self.hide()
        if self._sleep_label is not None:
            self._sleep_label.show()
            if self._stacked_layout is not None:
                self._stacked_layout.setCurrentWidget(self._sleep_label)
        self.degraded_to_static.emit(reason)
        return self._sleep_label

    def _on_native_head_clicked(self) -> None:
        count = self.record_headpat_click()
        if count >= HEADPAT_COMBO_THRESHOLD and self._native_pet is not None:
            dispatcher = getattr(self._native_pet, "dispatch_event", None)
            if callable(dispatcher):
                dispatcher("HEADPAT_COMBO")
        self.mascot_clicked.emit("head")

    def _on_native_leg_clicked(self) -> None:
        self.mascot_clicked.emit("legs")

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if (
            self._native_pet is None
            and hasattr(event, "button")
            and event.button() == Qt.MouseButton.LeftButton
        ):
            self.mascot_clicked.emit("stage")
        super().mousePressEvent(event)

    def bind_sleep_label(self, label: ImageLabel) -> None:
        """Refresh the tracked static fallback ``sleepLabel`` after UI rebuilds."""
        self._sleep_label = label
        if self._stacked_layout is not None and self._stacked_layout.indexOf(label) < 0:
            self._stacked_layout.insertWidget(0, label)
        if self._is_live and self._native_pet is not None:
            label.hide()
            self._hide_stage_loader()
            self.raise_()
        else:
            label.show()
            if self._atlas_fetching and self._stage_loader is not None:
                self._stage_loader.raise_()

    def _ensure_stage_loader(self) -> _L2dStageLoader | None:
        container = self._container
        if container is None or not isValid(container):
            return None
        if self._stage_loader is not None:
            if not isValid(self._stage_loader):
                self._stage_loader = None
                self._loader_filter = None
            elif self._stage_loader.parentWidget() is not container:
                self._detach_stage_loader()
            else:
                return self._stage_loader
        loader = _L2dStageLoader(container)
        filt = _LoaderContainerFilter(loader)
        container.installEventFilter(filt)
        self._stage_loader = loader
        self._loader_filter = filt
        return loader

    def _show_stage_loader(self, downloaded_bytes: int, total_bytes: int) -> None:
        loader = self._ensure_stage_loader()
        if loader is not None and isValid(loader):
            loader.show_progress(downloaded_bytes, total_bytes)

    def _hide_stage_loader(self) -> None:
        loader = self._stage_loader
        if loader is not None and isValid(loader):
            loader.hide_loader()

    def _detach_stage_loader(self) -> None:
        if self._container is not None and isValid(self._container) and self._loader_filter is not None and isValid(self._loader_filter):
            self._container.removeEventFilter(self._loader_filter)
        self._loader_filter = None
        loader = self._stage_loader
        self._stage_loader = None
        if loader is not None and isValid(loader):
            loader.hide_loader()
            loader.setParent(None)
            loader.deleteLater()

    def _on_sleep_pet_atlas_progress(self, downloaded_bytes: int, total_bytes: int, gen: int | None = None) -> None:
        if (
            (gen is not None and gen != self._mount_generation)
            or not self._alive_box[0]
            or self._closed
            or not self._atlas_fetching
            or not self._settings.stage_enabled
            or self._settings.reduced_motion
        ):
            self._hide_stage_loader()
            return
        self._atlas_downloaded_bytes = max(0, int(downloaded_bytes))
        self._atlas_total_bytes = max(0, int(total_bytes))
        self._show_stage_loader(self._atlas_downloaded_bytes, self._atlas_total_bytes)
        self.atlas_download_progress.emit(self._atlas_downloaded_bytes, self._atlas_total_bytes)

    def _on_native_preload_ready(self, gen: int, preloaded_assets: object, atlas_path_obj: object) -> None:
        if gen != self._mount_generation:
            return
        self._native_preloading = False
        if not self._alive_box[0] or self._closed or not self._settings.stage_enabled or self._settings.reduced_motion:
            return
        if self._native_pet is not None:
            return
        manifest_path = getattr(preloaded_assets, "manifest_path", None)
        atlas_path = Path(atlas_path_obj) if atlas_path_obj else None
        if manifest_path is not None:
            self._mount_native_pet_now(Path(manifest_path), atlas_path=atlas_path, preloaded_assets=preloaded_assets)

    def _on_native_preload_cache_miss(
        self,
        gen: int,
        manifest_path_str: str,
        cache_path_str: str,
        asset_name: str,
        expected_sha256: str,
    ) -> None:
        if gen != self._mount_generation:
            return
        self._native_preloading = False
        if not self._alive_box[0] or self._closed or not self._settings.stage_enabled or self._settings.reduced_motion:
            return
        if self._native_pet is not None:
            return
        self._start_atlas_download(Path(manifest_path_str), Path(cache_path_str), asset_name, expected_sha256)

    def _on_native_preload_failed(self, gen: int, reason: str, error: object) -> None:
        if gen != self._mount_generation:
            return
        self._native_preloading = False
        if not self._alive_box[0] or self._closed or not self._settings.stage_enabled or self._settings.reduced_motion:
            return
        if self._native_pet is not None:
            return
        self._degrade(reason, error=error if isinstance(error, Exception) else None)

    def _on_sleep_pet_atlas_ready(
        self,
        gen: int,
        manifest_path_str: str,
        atlas_path_str: str,
        preloaded_assets: object = None,
    ) -> None:
        if gen != self._mount_generation:
            return
        self._atlas_fetching = False
        self._hide_stage_loader()
        if not self._alive_box[0] or self._closed or not self._settings.stage_enabled or self._settings.reduced_motion:
            return
        if self._native_pet is not None:
            return
        manifest_path = Path(manifest_path_str)
        atlas_path = Path(atlas_path_str)
        if manifest_path.is_file() and atlas_path.is_file():
            self._mount_native_pet_now(manifest_path, atlas_path=atlas_path, preloaded_assets=preloaded_assets)

    def _on_sleep_pet_atlas_failed(self, gen: int, reason: str) -> None:
        if gen != self._mount_generation:
            return
        self._atlas_fetching = False
        self._hide_stage_loader()
        if not self._alive_box[0] or self._closed or not self._settings.stage_enabled or self._settings.reduced_motion:
            return
        if self._native_pet is not None:
            return
        self._degrade(reason)

    def _on_sleep_pet_atlas_finished(self, gen: int) -> None:
        if gen == self._mount_generation and self._atlas_fetching:
            self._atlas_fetching = False
            self._hide_stage_loader()

    def _start_native_preload(
        self,
        manifest_path: Path,
        *,
        atlas_path: Path | None = None,
        asset_name: str = "",
        expected_sha256: str = "",
    ) -> None:
        if self._native_preloading or self._closed or not self._alive_box[0]:
            return
        self._mount_generation += 1
        gen = self._mount_generation
        self._native_preloading = True
        relay = self._atlas_relay
        alive_box = self._alive_box
        workers_box = self._active_workers_box
        relay_lock = self._relay_lock
        with relay_lock:
            workers_box[0] += 1

        def _worker() -> None:
            try:
                if not alive_box[0] or self._closed:
                    return
                pet_mod = _load_sleep_pet_module()
                assets = pet_mod.preload_sleep_pet_assets(
                    manifest_path,
                    atlas_path=atlas_path,
                    expected_atlas_sha256=expected_sha256 or None,
                )
                if not alive_box[0] or self._closed:
                    return
                if not assets.sprite_images:
                    if atlas_path is not None and asset_name and expected_sha256:
                        relay.preload_cache_miss.emit(
                            gen, str(manifest_path), str(atlas_path), asset_name, expected_sha256
                        )
                    else:
                        relay.preload_failed.emit(
                            gen,
                            "native_pet_init_failed",
                            ValueError("SleepPetWidget loaded zero sprites from manifest/atlas"),
                        )
                    return
                relay.preloaded.emit(gen, assets, str(atlas_path) if atlas_path is not None else None)
            except ValueError as exc:
                if not alive_box[0] or self._closed:
                    return
                if atlas_path is not None and asset_name and expected_sha256 and "atlas_sha256_mismatch" in str(exc):
                    relay.preload_cache_miss.emit(
                        gen, str(manifest_path), str(atlas_path), asset_name, expected_sha256
                    )
                else:
                    relay.preload_failed.emit(gen, "native_pet_init_failed", exc)
            except (ImportError, OSError, KeyError) as exc:
                if not alive_box[0] or self._closed:
                    return
                if atlas_path is not None and asset_name and expected_sha256:
                    relay.preload_cache_miss.emit(
                        gen, str(manifest_path), str(atlas_path), asset_name, expected_sha256
                    )
                else:
                    relay.preload_failed.emit(gen, "native_pet_init_failed", exc)
            finally:
                with relay_lock:
                    workers_box[0] = max(0, workers_box[0] - 1)
                    should_delete = (not alive_box[0]) and workers_box[0] <= 0
                if should_delete and isValid(relay):
                    relay.deleteLater()

        threading.Thread(target=_worker, name="cgs-sleep-pet-preload", daemon=True).start()

    def _start_atlas_download(
        self,
        manifest_path: Path,
        cache_path: Path,
        asset_name: str,
        expected_sha256: str,
    ) -> None:
        if self._atlas_fetching or self._closed or not self._alive_box[0]:
            return
        self._mount_generation += 1
        gen = self._mount_generation
        self._atlas_fetching = True
        self._atlas_downloaded_bytes = 0
        self._atlas_total_bytes = 0
        self._show_stage_loader(0, 0)
        self.atlas_download_started.emit()
        relay = self._atlas_relay
        alive_box = self._alive_box
        workers_box = self._active_workers_box
        relay_lock = self._relay_lock
        with relay_lock:
            workers_box[0] += 1

        def _worker() -> None:
            import asyncio
            import httpx
            from utils.website.preprocess import ReleaseAssetCache

            sink = _AtlasProgressSink(
                relay,
                alive_box,
                lambda: self._closed or not self._settings.stage_enabled or self._settings.reduced_motion or gen != self._mount_generation,
                generation=gen,
            )
            request_timeout = httpx.Timeout(30.0, connect=5.0)

            async def _try_download(download_urls: tuple[str, ...], *, proxies: list[str] | None = None):
                client = _build_atlas_http_client(proxies=proxies)
                try:
                    cache = ReleaseAssetCache(
                        name="sleep_pet_atlas",
                        db_path=cache_path,
                        download_urls=download_urls,
                        data_client=client,
                        progress_callback=sink,
                        timeout=request_timeout,
                        expected_sha256=expected_sha256,
                        verify_sqlite=False,
                    )
                    return await cache.ensure()
                finally:
                    await client.aclose()

            async def _run() -> None:
                try:
                    asset = ManagedAsset(asset_name)
                    has_split_sources = hasattr(asset, "github_url")
                    primary_urls = (asset.github_url,) if has_split_sources else tuple(asset.urls)
                    res = await _try_download(primary_urls)
                    fallback_urls: tuple[str, ...] = primary_urls
                    if not res.ready and alive_box[0] and not self._closed:
                        if has_split_sources:
                            fallback_url = asset.fallback_url
                            if fallback_url:
                                fallback_urls = (asset.github_url, fallback_url)
                                res = await _try_download((fallback_url,))
                        configured_proxies = [item for item in (getattr(conf, "proxies", None) or []) if item]
                        if not res.ready and not configured_proxies and alive_box[0] and not self._closed:
                            sys_proxies = detect_system_http_proxies()
                            if sys_proxies:
                                retry_urls = fallback_urls if has_split_sources else tuple(asset.urls)
                                res = await _try_download(retry_urls, proxies=sys_proxies)
                    if not alive_box[0] or self._closed:
                        return
                    if res.ready and cache_path.is_file():
                        preloaded = None
                        try:
                            pet_mod = _load_sleep_pet_module()
                            preloaded = pet_mod.preload_sleep_pet_assets(
                                manifest_path,
                                atlas_path=cache_path,
                            )
                        except (ImportError, OSError, ValueError, KeyError) as exc:
                            logger.warning(f"[l2d_stage_host] atlas pre-decode failed: {exc!r}")
                        if alive_box[0] and not self._closed:
                            relay.ready.emit(gen, str(manifest_path), str(cache_path), preloaded)
                    else:
                        logger.warning(f"[l2d_stage_host] sleep_pet atlas download failed: {res.errors}")
                        relay.failed.emit(gen, "atlas_download_failed")
                except Exception as exc:
                    logger.warning(f"[l2d_stage_host] sleep_pet atlas download error: {exc!r}")
                    if alive_box[0] and not self._closed:
                        relay.failed.emit(gen, "atlas_download_failed")

            try:
                asyncio.run(_run())
            finally:
                with relay_lock:
                    workers_box[0] = max(0, workers_box[0] - 1)
                    should_delete = (not alive_box[0]) and workers_box[0] <= 0
                if should_delete:
                    if isValid(relay):
                        relay.deleteLater()
                elif isValid(relay):
                    relay.finished.emit(gen)

        threading.Thread(target=_worker, name="cgs-sleep-pet-atlas", daemon=True).start()

    def _mount_native_pet_now(
        self,
        manifest_path: Path,
        *,
        atlas_path: Path | None = None,
        preloaded_assets: object | None = None,
    ) -> QWidget:
        if self._native_pet is not None:
            return self._native_pet
        try:
            pet_cls = _load_sleep_pet_widget_class()
            fps_cap = max(1, int(getattr(self._settings, "stage_fps_cap", 60) or 60))
            frame_interval_ms = max(8, round(1000 / fps_cap))
            initial_paused = self._splash_active or self._is_paused
            pet = pet_cls(
                manifest_path,
                atlas_path=atlas_path,
                embedded=True,
                start_timer=True,
                paused=initial_paused,
                watch_manifest=(atlas_path is None),
                frame_interval_ms=frame_interval_ms,
                preloaded_assets=preloaded_assets,
                parent=self,
            )
            if not getattr(pet, "_sprite_pixmaps", None):
                pet.set_paused(True)
                pet.setParent(None)
                pet.deleteLater()
                raise ValueError("SleepPetWidget loaded zero sprites from manifest/atlas")
            if preloaded_assets is not None:
                self._cached_preloaded_assets = preloaded_assets
                self._cached_preloaded_key = (
                    str(manifest_path),
                    str(atlas_path) if atlas_path is not None else None,
                )
            _suppress_native_pet_builtin_bubble(pet)
            self._native_pet = pet
            self._inner_layout.addWidget(pet)
            pet.head_clicked.connect(self._on_native_head_clicked)
            if hasattr(pet, "leg_clicked"):
                pet.leg_clicked.connect(self._on_native_leg_clicked)
            self._is_live = True
            self._degrade_reason = None
            self._last_error = None
            self._hide_stage_loader()
            if self._sleep_label is not None:
                self._sleep_label.hide()
            self.show()
            if self._stacked_layout is not None:
                self._stacked_layout.setCurrentWidget(self)
            self.raise_()
            if not self._window_active:
                self._is_ambient_throttled = True
            if self._is_ambient_throttled and hasattr(pet, "set_ambient_throttle"):
                pet.set_ambient_throttle(True)
            if (self._is_paused or self._splash_active) and hasattr(pet, "set_paused"):
                pet.set_paused(True)
            self.stage_ready.emit()
            return pet
        except (ImportError, OSError, ValueError, KeyError) as exc:
            return self._degrade("native_pet_init_failed", error=exc)

    def _keep_static_visible(self) -> QWidget:
        if self._sleep_label is not None:
            self._sleep_label.show()
            if self._stacked_layout is not None:
                self._stacked_layout.setCurrentWidget(self._sleep_label)
        return self._sleep_label or self

    def _mount_webengine_now(self) -> QWidget:
        if not self._settings.stage_enabled:
            return self._degrade("disabled")
        if self._settings.reduced_motion:
            return self._degrade("reduced_motion")
        if self._use_native_pet:
            if (manifest_path := _resolve_native_manifest_path()) is not None:
                cache_key = (str(manifest_path), None)
                if self._cached_preloaded_assets is not None and self._cached_preloaded_key == cache_key:
                    return self._mount_native_pet_now(manifest_path, preloaded_assets=self._cached_preloaded_assets)
                self._start_native_preload(manifest_path)
                return self._keep_static_visible()
            candidate = Path(ori_path).joinpath("tools", "sleep_pet", "protocol", "rig_manifest.json")
            if candidate.is_file():
                atlas_info = _read_manifest_atlas_info(candidate)
                if atlas_info is None or not atlas_info[1]:
                    return self._degrade("atlas_manifest_invalid")
                asset_name, expected_sha256 = atlas_info
                cache_path = Path(ori_path).joinpath("__temp", asset_name)
                if cache_path.is_file():
                    cache_key = (str(candidate), str(cache_path))
                    if self._cached_preloaded_assets is not None and self._cached_preloaded_key == cache_key:
                        return self._mount_native_pet_now(
                            candidate,
                            atlas_path=cache_path,
                            preloaded_assets=self._cached_preloaded_assets,
                        )
                    self._start_native_preload(
                        candidate,
                        atlas_path=cache_path,
                        asset_name=asset_name,
                        expected_sha256=expected_sha256,
                    )
                    return self._keep_static_visible()
                self._start_atlas_download(candidate, cache_path, asset_name, expected_sha256)
                return self._keep_static_visible()
        if self._web_view is not None:
            return self._web_view

        try:
            view, page = self._web_view_factory(self, self._settings)
            if view is None or page is None:
                raise RuntimeError("WebEngine view factory returned None")
            self._web_view = view
            self._web_page = page
            self._web_objs_box[0] = view
            self._web_objs_box[1] = page
            self._web_objs_box[2] = getattr(view, "_stage_profile", None)
            self._inner_layout.addWidget(view)

            resolved_html = _resolve_initial_html(
                self._stage_url,
                scheme_handler=self._scheme_handler,
                initial_html=self._custom_initial_html,
            )
            self._initial_html = apply_transparency_trio(
                self,
                view,
                page,
                initial_html=resolved_html,
            )
            self._connect_load_finished(view, page)
            _load_stage_url(view, page, self._stage_url)
        except Exception as exc:
            return self._degrade("webengine_init_failed", error=exc)

        self._degrade_reason = None
        self._last_error = None
        return view

    def _connect_load_finished(self, view: QWidget, page: object) -> None:
        signal = getattr(page, "loadFinished", None) or getattr(view, "loadFinished", None)
        if signal is not None and hasattr(signal, "connect"):
            signal.connect(self.on_stage_loaded)

    def on_stage_loaded(self, ok: bool) -> None:
        """Handle WebEngine ``loadFinished`` signal: cross-fade in or degrade."""
        if not ok:
            self._degrade(
                "load_failed",
                error=RuntimeError(f"Failed to load {self._stage_url}"),
                defer_teardown=True,
            )
            return
        if self._web_view is None:
            return

        self._is_live = True
        self._degrade_reason = None
        self._apply_runtime_settings_to_page()
        self._start_cross_fade_in()
        if not self._is_paused:
            self._gaze_timer.start()
        self.stage_ready.emit()

    def _apply_runtime_settings_to_page(self) -> None:
        config_json = json.dumps(self._settings.snapshot())
        _run_page_js(
            self._web_page,
            f"window.__cgsStageConfigure && window.__cgsStageConfigure({config_json});",
        )

    def _start_cross_fade_in(self) -> None:
        self._stop_fade_animation()
        self.show()
        if self._stacked_layout is not None:
            self._stacked_layout.setCurrentWidget(self)
        self.raise_()
        # Never attach QGraphicsOpacityEffect over a native QWebEngineView child HWND:
        # on Windows Qt6 it forces a backing-store redirect that turns transparent regions opaque white.
        if self._web_view is not None or self._fade_in_ms <= 0:
            if self._opacity_effect is not None:
                self._opacity_effect.setOpacity(1.0)
            return

        if self._opacity_effect is None:
            self._opacity_effect = QGraphicsOpacityEffect(self)
            self.setGraphicsEffect(self._opacity_effect)
        self._opacity_effect.setOpacity(0.0)
        anim = QPropertyAnimation(self._opacity_effect, b"opacity", self)
        anim.setDuration(self._fade_in_ms)
        anim.setStartValue(0.0)
        anim.setEndValue(1.0)
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._fade_anim = anim
        anim.start()

    def _stop_fade_animation(self) -> None:
        if self._fade_anim is not None:
            if self._fade_anim.state() == QAbstractAnimation.State.Running:
                self._fade_anim.stop()
            self._fade_anim.deleteLater()
            self._fade_anim = None

    def set_ambient_throttled(self, throttled: bool) -> None:
        """Throttle native pet animation to low-power ambient FPS when window is unfocused but visible."""
        flag = bool(throttled)
        if self._is_ambient_throttled == flag:
            return
        self._is_ambient_throttled = flag
        if self._native_pet is not None and hasattr(self._native_pet, "set_ambient_throttle"):
            self._native_pet.set_ambient_throttle(flag)

    def set_stage_enabled(self, enabled: bool, *, save: bool = False) -> bool:
        """Live-toggle between animated L2D stage and static ``sleepLabel`` without restart."""
        flag = bool(enabled)
        if self._settings.stage_enabled != flag or save:
            self._settings.set_stage_enabled(flag, save=save)
        if not flag:
            self._degrade("disabled")
            return False
        if self._settings.reduced_motion:
            self._degrade("reduced_motion")
            return False
        if self._container is not None and not self._is_live:
            self.mount_now()
        return self._is_live

    def retry_if_needed(self) -> bool:
        """Retry failed atlas acquisition if stage is enabled and currently degraded."""
        if (
            self._container is None
            or not self._settings.stage_enabled
            or self._settings.reduced_motion
            or self._is_live
            or self._atlas_fetching
            or self._degrade_reason != "atlas_download_failed"
        ):
            return False
        self.mount_now()
        return True

    def set_paused(self, paused: bool) -> None:
        paused_bool = bool(paused)
        if self._is_paused == paused_bool:
            return
        self._is_paused = paused_bool
        if self._native_pet is not None and hasattr(self._native_pet, "set_paused"):
            self._native_pet.set_paused(paused_bool or self._splash_active)
        if paused_bool:
            self._gaze_timer.stop()
        elif self._is_live and self._web_view is not None:
            self._gaze_timer.start()
        _run_page_js(
            self._web_page,
            f"window.__cgsStageSetPaused && window.__cgsStageSetPaused({str(paused_bool).lower()});",
        )

    def dispatch_event(self, event_name: str) -> dict | None:
        """Forward a v1.4 CGS stage event (e.g. ``BURST_CRAWL_START``) to the live pet."""
        if self._native_pet is not None and hasattr(self._native_pet, "dispatch_event"):
            return self._native_pet.dispatch_event(event_name)
        return None

    def set_state(self, state_name: str, force: bool = False) -> str | None:
        if self._native_pet is not None and hasattr(self._native_pet, "set_state"):
            return self._native_pet.set_state(state_name, force=force)
        return None

    def set_expression(self, expr_name: str) -> dict | None:
        if self._native_pet is not None and hasattr(self._native_pet, "set_expression"):
            return self._native_pet.set_expression(expr_name)
        return None

    def hit_test_mascot_opaque(self, local_pos) -> bool:
        pet = self._native_pet
        if pet is not None and self._is_live and hasattr(pet, "hit_test_zone"):
            mapped = self.mapTo(pet, QPoint(int(round(local_pos.x())), int(round(local_pos.y()))))
            return pet.hit_test_zone(mapped.x(), mapped.y()) is not None
        if self._sleep_label is not None:
            mapped = self.mapTo(self._sleep_label, QPoint(int(round(local_pos.x())), int(round(local_pos.y()))))
            return self.is_pixmap_opaque_at(self._sleep_label, mapped)
        return False

    def get_head_anchor_in(self, target_widget: QWidget) -> QPoint | None:
        """Return the mascot's head crown point mapped into ``target_widget`` coordinates."""
        if not isinstance(target_widget, QWidget):
            return None
        pet = self._native_pet
        if pet is None or not self._is_live:
            if self._sleep_label is not None:
                getter = getattr(self._sleep_label, "get_head_anchor_in", None)
                if callable(getter):
                    return getter(target_widget)
                return self.map_normalized_anchor_in(self._sleep_label, target_widget)
            return None
        if pet.width() <= 0 or pet.height() <= 0:
            return None
        metrics_fn = getattr(pet, "_paint_layout_metrics", None)
        if not callable(metrics_fn):
            return None
        draw_scale, offset_x, offset_y = metrics_fn()
        canvas_x = None
        canvas_y = None
        for layer in getattr(pet, "_last_layers", ()) or ():
            if getattr(layer, "id", None) == "head" and hasattr(layer, "joint_world"):
                jx, jy = layer.joint_world
                canvas_x = float(jx) + 28.0
                canvas_y = float(jy) - 240.0
                break
        if canvas_x is None or canvas_y is None:
            anchor_fn = getattr(pet, "_find_head_anchor_canvas", None)
            if callable(anchor_fn):
                canvas_x, canvas_y = anchor_fn()
            else:
                return None
        local_x = int(round(offset_x + canvas_x * draw_scale))
        local_y = int(round(offset_y + canvas_y * draw_scale))
        local_x = max(8, min(pet.width() - 8, local_x))
        local_y = max(8, min(pet.height() - 8, local_y))
        return pet.mapTo(target_widget, QPoint(local_x, local_y))

    def push_gaze(self, nx: float, ny: float) -> bool:
        """Forward normalized cursor gaze ``(nx, ny)`` in ``[-1.0, 1.0]`` to the stage."""
        if not self._is_live or self._is_paused:
            return False
        clamped_x = max(-1.0, min(1.0, float(nx)))
        clamped_y = max(-1.0, min(1.0, float(ny)))
        return _run_page_js(
            self._web_page,
            f"window.__cgsStageSetGaze && window.__cgsStageSetGaze({clamped_x:.4f}, {clamped_y:.4f});",
        )

    def _sample_cursor_gaze(self) -> None:
        if not self._is_live or self._is_paused or not self.isVisible():
            return
        width = self.width()
        height = self.height()
        if width <= 0 or height <= 0:
            return
        local_pos = self.mapFromGlobal(QCursor.pos())
        nx = (local_pos.x() / width) * 2.0 - 1.0
        ny = (local_pos.y() / height) * 2.0 - 1.0
        self.push_gaze(nx, ny)

    def record_headpat_click(self, now: float | None = None) -> int:
        """Track headpat clicks within a 1.8s rolling window; emit combo at >=5."""
        ts = time.monotonic() if now is None else float(now)
        cutoff = ts - HEADPAT_WINDOW_SECONDS
        self._headpat_timestamps = [t for t in self._headpat_timestamps if t >= cutoff]
        self._headpat_timestamps.append(ts)
        count = len(self._headpat_timestamps)
        if count >= HEADPAT_COMBO_THRESHOLD:
            self._headpat_timestamps.clear()
            self.headpat_combo_triggered.emit(count)
        return count

    def _teardown_native_pet(self) -> None:
        pet = self._native_pet
        self._native_pet = None
        if pet is not None:
            if hasattr(pet, "set_paused"):
                pet.set_paused(True)
            self._inner_layout.removeWidget(pet)
            pet.hide()
            pet.setParent(None)
            pet.deleteLater()

    def _teardown_web_view(self, *, defer: bool = False) -> None:
        view = self._web_view
        page = self._web_page
        self._web_view = None
        self._web_page = None
        self._web_objs_box[0] = self._web_objs_box[1] = self._web_objs_box[2] = None
        _teardown_stage_web_view(self._inner_layout, view, page, defer=defer)

    def shutdown(self) -> None:
        self._closed = True
        self._mount_generation += 1
        with self._relay_lock:
            self._alive_box[0] = False
        self._atlas_fetching = False
        self._native_preloading = False
        self._cached_preloaded_assets = None
        self._cached_preloaded_key = None
        self._mount_timer.stop()
        self._gaze_timer.stop()
        self._stop_fade_animation()
        self._detach_stage_loader()
        if (
            self._window_target is not None
            and isValid(self._window_target)
            and self._window_filter is not None
            and isValid(self._window_filter)
        ):
            self._window_target.removeEventFilter(self._window_filter)
        self._window_target = None
        self._window_filter = None
        self._teardown_native_pet()
        self._teardown_web_view()
        self._is_live = False


class CgsCutinOverlay(QWidget):
    """Track B frameless transparent Cut-in overlay (100% mouse click-through)."""

    overlay_ready = Signal()
    degraded = Signal(str)

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        settings: StageSettings | None = None,
        cutin_url: str | None = CUTIN_ENTRY_URL,
        mount_delay_ms: int = DEFAULT_MOUNT_DELAY_MS,
        web_view_factory: WebViewFactory | None = None,
        scheme_handler: StageSchemeHandler | None = None,
        initial_html: str | None = None,
    ):
        super().__init__(parent)
        self.setObjectName("cgsCutinOverlay")
        self._apply_overlay_attributes()

        self._settings = settings or stage_settings
        self._cutin_url = CUTIN_ENTRY_URL if cutin_url is None else str(cutin_url).strip()
        self._mount_delay_ms = max(0, int(mount_delay_ms))
        self._web_view_factory = web_view_factory or _default_web_view_factory
        self._scheme_handler = scheme_handler
        self._custom_initial_html = initial_html
        self._initial_html = ""

        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(0)

        self._parent_window: QWidget | None = None
        self._geometry_filter: _OverlayGeometryFilter | None = None
        self._web_view: QWidget | None = None
        self._web_page: object | None = None
        self._web_objs_box: list[object | None] = [None, None, None]
        self._is_live = False
        self._degrade_reason: str | None = None
        self._last_error: Exception | None = None

        self._mount_timer = QTimer(self)
        self._mount_timer.setSingleShot(True)
        self._mount_timer.timeout.connect(self._mount_webengine_now)

        self._auto_hide_timer = QTimer(self)
        self._auto_hide_timer.setSingleShot(True)
        self._auto_hide_timer.timeout.connect(self.stop_cutin)

        def _cleanup_on_destroy(*_args, web_box=self._web_objs_box):
            view, page, profile = web_box[0], web_box[1], web_box[2]
            web_box[0] = web_box[1] = web_box[2] = None
            _dispose_web_view_objects(view, page, profile)

        self.destroyed.connect(_cleanup_on_destroy)
        self.hide()

    def _has_cutin_assets(self) -> bool:
        """Return True only when local cutin manifest/assets or explicit test HTML exist."""
        if self._custom_initial_html is not None:
            return True
        if not self._cutin_url:
            return False
        parts = urlsplit(self._cutin_url)
        query = parse_qs(parts.query)
        manifest_vals = query.get("manifest")
        if manifest_vals:
            target = _resolve_stage_asset_url_path(manifest_vals[0], scheme_handler=self._scheme_handler)
            return bool(target is not None and target.is_file())
        default_manifest = Path(ori_path).joinpath("assets", "stage", "@cgs", "sample_cutin_manifest.json")
        if default_manifest.is_file():
            return True
        default_clips_dir = Path(ori_path).joinpath("GUI", "src", "l2d_stage", "assets")
        if default_clips_dir.is_dir() and any(default_clips_dir.glob("cutin_*.webm")):
            return True
        return False

    def _use_floating_tool_window(self) -> bool:
        """Use an owned top-level Tool overlay for real desktop WebEngine so parent HWND never recreates."""
        if self._web_view_factory is not _default_web_view_factory:
            return False
        platform = (QGuiApplication.platformName() or "").strip().lower()
        return platform not in ("", "offscreen", "minimal")

    def _apply_overlay_attributes(self, *, floating_window: bool = False) -> None:
        if floating_window:
            self.setWindowFlags(
                Qt.WindowType.Tool
                | Qt.WindowType.FramelessWindowHint
                | Qt.WindowType.WindowTransparentForInput
                | Qt.WindowType.WindowDoesNotAcceptFocus
            )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAutoFillBackground(False)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)

    @property
    def mount_delay_ms(self) -> int:
        return self._mount_delay_ms

    @property
    def initial_html(self) -> str:
        return self._initial_html

    @property
    def web_view(self) -> QWidget | None:
        return self._web_view

    @property
    def web_page(self) -> object | None:
        return self._web_page

    @property
    def is_live(self) -> bool:
        return self._is_live

    @property
    def is_degraded(self) -> bool:
        return self._degrade_reason is not None

    @property
    def degrade_reason(self) -> str | None:
        return self._degrade_reason

    @property
    def last_error(self) -> Exception | None:
        return self._last_error

    def _raise_visible_dialogue_bubble(self) -> None:
        parent = self._parent_window
        if parent is None:
            return
        ctrl = getattr(parent, "cutin_dialogue_ctrl", None)
        bubble = getattr(ctrl, "bubble", None)
        if isinstance(bubble, QWidget) and bubble.isVisible():
            bubble.raise_()

    def _enforce_click_through_tree(self) -> None:
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        view = self._web_view
        if isinstance(view, QWidget):
            view.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            for child in view.findChildren(QWidget):
                child.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

    def sync_to_parent(self) -> None:
        if self._parent_window is None:
            return
        if self.isWindow():
            top_left = self._parent_window.mapToGlobal(QPoint(0, 0))
            self.setGeometry(QRect(top_left, self._parent_window.size()))
            if not self._parent_window.isVisible():
                self.hide()
                return
        else:
            self.setGeometry(self._parent_window.rect())
        if self.isVisible():
            self.raise_()
            self._raise_visible_dialogue_bubble()

    def mount(
        self,
        parent_widget: QWidget,
        *,
        delay_ms: int | None = None,
    ) -> "CgsCutinOverlay":
        """Bind frameless click-through overlay over *parent_widget* with delayed WebEngine mount."""
        if self._parent_window is not None and self._geometry_filter is not None:
            self._parent_window.removeEventFilter(self._geometry_filter)

        if self.parent() is not parent_widget:
            self.setParent(parent_widget)
        self._apply_overlay_attributes()

        self._parent_window = parent_widget
        self._geometry_filter = _OverlayGeometryFilter(self)
        parent_widget.installEventFilter(self._geometry_filter)
        self.sync_to_parent()

        if not self._settings.should_enable_cutin():
            reason = (
                "reduced_motion"
                if self._settings.reduced_motion
                else "disabled"
                if not self._settings.stage_enabled
                else "cutin_off"
            )
            self._degrade(reason)
            return self
        if not self._has_cutin_assets():
            self._degrade("no_cutin_assets")
            return self

        effective_delay = self._mount_delay_ms if delay_ms is None else max(0, int(delay_ms))
        self._mount_timer.stop()
        if effective_delay > 0:
            self._mount_timer.start(effective_delay)
            return self
        self._mount_webengine_now()
        return self

    def mount_now(self) -> "CgsCutinOverlay":
        self._mount_timer.stop()
        self._mount_webengine_now()
        return self

    def _degrade(self, reason: str, error: Exception | None = None, *, defer_teardown: bool = False) -> None:
        self._mount_timer.stop()
        self._teardown_web_view(defer=defer_teardown)
        self._is_live = False
        self._degrade_reason = reason
        self._last_error = error
        if error is not None:
            logger.warning(f"[l2d_cutin_overlay] degraded ({reason}): {error!r}")
        self.hide()
        self.degraded.emit(reason)

    def _mount_webengine_now(self) -> None:
        if not self._settings.should_enable_cutin():
            reason = "reduced_motion" if self._settings.reduced_motion else "disabled"
            self._degrade(reason)
            return
        if not self._has_cutin_assets():
            self._degrade("no_cutin_assets")
            return
        if self._web_view is not None:
            return

        try:
            if self._use_floating_tool_window() and not self.isWindow():
                self._apply_overlay_attributes(floating_window=True)
                self.sync_to_parent()
            view, page = self._web_view_factory(self, self._settings)
            if view is None or page is None:
                raise RuntimeError("WebEngine view factory returned None")
            if hasattr(view, "setFocusPolicy"):
                view.setFocusPolicy(Qt.FocusPolicy.NoFocus)

            self._web_view = view
            self._web_page = page
            self._web_objs_box[0] = view
            self._web_objs_box[1] = page
            self._web_objs_box[2] = getattr(view, "_stage_profile", None)
            self._layout.addWidget(view)
            self._enforce_click_through_tree()

            resolved_html = _resolve_initial_html(
                self._cutin_url,
                scheme_handler=self._scheme_handler,
                initial_html=self._custom_initial_html,
            )
            self._initial_html = apply_transparency_trio(
                self,
                view,
                page,
                initial_html=resolved_html,
            )
            signal = getattr(page, "loadFinished", None) or getattr(view, "loadFinished", None)
            if signal is not None and hasattr(signal, "connect"):
                signal.connect(self.on_overlay_loaded)
            _load_stage_url(view, page, self._cutin_url)
        except Exception as exc:
            self._degrade("webengine_init_failed", error=exc)
            return

        self._degrade_reason = None
        self._last_error = None

    def on_overlay_loaded(self, ok: bool) -> None:
        if not ok:
            self._degrade(
                "load_failed",
                error=RuntimeError(f"Failed to load {self._cutin_url}"),
                defer_teardown=True,
            )
            return
        self._enforce_click_through_tree()
        self._is_live = True
        self.overlay_ready.emit()

    def play_cutin(
        self,
        event_name: str,
        payload: Optional[dict] = None,
        *,
        duration_sec: float | None = None,
    ) -> bool:
        """Trigger a Cut-in animation while keeping overlay 100% click-through."""
        if not self._is_live or not self._settings.should_enable_cutin():
            return False
        self._enforce_click_through_tree()
        self.sync_to_parent()
        self.show()
        self.raise_()
        self._raise_visible_dialogue_bubble()
        hold_sec = 2.8 if duration_sec is None else max(0.3, float(duration_sec))
        self._auto_hide_timer.start(int(round(hold_sec * 1000)) + 250)
        event_json = json.dumps(str(event_name))
        payload_json = json.dumps(dict(payload or {}))
        return _run_page_js(
            self._web_page,
            f"window.__cgsCutinPlay && window.__cgsCutinPlay({event_json}, {payload_json});",
        )

    def stop_cutin(self) -> None:
        self._auto_hide_timer.stop()
        _run_page_js(self._web_page, "window.__cgsCutinStop && window.__cgsCutinStop();")
        self.hide()

    def set_stage_enabled(self, enabled: bool) -> bool:
        """Stop active cut-in and degrade when disabled; remount when re-enabled."""
        flag = bool(enabled)
        if not flag:
            self.stop_cutin()
            self._degrade("disabled")
            return False
        if not self._settings.should_enable_cutin():
            reason = "reduced_motion" if self._settings.reduced_motion else "cutin_off"
            self._degrade(reason)
            return False
        if self._parent_window is not None and not self._is_live:
            self.mount_now()
        return self._is_live

    def _teardown_web_view(self, *, defer: bool = False) -> None:
        view = self._web_view
        page = self._web_page
        self._web_view = None
        self._web_page = None
        self._web_objs_box[0] = self._web_objs_box[1] = self._web_objs_box[2] = None
        _teardown_stage_web_view(self._layout, view, page, defer=defer)

    def shutdown(self) -> None:
        self._mount_timer.stop()
        self._auto_hide_timer.stop()
        if self._parent_window is not None and self._geometry_filter is not None:
            self._parent_window.removeEventFilter(self._geometry_filter)
        self._parent_window = None
        self._geometry_filter = None
        self._teardown_web_view()
        self._is_live = False
