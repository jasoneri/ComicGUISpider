#!/usr/bin/python
# -*- coding: utf-8 -*-
import re

from PySide6.QtCore import Qt
from GUI.core.timer import safe_single_shot
from qfluentwidgets import (
    TextBrowser, SubtitleLabel, StateToolTip, PushButton
)

from assets import res
from utils import code_env
from utils.docs import MarkdownConverter
from GUI.uic.qfluent.components.cust import CustomInfoBar
from GUI.uic.qfluent.components.in_window_dialog import InWindowModalLayer


class UpdaterMessageBox(InWindowModalLayer):
    def __init__(self, title, parent=None, tag_name=""):
        super().__init__(parent)
        self.gui = parent
        self.tag_name = tag_name
        self.yesButton.setText(res.Updater.update_ensure)
        self.textBrowser = TextBrowser(self.widget)
        # self.textBrowser.setWordWrapMode(QtGui.QTextOption.NoWrap)  # 禁用自动换行
        self.textBrowser.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)  # 需要时显示水平滚动条
        if title:
            self.titleLabel = SubtitleLabel(title, self.widget)
            self.viewLayout.addWidget(self.titleLabel)
        self.viewLayout.addWidget(self.textBrowser)
        if parent is not None:
            self.widget.setMinimumWidth(int(parent.width() * 0.8))

        self.skipButton = PushButton(res.Updater.skip_this_ver, self.buttonGroup)
        self.buttonLayout.insertWidget(0, self.skipButton)
        self.skipButton.clicked.connect(self._on_skip_version)

    def _on_skip_version(self):
        if self.tag_name:
            self.gui.update_notifier.on_version_skipped(self.tag_name)
        self.reject()

    def validate(self):
        if code_env == "git":
            CustomInfoBar.show_custom("", res.Updater.git_update_desc, self.gui.showArea, _type="INFORMATION")
            safe_single_shot(3000, self.gui.ensure_conf_dialog().puThread.update_signal.emit)
        else:
            self.gui.updaterStateTooltip = StateToolTip("Updating", res.Updater.doing, self.gui.showArea)
            self.gui.updaterStateTooltip.show()
            self.gui.ensure_conf_dialog().puThread.update_signal.emit()
        return True

    def show_release_note(self, note):
        def _format_note(note):
            note = note.split("\n---")[0]
            return re.sub(r'\s*\(\s*[0-9a-f]{40}.*\)', '', note)
        html_text = MarkdownConverter.convert_html(_format_note(note))
        self.textBrowser.setHtml(html_text)
        if getattr(self.gui, "conf_dia", None) is not None:
            self.gui.conf_dia.hide()
        self.open()
