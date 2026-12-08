#!/usr/bin/python
# -*- coding: utf-8 -*-
import re

from PySide6.QtCore import Qt
from qfluentwidgets import (
    TextBrowser, SubtitleLabel, StateToolTip, PushButton, InfoBarIcon, InfoBarPosition
)

from assets import res
from deploy.update_unified import detect_form
from utils.docs import MarkdownConverter
from GUI.core import notify
from GUI.uic.qfluent.components.in_window_dialog import InWindowModalLayer


class UpdaterMessageBox(InWindowModalLayer):
    def __init__(self, title, parent=None, tag_name=""):
        super().__init__(parent)
        self.gui = parent
        self.tag_name = tag_name
        self.yesButton.setText(res.Updater.update_ensure)
        self.textBrowser = TextBrowser(self.widget)
        self.textBrowser.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.textBrowser.setMinimumHeight(240)
        if title:
            self.titleLabel = SubtitleLabel(title, self.widget)
            self.titleLabel.setWordWrap(True)
            self.viewLayout.addWidget(self.titleLabel)
        self.viewLayout.addWidget(self.textBrowser)
        if parent is not None:
            min_w = min(max(520, int(parent.width() * 0.8)), max(520, parent.width() - 48))
            self.widget.setMinimumWidth(min_w)

        self.skipButton = PushButton(res.Updater.skip_this_ver, self.buttonGroup)
        self.buttonLayout.insertWidget(0, self.skipButton)
        self.skipButton.clicked.connect(self._on_skip_version)

    def _on_skip_version(self):
        if self.tag_name:
            self.gui.update_notifier.on_version_skipped(self.tag_name)
        self.reject()

    def validate(self):
        pu_thread = self.gui.ensure_conf_dialog().puThread
        if detect_form() == "":
            notify.show(
                "info", title="", content=res.Updater.git_update_desc, parent=self.gui.showArea,
                icon=InfoBarIcon.INFORMATION, position=InfoBarPosition.BOTTOM, duration=-1,
            )
            if pu_thread is not None:
                pu_thread.stop()
            return True
        self.gui.updaterStateTooltip = StateToolTip("Updating", res.Updater.doing, self.gui.showArea)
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
        if getattr(self.gui, "conf_dia", None) is not None:
            self.gui.conf_dia.hide()
        self.open()
