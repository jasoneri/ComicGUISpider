from PySide6.QtCore import Qt, QTimer
from GUI.core import notify
from GUI.core.timer import safe_single_shot
from PySide6.QtWidgets import QHBoxLayout
from qfluentwidgets import (
    VBoxLayout, FlyoutViewBase, FlyoutAnimationType,
    InfoBadge, InfoBarPosition, StateToolTip
)

from GUI.uic.qfluent.components import CustomFlyout
from utils.i18n import t


class DomainToolView(FlyoutViewBase):
    @staticmethod
    def _staged_content():
        return (
            t("正在检测可用性..."),
            t("检测到网络波动，正在尝试备用线路..."),
            t("正在为您切换最快线路..."),
        )

    def __init__(self, gui):
        super().__init__(gui.BrowserWindow)
        self.gui = gui
        self.browser = gui.BrowserWindow
        self._loading_tooltip = None
        self._stage_timer = None
        self._stage_index = 0
        self.setupUi()

    def setupUi(self):
        self.main_layout = VBoxLayout(self)
        self.setLayout(self.main_layout)
        self.second_row = QHBoxLayout()
        self.second_row.setContentsMargins(0, 0, 0, 0)
        self.main_layout.addLayout(self.second_row)

    def show_loading(self):
        self._clear_badges()
        self._stage_index = 0
        self._loading_tooltip = StateToolTip(t("域名检测中"), self._staged_content()[0], self.browser)
        self._loading_tooltip.show()
        self._stage_timer = QTimer(self)
        self._stage_timer.setInterval(1500)
        self._stage_timer.timeout.connect(self._advance_stage)
        self._stage_timer.start()

    def _advance_stage(self):
        stages = self._staged_content()
        self._stage_index = min(self._stage_index + 1, len(stages) - 1)
        if self._loading_tooltip:
            self._loading_tooltip.setContent(stages[self._stage_index])

    def dismiss_loading(self):
        if self._stage_timer is not None:
            self._stage_timer.stop()
            self._stage_timer = None
        if self._loading_tooltip:
            self._loading_tooltip.close()
            self._loading_tooltip = None

    def display_results(self, available: set, unavailable: set):
        self.dismiss_loading()

        for domain in sorted(available):
            badge = InfoBadge.success(domain, parent=self)
            self.second_row.addWidget(badge)
        for domain in sorted(unavailable):
            badge = InfoBadge.error(domain, parent=self)
            self.second_row.addWidget(badge)
        self.layout().update()
        self.setFixedSize(self.layout().sizeHint())
        fly = CustomFlyout.make(
            view=self, target=self.gui, parent=self.gui,  
            aniType=FlyoutAnimationType.NONE
        )
        if self.browser.topHintBox.isChecked():
            self.browser.topHintBox.click()
        pos =  self.browser.pos()
        fly.move(pos.x(), pos.y()+40)

        if available:
            _domain = next(iter(sorted(available)))
            gui_site_runtime = self.gui.gui_site_runtime
            if gui_site_runtime is None:
                raise RuntimeError("gui_site_runtime unavailable for domain cache update")
            self.gui.gui_site_runtime = gui_site_runtime.persist_domain(_domain)
            t_f = self.gui.gui_site_runtime.domain_cache_path()
            prefix_tip = t("[%s]已设进下方临时文件，有效时间为一周\n[%s]\n", _domain, t_f)
            sc = 4
            notify.show(
                "success", title='', content=f"{prefix_tip}{t('CGS将在%s秒后重置当前搜索上下文以应用有效更改', str(sc))}",
                position=InfoBarPosition.TOP,
                duration=sc*1000, parent=self.browser
            )
            safe_single_shot(sc*1000, self.gui.reset_search_context)
        else:
            notify.show(
                "error", title='', content=t("域名全无效，请你自行检查，再次声明CGS并不能突破现网络环境去访问"),
                position=InfoBarPosition.TOP,
                duration=7500, parent=self.browser
            )

    def _clear_badges(self):
        while self.second_row.count():
            item = self.second_row.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
