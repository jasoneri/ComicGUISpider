# -*- coding: utf-8 -*-
"""Read-only Fluent keyboard shortcut & quick-tips cheatsheet triggered by ``?`` / ``Ctrl+/``."""
from __future__ import annotations

import typing as t
from dataclasses import dataclass

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractSpinBox,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QSizePolicy,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    FluentIcon as FIF,
    IconWidget,
    StrongBodyLabel,
    SubtitleLabel,
    TransparentToolButton,
    isDarkTheme,
    themeColor,
)
from shiboken6 import isValid

from assets import res as ori_res
from GUI.uic.qfluent.components.in_window_dialog import InWindowModalLayer


@dataclass(frozen=True)
class ShortcutEntry:
    """One shortcut or interaction row with keycap labels and description."""

    keys: tuple[str, ...]
    description: str


@dataclass(frozen=True)
class ShortcutSection:
    """Grouped shortcuts for one CGS workspace context."""

    title: str
    entries: tuple[ShortcutEntry, ...]


def is_editable_focus_widget(widget: QWidget | None) -> bool:
    """Return True when ``widget`` accepts text input so single-key ``?`` must not fire."""
    cur = widget
    depth = 0
    while cur is not None and depth < 6:
        cls_name = type(cur).__name__
        if "WebEngine" in cls_name or "RenderWidgetHost" in cls_name:
            return True
        if isinstance(cur, (QLineEdit, QTextEdit, QPlainTextEdit)):
            return not cur.isReadOnly()
        if isinstance(cur, QAbstractSpinBox):
            return not cur.isReadOnly()
        if isinstance(cur, QComboBox) and cur.isEditable():
            return True
        cur = cur.parentWidget()
        depth += 1
    return False


def default_cgs_shortcut_sections() -> tuple[ShortcutSection, ...]:
    """Build CGS's source-verified shortcuts, gestures, and quick-input tips."""
    tr = ori_res.GUI.Shortcuts
    right_click = str(tr.key_right_click)
    left_drag = str(tr.key_left_drag)
    return (
        ShortcutSection(
            title=str(tr.group_main),
            entries=(
                ShortcutEntry(("Enter",), str(tr.main_search_enter)),
                ShortcutEntry(("Space", right_click), str(tr.main_search_menu)),
                ShortcutEntry(("Ctrl+,", "Ctrl+."), str(tr.main_turn_page)),
                ShortcutEntry((right_click,), str(tr.main_log_add_preset)),
                ShortcutEntry(("dc:",), str(tr.main_share_code)),
            ),
        ),
        ShortcutSection(
            title=str(tr.group_preview),
            entries=(
                ShortcutEntry((left_drag,), str(tr.preview_drag_select)),
                ShortcutEntry((right_click,), str(tr.preview_context_menu)),
                ShortcutEntry(("F12",), str(tr.preview_devtools)),
                ShortcutEntry(("Esc",), str(tr.global_close_modal)),
                ShortcutEntry(("?", "Ctrl+/"), str(tr.global_cheatsheet)),
            ),
        ),
    )


class ShortcutCheatsheetDialog(InWindowModalLayer):
    """Fluent read-only keyboard shortcut & quick-tips cheatsheet overlay."""

    _TWO_COL_MIN_PARENT_WIDTH = 700

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        sections: t.Sequence[ShortcutSection] | None = None,
    ):
        super().__init__(parent)
        self.setObjectName("CgsShortcutCheatsheet")
        self._sections = tuple(sections) if sections is not None else default_cgs_shortcut_sections()
        self._build_content(parent)
        self._apply_theme()
        self.setClosableOnMaskClicked(True)
        self._install_toggle_shortcuts()

    def _build_content(self, parent: QWidget | None) -> None:
        tr = ori_res.GUI.Shortcuts
        self.buttonGroup.hide()
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self._hBoxLayout.setContentsMargins(16, 10, 16, 10)
        self.viewLayout.setContentsMargins(16, 12, 16, 10)
        self.viewLayout.setSpacing(8)

        use_two_cols = len(self._sections) >= 2 and (
            parent is None or parent.width() >= self._TWO_COL_MIN_PARENT_WIDTH
        )
        if use_two_cols:
            self.widget.setMinimumWidth(676)
            self.widget.setMaximumWidth(760)
        else:
            self.widget.setMinimumWidth(460)
            self.widget.setMaximumWidth(560)

        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 2)
        header.setSpacing(8)
        icon = IconWidget(FIF.COMMAND_PROMPT, self.widget)
        icon.setFixedSize(16, 16)
        self.title_label = SubtitleLabel(str(tr.dialog_title), self.widget)
        self.title_label.setObjectName("CgsShortcutTitle")
        self.close_btn = TransparentToolButton(FIF.CLOSE, self.widget)
        self.close_btn.setObjectName("CgsShortcutCloseBtn")
        self.close_btn.setFixedSize(26, 26)
        self.close_btn.setIconSize(QSize(11, 11))
        self.close_btn.clicked.connect(self.accept)
        header.addWidget(icon, 0, Qt.AlignmentFlag.AlignVCenter)
        header.addWidget(self.title_label, 1, Qt.AlignmentFlag.AlignVCenter)
        header.addWidget(self.close_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        self.viewLayout.addLayout(header)

        if use_two_cols:
            cards_layout = QHBoxLayout()
            cards_layout.setContentsMargins(0, 0, 0, 0)
            cards_layout.setSpacing(10)
            for section in self._sections:
                cards_layout.addWidget(self._build_section_card(section), 1)
            self.viewLayout.addLayout(cards_layout)
        else:
            for section in self._sections:
                self.viewLayout.addWidget(self._build_section_card(section))

        self.footer_note = CaptionLabel(str(tr.footer_hint), self.widget)
        self.footer_note.setObjectName("CgsShortcutFooter")
        self.footer_note.setWordWrap(True)
        self.viewLayout.addWidget(self.footer_note)

    def _build_section_card(self, section: ShortcutSection) -> QFrame:
        card = QFrame(self.widget)
        card.setObjectName("CgsShortcutSection")
        sec_layout = QVBoxLayout(card)
        sec_layout.setContentsMargins(11, 7, 11, 7)
        sec_layout.setSpacing(3)

        sec_title = StrongBodyLabel(section.title, card)
        sec_title.setObjectName("CgsShortcutSectionTitle")
        sec_layout.addWidget(sec_title)

        for entry in section.entries:
            row = QHBoxLayout()
            row.setContentsMargins(0, 1, 0, 1)
            row.setSpacing(8)

            desc = BodyLabel(entry.description, card)
            desc.setObjectName("CgsShortcutDesc")
            desc.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
            row.addWidget(desc, 1, Qt.AlignmentFlag.AlignVCenter)

            keys_row = QHBoxLayout()
            keys_row.setContentsMargins(0, 0, 0, 0)
            keys_row.setSpacing(4)
            for idx, key_text in enumerate(entry.keys):
                if idx > 0:
                    sep = CaptionLabel("/", card)
                    sep.setObjectName("CgsShortcutSep")
                    keys_row.addWidget(sep, 0, Qt.AlignmentFlag.AlignVCenter)
                cap = QLabel(key_text, card)
                cap.setObjectName("CgsShortcutKeycap")
                cap.setAlignment(Qt.AlignmentFlag.AlignCenter)
                cap.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
                keys_row.addWidget(cap, 0, Qt.AlignmentFlag.AlignVCenter)
            row.addLayout(keys_row)
            sec_layout.addLayout(row)

        sec_layout.addStretch(1)
        return card

    def _install_toggle_shortcuts(self) -> None:
        ctx = Qt.ShortcutContext.WidgetWithChildrenShortcut
        self._toggle_shortcuts = []
        for seq in ("?", "Ctrl+/"):
            sc = QShortcut(QKeySequence(seq), self)
            sc.setContext(ctx)
            sc.activated.connect(self.accept)
            self._toggle_shortcuts.append(sc)

    def _apply_theme(self, _theme=None) -> None:
        if self._theme_unsubscribed or not isValid(self) or not isValid(self.widget):
            return
        dark = isDarkTheme()
        accent = themeColor()
        accent_hex = accent.lighter(135).name() if dark else accent.darker(115).name()
        title_text = "#f3f4f6" if dark else "#111827"
        sec_bg = "rgba(255, 255, 255, 0.045)" if dark else "rgba(15, 23, 42, 0.035)"
        sec_border = "rgba(255, 255, 255, 0.085)" if dark else "rgba(15, 23, 42, 0.085)"
        cap_bg = "#32353d" if dark else "#ffffff"
        cap_border = "rgba(255, 255, 255, 0.18)" if dark else "rgba(15, 23, 42, 0.18)"
        cap_bottom = "rgba(255, 255, 255, 0.28)" if dark else "rgba(15, 23, 42, 0.26)"
        cap_text = "#f3f4f6" if dark else "#1f2937"
        desc_text = "#d6d9e0" if dark else "#374151"
        muted = "rgba(255, 255, 255, 0.58)" if dark else "rgba(15, 23, 42, 0.58)"

        self.widget.setStyleSheet(
            f"""
            QLabel#CgsShortcutTitle {{
                color: {title_text};
                font-size: 16px;
                font-weight: 600;
            }}
            QFrame#CgsShortcutSection {{
                background: {sec_bg};
                border: 1px solid {sec_border};
                border-radius: 9px;
            }}
            QLabel#CgsShortcutSectionTitle {{
                color: {accent_hex};
                font-size: 12px;
                font-weight: 600;
            }}
            QLabel#CgsShortcutDesc {{
                color: {desc_text};
                font-size: 12px;
            }}
            QLabel#CgsShortcutSep {{
                color: {muted};
                font-size: 11px;
            }}
            QLabel#CgsShortcutKeycap {{
                background: {cap_bg};
                color: {cap_text};
                border: 1px solid {cap_border};
                border-bottom: 2px solid {cap_bottom};
                border-radius: 5px;
                padding: 1px 6px;
                font-size: 11px;
                font-weight: 600;
                min-height: 16px;
            }}
            QLabel#CgsShortcutFooter {{
                color: {muted};
                font-size: 11px;
            }}
            """
        )
