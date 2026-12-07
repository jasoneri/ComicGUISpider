# -*- coding: utf-8 -*-
"""Pure QWidget in-window modal scrim and card container (WinUI SmokeLayer pattern).

Provides a MessageBoxBase-compatible layout surface (``widget``, ``viewLayout``,
``buttonGroup``, ``buttonLayout``, ``yesButton``, ``cancelButton``, ``validate``,
``open``, ``accept``, ``reject``, ``done``, ``finished``) without ``QDialog``,
``WA_ShowModal``, ``WA_TranslucentBackground``, ``installEventFilter``, or nested
``QEventLoop.exec()`` calls. Immune to Win32 native sibling HWND deadlocks
(e.g. ``QWebEngineView`` or ``FramelessDialog`` siblings).
"""
from __future__ import annotations

import typing as t
import weakref

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QColor, QKeySequence, QPainter, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QGraphicsDropShadowEffect,
    QHBoxLayout,
    QPushButton,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    BodyLabel,
    PrimaryPushButton,
    SubtitleLabel,
    isDarkTheme,
    qconfig,
    setCustomStyleSheet,
)
from qfluentwidgets.common.style_sheet import FluentStyleSheet
from shiboken6 import isValid

_HOST_RESIZE_HOOKS_ATTR = "_cgs_in_window_resize_hooks"
_BUTTON_GROUP_RADIUS_QSS = (
    "#buttonGroup { border-bottom-left-radius: 8px; border-bottom-right-radius: 8px; }"
)


def _bind_host_resize(host: QWidget | None, layer: "InWindowModalLayer") -> None:
    if host is None or not isValid(host):
        return
    hooks: list[weakref.ReferenceType[InWindowModalLayer]] | None = getattr(
        host, _HOST_RESIZE_HOOKS_ATTR, None
    )
    if hooks is None:
        hooks = []
        setattr(host, _HOST_RESIZE_HOOKS_ATTR, hooks)
        orig_resize = host.resizeEvent

        def _wrapped_resize(event) -> None:
            orig_resize(event)
            alive: list[weakref.ReferenceType[InWindowModalLayer]] = []
            for ref in list(hooks):
                target = ref()
                if target is not None and isValid(target):
                    alive.append(ref)
                    target.sync_host_geometry()
            hooks[:] = alive

        host.resizeEvent = _wrapped_resize  # type: ignore[method-assign]
    hooks.append(weakref.ref(layer))


class InWindowModalLayer(QWidget):
    """Non-blocking in-window Fluent scrim and centered modal card."""

    Accepted = 1
    Rejected = 0

    accepted = Signal()
    rejected = Signal()
    finished = Signal(int)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._closable_on_mask = False
        self._closing = False
        self._result = self.Rejected
        self._theme_unsubscribed = False
        self._prev_focus: QWidget | None = None
        self._initial_focus_target: QWidget | None = None
        self.windowMask = self

        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        if parent is not None:
            self.setGeometry(0, 0, parent.width(), parent.height())
            _bind_host_resize(parent, self)

        self._hBoxLayout = QHBoxLayout(self)
        self._hBoxLayout.setContentsMargins(24, 20, 24, 20)
        self.widget = QFrame(self, objectName="centerWidget")
        self._hBoxLayout.addWidget(self.widget, 1, Qt.AlignmentFlag.AlignCenter)

        self.buttonGroup = QFrame(self.widget, objectName="buttonGroup")
        self.yesButton = PrimaryPushButton(self.tr("OK"), self.buttonGroup)
        self.cancelButton = QPushButton(self.tr("Cancel"), self.buttonGroup)
        self.cancelButton.setObjectName("cancelButton")

        self.vBoxLayout = QVBoxLayout(self.widget)
        self.viewLayout = QVBoxLayout()
        self.buttonLayout = QHBoxLayout(self.buttonGroup)

        self._init_base_chrome()
        self._install_escape_shortcut()

        # Standalone closures (not bound methods on self) so Qt does not drop
        # the disconnect hook before emitting `destroyed`, and `isValid` guards
        # against any late C++ theme signal delivery.
        self_ref = weakref.ref(self)
        theme_disconnected = False

        def _on_theme_changed(_theme=None) -> None:
            layer = self_ref()
            if layer is None or not isValid(layer):
                _cleanup_theme()
                return
            layer._on_base_theme_changed(_theme)

        def _cleanup_theme(*_args) -> None:
            nonlocal theme_disconnected
            if not theme_disconnected:
                theme_disconnected = True
                try:
                    qconfig.themeChanged.disconnect(_on_theme_changed)
                except (TypeError, RuntimeError):
                    pass
            layer = self_ref()
            if layer is not None and isValid(layer):
                layer._theme_unsubscribed = True
                layer._cleanup_theme_cb = None

        self._theme_slot = _on_theme_changed
        self._cleanup_theme_cb: t.Callable[..., None] | None = _cleanup_theme
        qconfig.themeChanged.connect(_on_theme_changed)
        self.finished.connect(_cleanup_theme)
        self.destroyed.connect(_cleanup_theme)
        self.hide()

    def _init_base_chrome(self) -> None:
        FluentStyleSheet.DIALOG.apply(self)
        setCustomStyleSheet(self.buttonGroup, _BUTTON_GROUP_RADIUS_QSS, _BUTTON_GROUP_RADIUS_QSS)

        shadow = QGraphicsDropShadowEffect(self.widget)
        shadow.setBlurRadius(48)
        shadow.setOffset(0, 10)
        shadow.setColor(QColor(0, 0, 0, 72))
        self.widget.setGraphicsEffect(shadow)

        self.yesButton.setAttribute(Qt.WidgetAttribute.WA_LayoutUsesWidgetRect)
        self.cancelButton.setAttribute(Qt.WidgetAttribute.WA_LayoutUsesWidgetRect)
        self.yesButton.setAttribute(Qt.WidgetAttribute.WA_MacShowFocusRect, False)
        self.buttonGroup.setFixedHeight(81)

        self.vBoxLayout.setSpacing(0)
        self.vBoxLayout.setContentsMargins(0, 0, 0, 0)
        self.vBoxLayout.addLayout(self.viewLayout, 1)
        self.vBoxLayout.addWidget(self.buttonGroup, 0, Qt.AlignmentFlag.AlignBottom)

        self.viewLayout.setSpacing(12)
        self.viewLayout.setContentsMargins(24, 24, 24, 24)

        self.buttonLayout.setSpacing(12)
        self.buttonLayout.setContentsMargins(24, 24, 24, 24)
        self.buttonLayout.addWidget(self.yesButton, 1, Qt.AlignmentFlag.AlignVCenter)
        self.buttonLayout.addWidget(self.cancelButton, 1, Qt.AlignmentFlag.AlignVCenter)

        self.yesButton.clicked.connect(self._on_yes_clicked)
        self.cancelButton.clicked.connect(self.reject)

    def _install_escape_shortcut(self) -> None:
        self._esc_shortcut = QShortcut(QKeySequence(Qt.Key.Key_Escape), self)
        self._esc_shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self._esc_shortcut.activated.connect(self.reject)

    def set_initial_focus_target(self, widget: QWidget | None) -> None:
        """Designate the child widget inside ``self.widget`` to receive focus on open."""
        self._initial_focus_target = widget

    def sync_host_geometry(self) -> None:
        """Match the parent widget bounds and stay raised while visible."""
        parent = self.parentWidget()
        if parent is not None and isValid(parent):
            self.setGeometry(parent.rect())
        if self.isVisible():
            self.raise_()

    def isClosableOnMaskClicked(self) -> bool:
        return self._closable_on_mask

    def setClosableOnMaskClicked(self, closable: bool) -> None:
        self._closable_on_mask = bool(closable)

    def hideYesButton(self) -> None:
        self.yesButton.hide()
        self.buttonLayout.insertStretch(0, 1)

    def hideCancelButton(self) -> None:
        self.cancelButton.hide()
        self.buttonLayout.insertStretch(0, 1)

    def validate(self) -> bool:
        """Override in subclasses to validate form input before accepting."""
        return True

    def result(self) -> int:
        return self._result

    def open(self) -> None:
        """Present the scrim asynchronously without spinning a nested event loop."""
        self._closing = False
        self._result = self.Rejected
        cur_focus = QApplication.focusWidget()
        if cur_focus is not None and cur_focus is not self and not self.isAncestorOf(cur_focus):
            self._prev_focus = cur_focus
        self.sync_host_geometry()
        self.show()
        self.raise_()
        self._apply_open_focus()

    def _apply_open_focus(self) -> None:
        if not isValid(self) or not self.isVisible():
            return
        self.raise_()
        target = self._initial_focus_target
        if target is not None and isValid(target) and target.isVisible() and target.isEnabled():
            target.setFocus(Qt.FocusReason.PopupFocusReason)
            return
        cur = QApplication.focusWidget()
        if cur is not None and cur is not self.yesButton and self.widget.isAncestorOf(cur) and cur.isVisible():
            return
        if not self.buttonGroup.isHidden() and self.yesButton.isVisible() and self.yesButton.isEnabled():
            self.yesButton.setFocus(Qt.FocusReason.PopupFocusReason)
            return
        self.setFocus(Qt.FocusReason.PopupFocusReason)

    def showEvent(self, event) -> None:
        self.sync_host_geometry()
        super().showEvent(event)
        self._apply_open_focus()
        QTimer.singleShot(0, self, self._ensure_topmost)

    def closeEvent(self, event) -> None:
        if not self._closing:
            self.reject()
        super().closeEvent(event)

    def _ensure_topmost(self) -> None:
        if isValid(self) and self.isVisible() and not self._closing:
            self.raise_()

    def _on_yes_clicked(self) -> None:
        if self.validate():
            self.accept()

    def accept(self) -> None:
        self.done(self.Accepted)

    def reject(self) -> None:
        self.done(self.Rejected)

    def done(self, code: int) -> None:
        if self._closing:
            return
        self._closing = True
        self._result = int(code)
        self._unsubscribe_theme()
        self.hide()
        prev = self._prev_focus
        self._prev_focus = None
        if prev is not None and isValid(prev) and prev.isVisible() and not self.isAncestorOf(prev):
            prev.setFocus(Qt.FocusReason.OtherFocusReason)
        if code == self.Accepted:
            self.accepted.emit()
        else:
            self.rejected.emit()
        self.finished.emit(int(code))

    def _unsubscribe_theme(self, *_args) -> None:
        if self._theme_unsubscribed:
            return
        self._theme_unsubscribed = True
        cb = self._cleanup_theme_cb
        self._cleanup_theme_cb = None
        if cb is not None:
            cb()

    def _on_base_theme_changed(self, _theme=None) -> None:
        if self._theme_unsubscribed or not isValid(self) or not isValid(self.widget):
            return
        FluentStyleSheet.DIALOG.apply(self)
        setCustomStyleSheet(self.buttonGroup, _BUTTON_GROUP_RADIUS_QSS, _BUTTON_GROUP_RADIUS_QSS)
        self._apply_theme(_theme)
        self.update()

    def _apply_theme(self, _theme=None) -> None:
        """Optional hook for subclasses to refresh custom stylesheets on theme switch."""

    def focusNextPrevChild(self, next_child: bool) -> bool:
        focusable = [
            w
            for w in self.widget.findChildren(QWidget)
            if w.isVisible()
            and w.isEnabled()
            and (w.focusPolicy() & Qt.FocusPolicy.TabFocus) == Qt.FocusPolicy.TabFocus
        ]
        if not focusable:
            self.setFocus(Qt.FocusReason.TabFocusReason)
            return True
        cur = QApplication.focusWidget()
        if cur in focusable:
            idx = focusable.index(cur)
            step = 1 if next_child else -1
            nxt = focusable[(idx + step) % len(focusable)]
        else:
            nxt = focusable[0] if next_child else focusable[-1]
        nxt.setFocus(Qt.FocusReason.TabFocusReason if next_child else Qt.FocusReason.BacktabFocusReason)
        return True

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        scrim = QColor(0, 0, 0, 142) if isDarkTheme() else QColor(15, 23, 42, 82)
        painter.fillRect(self.rect(), scrim)

    def mousePressEvent(self, event) -> None:
        if (
            event.button() == Qt.MouseButton.LeftButton
            and self._closable_on_mask
            and not self.widget.geometry().contains(event.position().toPoint())
        ):
            event.accept()
            self.reject()
            return
        event.accept()

    def mouseReleaseEvent(self, event) -> None:
        event.accept()

    def mouseDoubleClickEvent(self, event) -> None:
        event.accept()

    def wheelEvent(self, event) -> None:
        event.accept()

    def contextMenuEvent(self, event) -> None:
        event.accept()


class InWindowMessageBox(InWindowModalLayer):
    """Lightweight MessageBox replacement built on ``InWindowModalLayer``."""

    def __init__(self, title: str, content: str, parent: QWidget | None = None):
        super().__init__(parent)
        self.titleLabel = SubtitleLabel(title, self.widget)
        self.titleLabel.setObjectName("titleLabel")
        self.contentLabel = BodyLabel(content, self.widget)
        self.contentLabel.setObjectName("contentLabel")
        self.contentLabel.setWordWrap(True)
        self.viewLayout.addWidget(self.titleLabel)
        self.viewLayout.addWidget(self.contentLabel)
        self.widget.setMinimumWidth(340)
        self.widget.setMaximumWidth(520)
