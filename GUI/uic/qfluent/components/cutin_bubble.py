"""Interactive parametric manga-bubble dialogue with >=5s ProgressRing and compact-mode guard."""

from __future__ import annotations

import math
import time
from typing import TYPE_CHECKING, Callable

from loguru import logger
from PySide6.QtCore import (
    QAbstractAnimation,
    QEasingCurve,
    QEvent,
    QObject,
    QPoint,
    QPointF,
    QPropertyAnimation,
    QRect,
    QRectF,
    QThread,
    QTimer,
    Qt,
    QUrl,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QCursor,
    QDesktopServices,
    QFont,
    QFontMetrics,
    QImage,
    QPainter,
    QPainterPath,
    QPen,
    QTextLayout,
    QTextOption,
)
from PySide6.QtWidgets import QHBoxLayout, QSizePolicy, QVBoxLayout, QWidget
from qfluentwidgets import (
    BodyLabel,
    FluentIcon as FIF,
    ImageLabel,
    PrimaryPushButton,
    ProgressRing,
)
from shiboken6 import isValid

if TYPE_CHECKING:
    from utils.cutin_corpus.store import CutinCorpusStore, DialogueLine
    from utils.cutin_corpus.sync import CorpusSyncManager

PURE_DIALOGUE_DURATION_MS = 3500
INTERACTIVE_MIN_DURATION_MS = 5000
INTERACTIVE_DEFAULT_DURATION_MS = 6000
LEAVE_MIN_REMAINING_MS = 2200
TICK_INTERVAL_MS = 50
PROGRESS_RING_MAX = 1000
PROGRESS_RING_SIZE = 18
PROGRESS_RING_STROKE = 3

# Parametric double-stroke manga bubble geometry & palette (derived from :/speak.svg)
BUBBLE_CORNER_RADIUS = 12.0
BUBBLE_TAIL_WIDTH = 14.0
BUBBLE_TAIL_HEIGHT = 10.0
BUBBLE_TAIL_MAX_TILT_PX = 10.0
BUBBLE_STROKE_PAD = 4
BUBBLE_TAIL_EDGE_INSET = 18.0
BUBBLE_OUTER_STROKE_WIDTH = 5.0
BUBBLE_INNER_STROKE_WIDTH = 2.2
BUBBLE_OUTER_STROKE_COLOR = "#FFFFFF"
BUBBLE_FILL_COLOR = "#FFFDF9"
BUBBLE_INK_COLOR = "#18181B"
BUBBLE_RIGHT_MARGIN = 14
BUBBLE_SPEAK_GAP = 8
BUBBLE_MIN_CORRIDOR_WIDTH = 156
BUBBLE_MAX_OUTER_WIDTH = 236
BUBBLE_MAX_TEXT_WIDTH = 206
BUBBLE_MIN_BODY_WIDTH = 72
BUBBLE_MORPH_DURATION_MS = 130
MASCOT_ALPHA_THRESHOLD = 16
DEFAULT_STATIC_HEAD_ANCHOR = (0.27, 0.28)

_EMOTION_EXPRESSION_MAP: dict[str, str] = {
    "happy": "happy_headpat",
    "shy": "shy_blush",
    "playful": "playful_tease",
    "focus": "working_focus",
    "working": "working_focus",
    "calm": "idle_calm",
    "idle": "idle_calm",
    "sleepy": "drowsy_wake",
    "drowsy": "drowsy_wake",
    "teary": "error_teary",
    "gloom": "error_gloom",
    "annoyed": "annoyed_poke",
    "r18": "site_pick_r18",
    "smug": "site_pick_r18",
    "curious": "site_pick_normal",
}


def is_sleep_widget_active(gui: object | None) -> bool:
    """Compact/thumbnail mode Three-Zero Guard.

    Returns False only when ``sleepWidget`` is missing, hidden, not visible
    (once mainWindow is shown), or collapsed (``width() <= 0``). Static mode
    (``stageEnabled=False``) keeps click-dialogue and corpus sync active.
    """
    if gui is None:
        return False
    sleep_widget = getattr(gui, "sleepWidget", None)
    if sleep_widget is None or not isinstance(sleep_widget, QWidget):
        return False
    if sleep_widget.isHidden():
        return False
    main_shown = bool(gui.isVisible()) if hasattr(gui, "isVisible") else True
    if main_shown and not sleep_widget.isVisible():
        return False
    if sleep_widget.width() <= 0:
        return False
    return True


class MascotBubbleSurfaceMixin:
    """Shared contract for interactive mascot surfaces (L2D stage & static sleepLabel)."""

    MASCOT_ALPHA_THRESHOLD = MASCOT_ALPHA_THRESHOLD
    mascot_head_anchor_ratio: tuple[float, float] = DEFAULT_STATIC_HEAD_ANCHOR

    @staticmethod
    def _extract_widget_qimage(widget: QWidget) -> QImage | None:
        raw_img = getattr(widget, "image", None)
        if isinstance(raw_img, QImage) and not raw_img.isNull():
            return raw_img
        pixmap_fn = getattr(widget, "pixmap", None)
        if callable(pixmap_fn):
            pm = pixmap_fn()
            if pm is not None and not pm.isNull():
                return pm.toImage()
        return None

    @classmethod
    def is_pixmap_opaque_at(
        cls,
        widget: QWidget,
        local_pos: QPoint | QPointF,
        *,
        alpha_threshold: int = MASCOT_ALPHA_THRESHOLD,
    ) -> bool:
        """Return True iff *local_pos* lands on a non-transparent pixel (alpha > threshold)."""
        if widget is None or widget.width() <= 0 or widget.height() <= 0:
            return False
        lx = float(local_pos.x())
        ly = float(local_pos.y())
        if lx < 0.0 or ly < 0.0 or lx >= float(widget.width()) or ly >= float(widget.height()):
            return False
        img = cls._extract_widget_qimage(widget)
        if img is None or img.isNull() or img.width() <= 0 or img.height() <= 0:
            return False
        if not img.hasAlphaChannel():
            return True
        ix = min(img.width() - 1, max(0, int((lx + 0.5) * img.width() / float(widget.width()))))
        iy = min(img.height() - 1, max(0, int((ly + 0.5) * img.height() / float(widget.height()))))
        return img.pixelColor(ix, iy).alpha() > int(alpha_threshold)

    @staticmethod
    def map_normalized_anchor_in(
        widget: QWidget | None,
        ancestor: QWidget | None,
        norm_xy: tuple[float, float] = DEFAULT_STATIC_HEAD_ANCHOR,
    ) -> QPoint | None:
        if widget is None or ancestor is None or widget.width() <= 0 or widget.height() <= 0:
            return None
        nx, ny = norm_xy
        local_pt = QPoint(int(round(widget.width() * float(nx))), int(round(widget.height() * float(ny))))
        return widget.mapTo(ancestor, local_pt)

    def hit_test_mascot_opaque(self, local_pos: QPoint | QPointF) -> bool:
        return self.is_pixmap_opaque_at(self, local_pos, alpha_threshold=self.MASCOT_ALPHA_THRESHOLD)

    def get_head_anchor_in(self, ancestor: QWidget) -> QPoint | None:
        return self.map_normalized_anchor_in(self, ancestor, self.mascot_head_anchor_ratio)

    def update_mascot_hover_cursor(self, local_pos: QPoint | QPointF) -> bool:
        hit = self.hit_test_mascot_opaque(local_pos)
        if hit:
            self.setCursor(Qt.CursorShape.PointingHandCursor)
        else:
            self.unsetCursor()
        return hit


class StaticMascotLabel(MascotBubbleSurfaceMixin, ImageLabel):
    """Static ``sleepLabel`` surface with pixel-accurate alpha hit-testing and head anchor."""

    mascot_clicked = Signal(str)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setMouseTracking(True)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802 (Qt override)
        if hasattr(event, "position"):
            self.update_mascot_hover_cursor(event.position())
        super().mouseMoveEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802 (Qt override)
        self.unsetCursor()
        super().leaveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 (Qt override)
        if (
            hasattr(event, "button")
            and event.button() == Qt.MouseButton.LeftButton
            and hasattr(event, "position")
            and self.hit_test_mascot_opaque(event.position())
        ):
            self.mascot_clicked.emit("static")
        super().mouseReleaseEvent(event)


class MascotBubbleHostMixin:
    """Host mixin (for MitmMainWindow / SpiderGUI) coordinating L2D & static mascot bubble surfaces."""

    _bound_l2d_stage_for_bubble: object | None = None

    def active_mascot_surface(self) -> QWidget | None:
        l2d_stage = getattr(self, "l2d_stage", None)
        if isinstance(l2d_stage, QWidget):
            settings = getattr(l2d_stage, "settings", None)
            if settings is None:
                from GUI.core.stage_settings import stage_settings

                settings = stage_settings
            if (
                bool(getattr(settings, "stage_enabled", True))
                and bool(getattr(l2d_stage, "is_live", False))
                and not l2d_stage.isHidden()
            ):
                return l2d_stage
        sleep_label = getattr(self, "sleepLabel", None)
        if isinstance(sleep_label, QWidget) and not sleep_label.isHidden():
            return sleep_label
        sleep_widget = getattr(self, "sleepWidget", None)
        if isinstance(sleep_widget, QWidget):
            return sleep_widget
        return None

    def get_mascot_head_anchor(self, *, anchor_widget: QWidget | None = None) -> QPoint | None:
        surface = self.active_mascot_surface()
        if isinstance(surface, QWidget):
            getter = getattr(surface, "get_head_anchor_in", None)
            if callable(getter):
                pt = getter(self)
                if isinstance(pt, QPoint):
                    return pt
            if surface is getattr(self, "sleepLabel", None):
                pt = MascotBubbleSurfaceMixin.map_normalized_anchor_in(
                    surface, self, DEFAULT_STATIC_HEAD_ANCHOR
                )
                if isinstance(pt, QPoint):
                    return pt
        if isinstance(anchor_widget, QWidget):
            return MascotBubbleSurfaceMixin.map_normalized_anchor_in(
                anchor_widget, self, DEFAULT_STATIC_HEAD_ANCHOR
            )
        return None

    def bind_mascot_bubble_controller(
        self,
        ctrl: "CutinDialogueController | None" = None,
    ) -> "CutinDialogueController | None":
        target_ctrl = ctrl or getattr(self, "cutin_dialogue_ctrl", None)
        if target_ctrl is None:
            return None
        l2d_stage = getattr(self, "l2d_stage", None)
        if l2d_stage is not None and l2d_stage is not self._bound_l2d_stage_for_bubble:
            sig = getattr(l2d_stage, "mascot_clicked", None)
            if sig is not None and hasattr(sig, "connect"):
                sig.connect(target_ctrl.on_mascot_clicked)
                self._bound_l2d_stage_for_bubble = l2d_stage
        target_ctrl.attach()
        return target_ctrl

    def sync_mascot_bubble_surface(self) -> None:
        ctrl = getattr(self, "cutin_dialogue_ctrl", None)
        if ctrl is None:
            return
        ctrl.attach()
        if not is_sleep_widget_active(self):
            ctrl.close_bubble()
            return
        if ctrl.bubble is not None and ctrl.bubble.isVisible():
            anchor = self.active_mascot_surface() or getattr(self, "sleepWidget", None)
            ctrl.bubble.reposition(anchor, animate=False)
            ctrl.bubble.raise_()

    def on_mascot_surface_clicked(self, zone: str = "click_any") -> DialogueLine | None:
        ctrl = getattr(self, "cutin_dialogue_ctrl", None)
        if ctrl is None:
            return None
        return ctrl.on_mascot_clicked(zone)


_ACTION_ICON_MAP = {
    "ags_inject": FIF.SEARCH,
    "open_shortcuts": FIF.COMMAND_PROMPT,
    "replay_tour": FIF.PLAY,
    "open_tool_workspace": FIF.APPLICATION,
    "open_conf_dialog": FIF.SETTING,
    "open_url": FIF.LINK,
}


def _resolve_safe_open_url(line: DialogueLine | None) -> str | None:
    if line is None:
        return None
    from utils.cutin_corpus.schema import is_safe_open_url

    candidate = getattr(line, "action_url", None)
    if not candidate and hasattr(line, "parsed_ext"):
        ext = line.parsed_ext()
        if isinstance(ext, dict):
            candidate = ext.get("url")
    if is_safe_open_url(candidate):
        return str(candidate).strip()
    return None


def _clamp_rendered_text_lines(text: str, font: QFont, max_width: int, max_lines: int) -> str:
    """Wrap *text* using QTextLayout at *max_width* and elide if lines exceed *max_lines*."""
    raw = str(text or "").strip()
    if not raw or max_lines <= 0:
        return ""
    paragraphs = [ln.strip() for ln in raw.splitlines() if ln.strip()]
    if not paragraphs:
        return ""
    width = max(44, int(max_width))
    fm = QFontMetrics(font)
    rendered_lines: list[str] = []
    truncated = False

    for p_idx, para in enumerate(paragraphs):
        layout = QTextLayout(para, font)
        opt = layout.textOption()
        opt.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        layout.setTextOption(opt)
        layout.beginLayout()
        while True:
            line = layout.createLine()
            if not line.isValid():
                break
            line.setLineWidth(width)
            start = line.textStart()
            length = line.textLength()
            segment = para[start : start + length].rstrip()
            rendered_lines.append(segment)
            if len(rendered_lines) >= max_lines:
                has_more_in_para = (start + length) < len(para)
                has_more_paras = p_idx < len(paragraphs) - 1
                if has_more_in_para or has_more_paras:
                    truncated = True
                break
        layout.endLayout()
        if len(rendered_lines) >= max_lines:
            break

    if truncated and rendered_lines:
        last_idx = max_lines - 1
        candidate = rendered_lines[last_idx].rstrip("…")
        elided = fm.elidedText(f"{candidate}…", Qt.TextElideMode.ElideRight, width)
        if not elided or elided == "…":
            elided = fm.elidedText(rendered_lines[last_idx], Qt.TextElideMode.ElideRight, width)
        rendered_lines[last_idx] = elided

    return "\n".join(rendered_lines[:max_lines])


class CutinDialogueBubble(QWidget):
    """Parametric double-stroke manga speech bubble with dynamic inline AGS action & ProgressRing."""

    action_triggered = Signal(object)
    dismissed = Signal()

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("cutinDialogueBubble")
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setAutoFillBackground(False)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)

        self._current_line: DialogueLine | None = None
        self._raw_text: str = ""
        self._is_interactive = False
        self._duration_ms = PURE_DIALOGUE_DURATION_MS
        self._remaining_ms = 0
        self._is_paused = False
        self._is_hovered = False
        self._hover_missed_leave_ticks = 0
        self._last_tick_mono = 0.0
        self._anchor_tip_pos: QPoint | None = None
        self._target_geometry: QRect = QRect()
        self._morph_anim: QPropertyAnimation | None = None

        pad = BUBBLE_STROKE_PAD
        tail_h = int(BUBBLE_TAIL_HEIGHT)
        self._root_layout = QVBoxLayout(self)
        self._root_layout.setContentsMargins(pad + 11, pad + 8, pad + 11, pad + tail_h + 8)
        self._root_layout.setSpacing(6)

        self.text_label = BodyLabel("", self)
        self.text_label.setObjectName("cutinBubbleTextLabel")
        self.text_label.setWordWrap(True)
        self.text_label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self.text_label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.text_label.setStyleSheet(f"color: {BUBBLE_INK_COLOR}; background: transparent;")
        line_h = max(16, self.text_label.fontMetrics().lineSpacing())
        self.text_label.setMaximumHeight(line_h * 3 + 6)
        self._root_layout.addWidget(self.text_label)

        self._action_row = QWidget(self)
        self._action_row.setObjectName("cutinBubbleActionRow")
        self._action_row.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self._action_row.setAutoFillBackground(False)
        self._action_row.setStyleSheet("background: transparent;")
        action_layout = QHBoxLayout(self._action_row)
        action_layout.setContentsMargins(0, 0, 0, 0)
        action_layout.setSpacing(8)

        self.action_btn = PrimaryPushButton(FIF.SEARCH, "", self._action_row)
        self.action_btn.setObjectName("cutinBubbleActionBtn")
        self.action_btn.setFixedHeight(28)
        self.action_btn.setMinimumWidth(0)
        self.action_btn.clicked.connect(self._on_action_clicked)

        self.progress_ring = ProgressRing(self._action_row, useAni=False)
        self.progress_ring.setObjectName("cutinBubbleProgressRing")
        self.progress_ring.setFixedSize(PROGRESS_RING_SIZE, PROGRESS_RING_SIZE)
        self.progress_ring.setStrokeWidth(PROGRESS_RING_STROKE)
        self.progress_ring.setTextVisible(False)
        self.progress_ring.setRange(0, PROGRESS_RING_MAX)
        self.progress_ring.setValue(PROGRESS_RING_MAX)

        action_layout.addWidget(self.action_btn, 1)
        action_layout.addWidget(self.progress_ring, 0, Qt.AlignmentFlag.AlignVCenter)
        self._root_layout.addWidget(self._action_row)
        self._action_row.hide()
        self.action_btn.hide()
        self.progress_ring.hide()

        self._countdown_timer = QTimer(self)
        self._countdown_timer.setInterval(TICK_INTERVAL_MS)
        self._countdown_timer.timeout.connect(self._on_tick)

        self.hide()

    @property
    def current_line(self) -> DialogueLine | None:
        return self._current_line

    @property
    def is_interactive(self) -> bool:
        return self._is_interactive

    @property
    def duration_ms(self) -> int:
        return self._duration_ms

    @property
    def remaining_ms(self) -> int:
        return self._remaining_ms

    @property
    def is_paused(self) -> bool:
        return self._is_paused

    @property
    def _body_rect(self) -> QRectF:
        """Bubble rounded body rect in local widget coordinates (excluding stroke pad and bottom tail)."""
        pad = float(BUBBLE_STROKE_PAD)
        w = max(1.0, float(self.width()) - pad * 2.0)
        h = max(1.0, float(self.height()) - pad * 2.0 - BUBBLE_TAIL_HEIGHT)
        return QRectF(pad, pad, w, h)

    @property
    def body_rect(self) -> QRect:
        """Integer rounded body rect in local widget coordinates."""
        return self._body_rect.toAlignedRect()

    @property
    def anchor_tip_pos(self) -> QPoint | None:
        return QPoint(self._anchor_tip_pos) if self._anchor_tip_pos is not None else None

    @property
    def target_geometry(self) -> QRect:
        return QRect(self._target_geometry) if not self._target_geometry.isNull() else QRect(self.geometry())

    @property
    def is_morphing(self) -> bool:
        return (
            self._morph_anim is not None
            and self._morph_anim.state() == QAbstractAnimation.State.Running
        )

    def _compute_tail_geometry(self, body: QRectF) -> tuple[float, float, float]:
        """Return ``(base_cx, tip_local_x, tip_local_y)`` in local widget coordinates."""
        pad = float(BUBBLE_STROKE_PAD)
        tip_local_y = body.bottom() + BUBBLE_TAIL_HEIGHT
        radius = min(BUBBLE_CORNER_RADIUS, body.width() * 0.45, body.height() * 0.45)
        half_w = min(BUBBLE_TAIL_WIDTH * 0.5, max(3.0, body.width() * 0.25))

        if self._anchor_tip_pos is not None:
            target_tip_x = float(self._anchor_tip_pos.x() - self.x())
        else:
            target_tip_x = body.left() + min(28.0, body.width() * 0.35)

        min_base_cx = body.left() + radius + half_w + 1.0
        max_base_cx = body.right() - radius - half_w - 1.0
        if min_base_cx > max_base_cx:
            base_cx = body.center().x()
        else:
            base_cx = max(min_base_cx, min(max_base_cx, target_tip_x))

        delta_x = target_tip_x - base_cx
        clamped_tilt = max(-BUBBLE_TAIL_MAX_TILT_PX, min(BUBBLE_TAIL_MAX_TILT_PX, delta_x))
        min_tip_x = pad + 2.0
        max_tip_x = max(min_tip_x, float(self.width()) - pad - 2.0)
        tip_local_x = max(min_tip_x, min(max_tip_x, base_cx + clamped_tilt))
        return base_cx, tip_local_x, tip_local_y

    @property
    def tail_tip_local(self) -> QPointF:
        _, tip_x, tip_y = self._compute_tail_geometry(self._body_rect)
        return QPointF(tip_x, tip_y)

    @property
    def tail_tip_in_parent(self) -> QPointF:
        tip = self.tail_tip_local
        return QPointF(float(self.x()) + tip.x(), float(self.y()) + tip.y())

    def _build_contour_path(self) -> QPainterPath:
        """Build unified single closed contour: rounded body + head-pointing tail triangle."""
        body = self._body_rect
        radius = min(BUBBLE_CORNER_RADIUS, body.width() * 0.45, body.height() * 0.45)

        body_path = QPainterPath()
        body_path.addRoundedRect(body, radius, radius)

        base_cx, tip_x, tip_y = self._compute_tail_geometry(body)
        half_w = min(BUBBLE_TAIL_WIDTH * 0.5, max(3.0, body.width() * 0.25))
        base_y = body.bottom() - 2.0

        tail_path = QPainterPath()
        tail_path.moveTo(base_cx - half_w, base_y)
        tail_path.lineTo(tip_x, tip_y)
        tail_path.lineTo(base_cx + half_w, base_y)
        tail_path.closeSubpath()

        return body_path.united(tail_path).simplified()

    def paintEvent(self, event) -> None:  # noqa: N802 (Qt override)
        if self.width() <= 2 or self.height() <= 2:
            return
        contour = self._build_contour_path()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        # 1. Outer white halo stroke (inherits :/speak.svg double-stroke comic aesthetic)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(
            QPen(
                QColor(BUBBLE_OUTER_STROKE_COLOR),
                BUBBLE_OUTER_STROKE_WIDTH,
                Qt.PenStyle.SolidLine,
                Qt.PenCapStyle.RoundCap,
                Qt.PenJoinStyle.RoundJoin,
            )
        )
        painter.drawPath(contour)

        # 2. Warm comic paper fill (#FFFDF9)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(BUBBLE_FILL_COLOR))
        painter.drawPath(contour)

        # 3. Crisp inner dark ink outline (#18181B)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(
            QPen(
                QColor(BUBBLE_INK_COLOR),
                BUBBLE_INNER_STROKE_WIDTH,
                Qt.PenStyle.SolidLine,
                Qt.PenCapStyle.RoundCap,
                Qt.PenJoinStyle.RoundJoin,
            )
        )
        painter.drawPath(contour)
        painter.end()

    def resizeEvent(self, event) -> None:  # noqa: N802 (Qt override)
        super().resizeEvent(event)
        self.update()

    def _stop_morph_animation(self) -> None:
        if self._morph_anim is not None:
            if self._morph_anim.state() == QAbstractAnimation.State.Running:
                self._morph_anim.stop()
            self._morph_anim.deleteLater()
            self._morph_anim = None

    def finish_morph(self) -> None:
        """Immediately complete any running morph animation to its target geometry."""
        self._stop_morph_animation()
        if not self._target_geometry.isNull():
            self.setGeometry(self._target_geometry)
            self._root_layout.activate()
            self.update()

    def _apply_clamped_text(self, text_width: int) -> str:
        max_text_lines = 2 if self._is_interactive else 3
        lbl_margins = self.text_label.contentsMargins()
        usable_w = int(text_width) - (lbl_margins.left() + lbl_margins.right()) - 2
        effective_text_w = max(44, min(BUBBLE_MAX_TEXT_WIDTH, usable_w))
        clamped = _clamp_rendered_text_lines(
            self._raw_text,
            self.text_label.font(),
            effective_text_w,
            max_text_lines,
        )
        if self.text_label.text() != clamped:
            self.text_label.setText(clamped)
        line_h = max(16, self.text_label.fontMetrics().lineSpacing())
        self.text_label.setMaximumHeight(line_h * max_text_lines + 6)
        return clamped

    def _compute_target_size(self, max_bubble_w: int) -> tuple[int, int]:
        margins = self._root_layout.contentsMargins()
        horiz_chrome = margins.left() + margins.right()
        vert_chrome = margins.top() + margins.bottom()
        min_bubble_w = BUBBLE_MIN_BODY_WIDTH + BUBBLE_STROKE_PAD * 2
        effective_max_w = max(min_bubble_w, min(BUBBLE_MAX_OUTER_WIDTH, int(max_bubble_w)))
        max_text_w = max(44, effective_max_w - horiz_chrome)

        text = self._apply_clamped_text(max_text_w)
        fm = self.text_label.fontMetrics()
        raw_lines = text.splitlines() or [""]
        natural_text_w = max((fm.horizontalAdvance(ln) for ln in raw_lines), default=24) + 6
        target_text_w = min(max_text_w, max(44, natural_text_w))

        if self._is_interactive:
            btn_hint_w = max(84, self.action_btn.sizeHint().width())
            action_row_w = btn_hint_w + 8 + PROGRESS_RING_SIZE
            content_w = min(max_text_w, max(target_text_w, action_row_w))
        else:
            content_w = target_text_w

        bubble_w = max(min_bubble_w, min(effective_max_w, int(math.ceil(content_w + horiz_chrome))))
        inner_w = max(44, bubble_w - horiz_chrome)
        if inner_w < max_text_w:
            text = self._apply_clamped_text(inner_w)

        wrapped_rect = fm.boundingRect(
            QRect(0, 0, inner_w, 10000),
            int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop | Qt.TextFlag.TextWordWrap),
            text or " ",
        )
        max_text_lines = 2 if self._is_interactive else 3
        max_lines_h = max(16, fm.lineSpacing()) * max_text_lines + 6
        hfw = self.text_label.heightForWidth(inner_w) if self.text_label.hasHeightForWidth() else 0
        text_h = min(max_lines_h, max(fm.height() + 2, wrapped_rect.height() + 4, hfw))

        if self._is_interactive:
            action_h = max(28, self.action_btn.height(), self.action_btn.sizeHint().height(), PROGRESS_RING_SIZE)
            content_h = text_h + self._root_layout.spacing() + action_h
        else:
            content_h = text_h

        bubble_h = max(52, int(math.ceil(content_h + vert_chrome)))
        return bubble_w, bubble_h

    def _resolve_horizontal_corridor(
        self,
        parent: QWidget,
        anchor_widget: QWidget | None,
    ) -> tuple[int, int, int, bool]:
        """Return ``(corridor_left, corridor_right, corridor_w, has_speak_boundary)``."""
        parent_rect = parent.rect()
        corridor_right = max(BUBBLE_MIN_BODY_WIDTH + 16, parent_rect.width() - BUBBLE_RIGHT_MARGIN)

        speak_widget: QWidget | None = None
        for attr in ("bubbleLabel", "tbWidgetStackHost", "tbWidget"):
            cand = getattr(parent, attr, None)
            if isinstance(cand, QWidget) and not cand.isHidden() and cand.width() > 0:
                speak_widget = cand
                break

        if speak_widget is not None:
            speak_right = speak_widget.mapTo(parent, QPoint(speak_widget.width(), 0)).x()
            corridor_left = speak_right + BUBBLE_SPEAK_GAP
            has_speak_boundary = True
        elif anchor_widget is not None and anchor_widget.width() > 0:
            corridor_left = max(8, anchor_widget.mapTo(parent, QPoint(0, 0)).x())
            has_speak_boundary = False
        else:
            corridor_left = max(8, corridor_right - BUBBLE_MAX_OUTER_WIDTH)
            has_speak_boundary = False

        corridor_w = max(BUBBLE_MIN_CORRIDOR_WIDTH, corridor_right - corridor_left)
        return corridor_left, corridor_right, corridor_w, has_speak_boundary

    def _resolve_tip_anchor(self, anchor_widget: QWidget | None) -> QPoint:
        parent = self.parentWidget()
        margin = 8
        if parent is None:
            return QPoint(60, 120)

        parent_rect = parent.rect()
        tip: QPoint | None = None

        host_anchor_fn = getattr(parent, "get_mascot_head_anchor", None)
        if callable(host_anchor_fn):
            candidate = host_anchor_fn(anchor_widget=anchor_widget)
            if isinstance(candidate, QPoint):
                tip = candidate

        if tip is None:
            l2d_stage = getattr(parent, "l2d_stage", None)
            if (
                l2d_stage is not None
                and bool(getattr(l2d_stage, "is_live", False))
                and not l2d_stage.isHidden()
                and callable(getattr(l2d_stage, "get_head_anchor_in", None))
            ):
                candidate = l2d_stage.get_head_anchor_in(parent)
                if isinstance(candidate, QPoint):
                    tip = candidate

        if tip is None:
            sleep_label = getattr(parent, "sleepLabel", None)
            if isinstance(sleep_label, QWidget) and not sleep_label.isHidden() and sleep_label.width() > 0:
                getter = getattr(sleep_label, "get_head_anchor_in", None)
                if callable(getter):
                    candidate = getter(parent)
                    if isinstance(candidate, QPoint):
                        tip = candidate
                if tip is None:
                    tip = MascotBubbleSurfaceMixin.map_normalized_anchor_in(
                        sleep_label, parent, DEFAULT_STATIC_HEAD_ANCHOR
                    )

        if tip is None and anchor_widget is not None and anchor_widget.width() > 0 and anchor_widget.height() > 0:
            tip = MascotBubbleSurfaceMixin.map_normalized_anchor_in(
                anchor_widget, parent, DEFAULT_STATIC_HEAD_ANCHOR
            )

        if tip is None:
            tip = QPoint(parent_rect.right() - BUBBLE_RIGHT_MARGIN - 60, parent_rect.top() + margin + 140)

        min_tip_x = margin + 12
        max_tip_x = max(min_tip_x, parent_rect.width() - BUBBLE_RIGHT_MARGIN - 12)
        min_tip_y = margin + 24
        max_tip_y = max(min_tip_y, parent_rect.height() - margin)
        return QPoint(
            max(min_tip_x, min(max_tip_x, tip.x())),
            max(min_tip_y, min(max_tip_y, tip.y())),
        )

    def _compute_target_geometry(self, anchor_widget: QWidget | None) -> QRect:
        parent = self.parentWidget()
        margin = 8
        if parent is None:
            bw, bh = self._compute_target_size(BUBBLE_MAX_OUTER_WIDTH)
            self._anchor_tip_pos = QPoint(int(round(bw * 0.38)), bh - BUBBLE_STROKE_PAD)
            return QRect(self.x(), self.y(), bw, bh)

        parent_rect = parent.rect()
        corridor_left, corridor_right, corridor_w, has_speak_boundary = self._resolve_horizontal_corridor(
            parent, anchor_widget
        )
        max_w = min(BUBBLE_MAX_OUTER_WIDTH, corridor_w)
        bw, bh = self._compute_target_size(max_w)
        tip = self._resolve_tip_anchor(anchor_widget)
        self._anchor_tip_pos = tip

        # Anchor vertically at tail tip so bubble grows upward; horizontally stay strictly inside corridor
        max_x = max(margin, corridor_right - bw)
        if has_speak_boundary:
            min_x = min(corridor_left, max_x)
        else:
            min_x = max(margin, min(corridor_left, max_x))

        x = tip.x() - int(round(bw * 0.38))
        x = max(min_x, min(x, max_x))

        y = tip.y() - (bh - BUBBLE_STROKE_PAD)
        y = max(margin, min(y, max(margin, parent_rect.height() - bh - margin)))
        return QRect(x, y, bw, bh)

    def show_dialogue(
        self,
        line: DialogueLine,
        *,
        anchor_widget: QWidget | None = None,
        duration_ms: int | None = None,
    ) -> None:
        was_visible = self.isVisible()
        self._countdown_timer.stop()
        self._current_line = line
        self._is_hovered = False
        self._is_paused = False
        self._hover_missed_leave_ticks = 0

        safe_open_url = _resolve_safe_open_url(line) if line.action_kind == "open_url" else None
        interactive = (
            (line.action_kind == "ags_inject" and bool(line.btn_label) and bool(line.keywords))
            or (
                line.action_kind in ("open_shortcuts", "replay_tour", "open_tool_workspace", "open_conf_dialog")
                and bool(line.btn_label)
            )
            or (line.action_kind == "open_url" and bool(line.btn_label) and bool(safe_open_url))
        )
        self._is_interactive = interactive
        self._raw_text = str(line.text or "")
        self._apply_clamped_text(BUBBLE_MAX_TEXT_WIDTH)

        if interactive:
            target_duration = (
                INTERACTIVE_DEFAULT_DURATION_MS
                if duration_ms is None
                else max(INTERACTIVE_MIN_DURATION_MS, int(duration_ms))
            )
            self._duration_ms = max(INTERACTIVE_MIN_DURATION_MS, target_duration)
            self._remaining_ms = self._duration_ms
            self.action_btn.setIcon(_ACTION_ICON_MAP.get(line.action_kind or "", FIF.SEARCH))
            self.action_btn.setText(str(line.btn_label))
            self.progress_ring.setRange(0, PROGRESS_RING_MAX)
            self.progress_ring.setValue(PROGRESS_RING_MAX)
            self._action_row.show()
            self.action_btn.show()
            self.progress_ring.show()
        else:
            self._duration_ms = (
                PURE_DIALOGUE_DURATION_MS
                if duration_ms is None
                else max(500, int(duration_ms))
            )
            self._remaining_ms = self._duration_ms
            self.action_btn.hide()
            self.progress_ring.hide()
            self._action_row.hide()

        self._root_layout.activate()
        self.reposition(anchor_widget, animate=was_visible)
        if not was_visible:
            self.show()
        self.raise_()
        self.update()
        self._last_tick_mono = time.monotonic()
        self._countdown_timer.start(TICK_INTERVAL_MS)

    def _on_morph_finished(self) -> None:
        self._root_layout.activate()
        self.update()

    def reposition(self, anchor_widget: QWidget | None, *, animate: bool = False) -> None:
        target_rect = self._compute_target_geometry(anchor_widget)
        self._target_geometry = QRect(target_rect)
        self._stop_morph_animation()

        if animate and self.isVisible() and self.geometry() != target_rect:
            anim = QPropertyAnimation(self, b"geometry", self)
            anim.setDuration(BUBBLE_MORPH_DURATION_MS)
            anim.setStartValue(QRect(self.geometry()))
            anim.setEndValue(QRect(target_rect))
            anim.setEasingCurve(QEasingCurve.Type.OutCubic)
            anim.valueChanged.connect(lambda _val: self.update())
            anim.finished.connect(self._on_morph_finished)
            self._morph_anim = anim
            anim.start()
            return

        self.setGeometry(target_rect)
        self._root_layout.activate()
        self.update()

    def _sync_progress_ring(self) -> None:
        if not self._is_interactive or self._duration_ms <= 0:
            return
        ratio = max(0.0, min(1.0, self._remaining_ms / float(self._duration_ms)))
        self.progress_ring.setValue(int(round(ratio * PROGRESS_RING_MAX)))

    def _resume_after_leave(self) -> None:
        self._is_hovered = False
        self._hover_missed_leave_ticks = 0
        if self.isVisible() and self._current_line is not None:
            if self._is_interactive:
                self._remaining_ms = max(self._remaining_ms, LEAVE_MIN_REMAINING_MS)
                self._sync_progress_ring()
            else:
                self._remaining_ms = max(self._remaining_ms, 800)
            self._is_paused = False
            self._last_tick_mono = time.monotonic()
            if not self._countdown_timer.isActive():
                self._countdown_timer.start(TICK_INTERVAL_MS)

    def _is_cursor_inside(self) -> bool:
        if not self.isVisible() or self.width() <= 0 or self.height() <= 0:
            return False
        local_pos = self.mapFromGlobal(QCursor.pos())
        return self.rect().contains(local_pos)

    def _on_tick(self) -> None:
        if not self.isVisible():
            self._countdown_timer.stop()
            self._is_paused = False
            self._is_hovered = False
            self._hover_missed_leave_ticks = 0
            return
        if self._is_paused:
            self._last_tick_mono = time.monotonic()
            if self._is_cursor_inside():
                self._hover_missed_leave_ticks = 0
                return
            self._hover_missed_leave_ticks += 1
            if self._hover_missed_leave_ticks < 3:
                return
            self._resume_after_leave()
            return
        now = time.monotonic()
        elapsed_ms = max(TICK_INTERVAL_MS, int(round((now - self._last_tick_mono) * 1000)))
        self._last_tick_mono = now
        self._remaining_ms = max(0, self._remaining_ms - elapsed_ms)
        self._sync_progress_ring()
        if self._remaining_ms <= 0:
            self.dismiss()

    def _on_action_clicked(self) -> None:
        line = self._current_line
        self._countdown_timer.stop()
        self._stop_morph_animation()
        self._is_paused = False
        self._is_hovered = False
        self._hover_missed_leave_ticks = 0
        self.hide()
        parent = self.parentWidget()
        if parent is not None:
            parent.update(self.geometry())
        if line is not None:
            self.action_triggered.emit(line)
        self.dismissed.emit()

    def dismiss(self) -> None:
        self._countdown_timer.stop()
        self._stop_morph_animation()
        self._is_paused = False
        self._is_hovered = False
        self._hover_missed_leave_ticks = 0
        was_visible = self.isVisible()
        self.hide()
        parent = self.parentWidget()
        if was_visible and parent is not None:
            parent.update(self.geometry())
        if was_visible:
            self.dismissed.emit()

    def enterEvent(self, event) -> None:  # noqa: N802 (Qt override)
        self._is_hovered = True
        self._is_paused = True
        self._hover_missed_leave_ticks = 0
        self._last_tick_mono = time.monotonic()
        if self.isVisible() and not self._countdown_timer.isActive():
            self._countdown_timer.start(TICK_INTERVAL_MS)
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802 (Qt override)
        self._resume_after_leave()
        super().leaveEvent(event)


_DETACHED_SYNC_WORKERS: set["_CorpusSyncWorker"] = set()


class _CorpusSyncWorker(QThread):
    """Cancellable background thread running CorpusSyncManager.sync()."""

    finished_outcome = Signal(object)

    def __init__(self, sync_mgr: CorpusSyncManager, *, force: bool = False, parent: QObject | None = None):
        super().__init__(parent)
        self._sync_mgr = sync_mgr
        self._force = bool(force)

    def run(self) -> None:
        import asyncio

        try:
            outcome = asyncio.run(self._sync_mgr.sync(force=self._force))
        except Exception as exc:
            logger.debug(f"[cutin_sync_worker] soft-fail: {exc}")
            outcome = None
        self.finished_outcome.emit(outcome)


class _SleepWidgetGuardFilter(QObject):
    """Watch sleepWidget Hide/Show/Resize for Three-Zero Guard and bubble anchoring."""

    def __init__(self, controller: "CutinDialogueController"):
        super().__init__(controller)
        self._ctrl = controller

    def eventFilter(self, obj, event):  # noqa: N802 (Qt override)
        etype = event.type()
        if etype == QEvent.Type.Hide:
            self._ctrl.on_sleep_widget_hidden()
        elif etype == QEvent.Type.Show:
            self._ctrl.on_sleep_widget_shown()
        elif etype == QEvent.Type.Resize:
            self._ctrl.on_sleep_widget_resized()
        return False


class _SleepLabelClickFilter(QObject):
    """Alpha-aware click & hover-cursor fallback for plain ImageLabel sleepLabel widgets."""

    def __init__(self, controller: "CutinDialogueController"):
        super().__init__(controller)
        self._ctrl = controller

    def eventFilter(self, obj, event):  # noqa: N802 (Qt override)
        etype = event.type()
        if isinstance(obj, QWidget):
            if etype == QEvent.Type.MouseMove and hasattr(event, "position"):
                if MascotBubbleSurfaceMixin.is_pixmap_opaque_at(obj, event.position()):
                    obj.setCursor(Qt.CursorShape.PointingHandCursor)
                else:
                    obj.unsetCursor()
            elif etype == QEvent.Type.Leave:
                obj.unsetCursor()
            elif (
                etype == QEvent.Type.MouseButtonRelease
                and hasattr(event, "button")
                and event.button() == Qt.MouseButton.LeftButton
            ):
                pos = event.position() if hasattr(event, "position") else event.pos()
                if MascotBubbleSurfaceMixin.is_pixmap_opaque_at(obj, pos):
                    self._ctrl.on_mascot_clicked("static")
        return False


class CutinDialogueController(QObject):
    """Coordinates mascot clicks, CutinDialogueBubble, Three-Zero Guard, and dual-tier sync."""

    def __init__(
        self,
        gui: QWidget,
        *,
        store: CutinCorpusStore | None = None,
        sync_mgr: CorpusSyncManager | None = None,
        on_action: Callable[[DialogueLine], None] | None = None,
    ):
        super().__init__(gui)
        self.gui = gui
        if store is None:
            from utils.cutin_corpus.store import CutinCorpusStore

            store = CutinCorpusStore()
        self.store = store
        self._sync_mgr = sync_mgr
        self._custom_on_action = on_action

        self.bubble: CutinDialogueBubble | None = None
        self._sleep_guard_filter: _SleepWidgetGuardFilter | None = None
        self._sleep_label_filter: _SleepLabelClickFilter | None = None
        self._watched_sleep_widget: QWidget | None = None
        self._watched_sleep_label: QWidget | None = None
        self._connected_sleep_label: QWidget | None = None
        self._sync_worker: _CorpusSyncWorker | None = None
        self._retiring_sync_workers: set[_CorpusSyncWorker] = set()
        self._attached = False

    @property
    def sync_mgr(self):
        if self._sync_mgr is None:
            from utils.cutin_corpus.sync import CorpusSyncManager

            self._sync_mgr = CorpusSyncManager(store=self.store)
        return self._sync_mgr

    @sync_mgr.setter
    def sync_mgr(self, value) -> None:
        self._sync_mgr = value

    def attach(self) -> None:
        """Install sleepWidget Hide/Show guard filter and bind sleepLabel surface."""
        if self._attached:
            self._bind_sleep_label_filter()
            return
        self._attached = True
        sleep_widget = getattr(self.gui, "sleepWidget", None)
        if isinstance(sleep_widget, QWidget):
            self._sleep_guard_filter = _SleepWidgetGuardFilter(self)
            sleep_widget.installEventFilter(self._sleep_guard_filter)
            self._watched_sleep_widget = sleep_widget
        self._bind_sleep_label_filter()

    def _unbind_sleep_label(self) -> None:
        if self._connected_sleep_label is not None:
            if isValid(self._connected_sleep_label):
                sig = getattr(self._connected_sleep_label, "mascot_clicked", None)
                if sig is not None and hasattr(sig, "disconnect"):
                    try:
                        sig.disconnect(self.on_mascot_clicked)
                    except (RuntimeError, TypeError) as exc:
                        logger.debug(f"[cutin_dialogue] sleep_label disconnect skipped: {exc}")
            self._connected_sleep_label = None
        if self._watched_sleep_label is not None and self._sleep_label_filter is not None:
            if isValid(self._watched_sleep_label) and isValid(self._sleep_label_filter):
                self._watched_sleep_label.removeEventFilter(self._sleep_label_filter)
            self._watched_sleep_label = None

    def _bind_sleep_label_filter(self) -> None:
        sleep_label = getattr(self.gui, "sleepLabel", None)
        if not isinstance(sleep_label, QWidget):
            return
        if sleep_label is self._connected_sleep_label or sleep_label is self._watched_sleep_label:
            return
        self._unbind_sleep_label()
        if isinstance(sleep_label, MascotBubbleSurfaceMixin) and hasattr(sleep_label, "mascot_clicked"):
            sleep_label.mascot_clicked.connect(self.on_mascot_clicked)
            self._connected_sleep_label = sleep_label
            return
        if self._sleep_label_filter is None:
            self._sleep_label_filter = _SleepLabelClickFilter(self)
        sleep_label.setMouseTracking(True)
        sleep_label.installEventFilter(self._sleep_label_filter)
        self._watched_sleep_label = sleep_label

    def _ensure_bubble(self) -> CutinDialogueBubble:
        if self.bubble is None:
            self.bubble = CutinDialogueBubble(self.gui)
            self.bubble.action_triggered.connect(self._handle_action_triggered)
        return self.bubble

    def _current_site_index(self) -> int | None:
        choose_box = getattr(self.gui, "chooseBox", None)
        if choose_box is None or not hasattr(choose_box, "currentIndex"):
            return None
        try:
            idx = int(choose_box.currentIndex())
            return idx if idx > 0 else None
        except (TypeError, ValueError):
            return None

    def _apply_emotion(self, emotion_preset: str | None) -> None:
        if not emotion_preset:
            return
        l2d_stage = getattr(self.gui, "l2d_stage", None)
        setter = getattr(l2d_stage, "set_expression", None)
        if not callable(setter):
            return
        key = str(emotion_preset).strip()
        mapped = _EMOTION_EXPRESSION_MAP.get(key.lower(), key)
        try:
            setter(mapped)
        except (ValueError, RuntimeError) as exc:
            logger.debug(f"[cutin_dialogue] ignored invalid emotion_preset {emotion_preset!r} -> {mapped!r}: {exc}")

    def _resolve_anchor_widget(self) -> QWidget | None:
        surface_fn = getattr(self.gui, "active_mascot_surface", None)
        if callable(surface_fn):
            surface = surface_fn()
            if isinstance(surface, QWidget):
                return surface
        return getattr(self.gui, "sleepWidget", None)

    def show_line(self, line: DialogueLine) -> CutinDialogueBubble | None:
        if not is_sleep_widget_active(self.gui):
            return None
        self._apply_emotion(line.emotion_preset)
        bubble = self._ensure_bubble()
        bubble.show_dialogue(line, anchor_widget=self._resolve_anchor_widget())
        return bubble

    def on_mascot_clicked(self, _zone: str = "click_any") -> DialogueLine | None:
        if not is_sleep_widget_active(self.gui):
            return None
        try:
            line = self.store.sample_dialogue(site=self._current_site_index())
        except Exception as exc:
            logger.debug(f"[cutin_dialogue] sample_dialogue failed: {exc}")
            return None
        if line is None:
            return None
        self.show_line(line)
        return line

    def _handle_action_triggered(self, line: DialogueLine) -> None:
        self.close_bubble()
        if self._custom_on_action is not None:
            self._custom_on_action(line)
            return
        action = line.action_kind
        ext = line.parsed_ext() if hasattr(line, "parsed_ext") else {}
        try:
            if action == "ags_inject" and line.keywords:
                tw = self.gui.ensure_toolWorkspaceWindow()
                tw.show_page("asInterface")
                tw.as_interface.inject_keywords(line.keywords)
                self.store.record_action_clicked(line.line_uid)
            elif action == "open_shortcuts":
                self.gui.toggle_shortcut_cheatsheet()
                self.store.record_action_clicked(line.line_uid)
            elif action == "replay_tour":
                tour = str(ext.get("tour") or "main").strip().lower()
                if tour == "browser":
                    self.gui.replay_browser_tour()
                elif tour == "tool":
                    self.gui.replay_tool_tour()
                elif tour == "conf":
                    conf_dia = getattr(self.gui, "conf_dia", None)
                    if conf_dia is not None:
                        conf_dia.start_tour(replay=True)
                else:
                    self.gui.start_tour(replay=True)
                self.store.record_action_clicked(line.line_uid)
            elif action == "open_tool_workspace":
                tab = str(ext.get("tab") or "").strip() or None
                tw = self.gui.ensure_toolWorkspaceWindow(initial_tab=tab)
                if tab:
                    tw.show_page(tab)
                else:
                    tw.present_workspace()
                self.store.record_action_clicked(line.line_uid)
            elif action == "open_conf_dialog":
                ensure_fn = getattr(self.gui, "ensure_conf_dialog", None)
                conf_dia = ensure_fn() if callable(ensure_fn) else getattr(self.gui, "conf_dia", None)
                if conf_dia is not None:
                    conf_dia.show_self()
                    self.store.record_action_clicked(line.line_uid)
            elif action == "open_url":
                url = _resolve_safe_open_url(line)
                if url:
                    qurl = QUrl(url, QUrl.ParsingMode.StrictMode)
                    if qurl.isValid():
                        opened = QDesktopServices.openUrl(qurl)
                        if not opened:
                            import webbrowser

                            opened = webbrowser.open(url)
                        if opened:
                            self.store.record_action_clicked(line.line_uid)
        except Exception as exc:
            logger.warning(f"[cutin_dialogue] action {action!r} failed: {exc}")

    def close_bubble(self) -> None:
        if self.bubble is not None:
            self.bubble.dismiss()

    def _has_running_sync_worker(self) -> bool:
        if self._sync_worker is not None and isValid(self._sync_worker) and self._sync_worker.isRunning():
            return True
        stale: list[_CorpusSyncWorker] = []
        running = False
        for worker in self._retiring_sync_workers:
            if isValid(worker) and worker.isRunning():
                running = True
            else:
                stale.append(worker)
        for worker in stale:
            self._retiring_sync_workers.discard(worker)
        return running

    def cancel_sync(self, *, wait_ms: int = 500) -> None:
        if self._sync_mgr is not None:
            self._sync_mgr.cancel()
        worker = self._sync_worker
        if worker is not None:
            if isValid(worker) and worker.isRunning():
                worker.requestInterruption()
                if not worker.wait(max(0, int(wait_ms))):
                    self._retiring_sync_workers.add(worker)
            self._sync_worker = None

    def maybe_sync_in_background(self, *, force: bool = False) -> bool:
        """Start non-blocking dual-tier sync only when sleepWidget is active and due."""
        if not is_sleep_widget_active(self.gui):
            return False
        if not force and not self.sync_mgr.should_check_manifest(force=False):
            return False
        if self._has_running_sync_worker():
            return False

        self.sync_mgr.reset_cancel()
        worker = _CorpusSyncWorker(self.sync_mgr, force=force, parent=None)
        _DETACHED_SYNC_WORKERS.add(worker)

        def _cleanup(w=worker):
            _DETACHED_SYNC_WORKERS.discard(w)
            if isValid(self):
                if self._sync_worker is w:
                    self._sync_worker = None
                self._retiring_sync_workers.discard(w)
            if isValid(w):
                w.deleteLater()

        worker.finished.connect(_cleanup)
        self._sync_worker = worker
        worker.start()
        return True

    def on_sleep_widget_hidden(self) -> None:
        self.close_bubble()
        self.cancel_sync()

    def on_sleep_widget_shown(self) -> None:
        if is_sleep_widget_active(self.gui):
            self.maybe_sync_in_background(force=False)

    def on_sleep_widget_resized(self) -> None:
        sleep_widget = getattr(self.gui, "sleepWidget", None)
        if sleep_widget is None or sleep_widget.width() <= 0:
            self.close_bubble()
            self.cancel_sync()
            return
        if self.bubble is not None and self.bubble.isVisible():
            self.bubble.reposition(self._resolve_anchor_widget())

    def shutdown(self) -> None:
        self.close_bubble()
        self.cancel_sync(wait_ms=1500)
        for worker in list(self._retiring_sync_workers):
            if isValid(worker) and worker.isRunning():
                worker.requestInterruption()
                worker.wait(1000)
            if not isValid(worker) or not worker.isRunning():
                self._retiring_sync_workers.discard(worker)
        if (
            self._watched_sleep_widget is not None
            and self._sleep_guard_filter is not None
            and isValid(self._watched_sleep_widget)
            and isValid(self._sleep_guard_filter)
        ):
            self._watched_sleep_widget.removeEventFilter(self._sleep_guard_filter)
        self._unbind_sleep_label()
        self._watched_sleep_widget = None
        self._attached = False
