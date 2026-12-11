#!/usr/bin/python
# -*- coding: utf-8 -*-
import re

from PySide6.QtCore import QSize, Qt
from PySide6.QtWidgets import QSizePolicy
from qfluentwidgets import (
    TextBrowser, SubtitleLabel, StateToolTip, PushButton, InfoBarIcon, InfoBarPosition
)
from shiboken6 import isValid

from deploy.update_unified import detect_form
from utils.docs import MarkdownConverter
from utils.i18n import t
from GUI.core import notify
from GUI.uic.qfluent.components.in_window_dialog import InWindowModalLayer


class _ReleaseNoteBrowser(TextBrowser):
    """Release note browser whose preferred height adapts to host window space."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._preferred_height = 240
        self.setMinimumHeight(0)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

    def set_preferred_height(self, height: int) -> None:
        height = max(72, int(height))
        if self._preferred_height != height:
            self._preferred_height = height
            self.updateGeometry()

    def sizeHint(self) -> QSize:
        hint = super().sizeHint()
        return QSize(hint.width(), self._preferred_height)


class UpdaterMessageBox(InWindowModalLayer):
    _COMPACT_HOST_HEIGHT = 420

    def __init__(self, title, parent=None, tag_name=""):
        super().__init__(parent)
        self.gui = parent
        self.tag_name = tag_name
        self.yesButton.setText(t("确认更新"))
        self.textBrowser = _ReleaseNoteBrowser(self.widget)
        self.textBrowser.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.titleLabel = None
        if title:
            self.titleLabel = SubtitleLabel(title, self.widget)
            self.titleLabel.setWordWrap(True)
            self.viewLayout.addWidget(self.titleLabel)
        self.viewLayout.addWidget(self.textBrowser, 1)

        self.skipButton = PushButton(t("跳过此版本"), self.buttonGroup)
        self.buttonLayout.insertWidget(0, self.skipButton)
        self.skipButton.clicked.connect(self._on_skip_version)
        self._sync_responsive_bounds()

    def sync_host_geometry(self) -> None:
        super().sync_host_geometry()
        self._sync_responsive_bounds()

    def _sync_responsive_bounds(self) -> None:
        parent = self.parentWidget()
        if parent is None or not isValid(parent):
            self.widget.setMinimumWidth(520)
            self.textBrowser.set_preferred_height(240)
            return

        compact = parent.height() <= self._COMPACT_HOST_HEIGHT
        if compact:
            self._hBoxLayout.setContentsMargins(24, 14, 24, 14)
            self.viewLayout.setContentsMargins(24, 18, 24, 14)
        else:
            self._hBoxLayout.setContentsMargins(24, 20, 24, 20)
            self.viewLayout.setContentsMargins(24, 24, 24, 24)

        host_margins = self._hBoxLayout.contentsMargins()
        avail_w = max(320, parent.width() - host_margins.left() - host_margins.right())
        avail_h = max(180, parent.height() - host_margins.top() - host_margins.bottom())

        target_w = min(avail_w, max(min(520, avail_w), int(parent.width() * 0.8)))
        self.widget.setMinimumWidth(target_w)
        self.widget.setMaximumWidth(avail_w)
        self.widget.setMaximumHeight(avail_h)

        view_margins = self.viewLayout.contentsMargins()
        content_w = max(200, target_w - view_margins.left() - view_margins.right() - 2)
        title_h = 0
        if self.titleLabel is not None and not self.titleLabel.isHidden():
            if self.titleLabel.hasHeightForWidth():
                title_h = max(self.titleLabel.sizeHint().height(), self.titleLabel.heightForWidth(content_w))
            else:
                title_h = self.titleLabel.sizeHint().height()
        spacing = self.viewLayout.spacing() if self.titleLabel is not None else 0
        button_h = 0 if self.buttonGroup.isHidden() else max(self.buttonGroup.height(), self.buttonGroup.minimumHeight())
        non_browser_h = view_margins.top() + view_margins.bottom() + spacing + title_h + button_h + 2
        max_browser_h = max(72, avail_h - non_browser_h)

        doc = self.textBrowser.document()
        prev_width = doc.textWidth()
        doc.setTextWidth(max(160, content_w - 20))
        doc_h = int(doc.size().height()) + 16
        doc.setTextWidth(prev_width)

        desired_h = min(max_browser_h, max(min(240, max_browser_h), doc_h))
        self.textBrowser.setMaximumHeight(max_browser_h)
        self.textBrowser.set_preferred_height(desired_h)

    def _on_skip_version(self):
        if self.tag_name:
            self.gui.update_notifier.on_version_skipped(self.tag_name)
        self.reject()

    def validate(self):
        pu_thread = self.gui.ensure_conf_dialog().puThread
        if detect_form() == "":
            notify.show(
                "info", title="", content=t("检测为git环境，需自行git pull并自行更新依赖"), parent=self.gui.showArea,
                icon=InfoBarIcon.INFORMATION, position=InfoBarPosition.BOTTOM, duration=-1,
            )
            if pu_thread is not None:
                pu_thread.stop()
            return True
        self.gui.updaterStateTooltip = StateToolTip("Updating", t("过程会涉及代码与依赖的更新，请稍等片刻.."), self.gui.showArea)
        self.gui.updaterStateTooltip.move(self.gui.updaterStateTooltip.getSuitablePos())
        self.gui.updaterStateTooltip.show()
        if pu_thread is not None:
            pu_thread.update_signal.emit()
        return True

    def show_release_note(self, note):
        def _format_note(raw_note: str) -> str:
            head = raw_note.split("\n---")[0]
            return re.sub(r"\s*\(\s*[0-9a-f]{40}.*\)", "", head)

        html_text = MarkdownConverter.convert_html(_format_note(str(note or "")))
        self.textBrowser.setHtml(html_text)
        self._sync_responsive_bounds()
        if getattr(self.gui, "conf_dia", None) is not None:
            self.gui.conf_dia.hide()
        self.open()
