# -*- coding: utf-8 -*-
"""recordTool interface：常驻表 + 顶部右对齐刷新按钮。

表数据由 ``rv_mgr.show_index_changed`` 后台产出后填表，懒构造于进页或首次触发时。
sauce 动作为 addonsInterface 的 sauceCell 承载，本页不含。
"""
from __future__ import annotations

import re
from typing import TYPE_CHECKING

from PySide6.QtCore import Qt, QEvent, QSignalBlocker, QTimer, QStringListModel, QUrl
from PySide6.QtGui import QDesktopServices, QStandardItem, QStandardItemModel
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCompleter,
    QHBoxLayout,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    Action,
    FluentIcon as FIF,
    InfoBarPosition,
    PrimaryPushButton, PrimaryToolButton, PrimarySplitToolButton,
    RoundMenu,
    TableView,
    ToolButton,
    VBoxLayout,
)

from qfluentwidgets.components.widgets.line_edit import CompleterMenu

from GUI.core import notify
from GUI.uic.qfluent import MonkeyPatch
from GUI.uic.qfluent.components.cust import FilterEdit
from utils.i18n import t
from utils.zh_conv import zh_match


class _RvUiStateStore:
    """Persist RvShowMaxTable sort column and order via cgs_cfg.rvUiState."""

    @classmethod
    def get_sort(cls) -> tuple[int, int] | None:
        from utils.config.qc import cgs_cfg

        raw = cgs_cfg.rvUiState.value
        if not isinstance(raw, dict) or "sort_column" not in raw:
            return None
        try:
            col = int(raw["sort_column"])
            order = int(raw.get("sort_order", 0))
        except (TypeError, ValueError):
            return None
        return (col, 1 if order else 0) if col >= 0 else None

    @classmethod
    def set_sort(cls, column: int, order: Qt.SortOrder | int) -> None:
        col = int(column)
        if col < 0:
            return
        from utils.config.qc import cgs_cfg

        order_int = 1 if (order == Qt.SortOrder.DescendingOrder or order == 1) else 0
        state = dict(cgs_cfg.rvUiState.value) if isinstance(cgs_cfg.rvUiState.value, dict) else {}
        state["sort_column"] = col
        state["sort_order"] = order_int
        cgs_cfg.rvUiState.value = state
        cgs_cfg.save()


# keep type-only backend imports out of the first-paint dependency graph.
if TYPE_CHECKING:
    from utils.redViewer_tools import ShowIndex


def rv_web_search_url(book_name: str) -> str | None:
    """rv web 深链：基址未配置返回 None；否则返回首页搜索态 URL。

    清洗沿用 open_in_rv_web 的对账结论：剥 (Cxx) 前缀 + strip。
    """
    from utils.config.qc import cgs_cfg
    url = str(cgs_cfg.rvWebUrl.value or '').strip().rstrip('/')
    if not url:
        return None
    cleaned = re.sub(r'^\((C\d+)\)\s*', '', str(book_name or '').strip())
    from urllib.parse import quote
    return f'{url}/?q={quote(cleaned)}&auto=1'


class RvShowMaxTable(QWidget):
    """show_max 表：三列 [漫画, 已阅最新章节, 已下载最新章节] + 删除/搜索选中记录。

    列宽按 ``COLUMN_RATIOS`` 随视口宽比例自适应，末列由 stretchLastSection 吃剩余；
    重标定必须挂在 ``tableView.viewport()`` 自身的 Resize 上——父 ``resizeEvent`` 触发时
    视口尺寸尚未更新，按旧宽度标定会把前两列固化成错值。
    """

    # viewport 宽度变化时按此比例重标定前两列，末列由 stretchLastSection 吃剩余。
    COLUMN_RATIOS = (0.5, 0.25, 0.25)
    # 壳最小高：布局原生最小值会顶高 recordTool 页，压到三分之二取整十；窗口缩到极限时表内滚动。
    SHELL_MIN_HEIGHT = 70
    # extractPoint 锚点 → 菜单文案。解析为空时的提示复用它，避免两处文案漂移。
    @staticmethod
    def _anchor_labels() -> dict[str, str]:
        return {'artist': t("作者"), 'group': t("汉化组"), 'series': t("系列名")}

    def __init__(self, data: "ShowIndex", parent=None):
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.recordTool = parent
        self.gui = parent.gui
        layout = VBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.set_table(data)
        # 需显式传 Qt.Alignment()：qfluent VBoxLayout.addWidget 默认 AlignTop，
        # stretch 格子内 widget 只按 sizeHint 顶部对齐、不填充。
        layout.addWidget(self.tableView, 1, Qt.Alignment())

        second_row = QHBoxLayout()
        self.delBtn = PrimaryPushButton(FIF.DELETE, t("删除选中记录"), self)
        self.delBtn.clicked.connect(self.delete_selected_record)
        self.searchBtn = PrimarySplitToolButton(FIF.SEARCH, self)
        self.searchBtn.clicked.connect(lambda: self.send_selected_record())
        self.search_menu = RoundMenu(parent=self)
        self._rebuild_search_menu()
        self.filterEdit = FilterEdit(self)
        self.filterEdit.setPlaceholderText(t("筛选漫画名"))
        self.filterEdit.setToolTip(t("按漫画名筛选表格行"))
        self.filterEdit.custSignal.connect(self._apply_filter)
        self.filterEdit.clearSignal.connect(self._clear_filter)
        self._filter_history = QStringListModel(self._load_filter_history(), self)
        completer = QCompleter(self._filter_history, self.filterEdit)
        completer.setFilterMode(Qt.MatchContains)
        completer.setCompletionMode(QCompleter.PopupCompletion)
        completer.setCaseSensitivity(Qt.CaseInsensitive)
        completer.activated[str].connect(self._apply_filter)
        self.filterEdit.setCompleter(completer)
        self._set_filter_context_menu()
        second_row.addWidget(self.delBtn)
        second_row.addWidget(self.filterEdit, 1)
        second_row.addWidget(self.searchBtn)
        layout.addLayout(second_row)
        # 表格 min 同步下调，保证 SHELL_MIN_HEIGHT 内布局不溢出（表内滚动接管收缩）。
        self.setMinimumHeight(self.SHELL_MIN_HEIGHT)
        self.tableView.setMinimumHeight(
            max(32, self.SHELL_MIN_HEIGHT - layout.spacing() - self.delBtn.sizeHint().height()))

    def set_table(self, data: "ShowIndex"):
        if not hasattr(self, "tableView"):
            self.tableView = TableView(self)
            self.tableView.setBorderRadius(15)
            self.tableView.setWordWrap(False)
            self.tableView.verticalHeader().hide()
            self.tableView.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
            self.tableView.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
            self.tableView.setSortingEnabled(True)
            self.tableView.horizontalHeader().setSortIndicatorShown(True)
            self.tableView.horizontalHeader().setStretchLastSection(True)
            # 列宽重标定挂在 viewport 自身 Resize：父 resizeEvent 里 viewport 尺寸尚未更新。
            self.tableView.viewport().installEventFilter(self)
            # model 必须挂到视图上：QTableView.setModel 不接管所有权，未设 parent 时
            # Python 包装对象被 GC 回收会在回收线程（可能是后台读库线程）析构 C++ 模型，
            # 而视图仍持有其裸指针——非 GUI 线程析构 Qt 对象会直接访问违例。
            self._table_model = QStandardItemModel(self.tableView)
            self._table_model.setHorizontalHeaderLabels([t("漫画"), t("已阅最新章节"), t("已下载最新章节")])
            self.tableView.setModel(self._table_model)
            self.tableView.horizontalHeader().sortIndicatorChanged.connect(self._on_sort_indicator_changed)
        model = self._table_model
        model.setRowCount(0)
        for book in data.books.values():
            model.appendRow([
                QStandardItem(book.name),
                QStandardItem(book.show_max),
                QStandardItem(book.dl_max),
            ])
        saved_sort = _RvUiStateStore.get_sort()
        if saved_sort is not None and 0 <= saved_sort[0] < model.columnCount():
            col, order_int = saved_sort
            order_enum = Qt.SortOrder.DescendingOrder if order_int == 1 else Qt.SortOrder.AscendingOrder
            with QSignalBlocker(self.tableView.horizontalHeader()):
                self.tableView.sortByColumn(col, order_enum)
        # 挖掘出的系列词表 + metainfos 行随 ShowIndex 一起到达，作为锚点解析的 DB 来源。
        self._series_map = data.series_map
        self._meta_map = data.meta_map
        self._apply_column_widths()
        # 本方法会在运行时重建 tableView，新表不带 __init__ 打过的最小高；
        # 首次构造时 delBtn 尚未建立，由 __init__ 尾部统一施加，此处只负责刷新路径。
        if hasattr(self, "delBtn"):
            self.tableView.setMinimumHeight(
                max(32, self.SHELL_MIN_HEIGHT - self.layout().spacing() - self.delBtn.sizeHint().height()))

    def eventFilter(self, obj, event):
        # viewport 的 Resize 到达时其 size() 已是新值，此时按比例重标定前两列。
        table = getattr(self, "tableView", None)
        viewport = table.viewport() if table is not None else None
        if viewport is not None and obj is viewport and event.type() == QEvent.Type.Resize:
            self._apply_column_widths()
        return super().eventFilter(obj, event)

    def _apply_column_widths(self):
        width = self.tableView.viewport().width()
        if width <= 0:
            return
        self.tableView.setColumnWidth(0, int(width * self.COLUMN_RATIOS[0]))
        self.tableView.setColumnWidth(1, int(width * self.COLUMN_RATIOS[1]))

    def _on_sort_indicator_changed(self, logical_index: int, order: Qt.SortOrder) -> None:
        if logical_index >= 0:
            _RvUiStateStore.set_sort(logical_index, order)

    def delete_selected_record(self) -> bool:
        selection_model = self.tableView.selectionModel()
        if not selection_model.hasSelection():
            notify.show(
                "warning",
                title='', content=t("请先选择要删除的记录"),
                orient=Qt.Horizontal, is_closable=True, position=InfoBarPosition.BOTTOM_LEFT,
                duration=5000, parent=self.recordTool
            )
            return False
        selected_indexes = selection_model.selectedRows()
        row = selected_indexes[0].row()
        model = self.tableView.model()
        item = model.item(row, 0)
        book_name = item.data(Qt.ItemDataRole.UserRole) or item.text()
        self.gui.rv_tools.delete_record(book_name)
        model.removeRow(row)
        return True

    def _resolve_anchor(self, book_name: str, point: str) -> str:
        """解析检索锚点；优先级由 utils ``resolveAnchor`` 拥有。"""
        from utils.redViewer_tools import resolveAnchor
        series_hint = self._series_map.get(book_name) if point == 'series' else None
        return resolveAnchor(book_name, point, self._lookup_meta(book_name), series_hint)

    def _lookup_meta(self, book_name: str):
        """取该书 metainfos 行：快照优先，缺失再直读当前库。"""
        from utils.chore import set_author_ahead
        meta = self._meta_map.get(book_name) or self._meta_map.get(set_author_ahead(book_name))
        if meta is not None:
            return meta
        database = self.gui.rv_tools.sql()
        if not database.db.exists():
            return None
        with database as sql:
            meta_index = sql.get_meta_index()
        return meta_index.get(book_name) or meta_index.get(set_author_ahead(book_name))

    def send_selected_record(self, point: str | None = None):
        selection_model = self.tableView.selectionModel()
        if not selection_model.hasSelection():
            notify.show(
                "warning",
                title='', content=t("请先选择行"),
                orient=Qt.Horizontal, is_closable=True, position=InfoBarPosition.BOTTOM_RIGHT,
                duration=5000, parent=self.recordTool.table_fv
            )
            return
        elif self.gui.chooseBox.currentIndex() == 0:
            notify.show(
                "warning",
                title='', content=t("请先选择搜索源"),
                orient=Qt.Horizontal, is_closable=True, position=InfoBarPosition.BOTTOM_RIGHT,
                duration=5000, parent=self.recordTool.table_fv
            )
            return
        selected_indexes = selection_model.selectedRows()
        row = selected_indexes[0].row()
        model = self.tableView.model()
        item = model.item(row, 0)
        book_name = item.data(Qt.ItemDataRole.UserRole) or item.text()
        missing_anchor = None
        if point:
            cleaned = self._resolve_anchor(book_name, point)
            if cleaned:
                book_name = cleaned
            else:
                # 锚点取不到值时仍退回原名按标题搜，但提示要说清是哪个锚点缺失，
                # 不能让人以为搜的就是作者/汉化组/系列名。
                missing_anchor = self._anchor_labels().get(point, point)
        def do():
            self.gui.searchinput.setText(book_name)
            if missing_anchor:
                notify.show("warning", title='', content=t("「%s」不存在%s，已退回按漫画名搜索", book_name, missing_anchor),
                    orient=Qt.Horizontal, is_closable=True, position=InfoBarPosition.BOTTOM,
                    duration=3000, parent=self.gui.showArea)
                return
            cont = t("已发至输入框，可自行调整后再搜索")
            if self.gui.rv_tools.ero != 1:
                # TODO: self.gui.mpreviewBtn.click()
                cont = f"{book_name} · {cont}"
            notify.show("info", title='', content=cont,
                orient=Qt.Horizontal, is_closable=True, position=InfoBarPosition.BOTTOM,
                duration=2000, parent=self.gui.showArea)
        QTimer.singleShot(10, do)
        # 发去搜索后收起工作区窗口。
        self.recordTool.host_window.close()

    def _rebuild_search_menu(self):
        # 菜单项 = extractPoint 各锚点：命中后把当前选中行按锚点清洗再发搜索。
        self.search_menu.clear()
        for point, label in self._anchor_labels().items():
            self.search_menu.addAction(
                Action(label, triggered=lambda _, p=point: self.send_selected_record(p))
            )
        # rv web 基址已配置才启用（qc.py rvWebUrl）。
        self._rv_web_action = Action(t("在 rv 中打开"), triggered=self.open_in_rv_web)
        self._rv_web_action.setEnabled(self._rv_web_url() is not None)
        self.search_menu.addAction(self._rv_web_action)
        self.searchBtn.setFlyout(self.search_menu)

    @staticmethod
    def _rv_web_url():
        from utils.config.qc import cgs_cfg
        url = str(cgs_cfg.rvWebUrl.value or '').strip().rstrip('/')
        return url or None

    def open_in_rv_web(self):
        # 尽力清洗（对账结论：rv 与 CGS 同库同表，但同一本书存在 (Cxx) 前缀/前导空格
        # 两种 book 键）——剥前缀 + strip 后交 rv 首页搜索态，不做直连 book 路由。
        url = self._rv_web_url()
        if url is None:
            notify.show(
                "warning",
                title='', content=t("请先在 qc.json 配置 Search.RvWebUrl（rv web 基址）"),
                orient=Qt.Horizontal, is_closable=True, position=InfoBarPosition.BOTTOM_RIGHT,
                duration=5000, parent=self.recordTool.table_fv
            )
            return
        selection_model = self.tableView.selectionModel()
        if not selection_model.hasSelection():
            notify.show(
                "warning",
                title='', content=t("请先选择行"),
                orient=Qt.Horizontal, is_closable=True, position=InfoBarPosition.BOTTOM_RIGHT,
                duration=5000, parent=self.recordTool.table_fv
            )
            return
        row = selection_model.selectedRows()[0].row()
        item = self.tableView.model().item(row, 0)
        raw_name = item.data(Qt.ItemDataRole.UserRole) or item.text()
        cleaned = re.sub(r'^\((C\d+)\)\s*', '', raw_name.strip())
        self.recordTool.last_rv_web_query = cleaned
        QDesktopServices.openUrl(QUrl(rv_web_search_url(cleaned)))
        notify.show("info", title='', content=t("已打开 rv web 搜索「%s」", cleaned),
            orient=Qt.Horizontal, is_closable=True, position=InfoBarPosition.BOTTOM,
            duration=2000, parent=self.recordTool.table_fv)

    def _set_filter_context_menu(self):
        # 学 searchinput 右键菜单：FIF.HISTORY 弹 completer 历史（CompleterMenu 可搜索过滤）。
        def show_history_completer():
            history_terms = self._filter_history.stringList()
            if not history_terms:
                return
            history_menu = CompleterMenu(self.filterEdit)
            history_menu.setItems(history_terms)
            history_menu.setMaxVisibleItems(max(len(history_terms), 10))
            history_menu.activated.connect(self._apply_filter)
            self.filterEdit.setFocus(Qt.OtherFocusReason)
            history_menu.popup()

        history_action = Action(
            FIF.HISTORY,
            text=t("输入历史"),
            triggered=show_history_completer,
        )
        history_action.setEnabled(bool(self._filter_history.stringList()))
        MonkeyPatch.rbutton_menu_lineEdit(self.filterEdit, extra_actions=[history_action])

    def _apply_filter(self, text: str):
        # 只隐藏不匹配行，保留 model 行号映射，删除/搜索选中记录不受影响。
        model = self.tableView.model()
        for row in range(model.rowCount()):
            item = model.item(row, 0)
            name = item.data(Qt.ItemDataRole.UserRole) or item.text()
            self.tableView.setRowHidden(row, not zh_match(name, text))
        self._remember_filter(text)

    def _clear_filter(self):
        model = self.tableView.model()
        for row in range(model.rowCount()):
            self.tableView.setRowHidden(row, False)

    @staticmethod
    def _load_filter_history() -> list:
        from utils.config.qc import cgs_cfg
        return list(cgs_cfg.rvFilterHistory.value or [])

    def _remember_filter(self, text: str):
        cleaned = str(text or "").strip()
        if not cleaned:
            return
        from utils.config.qc import cgs_cfg
        history = [h for h in self._filter_history.stringList() if h and h != cleaned]
        history.insert(0, cleaned)
        self._filter_history.setStringList(history[:10])
        cgs_cfg.rvFilterHistory.value = history[:10]
        cgs_cfg.save()


class RecordToolInterface(QWidget):
    """recordTool 页面（objectName ``recordToolInterface``，挂 ToolWorkspaceWindow pivot）。"""

    infobar_pos = InfoBarPosition.BOTTOM_LEFT

    def __init__(self, gui, parent=None, *, host_window=None):
        super().__init__(parent)
        self.gui = gui
        # 动作后关窗的宿主窗口（ToolWorkspaceWindow）。
        self.host_window = host_window or parent
        self.table_fv = None        # 常驻表：懒构造，进页/首次触发才建
        self._table_source = None   # 建表所用的 ShowIndex，失效比对用
        self.setObjectName("recordToolInterface")
        self.init_ui()
        self.gui.rv_mgr.snapshot_changed.connect(self._on_snapshot_changed)
        self.gui.rv_mgr.show_index_changed.connect(self._on_show_index_changed)
        self.gui.rv_mgr.show_index_failed.connect(self._on_show_index_failed)

    def init_ui(self):
        self.main_layout = VBoxLayout(self)
        self.main_layout.setContentsMargins(0, 0, 0, 0)
        # 顶部行：右对齐刷新按钮（常驻表刷新入口）。
        row1 = QHBoxLayout()
        row1.addStretch(1)
        self.scanBtn = ToolButton(FIF.SYNC)
        self.scanBtn.setAccessibleName(t("扫描本地"))
        row1.addWidget(self.scanBtn)
        self.main_layout.addLayout(row1)
        self.scanBtn.clicked.connect(self.rv_scan)
        # 常驻 table_fv 容器：expanding + stretch 1 撑满页面高度；表本身懒构造。
        # 需显式传 Qt.Alignment()：qfluent VBoxLayout.addWidget 默认 AlignTop，stretch 格子不填充。
        self.table_host = QWidget(self)
        self.table_host.setObjectName("rvTableHost")
        self.table_host.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        table_host_layout = QVBoxLayout(self.table_host)
        table_host_layout.setContentsMargins(0, 0, 0, 0)
        self.main_layout.addWidget(self.table_host, 1, Qt.Alignment())

    def rv_scan(self):
        # conf / CgsRuleMgr 延迟导入，避免进 interface 模块的首屏依赖图。
        from utils import conf
        from utils.config.rule import CgsRuleMgr
        if not CgsRuleMgr.exists(conf.sv_path):
            notify.show("warning", title='', content=t("尚未初始 .cgsRule.json\n扫描形式将跟随配置窗口当前的`后处理`所设模式"),
                position=InfoBarPosition.TOP_RIGHT, duration=4000, parent=self)
        self.gui.rv_mgr.start_scan(show_progress=True, parent_widget=self, pos=self.infobar_pos)

    def showEvent(self, event):
        super().showEvent(event)
        # 进页懒构造 / 失效重建统一入口
        self._sync_table()

    def _on_snapshot_changed(self, *_args):
        # snapshot_changed 先于缓存失效发射，延后一轮再比对，避免读到失效前的旧数据；
        # 计时器以 self 为父，随页面销毁，不会打到已删除的控件上。
        timer = QTimer(self)
        timer.setSingleShot(True)
        timer.timeout.connect(self._sync_table)
        timer.start(0)

    def _on_show_index_changed(self, index):
        # 后台产出的数据到达（扫描顺手算 / 独立补读）；未显示时不建表，showEvent 再补。
        if not self.isVisible():
            return
        self._rebuild_table(index)

    def _on_show_index_failed(self, message):
        # 读库失败必须可见：日志在 RVManager 落，这里给页面级提示，不静默留空表。
        notify.show("error", title='', content=t("本地阅读记录读取失败，请查看日志"),
            position=self.infobar_pos, duration=8000, parent=self)

    def _sync_table(self):
        """表数据由 rv_mgr 后台产出（R-2）：就绪即建表，未就绪先留空并等信号。"""
        index = self.gui.rv_mgr.show_index
        if index is None:
            # 数据未就绪：窗先上屏，表区域留空（GUI 线程不读库）；旧表已不代表当前库则清掉。
            if self.table_fv is not None:
                self._clear_table()
            self.gui.rv_mgr.request_show_index()
            return
        if index is not self._table_source:
            self._rebuild_table(index)

    def _clear_table(self):
        old = self.table_fv
        self.table_fv = None
        self._table_source = None
        if old is not None:
            self.table_host.layout().removeWidget(old)
            old.hide()
            old.setParent(None)
            old.deleteLater()

    def _rebuild_table(self, index):
        if index is self._table_source:
            return
        prev_filter = ""
        old = self.table_fv
        if old is not None:
            prev_filter = old.filterEdit.text().strip()
            self.table_host.layout().removeWidget(old)
            old.hide()
            old.setParent(None)
            old.deleteLater()
        self._table_source = index
        self.table_fv = RvShowMaxTable(index, self)
        self.table_host.layout().addWidget(self.table_fv, 1, Qt.Alignment())
        if prev_filter:
            self.table_fv.filterEdit.setText(prev_filter)
            self.table_fv._apply_filter(prev_filter)
