import ctypes
from enum import Enum
import sys
import types
from typing import Callable
import weakref

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor, QPalette, QTextCharFormat, QTextCursor, QTextFormat
from PySide6.QtWidgets import QApplication
from qfluentwidgets import Theme, isDarkTheme, qconfig, setTheme
from shiboken6 import isValid

from utils.config.qc import cgs_cfg
from .mid import MidNodeColors, create_dark_mid_colors, create_light_mid_colors


class CustTheme(Enum):
    LIGHT = "light"
    DARK = "dark"


_DWMWA_WINDOW_CORNER_PREFERENCE = 33
_DWMWCP_ROUND = 2


def _restore_window_corners() -> None:
    """Re-assert Win11 rounded corners after QStyleHints.setColorScheme() flips DWM chrome."""
    if sys.platform != "win32":
        return
    app = QApplication.instance()
    if app is None:
        return
    try:
        dwmapi = ctypes.WinDLL("dwmapi")
    except OSError:
        return
    preference = ctypes.c_int(_DWMWCP_ROUND)
    for window in app.topLevelWidgets():
        if window.testAttribute(Qt.WA_TranslucentBackground):
            continue
        if window.windowType() in (Qt.Popup, Qt.ToolTip):
            continue
        if not window.isVisible():
            continue
        handle = window.winId()
        if not handle:
            continue
        try:
            dwmapi.DwmSetWindowAttribute(
                ctypes.c_void_p(int(handle)),
                ctypes.c_uint(_DWMWA_WINDOW_CORNER_PREFERENCE),
                ctypes.byref(preference),
                ctypes.sizeof(preference),
            )
        except (OSError, TypeError, ValueError):
            continue


class LightFontColor:
    text = "black"
    tip = "blue"
    highlight = "purple"
    success = "green"
    err = "red"


class DarkFontColor:
    text = "white"
    tip = "aqua"
    highlight = "gold"
    err = "lightcoral"
    success = "lightgreen"


class Light:
    def __init__(self):
        self.palette = QPalette()
        self.palette.setColor(QPalette.Window, QColor(245, 245, 245))
        self.palette.setColor(QPalette.WindowText, QColor(40, 40, 40))
        self.palette.setColor(QPalette.Base, QColor(255, 255, 255))
        self.palette.setColor(QPalette.AlternateBase, QColor(238, 238, 238))
        self.palette.setColor(QPalette.ToolTipBase, QColor(255, 255, 220))
        self.palette.setColor(QPalette.ToolTipText, QColor(40, 40, 40))
        self.palette.setColor(QPalette.Text, QColor(40, 40, 40))
        self.palette.setColor(QPalette.Button, QColor(230, 230, 230))
        self.palette.setColor(QPalette.ButtonText, QColor(40, 40, 40))
        self.palette.setColor(QPalette.BrightText, QColor(239, 83, 80))
        self.palette.setColor(QPalette.Highlight, QColor(100, 181, 246))
        self.palette.setColor(QPalette.HighlightedText, QColor(255, 255, 255))
        self.palette.setColor(QPalette.Link, QColor("#0369a1"))
        self.palette.setColor(QPalette.LinkVisited, QColor("#6d28d9"))
        self.font_color = LightFontColor
        self.c = Theme.LIGHT
        self.mid_colors: MidNodeColors = create_light_mid_colors()


class Dark:
    def __init__(self):
        self.palette = QPalette()
        self.palette.setColor(QPalette.Window, QColor(53, 53, 53))
        self.palette.setColor(QPalette.WindowText, QColor(255, 255, 255))
        self.palette.setColor(QPalette.Base, QColor(35, 35, 35))
        self.palette.setColor(QPalette.AlternateBase, QColor(53, 53, 53))
        self.palette.setColor(QPalette.ToolTipBase, QColor(43, 43, 43))
        self.palette.setColor(QPalette.ToolTipText, QColor(255, 255, 255))
        self.palette.setColor(QPalette.Text, QColor(220, 220, 220))
        self.palette.setColor(QPalette.Button, QColor(53, 53, 53))
        self.palette.setColor(QPalette.ButtonText, QColor(255, 255, 255))
        self.palette.setColor(QPalette.BrightText, QColor(255, 0, 0))
        self.palette.setColor(QPalette.Highlight, QColor(61, 174, 255))
        self.palette.setColor(QPalette.HighlightedText, QColor(0, 0, 0))
        self.palette.setColor(QPalette.Link, QColor("#67e8f9"))
        self.palette.setColor(QPalette.LinkVisited, QColor("#a5b4fc"))
        self.font_color = DarkFontColor
        self.c = Theme.DARK
        self.mid_colors: MidNodeColors = create_dark_mid_colors()


_THEME_SCHEMES = {
    CustTheme.LIGHT: Light(),
    CustTheme.DARK: Dark(),
}
_THEME_CALLBACK_ATTR = "_cgs_theme_callback"
_THEME_CLEANUP_ATTR = "_cgs_theme_cleanup_bound"


class ThemeManager:
    """QFluent theme adapter with CGS-derived palette/font helpers."""

    def __init__(self):
        self._listeners: list = []
        self._bootstrapped = False
        self._quit_bound = False
        self._syncing_color_scheme = False
        qconfig.themeChanged.connect(self._on_qfluent_theme_changed)

    def _sync_color_scheme(self, app: QApplication | None = None):
        """Sync Qt 6.12 QStyleHints.colorScheme() with the active theme before setPalette()."""
        if sys.platform != "win32" or self._syncing_color_scheme:
            return
        target = app or QApplication.instance()
        hints = target.styleHints() if target is not None else None
        if hints is None or not hasattr(hints, "setColorScheme"):
            return
        self._syncing_color_scheme = True
        try:
            if self.themeMode == Theme.AUTO and hasattr(hints, "unsetColorScheme"):
                hints.unsetColorScheme()
            else:
                hints.setColorScheme(
                    Qt.ColorScheme.Dark if isDarkTheme() else Qt.ColorScheme.Light
                )
        finally:
            self._syncing_color_scheme = False
        QTimer.singleShot(0, _restore_window_corners)

    def _bootstrap(self):
        if self._bootstrapped:
            return
        self._bootstrapped = True
        app = QApplication.instance()
        if app is not None and not self._quit_bound:
            self._quit_bound = True
            app.aboutToQuit.connect(self._listeners.clear)
        setTheme(self.themeMode, save=False)
        self.apply_to_app()

    def _ensure_bootstrapped(self):
        if QApplication.instance() is None:
            return
        self._bootstrap()

    @staticmethod
    def _resolve_listener(entry):
        if isinstance(entry, weakref.ReferenceType):
            cb = entry()
            if cb is None:
                return None
            owner = getattr(cb, "__self__", None)
            if owner is not None and not isValid(owner):
                return None
            return cb
        return entry

    def _on_qfluent_theme_changed(self, _theme_mode):
        self.apply_to_app()
        current_theme = self.currentTheme
        dead = []
        for entry in tuple(self._listeners):
            cb = self._resolve_listener(entry)
            if cb is None:
                dead.append(entry)
                continue
            cb(current_theme)
        for entry in dead:
            if entry in self._listeners:
                self._listeners.remove(entry)

    @property
    def themeMode(self) -> Theme:
        return cgs_cfg.themeMode.value

    @property
    def currentTheme(self) -> CustTheme:
        self._ensure_bootstrapped()
        return CustTheme.DARK if isDarkTheme() else CustTheme.LIGHT

    @property
    def is_dark(self) -> bool:
        return self.currentTheme == CustTheme.DARK

    @property
    def theme(self):
        return _THEME_SCHEMES[self.currentTheme]

    def get_theme(self) -> CustTheme:
        return self.currentTheme

    @property
    def font_color(self):
        return self.theme.font_color

    @property
    def mid_colors(self) -> MidNodeColors:
        return self.theme.mid_colors

    def set_theme_mode(self, theme_mode: Theme, *, save: bool = False, lazy: bool = False):
        self._ensure_bootstrapped()
        setTheme(theme_mode, save=save, lazy=lazy)

    def set_dark(self, set_dark: bool, *, save: bool = False, lazy: bool = False):
        self.set_theme_mode(Theme.DARK if set_dark else Theme.LIGHT, save=save, lazy=lazy)

    def apply_to_app(self, app: QApplication | None = None):
        target = app or QApplication.instance()
        if target is not None:
            self._sync_color_scheme(target)
            target.setPalette(self.theme.palette)

    def subscribe(self, callback: Callable[[CustTheme], None]):
        app = QApplication.instance()
        if app is not None and not self._quit_bound:
            self._quit_bound = True
            app.aboutToQuit.connect(self._listeners.clear)
        stored = weakref.WeakMethod(callback) if isinstance(callback, types.MethodType) else callback
        for existing in self._listeners:
            if existing == stored or self._resolve_listener(existing) == callback:
                return
        self._listeners.append(stored)

    def unsubscribe(self, callback: Callable[[CustTheme], None]):
        for existing in list(self._listeners):
            resolved = existing() if isinstance(existing, weakref.ReferenceType) else existing
            if resolved is None or resolved == callback:
                self._listeners.remove(existing)


theme_mgr = ThemeManager()


_FONT_COLOR_ROLES = ("text", "tip", "highlight", "success", "err")


def _remap_document_theme_colors(doc, target_theme: CustTheme) -> None:
    """Remap baked QTextDocument fragment foregrounds between LightFontColor and DarkFontColor."""
    src_cls = DarkFontColor if target_theme == CustTheme.LIGHT else LightFontColor
    dst_cls = LightFontColor if target_theme == CustTheme.LIGHT else DarkFontColor
    color_map = {
        QColor(getattr(src_cls, role)).rgba(): QColor(getattr(dst_cls, role))
        for role in _FONT_COLOR_ROLES
    }
    pending: list[tuple[int, int, QColor]] = []
    block = doc.begin()
    while block.isValid():
        it = block.begin()
        while not it.atEnd():
            fragment = it.fragment()
            if fragment.isValid():
                fmt = fragment.charFormat()
                if fmt.hasProperty(QTextFormat.Property.ForegroundBrush):
                    new_color = color_map.get(fmt.foreground().color().rgba())
                    if new_color is not None:
                        pending.append((fragment.position(), fragment.length(), new_color))
            it += 1
        block = block.next()
    if not pending:
        return
    cursor = QTextCursor(doc)
    cursor.beginEditBlock()
    try:
        for pos, length, new_color in pending:
            cursor.setPosition(pos)
            cursor.setPosition(pos + length, QTextCursor.MoveMode.KeepAnchor)
            patch_fmt = QTextCharFormat()
            patch_fmt.setForeground(new_color)
            cursor.mergeCharFormat(patch_fmt)
    finally:
        cursor.endEditBlock()


def setupTheme(widget):
    theme_mgr._ensure_bootstrapped()

    def apply_theme(current_theme):
        color = theme_mgr.font_color
        css = f"""
a {{ color: {color.tip}; }}
p.theme-text {{ color: {color.text}; }}
font.theme-tip {{ color: {color.tip}; }}
font.theme-highlight {{ color: {color.highlight}; }}
font.theme-success {{ color: {color.success}; }}
font.theme-err {{ color: {color.err}; }}
"""
        doc = widget.textBrowser.document()
        doc.setDefaultStyleSheet(css)
        _remap_document_theme_colors(doc, current_theme)

    previous = getattr(widget, _THEME_CALLBACK_ATTR, None)
    if previous is not None:
        theme_mgr.unsubscribe(previous)

    setattr(widget, _THEME_CALLBACK_ATTR, apply_theme)
    if not getattr(widget, _THEME_CLEANUP_ATTR, False):
        def _cleanup(_obj=None):
            callback = getattr(widget, _THEME_CALLBACK_ATTR, None)
            if callback is not None:
                theme_mgr.unsubscribe(callback)
                setattr(widget, _THEME_CALLBACK_ATTR, None)

        widget.destroyed.connect(_cleanup)
        setattr(widget, _THEME_CLEANUP_ATTR, True)

    apply_theme(theme_mgr.currentTheme)
    theme_mgr.subscribe(apply_theme)
