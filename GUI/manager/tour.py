# -*- coding: utf-8 -*-
"""Main window (8-step), ConfDialog (6-step), BrowserWindow (7-step), and ToolWorkspaceWindow (14-step) guided tour definitions."""
from __future__ import annotations

import pathlib
import sqlite3
import tempfile
import typing

from PySide6.QtCore import QEvent, QPoint, QRect, QSize, QUrl, Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QApplication, QFrame, QHBoxLayout, QLabel, QVBoxLayout, QWidget
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    FluentIcon as FIF,
    IconWidget,
    ImageLabel,
    ProgressBar,
    Theme,
    TransparentToggleToolButton,
    TransparentToolButton,
    VBoxLayout,
    isDarkTheme,
    setCustomStyleSheet,
)
from shiboken6 import isValid

from GUI.uic.qfluent.components.icons import CgsIcon
from GUI.uic.qfluent.components.tour import TourStep, is_auto_tour_suppressed
from utils import bs_theme, ori_path, temp_p
from utils.config.qc import cgs_cfg
from utils.i18n import get_language, t
from utils.preview import PreviewByFixHtml, TmpFormatHtml
from utils.preview.el import El

if typing.TYPE_CHECKING:
    from GUI.browser_window import BrowserWindow
    from GUI.conf_dialog import ConfDialog
    from GUI.gui import SpiderGUI
    from GUI.tools.workspace import ToolWorkspaceWindow

MAIN_TOUR_VERSION = 1
CONF_TOUR_VERSION = 1
BROWSER_TOUR_VERSION = 1
TOOL_TOUR_VERSION = 1


def _activate_widget_layouts(*widgets) -> None:
    for widget in widgets:
        if widget is None:
            continue
        lay = widget.layout()
        if lay is not None:
            lay.invalidate()
            lay.activate()
    if QApplication.instance() is not None:
        QApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)


def should_auto_start_main_tour(*, allow_offscreen: bool = False) -> bool:
    """True when the current main-window tour version has not been completed or skipped."""
    if not allow_offscreen and is_auto_tour_suppressed():
        return False
    try:
        completed = int(cgs_cfg.mainTourCompletedVersion.value or 0)
    except (TypeError, ValueError):
        completed = 0
    return completed < MAIN_TOUR_VERSION


def mark_main_tour_seen() -> None:
    """Persist main-window tour version so first-run auto-tour stays quiet."""
    cgs_cfg.mainTourCompletedVersion.value = MAIN_TOUR_VERSION
    cgs_cfg.save()


def should_auto_start_conf_tour(*, allow_offscreen: bool = False) -> bool:
    """True when the current ConfDialog tour version has not been completed or skipped."""
    if not allow_offscreen and is_auto_tour_suppressed():
        return False
    try:
        completed = int(cgs_cfg.confTourCompletedVersion.value or 0)
    except (TypeError, ValueError):
        completed = 0
    return completed < CONF_TOUR_VERSION


def mark_conf_tour_seen() -> None:
    """Persist ConfDialog tour version so first-open auto-tour stays quiet."""
    cgs_cfg.confTourCompletedVersion.value = CONF_TOUR_VERSION
    cgs_cfg.save()


def should_auto_start_browser_tour(*, allow_offscreen: bool = False) -> bool:
    """True when the current BrowserWindow tour version has not been completed or skipped."""
    if not allow_offscreen and is_auto_tour_suppressed():
        return False
    try:
        completed = int(cgs_cfg.browserTourCompletedVersion.value or 0)
    except (TypeError, ValueError):
        completed = 0
    return completed < BROWSER_TOUR_VERSION


def mark_browser_tour_seen() -> None:
    """Persist BrowserWindow tour version so first-open auto-tour stays quiet."""
    cgs_cfg.browserTourCompletedVersion.value = BROWSER_TOUR_VERSION
    cgs_cfg.save()


def should_auto_start_tool_tour(*, allow_offscreen: bool = False) -> bool:
    """True when the current ToolWorkspaceWindow tour version has not been completed or skipped."""
    if not allow_offscreen and is_auto_tour_suppressed():
        return False
    try:
        completed = int(cgs_cfg.toolTourCompletedVersion.value or 0)
    except (TypeError, ValueError):
        completed = 0
    return completed < TOOL_TOUR_VERSION


def mark_tool_tour_seen() -> None:
    """Persist ToolWorkspaceWindow tour version so first-open auto-tour stays quiet."""
    cgs_cfg.toolTourCompletedVersion.value = TOOL_TOUR_VERSION
    cgs_cfg.save()


class _SiteToolsMock:
    """Temporarily reveal conditional site tool buttons during tour preview."""

    ATTRS = ("loginBtn", "domainBtn", "aggrBtn", "clipBtn", "htBtn")

    def __init__(self, gui: "SpiderGUI"):
        self._gui = gui
        self._saved: list[tuple[typing.Any, bool, bool]] | None = None

    def enter(self) -> None:
        if self._saved is not None:
            return
        saved = []
        for attr in self.ATTRS:
            widget = getattr(self._gui, attr, None)
            if widget is None:
                continue
            saved.append((widget, not widget.isHidden(), widget.isEnabled()))
            widget.setVisible(True)
            widget.setEnabled(True)
        self._saved = saved
        _activate_widget_layouts(
            getattr(self._gui, "frame", None),
            getattr(self._gui, "funcGroupBox", None),
            getattr(self._gui, "centralwidget", None),
        )

    def leave(self) -> None:
        if self._saved is None:
            return
        for widget, was_visible, was_enabled in self._saved:
            widget.setVisible(was_visible)
            widget.setEnabled(was_enabled)
        self._saved = None
        _activate_widget_layouts(
            getattr(self._gui, "frame", None),
            getattr(self._gui, "funcGroupBox", None),
            getattr(self._gui, "centralwidget", None),
        )


class _PageFrameMock:
    """Temporarily reveal and enable pageFrame during the main_page tour step."""

    def __init__(self, gui: "SpiderGUI"):
        self._gui = gui
        self._saved: tuple[bool, bool, bool, bool] | None = None

    def enter(self) -> None:
        if self._saved is not None:
            return
        page_frame = getattr(self._gui, "pageFrame", None)
        page_edit = getattr(self._gui, "pageEdit", None)
        page_jump = getattr(self._gui, "pageJumpBtn", None)
        if page_frame is None:
            return
        self._saved = (
            not page_frame.isHidden(),
            page_frame.isEnabled(),
            True if page_edit is None else page_edit.isEnabled(),
            False if page_jump is None else page_jump.isEnabled(),
        )
        page_frame.setVisible(True)
        page_frame.setEnabled(True)
        if page_edit is not None:
            page_edit.setEnabled(True)
        if page_jump is not None:
            page_jump.setEnabled(True)
        if hasattr(self._gui, "_apply_page_frame_theme"):
            self._gui._apply_page_frame_theme()
        _activate_widget_layouts(
            page_frame,
            getattr(self._gui, "frame", None),
            getattr(self._gui, "funcGroupBox", None),
            getattr(self._gui, "centralwidget", None),
        )

    def leave(self) -> None:
        if self._saved is None:
            return
        was_visible, was_enabled, edit_enabled, jump_enabled = self._saved
        self._saved = None
        page_frame = getattr(self._gui, "pageFrame", None)
        page_edit = getattr(self._gui, "pageEdit", None)
        page_jump = getattr(self._gui, "pageJumpBtn", None)
        if page_frame is not None:
            page_frame.setVisible(was_visible)
            page_frame.setEnabled(was_enabled)
        if page_edit is not None:
            page_edit.setEnabled(edit_enabled)
        if page_jump is not None:
            page_jump.setEnabled(jump_enabled)
        if hasattr(self._gui, "_apply_page_frame_theme"):
            self._gui._apply_page_frame_theme()
        _activate_widget_layouts(
            getattr(self._gui, "frame", None),
            getattr(self._gui, "funcGroupBox", None),
            getattr(self._gui, "centralwidget", None),
        )


class _ProgressBarMock:
    """Temporarily populate progress bar and show post-download action icons."""

    ATTRS = ("expandBtn", "shareBtn", "repairBtn", "clearBtn")

    def __init__(self, gui: "SpiderGUI"):
        self._gui = gui
        self._saved_value: int | None = None
        self._saved_val: float | None = None
        self._saved_btns: list[tuple[typing.Any, bool]] | None = None

    def enter(self) -> None:
        if self._saved_btns is not None:
            return
        bar = self._gui.progressBar
        self._saved_value = int(bar.value())
        self._saved_val = float(getattr(bar, "val", self._saved_value))
        if self._saved_value <= 0:
            bar.setValue(65)
            if hasattr(bar, "setVal"):
                bar.setVal(65)
        saved = []
        for attr in self.ATTRS:
            widget = getattr(self._gui, attr, None)
            if widget is None:
                continue
            saved.append((widget, not widget.isHidden()))
            widget.setVisible(True)
        self._saved_btns = saved
        _activate_widget_layouts(getattr(self._gui, "centralwidget", None))

    def leave(self) -> None:
        if self._saved_btns is None:
            return
        bar = self._gui.progressBar
        if self._saved_value is not None:
            bar.setValue(self._saved_value)
            if hasattr(bar, "setVal") and self._saved_val is not None:
                bar.setVal(self._saved_val)
        for widget, was_visible in self._saved_btns:
            widget.setVisible(was_visible)
        self._saved_value = None
        self._saved_val = None
        self._saved_btns = None
        _activate_widget_layouts(getattr(self._gui, "centralwidget", None))


class _SiteStatusCacheMock:
    """Temporarily reveal the conditional site-cache clear button during ConfDialog tour."""

    def __init__(self, conf_dia: "ConfDialog"):
        self._conf_dia = conf_dia
        self._saved: tuple[bool, bool, bool] | None = None

    def enter(self) -> None:
        if self._saved is not None:
            return
        self._saved = (
            self._conf_dia.siteStatusHbox.isEnabled(),
            not self._conf_dia.siteStatusLine.isHidden(),
            not self._conf_dia.clearSiteStatusBtn.isHidden(),
        )
        self._conf_dia.siteStatusHbox.setEnabled(True)
        self._conf_dia.siteStatusLine.setVisible(True)
        self._conf_dia.clearSiteStatusBtn.setVisible(True)
        _activate_widget_layouts(self._conf_dia)

    def leave(self) -> None:
        if self._saved is None:
            return
        hbox_enabled, line_vis, btn_vis = self._saved
        self._conf_dia.siteStatusLine.setVisible(line_vis)
        self._conf_dia.clearSiteStatusBtn.setVisible(btn_vis)
        self._conf_dia.siteStatusHbox.setEnabled(hbox_enabled)
        self._saved = None
        _activate_widget_layouts(self._conf_dia)


class _AdvExpandMock:
    """Synchronously expand ConfDialog's advanced settings drawer for the tour step, then restore."""

    def __init__(self, conf_dia: "ConfDialog"):
        self._conf_dia = conf_dia
        self._saved: dict[str, typing.Any] | None = None

    def enter(self) -> None:
        if self._saved is not None:
            return
        adv = getattr(self._conf_dia, "_adv_content", None)
        if adv is None or not adv.isHidden():
            return
        sections = list(getattr(adv, "_section_widgets", ()))
        self._saved = {
            "width": self._conf_dia.width(),
            "height": self._conf_dia.height(),
            "expanded_state": bool(getattr(adv, "_expanded_state", False)),
            "completer_min": self._conf_dia.completerEdit.minimumHeight(),
            "completer_max": self._conf_dia.completerEdit.maximumHeight(),
            "btn_text": self._conf_dia.advBtn.text(),
            "btn_checked": self._conf_dia.advBtn.isChecked(),
            "sections": [(w, not w.isHidden(), w.maximumHeight()) for w in sections],
        }
        if hasattr(adv, "set_expanded_immediate"):
            adv.set_expanded_immediate(True)
            _activate_widget_layouts(adv, self._conf_dia)
            return
        self._conf_dia.completerEdit.setMaximumHeight(100)
        for w in sections:
            w.setMaximumHeight(16777215)
            w.setVisible(True)
        adv._expanded_state = True
        adv.setVisible(True)
        self._conf_dia.advBtn.setChecked(True)
        self._conf_dia.advBtn.setText(t("点击隐藏其他设置"))
        _activate_widget_layouts(adv, self._conf_dia)
        if hasattr(self._conf_dia, "_sync_dialog_width"):
            self._conf_dia._sync_dialog_width()
        self._conf_dia.resize(self._conf_dia.width(), self._conf_dia.maximumHeight())
        _activate_widget_layouts(adv, self._conf_dia)

    def leave(self) -> None:
        if self._saved is None:
            return
        adv = getattr(self._conf_dia, "_adv_content", None)
        saved = self._saved
        self._saved = None
        if adv is not None and hasattr(adv, "set_expanded_immediate"):
            adv.set_expanded_immediate(saved["expanded_state"])
            self._conf_dia.completerEdit.setMinimumHeight(saved["completer_min"])
            self._conf_dia.completerEdit.setMaximumHeight(saved["completer_max"])
            self._conf_dia.advBtn.setChecked(saved["btn_checked"])
            self._conf_dia.advBtn.setText(saved["btn_text"])
            if hasattr(self._conf_dia, "_sync_dialog_width"):
                self._conf_dia._sync_dialog_width()
            self._conf_dia.resize(saved["width"], saved["height"])
            _activate_widget_layouts(adv, self._conf_dia)
            return
        if adv is not None:
            for w, was_visible, old_max in saved["sections"]:
                w.setMaximumHeight(old_max)
                w.setVisible(was_visible)
            adv._expanded_state = saved["expanded_state"]
            adv.setVisible(False)
        self._conf_dia.completerEdit.setMaximumHeight(saved["completer_max"])
        self._conf_dia.advBtn.setChecked(saved["btn_checked"])
        self._conf_dia.advBtn.setText(saved["btn_text"])
        if hasattr(self._conf_dia, "_sync_dialog_width"):
            self._conf_dia._sync_dialog_width()
        self._conf_dia.resize(saved["width"], saved["height"])
        _activate_widget_layouts(adv, self._conf_dia)


class _MainSiteLatencyMock:
    """Temporarily display 60ms fast mascot card and its proxy TeachingTip on Tour Step 1."""

    def __init__(self, gui: "SpiderGUI"):
        self._gui = gui
        self._saved: dict[str, typing.Any] | None = None
        self._tip: QWidget | None = None

    @property
    def tip_widget(self) -> QWidget | None:
        if self._tip is not None and isValid(self._tip):
            return self._tip
        return None

    def reposition(self) -> None:
        tip = self.tip_widget
        capsule = getattr(self._gui, "siteLatencyCapsule", None)
        if tip is None or capsule is None or not isValid(capsule) or not capsule.isVisible():
            return
        if hasattr(tip, "view") and isValid(tip.view):
            tip.view.adjustSize()
        tip.adjustSize()
        sz = tip.sizeHint()
        w = max(1, sz.width())
        h = max(1, sz.height())
        cap_bottom = capsule.mapTo(self._gui, QPoint(0, capsule.height()))
        x = cap_bottom.x() + capsule.width() // 2 - w // 2
        max_x = max(8, self._gui.width() - w - 8)
        x = max(8, min(x, max_x))
        y = max(8, cap_bottom.y() - 4)
        tip.setGeometry(x, y, w, h)
        tip.raise_()

    def apply_theme(self) -> None:
        tip = self.tip_widget
        if tip is None:
            return
        from qfluentwidgets import FluentStyleSheet

        if hasattr(tip, "view") and isValid(tip.view):
            FluentStyleSheet.TEACHING_TIP.apply(tip.view)
            tip.view.update()
        tip.update()

    def enter(self) -> None:
        capsule = getattr(self._gui, "siteLatencyCapsule", None)
        if capsule is None or not isValid(capsule):
            return
        if self._saved is None:
            self._saved = {
                "visible": not capsule.isHidden(),
                "generation": int(capsule._generation),
                "site_index": int(capsule._site_index),
                "last_result": capsule._last_result,
                "last_probe_url": capsule._last_probe_url,
                "state": capsule._state,
                "win_height": self._gui.height(),
                "persist_ready": getattr(self._gui, "_persist_ready", False),
            }
            if hasattr(self._gui, "_persist_ready"):
                self._gui._persist_ready = False

        if hasattr(capsule, "_close_tip"):
            capsule._close_tip()
        capsule._generation += 1
        mock_site = max(1, int(self._saved["site_index"] or 0))
        capsule._site_index = mock_site
        capsule._state = "ok"
        from utils.site_latency import LatencyResult

        capsule._last_result = LatencyResult(
            site_index=mock_site,
            target_url="",
            status="ok",
            latency_ms=60,
            via_proxy=True,
        )
        if hasattr(capsule, "_apply_state_icon"):
            capsule._apply_state_icon()
        capsule.setVisible(True)
        _activate_widget_layouts(
            capsule,
            getattr(self._gui, "frame", None),
            getattr(self._gui, "funcGroupBox", None),
            getattr(self._gui, "centralwidget", None),
        )

        if self.tip_widget is None:
            from qfluentwidgets import TeachingTipTailPosition
            from qfluentwidgets.components.widgets.teaching_tip import TeachTipBubble
            from GUI.uic.qfluent.components.flyout_kit import CustomTeachingTip

            controls = list(capsule.create_tip_controls(self._gui, proxy_enabled=True, interactive=False))
            view = CustomTeachingTip.build_view(
                controls,
                isClosable=True,
                tailPosition=TeachingTipTailPosition.TOP,
            )
            bubble = TeachTipBubble(view, TeachingTipTailPosition.TOP, self._gui)
            bubble.setObjectName("CgsTourLatencyTipPreview")
            bubble.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            for child in bubble.findChildren(QWidget):
                child.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            self._tip = bubble

        self.apply_theme()
        self.reposition()
        tip = self.tip_widget
        if tip is not None:
            needed_h = tip.geometry().bottom() + 8
            if self._gui.height() < needed_h:
                target_h = min(needed_h, self._gui.maximumHeight())
                self._gui.resize(self._gui.width(), target_h)
                _activate_widget_layouts(
                    capsule,
                    getattr(self._gui, "frame", None),
                    getattr(self._gui, "funcGroupBox", None),
                    getattr(self._gui, "centralwidget", None),
                )
                self.reposition()
            tip.show()
            tip.raise_()

    def leave(self) -> None:
        if self._tip is not None:
            tip = self._tip
            self._tip = None
            if isValid(tip):
                tip.hide()
                tip.setParent(None)
                tip.deleteLater()
        if self._saved is None:
            return
        saved = self._saved
        self._saved = None
        capsule = getattr(self._gui, "siteLatencyCapsule", None)
        if capsule is not None and isValid(capsule):
            if hasattr(capsule, "_close_tip"):
                capsule._close_tip()
            capsule._generation = saved["generation"] + 1
            capsule._site_index = saved["site_index"]
            capsule._last_result = saved["last_result"]
            capsule._last_probe_url = saved["last_probe_url"]
            capsule._state = saved["state"]
            if hasattr(capsule, "_apply_state_icon"):
                capsule._apply_state_icon()
            capsule.setVisible(saved["visible"])
        if isValid(self._gui):
            if self._gui.height() != saved["win_height"]:
                self._gui.resize(self._gui.width(), saved["win_height"])
            _activate_widget_layouts(
                getattr(self._gui, "frame", None),
                getattr(self._gui, "funcGroupBox", None),
                getattr(self._gui, "centralwidget", None),
            )
            timer = getattr(self._gui, "_geometry_persist_timer", None)
            if timer is not None and timer.isActive():
                timer.stop()
            if hasattr(self._gui, "_persist_ready"):
                self._gui._persist_ready = saved["persist_ready"]


def _main_site_target(gui: "SpiderGUI", latency_mock: _MainSiteLatencyMock | None = None):
    targets: list[typing.Any] = [gui.chooseBox]
    capsule = getattr(gui, "siteLatencyCapsule", None)
    if capsule is not None and isValid(capsule):
        targets.append(capsule)
    if latency_mock is not None:
        latency_mock.reposition()
        if (tip := latency_mock.tip_widget) is not None:
            targets.append(tip)
    return tuple(targets) if len(targets) > 1 else gui.chooseBox


class _SearchSuggestPreviewMock:
    """In-window theme-aware preview of SearchSuggestMenu during Main Window Tour Step 2."""

    MIN_HOST_HEIGHT = 490

    def __init__(self, gui: "SpiderGUI"):
        self._gui = gui
        self._preview: QFrame | None = None
        self._saved: dict[str, typing.Any] | None = None

    @property
    def widget(self) -> QFrame | None:
        if self._preview is not None and isValid(self._preview):
            return self._preview
        return None

    def apply_theme(self) -> None:
        card = self.widget
        if card is None:
            return
        dark = isDarkTheme()
        bg = "#2b2d33" if dark else "#fcfcfd"
        border = "rgba(255, 255, 255, 0.16)" if dark else "rgba(15, 23, 42, 0.15)"
        divider = "rgba(255, 255, 255, 0.10)" if dark else "rgba(15, 23, 42, 0.10)"
        text_fg = "#f3f4f6" if dark else "#111827"
        muted_fg = "#9ca3af" if dark else "#64748b"
        accent = "#60a5fa" if dark else "#2563eb"
        active_row_bg = "rgba(59, 130, 246, 0.22)" if dark else "rgba(37, 99, 235, 0.10)"
        badge_bg = "rgba(148, 163, 184, 0.18)" if dark else "rgba(15, 23, 42, 0.06)"
        card.setStyleSheet(
            f"QFrame#CgsTourSearchSuggestPreview {{"
            f"  background: {bg}; border: 1px solid {border}; border-radius: 9px;"
            f"}}"
            f"QFrame#CgsTourSuggestDivider {{ background: {divider}; }}"
            f"QLabel#CgsTourSuggestTabActive {{"
            f"  color: {text_fg}; font-size: 12px; font-weight: 700;"
            f"  border-bottom: 2px solid {accent}; padding: 2px 4px 4px 4px;"
            f"}}"
            f"QLabel#CgsTourSuggestTabMuted {{"
            f"  color: {muted_fg}; font-size: 12px; padding: 2px 4px 4px 4px;"
            f"}}"
            f"QLabel#CgsTourSuggestHintBadge {{"
            f"  color: {muted_fg}; background: {badge_bg}; border-radius: 4px;"
            f"  font-size: 10.5px; padding: 2px 6px;"
            f"}}"
            f"QFrame#CgsTourSuggestRowActive {{"
            f"  background: {active_row_bg}; border-radius: 6px;"
            f"}}"
            f"QLabel#CgsTourSuggestRowText {{ color: {text_fg}; font-size: 12.5px; }}"
            f"QLabel#CgsTourSuggestRowBadge {{ color: {muted_fg}; font-size: 11px; }}"
            f"QLabel#CgsTourSuggestRowClose {{ color: {muted_fg}; font-size: 12px; padding: 0 3px; }}"
        )
        card.update()

    def _position_card(self, card: QFrame) -> None:
        searchinput = getattr(self._gui, "searchinput", None)
        if searchinput is None or not isValid(searchinput):
            return
        anchor = searchinput.mapTo(self._gui, QPoint(0, 0))
        max_w = max(260, self._gui.width() - anchor.x() - 16)
        w = min(max_w, max(320, searchinput.width()))
        card.setFixedWidth(w)
        card.adjustSize()
        h = card.sizeHint().height()
        x = max(8, anchor.x())
        # Place directly above searchinput (mirrors SearchSuggestMenu pull-up when input is at bottom)
        y_above = anchor.y() - h - 4
        y_below = anchor.y() + searchinput.height() + 4
        if y_above >= 16:
            y = y_above
        elif y_below + h <= self._gui.height() - 12:
            y = y_below
        else:
            y = max(12, min(y_above, self._gui.height() - h - 12))
        card.setGeometry(x, y, w, h)

    def enter(self) -> None:
        searchinput = getattr(self._gui, "searchinput", None)
        if searchinput is None or not isValid(searchinput):
            return
        if self._saved is None:
            self._saved = {
                "win_height": self._gui.height(),
                "persist_ready": getattr(self._gui, "_persist_ready", False),
            }
            if hasattr(self._gui, "_persist_ready"):
                self._gui._persist_ready = False

        if self._preview is not None and isValid(self._preview):
            self.apply_theme()
            self._position_card(self._preview)
            self._preview.show()
            return

        card = QFrame(self._gui)
        card.setObjectName("CgsTourSearchSuggestPreview")
        card.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        vbox = QVBoxLayout(card)
        vbox.setContentsMargins(8, 6, 8, 7)
        vbox.setSpacing(4)

        pivot_row = QHBoxLayout()
        pivot_row.setContentsMargins(4, 0, 4, 0)
        pivot_row.setSpacing(14)
        hist_tab = QLabel(t("搜索历史"), card)
        hist_tab.setObjectName("CgsTourSuggestTabActive")
        preset_tab = QLabel(t("搜索预设"), card)
        preset_tab.setObjectName("CgsTourSuggestTabMuted")
        pivot_row.addWidget(hist_tab)
        pivot_row.addWidget(preset_tab)
        pivot_row.addStretch(1)
        vbox.addLayout(pivot_row)

        divider = QFrame(card)
        divider.setObjectName("CgsTourSuggestDivider")
        divider.setFixedHeight(1)
        vbox.addWidget(divider)

        samples = (
            ("C108", "wnacg"),
            (t("コタコさん"), "wnacg"),
            (t("单行本合集"), "wnacg"),
        )
        for idx, (term, badge) in enumerate(samples):
            row = QFrame(card)
            if idx == 0:
                row.setObjectName("CgsTourSuggestRowActive")
            hbox = QHBoxLayout(row)
            hbox.setContentsMargins(8, 4, 8, 4)
            hbox.setSpacing(8)
            lbl = BodyLabel(term, row)
            lbl.setObjectName("CgsTourSuggestRowText")
            badge_lbl = CaptionLabel(badge, row)
            badge_lbl.setObjectName("CgsTourSuggestRowBadge")
            close_lbl = QLabel("×", row)
            close_lbl.setObjectName("CgsTourSuggestRowClose")
            hbox.addWidget(lbl, 1, Qt.AlignmentFlag.AlignVCenter)
            hbox.addWidget(badge_lbl, 0, Qt.AlignmentFlag.AlignVCenter)
            hbox.addWidget(close_lbl, 0, Qt.AlignmentFlag.AlignVCenter)
            vbox.addWidget(row)

        self._preview = card
        self.apply_theme()
        if self._gui.height() < self.MIN_HOST_HEIGHT:
            target_h = min(self.MIN_HOST_HEIGHT, self._gui.maximumHeight())
            self._gui.resize(self._gui.width(), target_h)
            _activate_widget_layouts(
                getattr(self._gui, "frame", None),
                getattr(self._gui, "funcGroupBox", None),
                getattr(self._gui, "centralwidget", None),
            )
        self._position_card(card)
        card.show()

    def leave(self) -> None:
        if self._preview is not None:
            card = self._preview
            self._preview = None
            if isValid(card):
                card.hide()
                card.deleteLater()
        if self._saved is None:
            return
        saved = self._saved
        self._saved = None
        if isValid(self._gui):
            if self._gui.height() != saved["win_height"]:
                self._gui.resize(self._gui.width(), saved["win_height"])
            _activate_widget_layouts(
                getattr(self._gui, "frame", None),
                getattr(self._gui, "funcGroupBox", None),
                getattr(self._gui, "centralwidget", None),
            )
            timer = getattr(self._gui, "_geometry_persist_timer", None)
            if timer is not None and timer.isActive():
                timer.stop()
            if hasattr(self._gui, "_persist_ready"):
                self._gui._persist_ready = saved["persist_ready"]


def _main_search_target(gui: "SpiderGUI", suggest_mock: _SearchSuggestPreviewMock | None = None):
    targets: list[typing.Any] = [gui.searchinput]
    if suggest_mock is not None and suggest_mock.widget is not None:
        targets.append(suggest_mock.widget)
    return tuple(targets)


def _main_site_tools_target(gui: "SpiderGUI"):
    return tuple(
        widget
        for attr in _SiteToolsMock.ATTRS
        if (widget := getattr(gui, attr, None)) is not None and widget.isVisible()
    )


def _main_progress_target(gui: "SpiderGUI"):
    targets = [gui.progressBar]
    for attr in _ProgressBarMock.ATTRS:
        widget = getattr(gui, attr, None)
        if widget is not None and widget.isVisible():
            targets.append(widget)
    return tuple(targets)


class _MockTaskCard(QFrame):
    """Lightweight preview card mirroring ``ProgressClass`` buttons and progress overlay."""

    COVER_HEIGHT = 110
    COVER_WIDTH = 130
    ACTION_SIZE = 18
    BADGE_MARGIN = 4
    BADGE_SPACING = 3
    PAGE_BADGE_STYLE = (
        "background: rgba(0, 0, 0, 0.6);"
        "color: white;"
        "font-size: 9pt;"
        "padding: 1px 4px;"
        "border-radius: 3px;"
    )

    def __init__(
        self,
        parent,
        *,
        title: str,
        pages: int,
        percent: int,
        cover_res: str,
        show_share: bool,
        state_text: str = "",
        show_menu: bool = False,
    ):
        super().__init__(parent)
        self.setObjectName("CgsTourMockTaskCard")
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        layout = VBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.setSpacing(6)

        self.cover_label = ImageLabel(self)
        self.cover_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        cover_qss = "ImageLabel { background: rgba(128, 128, 128, 0.12); border-radius: 4px; }"
        setCustomStyleSheet(self.cover_label, cover_qss, cover_qss)
        pm = QPixmap(cover_res)
        if not pm.isNull():
            self.cover_label.setImage(pm)
        self.cover_label.setFixedSize(self.COVER_WIDTH, self.COVER_HEIGHT)

        self.folder_btn = TransparentToolButton(FIF.FOLDER.icon(Theme.DARK), self.cover_label)
        self.link_btn = TransparentToolButton(FIF.LINK.icon(Theme.DARK), self.cover_label)
        self.reader_btn = TransparentToolButton(FIF.LIBRARY.icon(Theme.DARK), self.cover_label)
        self.menu_btn = TransparentToolButton(FIF.MORE.icon(Theme.DARK), self.cover_label)
        self.share_btn = TransparentToggleToolButton(CgsIcon.MAIN_ADD, self.cover_label)
        for btn in (self.folder_btn, self.link_btn, self.reader_btn, self.menu_btn, self.share_btn):
            btn.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            btn.setFixedSize(self.ACTION_SIZE, self.ACTION_SIZE)
            btn.setIconSize(QSize(12, 12))
        pill_qss = "TransparentToolButton { background: rgba(20, 20, 20, 0.55); border-radius: 3px; }"
        for btn in (self.folder_btn, self.link_btn, self.reader_btn, self.menu_btn):
            setCustomStyleSheet(btn, pill_qss, pill_qss)
        self.share_btn.setVisible(show_share)
        self.reader_btn.setVisible(show_share)
        self.menu_btn.setVisible(show_menu)
        if show_share:
            self.share_btn.setChecked(True)

        self.page_badge = QLabel(f"{pages}P", self.cover_label)
        self.page_badge.setStyleSheet(self.PAGE_BADGE_STYLE)
        self.page_badge.adjustSize()

        self.state_badge = QLabel(state_text, self.cover_label)
        self.state_badge.setStyleSheet(self.PAGE_BADGE_STYLE)
        self.state_badge.setVisible(bool(state_text))
        if state_text:
            self.state_badge.adjustSize()

        self.progress_bar = ProgressBar(self.cover_label)
        self.progress_bar.setTextVisible(False)
        self.progress_bar.setFixedHeight(4)
        self.progress_bar.setValue(percent)
        if hasattr(self.progress_bar, "setVal"):
            self.progress_bar.setVal(percent)
        if percent >= 100:
            self.progress_bar.setCustomBarColor(light="#00ff00", dark="#00cc00")

        self.title_label = CaptionLabel(title, self)
        self.title_label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.title_label.setWordWrap(False)

        layout.addWidget(self.cover_label)
        layout.addWidget(self.title_label)
        self.setFixedWidth(self.COVER_WIDTH + 8)

        bar_y = self.COVER_HEIGHT - 4
        self.progress_bar.setGeometry(0, bar_y, self.COVER_WIDTH, 4)
        badge_y = max(self.BADGE_MARGIN, bar_y - self.page_badge.height() - self.BADGE_SPACING)
        curr_x = self.BADGE_MARGIN
        for w in (self.folder_btn, self.link_btn, self.page_badge):
            w.move(curr_x, badge_y)
            curr_x += w.width() + self.BADGE_SPACING
        if state_text:
            state_y = max(self.BADGE_MARGIN, badge_y - self.state_badge.height() - self.BADGE_SPACING)
            self.state_badge.move(self.BADGE_MARGIN, state_y)
        self.share_btn.move(self.BADGE_MARGIN, self.BADGE_MARGIN)
        reader_x = self.BADGE_MARGIN + (self.ACTION_SIZE + self.BADGE_SPACING if show_share else 0)
        self.reader_btn.move(reader_x, self.BADGE_MARGIN)
        self.menu_btn.move(self.COVER_WIDTH - self.ACTION_SIZE - self.BADGE_MARGIN, self.BADGE_MARGIN)
        self.progress_bar.raise_()
        if show_share:
            self.share_btn.raise_()
            self.reader_btn.raise_()
        if show_menu:
            self.menu_btn.raise_()
        if state_text:
            self.state_badge.raise_()


class _TaskPanelMock:
    """Temporarily expand the task board with 3 sample cards during the final main-window step."""

    PANEL_HEIGHT = 154

    def __init__(self, gui: "SpiderGUI"):
        self._gui = gui
        self._saved: dict[str, typing.Any] | None = None
        self._mock_cards: list[_MockTaskCard] = []

    def enter(self) -> None:
        if self._saved is not None:
            return
        scroll_area = getattr(self._gui, "scroll_area", None)
        flow_layout = getattr(self._gui, "flow_layout", None)
        scroll_content = getattr(self._gui, "scroll_content", None)
        if scroll_area is None or flow_layout is None or scroll_content is None:
            return

        bar = self._gui.progressBar
        expand_btn = getattr(self._gui, "expandBtn", None)
        self._saved = {
            "win_height": self._gui.height(),
            "persist_ready": getattr(self._gui, "_persist_ready", False),
            "scroll_visible": not scroll_area.isHidden(),
            "scroll_min_h": scroll_area.minimumHeight(),
            "scroll_max_h": scroll_area.maximumHeight(),
            "bar_value": int(bar.value()),
            "bar_val": float(getattr(bar, "val", bar.value())),
            "expand_visible": None if expand_btn is None else (not expand_btn.isHidden()),
        }
        # Suppress mainWindowRect persistence during temporary tour expansion
        if hasattr(self._gui, "_persist_ready"):
            self._gui._persist_ready = False

        if self._saved["bar_value"] <= 0:
            bar.setValue(65)
            if hasattr(bar, "setVal"):
                bar.setVal(65)
        if expand_btn is not None:
            expand_btn.setVisible(True)

        task_mgr = getattr(self._gui, "task_mgr", None)
        has_grouped_sections = bool(getattr(task_mgr, "sections", ()))
        if flow_layout.count() == 0 and not has_grouped_sections:
            rate_limited = t("限流重试中")
            samples = (
                (t("示例本子 · 已完成"), 24, 100, ":/teach.png", True, "", False),
                (t("示例连载 · 第 12 话"), 36, 68, ":/ags/guide.png", False, rate_limited, True),
                (t("示例画集 · 精选"), 18, 30, ":/CGS-logo.png", False, "", False),
            )
            for title, pages, pct, cover_res, show_share, state_text, show_menu in samples:
                card = _MockTaskCard(
                    scroll_content,
                    title=title,
                    pages=pages,
                    percent=pct,
                    cover_res=cover_res,
                    show_share=show_share,
                    state_text=state_text,
                    show_menu=show_menu,
                )
                flow_layout.addWidget(card)
                card.show()
                self._mock_cards.append(card)

        scroll_area.setMinimumHeight(self.PANEL_HEIGHT)
        scroll_area.setMaximumHeight(self.PANEL_HEIGHT + 12)
        scroll_area.setVisible(True)
        if not self._saved["scroll_visible"]:
            target_h = min(self._saved["win_height"] + self.PANEL_HEIGHT + 10, self._gui.maximumHeight())
            self._gui.resize(self._gui.width(), target_h)
        _activate_widget_layouts(scroll_content, scroll_area, getattr(self._gui, "centralwidget", None))

    def leave(self) -> None:
        if self._saved is None:
            return
        saved = self._saved
        self._saved = None
        scroll_area = getattr(self._gui, "scroll_area", None)
        flow_layout = getattr(self._gui, "flow_layout", None)
        scroll_content = getattr(self._gui, "scroll_content", None)

        for card in self._mock_cards:
            if flow_layout is not None:
                flow_layout.removeWidget(card)
            if isValid(card):
                card.hide()
                card.deleteLater()
        self._mock_cards.clear()

        if scroll_area is not None:
            scroll_area.setMinimumHeight(saved["scroll_min_h"])
            scroll_area.setMaximumHeight(saved["scroll_max_h"])
            scroll_area.setVisible(saved["scroll_visible"])

        bar = self._gui.progressBar
        bar.setValue(saved["bar_value"])
        if hasattr(bar, "setVal"):
            bar.setVal(saved["bar_val"])
        expand_btn = getattr(self._gui, "expandBtn", None)
        if expand_btn is not None and saved["expand_visible"] is not None:
            expand_btn.setVisible(saved["expand_visible"])

        if not saved["scroll_visible"]:
            self._gui.resize(self._gui.width(), saved["win_height"])
        _activate_widget_layouts(scroll_content, scroll_area, getattr(self._gui, "centralwidget", None))

        timer = getattr(self._gui, "_geometry_persist_timer", None)
        if timer is not None and timer.isActive():
            timer.stop()
        if hasattr(self._gui, "_persist_ready"):
            self._gui._persist_ready = saved["persist_ready"]


class _CompactHeaderTourGuard:
    """Temporarily expand MainWindow height during tour when compactHeader=True."""

    MIN_TOUR_HEIGHT = 360

    def __init__(self, gui: "SpiderGUI"):
        self._gui = gui
        self._saved: dict[str, typing.Any] | None = None
        self._pending_restore = False

    def ensure_expanded(self) -> None:
        self._pending_restore = False
        if not isValid(self._gui) or self._gui.height() >= self.MIN_TOUR_HEIGHT:
            return
        if self._saved is None:
            show_area = getattr(self._gui, "showArea", None)
            self._saved = {
                "min_size": self._gui.minimumSize(),
                "height": self._gui.height(),
                "show_area_visible": None if show_area is None else (not show_area.isHidden()),
                "persist_ready": getattr(self._gui, "_persist_ready", False),
            }
            if hasattr(self._gui, "_persist_ready"):
                self._gui._persist_ready = False
            if show_area is not None and show_area.isHidden():
                show_area.setVisible(True)
            min_sz = self._gui.minimumSize()
            target_h = min(self.MIN_TOUR_HEIGHT, self._gui.maximumHeight())
            if min_sz.height() > target_h:
                self._gui.setMinimumSize(min_sz.width(), target_h)
            self._gui.resize(self._gui.width(), target_h)
            _activate_widget_layouts(
                getattr(self._gui, "frame", None),
                getattr(self._gui, "funcGroupBox", None),
                getattr(self._gui, "centralwidget", None),
            )

    def _restore_now(self) -> None:
        if self._saved is None:
            return
        saved = self._saved
        self._saved = None
        self._pending_restore = False
        if isValid(self._gui):
            show_area = getattr(self._gui, "showArea", None)
            if show_area is not None and saved["show_area_visible"] is not None:
                show_area.setVisible(saved["show_area_visible"])
            self._gui.setMinimumSize(saved["min_size"])
            self._gui.resize(self._gui.width(), saved["height"])
            _activate_widget_layouts(
                getattr(self._gui, "frame", None),
                getattr(self._gui, "funcGroupBox", None),
                getattr(self._gui, "centralwidget", None),
            )
            timer = getattr(self._gui, "_geometry_persist_timer", None)
            if timer is not None and timer.isActive():
                timer.stop()
            if hasattr(self._gui, "_persist_ready"):
                self._gui._persist_ready = saved["persist_ready"]

    def _flush_deferred_restore(self) -> None:
        if self._pending_restore:
            self._restore_now()

    def maybe_restore(self) -> None:
        if self._saved is None:
            return
        overlay = getattr(self._gui, "_tour_overlay", None)
        if overlay is not None and isValid(overlay):
            if overlay.is_running:
                return
            self._restore_now()
            return
        self._pending_restore = True
        from GUI.core.timer import safe_single_shot
        safe_single_shot(0, self._flush_deferred_restore)


def build_main_tour_steps(gui: "SpiderGUI") -> list[TourStep]:
    """Build the 8-step SpiderGUI main-window tour with live mock previews for conditional chrome."""
    compact_guard = _CompactHeaderTourGuard(gui)
    latency_mock = _MainSiteLatencyMock(gui)
    suggest_mock = _SearchSuggestPreviewMock(gui)
    site_tools_mock = _SiteToolsMock(gui)
    page_frame_mock = _PageFrameMock(gui)
    progress_mock = _ProgressBarMock(gui)
    task_panel_mock = _TaskPanelMock(gui)

    def _wrap_enter(fn=None):
        def _run():
            compact_guard.ensure_expanded()
            if fn is not None:
                fn()
        return _run

    def _wrap_leave(fn=None):
        def _run():
            if fn is not None:
                fn()
            compact_guard.maybe_restore()
        return _run

    return [
        TourStep(
            step_id="main_site",
            icon=FIF.GLOBE,
            title=t("选择漫画站点与测速胶囊"),
            body=t(
                "+ 先在这里选择目标漫画站，选定后会自动检测网络环境并在右侧亮出延迟胶囊\n"
                "+ 点测速胶囊弹出测速卡片，可一键切换直连 / 代理或重测；悬停搜索框时底部状态栏会提示该站搜索语法\n"
                "+ 换站前需先点最右工具栏底部重置按钮解锁，常用站点可在配置「选站显隐」精简"
            ),
            preferred_placement="top",
            on_enter=_wrap_enter(latency_mock.enter),
            on_leave=_wrap_leave(latency_mock.leave),
            on_theme_changed=latency_mock.apply_theme,
            target_resolver=lambda: _main_site_target(gui, latency_mock),
        ),
        TourStep(
            step_id="main_search",
            icon=FIF.SEARCH,
            title=t("搜索、实时联想与右键收藏"),
            body=t(
                "+ 选站后左键点击或输入即弹出联想面板，可在「搜索历史」与「搜索预设（含语法速查）」间切换\n"
                "+ 输入后按回车，或点右侧出现的「搜索并预览」按钮打开结果页\n"
                "+ 选站后在搜索框内右键，可选择「拉取线上收藏」"
            ),
            preferred_placement="top",
            on_enter=_wrap_enter(suggest_mock.enter),
            on_leave=_wrap_leave(suggest_mock.leave),
            on_theme_changed=suggest_mock.apply_theme,
            target_resolver=lambda: _main_search_target(gui, suggest_mock),
        ),
        TourStep(
            step_id="main_site_tools",
            icon=FIF.DEVELOPER_TOOLS,
            title=t("站点专属工具按钮（按需出现）"),
            body=t(
                "+ 此处图标仅在对应站点按需出现（当前为演示预览）\n"
                "+ 登录 / 域名管理：支持账号或无代理换域的站点出现（如 JM、WNACG）\n"
                "+ 绿「聚合搜」/ 橙「剪贴板」/ 紫「Hitomi」：选中对应支持站点时自动亮出"
            ),
            preferred_placement="top",
            on_enter=_wrap_enter(site_tools_mock.enter),
            on_leave=_wrap_leave(site_tools_mock.leave),
            target_resolver=lambda: _main_site_tools_target(gui),
        ),
        TourStep(
            step_id="main_page",
            icon=FIF.PAGE_RIGHT,
            title=t("翻页与快捷跳页"),
            body=t(
                "+ 搜索出结果后可用这里翻页，或输入页码直达指定页\n"
                "+ 全局快捷键 Ctrl+, 上一页、Ctrl+. 下一页，预览窗内同样生效\n"
                "+ 在内置预览页右键，还能切换「订阅选择模式」批量追更"
            ),
            preferred_placement="top",
            on_enter=_wrap_enter(page_frame_mock.enter),
            on_leave=_wrap_leave(page_frame_mock.leave),
            target_resolver=lambda: gui.pageFrame,
        ),
        TourStep(
            step_id="main_workspace",
            icon=FIF.APPLICATION,
            title=t("扩展工具工作区"),
            body=t(
                "+ 点这里打开工具工作区，集中管理 recordTool、订阅追更与 WebDAV 推送\n"
                "+ 切到 addons 页可一键联动 redViewer、acggr、以图搜源（R18 站点）或添加自定义工具\n"
                "+ 聚合搜索、Hitomi 标签筛选等进阶工具会按所选站点自动挂载"
            ),
            preferred_placement="top",
            on_enter=_wrap_enter(),
            on_leave=_wrap_leave(),
            target_resolver=lambda: gui.toolBtn,
        ),
        TourStep(
            step_id="main_toolbar",
            icon=FIF.SETTING,
            title=t("目录、配置与重置"),
            body=t(
                "+ 从上到下依次是：打开下载目录、全局配置、重置搜索并换站\n"
                "+ 代理、DoH、Cookies、.cbz 与暗黑主题都在配置窗搞定\n"
                "+ 改完配置或换站前，点最下方重置按钮即可重新开始"
            ),
            preferred_placement="left",
            on_enter=_wrap_enter(),
            on_leave=_wrap_leave(),
            target_resolver=lambda: gui.toolWidget,
        ),
        TourStep(
            step_id="main_progress",
            icon=FIF.DOWNLOAD,
            title=t("下载进度与快捷操作"),
            body=t(
                "+ 开始下载后进度条实时推进，左侧展开图标（⤢）可展开下方任务板\n"
                "+ 右侧依次为：分享（勾选已完成卡片「+」后出现）、创可贴「补漏页」、扫帚「清空」"
            ),
            preferred_placement="top",
            on_enter=_wrap_enter(progress_mock.enter),
            on_leave=_wrap_leave(progress_mock.leave),
            target_resolver=lambda: _main_progress_target(gui),
        ),
        TourStep(
            step_id="main_task_panel",
            icon=FIF.TILES,
            title=t("任务板与卡片快捷操作"),
            body=t(
                "+ 展开任务板后每张卡片独立显示封面、页数、限流/重试状态徽标与实时进度（绿条即完成）\n"
                "+ 封面左下常驻本地目录与源站按钮，完成后左上可现「+」分享与阅读器直达，悬停右上「…」开队列菜单\n"
                "+ 配置窗支持切换「任务面板按站点分组」，随时可在「使用手册」下拉菜单回放指引"
            ),
            preferred_placement="top",
            on_enter=_wrap_enter(task_panel_mock.enter),
            on_leave=_wrap_leave(task_panel_mock.leave),
            target_resolver=lambda: gui.scroll_area,
        ),
    ]


class _DescFlyoutPreviewMock:
    """Render an in-window preview of descBtn's expanded replay menu during the final tour step."""

    def __init__(self, conf_dia: "ConfDialog"):
        self._conf_dia = conf_dia
        self._preview: QFrame | None = None

    @property
    def widget(self) -> QFrame | None:
        if self._preview is not None and isValid(self._preview):
            return self._preview
        return None

    def apply_theme(self) -> None:
        card = self.widget
        if card is None:
            return
        dark = isDarkTheme()
        bg = "#2c2c30" if dark else "#fcfcfd"
        border = "rgba(255, 255, 255, 0.14)" if dark else "rgba(15, 23, 42, 0.14)"
        text_color = "#f3f4f6" if dark else "#111827"
        hover_bg = "rgba(255, 255, 255, 0.08)" if dark else "rgba(15, 23, 42, 0.05)"
        card.setStyleSheet(
            f"QFrame#CgsTourDescFlyoutPreview {{"
            f"  background: {bg}; border: 1px solid {border}; border-radius: 8px;"
            f"}}"
            f"QFrame#CgsTourDescFlyoutRow {{"
            f"  background: {hover_bg}; border-radius: 5px;"
            f"}}"
            f"QLabel#CgsTourDescFlyoutLabel {{ color: {text_color}; font-size: 11px; }}"
        )
        card.update()

    def enter(self) -> None:
        if self._preview is not None and isValid(self._preview):
            self.apply_theme()
            return
        card = QFrame(self._conf_dia)
        card.setObjectName("CgsTourDescFlyoutPreview")
        card.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        vbox = QVBoxLayout(card)
        vbox.setContentsMargins(3, 4, 3, 4)
        vbox.setSpacing(2)
        for idx, (ico, text) in enumerate((
            (FIF.HOME, t("回放指引 · 主界面")),
            (FIF.SETTING, t("回放指引 · 配置窗")),
            (FIF.GLOBE, t("回放指引 · 预览窗")),
            (FIF.APPLICATION, t("回放指引 · 工具箱")),
        )):
            row = QFrame(card)
            if idx == 0:
                row.setObjectName("CgsTourDescFlyoutRow")
            hbox = QHBoxLayout(row)
            hbox.setContentsMargins(4, 3, 5, 3)
            hbox.setSpacing(4)
            ic = IconWidget(ico, row)
            ic.setFixedSize(11, 11)
            lbl = BodyLabel(text, row)
            lbl.setObjectName("CgsTourDescFlyoutLabel")
            hbox.addWidget(ic, 0, Qt.AlignmentFlag.AlignVCenter)
            hbox.addWidget(lbl, 1, Qt.AlignmentFlag.AlignVCenter)
            vbox.addWidget(row)
        self._preview = card
        self.apply_theme()
        card.adjustSize()
        anchor = self._conf_dia.descBtn.mapTo(self._conf_dia, QPoint(0, 0))
        w = max(card.sizeHint().width(), self._conf_dia.descBtn.width())
        h = card.sizeHint().height()
        x = max(8, anchor.x())
        y = max(8, anchor.y() - h - 4)
        card.setGeometry(x, y, w, h)
        card.show()

    def leave(self) -> None:
        if self._preview is None:
            return
        card = self._preview
        self._preview = None
        if isValid(card):
            card.hide()
            card.deleteLater()


def build_conf_tour_steps(conf_dia: "ConfDialog") -> list[TourStep]:
    """Build the 6-step ConfDialog tour ending on descBtn's expanded replay-guide menu."""
    cache_mock = _SiteStatusCacheMock(conf_dia)
    adv_mock = _AdvExpandMock(conf_dia)
    flyout_mock = _DescFlyoutPreviewMock(conf_dia)
    return [
        TourStep(
            step_id="conf_log_doh",
            icon=FIF.DOCUMENT,
            title=t("日志目录与 DoH 防污染"),
            body=t(
                "+ 左侧文档图标直达本地 log 目录，排查报错时先点它找 GUI.log\n"
                "+ 右侧 DoH 按钮可配加密 DNS，解决部分站点域名污染打不开"
            ),
            preferred_placement="left",
            target_resolver=lambda: (conf_dia.logPathBtn, conf_dia.dohBtn),
        ),
        TourStep(
            step_id="conf_quick_toggles",
            icon=FIF.FILTER,
            title=t("常用功能开关与状态缓存"),
            body=t(
                "+ 漏斗「去重」跳过已下载；旗帜「增加标识」附加 ID 防重名\n"
                "+ 月亮「暗黑主题」即时切换深浅色并自动记忆\n"
                "+ 站点命中 6 小时缓存时右侧会出现扫帚图标，点它清缓存重测"
            ),
            preferred_placement="left",
            on_enter=cache_mock.enter,
            on_leave=cache_mock.leave,
            target_resolver=lambda: (
                conf_dia.isDeduplicate,
                conf_dia.addUuid,
                conf_dia.darkTheme,
                conf_dia.clearSiteStatusBtn,
            ),
        ),
        TourStep(
            step_id="conf_post_clip",
            icon=FIF.FOLDER_ADD,
            title=t("后处理打包与剪贴板批量"),
            body=t(
                "+ 「后处理」选 .cbz 后下载完成自动打包，适配 Komga / Kavita 阅读器\n"
                "+ 绑定 Ditto / Maccy 剪贴板库后，可把复制的车号或链接批量读入"
            ),
            preferred_placement="bottom",
            target_resolver=lambda: (
                conf_dia.dledHandleLabel,
                conf_dia.dledHandleBox,
                conf_dia.clipDbBtn,
                conf_dia.clip_read_numEdit,
            ),
        ),
        TourStep(
            step_id="conf_adv",
            icon=FIF.MORE,
            title=t("其他设置（Cookies / 格式转换 / 偏好开关）"),
            body=t(
                "+ 上两栏支持 Cookies 诊断弹窗、映射与标题重映射规则；中间行设语言、PyPI 源与图片压缩（WebP/AVIF）\n"
                "+ 底部 6 宫格可切：跳过开发版、展示拷贝单行本、坏图跳过、生成 ComicInfo.xml、紧凑悬浮舱与按站点分组"
            ),
            preferred_placement="top",
            on_enter=adv_mock.enter,
            on_leave=adv_mock.leave,
            target_resolver=lambda: conf_dia._adv_content,
        ),
        TourStep(
            step_id="conf_bottom",
            icon=FIF.VIEW,
            title=t("选站显隐、服务模式与自动保存"),
            body=t(
                "+ 「选站显隐」可隐藏不常用的站；「CGS Server」一键切到后台托盘模式\n"
                "+ 所有配置项修改后自动保存生效，无需手动点击保存"
            ),
            preferred_placement="top",
            target_resolver=lambda: (conf_dia.siteChoiceBtn, conf_dia.serverModeBtn),
        ),
        TourStep(
            step_id="conf_guide_replay",
            icon=FIF.HELP,
            title=t("随时回放指引"),
            body=t(
                "+ 点「使用手册」主按钮可直达在线文档\n"
                "+ 点右侧小箭头展开菜单，随时重播主界面/配置/预览/工具箱教程"
            ),
            preferred_placement="right",
            on_enter=flyout_mock.enter,
            on_leave=flyout_mock.leave,
            on_theme_changed=flyout_mock.apply_theme,
            target_resolver=lambda: (
                (conf_dia.descBtn, flyout_mock.widget)
                if flyout_mock.widget is not None
                else conf_dia.descBtn
            ),
        ),
    ]


def _local_asset_url(rel_path: str) -> str:
    return QUrl.fromLocalFile(str(ori_path.joinpath(rel_path))).toString()


def _build_domain_rclick_demo_html(dark: bool) -> str:
    if dark:
        bg = "linear-gradient(135deg, #0b1120 0%, #111827 65%, #1e1b4b 100%)"
        card_bg = "rgba(15, 23, 42, 0.92)"
        card_border = "rgba(148, 163, 184, 0.22)"
        title_fg = "#f8fafc"
        sub_fg = "#94a3b8"
        row_bg = "rgba(30, 41, 59, 0.72)"
        row_fg = "#e2e8f0"
        sel_bg = "#2563eb"
        sel_fg = "#ffffff"
        badge_bg = "rgba(99, 102, 241, 0.22)"
        badge_fg = "#c7d2fe"
        hint_fg = "#94a3b8"
    else:
        bg = "linear-gradient(135deg, #f8fafc 0%, #eef2ff 65%, #fff7ed 100%)"
        card_bg = "rgba(255, 255, 255, 0.95)"
        card_border = "rgba(15, 23, 42, 0.12)"
        title_fg = "#0f172a"
        sub_fg = "#475569"
        row_bg = "#f1f5f9"
        row_fg = "#1e293b"
        sel_bg = "#2563eb"
        sel_fg = "#ffffff"
        badge_bg = "rgba(79, 70, 229, 0.10)"
        badge_fg = "#4338ca"
        hint_fg = "#64748b"

    html_lang = get_language().replace("_", "-")
    doc_title = t("发布页域名演示")
    badge_text = t("发布页演示 · 内地域名列表")
    heading_text = t("最新可用内地域名")
    sub_text = t(
        "以下为演示用的发布页内容，实际请按当前站点的发布页为准："
    )
    line1_tag = t("线路 1")
    line2_tag = t("线路 2")
    backup_tag = t("备用线路")
    hint_text = t(
        "鼠标拖选蓝色区域中的 1 个或多个域名，"
        "再点鼠标右键触发批量测速。"
    )

    return f"""<!doctype html>
<html lang="{html_lang}">
<head>
<meta charset="utf-8">
<title>{doc_title}</title>
<style>
*{{margin:0;padding:0;box-sizing:border-box}}
body{{
  min-height:100vh;background:{bg};
  font-family:"Microsoft YaHei UI","Segoe UI",sans-serif;
  padding:46px 0 0 38px;color:{title_fg};
}}
.pub-card{{
  width:416px;padding:20px 22px;border-radius:16px;
  background:{card_bg};border:1px solid {card_border};
  box-shadow:0 18px 40px rgba(15,23,42,0.16);
}}
.pub-badge{{
  display:inline-block;padding:3px 10px;border-radius:999px;
  background:{badge_bg};color:{badge_fg};
  font-size:12px;font-weight:700;margin-bottom:10px;
}}
.pub-title{{font-size:18px;font-weight:700;margin-bottom:6px;}}
.pub-sub{{font-size:12.5px;color:{sub_fg};margin-bottom:14px;line-height:1.5;}}
.domain-list{{display:flex;flex-direction:column;gap:8px;}}
.domain-row{{
  padding:8px 12px;border-radius:8px;background:{row_bg};color:{row_fg};
  font-family:Consolas,"Cascadia Code",monospace;font-size:13.5px;
  display:flex;align-items:center;justify-content:space-between;
}}
.domain-row .selected-text{{
  background:{sel_bg};color:{sel_fg};padding:2px 6px;border-radius:4px;
  font-weight:600;letter-spacing:0.2px;
}}
.domain-tag{{font-size:11px;color:{sub_fg};font-family:"Microsoft YaHei UI",sans-serif;}}
.pub-hint{{margin-top:14px;font-size:12px;color:{hint_fg};line-height:1.45;}}
</style>
</head>
<body>
  <section class="pub-card">
    <span class="pub-badge">{badge_text}</span>
    <h2 class="pub-title">{heading_text}</h2>
    <p class="pub-sub">{sub_text}</p>
    <div class="domain-list">
      <div class="domain-row"><span class="selected-text">jm-cn1.example.com</span><span class="domain-tag">{line1_tag}</span></div>
      <div class="domain-row"><span class="selected-text">jm-cn2.example.com</span><span class="domain-tag">{line2_tag}</span></div>
      <div class="domain-row"><span>jm-cn3.example.com</span><span class="domain-tag">{backup_tag}</span></div>
    </div>
    <p class="pub-hint">{hint_text}</p>
  </section>
</body>
</html>"""


class _BrowserTourMockSession:
    """Manage mock preview/publish HTMLs and right-click preview card during BrowserWindow tour."""

    _REMOTE_PUBLISH_GIF = "https://img.comicguispider.nyc.mn/file/1765221404809_publisher.gif"

    def __init__(self, browser: "BrowserWindow"):
        self._browser = browser
        self._saved_url: QUrl | None = None
        self._saved_address: str | None = None
        self._saved_size: QSize | None = None
        self._saved_preview_mode: bool | None = None
        self._temp_files: list[pathlib.Path] = []
        self._fix_path: pathlib.Path | None = None
        self._publish_path: pathlib.Path | None = None
        self._rclick_path: pathlib.Path | None = None
        self._cached_theme: dict[str, bool] = {}
        self._current_mode: str | None = None
        self._rclick_preview: QFrame | None = None
        self._card_rclick_menu: QFrame | None = None
        self._card_rclick_submenu: QFrame | None = None
        self._card_rclick_preset_row: QFrame | None = None
        self._cleaned = False

    @property
    def temp_files(self) -> tuple[pathlib.Path, ...]:
        return tuple(self._temp_files)

    @property
    def rclick_preview(self) -> QFrame | None:
        if self._rclick_preview is not None and isValid(self._rclick_preview):
            return self._rclick_preview
        return None

    @property
    def card_rclick_menu(self) -> QFrame | None:
        if self._card_rclick_menu is not None and isValid(self._card_rclick_menu):
            return self._card_rclick_menu
        return None

    @property
    def card_rclick_submenu(self) -> QFrame | None:
        if self._card_rclick_submenu is not None and isValid(self._card_rclick_submenu):
            return self._card_rclick_submenu
        return None

    def _capture_baseline(self) -> None:
        if self._saved_url is not None or not isValid(self._browser):
            return
        self._saved_url = QUrl(self._browser.view.url())
        self._saved_address = self._browser.addressEdit.text()
        self._saved_size = QSize(self._browser.size())
        dedup_status = getattr(self._browser, "dedup_status", None)
        if dedup_status is not None:
            self._saved_preview_mode = bool(getattr(dedup_status, "_preview_mode", True))

    def _set_floating_preview_mode(self, enabled: bool) -> None:
        if not isValid(self._browser):
            return
        dedup_status = getattr(self._browser, "dedup_status", None)
        if dedup_status is not None:
            dedup_status.set_preview_mode(enabled)
            if enabled:
                dedup_status.reposition()

    def _register_temp_file(self, path: pathlib.Path) -> pathlib.Path:
        self._temp_files.append(path)
        return path

    def _load_local_html(self, path: pathlib.Path, mode: str) -> None:
        if not isValid(self._browser):
            return
        self._current_mode = mode
        if self._browser.view.url().toLocalFile() == str(path):
            return
        self._browser.view.load(QUrl.fromLocalFile(str(path)))

    def show_fix_cards(self) -> None:
        self._capture_baseline()
        self.hide_rclick_preview()
        self.hide_card_rclick_preview()
        self._set_floating_preview_mode(True)
        dark = isDarkTheme()
        lang = get_language()
        cache_key = (dark, lang)
        if self._fix_path is None or not self._fix_path.exists() or self._cached_theme.get("fix") != cache_key:
            card1 = El(None).create(
                "tour_u1",
                _local_asset_url("GUI/src/teach.png"),
                t("示例单本 · 勾选直下"),
                "#tour-u1",
                pages="28P",
                lang=t("中文"),
            ).replace(
                '<input class="preview-checkbox-input" type="checkbox"',
                '<input class="preview-checkbox-input" type="checkbox" checked',
                1,
            )
            card2 = El(None).create(
                "tour_u2",
                _local_asset_url("GUI/src/ags/guide.png"),
                t("示例同人 · 精选画集"),
                "#tour-u2",
                pages="42P",
                lang=t("中文"),
            ).replace(
                'class="card-favorite-btn ui-bookmark"',
                'class="card-favorite-btn ui-bookmark is-favorited"',
                1,
            ).replace(
                'aria-pressed="false"',
                'aria-pressed="true"',
                1,
            ).replace(
                '<input class="card-favorite-input" type="checkbox"',
                '<input class="card-favorite-input" type="checkbox" checked',
                1,
            )
            manga1 = El("manga").create(
                "tour_l1",
                _local_asset_url("docs/public/CGS-girl.png"),
                t("示例连载 · 异世界"),
                "#tour-l1",
                meta=[t("最新: 第 12 话")],
                meta_badges=[t("作者: 示例作者")],
            )
            manga2 = El("manga").create(
                "tour_l2",
                _local_asset_url("docs/public/cgs_sleep.png"),
                t("示例长篇 · 选话版"),
                "#tour-l2",
                meta=[t("最新: 第 24 话")],
                meta_badges=[t("作者: 示例作者")],
            )
            tf = PreviewByFixHtml.created_temp_html(
                upper_html=f"{card1}\n{card2}",
                lower_html=f"{manga1}\n{manga2}",
            )
            fix_path = pathlib.Path(str(tf))
            fix_html = fix_path.read_text(encoding="utf-8").replace(
                "</head>",
                "<style>"
                ".fix-preview-shell,.fix-preview-fragments{gap:0.65rem!important}"
                ".fix-preview-fragment{gap:0.55rem!important;padding:0.75rem 0.9rem!important}"
                ".book-card-cover{aspect-ratio:4/4.3!important}"
                ".book-card-body{padding:0.6rem 0.75rem 0.55rem!important;gap:0.2rem!important}"
                "</style></head>",
                1,
            )
            fix_path.write_text(fix_html, encoding="utf-8")
            self._fix_path = self._register_temp_file(fix_path)
            self._cached_theme["fix"] = cache_key
        self._load_local_html(self._fix_path, "fix")

    def show_publish_page(self) -> None:
        self._capture_baseline()
        self.hide_rclick_preview()
        self.hide_card_rclick_preview()
        self._set_floating_preview_mode(False)
        dark = isDarkTheme()
        if self._publish_path is None or not self._publish_path.exists() or self._cached_theme.get("publish") != dark:
            tf = TmpFormatHtml.created_temp_html(
                "publish",
                bs_theme=bs_theme(),
                __cached_domain__="jm-fast.example.com",
                __user_publish_addr__="https://publish.example.com",
                publish_candidates=[
                    "https://publish.example.com",
                    "https://publish-alt.example.com",
                ],
            )
            pub_path = pathlib.Path(str(tf))
            html_text = pub_path.read_text(encoding="utf-8").replace(
                self._REMOTE_PUBLISH_GIF,
                _local_asset_url("GUI/src/ags/guide.png"),
            ).replace(
                "</head>",
                "<style>"
                "body{align-items:flex-end!important;padding-bottom:26px!important}"
                ".content-wrapper{padding:10px 20px!important}"
                ".content-wrapper > * + *{margin-top:12px!important}"
                ".image-container{max-height:215px!important;padding:8px!important}"
                ".image-container img{max-height:198px!important}"
                "</style></head>",
                1,
            )
            pub_path.write_text(html_text, encoding="utf-8")
            self._publish_path = self._register_temp_file(pub_path)
            self._cached_theme["publish"] = dark
        self._load_local_html(self._publish_path, "publish")

    def show_domain_rclick(self) -> None:
        self._capture_baseline()
        self.hide_card_rclick_preview()
        self._set_floating_preview_mode(False)
        dark = isDarkTheme()
        lang = get_language()
        cache_key = (dark, lang)
        if self._rclick_path is None or not self._rclick_path.exists() or self._cached_theme.get("rclick") != cache_key:
            temp_p.mkdir(exist_ok=True)
            with tempfile.NamedTemporaryFile(
                prefix="tourRclick", suffix=".html", delete=False, dir=temp_p
            ) as fp:
                fp.write(_build_domain_rclick_demo_html(dark).encode("utf-8"))
                self._rclick_path = self._register_temp_file(pathlib.Path(fp.name))
            self._cached_theme["rclick"] = cache_key
        self._load_local_html(self._rclick_path, "rclick")
        self._show_rclick_preview()

    def _apply_rclick_preview_theme(self) -> None:
        card = self.rclick_preview
        if card is None:
            return
        dark = isDarkTheme()
        bg = "#2c2c30" if dark else "#fcfcfd"
        border = "rgba(255, 255, 255, 0.16)" if dark else "rgba(15, 23, 42, 0.16)"
        text_color = "#f3f4f6" if dark else "#111827"
        hover_bg = "rgba(59, 130, 246, 0.24)" if dark else "rgba(37, 99, 235, 0.11)"
        hint_color = "#9ca3af" if dark else "#64748b"
        card.setStyleSheet(
            f"QFrame#CgsTourPublishRClickPreview {{"
            f"  background: {bg}; border: 1px solid {border}; border-radius: 9px;"
            f"}}"
            f"QFrame#CgsTourPublishRClickRow {{"
            f"  background: {hover_bg}; border-radius: 6px;"
            f"}}"
            f"QLabel#CgsTourPublishRClickLabel {{ color: {text_color}; font-size: 12.5px; font-weight: 600; }}"
            f"QLabel#CgsTourPublishRClickHint {{ color: {hint_color}; font-size: 11px; }}"
        )
        card.update()

    def show_floating_controls(self) -> None:
        self.show_fix_cards()
        self._current_mode = "floating"
        self._set_floating_preview_mode(True)

    def show_card_rclick(self) -> None:
        self.show_fix_cards()
        self._current_mode = "card_rclick"
        self._show_card_rclick_preview()

    def _apply_card_rclick_theme(self) -> None:
        menu = self.card_rclick_menu
        submenu = self.card_rclick_submenu
        if menu is None and submenu is None:
            return
        dark = isDarkTheme()
        bg = "#2c2c30" if dark else "#fcfcfd"
        border = "rgba(255, 255, 255, 0.16)" if dark else "rgba(15, 23, 42, 0.16)"
        divider = "rgba(255, 255, 255, 0.12)" if dark else "rgba(15, 23, 42, 0.10)"
        text_color = "#f3f4f6" if dark else "#111827"
        muted_color = "#9ca3af" if dark else "#64748b"
        hover_bg = "rgba(59, 130, 246, 0.24)" if dark else "rgba(37, 99, 235, 0.12)"
        qss = (
            f"QFrame#CgsTourCardRClickMenu, QFrame#CgsTourCardRClickSubmenu {{"
            f"  background: {bg}; border: 1px solid {border}; border-radius: 9px;"
            f"}}"
            f"QFrame#CgsTourCardRClickDivider {{ background: {divider}; }}"
            f"QFrame#CgsTourCardRClickActiveRow, QFrame#CgsTourCardRClickSubActiveRow {{"
            f"  background: {hover_bg}; border-radius: 6px;"
            f"}}"
            f"QLabel#CgsTourCardRClickLabel {{ color: {text_color}; font-size: 12.5px; }}"
            f"QLabel#CgsTourCardRClickActiveLabel {{ color: {text_color}; font-size: 12.5px; font-weight: 600; }}"
            f"QLabel#CgsTourCardRClickMuted {{ color: {muted_color}; font-size: 11px; padding: 1px 2px; }}"
        )
        if menu is not None:
            menu.setStyleSheet(qss)
            menu.update()
        if submenu is not None:
            submenu.setStyleSheet(qss)
            submenu.update()

    def _show_card_rclick_preview(self) -> None:
        if not isValid(self._browser):
            return
        lang = get_language()
        if (
            self.card_rclick_menu is not None
            and self.card_rclick_submenu is not None
            and getattr(self, "_card_rclick_lang", None) == lang
        ):
            self._apply_card_rclick_theme()
            self._position_card_rclick_preview()
            self.card_rclick_menu.show()
            self.card_rclick_submenu.show()
            return
        self.hide_card_rclick_preview()

        preset_menu_title = t("加入搜索预设")

        menu = QFrame(self._browser)
        menu.setObjectName("CgsTourCardRClickMenu")
        menu.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        mvbox = QVBoxLayout(menu)
        mvbox.setContentsMargins(6, 6, 6, 6)
        mvbox.setSpacing(2)

        def _add_row(parent_card, parent_vbox, icon, text, *, right_text="", active=False, sub=False):
            row = QFrame(parent_card)
            if active:
                row.setObjectName("CgsTourCardRClickSubActiveRow" if sub else "CgsTourCardRClickActiveRow")
            hbox = QHBoxLayout(row)
            hbox.setContentsMargins(8, 5, 10, 5)
            hbox.setSpacing(7)
            ic = IconWidget(icon, row)
            ic.setFixedSize(14, 14)
            lbl = BodyLabel(str(text), row)
            lbl.setObjectName("CgsTourCardRClickActiveLabel" if active else "CgsTourCardRClickLabel")
            hbox.addWidget(ic, 0, Qt.AlignmentFlag.AlignVCenter)
            hbox.addWidget(lbl, 1, Qt.AlignmentFlag.AlignVCenter)
            if right_text:
                rlbl = QLabel(right_text, row)
                rlbl.setObjectName("CgsTourCardRClickMuted")
                hbox.addWidget(rlbl, 0, Qt.AlignmentFlag.AlignVCenter)
            parent_vbox.addWidget(row)
            return row

        _add_row(menu, mvbox, FIF.PAGE_RIGHT, t("下一页"), right_text="Ctrl+.")
        _add_row(menu, mvbox, FIF.PAGE_LEFT, t("上一页"), right_text="Ctrl+,")
        sep = QFrame(menu)
        sep.setObjectName("CgsTourCardRClickDivider")
        sep.setFixedHeight(1)
        mvbox.addWidget(sep)
        _add_row(menu, mvbox, CgsIcon.TOOL_RSS, t("订阅选择模式"))
        preset_row = _add_row(menu, mvbox, FIF.TAG, preset_menu_title, right_text="▸", active=True)
        _add_row(menu, mvbox, FIF.FOLDER, t("打开本地目录"))

        submenu = QFrame(self._browser)
        submenu.setObjectName("CgsTourCardRClickSubmenu")
        submenu.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        svbox = QVBoxLayout(submenu)
        svbox.setContentsMargins(6, 6, 6, 6)
        svbox.setSpacing(2)
        _add_row(submenu, svbox, FIF.PEOPLE, t("作者"), active=True, sub=True)
        _add_row(submenu, svbox, FIF.TAG, t("汉化组"), sub=True)
        _add_row(submenu, svbox, FIF.BOOK_SHELF, t("系列名"), sub=True)

        self._card_rclick_menu = menu
        self._card_rclick_submenu = submenu
        self._card_rclick_preset_row = preset_row
        self._card_rclick_lang = lang
        self._apply_card_rclick_theme()
        menu.adjustSize()
        submenu.adjustSize()
        self._position_card_rclick_preview()
        menu.show()
        submenu.show()

    def _position_card_rclick_preview(self) -> None:
        menu = self.card_rclick_menu
        submenu = self.card_rclick_submenu
        if menu is None or submenu is None:
            return
        view_origin = self._browser.view.mapTo(self._browser, QPoint(0, 0))
        mw = max(menu.sizeHint().width(), 220)
        mh = menu.sizeHint().height()
        sw = max(submenu.sizeHint().width(), 120)
        sh = submenu.sizeHint().height()

        mx = view_origin.x() + 124
        my = view_origin.y() + 86
        if mx + mw + 6 + sw > self._browser.width() - 16:
            mx = max(16, self._browser.width() - mw - sw - 22)
        menu.setGeometry(mx, my, mw, mh)
        _activate_widget_layouts(menu)

        preset_row = self._card_rclick_preset_row
        if preset_row is not None and isValid(preset_row):
            sy = my + preset_row.y() - 6
        else:
            sy = my + int(mh * 0.56)
        sy = max(view_origin.y() + 12, min(sy, self._browser.height() - sh - 16))
        sx = mx + mw + 5
        submenu.setGeometry(sx, sy, sw, sh)

    def hide_card_rclick_preview(self) -> None:
        self._card_rclick_preset_row = None
        for attr in ("_card_rclick_submenu", "_card_rclick_menu"):
            card = getattr(self, attr, None)
            setattr(self, attr, None)
            if card is not None and isValid(card):
                card.hide()
                card.deleteLater()

    def refresh_theme(self) -> None:
        if not isValid(self._browser):
            return
        if self._current_mode == "fix":
            self.show_fix_cards()
        elif self._current_mode == "card_rclick":
            self.show_card_rclick()
        elif self._current_mode == "floating":
            self.show_floating_controls()
        elif self._current_mode == "publish":
            self.show_publish_page()
        elif self._current_mode == "rclick":
            self.show_domain_rclick()

    def _show_rclick_preview(self) -> None:
        if not isValid(self._browser):
            return
        lang = get_language()
        if (
            self._rclick_preview is not None
            and isValid(self._rclick_preview)
            and getattr(self, "_rclick_preview_lang", None) == lang
        ):
            self._apply_rclick_preview_theme()
            self._position_rclick_preview(self._rclick_preview)
            self._rclick_preview.show()
            return
        self.hide_rclick_preview()
        card = QFrame(self._browser)
        card.setObjectName("CgsTourPublishRClickPreview")
        card.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        vbox = QVBoxLayout(card)
        vbox.setContentsMargins(6, 6, 6, 6)
        vbox.setSpacing(4)

        hint = QLabel(t("右键菜单"), card)
        hint.setObjectName("CgsTourPublishRClickHint")
        hint.setContentsMargins(6, 0, 6, 0)
        vbox.addWidget(hint)

        row = QFrame(card)
        row.setObjectName("CgsTourPublishRClickRow")
        hbox = QHBoxLayout(row)
        hbox.setContentsMargins(9, 6, 11, 6)
        hbox.setSpacing(7)
        ic = IconWidget(FIF.COMMAND_PROMPT, row)
        ic.setFixedSize(14, 14)
        lbl = BodyLabel(t("选中内地域名进行检测"), row)
        lbl.setObjectName("CgsTourPublishRClickLabel")
        hbox.addWidget(ic, 0, Qt.AlignmentFlag.AlignVCenter)
        hbox.addWidget(lbl, 1, Qt.AlignmentFlag.AlignVCenter)
        vbox.addWidget(row)

        self._rclick_preview = card
        self._rclick_preview_lang = lang
        self._apply_rclick_preview_theme()
        card.adjustSize()
        self._position_rclick_preview(card)
        card.show()

    def _position_rclick_preview(self, card: QFrame) -> None:
        view_origin = self._browser.view.mapTo(self._browser, QPoint(0, 0))
        w = card.sizeHint().width()
        h = card.sizeHint().height()
        x = view_origin.x() + 245
        y = view_origin.y() + 225
        card.setGeometry(x, y, w, h)

    def hide_rclick_preview(self) -> None:
        if self._rclick_preview is None:
            return
        card = self._rclick_preview
        self._rclick_preview = None
        if isValid(card):
            card.hide()
            card.deleteLater()

    def cleanup(self, *, restore_view: bool = True) -> None:
        self.hide_rclick_preview()
        self.hide_card_rclick_preview()
        if isValid(self._browser) and self._saved_preview_mode is not None:
            self._set_floating_preview_mode(self._saved_preview_mode)
            self._saved_preview_mode = None
        for fp in self._temp_files:
            try:
                if fp.exists():
                    fp.unlink()
            except OSError:
                pass
        self._temp_files.clear()
        self._fix_path = None
        self._publish_path = None
        self._rclick_path = None
        self._cached_theme.clear()
        self._current_mode = None
        if self._cleaned:
            return
        self._cleaned = True
        if restore_view and isValid(self._browser) and self._saved_url is not None:
            target_url = self._saved_url if (self._saved_url.isValid() and not self._saved_url.isEmpty()) else QUrl("about:blank")
            self._browser.view.load(target_url)
            if self._saved_address is not None:
                self._browser.addressEdit.setText(self._saved_address)
            if self._saved_size is not None and self._saved_size.isValid():
                self._browser.resize(self._saved_size)


def _browser_view_rect(browser: "BrowserWindow") -> QRect:
    origin = browser.view.mapTo(browser, QPoint(0, 0))
    return QRect(origin, browser.view.size())


def _browser_fix_cards_rect(browser: "BrowserWindow") -> QRect:
    vr = _browser_view_rect(browser)
    left = vr.left() + max(24, int(vr.width() * 0.045))
    width = min(440, max(320, int(vr.width() * 0.42)))
    top = vr.top() + 8
    height = max(240, vr.height() - 16)
    return QRect(left, top, width, height)


def _browser_domain_bars_rect(browser: "BrowserWindow") -> QRect:
    vr = _browser_view_rect(browser)
    pad_x = max(28, int(vr.width() * 0.04))
    left = vr.left() + pad_x
    width = max(480, vr.width() - 2 * pad_x)
    top = vr.top() + int(vr.height() * 0.48)
    height = max(220, vr.bottom() - top - 16)
    return QRect(left, top, width, height)


def _browser_card_rclick_rect(browser: "BrowserWindow", session: _BrowserTourMockSession) -> QRect:
    menu = session.card_rclick_menu
    submenu = session.card_rclick_submenu
    rect: QRect | None = None
    for widget in (menu, submenu):
        if widget is not None and widget.isVisible():
            geo = widget.geometry()
            rect = geo if rect is None else rect.united(geo)
    if rect is not None:
        return rect
    return _browser_fix_cards_rect(browser)


def _browser_domain_rclick_rect(browser: "BrowserWindow", session: _BrowserTourMockSession) -> QRect:
    vr = _browser_view_rect(browser)
    base = QRect(vr.left() + 30, vr.top() + 38, 434, 305)
    preview = session.rclick_preview
    if preview is not None and preview.isVisible():
        return base.united(preview.geometry())
    return base


def build_browser_tour_steps(
    browser: "BrowserWindow",
    *,
    session: _BrowserTourMockSession | None = None,
) -> list[TourStep]:
    """Build the 7-step BrowserWindow tour with card rclick submenu, floating controls & domain previews."""
    sess = session or _BrowserTourMockSession(browser)
    return [
        TourStep(
            step_id="browser_toolbar",
            icon=FIF.GLOBE,
            title=t("顶栏导航、置顶与缩放"),
            body=t(
                "+ 左起依次是：窗口置顶图钉、回初始页、后退/前进、刷新与地址栏\n"
                "+ 地址栏右侧放大/缩小可调预览卡片缩放，按 F12 可开开发者工具"
            ),
            preferred_placement="bottom",
            on_enter=sess.show_fix_cards,
            on_theme_changed=sess.refresh_theme,
            target_resolver=lambda: (
                browser.topHintBox,
                browser.homeBtn,
                browser.backBtn,
                browser.forwardBtn,
                browser.refreshBtn,
                browser.addressEdit,
                browser.zoomInBtn,
                browser.zoomOutBtn,
            ),
        ),
        TourStep(
            step_id="browser_fix_cards",
            icon=FIF.TILES,
            title=t("两种预览卡片选择（单本 / 章节）"),
            body=t(
                "+ 上方「无章节选择区域」为单本直下卡，勾选后点右上蓝色下载按钮入队\n"
                "+ 下方「章节选择区域」为连载漫画卡，点开按话勾选并直观标出缺话断档\n"
                "+ 悬停卡片右上书签可一键加入本地收藏（金色表示已收藏）"
            ),
            preferred_placement="right",
            on_enter=sess.show_fix_cards,
            on_theme_changed=sess.refresh_theme,
            target_resolver=lambda: _browser_fix_cards_rect(browser),
        ),
        TourStep(
            step_id="browser_card_rclick",
            icon=FIF.TAG,
            title=t("卡片右键菜单与加入预设"),
            body=t(
                "+ 在预览卡片上点右键可快速翻页、切换订阅选择模式或打开本地目录\n"
                "+ 悬停「加入搜索预设」展开二级菜单，可一键提取作者、汉化组或系列名存入当前站点预设"
            ),
            preferred_placement="right",
            on_enter=sess.show_card_rclick,
            on_leave=sess.hide_card_rclick_preview,
            on_theme_changed=sess.refresh_theme,
            target_resolver=lambda: _browser_card_rclick_rect(browser, sess),
        ),
        TourStep(
            step_id="browser_actions",
            icon=FIF.DOWNLOAD,
            title=t("确认下载、批量防误触与登录保存条"),
            body=t(
                "+ 勾选好单本或章节后点蓝色下载图标入队（勾选超 100 话会弹批量确认防误触）\n"
                "+ 左侧复制按钮可批量复制未完成链接；登录模式下顶部会出现保存 Cookies 横幅"
            ),
            preferred_placement="bottom",
            on_enter=sess.show_fix_cards,
            on_theme_changed=sess.refresh_theme,
            target_resolver=lambda: (
                browser.copyBtn,
                browser.ensureBtn,
                browser.closeBtn,
            ),
        ),
        TourStep(
            step_id="browser_floating_controls",
            icon=FIF.FILTER,
            title=t("右下角快捷设置开关（即时生效）"),
            body=t(
                "+ 右下角悬浮按钮组可一键切换「去重」与「增加标识」，无需返回配置窗保存\n"
                "+ 点击后立即同步写入配置并在当前预览页即时生效（开启去重立刻标灰已下项，关闭即刻解锁）"
            ),
            preferred_placement="top",
            on_enter=sess.show_floating_controls,
            on_theme_changed=sess.refresh_theme,
            target_resolver=lambda: browser.floatingActionGroup,
        ),
        TourStep(
            step_id="browser_domain_page",
            icon=FIF.LINK,
            title=t("域名管理（一）：发布页与换域入口"),
            body=t(
                "+ 无代理站点失联时从主窗「域名管理」进此页，提供 3 种换域方式\n"
                "+ 可直接测本地缓存或手动输域名检测，也可维护自定义发布页地址\n"
                "+ 点右下「打开发布页面」后，即可用下一步的右键方式批量测速"
            ),
            preferred_placement="top",
            on_enter=sess.show_publish_page,
            on_theme_changed=sess.refresh_theme,
            target_resolver=lambda: _browser_domain_bars_rect(browser),
        ),
        TourStep(
            step_id="browser_domain_rclick",
            icon=FIF.COMMAND_PROMPT,
            title=t("域名管理（二）：右键选中域名检测"),
            body=t(
                "+ 在发布页用鼠标拖选一个或多个内地线路域名（如图中蓝色高亮）\n"
                "+ 在选中文本上点右键 → 点击「选中内地域名进行检测」\n"
                "+ 程序会并发检测可用性，弹出绿/红徽章并将可用域名写入本地缓存"
            ),
            preferred_placement="right",
            on_enter=sess.show_domain_rclick,
            on_leave=sess.hide_rclick_preview,
            on_theme_changed=sess.refresh_theme,
            target_resolver=lambda: _browser_domain_rclick_rect(browser, sess),
        ),
    ]


def _create_mock_hitomi_db() -> pathlib.Path:
    """Create a disposable sqlite DB with realistic tag rows for hitomiTool tour preview."""
    temp_p.mkdir(exist_ok=True)
    with tempfile.NamedTemporaryFile(prefix="tourHitomi", suffix=".db", delete=False, dir=temp_p) as fp:
        db_path = pathlib.Path(fp.name)
    sample_tables = {
        "alltags-123": (
            ("female:schoolgirl uniform", "female:schoolgirl_uniform", 48210),
            ("translated", "translated", 125430),
            ("full color", "full_color", 61320),
            ("anthology", "anthology", 19450),
            ("story arc", "story_arc", 32780),
        ),
        "allartists-123": (
            ("demo artist", "demo_artist", 128),
            ("sample circle", "sample_circle", 86),
        ),
        "allseries-123": (
            ("original", "original", 98420),
            ("demo series", "demo_series", 3420),
        ),
        "allcharacters-123": (
            ("demo heroine", "demo_heroine", 1640),
        ),
    }
    conn = sqlite3.connect(db_path)
    try:
        cur = conn.cursor()
        for table, rows in sample_tables.items():
            cur.execute(f"CREATE TABLE `{table}` (content TEXT, url_key TEXT, num INTEGER)")
            cur.executemany(f"INSERT INTO `{table}` VALUES (?, ?, ?)", rows)
        conn.commit()
    finally:
        conn.close()
    return db_path


class _ToolWorkspaceTourMockSession:
    """Manage reversible mock states across ToolWorkspaceWindow's 6 active interfaces."""

    def __init__(self, workspace: "ToolWorkspaceWindow"):
        self._win = workspace
        self._saved_route_key: str | None = None
        self._rv_mocked = False
        self._rv_prev_source: typing.Any = None
        self._rv_flyout: QFrame | None = None
        self._added_as = False
        self._ags_mocked_rows = False
        self._added_hitomi = False
        self._hitomi_db_path: pathlib.Path | None = None
        self._saved_hitomi_order: dict[str, typing.Any] | None = None
        self._saved_sub_side: bool | None = None
        self._saved_sauce_visible: bool | None = None
        self._cleaned = False

    @property
    def rv_flyout(self) -> QFrame | None:
        if self._rv_flyout is not None and isValid(self._rv_flyout):
            return self._rv_flyout
        return None

    @property
    def hitomi_db_path(self) -> pathlib.Path | None:
        return self._hitomi_db_path

    def _capture_initial_route(self) -> None:
        if self._saved_route_key is not None or not isValid(self._win):
            return
        curr = self._win.stackedWidget.currentWidget()
        self._saved_route_key = curr.objectName() if curr is not None else "recordToolInterface"

    def _switch_to(self, widget) -> None:
        if widget is None or not isValid(self._win) or not isValid(widget):
            return
        _activate_widget_layouts(self._win.pivot, self._win.header_shell)
        self._win.stackedWidget.setCurrentWidget(widget)
        route = widget.objectName()
        if route in self._win.pivot.items:
            self._win.pivot.setCurrentItem(route)
            if hasattr(self._win.pivot, "_adjustIndicatorPos"):
                self._win.pivot._adjustIndicatorPos()
            self._win.pivot.update()
        _activate_widget_layouts(widget, self._win.stackedWidget, self._win)

    def ensure_all_mock_tabs(self) -> None:
        """Mount conditional aggrSearch & hitomiTool tabs up front so pivot overview shows all 6."""
        self._capture_initial_route()
        if self._win.as_interface is None:
            self._win.ensure_ags_page()
            self._added_as = True
        if self._win.hitomi_interface is None:
            db_path = _create_mock_hitomi_db()
            self._hitomi_db_path = db_path
            from GUI.tools.hitomi.interface import HitomiInterface
            ht = HitomiInterface(
                self._win.gui,
                self._win.stackedWidget,
                host_window=self._win,
                db_path=db_path,
                load_saved_state=False,
            )
            self._win.hitomi_interface = ht
            self._win._add_pivot_page(ht, "hitomiTool")
            self._added_hitomi = True
        _activate_widget_layouts(self._win.header_shell, self._win)

    def prepare_pivot(self) -> None:
        self.ensure_all_mock_tabs()
        self.hide_rv_search_flyout()
        self.prepare_rv()

    def prepare_rv(self) -> None:
        self._capture_initial_route()
        self.hide_rv_search_flyout()
        rv = self._win.record_tool_interface
        self._switch_to(rv)
        need_mock = (
            rv.table_fv is None
            or rv.table_fv.tableView.model() is None
            or rv.table_fv.tableView.model().rowCount() == 0
        )
        if need_mock and not self._rv_mocked:
            from utils.redViewer_tools import BookShow, ShowIndex
            self._rv_prev_source = rv._table_source
            demo_books = {
                "[示例作者] 异世界漫游录": BookShow("[示例作者] 异世界漫游录", show_max="第 10 话", dl_max="第 12 话"),
                "[示例社团] 星辰旅记": BookShow("[示例社团] 星辰旅记", show_max="第 5 话", dl_max="第 8 话"),
                "精选短篇集 · 典藏版": BookShow("精选短篇集 · 典藏版", show_max="完结", dl_max="完结"),
            }
            mock_index = ShowIndex(
                context=None,
                books=demo_books,
                artist_map={},
                series_map={},
                meta_map={},
            )
            rv._rebuild_table(mock_index)
            self._rv_mocked = True
        if rv.table_fv is not None and rv.table_fv.tableView.model().rowCount() > 0:
            rv.table_fv.tableView.selectRow(0)
            rv.table_fv._apply_column_widths()
        _activate_widget_layouts(rv.table_fv, rv.table_host, rv, self._win)

    def refresh_rv_flyout_theme(self) -> None:
        card = self.rv_flyout
        if card is None:
            return
        dark = isDarkTheme()
        bg = "#2c2c30" if dark else "#fcfcfd"
        border = "rgba(255, 255, 255, 0.16)" if dark else "rgba(15, 23, 42, 0.16)"
        text_color = "#f3f4f6" if dark else "#111827"
        hover_bg = "rgba(59, 130, 246, 0.24)" if dark else "rgba(37, 99, 235, 0.10)"
        card.setStyleSheet(
            f"QFrame#CgsTourRvSearchFlyoutPreview {{"
            f"  background: {bg}; border: 1px solid {border}; border-radius: 8px;"
            f"}}"
            f"QFrame#CgsTourRvSearchFlyoutRow {{"
            f"  background: {hover_bg}; border-radius: 5px;"
            f"}}"
            f"QLabel#CgsTourRvSearchFlyoutLabel {{ color: {text_color}; font-size: 12px; }}"
        )
        card.update()

    def show_rv_search_flyout(self) -> None:
        self.prepare_rv()
        rv = self._win.record_tool_interface
        if rv.table_fv is None or not isValid(rv.table_fv):
            return
        if self._rv_flyout is not None and isValid(self._rv_flyout):
            self.refresh_rv_flyout_theme()
            self._position_rv_flyout(self._rv_flyout, rv.table_fv.searchBtn)
            self._rv_flyout.show()
            return
        card = QFrame(self._win)
        card.setObjectName("CgsTourRvSearchFlyoutPreview")
        card.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        vbox = QVBoxLayout(card)
        vbox.setContentsMargins(5, 5, 5, 5)
        vbox.setSpacing(2)
        for idx, (ico, label) in enumerate((
            (FIF.PEOPLE, t("作者")),
            (FIF.TAG, t("汉化组")),
            (FIF.BOOK_SHELF, t("系列名")),
            (FIF.GLOBE, t("在 rv 中打开")),
        )):
            row = QFrame(card)
            if idx == 0:
                row.setObjectName("CgsTourRvSearchFlyoutRow")
            hbox = QHBoxLayout(row)
            hbox.setContentsMargins(8, 4, 10, 4)
            hbox.setSpacing(6)
            ic = IconWidget(ico, row)
            ic.setFixedSize(13, 13)
            lbl = BodyLabel(label, row)
            lbl.setObjectName("CgsTourRvSearchFlyoutLabel")
            hbox.addWidget(ic, 0, Qt.AlignmentFlag.AlignVCenter)
            hbox.addWidget(lbl, 1, Qt.AlignmentFlag.AlignVCenter)
            vbox.addWidget(row)
        self._rv_flyout = card
        self.refresh_rv_flyout_theme()
        card.adjustSize()
        self._position_rv_flyout(card, rv.table_fv.searchBtn)
        card.show()

    def _position_rv_flyout(self, card: QFrame, search_btn) -> None:
        anchor = search_btn.mapTo(self._win, QPoint(0, 0))
        w = max(card.sizeHint().width(), 126)
        h = card.sizeHint().height()
        right_edge = anchor.x() + search_btn.width()
        x = max(12, min(right_edge - w, self._win.width() - w - 12))
        y = max(12, anchor.y() - h - 4)
        card.setGeometry(x, y, w, h)

    def hide_rv_search_flyout(self) -> None:
        if self._rv_flyout is None:
            return
        card = self._rv_flyout
        self._rv_flyout = None
        if isValid(card):
            card.hide()
            card.deleteLater()

    def prepare_ags(self, *, with_mock_rows: bool = False) -> None:
        self.ensure_all_mock_tabs()
        self.hide_rv_search_flyout()
        ags = self._win.as_interface
        self._switch_to(ags)
        if with_mock_rows and not ags.selection_widgets:
            ags.set_select(lambda _text: [
                "[示例作者] 精选短篇集",
                "异世界漫游录",
                "星辰旅记",
            ])
            self._ags_mocked_rows = True
        _activate_widget_layouts(ags, self._win)

    def prepare_hitomi(self) -> None:
        self.ensure_all_mock_tabs()
        self.hide_rv_search_flyout()
        self.hide_hitomi_orderby()
        ht = self._win.hitomi_interface
        self._switch_to(ht)
        if ht is not None and ht.entry_table.model() is not None and ht.entry_table.model().rowCount() > 0:
            if not ht.entry_table.selectionModel().hasSelection():
                first = ht.entry_table.model().index(0, 0)
                ht.entry_table.setCurrentIndex(first)
                ht._on_entry_clicked(first)
        _activate_widget_layouts(ht, self._win)

    def show_hitomi_orderby(self) -> None:
        """Temporarily toggle Hitomi's hidden sort bar (date / popular) open for tour preview."""
        self.prepare_hitomi()
        ht = self._win.hitomi_interface
        if ht is None or not isValid(ht):
            return
        if self._saved_hitomi_order is None:
            self._saved_hitomi_order = {
                "checked": ht.orderbyBtn.isChecked(),
                "orderby": ht.orderby.current,
                "popular_key": ht.orderbyKeyPopular.current,
            }
        if not ht.orderbyBtn.isChecked():
            ht.orderbyBtn.setChecked(True)
            ht.toggle_orderby()
        ht.orderby.set_current("popular")
        ht.orderbyKeyPopular.set_current("today")
        _activate_widget_layouts(
            getattr(ht, "order_detail_row", None),
            ht.orderby,
            ht.orderbyKeyPopular,
            ht.filter_card,
            ht,
            self._win,
        )
        for seg_group in (ht.orderby, ht.orderbyKeyPopular):
            seg = getattr(seg_group, "seg", None)
            if seg is not None and hasattr(seg, "_adjustIndicatorPos"):
                seg._adjustIndicatorPos()
                seg.update()

    def hide_hitomi_orderby(self) -> None:
        if self._saved_hitomi_order is None:
            return
        saved = self._saved_hitomi_order
        self._saved_hitomi_order = None
        ht = getattr(self._win, "hitomi_interface", None)
        if ht is None or not isValid(ht):
            return
        ht.orderby.set_current(saved["orderby"])
        ht.orderbyKeyPopular.set_current(saved["popular_key"])
        if ht.orderbyBtn.isChecked() != saved["checked"]:
            ht.orderbyBtn.setChecked(saved["checked"])
            ht.toggle_orderby()
        _activate_widget_layouts(getattr(ht, "order_detail_row", None), ht.filter_card, ht, self._win)

    def prepare_subscribe(self, *, ensure_side_panel: bool = False) -> None:
        self._capture_initial_route()
        self.hide_rv_search_flyout()
        sub = self._win._ensure_lazy_page("subscribeInterface")
        self._switch_to(sub)
        if ensure_side_panel and not sub._side_panel_expanded:
            if self._saved_sub_side is None:
                self._saved_sub_side = False
            sub._side_panel_expanded = True
            sub.side_panel.setVisible(True)
        _activate_widget_layouts(sub, self._win)

    def prepare_webdav(self) -> None:
        self._capture_initial_route()
        self.hide_rv_search_flyout()
        wd = self._win._ensure_lazy_page("webdavInterface")
        self._switch_to(wd)
        _activate_widget_layouts(wd, self._win)

    def prepare_addons(self, *, show_sauce: bool = False) -> None:
        self._capture_initial_route()
        self.hide_rv_search_flyout()
        addons = self._win.addons_interface
        self._switch_to(addons)
        addons._ensure_cells()
        if show_sauce and not addons._sauce_visible:
            if self._saved_sauce_visible is None:
                self._saved_sauce_visible = False
            addons.set_sauce_visible(True)
        # Newly constructed children of an already-visible grid_host stay hidden until shown;
        # show them synchronously so FlowLayout places all cells before spotlight resolution.
        for cell in (addons.rvCell, addons.acggrCell, addons.mgrCell, *addons.customCells):
            if cell is not None and isValid(cell):
                cell.show()
        if addons.sauceCell is not None and isValid(addons.sauceCell):
            addons.sauceCell.setVisible(addons._sauce_visible)
        vp_w = addons.grid_scroll.viewport().width()
        if vp_w <= 1:
            vp_w = max(1, self._win.width() - 28)
        target_h = max(addons.grid_scroll.viewport().height(), addons.grid_flow.heightForWidth(vp_w))
        addons.grid_host.resize(vp_w, target_h)
        addons._sync_grid_height()
        addons.grid_flow.setGeometry(addons.grid_host.rect())
        addons.grid_flow.activate()
        _activate_widget_layouts(addons.grid_host, addons, self._win)

    def cleanup(self, *, restore_page: bool = True) -> None:
        self.hide_rv_search_flyout()
        self.hide_hitomi_orderby()
        if self._cleaned:
            return
        self._cleaned = True
        win_valid = isValid(self._win)

        if win_valid and self._saved_sauce_visible is not None:
            addons = getattr(self._win, "addons_interface", None)
            if addons is not None and isValid(addons):
                addons.set_sauce_visible(self._saved_sauce_visible)
            self._saved_sauce_visible = None

        if win_valid and self._saved_sub_side is not None:
            sub = getattr(self._win, "subscribe_interface", None)
            if sub is not None and isValid(sub):
                sub._side_panel_expanded = self._saved_sub_side
                sub.side_panel.setVisible(self._saved_sub_side)
            self._saved_sub_side = None

        if win_valid and self._rv_mocked:
            rv = getattr(self._win, "record_tool_interface", None)
            if rv is not None and isValid(rv):
                if self._rv_prev_source is not None:
                    rv._rebuild_table(self._rv_prev_source)
                else:
                    rv._clear_table()
            self._rv_mocked = False
            self._rv_prev_source = None

        if win_valid and self._ags_mocked_rows and not self._added_as:
            ags = getattr(self._win, "as_interface", None)
            if ags is not None and isValid(ags):
                ags.selection_widgets = []
                ags.runBtn.setDisabled(True)
                ags.pic_mgr.set_guide()
            self._ags_mocked_rows = False

        # Switch away before removing temporary mock tabs/pages
        if win_valid:
            fallback = self._win.record_tool_interface
            if restore_page and self._saved_route_key:
                for i in range(self._win.stackedWidget.count()):
                    w = self._win.stackedWidget.widget(i)
                    if w is not None and w.objectName() == self._saved_route_key:
                        if not (self._added_as and self._saved_route_key == "asInterface") and not (
                            self._added_hitomi and self._saved_route_key == "htInterface"
                        ):
                            fallback = w
                            break
            if fallback is not None and isValid(fallback):
                self._switch_to(fallback)

        if win_valid and self._added_as:
            ags = getattr(self._win, "as_interface", None)
            self._win.as_interface = None
            if ags is not None and isValid(ags):
                self._win.stackedWidget.removeWidget(ags)
                ags.hide()
                ags.deleteLater()
            if "asInterface" in self._win.pivot.items:
                self._win.pivot.removeWidget("asInterface")
            self._added_as = False
            self._ags_mocked_rows = False

        if win_valid and self._added_hitomi:
            ht = getattr(self._win, "hitomi_interface", None)
            self._win.hitomi_interface = None
            if ht is not None and isValid(ht):
                try:
                    ht.dispose()
                except Exception:
                    pass
                self._win.stackedWidget.removeWidget(ht)
                ht.hide()
                ht.deleteLater()
            if "htInterface" in self._win.pivot.items:
                self._win.pivot.removeWidget("htInterface")
            self._added_hitomi = False

        if self._hitomi_db_path is not None:
            try:
                if self._hitomi_db_path.exists():
                    self._hitomi_db_path.unlink()
            except OSError:
                pass
            self._hitomi_db_path = None


def _widget_rect_in(host, widget) -> QRect | None:
    if widget is None or not isValid(widget) or not widget.isVisible():
        return None
    size = widget.size()
    if size.width() <= 0 or size.height() <= 0:
        return None
    return QRect(widget.mapTo(host, QPoint(0, 0)), size)


def _tool_rv_table_target(win: "ToolWorkspaceWindow"):
    rv = win.record_tool_interface
    targets: list[typing.Any] = [rv.scanBtn]
    if rv.table_fv is not None and isValid(rv.table_fv):
        tr = _widget_rect_in(win, rv.table_fv.tableView)
        if tr is not None:
            targets.append(QRect(tr.left(), tr.top(), tr.width(), min(195, tr.height())))
    return tuple(targets)


def _tool_rv_search_target(win: "ToolWorkspaceWindow", session: _ToolWorkspaceTourMockSession):
    rv = win.record_tool_interface
    if rv.table_fv is None or not isValid(rv.table_fv):
        return rv
    targets: list[typing.Any] = [rv.table_fv.delBtn, rv.table_fv.filterEdit, rv.table_fv.searchBtn]
    if session.rv_flyout is not None:
        targets.append(session.rv_flyout)
    return tuple(targets)


def _tool_ags_sources_target(win: "ToolWorkspaceWindow"):
    ags = win.as_interface
    if ags is None or not isValid(ags):
        return win.stackedWidget
    targets: list[typing.Any] = [ags.fileLayout.fileSet, ags.fileLayout.fromFileBtn, ags.methodSplitBtn]
    clip_lay = getattr(ags, "clipLayout", None)
    if clip_lay is not None:
        targets.extend((clip_lay.clipNumSpinBox, clip_lay.fromClipBtn))
    doc_btn = getattr(ags, "agsDocBtn", None)
    if doc_btn is not None and doc_btn.isVisible():
        targets.append(doc_btn)
    ext_btn = getattr(ags, "extendBtn", None)
    if ext_btn is not None and ext_btn.isVisible():
        targets.append(ext_btn)
    return tuple(targets)


def _tool_ags_queue_target(win: "ToolWorkspaceWindow"):
    ags = win.as_interface
    if ags is None or not isValid(ags):
        return win.stackedWidget
    targets: list[typing.Any] = []
    filter_edit = getattr(ags, "filterEdit", None)
    if filter_edit is not None and isValid(filter_edit) and filter_edit.isVisible():
        targets.append(filter_edit)
    sr = _widget_rect_in(win, ags.selectScrollingRegion)
    if sr is not None:
        targets.append(QRect(sr.left(), sr.top(), sr.width(), min(200, sr.height())))
    if not targets:
        return ags.runBtn
    return tuple(targets)


def _tool_hitomi_filter_target(win: "ToolWorkspaceWindow"):
    ht = win.hitomi_interface
    if ht is None or not isValid(ht):
        return win.stackedWidget
    targets: list[typing.Any] = [ht.filter_card]
    tr = _widget_rect_in(win, ht.entry_table)
    if tr is not None:
        slice_h = min(230, max(150, int(win.height() * 0.30)))
        targets.append(QRect(tr.left(), tr.top(), tr.width(), min(slice_h, tr.height())))
    return tuple(targets)


def _tool_hitomi_orderby_target(win: "ToolWorkspaceWindow"):
    ht = win.hitomi_interface
    if ht is None or not isValid(ht):
        return win.stackedWidget
    targets = [
        w for w in (ht.removeBtn, ht.orderbyBtn, ht.orderby, ht.orderbyKeyDate, ht.orderbyKeyPopular)
        if w is not None and isValid(w) and w.isVisible()
    ]
    return tuple(targets) if targets else ht.filter_card


def _tool_sub_side_target(win: "ToolWorkspaceWindow"):
    sub = win.subscribe_interface
    if sub is None or not isValid(sub):
        return win.stackedWidget
    sr = _widget_rect_in(win, sub.side_panel)
    if sr is None:
        return sub.header_shell
    slice_h = min(320, max(220, int(win.height() * 0.42)))
    return QRect(sr.left(), sr.top(), sr.width(), min(slice_h, sr.height()))


def _tool_addons_builtin_target(win: "ToolWorkspaceWindow"):
    addons = win.addons_interface
    targets = [
        w for w in (addons.toolbar_shell, addons.rvCell, addons.acggrCell, addons.sauceCell)
        if w is not None and isValid(w) and w.isVisible()
    ]
    return tuple(targets) if targets else addons


def build_tool_tour_steps(
    workspace: "ToolWorkspaceWindow",
    *,
    session: _ToolWorkspaceTourMockSession | None = None,
) -> list[TourStep]:
    """Build the 14-step ToolWorkspaceWindow tour (1 pivot + 2~3 steps per active interface)."""
    sess = session or _ToolWorkspaceTourMockSession(workspace)
    return [
        TourStep(
            step_id="tool_pivot",
            icon=FIF.APPLICATION,
            title=t("工作区顶栏切换"),
            body=t(
                "+ 顶栏按标签切换：recordTool / aggrSearch / hitomiTool / 订阅 / WebDAV / addons\n"
                "+ 聚合搜与 Hitomi 选到对应站点时自动挂入，点右上角关闭工作区"
            ),
            preferred_placement="bottom",
            on_enter=sess.prepare_pivot,
            target_resolver=lambda: workspace.header_shell,
        ),
        TourStep(
            step_id="tool_rv_table",
            icon=FIF.BOOK_SHELF,
            title=t("recordTool · 本地阅读记录表"),
            body=t(
                "+ 表格对照「已阅最新」与「已下载最新」章节，方便快速查漏补更\n"
                "+ 右上刷新图标重扫本地库，点列头排序并自动记忆排序状态（当前为演示记录）"
            ),
            preferred_placement="bottom",
            on_enter=sess.prepare_rv,
            target_resolver=lambda: _tool_rv_table_target(workspace),
        ),
        TourStep(
            step_id="tool_rv_search",
            icon=FIF.SEARCH,
            title=t("recordTool · 繁简筛选与右下搜索菜单"),
            body=t(
                "+ 左下可删选中记录或按繁简互通关键词实时筛选并查阅筛选历史，右下按钮直搜选中漫画\n"
                "+ 点小箭头展开菜单：可按作者/汉化组/系列名搜，或直接在 rv 打开"
            ),
            preferred_placement="top",
            on_enter=sess.show_rv_search_flyout,
            on_leave=sess.hide_rv_search_flyout,
            on_theme_changed=sess.refresh_rv_flyout_theme,
            target_resolver=lambda: _tool_rv_search_target(workspace, sess),
        ),
        TourStep(
            step_id="tool_ags_sources",
            icon=FIF.FOLDER,
            title=t("aggrSearch · 多源批量提取"),
            body=t(
                "+ 支持从文本文件、剪贴板库或下拉切换提取规则批量读入搜索词\n"
                "+ 点下方问号图标可直达聚合搜索规则说明文档"
            ),
            preferred_placement="bottom",
            on_enter=lambda: sess.prepare_ags(with_mock_rows=True),
            target_resolver=lambda: _tool_ags_sources_target(workspace),
        ),
        TourStep(
            step_id="tool_ags_queue",
            icon=FIF.PLAY,
            title=t("aggrSearch · 繁简筛选与核对运行"),
            body=t(
                "+ 左下分隔线下的筛选框支持繁简互通实时过滤待搜条目，右侧可逐条勾选、微调或点 ↩ 还原原文本\n"
                "+ 核对无误后点底部「运行」，一次性并行跑完所有搜索"
            ),
            preferred_placement="bottom",
            on_enter=lambda: sess.prepare_ags(with_mock_rows=True),
            target_resolver=lambda: _tool_ags_queue_target(workspace),
        ),
        TourStep(
            step_id="tool_hitomi_filter",
            icon=FIF.TAG,
            title=t("hitomiTool · 分类语言与标签标记"),
            body=t(
                "+ 挑分类、首字母、语言并在表格挑标签，点击「标记」列或双击行可设关注/屏蔽/配色\n"
                "+ 支持一键「关注词写入预设」、勾选「应用屏蔽词 (-tag)」或「重置筛选」，结果实时同步到底部（当前为演示数据）"
            ),
            preferred_placement="bottom",
            on_enter=sess.prepare_hitomi,
            target_resolver=lambda: _tool_hitomi_filter_target(workspace),
        ),
        TourStep(
            step_id="tool_hitomi_orderby",
            icon=FIF.SCROLL,
            title=t("hitomiTool · 隐藏排序与全站排行"),
            body=t(
                "+ 点最右排序箭头图标（⇅）展开隐藏排序：按时间 date 或热度 popular（today/week/month/year）\n"
                "+ 点其左侧减号图标（⊖）可隐藏标签表并强制排序，不选标签也能直接刷全站热榜\n"
                "+ 排序条件会实时拼进下方检索路径"
            ),
            preferred_placement="bottom",
            on_enter=sess.show_hitomi_orderby,
            on_leave=sess.hide_hitomi_orderby,
            target_resolver=lambda: _tool_hitomi_orderby_target(workspace),
        ),
        TourStep(
            step_id="tool_hitomi_action",
            icon=FIF.SEND,
            title=t("hitomiTool · 路径组装与发送"),
            body=t(
                "+ 左侧实时拼出检索路径、右上显示作品数；右下「标记」可给选中标签标星/屏蔽/配色，右侧按钮支持复制或存进补全预设\n"
                "+ 搜索下拉可直查萌娘/Danbooru 等外站，最右蓝色发送按钮填入主窗搜索框"
            ),
            preferred_placement="top",
            on_enter=sess.prepare_hitomi,
            target_resolver=lambda: (
                workspace.hitomi_interface.action_bar
                if workspace.hitomi_interface is not None
                else workspace.stackedWidget
            ),
        ),
        TourStep(
            step_id="tool_sub_header",
            icon=FIF.HEART,
            title=t("订阅 · 筛选、立即巡检与批量编辑"),
            body=t(
                "+ 支持按站点或关键词实时筛选追更书库，可随时「重置筛选」、「立即巡检」或「批量编辑」多本书目\n"
                "+ 顶栏右侧提供预览导入、刷新书库与折叠/展开右侧配置栏"
            ),
            preferred_placement="bottom",
            on_enter=lambda: sess.prepare_subscribe(ensure_side_panel=False),
            target_resolver=lambda: (
                workspace.subscribe_interface.header_shell
                if workspace.subscribe_interface is not None
                else workspace.stackedWidget
            ),
        ),
        TourStep(
            step_id="tool_sub_side",
            icon=FIF.DATE_TIME,
            title=t("订阅 · 调度周期、标签与子目录配置"),
            body=t(
                "+ 选中卡片后可切换上下部，单独调整该书的调度周期、时区、标签与子目录\n"
                "+ 下方「绑定档案」区可配站点代理、展开「默认调度周期」、发布分享链、添加订阅源并点底端「保存配置」"
            ),
            preferred_placement="bottom",
            on_enter=lambda: sess.prepare_subscribe(ensure_side_panel=True),
            target_resolver=lambda: _tool_sub_side_target(workspace),
        ),
        TourStep(
            step_id="tool_webdav_conn",
            icon=FIF.CLOUD,
            title=t("WebDAV · 连接配置与测速"),
            body=t(
                "+ 填写 WebDAV 地址与账号密码，可按需开启代理开关\n"
                "+ 改完先点「测试读写」验证读写，再点右侧保存图标落盘生效"
            ),
            preferred_placement="bottom",
            on_enter=sess.prepare_webdav,
            target_resolver=lambda: (
                workspace.webdav_interface.settings.parentWidget()
                if workspace.webdav_interface is not None
                else workspace.stackedWidget
            ),
        ),
        TourStep(
            step_id="tool_webdav_push",
            icon=FIF.HISTORY,
            title=t("WebDAV · 书库勾选与推送历史"),
            body=t(
                "+ 上方书库树勾选漫画或章节（未选站点时支持切换漫画/本子，可随时重新扫描）\n"
                "+ 底部点「上传选中」推送（失败时出现「重推失败项」），右侧历史图标查看批次记录"
            ),
            preferred_placement="top",
            on_enter=sess.prepare_webdav,
            target_resolver=lambda: (
                workspace.webdav_interface.action_bar
                if workspace.webdav_interface is not None
                else workspace.stackedWidget
            ),
        ),
        TourStep(
            step_id="tool_addons_builtin",
            icon=FIF.TILES,
            title=t("addons · 内置联动工具格"),
            body=t(
                "+ 顶部「映射规则」可管理标题重映射规则，redViewer 与 acggr 点整格直接运行（右上双钮负责安装与清理）\n"
                "+ 选到 R18 站点时自动亮出 saucenao 格，一键以图搜源"
            ),
            preferred_placement="bottom",
            on_enter=lambda: sess.prepare_addons(show_sauce=True),
            target_resolver=lambda: _tool_addons_builtin_target(workspace),
        ),
        TourStep(
            step_id="tool_addons_mgr",
            icon=FIF.ADD,
            title=t("addons · 自定义扩展与清理"),
            body=t(
                "+ 点上半区「+」添加自定义脚本或程序格，打造专属启动台\n"
                "+ 点下半区删除图标进抖动清理模式，点自定义格 × 即可移除"
            ),
            preferred_placement="bottom",
            on_enter=lambda: sess.prepare_addons(show_sauce=True),
            target_resolver=lambda: (
                workspace.addons_interface.mgrCell
                if workspace.addons_interface.mgrCell is not None
                else workspace.addons_interface
            ),
        ),
    ]
