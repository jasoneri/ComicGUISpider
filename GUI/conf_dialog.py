#!/usr/bin/python
# -*- coding: utf-8 -*-
import ast
import json
import pathlib
import codecs
from functools import partial

import yaml
from PySide6 import QtCore, QtWidgets
from PySide6.QtWidgets import QSizePolicy, QFileDialog, QCompleter
from PySide6.QtCore import QRect, QStringListModel
from qframelesswindow import FramelessDialog
from qfluentwidgets import (
    Action, FluentIcon as FIF, PushButton, PrimaryPushButton, PrimarySplitPushButton,
    TransparentPushButton, TransparentToolButton, PushSettingCard, InfoBarPosition,
    TransparentToggleToolButton, InfoBarIcon, ComboBox, TeachingTipTailPosition,
    PrimaryToolButton, RoundMenu, TogglePushButton, qconfig,
)
import uncurl

from assets import res
from variables import SPIDERS, SPIDERS_LABELS, COOKIES_PLACEHOLDER, COOKIES_SUPPORT, LANG, CGS_DOC
from utils import conf, convert_punctuation as cp, exc_p, curr_os, ori_path
from utils.config.rule import CgsRuleMgr
from GUI.thread import ProjUpdateThread
from GUI.uic.conf_dia import Ui_Dialog as Ui_ConfDialog
from GUI.manager import Updater
from GUI.core.anim import PopupAnimator
from GUI.core import notify
from GUI.core.timer import safe_single_shot
from GUI.uic.qfluent.components import DoHButtonController
from GUI.uic.qfluent.components.icons import CgsIcon
from GUI.core.theme import theme_mgr
from utils.config.qc import cgs_cfg
from GUI.uic.qfluent.components import (
    SupportView, CustomFlyout, CustomTeachingTip, ExpandSettings, TextEditWithBg
)
from GUI.uic.qfluent.components.site_toggle_grid import SiteToggleGrid
from GUI.uic.qfluent.components.cookie_card import CookieCardWidget, CookieCardFlyoutView


class SvPathCard(PushSettingCard):
    def __init__(self, parent=None):
        super().__init__(res.GUI.Uic.sv_path_desc_tip, FIF.DOWNLOAD, res.GUI.Uic.sv_path_desc, "D:/Comic", parent)
        self.conf_dia = parent
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.titleLabel.setMinimumWidth(68)
        self.contentLabel.setMinimumWidth(68)
        self.contentLabel.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.hBoxLayout.setContentsMargins(10, 0, 0, 0)
        for idx in (1, 3, 6):
            if idx < self.hBoxLayout.count():
                sp = self.hBoxLayout.itemAt(idx).spacerItem()
                if sp is not None:
                    sp.changeSize(10, 0, QSizePolicy.Fixed, QSizePolicy.Minimum)
        self.hBoxLayout.setStretchFactor(self.vBoxLayout, 1)
        if self.hBoxLayout.count() > 4:
            self.hBoxLayout.setStretch(4, 0)
        self.clicked.connect(self._onSelectFolder)

    def _onSelectFolder(self):
        folder = QFileDialog.getExistingDirectory(self, res.GUI.Uic.sv_path_desc_tip)
        if folder:
            wanted_p = pathlib.Path(folder)
            cgs_path = exc_p
            cgs_flag = str(wanted_p).startswith(str(cgs_path))
            drive_flag = len(wanted_p.parts) == 1 and wanted_p.drive
            if cgs_flag or drive_flag:
                notify.show(
                    "error", title="", content=res.GUI.Uic.confDia_svPathWarning, parent=self.conf_dia,
                    url=f"{CGS_DOC}/config/#配置项-对应-yml-字段", url_name="conf desc",
                    position=InfoBarPosition.TOP, duration=-1, icon=InfoBarIcon.ERROR)
                return
            self.setContent(folder)


class SiteChoicePanel(SiteToggleGrid):
    """ConfDialog adapter: toggle = chooseBox site visibility (cgs_cfg.site_choices)."""

    def __init__(self, conf_dia):
        self.conf_dia = conf_dia
        super().__init__(
            conf_dia,
            site_indexes=list(SPIDERS_LABELS.keys()),
            labels=SPIDERS_LABELS,
        )
        self.setMinimumWidth(450)
        self.bind_handlers(
            is_checked=lambda site_index: site_index not in cgs_cfg.site_choices.hidden(SPIDERS_LABELS.keys()),
            set_checked=self._set_site_visible,
        )

    def _set_site_visible(self, site_index: int, visible: bool):
        cgs_cfg.site_choices.set_hidden(site_index, not visible, SPIDERS_LABELS.keys())
        self.conf_dia.gui.site_choice_combo.set_site_visible(site_index, visible)
        self.conf_dia.gui.refresh_lifecycle_state()


class ConfDialog(FramelessDialog, Ui_ConfDialog):
    def __init__(self, parent=None):
        super(ConfDialog, self).__init__(parent)
        self._init_flag = True
        self._site_choice_tip = None
        self._tour_overlay = None
        self.puThread = None
        self.gui = parent
        self.setupUi(self)

    def _sync_dialog_width(self):
        if not self._adv_content.expanded_state:
            target_w = 800
        else:
            lay = self.verticalLayout_5
            hint_w = max(800, lay.sizeHint().width() + 24, lay.minimumSize().width() + 24)
            target_w = min(self.maximumWidth(), hint_w)
        if self.width() != target_w:
            self.resize(target_w, self.height())

    def setupUi(self, Dialog):
        super(ConfDialog, self).setupUi(Dialog)
        Dialog.setMinimumSize(QtCore.QSize(800, 336))
        Dialog.setMaximumSize(QtCore.QSize(1280, 720))
        Dialog.resize(800, 336)
        self.titleBar.closeBtn.hide()
        self.retranslateUiAgain(Dialog)
        self.acceptBtn.clicked.connect(self.save_conf)
        self.acceptBtn.setIcon(FIF.SAVE)
        self.cancelBtn.setIcon(FIF.CLOSE)
        self.insert_btn()
        self._preset()
        self._repaint_textEdit()
        self._sync_dialog_width()

    def retranslateUiAgain(self, Dialog):
        self.langBox = ComboBox(Dialog)
        self.langBox.setObjectName("langBox")
        self.langBox.setCurrentIndex(-1)
        self.pypiSourceBox = ComboBox(Dialog)
        self.pypiSourceBox.setObjectName("pypiSourceBox")
        _translate = QtCore.QCoreApplication.translate
        self.label_2.setText(_translate("Dialog", res.GUI.Uic.confDia_labelLogLevel))
        self.label_4.setText(_translate("Dialog", res.GUI.Uic.confDia_labelProxy))
        self.label_completer.setText(_translate("Dialog", res.GUI.Uic.confDia_labelPreset))
        self.clip_read_numLabel.setText(_translate("Dialog", res.GUI.Uic.confDia_labelClipNum))
        self.dledHandleLabel.setText(_translate("Dialog", res.GUI.Uic.confDia_dledHandle))
        self.concurr_numLabel.setText(_translate("Dialog", res.GUI.Uic.confDia_labelConcurrNum))
        self.pypiSourceBox.addItem("")
        self.pypiSourceBox.addItem("")
        self.pypiSourceBox.addItem("")
        self.pypiSourceBox.addItem("")
        self.pypiSourceBox.setItemText(0, _translate("Dialog", "pypi"))
        self.pypiSourceBox.setItemText(1, _translate("Dialog", "清华源"))
        self.pypiSourceBox.setItemText(2, _translate("Dialog", "阿里源"))
        self.pypiSourceBox.setItemText(3, _translate("Dialog", "华为源"))
        self.dledHandleBox.addItem("")
        self.dledHandleBox.addItem("")
        self.dledHandleBox.setItemText(0, _translate("Dialog", "-"))
        self.dledHandleBox.setItemText(1, _translate("Dialog", ".cbz"))
        self.dledHandleBox.setCurrentIndex(0)
        
        for k, ui_key in LANG.items():
            self.langBox.addItem(ui_key, userData=k)

    def _repaint_textEdit(self):
        for imge in ("cookies", "completer", "custom_map"):
            imgew = f"{imge}Edit"
            _ = getattr(self, imgew, None)
            if _:
                _.setParent(None)
                _.deleteLater()
            textEditWidget = TextEditWithBg(self)
            textEditWidget.setObjectName(imgew)
            textEditWidget.set_fixed_image(f":/configDialog/{imge}.png")
            setattr(self, imgew, textEditWidget)
            getattr(self, f"horizontalLayout_label_{imge}").insertWidget(1, textEditWidget)
        self.completerEdit.setMinimumHeight(96)
        self.cookiesEdit.setFixedHeight(92)
        self.custom_mapEdit.setFixedHeight(92)
        self.cookieCard = CookieCardWidget(self, on_import_text=self._apply_imported_cookie_text)
        self.cookieCard.hide()
        self.cookiesEdit.textChanged.connect(self._sync_cookie_card)
        self.cookieFlyoutBtn.clicked.connect(self._open_cookie_flyout)
        tip = QtCore.QCoreApplication.translate("Dialog", F"idx corresponds/序号对应：\n{json.dumps(SPIDERS)}")
        self.completerEdit.setToolTip(tip)
        self.label_completer.setToolTip(tip)

    def _preset(self):
        self.sv_path_card = SvPathCard(self)
        self.topLayout.insertWidget(0, self.sv_path_card)
        
        completer = QCompleter(cgs_cfg.proxyHistory.value)
        completer.setFilterMode(QtCore.Qt.MatchStartsWith)
        completer.setCompletionMode(QCompleter.PopupCompletion)
        self.proxiesEdit.setCompleter(completer)
        self.proxiesEdit.setClearButtonEnabled(True)
        self.logPathBtn = TransparentToolButton(CgsIcon.CONFIG_LOG)
        self.logPathBtn.setIconSize(QtCore.QSize(24, 24))
        self.dohBtn = PrimaryPushButton("DoH", self)
        self.dohBtn.setMinimumWidth(54)
        self.dohBtn.setMaximumSize(QtCore.QSize(80, 16777215))
        self.horizontalLayout_log_level.addWidget(self.logPathBtn)
        self.horizontalLayout_log_level.addWidget(self.dohBtn)
        self.dohController = DoHButtonController(self.dohBtn, parent=self)

    def insert_btn(self):
        self.clipDbBtn = PrimaryPushButton(FIF.FOLDER_ADD, res.GUI.Uic.confDia_labelClipDb)
        self.clipDbBtn.setMinimumWidth(max(108, self.clipDbBtn.sizeHint().width()))
        self.clipLayout.setSpacing(8)
        self.clipLayout.insertWidget(0, self.clipDbBtn)
        self.dledHandleBox.setMinimumWidth(72)
        self.mixHLayout.setSpacing(4)
        for i in range(self.mixHLayout.count()):
            sp = self.mixHLayout.itemAt(i).spacerItem()
            if sp is not None:
                sp.changeSize(4, 20, QSizePolicy.Expanding, QSizePolicy.Minimum)

        self.bottom_btn_horizontalLayout.setSpacing(6)
        for i in range(self.bottom_btn_horizontalLayout.count()):
            sp = self.bottom_btn_horizontalLayout.itemAt(i).spacerItem()
            if sp is not None:
                sp.changeSize(4, 20, QSizePolicy.Expanding, QSizePolicy.Minimum)
        self.descBtn = PrimarySplitPushButton(FIF.LIBRARY, res.GUI.Uic.confDia_descBtn, self)
        self.descBtn.setSizePolicy(QSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed))
        self.descBtn.setMaximumHeight(32)
        self.desc_menu = RoundMenu(parent=self)
        self.desc_menu.addAction(Action(
            FIF.HOME,
            res.GUI.Uic.confDia_guideMain,
            triggered=self._replay_main_tour,
        ))
        self.desc_menu.addAction(Action(
            FIF.SETTING,
            res.GUI.Uic.confDia_guideConf,
            triggered=lambda: self.start_tour(replay=True),
        ))
        self.desc_menu.addAction(Action(
            FIF.GLOBE,
            res.GUI.Uic.confDia_guideBrowser,
            triggered=self._replay_browser_tour,
        ))
        self.desc_menu.addAction(Action(
            FIF.APPLICATION,
            res.GUI.Uic.confDia_guideTool,
            triggered=self._replay_tool_tour,
        ))
        self.descBtn.setFlyout(self.desc_menu)
        self.updateBtn = PushButton(FIF.UPDATE, res.GUI.Uic.confDia_updateBtn)
        self.updateBtn.setSizePolicy(QSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed))
        self.updateBtn.setMaximumSize(QtCore.QSize(110, 32))
        self.monitorBtn = PushButton(CgsIcon.CONFIG_MONITOR, res.GUI.Uic.confDia_monitorBtn)
        self.supportBtn = TransparentPushButton(FIF.GAME, res.GUI.Uic.confDia_supportBtn)
        self.siteChoiceBtn = TransparentPushButton(FIF.VIEW, res.GUI.Uic.confDia_siteChoiceBtn)
        self.serverModeBtn = TransparentPushButton(FIF.MINIMIZE, "CGS Server")

        self.bottom_btn_horizontalLayout.insertWidget(0, self.supportBtn)
        self.bottom_btn_horizontalLayout.insertWidget(0, self.monitorBtn)
        self.bottom_btn_horizontalLayout.insertWidget(0, self.updateBtn)
        self.bottom_btn_horizontalLayout.insertWidget(0, self.descBtn)
        self.bottom_btn_horizontalLayout.insertWidget(4, self.siteChoiceBtn)
        self.bottom_btn_horizontalLayout.insertWidget(5, self.serverModeBtn)

        self.isDeduplicate = TransparentToggleToolButton(FIF.FILTER)
        self.addUuid = TransparentToggleToolButton(FIF.FLAG)
        self.darkTheme = TransparentToggleToolButton(FIF.QUIET_HOURS)
        self.mixHLayout.addWidget(self.isDeduplicate)
        self.mixHLayout.addWidget(self.addUuid)
        self.mixHLayout.addWidget(self.darkTheme)
        self.siteStatusLine = QtWidgets.QFrame(self)
        self.siteStatusLine.setFrameShape(QtWidgets.QFrame.VLine)
        self.siteStatusLine.setFrameShadow(QtWidgets.QFrame.Sunken)
        self.siteStatusHbox = QtWidgets.QHBoxLayout()
        self.clearSiteStatusBtn = PrimaryToolButton(FIF.BROOM, self)
        self.siteStatusHbox.addWidget(self.siteStatusLine)
        self.siteStatusHbox.addWidget(self.clearSiteStatusBtn)
        self.mixHLayout.addLayout(self.siteStatusHbox)
        self.siteStatusHbox.setEnabled(False)
        self.siteStatusLine.hide()
        self.clearSiteStatusBtn.hide()

        is_en = getattr(conf, "lang", "zh_CN") == "en_US"
        self.compactHeaderBtn = TogglePushButton(
            FIF.LAYOUT, "Compact Mini Deck" if is_en else "紧凑悬浮舱", self
        )
        self.compactHeaderBtn.setObjectName("compactHeaderBtn")
        self.groupBySiteBtn = TogglePushButton(
            FIF.APPLICATION, "Group by Site" if is_en else "任务面板按站点分组", self
        )
        self.groupBySiteBtn.setObjectName("groupBySiteBtn")

        self.advBtn = TransparentPushButton(FIF.MORE, res.GUI.Uic.confDia_show_adv_settings, self)
        self._adv_content = ExpandSettings(self)
        self.expandLayout.insertWidget(0, self.advBtn)
        self.expandLayout.addWidget(self._adv_content)
        
        # 添加cookie类型选项
        support = list(COOKIES_PLACEHOLDER.keys())
        for cookie_type in support:
            self.cookiesBox.addItem(cookie_type)
        self.cookiesBox.setCurrentText(support[0])

    def bind_logic(self):
        def _open_docs(_p=""):
            self.gui.open_url_by_browser(f"{CGS_DOC}{_p}")
        self.descBtn.clicked.connect(lambda: _open_docs(""))
        self.monitorBtn.clicked.connect(lambda: _open_docs("/deploy/monitor"))
        self.logPathBtn.clicked.connect(lambda: curr_os.open_folder(ori_path.joinpath("log")))
        def _switch_mode(checked: bool):
            theme_mgr.set_dark(checked, save=True)
        self.darkTheme.toggled.connect(_switch_mode)
        theme_mgr.subscribe(self._sync_dark_theme_button)
        self.destroyed.connect(lambda _obj=None: theme_mgr.unsubscribe(self._sync_dark_theme_button))
        self.clearSiteStatusBtn.clicked.connect(self._clear_site_status)
        self.refresh_site_status_btn()
        def _regular_update():
            if self.puThread is not None and self.puThread.isRunning():
                return
            self.puThread = ProjUpdateThread(self)
            Updater(self.gui).run()
        self.updateBtn.clicked.connect(_regular_update)
        def set_clipDb():
            file, _ = QFileDialog.getOpenFileName(self, "select DB", "", "Ditto (*.db);;Maccy (*.sqlite)")
            if not file:
                return
            conf.update(clip_db=file)
            notify.show(
                "success", title="", content="set db success", duration=3000, parent=self,
                position=InfoBarPosition.TOP
            )
        self.clipDbBtn.clicked.connect(set_clipDb)
        self.supportBtn.clicked.connect(lambda: CustomFlyout.make(view=SupportView(self), target=self.supportBtn, parent=self))
        self.siteChoiceBtn.clicked.connect(self._show_site_choice_tip)
        self.serverModeBtn.clicked.connect(lambda: self.gui.request_server_mode_switch(self))
        def _tip_lang_change(idx):
            if self.langBox.itemData(idx) != conf.lang:
                notify.show(
                    "success", title="", content=res.GUI.ui_lang_need_reboot,
                    position=InfoBarPosition.TOP,
                    duration=5000, parent=self
                )
        self.langBox.activated.connect(_tip_lang_change)
        def _tip_meta_change(idx):
            n_dledHandle = self.dledHandleBox.itemText(idx)
            
            if self.sv_path_card.contentLabel.text() == str(conf.sv_path) and CgsRuleMgr.exists(conf.sv_path):
                is_valid, _msg = CgsRuleMgr.validate(conf.sv_path, n_dledHandle)
                if not is_valid:
                    notify.show("error", title="", content=_msg, duration=-1, parent=self,
                        position=InfoBarPosition.BOTTOM_LEFT)
                    self.dledHandleBox.setCurrentText(conf.downloaded_handle)
                    return

            match n_dledHandle:
                case ".cbz":
                    _meta_tip = res.GUI.Uic.confDia_n_dledHandle
                case _:
                    _meta_tip = ""
            if _meta_tip:
                notify.show(
                    "success", title="", content=_meta_tip,
                    position=InfoBarPosition.TOP,
                    duration=5000, parent=self
                )
        self.dledHandleBox.activated.connect(_tip_meta_change)
        self.cookiesBox.currentTextChanged.connect(self._on_cookie_type_changed)
        def _tip_on(is_checked: bool, tip_content=None):
            if is_checked:
                notify.show(
                    "success", title="", content=tip_content,
                    position=InfoBarPosition.TOP,
                    duration=4000, parent=self
                )
        self.isDeduplicate.toggled.connect(partial(_tip_on, tip_content=res.GUI.Uic.confDia_tip_deduplicate_on))
        self.addUuid.toggled.connect(partial(_tip_on, tip_content=res.GUI.Uic.confDia_tip_adduuid_on))
        self.kbShowDhb.checkedChanged.connect(partial(_tip_on, tip_content=res.GUI.Uic.confDia_tip_kbshowdhb_on))
        def _on_compact_header(checked: bool):
            cgs_cfg.compactHeader.value = bool(checked)
            cgs_cfg.save()
            if hasattr(self.gui, "apply_compact_header"):
                self.gui.apply_compact_header(bool(checked))
            if checked:
                msg = (
                    "Compact mini deck enabled"
                    if getattr(conf, "lang", "zh_CN") == "en_US"
                    else "已开启紧凑悬浮舱模式"
                )
                notify.show(
                    "success", title="", content=msg,
                    position=InfoBarPosition.TOP, duration=3000, parent=self,
                )

        def _on_group_by_site(checked: bool):
            cgs_cfg.TaskPanelGroupBySite.value = bool(checked)
            cgs_cfg.save()
            task_mgr = getattr(self.gui, "task_mgr", None)
            if task_mgr is not None and hasattr(task_mgr, "set_grouped"):
                task_mgr.set_grouped(bool(checked))
            if checked:
                msg = (
                    "Task panel grouped by site"
                    if getattr(conf, "lang", "zh_CN") == "en_US"
                    else "已开启任务面板按站点分组"
                )
                notify.show(
                    "success", title="", content=msg,
                    position=InfoBarPosition.TOP, duration=3000, parent=self,
                )

        self.compactHeaderBtn.toggled.connect(_on_compact_header)
        self.groupBySiteBtn.toggled.connect(_on_group_by_site)
        def _on_skip_dev_changed(checked: bool):
            conf.update(skipDev=checked)
            self.gui.update_notifier.refresh_badges()
        self.skipDev.checkedChanged.connect(_on_skip_dev_changed)

    def refresh_site_status_btn(self):
        """有任一站点在当前 6 小时时隙留有缓存时显示清除按钮，否则隐藏。"""
        active = cgs_cfg.preprocess_verdicts.has_active_entry()
        self.siteStatusLine.setVisible(active)
        self.clearSiteStatusBtn.setVisible(active)

    def _clear_site_status(self):
        cgs_cfg.preprocess_verdicts.clear()
        self.refresh_site_status_btn()
        notify.show(
            "success", title="", content=res.GUI.Uic.confDia_cleared_site_status, duration=3000, parent=self,
            position=InfoBarPosition.TOP
        )

    def _show_site_choice_tip(self):
        if self._site_choice_tip is not None:
            self._site_choice_tip.close()
        panel = SiteChoicePanel(self)
        select_all_button = TransparentToolButton(FIF.CHECKBOX, self)
        select_all_button.clicked.connect(
            lambda: panel.set_all_sites_selected(not panel.all_sites_selected())
        )
        tip = CustomTeachingTip.create(
            [panel], target=self.siteChoiceBtn, parent=self,
            closeButtonBelows=(select_all_button,), tailPosition=TeachingTipTailPosition.TOP,
        )
        self._site_choice_tip = tip
        tip.destroyed.connect(lambda *_args: setattr(self, "_site_choice_tip", None))

    def show_self(self):  # can't naming `show`. If done, just run code once
        # 1. Text类配置
        for _ in ('proxies', 'custom_map', "completer"):
            getattr(self, f"{_}Edit").setText(self.transfer_to_gui(getattr(conf, _) or ""))
        # 处理cookies配置
        self._load_cookie_config()
        # 2. CheckBox类配置
        for _ in ('addUuid', 'isDeduplicate', "kbShowDhb", "skipDev"):
            w = getattr(self, f"{_}")
            with QtCore.QSignalBlocker(w):
                w.setChecked(getattr(conf, f"{_}"))
        with QtCore.QSignalBlocker(self.compactHeaderBtn):
            self.compactHeaderBtn.setChecked(bool(cgs_cfg.compactHeader.value))
        with QtCore.QSignalBlocker(self.groupBySiteBtn):
            self.groupBySiteBtn.setChecked(bool(cgs_cfg.TaskPanelGroupBySite.value))
        self._adv_content.sync_postprocess_controls()
        self._sync_dark_theme_button()
        # 3. SpinBox类配置
        for _ in ('clip_read_num', 'concurr_num'):
            getattr(self, f"{_}Edit").setValue(int(getattr(conf, _)))
        self._sync_dialog_width()
        abs_y = self.gui.y()-self.height()+30
        pos = (self.gui.x(), abs_y if abs_y > 0 else 0)
        target_rect = QRect(*pos, self.width(), self.height())
        self.move(*pos)
        PopupAnimator.show(self, target_rect, duration_ms=500, direction="up")
        # 4. SettingCard卡片类配置
        self.sv_path_card.setContent(str(getattr(conf, "sv_path")))
        # 5. ComboBox类
        self.logLevelComboBox.setCurrentIndex(self.logLevelComboBox.findText(getattr(conf, "log_level")))
        self.pypiSourceBox.setCurrentIndex(getattr(conf, "pypi_source"))
        self.langBox.setCurrentIndex(self.langBox.findData(getattr(conf, "lang")))
        self.dledHandleBox.setCurrentIndex(self.dledHandleBox.findText(getattr(conf, "downloaded_handle")))
        self.refresh_site_status_btn()
        # 仅当 初次confdia ui创建 & conf值设入ui后，才绑定槽函数
        if self._init_flag:
            self.bind_logic()
            self._init_flag = False
        safe_single_shot(560, self._maybe_auto_start_tour)

    def _replay_main_tour(self):
        if self._tour_overlay is not None:
            self._tour_overlay.dismiss()
        self.reject()
        if self.gui is not None and hasattr(self.gui, "start_tour"):
            safe_single_shot(80, lambda: self.gui.start_tour(replay=True))

    def _replay_browser_tour(self):
        if self._tour_overlay is not None:
            self._tour_overlay.dismiss()
        self.reject()
        if self.gui is not None and hasattr(self.gui, "replay_browser_tour"):
            safe_single_shot(80, self.gui.replay_browser_tour)

    def _replay_tool_tour(self):
        if self._tour_overlay is not None:
            self._tour_overlay.dismiss()
        self.reject()
        if self.gui is not None and hasattr(self.gui, "replay_tool_tour"):
            safe_single_shot(80, self.gui.replay_tool_tour)

    def _ensure_tour_overlay(self):
        if self._tour_overlay is None:
            from GUI.uic.qfluent.components.tour import CoachmarkTourOverlay
            self._tour_overlay = CoachmarkTourOverlay(self)
        return self._tour_overlay

    def start_tour(self, *, replay: bool = False) -> bool:
        from GUI.manager.tour import (
            build_conf_tour_steps,
            mark_conf_tour_seen,
            should_auto_start_conf_tour,
        )
        if not replay and not should_auto_start_conf_tour():
            return False
        overlay = self._ensure_tour_overlay()
        return overlay.start(
            build_conf_tour_steps(self),
            on_complete=lambda _reason: mark_conf_tour_seen(),
        )

    def _maybe_auto_start_tour(self):
        if not self.isVisible():
            return
        self.start_tour(replay=False)

    def hideEvent(self, event):
        if self._tour_overlay is not None and self._tour_overlay.is_running:
            self._tour_overlay.dismiss()
        super().hideEvent(event)

    def _on_cookie_type_changed(self, cookie_type):
        conf.cookies.switch(cookie_type)
        self._update_cookie_display()

    def _load_cookie_config(self):
        current_type = conf.cookies.current_type
        self.cookiesBox.setCurrentText(current_type)
        self._update_cookie_display()

    def _update_cookie_display(self):
        self.cookiesEdit.setText(self.transfer_to_gui(conf.cookies.show(), is_cookies=True))
        self.cookiesEdit.setPlaceholderText(COOKIES_PLACEHOLDER.get(conf.cookies.current_type, ""))
        self._sync_cookie_card()

    def _sync_cookie_card(self):
        site = self.cookiesBox.currentText() or conf.cookies.current_type
        diag = self.cookieCard.set_raw_text(site, self.cookiesEdit.toPlainText())
        if diag.status == "ok":
            self.cookieFlyoutBtn.setText("🟢 已就绪")
        elif diag.status == "missing":
            self.cookieFlyoutBtn.setText("🟡 缺字段")
        else:
            self.cookieFlyoutBtn.setText("📋 导入")

    def _open_cookie_flyout(self):
        site = self.cookiesBox.currentText() or conf.cookies.current_type
        view = CookieCardFlyoutView(
            site,
            self.cookiesEdit.toPlainText(),
            on_import_text=self._apply_imported_cookie_text,
            parent=self,
        )
        CustomFlyout.make(view=view, target=self.cookieFlyoutBtn, parent=self)

    def _apply_imported_cookie_text(self, formatted_text: str):
        self.cookiesEdit.setText(formatted_text)

    def _sync_dark_theme_button(self, _theme=None):
        self.darkTheme.blockSignals(True)
        self.darkTheme.setChecked(theme_mgr.is_dark)
        self.darkTheme.blockSignals(False)

    @staticmethod
    def transfer_to_gui(val, is_cookies=False) -> str:
        if isinstance(val, list):
            return ",".join(val)
        elif isinstance(val, dict):
            if not val:
                return ""
            if is_cookies:
                return "{\n" + \
            "\n".join([f"{k!r}: {v!r}," for k, v in val.items()]) + "\n}"
            return "\n".join([f"{k}: {v}" for k, v in val.items()]).replace("'", "")
            # return yaml.dump(val, allow_unicode=True)
        else:
            return str(val)

    def save_conf(self, _checked=False, *, raise_on_invalid=False):
        sv_path = self.sv_path_card.contentLabel.text()
        n_dledHandle = self.dledHandleBox.currentText()
        
        is_valid, _msg = CgsRuleMgr.validate(pathlib.Path(sv_path), n_dledHandle)
        if not is_valid:
            if raise_on_invalid:
                raise ValueError(f"{_msg}\nconf save fail")
            notify.show("error", title="", content=f"{_msg}\n❌conf save fail", duration=-1,
                parent=self.gui.showArea, position=InfoBarPosition.BOTTOM)
            return False
        
        self.format_cookie()

        proxies_text = cp(self.proxiesEdit.text()).replace(" ", "")
        if proxies_text:
            history = cgs_cfg.proxyHistory.value
            entries = [e for e in proxies_text.split(",") if e]
            for entry in entries:
                if entry not in history:
                    history = [entry] + history
            cgs_cfg.proxyHistory.value = history
            cgs_cfg.save()
            self.proxiesEdit.completer().setModel(QStringListModel(history))

        config = {
            "sv_path": sv_path,
            "log_level": getattr(self, "logLevelComboBox").currentText(),
            "lang": getattr(self, "langBox").currentData(),
            "downloaded_handle": getattr(self, "dledHandleBox").currentText(),
            "concurr_num": getattr(self, "concurr_numEdit").value(),
            "isDeduplicate": getattr(self, "isDeduplicate").isChecked(),
            "addUuid": getattr(self, "addUuid").isChecked(),
            "kbShowDhb": getattr(self, "kbShowDhb").isChecked(),
            "skipDev": getattr(self, "skipDev").isChecked(),
            "proxies": cp(self.proxiesEdit.text()).replace(" ", "").split(",") if self.proxiesEdit.text() else None,
            "pypi_source": getattr(self, "pypiSourceBox").currentIndex(),
            "custom_map": yaml.safe_load(cp(getattr(self, "custom_mapEdit").toPlainText())),
            "completer": yaml.safe_load(cp(getattr(self, "completerEdit").toPlainText())),
            "clip_read_num": getattr(self, "clip_read_numEdit").value(),
        }
        conf.update(**config)
        qconfig.set(cgs_cfg.postprocessImageFormat, str(self.postprocessImageFormatBox.currentData() or "keep"))
        qconfig.set(cgs_cfg.postprocessSkipCorrupt, bool(self.postprocessSkipCorruptCheck.isChecked()))
        qconfig.set(cgs_cfg.comicInfoEnabled, bool(self.comicInfoCheck.isChecked()))
        cgs_cfg.save()
        if self.gui is not None and getattr(self.gui, "rv_mgr", None) is not None:
            self.gui.rv_mgr.sync_context()
        return True

    def format_cookie(self):
        """格式化并保存当前cookiesEdit的内容到当前所选"""
        cookies_str = cp(getattr(self, "cookiesEdit").toPlainText()).replace("cookies = ", "")
        if cookies_str:
            try:
                if cookies_str.startswith("curl"):
                    cookies_str = codecs.decode(cookies_str, 'unicode_escape')
                    context = uncurl.parse_context(cookies_str)
                    cookie_data = dict(context.cookies)
                else:
                    try:
                        evaluated = ast.literal_eval(cookies_str)
                        assert isinstance(evaluated, dict)
                        cookie_data = dict(evaluated)
                    except (SyntaxError, ValueError, AssertionError):
                        from utils.cookie_manager import parse_cookies_text
                        cookie_data = parse_cookies_text(cookies_str)
            except (SyntaxError, ValueError, AssertionError) as e:
                self.cookiesEdit.setText("")
                raise SyntaxError(res.GUI.cookies_copy_err)
        else:
            cookie_data = {}

        # 验证并精简cookie_data到required_fields
        current_type = conf.cookies.current_type
        required_fields = COOKIES_SUPPORT.get(current_type, set())
        if required_fields and cookie_data:
            cookie_keys = set(cookie_data.keys())
            if not required_fields.issubset(cookie_keys):
                missing_keys = required_fields - cookie_keys
                raise ValueError(f"miss cookies: {', '.join(missing_keys)}")
            # 精简cookie_data，只保留required_fields中的字段
            cookie_data = {key: cookie_data[key] for key in required_fields}

        conf.cookies.update_current(cookie_data)
