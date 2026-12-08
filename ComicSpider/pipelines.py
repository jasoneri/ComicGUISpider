# -*- coding: utf-8 -*-
import inspect
import os
import pathlib
import re
import sqlite3
import threading
from io import BytesIO
from time import sleep

from curl_cffi import requests as curl_requests
import pillow_avif
from itemadapter import ItemAdapter
from scrapy import signals
from scrapy.http import Request, Response
from scrapy.http.request import NO_CALLBACK
from scrapy.pipelines.files import FileException
from scrapy.pipelines.images import ImagesPipeline, ImageException
from scrapy.utils.defer import deferred_from_coro
from twisted.internet.defer import DeferredSemaphore, maybeDeferred
from twisted.internet.task import deferLater
from twisted.internet.threads import deferToThread
from twisted.python.failure import Failure

from ComicSpider.runtime.job_models import iter_download_items
from utils import conf, TaskObj, TasksObj
from utils.core import sanitize_for_path
from utils.meta import ComicInfo
from utils.path_guard import guard_file_path, guard_folder_path, sanitize_segment
from utils.postprocess_worker import (
    get_postprocess_executor,
    get_postprocess_image_format,
    get_postprocess_skip_corrupt,
)
from utils.chore import set_author_ahead
from utils.website.providers.jm import JmUtils
from utils.website.providers.mangabz import MangabzUtils
from utils.config.rule import CgsRuleMgr
from utils.i18n import t
from utils.protocol import BackoffEvent, BarProgressEvent, TasksObjEvent


class PageNamingMgr:
    img_sv_type = getattr(conf, 'img_sv_type', 'jpg')
    img_suffix_regex = re.compile(r'\.(jpg|png|gif|jpeg|bmp|webp|tiff|tif|ico|avif|svg)$')

    def __init__(self):
        self.digits_map = {}

    def __call__(self, taskid, page, info):
        if isinstance(page, str) and bool(self.img_suffix_regex.search(page)):
            return page
        elif not self.digits_map.get(taskid):
            task = info.spider.tasks[taskid]
            self.digits_map[taskid] = len(str(getattr(task, "page_name_count", None) or task.tasks_count))
        digits = self.digits_map[taskid]
        return f"{str(page).zfill(digits)}.{self.img_sv_type}"


class ComicPipeline(ImagesPipeline):
    err_flag = 0
    _sub_index = re.compile(r"^\(.*?\)")
    
    @classmethod
    def from_crawler(cls, crawler):
        pipe = super(ComicPipeline, cls).from_crawler(crawler)
        pipe.page_naming = PageNamingMgr()
        pipe.missing_pages = {}
        pipe.err_flag = 0
        crawler.signals.connect(pipe._on_spider_closed, signal=signals.spider_closed)
        return pipe

    def _on_spider_closed(self, spider, reason):
        all_futures = list(getattr(spider, "_all_postprocess_futures", ()) or ())
        pending_only = list(getattr(spider, "_pending_postprocess", ()) or ())
        if pending_only:
            seen_ids = {id(f) for f in all_futures}
            all_futures.extend(f for f in pending_only if id(f) not in seen_ids)
        if not all_futures:
            return None

        def _apply_errors(errors):
            if not errors:
                return
            first_err = str(errors[0])
            if logger := getattr(spider, "logger", None):
                logger.error("postprocess failed during spider_closed: %s", first_err)
            job = getattr(spider, "current_job", None)
            if job is not None:
                job.runtime_success = False
                job.runtime_error = first_err

        from twisted.internet import reactor

        if getattr(reactor, "running", False):
            dfd = deferToThread(get_postprocess_executor().wait_pending, all_futures, None)
            dfd.addCallback(_apply_errors)
            return dfd
        _apply_errors(get_postprocess_executor().wait_pending(all_futures, timeout=None))
        return None

    def media_failed(self, failure, request, info):
        try:
            super().media_failed(failure, request, info)
        except FileException as exc:
            if str(exc) or failure.value is None:
                raise
            raise FileException(f"{type(failure.value).__name__}: {failure.value}") from failure.value

    async def _check_media_to_download(self, request, info, item):
        try:
            return await super()._check_media_to_download(request, info, item)
        except FileException:
            # Expected media download/validation failure already logged by media_failed / media_downloaded.
            # Parent MediaPipeline._process_request accepts FileInfo | Failure and caches/errbacks it
            # without emitting redundant ERROR tracebacks via logger.exception().
            return Failure()

    def get_media_requests(self, item, info):
        urls = ItemAdapter(item).get(self.images_urls_field, [])
        spider = info.spider
        headers = dict(getattr(spider, "image_ua", {}) or {})
        resolver = getattr(spider, "image_request_meta", None)
        requests = []
        for url in urls:
            meta = {}
            if callable(resolver):
                meta = resolver(url=url, item=item)
                if meta is None:
                    meta = {}
                elif not isinstance(meta, dict):
                    raise TypeError(f"{type(spider).__name__}.image_request_meta() must return dict or None")
                else:
                    meta = dict(meta)
            request_headers = dict(headers)
            extra_headers = meta.get("headers") if isinstance(meta, dict) else None
            if extra_headers is not None:
                if not isinstance(extra_headers, dict):
                    raise TypeError(f"{type(spider).__name__}.image_request_meta()['headers'] must return dict when provided")
                request_headers.update(dict(extra_headers))
            requests.append(Request(url, callback=NO_CALLBACK, headers=request_headers, meta={**meta, "uuid_md5": item.get("uuid_md5")}))
        return requests

    @staticmethod
    def _is_force_redownload(spider, item) -> bool:
        if isinstance(item, dict) and bool(item.get("_allow_update_redownload", False)):
            return True
        if spider is None:
            return False
        taskid = item.get("uuid_md5") if isinstance(item, dict) else None
        tasks = getattr(spider, "tasks", None) or {}
        if taskid and bool(getattr(tasks.get(taskid), "_allow_update_redownload", False)):
            return True
        current_job = getattr(spider, "current_job", None)
        if current_job is not None:
            for job_item in iter_download_items(current_job):
                if bool(getattr(job_item, "_allow_update_redownload", False)) or bool(
                    getattr(getattr(job_item, "from_book", None), "_allow_update_redownload", False)
                ):
                    if not taskid:
                        return True
                    id_fn = getattr(job_item, "id_and_md5", None)
                    if callable(id_fn) and id_fn()[1] == taskid:
                        return True
        return False

    def media_to_download(self, request: Request, info, *, item=None):
        if self._is_force_redownload(getattr(info, "spider", None), item):
            return None
        return super().media_to_download(request, info, item=item)

    @staticmethod
    def _sanitize_sub_dir_segments(raw_sub_dir) -> tuple[str, ...]:
        text = str(raw_sub_dir or "").strip()
        if not text:
            return ()
        segments: list[str] = []
        for raw_part in re.split(r"[\\/]+", text):
            part = raw_part.strip()
            if not part or part in {".", ".."} or ":" in part:
                continue
            cleaned = sanitize_segment(part, is_file=False)
            if cleaned and cleaned not in {".", ".."}:
                segments.append(cleaned)
        return tuple(segments)

    @classmethod
    def _lookup_library_sub_dir(cls, spider, tasks_obj, title: str) -> str:
        cache = getattr(spider, "_library_subdir_cache", None)
        if cache is None:
            cache = {}
            from utils.subscription.library import LocalLibraryStore

            spider_name = str(getattr(spider, "name", "") or "").strip()
            site_aliases = {"kaobei": "manga_copy"}
            site_index = LocalLibraryStore.site_index_for_name(site_aliases.get(spider_name, spider_name))
            if site_index is not None:
                store = getattr(spider, "_library_store", None) or LocalLibraryStore()
                for book in store.load(site_index):
                    sub = str(getattr(book, "sub_dir", "") or "").strip()
                    if not sub:
                        continue
                    for key in (
                        getattr(book, "url", None),
                        getattr(book, "preview_url", None),
                        getattr(book, "name", None),
                        sanitize_for_path(str(getattr(book, "name", "") or "")),
                    ):
                        norm = str(key or "").strip()
                        if norm and norm not in cache:
                            cache[norm] = sub
            spider._library_subdir_cache = cache
        for candidate in (
            getattr(tasks_obj, "title_url", None),
            getattr(tasks_obj, "title", None),
            title,
        ):
            norm = str(candidate or "").strip()
            if norm and norm in cache:
                return cache[norm]
        return ""

    @classmethod
    def _resolve_sub_dir_segments(cls, spider, tasks_obj, title: str, item) -> tuple[str, ...]:
        raw = (
            (item.get("sub_dir") if isinstance(item, dict) else None)
            or getattr(tasks_obj, "sub_dir", None)
        )
        if not raw and spider is not None:
            current_job = getattr(spider, "current_job", None)
            taskid = item.get("uuid_md5") if isinstance(item, dict) else None
            if current_job is not None:
                for job_item in iter_download_items(current_job):
                    candidate = getattr(job_item, "sub_dir", None) or getattr(
                        getattr(job_item, "from_book", None), "sub_dir", None
                    )
                    if not candidate:
                        continue
                    id_fn = getattr(job_item, "id_and_md5", None)
                    if not taskid or (callable(id_fn) and id_fn()[1] == taskid):
                        raw = candidate
                        break
            if not raw:
                raw = cls._lookup_library_sub_dir(spider, tasks_obj, title)
        return cls._sanitize_sub_dir_segments(raw)

    # 图片存储前调用
    def file_path(self, request, response=None, info=None, *, item=None):
        title = sanitize_for_path(item.get('title'))
        section = sanitize_for_path(item.get('section') or '')
        taskid = item.get('uuid_md5')
        page = self.page_naming(taskid, item.get('page'), info)
        spider = self.spiderinfo.spider
        basepath = pathlib.Path(spider.settings.get('SV_PATH') or conf.sv_path)
        path = self.file_folder(basepath, section, spider, title, item)
        fin = str(guard_file_path(path, page))
        return fin

    def file_folder(self, basepath, section, spider, title, item):
        uuid_md5 = item['uuid_md5']
        if uuid_md5 in spider.tasks_path:
            return spider.tasks_path[uuid_md5]
        tasks_obj = spider.tasks.get(uuid_md5)
        skip_collection = bool(item.get('skip_collection') or getattr(tasks_obj, 'skip_collection', False))
        effective_section = '' if skip_collection else section
        sub_segments = self._resolve_sub_dir_segments(spider, tasks_obj, title, item)
        if spider.name in spider.settings.get('SPECIAL'):
            _title = self._sub_index.sub('', set_author_ahead(title))
            if effective_section:
                sec_name = f"{effective_section}[{item['uuid']}]" if conf.addUuid else effective_section
                path = guard_folder_path(basepath, t("_本子"), *sub_segments, _title, sec_name)
            else:
                dir_name = f"{_title}[{item['uuid']}]" if conf.addUuid else _title
                path = guard_folder_path(basepath, t("_本子"), *sub_segments, dir_name)
        else:
            path = (
                guard_folder_path(basepath, *sub_segments, title, effective_section)
                if effective_section
                else guard_folder_path(basepath, *sub_segments, title)
            )
        
        basepath = pathlib.Path(basepath)
        os.makedirs(path, exist_ok=True)
        # init .cgsRule
        CgsRuleMgr.create(basepath, conf.downloaded_handle)
        # sv metaInfo
        if tasks_obj and getattr(tasks_obj, 'meta_info', None):
            tasks_obj.meta_info.sv_meta_in(path)
        if tasks_obj is not None:
            tasks_obj.local_path = str(path)
            self._emit_task(spider, tasks_obj)
        # cache file_folder
        spider.tasks_path[uuid_md5] = path
        return path

    def _emit_task(self, spider, tasks_obj):
        spider.emit(TasksObjEvent(job_id=getattr(spider, '_job_id', None), task_obj=tasks_obj, is_new=True))

    @staticmethod
    def _processed_file_count(stats):
        return stats.get_value('file_status_count/downloaded', default=0) + stats.get_value('file_status_count/uptodate', default=0)

    @staticmethod
    def _skipped_file_count(spider):
        return sum(len(entries) for entries in spider._missing_pages.values())

    def _sync_item_progress(self, spider, stats, item):
        total = getattr(spider, 'total', 0) or 0
        processed = self._processed_file_count(stats) + self._skipped_file_count(spider)
        percent = min(100, int((processed / total) * 100)) if total else 0
        spider.emit(BarProgressEvent(job_id=getattr(spider, '_job_id', None), percent=percent))
        task_obj = TaskObj(item.get('uuid_md5'), item.get('page'), item['image_urls'][0])
        self._clear_missing_page(spider, task_obj.taskid, task_obj.page)
        self._record_task_progress(spider, task_obj)

    @staticmethod
    def _format_failure_reason(results) -> str:
        reasons = []
        for ok, file_info in results:
            if ok:
                continue
            if isinstance(file_info, Failure):
                exc = file_info.value
                if isinstance(exc, BaseException):
                    text = str(exc).strip()
                    if text:
                        reason = text
                    else:
                        cause = exc.__cause__ or exc.__context__
                        reason = f"{type(cause).__name__}: {cause}" if cause is not None else type(exc).__name__
                else:
                    reason = str(file_info.getErrorMessage() or file_info)
            else:
                reason = str(file_info)
            if reason and reason not in reasons:
                reasons.append(reason)
        return "; ".join(reasons) if reasons else "no-media-request"

    def _register_missing_page(self, spider, item, results) -> dict:
        adapter = ItemAdapter(item)
        taskid = adapter.get('uuid_md5')
        page = adapter.get('page')
        urls = adapter.get(self.images_urls_field, []) or []
        url = urls[0] if urls else None
        reason = self._format_failure_reason(results)
        record = {
            'taskid': taskid,
            'page': page,
            'url': url,
            'reason': reason,
        }

        bucket_key = taskid if taskid is not None else '__unknown__'
        bucket = self.missing_pages.setdefault(bucket_key, [])
        if not any(
            entry['page'] == page and entry['url'] == url
            for entry in bucket
        ):
            bucket.append(record)

        if taskid is not None and taskid in spider.tasks:
            tasks_obj = spider.tasks[taskid]
            task_missing = tasks_obj.__dict__.setdefault('missing_pages', [])
            failed_obj = TaskObj(taskid, page, url)
            failed_obj.success = False
            failed_obj.error = reason
            if not any(
                existing.page == page and existing.url == url
                for existing in task_missing
            ):
                task_missing.append(failed_obj)

        self.err_flag += 1
        spider.crawler.stats.inc_value('file_status_count/failed')
        spider.logger.warning(
            "[pipeline] missing page registered | taskid=%s | page=%s | url=%s | reason=%s",
            taskid or "-",
            page if page is not None else "-",
            url or "-",
            reason,
        )
        return record

    def _clear_missing_page(self, spider, taskid, page) -> None:
        if taskid is None or page is None:
            return
        page_key = str(page)
        if taskid in self.missing_pages:
            remaining = [
                entry for entry in self.missing_pages[taskid]
                if str(entry['page']) != page_key
            ]
            if remaining:
                self.missing_pages[taskid] = remaining
            else:
                del self.missing_pages[taskid]
        if taskid in spider.tasks and 'missing_pages' in spider.tasks[taskid].__dict__:
            spider.tasks[taskid].missing_pages = [
                entry for entry in spider.tasks[taskid].missing_pages
                if str(entry.page) != page_key
            ]

    @staticmethod
    def _run_postprocess(spider, tasks_obj, target_path, *, missing_pages=None):
        meta_info = getattr(tasks_obj, 'meta_info', None)
        image_format = get_postprocess_image_format()
        skip_corrupt = get_postprocess_skip_corrupt()
        is_comic_cbz = bool(getattr(meta_info, "pack_cbz", isinstance(meta_info, ComicInfo)))
        if is_comic_cbz or image_format != "keep" or skip_corrupt:
            future = get_postprocess_executor().submit(
                target_path,
                is_ep=bool(getattr(meta_info, 'is_ep', False)),
                create_cbz=is_comic_cbz,
                image_format=image_format,
                skip_corrupt=skip_corrupt,
                expected_pages=list(missing_pages or []),
            )
            spider._all_postprocess_futures.append(future)
            if logger := getattr(spider, 'logger', None):
                future.add_done_callback(
                    lambda f: logger.error("postprocess failed: %s", f.exception()) if not f.cancelled() and f.exception() else None
                )
            return future
        if meta_info is not None:
            meta_info.fin_callback(pathlib.Path(target_path))
        return None

    @staticmethod
    def _expected_task_count(spider, tasks_obj) -> int:
        expected_map = getattr(spider, "_expected_task_counts", None) or {}
        if tasks_obj.taskid in expected_map:
            return int(expected_map[tasks_obj.taskid])
        download_pages = getattr(tasks_obj, "download_pages", None)
        if download_pages:
            return len(download_pages)
        return int(getattr(tasks_obj, "tasks_count", 0) or 0)

    @classmethod
    def _finalize_task(cls, spider, tasks_obj, *, missing_pages=()):
        if tasks_obj.taskid in spider._finalized_tasks:
            return
        spider._finalized_tasks.add(tasks_obj.taskid)
        tasks_path_map = getattr(spider, "tasks_path", None) or {}
        target_path = tasks_path_map.get(tasks_obj.taskid) or getattr(tasks_obj, "local_path", None)
        if target_path is not None:
            cls._run_postprocess(spider, tasks_obj, pathlib.Path(target_path), missing_pages=missing_pages)
        actual_pages = len(tasks_obj.downloaded)
        if actual_pages > 0:
            if conf.isDeduplicate:
                spider.record_sql.add(tasks_obj.taskid, pages_count=actual_pages)
            rv_sql = getattr(spider, "rv_sql", None)
            if rv_sql is not None:
                try:
                    rv_sql.write_episode(tasks_obj.title, tasks_obj.episode_name)
                except (sqlite3.Error, OSError) as exc:
                    if hasattr(spider, "_degrade_rv_sql"):
                        spider._degrade_rv_sql(exc, "write_episode")
                    else:
                        if logger := getattr(spider, "logger", None):
                            logger.warning("rV.db degraded at write_episode; continuing download without rV index: %s", exc)
                        spider.rv_sql = None

    @classmethod
    def _record_task_progress(cls, spider, task_obj):
        _tasks = spider.tasks[task_obj.taskid]
        _tasks.downloaded.append(task_obj)
        missing_pages = spider._missing_pages.get(task_obj.taskid, [])
        done_count = len(_tasks.downloaded) + len(missing_pages)
        expected_count = cls._expected_task_count(spider, _tasks)
        curr_progress = int(done_count / expected_count * 100) if expected_count else 100
        if curr_progress >= 100:
            cls._finalize_task(spider, _tasks, missing_pages=missing_pages)
        spider.emit(TasksObjEvent(job_id=getattr(spider, '_job_id', None), task_obj=task_obj, is_new=False))

    def item_completed(self, results, item, info):
        completed_item = super(ComicPipeline, self).item_completed(results, item, info)
        if not any(
            ok and isinstance(file_info, dict) and file_info.get('status') in {'downloaded', 'uptodate'}
            for ok, file_info in results
        ):
            self._register_missing_page(info.spider, item, results)
            if get_postprocess_skip_corrupt() and item.get('uuid_md5') in info.spider.tasks:
                spider = info.spider
                taskid = item.get('uuid_md5')
                urls = item.get('image_urls') or ['']
                page_val = item.get('page')
                filename = self.page_naming(taskid, page_val, info)
                spider._missing_pages.setdefault(taskid, []).append({
                    'page': page_val, 'filename': filename, 'url': str(urls[0]), 'reason': 'download_failed',
                })
                _tasks = spider.tasks[taskid]
                done_count = len(_tasks.downloaded) + len(spider._missing_pages[taskid])
                expected_count = self._expected_task_count(spider, _tasks)
                if expected_count and done_count >= expected_count:
                    self._finalize_task(spider, _tasks, missing_pages=spider._missing_pages[taskid])
                total = getattr(spider, 'total', 0) or 0
                if total:
                    processed = self._processed_file_count(spider.crawler.stats) + self._skipped_file_count(spider)
                    percent = min(100, int((processed / total) * 100))
                    spider.emit(BarProgressEvent(job_id=getattr(spider, '_job_id', None), percent=percent))
                failed_task_obj = TaskObj(taskid, page_val, str(urls[0]))
                failed_task_obj.success = False
                spider.emit(TasksObjEvent(
                    job_id=getattr(spider, '_job_id', None),
                    task_obj=failed_task_obj,
                    is_new=False,
                ))
            return completed_item
        self._sync_item_progress(info.spider, info.spider.crawler.stats, item)
        return completed_item


class EHentaiComicPipeline(ComicPipeline):
    """H@H 图片失败转移。行为契约见 CGS019"""

    eh_node_switch_max = 3
    eh_view_page_timeout = 15
    eh_node_reroll_max = 1
    eh_transient_retry_max = 1
    eh_transient_backoff_base = 1.5
    eh_transient_backoff_max = 6.0
    _HATH_SUFFIX = "hath.network"
    _TRANSIENT_ERROR_NAMES = frozenset({
        "ConnectionLost", "ConnectionDone", "ConnectionAborted", "ConnectionResetError",
        "ResponseFailed", "ResponseNeverReceived", "ResponseDataLossError", "IndexError",
    })
    _hath_image_gate: DeferredSemaphore | None = None

    async def _check_media_to_download(self, request, info, item):
        spider = info.spider
        # 首跳与未失败主机用完整预算,fast 只用于 failed_hosts 复检(见 _download_via_node_switch)。
        timeout = spider.hath_image_download_timeout
        gate = self._image_gate(request, info)
        if gate is None:
            result, failure = await self._attempt_with_transient_retry(request, info, item, timeout, spider)
        else:
            await gate.acquire()
            try:
                result, failure = await self._attempt_with_transient_retry(request, info, item, timeout, spider)
            finally:
                gate.release()
        if failure is None:
            return result
        return await self._download_via_node_switch(request, info, item, spider)

    def _image_gate(self, request, info):
        """hath 图片专用并发闸;页面类请求返回 None,不受其阻塞。"""
        host = self._host_of(request.url)
        if not host.endswith(self._HATH_SUFFIX):
            return None
        if self._hath_image_gate is None:
            self._hath_image_gate = DeferredSemaphore(
                int(getattr(info.spider, "eh_image_concurrency", 4))
            )
        return self._hath_image_gate

    async def _download_via_node_switch(self, request, info, item, spider):
        view_page_url = request.meta.get("view_page_url")
        if not view_page_url:
            raise ImageException(
                f"ehentai image failed first attempt and no /s/ page context to switch node: {request.url}"
            )

        page = item.get("page")
        nl_token = request.meta.get("nl_token")
        failed_hosts = {self._host_of(request.url)}
        last_error = None
        for attempt in range(1, self.eh_node_switch_max + 1):
            try:
                image_url, nl_token = await self._switch_to_fresh_host(
                    view_page_url, nl_token, spider, failed_hosts, page
                )
            except Exception as exc:
                last_error = exc
                spider.logger.warning(
                    "[eh] view-page reload failed (attempt %s/%s) | url=%s | error=%s: %s",
                    attempt, self.eh_node_switch_max, view_page_url, type(exc).__name__, exc,
                )
                break

            host = self._host_of(image_url)
            timeout = (
                spider.hath_image_download_timeout_fast
                if host in failed_hosts
                else spider.hath_image_download_timeout
            )
            spider.logger.warning(
                "[eh] switch hath node %s/%s | page=%s | host=%s | timeout=%s | budget=%s",
                attempt, self.eh_node_switch_max, page, host, timeout,
                "recheck" if host in failed_hosts else "full",
            )
            retry_request = Request(image_url, callback=NO_CALLBACK, meta={
                "download_timeout": timeout,
                "max_retry_times": 0,
                "view_page_url": view_page_url,
                "nl_token": nl_token,
            })
            gate = self._image_gate(retry_request, info)
            if gate is None:
                result, failure = await self._attempt_with_transient_retry(
                    retry_request, info, item, timeout, spider
                )
            else:
                await gate.acquire()
                try:
                    result, failure = await self._attempt_with_transient_retry(
                        retry_request, info, item, timeout, spider
                    )
                finally:
                    gate.release()
            if failure is None:
                return result
            last_error = failure
            failed_hosts.add(host)

        spider.logger.warning(
            "[eh] give up image after %s node switches | page=%s | url=%s | last_error=%s: %s",
            self.eh_node_switch_max, page, request.url,
            type(getattr(last_error, "value", last_error)).__name__, last_error,
        )
        raise ImageException(
            f"ehentai image failed after {self.eh_node_switch_max} node switches: {request.url}"
        )

    async def _switch_to_fresh_host(self, view_page_url, nl_token, spider, failed_hosts, page):
        image_url, nl_token = await self._reload_view_page(view_page_url, nl_token, spider)
        for _ in range(self.eh_node_reroll_max):
            host = self._host_of(image_url)
            if host not in failed_hosts:
                break
            spider.logger.warning(
                "[eh] reload handed back a host that already failed, reloading again | page=%s | host=%s",
                page, host,
            )
            image_url, nl_token = await self._reload_view_page(view_page_url, nl_token, spider)
        return image_url, nl_token

    @staticmethod
    def _host_of(url):
        from urllib.parse import urlparse

        return (urlparse(url).hostname or "").lower()

    def media_downloaded(self, response, request, info, *, item=None):
        # 带宽超限时 H@H 回的是 200 + 509 占位 GIF,存下来就是坏页,必须显式判失败。
        if str(getattr(response, "url", "") or "").endswith("509.gif"):
            raise ImageException(f"hath bandwidth exceeded, view page served 509 placeholder: {request.url}")
        return super().media_downloaded(response, request, info, item=item)

    async def _attempt_with_transient_retry(self, request, info, item, timeout, spider):
        result, failure = await self._attempt_once(request, info, item, timeout)
        if failure is None:
            return result, None
        for index in range(1, self.eh_transient_retry_max + 1):
            root = self._root_cause_name(failure)
            if not self._is_transient(failure):
                spider.logger.warning(
                    "[eh] failure has no transient root, switching node instead | url=%s | root=%s",
                    request.url, root,
                )
                return None, failure
            delay = self._transient_backoff(index)
            spider.logger.warning(
                "[eh] transient link error, backoff %.1fs then retry same node (%s/%s) | url=%s | root=%s",
                delay, index, self.eh_transient_retry_max, request.url, root,
            )
            # 该协程由 Twisted 的 ensureDeferred 驱动,不经过 asyncio loop——即便 AsyncioSelectorReactor
            # 在跑,媒体路径里的 asyncio.sleep/asyncio.Semaphore 同样 RuntimeError/AttributeError。
            from twisted.internet import reactor
            await deferLater(reactor, delay)
            result, failure = await self._attempt_once(request, info, item, timeout)
            if failure is None:
                return result, None
        return None, failure

    async def _attempt_once(self, request, info, item, timeout):
        try:
            result = await super()._check_media_to_download(self._retimed(request, timeout), info, item)
        except Exception as exc:
            return None, exc
        if isinstance(result, Failure):
            return None, result.value
        return result, None

    @classmethod
    def _failure_chain(cls, failure):
        """取根因链:base media pipeline 把下载失败包成 FileException,原类型只在链上;
        Twisted 的 ResponseFailed 还把原因放在 .reasons 里(不在 __cause__/__context__ 上),一并展开。
        只遍历异常对象并防环:reasons 允许塞非异常值(如字符串),它们不携带根因类型,不参与判定。"""
        seen = set()
        stack = [getattr(failure, "value", failure)]
        while stack:
            exc = stack.pop()
            if not isinstance(exc, BaseException) or id(exc) in seen:
                continue
            seen.add(id(exc))
            yield exc
            reasons = getattr(exc, "reasons", None)
            if isinstance(reasons, (list, tuple)):
                stack.extend(getattr(reason, "value", reason) for reason in reversed(reasons))
            stack.append(exc.__cause__ or exc.__context__)

    @classmethod
    def _is_transient(cls, failure):
        """超时家族一律换节点,连接类按根因链判定,不看外层包装名。"""
        names = [type(exc).__name__ for exc in cls._failure_chain(failure)]
        if any(name.endswith("TimeoutError") for name in names):
            return False
        return any(name in cls._TRANSIENT_ERROR_NAMES for name in names)

    @classmethod
    def _root_cause_name(cls, failure):
        names = [type(exc).__name__ for exc in cls._failure_chain(failure)]
        return names[-1] if names else "-"

    def _transient_backoff(self, index):
        delay = self.eh_transient_backoff_base * (2 ** (index - 1))
        return min(delay, self.eh_transient_backoff_max)

    @staticmethod
    def _retimed(request, timeout):
        new_meta = dict(request.meta)
        new_meta["download_timeout"] = timeout
        new_meta["max_retry_times"] = 0
        return request.replace(meta=new_meta)

    async def _reload_view_page(self, view_page_url, nl_token, spider):
        url = f"{view_page_url}?nl={nl_token}" if nl_token else view_page_url
        view_request = Request(
            url, callback=NO_CALLBACK,
            headers=dict(getattr(spider, "ua", {}) or {}),
            meta={"download_timeout": self.eh_view_page_timeout, "handle_httpstatus_all": True},
        )
        response = await self.crawler.engine.download_async(view_request)
        image_url = response.xpath('//img[@id="img"]/@src').get()
        if not image_url or image_url.endswith("509.gif"):
            raise ImageException(
                f"view page returned no usable image | status={response.status} | url={url}"
            )
        match = re.search(r"return nl\('([^']*)'\)", response.text)
        return image_url, (match.group(1) if match else None)


class CurlComicPipeline(ComicPipeline):
    """Download uncached images with curl_cffi while retaining ImagesPipeline storage.

    curl_cffi.Session is not safe for concurrent use across deferToThread workers.
    Scrapy CONCURRENT_REQUESTS fans out many media_to_download calls; a shared
    session serializes/corrupts completions so ProgressCard jumps in batches.
    Use one Session per worker thread.
    """

    curl_image_impersonate = "chrome146"
    curl_image_impersonate_fallbacks = ("chrome", "chrome131")
    curl_image_timeout = 20
    curl_image_proxy_policy = "follow_conf"
    curl_image_retries = 4
    curl_image_retry_base_delay = 1.0
    curl_image_retry_max_delay = 8.0
    curl_image_retryable_status_codes = frozenset({403, 408, 429, 500, 502, 503, 504})
    _RATE_LIMIT_CODES = frozenset({429, 503})

    @classmethod
    def from_crawler(cls, crawler):
        pipe = super().from_crawler(crawler)
        pipe._curl_thread_local = threading.local()
        pipe._curl_sessions_lock = threading.Lock()
        pipe._curl_all_sessions: list = []
        pipe._curl_session_identity = None
        crawler.signals.connect(pipe._close_curl_sessions, signal=signals.spider_closed)
        return pipe

    def get_media_requests(self, item, info):
        urls = ItemAdapter(item).get(self.images_urls_field, [])
        return [Request(url, callback=NO_CALLBACK) for url in urls]

    @staticmethod
    def _progress_card_tasks_snapshot(tasks_obj: TasksObj) -> TasksObj:
        """Metadata-only TasksObj for is_new ProgressCard mount.

        Emitting the live spider.tasks entry shares its downloaded list with the
        GUI; concurrent curl completions then look like an N-page jump. Snapshot
        keeps identity/path/cover fields and an empty downloaded list.
        """
        snapshot = TasksObj(
            tasks_obj.taskid,
            tasks_obj.title,
            tasks_obj.tasks_count,
            title_url=getattr(tasks_obj, "title_url", None),
            episode_name=getattr(tasks_obj, "episode_name", None),
            cover_url=getattr(tasks_obj, "cover_url", None),
            meta_info=getattr(tasks_obj, "meta_info", None),
            source=getattr(tasks_obj, "source", None),
        )
        snapshot.local_path = getattr(tasks_obj, "local_path", None)
        snapshot.cover_bytes = getattr(tasks_obj, "cover_bytes", None)
        page_name_count = getattr(tasks_obj, "page_name_count", None)
        if page_name_count is not None:
            snapshot.page_name_count = page_name_count
        download_pages = getattr(tasks_obj, "download_pages", None)
        if download_pages is not None:
            snapshot.download_pages = download_pages
        return snapshot

    def _emit_task(self, spider, tasks_obj):
        spider.emit(TasksObjEvent(
            job_id=getattr(spider, '_job_id', None),
            task_obj=self._progress_card_tasks_snapshot(tasks_obj),
            is_new=True,
        ))

    def _close_curl_sessions(self, spider=None, reason=None):
        with self._curl_sessions_lock:
            sessions = list(self._curl_all_sessions)
            self._curl_all_sessions.clear()
            self._curl_session_identity = None
        for session in sessions:
            try:
                session.close()
            except Exception:
                pass
        local = getattr(self, "_curl_thread_local", None)
        if local is not None:
            local.session = None
            local.identity = None

    def _resolve_impersonate_candidates(self, spider):
        preferred = getattr(spider, "image_impersonate", None) or self.curl_image_impersonate
        candidates = [preferred]
        for fallback_profile in self.curl_image_impersonate_fallbacks:
            if fallback_profile not in candidates:
                candidates.append(fallback_profile)
        return candidates

    def _resolve_curl_proxy_url(self, spider):
        proxy_policy = getattr(spider, "curl_image_proxy_policy", self.curl_image_proxy_policy)
        if proxy_policy == "direct":
            return None
        if proxy_policy == "proxy":
            if not conf.proxies:
                raise RuntimeError(f"{type(self).__name__} requires conf.proxies when proxy mode is enabled")
            first_proxy = str(conf.proxies[0]).strip()
            return first_proxy if "://" in first_proxy else f"http://{first_proxy}"
        if proxy_policy == "follow_conf":
            if conf.proxies:
                first_proxy = str(conf.proxies[0]).strip()
                return first_proxy if "://" in first_proxy else f"http://{first_proxy}"
            return None
        raise ValueError(
            f"{type(self).__name__} unsupported curl_image_proxy_policy={proxy_policy!r}; "
            f"expected 'follow_conf', 'proxy', or 'direct'"
        )

    def _build_session_identity(self, spider):
        timeout = getattr(spider, "image_download_timeout", self.curl_image_timeout)
        proxy_url = self._resolve_curl_proxy_url(spider)
        return {
            "impersonate_candidates": tuple(self._resolve_impersonate_candidates(spider)),
            "timeout": timeout,
            "proxy": proxy_url,
        }

    def _open_curl_session(self, spider, session_identity):
        last_error = None
        for impersonate_profile in session_identity["impersonate_candidates"]:
            session_kwargs = {"impersonate": impersonate_profile, "timeout": session_identity["timeout"]}
            if session_identity["proxy"]:
                session_kwargs["proxy"] = session_identity["proxy"]
            try:
                session = curl_requests.Session(**session_kwargs)
                if impersonate_profile != session_identity["impersonate_candidates"][0]:
                    spider.logger.warning(
                        "%s image curl impersonate fallback | preferred=%s | active=%s",
                        self._curl_image_label,
                        session_identity["impersonate_candidates"][0],
                        impersonate_profile,
                    )
                return session
            except Exception as session_error:
                last_error = session_error
                spider.logger.warning(
                    "%s image curl session init failed | impersonate=%s | error=%s: %s",
                    self._curl_image_label,
                    impersonate_profile,
                    type(session_error).__name__,
                    session_error,
                )
        raise RuntimeError(
            f"{type(self).__name__} could not create curl session with candidates "
            f"{session_identity['impersonate_candidates']}: {last_error}"
        )

    def _get_curl_session(self, spider):
        """Per-worker-thread Session; never share across concurrent curl gets."""
        session_identity = self._build_session_identity(spider)
        local = self._curl_thread_local
        if getattr(local, "session", None) is not None and getattr(local, "identity", None) == session_identity:
            return local.session

        old_session = getattr(local, "session", None)
        if old_session is not None:
            with self._curl_sessions_lock:
                if old_session in self._curl_all_sessions:
                    self._curl_all_sessions.remove(old_session)
            try:
                old_session.close()
            except Exception:
                pass

        session = self._open_curl_session(spider, session_identity)
        local.session = session
        local.identity = session_identity
        with self._curl_sessions_lock:
            self._curl_session_identity = session_identity
            self._curl_all_sessions.append(session)
        return session

    @property
    def _curl_image_label(self):
        return type(self).__name__.removesuffix("ComicPipeline")

    @staticmethod
    def _curl_request_referer(request, spider):
        # Only pass Referer into curl; leave UA/Client-Hints to impersonate defaults.
        headers = request.headers.to_unicode_dict()
        referer = headers.get("Referer") or headers.get("referer")
        if not referer:
            referer = request.meta.get("referer")
        if not referer:
            referer_resolver = getattr(spider, "request_referer", None)
            if callable(referer_resolver):
                referer = referer_resolver()
        return referer

    def _retry_delay_seconds(self, spider, attempt):
        base_delay = float(getattr(spider, "curl_image_retry_base_delay", self.curl_image_retry_base_delay))
        max_delay = float(getattr(spider, "curl_image_retry_max_delay", self.curl_image_retry_max_delay))
        delay = base_delay * (2 ** max(0, attempt - 1))
        return min(delay, max_delay)

    @staticmethod
    def _extract_http_status(exc):
        response = getattr(exc, "response", None)
        status_code = getattr(response, "status_code", None)
        if status_code is not None:
            return int(status_code)
        status_code = getattr(exc, "status_code", None)
        if status_code is not None:
            try:
                return int(status_code)
            except (TypeError, ValueError):
                return None
        return None

    def _is_retryable_curl_error(self, spider, exc):
        status_code = self._extract_http_status(exc)
        if status_code is not None:
            retryable_codes = getattr(spider, "curl_image_retryable_status_codes", self.curl_image_retryable_status_codes)
            return int(status_code) in retryable_codes
        # Transport / timeout / connection failures have no HTTP status.
        return True

    def _media_downloaded_deferred(self, response, request, info, *, item=None):
        """Scrapy 2.15 media_downloaded is async; schedule via deferred_from_coro."""
        result = self.media_downloaded(response, request, info, item=item)
        if inspect.isawaitable(result):
            return deferred_from_coro(result)
        return maybeDeferred(lambda: result)

    def media_to_download(self, request: Request, info, *, item=None):
        # super(): local uptodate only (None => need bytes). Never rewrite request.url.
        dfd = maybeDeferred(super().media_to_download, request, info, item=item)
        spider = info.spider
        attempts = max(1, int(getattr(spider, "curl_image_retries", self.curl_image_retries)))
        referer = self._curl_request_referer(request, spider)
        image_url = str(request.url)

        def _fetch_uncached(file_info):
            if file_info is not None:
                return file_info

            def _download_via_curl():
                session = self._get_curl_session(spider)
                last_backoff_reason = None
                task_id = item.get("uuid_md5") if item is not None else request.meta.get("uuid_md5")
                for attempt in range(1, attempts + 1):
                    try:
                        response = session.get(image_url, referer=referer)
                        response.raise_for_status()
                        if last_backoff_reason is not None:
                            spider.emit(BackoffEvent(
                                job_id=getattr(spider, "_job_id", None),
                                task_id=task_id,
                                wait_sec=0.0,
                                attempt=attempt,
                                max_attempts=attempts,
                                reason=last_backoff_reason,
                                phase="end",
                            ))
                        return response.status_code, response.content
                    except Exception as exc:
                        retryable = self._is_retryable_curl_error(spider, exc)
                        if (not retryable) or attempt >= attempts:
                            status_code = self._extract_http_status(exc)
                            end_reason = str(status_code) if status_code in self._RATE_LIMIT_CODES else last_backoff_reason
                            if end_reason is not None:
                                spider.emit(BackoffEvent(
                                    job_id=getattr(spider, "_job_id", None),
                                    task_id=task_id,
                                    wait_sec=0.0,
                                    attempt=attempt,
                                    max_attempts=attempts,
                                    reason=end_reason,
                                    phase="end",
                                ))
                            error_msg = (
                                f"{self._curl_image_label} image curl failed | url={image_url} | "
                                f"status={status_code if status_code is not None else '-'} | "
                                f"proxy_policy={getattr(spider, 'curl_image_proxy_policy', self.curl_image_proxy_policy)} | "
                                f"error={type(exc).__name__}: {exc}"
                            )
                            spider.logger.warning(error_msg)
                            raise FileException(error_msg) from exc
                        next_delay = self._retry_delay_seconds(spider, attempt)
                        status_code = self._extract_http_status(exc)
                        if status_code in self._RATE_LIMIT_CODES:
                            last_backoff_reason = str(status_code)
                            spider.emit(BackoffEvent(
                                job_id=getattr(spider, "_job_id", None),
                                task_id=task_id,
                                wait_sec=next_delay,
                                attempt=attempt,
                                max_attempts=attempts,
                                reason=last_backoff_reason,
                                phase="start",
                            ))
                        spider.logger.warning(
                            "%s image curl retry %s/%s | status=%s | delay=%.1fs | url=%s | referer=%s | error=%s: %s",
                            self._curl_image_label,
                            attempt,
                            attempts,
                            status_code if status_code is not None else "-",
                            next_delay,
                            image_url,
                            referer or "-",
                            type(exc).__name__,
                            exc,
                        )
                        sleep(next_delay)

            def _handle_curl_result(result):
                status_code, content = result
                return self._media_downloaded_deferred(
                    Response(url=image_url, status=status_code, body=content, request=request),
                    request,
                    info,
                    item=item,
                )

            def _stash_file_exception(failure):
                failure.trap(FileException)
                if isinstance(info, self.SpiderInfo):
                    request.meta["_curl_file_failure"] = failure
                    return None
                return failure

            thread_dfd = deferToThread(_download_via_curl)
            thread_dfd.addCallback(_handle_curl_result)
            thread_dfd.addErrback(_stash_file_exception)
            return thread_dfd

        dfd.addCallback(_fetch_uncached)
        return dfd

    async def _check_media_to_download(self, request, info, item):
        failure = request.meta.pop("_curl_file_failure", None)
        if failure is not None:
            return failure
        return await super()._check_media_to_download(request, info, item)


class WnacgComicPipeline(CurlComicPipeline):
    """Use the gallery CDN URL and configured proxy for WNACG image downloads."""

    curl_image_proxy_policy = "follow_conf"


class Dm5ComicPipeline(CurlComicPipeline):
    """Use direct curl_cffi requests for DM5 reader images."""

    curl_image_proxy_policy = "direct"


class JmComicPipeline(ComicPipeline):
    def get_images(self, response, request, info, *, item=None):
        path = self.file_path(request, response=response, info=info, item=item)
        orig_image = JmUtils.JmImage.by_url(item['image_urls'][0]).convert_img(response.body)

        width, height = orig_image.size
        if width < self.min_width or height < self.min_height:
            raise ImageException("Image too small " f"({width}x{height} < {self.min_width}x{self.min_height})")

        image, buf = self.convert_image(orig_image, response_body=BytesIO(response.body))
        yield path, image, buf

        for thumb_id, size in self.thumbs.items():
            thumb_path = self.thumb_path(request, thumb_id, response=response, info=info, item=item)
            thumb_image, thumb_buf = self.convert_image(image, size, buf)
            yield thumb_path, thumb_image, thumb_buf


class MangabzComicPipeline(ComicPipeline):

    def get_media_requests(self, item, info):
        urls = ItemAdapter(item).get(self.images_urls_field, [])
        return [Request(u, callback=NO_CALLBACK, headers=MangabzUtils.image_ua) for u in urls]
