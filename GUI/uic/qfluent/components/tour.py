# -*- coding: utf-8 -*-
"""Fluent spotlight guided tour overlay with CGS mascot (`:/teach.png`).

Renders an in-window translucent scrim with an animated rounded spotlight cutout,
the CGS mascot cutout (`:/teach.png`), and a Fluent 2 speech bubble.
Uses widget-scoped ``QShortcut`` and a host-only resize filter (never app-wide).
"""
from __future__ import annotations

import html
import os
import typing as t
from dataclasses import dataclass

from PySide6.QtCore import (
    QEasingCurve,
    QEvent,
    QObject,
    QPoint,
    QPointF,
    QRect,
    QRectF,
    QSize,
    Qt,
    QTimer,
    QVariantAnimation,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QKeySequence,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QPolygonF,
    QRadialGradient,
    QShortcut,
)
from PySide6.QtWidgets import (
    QGraphicsDropShadowEffect,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    FluentIcon as FIF,
    IconWidget,
    PrimaryPushButton,
    PushButton,
    StrongBodyLabel,
    TransparentPushButton,
    TransparentToolButton,
    themeColor,
)

from assets import res
from GUI.core.theme import theme_mgr
from utils import ori_path

try:
    from shiboken6 import isValid as _qt_is_valid
except ImportError:  # pragma: no cover - PySide6 always ships shiboken6
    def _qt_is_valid(obj) -> bool:
        return obj is not None


TOUR_MASCOT_RESOURCE = ":/teach.png"

_SPOTLIGHT_PAD = 5
_SPOTLIGHT_RADIUS = 10
_BEAK_SIZE = 9
_BEAK_GAP = 10
_COMPACT_BEAK_GAP = 6
_HOST_MARGIN = 12
_COMPACT_HOST_MARGIN = 8
_BUBBLE_MAX_WIDTH = 448
_BUBBLE_COMPACT_WIDE_WIDTH = 560
_BUBBLE_COMPACT_SIDE_WIDTH = 432
_BUBBLE_MIN_WIDTH = 260
_MASCOT_SIZE = 104
_MASCOT_COMPACT_SIZE = 80
_MASCOT_GAP = 2
_COMPACT_HOST_HEIGHT = 420


def _is_dark() -> bool:
    return bool(theme_mgr.is_dark)


def _tour_res(attr: str, fallback: str) -> str:
    tour_ns = getattr(res.GUI, "Tour", None)
    if tour_ns is None:
        return fallback
    val = getattr(tour_ns, attr, "")
    text = str(val or "")
    if not text or text.startswith("GUI.Tour."):
        return fallback
    return text


def format_tour_body_html(text: str, *, dark: bool, accent_hex: str) -> str:
    """Format multi-line ``+ `` bullet copy into hanging-indent rich HTML."""
    lines = [ln.strip() for ln in str(text or "").splitlines() if ln.strip()]
    if not lines:
        return ""
    body_color = "#d6d9e0" if dark else "#374151"
    rows: list[str] = []
    for idx, line in enumerate(lines):
        pad_bottom = "4px" if idx < len(lines) - 1 else "0px"
        if line.startswith(("+ ", "- ")):
            content = html.escape(line[2:].strip())
            rows.append(
                f"<tr>"
                f"<td valign='top' style='color:{accent_hex};font-weight:700;"
                f"padding:0 6px {pad_bottom} 0;white-space:nowrap;'>+</td>"
                f"<td valign='top' style='color:{body_color};line-height:1.42;"
                f"padding:0 0 {pad_bottom} 0;'>{content}</td>"
                f"</tr>"
            )
        else:
            content = html.escape(line)
            rows.append(
                f"<tr><td colspan='2' style='color:{body_color};line-height:1.42;"
                f"padding:0 0 {pad_bottom} 0;'>{content}</td></tr>"
            )
    return f"<table cellspacing='0' cellpadding='0' border='0'>{''.join(rows)}</table>"


def is_auto_tour_suppressed() -> bool:
    """Return True when first-run auto-tour should stay quiet (offscreen or env opt-out)."""
    if os.environ.get("QT_QPA_PLATFORM") == "offscreen":
        return True
    flag = str(os.environ.get("CGS_DISABLE_AUTO_TOUR", "")).strip().lower()
    return flag in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class TourStep:
    """Declarative step bound to one or more live widgets inside a host window."""

    step_id: str
    title: str
    body: str
    target_resolver: t.Callable[[], t.Any]
    icon: t.Any = None
    hint: str = ""
    preferred_placement: str = "auto"
    on_enter: t.Callable[[], None] | None = None
    on_leave: t.Callable[[], None] | None = None
    on_theme_changed: t.Callable[[], None] | None = None


def resolve_target_rect(host: QWidget, target: t.Any) -> QRect | None:
    """Compute the union bounding rect of one or more visible widgets / host QRects."""
    if target is None or not _qt_is_valid(host):
        return None
    items = target if isinstance(target, (tuple, list)) else (target,)

    union: QRect | None = None
    for item in items:
        if isinstance(item, QRect):
            if item.isEmpty():
                continue
            rect = QRect(item)
        elif isinstance(item, QWidget) and _qt_is_valid(item):
            if not item.isVisible():
                continue
            size = item.size()
            if size.width() <= 0 or size.height() <= 0:
                continue
            top_left = item.mapTo(host, QPoint(0, 0))
            rect = QRect(top_left, size)
        else:
            continue
        union = rect if union is None else union.united(rect)

    if union is None:
        return None
    clamped = union.intersected(host.rect())
    if clamped.isEmpty():
        return None
    return clamped


def choose_bubble_placement(
    host_rect: QRect,
    spotlight_rect: QRect | None,
    bubble_size: QSize,
    preferred: str = "auto",
    *,
    margin: int = _HOST_MARGIN,
    gap: int = _BEAK_GAP,
) -> tuple[QPoint, str, int]:
    """Choose ``(top_left, tail_side, tail_offset)`` keeping a rect inside ``host_rect``."""
    bw = min(bubble_size.width(), max(120, host_rect.width() - 2 * margin))
    bh = min(bubble_size.height(), max(90, host_rect.height() - 2 * margin))

    if spotlight_rect is None or spotlight_rect.isEmpty():
        x = host_rect.x() + max(margin, (host_rect.width() - bw) // 2)
        y = host_rect.y() + max(margin, (host_rect.height() - bh) // 2)
        return QPoint(x, y), "none", 0

    space = {
        "bottom": host_rect.bottom() - spotlight_rect.bottom() - margin,
        "top": spotlight_rect.top() - host_rect.top() - margin,
        "right": host_rect.right() - spotlight_rect.right() - margin,
        "left": spotlight_rect.left() - host_rect.left() - margin,
    }
    needed = {
        "bottom": bh + gap,
        "top": bh + gap,
        "right": bw + gap,
        "left": bw + gap,
    }
    order = ["bottom", "top", "left", "right"]
    if preferred in order:
        order.remove(preferred)
        order.insert(0, preferred)

    side = next((s for s in order if space[s] >= needed[s]), None)
    if side is None:
        side = max(order, key=lambda s: space[s] - needed[s])

    cx = spotlight_rect.center().x()
    cy = spotlight_rect.center().y()
    min_x = host_rect.left() + margin
    max_x = max(min_x, host_rect.right() - bw - margin)
    min_y = host_rect.top() + margin
    max_y = max(min_y, host_rect.bottom() - bh - margin)

    if side == "bottom":
        x = max(min_x, min(cx - bw // 2, max_x))
        y = max(min_y, min(spotlight_rect.bottom() + gap, max_y))
        tail_side = "top"
        tail_offset = max(24, min(cx - x, bw - 24))
    elif side == "top":
        x = max(min_x, min(cx - bw // 2, max_x))
        y = max(min_y, min(spotlight_rect.top() - gap - bh, max_y))
        tail_side = "bottom"
        tail_offset = max(24, min(cx - x, bw - 24))
    elif side == "left":
        x = max(min_x, min(spotlight_rect.left() - gap - bw, max_x))
        y = max(min_y, min(cy - bh // 2, max_y))
        tail_side = "right"
        tail_offset = max(24, min(cy - y, bh - 24))
    else:
        x = max(min_x, min(spotlight_rect.right() + gap, max_x))
        y = max(min_y, min(cy - bh // 2, max_y))
        tail_side = "left"
        tail_offset = max(24, min(cy - y, bh - 24))

    return QPoint(int(x), int(y)), tail_side, int(tail_offset)


def choose_mascot_bubble_placement(
    host_rect: QRect,
    spotlight_rect: QRect | None,
    bubble_size: QSize,
    mascot_size: int = _MASCOT_SIZE,
    preferred: str = "auto",
    *,
    margin: int = _HOST_MARGIN,
    gap: int = _BEAK_GAP,
) -> tuple[QPoint, QPoint, str, int]:
    """Place ``(mascot_pos, bubble_pos, tail_side, tail_offset)`` as a paired speech group.

    The speech-bubble beak always points horizontally toward the mascot, while the
    mascot leans toward right-edge spotlights (matching ``teach.png`` pointing right).
    """
    group_w = mascot_size + _MASCOT_GAP + bubble_size.width()
    group_h = max(mascot_size, bubble_size.height())
    group_pos, _rel_side, _rel_off = choose_bubble_placement(
        host_rect, spotlight_rect, QSize(group_w, group_h), preferred=preferred,
        margin=margin, gap=gap,
    )

    mascot_on_right = False
    if spotlight_rect is not None and not spotlight_rect.isEmpty():
        if spotlight_rect.center().x() > host_rect.left() + int(host_rect.width() * 0.58):
            mascot_on_right = True

    bubble_y = group_pos.y() + max(0, (group_h - bubble_size.height()) // 2)
    min_y = host_rect.top() + margin
    max_by = max(min_y, host_rect.bottom() - bubble_size.height() - margin)
    bubble_y = max(min_y, min(bubble_y, max_by))

    mascot_y = bubble_y + min(bubble_size.height() // 2, 60) - mascot_size // 2
    max_my = max(min_y, host_rect.bottom() - mascot_size - margin)
    mascot_y = max(min_y, min(mascot_y, max_my))

    if mascot_on_right:
        bubble_x = group_pos.x()
        mascot_x = bubble_x + bubble_size.width() + _MASCOT_GAP
        tail_side = "right"
    else:
        mascot_x = group_pos.x()
        bubble_x = mascot_x + mascot_size + _MASCOT_GAP
        tail_side = "left"

    mascot_cy = mascot_y + mascot_size // 2
    tail_offset = max(24, min(mascot_cy - bubble_y, bubble_size.height() - 24))
    return QPoint(int(mascot_x), int(mascot_y)), QPoint(int(bubble_x), int(bubble_y)), tail_side, int(tail_offset)


class _HostResizeFilter(QObject):
    """Host-only event filter syncing overlay geometry on host resize/show."""

    def __init__(self, owner: "CoachmarkTourOverlay"):
        super().__init__(owner)
        self._owner = owner

    def eventFilter(self, obj, event) -> bool:
        if obj is self._owner._host and event.type() in (QEvent.Type.Resize, QEvent.Type.Show):
            if self._owner.is_running:
                self._owner.sync_geometry(animate=False)
        return False


class _TourMascotWidget(QWidget):
    """CGS mascot badge rendering ``:/teach.png`` with soft radial veil and hop."""

    def __init__(self, parent: QWidget | None = None, *, size: int = _MASCOT_SIZE):
        super().__init__(parent)
        self.setObjectName("CgsTourMascot")
        self.setFixedSize(size, size)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._pixmap: QPixmap | None = self._load_pixmap()
        self._bounce_y = 0.0
        self._bounce_anim = QVariantAnimation(self)
        self._bounce_anim.setDuration(260)
        self._bounce_anim.setKeyValueAt(0.0, 0.0)
        self._bounce_anim.setKeyValueAt(0.42, -6.0)
        self._bounce_anim.setKeyValueAt(1.0, 0.0)
        self._bounce_anim.setEasingCurve(QEasingCurve.Type.OutQuad)
        self._bounce_anim.valueChanged.connect(self._on_bounce)

    @staticmethod
    def _feather_bottom(pm: QPixmap) -> QPixmap:
        """Softly dissolve the flat bottom edge of ``teach.png`` into the radial diffusion veil."""
        out = QPixmap(pm.size())
        out.fill(Qt.GlobalColor.transparent)
        p = QPainter(out)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        p.drawPixmap(0, 0, pm)
        p.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationIn)
        h = float(pm.height())
        grad = QLinearGradient(0.0, 0.0, 0.0, h)
        grad.setColorAt(0.0, QColor(0, 0, 0, 255))
        grad.setColorAt(0.84, QColor(0, 0, 0, 255))
        grad.setColorAt(0.95, QColor(0, 0, 0, 110))
        grad.setColorAt(1.0, QColor(0, 0, 0, 0))
        p.fillRect(out.rect(), grad)
        p.end()
        return out

    @classmethod
    def _load_pixmap(cls) -> QPixmap | None:
        pm = QPixmap(TOUR_MASCOT_RESOURCE)
        if not pm.isNull():
            return cls._feather_bottom(pm)
        disk_path = ori_path.joinpath("GUI/src/teach.png")
        if disk_path.is_file():
            pm = QPixmap(str(disk_path))
            if not pm.isNull():
                return cls._feather_bottom(pm)
        return None

    @property
    def has_art(self) -> bool:
        return self._pixmap is not None and not self._pixmap.isNull()

    def set_badge_size(self, size: int) -> None:
        if self.width() != size or self.height() != size:
            self.setFixedSize(size, size)

    def play_greeting(self) -> None:
        self._bounce_anim.stop()
        self._bounce_anim.start()
        self.update()

    def _on_bounce(self, value) -> None:
        self._bounce_y = float(value)
        self.update()

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.play_greeting()
            event.accept()
            return
        super().mousePressEvent(event)

    def paintEvent(self, _event) -> None:
        if not self.has_art:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)

        w, h = float(self.width()), float(self.height())
        cx, cy = w / 2.0, h / 2.0 + self._bounce_y
        aura_r = min(w, h) * 0.49

        dark = _is_dark()
        accent = themeColor()

        # Layer 1: borderless Gaussian-like radial diffusion veil (matching acggr).
        veil = QRadialGradient(QPointF(cx, cy), aura_r)
        if dark:
            veil.setColorAt(0.0, QColor(34, 39, 52, 210))
            veil.setColorAt(0.42, QColor(30, 35, 48, 168))
            veil.setColorAt(0.68, QColor(24, 29, 42, 82))
            veil.setColorAt(0.88, QColor(18, 22, 34, 20))
            veil.setColorAt(1.0, QColor(18, 22, 34, 0))
        else:
            veil.setColorAt(0.0, QColor(255, 255, 255, 220))
            veil.setColorAt(0.42, QColor(246, 249, 255, 178))
            veil.setColorAt(0.68, QColor(238, 243, 252, 84))
            veil.setColorAt(0.88, QColor(230, 238, 250, 20))
            veil.setColorAt(1.0, QColor(230, 238, 250, 0))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(veil)
        painter.drawEllipse(QPointF(cx, cy), aura_r, aura_r)

        # Layer 2: subtle off-center accent mist (liquid-glass ambient glow, zero hard rim).
        glow_center = QPointF(cx - aura_r * 0.10, cy - aura_r * 0.12)
        glow = QRadialGradient(glow_center, aura_r * 0.92)
        c0 = QColor(accent)
        c0.setAlpha(68 if dark else 48)
        c1 = QColor(accent)
        c1.setAlpha(24 if dark else 16)
        c2 = QColor(accent)
        c2.setAlpha(0)
        glow.setColorAt(0.0, c0)
        glow.setColorAt(0.55, c1)
        glow.setColorAt(1.0, c2)
        painter.setBrush(glow)
        painter.drawEllipse(QPointF(cx, cy), aura_r, aura_r)

        # Render teach.png cleanly inside the diffused core (borderless, soft-feathered bottom).
        art_side = min(w, h) * 0.92
        target = QRectF(cx - art_side / 2.0, cy - art_side * 0.52, art_side, art_side)
        src = QRectF(0.0, 0.0, float(self._pixmap.width()), float(self._pixmap.height()))
        painter.drawPixmap(target, self._pixmap, src)


class _TourStepDots(QWidget):
    """Compact Fluent pips indicator; clicking any dot jumps directly to that step."""

    step_clicked = Signal(int)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._count = 0
        self._current = 0
        self._dot_rects: list[QRectF] = []
        self.setFixedHeight(18)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def set_progress(self, current: int, count: int) -> None:
        self._count = max(0, int(count))
        self._current = max(0, min(int(current), max(0, self._count - 1)))
        width = max(20, self._count * 12 + 20)
        self.setFixedWidth(width)
        self.update()

    def paintEvent(self, _event) -> None:
        if self._count <= 0:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        accent = themeColor()
        inactive = QColor(255, 255, 255, 92) if _is_dark() else QColor(15, 23, 42, 76)

        x = 2.0
        cy = self.height() / 2.0
        self._dot_rects = []
        for idx in range(self._count):
            active = idx == self._current
            w = 18.0 if active else 6.0
            h = 6.0
            rect = QRectF(x, cy - h / 2.0, w, h)
            self._dot_rects.append(rect.adjusted(-3, -5, 3, 5))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(accent if active else inactive)
            painter.drawRoundedRect(rect, 3.0, 3.0)
            x += w + 6.0

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            pos = event.position()
            for idx, hit_rect in enumerate(self._dot_rects):
                if hit_rect.contains(pos):
                    self.step_clicked.emit(idx)
                    return
        super().mouseReleaseEvent(event)


class _TourBubbleCard(QWidget):
    """Fluent 2 speech bubble card with directional beak, step pips, and action bar."""

    prev_clicked = Signal()
    next_clicked = Signal()
    skip_clicked = Signal()
    step_selected = Signal(int)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("CgsTourBubbleCard")
        self._tail_side = "none"
        self._tail_offset = 0
        self._raw_body = ""
        self._compact = False
        self._build_ui()
        self._apply_shadow()
        self.apply_theme()

    def _build_ui(self) -> None:
        self._outer = QVBoxLayout(self)
        self._outer.setContentsMargins(_BEAK_SIZE, 5, _BEAK_SIZE, 5)
        self._outer.setSpacing(0)

        self._body_container = QWidget(self)
        self._body_container.setObjectName("CgsTourCardBody")
        self._card_layout = QVBoxLayout(self._body_container)
        self._card_layout.setContentsMargins(15, 12, 13, 12)
        self._card_layout.setSpacing(8)

        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(7)

        self.step_badge = QLabel("1 / 1", self._body_container)
        self.step_badge.setObjectName("CgsTourStepBadge")
        self.step_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.icon_widget = IconWidget(FIF.INFO, self._body_container)
        self.icon_widget.setFixedSize(16, 16)

        self.title_label = StrongBodyLabel("", self._body_container)
        self.title_label.setObjectName("CgsTourTitle")
        self.title_label.setWordWrap(True)

        self.close_btn = TransparentToolButton(FIF.CLOSE, self._body_container)
        self.close_btn.setObjectName("CgsTourCloseBtn")
        self.close_btn.setFixedSize(26, 26)
        self.close_btn.setIconSize(QSize(11, 11))
        self.close_btn.clicked.connect(self.skip_clicked.emit)

        header.addWidget(self.step_badge, 0, Qt.AlignmentFlag.AlignVCenter)
        header.addWidget(self.icon_widget, 0, Qt.AlignmentFlag.AlignVCenter)
        header.addWidget(self.title_label, 1, Qt.AlignmentFlag.AlignVCenter)
        header.addWidget(self.close_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        self._card_layout.addLayout(header)

        self.body_label = BodyLabel("", self._body_container)
        self.body_label.setObjectName("CgsTourBody")
        self.body_label.setTextFormat(Qt.TextFormat.RichText)
        self.body_label.setWordWrap(True)
        self._card_layout.addWidget(self.body_label)

        self.hint_box = QWidget(self._body_container)
        self.hint_box.setObjectName("CgsTourHintBox")
        self.hint_box.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
        hint_row = QHBoxLayout(self.hint_box)
        hint_row.setContentsMargins(9, 6, 9, 6)
        hint_row.setSpacing(6)
        self._hint_icon = IconWidget(FIF.INFO, self.hint_box)
        self._hint_icon.setFixedSize(13, 13)
        self.hint_label = CaptionLabel("", self.hint_box)
        self.hint_label.setObjectName("CgsTourHintLabel")
        self.hint_label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.hint_label.setWordWrap(True)
        self.hint_label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
        hint_row.addWidget(self._hint_icon, 0, Qt.AlignmentFlag.AlignVCenter)
        hint_row.addWidget(self.hint_label, 1)
        self.hint_box.hide()
        self._card_layout.addWidget(self.hint_box)

        self._footer_layout = QHBoxLayout()
        self._footer_layout.setContentsMargins(0, 2, 0, 0)
        self._footer_layout.setSpacing(6)

        self.dots = _TourStepDots(self._body_container)
        self.dots.step_clicked.connect(self.step_selected.emit)

        self.skip_btn = TransparentPushButton(_tour_res("action_skip", "跳过"), self._body_container)
        self.skip_btn.setObjectName("CgsTourSkipBtn")
        self.skip_btn.setFixedHeight(28)
        self.skip_btn.clicked.connect(self.skip_clicked.emit)

        self.prev_btn = PushButton(_tour_res("action_prev", "上一步"), self._body_container)
        self.prev_btn.setObjectName("CgsTourPrevBtn")
        self.prev_btn.setFixedHeight(28)
        self.prev_btn.clicked.connect(self.prev_clicked.emit)

        self.next_btn = PrimaryPushButton(_tour_res("action_next", "下一步"), self._body_container)
        self.next_btn.setObjectName("CgsTourNextBtn")
        self.next_btn.setFixedHeight(28)
        self.next_btn.clicked.connect(self.next_clicked.emit)

        self._footer_layout.addWidget(self.dots, 0, Qt.AlignmentFlag.AlignVCenter)
        self._footer_layout.addStretch(1)
        self._footer_layout.addWidget(self.skip_btn)
        self._footer_layout.addWidget(self.prev_btn)
        self._footer_layout.addWidget(self.next_btn)
        self._card_layout.addLayout(self._footer_layout)

        self._outer.addWidget(self._body_container)

    def set_compact(self, compact: bool) -> None:
        if self._compact == compact:
            return
        self._compact = compact
        if compact:
            self._card_layout.setContentsMargins(12, 8, 10, 8)
            self._card_layout.setSpacing(5)
            self._footer_layout.setContentsMargins(0, 1, 0, 0)
            btn_h = 25
        else:
            self._card_layout.setContentsMargins(15, 12, 13, 12)
            self._card_layout.setSpacing(8)
            self._footer_layout.setContentsMargins(0, 2, 0, 0)
            btn_h = 28
        for btn in (self.skip_btn, self.prev_btn, self.next_btn):
            btn.setFixedHeight(btn_h)

    def _apply_shadow(self) -> None:
        shadow = QGraphicsDropShadowEffect(self)
        shadow.setBlurRadius(24)
        shadow.setOffset(0, 6)
        shadow.setColor(QColor(0, 0, 0, 110 if _is_dark() else 42))
        self.setGraphicsEffect(shadow)
        self._shadow = shadow

    def set_tail(self, side: str, offset: int) -> None:
        self._tail_side = side
        self._tail_offset = offset
        v_pad = _BEAK_SIZE if side in ("top", "bottom") else 5
        self._outer.setContentsMargins(_BEAK_SIZE, v_pad, _BEAK_SIZE, v_pad)
        self.update()

    def set_step(self, step: TourStep, index: int, total: int) -> None:
        self.step_badge.setText(f"{index + 1} / {total}")
        if step.icon is not None:
            self.icon_widget.setIcon(step.icon)
            self.icon_widget.show()
        else:
            self.icon_widget.hide()
        self.title_label.setText(step.title)
        self._raw_body = step.body
        self._render_body()
        if step.hint:
            self.hint_label.setText(step.hint)
            self.hint_box.show()
        else:
            self.hint_label.setText("")
            self.hint_box.hide()
        self.dots.set_progress(index, total)
        self.prev_btn.setVisible(index > 0)
        is_last = index >= total - 1
        self.skip_btn.setText(_tour_res("action_skip", "跳过"))
        self.skip_btn.setVisible(not is_last)
        self.prev_btn.setText(_tour_res("action_prev", "上一步"))
        self.next_btn.setText(
            _tour_res("action_finish", "开始使用") if is_last else _tour_res("action_next", "下一步")
        )

    def apply_theme(self) -> None:
        dark = _is_dark()
        accent = themeColor()
        if not dark and accent.lightness() > 135:
            accent = QColor("#007c86")
        accent_rgba = f"rgba({accent.red()}, {accent.green()}, {accent.blue()}, {0.22 if dark else 0.14})"
        accent_text = accent.lighter(130).name() if dark else accent.darker(135).name()
        hint_bg = "rgba(255, 255, 255, 0.05)" if dark else "rgba(15, 23, 42, 0.045)"
        hint_border = "rgba(255, 255, 255, 0.08)" if dark else "rgba(15, 23, 42, 0.08)"
        body_color = "#d6d9e0" if dark else "#374151"
        hint_color = "#a5adbd" if dark else "#526071"
        title_color = "#f6f7f9" if dark else "#111827"

        self.setStyleSheet(
            f"""
            QWidget#CgsTourCardBody {{
                background: transparent;
            }}
            QLabel#CgsTourStepBadge {{
                background: {accent_rgba};
                color: {accent_text};
                border-radius: 10px;
                padding: 2px 8px;
                font-size: 11px;
                font-weight: 600;
            }}
            QLabel#CgsTourTitle {{
                color: {title_color};
                font-size: 14px;
            }}
            QLabel#CgsTourBody {{
                color: {body_color};
                font-size: 12.5px;
            }}
            QWidget#CgsTourHintBox {{
                background: {hint_bg};
                border: 1px solid {hint_border};
                border-radius: 8px;
            }}
            QLabel#CgsTourHintLabel {{
                color: {hint_color};
                font-size: 11.5px;
            }}
            """
        )
        if getattr(self, "_shadow", None) is not None:
            self._shadow.setColor(QColor(0, 0, 0, 110 if dark else 42))
        self._render_body()
        self.dots.update()
        self.update()

    def _render_body(self) -> None:
        dark = _is_dark()
        accent = themeColor()
        if not dark and accent.lightness() > 135:
            accent = QColor("#007c86")
        accent_hex = accent.lighter(135).name() if dark else accent.darker(110).name()
        self.body_label.setText(format_tour_body_html(self._raw_body, dark=dark, accent_hex=accent_hex))
        self.body_label.updateGeometry()
        self._body_container.updateGeometry()
        self.updateGeometry()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        dark = _is_dark()
        fill = QColor(42, 42, 46) if dark else QColor(252, 252, 253)
        border = QColor(255, 255, 255, 52) if dark else QColor(15, 23, 42, 28)

        mx = float(_BEAK_SIZE)
        my = float(_BEAK_SIZE if self._tail_side in ("top", "bottom") else 5)
        card = QRectF(mx, my, self.width() - 2 * mx, self.height() - 2 * my)
        path = QPainterPath()
        path.addRoundedRect(card, 14.0, 14.0)

        if self._tail_side != "none":
            beak = self._beak_polygon(card)
            if beak is not None:
                beak_path = QPainterPath()
                beak_path.addPolygon(beak)
                path = path.united(beak_path)

        painter.setPen(QPen(border, 1.2 if dark else 1.0))
        painter.setBrush(fill)
        painter.drawPath(path)

    def _beak_polygon(self, card: QRectF) -> QPolygonF | None:
        s = float(_BEAK_SIZE)
        half = s * 0.85
        if self._tail_side == "top":
            cx = max(card.left() + 22.0, min(float(self._tail_offset), card.right() - 22.0))
            return QPolygonF([
                QPointF(cx - half, card.top() + 1.0),
                QPointF(cx, card.top() - s + 1.0),
                QPointF(cx + half, card.top() + 1.0),
            ])
        if self._tail_side == "bottom":
            cx = max(card.left() + 22.0, min(float(self._tail_offset), card.right() - 22.0))
            return QPolygonF([
                QPointF(cx - half, card.bottom() - 1.0),
                QPointF(cx, card.bottom() + s - 1.0),
                QPointF(cx + half, card.bottom() - 1.0),
            ])
        if self._tail_side == "left":
            cy = max(card.top() + 22.0, min(float(self._tail_offset), card.bottom() - 22.0))
            return QPolygonF([
                QPointF(card.left() + 1.0, cy - half),
                QPointF(card.left() - s + 1.0, cy),
                QPointF(card.left() + 1.0, cy + half),
            ])
        if self._tail_side == "right":
            cy = max(card.top() + 22.0, min(float(self._tail_offset), card.bottom() - 22.0))
            return QPolygonF([
                QPointF(card.right() - 1.0, cy - half),
                QPointF(card.right() + s - 1.0, cy),
                QPointF(card.right() - 1.0, cy + half),
            ])
        return None


class CoachmarkTourOverlay(QWidget):
    """In-window spotlight guided tour overlay with CGS mascot and speech bubble."""

    step_changed = Signal(int, str)
    finished = Signal(str)  # "completed" | "skipped"

    def __init__(self, host: QWidget):
        super().__init__(host)
        self.setObjectName("CgsTourOverlay")
        self._host = host
        self._steps: list[TourStep] = []
        self._index = -1
        self._spotlight_rect: QRectF | None = None
        self._target_spotlight: QRectF | None = None
        self._on_complete: t.Callable[[str], None] | None = None

        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

        self.mascot = _TourMascotWidget(self)
        self.bubble = _TourBubbleCard(self)
        self.bubble.prev_clicked.connect(self.prev_step)
        self.bubble.next_clicked.connect(self.next_step)
        self.bubble.skip_clicked.connect(self.skip)
        self.bubble.step_selected.connect(self.go_to_step)

        self._spot_anim = QVariantAnimation(self)
        self._spot_anim.setDuration(180)
        self._spot_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._spot_anim.valueChanged.connect(self._on_spot_anim_value)

        self._host_filter = _HostResizeFilter(self)
        if _qt_is_valid(host):
            host.installEventFilter(self._host_filter)

        self._install_shortcuts()
        theme_mgr.subscribe(self._on_theme_changed)
        self.destroyed.connect(lambda _obj=None: self._cleanup())
        self.hide()

    def _cleanup(self) -> None:
        theme_mgr.unsubscribe(self._on_theme_changed)
        if _qt_is_valid(self._host):
            self._host.removeEventFilter(self._host_filter)

    def _install_shortcuts(self) -> None:
        ctx = Qt.ShortcutContext.WidgetWithChildrenShortcut
        bindings = (
            (Qt.Key.Key_Escape, self.skip),
            (Qt.Key.Key_Left, self.prev_step),
            (Qt.Key.Key_Right, self.next_step),
            (Qt.Key.Key_Return, self.next_step),
            (Qt.Key.Key_Enter, self.next_step),
        )
        self._shortcuts = []
        for key, slot in bindings:
            shortcut = QShortcut(QKeySequence(key), self)
            shortcut.setContext(ctx)
            shortcut.activated.connect(slot)
            self._shortcuts.append(shortcut)

    def _on_theme_changed(self, _theme=None) -> None:
        if not _qt_is_valid(self):
            return
        step = self.current_step
        if self.is_running and step is not None and step.on_theme_changed is not None:
            step.on_theme_changed()
        self.bubble.apply_theme()
        self.mascot.update()
        self.update()

    @property
    def is_running(self) -> bool:
        return self.isVisible() and 0 <= self._index < len(self._steps)

    @property
    def current_index(self) -> int:
        return self._index

    @property
    def step_count(self) -> int:
        return len(self._steps)

    @property
    def current_step(self) -> TourStep | None:
        if 0 <= self._index < len(self._steps):
            return self._steps[self._index]
        return None

    def start(
        self,
        steps: t.Sequence[TourStep],
        *,
        on_complete: t.Callable[[str], None] | None = None,
    ) -> bool:
        """Start the tour from step 0. Returns False if ``steps`` is empty."""
        step_list = list(steps)
        if not step_list or not _qt_is_valid(self._host):
            return False
        self._leave_current_step()
        self._steps = step_list
        self._index = -1
        self._spotlight_rect = None
        self._target_spotlight = None
        self._on_complete = on_complete
        self.setGeometry(self._host.rect())
        self.bubble.apply_theme()
        self.show()
        self.raise_()
        self.setFocus(Qt.FocusReason.ActiveWindowFocusReason)
        self.go_to_step(0, animate=False)
        return True

    def go_to_step(self, index: int, *, animate: bool = True) -> None:
        if not (0 <= index < len(self._steps)):
            return
        if index == self._index:
            self.sync_geometry(animate=False)
            return
        prev_step = self.current_step
        next_step = self._steps[index]
        if prev_step is not None and prev_step.on_leave is not None:
            prev_step.on_leave()
        self._index = index
        if next_step.on_enter is not None:
            next_step.on_enter()
        self.bubble.set_step(next_step, index, len(self._steps))
        self.sync_geometry(animate=animate)
        if self.mascot.has_art:
            self.mascot.play_greeting()
        self.step_changed.emit(index, next_step.step_id)

    def next_step(self) -> None:
        if not self.is_running:
            return
        if self._index + 1 >= len(self._steps):
            self._finish("completed")
            return
        self.go_to_step(self._index + 1)

    def prev_step(self) -> None:
        if not self.is_running or self._index <= 0:
            return
        self.go_to_step(self._index - 1)

    def skip(self) -> None:
        if not self.is_running:
            return
        self._finish("skipped")

    def dismiss(self) -> None:
        """Close silently without triggering completion persistence (used on teardown)."""
        self._spot_anim.stop()
        self.hide()
        self._leave_current_step()
        self._index = -1
        self._steps = []
        self._on_complete = None

    def _finish(self, reason: str) -> None:
        self._spot_anim.stop()
        self.hide()
        self._leave_current_step()
        callback = self._on_complete
        self._index = -1
        self._steps = []
        self._on_complete = None
        if callback is not None:
            callback(reason)
        self.finished.emit(reason)

    def _leave_current_step(self) -> None:
        step = self.current_step
        if step is not None and step.on_leave is not None:
            step.on_leave()

    def sync_geometry(self, *, animate: bool = False) -> None:
        """Re-fit the overlay to the host and reposition spotlight, mascot, and bubble."""
        if not _qt_is_valid(self) or not _qt_is_valid(self._host):
            return
        self.setGeometry(self._host.rect())
        if not self.isVisible():
            return
        self.raise_()
        step = self.current_step
        if step is None:
            return

        raw_rect = resolve_target_rect(self._host, step.target_resolver())
        padded: QRect | None = None
        if raw_rect is not None:
            padded = raw_rect.adjusted(
                -_SPOTLIGHT_PAD, -_SPOTLIGHT_PAD, _SPOTLIGHT_PAD, _SPOTLIGHT_PAD
            ).intersected(self.rect().adjusted(6, 6, -6, -6))

        new_spot = QRectF(padded) if padded is not None else None
        self._target_spotlight = new_spot
        if animate and self._spotlight_rect is not None and new_spot is not None:
            self._spot_anim.stop()
            self._spot_anim.setStartValue(self._spotlight_rect)
            self._spot_anim.setEndValue(new_spot)
            self._spot_anim.start()
        else:
            self._spot_anim.stop()
            self._spotlight_rect = new_spot

        compact = self.height() < _COMPACT_HOST_HEIGHT
        margin = _COMPACT_HOST_MARGIN if compact else _HOST_MARGIN
        gap = _COMPACT_BEAK_GAP if compact else _BEAK_GAP
        mascot_size = _MASCOT_COMPACT_SIZE if compact else _MASCOT_SIZE
        self.mascot.set_badge_size(mascot_size)
        self.bubble.set_compact(compact)

        show_mascot = self.mascot.has_art and self.width() >= 480
        avail_w = self.width() - 2 * margin
        if show_mascot:
            avail_w -= mascot_size + _MASCOT_GAP
        if compact and step.preferred_placement in ("top", "bottom", "auto") and self.width() >= 700:
            max_cap = _BUBBLE_COMPACT_WIDE_WIDTH
        elif compact:
            max_cap = _BUBBLE_COMPACT_SIDE_WIDTH
        else:
            max_cap = _BUBBLE_MAX_WIDTH
        max_w = min(max_cap, max(_BUBBLE_MIN_WIDTH, avail_w))
        self.bubble.set_tail("left" if show_mascot else "top", 0)
        self.bubble.setMinimumHeight(0)
        self.bubble.setMaximumHeight(16777215)
        self.bubble.setFixedWidth(max_w)
        self.bubble.body_label.setMinimumHeight(0)
        self.bubble.body_label.updateGeometry()
        self.bubble.layout().invalidate()
        self.bubble.layout().activate()
        bubble_h = (
            self.bubble.heightForWidth(max_w)
            if self.bubble.hasHeightForWidth()
            else self.bubble.sizeHint().height()
        )
        if bubble_h <= 0:
            bubble_h = self.bubble.sizeHint().height()
        bubble_size = QSize(max_w, bubble_h)
        self.bubble.resize(bubble_size)

        if show_mascot:
            mascot_pos, bubble_pos, tail_side, tail_offset = choose_mascot_bubble_placement(
                self.rect(), padded, bubble_size, mascot_size,
                preferred=step.preferred_placement, margin=margin, gap=gap,
            )
            self.mascot.move(mascot_pos)
            self.mascot.show()
            self.mascot.raise_()
            self.bubble.set_tail(tail_side, tail_offset)
            self.bubble.move(bubble_pos)
        else:
            self.mascot.hide()
            pos, tail_side, tail_offset = choose_bubble_placement(
                self.rect(), padded, bubble_size,
                preferred=step.preferred_placement, margin=margin, gap=gap,
            )
            self.bubble.set_tail(tail_side, tail_offset)
            self.bubble.move(pos)

        self.bubble.show()
        self.bubble.raise_()
        QTimer.singleShot(0, self, self._keep_on_top)
        self.update()

    def _keep_on_top(self) -> None:
        if _qt_is_valid(self) and self.isVisible():
            self.raise_()

    def _on_spot_anim_value(self, value) -> None:
        if isinstance(value, QRectF):
            self._spotlight_rect = value
            self.update()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        scrim_color = QColor(10, 14, 22, 152) if _is_dark() else QColor(15, 23, 42, 108)
        scrim_path = QPainterPath()
        scrim_path.setFillRule(Qt.FillRule.OddEvenFill)
        scrim_path.addRect(QRectF(self.rect()))

        spot = self._spotlight_rect
        if spot is not None and not spot.isEmpty():
            scrim_path.addRoundedRect(spot, _SPOTLIGHT_RADIUS, _SPOTLIGHT_RADIUS)

        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(scrim_color)
        painter.drawPath(scrim_path)

        if spot is not None and not spot.isEmpty():
            accent = themeColor()
            halo = QColor(accent)
            halo.setAlpha(56)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(halo, 4.5))
            painter.drawRoundedRect(spot, _SPOTLIGHT_RADIUS, _SPOTLIGHT_RADIUS)

            ring = QColor(accent)
            ring.setAlpha(235)
            painter.setPen(QPen(ring, 2.0))
            painter.drawRoundedRect(spot, _SPOTLIGHT_RADIUS, _SPOTLIGHT_RADIUS)

    def mousePressEvent(self, event) -> None:
        event.accept()

    def wheelEvent(self, event) -> None:
        event.accept()
