from __future__ import annotations

from PySide6.QtCore import QEvent, QObject, QSignalBlocker, QSize, Qt
from PySide6.QtGui import QColor, QIcon
from PySide6.QtWidgets import QFrame, QGraphicsOpacityEffect, QHBoxLayout
from qfluentwidgets import FluentIcon as FIF, PushButton, TogglePushButton
from qfluentwidgets.common.style_sheet import setCustomStyleSheet
from shiboken6 import isValid

from GUI.core.theme import theme_mgr
from utils import conf
from utils.i18n import t

_LIGHT_TOKENS = {
    "shell_bg": "rgba(255, 255, 255, 200)",
    "shell_border": "rgba(100, 116, 139, 66)",
    "text": "#0f172a",
    "accent_strong": "#0358b8",
    "hover_bg": "rgba(15, 127, 255, 22)",
    "hover_border": "rgba(15, 127, 255, 92)",
    "checked_bg": "rgba(15, 127, 255, 34)",
    "checked_hover_bg": "rgba(15, 127, 255, 48)",
    "checked_border": "rgba(15, 127, 255, 92)",
}

_DARK_TOKENS = {
    "shell_bg": "rgba(15, 23, 42, 200)",
    "shell_border": "rgba(148, 163, 184, 77)",
    "text": "#f8fafc",
    "accent_strong": "#67e8f9",
    "hover_bg": "rgba(56, 189, 248, 28)",
    "hover_border": "rgba(56, 189, 248, 108)",
    "checked_bg": "rgba(56, 189, 248, 46)",
    "checked_hover_bg": "rgba(56, 189, 248, 62)",
    "checked_border": "rgba(56, 189, 248, 108)",
}


def _build_bulk_button_qss(tokens: dict[str, str]) -> str:
    return (
        "ToggleButton {"
        f"color: {tokens['text']};"
        "background: transparent;"
        "background-color: transparent;"
        "border: 1px solid transparent;"
        "border-radius: 10px;"
        "padding: 4px 10px;"
        "font-weight: 600;"
        "}"
        "ToggleButton[hasIcon=true] {"
        "padding: 4px 10px 4px 34px;"
        "}"
        "ToggleButton:hover {"
        f"color: {tokens['accent_strong']};"
        f"background: {tokens['hover_bg']};"
        f"background-color: {tokens['hover_bg']};"
        f"border: 1px solid {tokens['hover_border']};"
        "}"
        "ToggleButton:pressed {"
        f"color: {tokens['accent_strong']};"
        f"background: {tokens['checked_bg']};"
        f"background-color: {tokens['checked_bg']};"
        f"border: 1px solid {tokens['checked_border']};"
        "}"
        "ToggleButton:checked {"
        f"color: {tokens['accent_strong']};"
        f"background: {tokens['checked_bg']};"
        f"background-color: {tokens['checked_bg']};"
        f"border: 1px solid {tokens['checked_border']};"
        "}"
        "ToggleButton:checked:hover {"
        f"color: {tokens['accent_strong']};"
        f"background: {tokens['checked_hover_bg']};"
        f"background-color: {tokens['checked_hover_bg']};"
        f"border: 1px solid {tokens['checked_border']};"
        "}"
        "ToggleButton:checked:pressed {"
        f"color: {tokens['accent_strong']};"
        f"background: {tokens['checked_bg']};"
        f"background-color: {tokens['checked_bg']};"
        f"border: 1px solid {tokens['checked_border']};"
        "}"
    )


_BULK_BUTTON_LIGHT_QSS = _build_bulk_button_qss(_LIGHT_TOKENS)
_BULK_BUTTON_DARK_QSS = _build_bulk_button_qss(_DARK_TOKENS)


class _BulkToolbarToggleButton(TogglePushButton):
    """TogglePushButton styled for `.bulk-toolbar-inner` parity; keeps accent icon readable when checked."""

    def __init__(self, icon: FIF, text: str, parent=None):
        super().__init__(parent=parent)
        self.setText(text)
        self.setIcon(icon)
        self._rest_icon = icon.colored(QColor(_LIGHT_TOKENS["text"]), QColor(_DARK_TOKENS["text"]))
        self._accent_icon = icon.colored(
            QColor(_LIGHT_TOKENS["accent_strong"]), QColor(_DARK_TOKENS["accent_strong"])
        )
        self.setIconSize(QSize(15, 15))
        self.setMinimumHeight(34)
        setCustomStyleSheet(self, _BULK_BUTTON_LIGHT_QSS, _BULK_BUTTON_DARK_QSS)

    def _drawIcon(self, icon, painter, rect):
        active_icon = self._accent_icon if (self.isChecked() or self.isHover) else self._rest_icon
        PushButton._drawIcon(self, active_icon, painter, rect, QIcon.On if self.isChecked() else QIcon.Off)


class _FloatingAnchorFilter(QObject):
    def __init__(self, entry: "DedupStatusEntry"):
        super().__init__(entry._container)
        self._entry = entry

    def eventFilter(self, obj, event) -> bool:
        etype = event.type()
        if obj is self._entry._container:
            if etype == QEvent.Type.Enter:
                self._entry._set_hovered(True)
            elif etype == QEvent.Type.Leave:
                self._entry._set_hovered(False)
            return False
        if etype in (QEvent.Type.Resize, QEvent.Type.Show, QEvent.Type.LayoutRequest):
            self._entry.reposition()
        return False


class DedupStatusEntry:
    """预览窗右下角贴底悬浮按钮组（对齐 HTML .preview-bulk-select--floating .bulk-toolbar-inner）：去重与增加标识开关。"""

    OPACITY = 0.75
    HOVER_OPACITY = 0.96
    MARGIN_RIGHT = 32
    MARGIN_BOTTOM = 0

    def __init__(self, browser):
        self._browser = browser
        self._host = browser.webContentHost
        self._preview_mode = True

        self._container = QFrame(self._host)
        self._container.setObjectName("browserFloatingActionGroup")
        self._container.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)

        layout = QHBoxLayout(self._container)
        layout.setContentsMargins(12, 3, 12, 3)
        layout.setSpacing(8)

        self.filter_btn = _BulkToolbarToggleButton(FIF.FILTER, t("去重"), self._container)
        self.filter_btn.setObjectName("filterBtn")
        self.filter_btn.setCursor(Qt.CursorShape.PointingHandCursor)

        self.flag_btn = _BulkToolbarToggleButton(FIF.FLAG, t("增加标识"), self._container)
        self.flag_btn.setObjectName("flagBtn")
        self.flag_btn.setCursor(Qt.CursorShape.PointingHandCursor)

        layout.addWidget(self.filter_btn)
        layout.addWidget(self.flag_btn)

        self._opacity_effect = QGraphicsOpacityEffect(self._container)
        self._opacity_effect.setOpacity(self.OPACITY)
        self._container.setGraphicsEffect(self._opacity_effect)

        browser.floatingActionGroup = self._container
        browser.filterBtn = self.filter_btn
        browser.flagBtn = self.flag_btn

        self._apply_theme()
        _theme_cb = self._apply_theme
        theme_mgr.subscribe(_theme_cb)
        self._container.destroyed.connect(lambda *_args, cb=_theme_cb: theme_mgr.unsubscribe(cb))

        self.filter_btn.toggled.connect(self._on_filter_toggled)
        self.flag_btn.toggled.connect(self._on_flag_toggled)

        self._anchor_filter = _FloatingAnchorFilter(self)
        self._container.installEventFilter(self._anchor_filter)
        self._host.installEventFilter(self._anchor_filter)
        if isValid(browser.view):
            browser.view.installEventFilter(self._anchor_filter)

        self._sync()

    @property
    def container(self) -> QFrame:
        return self._container

    def _set_hovered(self, hovered: bool) -> None:
        if not isValid(self._opacity_effect):
            return
        self._opacity_effect.setOpacity(self.HOVER_OPACITY if hovered else self.OPACITY)

    def _apply_theme(self, _theme=None) -> None:
        if not isValid(self._container):
            return
        tokens = _DARK_TOKENS if theme_mgr.is_dark else _LIGHT_TOKENS
        self._container.setStyleSheet(
            "QFrame#browserFloatingActionGroup {"
            f"background: {tokens['shell_bg']};"
            f"border: 1px solid {tokens['shell_border']};"
            "border-bottom: none;"
            "border-top-left-radius: 16px;"
            "border-top-right-radius: 16px;"
            "border-bottom-left-radius: 0px;"
            "border-bottom-right-radius: 0px;"
            "}"
        )
        self.reposition()

    def set_preview_mode(self, enabled: bool) -> None:
        """登录 / 挑战等纯页面模式隐藏预览专属悬浮开关（与订阅入口同一开关，见 window_mode）。"""
        self._preview_mode = bool(enabled)
        if not self._preview_mode:
            self._set_hovered(False)
        self._sync()

    def sync(self) -> None:
        """重新同步开关状态与可见性：预览发布、设置保存与窗口激活时调用。"""
        self._sync()

    def reposition(self) -> None:
        """贴齐浏览器视口右下角，且始终位于 webContentHost 内（不遮挡顶层引导层）。"""
        if not isValid(self._container) or not isValid(self._host):
            return
        self._container.adjustSize()
        size = self._container.sizeHint()
        w, h = size.width(), size.height()
        view = getattr(self._browser, "view", None)
        if view is not None and isValid(view) and view.width() > 0 and view.height() > 0:
            bounds = view.geometry()
        else:
            bounds = self._host.rect()
        x = max(bounds.left() + self.MARGIN_RIGHT, bounds.right() - w - self.MARGIN_RIGHT + 1)
        y = max(bounds.top() + self.MARGIN_BOTTOM, bounds.bottom() - h - self.MARGIN_BOTTOM + 1)
        self._container.setGeometry(x, y, w, h)
        if self._container.isVisible():
            self._container.raise_()

    def _sync(self) -> None:
        if not isValid(self._container):
            return
        with QSignalBlocker(self.filter_btn):
            self.filter_btn.setChecked(bool(conf.isDeduplicate))
        with QSignalBlocker(self.flag_btn):
            self.flag_btn.setChecked(bool(conf.addUuid))
        self._container.setVisible(self._preview_mode)
        if self._preview_mode:
            self.reposition()

    def _sync_conf_dialog(self, attr: str, enabled: bool) -> None:
        gui = getattr(self._browser, "gui", None)
        conf_dia = getattr(gui, "conf_dia", None) if gui is not None else None
        if conf_dia is None or not isValid(conf_dia):
            return
        widget = getattr(conf_dia, attr, None)
        if widget is not None and isValid(widget):
            with QSignalBlocker(widget):
                widget.setChecked(enabled)

    def _apply_live_dedup(self, enabled: bool) -> None:
        gui = getattr(self._browser, "gui", None)
        preview_mgr = getattr(gui, "preview_mgr", None) if gui is not None else None
        if preview_mgr is not None and callable(getattr(preview_mgr, "apply_dedup_state", None)):
            preview_mgr.apply_dedup_state(enabled)
            return
        page_runtime = getattr(self._browser, "page_runtime", None)
        if not enabled and page_runtime is not None and getattr(page_runtime, "page_ready", False):
            page_runtime.run_js(
                "if (window.previewRuntime && typeof window.previewRuntime.clearDownloaded === 'function') "
                "window.previewRuntime.clearDownloaded();"
            )

    def _on_filter_toggled(self, checked: bool) -> None:
        enabled = bool(checked)
        conf.update(isDeduplicate=enabled)
        self._sync_conf_dialog("isDeduplicate", enabled)
        self._apply_live_dedup(enabled)

    def _on_flag_toggled(self, checked: bool) -> None:
        enabled = bool(checked)
        conf.update(addUuid=enabled)
        self._sync_conf_dialog("addUuid", enabled)
