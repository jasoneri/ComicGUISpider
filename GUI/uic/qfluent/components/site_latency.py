# -*- coding: utf-8 -*-
from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import sys
import threading
from typing import Callable

from PySide6.QtCore import QObject, QRectF, QSignalBlocker, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontDatabase, QFontMetricsF, QIcon, QImage, QPainter, QPixmap
from qfluentwidgets import FluentIcon as FIF, TeachingTipTailPosition, TogglePushButton, ToolButton, TransparentToolButton
from shiboken6 import isValid

import GUI.src.material_ct  # noqa: F401
from GUI.uic.qfluent.components.flyout_kit import CustomTeachingTip
from utils import conf
from utils.config.qc import cgs_cfg
from utils.i18n import t
from utils.site_latency import (
    LatencyResult,
    build_proxy_url,
    probe_site_latency,
    resolve_site_probe_url,
    resolve_site_probe_verify,
)
from variables import SPIDERS

_STATE_ICON_COLORS = {
    "ok": "#22c55e",
    "warn": "#f59e0b",
    "bad": "#ef4444",
}

_ICON_SIZE_NORMAL = (38, 38)
_ICON_SIZE_COMPACT = (32, 32)
_MASCOT_SIZE_NORMAL = (74, 55)
_MASCOT_SIZE_COMPACT = (60, 44)
_SQUARE_MASCOT_SIZE_NORMAL = (55, 55)
_SQUARE_MASCOT_SIZE_COMPACT = (44, 44)


@dataclass(frozen=True, slots=True)
class _MascotSpec:
    resource: str
    normal_size: tuple[int, int]
    compact_size: tuple[int, int]
    has_card: bool = True


_STATE_MASCOTS: dict[str, _MascotSpec] = {
    "ok": _MascotSpec(":/latency/net-fast.png", _MASCOT_SIZE_NORMAL, _MASCOT_SIZE_COMPACT, has_card=True),
    "warn": _MascotSpec(":/latency/net-slow.png", _MASCOT_SIZE_NORMAL, _MASCOT_SIZE_COMPACT, has_card=True),
    "bad": _MascotSpec(":/latency/net-err.png", _SQUARE_MASCOT_SIZE_NORMAL, _SQUARE_MASCOT_SIZE_COMPACT, has_card=False),
}

_STATE_CARD_TEXT_COLORS = {
    "ok": "#166534",
    "warn": "#c2410c",
}
_CAPSULE_FONT_FAMILIES = ("Segoe UI", "Microsoft YaHei", "DejaVu Sans", "Sans Serif")
_CAPSULE_FONT_CHECKED = False


def _ensure_capsule_font_loaded() -> None:
    """Register a system UI font when Qt's offscreen plugin starts without font families."""
    global _CAPSULE_FONT_CHECKED
    if _CAPSULE_FONT_CHECKED:
        return
    _CAPSULE_FONT_CHECKED = True
    if QFontDatabase.families():
        return
    if sys.platform == "win32":
        fonts_dir = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
        candidates = (fonts_dir / "segoeuib.ttf", fonts_dir / "segoeui.ttf", fonts_dir / "msyhbd.ttc")
    elif sys.platform == "darwin":
        candidates = (Path("/System/Library/Fonts/SFNS.ttf"), Path("/System/Library/Fonts/Helvetica.ttc"))
    else:
        candidates = (Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),)
    for font_path in candidates:
        if font_path.is_file() and QFontDatabase.addApplicationFont(str(font_path)) != -1:
            return


@dataclass(frozen=True, slots=True)
class _MascotAsset:
    pixmap: QPixmap
    card_rect: QRectF | None


_MASCOT_CACHE: dict[str, _MascotAsset] = {}


def _is_card_white(ptr, off: int) -> bool:
    r, g, b, a = ptr[off], ptr[off + 1], ptr[off + 2], ptr[off + 3]
    lo = min(r, g, b)
    hi = max(r, g, b)
    return a >= 220 and lo >= 215 and (hi - lo) <= 25


def detect_mascot_card_rect(img: QImage) -> QRectF:
    """Locate the largest unobstructed bright neutral card rectangle inside a mascot asset."""
    qimg = img.convertToFormat(QImage.Format.Format_RGBA8888)
    w, h = qimg.width(), qimg.height()
    if w <= 0 or h <= 0:
        raise ValueError("Invalid mascot image dimensions")
    ptr = qimg.constBits()
    bpl = qimg.bytesPerLine()
    heights = [0] * w
    best_area = 0
    best_rect: tuple[int, int, int, int] | None = None
    for y in range(h):
        row_off = y * bpl
        for x in range(w):
            if _is_card_white(ptr, row_off + x * 4):
                heights[x] += 1
            else:
                heights[x] = 0
        stack: list[int] = []
        for i in range(w + 1):
            cur = heights[i] if i < w else 0
            while stack and heights[stack[-1]] > cur:
                ht = heights[stack.pop()]
                left = stack[-1] + 1 if stack else 0
                wd = i - left
                area = wd * wd * ht
                if area > best_area:
                    best_area = area
                    best_rect = (left, y - ht + 1, wd, ht)
            stack.append(i)
    if best_rect is None:
        raise ValueError("No HUD card interior detected in latency mascot asset")
    rx, ry, rw, rh = best_rect
    if rw < max(12, int(w * 0.25)) or rh < max(8, int(h * 0.15)):
        raise ValueError("No HUD card interior detected in latency mascot asset")
    # Reclaim central vertical headroom when only a far corner of the card is notched by a paw.
    cx0 = rx + int(rw * 0.20)
    cx1 = rx + int(rw * 0.80)
    while ry > 0 and all(_is_card_white(ptr, (ry - 1) * bpl + x * 4) for x in range(cx0, cx1)):
        ry -= 1
        rh += 1
    px, py = rw * 0.06, rh * 0.05
    return QRectF((rx + px) / w, (ry + py) / h, (rw - 2 * px) / w, (rh - 2 * py) / h)


def _load_state_mascot(state: str) -> _MascotAsset | None:
    spec = _STATE_MASCOTS.get(state)
    if spec is None:
        return None
    cached = _MASCOT_CACHE.get(state)
    if cached is not None and not cached.pixmap.isNull():
        return cached
    img = QImage(spec.resource)
    if img.isNull():
        raise FileNotFoundError(f"Failed to load latency mascot image: {spec.resource}")
    card_rect = detect_mascot_card_rect(img) if spec.has_card else None
    asset = _MascotAsset(pixmap=QPixmap.fromImage(img), card_rect=card_rect)
    _MASCOT_CACHE[state] = asset
    return asset


class _ProbeRelay(QObject):
    finished = Signal(int, object)


class SiteLatencyCapsule(TransparentToolButton):
    proxyModeChanged = Signal(bool)

    def __init__(
        self,
        gui=None,
        parent=None,
        *,
        probe_fn: Callable[..., LatencyResult] | None = None,
        on_proxy_changed: Callable[[bool], None] | None = None,
    ):
        super().__init__(parent or gui)
        self.gui = gui
        self._probe_fn = probe_fn or probe_site_latency
        self._on_proxy_changed = on_proxy_changed
        self._generation = 0
        self._site_index = 0
        self._gui_site_runtime = None
        self._last_result: LatencyResult | None = None
        self._last_probe_url = ""
        self._state = "probing"
        self._compact_mode = False
        self._last_proxy_entries: list[str] = []
        self._tip = None
        self._tip_seq = 0

        self.setObjectName("siteLatencyCapsule")
        self.setCursor(Qt.PointingHandCursor)
        self.setVisible(False)
        self._apply_state_icon()

        self._relay = _ProbeRelay()
        self._relay.finished.connect(self._on_probe_finished, Qt.QueuedConnection)
        self.clicked.connect(self._open_menu)
        self._alive_box = [True]

        def _on_destroyed(*_args, box=self._alive_box):
            box[0] = False

        self.destroyed.connect(_on_destroyed)

    @property
    def last_result(self) -> LatencyResult | None:
        return self._last_result

    def set_compact_mode(self, compact: bool) -> None:
        is_compact = bool(compact)
        if self._compact_mode == is_compact:
            self._sync_capsule_size()
            return
        self._compact_mode = is_compact
        self._sync_capsule_size()

    def _current_mascot(self) -> _MascotAsset | None:
        return _load_state_mascot(self._state)

    def _sync_capsule_size(self) -> None:
        spec = _STATE_MASCOTS.get(self._state)
        if spec is not None:
            target = spec.compact_size if self._compact_mode else spec.normal_size
        else:
            target = _ICON_SIZE_COMPACT if self._compact_mode else _ICON_SIZE_NORMAL
        if (self.width(), self.height()) != target or (self.minimumWidth(), self.minimumHeight()) != target:
            self.setFixedSize(*target)

    def _sync_tooltip(self) -> None:
        if self._site_index <= 0:
            self.setToolTip("")
        elif self._state == "probing" or self._last_result is None:
            self.setToolTip(t("测速中…"))
        else:
            self.setToolTip(self._last_result.tooltip_text)

    def _apply_state_icon(self) -> None:
        self._sync_capsule_size()
        self._sync_tooltip()
        if self._current_mascot() is not None:
            self._icon = None
            self.setIcon(QIcon())
            self.update()
            return
        color_hex = _STATE_ICON_COLORS.get(self._state)
        if color_hex is None:
            self.setIcon(FIF.SYNC)
        else:
            self.setIcon(FIF.WIFI.icon(color=QColor(color_hex)))
        self.update()

    def paintEvent(self, e) -> None:
        super().paintEvent(e)
        mascot = self._current_mascot()
        if mascot is None:
            return
        painter = QPainter(self)
        try:
            painter.setRenderHints(
                QPainter.RenderHint.Antialiasing
                | QPainter.RenderHint.SmoothPixmapTransform
                | QPainter.RenderHint.TextAntialiasing
            )
            if not self.isEnabled():
                painter.setOpacity(0.43)
            elif self.isPressed:
                painter.setOpacity(0.72)

            avail = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
            if avail.width() <= 0 or avail.height() <= 0:
                return
            pw = float(mascot.pixmap.width())
            ph = float(mascot.pixmap.height())
            scale = min(avail.width() / pw, avail.height() / ph)
            dw = pw * scale
            dh = ph * scale
            art_rect = QRectF(
                avail.x() + (avail.width() - dw) * 0.5,
                avail.y() + (avail.height() - dh) * 0.5,
                dw,
                dh,
            )
            painter.drawPixmap(art_rect, mascot.pixmap, QRectF(0.0, 0.0, pw, ph))

            cr = mascot.card_rect
            if cr is None:
                return
            text = self.status_summary_text()
            if not text:
                return
            _ensure_capsule_font_loaded()
            text_rect = QRectF(
                art_rect.x() + art_rect.width() * cr.x(),
                art_rect.y() + art_rect.height() * cr.y(),
                art_rect.width() * cr.width(),
                art_rect.height() * cr.height(),
            )
            font = QFont()
            font.setFamilies(list(_CAPSULE_FONT_FAMILIES))
            font.setStyleHint(QFont.StyleHint.SansSerif)
            font.setWeight(QFont.Weight.ExtraBold)
            max_px = max(6, int(round(text_rect.height() * 0.72)))
            chosen_px = 6
            for px_size in range(max_px, 5, -1):
                font.setPixelSize(px_size)
                fm = QFontMetricsF(font)
                text_w = max(fm.horizontalAdvance(text), fm.boundingRect(text).width())
                if text_w <= text_rect.width() - 0.5 and fm.height() <= text_rect.height() + 1.5:
                    chosen_px = px_size
                    break
            font.setPixelSize(chosen_px)
            painter.setFont(font)
            painter.setPen(QColor(_STATE_CARD_TEXT_COLORS.get(self._state, "#1f2328")))
            painter.drawText(text_rect, Qt.AlignmentFlag.AlignCenter, text)
        finally:
            painter.end()

    def status_summary_text(self) -> str:
        if self._state == "probing" or self._last_result is None:
            return t("测速中…")
        result = self._last_result
        if result.status == "bad" and (result.latency_ms is None or result.loss_rate >= 1.0):
            if result.error in ("", "timeout"):
                return t("超时")
            return t("不可达")
        if result.latency_ms is not None:
            return f"{result.latency_ms}ms"
        return t("超时")

    def _close_tip(self) -> None:
        tip = self._tip
        self._tip = None
        if tip is not None and isValid(tip):
            tip.close()

    def _on_tip_destroyed(self, seq: int) -> None:
        if self._tip_seq == seq:
            self._tip = None

    def clear_site(self) -> None:
        self._generation += 1
        self._site_index = 0
        self._gui_site_runtime = None
        self._last_result = None
        self._last_probe_url = ""
        self._state = "probing"
        self._sync_tooltip()
        self._close_tip()
        self.setVisible(False)

    def probe_site(self, site_index: int, *, gui_site_runtime=None) -> None:
        idx = int(site_index or 0)
        if idx <= 0 or idx not in SPIDERS:
            self.clear_site()
            return
        self._generation += 1
        gen = self._generation
        self._site_index = idx
        self._gui_site_runtime = gui_site_runtime
        self._state = "probing"
        self._apply_state_icon()
        self.setVisible(True)

        url = resolve_site_probe_url(idx, gui_site_runtime=gui_site_runtime)
        self._last_probe_url = url
        proxy = build_proxy_url(conf.proxies)
        verify = resolve_site_probe_verify(idx, gui_site_runtime=gui_site_runtime)

        alive_box = self._alive_box
        relay = self._relay

        def _worker():
            try:
                probe_kw: dict[str, object] = {"proxy": proxy}
                if verify is not None:
                    probe_kw["verify"] = verify
                result = self._probe_fn(idx, url, **probe_kw)
            except Exception as exc:
                result = LatencyResult(
                    site_index=idx, target_url=url, status="bad",
                    latency_ms=None, via_proxy=bool(proxy), error=type(exc).__name__,
                )
            if alive_box[0]:
                relay.finished.emit(gen, result)

        threading.Thread(target=_worker, daemon=True, name=f"site-latency-{idx}").start()

    def _on_probe_finished(self, generation: int, result: LatencyResult) -> None:
        if not isValid(self):
            return
        if generation != self._generation or self._site_index <= 0:
            return
        self._last_result = result
        if result.status == "degraded":
            self._state = "warn"
        elif result.status in ("ok", "warn", "bad"):
            self._state = result.status
        else:
            self._state = "bad"
        self._apply_state_icon()

    def retest(self) -> None:
        if self._site_index > 0:
            self.probe_site(self._site_index, gui_site_runtime=self._gui_site_runtime)

    def toggle_proxy_mode(self) -> bool:
        current = list(conf.proxies or [])
        if current:
            self._last_proxy_entries = list(current)
            conf.update(proxies=None)
            enabled = False
        else:
            candidates = list(self._last_proxy_entries) or list(cgs_cfg.proxyHistory.value or [])
            candidates = [str(item).strip() for item in candidates if str(item).strip()]
            if candidates:
                conf.update(proxies=[candidates[0]])
                enabled = True
            else:
                if self.gui is not None:
                    self.gui.ensure_conf_dialog().show_self()
                return False
        conf_dia = self.gui.conf_dia if self.gui is not None else None
        if conf_dia is not None:
            proxies_edit = conf_dia.proxiesEdit
            if proxies_edit is not None and (not isinstance(proxies_edit, QObject) or isValid(proxies_edit)):
                text = conf_dia.transfer_to_gui(conf.proxies or "")
                with QSignalBlocker(proxies_edit):
                    proxies_edit.setText(text)
        self.proxyModeChanged.emit(enabled)
        if callable(self._on_proxy_changed):
            self._on_proxy_changed(enabled)
        self.retest()
        return enabled

    @staticmethod
    def _proxy_btn_text(enabled: bool) -> str:
        return t("代理 On") if enabled else t("代理 Off")

    def create_tip_controls(
        self,
        parent=None,
        *,
        proxy_enabled: bool | None = None,
        interactive: bool = True,
    ):
        """Create the latency flyout controls (retest button + proxy toggle button)."""
        tip_parent = parent if parent is not None else (self.gui if self.gui is not None else self.window())
        retest_btn = ToolButton(FIF.SYNC, tip_parent)
        retest_btn.setObjectName("latencyRetestBtn")
        if interactive:
            retest_btn.clicked.connect(self.retest)

        is_on = bool(conf.proxies) if proxy_enabled is None else bool(proxy_enabled)
        proxy_btn = TogglePushButton(FIF.GLOBE, self._proxy_btn_text(is_on), tip_parent)
        proxy_btn.setObjectName("latencyProxyToggleBtn")
        proxy_btn.setChecked(is_on)

        if interactive:
            def _on_proxy_toggled(checked: bool, btn=proxy_btn) -> None:
                enabled = self.toggle_proxy_mode()
                if checked and not bool(conf.proxies):
                    with QSignalBlocker(btn):
                        btn.setChecked(False)
                elif bool(enabled) != bool(btn.isChecked()):
                    with QSignalBlocker(btn):
                        btn.setChecked(bool(enabled))
                btn.setText(self._proxy_btn_text(btn.isChecked()))

            proxy_btn.toggled.connect(_on_proxy_toggled)
        return retest_btn, proxy_btn

    def _open_menu(self) -> None:
        self._close_tip()
        tip_parent = self.gui if self.gui is not None else self.window()
        retest_btn, proxy_btn = self.create_tip_controls(tip_parent, interactive=True)

        self._tip_seq += 1
        seq = self._tip_seq
        tip = CustomTeachingTip.create(
            [retest_btn, proxy_btn],
            target=self,
            parent=tip_parent,
            tailPosition=TeachingTipTailPosition.TOP,
        )
        self._tip = tip
        tip.destroyed.connect(lambda *_a, s=seq: self._on_tip_destroyed(s))
