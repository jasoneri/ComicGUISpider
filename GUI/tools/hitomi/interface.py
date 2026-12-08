# -*- coding: utf-8 -*-
"""hitomiTool 页面：筛选条件 + tag 表 + 动作栏。

控件映射：
- category / sub_ / orderby / orderbyKeyDate / orderbyKeyPopular（2~5 单选）→ SegmentedWidget
- letter(27) / language(44) 单选 → chip 单行 + SingleDirectionScrollArea 横滚
- entry（大数据量）→ TableView 常驻表，列 [tag, num]，行点击即选中
- 输出区：_ElidedLabel 路径（中间省略 + tooltip）+ muted 计数，置于 HitomiActionBar

sqlite 连接随页面 closeEvent 关闭，由宿主调 ``dispose()``。
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path

from PySide6.QtCore import QSize, Qt, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QStandardItem, QStandardItemModel
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QButtonGroup,
    QDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    Action,
    BodyLabel,
    CaptionLabel,
    CheckBox,
    DropDownToolButton,
    FluentIcon as FIF,
    InfoBarPosition,
    PillPushButton,
    PrimaryPushButton,
    PrimaryToolButton,
    PushButton,
    RoundMenu,
    SegmentedWidget,
    SingleDirectionScrollArea,
    StrongBodyLabel,
    SubtitleLabel,
    TableView,
    ToolButton,
    ToolTipFilter,
    ToolTipPosition,
    TransparentToolButton,
    TransparentTogglePushButton,
    TransparentToggleToolButton,
)

from GUI.core import notify
from GUI.core.theme import theme_mgr
from GUI.core.timer import safe_single_shot
from utils import conf
import utils.config as _cfg_mod
from utils.config.qc import cgs_cfg
from utils.i18n import t
from utils.website.preprocess import site_db_path
from variables import DEFAULT_COMPLETER, Spider

TAG_MARK_COLORS: tuple[tuple[str, str], ...] = (
    ("无色", ""),
    ("红", "#ef4444"),
    ("橙", "#f59e0b"),
    ("绿", "#22c55e"),
    ("蓝", "#3b82f6"),
    ("紫", "#a855f7"),
)


def _tag_mark_color_options() -> tuple[tuple[str, str], ...]:
    return (
        (t("无色"), ""),
        (t("红"), "#ef4444"),
        (t("橙"), "#f59e0b"),
        (t("绿"), "#22c55e"),
        (t("蓝"), "#3b82f6"),
        (t("紫"), "#a855f7"),
    )


def _hitomi_mark_colors(is_dark: bool | None = None) -> tuple[str, str, str]:
    """Return theme-calibrated WCAG-AA (follow, block, neutral) hex colors."""
    dark = theme_mgr.is_dark if is_dark is None else bool(is_dark)
    if dark:
        return ("#4ade80", "#f87171", "#94a3b8")
    return ("#15803d", "#dc2626", "#64748b")


class TagMarkStore:
    """Persist Hitomi tag follow/block (mutually exclusive) + color marks in {conf_dir}/tag_marks.json."""

    def __init__(self, path: Path | str | None = None) -> None:
        self._explicit_path = Path(path) if path is not None else None

    @property
    def path(self) -> Path:
        return self._explicit_path if self._explicit_path is not None else Path(_cfg_mod.conf_dir).joinpath("tag_marks.json")

    @staticmethod
    def scoped_key(tag: str, category: str | None = None) -> str:
        raw_tag = str(tag or "").strip()
        cat = str(category or "").strip().lower()
        return f"{cat}::{raw_tag}" if cat else raw_tag

    @staticmethod
    def format_search_token(scoped_or_raw: str) -> str:
        text = str(scoped_or_raw or "").strip()
        if "::" in text:
            cat, _, raw_tag = text.partition("::")
        else:
            cat, raw_tag = "", text
        token = raw_tag.strip().replace(" ", "_")
        if not token:
            return ""
        cat_norm = cat.strip().lower()
        if cat_norm in ("artist", "series", "character", "type") and ":" not in token:
            return f"{cat_norm}:{token}"
        return token

    def list_by_status(self, target_status: str) -> list[str]:
        norm = str(target_status or "").strip().lower()
        tokens: list[str] = []
        seen: set[str] = set()
        for key, info in self.load_all().items():
            if info.get("status") != norm:
                continue
            token = self.format_search_token(key)
            if token and token not in seen:
                seen.add(token)
                tokens.append(token)
        return tokens

    def load_all(self) -> dict[str, dict[str, str]]:
        target = self.path
        if not target.exists():
            return {}
        try:
            raw = json.loads(target.read_text(encoding="utf-8") or "{}")
        except (OSError, json.JSONDecodeError) as exc:
            logging.getLogger(__name__).warning("Failed reading tag marks %s: %s", target, exc)
            if isinstance(exc, json.JSONDecodeError) and target.exists():
                shutil.copy2(target, target.with_suffix(".json.corrupt.bak"))
            return {}
        if not isinstance(raw, dict):
            return {}
        normalized: dict[str, dict[str, str]] = {}
        for tag, info in raw.items():
            if not isinstance(info, dict):
                continue
            status = str(info.get("status") or "none").strip().lower()
            if status not in ("follow", "block", "none"):
                status = "none"
            color = str(info.get("color") or "").strip()
            if status != "none" or color:
                normalized[str(tag)] = {"status": status, "color": color}
        return normalized

    def save_all(self, data: dict[str, dict[str, str]]) -> None:
        target = self.path
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(f"{target.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, target)

    def get(self, tag: str, *, category: str | None = None) -> dict[str, str]:
        all_marks = self.load_all()
        if category:
            scoped = self.scoped_key(tag, category)
            if scoped in all_marks:
                return dict(all_marks[scoped])
        return dict(all_marks.get(str(tag), {"status": "none", "color": ""}))

    def set_mark(
        self,
        tag: str,
        *,
        status: str = "none",
        color: str = "",
        category: str | None = None,
    ) -> dict[str, str]:
        raw_tag = str(tag or "").strip()
        if not raw_tag:
            raise ValueError("tag is required")
        key = self.scoped_key(raw_tag, category)
        norm_status = str(status or "none").strip().lower()
        if norm_status not in ("follow", "block", "none"):
            raise ValueError(f"invalid tag mark status: {status!r}")
        norm_color = str(color or "").strip()
        data = self.load_all()
        if norm_status == "none" and not norm_color:
            data.pop(key, None)
            if category:
                data.pop(raw_tag, None)
        else:
            data[key] = {"status": norm_status, "color": norm_color}
        self.save_all(data)
        return {"status": norm_status, "color": norm_color}


class TagMarkEditorDialog(QDialog):
    """Single-popup editor for tag follow/block (strictly mutually exclusive) + color mark."""

    def __init__(self, tag: str, current: dict[str, str], parent=None):
        super().__init__(parent)
        self.tag = str(tag)
        self.setObjectName("HitomiTagMarkDialog")
        self.setWindowTitle(t("编辑标签 · %s", self.tag))
        self.setModal(True)
        self.setMinimumWidth(320)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(10)
        layout.addWidget(StrongBodyLabel(self.tag, self))

        status_row = QHBoxLayout()
        status_row.setSpacing(8)
        self.follow_btn = TransparentTogglePushButton(t("关注"), self)
        self.follow_btn.setObjectName("HitomiTagFollowBtn")
        self.block_btn = TransparentTogglePushButton(t("屏蔽"), self)
        self.block_btn.setObjectName("HitomiTagBlockBtn")
        self.follow_btn.toggled.connect(self._on_follow_toggled)
        self.block_btn.toggled.connect(self._on_block_toggled)
        status_row.addWidget(self.follow_btn)
        status_row.addWidget(self.block_btn)
        status_row.addStretch(1)
        layout.addLayout(status_row)

        color_row = QHBoxLayout()
        color_row.setSpacing(6)
        self.color_group = QButtonGroup(self)
        self.color_group.setExclusive(True)
        self.color_buttons: dict[str, TransparentTogglePushButton] = {}
        for label, hex_val in _tag_mark_color_options():
            btn = TransparentTogglePushButton(label, self)
            btn.setCheckable(True)
            self.color_group.addButton(btn)
            self.color_buttons[hex_val] = btn
            color_row.addWidget(btn)
        layout.addLayout(color_row)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        self.clear_btn = PushButton(t("清除"), self)
        self.clear_btn.clicked.connect(self._clear_all)
        self.save_btn = PrimaryPushButton(t("保存"), self)
        self.save_btn.clicked.connect(self.accept)
        btn_row.addWidget(self.clear_btn)
        btn_row.addStretch(1)
        btn_row.addWidget(self.save_btn)
        layout.addLayout(btn_row)

        cur_status = str(current.get("status") or "none")
        self.follow_btn.setChecked(cur_status == "follow")
        self.block_btn.setChecked(cur_status == "block")
        cur_color = str(current.get("color") or "")
        (self.color_buttons.get(cur_color) or self.color_buttons[""]).setChecked(True)

    def _on_follow_toggled(self, checked: bool) -> None:
        if checked and self.block_btn.isChecked():
            self.block_btn.setChecked(False)

    def _on_block_toggled(self, checked: bool) -> None:
        if checked and self.follow_btn.isChecked():
            self.follow_btn.setChecked(False)

    def _clear_all(self) -> None:
        self.follow_btn.setChecked(False)
        self.block_btn.setChecked(False)
        self.color_buttons[""].setChecked(True)

    @property
    def selected_status(self) -> str:
        if self.follow_btn.isChecked():
            return "follow"
        if self.block_btn.isChecked():
            return "block"
        return "none"

    @property
    def selected_color(self) -> str:
        for hex_val, btn in self.color_buttons.items():
            if btn.isChecked():
                return hex_val
        return ""

# 与 workspace 挂页门同源（utils.website.preprocess.site_db_path 为路径单一事实源）。
HITOMI_DB_PATH = site_db_path("hitomi")

_LETTERS = ('123', *[chr(i) for i in range(97, 123)])
_LANGUAGES = (
    'all', 'indonesian', 'javanese', 'catalan', 'cebuano', 'czech', 'danish', 'german', 'estonian', 'english',
    'spanish', 'esperanto', 'french', 'hindi', 'icelandic', 'italian', 'latin', 'hungarian', 'dutch', 'norwegian',
    'polish', 'portuguese', 'romanian', 'albanian', 'slovak', 'serbian', 'finnish', 'swedish', 'tagalog', 'vietnamese',
    'turkish', 'greek', 'bulgarian', 'mongolian', 'russian', 'ukrainian', 'hebrew', 'arabic', 'persian', 'thai',
    'burmese', 'korean', 'chinese', 'japanese',
)


class _SegmentGroup(QWidget):
    """2~5 项互斥单选：SegmentedWidget 封装，``current`` 即当前选项文本。"""

    changed = Signal(str)

    def __init__(self, options, parent=None):
        super().__init__(parent)
        self._options = list(options)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.seg = SegmentedWidget(self)
        for opt in options:
            self.seg.addItem(routeKey=opt, text=opt, onClick=lambda _c=False, _t=opt: self.changed.emit(_t))
        # SegmentedWidget 无自动首项（currentRouteKey 默认 ''），显式置首项为当前。
        self.seg.setCurrentItem(options[0])
        lay.addWidget(self.seg)

    @property
    def current(self) -> str:
        return self.seg.currentRouteKey()

    def set_current(self, value: str) -> None:
        """程序态置当前项并广播 ``changed``（不依赖鼠标点击）。"""
        if value in self._options:
            self.seg.setCurrentItem(value)
            self.changed.emit(value)


class _ChipGroup(QWidget):
    """单行 chip 条：按钮自然宽（不夹字形）、QButtonGroup 互斥，横滚交宿主滚动区。"""

    changed = Signal(str)

    def __init__(self, options, parent=None, chip_height=28, button_cls=PillPushButton):
        super().__init__(parent)
        self._buttons: dict = {}
        self.group = QButtonGroup(self)
        self.group.setExclusive(True)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)
        for opt in options:
            btn = button_cls(opt, self)
            btn.setCheckable(True)
            btn.setFixedHeight(chip_height)
            btn.clicked.connect(lambda _c=False, _t=opt: self.changed.emit(_t))
            self.group.addButton(btn)
            lay.addWidget(btn)
            self._buttons[opt] = btn
        if options:
            self._buttons[options[0]].setChecked(True)
        self.adjustSize()

    @property
    def current(self) -> str:
        for text, btn in self._buttons.items():
            if btn.isChecked():
                return text
        return ""

    def set_current(self, value: str) -> None:
        """程序态勾选指定 chip 并广播 ``changed``（互斥组自动取消其它项）。"""
        btn = self._buttons.get(value)
        if btn is not None:
            btn.setChecked(True)
            self.changed.emit(value)


class _ElidedLabel(SubtitleLabel):
    """中间省略的单行标签：全文进 tooltip，宽度变化时重省略，最小宽 0 不撑页。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._full = ""
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)

    def setFullText(self, text: str) -> None:
        self._full = text or ""
        self.setToolTip(self._full)
        self._apply_elide()

    def _apply_elide(self) -> None:
        self.setText(self.fontMetrics().elidedText(
            self._full, Qt.TextElideMode.ElideMiddle, max(30, self.width())))

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._apply_elide()

    def minimumSizeHint(self) -> QSize:
        hint = super().minimumSizeHint()
        return QSize(0, hint.height())


class HitomiInterface(QWidget):
    """hitomiTool pivot 页（objectName ``htInterface``）。"""

    def __init__(
        self,
        gui,
        parent=None,
        *,
        host_window=None,
        db_path=None,
        load_saved_state: bool = True,
        tag_marks: TagMarkStore | None = None,
    ):
        super().__init__(parent)
        self.gui = gui
        # 必须先于 init_ui：init_ui → set_globe_menu / update_entries 链路在构造阶段就会读 _selected_tag。
        self._selected_tag = ""
        self.tag_marks = tag_marks or TagMarkStore()
        self.removed_flag = False
        self.category_type_flag = False
        self.order_flag = False
        self.tmp_map = {}
        self.output_mgr = self.OutputMgr(self)
        self.conn = sqlite3.connect(db_path if db_path is not None else HITOMI_DB_PATH)
        self.setObjectName("htInterface")
        # 动作后关窗宿主：send 完关闭工作区壳。
        self.host_window = host_window or parent
        self.init_ui()
        self.set_dataset()
        self.update_entries()
        if load_saved_state:
            self._apply_saved_state()
        _theme_cb = self._refresh_tag_mark_theme
        theme_mgr.subscribe(_theme_cb)
        self.destroyed.connect(lambda _obj=None, cb=_theme_cb: theme_mgr.unsubscribe(cb))

    # ------------------------------------------------------------------ ui

    def init_ui(self):
        main = QVBoxLayout(self)
        main.setContentsMargins(0, 0, 0, 0)
        main.setSpacing(8)
        self.main_layout = main

        # ---- 筛选卡 ----
        self.filter_card = QFrame(self)
        self.filter_card.setObjectName("HitomiFilterCard")
        # 竖向 Fixed：remove 模式隐藏表格后，页级富余空间不得灌进筛选卡。
        self.filter_card.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        card = QVBoxLayout(self.filter_card)
        card.setContentsMargins(12, 10, 12, 10)
        card.setSpacing(8)

        # category：5 单选
        self.category = _SegmentGroup(('tag', 'artist', 'series', 'character', 'type'), self.filter_card)
        self.category.changed.connect(self.category_changed)
        card.addWidget(self.category)

        # letter 行：27 chip 单行横滚（category=type 时整行隐藏让位 sub_）
        self.letter_row = QWidget(self.filter_card)
        letter_lay = QVBoxLayout(self.letter_row)
        letter_lay.setContentsMargins(0, 0, 0, 0)
        self.letter = _ChipGroup(_LETTERS, chip_height=28, button_cls=TransparentTogglePushButton)
        self.letter_scroll = SingleDirectionScrollArea(self.letter_row, orient=Qt.Orientation.Horizontal)
        self.letter_scroll.setObjectName("HitomiLetterScroll")
        self.letter_scroll.setWidgetResizable(False)
        self.letter_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.letter_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.letter_scroll.setFixedHeight(44)
        self.letter_scroll.setWidget(self.letter)
        self.letter_scroll.enableTransparentBackground()
        self.letter.changed.connect(self.update_entries)
        letter_lay.addWidget(self.letter_scroll)
        card.addWidget(self.letter_row)

        # sub_ 行：5 单选，仅 category=type 可见
        self.sub_ = _SegmentGroup(('imageset', 'manga', 'doujinshi', 'artistcg', 'gamecg'), self.filter_card)
        self.sub_.changed.connect(self.update_output)
        self.sub_.setVisible(False)
        card.addWidget(self.sub_)

        # order toggle 行：两图标 toggle 右对齐
        self.removeBtn = TransparentToggleToolButton(FIF.REMOVE_FROM, self.filter_card)
        self.removeBtn.setToolTip(t("不使用tags，将强制使用排序"))
        self.removeBtn.clicked.connect(self.toggle_remove)
        self.orderbyBtn = TransparentToggleToolButton(FIF.SCROLL, self.filter_card)
        self.orderbyBtn.setToolTip(t("[date:added] 无tag时等于index，有tag时相当于默认排序"))
        self.orderbyBtn.clicked.connect(self.toggle_orderby)
        order_row = QHBoxLayout()
        order_row.setContentsMargins(0, 0, 0, 0)
        order_row.setSpacing(6)
        self.syncFollowPresetBtn = PushButton(FIF.PIN, t("关注词写入预设"), self.filter_card)
        self.syncFollowPresetBtn.setObjectName("HitomiSyncFollowPresetBtn")
        self.syncFollowPresetBtn.clicked.connect(self.sync_followed_tags_to_presets)
        self.applyBlockedCheck = CheckBox(t("应用屏蔽词 (-tag)"), self.filter_card)
        self.applyBlockedCheck.setObjectName("HitomiApplyBlockedCheck")
        self.applyBlockedCheck.setChecked(True)
        self.applyBlockedCheck.stateChanged.connect(lambda _s: self.update_output())
        self.tag_sync_status = CaptionLabel("", self.filter_card)
        self.tag_sync_status.setObjectName("HitomiTagSyncStatus")
        order_row.addWidget(self.syncFollowPresetBtn)
        order_row.addWidget(self.applyBlockedCheck)
        order_row.addWidget(self.tag_sync_status)
        order_row.addStretch(1)
        self.resetFilterBtn = PushButton(FIF.BROOM, t("重置筛选"), self.filter_card)
        self.resetFilterBtn.setObjectName("HitomiResetFilterBtn")
        self.resetFilterBtn.clicked.connect(self.reset_filters)
        order_row.addWidget(self.resetFilterBtn)
        order_row.addWidget(self.removeBtn)
        order_row.addWidget(self.orderbyBtn)
        card.addLayout(order_row)

        self.order_detail_row = QWidget(self.filter_card)
        self.order_detail_row.setObjectName("HitomiOrderDetailRow")
        order_detail_lay = QHBoxLayout(self.order_detail_row)
        order_detail_lay.setContentsMargins(0, 0, 0, 0)
        order_detail_lay.setSpacing(6)
        self.orderby = _SegmentGroup(('date', 'popular'), self.order_detail_row)
        self.orderby.changed.connect(self.orderby_change)
        self.orderbyKeyDate = _SegmentGroup(('published', 'added/index'), self.order_detail_row)
        self.orderbyKeyDate.changed.connect(self.update_output)
        self.orderbyKeyPopular = _SegmentGroup(('today', 'week', 'month', 'year'), self.order_detail_row)
        self.orderbyKeyPopular.changed.connect(self.update_output)
        for w in (self.orderby, self.orderbyKeyDate, self.orderbyKeyPopular):
            w.setVisible(False)
            order_detail_lay.addWidget(w)
        order_detail_lay.addStretch(1)
        self.order_detail_row.setVisible(False)
        card.addWidget(self.order_detail_row)

        # 分隔线
        self.divider = QFrame(self.filter_card)
        self.divider.setObjectName("HitomiDivider")
        self.divider.setFixedHeight(1)
        card.addWidget(self.divider)

        # language 行：44 chip 单行横滚
        self.language_row = QWidget(self.filter_card)
        lang_lay = QHBoxLayout(self.language_row)
        lang_lay.setContentsMargins(0, 0, 0, 0)
        self.language_icon = TransparentToolButton(FIF.LANGUAGE, self.language_row)
        self.language_icon.setDisabled(True)
        lang_lay.addWidget(self.language_icon, 0, Qt.AlignmentFlag.AlignVCenter)
        self.language = _ChipGroup(_LANGUAGES, chip_height=28)
        self.language_scroll = SingleDirectionScrollArea(self.language_row, orient=Qt.Orientation.Horizontal)
        self.language_scroll.setObjectName("HitomiLangScroll")
        self.language_scroll.setWidgetResizable(False)
        self.language_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.language_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.language_scroll.setFixedHeight(44)
        self.language_scroll.setWidget(self.language)
        self.language_scroll.enableTransparentBackground()
        self.language.changed.connect(self.update_output)
        lang_lay.addWidget(self.language_scroll, 1)
        card.addWidget(self.language_row)

        main.addWidget(self.filter_card)

        # ---- entry：常驻表 [tag, num]，行点击即选中 ----
        self.entry_table = TableView(self)
        self.entry_table.setBorderRadius(10)
        self.entry_table.setWordWrap(False)
        self.entry_table.verticalHeader().hide()
        self.entry_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.entry_table.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.entry_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.entry_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.entry_table.setSortingEnabled(True)
        self.entry_table.clicked.connect(self._on_entry_clicked)
        self.entry_table.doubleClicked.connect(self._on_entry_double_clicked)
        main.addWidget(self.entry_table, 1)
        # remove 模式（表格隐藏）时由 filler 接管富余空间，动作栏保持贴底。
        self.tail_filler = QWidget(self)
        main.addWidget(self.tail_filler, 0)

        # ---- 动作栏 ----
        self.action_bar = QFrame(self)
        self.action_bar.setObjectName("HitomiActionBar")
        bar = QHBoxLayout(self.action_bar)
        bar.setContentsMargins(12, 8, 12, 8)
        bar.setSpacing(6)

        self.output = _ElidedLabel(self.action_bar)
        self.output.setObjectName("HitomiOutputPath")
        self.output.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        # Ignored 尺寸策略下 smartSizeHint=0，须配 stretch 1 才可见。
        bar.addWidget(self.output, 1)
        col_box = QVBoxLayout()
        col_box.setContentsMargins(0, 0, 0, 0)
        col_box.setSpacing(6)
        bar.addLayout(col_box)
        self.output_count = BodyLabel(' ', self.action_bar)
        self.output_count.setObjectName("HitomiOutputCount")
        row1 = QHBoxLayout()
        row1.setContentsMargins(0, 0, 0, 0)
        row1.addStretch(1)
        row1.addWidget(self.output_count)

        self.markTagBtn = PushButton(FIF.TAG, t("标记"), self.action_bar)
        self.markTagBtn.setObjectName("HitomiMarkTagBtn")
        self.markTagBtn.setAccessibleName(t("标记标签"))
        self.markTagBtn.clicked.connect(lambda _checked=False: self.open_tag_mark_editor())
        self.copyBtn = ToolButton(FIF.COPY)
        self.copyBtn.clicked.connect(self.copy_path)
        self.searchDownToolBtn = DropDownToolButton(FIF.SEARCH)
        self.searchDownToolBtn.setToolTip(t("在网站中搜索选中的tag"))
        self.globe_menu = RoundMenu(parent=self)
        self.set_globe_menu()
        self.svBtn = PrimaryToolButton(FIF.SAVE)
        self.svBtn.setToolTip(t("保存到预设"))
        self.svBtn.clicked.connect(self.save)
        self.sendBtn = PrimaryToolButton(FIF.SEND, self)
        self.sendBtn.setToolTip(t("发送到输入框"))
        self.sendBtn.clicked.connect(self.send)
        row2 = QHBoxLayout()
        row2.setContentsMargins(0, 0, 0, 0)
        row2.addStretch(1)
        for btn in (self.markTagBtn, self.copyBtn, self.searchDownToolBtn, self.svBtn, self.sendBtn):
            row2.addWidget(btn)
        col_box.addLayout(row1)
        col_box.addLayout(row2)

        main.addWidget(self.action_bar)

        for btn in (self.removeBtn, self.orderbyBtn, self.searchDownToolBtn, self.svBtn, self.sendBtn):
            btn.installEventFilter(ToolTipFilter(btn, showDelay=300, position=ToolTipPosition.TOP))

    def set_dataset(self):
        """初始化查询与模型缓存（key = ``all<category>-<letter>`` 表名）。"""
        self.query_cache: dict = {}
        self.model_cache: dict = {}

    # ------------------------------------------------------------- 数据/交互

    def update_entries(self):
        _category = self.category.current
        category = f"{_category}s" if _category != 'series' else _category
        table_name = f"all{category}-{self.letter.current}"
        if table_name in self.model_cache:
            self._set_entry_model(self.model_cache[table_name], self.query_cache[table_name])
            return
        if table_name in self.query_cache:
            self.tmp_map = self.query_cache[table_name]
        else:
            with closing(self.conn.cursor()) as cursor:
                cursor.execute(f"SELECT content, url_key, num FROM `{table_name}`")
                entries = cursor.fetchall()  # content, url_key, num
            # key = 网站展示文本（表格列），value[1] = href 路径真值（output 用）。
            self.tmp_map = {entry[0]: entry for entry in entries}
            self.query_cache[table_name] = self.tmp_map

        model = self._build_entry_model(self.tmp_map, self.tag_marks.load_all(), category=_category)
        self.model_cache[table_name] = model
        self._set_entry_model(model, self.tmp_map)

    @staticmethod
    def _apply_tag_mark_style(tag_item: QStandardItem, raw_tag: str, mark: dict[str, str] | None) -> None:
        info = mark or {}
        status = str(info.get("status") or "none")
        color = str(info.get("color") or "")
        follow_hex, block_hex, _neutral_hex = _hitomi_mark_colors()
        prefix = "★ " if status == "follow" else ("⊘ " if status == "block" else "")
        tag_item.setText(f"{prefix}{raw_tag}")
        tag_item.setData(raw_tag, Qt.ItemDataRole.UserRole)
        if color:
            tag_item.setData(QColor(color), Qt.ItemDataRole.DecorationRole)
            tag_item.setForeground(QColor(color))
        else:
            tag_item.setData(None, Qt.ItemDataRole.DecorationRole)
            if status == "follow":
                tag_item.setForeground(QColor(follow_hex))
            elif status == "block":
                tag_item.setForeground(QColor(block_hex))
            else:
                tag_item.setData(None, Qt.ItemDataRole.ForegroundRole)

    @staticmethod
    def _apply_mark_badge_item(badge_item: QStandardItem, mark: dict[str, str] | None) -> None:
        info = mark or {}
        status = str(info.get("status") or "none")
        color = str(info.get("color") or "")
        follow_hex, block_hex, neutral_hex = _hitomi_mark_colors()
        badge_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        if status == "follow":
            badge_item.setText(t("★ 关注"))
            badge_item.setForeground(QColor(color or follow_hex))
        elif status == "block":
            badge_item.setText(t("⊘ 屏蔽"))
            badge_item.setForeground(QColor(color or block_hex))
        elif color:
            badge_item.setText(t("● 标色"))
            badge_item.setForeground(QColor(color))
        else:
            badge_item.setText(t("标记"))
            badge_item.setForeground(QColor(neutral_hex))

    def _refresh_tag_mark_theme(self, _theme=None) -> None:
        """Re-apply theme-calibrated tag mark colors across active and cached models."""
        mark_map = self.tag_marks.load_all()
        active_cat = self.category.current if not self.category_type_flag else None
        models: list[tuple[str | None, QStandardItemModel]] = []
        active_model = self.entry_table.model()
        if isinstance(active_model, QStandardItemModel):
            models.append((active_cat, active_model))
        seen = {id(active_model)} if active_model is not None else set()
        for tbl_name, cached_model in getattr(self, "model_cache", {}).items():
            if isinstance(cached_model, QStandardItemModel) and id(cached_model) not in seen:
                seen.add(id(cached_model))
                cat_part = tbl_name.partition("-")[0].removeprefix("all")
                cat_name = cat_part if cat_part == "series" else cat_part.rstrip("s")
                models.append((cat_name or None, cached_model))
        for cat_name, model in models:
            for row in range(model.rowCount()):
                item = model.item(row, 0)
                if item is None:
                    continue
                raw_tag = item.data(Qt.ItemDataRole.UserRole) or item.text()
                scoped = TagMarkStore.scoped_key(raw_tag, cat_name) if cat_name else raw_tag
                mark = mark_map.get(scoped) or mark_map.get(raw_tag)
                self._apply_tag_mark_style(item, raw_tag, mark)
                if model.columnCount() > 2:
                    badge_item = model.item(row, 2)
                    if badge_item is not None:
                        self._apply_mark_badge_item(badge_item, mark)

    @classmethod
    def _build_entry_model(
        cls,
        tmp_map,
        marks: dict[str, dict[str, str]] | None = None,
        *,
        category: str | None = None,
    ):
        """构建 [tag, num, 标记] 常驻表模型。

        num 必须以整数存入 DisplayRole：点 num 列头才按数值排序（存字符串会排成
        99,974,9292,91,9）。整数型 DisplayRole 仍由委托渲染为数字文本。

        tmp_map value = (content, url_key, num)，num 位于索引 2。
        """
        mark_map = marks or {}
        model = QStandardItemModel()
        model.setHorizontalHeaderLabels(["tag", "num", t("标记")])
        for entry in tmp_map:
            tag_item = QStandardItem(entry)
            scoped = TagMarkStore.scoped_key(entry, category) if category else entry
            mark = mark_map.get(scoped) or mark_map.get(entry)
            cls._apply_tag_mark_style(tag_item, entry, mark)
            num_item = QStandardItem()
            num_item.setData(tmp_map[entry][2], Qt.ItemDataRole.DisplayRole)
            num_item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            badge_item = QStandardItem()
            cls._apply_mark_badge_item(badge_item, mark)
            model.appendRow((tag_item, num_item, badge_item))
        return model

    def _configure_columns(self):
        header = self.entry_table.horizontalHeader()
        header.setHighlightSections(False)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        # num 列按内容自适应：固定宽会截断四五位数计数。
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        if header.count() > 2:
            header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)

    def _set_entry_model(self, model, tmp_map):
        self.tmp_map = tmp_map
        self.entry_table.setModel(model)
        self._configure_columns()
        self._selected_tag = ""
        first = model.index(0, 0)
        if first.isValid():
            self._on_entry_clicked(first)

    def _on_entry_clicked(self, index):
        if not index.isValid():
            return
        tag_index = index.sibling(index.row(), 0)
        self._selected_tag = tag_index.data(Qt.ItemDataRole.UserRole) or tag_index.data(Qt.ItemDataRole.DisplayRole) or ""
        self.update_output()
        if index.column() == 2 and self._selected_tag:
            self.open_tag_mark_editor(self._selected_tag)

    def _on_entry_double_clicked(self, index):
        if not index.isValid():
            return
        self._on_entry_clicked(index)
        self.open_tag_mark_editor()

    def open_tag_mark_editor(self, tag: str | None = None) -> bool:
        target_tag = str(tag or self._selected_tag or "").strip()
        if not target_tag:
            return False
        current_cat = self.category.current if not self.category_type_flag else None
        current = self.tag_marks.get(target_tag, category=current_cat)
        dialog = TagMarkEditorDialog(target_tag, current, self)
        if not dialog.exec():
            return False
        self.apply_tag_mark(target_tag, status=dialog.selected_status, color=dialog.selected_color, category=current_cat)
        return True

    def apply_tag_mark(
        self,
        tag: str,
        *,
        status: str = "none",
        color: str = "",
        category: str | None = None,
    ) -> dict[str, str]:
        active_cat = category if category is not None else (self.category.current if not self.category_type_flag else None)
        saved = self.tag_marks.set_mark(tag, status=status, color=color, category=active_cat)
        cat_prefix = f"all{active_cat}s-" if active_cat and active_cat != "series" else (f"all{active_cat}-" if active_cat else "")
        target_models = []
        active_model = self.entry_table.model()
        if active_model is not None:
            target_models.append(active_model)
        for tbl_name, cached_model in self.model_cache.items():
            if cached_model is not None and cached_model not in target_models:
                if not cat_prefix or tbl_name.startswith(cat_prefix):
                    target_models.append(cached_model)
        for model in target_models:
            for row in range(model.rowCount()):
                item = model.item(row, 0)
                if item is None:
                    continue
                raw_tag = item.data(Qt.ItemDataRole.UserRole) or item.text()
                if raw_tag == tag:
                    self._apply_tag_mark_style(item, raw_tag, saved)
                    if model.columnCount() > 2:
                        badge_item = model.item(row, 2)
                        if badge_item is not None:
                            self._apply_mark_badge_item(badge_item, saved)
                    break
        self.update_output()
        return saved

    def followed_search_tokens(self) -> list[str]:
        return self.tag_marks.list_by_status("follow")

    def blocked_search_tokens(self) -> list[str]:
        return self.tag_marks.list_by_status("block")

    def sync_followed_tags_to_presets(self) -> list[str]:
        """Sync all 'follow' Hitomi tags into Hitomi completer presets and cgs_cfg state."""
        tokens = self.followed_search_tokens()
        if not tokens:
            self.tag_sync_status.setText(t("暂无已关注标签"))
            return []
        existing = list(conf.completer.get(Spider.HITOMI, DEFAULT_COMPLETER.get(Spider.HITOMI) or []))
        for token in reversed(tokens):
            if token in existing:
                existing.remove(token)
            existing.insert(0, token)
        conf.completer[Spider.HITOMI] = existing
        conf.update()
        self.gui.set_completer()
        ui_state = dict(cgs_cfg.hitomiUiState.value or {})
        ui_state["followed_presets"] = list(tokens)
        cgs_cfg.hitomiUiState.value = ui_state
        cgs_cfg.save()
        self.tag_sync_status.setText(t("已同步 %s 个关注预设", len(tokens)))
        return tokens

    def reset_filters(self) -> None:
        """Reset all Hitomi filter controls to defaults and refresh entry table."""
        if self.removeBtn.isChecked():
            self.removeBtn.setChecked(False)
            self.toggle_remove()
        if self.orderbyBtn.isChecked():
            self.orderbyBtn.setChecked(False)
            self.toggle_orderby()
        self.order_detail_row.setVisible(bool(self.order_flag))
        self.orderby.set_current("date")
        self.orderbyKeyDate.set_current("published")
        self.orderbyKeyPopular.set_current("today")
        self.sub_.set_current("imageset")
        self.language.set_current("all")
        self.category.set_current("tag")
        self.letter.set_current(_LETTERS[0])
        self.tag_sync_status.setText("")
        cgs_cfg.hitomiUiState.value = {}
        cgs_cfg.save()
        self.update_entries()
        self.update_output()

    def category_changed(self):
        self.category_type_flag = self.category.current == 'type'
        self._sync_filter_visibility()
        if self.category_type_flag:
            self.update_output()
        else:
            self.update_entries()

    def _sync_filter_visibility(self):
        """按 category 决定 letter/sub_/entry 可见性：type → sub_，否则 → letter + entry。"""
        is_type = self.category_type_flag
        self.sub_.setVisible(is_type)
        self.letter_row.setVisible(not is_type)
        self.entry_table.setVisible(not is_type)

    def toggle_remove(self):
        if self.removeBtn.isChecked():
            for w in (self.category, self.letter_row, self.sub_, self.entry_table, self.searchDownToolBtn):
                w.setVisible(False)
            self.main_layout.setStretch(self.main_layout.indexOf(self.tail_filler), 1)
            self.removed_flag = True
            if not self.orderbyBtn.isChecked():
                self.orderbyBtn.click()
            self.orderbyBtn.setDisabled(True)
        else:
            self.orderbyBtn.setDisabled(False)
            self.category.setVisible(True)
            self.searchDownToolBtn.setVisible(True)
            self._sync_filter_visibility()
            self.main_layout.setStretch(self.main_layout.indexOf(self.tail_filler), 0)
            self.removed_flag = False
        self.update_output()

    def toggle_orderby(self):
        if self.orderbyBtn.isChecked():
            self.order_detail_row.setVisible(True)
            self.orderby.setVisible(True)
            self._sync_orderby_key()
            self.order_flag = True
        else:
            self.order_detail_row.setVisible(False)
            for w in (self.orderby, self.orderbyKeyDate, self.orderbyKeyPopular):
                w.setVisible(False)
            self.order_flag = False
        self.update_output()

    def orderby_change(self):
        self._sync_orderby_key()
        self.update_output()

    def _sync_orderby_key(self):
        is_date = self.orderby.current == 'date'
        self.orderbyKeyDate.setVisible(is_date)
        self.orderbyKeyPopular.setVisible(not is_date)

    def send(self):
        self.gui.searchinput.setText(self.output_mgr.actual)
        notify.show(
            "success",
            title='', content=t("已发送到搜索框，程序最适配urlencode值无需担心"),
            orient=Qt.Horizontal, is_closable=True, position=InfoBarPosition.BOTTOM,
            duration=4000, parent=self.gui.showArea
        )
        self._save_state()
        safe_single_shot(100, self.host_window.close)

    def copy_path(self):
        # 复制 output 真值全文：self.output.text() 是 _ElidedLabel 按控件宽度省略后的
        # 显示文本，长 tag 会带省略号，复制出来不可用。
        QApplication.clipboard().setText(self.output_mgr.actual)
        notify.show(
            "success",
            title='', content=t("已复制，注意为 urldecode"),
            orient=Qt.Horizontal, is_closable=True, position=InfoBarPosition.BOTTOM_LEFT,
            duration=4000, parent=self
        )

    def save(self):
        """把当前输出路径写进 hitomi 站点的补全预设（置顶去重后落盘）。"""
        hitomi_completer = conf.completer.get(Spider.HITOMI, DEFAULT_COMPLETER.get(Spider.HITOMI))
        if self.output_mgr.actual in hitomi_completer:
            hitomi_completer.remove(self.output_mgr.actual)
        hitomi_completer.insert(0, self.output_mgr.actual)
        conf.completer[Spider.HITOMI] = hitomi_completer
        conf.update()
        notify.show(
            "success",
            title='', content=t("已保存 urlencode 后的值到预设之首"),
            orient=Qt.Horizontal, is_closable=True, position=InfoBarPosition.BOTTOM_LEFT,
            duration=4000, parent=self
        )

    def set_globe_menu(self):
        self.globe_menu.clear()
        sites = [
            ('https://mzh.moegirl.org/index.php?search=', t("萌娘百科")),
            ('https://myanimelist.net/search/all?q=', 'MyAnimeList'),
            ('https://www.anime-planet.com/', 'Anime-Planet'),
            ('https://danbooru.donmai.us/posts?tags=', 'Danbooru'),
            ('https://rule34.xxx/index.php?page=post&s=list&tags=', 'Rule34'),
        ]
        if self.category.current == 'artist':
            sites = [
                ('https://www.pixiv.net/search/users?s_mode=usr&nick=', 'Pixiv'),
                ('https://danbooru.donmai.us/posts?tags=', 'Danbooru'),
                ('https://rule34.xxx/index.php?page=post&s=list&tags=', 'Rule34'),
            ]
        for site, name in sites:
            entry = self._selected_tag
            current_site = site
            if entry and name != 'Anime-Planet':
                current_site = site + entry
            self.globe_menu.addAction(
                Action(name, triggered=lambda _, s=current_site: QDesktopServices.openUrl(QUrl(s)))
            )
        self.searchDownToolBtn.setMenu(self.globe_menu)

    def update_output(self):
        self.output_mgr.update()
        self.output.setFullText(self.output_mgr.actual)
        self.set_globe_menu()

    # ------------------------------------------------------------- 状态记忆

    def _capture_state(self) -> dict:
        """把决定输出与各控件位置的筛选状态收拢为可序列化 dict。"""
        return {
            "category": self.category.current,
            "letter": self.letter.current,
            "sub": self.sub_.current,
            "language": self.language.current,
            "order_flag": self.order_flag,
            "orderby": self.orderby.current,
            "orderbyKeyDate": self.orderbyKeyDate.current,
            "orderbyKeyPopular": self.orderbyKeyPopular.current,
            "removed_flag": self.removed_flag,
            "selected_tag": self._selected_tag,
            "apply_blocked": self.applyBlockedCheck.isChecked(),
        }

    def _save_state(self) -> None:
        """send 末尾把当前界面状态对象化落盘到 qconfig，供下次开页还原。"""
        cgs_cfg.hitomiUiState.value = self._capture_state()
        cgs_cfg.save()

    def _apply_saved_state(self) -> None:
        """无记忆时为空 dict，保持默认；有记忆则还原到历史位置。"""
        state = cgs_cfg.hitomiUiState.value
        if isinstance(state, dict) and state:
            self._restore_state(state)
        self.order_detail_row.setVisible(bool(self.order_flag))

    def _restore_state(self, state: dict) -> None:
        category = state.get("category", "tag")
        if category not in self.category._options:
            category = "tag"
        self.category.set_current(category)

        # type 模式下 letter/entry 表不可见，跳过以免查询不存在的表。
        if not self.category_type_flag:
            letter = state.get("letter", _LETTERS[0])
            if letter not in self.letter._buttons:
                letter = _LETTERS[0]
            self.letter.set_current(letter)

        sub_ = state.get("sub", "imageset")
        if sub_ not in self.sub_._options:
            sub_ = "imageset"
        self.sub_.set_current(sub_)

        language = state.get("language", "all")
        if language not in self.language._buttons:
            language = "all"
        self.language.set_current(language)
        self.applyBlockedCheck.setChecked(bool(state.get("apply_blocked", True)))

        # order toggle（先于 remove：remove 模式会强开 orderby）。
        if bool(state.get("order_flag", False)):
            if not self.orderbyBtn.isChecked():
                self.orderbyBtn.setChecked(True)
                self.toggle_orderby()
            self.orderby.set_current(state.get("orderby", "date"))
            if self.orderby.current == "date":
                self.orderbyKeyDate.set_current(state.get("orderbyKeyDate", "published"))
            else:
                self.orderbyKeyPopular.set_current(state.get("orderbyKeyPopular", "today"))

        # remove toggle（放最后，因其会强制开启 orderby）。
        if bool(state.get("removed_flag", False)) and not self.removeBtn.isChecked():
            self.removeBtn.setChecked(True)
            self.toggle_remove()

        # 还原 entry 表选中行（仅普通模式且有对应行时）。
        saved_tag = state.get("selected_tag", "")
        if not self.removed_flag and not self.category_type_flag and saved_tag:
            self._select_entry_row(saved_tag)

    def _select_entry_row(self, tag: str) -> bool:
        """按显示文本定位并选中 entry 表对应行，同步 ``_selected_tag`` 与输出。"""
        model = self.entry_table.model()
        if model is None or not tag:
            return False
        for row in range(model.rowCount()):
            index = model.index(row, 0)
            raw_tag = index.data(Qt.ItemDataRole.UserRole) or index.data(Qt.ItemDataRole.DisplayRole)
            if raw_tag == tag:
                self.entry_table.setCurrentIndex(index)
                self._on_entry_clicked(index)
                return True
        return False

    # ------------------------------------------------------------- 输出组装

    class OutputMgr:
        """组装输出路径与计数；tag 来源 = 表中选中行的 href 真值。"""

        def __init__(self, parent):
            self.ht = parent
            self.actual = ''

        def update(self):
            ht = self.ht
            area = ht.category.current
            entry = ht._selected_tag
            tag = ''
            lang = ht.language.current
            badge_value = '-------'

            if ht.removed_flag:
                ...
            elif ht.category_type_flag:
                tag = ht.sub_.current
            elif not entry:
                return
            else:
                entry_info = ht.tmp_map[entry]
                badge_value = str(entry_info[2])
                # output 走 href 真值：表格展示的是 content（网站文本），此处取 url_key。
                tag = entry_info[1]

            output_l = [area, '-'.join((tag, lang))]
            if ht.order_flag:
                orderby = ht.orderby.current
                orderbykey = ht.orderbyKeyDate.current if orderby == 'date' else \
                    ht.orderbyKeyPopular.current

                if orderbykey == 'added/index':
                    if not tag:
                        tag = 'index'   # Priority first
                        output_l = ['-'.join((tag, lang))]
                    else:
                        output_l = [area, '-'.join((tag, lang))]
                elif ht.removed_flag:
                    tag = orderbykey
                    area = orderby
                    output_l = [area, '-'.join((tag, lang))]
                else:
                    output_l = [area, orderby, orderbykey, '-'.join((tag, lang))]

            base_actual = '/'.join(output_l)
            if ht.applyBlockedCheck.isChecked():
                blocked = ht.blocked_search_tokens()
                if blocked:
                    exclusions = " ".join(f"-{tok}" for tok in blocked)
                    base_actual = f"{base_actual} {exclusions}"
            self.actual = base_actual
            ht.output_count.setText(badge_value)

    # ------------------------------------------------------------- 生命周期

    def dispose(self) -> None:
        """关闭 sqlite 连接。"""
        theme_mgr.unsubscribe(self._refresh_tag_mark_theme)
        self.conn.close()
