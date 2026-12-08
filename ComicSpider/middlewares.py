# -*- coding: utf-8 -*-
import re
import random
import traceback
from urllib.parse import urlparse, urlsplit, urlunsplit
# Define here the models for your spider middleware
#
# See documentation in:
# https://docs.scrapy.org/en/latest/topics/spider-middleware.html

from curl_cffi import requests as curl_requests
from scrapy import signals
from scrapy.downloadermiddlewares.httpproxy import HttpProxyMiddleware
from scrapy.http import HtmlResponse
from utils import conf
from utils.config.qc import cgs_cfg
from utils.network.extra import ensure_doh_connect_proxy_started
from utils.protocol import BackoffEvent


class ComicspiderDownloaderMiddleware(object):
    def __init__(self, USER_AGENTS, PROXIES):
        self.USER_AGENTS = USER_AGENTS
        self.PROXIES = PROXIES

    @classmethod
    def from_crawler(cls, crawler):
        USER_AGENTS, PROXIES = crawler.settings.get('UA'), conf.proxies
        s = cls(USER_AGENTS, PROXIES)
        crawler.signals.connect(s.spider_opened, signal=signals.spider_opened)
        return s

    def process_request(self, request, spider):
        return None

    def process_response(self, request, response, spider):
        return response

    def process_exception(self, request, exception, spider):
        if exception:
            spider.crawler.stats.inc_value('process_exception/count')
            spider.crawler.stats.set_value('process_exception/last_exception', 
                f"[{type(exception).__name__}]{str(exception).replace('<', '')}")
        return None

    def spider_opened(self, spider):
        spider.logger.info(f'Spider opened: 【{spider.name}】')


class GlobalErrorHandlerMiddleware:
    """全局错误处理中间件 - 基于scrapy信号机制"""

    @classmethod
    def from_crawler(cls, crawler):
        s = cls()
        # 连接spider_error信号
        crawler.signals.connect(s.spider_error, signal=signals.spider_error)
        return s

    def spider_error(self, failure, response, spider):
        error_msg = str(failure.value)
        spider.logger.error(f"Traceback: {failure.getTraceback()}")
        spider.crawler.engine.close_spider(spider, reason=f"[error]{error_msg}")

    def process_spider_exception(self, response, exception, spider):
        """处理spider回调函数中的异常"""
        error_msg = str(exception)
        spider.logger.error(f"Traceback: {traceback.format_exc()}")
        network_exceptions = ('ConnectionError', 'TimeoutError', 'ImageException')
        if any(ex_type in type(exception).__name__ for ex_type in network_exceptions):
            spider.crawler.stats.inc_value('process_exception/count')
            spider.crawler.stats.set_value('process_exception/last_exception', 
                f"[{type(exception).__name__}]{str(exception).replace('<', '')}")
            return []
        spider.crawler.engine.close_spider(spider, reason=f"[error]{error_msg}")
        return []


class UAMiddleware(ComicspiderDownloaderMiddleware):
    def process_request(self, request, spider):
        request.headers.update(getattr(spider, 'ua', {}))
        return None


class UAKaobeiMiddleware(ComicspiderDownloaderMiddleware):
    def process_request(self, request, spider):
        if request.url.find(spider.pc_domain) != -1:
            if request.url.endswith('/chapters'):
                headers = {**getattr(spider, 'ua', {})}
                headers['Referer'] = f'https://{spider.pc_domain}/comic/{request.url.split("/")[-2]}'
            else:
                headers = {**getattr(spider, 'page_headers', getattr(spider, 'headers', getattr(spider, 'ua', {})))}
                request.headers.clear()
            request.headers.update(headers)
        else:
            request.headers.update(getattr(spider, 'ua_mapi', {}))
        return None


class MangabzUAMiddleware(UAMiddleware):
    def process_request(self, request, spider):
        if request.method == "POST":
            request.headers.update({
                "User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 14_6 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/14.0.3 Mobile/15E148 Safari/604.1",
                "Accept": "application/json, text/javascript, */*; q=0.01",
                "Accept-Language": "zh-CN,zh;q=0.8,zh-TW;q=0.7,zh-HK;q=0.5,en-US;q=0.3,en;q=0.2",
                "Accept-Encoding": "gzip, deflate, br",
                "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
                "X-Requested-With": "XMLHttpRequest",
                "Origin": "https://www.mangabz.com",
                "Connection": "keep-alive",
                "Sec-Fetch-Dest": "empty",
                "Sec-Fetch-Mode": "cors",
                "Sec-Fetch-Site": "same-origin",
                "Pragma": "no-cache",
                "Cache-Control": "no-cache",
                "TE": "trailers"
            })
        else:
            request.headers.update(getattr(spider, 'ua', {}))
        return None


class ComicDlAllProxyMiddleware(ComicspiderDownloaderMiddleware):
    def process_request(self, request, spider):
        if self.PROXIES:
            proxy = random.choice(self.PROXIES)
            request.meta['proxy'] = f"http://{proxy}"


class ComicDlProxyMiddleware(ComicspiderDownloaderMiddleware):
    """使用情况是"通常页需要over wall访问"，"图源cn就能访问"... 因此domain的都使用代理
    Spider 可定义 proxy_domains 列表指定需要代理的域名，未定义则回退到 domain
    """
    def process_request(self, request, spider):
        domains = [d for d in (getattr(spider, 'proxy_domains', None) or [getattr(spider, 'domain', '')]) if d]
        if domains and bool(re.compile('|'.join(re.escape(d) for d in domains)).search(request.url)) and self.PROXIES:
            proxy = random.choice(self.PROXIES)
            request.meta['proxy'] = f"http://{proxy}"


class DisableSystemProxyMiddleware(HttpProxyMiddleware):
    def _get_proxy(self, scheme, *args, **kwargs):
        return None, None


class ScrapyDoHProxyMiddleware:
    def __init__(self, doh_url: str):
        self._doh_url = doh_url
        self._proxy_endpoint = ""

    @classmethod
    def from_crawler(cls, crawler):
        middleware = cls(cgs_cfg.doh.get_url())
        crawler.signals.connect(middleware.spider_opened, signal=signals.spider_opened)
        return middleware

    def _ensure_proxy_endpoint(self, spider):
        if not self._proxy_endpoint:
            self._proxy_endpoint = ensure_doh_connect_proxy_started(self._doh_url)
            spider.logger.info(f"Scrapy DoH proxy enabled | doh={self._doh_url} | proxy={self._proxy_endpoint}")
        return self._proxy_endpoint

    def spider_opened(self, spider):
        if not self._doh_url:
            return
        self._ensure_proxy_endpoint(spider)

    def process_request(self, request, spider):
        if not self._doh_url or request.meta.get('proxy'):
            return None
        parsed = urlparse(request.url)
        if parsed.scheme != "https" or parsed.hostname == "fakefakefa.com":
            return None
        request.meta['proxy'] = f"http://{self._ensure_proxy_endpoint(spider)}"
        return None


class RefererMiddleware(ComicspiderDownloaderMiddleware):
    def process_request(self, request, spider):
        if request.headers.get('Referer'):
            return None
        if referer := request.meta.get('referer'):
            request.headers['Referer'] = referer
            return None
        referer_resolver = getattr(spider, 'request_referer', None)
        if callable(referer_resolver):
            request.headers['Referer'] = referer_resolver()
        else:
            domain = getattr(spider, 'domain', '')
            request.headers['Referer'] = domain if str(domain).startswith('http') else f"https://{domain}"
        return None


class FakeMiddleware:
    def process_request(self, request, spider):
        if request.url.startswith('https://fakefakefa.com'):
            fake_resp = HtmlResponse(url=request.url, request=request, body=b'fake')
            return fake_resp
        return None


class WnacgCurlCffiHtmlMiddleware:
    """Fetch wnacg book gallery HTML via curl_cffi (CF TLS), not Twisted bare TLS.

    Image CDN hosts stay on WnacgComicPipeline. photos-index has no imglist; rewrite to gallery.
    """

    default_impersonate = "chrome146"
    default_download_timeout = 20
    image_host_tokens = ("wnimg.", "qy0.ru", "/data/")
    image_suffix_tokens = (".jpg", ".jpeg", ".png", ".webp", ".avif", ".gif")

    def process_request(self, request, spider):
        def _is_image_cdn_request(url: str) -> bool:
            lower_url = str(url or "").casefold()
            if "photos-" in lower_url:
                return False
            if any(token in lower_url for token in self.image_host_tokens):
                return True
            return any(token in lower_url for token in self.image_suffix_tokens)

        def _normalize_wnacg_request_url(url: str) -> str:
            parts = urlsplit(str(url))
            host = (parts.hostname or "").casefold()
            if host != "wnacg.com":
                return str(url)
            netloc = parts.netloc.replace("wnacg.com", "www.wnacg.com", 1)
            return urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))

        def _resolve_proxy_url() -> str | None:
            meta_proxy = request.meta.get("proxy")
            if meta_proxy:
                return str(meta_proxy)
            proxies = list(conf.proxies or [])
            if not proxies:
                return None
            return f"http://{proxies[0]}"

        if getattr(spider, "name", None) != "wnacg":
            return None
        raw_url = str(request.url or "")
        if _is_image_cdn_request(raw_url):
            return None
        request_url = raw_url
        if "photos-index-aid-" in raw_url.casefold():
            request_url = re.sub(r"photos-index-aid-", "photos-gallery-aid-", raw_url, count=1, flags=re.I)
        fetch_url = _normalize_wnacg_request_url(request_url)
        impersonate = getattr(spider, "html_impersonate", None) or getattr(spider, "image_impersonate", None) or self.default_impersonate
        proxy_url = _resolve_proxy_url()
        timeout = float(request.meta.get("download_timeout") or self.default_download_timeout)
        request_kw = {"timeout": timeout, "allow_redirects": True, "impersonate": impersonate, "verify": False}
        if proxy_url:
            request_kw["proxy"] = proxy_url
        method = str(request.method or "GET").upper()
        if method == "GET":
            raw_resp = curl_requests.get(fetch_url, **request_kw)
        else:
            raw_resp = curl_requests.request(method, fetch_url, data=request.body, **request_kw)
        status_code = int(raw_resp.status_code)
        final_url = str(getattr(raw_resp, "url", None) or fetch_url)
        content = raw_resp.content or b""
        spider.logger.debug(
            "wnacg curl_cffi html | status=%s | orig=%s | fetch=%s | final=%s | body_len=%s | proxy=%s",
            status_code,
            raw_url,
            fetch_url,
            final_url,
            len(content),
            proxy_url,
        )
        return HtmlResponse(url=final_url, status=status_code, body=content, encoding="utf-8", request=request)


class RateLimitObserveMiddleware(object):
    """429/503 限流退避中间件：计算指数退避等待、投射 BackoffEvent，并在运行期调度延迟。"""

    _OBSERVED_CODES = frozenset({429, 503})
    _DEFAULT_BACKOFF_BASE = 0.0
    _DEFAULT_BACKOFF_MAX = 30.0

    @staticmethod
    def _setting_float(settings, key: str, default: float) -> float:
        getfloat = getattr(settings, "getfloat", None)
        if callable(getfloat):
            val = getfloat(key, default)
            return float(default if val is None else val)
        getter = getattr(settings, "get", None)
        raw = getter(key) if callable(getter) else None
        if raw is None:
            return default
        try:
            return float(raw)
        except (TypeError, ValueError):
            return default

    @staticmethod
    def _extract_retry_after(response) -> float | None:
        headers = getattr(response, "headers", None)
        if headers is None:
            return None
        getter = getattr(headers, "get", None)
        if not callable(getter):
            return None
        raw = getter("Retry-After")
        if raw is None:
            raw = getter(b"Retry-After") or getter("retry-after")
        if raw is None:
            return None
        if isinstance(raw, (bytes, bytearray)):
            raw = raw.decode("latin-1", errors="ignore")
        text = str(raw).strip()
        if not text:
            return None
        try:
            value = float(text)
        except ValueError:
            return None
        return value if value >= 0.0 else None

    @classmethod
    def compute_backoff_seconds(cls, request, response, spider) -> float:
        settings = getattr(spider, "settings", None)
        max_wait = max(0.0, cls._setting_float(settings, "RETRY_BACKOFF_MAX", cls._DEFAULT_BACKOFF_MAX))
        retry_after = cls._extract_retry_after(response)
        if retry_after is not None:
            return min(max_wait, retry_after) if max_wait > 0.0 else 0.0
        base = cls._setting_float(settings, "RETRY_BACKOFF_BASE", cls._DEFAULT_BACKOFF_BASE)
        if base <= 0.0 or max_wait <= 0.0:
            return 0.0
        retry_times = int(request.meta.get("retry_times", 0) or 0)
        return min(max_wait, float(base ** max(retry_times + 1, 1)))

    @staticmethod
    def _schedule_wait(wait_sec: float, response, spider):
        if wait_sec <= 0.0:
            return response
        settings = getattr(spider, "settings", None)
        getter = getattr(settings, "get", None)
        if callable(getter) and getter("RETRY_SYNC_SLEEP"):
            import time

            time.sleep(wait_sec)
            return response
        from twisted.internet import reactor
        from twisted.internet.task import deferLater

        if getattr(reactor, "running", False):
            return deferLater(reactor, wait_sec, lambda: response)
        return response

    @staticmethod
    def _resolve_max_attempts(request, spider) -> int:
        settings = getattr(spider, "settings", None)
        getint = getattr(settings, "getint", None)
        global_max = int(getint("RETRY_TIMES")) if callable(getint) else 0
        raw_max = request.meta.get("max_retry_times")
        if raw_max is None:
            return max(0, global_max)
        try:
            return max(0, int(raw_max))
        except (TypeError, ValueError):
            return max(0, global_max)

    def process_response(self, request, response, spider):
        status = response.status
        job_id = getattr(spider, "_job_id", None)
        max_attempts = self._resolve_max_attempts(request, spider)
        retry_times = int(request.meta.get("retry_times", 0) or 0)
        if status not in self._OBSERVED_CODES:
            tagged_reason = request.meta.pop("_cgs_rate_limited", None)
            if tagged_reason:
                spider.emit(BackoffEvent(
                    job_id=job_id,
                    task_id=request.meta.get("uuid_md5"),
                    wait_sec=0.0,
                    attempt=retry_times,
                    max_attempts=max_attempts,
                    reason=str(tagged_reason),
                    phase="end",
                ))
            return response

        will_not_retry = bool(request.meta.get("dont_retry", False)) or bool(
            request.meta.get("handle_httpstatus_all", False)
        )
        if will_not_retry:
            tagged_reason = request.meta.pop("_cgs_rate_limited", None)
            if tagged_reason:
                spider.emit(BackoffEvent(
                    job_id=job_id,
                    task_id=request.meta.get("uuid_md5"),
                    wait_sec=0.0,
                    attempt=retry_times + 1,
                    max_attempts=max_attempts,
                    reason=str(tagged_reason),
                    phase="end",
                ))
            return response

        if retry_times >= max_attempts:
            request.meta.pop("_cgs_rate_limited", None)
            phase = "end"
            wait_sec = 0.0
        else:
            request.meta["_cgs_rate_limited"] = str(status)
            phase = "start"
            wait_sec = self.compute_backoff_seconds(request, response, spider)
        spider.emit(BackoffEvent(
            job_id=job_id,
            task_id=request.meta.get("uuid_md5"),
            wait_sec=wait_sec,
            attempt=retry_times + 1,
            max_attempts=max_attempts,
            reason=str(status),
            phase=phase,
        ))
        return self._schedule_wait(wait_sec, response, spider)
