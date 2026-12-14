#!/usr/bin/python
# -*- coding: utf-8 -*-
from PySide6 import QtCore, QtGui, QtWidgets
from PySide6.QtCore import Qt, QEvent, QObject
from PySide6.QtWidgets import QStackedLayout, QWidget, QVBoxLayout, QSizePolicy
from qfluentwidgets import (
    FluentIcon as FIF, ToolButton, ImageLabel, TransparentToolButton, ScrollArea, FlowLayout
)
from qfluentwidgets.common.style_sheet import setCustomStyleSheet

from GUI.uic.ui_mainwindow import Ui_MainWindow
from GUI.uic.qfluent import MonkeyPatch as FluentMonkeyPatch
from GUI.uic.qfluent.components import TextBrowserLite, FlexImageLabel, ExpandButton
from GUI.uic.qfluent.components.cutin_bubble import MascotBubbleHostMixin, StaticMascotLabel
from GUI.uic.qfluent.components.icons import CgsIcon
from GUI.uic.qfluent.components.preset_chips import PresetChipsBar
from GUI.uic.qfluent.components.site_choice_combo import SiteChoiceComboController
from GUI.uic.qfluent.components.cgs_8bit_tool_button import Cgs8BitToolButton
from GUI.uic.qfluent.components.site_latency import SiteLatencyCapsule
from GUI.core.timer import safe_single_shot
from variables import SPIDERS_LABELS, VER, Spider
from utils import conf, ori_path
from utils.config.qc import cgs_cfg
from utils.i18n import t


class _SleepWidgetResizeFilter(QObject):
    def __init__(self, owner):
        super().__init__(owner)
        self.owner = owner

    def eventFilter(self, obj, event):
        if obj is self.owner.sleepWidget and event.type() in (QEvent.Resize, QEvent.Show):
            self.owner.refresh_sleep_label_size()
        return False


class _MainWindowGeometryFilter(QObject):
    """主窗 resize/move 的几何落盘触发。

    ``SpiderGUI(QMainWindow, MitmMainWindow)`` 的 MRO 里 QWidget 排在 MitmMainWindow 之前，
    在混入类上覆盖 ``resizeEvent`` / ``moveEvent`` 不会被 Qt 派发（实测
    ``type(window).resizeEvent`` 解析到 ``QWidget.resizeEvent``），所以改由事件过滤器接收。
    """

    def __init__(self, owner):
        super().__init__(owner)
        self.owner = owner

    def eventFilter(self, obj, event):
        if obj is self.owner and event.type() in (QEvent.Resize, QEvent.Move):
            self.owner._schedule_geometry_persist()
        return False


class MitmMainWindow(MascotBubbleHostMixin, Ui_MainWindow):
    # 几何落盘：与 ToolWorkspaceWindow 同款做法——拖拽/缩放停止后延时写入，避免每帧写盘。
    _geometry_persist_timer = None
    _persist_ready = False
    _restored_geometry = False
    _early_shell_prepared = False
    _shell_geometry_locked = False
    _header_normal_metrics = None
    _saved_normal_win_h = 350
    siteLatencyCapsule = None
    expandBtn = None
    suggest = None

    def prepare_early_shell(self):
        """单主窗同壳早显：在装配重控件树前先设好标题、图标与记忆几何，让原生 CustomSplashScreen 直接在最终窗口位置落屏。"""
        if self._early_shell_prepared:
            return
        self._early_shell_prepared = True
        if not self.objectName():
            self.setObjectName("MainWindow")
        self.setMinimumSize(QtCore.QSize(800, 350))
        self.setMaximumSize(QtCore.QSize(16777215, 16777215))
        self.resize(800, 350)
        icon = QtGui.QIcon()
        icon.addFile(":/CGS-logo.png", QtCore.QSize(), QtGui.QIcon.Mode.Normal, QtGui.QIcon.State.Off)
        self.setWindowIcon(icon)
        self.setWindowTitle(QtCore.QCoreApplication.translate("MainWindow", f"ComicGUISpider {VER}"))
        self._restore_main_window_geometry()

    def setupUi(self, _mainWindow):
        _translate = QtCore.QCoreApplication.translate
        self.prepare_early_shell()
        # ui_mainwindow.py 生成码首行会硬调 resize(800, 350) 与 setMaximumSize(1200, 655)；
        # 主窗已按记忆尺寸同壳上屏时必须锁住几何，避免窗口闪缩跳变。
        self._shell_geometry_locked = True
        try:
            super(MitmMainWindow, self).setupUi(_mainWindow)
        finally:
            self._shell_geometry_locked = False
        _mainWindow.setWindowTitle(_translate("MainWindow", f"ComicGUISpider {VER}"))
        self.site_choice_combo = SiteChoiceComboController(self.chooseBox)
        self.preset()
        self._sleep_widget_resize_filter = _SleepWidgetResizeFilter(self)
        self.sleepWidget.installEventFilter(self._sleep_widget_resize_filter)
        self.setMaximumSize(QtCore.QSize(16777215, 16777215))
        # MRO 让 resizeEvent/moveEvent 覆盖失效，几何落盘改走事件过滤器。
        self._main_window_geometry_filter = _MainWindowGeometryFilter(self)
        self.installEventFilter(self._main_window_geometry_filter)
        self._header_normal_metrics = None
        self.horizontalLayout_input.setSpacing(6)
        self.apply_compact_header()

    def apply_translations(self):
        """依赖 i18n 翻译的文案设置，延迟到 set_language 之后调用"""
        self.searchinput.setClearButtonEnabled(1)
        current_index = self.chooseBox.currentIndex()
        blocker = QtCore.QSignalBlocker(self.chooseBox)
        self.chooseBox.clear()
        self.chooseBox.addItem(t("选择网站"))
        # chooseBox 位置 == 站点索引：SPIDERS_LABELS 的缺口（退役位）以空项补齐位次，
        # 否则其后站点整体前移、currentIndex() 不再等于站点索引；空项由 SiteChoiceComboController 永久隐藏。
        for index in range(1, max(SPIDERS_LABELS) + 1):
            label = SPIDERS_LABELS.get(index)
            if label is None:
                self.chooseBox.insertItem(index, "")
                continue
            if index in Spider and Spider(index) in Spider.specials():
                label += "🔞"
            self.chooseBox.insertItem(index, label)
        self.chooseBox.setCurrentIndex(current_index if 0 <= current_index < self.chooseBox.count() else 0)
        self.site_choice_combo.apply_configured_choices()
        del blocker
        self.domainBtn = TransparentToolButton(CgsIcon.MAIN_PUBLISH, self)
        self.domainBtn.setVisible(False)
        self.domainBtn.setIconSize(QtCore.QSize(24, 20))
        self.domainBtn.setFixedHeight(33)
        self.domainBtn.setStatusTip(t("域名管理"))
        self.horizontalLayout_3.insertWidget(1, self.domainBtn)
        self.loginBtn = TransparentToolButton(CgsIcon.MAIN_LOGIN, self)
        self.loginBtn.setVisible(False)
        self.loginBtn.setIconSize(QtCore.QSize(24, 24))
        self.loginBtn.setFixedHeight(33)
        self.loginBtn.setStatusTip(t("站点登录"))
        self.horizontalLayout_3.insertWidget(1, self.loginBtn)
        self.searchinput.setPlaceholderText(t("输入关键字"))
        self.searchinput.setTextMargins(0, 0, 28, 0)

        self.siteLatencyCapsule = SiteLatencyCapsule(self, self.frame)
        self.siteLatencyCapsule.set_compact_mode(bool(self.funcGroupBox.property("compactHeader")))
        self.horizontalLayout_input.insertWidget(
            self.horizontalLayout_input.indexOf(self.chooseBox) + 1, self.siteLatencyCapsule,
        )

        self.presetChipsBar = PresetChipsBar(self.centralwidget, show_pin_button=False)
        self.presetChipsBar.chipRemoved.connect(self._remove_search_preset_chip)
        self.presetChipsBar.pinRequested.connect(self._add_search_preset)
        if self.suggest is not None:
            self.suggest.bind_preset_panel(self.presetChipsBar, on_add_preset=self._add_search_preset)

        self.chooseBox.setToolTip(t("选中网站后看状态栏有输入提示"))
        self.previewBtn.setText(t("搜索并预览"))
        self.mpreviewBtn.setText(t("搜索并预览"))
        self.previewBtn.setStatusTip(t("点击进行搜索并预览"))
        self.progressBar.setStatusTip(t(" >>> Ⅰ、绿色填满表示完成 Ⅱ、 漏页情况下，可点击创可贴按钮提交任务补页"))
        self.previousPageBtn.setToolTip(t("上一页"))
        self.previousPageBtn.setStatusTip(t("上一页"))
        self.nextPageBtn.setToolTip(t("下一页"))
        self.nextPageBtn.setStatusTip(t("下一页"))
        self.pageEdit.setToolTip(t("翻页数"))
        self.pageEdit.setStatusTip(t("翻页数"))
        self.pageJumpBtn.setToolTip(t("翻页"))
        self.pageJumpBtn.setStatusTip(t("翻页"))
        self.pageJumpBtn.setText(t("跳页"))
        self.aggrBtn.setToolTip(t("聚合搜索"))
        self.aggrBtn.setStatusTip(t("聚合搜索"))
        self.clipBtn.setToolTip(t("读剪贴板"))
        self.clipBtn.setStatusTip(t("读剪贴板"))
        self.confBtn.setToolTip(t("配置"))
        self.confBtn.setStatusTip(t("配置"))
        self.retrybtn.setToolTip(t("重置搜索"))
        self.retrybtn.setStatusTip(t("重置搜索"))
        if hasattr(self, "repairBtn"):
            self.repairBtn.setStatusTip(t("补漏页"))
        self.setup_bubble_widget()

    def _add_search_preset(self):
        text = self.searchinput.text().strip()
        if not text:
            return
        FluentMonkeyPatch.add_to_completer(text, self.chooseBox.currentIndex(), self)

    def _remove_search_preset_chip(self, term: str):
        idx = self.chooseBox.currentIndex()
        if idx <= 0:
            return
        PresetChipsBar.remove_site_preset(idx, term)
        self.set_completer()

    def apply_compact_header(self, compact: bool | None = None):
        is_compact = bool(cgs_cfg.compactHeader.value) if compact is None else bool(compact)
        if self._header_normal_metrics is None:
            self._header_normal_metrics = {
                "v4_margins": self.verticalLayout_4.contentsMargins(),
                "v4_spacing": self.verticalLayout_4.spacing(),
                "func_min": self.funcGroupBox.minimumSize(),
                "func_max": self.funcGroupBox.maximumSize(),
                "page_frame_min_h": self.pageFrame.minimumHeight(),
                "jump_spacing": self.verticalLayoutPageJump.spacing(),
                "page_edit_min_h": self.pageEdit.minimumHeight(),
                "page_edit_max_h": self.pageEdit.maximumHeight(),
                "spin_btn_size": self.pageEdit.compactSpinButton.size(),
                "page_jump_min_h": self.pageJumpBtn.minimumHeight(),
                "page_jump_max_h": self.pageJumpBtn.maximumHeight(),
                "page_jump_icon": self.pageJumpBtn.iconSize(),
                "preview_min": self.previewBtn.minimumSize(),
                "preview_max": self.previewBtn.maximumSize(),
                "preview_icon": self.previewBtn.iconSize(),
                "preview_style": self.previewBtn.toolButtonStyle(),
                "mpreview_min": self.mpreviewBtn.minimumSize(),
                "mpreview_max": self.mpreviewBtn.maximumSize(),
                "mpreview_icon": self.mpreviewBtn.iconSize(),
                "mpreview_style": self.mpreviewBtn.toolButtonStyle(),
                "win_min": self.minimumSize(),
                "win_h": self.height(),
            }
        m = self._header_normal_metrics
        was_compact = bool(self.funcGroupBox.property("compactHeader"))
        panel_expanded = bool(self.expandBtn.expanded) if self.expandBtn is not None else False
        if is_compact:
            if not was_compact:
                self._saved_normal_win_h = max(350, self.height())
            self.showArea.setVisible(False)
            self.verticalLayout_4.setContentsMargins(6, 4, 6, 4)
            self.verticalLayout_4.setSpacing(2)
            self.funcGroupBox.setMinimumSize(QtCore.QSize(670, 93))
            self.funcGroupBox.setMaximumSize(QtCore.QSize(9999, 93))
            self.pageFrame.setMinimumHeight(44)
            self.verticalLayoutPageJump.setSpacing(2)
            self.pageEdit.setFixedHeight(24)
            self.pageEdit.compactSpinButton.setFixedSize(26, 24)
            self.pageJumpBtn.setFixedHeight(18)
            self.pageJumpBtn.setIconSize(QtCore.QSize(15, 15))
            for pbtn in (self.previewBtn, self.mpreviewBtn):
                pbtn.setMinimumSize(QtCore.QSize(76, 56))
                pbtn.setMaximumSize(QtCore.QSize(76, 80))
                pbtn.setToolButtonStyle(Qt.ToolButtonIconOnly)
            if self.siteLatencyCapsule is not None:
                self.siteLatencyCapsule.set_compact_mode(True)
            self.toolBtn.set_compact_mode(True)
            if not panel_expanded:
                self.setMinimumSize(QtCore.QSize(800, 128))
                self.resize(self.width(), 136)
        else:
            self.showArea.setVisible(True)
            self.verticalLayout_4.setContentsMargins(m["v4_margins"])
            self.verticalLayout_4.setSpacing(m["v4_spacing"])
            self.funcGroupBox.setMinimumSize(m["func_min"])
            self.funcGroupBox.setMaximumSize(m["func_max"])
            self.pageFrame.setMinimumHeight(m["page_frame_min_h"])
            self.verticalLayoutPageJump.setSpacing(m["jump_spacing"])
            self.pageEdit.setMaximumHeight(m["page_edit_max_h"])
            self.pageEdit.setMinimumHeight(m["page_edit_min_h"])
            self.pageEdit.compactSpinButton.setFixedSize(m["spin_btn_size"])
            self.pageJumpBtn.setMaximumHeight(m["page_jump_max_h"])
            self.pageJumpBtn.setMinimumHeight(m["page_jump_min_h"])
            self.pageJumpBtn.setIconSize(m["page_jump_icon"])
            self.previewBtn.setMinimumSize(m["preview_min"])
            self.previewBtn.setMaximumSize(m["preview_max"])
            self.previewBtn.setIconSize(m["preview_icon"])
            self.previewBtn.setToolButtonStyle(m["preview_style"])
            self.mpreviewBtn.setMinimumSize(m["mpreview_min"])
            self.mpreviewBtn.setMaximumSize(m["mpreview_max"])
            self.mpreviewBtn.setIconSize(m["mpreview_icon"])
            self.mpreviewBtn.setToolButtonStyle(m["mpreview_style"])
            if self.siteLatencyCapsule is not None:
                self.siteLatencyCapsule.set_compact_mode(False)
            self.toolBtn.set_compact_mode(False)
            self.setMinimumSize(m["win_min"])
            target_h = max(350, self._saved_normal_win_h if was_compact else m["win_h"])
            if panel_expanded:
                self.resize(self.width(), max(self.height(), target_h))
            else:
                self.resize(self.width(), target_h)
        self.funcGroupBox.setProperty("compactHeader", is_compact)

    # === bg and bubble.svg

    def _mk_overlay(self, parent, name, image, *, init=None, lower=False, label_cls=ImageLabel):
        current = getattr(self, name, None)
        if current is not None:
            current.hide()
            current.deleteLater()
        label = label_cls(parent)
        label.setObjectName(name)
        label.setImage(image)
        if init:
            init(label)
        pixmap = label.pixmap()
        label.show()
        if lower:
            label.lower()
        return label, pixmap

    def setup_bubble_widget(self):
        self._repaint_textBrowser()
        
        if hasattr(self, "tbWidgetLayout") and self.textBrowser.parent() is self.tbWidget:
            self.tbWidgetLayout.removeWidget(self.textBrowser)
        self.tbWidgetStackHost = QWidget(self.tbWidget)
        self.tbWidgetStackHost.setMinimumHeight(140)
        self.tbWidgetStackHost.setObjectName("tbWidgetStackHost")
        self.tbWidgetStackedLayout = QStackedLayout(self.tbWidgetStackHost)
        self.tbWidgetStackedLayout.setObjectName("tbWidgetStackedLayout")
        self.tbWidgetStackedLayout.setContentsMargins(0, 0, 0, 0)
        self.tbWidgetStackedLayout.setStackingMode(QStackedLayout.StackAll)
        self.bubbleLabel = FlexImageLabel(self.tbWidgetStackHost)
        self.bubbleLabel.setObjectName("bubbleLabel")
        self.bubbleLabel.setImage(':/speak.svg')
        self.bubbleLabel.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Ignored)
        self.bubbleLabel.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.tbWidgetStackedLayout.addWidget(self.bubbleLabel)
        contentWidget = QWidget(self.tbWidgetStackHost)
        contentWidget.setAttribute(Qt.WA_TranslucentBackground)
        contentLayout = QVBoxLayout(contentWidget)
        contentLayout.setContentsMargins(10,7,16,7)
        contentLayout.setSpacing(0)
        contentLayout.addWidget(self.textBrowser)
        self.tbWidgetStackedLayout.addWidget(contentWidget)

        self.tbWidgetStackedLayout.setCurrentWidget(contentWidget)
        if hasattr(self, "tbWidgetLayout"):
            self.tbWidgetLayout.addWidget(self.tbWidgetStackHost)

        _tb_qss = "QTextBrowser, TextBrowser { background: transparent; border: none; }"
        setCustomStyleSheet(self.textBrowser, _tb_qss, _tb_qss)

    def setup_sleep_widget(self, _img=None):
        self.sleepLabel, self.sleepBasePixmap = self._mk_overlay(
            self.sleepWidget, "sleepLabel", _img or str(ori_path.joinpath("docs/public/cgs_sleep.png")),
            init=lambda l: (l.setAlignment(Qt.AlignLeft | Qt.AlignBottom), l.setScaledContents(True)),
            label_cls=StaticMascotLabel,
        )
        if getattr(self, "l2d_stage", None) is not None and isinstance(self.sleepWidget.layout(), QStackedLayout):
            self.l2d_stage.bind_sleep_label(self.sleepLabel)
        self.sync_mascot_bubble_surface()
        safe_single_shot(0, self._sync_sleep_widget_geometry)

    def resizeEvent(self, event):
        QtWidgets.QMainWindow.resizeEvent(self, event)
        self.refresh_sleep_label_size()

    # === main window geometry persistence

    def _restore_main_window_geometry(self):
        """按上次落盘的宽高恢复主窗；无记录时保留 .ui 里的默认尺寸。"""
        from utils.config.qc import cgs_cfg

        saved_rect = list(cgs_cfg.mainWindowRect.value or [])
        if len(saved_rect) < 4:
            self._persist_ready = True
            return
        x, y, width, height = (int(value) for value in saved_rect[:4])
        fitted = self._normalized_main_window_rect(x, y, width, height)
        self.setGeometry(fitted)
        self._restored_geometry = True
        self._persist_ready = True

    @staticmethod
    def _normalized_main_window_rect(x: int, y: int, width: int, height: int) -> QtCore.QRect:
        """显示器变化后仍要落在可见区域内：保留最小可用宽高，离屏则回主屏居中。"""
        from PySide6.QtGui import QGuiApplication

        min_width, min_height = 800, 350
        width = max(min_width, int(width))
        height = max(min_height, int(height))
        proposed = QtCore.QRect(int(x), int(y), width, height)

        screens = QGuiApplication.screens()
        if not screens:
            return proposed

        def _visible_enough(rect: QtCore.QRect) -> bool:
            return any(
                screen.availableGeometry().intersected(rect).width() >= 120
                and screen.availableGeometry().intersected(rect).height() >= 48
                and rect.top() >= screen.availableGeometry().top()
                for screen in screens
            )

        if _visible_enough(proposed):
            return proposed

        available = (QGuiApplication.primaryScreen() or screens[0]).availableGeometry()
        fitted_width = min(width, available.width())
        fitted_height = min(height, available.height())
        return QtCore.QRect(
            available.x() + max(0, (available.width() - fitted_width) // 2),
            available.y() + max(0, (available.height() - fitted_height) // 2),
            fitted_width,
            fitted_height,
        )

    def _persist_main_window_geometry(self):
        from utils.config.qc import cgs_cfg

        if not self._persist_ready or self.isMinimized() or self.isMaximized():
            return
        # 存原始尺寸，不做屏幕收敛：用户在大屏上的尺寸要原样记住，
        # 换到小屏时的可见性修正放在 _restore_main_window_geometry。
        geo = self.geometry()
        height = geo.height()
        if bool(getattr(self, "funcGroupBox", None) and self.funcGroupBox.property("compactHeader")):
            prev = list(cgs_cfg.mainWindowRect.value or [])
            prev_h = int(prev[3]) if len(prev) >= 4 else 0
            height = max(350, self._saved_normal_win_h, prev_h)
        cgs_cfg.mainWindowRect.value = [geo.x(), geo.y(), geo.width(), height]
        cgs_cfg.save()

    def _schedule_geometry_persist(self):
        """拖拽/缩放停止 600ms 后落盘：托盘退出等路径不触发 closeEvent，只在关窗落盘会丢。"""
        if not self._persist_ready:
            return
        if self._geometry_persist_timer is None:
            self._geometry_persist_timer = QtCore.QTimer(self)
            self._geometry_persist_timer.setSingleShot(True)
            self._geometry_persist_timer.timeout.connect(self._persist_main_window_geometry)
        self._geometry_persist_timer.start(600)

    _DEFAULT_HEIGHT_CAP = 0  # 默认用 minHeight

    def _sync_sleep_widget_geometry(self):
        self.refresh_sleep_label_size()
        if self._restored_geometry or bool(getattr(self, "funcGroupBox", None) and self.funcGroupBox.property("compactHeader")):
            # 已有 qconfig 记录或处于紧凑态：别按背景图比例改窗口尺寸。
            return
        h = self.height() + self.sleepLabel.height() - self.sleepWidget.height()
        self.resize(self.width(), min(h, self._DEFAULT_HEIGHT_CAP))

    def refresh_sleep_label_size(self):
        if not getattr(self, "sleepLabel", None) or not getattr(self, "sleepBasePixmap", None):
            return
        sw = self.sleepWidget.width()
        act_h = int(sw * (self.sleepBasePixmap.height() / self.sleepBasePixmap.width()))
        self.sleepLabel.setFixedSize(sw, act_h)
        self.sleepLabel.move(0, max(0, self.sleepWidget.height()-act_h))

    # ===

    def _repaint_textBrowser(self):
        if getattr(self, 'textBrowser', None):
            self.textBrowser.setParent(None)
            self.textBrowser.deleteLater()
        self.textBrowser = TextBrowserLite(self)
        sizePolicy = QtWidgets.QSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Expanding)
        sizePolicy.setHorizontalStretch(0)
        sizePolicy.setVerticalStretch(0)
        sizePolicy.setHeightForWidth(self.textBrowser.sizePolicy().hasHeightForWidth())
        self.textBrowser.setSizePolicy(sizePolicy)
        self.textBrowser.setMinimumSize(QtCore.QSize(20, 140))
        self.textBrowser.setObjectName("textBrowser")
        self.tbWidgetLayout.addWidget(self.textBrowser)
        FluentMonkeyPatch.rbutton_menu_textBrowser(self.textBrowser, self)

    def _install_8bit_tool_button(self):
        """Replace generated QToolButton ``toolBtn`` in-place inside row 0 ``verticalLayout_3``."""
        old_btn = getattr(self, "toolBtn", None)
        if old_btn is not None:
            self.verticalLayout_3.removeWidget(old_btn)
            old_btn.setObjectName("")
            old_btn.hide()
            old_btn.deleteLater()
        self.toolBtn = Cgs8BitToolButton(self.frame)
        self.verticalLayout_3.setContentsMargins(0, 0, 0, 0)
        self.verticalLayout_3.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.verticalLayout_3.addWidget(self.toolBtn, 0, Qt.AlignmentFlag.AlignCenter)

    def preset(self):
        self._install_8bit_tool_button()
        self.retrybtn.setIcon(CgsIcon.REBOOT.fixed_light_surface_icon())
        self.retrybtn.setDisabled(True)
        self.clipBtn.setDisabled(1)
        self.clipBtn.setVisible(False)
        self.aggrBtn.setVisible(False)
        self.htBtn.setVisible(False)
        for row_btn in (self.aggrBtn, self.clipBtn, self.htBtn):
            row_btn.setMaximumHeight(33)
        
        self.openPBtn = ToolButton(self.frame)
        sizePolicy = QtWidgets.QSizePolicy(QtWidgets.QSizePolicy.Fixed, QtWidgets.QSizePolicy.Expanding)
        self.openPBtn.setSizePolicy(sizePolicy)
        self.openPBtn.setMinimumSize(QtCore.QSize(40, 0))
        self.openPBtn.setObjectName("openPBtn")
        self.openPBtn.setIcon(FIF.FOLDER)
        self.toolVLayout.insertWidget(0, self.openPBtn)
        for pbtn in (self.previewBtn, self.mpreviewBtn):
            pbtn.setMinimumSize(QtCore.QSize(76, 60))
            pbtn.setMaximumSize(QtCore.QSize(76, 110))
        self.mpreviewBtn.setVisible(False)
        self.funcGroupBox.setMinimumSize(QtCore.QSize(670, 104))
        self.funcGroupBox.setMaximumSize(QtCore.QSize(9999, 104))
        self.pageFrame.setMinimumHeight(55)
        self.pageFrame.setVisible(False)
        self.verticalLayoutPageJump.setSpacing(2)
        self.pageEdit.setFixedSize(78, 33)
        self.pageEdit.compactSpinButton.setFixedSize(26, 33)
        self.pageJumpBtn.setFixedSize(78, 20)
        self.pageJumpBtn.setIconSize(QtCore.QSize(18, 18))

    def task_init(self):
        self.expandBtn = ExpandButton(self)
        self.shareBtn = TransparentToolButton(CgsIcon.MAIN_SHARE, self)
        self.clearBtn = TransparentToolButton(FIF.BROOM)
        self.repairBtn = TransparentToolButton(CgsIcon.MAIN_REPAIR, self)
        self.repairBtn.setStatusTip(t("补漏页"))

        self.scroll_content = QWidget()
        self.flow_layout = FlowLayout(self.scroll_content)
        self.flow_layout.setContentsMargins(4, 4, 4, 4)
        self.flow_layout.setHorizontalSpacing(8)
        self.flow_layout.setVerticalSpacing(8)

        self.scroll_area = ScrollArea()
        self.scroll_area.setWidget(self.scroll_content)
        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.enableTransparentBackground()

        self.barHLayout.insertWidget(0, self.expandBtn)
        self.barHLayout.addWidget(self.shareBtn)
        self.barHLayout.addWidget(self.repairBtn)
        self.barHLayout.addWidget(self.clearBtn)
        self.barVLayout.addWidget(self.scroll_area)

        self.shareBtn.setVisible(False)
        self.expandBtn.setVisible(False)
        self.repairBtn.setVisible(False)
        self.clearBtn.setVisible(False)
        self.scroll_area.setVisible(False)
