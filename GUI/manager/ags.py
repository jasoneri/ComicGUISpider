import contextlib
import json
import logging
import pickle
import re
from pathlib import Path

from PySide6.QtCore import QObject, QTimer, Slot

from utils import conf
from utils.chore import set_author_ahead
from utils.processed_class import PreviewByFixHtml
from utils.share.preview_gen import resolve_local_cover_path
from utils.subscription.library import LocalLibraryStore
from utils.zh_conv import normalize_zh
from GUI.manager.preview.local_state import _find_first_image, build_local_assets_payload, resolve_local_book_dir
from GUI.tools.subscribe.workers import cover_disk_cache_path
from GUI.thread import AggrSearchThread
from GUI.core.font import font_color
from assets import res

_log = logging.getLogger(__name__)
_UUID_SUFFIX_STRIP_RE = re.compile(r"\[[0-9a-fA-F]{32}\]$")


def _resolve_local_book_dir(
    book,
    *,
    sv_path: Path | None = None,
    _dir_cache: dict[Path, list[Path]] | None = None,
    _cbz_cache: dict[Path, list[Path]] | None = None,
) -> Path | None:
    explicit = getattr(book, "local_path", None)
    if explicit:
        cand = Path(explicit)
        if cand.exists():
            if cand.is_dir() or cand.suffix.lower() == ".cbz":
                return cand
            return cand.parent
    return resolve_local_book_dir(book, sv_path=sv_path, _dir_cache=_dir_cache, _cbz_cache=_cbz_cache)


def _index_zh_local_dirs(sv_path: Path | None) -> dict[str, Path]:
    root = Path(sv_path) if sv_path is not None else Path(conf.sv_path)
    if not root.is_dir():
        return {}
    indexed: dict[str, Path] = {}
    ero_dir = root.joinpath(str(res.SPIDER.ERO_BOOK_FOLDER))

    def _safe_children(parent: Path) -> list[Path]:
        if not parent.is_dir():
            return []
        try:
            return list(parent.iterdir())
        except OSError as exc:
            _log.debug("Failed listing zh local dir %s: %s", parent, exc)
            return []

    top_parents = [root, ero_dir]
    sub_parents = [
        *[p for p in _safe_children(root) if p.is_dir() and p != ero_dir],
        *[p for p in _safe_children(ero_dir) if p.is_dir()],
    ]
    all_parents = [*top_parents, *sub_parents]

    def _register(raw_name: str, target: Path) -> None:
        stripped = _UUID_SUFFIX_STRIP_RE.sub("", raw_name).strip()
        for candidate_name in (raw_name, stripped):
            norm = normalize_zh(candidate_name)
            if norm and norm not in indexed:
                indexed[norm] = target

    for parent in all_parents:
        for entry in _safe_children(parent):
            if entry.is_dir() and entry != ero_dir:
                _register(entry.name, entry)
    for parent in all_parents:
        for entry in _safe_children(parent):
            if entry.is_file() and entry.suffix.lower() == ".cbz":
                _register(entry.stem, entry)
    return indexed


def _resolve_library_cover_uri(site_index: int, lib_book, *, sv_path: Path | None = None) -> str:
    local_cover = resolve_local_cover_path(lib_book)
    if local_cover is not None and local_cover.is_file():
        return local_cover.resolve().as_uri()
    local_dir = resolve_local_book_dir(lib_book, sv_path=sv_path)
    if local_dir is not None:
        first_img = _find_first_image(local_dir)
        if first_img is not None:
            return first_img.resolve().as_uri()
    lib_url = LocalLibraryStore.book_unique_url(lib_book)
    if lib_url:
        cached = cover_disk_cache_path(f"{int(site_index)}:{lib_url}")
        if cached.is_file() and cached.stat().st_size > 0:
            return cached.resolve().as_uri()
    raw_preview = str(getattr(lib_book, "img_preview", "") or "").strip()
    if raw_preview.startswith("file://"):
        return raw_preview
    if raw_preview and not raw_preview.startswith(("http://", "https://", ":/")):
        cand = Path(raw_preview)
        if cand.is_file():
            return cand.resolve().as_uri()
    return ""


def resolve_ags_local_assets(
    books_list,
    *,
    library_store: LocalLibraryStore | None = None,
    sv_path: Path | None = None,
) -> list[dict]:
    """Resolve offline local covers and local ownership from sv_path + LocalLibraryStore."""
    books = list(books_list or ())
    if not books:
        return []
    cache_map = {str(getattr(book, "idx", i)): book for i, book in enumerate(books, start=1)}
    by_key = {item["bookKey"]: dict(item) for item in build_local_assets_payload(cache_map, sv_path=sv_path)}
    zh_dirs = _index_zh_local_dirs(sv_path)

    store = library_store or LocalLibraryStore()
    by_url: dict[str, tuple[int, object]] = {}
    by_title: dict[str, tuple[int, object]] = {}
    try:
        lib_rows = store.iter_all_books()
    except (OSError, EOFError, pickle.UnpicklingError, ValueError) as exc:
        _log.warning("Failed reading local library rows for AGS offline covers: %s", exc)
        lib_rows = []
    for site_idx, lib_book in lib_rows:
        u = LocalLibraryStore.book_unique_url(lib_book)
        if u and u not in by_url:
            by_url[u] = (int(site_idx), lib_book)
        norm_t = normalize_zh(LocalLibraryStore.book_title(lib_book))
        if norm_t and norm_t not in by_title:
            by_title[norm_t] = (int(site_idx), lib_book)

    result: list[dict] = []
    for key, book in cache_map.items():
        entry = by_key.get(key)
        raw_book_name = str(getattr(book, "name", "") or "").strip()
        norm_name = normalize_zh(raw_book_name)
        norm_author_ahead = normalize_zh(set_author_ahead(raw_book_name)) if raw_book_name else ""

        # Trad<->Simp local folder fallback when exact NTFS folder name differs in script
        if (entry is None or not entry.get("hasLocal")) and zh_dirs:
            zh_folder = zh_dirs.get(norm_name) or (zh_dirs.get(norm_author_ahead) if norm_author_ahead else None)
            if zh_folder is not None:
                first_img = _find_first_image(zh_folder)
                raw_tags = getattr(book, "tags", None) or ()
                local_dir = str(zh_folder.parent if zh_folder.is_file() else zh_folder)
                entry = {
                    "bookKey": key,
                    "hasLocal": True,
                    "localDir": local_dir,
                    "localCoverUrl": first_img.resolve().as_uri() if first_img is not None else "",
                    "tags": [str(t).strip() for t in raw_tags if str(t).strip()][:8],
                }

        book_url = LocalLibraryStore.book_unique_url(book)
        matched_lib = by_url.get(book_url) if book_url else None
        if matched_lib is None and norm_name:
            matched_lib = by_title.get(norm_name)

        if matched_lib is not None:
            lib_site_idx, lib_book = matched_lib
            if entry is None:
                raw_tags = getattr(book, "tags", None) or getattr(lib_book, "tags", None) or ()
                entry = {
                    "bookKey": key,
                    "hasLocal": True,
                    "localDir": "",
                    "localCoverUrl": "",
                    "tags": [str(t).strip() for t in raw_tags if str(t).strip()][:8],
                }
            else:
                entry["hasLocal"] = True
            if not entry.get("localCoverUrl"):
                entry["localCoverUrl"] = _resolve_library_cover_uri(lib_site_idx, lib_book, sv_path=sv_path)
            if not entry.get("localDir"):
                lib_dir = resolve_local_book_dir(lib_book, sv_path=sv_path)
                if lib_dir is not None:
                    entry["localDir"] = str(lib_dir.parent if lib_dir.is_file() else lib_dir)

        if entry is not None:
            result.append(entry)
    return result


class _AggrPreviewBridge(QObject):
    def __init__(self, ags_mgr, parent=None):
        super().__init__(parent if isinstance(parent, QObject) else None)
        self.ags_mgr = ags_mgr

    @Slot(str)
    def searchTag(self, tag):
        self.ags_mgr.gui.preview_mgr.handle_tag_search(tag, aggregate=False)

    @Slot(str)
    def searchTagAggregate(self, tag):
        self.ags_mgr.gui.preview_mgr.handle_tag_search(tag, aggregate=True)

    @Slot(str, result=str)
    def openLocalFolder(self, bookKey):
        return self.ags_mgr.gui.preview_mgr.open_book_local_folder(bookKey) or ""

    @Slot(str, str, result=str)
    def addBookPreset(self, bookKey, term=""):
        return self.ags_mgr.gui.preview_mgr.add_book_preset(bookKey, term) or ""

    @Slot(str, str, result=bool)
    def requestUpdateBook(self, bookKey, mode="overwrite"):
        return bool(self.ags_mgr.gui.preview_mgr.request_update_book(bookKey, mode))

    @Slot(str)
    def setContextBook(self, bookKey=""):
        browser = self.ags_mgr.gui.BrowserWindow
        if browser is not None:
            browser._context_book_key = str(bookKey or "").strip()


class _AggrSearchRun:
    _RENDER_POLL_INTERVAL_MS = 250

    def __init__(self, manager, search_keywords):
        self.manager = manager
        self.gui = manager.gui
        self.search_keywords = list(search_keywords)
        self.gui.tf = PreviewByFixHtml.created_temp_html()
        self.preview_path = Path(self.gui.tf).resolve()
        self.gui.set_preview()
        self.browser = self.gui.BrowserWindow
        self.browser.resize(self.browser.width() + 20, 860)
        self._bridge = _AggrPreviewBridge(self.manager, self.browser)
        self.gui.preview_mgr._ensure_web_channel(self.browser.view.page(), self._bridge)
        self.thread = AggrSearchThread(
            self.gui, self.search_keywords,
            thread_site_runtime=self.gui.gui_site_runtime.create_thread_site_runtime(),
        )
        self.manager.aggrSearchThread = self.thread

    def start(self):
        self.browser.set_close_handler(self._on_browser_closed)
        self.browser.view.urlChanged.connect(self._on_url_changed)
        self.thread.group_signal.connect(self._on_group_data)
        self.thread.total_signal.connect(self._on_total_data)
        self.thread.empty_signal.connect(self._on_empty_search)
        self.thread.error_signal.connect(self._on_search_error)
        self.thread.finished.connect(lambda thread=self.thread: self._on_thread_finished(thread))
        self.thread.finished.connect(self.thread.deleteLater)
        self.browser.view.loadFinished.connect(self._start_thread_once)
        self.browser.show()

    def stop(self):
        self._disconnect_browser_signals()
        self.browser.set_close_handler(None)
        thread = self.thread
        self.thread = None
        if thread is None:
            return
        thread.stop()
        if self.manager.aggrSearchThread is thread:
            self.manager.aggrSearchThread = None
        if not thread.isRunning():
            thread.deleteLater()

    def is_current(self):
        return self.manager._run is self

    def _disconnect_browser_signals(self):
        with contextlib.suppress(TypeError, RuntimeError):
            self.browser.view.loadFinished.disconnect(self._start_thread_once)
        with contextlib.suppress(TypeError, RuntimeError):
            self.browser.view.urlChanged.disconnect(self._on_url_changed)

    def _start_thread_once(self, ok):
        with contextlib.suppress(TypeError, RuntimeError):
            self.browser.view.loadFinished.disconnect(self._start_thread_once)
        if not ok or not self.is_current():
            return
        self.thread.start()

    def _on_group_data(self, group_idx, books_list):
        if not self.is_current():
            return
        keyword = books_list[0].search_keyword
        js_parts = [f'addFixGroup({json.dumps(group_idx)},{json.dumps(keyword, ensure_ascii=False)})']

        precomputed = [
            getattr(book, "_ags_local_asset", None)
            for book in books_list
            if isinstance(getattr(book, "_ags_local_asset", None), dict)
        ]
        if precomputed or all(hasattr(book, "_ags_local_asset") for book in books_list):
            local_assets = precomputed
        else:
            local_assets = resolve_ags_local_assets(
                books_list,
                library_store=self.manager.library_store,
                sv_path=self.manager.sv_path,
            )
        assets_by_key = {str(item.get("bookKey")): item for item in local_assets if isinstance(item, dict)}

        for book in books_list:
            self.manager.infos[str(book.idx)] = book
            asset = assets_by_key.get(str(book.idx))
            img_preview = getattr(book, "img_preview", "") or ""
            if not img_preview and asset and asset.get("localCoverUrl"):
                img_preview = asset["localCoverUrl"]
            options = {'with_follow': False}
            for attr in ('pages', 'likes', 'lang', 'btype'):
                val = getattr(book, attr, None)
                if val:
                    options[attr] = val

            if book.episodes:
                meta = []
                if book.artist:
                    meta.append(book.artist)
                if book.pages:
                    meta.append(f'{book.pages}pages')
                ep_options = {'with_follow': False}
                if meta:
                    ep_options['meta'] = meta
                if book.tags:
                    ep_options['meta_badges'] = book.tags[:20]
                js_parts.append(
                    f'addBookWithEpsCard({json.dumps(book.idx)},'
                    f'{json.dumps(img_preview, ensure_ascii=False)},'
                    f'{json.dumps(book.name, ensure_ascii=False)},'
                    f'{json.dumps(book.url, ensure_ascii=False)},'
                    f'{json.dumps(ep_options, ensure_ascii=False)})'
                )
            else:
                js_parts.append(
                    f'addBookCard({json.dumps(book.idx)},'
                    f'{json.dumps(img_preview, ensure_ascii=False)},'
                    f'{json.dumps(book.name, ensure_ascii=False)},'
                    f'{json.dumps(book.url, ensure_ascii=False)},'
                    f'{json.dumps(options, ensure_ascii=False)})'
                )

        if local_assets:
            js_parts.append(
                f'if(window.previewUi&&window.previewUi.applyLocalAssets)'
                f'window.previewUi.applyLocalAssets({json.dumps(local_assets, ensure_ascii=False)})'
            )

        self.browser.page_runtime.run_js(';'.join(js_parts))

    def _on_total_data(self, total_data):
        if not self.is_current():
            return
        if not total_data:
            self.browser.hide()
            self.gui.say(font_color(res.GUI.Clip.all_fail, cls='theme-err'), ignore_http=True)
            self.gui.say(font_color(rf"<br>{res.GUI.Clip.view_log} [{conf.log_path}\GUI.log]", cls='theme-err', size=3))
            return

        iterations = 0
        max_iterations = 7 * len(self.search_keywords)

        def check_render_completion():
            nonlocal iterations
            if not self.is_current():
                return
            if iterations >= max_iterations:
                print("[aggr search tasks loop]❌over max_iterations, fail.")
                self._snapshot_total_data(total_data)
                return
            iterations += 1
            self.browser.page_runtime.run_js("checkDoneTasks();", handle_render_check_result)

        def handle_render_check_result(num):
            if not self.is_current():
                return
            if num >= len(total_data):
                print("[aggr search tasks loop]✅finsh.")
                self._snapshot_total_data(total_data)
                return
            QTimer.singleShot(self._RENDER_POLL_INTERVAL_MS, check_render_completion)

        delay_ms = 1200 if len(total_data) == 1 else 350
        QTimer.singleShot(delay_ms, check_render_completion)

    def _snapshot_total_data(self, total_data):
        if not self.is_current():
            return

        def refresh_tf(html):
            if not self.is_current():
                return
            with open(self.gui.tf, 'w', encoding='utf-8') as f:
                f.write(html)
            if conf.isDeduplicate:
                downloaded_md5s = self.gui.download_state.downloaded_md5s(self.manager.infos.values())
                dled_bidxes = [
                    key for key, obj in self.manager.infos.items()
                    if obj.id_and_md5()[1] in downloaded_md5s and not obj.episodes
                ]
                if dled_bidxes:
                    self.browser.page_runtime.run_js(f'previewRuntime.markDownloaded({json.dumps(dled_bidxes)},[])')
            if self.browser.topHintBox.isChecked():
                self.browser.topHintBox.click()
            if len(total_data) < len(self.search_keywords):
                self.gui.activateWindow()
                self.gui.say(f"➖ {self.gui.res.Clip.partial_fail}")

        self.browser.page_runtime.page_to_html(refresh_tf, description="ags HTML snapshot")

    def _on_empty_search(self, search_keyword):
        if self.is_current():
            self.gui.say(f"🅾️{res.GUI.Ags.empty_search}: {search_keyword}")

    def _on_search_error(self, err_msg, trace_text):
        if not self.is_current():
            return
        self.gui.log.error(trace_text)
        self.gui.say(font_color(err_msg + '<br>', cls='theme-err'), ignore_http=True)

    def _on_thread_finished(self, thread):
        if self.thread is thread:
            self.thread = None
        if self.manager.aggrSearchThread is thread:
            self.manager.aggrSearchThread = None

    def _on_browser_closed(self, _browser, event):
        self.manager.cancel_active_run()
        event.accept()

    def _on_url_changed(self, url):
        if not self.is_current():
            return
        url_text = url.toString()
        if not url_text or url_text == "about:blank":
            return
        if url.isLocalFile() and Path(url.toLocalFile()).resolve() == self.preview_path:
            return
        self.manager.cancel_active_run()


class AggrSearchManager:
    def __init__(self, gui, *args, **kwargs):
        super(AggrSearchManager, self).__init__(*args, **kwargs)
        self.gui = gui

        self.is_triggered = False
        self.tasks = []  # 存储搜索关键词列表
        self.infos = {}  # 存储完整的book信息，由single_aggr_search_data构建
        self.aggrSearchThread = None
        self.extractor = None  # 从 AggrSearchView 传递过来的 extractor
        self.library_store: LocalLibraryStore | None = None
        self.sv_path: Path | None = None
        self._run = None

    def run(self, search_keywords):
        self._stop_current_run()
        self.tasks = list(search_keywords)
        self.infos = {}
        run = _AggrSearchRun(self, self.tasks)
        self.gui.update_search_ui(controls_blocked=True)
        self.is_triggered = True
        self._run = run
        run.start()

    def submit_browser_selection(self):
        run = self._run
        selected_list = [
            self.infos[str(unique_id)]
            for unique_id in run.browser.output
        ]
        self.extractor.remove_list(selected_list)
        self.gui.sel_mgr.submit_decision("BOOK", selected_list, flow_stage=self.gui.flow_stage)
        self.cancel_active_run()

    def reset(self):
        self.cancel_active_run()
        self.tasks = []
        self.infos = {}

    def cancel_active_run(self):
        self._stop_current_run()
        self.is_triggered = False
        self.gui.update_search_ui(controls_blocked=False)

    def _stop_current_run(self):
        run = self._run
        self._run = None
        if run is not None:
            run.stop()

    def server_mode_switch_blockers(self) -> list[str]:
        thread = self.aggrSearchThread
        if thread is not None and thread.isRunning():
            return ["aggregate search"]
        return []
