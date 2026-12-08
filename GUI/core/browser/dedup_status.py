from qfluentwidgets import TransparentPushButton

from utils import conf
from utils.i18n import t


class DedupStatusEntry:
    """预览工具栏的去重状态位：预览模式下展示未启用状态，点击打开设置窗。"""

    def __init__(self, browser):
        self._browser = browser
        self._preview_mode = True
        self._button = TransparentPushButton("去重: 未启用", browser.groupBox)
        self._button.setObjectName("dedupDisabledStatusBtn")
        self._button.hide()
        layout = browser.horizontalLayout_2
        insert_idx = layout.indexOf(browser.zoomOutBtn) + 1
        layout.insertWidget(insert_idx, self._button)
        self._button.clicked.connect(self._open_settings)

    def set_preview_mode(self, enabled: bool) -> None:
        """登录 / 挑战等纯页面模式隐藏预览专属状态位（与订阅入口同一开关，见 window_mode）。"""
        self._preview_mode = bool(enabled)
        self._sync()

    def sync(self):
        """重新同步状态位：预览发布与窗口激活（从设置窗回来）时调用。"""
        self._sync()

    def text(self) -> str:
        return self._button.text()

    def _sync(self):
        self._button.setVisible(self._preview_mode and not bool(conf.isDeduplicate))

    def _open_settings(self):
        self._browser.gui.ensure_conf_dialog().show_self()
