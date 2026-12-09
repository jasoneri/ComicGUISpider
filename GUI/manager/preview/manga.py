import tempfile
from collections import defaultdict

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal, Slot

from utils.i18n import t
from utils import bs_theme, conf, temp_p
from utils.preview import TF, El, format_path, inject_preview_i18n
from utils.subscription.library import LocalLibraryStore
from GUI.manager.preview.bulk_confirm import (
    BULK_EPISODE_CONFIRM_THRESHOLD,
    confirm_bulk_episode_submit,
)
from GUI.manager.preview.loading import PreviewLoadingReason
from GUI.manager.preview.local_state import LocalAssetsRunnable


class MangaPreviewBridge(QObject):
    def __init__(self, manager):
        super().__init__()
        self.mgr = manager

    @Slot(str)
    def fetchEpisodes(self, bookKey):
        self.mgr.start_fetch_episodes(bookKey)

    @Slot(str)
    def toggleFavorite(self, bookKey):
        self.mgr.toggle_favorite(bookKey)

    @Slot(str)
    def searchTag(self, tag):
        self.mgr.mgr.handle_tag_search(tag, aggregate=False)

    @Slot(str)
    def searchTagAggregate(self, tag):
        self.mgr.mgr.handle_tag_search(tag, aggregate=True)

    @Slot(str)
    def openLocalFolder(self, bookKey):
        self.mgr.mgr.open_book_local_folder(bookKey)

    @Slot(str, str)
    def requestUpdateBook(self, bookKey, mode):
        self.mgr.mgr.request_update_book(bookKey, mode)

    @Slot(str, str)
    def addBookPreset(self, bookKey, term=""):
        self.mgr.mgr.add_book_preset(bookKey, term)

    @Slot(str)
    def setContextBook(self, bookKey=""):
        browser = getattr(self.mgr.gui, "BrowserWindow", None)
        if browser is not None:
            browser._context_book_key = str(bookKey or "").strip()


class _ScanSignals(QObject):
    scan_done = Signal(int, dict)
    scan_error = Signal(int, str)


class _ScanRunnable(QRunnable):
    def __init__(self, session_id, books_snapshot, rv_tools):
        super().__init__()
        self.signals = _ScanSignals()
        self._sid = session_id
        self._books = books_snapshot
        self._rv_tools = rv_tools

    def run(self):
        bsm = self._rv_tools.show_max()
        matched = {}
        for book_key, book in self._books.items():
            name = getattr(book, "name", "")
            if not name:
                continue
            book_show = bsm.get(name)
            if book_show and getattr(book_show, "dl_max", ""):
                matched[book_key] = book_show
        self.signals.scan_done.emit(self._sid, matched)


class _BookMd5DedupSignals(QObject):
    done = Signal(int, object, object)


class _BookMd5DedupRunnable(QRunnable):
    def __init__(self, session_id, books_snapshot, download_state):
        super().__init__()
        self.signals = _BookMd5DedupSignals()
        self._sid = session_id
        self._books = list(books_snapshot or [])
        self._download_state = download_state

    def run(self):
        downloaded_items = self._download_state.downloaded_items(self._books)
        book_keys = frozenset(
            str(getattr(book, "idx", ""))
            for book in downloaded_items
            if getattr(book, "idx", None) not in (None, "")
        )
        update_deltas = {}
        checker = getattr(self._download_state, "check_newer_version", None)
        if callable(checker):
            md5_deltas = checker(self._books) or {}
            for book in self._books:
                if not hasattr(book, "id_and_md5"):
                    continue
                _, book_md5 = book.id_and_md5()
                delta = md5_deltas.get(book_md5)
                if delta and getattr(book, "idx", None) not in (None, ""):
                    try:
                        remote_pages = int(str(getattr(book, "pages", 0) or 0).strip())
                    except (TypeError, ValueError):
                        remote_pages = 0
                    update_deltas[str(book.idx)] = {
                        "delta": int(delta),
                        "remotePages": remote_pages,
                        "recordedPages": max(0, remote_pages - int(delta)),
                    }
        self.signals.done.emit(self._sid, book_keys, update_deltas)


class MangaPreviewFeature:
    _BOOK_META_FIELDS = {
        "description": "description", "artist": "artist", "tags": "tags",
        "publicDate": "public_date", "updatedAt": "updated_at", "views": "views",
        "likes": "likes", "pages": "pages", "status": "status", "btype": "btype",
        "otherNames": "other_names",
    }

    @classmethod
    def book_meta_payload(cls, book):
        return {
            key: value for key, attr in cls._BOOK_META_FIELDS.items()
            if (value := getattr(book, attr, None)) not in (None, "", [], ())
        }
    def __init__(self, mgr):
        self.mgr = mgr
        self.gui = mgr.gui
        self.episodes_cache = {}
        self._inflight_books = set()
        self._inflight_pages = {}
        self._dl_scan_runnables = {}
        self._local_assets_runnable = None
        self.bridge = MangaPreviewBridge(self)
        self._library = LocalLibraryStore()
        self._fav_completer_exists = False
        self._check_lc_completer_exists()

    def shutdown(self):
        self.reset()

    def reset(self):
        self.episodes_cache.clear()
        self._inflight_books.clear()
        self._inflight_pages.clear()
        self._dl_scan_runnables.clear()
        self._local_assets_runnable = None
        self._clear_context_book_meta()

    def check_lc_completer(self):
        self._check_lc_completer_exists()

    def publish(self, books):
        self.mgr.begin_preview_session()
        self._inflight_books.clear()
        self.mgr.books_cache = {str(book.idx): book for book in books}
        self._clear_context_book_meta()
        self.mgr.downloaded_book_ids.clear()
        self.episodes_cache.clear()
        self.gui.clean_temp_file()
        self.gui.tf = self._write_cards_html(self._build_cards_html(books))
        self.mgr.show_preview(ensure_handler=self._handle_submit_request, bridge=self.bridge)

    def show_cached(self):
        self.mgr.show_preview(ensure_handler=self._handle_submit_request, reload_tf=False, bridge=self.bridge)

    # ------------------------------------------------------------------
    # Favorites
    # ------------------------------------------------------------------

    def toggle_favorite(self, book_key):
        book = self.mgr.books_cache.get(str(book_key))
        if book is None:
            return
        final_state = self._library.toggle(self.mgr.site_index, book)
        if final_state is None:
            return
        if final_state and not self._fav_completer_exists:
            self._ensure_local_fav_completer()
            self._fav_completer_exists = True
        self.mgr.send_command(
            "manga.favorite.state",
            {"bookKey": str(book_key), "isFavorited": bool(final_state)},
        )
        if final_state:
            self.mgr.follow.after_library_added(str(book_key), book)

    def _check_lc_completer_exists(self):
        kw = t("本地收藏")
        completer_list = conf.completer.get(self.mgr.site_index)
        self._fav_completer_exists = bool(completer_list and kw in completer_list)

    def _ensure_online_fav_completer(self):
        """线上收藏关键词注入 completer (对齐本地收藏先例, 领域 4 辅助入口)。"""
        idx = self.mgr.site_index
        kw = t("线上收藏")
        completer_list = conf.completer.get(idx)
        if completer_list is None:
            from variables import DEFAULT_COMPLETER
            completer_list = list(DEFAULT_COMPLETER.get(idx, []))
            conf.completer[idx] = completer_list
        if kw not in completer_list:
            completer_list.insert(0, kw)
            conf.update()
            self.gui.set_completer()

    def _ensure_local_fav_completer(self):
        idx = self.mgr.site_index
        kw = t("本地收藏")
        completer_list = conf.completer.get(idx)
        if completer_list is None:
            from variables import DEFAULT_COMPLETER
            completer_list = list(DEFAULT_COMPLETER.get(idx, []))
            conf.completer[idx] = completer_list
        if kw not in completer_list:
            completer_list.insert(0, kw)
            conf.update()
            self.gui.set_completer()

    def _show_local_fav(self):
        books = self._library.load(self.mgr.site_index)
        for idx, book in enumerate(books):
            book.idx = idx
        self.mgr._is_local_mode = True
        self.mgr._current_page = 1
        self.publish(books)

    def _show_online_fav(self, books):
        """线上收藏 → 正式 manga/form 网格 (镜像搜索 publish: bridge+ensure 可下载)。"""
        for idx, book in enumerate(books):
            book.idx = idx
        self.mgr._is_local_mode = True
        self.mgr._current_page = 1
        self.mgr._active_keyword = t("线上收藏")
        self.publish(books)

    # ------------------------------------------------------------------
    # HTML build
    # ------------------------------------------------------------------

    def _build_cards_html(self, books):
        if not books:
            return f'<div class="book-grid-empty"><p>{t("无结果")}</p></div>'
        manga_el = El("manga")
        return "\n".join(manga_el.create_from_book(book) for book in books)

    def _write_cards_html(self, body):
        with open(format_path.joinpath("manga.html"), encoding="utf-8") as f:
            template = f.read()
        html = inject_preview_i18n(template.replace("{bs_theme}", bs_theme()).replace("{body}", body))
        tf = tempfile.NamedTemporaryFile(suffix=".html", delete=False, dir=temp_p)
        tf.write(html.encode("utf-8"))
        file_path = tf.name
        tf.close()
        return TF(file_path)

    # ------------------------------------------------------------------
    # JS bridge helpers
    # ------------------------------------------------------------------

    def _on_page_ready(self, session_id):
        self._sync_page_favorites(session_id)
        self._start_local_assets_scan(session_id)
        if self.mgr.books_cache and session_id not in self._dl_scan_runnables:
            self._start_dl_scan(session_id)

    def _clear_context_book_meta(self) -> None:
        self.mgr.context_book_meta = {}
        browser = getattr(self.gui, "BrowserWindow", None)
        if browser is not None:
            browser._context_book_meta = {}

    def _start_local_assets_scan(self, session_id: int) -> None:
        if not self.mgr.books_cache:
            return
        self._clear_context_book_meta()
        runnable = LocalAssetsRunnable(session_id, self.mgr.books_cache)
        runnable.signals.context_ready.connect(self._on_context_meta_done)
        runnable.signals.done.connect(self._on_local_assets_done)
        self._local_assets_runnable = runnable
        QThreadPool.globalInstance().start(runnable)

    def _on_context_meta_done(self, session_id: int, context_meta: dict) -> None:
        if session_id != self.mgr._session_id:
            return
        self.mgr.context_book_meta = dict(context_meta or {})
        browser = getattr(self.gui, "BrowserWindow", None)
        if browser is not None:
            browser._context_book_meta = self.mgr.context_book_meta

    def _on_local_assets_done(self, session_id: int, local_items: list) -> None:
        if session_id != self.mgr._session_id:
            return
        self._local_assets_runnable = None
        if local_items:
            self.mgr.send_command("preview.cards.local_assets", {"items": local_items}, session_id=session_id)
            downloaded = [{"bookKey": str(item["bookKey"])} for item in local_items if item.get("hasLocal")]
            if downloaded:
                self.mgr.send_command("preview.books.downloaded_actions", {"items": downloaded}, session_id=session_id)

    def _sync_page_favorites(self, session_id):
        if self.mgr.books_cache:
            if self.mgr._is_local_mode:
                fav_keys = list(self.mgr.books_cache.keys())
            else:
                favorite_urls = self._library.urls(self.mgr.site_index)
                fav_keys = [
                    key for key, book in self.mgr.books_cache.items()
                    if LocalLibraryStore.book_unique_url(book) in favorite_urls
                ]
            self.mgr.send_command("manga.favorites.sync", {"bookKeys": fav_keys}, session_id=session_id)

    @staticmethod
    def _latest_badge_payload(book_key, episodes):
        if not episodes:
            return None
        with_idx = [ep for ep in episodes if isinstance(getattr(ep, "idx", None), (int, float))]
        latest_ep = max(with_idx, key=lambda ep: ep.idx) if with_idx else episodes[-1]
        return {
            "bookKey": str(book_key),
            "latestEpName": str(getattr(latest_ep, "name", "") or ""),
        }

    # ------------------------------------------------------------------
    # Download scan
    # ------------------------------------------------------------------

    def _track_dl_scan(self, session_id, runnable):
        self._dl_scan_runnables[session_id] = runnable
        self.gui.log.debug(f"[preview.dlscan] track session={session_id} active={len(self._dl_scan_runnables)}")

    def _release_dl_scan(self, session_id):
        runnable = self._dl_scan_runnables.pop(session_id, None)
        self.gui.log.debug(f"[preview.dlscan] release session={session_id} active={len(self._dl_scan_runnables)}")
        return runnable

    def _start_dl_scan(self, session_id):
        if not self.mgr.books_cache:
            return
        self.mgr.send_command("preview.scan.show", {"message": t("正在扫描下载记录...")}, session_id=session_id)
        runnable = _ScanRunnable(session_id, self.mgr.books_cache.copy(), self.gui.rv_tools)
        runnable.signals.scan_done.connect(self._on_dl_scan_done)
        runnable.signals.scan_error.connect(self._on_dl_scan_error)
        self._track_dl_scan(session_id, runnable)
        try:
            QThreadPool.globalInstance().start(runnable)
        except Exception:
            self._release_dl_scan(session_id)
            raise

    def _on_dl_scan_done(self, session_id, matched):
        self._release_dl_scan(session_id)
        if session_id != self.mgr._session_id:
            return
        badges = []
        batch_items = []
        for book_key, book_show in matched.items():
            book = self.mgr.books_cache.get(book_key)
            if book is None:
                continue
            badge = {"bookKey": str(book_key), "dlMax": str(book_show.dl_max)}
            if book_key in self.episodes_cache:
                latest_payload = self._latest_badge_payload(book_key, self.episodes_cache[book_key])
                if latest_payload:
                    badge["latestEpName"] = latest_payload["latestEpName"]
                badges.append(badge)
                continue
            token = (session_id, book_key)
            if token in self._inflight_books:
                badges.append(badge)
                continue
            badges.append(badge)
            batch_items.append((session_id, book_key, book))
        if badges:
            self.mgr.send_command("manga.dl_scan.result", {"badges": badges}, session_id=session_id)
        self.mgr.send_command("preview.scan.hide", {}, session_id=session_id)
        if batch_items and self.mgr.worker:
            for _, book_key, _ in batch_items:
                self._inflight_books.add((session_id, book_key))
            self.mgr.worker.enqueue('episodes_batch', batch_items)
        if browser := getattr(self.gui, "BrowserWindow", None):
            browser.page_runtime.log_js_metrics("manga-dl-scan", session=session_id, matched=len(matched), batch=len(batch_items))

    def _on_dl_scan_error(self, session_id, error):
        self._release_dl_scan(session_id)
        if session_id != self.mgr._session_id:
            return
        self.mgr.send_command("preview.scan.hide", {}, session_id=session_id)

    # ------------------------------------------------------------------
    # Episodes
    # ------------------------------------------------------------------

    def start_fetch_episodes(self, book_key):
        if book_key not in self.mgr.books_cache:
            return
        if book_key in self.episodes_cache:
            self.on_episodes_done(self.mgr._generation, self.mgr._session_id, book_key, self.episodes_cache[book_key])
            return
        worker = self.mgr.worker
        if not worker:
            return
        token = (self.mgr._session_id, book_key)
        if token in self._inflight_books:
            return
        self._inflight_books.add(token)
        worker.enqueue("episodes", self.mgr._session_id, book_key, self.mgr.books_cache[book_key])

    def on_episodes_done(self, generation, session_id, book_key, episodes):
        self._inflight_books.discard((session_id, book_key))
        if generation != self.mgr._generation or session_id != self.mgr._session_id:
            return
        if book_key not in self.mgr.books_cache:
            return
        self.episodes_cache[book_key] = episodes
        downloaded_items = self.gui.download_state.downloaded_items(episodes)
        downloaded_md5s = {episode.id_and_md5()[1] for episode in downloaded_items}
        downloaded_episode_ids = {
            f"ep{book_key}-{episode.idx}"
            for episode in episodes
            if episode.id_and_md5()[1] in downloaded_md5s
        }
        ep_data = [{"idx": ep.idx, "name": ep.name,
            "downloaded": f"ep{book_key}-{ep.idx}" in downloaded_episode_ids}
            for ep in episodes
        ]
        book = self.mgr.books_cache[book_key]
        book_meta = self.book_meta_payload(book)
        self.mgr.send_command(
            "manga.episodes.loaded",
            {"bookKey": str(book_key), "episodes": ep_data, "bookMeta": book_meta},
            session_id=session_id,
        )
        if latest_payload := self._latest_badge_payload(book_key, episodes):
            self.mgr.send_command("manga.badge.latest", latest_payload, session_id=session_id)
        self.mgr.follow.on_first_check_episodes(book_key, episodes, len(downloaded_episode_ids))

    def apply_dedup_state(self, enabled: bool) -> None:
        """Apply live deduplication toggle to cached/open manga episodes immediately."""
        browser = getattr(self.gui, "BrowserWindow", None)
        if not browser or not browser.page_runtime.page_ready:
            return
        session_id = self.mgr._session_id
        if not enabled:
            self.mgr.send_command("preview.books.clear_downloaded", {}, session_id=session_id)
            self.mgr.send_command(
                "manga.episodes.sync_downloaded",
                {"bookKey": "", "downloadedIds": []},
                session_id=session_id,
            )
            return
        for book_key, episodes in list(self.episodes_cache.items()):
            downloaded_items = self.gui.download_state.downloaded_items(episodes)
            downloaded_md5s = {ep.id_and_md5()[1] for ep in downloaded_items}
            downloaded_ids = [
                f"ep{book_key}-{ep.idx}"
                for ep in episodes
                if ep.id_and_md5()[1] in downloaded_md5s
            ]
            self.mgr.send_command(
                "manga.episodes.sync_downloaded",
                {"bookKey": str(book_key), "downloadedIds": downloaded_ids},
                session_id=session_id,
            )

    def on_episodes_error(self, generation, session_id, book_key, error):
        self._inflight_books.discard((session_id, book_key))
        if generation != self.mgr._generation or session_id != self.mgr._session_id:
            return
        self.mgr.follow.on_first_check_failed(book_key)
        self.mgr.send_command("manga.episodes.error", {"bookKey": str(book_key), "code": "fetch_failed", "message": str(error or "")},
            session_id=session_id,
        )

    # ------------------------------------------------------------------
    # Pages fetch
    # ------------------------------------------------------------------

    @staticmethod
    def _has_valid_pages(item) -> bool:
        pages = getattr(item, "pages", None)
        if pages is None or isinstance(pages, bool):
            return False
        try:
            return int(pages) > 0
        except (TypeError, ValueError):
            return False

    def on_pages_done(self, generation, book_key, episodes):
        pending = self._inflight_pages.pop(book_key, None)
        if pending is None:
            return
        if generation != self.mgr._generation:
            if not self._inflight_pages:
                self.mgr.send_command("preview.scan.hide", {})
                self._stop_submit_loading()
            return
        book, selected_eps = pending
        resolved_eps = list(episodes) if episodes is not None else list(selected_eps)
        valid_eps = [ep for ep in resolved_eps if self._has_valid_pages(ep)]
        if valid_eps:
            book.episodes = valid_eps
            self.gui.sel_mgr.submit_decision("EP", book)
        else:
            self.mgr.send_command(
                "manga.episodes.error",
                {"bookKey": str(book_key), "code": "pages_fetch_failed"},
            )
        if not self._inflight_pages:
            self.mgr.send_command("preview.scan.hide", {})
            self._stop_submit_loading()

    def on_pages_error(self, generation, book_key, error):
        # PreviewWorker._do_fetch_pages_batch emits pages_error per failed
        # episode and always follows with pages_done for the book batch.
        # Keep _inflight_pages intact so surviving episodes can still submit.
        if generation == self.mgr._generation:
            if error and getattr(self.gui, "log", None):
                self.gui.log.warning(f"pages fetch error for book {book_key}: {error}")
            if book_key not in self._inflight_pages:
                self.mgr.send_command("manga.episodes.error", {"bookKey": str(book_key), "code": "pages_fetch_failed"})
        if not self._inflight_pages:
            self.mgr.send_command("preview.scan.hide", {})
            self._stop_submit_loading()

    # ------------------------------------------------------------------
    # Selection / ensure
    # ------------------------------------------------------------------

    def _current_submit_payload(self) -> dict:
        output = self.gui.BrowserWindow.output if self.gui.BrowserWindow else None
        if output in (None, []):
            return {"book_ids": [], "episode_ids": []}
        if not isinstance(output, dict):
            raise TypeError(f"preview submit payload must be dict, got {type(output).__name__}")
        action = output.get("action")
        if action not in (None, "submit-download"):
            raise ValueError(f"unexpected preview submit action: {action!r}")
        book_ids = output.get("bookIds") or []
        episode_ids = output.get("episodeIds") or []
        if not isinstance(book_ids, list):
            raise TypeError(f"preview submit payload bookIds must be list, got {type(book_ids).__name__}")
        if not isinstance(episode_ids, list):
            raise TypeError(f"preview submit payload episodeIds must be list, got {type(episode_ids).__name__}")
        return {
            "book_ids": [str(book_id) for book_id in book_ids if book_id not in (None, "")],
            "episode_ids": [str(ep_id) for ep_id in episode_ids if ep_id not in (None, "")],
        }

    def _parse_selected_episodes(self, payload: dict) -> dict:
        checked_ids = payload["episode_ids"]
        if not checked_ids:
            return {}
        grouped = defaultdict(list)
        for cid in checked_ids:
            if not isinstance(cid, str) or not cid.startswith("ep"):
                continue
            book_ep = cid.removeprefix("ep").split("-", 1)
            if len(book_ep) != 2:
                continue
            book_key, ep_idx_text = book_ep
            try:
                ep_idx = int(ep_idx_text)
            except ValueError:
                continue
            grouped[book_key].append(ep_idx)

        result = {}
        for book_key, ep_idxes in grouped.items():
            if book_key not in self.mgr.books_cache or book_key not in self.episodes_cache:
                continue
            book = self.mgr.books_cache[book_key]
            all_episodes = self.episodes_cache[book_key]
            selected_set = set(ep_idxes)
            selected_eps = [ep for ep in all_episodes if ep.idx in selected_set]
            if not selected_eps:
                continue
            result[book_key] = selected_eps
        return result

    def _submit_selected_episodes(self, parsed: dict):
        if not self.mgr.worker:
            return
        batch_items = []
        for book_key, selected_eps in parsed.items():
            book = self.mgr.books_cache.get(book_key)
            if book is None or not selected_eps:
                continue
            needs_pages = [
                ep for ep in selected_eps
                if not getattr(ep, "page_urls", None) or not self._has_valid_pages(ep)
            ]
            if not needs_pages:
                book.episodes = list(selected_eps)
                self.gui.sel_mgr.submit_decision("EP", book)
                continue
            if book_key in self._inflight_pages:
                continue
            self._inflight_pages[book_key] = (book, selected_eps)
            for ep in needs_pages:
                batch_items.append((book_key, ep))
        if batch_items:
            self.mgr.worker.enqueue("pages_batch", batch_items)

    def _submit_payload(self, payload: dict, *, confirmed: bool = False) -> bool:
        if not self._confirm_bulk_payload(payload, confirmed=confirmed):
            return False
        self._submit_selected_episodes(self._parse_selected_episodes(payload))
        return True

    def _confirm_bulk_payload(self, payload: dict, *, confirmed: bool) -> bool:
        count = len(payload["episode_ids"])
        if count <= BULK_EPISODE_CONFIRM_THRESHOLD or confirmed:
            return True
        return confirm_bulk_episode_submit(self.gui.BrowserWindow, count)

    def submit_page_selections(self) -> bool:
        return self._submit_payload(self._current_submit_payload())

    def _handle_submit_request(self):
        payload = self._current_submit_payload()
        if not self._confirm_bulk_payload(payload, confirmed=False):
            return
        self.mgr.loading.begin(PreviewLoadingReason.SUBMIT)
        self._submit_payload(payload, confirmed=True)
        if not self._inflight_pages:
            self._stop_submit_loading()

    def _stop_submit_loading(self):
        self.mgr.loading.end(PreviewLoadingReason.SUBMIT)
