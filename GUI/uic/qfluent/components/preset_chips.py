# -*- coding: utf-8 -*-
from __future__ import annotations

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtWidgets import QFrame, QHBoxLayout, QPushButton, QSizePolicy, QWidget
from qfluentwidgets import FlowLayout, FluentIcon as FIF, SingleDirectionScrollArea, TransparentToolButton

from GUI.core.theme import theme_mgr
from GUI.core.theme.qss_template import render_templated_qss_section
from utils import conf, ori_path
from variables import DEFAULT_COMPLETER, SPIDERS

_QSS_PATH = ori_path.joinpath("GUI/core/theme/uiux_shell.qss")
_MAX_VISIBLE_CHIPS = 12


class _PresetChipWidget(QFrame):
    clicked = Signal(str)
    removed = Signal(str)

    def __init__(self, term: str, parent=None):
        super().__init__(parent)
        self.term = term
        self.setObjectName("presetChipItem")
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

    def __init__(self, parent=None, *, max_chips: int = _MAX_VISIBLE_CHIPS, show_pin_button: bool = True):
        super().__init__(parent)
        self.setObjectName("presetChipsBar")
        self._max_chips = max(1, int(max_chips))
        self._site_index = 0
        self._wrap_mode = False
        self._chips: list[_PresetChipWidget] = []

        root = QHBoxLayout(self)
        root.setContentsMargins(2, 0, 2, 0)
        root.setSpacing(4)

        self.scroll_area = SingleDirectionScrollArea(self, orient=Qt.Horizontal)
        self.scroll_area.setObjectName("presetChipsScroll")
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

        self._wrap_host = QWidget(self)
        self._wrap_host.setObjectName("presetChipsViewport")
        self._wrap_layout = FlowLayout(self._wrap_host, needAni=False)
        self._wrap_layout.setContentsMargins(0, 1, 0, 1)
        self._wrap_layout.setHorizontalSpacing(4)
        self._wrap_layout.setVerticalSpacing(4)
        self._wrap_host.setVisible(False)

        self.pin_btn = TransparentToolButton(FIF.PIN, self)
        self.pin_btn.setFixedSize(24, 24)
        self.pin_btn.setIconSize(QSize(14, 14))
        self.pin_btn.clicked.connect(self.pinRequested.emit)
        if not show_pin_button:
            self.pin_btn.setVisible(False)

        root.addWidget(self.scroll_area, 1)
        root.addWidget(self._wrap_host, 1)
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

    @property
    def site_index(self) -> int:
        return self._site_index

    def _compute_wrap_heights(self, available_width: int | None = None) -> tuple[int, int]:
        root_m = self.layout().contentsMargins()
        bar_w = int(available_width) if (available_width is not None and available_width > 0) else (
            self.width() if self.width() > 0 else 340
        )
        pin_w = (self.pin_btn.sizeHint().width() + self.layout().spacing()) if self.pin_btn.isVisible() else 0
        host_w = max(80, bar_w - root_m.left() - root_m.right() - pin_w)
        if self._chips:
            self._wrap_layout.invalidate()
            content_h = max(28, self._wrap_layout.heightForWidth(host_w))
        else:
            content_h = 28
        bar_h = max(30, content_h + root_m.top() + root_m.bottom())
        return content_h, bar_h

    def sync_height_for_width(self, available_width: int | None = None) -> int:
        if not self._wrap_mode:
            return 30
        content_h, bar_h = self._compute_wrap_heights(available_width)
        self._wrap_host.setMinimumHeight(content_h)
        if self.minimumHeight() != bar_h or self.maximumHeight() != bar_h:
            self.setFixedHeight(bar_h)
        return bar_h

    def hasHeightForWidth(self) -> bool:
        return self._wrap_mode

    def heightForWidth(self, width: int) -> int:
        if not self._wrap_mode:
            return 30
        return self._compute_wrap_heights(width)[1]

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
        if wrap:
            for chip in self._chips:
                self.chips_layout.removeWidget(chip)
                chip.setParent(self._wrap_host)
                self._wrap_layout.addWidget(chip)
                chip.show()
            self.scroll_area.setVisible(False)
            self._wrap_host.setVisible(True)
            self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
            self.sync_height_for_width()
        else:
            for chip in self._chips:
                self._wrap_layout.removeWidget(chip)
                chip.setParent(self.chips_host)
                self.chips_layout.insertWidget(self.chips_layout.count() - 1, chip)
                chip.show()
            self._wrap_host.setVisible(False)
            self.scroll_area.setVisible(True)
            self.setFixedHeight(30)

    def chip_terms(self) -> list[str]:
        return [chip.term for chip in self._chips]

    def set_site_presets(self, site_index: int, presets: list[str] | None = None) -> None:
        self._site_index = int(site_index or 0)
        self._clear_chips()
        if self._site_index <= 0 or self._site_index not in SPIDERS:
            self.setVisible(False)
            return
        if presets is None:
            raw = conf.completer[self._site_index] if self._site_index in conf.completer else DEFAULT_COMPLETER.get(self._site_index, [])
            terms = [str(item).strip() for item in raw if str(item).strip()]
        else:
            terms = [str(item).strip() for item in presets if str(item).strip()]
        seen: set[str] = set()
        host = self._wrap_host if self._wrap_mode else self.chips_host
        for term in terms:
            if term in seen:
                continue
            seen.add(term)
            chip = _PresetChipWidget(term, host)
            chip.clicked.connect(self.chipClicked.emit)
            chip.removed.connect(self.chipRemoved.emit)
            if self._wrap_mode:
                self._wrap_layout.addWidget(chip)
                chip.show()
            else:
                self.chips_layout.insertWidget(self.chips_layout.count() - 1, chip)
            self._chips.append(chip)
            if len(self._chips) >= self._max_chips:
                break
        if self._wrap_mode:
            self.sync_height_for_width()
        self.setVisible(True)

    def _clear_chips(self) -> None:
        for chip in self._chips:
            self._wrap_layout.removeWidget(chip)
            self.chips_layout.removeWidget(chip)
            chip.hide()
            chip.setParent(None)
            chip.deleteLater()
        self._chips.clear()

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
