# -*- coding: utf-8 -*-
from __future__ import annotations

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QApplication, QFrame, QHBoxLayout, QSizePolicy, QVBoxLayout, QWidget
from qfluentwidgets import (
    CaptionLabel, FluentIcon as FIF, FlyoutViewBase, PillPushButton, SingleDirectionScrollArea, TransparentPushButton,
)

from GUI.core.theme import theme_mgr
from GUI.core.theme.qss_template import read_templated_qss_tokens, render_templated_qss_section
from utils import conf, ori_path
from utils.cookie_manager import (
    CookieDiagnosis, diagnose_cookies, format_cookies_for_edit, mask_cookie_value, parse_cookies_text,
)

_QSS_PATH = ori_path.joinpath("GUI/core/theme/uiux_shell.qss")

_TONE_TOKEN_MAP = {
    "ok": ("OK_TEXT", True),
    "warn": ("WARN_TEXT", True),
    "muted": ("TEXT_MUTED", False),
}


def _apply_cookie_caption_tone(label: CaptionLabel, tone: str) -> None:
    token_key, is_bold = _TONE_TOKEN_MAP.get(tone, _TONE_TOKEN_MAP["muted"])
    light_color = read_templated_qss_tokens(_QSS_PATH, "light")[token_key]
    dark_color = read_templated_qss_tokens(_QSS_PATH, "dark")[token_key]
    font = label.font()
    font.setBold(is_bold)
    label.setFont(font)
    label.setTextColor(QColor(light_color), QColor(dark_color))


def _t(zh: str, en: str) -> str:
    return en if getattr(conf, "lang", "zh_CN") == "en_US" else zh


class CookieCardWidget(QFrame):
    cookiesImported = Signal(dict)
    fieldCopied = Signal(str)

    def __init__(self, parent=None, *, on_import_text=None):
        super().__init__(parent)
        self.setObjectName("cookieCardWidget")
        self._site = ""
        self._cookies: dict[str, str] = {}
        self._diagnosis: CookieDiagnosis | None = None
        self._on_import_text = on_import_text
        self._field_buttons: list[PillPushButton] = []
        self._page_offset = 0

        self.setMinimumWidth(260)
        self.setMaximumWidth(316)
        self.setMinimumHeight(0)
        self.setMaximumHeight(98)
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)

        root = QVBoxLayout(self)
        root.setContentsMargins(8, 4, 8, 4)
        root.setSpacing(2)

        top_row = QHBoxLayout()
        top_row.setContentsMargins(0, 0, 0, 0)
        top_row.setSpacing(4)

        self.status_label = CaptionLabel(_t("未配置", "Not configured"), self)
        self.status_label.setObjectName("cookieCardStatusMuted")
        self.status_label.setWordWrap(False)
        _apply_cookie_caption_tone(self.status_label, "muted")

        self.import_btn = TransparentPushButton(FIF.PASTE, _t("剪贴板导入", "Import Clipboard"), self)
        self.import_btn.setFixedHeight(24)
        self.import_btn.setIconSize(QSize(12, 12))
        self.import_btn.clicked.connect(self.import_from_clipboard)

        top_row.addWidget(self.status_label, 1)
        top_row.addWidget(self.import_btn, 0)
        root.addLayout(top_row)

        self.fields_scroll = SingleDirectionScrollArea(self, orient=Qt.Horizontal)
        self.fields_scroll.setWidgetResizable(True)
        self.fields_scroll.setFrameShape(QFrame.NoFrame)
        self.fields_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.fields_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.fields_scroll.setFixedHeight(30)

        self.fields_host = QWidget(self.fields_scroll)
        self.fields_layout = QHBoxLayout(self.fields_host)
        self.fields_layout.setContentsMargins(0, 0, 0, 0)
        self.fields_layout.setSpacing(4)
        self.fields_layout.addStretch(1)
        self.fields_scroll.setWidget(self.fields_host)
        root.addWidget(self.fields_scroll)

        self.feedback_label = CaptionLabel(_t("点击字段复制值", "Click a field to copy"), self)
        self.feedback_label.setObjectName("cookieCardStatusMuted")
        _apply_cookie_caption_tone(self.feedback_label, "muted")
        root.addWidget(self.feedback_label)

        _theme_cb = self._apply_theme
        self._apply_theme()
        theme_mgr.subscribe(_theme_cb)
        self.destroyed.connect(lambda cb=_theme_cb: theme_mgr.unsubscribe(cb))

    @property
    def diagnosis(self) -> CookieDiagnosis | None:
        return self._diagnosis

    def _apply_theme(self, _theme=None) -> None:
        theme_name = "dark" if theme_mgr.is_dark else "light"
        self.setStyleSheet(render_templated_qss_section(_QSS_PATH, theme_name, "cookie_card"))

    def set_raw_text(self, site: str, raw_text: str) -> CookieDiagnosis:
        text = str(raw_text or "").strip()
        if not text:
            return self.set_cookies(site, {})
        try:
            parsed = parse_cookies_text(text)
        except ValueError:
            self._site = str(site or "").strip().lower()
            self._cookies = {}
            self._diagnosis = diagnose_cookies(self._site, {})
            self._clear_field_buttons()
            self._set_status(_t("格式待修正", "Invalid format"), "warn")
            self.feedback_label.setText(_t("支持 k=v; / JSON / Netscape", "Supports k=v; / JSON / Netscape"))
            return self._diagnosis
        return self.set_cookies(site, parsed)

    def set_cookies(self, site: str, cookies: dict[str, str]) -> CookieDiagnosis:
        self._site = str(site or "").strip().lower()
        self._cookies = dict(cookies or {})
        self._page_offset = 0
        self._diagnosis = diagnose_cookies(self._site, self._cookies)
        if self._diagnosis.status == "ok":
            self._set_status(self._diagnosis.summary, "ok")
        elif self._diagnosis.status == "missing":
            self._set_status(self._diagnosis.summary, "warn")
        else:
            self._set_status(self._diagnosis.summary, "muted")
        self._rebuild_fields()
        return self._diagnosis

    def _set_status(self, text: str, tone: str) -> None:
        obj_map = {
            "ok": "cookieCardStatusOk",
            "warn": "cookieCardStatusWarn",
            "muted": "cookieCardStatusMuted",
        }
        self.status_label.setObjectName(obj_map.get(tone, "cookieCardStatusMuted"))
        self.status_label.setText(text)
        _apply_cookie_caption_tone(self.status_label, tone)
        self._apply_theme()

    def _clear_field_buttons(self) -> None:
        for btn in self._field_buttons:
            self.fields_layout.removeWidget(btn)
            btn.setParent(None)
            btn.deleteLater()
        self._field_buttons.clear()

    @staticmethod
    def _compact_pill_text(key: str, raw_val: str) -> str:
        short_key = key if len(key) <= 10 else f"{key[:9]}…"
        masked = mask_cookie_value(raw_val)
        if len(masked) > 7:
            masked = f"{raw_val[:3]}…"
        return f"{short_key}: {masked}"

    def _rebuild_fields(self) -> None:
        self._clear_field_buttons()
        if not self._cookies:
            self.feedback_label.setText(_t("点击「剪贴板导入」自动解析", "Click 'Import Clipboard' to parse"))
            return
        priority = list(self._diagnosis.present_key_fields) if self._diagnosis else []
        ordered_keys = priority + [k for k in self._cookies if k not in priority]
        total = len(ordered_keys)
        if self._page_offset >= total:
            self._page_offset = 0
        rotated = ordered_keys[self._page_offset :] + ordered_keys[: self._page_offset]
        avail_w = max(236, (self.width() or self.maximumWidth()) - 18)
        reserve_more_w = 54 if total > 2 else 0
        used_w = 0
        shown_count = 0
        for idx, key in enumerate(rotated):
            label = self._compact_pill_text(key, self._cookies[key])
            btn = PillPushButton(label, self.fields_host)
            btn.setCheckable(False)
            btn.setFixedHeight(26)
            btn_w = btn.sizeHint().width()
            budget = avail_w if idx == total - 1 else (avail_w - reserve_more_w)
            if shown_count > 0 and used_w + 4 + btn_w > budget:
                btn.setParent(None)
                btn.deleteLater()
                break
            btn.clicked.connect(lambda _checked=False, k=key: self.copy_field(k))
            self.fields_layout.insertWidget(self.fields_layout.count() - 1, btn)
            self._field_buttons.append(btn)
            used_w += (4 if shown_count > 0 else 0) + btn_w
            shown_count += 1
        remaining = total - shown_count
        if remaining > 0:
            more_btn = PillPushButton(f"+{remaining} ▸", self.fields_host)
            more_btn.setCheckable(False)
            more_btn.setFixedHeight(26)
            more_btn.clicked.connect(lambda _checked=False, step=shown_count: self._advance_page(step, total))
            self.fields_layout.insertWidget(self.fields_layout.count() - 1, more_btn)
            self._field_buttons.append(more_btn)
        self.feedback_label.setText(_t("点击字段复制明文", "Click pill to copy raw value"))

    def _advance_page(self, step: int, total: int) -> None:
        if total <= 0:
            return
        self._page_offset = (self._page_offset + max(1, step)) % total
        self._rebuild_fields()

    def copy_field(self, key: str) -> str:
        val = self._cookies.get(key, "")
        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(val)
        self.feedback_label.setText(_t(f"已复制 {key}", f"Copied {key}"))
        self.fieldCopied.emit(key)
        return val

    def import_from_clipboard(self, raw_override: str | None = None) -> dict[str, str] | None:
        clipboard = QApplication.clipboard()
        raw = raw_override if raw_override is not None else (clipboard.text() if clipboard is not None else "")
        if not str(raw or "").strip():
            self._set_status(_t("剪贴板为空", "Clipboard is empty"), "warn")
            return None
        try:
            parsed = parse_cookies_text(raw)
        except ValueError as exc:
            self._set_status(str(exc), "warn")
            return None
        if not parsed:
            self._set_status(_t("未解析到 Cookie", "No cookies parsed"), "warn")
            return None
        formatted = format_cookies_for_edit(parsed)
        if callable(self._on_import_text):
            self._on_import_text(formatted)
        self.set_cookies(self._site, parsed)
        self.feedback_label.setText(_t(f"已导入 {len(parsed)} 项", f"Imported {len(parsed)} items"))
        self.cookiesImported.emit(parsed)
        return parsed


class CookieCardFlyoutView(FlyoutViewBase):
    """Lightweight Flyout shell hosting a transient CookieCardWidget."""

    def __init__(self, site: str, raw_text: str, *, on_import_text=None, parent=None):
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(6, 6, 6, 6)
        self.card = CookieCardWidget(self, on_import_text=on_import_text)
        self.card.setFixedWidth(308)
        self.card.setMaximumHeight(112)
        self.card.set_raw_text(site, raw_text)
        lay.addWidget(self.card)
