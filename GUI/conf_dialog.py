#!/usr/bin/python
# -*- coding: utf-8 -*-
import ast
import json
import pathlib
import codecs
import time
from functools import partial
from urllib.parse import urlparse

import yaml
from PySide6 import QtCore, QtWidgets
from PySide6.QtWidgets import QApplication, QSizePolicy, QFileDialog, QCompleter
from PySide6.QtCore import QRect, QStringListModel
from shiboken6 import isValid
from qframelesswindow import FramelessDialog
from qfluentwidgets import (
    Action, FluentIcon as FIF, PushButton, PrimaryPushButton, PrimarySplitPushButton,
    TransparentPushButton, TransparentToolButton, PushSettingCard, InfoBarPosition,
    TransparentToggleToolButton, InfoBarIcon, ComboBox, TeachingTipTailPosition,
    PrimaryToolButton, RoundMenu, ToggleButton, qconfig,
)
import uncurl

from variables import SPIDERS, SPIDERS_LABELS, COOKIES_PLACEHOLDER, COOKIES_SUPPORT, LANG, CGS_DOC, cgs_doc_url
from utils import conf, convert_punctuation as cp, exc_p, curr_os, ori_path
from utils.config.rule import CgsRuleMgr
from utils.env_probe import probe_dir_writable
from utils.i18n import compile_qm_async, get_language, normalize_language, t
from utils import restart as restart_utils
from GUI.thread import ProjUpdateThread
from GUI.uic.conf_dia import Ui_Dialog as Ui_ConfDialog
from GUI.manager import Updater
from GUI.core.anim import PopupAnimator
from GUI.core import notify
from GUI.core.timer import safe_single_shot
from GUI.uic.qfluent.components import DoHButtonController
from GUI.uic.qfluent.components.icons import CgsIcon
from GUI.core.theme import theme_mgr
from GUI.core.stage_settings import stage_settings
from utils.config.qc import cgs_cfg
from GUI.uic.qfluent.components import (
    DualBusyRingHost, SupportView, CustomFlyout, CustomTeachingTip, ExpandSettings, TextEditWithBg
)
from GUI.uic.qfluent.components.site_toggle_grid import SiteToggleGrid
from GUI.uic.qfluent.components.cookie_card import CookieCardWidget, CookieCardFlyoutView

AUTOSAVE_DEBOUNCE_MS = 500


def _parse_proxies_text(raw: str) -> tuple[list[str] | None, bool]:
    cleaned = cp(str(raw or "")).replace(" ", "")
    if not cleaned:
        return None, True
    entries = [e for e in cleaned.split(",") if e]
    if not entries:
        return None, True
    for entry in entries:
        if "://" in entry:
            parsed = urlparse(entry)
            try:
                port = parsed.port
            except ValueError:
                return None, False
            if not parsed.scheme or not parsed.hostname or not port or not (1 <= port <= 65535):
                return None, False
        else:
            if ":" not in entry:
                return None, False
            host, port_str = entry.rsplit(":", 1)
            if not host or not port_str.isdigit():
                return None, False
            port = int(port_str)
            if not (1 <= port <= 65535):
                return None, False
    return entries, True


def _parse_yaml_mapping(raw: str) -> tuple[dict | None, bool]:
    cleaned = cp(str(raw or "")).strip()
    if not cleaned:
        return {}, True
    try:
        parsed = yaml.safe_load(cleaned)
    except yaml.YAMLError:
        return None, False
    if parsed is None:
        return {}, True
    if not isinstance(parsed, dict):
        return None, False
    return parsed, True


def _parse_cookies_text(raw: str, cookie_type: str) -> tuple[dict | None, str | None]:
    cookies_str = cp(str(raw or "")).replace("cookies = ", "").strip()
    if not cookies_str:
        return {}, None
    try:
        if cookies_str.startswith("curl"):
            decoded = codecs.decode(cookies_str, "unicode_escape")
            context = uncurl.parse_context(decoded)
            cookie_data = dict(context.cookies)
        else:
            try:
                evaluated = ast.literal_eval(cookies_str)
                if not isinstance(evaluated, dict):
                    raise ValueError("not a dict")
                cookie_data = dict(evaluated)
            except (SyntaxError, ValueError):
                from utils.cookie_manager import parse_cookies_text
                cookie_data = parse_cookies_text(cookies_str)
    except (SyntaxError, ValueError):
        return None, t("格式错误，请看清楚最新gif的操作重新复制")

    required_fields = COOKIES_SUPPORT.get(cookie_type, set())
    if required_fields and cookie_data:
        cookie_keys = set(cookie_data.keys())
        if not required_fields.issubset(cookie_keys):
            missing_keys = sorted(required_fields - cookie_keys)
            return None, f"miss cookies: {', '.join(missing_keys)}"
        cookie_data = {key: cookie_data[key] for key in required_fields}
    return cookie_data, None


class SvPathCard(PushSettingCard):
    pathChanged = QtCore.Signal(str)
    def __init__(self, parent=None):
        super().__init__(t("选择目录"), FIF.DOWNLOAD, t("存储路径"), "D:/Comic", parent)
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
        folder = QFileDialog.getExistingDirectory(self, t("选择目录"))
        if folder:
            wanted_p = pathlib.Path(folder)
            cgs_path = exc_p
            cgs_flag = str(wanted_p).startswith(str(cgs_path))
            drive_flag = len(wanted_p.parts) == 1 and wanted_p.drive
            if cgs_flag or drive_flag:
                notify.show(
                    "error", title="", content=t("设置存储路径失败，点击右侧查阅规则"), parent=self.conf_dia,
                    url=cgs_doc_url("/config/#配置项-对应-yml-字段", en_path="/config/#config-fields"), url_name="conf desc",
                    position=InfoBarPosition.TOP, duration=-1, icon=InfoBarIcon.ERROR)
                return
            self.setContent(folder)
            self.pathChanged.emit(folder)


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
        self.conf_dia._present_autosave_toast(t("已自动保存"), level="success")


class ConfDialog(FramelessDialog, Ui_ConfDialog):
    confSaved = QtCore.Signal()

    def __init__(self, parent=None):
        super(ConfDialog, self).__init__(parent)
        self._init_flag = True
        self._hydrating = False
        self._dirty_fields: set[str] = set()
        self._last_invalid_signature: tuple[str, ...] | None = None
        self._autosave_toast = None
        self._running_lang = normalize_language(get_language())
        self._language_restart_timer = None
        self._language_restart_bar = None
        self._language_compile_thread = None
        self._site_choice_tip = None
        self._tour_overlay = None
        self._l2d_ring_host = None
        self._l2d_signals_stage = None
        self._l2d_awaiting_switch = False
        self._l2d_last_progress_toast_ts = 0.0
        self._l2d_last_progress_toast_pct = -1
        self.puThread = None
        self.gui = parent
        self._auto_save_timer = QtCore.QTimer(self)
        self._auto_save_timer.setSingleShot(True)
        self._auto_save_timer.setInterval(AUTOSAVE_DEBOUNCE_MS)
        self._auto_save_timer.timeout.connect(self._on_auto_save_timeout)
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
        Dialog.setAttribute(QtCore.Qt.WidgetAttribute.WA_StaticContents, True)
        Dialog.setMinimumSize(QtCore.QSize(800, 336))
        Dialog.setMaximumSize(QtCore.QSize(1280, 720))
        Dialog.resize(800, 336)
        self.titleBar.closeBtn.hide()
        self.retranslateUiAgain(Dialog)
        if getattr(self, "acceptBtn", None) is not None:
            self.bottom_btn_horizontalLayout.removeWidget(self.acceptBtn)
            self.acceptBtn.hide()
            self.acceptBtn.setParent(None)
            self.acceptBtn.deleteLater()
            self.acceptBtn = None
        self.cancelBtn.setIcon(FIF.CLOSE)
        self.insert_btn()
        self._preset()
        self._repaint_textEdit()
        self._adv_content.prime_layout()
        self._sync_dialog_width()

    def retranslateUiAgain(self, Dialog):
        self.langBox = ComboBox(Dialog)
        self.langBox.setObjectName("langBox")
        self.langBox.setCurrentIndex(-1)
        self.pypiSourceBox = ComboBox(Dialog)
        self.pypiSourceBox.setObjectName("pypiSourceBox")
        Dialog.setWindowTitle(t("配置"))
        self.label_2.setText(t("日志等级"))
        self.label_4.setText(t("代理"))
        self.label_completer.setText(t("预设"))
        self.clip_read_numLabel.setText(t("读取条数"))
        self.dledHandleLabel.setText(t("后处理"))
        self.concurr_numLabel.setText(t("并发数"))
        self.pypiSourceBox.addItem("")
        self.pypiSourceBox.addItem("")
        self.pypiSourceBox.addItem("")
        self.pypiSourceBox.addItem("")
        self.pypiSourceBox.setItemText(0, "pypi")
        self.pypiSourceBox.setItemText(1, t("清华源"))
        self.pypiSourceBox.setItemText(2, t("阿里源"))
        self.pypiSourceBox.setItemText(3, t("华为源"))
        self.dledHandleBox.addItem("")
        self.dledHandleBox.addItem("")
        self.dledHandleBox.setItemText(0, "-")
        self.dledHandleBox.setItemText(1, ".cbz")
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
        tip = t("序号对应：%s", f"\n{json.dumps(SPIDERS)}")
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
        self.clipDbBtn = PrimaryPushButton(FIF.FOLDER_ADD, t("剪贴板db"))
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
        self.descBtn = PrimarySplitPushButton(FIF.LIBRARY, t("使用手册"), self)
        self.descBtn.setSizePolicy(QSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed))
        self.descBtn.setMaximumHeight(32)
        self.desc_menu = RoundMenu(parent=self)
        self.desc_menu.addAction(Action(
            FIF.HOME,
            t("回放指引 · 主界面"),
            triggered=self._replay_main_tour,
        ))
        self.desc_menu.addAction(Action(
            FIF.SETTING,
            t("回放指引 · 配置窗"),
            triggered=lambda: self.start_tour(replay=True),
        ))
        self.desc_menu.addAction(Action(
            FIF.GLOBE,
            t("回放指引 · 预览窗"),
            triggered=self._replay_browser_tour,
        ))
        self.desc_menu.addAction(Action(
            FIF.APPLICATION,
            t("回放指引 · 工具箱"),
            triggered=self._replay_tool_tour,
        ))
        self.descBtn.setFlyout(self.desc_menu)
        self.updateBtn = PushButton(FIF.UPDATE, t("检查更新"))
        self.updateBtn.setSizePolicy(QSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed))
        self.updateBtn.setMaximumSize(QtCore.QSize(110, 32))
        self.monitorBtn = PushButton(CgsIcon.CONFIG_MONITOR, t("状态"))
        self.supportBtn = TransparentPushButton(FIF.GAME, t("潘多拉之盒"))
        self.siteChoiceBtn = TransparentPushButton(FIF.VIEW, t("选站显隐"))
        self.serverModeBtn = TransparentPushButton(FIF.MINIMIZE, "CGS Server")

        self.bottom_btn_horizontalLayout.insertWidget(0, self.supportBtn)
        self.bottom_btn_horizontalLayout.insertWidget(0, self.monitorBtn)
        self.bottom_btn_horizontalLayout.insertWidget(0, self.updateBtn)
        self.bottom_btn_horizontalLayout.insertWidget(0, self.descBtn)
        self.bottom_btn_horizontalLayout.insertWidget(4, self.siteChoiceBtn)
        self.bottom_btn_horizontalLayout.insertWidget(5, self.serverModeBtn)

        self.l2dBtn = ToggleButton("L2D", self)
        self.l2dBtn.setObjectName("l2dBtn")
        self.l2dBtn.setFixedHeight(32)
        self.l2dBtn.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self._l2d_ring_host = DualBusyRingHost.make(
            self,
            self.l2dBtn,
            determinate=True,
            size=32,
            inner_size=16,
            stroke_width=2,
            object_name="l2dBusyRingHost",
        )
        self.isDeduplicate = TransparentToggleToolButton(FIF.FILTER)
        self.addUuid = TransparentToggleToolButton(FIF.FLAG)
        self.darkTheme = TransparentToggleToolButton(FIF.QUIET_HOURS)
        self.mixHLayout.addWidget(self._l2d_ring_host)
        self.mixHLayout.addWidget(self.l2dBtn)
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

        self.advBtn = TransparentPushButton(FIF.MORE, t("点击展开其他设置"), self)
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
            self.gui.open_url_by_browser(cgs_doc_url(_p))
        self.descBtn.clicked.connect(lambda: _open_docs(""))
        self.monitorBtn.clicked.connect(lambda: _open_docs("/deploy/monitor"))
        self.logPathBtn.clicked.connect(lambda: curr_os.open_folder(ori_path.joinpath("log")))
        def _switch_mode(checked: bool):
            if self._hydrating:
                return
            theme_mgr.set_dark(checked, save=True)
            self._present_autosave_toast(t("已自动保存"), level="success")
        self.darkTheme.toggled.connect(_switch_mode)
        theme_mgr.subscribe(self._sync_dark_theme_button)
        self.destroyed.connect(lambda _obj=None: theme_mgr.unsubscribe(self._sync_dark_theme_button))
        self._bind_l2d_stage_signals()
        self._sync_l2d_loader()

        def _switch_l2d(checked: bool):
            if getattr(self, "_hydrating", False):
                return
            settings = self._resolve_stage_settings()
            settings.set_stage_enabled(checked, save=True)
            l2d_stage = getattr(self.gui, "l2d_stage", None)
            if not checked:
                self._l2d_awaiting_switch = False
                if self.gui is not None:
                    self.gui._l2d_awaiting_ready_notice = False
                    self.gui._pending_l2d_return_cue = False
                    if hasattr(self.gui, "_close_l2d_infobar"):
                        self.gui._close_l2d_infobar()
                if l2d_stage is not None:
                    l2d_stage.set_stage_enabled(False)
            else:
                if self.gui is not None:
                    self.gui._l2d_awaiting_ready_notice = True
                stage_live = l2d_stage.set_stage_enabled(True) if l2d_stage is not None else True
            cutin_overlay = getattr(self.gui, "cutin_overlay", None)
            if cutin_overlay is not None:
                cutin_overlay.set_stage_enabled(checked)
            cutin_director = getattr(self.gui, "cutin_director", None)
            if cutin_director is not None:
                cutin_director.set_stage_enabled(checked)
            cutin_ctrl = getattr(self.gui, "cutin_dialogue_ctrl", None)
            if cutin_ctrl is not None:
                if hasattr(self.gui, "sync_mascot_bubble_surface"):
                    self.gui.sync_mascot_bubble_surface()
                else:
                    cutin_ctrl.attach()
                cutin_ctrl.maybe_sync_in_background()
            self._sync_l2d_loader()
            if not checked:
                self._present_autosave_toast(t("已切换为静态看板图"), level="success", duration_ms=3000)
                return
            if l2d_stage is not None and not stage_live:
                if getattr(l2d_stage, "is_atlas_fetching", False):
                    self._l2d_awaiting_switch = True
                    self._l2d_last_progress_toast_pct = -1
                    self._l2d_last_progress_toast_ts = 0.0
                    self._present_autosave_toast(
                        t("正在切换并下载 L2D 素材…"),
                        level="info",
                        duration_ms=2200,
                    )
                    return
                if getattr(l2d_stage, "is_native_preloading", False):
                    self._l2d_awaiting_switch = True
                    return
                self._l2d_awaiting_switch = False
                self._present_autosave_toast(
                    t("L2D 看板娘开启失败，已保持静态看板图"),
                    level="warning",
                    duration_ms=3500,
                )
                return
            self._l2d_awaiting_switch = False
            if self.gui is not None:
                self.gui._pending_l2d_return_cue = True
            self._present_autosave_toast(
                t("L2D 看板娘已开启，返回主界面即可互动"),
                level="success",
                duration_ms=3500,
            )
        self.l2dBtn.toggled.connect(_switch_l2d)
        self.clearSiteStatusBtn.clicked.connect(self._clear_site_status)
        self.refresh_site_status_btn()
        def _regular_update():
            if self.puThread is not None and self.puThread.isRunning():
                return
            self.puThread = ProjUpdateThread(self)
            Updater(self.gui).run()
            cutin_ctrl = getattr(self.gui, "cutin_dialogue_ctrl", None)
            if cutin_ctrl is not None:
                cutin_ctrl.maybe_sync_in_background(force=True)
        self.updateBtn.clicked.connect(_regular_update)
        def set_clipDb():
            file, _ = QFileDialog.getOpenFileName(self, "select DB", "", "Ditto (*.db);;Maccy (*.sqlite)")
            if not file:
                return
            conf.update(clip_db=file)
            self.confSaved.emit()
            self._present_autosave_toast(t("已自动保存"), level="success")
        self.clipDbBtn.clicked.connect(set_clipDb)
        self.supportBtn.clicked.connect(lambda: CustomFlyout.make(view=SupportView(self), target=self.supportBtn, parent=self))
        self.siteChoiceBtn.clicked.connect(self._show_site_choice_tip)
        self.serverModeBtn.clicked.connect(lambda: self.gui.request_server_mode_switch(self))
        self.sv_path_card.pathChanged.connect(self._on_sv_path_changed)
        self.logLevelComboBox.currentIndexChanged.connect(self._on_discrete_changed)
        self.pypiSourceBox.currentIndexChanged.connect(self._on_discrete_changed)
        self.concurr_numEdit.valueChanged.connect(self._on_discrete_changed)
        self.clip_read_numEdit.valueChanged.connect(self._on_discrete_changed)
        self.langBox.currentIndexChanged.connect(self._on_lang_changed)
        def _on_dled_handle_changed(idx: int):
            if self._hydrating or idx < 0:
                return
            n_dledHandle = self.dledHandleBox.itemText(idx)
            if self.sv_path_card.contentLabel.text() == str(conf.sv_path) and CgsRuleMgr.exists(conf.sv_path):
                is_valid, _msg = CgsRuleMgr.validate(conf.sv_path, n_dledHandle)
                if not is_valid:
                    self._present_autosave_toast(_msg, level="error", duration_ms=4500)
                    with QtCore.QSignalBlocker(self.dledHandleBox):
                        self.dledHandleBox.setCurrentText(conf.downloaded_handle)
                    return
            prev_handle = conf.downloaded_handle
            show_cbz_tip = n_dledHandle != prev_handle and n_dledHandle == ".cbz"
            if self._auto_save_immediate(announce_autosave=not show_cbz_tip) and show_cbz_tip:
                self._present_autosave_toast(
                    t("适配平台例如：ComicRack, Komga, kavita\n已自动保存，重置搜索后生效"), level="success", duration_ms=4000,
                )
        self.dledHandleBox.currentIndexChanged.connect(_on_dled_handle_changed)
        self.cookiesBox.currentTextChanged.connect(self._on_cookie_type_changed)
        def _on_toggle_with_tip(is_checked: bool, tip_content=None):
            if self._hydrating:
                return
            show_tip = bool(is_checked and tip_content)
            if self._auto_save_immediate(announce_autosave=not show_tip) and show_tip:
                self._present_autosave_toast(tip_content, level="success", duration_ms=3500)
        self.isDeduplicate.toggled.connect(partial(_on_toggle_with_tip, tip_content=t("「去重模式」已自动保存，重置搜索后生效")))
        self.addUuid.toggled.connect(partial(_on_toggle_with_tip, tip_content=t("「增加标识」已自动保存，重置搜索后生效")))
        self.kbShowDhb.checkedChanged.connect(partial(_on_toggle_with_tip, tip_content=t("「展示拷贝单行本」已自动保存，重置搜索后生效\n注意章节选择时的序号变化")))
        def _on_compact_header(checked: bool):
            if self._hydrating:
                return
            cgs_cfg.compactHeader.value = bool(checked)
            cgs_cfg.save()
            if hasattr(self.gui, "apply_compact_header"):
                self.gui.apply_compact_header(bool(checked))
            self.confSaved.emit()
            if checked:
                self._present_autosave_toast(t("已开启紧凑悬浮舱模式"), level="success", duration_ms=2500)
            else:
                self._present_autosave_toast(t("已自动保存"), level="success")

        def _on_group_by_site(checked: bool):
            if self._hydrating:
                return
            cgs_cfg.TaskPanelGroupBySite.value = bool(checked)
            cgs_cfg.save()
            task_mgr = getattr(self.gui, "task_mgr", None)
            if task_mgr is not None and hasattr(task_mgr, "set_grouped"):
                task_mgr.set_grouped(bool(checked))
            self.confSaved.emit()
            if checked:
                msg = t("已开启任务面板按站点分组")
                self._present_autosave_toast(
                    msg, level="success", duration_ms=2500
                )
            else:
                self._present_autosave_toast(t("已自动保存"), level="success")

        self.compactHeaderBtn.checkedChanged.connect(_on_compact_header)
        self.groupBySiteBtn.checkedChanged.connect(_on_group_by_site)
        def _on_postprocess_autosaved(*_args):
            if self._hydrating:
                return
            self._present_autosave_toast(t("已自动保存"), level="success")
        self.postprocessImageFormatBox.currentIndexChanged.connect(_on_postprocess_autosaved)
        self.postprocessSkipCorruptCheck.checkedChanged.connect(_on_postprocess_autosaved)
        self.comicInfoCheck.checkedChanged.connect(_on_postprocess_autosaved)
        def _on_skip_dev_changed(checked: bool):
            if self._hydrating:
                return
            conf.update(skipDev=checked)
            if self.gui is not None and getattr(self.gui, "update_notifier", None) is not None:
                self.gui.update_notifier.refresh_badges()
            self.confSaved.emit()
            self._present_autosave_toast(t("已自动保存"), level="success")
        self.skipDev.checkedChanged.connect(_on_skip_dev_changed)
        self.proxiesEdit.textChanged.connect(lambda *_args: self._schedule_auto_save("proxies"))
        self.proxiesEdit.editingFinished.connect(self._on_proxies_editing_finished)
        self.completerEdit.textChanged.connect(lambda *_args: self._schedule_auto_save("completer"))
        self.custom_mapEdit.textChanged.connect(lambda *_args: self._schedule_auto_save("custom_map"))
        self.cookiesEdit.textChanged.connect(lambda *_args: self._schedule_auto_save("cookies"))
        for editor in (self.completerEdit, self.custom_mapEdit, self.cookiesEdit):
            editor.installEventFilter(self)

    def refresh_site_status_btn(self):
        """有任一站点在当前 6 小时时隙留有缓存时显示清除按钮，否则隐藏。"""
        active = cgs_cfg.preprocess_verdicts.has_active_entry()
        self.siteStatusLine.setVisible(active)
        self.clearSiteStatusBtn.setVisible(active)

    def _clear_site_status(self):
        cgs_cfg.preprocess_verdicts.clear()
        self.refresh_site_status_btn()
        notify.show(
            "success", title="", content=t("已清除站点预处理状态，下次选择站点将重新检测"), duration=3000, parent=self,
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
        self._auto_save_timer.stop()
        self._dirty_fields.clear()
        self._last_invalid_signature = None
        self._hydrating = True
        try:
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
            self._sync_l2d_button()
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
            else:
                self._bind_l2d_stage_signals()
                self._sync_l2d_loader()
        finally:
            self._hydrating = False
        safe_single_shot(520, self._announce_l2d_state_on_open_if_visible)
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

    def eventFilter(self, obj, event):
        if (
            event.type() == QtCore.QEvent.Type.FocusOut
            and obj in (self.completerEdit, self.custom_mapEdit, self.cookiesEdit)
        ):
            self.flush_auto_save(notify_invalid=False)
        return super().eventFilter(obj, event)

    def nativeEvent(self, eventType, message):
        handled, result = super().nativeEvent(eventType, message)
        # Suppress Windows WVR_REDRAW (0x0300) full-client invalidation during vertical drawer animation
        if (
            handled
            and result == 0x0300
            and getattr(self, "_adv_content", None) is not None
            and getattr(self._adv_content, "_driver", None) is not None
            and self._adv_content._driver.is_transitioning
        ):
            return True, 0
        return handled, result

    def _dispatch_l2d_return_cue_if_needed(self) -> None:
        if self.gui is not None and getattr(self.gui, "_pending_l2d_return_cue", False) and hasattr(self.gui, "_consume_pending_l2d_return_cue"):
            safe_single_shot(120, self.gui._consume_pending_l2d_return_cue)

    def closeEvent(self, event):
        self._retire_language_countdown()
        self.flush_auto_save(notify_invalid=True)
        super().closeEvent(event)
        self._dispatch_l2d_return_cue_if_needed()

    def hideEvent(self, event):
        if self._tour_overlay is not None and self._tour_overlay.is_running:
            self._tour_overlay.dismiss()
        self._retire_language_countdown()
        self.flush_auto_save(notify_invalid=True)
        super().hideEvent(event)
        self._dispatch_l2d_return_cue_if_needed()

    def done(self, result):
        self._retire_language_countdown()
        super().done(result)

    def _dismiss_autosave_toast(self) -> None:
        existing = self._autosave_toast
        self._autosave_toast = None
        if notify.is_toast_live(existing):
            existing.hide()
            existing.close()

    def _on_lang_changed(self, idx: int) -> None:
        if self._hydrating or idx < 0:
            return
        raw_lang = self.langBox.itemData(idx)
        if not raw_lang:
            return
        new_lang = normalize_language(str(raw_lang))
        if not self._auto_save_immediate(announce_autosave=False):
            return
        if new_lang == self._running_lang:
            self._retire_language_countdown()
            self._present_autosave_toast(t("已自动保存"), level="success")
            return
        self._retire_language_countdown()
        self._dismiss_autosave_toast()
        bar = notify.show_bottom_right_toast(
            self,
            t("即将进行重启", lang=new_lang),
            level="warning",
            duration=-1,
            is_closable=True,
        )
        ring = notify.ToastCountdownRing(bar)
        ring.start(notify.RESTART_DELAY_MS)
        self._start_language_countdown(bar, ring, new_lang)

    def _start_language_countdown(self, bar, ring, new_lang: str) -> None:
        """Relaunch CGS in ``new_lang`` when the countdown finishes; closing the toast cancels."""
        self._retire_language_countdown()

        compile_thread = compile_qm_async(new_lang)
        self._language_compile_thread = compile_thread

        cancelled = {"v": False}
        timer = QtCore.QTimer(self)
        timer.setInterval(notify.RESTART_DELAY_MS)
        timer.setSingleShot(True)

        def _fire():
            if isValid(timer):
                timer.stop()
            ring.stop()
            if self._language_restart_timer is timer:
                self._language_restart_timer = None
            if cancelled["v"]:
                return
            if compile_thread is not None and compile_thread.is_alive():
                compile_thread.join(timeout=3.0)
            try:
                restart_utils.spawn_replacement()
            except OSError:
                if self._language_restart_bar is bar:
                    self._language_restart_bar = None
                if isValid(bar):
                    bar.hide()
                    bar.close()
                err_toast = notify.show_bottom_right_toast(
                    self,
                    t("自动重启失败，请手动关闭并重新打开 CGS 以应用语言", lang=new_lang),
                    level="error",
                    duration=-1,
                    is_closable=True,
                )
                self._autosave_toast = err_toast
                err_toast.closedSignal.connect(
                    lambda: setattr(self, "_autosave_toast", None)
                    if self._autosave_toast is err_toast else None
                )
                return
            app = QApplication.instance()
            if app is not None:
                app.quit()

        def _cancel():
            cancelled["v"] = True
            if isValid(timer):
                timer.stop()
            ring.stop()
            if self._language_restart_timer is timer:
                self._language_restart_timer = None
            if self._language_restart_bar is bar:
                self._language_restart_bar = None

        bar.closedSignal.connect(_cancel)
        bar.destroyed.connect(lambda _obj=None, _bar=bar: self._forget_language_bar(_bar))
        self._language_restart_timer = timer
        self._language_restart_bar = bar
        timer.timeout.connect(_fire)
        timer.start()

    def _retire_language_countdown(self) -> None:
        """Cancel any pending language restart countdown and close its toast safely."""
        timer = self._language_restart_timer
        bar = self._language_restart_bar
        self._language_restart_timer = None
        self._language_restart_bar = None
        if timer is not None and isValid(timer):
            timer.stop()
        if bar is not None and isValid(bar):
            bar.hide()
            bar.close()

    def _forget_language_bar(self, bar) -> None:
        """Drop handle to ``bar`` once Qt deletes it."""
        if self._language_restart_bar is bar:
            self._language_restart_bar = None

    def _on_sv_path_changed(self, folder: str):
        if self._hydrating:
            return
        probe = probe_dir_writable(folder)
        if not probe.writable:
            self._present_autosave_toast(
                t("所选存储路径不可写（%s），已保留原路径", probe.error or probe.reason),
                level="error",
                duration_ms=5000,
            )
            self.sv_path_card.setContent(str(conf.sv_path))
            return
        n_dledHandle = self.dledHandleBox.currentText()
        is_valid, _msg = CgsRuleMgr.validate(pathlib.Path(folder), n_dledHandle)
        if not is_valid:
            self._present_autosave_toast(_msg, level="error", duration_ms=4500)
            self.sv_path_card.setContent(str(conf.sv_path))
            return
        self._auto_save_immediate()

    def _on_discrete_changed(self, *_args):
        if self._hydrating:
            return
        self._auto_save_immediate()

    def _schedule_auto_save(self, field_name: str):
        if self._hydrating:
            return
        self._dirty_fields.add(field_name)
        self._last_invalid_signature = None
        self._auto_save_timer.start()

    def _on_auto_save_timeout(self):
        if self._hydrating:
            return
        self.save_conf(silent_invalid=True, record_history=False, force_write=False)

    def _auto_save_immediate(self, *, announce_autosave: bool = True) -> bool:
        if self._hydrating:
            return False
        if self._auto_save_timer.isActive():
            self._auto_save_timer.stop()
        return self.save_conf(
            silent_invalid=True,
            record_history=False,
            force_write=False,
            announce_autosave=announce_autosave,
        )

    def _on_proxies_editing_finished(self):
        if self._hydrating:
            return
        if "proxies" in self._dirty_fields or self._auto_save_timer.isActive():
            self.flush_auto_save(notify_invalid=True, record_history=True)
        else:
            proxies_val, proxies_ok = _parse_proxies_text(self.proxiesEdit.text())
            if proxies_ok and proxies_val:
                self._record_proxy_history(proxies_val)

    def flush_auto_save(self, *, notify_invalid: bool = True, record_history: bool = True) -> bool:
        if self._hydrating:
            return True
        pending = self._auto_save_timer.isActive() or bool(self._dirty_fields)
        if self._auto_save_timer.isActive():
            self._auto_save_timer.stop()
        if not pending:
            return True
        return self.save_conf(
            silent_invalid=not notify_invalid,
            record_history=record_history,
            force_write=False,
        )

    def _record_proxy_history(self, entries: list[str]) -> None:
        if not entries:
            return
        history = list(cgs_cfg.proxyHistory.value or [])
        updated = False
        for entry in entries:
            if entry not in history:
                history = [entry] + history
                updated = True
        if updated:
            cgs_cfg.proxyHistory.value = history
            cgs_cfg.save()
            completer = self.proxiesEdit.completer()
            if completer is not None:
                completer.setModel(QStringListModel(history))

    def _autosave_toast_parent(self):
        if self.isVisible():
            return self
        if self.gui is not None:
            if hasattr(self.gui, "infobar_surface"):
                surface = self.gui.infobar_surface()
                if surface is not None:
                    return surface
            if hasattr(self.gui, "showArea") and self.gui.showArea is not None:
                return self.gui.showArea
        return self

    def _present_autosave_toast(self, text: str, *, level: str = "success", duration_ms: int | None = None):
        if not text:
            return None
        duration = notify.AUTOSAVE_TOAST_MS if duration_ms is None else int(duration_ms)
        target_parent = self._autosave_toast_parent()
        existing = self._autosave_toast
        if notify.is_toast_live(existing) and existing.parent() is target_parent:
            notify.refresh_bottom_right_toast(existing, text, level=level, duration_ms=duration)
            return existing
        toast = notify.show_bottom_right_toast(
            target_parent,
            text,
            level=level,
            duration=duration,
            is_closable=(level == "error"),
        )
        self._autosave_toast = toast

        def _clear_toast():
            if self._autosave_toast is toast:
                self._autosave_toast = None

        toast.closedSignal.connect(_clear_toast)
        return toast

    def _notify_save_error(self, message: str, signature: tuple[str, ...]) -> None:
        if signature == self._last_invalid_signature:
            return
        self._last_invalid_signature = signature
        self._present_autosave_toast(message, level="error", duration_ms=4000)

    def _persist_current_cookies(self, *, raise_on_invalid: bool = False, silent_invalid: bool = False, force_write: bool = False) -> bool:
        cookie_data, err_msg = _parse_cookies_text(self.cookiesEdit.toPlainText(), conf.cookies.current_type)
        if err_msg is not None:
            if raise_on_invalid:
                if err_msg == t("格式错误，请看清楚最新gif的操作重新复制"):
                    raise SyntaxError(err_msg)
                raise ValueError(err_msg)
            if not silent_invalid:
                self._notify_save_error(err_msg, ("cookies", conf.cookies.current_type, err_msg))
            return False
        self._dirty_fields.discard("cookies")
        if force_write or cookie_data != conf.cookies.show():
            conf.cookies.update_current(cookie_data)
            return True
        return False

    def _on_cookie_type_changed(self, cookie_type):
        if not self._hydrating and "cookies" in self._dirty_fields:
            if self._auto_save_timer.isActive():
                self._auto_save_timer.stop()
            cookies_written = self._persist_current_cookies(silent_invalid=False, force_write=False)
            self._dirty_fields.discard("cookies")
            if cookies_written:
                self.confSaved.emit()
                self._present_autosave_toast(t("已自动保存"), level="success")
        conf.cookies.switch(cookie_type)
        self._update_cookie_display()

    def _load_cookie_config(self):
        current_type = conf.cookies.current_type
        with QtCore.QSignalBlocker(self.cookiesBox):
            self.cookiesBox.setCurrentText(current_type)
        self._update_cookie_display()

    def _update_cookie_display(self):
        prev_hydrating = self._hydrating
        self._hydrating = True
        try:
            self.cookiesEdit.setText(self.transfer_to_gui(conf.cookies.show(), is_cookies=True))
            self.cookiesEdit.setPlaceholderText(COOKIES_PLACEHOLDER.get(conf.cookies.current_type, ""))
        finally:
            self._hydrating = prev_hydrating
        self._sync_cookie_card()

    def _sync_cookie_card(self):
        site = self.cookiesBox.currentText() or conf.cookies.current_type
        diag = self.cookieCard.set_raw_text(site, self.cookiesEdit.toPlainText())
        if diag.status == "ok":
            self.cookieFlyoutBtn.setText(t("🟢 已就绪"))
        elif diag.status == "missing":
            self.cookieFlyoutBtn.setText(t("🟡 缺字段"))
        else:
            self.cookieFlyoutBtn.setText(t("📋 导入"))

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
        if not self._hydrating:
            self._dirty_fields.add("cookies")
            self.flush_auto_save(notify_invalid=True, record_history=False)

    def _resolve_stage_settings(self):
        l2d_stage = getattr(self.gui, "l2d_stage", None)
        return getattr(l2d_stage, "settings", None) or stage_settings

    def _sync_l2d_button(self):
        self.l2dBtn.blockSignals(True)
        self.l2dBtn.setChecked(bool(self._resolve_stage_settings().stage_enabled))
        self.l2dBtn.blockSignals(False)

    def _bind_l2d_stage_signals(self) -> None:
        l2d_stage = getattr(self.gui, "l2d_stage", None)
        if l2d_stage is None or l2d_stage is self._l2d_signals_stage:
            return
        self._l2d_signals_stage = l2d_stage
        for sig_name, slot in (
            ("atlas_download_started", self._on_l2d_download_started),
            ("atlas_download_progress", self._on_l2d_download_progress),
            ("stage_ready", self._on_l2d_stage_ready),
            ("degraded_to_static", self._on_l2d_stage_degraded),
        ):
            sig = getattr(l2d_stage, sig_name, None)
            if sig is not None and hasattr(sig, "connect"):
                sig.connect(slot)

    def _sync_l2d_loader(self) -> None:
        ring = getattr(self, "_l2d_ring_host", None)
        if ring is None or not isValid(ring):
            return
        l2d_stage = getattr(self.gui, "l2d_stage", None)
        settings = self._resolve_stage_settings()
        fetching = bool(
            l2d_stage is not None
            and getattr(l2d_stage, "is_atlas_fetching", False)
            and settings.stage_enabled
            and not settings.reduced_motion
        )
        ring.set_busy(fetching)
        if fetching:
            done = int(getattr(l2d_stage, "atlas_downloaded_bytes", 0) or 0)
            total = int(getattr(l2d_stage, "atlas_total_bytes", 0) or 0)
            pct = max(0, min(100, int(done * 100 / total))) if total > 0 else 0
            ring.set_value(pct)
        else:
            ring.set_value(0)

    @staticmethod
    def _format_l2d_progress_text(downloaded_bytes: int, total_bytes: int) -> str:
        if total_bytes > 0:
            pct = max(0, min(100, int(downloaded_bytes * 100 / total_bytes)))
            return t("正在下载 L2D 素材 %s%%…", pct)
        return t("正在后台下载 L2D 素材…")

    def _announce_l2d_state_on_open_if_visible(self) -> None:
        if not isValid(self) or not self.isVisible():
            return
        if self._tour_overlay is not None and self._tour_overlay.is_running:
            return
        self._announce_l2d_state_on_open()

    def _announce_l2d_state_on_open(self) -> None:
        l2d_stage = getattr(self.gui, "l2d_stage", None)
        if l2d_stage is None:
            return
        settings = self._resolve_stage_settings()
        if getattr(l2d_stage, "is_atlas_fetching", False) and settings.stage_enabled and not settings.reduced_motion:
            done = int(getattr(l2d_stage, "atlas_downloaded_bytes", 0) or 0)
            total = int(getattr(l2d_stage, "atlas_total_bytes", 0) or 0)
            self._present_autosave_toast(self._format_l2d_progress_text(done, total), level="info", duration_ms=2200)
        elif (
            settings.stage_enabled
            and not settings.reduced_motion
            and getattr(l2d_stage, "is_degraded", False)
            and getattr(l2d_stage, "degrade_reason", None) == "atlas_download_failed"
        ):
            self._present_autosave_toast(
                t("L2D 素材上次下载失败（当前显示静态看板图），可检查代理后重新切换 L2D 重试"),
                level="warning",
                duration_ms=3500,
            )

    def _on_l2d_download_started(self) -> None:
        if not isValid(self):
            return
        self._l2d_last_progress_toast_pct = -1
        self._l2d_last_progress_toast_ts = 0.0
        self._sync_l2d_loader()

    def _on_l2d_download_progress(self, downloaded_bytes: int, total_bytes: int) -> None:
        if not isValid(self):
            return
        self._sync_l2d_loader()
        if not self.isVisible() or total_bytes <= 0:
            return
        # Update only while the brief initial toast is still open so bottom buttons stay unobstructed.
        existing = self._autosave_toast
        if not notify.is_toast_live(existing) or existing.parent() is not self:
            return
        pct = max(0, min(100, int(downloaded_bytes * 100 / total_bytes)))
        now = time.monotonic()
        if (
            pct >= 100
            or self._l2d_last_progress_toast_pct < 0
            or (pct - self._l2d_last_progress_toast_pct) >= 10
            or (now - self._l2d_last_progress_toast_ts) >= 0.45
        ):
            self._l2d_last_progress_toast_pct = pct
            self._l2d_last_progress_toast_ts = now
            notify.refresh_bottom_right_toast(
                existing,
                self._format_l2d_progress_text(downloaded_bytes, total_bytes),
                level="info",
                duration_ms=-1,
            )

    def _on_l2d_stage_ready(self) -> None:
        if not isValid(self):
            return
        self._sync_l2d_loader()
        self._sync_l2d_button()
        if self.isVisible() and self._l2d_awaiting_switch:
            self._l2d_awaiting_switch = False
            if self.gui is not None:
                self.gui._pending_l2d_return_cue = True
            self._present_autosave_toast(
                t("L2D 看板娘已就绪，返回主界面即可互动"),
                level="success",
                duration_ms=3000,
            )
        else:
            self._l2d_awaiting_switch = False

    def _on_l2d_stage_degraded(self, reason: str) -> None:
        if not isValid(self):
            return
        self._sync_l2d_loader()
        if reason in ("disabled", "reduced_motion"):
            return
        if self.isVisible() and self._l2d_awaiting_switch:
            self._l2d_awaiting_switch = False
            self._present_autosave_toast(
                t("L2D 素材下载失败，已保持静态看板图；可检查代理后重试"),
                level="warning",
                duration_ms=5000,
            )
        else:
            self._l2d_awaiting_switch = False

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

    def save_conf(
        self,
        _checked=False,
        *,
        raise_on_invalid: bool = False,
        silent_invalid: bool = False,
        record_history: bool = True,
        force_write: bool = True,
        announce_autosave: bool = True,
    ):
        sv_path = self.sv_path_card.contentLabel.text()
        n_dledHandle = self.dledHandleBox.currentText()

        is_valid, _msg = CgsRuleMgr.validate(pathlib.Path(sv_path), n_dledHandle)
        if not is_valid:
            if raise_on_invalid:
                raise ValueError(f"{_msg}\nconf save fail")
            if not silent_invalid:
                self._notify_save_error(f"{_msg}\n❌conf save fail", ("sv_path", sv_path, n_dledHandle))
            return False

        cookies_written = self._persist_current_cookies(
            raise_on_invalid=raise_on_invalid,
            silent_invalid=silent_invalid or ("cookies" not in self._dirty_fields and not force_write),
            force_write=force_write,
        )

        invalid_errors: list[tuple[str, str]] = []

        proxies_val, proxies_ok = _parse_proxies_text(self.proxiesEdit.text())
        if proxies_ok:
            self._dirty_fields.discard("proxies")
            if record_history and proxies_val:
                self._record_proxy_history(proxies_val)
        else:
            if raise_on_invalid:
                raise ValueError("Invalid proxy format")
            if not silent_invalid and (force_write or "proxies" in self._dirty_fields):
                invalid_errors.append(("proxies", t("输入格式错误，请鼠标移到输入框查看规则提示")))

        custom_map_val, custom_map_ok = _parse_yaml_mapping(self.custom_mapEdit.toPlainText())
        if custom_map_ok:
            self._dirty_fields.discard("custom_map")
        else:
            if raise_on_invalid:
                raise ValueError("Invalid custom_map YAML")
            if not silent_invalid and (force_write or "custom_map" in self._dirty_fields):
                invalid_errors.append(("custom_map", t("输入格式错误，请鼠标移到输入框查看规则提示")))

        completer_val, completer_ok = _parse_yaml_mapping(self.completerEdit.toPlainText())
        if completer_ok:
            self._dirty_fields.discard("completer")
        else:
            if raise_on_invalid:
                raise ValueError("Invalid completer YAML")
            if not silent_invalid and (force_write or "completer" in self._dirty_fields):
                invalid_errors.append(("completer", t("输入格式错误，请鼠标移到输入框查看规则提示")))

        if invalid_errors:
            sig = tuple(f"{k}:{m}" for k, m in invalid_errors)
            self._notify_save_error(invalid_errors[0][1], sig)

        config = {
            "sv_path": sv_path,
            "log_level": self.logLevelComboBox.currentText(),
            "lang": self.langBox.currentData(),
            "downloaded_handle": n_dledHandle,
            "concurr_num": self.concurr_numEdit.value(),
            "isDeduplicate": self.isDeduplicate.isChecked(),
            "addUuid": self.addUuid.isChecked(),
            "kbShowDhb": self.kbShowDhb.isChecked(),
            "skipDev": self.skipDev.isChecked(),
            "pypi_source": self.pypiSourceBox.currentIndex(),
            "clip_read_num": self.clip_read_numEdit.value(),
        }
        if proxies_ok:
            config["proxies"] = proxies_val
        if custom_map_ok:
            config["custom_map"] = custom_map_val
        if completer_ok:
            config["completer"] = completer_val

        def _field_changed(key: str, new_val) -> bool:
            cur_val = getattr(conf, key, None)
            if key == "sv_path":
                return str(cur_val) != str(new_val)
            if key in ("concurr_num", "clip_read_num"):
                try:
                    return int(cur_val) != int(new_val)
                except (TypeError, ValueError):
                    return cur_val != new_val
            if key == "proxies":
                return (list(cur_val) if cur_val else None) != (list(new_val) if new_val else None)
            if key in ("custom_map", "completer"):
                return (cur_val or {}) != (new_val or {})
            return cur_val != new_val

        conf_changed = any(_field_changed(k, v) for k, v in config.items())
        rv_context_dirty = force_write or _field_changed("sv_path", sv_path) or _field_changed("downloaded_handle", n_dledHandle)
        if force_write or conf_changed:
            conf.update(**config)

        fmt_val = str(self.postprocessImageFormatBox.currentData() or "keep")
        skip_corrupt_val = bool(self.postprocessSkipCorruptCheck.isChecked())
        comic_info_val = bool(self.comicInfoCheck.isChecked())
        qcfg_changed = (
            str(cgs_cfg.postprocessImageFormat.value or "keep") != fmt_val
            or bool(cgs_cfg.postprocessSkipCorrupt.value) != skip_corrupt_val
            or bool(cgs_cfg.comicInfoEnabled.value) != comic_info_val
        )
        if force_write or qcfg_changed:
            qconfig.set(cgs_cfg.postprocessImageFormat, fmt_val)
            qconfig.set(cgs_cfg.postprocessSkipCorrupt, skip_corrupt_val)
            qconfig.set(cgs_cfg.comicInfoEnabled, comic_info_val)
            cgs_cfg.save()

        if rv_context_dirty and self.gui is not None and getattr(self.gui, "rv_mgr", None) is not None:
            self.gui.rv_mgr.sync_context()

        if force_write or conf_changed or qcfg_changed or cookies_written:
            self.confSaved.emit()
            if announce_autosave and not invalid_errors and not ("cookies" in self._dirty_fields and not silent_invalid):
                self._present_autosave_toast(t("已自动保存"), level="success")
        return not invalid_errors

    def format_cookie(self, *, clear_on_error: bool = False):
        """格式化并保存当前cookiesEdit的内容到当前所选"""
        cookie_data, err_msg = _parse_cookies_text(self.cookiesEdit.toPlainText(), conf.cookies.current_type)
        if err_msg is not None:
            if clear_on_error:
                self.cookiesEdit.setText("")
            if err_msg == t("格式错误，请看清楚最新gif的操作重新复制"):
                raise SyntaxError(err_msg)
            raise ValueError(err_msg)
        conf.cookies.update_current(cookie_data)
