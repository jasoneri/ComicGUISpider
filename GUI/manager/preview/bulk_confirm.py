from PySide6.QtWidgets import QWidget

from qfluentwidgets import MessageBoxBase, SubtitleLabel

from utils.i18n import t

BULK_EPISODE_CONFIRM_THRESHOLD = 100


class BulkEpisodeConfirmDialog(MessageBoxBase):
    """Bulk-submit guard dialog. Parent MUST be the preview top-level window
    (gui.BrowserWindow) so the mask covers the whole preview (follow.py precedent)."""

    def __init__(self, parent: QWidget, count: int):
        super().__init__(parent)
        self.title_label = SubtitleLabel(t("确认批量入队"), self)
        self.viewLayout.addWidget(self.title_label)
        self.body_label = SubtitleLabel(t("本次将提交 %s 话，是否继续？", count), self)
        self.viewLayout.addWidget(self.body_label)
        self.widget.setMinimumWidth(360)
        self.yesButton.setText(t("确认入队"))
        self.cancelButton.setText(t("取消"))


def confirm_bulk_episode_submit(parent: QWidget, count: int) -> bool:
    dialog = BulkEpisodeConfirmDialog(parent, count)
    return bool(dialog.exec())
