# -*- coding: utf-8 -*-
from __future__ import annotations

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtWidgets import QFrame, QHBoxLayout, QPushButton, QSizePolicy, QVBoxLayout, QWidget
from qfluentwidgets import FluentIcon as FIF, SingleDirectionScrollArea, TransparentToolButton

from GUI.core.theme import theme_mgr
from GUI.core.theme.qss_template import render_templated_qss_section
from utils import conf, ori_path
from variables import DEFAULT_COMPLETER, SPIDERS

_QSS_PATH = ori_path.joinpath("GUI/core/theme/uiux_shell.qss")
_MAX_VISIBLE_CHIPS = 24
_MAX_WRAP_ROWS = 2
_WRAP_H_GAP = 4
_WRAP_V_GAP = 4
_WRAP_V_MARGIN = 1
_WRAP_DEFAULT_ROW_H = 28
_WRAP_SCROLLBAR_CLEARANCE = 10
_WRAP_RIGHT_PAD = 4


class _PresetChipWidget(QFrame):
    clicked = Signal(str)
    removed = Signal(str)

    def __init__(self, term: str, parent=None):
        super().__init__(parent)
        self.term = term
        self.setObjectName("presetChipItem")
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(2, 1, 3, 1)
        layout.setSpacing(0)

        self.label_btn = QPushButton(term, self)
        self.label_btn.setObjectName("presetChipLabelBtn")
        self.label_btn.setCursor(Qt.PointingHandCursor)
        self.label_btn.setCheckable(False)
        self.label_btn.setFocusPolicy(Qt.NoFocus)
        self.label_btn.setFixedHeight(24)
        self.label_btn.setSizePolicy(QSizePolicy.Minimum, QSizePolicy.Fixed)
        self.label_btn.clicked.connect(lambda _checked=False: self.clicked.emit(self.term))

        self.remove_btn = TransparentToolButton(FIF.CLOSE, self)
        self.remove_btn.setFocusPolicy(Qt.NoFocus)
        self.remove_btn.setFixedSize(18, 18)
        self.remove_btn.setIconSize(QSize(9, 9))
        self.remove_btn.clicked.connect(lambda _checked=False: self.removed.emit(self.term))

        layout.addWidget(self.label_btn)
        layout.addWidget(self.remove_btn)


class PresetChipsBar(QWidget):
    chipClicked = Signal(str)
    chipRemoved = Signal(str)
    pinRequested = Signal()

    def __init__(self, parent=None, *, max_chips: int | None = None, show_pin_button: bool = True):
        super().__init__(parent)
        self.setObjectName("presetChipsBar")
        self._max_chips: int | None = max(1, int(max_chips)) if max_chips is not None else None
        self._site_index = 0
        self._wrap_mode = False
        self._chips: list[_PresetChipWidget] = []
        self._last_wrap_plan: tuple[tuple[int, ...], tuple[int, ...]] | None = None

        root = QHBoxLayout(self)
        root.setContentsMargins(2, 0, 2, 0)
        root.setSpacing(4)

        self.scroll_area = SingleDirectionScrollArea(self, orient=Qt.Horizontal)
        self.scroll_area.setObjectName("presetChipsScroll")
        self.scroll_area.viewport().setObjectName("presetChipsViewport")
        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.setFrameShape(QFrame.NoFrame)
        self.scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.scroll_area.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.scroll_area.setFixedHeight(30)

        self.chips_host = QWidget(self.scroll_area)
        self.chips_host.setObjectName("presetChipsViewport")
        self.chips_layout = QHBoxLayout(self.chips_host)
        self.chips_layout.setContentsMargins(0, 1, 0, 1)
        self.chips_layout.setSpacing(4)
        self.chips_layout.addStretch(1)
        self.scroll_area.setWidget(self.chips_host)

        self._wrap_scroll = SingleDirectionScrollArea(self, orient=Qt.Horizontal)
        self._wrap_scroll.setObjectName("presetChipsScroll")
        self._wrap_scroll.viewport().setObjectName("presetChipsViewport")
        self._wrap_scroll.setWidgetResizable(False)
        self._wrap_scroll.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        self._wrap_scroll.setFrameShape(QFrame.NoFrame)
        self._wrap_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self._wrap_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._wrap_scroll.setVisible(False)

        self._wrap_host = QWidget(self._wrap_scroll)
        self._wrap_host.setObjectName("presetChipsViewport")
        self._wrap_vbox = QVBoxLayout(self._wrap_host)
        self._wrap_vbox.setContentsMargins(0, _WRAP_V_MARGIN, 0, _WRAP_V_MARGIN)
        self._wrap_vbox.setSpacing(_WRAP_V_GAP)
        self._wrap_vbox.setAlignment(Qt.AlignLeft | Qt.AlignTop)

        self._wrap_row1 = QWidget(self._wrap_host)
        self._wrap_row1.setObjectName("presetChipsViewport")
        self._wrap_row1_layout = QHBoxLayout(self._wrap_row1)
        self._wrap_row1_layout.setContentsMargins(0, 0, 0, 0)
        self._wrap_row1_layout.setSpacing(_WRAP_H_GAP)
        self._wrap_row1_layout.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)

        self._wrap_row2 = QWidget(self._wrap_host)
        self._wrap_row2.setObjectName("presetChipsViewport")
        self._wrap_row2_layout = QHBoxLayout(self._wrap_row2)
        self._wrap_row2_layout.setContentsMargins(0, 0, 0, 0)
        self._wrap_row2_layout.setSpacing(_WRAP_H_GAP)
        self._wrap_row2_layout.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        self._wrap_row2.setVisible(False)

        self._wrap_vbox.addWidget(self._wrap_row1)
        self._wrap_vbox.addWidget(self._wrap_row2)
        self._wrap_scroll.setWidget(self._wrap_host)

        self.pin_btn = TransparentToolButton(FIF.PIN, self)
        self.pin_btn.setFixedSize(24, 24)
        self.pin_btn.setIconSize(QSize(14, 14))
        self.pin_btn.clicked.connect(self.pinRequested.emit)
        if not show_pin_button:
            self.pin_btn.setVisible(False)

        root.addWidget(self.scroll_area, 1)
        root.addWidget(self._wrap_scroll, 1)
        root.addWidget(self.pin_btn, 0, Qt.AlignVCenter)

        self.setFixedHeight(30)
        self.setVisible(False)
        _theme_cb = self._apply_theme
        self._apply_theme()
        theme_mgr.subscribe(_theme_cb)
        self.destroyed.connect(lambda cb=_theme_cb: theme_mgr.unsubscribe(cb))

    def _apply_theme(self, _theme=None) -> None:
        theme_name = "dark" if theme_mgr.is_dark else "light"
        self.setStyleSheet(render_templated_qss_section(_QSS_PATH, theme_name, "preset_chips"))
        self._wrap_scroll.hScrollBar.update()

    @property
    def site_index(self) -> int:
        return self._site_index

    @staticmethod
    def _row_width(widths: list[int], indices: list[int], h_gap: int) -> int:
        if not indices:
            return 0
        return sum(widths[i] for i in indices) + h_gap * (len(indices) - 1)

    @classmethod
    def _pack_wrap_rows(
        cls,
        widths: list[int],
        viewport_w: int,
        h_gap: int = _WRAP_H_GAP,
    ) -> tuple[list[int], list[int], int, bool]:
        n = len(widths)
        if n == 0:
            return [], [], 0, False

        total_1row = sum(widths) + h_gap * (n - 1)
        if total_1row <= viewport_w:
            return list(range(n)), [], total_1row, False

        if n == 1:
            return [0], [], widths[0], widths[0] > viewport_w

        # Try 2 rows without horizontal overflow (greedy Row 1 fill).
        row1: list[int] = []
        row1_w = 0
        split_idx = 0
        for i, w in enumerate(widths):
            added = w if not row1 else (h_gap + w)
            if row1 and row1_w + added > viewport_w:
                break
            row1.append(i)
            row1_w += added
            split_idx = i + 1
        row2 = list(range(split_idx, n))
        row2_w = cls._row_width(widths, row2, h_gap)
        if row1_w <= viewport_w and row2_w <= viewport_w:
            return row1, row2, max(row1_w, row2_w), False

        # Exceeds 2 rows at viewport_w -> balance across 2 rows preserving reading order,
        # minimizing max(row1_w, row2_w) (tie-break: slightly fuller top row).
        prefix_w = [0] * (n + 1)
        for i, w in enumerate(widths):
            prefix_w[i + 1] = prefix_w[i] + w + (h_gap if i > 0 else 0)

        suffix_w = [0] * (n + 1)
        for k in range(n - 1, -1, -1):
            suffix_w[k] = widths[k] + (h_gap + suffix_w[k + 1] if k < n - 1 else 0)

        best_k = 1
        best_key = (
            max(prefix_w[1], suffix_w[1]),
            abs(prefix_w[1] - suffix_w[1]),
            0 if prefix_w[1] >= suffix_w[1] else 1,
        )
        for k in range(2, n):
            w1 = prefix_w[k]
            w2 = suffix_w[k]
            key = (max(w1, w2), abs(w1 - w2), 0 if w1 >= w2 else 1)
            if key < best_key:
                best_key = key
                best_k = k

        bal_row1 = list(range(best_k))
        bal_row2 = list(range(best_k, n))
        max_w = max(prefix_w[best_k], suffix_w[best_k])
        return bal_row1, bal_row2, max_w, max_w > viewport_w

    def _chip_metrics(self) -> tuple[list[int], int]:
        widths: list[int] = []
        row_h = _WRAP_DEFAULT_ROW_H
        for chip in self._chips:
            hint = chip.sizeHint()
            widths.append(max(24, hint.width()))
            row_h = max(row_h, hint.height())
        return widths, row_h

    def _resolve_wrap_host_width(self, available_width: int | None = None) -> tuple[int, int]:
        root_m = self.layout().contentsMargins()
        bar_w = int(available_width) if (available_width is not None and available_width > 0) else (
            self.width() if self.width() > 0 else 340
        )
        pin_w = (self.pin_btn.sizeHint().width() + self.layout().spacing()) if self.pin_btn.isVisible() else 0
        host_w = max(80, bar_w - root_m.left() - root_m.right() - pin_w)
        return host_w, root_m.top() + root_m.bottom()

    def _compute_wrap_plan(
        self,
        available_width: int | None = None,
    ) -> tuple[list[int], list[int], int, int, int, int, int, bool]:
        host_w, root_v_margins = self._resolve_wrap_host_width(available_width)
        widths, row_h = self._chip_metrics()
        row1_idx, row2_idx, max_row_w, overflow = self._pack_wrap_rows(widths, host_w, _WRAP_H_GAP)
        row_count = _MAX_WRAP_ROWS if row2_idx else 1
        rows_h = row_count * row_h + (_WRAP_V_GAP if row_count == _MAX_WRAP_ROWS else 0) + 2 * _WRAP_V_MARGIN
        scroll_h = rows_h + (_WRAP_SCROLLBAR_CLEARANCE if overflow else 0)
        bar_h = max(30, scroll_h + root_v_margins)
        content_w = (max_row_w + _WRAP_RIGHT_PAD) if overflow else max(1, max_row_w)
        return row1_idx, row2_idx, row_h, content_w, rows_h, scroll_h, bar_h, overflow

    @staticmethod
    def _drain_layout(layout: QHBoxLayout) -> None:
        while layout.count():
            layout.takeAt(0)

    def _layout_wrap_rows(self, available_width: int | None = None) -> int:
        row1_idx, row2_idx, row_h, content_w, rows_h, scroll_h, bar_h, overflow = self._compute_wrap_plan(
            available_width
        )
        plan_sig = (
            tuple(id(self._chips[i]) for i in row1_idx),
            tuple(id(self._chips[i]) for i in row2_idx),
        )
        if plan_sig != self._last_wrap_plan:
            self._drain_layout(self._wrap_row1_layout)
            self._drain_layout(self._wrap_row2_layout)
            for idx in row1_idx:
                chip = self._chips[idx]
                if chip.parent() is not self._wrap_row1:
                    chip.setParent(self._wrap_row1)
                self._wrap_row1_layout.addWidget(chip)
                chip.show()
            for idx in row2_idx:
                chip = self._chips[idx]
                if chip.parent() is not self._wrap_row2:
                    chip.setParent(self._wrap_row2)
                self._wrap_row2_layout.addWidget(chip)
                chip.show()
            self._last_wrap_plan = plan_sig

        self._wrap_row1.setFixedHeight(row_h)
        has_row2 = bool(row2_idx)
        self._wrap_row2.setVisible(has_row2)
        if has_row2:
            self._wrap_row2.setFixedHeight(row_h)

        if self._wrap_host.width() != content_w or self._wrap_host.height() != rows_h:
            self._wrap_host.setFixedSize(content_w, rows_h)
        if self._wrap_scroll.minimumHeight() != scroll_h or self._wrap_scroll.maximumHeight() != scroll_h:
            self._wrap_scroll.setFixedHeight(scroll_h)
        if not overflow:
            self._wrap_scroll.horizontalScrollBar().setValue(0)
            self._wrap_scroll.hScrollBar.resetValue(0)
        if self.minimumHeight() != bar_h or self.maximumHeight() != bar_h:
            self.setFixedHeight(bar_h)
        return bar_h

    def sync_height_for_width(self, available_width: int | None = None) -> int:
        if not self._wrap_mode:
            return 30
        return self._layout_wrap_rows(available_width)

    def hasHeightForWidth(self) -> bool:
        return self._wrap_mode

    def heightForWidth(self, width: int) -> int:
        if not self._wrap_mode:
            return 30
        return self._compute_wrap_plan(width)[6]

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if self._wrap_mode:
            self.sync_height_for_width(event.size().width())

    def set_wrap_mode(self, wrap: bool) -> None:
        wrap = bool(wrap)
        if wrap == self._wrap_mode:
            if wrap:
                self.sync_height_for_width()
            return
        self._wrap_mode = wrap
        self._last_wrap_plan = None
        if wrap:
            for chip in self._chips:
                self.chips_layout.removeWidget(chip)
            self.scroll_area.setVisible(False)
            self._wrap_scroll.setVisible(True)
            self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
            self.sync_height_for_width()
        else:
            self._drain_layout(self._wrap_row1_layout)
            self._drain_layout(self._wrap_row2_layout)
            for chip in self._chips:
                chip.setParent(self.chips_host)
                self.chips_layout.insertWidget(self.chips_layout.count() - 1, chip)
                chip.show()
            self._wrap_scroll.setVisible(False)
            self.scroll_area.setVisible(True)
            self.setFixedHeight(30)

    def chip_terms(self) -> list[str]:
        return [chip.term for chip in self._chips]

    def set_site_presets(self, site_index: int, presets: list[str] | None = None) -> None:
        new_site_index = int(site_index or 0)
        site_changed = new_site_index != self._site_index
        self._site_index = new_site_index
        self._clear_chips()
        if self._site_index <= 0 or self._site_index not in SPIDERS:
            self.setVisible(False)
            return
        if presets is None:
            raw = conf.completer[self._site_index] if self._site_index in conf.completer else DEFAULT_COMPLETER.get(self._site_index, [])
            terms = [str(item).strip() for item in raw if str(item).strip()]
        else:
            terms = [str(item).strip() for item in presets if str(item).strip()]
        limit = self._max_chips if self._max_chips is not None else (None if self._wrap_mode else _MAX_VISIBLE_CHIPS)
        seen: set[str] = set()
        host = self._wrap_row1 if self._wrap_mode else self.chips_host
        for term in terms:
            if term in seen:
                continue
            seen.add(term)
            chip = _PresetChipWidget(term, host)
            chip.clicked.connect(self.chipClicked.emit)
            chip.removed.connect(self.chipRemoved.emit)
            if not self._wrap_mode:
                self.chips_layout.insertWidget(self.chips_layout.count() - 1, chip)
            self._chips.append(chip)
            if limit is not None and len(self._chips) >= limit:
                break
        if self._wrap_mode:
            if site_changed:
                self._wrap_scroll.horizontalScrollBar().setValue(0)
                self._wrap_scroll.hScrollBar.resetValue(0)
            self.sync_height_for_width()
        self.setVisible(True)

    def _clear_chips(self) -> None:
        self._drain_layout(self._wrap_row1_layout)
        self._drain_layout(self._wrap_row2_layout)
        for chip in self._chips:
            self.chips_layout.removeWidget(chip)
            chip.hide()
            chip.setParent(None)
            chip.deleteLater()
        self._chips.clear()
        self._last_wrap_plan = None

    @staticmethod
    def remove_site_preset(site_index: int, term: str) -> list[str]:
        idx = int(site_index or 0)
        if idx <= 0:
            return []
        current = list(conf.completer[idx]) if idx in conf.completer else list(DEFAULT_COMPLETER.get(idx, []))
        updated = [item for item in current if item != term]
        conf.completer[idx] = updated
        conf.update()
        return updated

    @staticmethod
    def pin_site_preset(site_index: int, term: str) -> list[str]:
        idx = int(site_index or 0)
        text = str(term or "").strip()
        if idx <= 0 or not text:
            return []
        current = list(conf.completer[idx]) if idx in conf.completer else list(DEFAULT_COMPLETER.get(idx, []))
        if text in current:
            current.remove(text)
        current.insert(0, text)
        conf.completer[idx] = current
        conf.update()
        return current
