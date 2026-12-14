"""Main-window search box suggestion popup (C3 `11-24-uiux-search-bar`).

One popup for both history and presets: with an empty box it lists the global
search history (each row deletable, persisted immediately), while typing it
lists matching history + matching presets of the current site as two labelled
sections ranked by the three-tier fuzzy score (utils.search_suggest).

Keyboard decisions (frozen, dry-run interpretation): popup appear/refresh sets
no highlight — highlight only comes from Up/Down; Tab/Enter with a highlight
accept the candidate (fill, no auto-search, focus stays in the search box);
Tab/Enter without a highlight close the popup and fall back to the line edit's
default handling (Qt focus switch / returnPressed submit); Esc closes without
touching the text.
"""
from dataclasses import dataclass

from PySide6.QtCore import Qt, Signal, QSize, QPoint, QEvent, QTimer
from PySide6.QtGui import QColor, QGuiApplication
from PySide6.QtWidgets import (
    QAbstractButton, QWidget, QFrame, QHBoxLayout, QVBoxLayout, QStackedWidget,
    QMenu, QPushButton, QGraphicsDropShadowEffect, QSizePolicy,
)

from qfluentwidgets import (
    BodyLabel, CaptionLabel, FluentIcon, Pivot, StrongBodyLabel,
    TransparentPushButton, TransparentToolButton,
)
from qfluentwidgets.components.widgets.line_edit import LineEdit
from qfluentwidgets.components.widgets.menu import (
    RoundMenu, MenuAnimationType, IndicatorMenuItemDelegate,
)
from qfluentwidgets.common.style_sheet import updateDynamicStyle

from GUI.core.theme import theme_mgr
from GUI.core.theme.qss_template import read_templated_qss_tokens, render_templated_qss_section
from utils import ori_path
from utils.i18n import t
from utils.site_search_help import get_site_search_help, resolve_site_help_key

_ROW_HEIGHT = 33
_HEADER_HEIGHT = 24
_MAX_VISIBLE_HISTORY_ROWS = 6
_MAX_HISTORY_VIEW_HEIGHT = _ROW_HEIGHT * _MAX_VISIBLE_HISTORY_ROWS + 12
_MIN_POPUP_WIDTH = 200
_DELETE_BUTTON_SIZE = 22
_QSS_PATH = ori_path.joinpath("GUI/core/theme/uiux_shell.qss")


@dataclass(frozen=True)
class SuggestEntry:
    text: str
    kind: str  # "history" | "preset" | "tag"
    deletable: bool
    badge: str = ""


class SearchSuggestMenu(RoundMenu):
    """Suggestion popup listing history/preset suggestions and a Pivot Presets+Syntax panel."""

    itemChosen = Signal(str)
    entryRemoved = Signal(object)  # SuggestEntry
    addPresetRequested = Signal()
    visibilityChanged = Signal(bool)

    def __init__(self, line_edit: LineEdit):
        super().__init__(parent=line_edit)
        self.lineEdit = line_edit
        self._entries: list = []  # SuggestEntry per row, None for section headers
        self._choosing = False
        self._pressed_row = -1
        self._preset_bar = None
        self._preset_chip_connected = False
        self._syntax_buttons: list[QPushButton] = []
        self._last_syntax_key: str | None = None
        self._last_preset_sig: tuple[int, tuple[str, ...]] | None = None
        self._syncing_pivot = False

        # RoundMenu defaults to Qt.Popup, whose QApplication::openPopup grabs
        # keyboard/mouse and breaks normal typing + IME in line_edit. Use a
        # non-activating ToolTip surface so focus and IME remain in line_edit.
        self.setWindowFlags(
            Qt.ToolTip
            | Qt.FramelessWindowHint
            | Qt.NoDropShadowWindowHint
            | Qt.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setFocusPolicy(Qt.NoFocus)

        self.view.setItemDelegate(IndicatorMenuItemDelegate())
        self.view.setObjectName('searchSuggestListWidget')
        self.view.setFocusPolicy(Qt.NoFocus)
        self.view.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.view.setItemHeight(_ROW_HEIGHT)
        self.view.setMaxVisibleItems(_MAX_VISIBLE_HISTORY_ROWS)
        self.view.viewport().installEventFilter(self)

        self.hBoxLayout.removeWidget(self.view)
        self.view.setGraphicsEffect(None)

        self._panel = QFrame(self)
        self._panel.setObjectName("searchSuggestPanel")
        self._panel.setFocusPolicy(Qt.NoFocus)
        self.hBoxLayout.addWidget(self._panel, 1)

        self._panel_shadow = QGraphicsDropShadowEffect(self._panel)
        self._panel_shadow.setBlurRadius(30)
        self._panel_shadow.setOffset(0, 8)
        self._panel_shadow.setColor(QColor(0, 0, 0, 30))
        self._panel.setGraphicsEffect(self._panel_shadow)

        panel_layout = QVBoxLayout(self._panel)
        panel_layout.setContentsMargins(0, 0, 0, 0)
        panel_layout.setSpacing(0)

        self.pivot_host = QWidget(self._panel)
        self.pivot_host.setObjectName("searchSuggestPivotHost")
        self.pivot_host.setFocusPolicy(Qt.NoFocus)
        pivot_layout = QHBoxLayout(self.pivot_host)
        pivot_layout.setContentsMargins(10, 2, 10, 2)
        pivot_layout.setSpacing(4)
        self.pivot = Pivot(self.pivot_host)
        self.pivot.setFocusPolicy(Qt.NoFocus)
        self.pivot.setFixedHeight(34)
        hist_item = self.pivot.addItem("history", t("搜索历史"))
        preset_item = self.pivot.addItem("presets", t("搜索预设"))
        self.pivot.setItemFontSize(14)
        for item in (hist_item, preset_item):
            if item is not None:
                item.setFocusPolicy(Qt.NoFocus)
        self.pivot.setCurrentItem("history")
        self.pivot.currentItemChanged.connect(self._on_pivot_changed)
        pivot_layout.addWidget(self.pivot)
        pivot_layout.addStretch(1)
        panel_layout.addWidget(self.pivot_host)

        self._pivot_divider = QFrame(self._panel)
        self._pivot_divider.setObjectName("searchSuggestPivotDivider")
        self._pivot_divider.setFrameShape(QFrame.Shape.HLine)
        panel_layout.addWidget(self._pivot_divider)

        self.pivot_host.setVisible(False)
        self._pivot_divider.setVisible(False)

        self.stack = QStackedWidget(self._panel)
        self.stack.setFocusPolicy(Qt.NoFocus)
        self.stack.setMinimumSize(0, 0)
        self.stack.addWidget(self.view)

        self.preset_page = QWidget(self._panel)
        self.preset_page.setObjectName("searchSuggestPresetPage")
        self.preset_page.setFocusPolicy(Qt.NoFocus)
        preset_layout = QVBoxLayout(self.preset_page)
        preset_layout.setContentsMargins(12, 8, 12, 10)
        preset_layout.setSpacing(6)

        top_row = QHBoxLayout()
        top_row.setContentsMargins(0, 0, 0, 0)
        top_row.setSpacing(6)
        self.preset_title_label = StrongBodyLabel(
            t("当前站点搜索预设"),
            self.preset_page,
        )
        self.add_preset_btn = TransparentPushButton(
            FluentIcon.ADD,
            t("加入当前词"),
            self.preset_page,
        )
        self.add_preset_btn.setObjectName("searchHelpAddPresetBtn")
        self.add_preset_btn.setCursor(Qt.PointingHandCursor)
        self.add_preset_btn.setFocusPolicy(Qt.NoFocus)
        self.add_preset_btn.setEnabled(False)
        self.add_preset_btn.clicked.connect(self.addPresetRequested.emit)
        top_row.addWidget(self.preset_title_label)
        top_row.addStretch(1)
        top_row.addWidget(self.add_preset_btn)
        preset_layout.addLayout(top_row)

        self._preset_bar_holder = QVBoxLayout()
        self._preset_bar_holder.setContentsMargins(0, 0, 0, 0)
        self._preset_bar_holder.setSpacing(0)
        preset_layout.addLayout(self._preset_bar_holder)

        self.preset_empty_label = CaptionLabel(
            t("当前站点暂无搜索预设"),
            self.preset_page,
        )
        preset_layout.addWidget(self.preset_empty_label)

        self._preset_divider = QFrame(self.preset_page)
        self._preset_divider.setObjectName("searchHelpPresetDivider")
        self._preset_divider.setFrameShape(QFrame.Shape.HLine)
        preset_layout.addWidget(self._preset_divider)

        syntax_header_row = QHBoxLayout()
        syntax_header_row.setContentsMargins(0, 0, 0, 0)
        syntax_header_row.setSpacing(8)
        self.syntax_title_label = StrongBodyLabel(
            t("搜索语法速查"),
            self.preset_page,
        )
        self.syntax_subtitle_label = CaptionLabel(
            t("点击任一示例直接填入搜索框"),
            self.preset_page,
        )
        syntax_header_row.addWidget(self.syntax_title_label, 0, Qt.AlignVCenter)
        syntax_header_row.addStretch(1)
        syntax_header_row.addWidget(self.syntax_subtitle_label, 0, Qt.AlignVCenter)
        preset_layout.addLayout(syntax_header_row)

        self._syntax_items_host = QWidget(self.preset_page)
        self._syntax_items_host.setFocusPolicy(Qt.NoFocus)
        self._syntax_items_layout = QVBoxLayout(self._syntax_items_host)
        self._syntax_items_layout.setContentsMargins(0, 0, 0, 0)
        self._syntax_items_layout.setSpacing(4)
        preset_layout.addWidget(self._syntax_items_host)

        self.stack.addWidget(self.preset_page)
        panel_layout.addWidget(self.stack, 1)
        self._sync_stack_page_policies()

        self._apply_panel_theme()
        _theme_cb = self._apply_panel_theme
        theme_mgr.subscribe(_theme_cb)
        self.destroyed.connect(lambda cb=_theme_cb: theme_mgr.unsubscribe(cb))

        self.installEventFilter(self)

    def _apply_panel_theme(self, _theme=None) -> None:
        theme_name = "dark" if theme_mgr.is_dark else "light"
        self._panel.setStyleSheet(
            render_templated_qss_section(_QSS_PATH, theme_name, "search_suggest_panel")
        )
        self._panel_shadow.setColor(QColor(0, 0, 0, 110 if theme_mgr.is_dark else 30))

    # ---- pivot & preset page ----

    def attach_preset_bar(self, preset_bar) -> None:
        if self._preset_bar is preset_bar:
            return
        self._preset_bar = preset_bar
        preset_bar.setParent(self.preset_page)
        preset_bar.setFocusPolicy(Qt.NoFocus)
        for sub_name in ("scroll_area", "_wrap_scroll", "pin_btn"):
            sub = getattr(preset_bar, sub_name, None)
            if sub is not None:
                sub.setFocusPolicy(Qt.NoFocus)
        preset_bar.pin_btn.setVisible(False)
        preset_bar.set_wrap_mode(True)
        self._preset_bar_holder.addWidget(preset_bar)
        preset_bar.installEventFilter(self)
        if not self._preset_chip_connected:
            preset_bar.chipClicked.connect(self._choose_text)
            self._preset_chip_connected = True

    def set_pivot_visible(self, visible: bool) -> None:
        show = bool(visible)
        self.pivot_host.setVisible(show)
        self._pivot_divider.setVisible(show)

    def active_tab(self) -> str:
        return "presets" if self.stack.currentWidget() is self.preset_page else "history"

    def _sync_stack_page_policies(self) -> None:
        if self.active_tab() == "presets":
            self.view.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Ignored)
            self.preset_page.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        else:
            self.preset_page.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Ignored)
            self.view.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)

    def _on_pivot_changed(self, route_key: str) -> None:
        if self._syncing_pivot:
            return
        self.set_active_tab(route_key)

    def set_active_tab(self, tab: str) -> None:
        target = "presets" if tab == "presets" else "history"
        self._choosing = False
        self._syncing_pivot = True
        try:
            if self.pivot.currentRouteKey() != target:
                self.pivot.setCurrentItem(target)
        finally:
            self._syncing_pivot = False
        self.stack.setCurrentWidget(self.preset_page if target == "presets" else self.view)
        self._sync_stack_page_policies()
        self.adjustSize()
        if self.isVisible():
            self._reposition_clamped()

    def set_preset_site(
        self,
        site: int | str | None,
        *,
        has_input_text: bool = False,
        presets: list[str] | None = None,
    ) -> None:
        try:
            site_idx = int(site or 0)
        except (TypeError, ValueError):
            site_idx = 0
        key = resolve_site_help_key(site)
        if key != self._last_syntax_key or not self._syntax_buttons:
            self._last_syntax_key = key
            examples = get_site_search_help(site)
            title_suffix = t("通用语法") if key == "default" else key
            self.syntax_title_label.setText(
                t("搜索语法速查 · %s", title_suffix)
            )

            for btn in self._syntax_buttons:
                self._syntax_items_layout.removeWidget(btn)
                btn.hide()
                btn.setParent(None)
                btn.deleteLater()
            self._syntax_buttons.clear()
            for example in examples:
                btn = QPushButton(f"{example.syntax}   ·   {example.desc}", self._syntax_items_host)
                btn.setObjectName("searchHelpItemBtn")
                btn.setCursor(Qt.PointingHandCursor)
                btn.setFocusPolicy(Qt.NoFocus)
                btn.clicked.connect(lambda _checked=False, s=example.syntax: self._choose_text(s))
                self._syntax_items_layout.addWidget(btn)
                self._syntax_buttons.append(btn)

        self.add_preset_btn.setEnabled(bool(has_input_text) and site_idx > 0)

        if self._preset_bar is not None:
            if site_idx > 0:
                if presets is not None:
                    sig = (site_idx, tuple(str(term).strip() for term in presets if str(term).strip()))
                    if sig != self._last_preset_sig or tuple(self._preset_bar.chip_terms()) != sig[1]:
                        self._preset_bar.set_site_presets(site_idx, presets)
                        self._last_preset_sig = (site_idx, tuple(self._preset_bar.chip_terms()))
                elif self._preset_bar.site_index != site_idx:
                    self._preset_bar.set_site_presets(site_idx)
                    self._last_preset_sig = (site_idx, tuple(self._preset_bar.chip_terms()))
            else:
                self._last_preset_sig = None
            has_chips = site_idx > 0 and bool(self._preset_bar.chip_terms())
            self._preset_bar.setVisible(has_chips)
            self.preset_empty_label.setVisible(not has_chips)
        else:
            self.preset_empty_label.setVisible(True)

        self._sync_preset_page_layout()

    def _sync_preset_page_layout(self) -> None:
        if self.active_tab() == "presets":
            self.adjustSize()
            if self.isVisible():
                self._reposition_clamped()

    # ---- rows ----

    def set_suggestions(self, sections: list, *, omit_single_header: bool = False) -> bool:
        """Rebuild rows from ``[(section_title, [SuggestEntry, ...]), ...]``.

        Returns False when there is nothing to show; the caller closes the
        popup in that case (no empty popup, AC6).
        """
        entries = [entry for _, rows in sections for entry in rows]
        if not entries:
            return False
        self._choosing = False
        self._pressed_row = -1
        for act in list(self._actions):
            QMenu.removeAction(self, act)
        self._actions.clear()
        self.view.clear()
        self._entries = []
        # 行宽必须落在菜单边距之内（RoundMenu hBoxLayout 边距 12/8/12/20，
        # R2/R4：删除按钮此前在过滤态下越过 viewport 右缘 12px，半边点不到）。
        # 行宽 = 可用宽度（菜单边距内）；而 view 的最小宽度必须始终 ≥ 输入框
        # 宽度 —— 只钉行宽会让 adjustSize 按「最长行」收缩 view，行宽虽然对了，
        # 过滤态下 viewport 仍比输入框窄，按钮照样被裁。
        margins = self.layout().contentsMargins()
        row_width = max(self.lineEdit.width(), _MIN_POPUP_WIDTH) - margins.left() - margins.right()
        skip_header = omit_single_header and len(sections) == 1
        for title, rows in sections:
            if not skip_header:
                self._add_section_header(title, row_width)
            for entry in rows:
                self._add_entry_row(entry, row_width)
        self.view.setCurrentRow(-1)
        # R4(1)：view 最小宽度钉在输入框宽度上，与行宽解耦。
        self.view.setMinimumWidth(max(row_width, self.lineEdit.width()))
        self.view.adjustSize()
        self.view.verticalScrollBar().setValue(0)
        self.adjustSize()
        return True

    def _add_section_header(self, title: str, width: int):
        host = QWidget(self)
        host.setFocusPolicy(Qt.NoFocus)
        layout = QHBoxLayout(host)
        layout.setContentsMargins(10, 4, 10, 2)
        layout.addWidget(CaptionLabel(title, host))
        host.setFixedSize(width, _HEADER_HEIGHT)
        self.addWidget(host, selectable=False)
        self._entries.append(None)

    def _add_entry_row(self, entry: SuggestEntry, width: int):
        host = QWidget(self)
        host.setFocusPolicy(Qt.NoFocus)
        layout = QHBoxLayout(host)
        layout.setContentsMargins(10, 0, 6, 0)
        layout.setSpacing(4)
        label = BodyLabel(entry.text, host)
        label.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        reserved = 148 if entry.badge else 70
        label.setFixedWidth(max(60, width - reserved))
        layout.addWidget(label)
        layout.addStretch(1)
        if entry.badge:
            badge_lbl = CaptionLabel(entry.badge, host)
            badge_lbl.setAttribute(Qt.WA_TransparentForMouseEvents, True)
            badge_lbl.setObjectName("suggestSiteBadge")
            badge_lbl.setMaximumWidth(74)
            light_muted = read_templated_qss_tokens(_QSS_PATH, "light")["TEXT_MUTED"]
            dark_muted = read_templated_qss_tokens(_QSS_PATH, "dark")["TEXT_MUTED"]
            badge_lbl.setTextColor(QColor(light_muted), QColor(dark_muted))
            layout.addWidget(badge_lbl)
        if entry.deletable:
            button = TransparentToolButton(FluentIcon.CLOSE, host)
            button.setObjectName("suggestRowDeleteBtn")
            button.setFocusPolicy(Qt.NoFocus)
            button.setCursor(Qt.PointingHandCursor)
            button.setFixedSize(_DELETE_BUTTON_SIZE, _DELETE_BUTTON_SIZE)
            button.setIconSize(QSize(10, 10))
            button.clicked.connect(lambda _=False, e=entry: self.entryRemoved.emit(e))
            layout.addWidget(button)
        host.setFixedSize(width, _ROW_HEIGHT)
        host.setProperty("_suggest_entry", entry)
        host.installEventFilter(self)
        # QAction.triggered(bool) passes the checked flag through onClick;
        # the entry must ride a keyword-only default.
        self.addWidget(host, selectable=True, onClick=lambda _checked=False, e=entry: self._choose(e))
        self._entries.append(entry)

    def _choose_text(self, text: str):
        if self._choosing:
            return
        self._choosing = True
        self.close()
        self.itemChosen.emit(text)

    def _choose(self, entry: SuggestEntry):
        self._choose_text(entry.text)

    # ---- highlight ----

    def current_entry(self):
        row = self.view.currentRow()
        if 0 <= row < len(self._entries):
            return self._entries[row]
        return None

    def first_entry(self):
        for idx, entry in enumerate(self._entries):
            if entry is not None and (self.view.item(idx).flags() & Qt.ItemIsSelectable):
                return idx, entry
        return -1, None

    def move_highlight(self, step: int):
        count = self.view.count()
        row = self.view.currentRow()
        if row < 0:
            row = 0 if step > 0 else count - 1
        else:
            row += step
        while 0 <= row < count and not (self.view.item(row).flags() & Qt.ItemIsSelectable):
            row += step
        if not (0 <= row < count):
            return  # clamp at the first/last selectable row
        self.view.setCurrentRow(row)
        item = self.view.item(row)
        if item is not None:
            self.view.scrollToItem(item)

    def has_highlight(self) -> bool:
        return self.isVisible() and self.active_tab() == "history" and self.current_entry() is not None

    # ---- geometry / show ----

    def _calc_history_view_height(self) -> int:
        count = self.view.count()
        if count == 0:
            return 48
        total_items_h = sum(self.view.item(i).sizeHint().height() for i in range(count))
        vm = self.view.viewportMargins()
        fw = self.view.frameWidth() * 2
        natural_h = total_items_h + vm.top() + vm.bottom() + fw
        return max(1, min(natural_h, _MAX_HISTORY_VIEW_HEIGHT))

    def _resolve_screen(self):
        p = self.lineEdit
        if p is None:
            return QGuiApplication.primaryScreen()
        anchor_center = p.mapToGlobal(p.rect().center())
        return (
            p.screen()
            or QGuiApplication.screenAt(anchor_center)
            or QGuiApplication.primaryScreen()
        )

    def adjustSize(self):
        if not hasattr(self, "_panel"):
            return super().adjustSize()
        pm = self._panel.contentsMargins()
        pivot_h = (
            self.pivot_host.sizeHint().height() + max(1, self._pivot_divider.sizeHint().height())
            if not self.pivot_host.isHidden()
            else 0
        )
        m = self.layout().contentsMargins()
        if self.active_tab() == "presets":
            max_btn_w = max((btn.sizeHint().width() for btn in self._syntax_buttons), default=320)
            syntax_hdr_w = (
                self.syntax_title_label.sizeHint().width()
                + self.syntax_subtitle_label.sizeHint().width()
                + 40
            )
            content_w = max(self.lineEdit.width(), 380, min(520, max(max_btn_w + 36, syntax_hdr_w)))
            if self._preset_bar is not None:
                self._preset_bar.sync_height_for_width(max(120, content_w - 24))
            self.preset_page.setMinimumSize(0, 0)
            self.preset_page.setMaximumSize(16777215, 16777215)
            self.preset_page.setFixedWidth(content_w)
            if self.preset_page.layout() is not None:
                self.preset_page.layout().activate()
            preset_h = max(120, self.preset_page.sizeHint().height())
            panel_w = content_w + pm.left() + pm.right()
            panel_h = preset_h + pivot_h + pm.top() + pm.bottom()
            screen = self._resolve_screen()
            if screen is not None:
                max_panel_h = max(
                    160,
                    screen.availableGeometry().height() - m.top() - m.bottom() - 16,
                )
                panel_h = min(panel_h, max_panel_h)
        else:
            content_w = max(self.view.width(), self.view.minimumWidth(), self.lineEdit.width(), _MIN_POPUP_WIDTH)
            view_h = self._calc_history_view_height()
            self.view.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
            self.view.setMinimumWidth(content_w)
            self.view.setFixedSize(content_w, view_h)
            panel_w = content_w + pm.left() + pm.right()
            panel_h = view_h + pivot_h + pm.top() + pm.bottom()
        self._panel.setFixedSize(panel_w, panel_h)
        self.setFixedSize(panel_w + m.left() + m.right(), panel_h + m.top() + m.bottom())

    def _reposition_clamped(self) -> None:
        p = self.lineEdit
        m = self.layout().contentsMargins()
        x = -self.width() // 2 + m.left() + p.width() // 2
        y_below = p.height() - m.top() + 2
        pd = p.mapToGlobal(QPoint(x, y_below))
        pu = p.mapToGlobal(QPoint(x, 7))
        pos = pd

        screen = self._resolve_screen()
        if screen is not None:
            avail = screen.availableGeometry()
            if pd.y() + self.height() > avail.bottom() + 1:
                above_y = pu.y() - self.height()
                if above_y >= avail.top():
                    pos = QPoint(pu.x(), above_y)
            clamped_x = min(max(pos.x(), avail.left()), max(avail.left(), avail.right() - self.width() + 1))
            clamped_y = min(max(pos.y(), avail.top()), max(avail.top(), avail.bottom() - self.height() + 1))
            pos = QPoint(clamped_x, clamped_y)
        self.move(pos)

    def popup(self):
        """Show the popup under the line edit (mirrors CompleterMenu.popup)."""
        self._choosing = False
        p = self.lineEdit
        if p is not None and (not p.isEnabled() or p.isReadOnly()):
            self.close()
            return
        if self.active_tab() == "history" and not self.view.count():
            return self.close()
        if self.active_tab() == "history":
            # R4(2)：不能用上次 adjustSize() 残留的宽度判断 —— 第一次打开后条件
            # 永不成立。按当前输入框宽度重算最小宽（输入框可在弹层开着时被拉伸）。
            if self.view.minimumWidth() < p.width():
                self.view.setMinimumWidth(p.width())
            m = self.layout().contentsMargins()
            x = -self.width() // 2 + m.left() + p.width() // 2
            y = p.height() - m.top() + 2
            pd = p.mapToGlobal(QPoint(x, y))
            hd = min(
                self.view.heightForAnimation(pd, MenuAnimationType.FADE_IN_DROP_DOWN),
                _MAX_HISTORY_VIEW_HEIGHT,
            )
            pu = p.mapToGlobal(QPoint(x, 7))
            hu = min(
                self.view.heightForAnimation(pu, MenuAnimationType.FADE_IN_PULL_UP),
                _MAX_HISTORY_VIEW_HEIGHT,
            )
            if hd >= hu:
                pos, aniType = pd, MenuAnimationType.FADE_IN_DROP_DOWN
            else:
                pos, aniType = pu, MenuAnimationType.FADE_IN_PULL_UP
            self.view.adjustSize(pos, aniType)
            self.view.setProperty('dropDown', aniType == MenuAnimationType.FADE_IN_DROP_DOWN)
            updateDynamicStyle(self.view)
        self.adjustSize()
        self._reposition_clamped()
        self.show()

    def showEvent(self, e):
        super().showEvent(e)
        self.visibilityChanged.emit(True)

    def hideEvent(self, e):
        self._pressed_row = -1
        super().hideEvent(e)
        self.visibilityChanged.emit(False)

    def mousePressEvent(self, e):
        w = self.childAt(e.pos())
        if w is not None and (w is self._panel or self._panel.isAncestorOf(w)):
            return
        self._hideMenu(True)

    # ---- keyboard ----

    def handle_key_press(self, e: QEvent) -> bool:
        """Consume navigation KeyPress events forwarded from the focused line edit.

        Because the popup uses Qt.ToolTip | Qt.WindowDoesNotAcceptFocus rather
        than Qt.Popup, normal typing and IME stay directly in the line edit and
        only navigation/accept/dismiss keys are handled here.
        Returns True when the key was consumed.
        """
        key = e.key()
        if key == Qt.Key_Escape:
            self.close()
            return True
        if self.active_tab() == "presets":
            return False
        if key in (Qt.Key_Up, Qt.Key_Down):
            self.move_highlight(-1 if key == Qt.Key_Up else 1)
            return True
        if key in (Qt.Key_Tab, Qt.Key_Backtab):
            if self.has_highlight():
                self._choose(self.current_entry())
                return True
            if key == Qt.Key_Tab and self.isVisible() and self.lineEdit.text().strip():
                first_row, first_cand = self.first_entry()
                if first_cand is not None:
                    self.view.setCurrentRow(first_row)
                    self._choose(first_cand)
                    return True
            # No highlight on empty input: fall through to Qt's default focus switch.
            return False
        if key in (Qt.Key_Return, Qt.Key_Enter):
            if self.has_highlight():
                self._choose(self.current_entry())
                return True
            # No highlight: fall through so returnPressed submits.
            return False
        return False

    def _entry_at_viewport_pos(self, pos: QPoint) -> tuple[int, SuggestEntry | None]:
        child = self.view.viewport().childAt(pos)
        while child is not None and child is not self.view.viewport():
            if isinstance(child, QAbstractButton):
                return -1, None
            child = child.parentWidget()
        item = self.view.itemAt(pos)
        if item is None:
            return -1, None
        row = self.view.row(item)
        if 0 <= row < len(self._entries):
            return row, self._entries[row]
        return -1, None

    def eventFilter(self, obj, e: QEvent) -> bool:
        if obj is self._preset_bar and e.type() == QEvent.Show:
            if not self._preset_bar.chip_terms():
                self._preset_bar.setVisible(False)
                self.preset_empty_label.setVisible(True)
                return True
        if obj is self.view.viewport():
            if e.type() == QEvent.MouseButtonPress and e.button() == Qt.LeftButton:
                row, entry = self._entry_at_viewport_pos(e.position().toPoint())
                self._pressed_row = row if entry is not None else -1
            elif e.type() == QEvent.MouseButtonRelease and e.button() == Qt.LeftButton:
                pressed_row = self._pressed_row
                self._pressed_row = -1
                row, entry = self._entry_at_viewport_pos(e.position().toPoint())
                if entry is not None and row == pressed_row and self.isVisible() and not self._choosing:
                    QTimer.singleShot(
                        0,
                        lambda cand=entry: self._choose(cand) if (self.isVisible() and not self._choosing) else None,
                    )
            return super().eventFilter(obj, e)
        if e.type() == QEvent.KeyPress and self.handle_key_press(e):
            return True
        if e.type() == QEvent.MouseButtonRelease and e.button() == Qt.LeftButton:
            entry = obj.property("_suggest_entry")
            if entry is not None and self.isVisible() and obj.rect().contains(e.position().toPoint()):
                self._choose(entry)
                return True
        return super().eventFilter(obj, e)
