from pathlib import Path
import types
import contextlib
from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QCursor, QGuiApplication
from qfluentwidgets import (
    Action, RoundMenu, FluentIcon, InfoBarPosition,
)
from qfluentwidgets.components.widgets.line_edit import CompleterMenu
from GUI.core import notify
from GUI.core.timer import safe_single_shot
from assets import res as ori_res
from utils import conf, curr_os
from variables import DEFAULT_COMPLETER, SPIDERS
from .components import *

__all__ = [
    'MonkeyPatch',
    'CustomFlyout',
    'CgsIcon',
    'resolve_menu_pos',
    'exec_menu_at_cursor',
]

res = ori_res.GUI.Uic


def resolve_menu_pos(menu, event=None, *, cursor_pos: QPoint | None = None) -> QPoint:
    """Resolve a multi-screen, DPI-safe anchor for context menus using QCursor.pos()
    clamped inside the target screen's availableGeometry()."""
    if cursor_pos is not None:
        pos = QPoint(cursor_pos)
    else:
        pos = QCursor.pos()
        if pos.isNull() and event is not None and hasattr(event, "globalPos"):
            pos = event.globalPos()
    screen = QGuiApplication.screenAt(pos) or QGuiApplication.primaryScreen()
    if screen is None:
        return pos
    avail = screen.availableGeometry()
    size_hint = menu.sizeHint() if hasattr(menu, "sizeHint") else None
    menu_w = max(0, int(size_hint.width())) if size_hint is not None else 0
    menu_h = max(0, int(size_hint.height())) if size_hint is not None else 0
    max_x = max(avail.left(), avail.right() - menu_w + 1)
    max_y = max(avail.top(), avail.bottom() - menu_h + 1)
    x = min(max(pos.x(), avail.left()), max_x)
    y = min(max(pos.y(), avail.top()), max_y)
    return QPoint(x, y)


def exec_menu_at_cursor(menu, event=None, *, cursor_pos: QPoint | None = None):
    menu.exec(resolve_menu_pos(menu, event, cursor_pos=cursor_pos))


def _exec_menu(menu, event):
    exec_menu_at_cursor(menu, event)


def _create_web_context_menu(web_view):
    with contextlib.suppress(AttributeError, RuntimeError):
        return web_view.createStandardContextMenu()
    return None


def _selected_web_text(web_view):
    request_getter = getattr(web_view, "lastContextMenuRequest", None)
    if callable(request_getter):
        with contextlib.suppress(RuntimeError):
            request = request_getter()
            if request is not None:
                if text := (request.selectedText() or "").strip():
                    return text
    with contextlib.suppress(AttributeError, RuntimeError):
        if text := (web_view.selectedText() or "").strip():
            return text
    with contextlib.suppress(AttributeError, RuntimeError):
        if text := (web_view.page().selectedText() or "").strip():
            return text
    return ""


_WEB_MENU_ICON_MAP = {
    'Copy': FluentIcon.COPY,
    'Copy link address': FluentIcon.COPY,
    'Cut': FluentIcon.CUT,
    'Paste': FluentIcon.PASTE,
    'Undo': FluentIcon.CANCEL,
    'Reload': FluentIcon.SYNC,
    'Back': FluentIcon.LEFT_ARROW,
    'Forward': FluentIcon.RIGHT_ARROW,
}


def _convert_menu(native_menu, menu_builder=None, icon_map=None):
    """将原生 QMenu 转换为 Fluent 风格 RoundMenu，menu_builder 负责前置自定义项。"""
    fluent_menu = menu_builder() if menu_builder else RoundMenu()
    for action in native_menu.actions():
        if not action.isVisible():
            continue
        if action.isSeparator():
            fluent_menu.addSeparator()
            continue
        action_text = str(action.text() or "").replace("&", "").strip()
        if not action_text:
            continue
        icon = (icon_map or {}).get(action_text)
        if icon is not None:
            fluent_action = Action(icon, text=action_text, shortcut=action.shortcut(), triggered=action.trigger)
        else:
            fluent_action = Action(text=action_text, shortcut=action.shortcut(), triggered=action.trigger)
        fluent_action.setEnabled(action.isEnabled())
        if action.isCheckable():
            fluent_action.setCheckable(True)
            fluent_action.setChecked(action.isChecked())
        fluent_menu.addAction(fluent_action)
    return fluent_menu


_ANCHOR_LABELS = {'artist': '作者', 'group': '汉化组', 'series': '系列名'}


def _resolve_context_book(gui, book_key: str):
    key = str(book_key or "").strip()
    if not key or gui is None:
        return None, None
    ags_mgr = getattr(gui, "ags_mgr", None)
    clip_mgr = getattr(gui, "clip_mgr", None)
    preview_mgr = getattr(gui, "preview_mgr", None)
    candidates = []
    if getattr(ags_mgr, "is_triggered", False):
        candidates.append((getattr(ags_mgr, "infos", None), ags_mgr))
    if getattr(clip_mgr, "is_triggered", False):
        candidates.append((getattr(clip_mgr, "infos", None), None))
    candidates.extend([
        (getattr(preview_mgr, "books_cache", None), None),
        (getattr(ags_mgr, "infos", None), ags_mgr),
        (getattr(clip_mgr, "infos", None), None),
    ])
    for mapping, ags_source in candidates:
        if isinstance(mapping, dict) and key in mapping:
            return mapping[key], ags_source
    return None, None


def _resolve_context_site_index(gui, book) -> int:
    choose_box = getattr(gui, "chooseBox", None)
    idx = int(choose_box.currentIndex() or 0) if choose_box is not None else 0
    if idx > 0:
        return idx
    preview_mgr = getattr(gui, "preview_mgr", None)
    pm_idx = int(getattr(preview_mgr, "site_index", 0) or 0) if preview_mgr is not None else 0
    if pm_idx > 0:
        return pm_idx
    source = str(getattr(book, "source", "") or "").strip()
    if source:
        return next((int(site_idx) for site_idx, name in SPIDERS.items() if name == source), 0)
    return 0


class MonkeyPatch:
    @staticmethod
    def add_to_completer(text, idx, gui):
        site_idx = int(idx or 0)
        clean_text = str(text or "").strip()
        if site_idx <= 0 or not clean_text:
            return []
        current = list(conf.completer[site_idx]) if site_idx in conf.completer else list(DEFAULT_COMPLETER.get(site_idx, []))
        if clean_text in current:
            current.remove(clean_text)
        current.insert(0, clean_text)
        conf.completer[site_idx] = current
        conf.update()
        if hasattr(gui, "set_completer"):
            gui.set_completer()
        return current

    @staticmethod
    def show_completer_presets(gui):
        """展开当前站点的预设列表（与右键「展开预设」同一份数据）。"""
        suggest = getattr(gui, "suggest", None)
        if suggest is not None and callable(getattr(type(suggest), "show_presets", None)):
            suggest.show_presets()
            return
        idx = gui.chooseBox.currentIndex()
        if idx == 0:
            return
        presets = list(conf.completer[idx] if idx in conf.completer else DEFAULT_COMPLETER[idx])
        if not presets:
            return
        menu = CompleterMenu(gui.searchinput)
        menu.setItems([f" {text}" for text in presets])
        menu.setMaxVisibleItems(max(len(presets), 10))
        menu.activated.connect(
            lambda selected_text: gui.searchinput.setCursorPosition(len(selected_text or ""))
        )
        menu.popup()
    @staticmethod
    def rbutton_menu_lineEdit(line_edit, extra_actions=None, sub_menu=None):
        def new_context_menu(self, event):
            def _showCompleterMenu():
                if not self.text().strip():
                    self.setText(" ")
                self._showCompleterMenu()

            menu = RoundMenu(parent=self)
            undo_action = Action(FluentIcon.CANCEL, text=self.tr("Cancel"), triggered=self.undo)
            paste_action = Action(FluentIcon.PASTE, text=self.tr("Paste"), triggered=self.paste)
            select_all_action = Action(self.tr("Select all"), triggered=self.selectAll)
            show_completer = Action(FluentIcon.ALIGNMENT, text=self.tr(res.menu_show_completer),
                                    triggered=_showCompleterMenu)
            if not extra_actions and not sub_menu:
                menu.addAction(show_completer)
            for action in extra_actions or []:
                menu.addAction(action)
            for _menu in sub_menu or []:
                menu.addMenu(_menu)
            menu.addSeparator()
            menu.addAction(paste_action)
            menu.addAction(undo_action)
            menu.addAction(select_all_action)

            _exec_menu(menu, event)
            event.accept()
        line_edit.contextMenuEvent = types.MethodType(new_context_menu, line_edit)

    @staticmethod
    def rbutton_menu_textBrowser(textBrowser, gui):
        """Right-click menu for textBrowser: COPY / Select all / add selection to the site's completer preset.

        The site index is read from ``gui.chooseBox`` per click, so switching sites or
        rebuilding the browser needs no re-patching.
        """
        def custom_context_menu(self, event):
            # Qt separates paragraphs with U+2029; presets are single-line keywords.
            selected_text = " ".join(self.textCursor().selectedText().replace('\u2029', ' ').split())
            site_idx = gui.chooseBox.currentIndex()
            fluent_menu = RoundMenu(parent=self)
            copy_action = Action(FluentIcon.COPY, text=self.tr("COPY"), triggered=self.copy)
            select_all_action = Action(self.tr("Select all"), triggered=self.selectAll)
            fluent_menu.addAction(copy_action)
            fluent_menu.addAction(select_all_action)
            if selected_text and site_idx > 0:
                fluent_menu.addSeparator()
                custom_action = Action(text="将选中文本加进预设",
                    triggered=lambda: MonkeyPatch.add_to_completer(selected_text, site_idx, gui))
                fluent_menu.addAction(custom_action)
            _exec_menu(fluent_menu, event)
            event.accept()

        textBrowser.contextMenuEvent = types.MethodType(custom_context_menu, textBrowser)

    @staticmethod
    def rbutton_menu_WebEngine(browserWindow):
        def custom_context_menu(self, event):
            native_menu = _create_web_context_menu(self)
            menu = _convert_menu(native_menu, custom_menu, _WEB_MENU_ICON_MAP) if native_menu is not None else custom_menu()
            _exec_menu(menu, event)
            event.accept()
            if native_menu is not None:
                native_menu.deleteLater()

        def custom_menu():
            def route_turn(direction: str):
                if direction == "next":
                    browserWindow.gui.nextPageBtn.click()
                else:
                    browserWindow.gui.previousPageBtn.click()

            fluent_menu = RoundMenu(parent=web_view)
            next_page_action = Action(FluentIcon.PAGE_RIGHT, web_view.tr(res.menu_next_page),
                                      triggered=lambda: route_turn("next"), shortcut='Ctrl+.')
            previous_page_action = Action(FluentIcon.PAGE_LEFT, web_view.tr(res.menu_prev_page),
                                          triggered=lambda: route_turn("prev"), shortcut='Ctrl+,')
            fluent_menu.addAction(next_page_action)
            fluent_menu.addAction(previous_page_action)
            fluent_menu.addSeparator()
            subscribe_text = "退出订阅选择" if browserWindow.subscription.selection_active else "订阅选择模式"
            subscribe_mode_action = Action(CgsIcon.TOOL_RSS, web_view.tr(subscribe_text),
                                           triggered=browserWindow.subscription.toggle_selection)
            fluent_menu.addAction(subscribe_mode_action)

            gui = getattr(browserWindow, "gui", None)
            book_key = str(getattr(browserWindow, "_context_book_key", "") or "").strip()
            book, ags_source = _resolve_context_book(gui, book_key)
            if book is not None:
                from GUI.manager.preview.local_state import build_context_menu_entry

                cached_entry = None
                if ags_source is None:
                    for meta_source in (
                        getattr(browserWindow, "_context_book_meta", None),
                        getattr(getattr(gui, "preview_mgr", None), "context_book_meta", None),
                    ):
                        if isinstance(meta_source, dict) and book_key in meta_source:
                            cached_entry = meta_source[book_key]
                            break

                anchors = (
                    cached_entry.get("anchors")
                    if isinstance(cached_entry, dict) and isinstance(cached_entry.get("anchors"), dict)
                    else None
                )
                if anchors is None:
                    anchors = build_context_menu_entry(book)["anchors"]

                def add_anchor_preset(point: str, label: str):
                    book_name = str(getattr(book, "name", "") or "").strip()
                    term = str(anchors.get(point, "") or "").strip()
                    if not term or term == "-":
                        notify.show(
                            "warning",
                            title="",
                            content=f"未能从「{book_name}」提取{label}",
                            orient=Qt.Horizontal,
                            is_closable=True,
                            position=InfoBarPosition.TOP,
                            duration=2500,
                            parent=web_view,
                        )
                        return
                    site_index = _resolve_context_site_index(gui, book)
                    if site_index <= 0:
                        notify.show(
                            "warning",
                            title="",
                            content="请先选择搜索源",
                            orient=Qt.Horizontal,
                            is_closable=True,
                            position=InfoBarPosition.TOP,
                            duration=2500,
                            parent=web_view,
                        )
                        return
                    MonkeyPatch.add_to_completer(term, site_index, gui)
                    notify.show(
                        "success",
                        title="",
                        content=f"已将{label}「{term}」加入搜索预设",
                        orient=Qt.Horizontal,
                        is_closable=True,
                        position=InfoBarPosition.TOP,
                        duration=2500,
                        parent=web_view,
                    )

                preset_submenu = RoundMenu("加入搜索预设", parent=fluent_menu)
                preset_submenu.setIcon(FluentIcon.TAG)
                for point, label in _ANCHOR_LABELS.items():
                    preset_submenu.addAction(
                        Action(label, triggered=lambda _=False, p=point, lbl=label: add_anchor_preset(p, lbl))
                    )
                fluent_menu.addMenu(preset_submenu)

                raw_local_dir = (
                    cached_entry.get("localDir")
                    if isinstance(cached_entry, dict)
                    else None
                )
                if not raw_local_dir:
                    raw_local_dir = getattr(book, "local_path", None)
                if raw_local_dir:
                    local_path = Path(str(raw_local_dir))
                    if local_path.exists():
                        target_dir = local_path.parent if local_path.is_file() else local_path
                        fluent_menu.addAction(
                            Action(
                                FluentIcon.FOLDER,
                                "打开本地目录",
                                triggered=lambda _=False, target=target_dir: curr_os.open_folder(target),
                            )
                        )

            fluent_menu.addSeparator()
            return fluent_menu

        web_view = browserWindow.view
        web_view.contextMenuEvent = types.MethodType(custom_context_menu, web_view)

    @staticmethod
    def rbutton_menu_LoginMode(browserWindow):
        """登录模式右键菜单：保存 Cookies 并关闭浏览器 + 标准菜单"""
        def custom_context_menu(self, event):
            native_menu = _create_web_context_menu(self)
            menu = _convert_menu(native_menu, custom_menu) if native_menu is not None else custom_menu()
            _exec_menu(menu, event)
            event.accept()
            if native_menu is not None:
                native_menu.deleteLater()

        def custom_menu():
            fluent_menu = RoundMenu(parent=web_view)
            save_action = Action(FluentIcon.SAVE, web_view.tr("保存 Cookies 并关闭浏览器"),
                                 triggered=browserWindow.login_controller.collect_and_save)
            fluent_menu.addAction(save_action)
            fluent_menu.addSeparator()
            return fluent_menu

        web_view = browserWindow.view
        web_view.contextMenuEvent = types.MethodType(custom_context_menu, web_view)

    @staticmethod
    def rbutton_menu_sauce(browserWindow):
        def send_to_search(text):
            if not text:
                return
            gui.searchinput.setText(text)
            safe_single_shot(10, gui.previewBtn.click)
            def close():
                browserWindow.close()
                gui.BrowserWindow = None
                tool_window = getattr(gui, "toolWorkspaceWindow", None)
                if tool_window is not None and tool_window.isVisible():
                    tool_window.close()
            safe_single_shot(20, close)

        def custom_context_menu(self, event):
            selected_text = _selected_web_text(self)
            if selected_text:
                fluent_menu = RoundMenu(parent=web_view)
                sauce_action = Action(FluentIcon.SEARCH, text='Search by saucenao', triggered=lambda: send_to_search(selected_text))
                fluent_menu.addAction(sauce_action)
                _exec_menu(fluent_menu, event)
                event.accept()
            else:
                event.accept()

        web_view = browserWindow.view
        gui = browserWindow.gui
        web_view.contextMenuEvent = types.MethodType(custom_context_menu, web_view)

    @staticmethod
    def rbutton_menu_PulishPage(browserWindow):
        def custom_context_menu(self, event):
            selected_text = _selected_web_text(self)
            fluent_menu = RoundMenu(parent=self)
            test_action = Action(FluentIcon.COMMAND_PROMPT, text="选中内地域名进行检测", triggered=lambda: gui.publish_mgr.start_domain_test(selected_text))
            test_action.setEnabled(bool(selected_text))
            fluent_menu.addAction(test_action)
            _exec_menu(fluent_menu, event)
            event.accept()

        web_view = browserWindow.view
        gui = browserWindow.gui
        web_view.contextMenuEvent = types.MethodType(custom_context_menu, web_view)
