from dataclasses import dataclass
from typing import Callable, Literal, Optional, Sequence

from PySide6.QtCore import (
    QObject, QAbstractAnimation, QPropertyAnimation, QVariantAnimation,
    QEasingCurve, QParallelAnimationGroup, QSequentialAnimationGroup,
    QRect, QPoint, QSize, QSignalBlocker, Qt, Property,
)
from PySide6.QtGui import QPainter, QPixmap, QRegion
from PySide6.QtWidgets import QGraphicsOpacityEffect, QSizePolicy, QWidget

from GUI.core.timer import safe_single_shot


PopupDirection = Literal["right", "left", "up", "down"]


class Easing:
    """Q2 冻结的统一缓动 Token：展开/入场用 OUT，往返/呼吸用 IN_OUT。"""

    OUT = QEasingCurve.OutCubic
    OUT_QUART = QEasingCurve.OutQuart
    IN_OUT = QEasingCurve.InOutCubic


class Dur:
    """统一时长 Token（ms）。仅替换各动画器内部默认值，调用点显式实参不受影响。"""

    EXPAND = 250    # 面板展开/收起
    POPUP = 220     # 弹层滑入
    CONF_DIA = 500  # ConfDialog 弹出
    ROTATE = 180    # ProxyRotationController
    BREATHE = 1500  # BreathingEffect


class BreathingEffect(QObject):
    def __init__(self, widget, duration_ms=Dur.BREATHE, min_opacity=0.6, max_opacity=1.0):
        super().__init__(widget)
        self._widget = widget
        self._duration = duration_ms
        self._min_opacity = min_opacity
        self._max_opacity = max_opacity
        self._effect = None
        self._anim = None
        self._running = False
        if widget is not None:
            widget.destroyed.connect(self.cleanup)

    def _ensure_effect_and_anim(self):
        if self._widget is None:
            return False
        if self._effect is None:
            self._effect = QGraphicsOpacityEffect(self._widget)
            self._widget.setGraphicsEffect(self._effect)
        if self._anim is None:
            self._anim = QPropertyAnimation(self._effect, b"opacity", self._widget)
            self._anim.setDuration(self._duration)
            self._anim.setStartValue(self._min_opacity)
            self._anim.setEndValue(self._max_opacity)
            self._anim.setEasingCurve(Easing.IN_OUT)
            self._anim.finished.connect(self._on_finished)
        return True

    def _on_finished(self):
        if not self._running or self._anim is None:
            return
        direction = (
            QAbstractAnimation.Direction.Backward
            if self._anim.direction() == QAbstractAnimation.Direction.Forward
            else QAbstractAnimation.Direction.Forward
        )
        self._anim.setDirection(direction)
        self._anim.start()

    def start(self):
        if not self._ensure_effect_and_anim():
            return
        self._running = True
        self._anim.setDirection(QAbstractAnimation.Direction.Forward)
        self._anim.start()

    def stop(self, restore_opacity=True):
        self._running = False
        if self._anim and self._anim.state() == QAbstractAnimation.State.Running:
            self._anim.stop()
        if restore_opacity and self._effect is not None:
            self._effect.setOpacity(1.0)

    def is_running(self) -> bool:
        return (
            self._running
            and self._anim is not None
            and self._anim.state() == QAbstractAnimation.State.Running
        )

    def cleanup(self):
        self._running = False
        if self._anim is not None:
            if self._anim.state() == QAbstractAnimation.State.Running:
                self._anim.stop()
            self._anim.deleteLater()
            self._anim = None
        self._effect = None
        self._widget = None


class ProxyRotationController(QObject):
    def __init__(self, proxy, duration_ms=Dur.ROTATE, easing=Easing.IN_OUT):
        super().__init__(proxy)
        self._proxy = proxy
        self._anim = QPropertyAnimation(proxy, b"rotation", proxy)
        self._anim.setDuration(duration_ms)
        self._anim.setEasingCurve(easing)
        proxy.destroyed.connect(self.cleanup)

    def rotate_to(self, angle: float):
        if self._proxy is None or self._anim is None:
            return
        self._anim.stop()
        self._anim.setStartValue(self._proxy.rotation())
        self._anim.setEndValue(angle)
        self._anim.start()

    def toggle(self, angle_a=0.0, angle_b=45.0):
        if self._proxy is None or self._anim is None:
            return
        current = self._proxy.rotation()
        self.rotate_to(angle_b if current < (angle_a + angle_b) / 2 else angle_a)

    def stop(self):
        if self._anim and self._anim.state() == QAbstractAnimation.State.Running:
            self._anim.stop()

    def cleanup(self):
        if self._anim is not None:
            if self._anim.state() == QAbstractAnimation.State.Running:
                self._anim.stop()
            self._anim.deleteLater()
            self._anim = None
        self._proxy = None


def _set_widget_fixed_height(widget, height: int) -> None:
    """Atomically lock widget vertical height without min/max transient inversion."""
    if widget is None:
        return
    h = max(0, int(height))
    if isinstance(widget, ClipRevealContainer):
        widget.set_reveal(h)
        return
    if hasattr(widget, "setFixedHeight"):
        if (
            hasattr(widget, "minimumHeight")
            and hasattr(widget, "maximumHeight")
            and int(widget.minimumHeight()) == h
            and int(widget.maximumHeight()) == h
        ):
            return
        widget.setFixedHeight(h)
        return
    cur_min = int(widget.minimumHeight()) if hasattr(widget, "minimumHeight") else -1
    if h < cur_min:
        if hasattr(widget, "setMinimumHeight"):
            widget.setMinimumHeight(h)
        if hasattr(widget, "setMaximumHeight"):
            widget.setMaximumHeight(h)
    else:
        if hasattr(widget, "setMaximumHeight"):
            widget.setMaximumHeight(h)
        if hasattr(widget, "setMinimumHeight"):
            widget.setMinimumHeight(h)


class ClipRevealContainer(QWidget):
    """Zero-relayout clipping viewport that reveals an inner full-height body widget.

    The inner ``body`` stays laid out at its full natural height ``H_target`` so child
    widgets never squash, reflow, or re-scale during vertical expand/collapse sweeps.
    """

    def __init__(self, parent: Optional[QWidget] = None, *, slide_ratio: float = 0.0):
        super().__init__(parent)
        self._slide_ratio = max(0.0, float(slide_ratio))
        self._clip_height = 0
        self._target_height_cache = 0
        self._y_offset = 0
        self._snapshot_pixmap: Optional[QPixmap] = None
        self._body = QWidget(self)
        self._body.setObjectName("clipRevealBody")
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setFixedHeight(0)

    @property
    def body(self) -> QWidget:
        return self._body

    @property
    def clip_height(self) -> int:
        return self._clip_height

    @property
    def target_height(self) -> int:
        return self._target_height_cache

    def _resolve_width(self, width_hint: Optional[int] = None) -> int:
        if width_hint is not None and int(width_hint) > 0:
            return int(width_hint)
        if self.width() > 0:
            return self.width()
        parent = self.parentWidget()
        if parent is not None and parent.width() > 0:
            return parent.width()
        return max(1, self._body.sizeHint().width())

    def measure_target_height(self, width_hint: Optional[int] = None) -> int:
        w = self._resolve_width(width_hint)
        if (
            self._snapshot_pixmap is not None
            and self._target_height_cache > 0
            and self._body.width() == w
        ):
            return self._target_height_cache
        lay = self._body.layout()
        h = max(0, self._body.sizeHint().height(), self._body.minimumSizeHint().height())
        if lay is not None:
            h = max(h, lay.sizeHint().height(), lay.minimumSize().height())
        if h > 0 and (self._body.width() != w or self._body.height() != h):
            self._body.resize(w, h)
            if lay is not None:
                lay.activate()
                h2 = max(
                    0,
                    self._body.sizeHint().height(),
                    self._body.minimumSizeHint().height(),
                    lay.sizeHint().height(),
                    lay.minimumSize().height(),
                )
                if h2 > 0 and h2 != h:
                    h = h2
                    self._body.resize(w, h)
                    lay.activate()
        self._target_height_cache = h
        return h

    def begin_transition_snapshot(self, width_hint: Optional[int] = None) -> None:
        """Cache a DPR-exact transparent QPixmap of body so in-flight frames blit in O(1)."""
        if self._snapshot_pixmap is not None:
            return
        if self._body.isHidden():
            self._body.show()
        h = self.measure_target_height(width_hint=width_hint)
        w = self._body.width()
        if w <= 0 or h <= 0:
            return
        dpr = float(self.devicePixelRatioF() or 1.0)
        px_size = QSize(max(1, round(w * dpr)), max(1, round(h * dpr)))
        pix = QPixmap(px_size)
        pix.setDevicePixelRatio(dpr)
        pix.fill(Qt.GlobalColor.transparent)
        self._body.render(pix, QPoint(0, 0), QRegion(), QWidget.RenderFlag.DrawChildren)
        self._snapshot_pixmap = pix
        self._body.hide()

    def end_transition_snapshot(self, *, show_body: bool = True) -> None:
        """Release transition pixmap and restore live interactive body widget."""
        had_snapshot = self._snapshot_pixmap is not None
        self._snapshot_pixmap = None
        if show_body and self._body.isHidden():
            self._body.show()
        elif not show_body and not self._body.isHidden():
            self._body.hide()
        if had_snapshot:
            self.update()

    def set_reveal(self, clip_height: int, progress: Optional[float] = None) -> None:
        _ = progress
        h = max(0, int(clip_height))
        self._clip_height = h
        if self._slide_ratio > 0.0 and self._target_height_cache > 0:
            y_off = -round(max(0, self._target_height_cache - h) * self._slide_ratio)
        else:
            y_off = 0
        self._y_offset = y_off
        if self._snapshot_pixmap is None:
            if self._body.x() != 0 or self._body.y() != y_off:
                self._body.move(0, y_off)
        elif self._slide_ratio > 0.0:
            self.update()
        if self.minimumHeight() != h or self.maximumHeight() != h:
            self.setFixedHeight(h)

    def paintEvent(self, event):
        if self._snapshot_pixmap is not None and self._clip_height > 0:
            painter = QPainter(self)
            painter.drawPixmap(0, self._y_offset, self._snapshot_pixmap)
            return
        super().paintEvent(event)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        new_w = event.size().width()
        if new_w > 0 and new_w != self._body.width():
            target_h = (
                self._target_height_cache
                if self._target_height_cache > 0
                else max(1, self._body.sizeHint().height())
            )
            self._body.resize(new_w, max(1, target_h))
            if self._snapshot_pixmap is not None:
                self._snapshot_pixmap = None
                self.begin_transition_snapshot(width_hint=new_w)

    def sizeHint(self) -> QSize:
        return QSize(max(0, self._body.sizeHint().width()), self._clip_height)

    def minimumSizeHint(self) -> QSize:
        return QSize(max(0, self._body.minimumSizeHint().width()), self._clip_height)


class WindowHeightAnimator(QObject):
    def __init__(self, window, duration_ms: int = Dur.EXPAND, easing=Easing.OUT):
        super().__init__(window if isinstance(window, QObject) else None)
        self._window = window
        self._duration_ms = duration_ms
        self._easing = easing
        if window is not None and hasattr(window, "destroyed"):
            window.destroyed.connect(self.cleanup)

    @Property(int)
    def animatedHeight(self):
        return 0 if self._window is None else int(self._window.height())

    @animatedHeight.setter
    def animatedHeight(self, value):
        if self._window is None:
            return
        h = max(0, int(value))
        if h != self._window.height():
            self._window.resize(self._window.width(), h)

    def build_anim(self, start_h: int, target_h: int) -> QPropertyAnimation:
        anim = QPropertyAnimation(self, b"animatedHeight")
        anim.setDuration(self._duration_ms)
        anim.setEasingCurve(self._easing)
        anim.setStartValue(max(0, int(start_h)))
        anim.setEndValue(max(0, int(target_h)))
        return anim

    def cleanup(self):
        self._window = None


class PanelHeightAnimator(QObject):
    def __init__(self, panel, duration_ms: int = Dur.EXPAND, easing=Easing.OUT):
        super().__init__(panel if isinstance(panel, QObject) else None)
        self._panel = panel
        self._duration_ms = duration_ms
        self._easing = easing
        if panel is not None and hasattr(panel, "destroyed"):
            panel.destroyed.connect(self.cleanup)

    def create_group(self, start: int, target: int) -> Optional[QParallelAnimationGroup]:
        if self._panel is None:
            return None
        s, t = max(0, int(start)), max(0, int(target))
        _set_widget_fixed_height(self._panel, s)
        group = QParallelAnimationGroup()
        for prop in (b"minimumHeight", b"maximumHeight"):
            anim = QPropertyAnimation(self._panel, prop)
            anim.setDuration(self._duration_ms)
            anim.setEasingCurve(self._easing)
            anim.setStartValue(s)
            anim.setEndValue(t)
            group.addAnimation(anim)
        return group

    def set_height(self, height: int):
        _set_widget_fixed_height(self._panel, height)

    def cleanup(self):
        self._panel = None


@dataclass(frozen=True)
class ContentTarget:
    widget: object
    measure_height: Optional[Callable[[object], int]] = None
    duration_weight: float = 1.0
    apply_height: Optional[Callable[[object, int, float], None]] = None
    manage_visibility: bool = True


class ContentAnimationController:
    """Evaluates and applies target heights synchronously from a single normalized progress [0..1]."""

    def __init__(self, content_targets: Optional[Sequence[object]], duration_ms: int = Dur.EXPAND, easing=Easing.OUT):
        _ = (duration_ms, easing)
        self._targets = [self._normalize_target(target) for target in (content_targets or []) if target is not None]
        self._segments = self._compute_segments(self._targets)

    @staticmethod
    def _normalize_target(target) -> ContentTarget:
        if isinstance(target, ContentTarget):
            return target
        return ContentTarget(widget=target)

    @staticmethod
    def _compute_segments(targets: Sequence[ContentTarget]) -> list[tuple[float, float]]:
        n = len(targets)
        if n == 0:
            return []
        if n == 1:
            return [(0.0, 1.0)]
        weights = [max(0.0, float(t.duration_weight)) for t in targets]
        total = sum(weights)
        if total <= 0.0:
            step = 1.0 / n
            return [(i * step, 1.0 if i == n - 1 else (i + 1) * step) for i in range(n)]
        segs: list[tuple[float, float]] = []
        cursor = 0.0
        for i, w in enumerate(weights):
            end = 1.0 if i == n - 1 else min(1.0, cursor + w / total)
            segs.append((cursor, end))
            cursor = end
        return segs

    @staticmethod
    def _widget_height(widget) -> int:
        if widget is None:
            return 0
        if isinstance(widget, ClipRevealContainer):
            return widget.clip_height
        if hasattr(widget, "isVisible") and not widget.isVisible():
            max_h = int(widget.maximumHeight()) if hasattr(widget, "maximumHeight") else 16777215
            if 0 <= max_h < 16777215:
                return max(0, max_h)
            return 0
        if hasattr(widget, "maximumHeight"):
            max_h = int(widget.maximumHeight())
            if 0 <= max_h < 16777215:
                return max(0, max_h)
        if hasattr(widget, "height"):
            return max(0, int(widget.height()))
        return 0

    def _expand_height(self, target: ContentTarget) -> int:
        if target.measure_height is not None:
            return max(0, int(target.measure_height(target.widget)))
        if isinstance(target.widget, ClipRevealContainer):
            return max(0, int(target.widget.measure_target_height()))
        if hasattr(target.widget, "sizeHint"):
            return max(0, int(target.widget.sizeHint().height()))
        return self._widget_height(target.widget)

    def measure_targets(self) -> list[int]:
        return [self._expand_height(target) for target in self._targets]

    def current_heights(self) -> list[int]:
        return [self._widget_height(target.widget) for target in self._targets]

    def total_expand_delta(self) -> int:
        return sum(
            max(0, self._expand_height(target) - self._widget_height(target.widget))
            for target in self._targets
        )

    def show_all_managed(self) -> None:
        for target in self._targets:
            if target.manage_visibility and hasattr(target.widget, "setVisible"):
                if not target.widget.isVisible():
                    target.widget.setVisible(True)

    def hide_all_managed(self) -> None:
        for target in self._targets:
            if target.manage_visibility and hasattr(target.widget, "setVisible"):
                if target.widget.isVisible():
                    target.widget.setVisible(False)

    @staticmethod
    def _apply_target_height(target: ContentTarget, height: int, progress: float) -> None:
        if target.apply_height is not None:
            target.apply_height(target.widget, height, progress)
        elif isinstance(target.widget, ClipRevealContainer):
            target.widget.set_reveal(height, progress)
        else:
            _set_widget_fixed_height(target.widget, height)

    def apply_progress(
        self,
        progress: float,
        target_heights: Sequence[int],
        *,
        collapsing: bool = False,
    ) -> int:
        p = max(0.0, min(1.0, float(progress)))
        total_now = 0
        multi = len(self._targets) > 1
        for idx, target in enumerate(self._targets):
            full_h = max(0, int(target_heights[idx])) if idx < len(target_heights) else 0
            s_i, e_i = self._segments[idx] if idx < len(self._segments) else (0.0, 1.0)
            if e_i <= s_i:
                local_p = 1.0 if p >= e_i else 0.0
            else:
                local_p = max(0.0, min(1.0, (p - s_i) / (e_i - s_i)))
            h_i = round(full_h * local_p)
            self._apply_target_height(target, h_i, local_p)
            if target.manage_visibility and hasattr(target.widget, "setVisible"):
                if collapsing and (p <= 0.0 or (multi and local_p <= 0.0)):
                    if target.widget.isVisible():
                        target.widget.setVisible(False)
                elif not collapsing and local_p > 0.0 and not target.widget.isVisible():
                    target.widget.setVisible(True)
            total_now += h_i
        return total_now

    def set_height(self, target_widget, height: int) -> None:
        for target in self._targets:
            if target.widget is target_widget:
                self._apply_target_height(target, max(0, int(height)), 1.0 if height > 0 else 0.0)
                return
        _set_widget_fixed_height(target_widget, height)

    def cleanup(self) -> None:
        self._targets = []
        self._segments = []


class ExpandCollapseOrchestrator(QObject):
    """Single-clock reversible expand/collapse timeline driving content & window in lockstep."""

    def __init__(
        self,
        *,
        window_target=None,
        content_targets: Optional[Sequence[object]] = None,
        duration_ms: int = Dur.EXPAND,
        collapse_duration_ms: Optional[int] = None,
        easing=Easing.OUT,
        collapse_easing=None,
        interruptible: bool = True,
        window_target_height_getter: Optional[Callable[[int], int]] = None,
        can_expand_window: Optional[Callable[[int], bool]] = None,
        before_expand: Optional[Callable[[], None]] = None,
        after_expand: Optional[Callable[[], None]] = None,
        before_collapse: Optional[Callable[[], None]] = None,
        after_collapse: Optional[Callable[[], None]] = None,
        on_progress: Optional[Callable[[float], None]] = None,
        parent=None,
    ):
        raw_owner = parent if parent is not None else window_target
        qowner = raw_owner if isinstance(raw_owner, QObject) else None
        super().__init__(qowner)
        self._window_target = window_target
        self._expand_duration_ms = max(0, int(duration_ms))
        self._collapse_duration_ms = (
            self._expand_duration_ms
            if collapse_duration_ms is None
            else max(0, int(collapse_duration_ms))
        )
        self._expand_easing = easing
        self._collapse_easing = easing if collapse_easing is None else collapse_easing
        self._interruptible = bool(interruptible)
        self._window_target_height_getter = window_target_height_getter
        self._can_expand_window = can_expand_window
        self._before_expand = before_expand
        self._after_expand = after_expand
        self._before_collapse = before_collapse
        self._after_collapse = after_collapse
        self._on_progress = on_progress

        self._content_controller = ContentAnimationController(content_targets, self._expand_duration_ms, easing)
        self._target_heights: list[int] = []
        self._session_active = False
        self._progress = 0.0
        self._direction: Optional[Literal["expand", "collapse"]] = None
        self._base_win_h = 0
        self._expanded_win_h = 0
        self._animate_window = False
        self._window_restore_height: Optional[int] = None
        self._active_on_finished: Optional[Callable[[], None]] = None
        self._suppress_finish = False

        self._clock: Optional[QVariantAnimation] = QVariantAnimation(self)
        self._clock.valueChanged.connect(self._on_clock_value)
        self._clock.finished.connect(self._on_clock_finished)

        if qowner is not None and hasattr(qowner, "destroyed"):
            qowner.destroyed.connect(self.cleanup)

    @property
    def is_transitioning(self) -> bool:
        return (
            self._clock is not None
            and self._clock.state() == QAbstractAnimation.State.Running
        )

    @property
    def progress(self) -> float:
        return self._progress

    @property
    def direction(self) -> Optional[str]:
        return self._direction

    def _resolve_window_target(self, total_expand_delta: int) -> int:
        if self._window_target_height_getter is not None:
            return max(0, int(self._window_target_height_getter(total_expand_delta)))
        if self._window_target is None:
            return 0
        return max(0, int(self._window_target.height() + total_expand_delta))

    def _can_window_expand(self, total_expand_delta: int) -> bool:
        if total_expand_delta <= 0:
            return False
        if self._can_expand_window is None:
            return True
        return bool(self._can_expand_window(total_expand_delta))

    def _stop_clock_silent(self) -> None:
        if self._clock is not None and self._clock.state() == QAbstractAnimation.State.Running:
            self._suppress_finish = True
            try:
                self._clock.stop()
            finally:
                self._suppress_finish = False

    def _apply_frame(self, progress: float) -> None:
        p = max(0.0, min(1.0, float(progress)))
        self._progress = p
        content_h = self._content_controller.apply_progress(
            p,
            self._target_heights,
            collapsing=(self._direction == "collapse"),
        )
        if self._on_progress is not None:
            self._on_progress(p)
        if self._window_target is not None and self._animate_window:
            total_h = sum(self._target_heights)
            win_delta = self._expanded_win_h - self._base_win_h
            if total_h > 0 and win_delta == total_h:
                target_win_h = self._base_win_h + content_h
            elif total_h > 0:
                target_win_h = self._base_win_h + round(win_delta * (content_h / total_h))
            else:
                target_win_h = self._base_win_h + round(win_delta * p)
            target_win_h = max(0, int(target_win_h))
            if int(self._window_target.height()) != target_win_h:
                self._window_target.resize(int(self._window_target.width()), target_win_h)

    def seek(self, progress: float) -> None:
        """Deterministically seek timeline to progress in [0.0, 1.0] (for scrubbing/tests)."""
        self._apply_frame(progress)

    def _start_clock(self, start_p: float, end_p: float, duration_ms: int, easing) -> None:
        if self._clock is None:
            return
        with QSignalBlocker(self._clock):
            self._clock.setStartValue(float(start_p))
            self._clock.setEndValue(float(end_p))
            self._clock.setDuration(max(16, int(duration_ms)))
            self._clock.setEasingCurve(easing)
        self._clock.start()

    def _on_clock_value(self, value) -> None:
        if value is None or self._clock is None:
            return
        if self._clock.state() != QAbstractAnimation.State.Running:
            return
        self._apply_frame(float(value))

    def _complete_expand(self, cb: Optional[Callable[[], None]]) -> None:
        self._direction = None
        self._apply_frame(1.0)
        if self._after_expand is not None:
            self._after_expand()
        if cb is not None:
            cb()

    def _complete_collapse(self, cb: Optional[Callable[[], None]]) -> None:
        self._direction = "collapse"
        self._apply_frame(0.0)
        self._content_controller.hide_all_managed()
        self._direction = None
        self._session_active = False
        self._window_restore_height = None
        self._animate_window = False
        if self._after_collapse is not None:
            self._after_collapse()
        if cb is not None:
            cb()

    def _on_clock_finished(self) -> None:
        if self._suppress_finish:
            return
        direction = self._direction
        cb = self._active_on_finished
        self._active_on_finished = None
        if direction == "expand":
            self._complete_expand(cb)
        elif direction == "collapse":
            self._complete_collapse(cb)

    def expand(self, on_finished: Optional[Callable[[], None]] = None) -> bool:
        if self._clock is None:
            return False
        if self.is_transitioning:
            if not self._interruptible or self._direction == "expand":
                return False
            # Mid-flight reversal from collapse -> expand
            self._stop_clock_silent()
            self._active_on_finished = None
            if self._before_expand is not None:
                self._before_expand()
            self._content_controller.show_all_managed()
            p_start = max(0.0, min(1.0, self._progress))
            rem = 1.0 - p_start
            if self._expand_duration_ms <= 0 or rem <= 1e-4:
                self._complete_expand(on_finished)
                return True
            self._direction = "expand"
            self._active_on_finished = on_finished
            self._start_clock(p_start, 1.0, round(self._expand_duration_ms * rem), self._expand_easing)
            return True

        if self._before_expand is not None:
            self._before_expand()

        if not self._session_active:
            self._target_heights = self._content_controller.measure_targets()
            total_delta = sum(self._target_heights)
            self._content_controller.show_all_managed()
            if self._window_target is not None and self._can_window_expand(total_delta):
                current_h = int(self._window_target.height())
                self._base_win_h = current_h
                self._window_restore_height = current_h
                target_h = self._resolve_window_target(total_delta)
                self._expanded_win_h = max(current_h, target_h)
                self._animate_window = self._expanded_win_h > current_h
            else:
                self._base_win_h = int(self._window_target.height()) if self._window_target is not None else 0
                self._expanded_win_h = self._base_win_h
                self._animate_window = False
            self._session_active = True
            self._progress = 0.0
        else:
            self._target_heights = self._content_controller.measure_targets()
            self._content_controller.show_all_managed()

        self._direction = "expand"
        self._apply_frame(self._progress)
        rem = 1.0 - self._progress
        total_delta = sum(self._target_heights)
        if self._expand_duration_ms <= 0 or rem <= 1e-4 or (total_delta <= 0 and not self._animate_window):
            self._complete_expand(on_finished)
            return True

        self._active_on_finished = on_finished
        self._start_clock(self._progress, 1.0, round(self._expand_duration_ms * rem), self._expand_easing)
        return True

    def collapse(self, on_finished: Optional[Callable[[], None]] = None) -> bool:
        if self._clock is None:
            return False
        if self.is_transitioning:
            if not self._interruptible or self._direction == "collapse":
                return False
            # Mid-flight reversal from expand -> collapse
            self._stop_clock_silent()
            self._active_on_finished = None
            if self._before_collapse is not None:
                self._before_collapse()
            p_start = max(0.0, min(1.0, self._progress))
            if self._collapse_duration_ms <= 0 or p_start <= 1e-4:
                self._complete_collapse(on_finished)
                return True
            self._direction = "collapse"
            self._active_on_finished = on_finished
            self._start_clock(p_start, 0.0, round(self._collapse_duration_ms * p_start), self._collapse_easing)
            return True

        if self._before_collapse is not None:
            self._before_collapse()

        if not self._session_active:
            cur_heights = self._content_controller.current_heights()
            if sum(cur_heights) > 0:
                self._target_heights = cur_heights
                self._progress = 1.0
                if self._window_target is not None and self._window_restore_height is not None:
                    self._base_win_h = int(self._window_restore_height)
                    self._expanded_win_h = int(self._window_target.height())
                    self._animate_window = self._expanded_win_h > self._base_win_h
                else:
                    self._animate_window = False
                self._session_active = True
            else:
                self._complete_collapse(on_finished)
                return True
        else:
            if self._window_target is not None and self._window_restore_height is not None:
                cur_win_h = int(self._window_target.height())
                restore_h = int(self._window_restore_height)
                if cur_win_h > restore_h:
                    self._base_win_h = restore_h
                    if self._progress >= 0.999:
                        self._expanded_win_h = cur_win_h
                    self._animate_window = True
                else:
                    self._animate_window = False
            if self._progress <= 0.0:
                self._progress = 1.0

        p_start = max(0.0, min(1.0, self._progress))
        if self._collapse_duration_ms <= 0 or p_start <= 1e-4:
            self._complete_collapse(on_finished)
            return True

        self._direction = "collapse"
        self._active_on_finished = on_finished
        self._start_clock(p_start, 0.0, round(self._collapse_duration_ms * p_start), self._collapse_easing)
        return True

    def set_content_height(self, target_widget, height: int):
        self._content_controller.set_height(target_widget, height)

    def stop(self):
        self._stop_clock_silent()
        self._active_on_finished = None
        self._direction = None
        self._session_active = False
        self._progress = 0.0
        self._animate_window = False
        self._window_restore_height = None

    def cleanup(self):
        self.stop()
        if self._clock is not None:
            self._clock.deleteLater()
            self._clock = None
        self._content_controller.cleanup()
        self._target_heights = []
        self._window_target = None
        self._before_expand = None
        self._after_expand = None
        self._before_collapse = None
        self._after_collapse = None
        self._on_progress = None


class PopupAnimator:
    @staticmethod
    def _calc_start_pos(final_rect: QRect, direction: PopupDirection, offset_px: int) -> QPoint:
        x, y = final_rect.x(), final_rect.y()
        if direction == "right":
            x -= offset_px
        elif direction == "left":
            x += offset_px
        elif direction == "up":
            y += offset_px
        elif direction == "down":
            y -= offset_px
        else:
            raise ValueError(f"Unsupported direction: {direction}")
        return QPoint(x, y)

    @staticmethod
    def show(
        widget,
        final_rect: QRect,
        duration_ms: int,
        direction: PopupDirection,
        offset_px: int = 50,
        with_fade: bool = False,
    ):
        old_group = getattr(widget, "_popup_anim_group", None)
        if old_group:
            if old_group.state() == QAbstractAnimation.State.Running:
                old_group.stop()
            old_group.deleteLater()
            widget._popup_anim_group = None

        start_pos = PopupAnimator._calc_start_pos(final_rect, direction, offset_px)
        widget.resize(final_rect.size())
        widget.move(start_pos)
        if with_fade:
            widget.setWindowOpacity(0.0)
        widget.show()

        pos_anim = QPropertyAnimation(widget, b"pos", widget)
        pos_anim.setDuration(duration_ms)
        pos_anim.setStartValue(start_pos)
        pos_anim.setEndValue(final_rect.topLeft())
        pos_anim.setEasingCurve(Easing.OUT)

        group = QParallelAnimationGroup(widget)
        group.addAnimation(pos_anim)

        if with_fade:
            fade_anim = QPropertyAnimation(widget, b"windowOpacity", widget)
            fade_anim.setDuration(duration_ms)
            fade_anim.setStartValue(0.0)
            fade_anim.setEndValue(1.0)
            fade_anim.setEasingCurve(Easing.OUT)
            group.addAnimation(fade_anim)

        widget._popup_anim_group = group

        def _on_finished():
            if getattr(widget, "_popup_anim_group", None) is group:
                widget._popup_anim_group = None
            group.deleteLater()

        group.finished.connect(_on_finished)

        def _start_anim():
            if getattr(widget, "_popup_anim_group", None) is not group:
                return
            group.start()

        safe_single_shot(0, _start_anim)
