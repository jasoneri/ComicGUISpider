# -*- coding: utf-8 -*-
import os
import pathlib
import sqlite3
import typing
import zipfile
from abc import abstractmethod
from copy import deepcopy
from time import sleep
from urllib.parse import urlparse

import scrapy

from variables import *  # noqa: F403
from utils.i18n import t
from ComicSpider.items import ComicspiderItem
from ComicSpider.runtime.job_models import create_job_context, iter_download_items
from GUI.core.font import font_color
from utils import PresetHtmlEl, temp_p, conf
from utils.processed_class import TextBrowserState, ProcessState
        
from utils.protocol import SpiderDownloadJob, JobContext, LogEvent, ProcessStateEvent
from utils.chore import correct_domain
from utils.website.info import BookInfo, Episode
from utils.website.registry import (
    resolve_provider_descriptor_by_spider,
    create_spider_site_runtime,
)
from utils.website.schema import BodyFormat
from utils.sql import SqlRecorder, SqlrV
from utils.meta import MetaRecorder
from utils.postprocess_worker import (
    _write_missing_manifest,
    get_postprocess_executor,
    get_postprocess_skip_corrupt,
)


class SayToGui:
    def __init__(self, spider, state=None, *, event_q, job_id=None):
        self.spider = spider
        self.exp_txt = t("请于【 预览窗口 】直接点选下载")
        if spider.name in {s.spider_name for s in Spider.specials()}:
            exp_turn_page = font_color(t("网站选择框右侧为`翻页按钮组`，分别是 上一页/下一页/输入页数跳转"), cls='theme-success')
            exp_preview = font_color(t("预览页面能直接点击封面进行多选，预览页面右上确认选择"), color='chocolate')
            replace_kw = t("请于【")
            exp_extra = f"{exp_turn_page}<br>{exp_preview}<br>{replace_kw}"
            self.exp_txt = self.exp_txt.replace(replace_kw, exp_extra)
        self.text_browser = self.TextBrowser(state or spider.text_browser_state, event_q=event_q, job_id=job_id)

    def __call__(self, *args, **kwargs):
        self.text_browser.send(*args, **kwargs)

    class TextBrowser:
        def __init__(self, state, *, event_q, job_id=None):
            self.state = state
            self.event_q = event_q
            self.job_id = job_id

        def error(self, *args):
            _ = t("选择{1}步骤时错误的输入：{0}<br> {2}").format(*args)
            self.send(f"{_:=>15}")

        def send(self, _text):
            self.state.text = _text
            self.event_q.put_nowait(LogEvent(job_id=self.job_id, level="info", message=_text))

    def frame_section_print(self, rets, extra=None):
        extra = extra or t(" ←_← 点击【开始爬取！】")
        self(rets)
        self(f"""<hr><p class="theme-text">{''.join(self.exp_txt)}<br>{font_color(extra, cls='theme-highlight')}</p>""")
        return rets


class BaseComicSpider(scrapy.Spider):
    """ComicSpider基类"""

    image_file_suffixes = {".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp", ".tiff", ".tif", ".ico", ".avif", ".svg"}
    text_browser_state = TextBrowserState(text='')
    process_state = ProcessState(process='init')
    say: SayToGui = None
    provider_descriptor = None
    spider_site_runtime = None
    record_sql: SqlRecorder = None
    rv_sql: SqlrV = None
    _rv_sql_degraded_notified: bool = False
    ua = {}
    total = 0
    tasks = {}
    tasks_path = {}
    mr: MetaRecorder = None
    job_context: JobContext = None
    current_job: SpiderDownloadJob = None
    _runtime_thread = None
    _runtime_origin = None
    num_of_row = 5
    search_url_head = NotImplementedError(t("需要自定义搜索网址"))
    domain = None  # REMARK(2024-08-16): 使用时用self.domain, 保留作出更改的余地
    book_id_url = ""  # book链接中id用%s转换符的形态，此为preview_url
    transfer_url = staticmethod(lambda _:_)  # 由preview_url转化为机器读的url
    kind = {}
    # e.g. kind={'作者':'xx_url_xx/artist/', ...}  当输入为'作者张三'时，self.search='xx_url_xx/artist/张三'
    mappings = {}  # mappings自定义关键字对应"固定"uri
    frame_book_format = ['title', 'preview_url']
    turn_page_search: str = None
    turn_page_info: tuple = None
    _enable_episode_dispatch = False
    remove_domain_cache_on_finished_miss = True

    def preready(self):
        ...

    @staticmethod
    def _url_origin(url: str) -> typing.Optional[str]:
        if not isinstance(url, str) or not url:
            return None
        parsed = urlparse(url)
        if parsed.scheme and parsed.netloc:
            return f"{parsed.scheme}://{parsed.netloc}"
        return None

    def request_referer(self, url: str = None) -> str:
        if origin := self._url_origin(url):
            return origin
        if self._runtime_origin:
            return self._runtime_origin
        if isinstance(self.domain, str) and self.domain:
            if origin := self._url_origin(self.domain):
                return origin
            return f"https://{self.domain}"
        raise ValueError(f"{self.__class__.__name__} cannot determine request referer")

    def _to_absolute_url(self, url: str) -> str:
        if not isinstance(url, str) or not url:
            return url
        if url.startswith("http"):
            return url
        try:
            referer = self.request_referer()
        except ValueError:
            return url
        if url.startswith("//"):
            return f"{urlparse(referer).scheme}:{url}"
        prefix = "" if url.startswith("/") else "/"
        return f"{referer}{prefix}{url}"

    def _normalize_book_urls(self, book: BookInfo):
        for attr in ("url", "preview_url", "img_preview"):
            value = getattr(book, attr, None)
            normalized = self._to_absolute_url(value) if value else value
            if normalized != value:
                setattr(book, attr, normalized)

    def _bind_runtime_context(self, job: SpiderDownloadJob):
        items = list(iter_download_items(job))
        for item in items:
            candidates = []
            if isinstance(item, Episode):
                candidates.extend([
                    getattr(item, "url", None),
                    getattr(getattr(item, "from_book", None), "url", None),
                    getattr(getattr(item, "from_book", None), "preview_url", None),
                ])
            elif isinstance(item, BookInfo):
                candidates.extend([getattr(item, "url", None), getattr(item, "preview_url", None)])
            for candidate in candidates:
                if origin := self._url_origin(candidate):
                    self._runtime_origin = origin
                    self.domain = urlparse(origin).netloc
                    existing_proxy_domains = list(getattr(self, "proxy_domains", None) or [])
                    if self.domain and self.domain not in existing_proxy_domains:
                        self.proxy_domains = [*existing_proxy_domains, self.domain] if existing_proxy_domains else [self.domain]
                    if isinstance(self.book_id_url, str) and self.book_id_url.startswith("http"):
                        self.book_id_url = correct_domain(self.domain, self.book_id_url)
                    break
            if self._runtime_origin:
                break

        for item in items:
            if isinstance(item, Episode):
                if item.from_book is not None:
                    self._normalize_book_urls(item.from_book)
                item.url = self._to_absolute_url(item.url) if item.url else item.url
            elif isinstance(item, BookInfo):
                self._normalize_book_urls(item)
                allow_redownload = bool(getattr(item, "_allow_update_redownload", False))
                sub_dir = getattr(item, "sub_dir", None)
                for ep in list(getattr(item, "episodes", None) or []):
                    if ep.from_book is None:
                        ep.from_book = item
                    if item.url and not getattr(ep.from_book, "url", None):
                        ep.from_book.url = item.url
                    if allow_redownload:
                        ep._allow_update_redownload = True
                    if sub_dir and not getattr(ep, "sub_dir", None):
                        ep.sub_dir = sub_dir
                    ep.url = self._to_absolute_url(ep.url) if ep.url else ep.url

    def emit(self, event):
        if self._runtime_thread:
            self._runtime_thread.event_q.put_nowait(event)

    def _emit_process(self, process: str):
        self.process_state.process = process
        job_id = self.current_job.job_id if self.current_job else None
        if self._runtime_thread:
            self.emit(ProcessStateEvent(job_id=job_id, process=process))

    def _task_store(self):
        return self.job_context if self.job_context else self

    @property
    def tasks_store(self):
        return self._task_store().tasks

    @property
    def tasks_path_store(self):
        return self._task_store().tasks_path

    async def _dispatch_episodes(self, book):
        episodes = book.episodes
        if not isinstance(episodes, list) or not episodes:
            raise ValueError("episode dispatch requires a non-empty list[Episode]")
        if not all(isinstance(ep, Episode) for ep in episodes):
            raise TypeError("episode dispatch requires list[Episode]")
        self._emit_process('parse section')
        for ep in episodes:
            for request in self._process_episode(ep):
                yield request

    async def iter_download_requests(self, job: SpiderDownloadJob):
        self._emit_process('start_requests')
        for item in iter_download_items(job):
            if isinstance(item, Episode):
                for request in self._process_episode(item):
                    yield request
            elif isinstance(item, BookInfo):
                if item.episodes:
                    async for request in self._dispatch_episodes(item):
                        yield request
                else:
                    for request in self._process_book(item):
                        yield request

    def _process_episode(self, ep: Episode):
        if not ep.url:
            raise ValueError(f"episode dispatch: url is required, got {ep!r}")
        for url in self.mk_page_tasks(url=ep.url):
            final_url = url if self._enable_episode_dispatch else self.transfer_url(url)
            meta = {'ep': ep} if self._enable_episode_dispatch else {'episode': ep}
            callback = self.parse_fin_page if self._enable_episode_dispatch else self.parse_section
            yield scrapy.Request(
                url=final_url,
                callback=callback, headers={**self.ua, 'Referer': self.request_referer(final_url)},
                meta=meta, dont_filter=True,
            )

    def _process_book(self, book: BookInfo):
        url = book.url if book.url and book.url.startswith("http") else self.book_id_url % book.id
        final_url = self.transfer_url(url)
        yield scrapy.Request(
            url=final_url,
            callback=self.parse_section, headers={**self.ua, 'Referer': self.request_referer(final_url)},
            meta={'book': book}, dont_filter=True,
        )

    async def start(self):
        # Scrapy 2.17 删除了旧 Spider.start() 内对同步 start_requests() 的兼容垫片，
        # 引擎只消费 async start()；start 链在此原生 async 化。
        # 叶子 _process_episode/_process_book 保持同步 gen：async gen 内
        # `yield from` 是语法错误，必须展开成 for + yield；覆写它们的站点因此
        # 不得改成 `async def`（会被此处当同步 iterable 消费而静默失效）。
        self.preready()
        async for item_or_request in self.iter_download_requests(self.current_job):
            yield item_or_request

    @abstractmethod
    def frame_book(self, response) -> dict:
        pass

    def parse_section(self, response):
        self._emit_process('parse section')

        need_sec_next_page = self.need_sec_next_page(response)
        if need_sec_next_page:
            yield scrapy.Request(url=need_sec_next_page, callback=self.parse_section, meta=response.meta)
            return

        book = response.meta.get('book')
        if book:
            self.say(f'📜 《{book.name}》')
        frame_eps_result = self.frame_section(response)
        if not frame_eps_result:
            self.logger.warning("frame_section returned empty results")
            return
        for page, url_or_ep in self._filter_page_results(book, frame_eps_result).items():
            if isinstance(url_or_ep, Episode):
                yield from self._process_episode(url_or_ep)
            elif isinstance(url_or_ep, str):
                yield scrapy.Request(url=url_or_ep, callback=self.parse_fin_page, meta={'book': book, 'page': page}, dont_filter=True)

    def need_sec_next_page(self, resp):
        pass

    @abstractmethod
    def frame_section(self, response) -> dict:
        pass

    @staticmethod
    def _page_number(page) -> int:
        stem, _ext = os.path.splitext(str(page).strip())
        return int(stem)

    def _download_pages(self, task_info: typing.Union[BookInfo, Episode]) -> set[int]:
        return {int(page) for page in (getattr(task_info, "download_pages", None) or [])}

    def _should_download_page(self, task_info: typing.Union[BookInfo, Episode], page) -> bool:
        return not (download_pages := self._download_pages(task_info)) or self._page_number(page) in download_pages

    def _filter_page_results(self, task_info: typing.Union[BookInfo, Episode], results: dict) -> dict:
        if not self._download_pages(task_info):
            return results
        return {page: url for page, url in results.items() if self._should_download_page(task_info, page)}

    def _iter_target_page_urls(self, task_info: typing.Union[BookInfo, Episode], page_urls: list):
        for page, image_url in enumerate(page_urls, start=1):
            if self._should_download_page(task_info, page):
                yield page, image_url

    def parse_fin_page(self, response):
        pass

    def mk_page_tasks(self, *arg, **kw) -> iter:
        """做这个中间件预想是：1、每一话预请求第一页，从resp中直接清洗获取items信息;
        2、设立规则处理response.follow也许可行"""
        return [kw['url']]

    @staticmethod
    def _task_md5(task_info: typing.Union[BookInfo, Episode]) -> str:
        if hasattr(task_info, 'id_and_md5'):
            return task_info.id_and_md5()[1]
        return task_info.to_tasks_obj().taskid

    @staticmethod
    def _allows_redownload(task_info: typing.Union[BookInfo, Episode] | None) -> bool:
        if task_info is None:
            return False
        if bool(getattr(task_info, "_allow_update_redownload", False)):
            return True
        from_book = getattr(task_info, "from_book", None)
        return bool(getattr(from_book, "_allow_update_redownload", False))

    def _assert_task_not_downloaded(self, task_info: typing.Union[BookInfo, Episode]):
        if conf.isDeduplicate and not self._download_pages(task_info) and not self._allows_redownload(task_info):
            taskid = self._task_md5(task_info)
            assert not self.record_sql.check_dupe(taskid), (
                f"duplicate task reached spider runtime: {taskid} / {task_info.display_title}"
            )

    def _degrade_rv_sql(self, exc: Exception, stage: str) -> None:
        rv_sql = getattr(self, "rv_sql", None)
        if rv_sql is not None:
            try:
                rv_sql.close()
            except (sqlite3.Error, OSError) as close_exc:
                if getattr(self, "logger", None):
                    self.logger.warning("rV.db close failed during degrade (%s): %s", stage, close_exc)
        self.rv_sql = None
        job_ctx = getattr(self, "job_context", None)
        if job_ctx is not None:
            job_ctx.rv_sql = None
        if getattr(self, "logger", None):
            self.logger.warning("rV.db degraded at %s; continuing download without rV index: %s", stage, exc)
        if not getattr(self, "_rv_sql_degraded_notified", False):
            self._rv_sql_degraded_notified = True
            say = getattr(self, "say", None)
            if callable(say):
                say(font_color(t("rV 索引库写入异常（%s），已自动降级跳过索引，本次漫画下载不受影响", exc), cls='theme-tip', size=3))

    def set_task(self, task_info: typing.Union[BookInfo, Episode]):
        book = task_info.from_book if isinstance(task_info, Episode) else task_info
        if book.preview_url and not book.preview_url.startswith("http"):
            prefix = "" if book.preview_url.startswith("/") else "/"
            book.preview_url = f"https://{self.domain}{prefix}{book.preview_url}"
        if getattr(book, "img_preview", None) and not book.img_preview.startswith("http"):
            prefix = "" if book.img_preview.startswith("/") else "/"
            book.img_preview = f"https://{self.domain}{prefix}{book.img_preview}"
        canonical = task_info.to_tasks_obj()
        ctx = self._task_store()
        tasks_obj = ctx.tasks.get(canonical.taskid)
        if tasks_obj is None:
            tasks_obj = canonical
            ctx.tasks[canonical.taskid] = tasks_obj
        else:
            for attr in ("title", "title_url", "episode_name", "cover_url", "source"):
                setattr(tasks_obj, attr, getattr(canonical, attr))
            if not getattr(tasks_obj, "download_pages", None):
                tasks_obj.tasks_count = canonical.tasks_count
        if self._allows_redownload(task_info):
            tasks_obj._allow_update_redownload = True
        sub_dir = getattr(task_info, "sub_dir", None) or getattr(book, "sub_dir", None)
        if sub_dir:
            tasks_obj.sub_dir = str(sub_dir)
        expected_counts = getattr(self, "_expected_task_counts", None)
        if expected_counts is None:
            expected_counts = {}
            self._expected_task_counts = expected_counts
        if download_pages := getattr(task_info, "download_pages", None):
            tasks_obj.download_pages = tuple(int(page) for page in download_pages)
            tasks_obj.tasks_count = int(getattr(task_info, "page_name_count", 0) or canonical.tasks_count)
            tasks_obj.page_name_count = tasks_obj.tasks_count
            expected_counts[tasks_obj.taskid] = len(tasks_obj.download_pages)
        else:
            expected_counts[tasks_obj.taskid] = int(tasks_obj.tasks_count or 0)
        tasks_obj.meta_info = self.mr.toMetaInfo(task_info)

        if self.rv_sql is not None:
            try:
                self.rv_sql.write_meta(**book.to_sql())
            except (sqlite3.Error, OSError) as exc:
                self._degrade_rv_sql(exc, "write_meta")

    @classmethod
    def _count_cbz_images(cls, cbz_path: pathlib.Path) -> int:
        try:
            with zipfile.ZipFile(cbz_path, "r") as zf:
                img_cnt = sum(
                    1 for name in zf.namelist()
                    if not name.endswith("/") and pathlib.Path(name).suffix.lower() in cls.image_file_suffixes
                )
            return img_cnt if img_cnt > 0 else 1
        except (zipfile.BadZipFile, OSError):
            return 1

    @classmethod
    def _downloaded_file_count(cls, task_path) -> int:
        path = pathlib.Path(task_path)
        if not path.exists():
            for cbz_cand in (path.with_name(f"{path.name}.cbz"), path.with_suffix(".cbz")):
                if cbz_cand.is_file():
                    return cls._count_cbz_images(cbz_cand)
            return 0
        if path.is_file() and path.suffix.lower() == ".cbz":
            return cls._count_cbz_images(path)
        if not path.is_dir():
            return 0
        raw_count = sum(1 for child in path.iterdir() if child.is_file() and child.suffix.lower() in cls.image_file_suffixes)
        if raw_count > 0:
            return raw_count
        cbz_inside = next((child for child in sorted(path.iterdir()) if child.is_file() and child.suffix.lower() == ".cbz"), None)
        if cbz_inside is not None:
            return cls._count_cbz_images(cbz_inside)
        return 0

    def makesure_tasks_status(self):
        if conf.isDeduplicate:
            ctx = self._task_store()
            for taskid, task_obj in ctx.tasks.items():
                force_redownload = bool(getattr(task_obj, "_allow_update_redownload", False))
                if not force_redownload and self.record_sql.check_dupe(taskid):
                    continue
                task_path = ctx.tasks_path.get(taskid)
                if task_path and (count := self._downloaded_file_count(task_path)) >= task_obj.tasks_count:
                    self.record_sql.add(taskid, pages_count=count)

    @classmethod
    def from_crawler(cls, crawler, *args, **kwargs):
        spider = cls(*args, **kwargs)
        spider._set_crawler(crawler)
        spider.mappings.update(spider.settings.get('CUSTOM_MAP') or {})

        runtime_thread = kwargs.get('runtime_thread') or spider.settings.get('_RUNTIME_THREAD')
        job = kwargs.get('job') or spider.settings.get('_CURRENT_JOB')

        if not runtime_thread:
            raise RuntimeError(f"{cls.__name__} requires runtime_thread")

        spider._runtime_thread = runtime_thread
        spider.process_state = ProcessState(process='init')
        spider.text_browser_state = TextBrowserState(text='')
        spider._all_postprocess_futures = []
        spider._finalized_tasks = set()
        spider._missing_pages = {}
        spider._expected_task_counts = {}
        job_id = job.job_id if job else None
        spider.emit(ProcessStateEvent(job_id=job_id, process='spider_init'))
        spider.say = SayToGui(spider, state=spider.text_browser_state, event_q=runtime_thread.event_q, job_id=job_id)

        spider._rv_sql_degraded_notified = False
        spider.record_sql = SqlRecorder()
        spider.rv_sql = None
        try:
            spider.rv_sql = SqlrV(1 if spider.name in spider.settings.get('SPECIAL') else 0).connect()
        except (sqlite3.Error, OSError) as exc:
            spider._degrade_rv_sql(exc, "init")
        try:
            spider.provider_descriptor = resolve_provider_descriptor_by_spider(spider.name)
            spider.spider_site_runtime = create_spider_site_runtime(spider.name, conf_state=conf)
            spider.mr = MetaRecorder(conf)

            if job:
                spider.current_job = job
                spider._job_id = job.job_id
                spider._bind_runtime_context(job)
                spider.job_context = create_job_context(job, spider.record_sql, spider.rv_sql, spider.mr)
                spider.tasks = spider.job_context.tasks
                spider.tasks_path = spider.job_context.tasks_path
        except BaseException:
            if spider.rv_sql is not None:
                try:
                    spider.rv_sql.close()
                except (sqlite3.Error, OSError) as close_exc:
                    if getattr(spider, "logger", None):
                        spider.logger.warning("rV.db close failed during from_crawler rollback: %s", close_exc)
            raise

        return spider

    def _remove_cache(self):
        domain_cache = temp_p.joinpath(f"{self.name}_domain.txt")
        if domain_cache.exists():
            os.remove(domain_cache)

    def _finish_counters(self, stats):
        downloaded_count = stats.get_value('file_status_count/downloaded', 0)
        uptodate_count = stats.get_value('file_status_count/uptodate', 0)
        total = self.job_context.total if self.job_context else self.total
        return downloaded_count, uptodate_count, downloaded_count + uptodate_count, total

    def _flush_unfinalized_missing_manifests(self, skip_corrupt: bool) -> None:
        if not skip_corrupt:
            return
        missing_map = getattr(self, "_missing_pages", None) or {}
        if not missing_map:
            return
        finalized = getattr(self, "_finalized_tasks", None) or set()
        tasks_map = self.tasks_store if getattr(self, "job_context", None) else getattr(self, "tasks", {})
        paths_map = self.tasks_path_store if getattr(self, "job_context", None) else getattr(self, "tasks_path", {})
        for taskid, entries in missing_map.items():
            if not entries or taskid in finalized:
                continue
            tasks_obj = tasks_map.get(taskid) if isinstance(tasks_map, dict) else None
            raw_path = (paths_map.get(taskid) if isinstance(paths_map, dict) else None) or getattr(tasks_obj, "local_path", None)
            if raw_path is None:
                continue
            src = pathlib.Path(raw_path)
            meta_info = getattr(tasks_obj, "meta_info", None)
            is_ep = bool(getattr(meta_info, "is_ep", False)) or bool(getattr(tasks_obj, "episode_name", None))
            manifest_dir = src.parent if is_ep else src
            book_label = src.parent.name if is_ep else src.name
            _write_missing_manifest(
                manifest_dir,
                book_label,
                entries,
                episode_name=src.name if is_ep else None,
            )

    def _drain_postprocess_futures(self) -> list[BaseException]:
        all_pp = list(getattr(self, "_all_postprocess_futures", ()) or ())
        pending_pp = list(getattr(self, "_pending_postprocess", ()) or ())
        if pending_pp:
            seen_ids = {id(f) for f in all_pp}
            all_pp.extend(f for f in pending_pp if id(f) not in seen_ids)
        if not all_pp:
            return []
        errors = get_postprocess_executor().wait_pending(all_pp, timeout=None)
        if isinstance(getattr(self, "_all_postprocess_futures", None), list):
            self._all_postprocess_futures.clear()
        return errors

    def _is_skip_corrupt_tolerated(self, downloaded_count: int, uptodate_count: int, total: int) -> bool:
        if not get_postprocess_skip_corrupt():
            return False
        processed_count = downloaded_count + uptodate_count
        if processed_count <= 0:
            return False
        missing_map = getattr(self, "_missing_pages", None) or {}
        skipped_missing_count = sum(len(entries) for entries in missing_map.values())
        return not total or (processed_count + skipped_missing_count) >= total

    def close(self, reason):
        skip_corrupt = get_postprocess_skip_corrupt()
        self._flush_unfinalized_missing_manifests(skip_corrupt)
        pp_errors = self._drain_postprocess_futures()
        if pp_errors and getattr(self, "logger", None):
            self.logger.error("postprocess failed during spider close: %s", pp_errors[0])

        stats = self.crawler.stats
        downloaded_count, uptodate_count, processed_count, total = self._finish_counters(stats)
        skip_corrupt_tolerated = self._is_skip_corrupt_tolerated(downloaded_count, uptodate_count, total)
        incomplete = reason == "finished" and bool(total) and processed_count < total and not skip_corrupt_tolerated
        if self.current_job:
            self.current_job.finish_reason = reason
            if pp_errors:
                self.current_job.runtime_success = False
                self.current_job.runtime_error = f"postprocess failed: {pp_errors[0]}"
            else:
                self.current_job.runtime_success = reason == "finished" and not incomplete
                self.current_job.runtime_error = (
                    f"incomplete download: processed={processed_count}/{total}, downloaded={downloaded_count}, uptodate={uptodate_count}"
                    if incomplete else
                    reason if "error" in reason else None
                )
        try:
            self.makesure_tasks_status()
        except Exception as e:
            self.logger.error(f"Error closing resources: {e}")
            reason = "error"
        sleep(0.3)
        if self.record_sql:
            self.record_sql.close()
        if self.rv_sql is not None:
            try:
                self.rv_sql.close()
            except (sqlite3.Error, OSError) as close_exc:
                if getattr(self, "logger", None):
                    self.logger.warning("rV.db close failed during spider close: %s", close_exc)
        if reason == "ConnectionResetError":
            return
        elif reason == "finished":
            self._handle_finished_status(stats, skip_corrupt_tolerated=skip_corrupt_tolerated)
            if not pp_errors:
                self._emit_process('fin')
        elif "error" in reason:
            self._handle_error_status(reason)
            self._remove_cache()

    def _handle_finished_status(self, stats, *, skip_corrupt_tolerated: bool | None = None):
        if 'init' in self.process_state.process:
            self.say(font_color('unknown init end, if cgs not work, please contact maintainer with log', cls='theme-tip'))
            return
        downloaded_count, uptodate_count, processed_count, total = self._finish_counters(stats)
        if skip_corrupt_tolerated is None:
            skip_corrupt_tolerated = self._is_skip_corrupt_tolerated(downloaded_count, uptodate_count, total)
        exception_count = stats.get_value('process_exception/count', 0)
        remove_domain_cache = bool(self.remove_domain_cache_on_finished_miss)
        if total and processed_count < total:
            missing_count = total - processed_count
            self.say(font_color(f'miss: new[{downloaded_count}], cache[{uptodate_count}], miss[{missing_count}]<br>',
                cls='theme-err' if not skip_corrupt_tolerated else 'theme-tip', size=3))
            if remove_domain_cache and not skip_corrupt_tolerated:
                self._remove_cache()
        elif total != 0 and processed_count > 0:
            if downloaded_count:
                _str = t("~~~后台已下载[%s]张图片 ヾ(￣▽￣ )~~", downloaded_count)
                if uptodate_count:
                    _str = f'cache[{uptodate_count}] / {_str}'
            else:
                _str = f'cache[{uptodate_count}]'
            self.say(font_color(_str, cls='theme-success', size=4))
        elif not downloaded_count and exception_count > 0:
            last_exception = stats.get_value("process_exception/last_exception", "")
            self.say(font_color(
                f'<br>{t("~~~…(￣┰￣*)………后台异常退出，最后捕捉的异常信息为<br>%s", last_exception)}<br>log path/日志文件地址: [{self.settings.get("LOG_FILE")}]',
                cls='theme-err', size=3))
            if remove_domain_cache:
                self._remove_cache()
        else:
            self.say(font_color(f'{t("~~~…(￣┰￣*)………后台正常退出没有产生图片任务，请自行检查输入")}<br>', cls='theme-highlight', size=4))

    def _handle_error_status(self, reason):
        if reason.startswith("[error]"):
            self.say(font_color(f"[httpok]{reason}" if "http" in reason else reason, cls='theme-err', size=4))
        error_guides = (
            t("1、打开下方的日志文件，查阅看有没开发者定义了的错误提示，或者是重试能解决的网络问题如 ReadTimeout"),
            t("2、第1步非网络问题的话，重启(retry)程序 > 更改配置 > 日志等级设为`DEBUG` > 重复引发出错的步骤"),
            t("3、第2步得出的日志同一种错误一直重复的话，请到群反映或提issue"),
        )
        self.say(
            font_color(f'{t("~~~…(￣┰￣*)………后台挂了，排错操作指引如下")}<br>', size=4) +
            font_color('<br>'.join(error_guides), cls='theme-tip', size=3) + "<br>" +
            font_color(f'log path/日志文件地址: [{self.settings.get("LOG_FILE")}]', cls='theme-err', size=3)
        )


class BaseComicSpider2(BaseComicSpider):
    """skip find page from book_page"""

    def parse_section(self, response):
        self._emit_process('parse section')

        meta = response.meta
        ep = meta.get('episode')
        if ep:
            book = ep.from_book
            this_uuid, this_md5 = ep.id_and_md5()
            ep_name = ep.name
            this_info = ep
        else:
            book = meta.get('book')
            this_uuid, this_md5 = book.id_and_md5()
            ep_name = None
            this_info = book
        book.name = PresetHtmlEl.sub(book.name)
        self._assert_task_not_downloaded(this_info)
        self.say(f'''📜 《{this_info.display_title}》''')
        results = self.frame_section(response)
        this_info.pages = len(results)
        self.set_task(this_info)
        for page, url in self._filter_page_results(this_info, results).items():
            item = ComicspiderItem()
            item['title'] = book.name
            item['page'] = str(page)
            item['section'] = ep_name
            item['image_urls'] = [url]
            item['uuid'] = this_uuid
            item['uuid_md5'] = this_md5
            if self.job_context:
                self.job_context.total += 1
            self.total += 1
            yield item
        self._emit_process('fin')


class BaseComicSpider3(BaseComicSpider):
    """Antique grade! No episode, but three or more jump"""

    def parse_section(self, response):
        self._emit_process('parse section')
        book = response.meta.get('book')

        if "task_validated" not in response.meta:
            self._assert_task_not_downloaded(book)

        sec_page = response.meta.get('sec_page', 1)
        self.say(f'<br>📜 《{book.name}》 page-of-{sec_page}')
        results, next_page_flag = self.frame_section(response)
        if next_page_flag:
            meta = deepcopy(response.meta)
            meta.update(frame_results=results, sec_page=sec_page + 1, task_validated=1)
            yield scrapy.Request(url=next_page_flag, callback=self.parse_section, meta=meta)
        else:
            book.name = PresetHtmlEl.sub(book.name)
            book.pages = len(results)
            self.set_task(book)
            for page, url in self._filter_page_results(book, results).items():
                meta = {'book': book, 'page': page}
                yield scrapy.Request(url=url, callback=self.parse_fin_page, meta=meta)


class FormReqBaseComicSpider(BaseComicSpider):
    """e.g. mangabz"""
    body = BodyFormat()

