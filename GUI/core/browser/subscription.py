from PySide6.QtCore import Qt
from qfluentwidgets import InfoBar, InfoBarPosition, ToggleToolButton, ToolButton

from GUI.uic.qfluent.components.icons import CgsIcon


class PreviewSubscriptionController:
    def __init__(self, browser):
        self._browser = browser
        self._selection_active = False
        self._manga = False
        self._preview_mode = True
        # 「加入订阅」直推按钮：manga 选择模式下收集勾选的书。
        self._button = ToolButton(browser.groupBox)
        self._button.setIcon(CgsIcon.TOOL_RSS)
        self._button.setToolTip("加入订阅/send selected to subscribe")
        self._button.hide()
        browser.horizontalLayout_2.insertWidget(browser.horizontalLayout_2.indexOf(browser.ensureBtn), self._button)
        self._button.clicked.connect(self.send_checked_books)
        # ToggleToolButton：进入选择模式后有可见的选中态。
        self._toggle_button = ToggleToolButton(browser.groupBox)
        self._toggle_button.setIcon(CgsIcon.TOOL_BOOK_MARKED)
        self._toggle_button.hide()
        browser.horizontalLayout_2.insertWidget(
            browser.horizontalLayout_2.indexOf(self._button), self._toggle_button,
        )
        self._toggle_button.clicked.connect(self.toggle_selection)

    @property
    def selection_active(self) -> bool:
        return self._selection_active

    @property
    def entry_visible(self) -> bool:
        return self._button.isVisible()

    def configure_entry(self, *, is_manga_like: bool = False) -> None:
        """按当前预览卡片类型配置订阅入口可见性。

        订阅推送仅限 manga 站点（GUI/tools/subscribe/common.py:37-39，
        receive_pushed_books 对其它站点一律跳过）：非 manga 预览（fix / ero）
        不展示任何订阅入口，避免必然「已添加 0 项」的死路（主线裁定，2026-11-24）。
        is_manga_like 传该预览是否为 manga 站点。
        """
        self._exit_selection()
        self._manga = bool(is_manga_like)
        self._sync_visibility()

    def set_preview_mode(self, enabled: bool) -> None:
        """登录 / 挑战等纯页面模式下隐藏订阅入口：那不是预览页，也没有可订阅的书。"""
        if self._preview_mode is enabled:
            return
        self._exit_selection()
        self._preview_mode = enabled
        self._sync_visibility()

    def _sync_visibility(self) -> None:
        self._button.setVisible(self._preview_mode and self._manga and self._selection_active)
        # 订阅选择模式仅 mangaCard 支持（见 toggle_selection 的放行条件）。
        self._toggle_button.setVisible(self._preview_mode and self._manga)
        self._toggle_button.setChecked(self._selection_active)

    def toggle_selection(self) -> None:
        if not self._preview_mode:
            # 登录 / 挑战模式：页面不是预览，进入选择模式会禁用确认按钮（登录保存 / 继续请求）。
            return
        if not self._preview_is_manga_like():
            InfoBar.info(
                title="",
                content="该站点暂不支持订阅",
                orient=Qt.Horizontal,
                isClosable=True,
                position=InfoBarPosition.TOP,
                duration=2500,
                parent=self._browser.view,
            )
            return
        if self._selection_active:
            self._exit_selection()
        else:
            self.enter_selection()

    def enter_selection(self) -> None:
        if self._selection_active:
            return
        self._selection_active = True
        self._browser.page_runtime.run_js("document.body.classList.add('subscribe-select-mode');")
        self._sync_visibility()
        self._browser.ensureBtn.setEnabled(False)

    def _exit_selection(self) -> None:
        if not self._selection_active:
            return
        self._selection_active = False
        self._browser.page_runtime.run_js(
            "document.body.classList.remove('subscribe-select-mode');"
            "window.previewRuntime && window.previewRuntime.clearChecked"
            " && window.previewRuntime.clearChecked(window.previewRuntime.getItemIds({kind:'book'}));"
        )
        self._sync_visibility()
        self._browser.ensureBtn.setEnabled(True)

    def _preview_is_manga_like(self) -> bool:
        preview_manager = self._browser.gui.preview_mgr
        # Subscribe selection is mangaCard-only (not JM fix / ero).
        return bool(preview_manager.is_manga)

    def send_checked_books(self) -> None:
        if not self._browser.page_runtime.page_ready:
            # CGS010: page_ready is JS-contract ready, not cover/loadFinished.
            InfoBar.info(
                title="",
                content="预览脚本尚未就绪，请稍后再试",
                orient=Qt.Horizontal,
                isClosable=True,
                position=InfoBarPosition.TOP,
                duration=2200,
                parent=self._browser.view,
            )
            return

        def show_script_error(_exception):
            InfoBar.error(
                title="",
                content="页面脚本返回异常，请刷新预览后重试",
                orient=Qt.Horizontal,
                isClosable=True,
                position=InfoBarPosition.TOP,
                duration=3500,
                parent=self._browser.view,
            )

        self._browser.page_runtime.run_js_result(
            "return window.previewRuntime.getCheckedIds({kind:'book'});",
            self._handover_checked_books,
            expected_kind="array",
            description="subscribe getCheckedIds(book)",
            error_callback=show_script_error,
        )

    def _handover_checked_books(self, checked_ids) -> None:
        books_cache = self._browser.gui.preview_mgr.books_cache
        checked_keys = [str(book_id) for book_id in checked_ids]
        selected_books = [books_cache[book_id] for book_id in checked_keys if book_id in books_cache]
        if not selected_books:
            message = "请先勾选要订阅的书" if not checked_keys else "选中的预览数据已过期，请刷新预览后重新勾选"
            InfoBar.info(
                title="",
                content=message,
                orient=Qt.Horizontal,
                isClosable=True,
                position=InfoBarPosition.TOP,
                duration=2200,
                parent=self._browser.view,
            )
            return
        self._exit_selection()
        self._browser.gui.open_subscribe_with_books(selected_books)
