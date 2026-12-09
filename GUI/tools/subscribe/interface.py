# -*- coding: utf-8 -*-
from __future__ import annotations

import copy
from collections import defaultdict
from datetime import datetime, timezone

from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtWidgets import (
    QDialog,
    QFrame,
    QHBoxLayout,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    CaptionLabel,
    CheckBox,
    ComboBox,
    FluentIcon as FIF,
    InfoBarPosition,
    LineEdit,
    PrimaryPushButton,
    PushButton,
    StrongBodyLabel,
    TransparentToolButton,
    VBoxLayout,
)

from GUI.core import notify
from GUI.manager.async_task import AsyncTaskManager, TaskConfig
from utils import conf
from utils.config.qc import cgs_cfg
from utils.i18n import t
from utils.share import DiscordShareAPI, WorkerIndexClient
from utils.subscription import (
    PublishSection,
    ShareCard,
    SubscriptionStore,
    get_active_subscription_customname,
    remove_yaml_book,
    set_active_subscription_customname,
)
from utils.subscription.library import LocalLibraryStore
from utils.tray.schedule_presentation import ScheduleCache
from utils.tray.subscription_scheduler import SubscriptionScheduler, default_scheduler_state_path
from variables import (
    CGS_DISCORD_SHARE_API,
    CGS_METADATA_CHANNEL_ID,
    SPIDERS,
    SPIDERS_LABELS,
)

from .common import (
    resolve_subscribe_site_index,
    subscribe_site_indexes,
)
from .cover_session import CoverSession
from .library_board import LibraryBoard
from .side_panel import SubscribeSidePanel


class _SubscribeFilterStateStore:
    """Persist SubscribeInterface filter dropdown state via cgs_cfg.subscribeFilterState."""

    @classmethod
    def read(cls) -> dict:
        raw = cgs_cfg.subscribeFilterState.value
        return dict(raw) if isinstance(raw, dict) else {}

    @classmethod
    def write(cls, site_index: int | None) -> None:
        cgs_cfg.subscribeFilterState.value = {
            "has_saved": True,
            "site_index": int(site_index) if site_index is not None else None,
        }
        cgs_cfg.save()

    @classmethod
    def clear(cls) -> None:
        cgs_cfg.subscribeFilterState.value = {}
        cgs_cfg.save()


class SubscribeInterface(QWidget):
    """订阅内容：书库、侧栏与封面会话。"""

    def __init__(
        self,
        gui,
        parent=None,
        *,
        store: SubscriptionStore | None = None,
        share_api_factory=None,
        worker_client_factory=None,
        runner_factory=None,
    ):
        super().__init__(parent)
        self.gui = gui
        # Whole-library binding currently active for tray (not a per-card schedule).
        if store is not None:
            self.store = store
        else:
            self.store = SubscriptionStore(get_active_subscription_customname())
        self.library = LocalLibraryStore()
        self.schedule_cache = ScheduleCache()
        self._runner_factory = runner_factory
        self.task_mgr = AsyncTaskManager(self.gui, self)
        self._share_api_factory = share_api_factory or self._default_share_api_factory
        self._worker_client_factory = worker_client_factory or self._default_worker_client_factory

        # --- session flags (window lifecycle; not a multi-state FSM) ---
        self._closing = False
        self._content_hydrated = False
        self._side_panel_expanded = True

        # --- library + cover owners (assembled below after chrome exists) ---
        self._selected_card_key: str | None = None
        self.cover_session: CoverSession | None = None
        self.library_board: LibraryBoard | None = None
        self.setObjectName("subscribeInterface")

        self.config = self.store.load()
        self._ensure_library_from_yaml()
        self._build_ui()
        # Heavy library paint happens once in showEvent / explicit refresh callers.
        self.side_panel._load_config_into_widgets()
        host_win = parent.window() if parent is not None else None
        if host_win is not None and host_win.width() > 0 and host_win.width() < 700 and not self._selected_card_key:
            self._side_panel_expanded = False
            self.side_panel.setVisible(False)
        self._sync_site_filter_from_gui()
        self._refresh_status_bar()
        set_active_subscription_customname(self.store.customname)

    @property
    def _cards_by_key(self):
        return self.library_board.cards_by_key

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._closing = False
        # Re-measure after layout so tz_btn height tracks the painted TimePicker.
        self.side_panel._align_tz_btn_to_time_picker()
        self.side_panel._align_profile_tz_btn_to_time_picker()
        # First show only: avoid open_subscribe_window + showEvent double full refresh.
        if self._content_hydrated:
            return
        self._content_hydrated = True
        # Load/status/library failures must reach SpiderGUI.hook_exception — no swallow.
        self.config = self.store.load()
        self._ensure_library_from_yaml()
        self.side_panel._load_config_into_widgets()
        self._sync_site_filter_from_gui()
        self._refresh_status_bar()
        self.refresh_library()
        self.side_panel._align_tz_btn_to_time_picker()
        self.side_panel._align_profile_tz_btn_to_time_picker()

    def receive_pushed_books(self, books: list) -> None:
        pushed = list(books or [])
        if not pushed:
            raise ValueError("no books were pushed from preview")
        allowed = subscribe_site_indexes()
        fallback_site_index = None
        preview_manager = self.gui.preview_mgr
        try:
            fallback_site_index = int(preview_manager.site_index)
        except (TypeError, ValueError):
            fallback_site_index = None
        added = 0
        skipped = 0
        yaml_books_changed = False
        for book in pushed:
            site_index = resolve_subscribe_site_index(book, fallback_site_index=fallback_site_index)
            if site_index is None or int(site_index) not in allowed:
                skipped += 1
                continue
            spider_name = str(SPIDERS.get(int(site_index)) or "")
            if spider_name and str(getattr(book, "source", "") or "") != spider_name:
                setattr(book, "source", spider_name)
            if self.library.add_book(int(site_index), book):
                added += 1
                if self.side_panel._ensure_yaml_book_entry_for_library_book(int(site_index), book, apply_default_weekdays=True):
                    yaml_books_changed = True
            else:
                skipped += 1
        if yaml_books_changed:
            self.store.save(self.config)
            self.config = self.store.load()
        self.refresh_library()
        notify.show("success", title="", content=t("已添加 %s 项本地收藏，跳过 %s 个重复/不支持项", added, skipped),
            orient=Qt.Horizontal, position=InfoBarPosition.BOTTOM, duration=2500, parent=self)

    def refresh_library(self) -> None:
        board = self.library_board
        cover = self.cover_session
        if board is None or cover is None:
            return
        if self._selected_card_key and self.side_panel._side_dirty:
            self.side_panel.stage_current_card_draft(self._selected_card_key)
        kept = board.refresh(library=self.library, selected_card_key=self._selected_card_key, count_label=self.library_count_label)
        if kept:
            self._on_card_selected(kept)
        else:
            self._selected_card_key = None
            self.side_panel._sync_card_conf_panel(None)
        cover.start_dl_scan()

    def server_mode_switch_blockers(self) -> list[str]:
        if self.task_mgr.get_running_tasks():
            return ["subscribe task"]
        return []

    def import_preview_books(self) -> None:
        preview_manager = self.gui.preview_mgr
        if not preview_manager.books_cache:
            raise ValueError("open a preview with books before importing")
        browser = self.gui.BrowserWindow
        if not browser or not browser.page_runtime.page_ready:
            raise ValueError("open the current preview before importing")
        # Subscribe push is mangaCard-only — never JM/ero specials.
        is_manga_like = bool(preview_manager.is_manga)
        browser.subscription.configure_entry(is_manga_like=is_manga_like)
        if is_manga_like:
            browser.subscription.enter_selection()
        browser.show()
        browser.raise_()
        browser.activateWindow()

    async def publish_share_card(self):
        if self.config.publish is not None:
            raise ValueError("share_card already published")
        enabled_books = [
            entry
            for entry in self.library.book_entries(yaml_books=self.config.books)
            if bool(entry.enabled)
            and (site_index := LocalLibraryStore.site_index_for_name(entry.site)) is not None
            and int(site_index) in subscribe_site_indexes()
        ]
        if not enabled_books:
            raise ValueError("at least one library book is required before publishing share_card")

        token = self._require_discord_token()
        worker = self._worker_client_factory(token)
        registration = await self._register_publish_bid(worker, enabled_books[0])
        share_api = self._share_api_factory(token)
        result = await self._publish_share_card(share_api=share_api, book_names=[book.title for book in enabled_books])
        self.config.publish = PublishSection(
            bid=registration.bid,
            share_card=ShareCard(posted_at=result.posted_at, discord_channel=result.discord_channel,
                discord_message_id=result.discord_message_id),
        )
        self.store.save(self.config)
        self.config = self.store.load()
        self.side_panel._load_config_into_widgets()
        return result

    def has_active_work(self) -> bool:
        return bool(self.task_mgr.get_running_tasks())

    def shutdown(self) -> None:
        self._closing = True
        self._content_hydrated = False
        self.cover_session.shutdown(wait=True)
        self.library_board.clear_cards()

    def _build_ui(self) -> None:
        """ComfyJobsDialog shell: header + ScrollArea/FlowLayout hero + status bar + side rail."""
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(8)

        self.header_shell = QFrame(self)
        self.header_shell.setObjectName("SubscribeHeaderShell")
        header = QVBoxLayout(self.header_shell)
        header.setContentsMargins(12, 8, 12, 8)
        header.setSpacing(6)

        top_row = QHBoxLayout()
        top_row.setContentsMargins(0, 0, 0, 0)
        top_row.setSpacing(6)

        title_block = QWidget(self.header_shell)
        title_layout = VBoxLayout(title_block)
        title_layout.setContentsMargins(0, 0, 0, 0)
        title_layout.setSpacing(0)
        self.header_title = StrongBodyLabel(t("订阅管理"), title_block)
        self.header_title.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.library_count_label = CaptionLabel(t("%s 部", 0), title_block)
        self.library_count_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        title_layout.addWidget(self.header_title)
        title_layout.addWidget(self.library_count_label)
        top_row.addWidget(title_block)
        top_row.addStretch(1)

        self.check_now_btn = PrimaryPushButton(FIF.PLAY, t("立即巡检"), self.header_shell)
        self.check_now_btn.setObjectName("SubscribeCheckNowBtn")
        self.check_now_btn.clicked.connect(lambda _checked=False: self.run_check_now())
        top_row.addWidget(self.check_now_btn)

        self.batch_edit_btn = PushButton(FIF.EDIT, t("批量编辑"), self.header_shell)
        self.batch_edit_btn.setObjectName("SubscribeBatchEditBtn")
        self.batch_edit_btn.clicked.connect(self.open_batch_edit_dialog)
        top_row.addWidget(self.batch_edit_btn)

        self.import_preview_btn = TransparentToolButton(FIF.DOWNLOAD, self.header_shell)
        self.import_preview_btn.clicked.connect(self._import_preview_books_from_button)
        top_row.addWidget(self.import_preview_btn)

        self.refresh_btn = TransparentToolButton(FIF.SYNC, self.header_shell)
        self.refresh_btn.clicked.connect(lambda _checked=False: self.refresh_library())
        top_row.addWidget(self.refresh_btn)

        self.side_panel_btn = TransparentToolButton(FIF.MENU, self.header_shell)
        self.side_panel_btn.clicked.connect(self._toggle_side_panel)
        top_row.addWidget(self.side_panel_btn)
        header.addLayout(top_row)

        filter_row = QHBoxLayout()
        filter_row.setContentsMargins(0, 0, 0, 0)
        filter_row.setSpacing(8)

        self.site_filter_combo = ComboBox(self.header_shell)
        self.site_filter_combo.setMinimumWidth(128)
        self.site_filter_combo.addItem(t("全部"), userData=None)
        for site_index in sorted(subscribe_site_indexes()):
            label = SPIDERS_LABELS.get(site_index) or SPIDERS.get(site_index) or str(site_index)
            self.site_filter_combo.addItem(label, userData=int(site_index))
        self.site_filter_combo.currentIndexChanged.connect(self._on_site_filter_changed)
        filter_row.addWidget(self.site_filter_combo)

        self.search_edit = LineEdit(self.header_shell)
        self.search_edit.setObjectName("SubscribeSearchEdit")
        self.search_edit.setPlaceholderText(t("筛选订阅书目（支持简繁）"))
        self.search_edit.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.search_edit.textChanged.connect(self._on_search_filter_changed)
        filter_row.addWidget(self.search_edit, 1)

        self.reset_filter_btn = PushButton(FIF.BROOM, t("重置筛选"), self.header_shell)
        self.reset_filter_btn.setObjectName("SubscribeResetFilterBtn")
        self.reset_filter_btn.clicked.connect(self.reset_filters)
        filter_row.addWidget(self.reset_filter_btn)
        header.addLayout(filter_row)

        root.addWidget(self.header_shell)

        body = QWidget(self)
        body.setObjectName("SubscribeBody")
        body_layout = QHBoxLayout(body)
        body_layout.setContentsMargins(0, 0, 0, 0)
        body_layout.setSpacing(10)

        self.cover_session = CoverSession(self,
            cards_by_key=lambda: self.library_board.cards_by_key if self.library_board else {},
            cards=lambda: self.library_board.cards if self.library_board else [], is_closing=lambda: self._closing)
        self.library_board = LibraryBoard(self, cover_session=self.cover_session,
            on_card_selected=self._on_card_selected, on_card_delete_requested=self._on_card_delete_requested, parent=body)
        self.status_bar = QFrame(self.library_board)
        self.status_bar.setObjectName("SubscribeStatusBar")
        self.status_bar.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        status_layout = QHBoxLayout(self.status_bar)
        status_layout.setContentsMargins(10, 6, 10, 6)
        status_layout.setSpacing(16)
        self.last_run_label = CaptionLabel(t("上次执行：%s", "-"), self.status_bar)
        self.last_run_label.setObjectName("SubscribeStatusLastRun")
        self.next_run_label = CaptionLabel(t("下次执行：%s", "-"), self.status_bar)
        self.next_run_label.setObjectName("SubscribeStatusNextRun")
        status_layout.addWidget(self.last_run_label, 0)
        status_layout.addWidget(self.next_run_label, 0)
        status_layout.addStretch(1)
        self.library_board.attach_status_bar(self.status_bar)
        body_layout.addWidget(self.library_board, 1)

        self.side_panel = SubscribeSidePanel(self, body)
        body_layout.addWidget(self.side_panel, 0)
        root.addWidget(body, 1)

    def _toggle_side_panel(self) -> None:
        self._side_panel_expanded = not self._side_panel_expanded
        self.side_panel.setVisible(self._side_panel_expanded)

    def _on_site_filter_changed(self, *_args) -> None:
        if self.side_panel._loading:
            return
        value = self.site_filter_combo.currentData()
        if value is not None:
            value = int(value)
        _SubscribeFilterStateStore.write(value)
        if self.library_board is not None:
            self.library_board.filter_site_index = value
        self.refresh_library()

    def _on_search_filter_changed(self, text: str) -> None:
        if self.library_board is not None:
            self.library_board.filter_query = str(text or "").strip()
        self.refresh_library()

    def reset_filters(self) -> None:
        """Reset site filter dropdown and search box to defaults, clearing saved filter state."""
        _SubscribeFilterStateStore.clear()
        with QSignalBlocker(self.site_filter_combo), QSignalBlocker(self.search_edit):
            self.site_filter_combo.setCurrentIndex(0)
            self.search_edit.clear()
        if self.library_board is not None:
            self.library_board.filter_site_index = None
            self.library_board.filter_query = ""
        self.refresh_library()

    def run_check_now(
        self,
        *,
        retry_payload: dict | None = None,
        background: bool = True,
    ) -> bool:
        """Trigger an immediate manual subscription check cycle."""
        if self.task_mgr.is_task_running("subscribe-check-now"):
            self.last_run_label.setText(t("提示：立即巡检正在进行中"))
            return False

        payload = retry_payload if isinstance(retry_payload, dict) else {}
        customname = str(payload.get("customname") or self.store.customname or "default").strip()
        target_store = self.store if customname == self.store.customname else SubscriptionStore(customname)

        def _execute_runner():
            from utils.tray.subscription_runner import SubscriptionRunner

            if callable(self._runner_factory):
                runner = self._runner_factory(target_store)
            else:
                runner = SubscriptionRunner(store=target_store, library_store=self.library)
            try:
                return runner.run_once(trigger="manual")
            finally:
                runner.shutdown()

        self.check_now_btn.setEnabled(False)
        self.check_now_btn.setText(t("巡检中..."))
        self.last_run_label.setText(t("正在执行立即巡检…"))

        if not background or self._runner_factory is not None:
            try:
                summary = _execute_runner()
            except Exception as exc:
                self._on_check_now_errored(str(exc), customname=customname)
                return False
            self._on_check_now_succeeded(summary, customname=customname)
            return True

        started = self.task_mgr.execute_task(
            "subscribe-check-now",
            TaskConfig(
                task_func=_execute_runner,
                success_callback=lambda res: self._on_check_now_succeeded(res, customname=customname),
                error_callback=lambda err: self._on_check_now_errored(err, customname=customname),
                show_tooltip=False,
                show_success_info=False,
                show_error_info=False,
            ),
        )
        if not started:
            self.check_now_btn.setEnabled(True)
            self.check_now_btn.setText(t("立即巡检"))
            return False
        return True

    def _on_check_now_succeeded(self, summary, *, customname: str | None = None) -> None:
        self.check_now_btn.setEnabled(True)
        self.check_now_btn.setText(t("立即巡检"))
        self._refresh_status_bar()
        self.refresh_library()

    def _on_check_now_errored(self, error_msg: str, *, customname: str | None = None) -> None:
        self.check_now_btn.setEnabled(True)
        self.check_now_btn.setText(t("立即巡检"))
        first_line = next((ln.strip() for ln in str(error_msg or "").splitlines() if ln.strip()), t("未知异常"))
        self.last_run_label.setText(t("上次执行：巡检异常（%s）", first_line[:36]))

    def select_prev_card(self) -> str | None:
        """Select previous card in current waterfall order for continuous editing."""
        if self.library_board is None:
            return None
        keys = self.library_board.ordered_card_keys()
        if not keys:
            return None
        if self._selected_card_key not in keys:
            target = keys[-1]
        else:
            idx = keys.index(self._selected_card_key)
            target = keys[(idx - 1) % len(keys)]
        self._on_card_selected(target)
        return target

    def select_next_card(self) -> str | None:
        """Select next card in current waterfall order for continuous editing."""
        if self.library_board is None:
            return None
        keys = self.library_board.ordered_card_keys()
        if not keys:
            return None
        if self._selected_card_key not in keys:
            target = keys[0]
        else:
            idx = keys.index(self._selected_card_key)
            target = keys[(idx + 1) % len(keys)]
        self._on_card_selected(target)
        return target

    def update_book_metadata(self, card_key: str, *, tags: list[str] | None = None, sub_dir: str | None = None) -> bool:
        """Update tags/sub_dir on a single library book and persist to pkl."""
        if self.library_board is None:
            return False
        card = self.library_board.cards_by_key.get(str(card_key or ""))
        if card is None:
            return False
        site_index = int(card.site_index)
        book_url = LocalLibraryStore.book_unique_url(card.book)
        if not book_url:
            return False
        books = self.library.load(site_index)
        updated = False
        for item in books:
            if LocalLibraryStore.book_unique_url(item) != book_url:
                continue
            if tags is not None:
                setattr(item, "tags", list(tags))
                setattr(card.book, "tags", list(tags))
            if sub_dir is not None:
                setattr(item, "sub_dir", str(sub_dir).strip())
                setattr(card.book, "sub_dir", str(sub_dir).strip())
            updated = True
            break
        if updated:
            self.library.save(site_index, books)
        return updated

    def batch_edit_books(
        self,
        card_keys: list[str] | set[str],
        *,
        tags: list[str] | None = None,
        sub_dir: str | None = None,
    ) -> int:
        """Batch-update tags and/or sub_dir across multiple selected library books (1 pkl write per site)."""
        if self.library_board is None or (tags is None and sub_dir is None):
            return 0
        by_site: dict[int, dict[str, object]] = defaultdict(dict)
        for raw_key in list(card_keys or ()):
            card = self.library_board.cards_by_key.get(str(raw_key or ""))
            if card is None:
                continue
            book_url = LocalLibraryStore.book_unique_url(card.book)
            if book_url:
                by_site[int(card.site_index)][book_url] = card

        count = 0
        for site_index, url_to_card in by_site.items():
            books = self.library.load(site_index)
            site_updated = False
            for item in books:
                url = LocalLibraryStore.book_unique_url(item)
                card = url_to_card.get(url)
                if card is None:
                    continue
                if tags is not None:
                    setattr(item, "tags", list(tags))
                    setattr(card.book, "tags", list(tags))
                if sub_dir is not None:
                    cleaned_dir = str(sub_dir).strip()
                    setattr(item, "sub_dir", cleaned_dir)
                    setattr(card.book, "sub_dir", cleaned_dir)
                site_updated = True
                count += 1
            if site_updated:
                self.library.save(site_index, books)
        if count:
            self.library_board.clear_batch_selection()
            self.refresh_library()
        return count

    def open_batch_edit_dialog(self) -> int:
        """Open lightweight batch-edit dialog for selected cards (Ctrl+click multi-select)."""
        if self.library_board is None:
            return 0
        targets = sorted(k for k in self.library_board.batch_selected_keys if k in self.library_board.cards_by_key)
        if not targets and self._selected_card_key and self._selected_card_key in self.library_board.cards_by_key:
            targets = [self._selected_card_key]
        if not targets:
            self.last_run_label.setText(t("提示：请先选择或 Ctrl+多选要批量编辑的订阅书目"))
            notify.show(
                "warning",
                title="", content=t("请先选择要批量编辑的订阅书目"),
                orient=Qt.Horizontal, position=InfoBarPosition.TOP, duration=3000, parent=self,
            )
            return 0
        dialog = QDialog(self)
        dialog.setObjectName("SubscribeBatchEditDialog")
        dialog.setWindowTitle(t("批量编辑 (%s 部)", len(targets)))
        lay = QVBoxLayout(dialog)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(8)
        tags_edit = LineEdit(dialog)
        tags_edit.setPlaceholderText(t("统一标签（逗号分隔，留空则不修改）"))
        clear_tags_check = CheckBox(t("清空已有标签"), dialog)
        subdir_edit = LineEdit(dialog)
        subdir_edit.setPlaceholderText(t("统一子目录（留空则不修改）"))
        clear_subdir_check = CheckBox(t("清空已有子目录"), dialog)
        lay.addWidget(tags_edit)
        lay.addWidget(clear_tags_check)
        lay.addWidget(subdir_edit)
        lay.addWidget(clear_subdir_check)
        row = QHBoxLayout()
        row.addStretch(1)
        ok_btn = PrimaryPushButton(t("应用"), dialog)
        ok_btn.clicked.connect(dialog.accept)
        row.addWidget(ok_btn)
        lay.addLayout(row)
        if not dialog.exec():
            return 0
        raw_tags = tags_edit.text().strip()
        raw_subdir = subdir_edit.text().strip()
        if clear_tags_check.isChecked():
            parsed_tags: list[str] | None = []
        else:
            parsed_tags = [t.strip() for t in raw_tags.split(",") if t.strip()] if raw_tags else None
        if clear_subdir_check.isChecked():
            parsed_subdir: str | None = ""
        else:
            parsed_subdir = raw_subdir if raw_subdir else None
        if parsed_tags is None and parsed_subdir is None:
            return 0
        return self.batch_edit_books(targets, tags=parsed_tags, sub_dir=parsed_subdir)

    def _sync_site_filter_from_gui(self) -> None:
        """Restore persisted filter if explicitly saved; otherwise follow SpiderGUI.chooseBox when manga site."""
        saved = _SubscribeFilterStateStore.read()
        if saved.get("has_saved"):
            raw_saved = saved.get("site_index")
            target = int(raw_saved) if raw_saved is not None and int(raw_saved) in subscribe_site_indexes() else None
        else:
            target = None
            choose_box = self.gui.chooseBox
            try:
                current = int(choose_box.currentIndex())
            except (TypeError, ValueError):
                current = 0
            if current in subscribe_site_indexes():
                target = current
        self.side_panel._loading = True
        try:
            matched = False
            for index in range(self.site_filter_combo.count()):
                data = self.site_filter_combo.itemData(index)
                if target is None and data is None:
                    self.site_filter_combo.setCurrentIndex(index)
                    matched = True
                    break
                if target is not None and data is not None and int(data) == int(target):
                    self.site_filter_combo.setCurrentIndex(index)
                    matched = True
                    break
            if not matched:
                self.site_filter_combo.setCurrentIndex(0)
            value = self.site_filter_combo.currentData()
            if value is not None:
                value = int(value)
            if self.library_board is not None:
                self.library_board.filter_site_index = value
        finally:
            self.side_panel._loading = False

    def _ensure_library_from_yaml(self) -> None:
        if not self.config.books:
            return
        self.library.ensure_books_from_yaml(self.config.books)

    def _refresh_status_bar(self) -> None:
        """Schedule chrome from cache + scheduler. Domain errors propagate to hook_exception."""
        last_text = t("上次执行：%s", "-")
        summary = self.schedule_cache.read_summary()
        if summary is not None:
            run = summary.get("run") or {}
            finished_at = str(run.get("finished_at") or "")
            if finished_at:
                elapsed = float(run.get("elapsed_sec") or 0.0)
                last_text = t("上次执行：%s", f"{self._relative_time(finished_at)} ({elapsed:.0f}s)")
        self.last_run_label.setText(last_text)

        next_text = t("下次执行：%s", "-")
        scheduler = SubscriptionScheduler(self.store.load, state_path=default_scheduler_state_path())
        next_run_at = scheduler.status().next_run_at
        if next_run_at is not None:
            next_text = t("下次执行：%s", next_run_at.strftime('%m-%d %H:%M'))
        self.next_run_label.setText(next_text)

    @staticmethod
    def _relative_time(iso_z: str) -> str:
        moment = datetime.fromisoformat(iso_z.replace("Z", "+00:00"))
        delta = datetime.now(timezone.utc) - moment
        seconds = max(0, int(delta.total_seconds()))
        if seconds < 60:
            return t("刚刚")
        if seconds < 3600:
            return t("%s分钟前", seconds // 60)
        if seconds < 86400:
            return t("%s小时前", seconds // 3600)
        return t("%s天前", seconds // 86400)

    def _on_card_selected(self, card_key: str) -> None:
        key = str(card_key or "")
        if not key:
            return
        if self._selected_card_key and self._selected_card_key != key and self.side_panel._side_dirty:
            self.side_panel.stage_current_card_draft(self._selected_card_key)
        self._selected_card_key = key
        if self.library_board is not None:
            self.library_board.set_selection_visual(key)
        if not self._side_panel_expanded:
            self._side_panel_expanded = True
            self.side_panel.setVisible(True)
        self.side_panel._sync_card_conf_panel(key)

    def _on_card_delete_requested(self, card_key: str) -> None:
        """Delete the yml schedule row and library join, then drop the card."""
        key = str(card_key or "")
        board = self.library_board
        if board is None:
            return
        card = board.cards_by_key.get(key)
        if card is None:
            return
        site_index = int(card.site_index)
        book_url = LocalLibraryStore.book_unique_url(card.book)
        site_name = LocalLibraryStore.book_site(card.book, site_index=site_index)
        title = LocalLibraryStore.book_title(card.book) or key
        if not book_url:
            self._show_error(t("无法删除订阅：缺少书目 URL · %s", title))
            return

        books_backup = copy.deepcopy(self.config.books)
        yaml_saved = False
        try:
            yaml_removed = remove_yaml_book(self.config, site_name, book_url)
            if yaml_removed:
                self.store.save(self.config)
                yaml_saved = True
            library_removed = self.library.remove_url(site_index, book_url)
        except Exception as error:
            self.config.books = books_backup
            if yaml_saved:
                try:
                    self.store.save(self.config)
                except Exception:
                    self.gui.log.exception("Failed rolling back subscription yml after library remove error")
            self.gui.log.exception("Failed deleting subscription card %s", key)
            self._show_error(t("删除订阅失败，请查看日志"))
            return
        self.side_panel.discard_staged_card_draft(key)
        if not yaml_removed and not library_removed:
            # Stale card only: no persistence row claimed this delete.
            if self._selected_card_key == key:
                self._selected_card_key = None
                self.side_panel._sync_card_conf_panel(None)
            board.remove_card(key)
            board.show_empty_after_delete(self.library_count_label)
            return

        if self._selected_card_key == key:
            self._selected_card_key = None
            self.side_panel._sync_card_conf_panel(None)
        board.remove_card(key)
        board.show_empty_after_delete(self.library_count_label)
        notify.show("success", title="", content=t("已删除订阅 · %s", title), orient=Qt.Horizontal,
            position=InfoBarPosition.BOTTOM, duration=2200, parent=self)

    def _run_ui_action(self, action) -> None:
        """Slot-safe: log traceback and show InfoBar — never re-raise into sys.excepthook white box."""
        try:
            action()
        except Exception as exc:
            self.gui.log.exception("Subscribe UI action failed")
            self._show_error(str(exc))

    def _show_error(self, message: str) -> None:
        notify.show("error", title="", content=message, orient=Qt.Horizontal, position=InfoBarPosition.BOTTOM, duration=5000, parent=self)

    def _import_preview_books_from_button(self) -> None:
        def action() -> None:
            self.import_preview_books()
            notify.show("info", title="", content=t("已切回预览，勾选后点击「加入订阅」"),
                orient=Qt.Horizontal, position=InfoBarPosition.BOTTOM, duration=2500, parent=self)

        self._run_ui_action(action)

    def _require_discord_token(self) -> str:
        token = str(getattr(conf, "discord_share_user_token", "") or "").strip()
        if not token:
            raise ValueError("discord_share_user_token is required")
        return token

    def _default_share_api_factory(self, token: str):
        return DiscordShareAPI(token=token, api_base=CGS_DISCORD_SHARE_API)

    def _default_worker_client_factory(self, token: str):
        return WorkerIndexClient(token=token)

    async def _register_publish_bid(self, worker, book_entry: object):
        return await worker.register_bid(site=str(getattr(book_entry, "site", "") or ""),
            title=str(getattr(book_entry, "title", "") or ""), url=str(getattr(book_entry, "url", "") or ""))

    async def _publish_share_card(self, *, share_api, book_names: list[str]):
        return await share_api.publish_share_card(
            channel_id=CGS_METADATA_CHANNEL_ID, book_names=book_names, customname=self.store.customname)
