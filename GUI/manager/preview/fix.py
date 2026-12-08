from PySide6.QtCore import QThreadPool

from utils import conf
from utils.preview import PreviewByFixHtml, El
from GUI.manager.preview.loading import PreviewLoadingReason
from GUI.manager.preview.manga import MangaPreviewFeature, _BookMd5DedupRunnable


class FixPreviewFeature(MangaPreviewFeature):
    def __init__(self, mgr):
        super().__init__(mgr)
        self._inflight_book_pages = {}
        self._book_dedup_runnable = None

    @staticmethod
    def is_episode_card(book) -> bool:
        return bool(getattr(book, "is_episode_card", None) or getattr(book, "episodes", None))

    def _clear_fix_state(self):
        self._inflight_book_pages.clear()
        self._book_dedup_runnable = None
        self.mgr.update_deltas.clear()

    def _has_submit_inflight(self) -> bool:
        return bool(self._inflight_pages or self._inflight_book_pages)

    def publish(self, books):
        self.mgr.begin_preview_session()
        self._inflight_books.clear()
        self._clear_fix_state()
        self.mgr.books_cache = {str(book.idx): book for book in books}
        self.mgr.downloaded_book_ids.clear()
        self.mgr.update_deltas.clear()
        self.episodes_cache.clear()
        self.gui.clean_temp_file()
        upper_cards = []
        lower_cards = []
        ero_el = El(None)
        manga_el = El("manga")
        direct_books = []
        for book in books:
            if self.is_episode_card(book):
                lower_cards.append(manga_el.create_from_book(book))
            else:
                upper_cards.append(ero_el.create_from_book(book))
                direct_books.append(book)
        self.gui.tf = PreviewByFixHtml.created_temp_html(
            upper_html="\n".join(upper_cards),
            lower_html="\n".join(lower_cards),
        )
        self.mgr.show_preview(
            ensure_handler=self._handle_submit_request,
            bridge=self.bridge,
        )
        self._start_book_dedup(self.mgr._session_id, direct_books)

    def shutdown(self):
        self._clear_fix_state()
        super().shutdown()

    def reset(self):
        self._clear_fix_state()
        super().reset()

    def _start_book_dedup(self, session_id: int, direct_books: list) -> None:
        if not conf.isDeduplicate or not direct_books:
            return
        runnable = _BookMd5DedupRunnable(session_id, direct_books, self.gui.download_state)
        runnable.signals.done.connect(self._on_book_dedup_done)
        self._book_dedup_runnable = runnable
        QThreadPool.globalInstance().start(runnable)

    def _on_book_dedup_done(self, session_id: int, book_keys, update_deltas=None) -> None:
        if session_id != self.mgr._session_id:
            return
        deltas = dict(update_deltas or {})
        self.mgr.update_deltas = deltas
        for key in deltas:
            book = self.mgr.books_cache.get(key)
            if book is not None:
                book._allow_update_redownload = True
        self.mgr.downloaded_book_ids = {key for key in (book_keys or ()) if key not in deltas}
        self._book_dedup_runnable = None
        self._project_downloaded_if_ready(session_id)

    def _project_downloaded_if_ready(self, session_id: int) -> None:
        if not conf.isDeduplicate:
            return
        if not self.mgr.downloaded_book_ids and not self.mgr.update_deltas:
            return
        browser = getattr(self.gui, "BrowserWindow", None)
        if not browser or not browser.page_runtime.page_ready:
            return
        if self.mgr.downloaded_book_ids:
            sorted_ids = sorted(self.mgr.downloaded_book_ids)
            self.mgr.send_command(
                "preview.books.downloaded",
                {"bookIds": sorted_ids},
                session_id=session_id,
            )
            self.mgr.send_command(
                "preview.books.downloaded_actions",
                {"items": [{"bookKey": key} for key in sorted_ids]},
                session_id=session_id,
            )
        if self.mgr.update_deltas:
            updates = [{"bookKey": key, **info} for key, info in sorted(self.mgr.update_deltas.items())]
            self.mgr.send_command(
                "preview.books.updates",
                {"updates": updates},
                session_id=session_id,
            )

    def _on_page_ready(self, session_id):
        self._sync_page_favorites(session_id)
        self._start_local_assets_scan(session_id)
        self._project_downloaded_if_ready(session_id)
        if self.mgr.books_cache and session_id not in self._dl_scan_runnables:
            self._start_dl_scan(session_id)

    def apply_dedup_state(self, enabled: bool) -> None:
        """Apply live deduplication toggle to both direct cards and cached episodes immediately."""
        if not enabled:
            self._book_dedup_runnable = None
            self.mgr.downloaded_book_ids.clear()
            self.mgr.update_deltas.clear()
            for book in self.mgr.books_cache.values():
                if getattr(book, "_allow_update_redownload", False):
                    book._allow_update_redownload = False
            super().apply_dedup_state(False)
            return
        super().apply_dedup_state(True)
        direct_books = [book for book in self.mgr.books_cache.values() if not self.is_episode_card(book)]
        if direct_books:
            self._start_book_dedup(self.mgr._session_id, direct_books)

    def _hide_scan_if_idle(self):
        if not self._has_submit_inflight():
            self.mgr.send_command("preview.scan.hide", {})
            self._stop_submit_loading()

    @staticmethod
    def _same_book(left, right) -> bool:
        if left is None or right is None:
            return False
        return (
            left is right
            or (
                getattr(left, "preview_url", None)
                and getattr(left, "preview_url", None) == getattr(right, "preview_url", None)
            )
            or (
                getattr(left, "url", None)
                and getattr(left, "url", None) == getattr(right, "url", None)
            )
        )

    def _submit_direct_books(self, books):
        ready_books = []
        batch_items = []
        for book in books:
            book_key = str(getattr(book, "idx", ""))
            if self._has_valid_pages(book):
                ready_books.append(book)
                continue
            if not book_key or book_key in self._inflight_book_pages:
                continue
            self._inflight_book_pages[book_key] = book
            batch_items.append((book_key, book))
        if ready_books:
            self.gui.sel_mgr.submit_decision(
                "BOOK", ready_books, flow_stage=self.gui.flow_stage,
            )
        if batch_items and self.mgr.worker:
            self.mgr.worker.enqueue("pages_batch", batch_items)

    def _submit_selected_episodes_for_book(self, book_key, book, selected_eps):
        if not selected_eps:
            return
        needs_pages = [ep for ep in selected_eps if not self._has_valid_pages(ep)]
        if not needs_pages:
            book.episodes = list(selected_eps)
            self.gui.sel_mgr.submit_decision("EP", book)
            return
        if book_key in self._inflight_pages:
            return
        self._inflight_pages[book_key] = (book, selected_eps)
        batch_items = [(book_key, ep) for ep in needs_pages]
        if batch_items and self.mgr.worker:
            self.mgr.worker.enqueue("pages_batch", batch_items)

    def _on_dl_scan_done(self, session_id, matched):
        self._release_dl_scan(session_id)
        if session_id != self.mgr._session_id:
            return
        badges = []
        for book_key, book_show in matched.items():
            if book_key not in self.mgr.books_cache:
                continue
            badges.append({"bookKey": str(book_key), "dlMax": str(book_show.dl_max)})
        if badges:
            self.mgr.send_command(
                "manga.dl_scan.result",
                {"badges": badges}, session_id=session_id,
            )
        self.mgr.send_command("preview.scan.hide", {}, session_id=session_id)
        batch_items = []
        for book_key in matched:
            if book_key not in self.mgr.books_cache or book_key in self.episodes_cache:
                continue
            book = self.mgr.books_cache[book_key]
            if not self.is_episode_card(book):
                continue
            token = (session_id, book_key)
            if token in self._inflight_books:
                continue
            batch_items.append((session_id, book_key, book))
        if batch_items and self.mgr.worker:
            for _, book_key, _ in batch_items:
                self._inflight_books.add((session_id, book_key))
            self.mgr.worker.enqueue('episodes_batch', batch_items)
        if browser := getattr(self.gui, "BrowserWindow", None):
            browser.page_runtime.log_js_metrics(
                "manga-dl-scan",
                session=session_id,
                matched=len(matched),
                batch=len(batch_items),
            )

    def start_fetch_episodes(self, book_key):
        book = self.mgr.books_cache.get(book_key)
        if book is None or not self.is_episode_card(book):
            return
        super().start_fetch_episodes(book_key)

    def on_pages_done(self, generation, book_key, items):
        book = self._inflight_book_pages.pop(book_key, None)
        if book is not None:
            if generation == self.mgr._generation:
                ready_book = next((item for item in (items or ()) if hasattr(item, "to_tasks_obj")), book)
                if not self._has_valid_pages(ready_book):
                    # Submitting without valid pages fails in to_tasks_obj and
                    # turns a fetch failure into a misleading traceback.
                    self.on_pages_error(generation, book_key, "pages fetch returned no page urls")
                    return
                if ready_book is not book:
                    for attr in ("_allow_update_redownload", "download_pages", "page_name_count"):
                        if hasattr(book, attr):
                            setattr(ready_book, attr, getattr(book, attr))
                cached_book = self.mgr.books_cache.get(book_key)
                if self._same_book(cached_book, book):
                    self.mgr.books_cache[book_key] = ready_book
                self.gui.sel_mgr.submit_decision(
                    "BOOK", ready_book, flow_stage=self.gui.flow_stage,
                )
            self._hide_scan_if_idle()
            return
        pending = self._inflight_pages.pop(book_key, None)
        if pending is None:
            return
        if generation == self.mgr._generation:
            book, selected_eps = pending
            resolved_eps = list(items) if items is not None else list(selected_eps)
            valid_eps = [ep for ep in resolved_eps if self._has_valid_pages(ep)]
            if valid_eps:
                book.episodes = valid_eps
                self.gui.sel_mgr.submit_decision("EP", book)
            else:
                self.mgr.send_command(
                    "manga.episodes.error",
                    {"bookKey": str(book_key), "code": "pages_fetch_failed"},
                )
        self._hide_scan_if_idle()

    def on_pages_error(self, generation, book_key, error):
        # PreviewWorker._do_fetch_pages_batch emits pages_error per failed item
        # and always follows with pages_done. Keep inflight entries intact while
        # a batch is still pending; standalone calls (e.g. book-level failure
        # after _inflight_book_pages.pop) still emit error and clear loading.
        if generation == self.mgr._generation:
            if error and getattr(self.gui, "log", None):
                self.gui.log.warning(f"pages fetch error for book {book_key}: {error}")
            if book_key not in self._inflight_book_pages and book_key not in self._inflight_pages:
                self.mgr.send_command(
                    "manga.episodes.error",
                    {"bookKey": str(book_key), "code": "pages_fetch_failed"},
                )
        self._hide_scan_if_idle()

    def _submit_payload(self, payload: dict, *, confirmed: bool = False) -> bool:
        if not self._confirm_bulk_payload(payload, confirmed=confirmed):
            return False
        selected_episodes = self._parse_selected_episodes(payload)
        self._submit_selected_episodes(selected_episodes)

        direct_books = []
        for book_id in payload["book_ids"]:
            book = self.mgr.books_cache.get(book_id)
            if book is None or self.is_episode_card(book):
                continue
            direct_books.append(book)
        if direct_books:
            self._submit_direct_books(direct_books)
        return True

    def submit_page_selections(self) -> bool:
        return self._submit_payload(self._current_submit_payload())

    def _handle_submit_request(self):
        # Match manga chrome loading so JM manga-card chapter submit is not silent.
        payload = self._current_submit_payload()
        if not self._confirm_bulk_payload(payload, confirmed=False):
            return
        self.mgr.loading.begin(PreviewLoadingReason.SUBMIT)
        self._submit_payload(payload, confirmed=True)
        if not self._has_submit_inflight():
            self._stop_submit_loading()
