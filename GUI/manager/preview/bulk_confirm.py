from PySide6.QtWidgets import QWidget

from qfluentwidgets import MessageBoxBase, SubtitleLabel

from assets import res as ori_res

BULK_EPISODE_CONFIRM_THRESHOLD = 100

_BULK_DEFAULTS = {
    "BulkConfirm_title": "确认批量入队",
    "BulkConfirm_body": "本次将提交 %s 话，是否继续？",
    "BulkConfirm_yes": "确认入队",
    "BulkConfirm_cancel": "取消",
}


def _bulk_text(key: str) -> str:
    value = str(getattr(ori_res.GUI, key))
    return _BULK_DEFAULTS[key] if value == f"GUI.{key}" else value


class BulkEpisodeConfirmDialog(MessageBoxBase):
    """Bulk-submit guard dialog. Parent MUST be the preview top-level window
    (gui.BrowserWindow) so the mask covers the whole preview (follow.py precedent)."""

    def __init__(self, parent: QWidget, count: int):
        super().__init__(parent)
        self.title_label = SubtitleLabel(_bulk_text("BulkConfirm_title"), self)
        self.viewLayout.addWidget(self.title_label)
        self.body_label = SubtitleLabel(_bulk_text("BulkConfirm_body") % count, self)
        self.viewLayout.addWidget(self.body_label)
        self.widget.setMinimumWidth(360)
        self.yesButton.setText(_bulk_text("BulkConfirm_yes"))
        self.cancelButton.setText(_bulk_text("BulkConfirm_cancel"))


def confirm_bulk_episode_submit(parent: QWidget, count: int) -> bool:
    dialog = BulkEpisodeConfirmDialog(parent, count)
    return bool(dialog.exec())
