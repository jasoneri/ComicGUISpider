"""Controller wiring the main-window search box to the suggestion popup (C3).

Owns one SearchSuggestMenu for `gui.searchinput`. Trigger rules (dry-run
interpretation of R1, frozen): the popup appears when the user puts focus into
the empty search box (mouse press / Tab-focus) or clears the text while the
box is focused. Startup initial focus, window re-activation, programmatic
setFocus and focus returning after the popup closes never pop it.
"""
import contextlib
import logging
import sqlite3
from pathlib import Path

from PySide6.QtCore import Qt, QObject, QEvent
from PySide6.QtWidgets import QApplication, QWidget

from qfluentwidgets.components.widgets.line_edit import LineEdit

from GUI.uic.qfluent.components.preset_chips import PresetChipsBar
from GUI.uic.qfluent.components.search_suggest import SearchSuggestMenu, SuggestEntry
from utils.config.qc import cgs_cfg
from utils.i18n import t
from utils.search_suggest import apply_suggest_completion, parse_suggest_query, rank_matches
from utils.website.preprocess import site_db_path
from variables import SPIDERS, Spider

_logger = logging.getLogger(__name__)


class _OutsideMouseDismissFilter(QObject):
    """App-scoped mouse press filter active ONLY while SearchSuggestMenu is visible."""

    def __init__(self, controller: "SearchSuggestController"):
        super().__init__(controller)
        self._ctrl = controller
        self._installed = False

    def set_active(self, active: bool) -> None:
        app = QApplication.instance()
        if app is None:
            self._installed = False
            return
        if active and not self._installed:
            app.installEventFilter(self)
            self._installed = True
        elif not active and self._installed:
            app.removeEventFilter(self)
            self._installed = False

    def eventFilter(self, obj, e: QEvent) -> bool:
        menu = self._ctrl.menu
        if not menu.isVisible():
            return False
        etype = e.type()
        if etype == QEvent.NonClientAreaMouseButtonPress:
            menu.close()
            return False
        if etype == QEvent.MouseButtonPress and isinstance(obj, QWidget):
            line = self._ctrl.line
            if obj is menu or menu.isAncestorOf(obj):
                return False
            if line is not None and (obj is line or line.isAncestorOf(obj)):
                if e.button() != Qt.LeftButton:
                    menu.close()
                return False
            menu.close()
        return False


class SearchSuggestController(QObject):
    """Single owner of the search box suggest popup and its data refresh."""

    def __init__(self, gui, parent: LineEdit, *, tag_db_paths: dict[str, Path] | None = None):
        super().__init__(parent)
        self.gui = gui
        self.line = parent
        self._host_window = gui.window() if isinstance(gui, QWidget) else None
        self._presets: list[str] = []
        self._matched_trailing_token: bool = False
        self._ime_composing: bool = False
        self._tag_db_paths: dict[str, Path] | None = tag_db_paths
        self._preset_bar = None
        self._on_add_preset = None
        self._preset_panel_bound = False
        self._outside_filter = _OutsideMouseDismissFilter(self)
        self.menu = SearchSuggestMenu(self.line)
        self.menu.itemChosen.connect(self._fill_from_menu)
        self.menu.entryRemoved.connect(self._remove_entry)
        self.menu.visibilityChanged.connect(self._outside_filter.set_active)
        preset_bar = getattr(gui, "presetChipsBar", None)
        if isinstance(preset_bar, PresetChipsBar):
            self.bind_preset_panel(preset_bar, on_add_preset=getattr(gui, "_add_search_preset", None))
        self.line.installEventFilter(self)
        self.gui.installEventFilter(self)
        if self._host_window is not None and self._host_window is not self.gui:
            self._host_window.installEventFilter(self)
        app = QApplication.instance()
        if app is not None:
            app.applicationStateChanged.connect(self._on_app_state_changed)
            self.destroyed.connect(self._cleanup_app_hooks)
        self.line.textChanged.connect(self._on_text_changed)
        self.line.textEdited.connect(self._on_text_edited)

    def _cleanup_app_hooks(self, *_args) -> None:
        self._outside_filter.set_active(False)
        app = QApplication.instance()
        if app is not None:
            with contextlib.suppress(RuntimeError, TypeError):
                app.applicationStateChanged.disconnect(self._on_app_state_changed)

    def _on_app_state_changed(self, state) -> None:
        if state != Qt.ApplicationActive and self.menu.isVisible():
            self.menu.close()

    # ---- data ----

    def bind_preset_panel(self, preset_bar, *, on_add_preset=None):
        self._preset_bar = preset_bar
        if on_add_preset is not None:
            self._on_add_preset = on_add_preset
        self.menu.attach_preset_bar(preset_bar)
        if not self._preset_panel_bound:
            self.menu.addPresetRequested.connect(self._handle_add_preset)
            self._preset_panel_bound = True

    def set_presets(self, presets: list[str]):
        """Preset list handed over by gui.set_completer (already site-resolved)."""
        self._presets = list(presets)
        if self._preset_bar is not None:
            site_index, _ = self._current_site_info()
            self.menu.set_preset_site(
                site_index,
                has_input_text=bool(self.line.text().strip()),
                presets=self._presets,
            )
        if self.menu.isVisible():
            if not self._can_activate():
                self.menu.close()
                return
            if self.menu.active_tab() == "presets":
                self.menu.adjustSize()
                self.menu._reposition_clamped()
            else:
                self._show_for_text(self.line.text())

    # ---- popup state ----

    def _can_activate(self) -> bool:
        return bool(self.line is not None and self.line.isEnabled() and not self.line.isReadOnly())

    def close_popup(self):
        self.menu.close()

    def has_highlighted_candidate(self) -> bool:
        return self.menu.has_highlight()

    def show_history(self):
        """Right-click / explicit request: list the global history."""
        if not self._can_activate():
            self.menu.close()
            return
        if not self.line.hasFocus():
            self.line.setFocus(Qt.OtherFocusReason)
        self._show_history_popup()

    def show_presets(self):
        """Explicit request: open the unified Pivot popup on the presets tab."""
        if not self._can_activate():
            self.menu.close()
            return
        if not self.line.hasFocus():
            self.line.setFocus(Qt.OtherFocusReason)
        site_index, site_badge = self._current_site_info()
        history = cgs_cfg.search.get_history()
        if history:
            hist_title = t("历史")
            sections = [(hist_title, _history_entries(history, badge=site_badge))]
            self.menu.set_suggestions(sections, omit_single_header=True)
        else:
            self.menu.view.clear()
            self.menu._entries = []
        self.menu.set_preset_site(
            site_index,
            has_input_text=bool(self.line.text().strip()),
            presets=self._presets,
        )
        self.menu.set_pivot_visible(True)
        self.menu.set_active_tab("presets")
        self.menu.popup()

    # ---- triggers ----

    def eventFilter(self, obj, e: QEvent) -> bool:
        etype = e.type()
        if obj in (self.gui, self._host_window):
            if etype in (QEvent.Hide, QEvent.WindowDeactivate, QEvent.Move, QEvent.WindowStateChange):
                if self.menu.isVisible():
                    self.menu.close()
            elif etype == QEvent.Resize and self.menu.isVisible():
                if self.line.isVisible() and self.line.hasFocus():
                    self.menu.adjustSize()
                    self.menu._reposition_clamped()
                else:
                    self.menu.close()
            return super().eventFilter(obj, e)
        if obj is self.line and etype in (QEvent.EnabledChange, QEvent.ReadOnlyChange):
            if not self._can_activate() and self.menu.isVisible():
                self.menu.close()
            return super().eventFilter(obj, e)
        if obj is self.line and etype == QEvent.ContextMenu:
            if self.menu.isVisible():
                self.menu.close()
            return super().eventFilter(obj, e)
        if obj is self.line and etype == QEvent.InputMethod:
            self._ime_composing = bool(e.preeditString())
            return super().eventFilter(obj, e)
        if obj is self.line and etype == QEvent.FocusIn:
            if not self._can_activate():
                if self.menu.isVisible():
                    self.menu.close()
                return super().eventFilter(obj, e)
            # Tab/Backtab keyboard focus into an empty box pops the history;
            # PopupFocusReason (focus restored after a context/combo popup closed),
            # OtherFocusReason (programmatic setFocus, startup) and
            # WindowFocusReason (window re-activation) must not pop it.
            keyboard_focus = e.reason() in (Qt.TabFocusReason, Qt.BacktabFocusReason)
            if keyboard_focus and not self.line.text() and not self.menu.isVisible():
                self._show_history_popup()
        elif obj is self.line and etype == QEvent.FocusOut:
            self._ime_composing = False
            if self.menu.isVisible():
                fw = QApplication.focusWidget()
                if fw is not None and (fw is self.menu or self.menu.isAncestorOf(fw)):
                    self.line.setFocus(Qt.OtherFocusReason)
                    return super().eventFilter(obj, e)
                self.menu.close()
        elif obj is self.line and etype == QEvent.MouseButtonPress:
            if not self._can_activate():
                if self.menu.isVisible():
                    self.menu.close()
                return super().eventFilter(obj, e)
            if e.button() != Qt.LeftButton:
                if self.menu.isVisible():
                    self.menu.close()
            elif not self.line.text() and not self.menu.isVisible():
                self._show_history_popup()
        elif obj is self.line and etype == QEvent.KeyPress:
            if not self._can_activate():
                if self.menu.isVisible():
                    self.menu.close()
                return super().eventFilter(obj, e)
            if self.menu.isVisible() and not self._ime_composing:
                # 弹层为非激活 ToolTip（WindowDoesNotAcceptFocus），按键与输入法始终留
                # 在搜索框上；仅导航/接受/关闭键转发给弹层处理，其余按键原样交给输入框。
                if self.menu.handle_key_press(e):
                    return True
        return super().eventFilter(obj, e)

    def _on_text_edited(self, text: str):
        if not self._can_activate():
            self.menu.close()
            return
        self._show_for_text(text)

    def _on_text_changed(self, text: str):
        site_index, _ = self._current_site_info()
        self.menu.add_preset_btn.setEnabled(bool(text.strip()) and site_index > 0)
        if not self._can_activate():
            self.menu.close()
            return
        # Non-empty programmatic setText (candidates/sessions) is ignored;
        # textEdited already handles the typing paths.
        if text:
            return
        # Text became empty: a stale filtered popup must never linger.
        # Focused box → refresh to the history list (frozen decision); the
        # clear also covers the clear-button and select-all+delete paths.
        # Unfocused programmatic clear (e.g. session reset) just closes.
        if not self.line.hasFocus():
            self.menu.close()
            return
        self._show_history_popup()

    # ---- popup content ----

    def _show_history_popup(self):
        self._show_for_text("")

    def _current_site_info(self) -> tuple[int, str]:
        choose_box = getattr(self.gui, "chooseBox", None)
        if choose_box is None or not callable(getattr(choose_box, "currentIndex", None)):
            return 0, ""
        idx = choose_box.currentIndex()
        if isinstance(idx, int) and idx in SPIDERS:
            return idx, SPIDERS[idx]
        return 0, ""

    def _lookup_tag_suggestions(self, token: str, site_index: int) -> list[SuggestEntry]:
        clean = str(token or "").strip().lstrip("-")
        if not clean:
            return []
        results: list[SuggestEntry] = []
        seen: set[str] = set()

        # 1. TagMarkStore (sandboxed in conf_dir)
        from GUI.tools.hitomi.interface import TagMarkStore
        try:
            store = TagMarkStore()
            if store.path.exists():
                marks = store.load_all()
                raw_tags: dict[str, str] = {}
                for scoped, info in marks.items():
                    raw_t = scoped.split("::", 1)[-1].strip()
                    if not raw_t:
                        continue
                    st = info.get("status", "none")
                    badge = t("★ 关注") if st == "follow" else (t("⊘ 屏蔽") if st == "block" else t("标记"))
                    raw_tags[raw_t] = badge
                for matched in rank_matches(clean, list(raw_tags.keys()))[:15]:
                    if matched not in seen:
                        seen.add(matched)
                        results.append(SuggestEntry(text=matched, kind="tag", deletable=False, badge=raw_tags[matched]))
        except (OSError, ValueError, RuntimeError) as exc:
            _logger.debug("TagMarkStore lookup skipped: %s", exc)

        # 2. Local SQLite prefix tag lookup (hitomi.db / nhentai.db, LIMIT 15)
        allow_db = site_index > 0 or self._tag_db_paths is not None
        if not allow_db or len(results) >= 15:
            return results[:15]

        db_map = dict(self._tag_db_paths or {})
        hitomi_db = Path(db_map.get("hitomi") or site_db_path("hitomi"))
        nhentai_db = Path(db_map.get("nhentai") or site_db_path("nhentai"))

        def _query_hitomi(prefix: str):
            if not hitomi_db.is_file():
                return
            ch = prefix[0].lower()
            bucket = ch if "a" <= ch <= "z" else "123"
            table = f"alltags-{bucket}"
            with contextlib.suppress(sqlite3.Error, OSError):
                with contextlib.closing(sqlite3.connect(str(hitomi_db), timeout=0.2)) as conn:
                    rows = conn.execute(
                        f'SELECT content FROM "{table}" WHERE content LIKE ? LIMIT 15',
                        (f"{prefix}%",),
                    ).fetchall()
                for (val,) in rows:
                    tag_str = str(val or "").strip()
                    if tag_str and tag_str not in seen:
                        seen.add(tag_str)
                        results.append(SuggestEntry(text=tag_str, kind="tag", deletable=False, badge="hitomi"))
                        if len(results) >= 15:
                            return

        def _query_nhentai(prefix: str):
            if not nhentai_db.is_file():
                return
            with contextlib.suppress(sqlite3.Error, OSError):
                with contextlib.closing(sqlite3.connect(str(nhentai_db), timeout=0.2)) as conn:
                    rows = conn.execute(
                        "SELECT name FROM tags WHERE name LIKE ? LIMIT 15",
                        (f"{prefix}%",),
                    ).fetchall()
                for (val,) in rows:
                    tag_str = str(val or "").strip()
                    if tag_str and tag_str not in seen:
                        seen.add(tag_str)
                        results.append(SuggestEntry(text=tag_str, kind="tag", deletable=False, badge="nhentai"))
                        if len(results) >= 15:
                            return

        if site_index == int(Spider.HITOMI):
            _query_hitomi(clean)
            if len(results) < 15:
                _query_nhentai(clean)
        else:
            _query_nhentai(clean)
            if len(results) < 15:
                _query_hitomi(clean)
        return results[:15]

    def _show_for_text(self, text: str):
        if not self._can_activate():
            self.menu.close()
            return
        query = text.strip()
        history = cgs_cfg.search.get_history()
        site_index, site_badge = self._current_site_info()
        has_pivot = site_index > 0 and self._preset_bar is not None
        self.menu.set_pivot_visible(has_pivot)
        if has_pivot:
            self.menu.set_preset_site(
                site_index,
                has_input_text=bool(query),
                presets=self._presets,
            )
        self._matched_trailing_token = False
        hist_title = t("历史")
        preset_title = t("预设")
        if not query:
            if not history:
                if has_pivot:
                    self.menu.view.clear()
                    self.menu._entries = []
                    self.menu.set_active_tab("presets")
                    self.menu.popup()
                else:
                    self.menu.close()
                return
            sections = [(hist_title, _history_entries(history, badge=site_badge))]
            self.menu.set_active_tab("history")
            self._popup_sections(sections, omit_single_header=has_pivot)
            return
        ctx = parse_suggest_query(text)
        tag_token = ctx.token if (ctx.negated or ctx.prefix) else query
        if ctx.negated:
            if not ctx.token:
                self.menu.close()
                return
            self._matched_trailing_token = True
            matched_history = rank_matches(ctx.token, history)
            matched_presets = rank_matches(ctx.token, self._presets)
        else:
            matched_history = rank_matches(query, history)
            matched_presets = rank_matches(query, self._presets)
            if not matched_history and not matched_presets and ctx.prefix and ctx.token:
                self._matched_trailing_token = True
                matched_history = rank_matches(ctx.token, history)
                matched_presets = rank_matches(ctx.token, self._presets)
                tag_token = ctx.token
        existing = set(matched_history) | set(matched_presets)
        matched_tags = [
            entry for entry in self._lookup_tag_suggestions(tag_token, site_index)
            if entry.text not in existing
        ]
        if matched_tags and ctx.prefix and not ctx.negated and not matched_history and not matched_presets:
            self._matched_trailing_token = True
        if not matched_history and not matched_presets and not matched_tags:
            self.menu.close()
            return
        sections = []
        has_substr_primary = any(
            tag_token.lower() in cand.lower()
            for cand in (*matched_history, *matched_presets)
        )
        if matched_tags and not has_substr_primary:
            sections.append((t("标签建议"), matched_tags))
        if matched_history:
            sections.append((hist_title, _history_entries(matched_history, badge=site_badge)))
        if matched_presets:
            sections.append((preset_title, _preset_entries(matched_presets, badge=site_badge)))
        if matched_tags and has_substr_primary:
            sections.append((t("标签建议"), matched_tags))
        self.menu.set_active_tab("history")
        self._popup_sections(sections, omit_single_header=False)

    def _popup_sections(self, sections: list, *, omit_single_header: bool = False):
        if not self.menu.isVisible():
            self.menu.set_suggestions(sections, omit_single_header=omit_single_header)
            self.menu.popup()
            return
        self.menu.set_suggestions(sections, omit_single_header=omit_single_header)
        if not self.menu.view.count():
            self.menu.close()
        else:
            self.menu._reposition_clamped()

    def _handle_add_preset(self):
        if callable(self._on_add_preset):
            self._on_add_preset()
        site_index, _ = self._current_site_info()
        self.menu.set_preset_site(
            site_index,
            has_input_text=bool(self.line.text().strip()),
            presets=self._presets,
        )
        if self.menu.isVisible() and self.menu.active_tab() == "presets":
            self.menu.adjustSize()
            self.menu._reposition_clamped()

    def _fill_from_menu(self, text: str):
        current = self.line.text()
        ctx = parse_suggest_query(current)
        if ctx.negated or self._matched_trailing_token:
            filled = apply_suggest_completion(current, text, force_token=self._matched_trailing_token)
        else:
            filled = text
        self._matched_trailing_token = False
        self.line.setText(filled)
        self.line.setCursorPosition(len(filled))
        self.line.setFocus(Qt.OtherFocusReason)

    def _remove_entry(self, entry: SuggestEntry):
        cgs_cfg.search.remove_history(entry.text)
        if entry.kind == "history":
            # 按当前输入刷新（R3）：过滤态下删除一条后其余命中仍在，
            # 走 textEdited 同款路径而不是退回全量历史。
            self._show_for_text(self.line.text())


def _history_entries(texts: list[str], *, badge: str = "") -> list[SuggestEntry]:
    return [SuggestEntry(text=text, kind="history", deletable=True, badge=badge) for text in texts]


def _preset_entries(texts: list[str], *, badge: str = "") -> list[SuggestEntry]:
    return [SuggestEntry(text=text, kind="preset", deletable=False, badge=badge) for text in texts]
