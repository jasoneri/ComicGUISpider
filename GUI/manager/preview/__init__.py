import contextlib
import json
from pathlib import Path
import time

from PySide6.QtWebChannel import QWebChannel
from PySide6.QtWidgets import QApplication

from GUI.core.font import font_color
from GUI.types import GUIFlowStage, PreviewRequestState, SearchLifecycleState
from GUI.thread.preview import PreviewWorker
from GUI.manager.preview.loading import PreviewLoadingController, PreviewLoadingReason
from GUI.manager.preview.follow import FollowController
from GUI.manager.preview.local_state import resolve_local_book_dir
from GUI.manager.preview.manga import MangaPreviewFeature
from GUI.manager.preview.ero import EroPreviewFeature
from GUI.manager.preview.fix import FixPreviewFeature
from GUI.uic.qfluent import MonkeyPatch as FluentMonkeyPatch
from utils.i18n import t
from utils import curr_os, select
from utils.website import GuiSiteRuntime
from variables import SPIDERS, Spider


class PreviewMgr:
    def __init__(self, gui):
        self.gui = gui
        self.site_index = 0
        self.gui_site_runtime: GuiSiteRuntime | None = None  # CGS001 choose-box preview flow
        self.books_cache = {}
        self.downloaded_book_ids = set()
        self.update_deltas: dict[str, dict] = {}
        self.context_book_meta: dict[str, dict] = {}
        self._worker = None  # CGS001 create_worker()
        self._generation = 0
        self._session_id = 0
        self._current_page = 1
        self._target_page = None
        self._active_keyword = ""
        self._is_local_mode = False
        self._page_channel = None
        self._page_channel_page = None
        self._page_bridge = None
        self._interactive_browser = None
        self._retired_workers = []
        self.loading = PreviewLoadingController(self)
        self.follow = FollowController(self)
        self._manga = MangaPreviewFeature(self)
        self._ero = EroPreviewFeature(self)
        self._fix = FixPreviewFeature(self)
        self.gui.destroyed.connect(self._stop_workers_blocking)

    @property
    def is_manga(self):
        return self.site_index in Spider.mangas()

    @property
    def is_fix(self):
        return self.site_index == Spider.JM

    @property
    def is_pageable(self):
        return self.site_index in SPIDERS and not self._is_local_mode

    @property
    def worker(self):
        return self._worker

    @property
    def channel(self):
        return self._page_channel

    @property
    def _active(self):
        if self.is_manga:
            return self._manga
        if self.is_fix:
            return self._fix
        return self._ero

    @property
    def episodes_cache(self):
        if self.is_fix:
            return self._fix.episodes_cache
        return self._manga.episodes_cache

    def shutdown(self):
        self._generation += 1
        self.loading.end_all()
        self.gui_site_runtime = None
        self._active_keyword = ""
        self.downloaded_book_ids.clear()
        self.update_deltas.clear()
        self.context_book_meta.clear()
        self.reset_preview_page()
        self.follow.reset()
        self._manga.shutdown()
        self._ero.shutdown()
        self._fix.shutdown()
        self._stop_workers_blocking()

    def handle_choosebox_changed(self, index, gui_site_runtime: GuiSiteRuntime | None):
        self._generation += 1
        self.site_index = index
        self.gui_site_runtime = gui_site_runtime
        self._session_id = 0
        self._active_keyword = ""
        self._manga.check_lc_completer()
        self._fix.check_lc_completer()
        self._is_local_mode = False
        self._current_page = 1
        self._target_page = None
        self.books_cache.clear()
        self.downloaded_book_ids.clear()
        self.update_deltas.clear()
        self.context_book_meta.clear()
        self.reset_preview_page()
        self.follow.reset()
        self._manga.reset()
        self._ero.reset()
        self._fix.reset()
        self.gui.pageEdit.setValue(1)
        if index in SPIDERS and gui_site_runtime is not None:
            self.create_worker(gui_site_runtime)    # REMARK[260501]: preprocessMgr 没处理好暂时没法删除
        else:
            self._stop_worker()
            if getattr(self.gui, 'BrowserWindow', None):
                self.gui._destroy_browser_window()
        self.gui.refresh_lifecycle_state()

    def begin_preview_session(self):
        self._session_id += 1
        self._reset_page_state()
        return self._session_id

    def reset_preview_page(self):
        self._reset_page_state()
        browser = getattr(self.gui, "BrowserWindow", None)
        if browser:
            browser.set_ensure_handler()
            browser.set_close_handler()

    def show_preview(self, *, ensure_handler=None, reload_tf=True, bridge=None):
        browser = self.gui.present_browser(
            ensure_handler=ensure_handler,
            ensure_result_kind="preview_submit" if ensure_handler is not None else "checked_ids",
            close_handler=self._on_preview_window_closed,
            enable_page_frame=True,
            reload_tf=reload_tf,
        )
        page = browser.view.page()
        self._ensure_web_channel(page, bridge)
        self._bind_page_interactive(browser)
        browser.subscription.configure_entry(is_manga_like=bool(self.is_manga))
        browser.dedup_status.sync()
        return browser

    def apply_dedup_state(self, enabled: bool) -> None:
        """Re-apply deduplication state immediately to any active live preview page."""
        is_enabled = bool(enabled)
        browser = getattr(self.gui, "BrowserWindow", None)
        ags_mgr = getattr(self.gui, "ags_mgr", None)
        clip_mgr = getattr(self.gui, "clip_mgr", None)

        if getattr(ags_mgr, "is_triggered", False) is True and isinstance(getattr(ags_mgr, "infos", None), dict):
            if browser and browser.page_runtime.page_ready:
                if not is_enabled:
                    browser.page_runtime.run_js(
                        "if (window.previewRuntime && typeof window.previewRuntime.clearDownloaded === 'function') "
                        "window.previewRuntime.clearDownloaded();"
                    )
                else:
                    downloaded_md5s = self.gui.download_state.downloaded_md5s(ags_mgr.infos.values())
                    dled_bidxes = [
                        key for key, obj in ags_mgr.infos.items()
                        if hasattr(obj, "id_and_md5") and obj.id_and_md5()[1] in downloaded_md5s and not getattr(obj, "episodes", None)
                    ]
                    if dled_bidxes:
                        browser.page_runtime.run_js(f"previewRuntime.markDownloaded({json.dumps(dled_bidxes)}, [])")
            return

        if getattr(clip_mgr, "is_triggered", False) is True and isinstance(getattr(clip_mgr, "infos", None), dict):
            if browser and browser.page_runtime.page_ready:
                if not is_enabled:
                    browser.page_runtime.run_js(
                        "if (window.previewRuntime && typeof window.previewRuntime.clearDownloaded === 'function') "
                        "window.previewRuntime.clearDownloaded();"
                    )
                else:
                    downloaded_md5s = self.gui.download_state.downloaded_md5s(clip_mgr.infos.values())
                    dled_bidxes = [
                        key for key, obj in clip_mgr.infos.items()
                        if hasattr(obj, "id_and_md5") and obj.id_and_md5()[1] in downloaded_md5s and getattr(obj, "from_book", None) is None
                    ]
                    if dled_bidxes:
                        browser.page_runtime.run_js(f"previewRuntime.markDownloaded({json.dumps(dled_bidxes)}, [])")
            return

        self._active.apply_dedup_state(is_enabled)

    def _lookup_book(self, book_key: str):
        key = str(book_key)
        ags_mgr = getattr(self.gui, "ags_mgr", None)
        ags_infos = getattr(ags_mgr, "infos", None) if ags_mgr is not None else None
        if getattr(ags_mgr, "is_triggered", False) is True and isinstance(ags_infos, dict) and key in ags_infos:
            return ags_infos[key], True
        book = self.books_cache.get(key)
        if book is not None:
            return book, False
        if isinstance(ags_infos, dict) and key in ags_infos:
            return ags_infos[key], True
        return None, False

    def handle_tag_search(self, tag: str, *, aggregate: bool = False) -> bool:
        """Left-click fills current-site search input; middle/Ctrl-click jumps to AggrSearchView on Spider.aggr() sites."""
        keyword = str(tag or "").strip()
        if not keyword:
            return False
        in_ags = getattr(getattr(self.gui, "ags_mgr", None), "is_triggered", False) is True
        if not aggregate or (self.site_index not in Spider.aggr() and not in_ags):
            search_input = getattr(self.gui, "searchinput", None)
            if search_input is not None:
                search_input.setText(keyword)
            return True
        ensure_ws = getattr(self.gui, "ensure_toolWorkspaceWindow", None)
        if not callable(ensure_ws):
            return False
        workspace = ensure_ws(initial_tab="asInterface")
        page = workspace.show_page("asInterface")
        if page is not None and hasattr(page, "trigger_external_search"):
            page.trigger_external_search(keyword)
            return True
        return False

    def open_book_local_folder(self, book_key: str) -> str | None:
        book, from_ags = self._lookup_book(book_key)
        if book is None:
            return None
        sv_path = None
        if from_ags:
            raw_sv = getattr(getattr(self.gui, "ags_mgr", None), "sv_path", None)
            if isinstance(raw_sv, (str, Path)):
                sv_path = Path(raw_sv)
        folder = resolve_local_book_dir(book, sv_path=sv_path)
        if folder is None or not folder.exists():
            return None
        target = folder.parent if folder.is_file() else folder
        curr_os.open_folder(target)
        return str(target)

    def add_book_preset(self, book_key: str, term: str = "") -> str | None:
        book, _from_ags = self._lookup_book(book_key)
        target_site = int(self.site_index or 0)
        if target_site <= 0 and book is not None:
            source = str(getattr(book, "source", "") or "").strip()
            target_site = next((int(idx) for idx, name in SPIDERS.items() if name == source), 0)
        if target_site <= 0:
            return None
        candidate = str(term or "").strip()
        if not candidate:
            if book is None:
                return None
            artist = str(getattr(book, "artist", "") or "").strip()
            if artist and artist != "-":
                candidate = artist.split(",")[0].strip()
            if not candidate:
                raw_tags = getattr(book, "tags", None) or ()
                for t_item in raw_tags:
                    cleaned_tag = str(t_item or "").strip()
                    if cleaned_tag:
                        candidate = cleaned_tag
                        break
            if not candidate:
                candidate = str(getattr(book, "name", "") or "").strip()
        if not candidate or candidate == "-":
            return None
        FluentMonkeyPatch.add_to_completer(candidate, target_site, self.gui)
        return candidate

    def request_update_book(self, book_key: str, mode: str = "overwrite") -> bool:
        """Submit revised/updated book either overwriting all pages or fetching only new pages."""
        key = str(book_key)
        book, _from_ags = self._lookup_book(key)
        if book is None:
            return False
        book._allow_update_redownload = True
        info = self.update_deltas.get(key) or {}
        recorded = int(info.get("recordedPages") or 0)
        remote = int(info.get("remotePages") or 0)
        if mode == "append_missing" and remote > recorded > 0:
            book.download_pages = tuple(range(recorded + 1, remote + 1))
            book.page_name_count = remote
        else:
            if hasattr(book, "download_pages"):
                book.download_pages = None
        if self.is_fix and getattr(book, "pages", None) is None:
            self._fix._submit_direct_books([book])
            return True
        sel_mgr = getattr(self.gui, "sel_mgr", None)
        if sel_mgr is not None:
            sel_mgr.submit_decision("BOOK", [book], flow_stage=getattr(self.gui, "flow_stage", None))
            return True
        return False

    def publish_share_books(self, books):
        first = books[0]
        site_index = next((idx for idx, spider_name in SPIDERS.items() if spider_name == getattr(first, "source", "")), None)
        if self.gui.chooseBox.currentIndex() != site_index:
            self.gui.chooseBox.setCurrentIndex(site_index)
        self.begin_preview_session()
        self.gui.flow_stage = GUIFlowStage.SEARCHED
        self._current_page = 1
        self._target_page = None
        self._active.publish(books)

    def _legacy_run_js(self, js, session_id):
        if session_id != self._session_id:
            return False
        browser = getattr(self.gui, "BrowserWindow", None)
        if browser:
            browser.page_runtime.run_js(js)
            return True
        return False

    def send_command(self, cmd_type, payload, session_id=None):
        sid = self._session_id if session_id is None else session_id
        if sid != self._session_id:
            return False
        browser = getattr(self.gui, "BrowserWindow", None)
        if not browser or not browser.page_runtime.page_ready:
            return False
        envelope = json.dumps({"type": cmd_type, "sid": sid, "payload": payload}, ensure_ascii=False)
        browser.page_runtime.run_js(f"window.previewCommandBus.dispatch({envelope});")
        return True

    def show_online_favorites(self, books):
        """线上收藏 BookInfo 列表 → 正式 preview 网格 (manga/fix/ero)。

        ehentai 等 specials 走 EroPreviewFeature.publish (index.html), 与搜索同路基;
        禁止因 is_manga/is_form 收窄而拒绝已支持 FavoritesSpec 的站。
        """
        active = self._active
        if not hasattr(active, "_show_online_fav"):
            self.gui.say(
                font_color(t("当前站点预览类型不支持线上收藏网格"), cls="theme-warning"),
                ignore_http=True,
            )
            return
        active._show_online_fav(books)
        self.gui.flow_stage = GUIFlowStage.SEARCHED
        self.gui.update_search_ui(request=PreviewRequestState.Idle)

    def on_spreview_clicked(self, keyword=None):
        keyword = keyword or self.gui.searchinput.text().strip()
        if not keyword:
            return

        self.gui.update_search_ui(
            session=SearchLifecycleState.Locked,
            request=PreviewRequestState.Running,
        )
        self._active_keyword = keyword
        self._target_page = 1
        if keyword == t("本地收藏"):
            self._active._show_local_fav()
            self.gui.flow_stage = GUIFlowStage.SEARCHED
            self.gui.update_search_ui(request=PreviewRequestState.Idle)
            return
        if keyword == t("线上收藏") and hasattr(self._active, "_show_online_fav"):
            # 线上收藏: 与右键同一 fetch 入口 → 正式网格 (manga/form/ero), 不发起 search worker
            self.gui.update_search_ui(request=PreviewRequestState.Idle)
            self.gui._fetch_online_favorites()
            return

        self._is_local_mode = False
        self.books_cache.clear()
        if self.is_manga:
            self._manga.episodes_cache.clear()
        elif self.is_fix:
            self._fix.episodes_cache.clear()
        if self._worker:
            self.loading.begin(PreviewLoadingReason.SEARCH_INITIAL)
            self._worker.enqueue("search", keyword, page=1)
            return
        self.gui.update_search_ui(request=PreviewRequestState.Idle)

    def navigate_to(self, target_page: int):
        keyword = self._active_keyword.strip()
        if self.gui.search_ui_state.request is PreviewRequestState.Running or not keyword or self._is_local_mode:
            return
        if target_page < 1 or target_page == self._current_page:
            return
        if not self.on_before_page_turn():
            # Bulk-confirm declined: stay on the current page, keep the
            # selection untouched, never start paging/loading/enqueue.
            return
        self.gui.update_search_ui(request=PreviewRequestState.Running)
        self._target_page = target_page
        self.begin_preview_session()
        if self._worker:
            self.loading.begin(PreviewLoadingReason.PAGING)
            self._worker.enqueue("search", keyword, page=target_page)
            return
        self.gui.update_search_ui(request=PreviewRequestState.Idle)

    def submit_browser_selection(self):
        browser = getattr(self.gui, "BrowserWindow", None)
        if not browser:
            return
        idxes = f"{str(browser.output)}"
        cache = {int(k): v for k, v in self.books_cache.items()}
        selected_books = select(idxes, cache)
        self.gui.sel_mgr.submit_decision(
            "BOOK", selected_books, flow_stage=self.gui.flow_stage
        )

    def on_before_page_turn(self) -> bool:
        if self.is_manga or self.is_fix:
            return bool(self._active.submit_page_selections())
        self.submit_browser_selection()
        return True

    def _on_empty_search_done(self):
        self.loading.end_all()
        target_page = self._target_page
        self._target_page = None
        self._is_local_mode = False
        if target_page in (None, 1):
            self._current_page = 1
            self.gui.flow_stage = GUIFlowStage.IDLE
            self.gui.clean_preview()
        self.gui.pageEdit.setValue(self._current_page)
        self.gui.update_search_ui(request=PreviewRequestState.Idle)
        self.gui.say(f"<br>{'✈' * 15}<br>{font_color(t('什么意思？唔……就是你搜的在放✈(飞机)<br>翻页的话就是这页之后没列表了，非翻页的话看看浏览器链接是否也没 / 重开换种姿势再搜'), cls='theme-err', size=4)}", 
                     ignore_http=True)

    def _on_search_done(self, generation, _keyword, site_index, books):
        if generation != self._generation or site_index != self.site_index:
            return
        if not books:
            return self._on_empty_search_done()
        if self._target_page is not None:
            self._current_page = self._target_page
            self._target_page = None
        self.gui.pageEdit.setValue(self._current_page)
        self._is_local_mode = False
        self.gui.flow_stage = GUIFlowStage.SEARCHED
        self.gui.update_search_ui(request=PreviewRequestState.Idle)
        self.loading.end_all()
        self._active.publish(books)

    def _on_search_error(self, generation, _keyword, site_index, error):
        if generation != self._generation or site_index != self.site_index:
            return
        self.gui.log.error(error)
        self._on_empty_search_done()

    def create_worker(self, gui_site_runtime: GuiSiteRuntime):
        self._stop_worker()
        self._worker = PreviewWorker(
            self.gui,
            thread_site_runtime=gui_site_runtime.create_thread_site_runtime(),
            generation=self._generation,
        )
        self._worker.search_done.connect(self._on_search_done)
        self._worker.search_error.connect(self._on_search_error)
        ep_handler = self._fix if self.is_fix else self._manga
        self._worker.episodes_done.connect(ep_handler.on_episodes_done)
        self._worker.episodes_error.connect(ep_handler.on_episodes_error)
        self._worker.pages_done.connect(ep_handler.on_pages_done)
        self._worker.cover_done.connect(self.gui.task_mgr.on_cover_preload_success)
        self._worker.cover_error.connect(self.gui.task_mgr.on_cover_preload_error)
        self._worker.start()
        return self._worker

    @staticmethod
    def _disconnect_worker_signals(worker: PreviewWorker):
        for signal in (
            worker.search_done,
            worker.search_error,
            worker.episodes_done,
            worker.pages_done,
            worker.cover_done,
            worker.cover_error,
        ):
            with contextlib.suppress(TypeError):
                signal.disconnect()

    def _stop_worker(self, *_):
        worker = self._worker
        if worker is None:
            return
        self._disconnect_worker_signals(worker)
        self._worker = None
        self._retire_worker(worker)

    def _retire_worker(self, worker: PreviewWorker):
        if worker in self._retired_workers:
            return
        if not worker.isRunning():
            worker.deleteLater()
            return
        self._retired_workers.append(worker)
        worker.finished.connect(lambda w=worker: self._release_retired_worker(w))
        worker.stop()

    def _release_retired_worker(self, worker: PreviewWorker):
        with contextlib.suppress(ValueError):
            self._retired_workers.remove(worker)
        with contextlib.suppress(RuntimeError):
            worker.deleteLater()

    def _stop_workers_blocking(self, *_):
        workers = []
        if self._worker is not None:
            workers.append(self._worker)
            self._worker = None
        workers.extend(self._retired_workers)
        self._retired_workers.clear()
        if not workers:
            return

        seen = set()
        workers = [worker for worker in workers if not (id(worker) in seen or seen.add(id(worker)))]
        for worker in workers:
            self._disconnect_worker_signals(worker)
            worker.stop()
        deadline = time.monotonic() + 5.0
        for worker in workers:
            while worker.isRunning() and time.monotonic() < deadline:
                worker.wait(100)
                QApplication.processEvents()
            if worker.isRunning():
                raise RuntimeError("preview worker failed to stop within 5 seconds")
            with contextlib.suppress(RuntimeError):
                worker.deleteLater()

    def _log_page_debug(self, message: str):
        logger = getattr(self.gui, "log", None)
        if logger:
            logger.debug(f"[preview.js] {message}")

    def _ensure_web_channel(self, page, bridge):
        if bridge is None:
            self._page_channel = None
            self._page_channel_page = None
            self._page_bridge = None
            return
        if self._page_channel and self._page_channel_page is page and self._page_bridge is bridge:
            return
        self._page_channel = QWebChannel(page)
        self._page_channel.registerObject("bridge", bridge)
        page.setWebChannel(self._page_channel)
        self._page_channel_page = page
        self._page_bridge = bridge
        self._log_page_debug("installed QWebChannel on preview page")

    def _bind_page_interactive(self, browser):
        if self._interactive_browser is browser:
            return
        self._unbind_page_interactive()
        browser.pageInteractive.connect(self._on_browser_page_ready)
        self._interactive_browser = browser

    def _unbind_page_interactive(self):
        if self._interactive_browser is None:
            return
        with contextlib.suppress(TypeError, RuntimeError):
            self._interactive_browser.pageInteractive.disconnect(self._on_browser_page_ready)
        self._interactive_browser = None

    def _reset_page_state(self):
        self._unbind_page_interactive()
        self._page_channel = None
        self._page_channel_page = None
        self._page_bridge = None

    def _on_browser_page_ready(self, reason, elapsed_ms):
        session_id = self._session_id
        self._log_page_debug(
            f"page ready session={session_id} reason={reason} elapsed_ms={elapsed_ms:.1f}"
        )
        self._active._on_page_ready(session_id)

    def _on_preview_window_closed(self, browser, event):
        self._reset_page_state()
        event.ignore()

        def _save_and_close(html):
            if html and self.gui.tf:
                with open(self.gui.tf, "w", encoding="utf-8") as f:
                    f.write(html)
            browser.close()

        def _on_snapshot_error(exc):
            logger = getattr(self.gui, "log", None)
            if logger:
                logger.warning(f"preview close snapshot failed: {exc}")
            _save_and_close("")

        browser.page_runtime.page_to_html(
            _save_and_close,
            description="preview close HTML snapshot",
            error_callback=_on_snapshot_error,
        )
