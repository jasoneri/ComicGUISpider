from __future__ import annotations

from PySide6 import QtWidgets, QtCore
from PySide6.QtWidgets import QSizePolicy
from PySide6.QtCore import Qt, QUrl, Signal, QSize
from GUI.core.timer import safe_single_shot
from PySide6.QtGui import QDesktopServices, QPixmap, QImageReader, QImage, QMovie
from PySide6.QtWidgets import QWidget, QHBoxLayout, QGraphicsView, QGraphicsScene, QCompleter

from qfluentwidgets import (
    TransparentToolButton, HyperlinkButton, PrimaryPushButton, PushButton, ToolButton,
    FluentIcon, FluentIconBase, LineEdit, LineEditButton,
    VBoxLayout, FlyoutViewBase,
    InfoBarIcon, InfoBarPosition, IndeterminateProgressBar, BodyLabel,
    TeachingTip, ImageLabel, TeachingTipView, PrimaryToolButton, TeachingTipTailPosition, 
    StrongBodyLabel, SwitchButton, ComboBox, qconfig
)
from qfluentwidgets.common.style_sheet import setCustomStyleSheet

_COMPACT_PUSH_BTN_QSS = "PushButton { font-size: 11px; padding: 0 4px; }"

from GUI.uic.qfluent.components.icons import CgsIcon
from GUI.core import notify
from .flyout_kit import CustomTeachingTip
from .compact_switch import CompactSwitchTile
from GUI.core.anim import (
    ClipRevealContainer,
    ContentTarget,
    Easing,
    ExpandCollapseOrchestrator,
    ProxyRotationController,
)
from utils import conf
from utils.config.qc import cgs_cfg
from utils.i18n import t
from utils.network.doh_policy import DEFAULT_DOH_URL


class DoHButtonController:
    def __init__(self, button, parent, on_saved=None, tail_position=TeachingTipTailPosition.RIGHT):
        self._button = button
        self._parent = parent
        self._on_saved = on_saved
        self._tail_position = tail_position
        self._tip = None
        self._button.clicked.connect(self.show_tip)

    def show_tip(self):
        if self._tip is not None:
            self._tip.close()
        dohEdit = LineEdit(self._parent)
        dohEdit.setMinimumWidth(360)
        dohEdit.setPlaceholderText(DEFAULT_DOH_URL)
        dohEdit.setText(cgs_cfg.doh.get_url())
        completer = QCompleter(cgs_cfg.doh.get_history(), dohEdit)
        completer.setFilterMode(Qt.MatchStartsWith)
        completer.setCompletionMode(QCompleter.PopupCompletion)
        dohEdit.setCompleter(completer)
        dohEdit.setClearButtonEnabled(True)
        dohSvBtn = PrimaryToolButton(FluentIcon.SAVE, self._parent)
        tip = CustomTeachingTip.create(
            [dohEdit, dohSvBtn],target=self._button,parent=self._parent,tailPosition=self._tail_position,
        )
        self._tip = tip
        tip.destroyed.connect(lambda *_args: setattr(self, "_tip", None))
        dohEdit.returnPressed.connect(dohSvBtn.click)
        dohSvBtn.clicked.connect(lambda: self._save(dohEdit.text()))

    def _save(self, raw_value: str):
        try:
            doh_url = cgs_cfg.doh.set_url(raw_value)
        except Exception as exc:
            import logging
            logging.getLogger(__name__).warning("DoH config save failed: %s", exc)
            notify.show(
                "error", title="", content=t("DoH 配置保存失败，请查看日志"), position=InfoBarPosition.BOTTOM,
                duration=8000, parent=self._parent)
            return
        notify.show(
            "success", title="", content=t("DoH 配置保存成功"), position=InfoBarPosition.BOTTOM,
            duration=2500, parent=self._parent)
        if callable(self._on_saved):
            self._on_saved(doh_url)
        if self._tip is not None:
            self._tip.close()


class CustEdit(LineEdit):
    custSignal = Signal(str)
    clearSignal = Signal()
    icon: FluentIconBase = None
    
    def __init__(self, parent=None):
        super().__init__(parent)
        self.btn = LineEditButton(self.icon, self)
        self.hBoxLayout.addWidget(self.btn, 0, Qt.AlignRight)
        self.setSizePolicy(QSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding))
        self.setClearButtonEnabled(True)
        self.setTextMargins(0, 0, 59, 0)
        self.btn.clicked.connect(self.do)
        self.returnPressed.connect(self.do)
        self.clearButton.clicked.connect(self.clearSignal)

    def setClearButtonEnabled(self, enable: bool):
        self._isClearButtonEnabled = enable
        self.setTextMargins(0, 0, 28*enable+30, 0)
    
    def do(self):
        """self logic"""


class LinkEdit(CustEdit):
    """ Search line edit """
    icon = FluentIcon.LINK

    def do(self):
        text = self.text().strip()
        if text:
            self.custSignal.emit(text)
        else:
            self.clearSignal.emit()


class FilterEdit(CustEdit):
    """ Filter line edit """
    icon = FluentIcon.FILTER

    def do(self):
        text = self.text().strip()
        if text:
            self.custSignal.emit(text)
        else:
            self.clearSignal.emit()


class AcceptEdit(CustEdit):
    """ Search line edit """
    icon = FluentIcon.ACCEPT

    def do(self):
        self.custSignal.emit(self.text().strip())


class FlexImageLabel(ImageLabel):
    def setImage(self, image=None):
        self.image = image or QImage()
        if isinstance(image, str):
            reader = QImageReader(image)
            if reader.supportsAnimation():
                self.setMovie(QMovie(image))
            else:
                self.image = reader.read()
        elif isinstance(image, QPixmap):
            self.image = image.toImage()
        self.update()

    def sizeHint(self):
        return QSize(0, 0)

    def minimumSizeHint(self):
        return QSize(0, 0)


class CustomInfoBar:
    """Compatibility facade delegating legacy callers to GUI.core.notify."""

    _TYPE_TO_LEVEL = {
        "INFORMATION": "info",
        "SUCCESS": "success",
        "WARNING": "warning",
        "ERROR": "error",
    }

    @classmethod
    def _resolve_level(cls, _type: str) -> str:
        return cls._TYPE_TO_LEVEL.get(str(_type or "ERROR").upper(), "error")

    @classmethod
    def show(cls, title, content, parent, url, url_name, _type="ERROR", **kw):
        icon = kw.pop("icon", getattr(InfoBarIcon, _type.upper()))
        position = kw.pop("position", InfoBarPosition.BOTTOM)
        duration = kw.pop("duration", -1)
        orient = kw.pop("orient", Qt.Horizontal)
        is_closable = kw.pop("isClosable", kw.pop("is_closable", True))
        return notify.show(
            cls._resolve_level(_type),
            title=title,
            content=content,
            parent=parent,
            url=url,
            url_name=url_name,
            icon=icon,
            position=position,
            duration=duration,
            orient=orient,
            is_closable=is_closable,
            **kw,
        )

    @classmethod
    def show_custom(cls, title, content, parent, _type="ERROR", ib_pos=InfoBarPosition.BOTTOM, duration=-1,
                    widgets=None, **kw):
        icon = kw.pop("icon", getattr(InfoBarIcon, _type.upper()))
        position = kw.pop("position", ib_pos)
        orient = kw.pop("orient", Qt.Horizontal)
        is_closable = kw.pop("isClosable", kw.pop("is_closable", True))
        return notify.show(
            cls._resolve_level(_type),
            title=title,
            content=content,
            parent=parent,
            icon=icon,
            position=position,
            duration=duration,
            orient=orient,
            is_closable=is_closable,
            widgets=list(widgets) if widgets else None,
            **kw,
        )


class ExpandSettings(QtWidgets.QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.conf_dia = parent
        self.setVisible(False)
        self._driver = None
        self._section_widgets = []
        self._expanded_state = False
        self._session_active = False
        self._base_window_h: int | None = None
        self._base_completer_h: int | None = None
        self.setupUi()
        self.bind()

    @property
    def expanded_state(self) -> bool:
        """展开/收起的目标状态（toggle 时同步置位，动画期间稳定可信；
        advBtn 非 checkable，isChecked 恒 False，不能当状态真值）。"""
        return self._expanded_state

    def setupUi(self):
        self.main_layout = VBoxLayout(self)
        self.main_layout.setContentsMargins(0, 0, 0, 0)
        self.main_layout.setSpacing(0)
        self.setLayout(self.main_layout)

        self.clip_container = ClipRevealContainer(self)
        self.main_layout.addWidget(self.clip_container)

        body = self.clip_container.body
        self.body_layout = VBoxLayout(body)
        self.body_layout.setContentsMargins(0, 0, 0, 0)
        self.body_layout.setSpacing(6)

        self.cookies_section = QtWidgets.QWidget(body)
        cookiesLayout = QtWidgets.QHBoxLayout()
        cookiesLayout.setContentsMargins(0, 0, 0, 0)
        cookiesLayout.setSpacing(8)
        cookiesLayout.setObjectName("cookiesLayout")
        self.cookiesLeftHost = QtWidgets.QWidget(self.cookies_section)
        self.cookiesLeftHost.setFixedWidth(76)
        self.cookiesLeftHost.setObjectName("cookiesLeftHost")
        self.conf_dia.cookiesLeftHost = self.cookiesLeftHost
        self.conf_dia.verticalLayout_3 = QtWidgets.QVBoxLayout(self.cookiesLeftHost)
        self.conf_dia.verticalLayout_3.setContentsMargins(0, 0, 0, 0)
        self.conf_dia.verticalLayout_3.setSpacing(3)
        self.conf_dia.verticalLayout_3.setObjectName("verticalLayout_3")
        self.conf_dia.cookiesLabel = StrongBodyLabel(self.cookiesLeftHost)
        self.conf_dia.cookiesLabel.setEnabled(True)
        self.conf_dia.cookiesLabel.setMinimumSize(QtCore.QSize(76, 20))
        self.conf_dia.cookiesLabel.setMaximumSize(QtCore.QSize(76, 20))
        self.conf_dia.cookiesLabel.setAlignment(QtCore.Qt.AlignCenter)
        self.conf_dia.cookiesLabel.setObjectName("cookiesLabel")
        self.conf_dia.cookiesLabel.setText("Cookies")
        self.conf_dia.verticalLayout_3.addWidget(self.conf_dia.cookiesLabel)
        self.conf_dia.cookiesBox = ComboBox(self.cookiesLeftHost)
        self.conf_dia.cookiesBox.setFixedWidth(74)
        self.conf_dia.cookiesBox.setObjectName("cookiesBox")
        self.conf_dia.verticalLayout_3.addWidget(self.conf_dia.cookiesBox)
        self.conf_dia.cookieFlyoutBtn = PushButton(t("📋 诊断"), self.cookiesLeftHost)
        self.conf_dia.cookieFlyoutBtn.setObjectName("cookieFlyoutBtn")
        self.conf_dia.cookieFlyoutBtn.setFixedSize(74, 24)
        setCustomStyleSheet(self.conf_dia.cookieFlyoutBtn, _COMPACT_PUSH_BTN_QSS, _COMPACT_PUSH_BTN_QSS)
        self.conf_dia.verticalLayout_3.addWidget(self.conf_dia.cookieFlyoutBtn)
        self.conf_dia.verticalLayout_3.addStretch(1)
        cookiesLayout.addWidget(self.cookiesLeftHost)
        setattr(self.conf_dia, "horizontalLayout_label_cookies", cookiesLayout)

        self.cust_map_section = QtWidgets.QWidget(body)
        custMapLayout = QtWidgets.QHBoxLayout()
        custMapLayout.setContentsMargins(0, 0, 0, 0)
        custMapLayout.setSpacing(8)
        custMapLayout.setObjectName("custMapLayout")
        self.custMapLeftHost = QtWidgets.QWidget(self.cust_map_section)
        self.custMapLeftHost.setFixedWidth(76)
        self.custMapLeftHost.setObjectName("custMapLeftHost")
        self.conf_dia.custMapLeftHost = self.custMapLeftHost
        self.custMapLabelLayout = QtWidgets.QVBoxLayout(self.custMapLeftHost)
        self.custMapLabelLayout.setContentsMargins(0, 0, 0, 0)
        self.custMapLabelLayout.setSpacing(4)
        custMapLabel = StrongBodyLabel(self.custMapLeftHost)
        custMapLabel.setMinimumSize(QtCore.QSize(76, 20))
        custMapLabel.setMaximumSize(QtCore.QSize(76, 20))
        custMapLabel.setAlignment(QtCore.Qt.AlignCenter)
        custMapLabel.setObjectName("label_3")
        custMapLabel.setText(t("映射"))
        self.conf_dia.remapRulesBtn = PushButton(t("✎ 规则"), self.custMapLeftHost)
        self.conf_dia.remapRulesBtn.setObjectName("remapRulesBtn")
        self.conf_dia.remapRulesBtn.setFixedSize(74, 24)
        setCustomStyleSheet(self.conf_dia.remapRulesBtn, _COMPACT_PUSH_BTN_QSS, _COMPACT_PUSH_BTN_QSS)
        self.conf_dia.remapRulesBtn.clicked.connect(self._open_remap_rules_dialog)
        self.custMapLabelLayout.addWidget(custMapLabel)
        self.custMapLabelLayout.addWidget(self.conf_dia.remapRulesBtn)
        self.custMapLabelLayout.addStretch(1)
        custMapLayout.addWidget(self.custMapLeftHost)
        setattr(self.conf_dia, "horizontalLayout_label_custom_map", custMapLayout)

        def _make_switch(obj_name: str, text: str) -> CompactSwitchTile:
            sw = CompactSwitchTile(body)
            sw.setObjectName(obj_name)
            sw.setOnText(text)
            sw.setOffText(text)
            return sw

        second_row = QtWidgets.QHBoxLayout()
        second_row.setContentsMargins(0, 0, 0, 0)
        second_row.setSpacing(10)
        lang_label = StrongBodyLabel(t("语言"), body)
        pypi_label = StrongBodyLabel(t("pypi源"), body)
        postprocess_label = StrongBodyLabel(t("图片压缩转换"), body)
        postprocess_label.setObjectName("postprocessFormatLabel")
        self.conf_dia.lang_label = lang_label
        self.conf_dia.pypi_label = pypi_label
        self.conf_dia.postprocessFormatLabel = postprocess_label
        self.conf_dia.postprocessImageFormatBox = ComboBox(body)
        self.conf_dia.postprocessImageFormatBox.setObjectName("postprocessImageFormatBox")
        for label_text, fmt_key in ((t("保持原图"), "keep"), (t("高压缩 WebP"), "webp"), (t("高压缩 AVIF"), "avif")):
            self.conf_dia.postprocessImageFormatBox.addItem(label_text, userData=fmt_key)
        second_row.addWidget(lang_label)
        second_row.addWidget(self.conf_dia.langBox)
        second_row.addSpacing(8)
        second_row.addWidget(pypi_label)
        second_row.addWidget(self.conf_dia.pypiSourceBox)
        second_row.addSpacing(8)
        second_row.addWidget(postprocess_label)
        second_row.addWidget(self.conf_dia.postprocessImageFormatBox)
        second_row.addStretch(1)

        cookies_section_layout = QtWidgets.QVBoxLayout(self.cookies_section)
        cookies_section_layout.setContentsMargins(0, 0, 0, 0)
        cookies_section_layout.setSpacing(0)
        cookies_section_layout.addLayout(cookiesLayout)

        cust_map_section_layout = QtWidgets.QVBoxLayout(self.cust_map_section)
        cust_map_section_layout.setContentsMargins(0, 0, 0, 0)
        cust_map_section_layout.setSpacing(0)
        cust_map_section_layout.addLayout(custMapLayout)

        self.second_row_section = QtWidgets.QWidget(body)
        second_row_section_layout = QtWidgets.QVBoxLayout(self.second_row_section)
        second_row_section_layout.setContentsMargins(0, 0, 0, 0)
        second_row_section_layout.setSpacing(0)
        second_row_section_layout.addLayout(second_row)

        self.conf_dia.skipDev = _make_switch("skipDev", t("跳过开发版"))
        self.conf_dia.kbShowDhb = _make_switch("kbShowDhb", t("展示拷贝单行本"))
        self.conf_dia.postprocessSkipCorruptCheck = _make_switch(
            "postprocessSkipCorruptCheck", t("坏图跳过并生成缺页清单")
        )
        self.conf_dia.comicInfoCheck = _make_switch("comicInfoCheck", t("自动生成 ComicInfo.xml"))
        self.conf_dia.compactHeaderBtn = _make_switch(
            "compactHeaderBtn", t("紧凑悬浮舱")
        )
        self.conf_dia.groupBySiteBtn = _make_switch(
            "groupBySiteBtn", t("任务面板按站点分组")
        )
        self._sync_switch_grid_columns()

        postprocess_row = QtWidgets.QHBoxLayout()
        postprocess_row.setContentsMargins(0, 4, 0, 0)
        postprocess_row.setSpacing(8)
        postprocess_row.addWidget(self.conf_dia.skipDev, 1)
        postprocess_row.addWidget(self.conf_dia.kbShowDhb, 1)
        postprocess_row.addWidget(self.conf_dia.postprocessSkipCorruptCheck, 1)

        self.postprocess_section = QtWidgets.QWidget(body)
        postprocess_section_layout = QtWidgets.QVBoxLayout(self.postprocess_section)
        postprocess_section_layout.setContentsMargins(0, 0, 0, 0)
        postprocess_section_layout.setSpacing(0)
        postprocess_section_layout.addLayout(postprocess_row)

        self.ux_prefs_section = QtWidgets.QWidget(body)
        ux_prefs_section_layout = QtWidgets.QVBoxLayout(self.ux_prefs_section)
        ux_prefs_section_layout.setContentsMargins(0, 0, 0, 0)
        ux_prefs_section_layout.setSpacing(0)
        ux_prefs_row = QtWidgets.QHBoxLayout()
        ux_prefs_row.setContentsMargins(0, 0, 0, 4)
        ux_prefs_row.setSpacing(8)
        ux_prefs_row.addWidget(self.conf_dia.comicInfoCheck, 1)
        ux_prefs_row.addWidget(self.conf_dia.compactHeaderBtn, 1)
        ux_prefs_row.addWidget(self.conf_dia.groupBySiteBtn, 1)
        ux_prefs_section_layout.addLayout(ux_prefs_row)

        self.body_layout.addWidget(self.cookies_section)
        self.body_layout.addWidget(self.cust_map_section)
        self.body_layout.addWidget(self.second_row_section)
        self.body_layout.addWidget(self.postprocess_section)
        self.body_layout.addWidget(self.ux_prefs_section)
        self._section_widgets = [
            self.cookies_section,
            self.cust_map_section,
            self.second_row_section,
            self.postprocess_section,
            self.ux_prefs_section,
        ]

    def bind(self):
        self._driver = ExpandCollapseOrchestrator(
            window_target=self.conf_dia,
            content_targets=[
                ContentTarget(
                    widget=self.clip_container,
                    measure_height=self._measure_clip_target_height,
                    apply_height=self._apply_clip_reveal,
                    manage_visibility=False,
                ),
            ],
            duration_ms=240,
            collapse_duration_ms=200,
            easing=Easing.OUT_QUART,
            collapse_easing=Easing.OUT,
            interruptible=True,
            window_target_height_getter=self._window_target_height,
            before_expand=self._before_expand,
            after_expand=self._after_expand,
            before_collapse=self._before_collapse,
            after_collapse=self._after_collapse,
            on_progress=self._on_anim_progress,
            parent=self,
        )
        self.clip_container.set_reveal(0, 0.0)

        hide_text = t("点击隐藏其他设置")
        show_text = t("点击展开其他设置")

        def _toggle_adv(_=None):
            if self._driver is None:
                return
            want_expand = not self._expanded_state
            self._expanded_state = want_expand
            self.conf_dia.advBtn.setText(hide_text if want_expand else show_text)
            if want_expand:
                self._driver.expand()
            else:
                self._driver.collapse()

        self.conf_dia.advBtn.clicked.connect(_toggle_adv)
        self.sync_postprocess_controls()
        self.conf_dia.postprocessImageFormatBox.currentIndexChanged.connect(self._on_postprocess_format_changed)
        self.conf_dia.postprocessSkipCorruptCheck.checkedChanged.connect(self._on_postprocess_skip_corrupt_toggled)
        self.conf_dia.comicInfoCheck.checkedChanged.connect(self._on_comic_info_toggled)

    def sync_postprocess_controls(self):
        fmt_box = self.conf_dia.postprocessImageFormatBox
        fmt_val = str(cgs_cfg.postprocessImageFormat.value or "keep")
        idx = fmt_box.findData(fmt_val)
        with QtCore.QSignalBlocker(fmt_box):
            fmt_box.setCurrentIndex(idx if idx >= 0 else 0)
        with QtCore.QSignalBlocker(self.conf_dia.postprocessSkipCorruptCheck):
            self.conf_dia.postprocessSkipCorruptCheck.setChecked(bool(cgs_cfg.postprocessSkipCorrupt.value))
        with QtCore.QSignalBlocker(self.conf_dia.comicInfoCheck):
            self.conf_dia.comicInfoCheck.setChecked(bool(cgs_cfg.comicInfoEnabled.value))

    def _on_postprocess_format_changed(self, _idx: int = 0):
        if getattr(self.conf_dia, "_hydrating", False):
            return
        val = str(self.conf_dia.postprocessImageFormatBox.currentData() or "keep")
        if str(cgs_cfg.postprocessImageFormat.value or "keep") == val:
            return
        qconfig.set(cgs_cfg.postprocessImageFormat, val)
        cgs_cfg.save()

    def _on_postprocess_skip_corrupt_toggled(self, checked: bool):
        if getattr(self.conf_dia, "_hydrating", False):
            return
        flag = bool(checked)
        if bool(cgs_cfg.postprocessSkipCorrupt.value) == flag:
            return
        qconfig.set(cgs_cfg.postprocessSkipCorrupt, flag)
        cgs_cfg.save()

    def _on_comic_info_toggled(self, checked: bool):
        if getattr(self.conf_dia, "_hydrating", False):
            return
        flag = bool(checked)
        if bool(cgs_cfg.comicInfoEnabled.value) == flag:
            return
        qconfig.set(cgs_cfg.comicInfoEnabled, flag)
        cgs_cfg.save()

    def _open_remap_rules_dialog(self):
        from GUI.tools.addons.remap_dialog import RemapRulesDialog

        dlg = RemapRulesDialog(self.conf_dia)
        dlg.exec()

    def _sync_switch_grid_columns(self) -> None:
        r2 = (
            self.conf_dia.skipDev,
            self.conf_dia.kbShowDhb,
            self.conf_dia.postprocessSkipCorruptCheck,
        )
        r3 = (
            self.conf_dia.comicInfoCheck,
            self.conf_dia.compactHeaderBtn,
            self.conf_dia.groupBySiteBtn,
        )
        col_widths = [
            max(w2.sizeHint().width(), w3.sizeHint().width())
            for w2, w3 in zip(r2, r3)
        ]
        uniform_w = max(col_widths)
        if uniform_w * 3 + 16 <= 752:
            col_widths = [uniform_w, uniform_w, uniform_w]
        for w2, w3, target_w in zip(r2, r3, col_widths):
            if w2.minimumWidth() != target_w:
                w2.setMinimumWidth(target_w)
            if w3.minimumWidth() != target_w:
                w3.setMinimumWidth(target_w)

    def _content_width_hint(self) -> int:
        if self.width() > 0:
            return self.width()
        lay = getattr(self.conf_dia, "verticalLayout_5", None)
        if lay is not None:
            m = lay.contentsMargins()
            return max(1, int(self.conf_dia.width()) - m.left() - m.right())
        return max(1, int(self.conf_dia.width()) - 22)

    def prime_layout(self) -> int:
        self._sync_switch_grid_columns()
        return self.clip_container.measure_target_height(width_hint=self._content_width_hint())

    def showEvent(self, event):
        self._sync_switch_grid_columns()
        super().showEvent(event)

    def _apply_clip_reveal(self, _widget, height: int, progress: float = 0.0) -> None:
        h = max(0, int(height))
        self.clip_container.set_reveal(h, progress)
        if self.minimumHeight() != h or self.maximumHeight() != h:
            self.setFixedHeight(h)

    def _lock_completer_row(self, height: int) -> None:
        h = max(96, int(height))
        for w in (self.conf_dia.completerEdit, getattr(self.conf_dia, "completerLeftHost", None)):
            if w is not None and (w.minimumHeight() != h or w.maximumHeight() != h):
                w.setFixedHeight(h)

    def _unlock_completer_row(self) -> None:
        self.conf_dia.completerEdit.setMinimumHeight(96)
        self.conf_dia.completerEdit.setMaximumHeight(16777215)
        left_host = getattr(self.conf_dia, "completerLeftHost", None)
        if left_host is not None:
            left_host.setMinimumHeight(0)
            left_host.setMaximumHeight(16777215)

    def _measure_clip_target_height(self, _widget=None) -> int:
        return self.clip_container.measure_target_height(width_hint=self._content_width_hint())

    def _before_expand(self):
        self._sync_switch_grid_columns()
        if not self._session_active:
            self._session_active = True
            self._base_window_h = int(self.conf_dia.height())
            self._base_completer_h = max(96, int(self.conf_dia.completerEdit.height()))
            self._lock_completer_row(self._base_completer_h)
            self._apply_clip_reveal(self.clip_container, 0, 0.0)
            self.setVisible(True)
            if hasattr(self.conf_dia, "_sync_dialog_width"):
                self.conf_dia._sync_dialog_width()
        elif not self.isVisible():
            self.setVisible(True)
        w_hint = self._content_width_hint()
        self.clip_container.measure_target_height(width_hint=w_hint)
        self.clip_container.begin_transition_snapshot(width_hint=w_hint)

    def _before_collapse(self):
        if self.isVisible():
            self.clip_container.begin_transition_snapshot(width_hint=self._content_width_hint())

    def _on_anim_progress(self, _progress: float) -> None:
        if self._base_window_h is None or self._base_completer_h is None:
            return
        clip_h = self.clip_container.clip_height
        max_h = int(self.conf_dia.maximumHeight())
        overflow = max(0, self._base_window_h + clip_h - max_h)
        target_comp_h = max(96, self._base_completer_h - overflow)
        self._lock_completer_row(target_comp_h)

    def _after_expand(self):
        self.clip_container.end_transition_snapshot(show_body=True)
        if hasattr(self.conf_dia, "_sync_dialog_width"):
            self.conf_dia._sync_dialog_width()

    def _after_collapse(self):
        self.clip_container.end_transition_snapshot(show_body=True)
        self._apply_clip_reveal(self.clip_container, 0, 0.0)
        self.setVisible(False)
        self._unlock_completer_row()
        self._session_active = False
        self._base_window_h = None
        self._base_completer_h = None
        if hasattr(self.conf_dia, "_sync_dialog_width"):
            self.conf_dia._sync_dialog_width()

    def set_expanded_immediate(self, expanded: bool) -> None:
        """Deterministically snap ExpandSettings to expanded or collapsed state without timer frames."""
        want = bool(expanded)
        if self._driver is not None:
            self._driver.stop()
        self.clip_container.end_transition_snapshot(show_body=True)
        self._expanded_state = want
        self.conf_dia.advBtn.setText(
            t("点击隐藏其他设置") if want else t("点击展开其他设置")
        )
        if want:
            self._sync_switch_grid_columns()
            if not self._session_active:
                self._session_active = True
                self._base_window_h = int(self.conf_dia.height())
                self._base_completer_h = max(96, int(self.conf_dia.completerEdit.height()))
                self._lock_completer_row(self._base_completer_h)
                self._apply_clip_reveal(self.clip_container, 0, 0.0)
                self.setVisible(True)
                if hasattr(self.conf_dia, "_sync_dialog_width"):
                    self.conf_dia._sync_dialog_width()
            elif not self.isVisible():
                self.setVisible(True)
            target_h = self.clip_container.measure_target_height(width_hint=self._content_width_hint())
            self._apply_clip_reveal(self.clip_container, target_h, 1.0)
            self._on_anim_progress(1.0)
            win_h = self._window_target_height(target_h)
            if self._driver is not None:
                base_h = int(self._base_window_h if self._base_window_h is not None else self.conf_dia.height())
                self._driver._target_heights = [target_h]
                self._driver._base_win_h = base_h
                self._driver._window_restore_height = base_h
                self._driver._expanded_win_h = max(base_h, win_h)
                self._driver._animate_window = self._driver._expanded_win_h > base_h
                self._driver._progress = 1.0
                self._driver._session_active = True
            if self.conf_dia.height() != win_h:
                self.conf_dia.resize(self.conf_dia.width(), win_h)
            self._after_expand()
        else:
            base_h = self._base_window_h
            self._after_collapse()
            if base_h is not None and self.conf_dia.height() != base_h:
                self.conf_dia.resize(self.conf_dia.width(), base_h)

    @staticmethod
    def _section_target_height(section_widget):
        return max(0, int(section_widget.sizeHint().height()))

    def _window_target_height(self, total_expand_delta):
        base_h = self._base_window_h if self._base_window_h is not None else int(self.conf_dia.height())
        return min(self.conf_dia.maximumHeight(), base_h + int(total_expand_delta))


class SupportView(FlyoutViewBase):
    closed = Signal()  # 添加closed信号

    _PROMOTE_URL = "https://rv.101114105.xyz/contribute/feed/"

    def __init__(self, conf_dia=None):
        super(SupportView, self).__init__(conf_dia)
        self.conf_dia = conf_dia
        self._view_width = int(conf_dia.width() * 0.8)
        self.layout = VBoxLayout(self)
        self.titleLayout = QtWidgets.QHBoxLayout()
        self.qqGroupBtn = HyperlinkButton(CgsIcon.QQ, "https://qm.qq.com/q/T2SONVQmiW", "QQ")
        self.discordBtn = PrimaryToolButton(CgsIcon.DISCORD, self)
        self.discordBtn.clicked.connect(lambda: QDesktopServices.openUrl(QUrl("https://discord.gg/BRx5xPpEYe")))
        discordTokenEdit = AcceptEdit(self)
        self.discordTokenEdit = discordTokenEdit
        discordTokenEdit.setMinimumWidth(320)
        discordTokenEdit.setPlaceholderText(t("前往 discord 向 bot 获取.."))
        discordTokenEdit.setText(str(getattr(conf, "discord_share_user_token", "") or ""))
        discordTokenEdit.setClearButtonEnabled(True)
        self._discord_save_timer = QtCore.QTimer(self)
        self._discord_save_timer.setSingleShot(True)
        self._discord_save_timer.setInterval(500)
        self._discord_save_timer.timeout.connect(self._persist_discord_token)
        discordTokenEdit.textChanged.connect(lambda *_args: self._discord_save_timer.start())
        discordTokenEdit.editingFinished.connect(self._flush_discord_token)
        discordTokenEdit.clearSignal.connect(self._flush_discord_token)
        def _save_and_close(*_args):
            self._flush_discord_token()
            self.close()
        discordTokenEdit.returnPressed.connect(_save_and_close)
        discordTokenEdit.custSignal.connect(_save_and_close)
        spacerItem = QtWidgets.QSpacerItem(10, 10, QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Minimum)
        self.closeBtn = TransparentToolButton(FluentIcon.CLOSE, self)
        self.closeBtn.clicked.connect(self.closed)
        self.titleLayout.addWidget(self.qqGroupBtn) 
        self.titleLayout.addWidget(self.discordBtn)
        self.titleLayout.addWidget(discordTokenEdit)
        self.titleLayout.addItem(spacerItem)
        self.titleLayout.addWidget(self.closeBtn)

        self.contentLabel = BodyLabel(t("通过 AI 服务商返利链接助力开发"))

        self.promoteLayout = QtWidgets.QHBoxLayout()
        self.feedBtn = PrimaryPushButton(FluentIcon.LINK, t("🍼 投喂页"), self)
        self.feedBtn.clicked.connect(self._open_feed_page)
        self.promoteLayout.addWidget(self.feedBtn)
        self.promoteLayout.addItem(QtWidgets.QSpacerItem(10, 10, QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Minimum))

        self.layout.addLayout(self.titleLayout)
        self.hLine = QtWidgets.QFrame(self)
        self.hLine.setFrameShape(QtWidgets.QFrame.HLine)
        self.hLine.setFrameShadow(QtWidgets.QFrame.Sunken)
        self.layout.addWidget(self.hLine)
        self.layout.addWidget(self.contentLabel)
        self.layout.addLayout(self.promoteLayout)
        self.setFixedWidth(self._view_width)
        self.setSizePolicy(QtWidgets.QSizePolicy.Fixed, QtWidgets.QSizePolicy.Preferred)

    def _persist_discord_token(self):
        val = str(self.discordTokenEdit.text() or "").strip()
        if val != str(getattr(conf, "discord_share_user_token", "") or "").strip():
            conf.update(discord_share_user_token=val)

    def _flush_discord_token(self):
        if self._discord_save_timer.isActive():
            self._discord_save_timer.stop()
        self._persist_discord_token()

    def hideEvent(self, event):
        self._flush_discord_token()
        super().hideEvent(event)

    def _open_feed_page(self):
        self.closed.emit()
        gui = getattr(self.conf_dia, "gui", None)
        if gui is not None and hasattr(gui, "open_url_by_browser"):
            gui.open_url_by_browser(self._PROMOTE_URL)
        else:
            QDesktopServices.openUrl(QUrl(self._PROMOTE_URL))


class IndeterminateBarFView(FlyoutViewBase):
    def __init__(self, parent=None):
        super(IndeterminateBarFView, self).__init__(parent)
        self.barLayout = QtWidgets.QHBoxLayout()
        self.barLayout.setContentsMargins(8, 0, 8, 0)
        indeterminateBar = IndeterminateProgressBar(self, start=True)
        self.barLayout.addWidget(indeterminateBar)
        self.setLayout(self.barLayout)
        self.setFixedSize(int(parent.width()*0.93), 10)
