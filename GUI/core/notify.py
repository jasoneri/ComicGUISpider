"""C7 通知统一出口。GUI 内所有 toast 类通知的唯一入口（design §2.1）。

- 唯一允许 import qfluentwidgets InfoBar 的 GUI 模块（AC1 由 AST 断言强制）。
- level=="error" → MUST_DELIVER：绕过合并，原样弹出（Q3 冻结）；
  category="__exception__" 同样 MUST_DELIVER（AC7）。
- 合并：同 key（级别 + 父容器 + 标题/类别）1500ms 防抖替换，同 kind 可见上限 2（R4/Q3）。
- 构造异常不捕获、直接传播（禁止吞栈）。
"""
from __future__ import annotations

import time
from typing import Optional
import weakref

from qfluentwidgets import FluentIcon, HyperlinkButton, InfoBar, InfoBarIcon, InfoBarPosition, ProgressRing
from qfluentwidgets.components.widgets.info_bar import InfoBarManager
from PySide6.QtCore import QEasingCurve, QEvent, QPoint, QPropertyAnimation, Qt, QTimer, QVariantAnimation
from PySide6.QtWidgets import QApplication, QWidget
from shiboken6 import isValid

_MERGE_WINDOW_MS = 1500
_MAX_VISIBLE_PER_KIND = 2
SLIDE_OUT_DISTANCE = 220
SLIDE_OUT_MS = 180
AUTOSAVE_TOAST_MS = 1600
RESTART_DELAY_MS = 2500

# (position, duration, icon) 按级别默认值；调用点显式实参原样透传（AC6）。
_LEVEL_DEFAULTS = {
    "success": (InfoBarPosition.TOP, 2500, InfoBarIcon.SUCCESS),
    "info": (InfoBarPosition.TOP, 2200, InfoBarIcon.INFORMATION),
    "warning": (InfoBarPosition.TOP, 4000, InfoBarIcon.WARNING),
    "error": (InfoBarPosition.TOP, -1, InfoBarIcon.ERROR),
}


class Level:
    """通知级别常量。"""

    MUST_DELIVER = "must_deliver"   # error 级 + 异常反馈
    SUPPRESSIBLE = "suppressible"   # success/info/warning 回执与提示


def _now_ms() -> float:
    """可注入时钟：offscreen 下 QTimer 精度不稳时由测试替换（implement.md stop condition）。"""
    return time.monotonic() * 1000.0


class _Entry:
    __slots__ = ("bar", "shown_at", "timer")

    def __init__(self, bar: InfoBar, shown_at: float):
        self.bar = bar
        self.shown_at = shown_at
        # 窗口 timer：到点清扫已死条目（bar 未经 closedSignal 消失的兜底）。
        self.timer = QTimer(bar)
        self.timer.setSingleShot(True)
        self.timer.setInterval(_MERGE_WINDOW_MS)
        self.timer.start()


class _MergeLedger:
    """合并账目（design §2.3）。键 = (level, id(parent), category)，content 不参与键。

    - 窗口内同类到达 → 关旧弹新（防抖替换，常规峰值 = 1）；
    - 窗口外残存叠加由同 kind 可见上限 2 兜底，第 3 条到达先关最早一条（§6.2）；
    - 清账只走 closedSignal/destroyed 信号与窗口 timer，无异常包裹。
    - 全部调用点均在 GUI 线程（§6.5），不加锁。
    """

    def __init__(self):
        self._rows: dict[tuple, list[_Entry]] = {}

    @staticmethod
    def _is_live(bar) -> bool:
        return isValid(bar)

    def register(self, key: tuple, bar: InfoBar) -> None:
        now = _now_ms()
        entries = self._rows.setdefault(key, [])
        in_window = [e for e in entries if self._is_live(e.bar) and now - e.shown_at < _MERGE_WINDOW_MS]
        for e in in_window:
            entries.remove(e)
        entry = _Entry(bar, now)
        entries.append(entry)
        visible = [e for e in entries if self._is_live(e.bar)]
        over = visible[:-_MAX_VISIBLE_PER_KIND]
        for e in over:
            entries.remove(e)
        # 账目 surgery 全部完成后才 close：closeEvent 会同步 emit closedSignal → _drop，
        # 若 surgery 中途 close，回调把空键 pop 出 _rows，后续 append 就落进孤儿列表。
        for e in in_window + over:
            e.bar.close()
        bar.closedSignal.connect(lambda: self._drop(key, entry))
        bar.destroyed.connect(lambda: self._drop(key, entry))
        entry.timer.timeout.connect(lambda: self._sweep(key))

    def _drop(self, key: tuple, entry: _Entry) -> None:
        entries = self._rows.get(key)
        if entries and entry in entries:
            entries.remove(entry)
        if entries is not None and not entries:
            self._rows.pop(key, None)

    def _sweep(self, key: tuple) -> None:
        entries = self._rows.get(key)
        if not entries:
            return
        for entry in list(entries):
            if not self._is_live(entry.bar):
                entries.remove(entry)
        if not entries:
            self._rows.pop(key, None)


class _OpenBars:
    """出口创建的全部条目（含 MUST_DELIVER）的登记表，供 close_all 使用；弱引用避免跨退出期强持有。"""

    def __init__(self):
        self._bar_refs: list[weakref.ReferenceType] = []
        self._quit_bound = False

    def add(self, bar: InfoBar) -> None:
        app = QApplication.instance()
        if app is not None and not self._quit_bound:
            self._quit_bound = True
            app.aboutToQuit.connect(self._bar_refs.clear)
        ref = weakref.ref(bar)
        self._bar_refs.append(ref)
        bar.closedSignal.connect(lambda: self._remove_ref(ref))
        bar.destroyed.connect(lambda: self._remove_ref(ref))

    def _remove_ref(self, ref: weakref.ReferenceType) -> None:
        if ref in self._bar_refs:
            self._bar_refs.remove(ref)

    def close_all(self, parent: QWidget | None = None) -> None:
        for ref in list(self._bar_refs):
            bar = ref()
            if bar is None or not isValid(bar):
                self._remove_ref(ref)
                continue
            if parent is not None and bar.parent() is not parent:
                continue
            bar.close()


_LEDGER = _MergeLedger()
_OPEN_BARS = _OpenBars()


def show(
    level: str,
    title: str = "",
    content: str = "",
    parent: QWidget | None = None,
    *,
    position=None,
    duration: Optional[int] = None,
    orient=Qt.Horizontal,
    is_closable: bool = True,
    category: Optional[str] = None,
    widgets: Optional[list] = None,
    url: Optional[str] = None,
    url_name: Optional[str] = None,
    icon=None,
    must_deliver: bool = False,
) -> Optional[InfoBar]:
    """唯一通知出口。返回 InfoBar 实例。

    - level=="error" → MUST_DELIVER：绕过合并，原样弹出（Q3 冻结）。
    - 异常反馈调用方以 category="__exception__" 标记，同样 MUST_DELIVER（AC7）。
    - position/duration/icon 为 None 时按级别默认值（§2.2）；显式实参原样透传（AC6）。
    - url/url_name/widgets/icon 覆盖原 CustomInfoBar 两个静态方法的能力面（§2.10）。
    """
    if level not in _LEVEL_DEFAULTS:
        raise ValueError(f"unsupported notify level: {level!r}")
    is_must_deliver = bool(must_deliver) or level == "error" or category == "__exception__"
    default_position, default_duration, default_icon = _LEVEL_DEFAULTS[level]
    if position is None:
        position = default_position
    if duration is None:
        duration = default_duration
    if icon is None:
        icon = default_icon
    bar = InfoBar(
        icon=icon, title=title, content=content, orient=orient, isClosable=is_closable,
        position=position, duration=duration, parent=parent,
    )
    if url is not None:
        bar.addWidget(HyperlinkButton(FluentIcon.LINK, url, url_name, parent=None))
    for widget in widgets or []:
        bar.addWidget(widget)
    _OPEN_BARS.add(bar)
    if not is_must_deliver:
        _LEDGER.register((level, id(parent), category if category is not None else title), bar)
    bar.show()
    return bar


def close_all(parent: QWidget | None = None) -> None:
    """关闭出口创建的可见条目；parent 限定容器（async_task cleanup 迁移点，design §2.4）。"""
    _OPEN_BARS.close_all(parent)


class BottomRightRiseManager(InfoBarManager):
    """Stack at bottom-right, rise in from below, re-flow like stock BottomRightInfoBarManager."""

    _instance = None

    def _pos(self, infoBar: InfoBar, parentSize=None) -> QPoint:
        parent = infoBar.parent()
        parentSize = parentSize or parent.size()

        x = parentSize.width() - infoBar.width() - self.margin
        y = parentSize.height() - infoBar.height() - self.margin

        index = self.infoBars[parent].index(infoBar)
        for bar in self.infoBars[parent][0:index]:
            y -= (bar.height() + self.spacing)

        return QPoint(x, y)

    def _slideStartPos(self, infoBar: InfoBar) -> QPoint:
        """Start below the final resting position so the toast rises upward into view."""
        pos = self._pos(infoBar)
        return QPoint(pos.x(), pos.y() + infoBar.height() + self.margin)


def register_bottom_right_rise() -> None:
    """Install the rise-in manager for ``BOTTOM_RIGHT`` (idempotent)."""
    InfoBarManager.managers[InfoBarPosition.BOTTOM_RIGHT] = BottomRightRiseManager


def _patch_slide_out_right(info_bar: InfoBar) -> None:
    """Replace the stock fade-out with a horizontal slide-out to the right."""
    original = info_bar._InfoBar__fadeOut

    def slide_out():
        if not isValid(info_bar) or getattr(info_bar, "_cgs_leaving", False):
            return
        info_bar._cgs_leaving = True
        slide_ani = info_bar.property("slideAni")
        if isinstance(slide_ani, QPropertyAnimation) and slide_ani.state() == QPropertyAnimation.Running:
            slide_ani.stop()
        start_pos = info_bar.pos()
        ani = QPropertyAnimation(info_bar, b"pos", info_bar)
        ani.setDuration(SLIDE_OUT_MS)
        ani.setEasingCurve(QEasingCurve.InQuad)
        ani.setStartValue(start_pos)
        ani.setEndValue(QPoint(start_pos.x() + SLIDE_OUT_DISTANCE, start_pos.y()))

        def _finish():
            if not isValid(info_bar):
                return
            info_bar.hide()
            original()

        ani.finished.connect(_finish)
        ani.start(QPropertyAnimation.DeleteWhenStopped)
        info_bar._cgs_slide_out = ani

    info_bar._InfoBar__fadeOut = slide_out


def _arm_exit_timer(info_bar: InfoBar, duration_ms: int) -> None:
    """Own a cancellable dismissal timer so refreshing a live toast restarts its deadline."""
    timer = getattr(info_bar, "_cgs_exit_timer", None)
    if timer is not None and isValid(timer):
        timer.stop()
    timer = QTimer(info_bar)
    timer.setSingleShot(True)
    timer.timeout.connect(info_bar._InfoBar__fadeOut)
    timer.start(max(0, int(duration_ms)))
    info_bar._cgs_exit_timer = timer


def is_toast_live(info_bar) -> bool:
    """Return True while ``info_bar`` is still visible on screen and not already sliding out."""
    return (
        info_bar is not None
        and isValid(info_bar)
        and info_bar.isVisible()
        and not getattr(info_bar, "_cgs_leaving", False)
    )


def realign_bottom_right_toast(info_bar: InfoBar) -> None:
    """Recompute toast size and anchor it flush inside its parent's right/bottom edges."""
    if not isValid(info_bar) or getattr(info_bar, "_cgs_leaving", False):
        return
    if getattr(info_bar, "textLayout", None) is not None:
        info_bar.textLayout.invalidate()
        info_bar.textLayout.activate()
    if info_bar.layout() is not None:
        info_bar.layout().invalidate()
        info_bar.layout().activate()
    info_bar.adjustSize()

    parent = info_bar.parent()
    if parent is None:
        return
    manager = InfoBarManager.make(InfoBarPosition.BOTTOM_RIGHT)
    bars = manager.infoBars.get(parent)
    if bars is not None and info_bar in bars:
        target_pos = manager._pos(info_bar)
    else:
        target_pos = QPoint(
            parent.width() - info_bar.width() - manager.margin,
            parent.height() - info_bar.height() - manager.margin,
        )
    slide_ani = info_bar.property("slideAni")
    if isinstance(slide_ani, QPropertyAnimation) and slide_ani.state() == QPropertyAnimation.Running:
        start_val = slide_ani.startValue()
        if isinstance(start_val, QPoint):
            slide_ani.setStartValue(QPoint(target_pos.x(), start_val.y()))
        slide_ani.setEndValue(target_pos)
        info_bar.move(target_pos.x(), info_bar.pos().y())
    else:
        info_bar.move(target_pos)


def refresh_bottom_right_toast(
    info_bar: InfoBar,
    content: str,
    *,
    level: str | None = None,
    duration_ms: int = AUTOSAVE_TOAST_MS,
) -> None:
    """Update a live bottom-right toast in place, preserve right-edge alignment, and restart its timer."""
    info_bar.content = content
    info_bar.contentLabel.setText(content)
    info_bar.contentLabel.adjustSize()
    if level is not None and level in _LEVEL_DEFAULTS:
        new_icon = _LEVEL_DEFAULTS[level][2]
        info_bar.icon = new_icon
        info_bar.iconWidget.icon = new_icon
        info_bar.iconWidget.update()
        info_bar.setProperty("type", new_icon.value)
        style = info_bar.style()
        if style is not None:
            style.unpolish(info_bar)
            style.polish(info_bar)
        info_bar.closeButton.setVisible(level == "error")
        info_bar.update()
    realign_bottom_right_toast(info_bar)

    if duration_ms >= 0:
        _arm_exit_timer(info_bar, duration_ms)


def show_bottom_right_toast(
    parent: QWidget,
    content: str,
    *,
    level: str = "success",
    duration: int = AUTOSAVE_TOAST_MS,
    title: str = "",
    is_closable: bool = False,
) -> InfoBar:
    """Show one bottom-right toast that rises in from below and slides out to the right."""
    if level not in _LEVEL_DEFAULTS:
        raise ValueError(f"unsupported notify level: {level!r}")
    register_bottom_right_rise()
    bar = InfoBar(
        icon=_LEVEL_DEFAULTS[level][2],
        title=title,
        content=content,
        orient=Qt.Horizontal,
        isClosable=is_closable,
        position=InfoBarPosition.BOTTOM_RIGHT,
        duration=-1,
        parent=parent,
    )
    _OPEN_BARS.add(bar)
    _patch_slide_out_right(bar)
    bar.show()
    if duration >= 0:
        _arm_exit_timer(bar, duration)
    return bar


class ToastCountdownRing(QWidget):
    """Determinate ring that drains linearly over a toast countdown.

    Inserted at index 0 of ``info_bar.textLayout`` and immediately re-aligns
    bottom-right toasts so the widened InfoBar never clips past the parent edge.
    """

    SIZE = 22
    STROKE_WIDTH = 3

    def __init__(self, info_bar: InfoBar):
        super().__init__(info_bar)
        self._info_bar = info_bar
        self.setFixedSize(self.SIZE, self.SIZE)
        # ``useAni=False`` prevents qfluentwidgets' internal 150 ms smoothing
        # animation from fighting our linear drain animation frame by frame.
        self.ring = ProgressRing(self, useAni=False)
        self.ring.setTextVisible(False)
        self.ring.setRange(0, 100)
        self.ring.setValue(100)
        self.ring.setStrokeWidth(self.STROKE_WIDTH)
        self.ring.setFixedSize(self.SIZE, self.SIZE)

        info_bar.textLayout.insertWidget(0, self, 0, Qt.AlignVCenter)
        # Child widgets inserted into an already-visible InfoBar start hidden
        # until explicitly shown, so show before recalculating size & right edge.
        self.ring.show()
        self.show()
        self._realigning = False
        info_bar.installEventFilter(self)
        realign_bottom_right_toast(info_bar)

        self._ani = QVariantAnimation(self)
        self._ani.setEasingCurve(QEasingCurve.Linear)
        self._ani.valueChanged.connect(self._on_value_changed)

    def eventFilter(self, obj, event):
        if (
            obj is self._info_bar
            and event.type() == QEvent.Type.Resize
            and not self._realigning
            and not getattr(self._info_bar, "_cgs_leaving", False)
        ):
            self._realigning = True
            try:
                realign_bottom_right_toast(self._info_bar)
            finally:
                self._realigning = False
        return super().eventFilter(obj, event)

    def _on_value_changed(self, value) -> None:
        if isValid(self.ring):
            self.ring.setValue(int(value))

    def start(self, duration_ms: int) -> None:
        """Drain from 100 to 0 across ``duration_ms`` milliseconds of real time."""
        total_ms = max(0, int(duration_ms))
        self._ani.stop()
        if total_ms <= 0:
            self.ring.setValue(0)
            return
        self.ring.setValue(100)
        self._ani.setDuration(total_ms)
        self._ani.setStartValue(100.0)
        self._ani.setEndValue(0.0)
        self._ani.start()

    def stop(self) -> None:
        """Freeze the ring safely even if the parent toast was already deleted."""
        try:
            if isValid(self._ani):
                self._ani.stop()
        except RuntimeError:
            pass
