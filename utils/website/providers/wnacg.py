import re
import asyncio
import httpx
from dataclasses import dataclass
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlparse, urlsplit, urlunsplit

from lxml import etree
from scrapy import Selector

from utils.i18n import t
from utils import conf, ori_path
from utils.website.core import DomainUtils, EroUtils, Previewer, Req, build_proxy_transport
from utils.website.info import WnacgBookInfo


_HTTP_URL_RE = re.compile(r'''https?://[^\s\"'<>]+''', re.IGNORECASE)
_PARKLOGIC_HOST = "router.parklogic.com"


class _WnacgContract:
    name = "wnacg"
    domain = "wnacg.com"  # REMARK(CGS001): GUI runtime needs this static fallback when wnacg_domain.txt is absent; do not delete.
    publish_domain = "wnacg01.link"
    publish_domain_old = ["wnacg.date", "wn01.link"]
    publish_urls = (f"https://{publish_domain}", *(f"https://{d}" for d in publish_domain_old))
    status_publish = True
    publish_headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:147.0) Gecko/20100101 Firefox/147.0",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "zh-CN,zh;q=0.9,zh-TW;q=0.8,zh-HK;q=0.7,en-US;q=0.6,en;q=0.5",
    }
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:148.0) Gecko/20100101 Firefox/148.0",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "zh-CN,zh;q=0.9,zh-TW;q=0.8,zh-HK;q=0.7,en-US;q=0.6,en;q=0.5",
    }
    book_hea = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:148.0) Gecko/20100101 Firefox/148.0",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "zh-CN,zh;q=0.8,zh-TW;q=0.7,zh-HK;q=0.5,en-US;q=0.3,en;q=0.2",
        "Upgrade-Insecure-Requests": "1",
        "Cache-Control": "no-cache",
    }
    uuid_regex = re.compile(r"-(\d+)\.html$")
    cate_mappings = {
        "cate-5": "同人誌",
        "cate-1": "同人誌 / 漢化",
        "cate-12": "同人誌 / 日語",
        "cate-16": "同人誌 / English",
        "cate-2": "同人誌 / CG畫集",
        "cate-37": "同人誌 / AI圖集",
        "cate-22": "同人誌 / 3D漫畫",
        "cate-3": "同人誌 / Cosplay",
        "cate-6": "單行本",
        "cate-9": "單行本 / 漢化",
        "cate-13": "單行本 / 日語",
        "cate-17": "單行本 / English",
        "cate-7": "雜誌&短篇",
        "cate-10": "雜誌&短篇 / 漢化",
        "cate-14": "雜誌&短篇 / 日語",
        "cate-18": "雜誌&短篇 / English",
        "cate-19": "韓漫",
        "cate-20": "韓漫 / 漢化",
        "cate-21": "韓漫 / 其他",
    }
    search_url_head = "https://wnacg.com/search/?f=_all&s=create_time_DESC&syn=yes&q="
    mappings = {
        "更新": "https://wnacg.com/albums-index.html",
        "汉化": "https://wnacg.com/albums-index-cate-1.html",
    }
    turn_page_search = r"p=\d+"
    turn_page_info = (r"-page-\d+", "albums-index%s")
    book_id_url = "https://www.wnacg02.cc/photos-index-aid-%s.html"
    book_url_regex = r"^https://(www\.)?wn.*?/photos-index-aid-\d+\.html$"

    # cover_preload_via_http = False
    browser_referer_mode = "domain_origin"
    cover_preload_transport = "curl_cffi"
    cover_preload_proxy_policy = "follow_conf"
    cover_preload_impersonate = "chrome146"
    # CF challenges bare httpx/Twisted TLS on www.wnacg.com under proxy; align cover + search HTML.
    preview_html_transport = "curl_cffi"
    preview_html_impersonate = "chrome146"
    preview_html_proxy_policy = "follow_conf"
    preview_html_verify = False

    @dataclass
    class Policy:
        browser_referer_mode = "domain_origin"
        cover_preload_transport = "curl_cffi"
        cover_preload_proxy_policy = "follow_conf"
        cover_preload_impersonate = "chrome146"
        preview_html_transport = "curl_cffi"
        preview_html_impersonate = "chrome146"
        preview_html_proxy_policy = "follow_conf"
        preview_html_verify = False


class WnacgGallerySource:
    """A wnacg gallery page decoded out of its `document.writeln(...)` envelope.

    The gallery ships as `document.writeln("<js source>")` — JS source escaped inside
    another JS string, so url literal boundaries are only unambiguous once the envelope
    is decoded. Reads here are literal-level (string literals + bracket pairing) over
    that decoded source, never character-class guesses over the raw wire text.

    The signed `?verify=<expires>-<signature>` query is part of the url literal, so it
    survives by construction. `/themes/...` entries are site chrome, not gallery art.
    """

    _WRITELN_PAYLOAD_RE = re.compile(r'document\.writeln\(\s*"((?:\\.|[^"\\])*)"\s*\)')
    _IMGLIST_ARRAY_RE = re.compile(r"\bvar\s+imglist\s*=\s*\[")
    _VAR_STRING_RE = re.compile(r"""\bvar\s+(\w+)\s*=\s*(["'])((?:\\.|(?!\2)[^\\\n])*)\2""")
    _URL_FIELD_RE = re.compile(r"""\burl\s*:\s*((?:\w+\s*\+\s*)?(["'])(?:\\.|(?!\2)[^\\\n])*\2)""")
    _SITE_ASSET_MARKER = "/themes/"
    _IMAGE_SUFFIXES = (".jpg", ".jpeg", ".png", ".webp", ".avif", ".gif")
    _CHAR_ESCAPES = {"n": "\n", "t": "\t", "r": "\r"}

    def __init__(self, html_text: str):
        self.html_text = html_text or ""
        if "var imglist" not in self.html_text:
            raise ValueError(
                "wnacg gallery HTML missing var imglist "
                f"| body_len={len(self.html_text)}"
            )
        self.js_source = self.decode_writeln_payload(self.html_text)
        self.host_variables = {
            name: self._unescape(body) for name, _quote, body in self._VAR_STRING_RE.findall(self.js_source)
        }

    @classmethod
    def decode_writeln_payload(cls, html_text: str) -> str:
        """Rejoin every `document.writeln("...")` body into the JS source it emits."""
        bodies = cls._WRITELN_PAYLOAD_RE.findall(html_text or "")
        if not bodies:
            raise ValueError(
                "wnacg gallery HTML has var imglist but no document.writeln block "
                f"| body_len={len(html_text or '')}"
            )
        return "\n".join(cls._unescape(body) for body in bodies)

    def image_urls(self) -> list[str]:
        """Ordered gallery image urls, one per page."""
        urls: list[str] = []
        for expression, _quote in self._URL_FIELD_RE.findall(self._imglist_array_source()):
            resolved = self._resolve_expression(expression, self.host_variables)
            if not resolved:
                continue
            url = f"https:{resolved}" if resolved.startswith("//") else resolved
            if self._is_gallery_image(url):
                urls.append(url)
        if not urls:
            raise ValueError(
                "wnacg gallery imglist produced zero image urls "
                f"| body_len={len(self.html_text)}"
            )
        return list(dict.fromkeys(urls))

    def _imglist_array_source(self) -> str:
        """The `[...]` slice of the `var imglist = [...]` assignment, brackets paired."""
        array_match = self._IMGLIST_ARRAY_RE.search(self.js_source)
        if not array_match:
            raise ValueError(
                "wnacg gallery page has no `var imglist = [` assignment after decoding writeln payload "
                f"| body_len={len(self.html_text)}"
            )
        array_start = self.js_source.index("[", array_match.start())
        array_end = self._matching_bracket_end(self.js_source, array_start, "[", "]")
        return self.js_source[array_start:array_end + 1]

    @classmethod
    def _resolve_expression(cls, expression: str, host_variables: dict[str, str]) -> str | None:
        """Evaluate a static `host + "literal"` chain; None when any fragment is dynamic."""
        resolved, index = "", 0
        while index < len(expression):
            char = expression[index]
            if char in " \t\r\n+":
                index += 1
                continue
            if char in "\"'":
                end = cls._string_end(expression, index)
                resolved += cls._unescape(expression[index + 1:end - 1])
                index = end
                continue
            if char.isalpha() or char in "_$":
                end = index
                while end < len(expression) and (expression[end].isalnum() or expression[end] in "_$"):
                    end += 1
                name = expression[index:end]
                if name not in host_variables:
                    return None
                resolved += host_variables[name]
                index = end
                continue
            return None
        return resolved

    @classmethod
    def _matching_bracket_end(cls, source: str, start: int, open_char: str, close_char: str) -> int:
        """Index of the bracket closing the one at `start`, skipping string literals."""
        depth, index = 0, start
        while index < len(source):
            if source[index] in "\"'":
                index = cls._string_end(source, index)
                continue
            if source[index] == open_char:
                depth += 1
            elif source[index] == close_char:
                depth -= 1
                if depth == 0:
                    return index
            index += 1
        raise ValueError(f"unbalanced {open_char}{close_char} while locating the imglist array")

    @classmethod
    def _string_end(cls, source: str, start: int) -> int:
        """Index just past the string literal that opens at `start`."""
        quote, index = source[start], start + 1
        while index < len(source):
            if source[index] == "\\" and index + 1 < len(source):
                index += 2
                continue
            if source[index] == quote:
                return index + 1
            index += 1
        raise ValueError("unterminated string literal while locating the imglist array")

    @classmethod
    def _unescape(cls, raw: str) -> str:
        """Resolve JS string escapes (`\\/`, `\\"`, `\\n`, ...) inside a literal body."""
        out, index = [], 0
        while index < len(raw):
            char = raw[index]
            if char == "\\" and index + 1 < len(raw):
                out.append(cls._CHAR_ESCAPES.get(raw[index + 1], raw[index + 1]))
                index += 2
                continue
            out.append(char)
            index += 1
        return "".join(out)

    @classmethod
    def _is_gallery_image(cls, url: str) -> bool:
        path = url.split("?", 1)[0].casefold()
        return cls._SITE_ASSET_MARKER not in path and path.endswith(cls._IMAGE_SUFFIXES)


class WnacgParser(_WnacgContract, Previewer):
    _PAGES_RE = re.compile(r"(\d+)[張张]")

    @classmethod
    def parse_gallery_images(cls, html_text) -> list[str]:
        """Ordered gallery image urls for a wnacg book page."""
        return WnacgGallerySource(html_text).image_urls()

    @classmethod
    def extract_publish_domains(cls, html_text) -> list[str]:
        html_doc = etree.HTML(html_text)
        hrefs = html_doc.xpath('//div[@class="main"]//li[not(contains(.,"發佈頁") or contains(.,"发布页"))]/a/@href')
        publish_domain_old_str = "|".join(cls.publish_domain_old)
        match_regex = re.compile(f"google|{cls.publish_domain}|email|link|{publish_domain_old_str}")
        return list(map(lambda url: re.sub("https?://", "", url).strip("/"), filter(
            lambda href: not bool(match_regex.search(href)), hrefs
        )))

    @classmethod
    def normalize_preview_resource(cls, value: str | None, *, domain: str | None = None, default_scheme: str = "https") -> str | None:
        normalized = super().normalize_preview_resource(value, domain=domain, default_scheme=default_scheme)
        if not normalized:
            return normalized
        parsed = urlparse(normalized)
        if parsed.scheme == "http" and "wnimg" in parsed.netloc.lower():
            return normalized.replace("http://", "https://", 1)
        return normalized

    @classmethod
    def parse_search_item(cls, target) -> WnacgBookInfo | None:
        tar_xpath = './div[contains(@class, "pic")]'
        item_elem = target.xpath(f"{tar_xpath}/a")
        pre_url = item_elem.xpath("./@href").get()
        page_text = target.xpath('.//div[contains(@class, "info_col")]/text()').get()
        pages_match = cls._PAGES_RE.search(page_text) if page_text else None
        if pages_match is None:
            return None
        cate = (target.xpath(f"{tar_xpath}/@class").get() or "").split(" ")[-1]
        public_date = (
            re.search(r"\d{4}-\d{2}-\d{2}", page_text).group()
            if page_text and bool(re.search(r"\d{4}-\d{2}-\d{2}", page_text))
            else None
        )
        return WnacgBookInfo(
            name=item_elem.xpath("./@title").get(), preview_url=pre_url,
            url=pre_url.replace("index", "gallery"), pages=pages_match.group(1),
            btype=cls.cate_mappings.get(cate, ""), img_preview=cls.normalize_preview_resource(item_elem.xpath("./img/@src").get()),
            public_date=public_date,
        ).get_id(pre_url)

    @classmethod
    def parse_search(cls, resp_text, *, domain: str | None = None):
        if not domain:
            raise ValueError("domain is required for wnacg search parsing")
        html_doc = Selector(text=resp_text)
        targets = html_doc.xpath('//li[contains(@class, "gallary_item")]')
        with ThreadPoolExecutor() as executor:
            books = [book for book in executor.map(cls.parse_search_item, targets) if book is not None]
        for book in books:
            cls.normalize_preview_fields(book, domain=domain)
        return books

    @classmethod
    def parse_preview_books(cls, text, domain):
        html_doc = Selector(text=text)
        targets = html_doc.xpath('//li[contains(@class, "gallary_item")]')
        with ThreadPoolExecutor() as executor:
            books = [book for book in executor.map(cls.parse_search_item, targets) if book is not None]
        for idx, book in enumerate(books, start=1):
            book.idx = idx
            cls.normalize_preview_fields(book, domain=domain)
        return books

    @classmethod
    def parse_book(cls, resp_text, *, domain: str | None = None):
        html_doc = Selector(text=resp_text)
        thumb_el = html_doc.xpath('//div[contains(@class, "uwthumb")]')[0]
        url = thumb_el.xpath("./a/@href").get().replace("slide", "gallery")
        info_el = html_doc.xpath('//div[contains(@class, "uwconn")]')[0]
        label_texts = info_el.xpath("./label/text()").getall()
        cate_hrefs = html_doc.xpath('//div[contains(@class, "bread")]//a[contains(@href, "albums-index-cate-")]/@href').getall()
        btype = (
            cls.cate_mappings.get(f"cate-{match.group(1)}", "")
            if cate_hrefs and (match := re.search(r"cate-(\d+)", cate_hrefs[-1]))
            else None
        )
        date_text = html_doc.xpath('//div[@class="grid"]//li[1]//div[@class="info_col"]/text()').get()
        public_date = re.search(r"\d{4}-\d{2}-\d{2}", date_text).group() if date_text else None
        book = WnacgBookInfo(
            name=html_doc.xpath("//body/div/h2/text()").get(), url=url, preview_url=url.replace("gallery", "index"),
            tags=info_el.xpath('.//a[@class="tagshow"]/text()').getall(),
            img_preview=cls.normalize_preview_resource(thumb_el.xpath("./img/@src").get(), domain=domain),
            pages=re.search(r"\d+", next(filter(lambda text: "頁數" in text, label_texts))).group(0), btype=btype,
            public_date=public_date, episodes=[],
        ).get_id(url)
        if domain:
            cls.normalize_preview_fields(book, domain=domain)
        return book


class WnacgReqer(_WnacgContract, Req):
    def __init__(self, _conf):
        self.domain = None
        self.cli = self.get_cli(_conf)

    async def preview_search(self, keyword: str, *, page: int = 1):
        page = max(1, int(page or 1))
        site_kw = self.preview_site_kwargs()
        domain = site_kw.get("domain") or getattr(self, "domain", None)
        if not domain:
            raise ValueError("preview domain is required for wnacg")
        spec = WnacgUtils.build_basic_search_request(
            keyword,
            page=page, domain=domain, search_url_head=f"https://{domain}/search/?f=_all&s=create_time_DESC&syn=yes&q=",
            turn_page_info=self.turn_page_info, turn_page_search=self.turn_page_search, mappings=self.mappings,
            custom_map=site_kw.get("custom_map"),
            headers=WnacgUtils.build_site_headers(domain, self.headers, referer_url=WnacgUtils.preview_origin(domain)),
            state={"domain": domain},
        )
        resp = await WnacgUtils.perform_preview_request(self.ensure_preview_client(), spec)
        return await asyncio.to_thread(WnacgUtils.parser.parse_preview_books, resp.text, spec.state["domain"])

    async def preview_fetch_episodes(self, book):
        return [book]


class WnacgUtils(_WnacgContract, EroUtils, DomainUtils, Previewer):
    parser = WnacgParser
    reqer_cls = WnacgReqer

    def __init__(self, _conf):
        self.reqer = self.reqer_cls(_conf)
        self.parser = self.__class__.parser

    @classmethod
    def _proxy_uses_static_domain(cls) -> bool:
        return bool(getattr(conf, "proxies", None))

    @classmethod
    def peek_cached_domain(cls):
        if cls._proxy_uses_static_domain():
            return None
        return super().peek_cached_domain()

    @classmethod
    def get_domain(cls):
        if cls._proxy_uses_static_domain():
            return cls.domain
        return super().get_domain()

    @classmethod
    async def parse_publish_(cls, html_text):
        candidates = cls.parser.extract_publish_domains(html_text)
        hosts = await asyncio.gather(*[cls.test_aviable_domain(domain) for domain in candidates])
        for host in hosts:
            if host:
                return host
        cls.status_publish = False
        publish_candidates = cls.candidate_publish_urls()
        raise ConnectionError(
            t('<a href="%s">发布页</a>清洗出的域名%s访问失效，<br>参考<a href="https://cgs.101114105.xyz/faq/extra">📒域名相关</a>处理[%s]', publish_candidates[0] if publish_candidates else "", candidates, ori_path.joinpath(f"__temp/{cls.name}_domain.txt"))
        )

    @staticmethod
    def _is_redirect_challenge(html_text: str) -> bool:
        text = str(html_text or "")
        lowered = text.casefold()
        if "<title>redirecting...</title>" in lowered or "adblockingdetected" in lowered:
            return True
        for url in _HTTP_URL_RE.findall(text):
            try:
                host = urlsplit(url.replace("\\", "/")).hostname
            except ValueError:
                continue
            if host and host.casefold().rstrip(".") == _PARKLOGIC_HOST:
                return True
        return False

    @classmethod
    def _probe_search_url(cls, domain: str) -> str:
        return f"https://{domain}/search/?f=_all&s=create_time_DESC&syn=yes&q=%E3%83%86%E3%82%B9%E3%83%88"

    @classmethod
    async def test_aviable_domain(cls, domain):
        url = cls._probe_search_url(domain)
        try:
            transport, trust_env = build_proxy_transport(cls.proxy_policy, conf.proxies, retries=1, verify=False)
            async with httpx.AsyncClient(
                headers=cls.build_site_headers(domain, cls.headers, referer_url=cls.preview_origin(domain)), transport=transport,
                trust_env=trust_env, follow_redirects=True,
            ) as cli:
                resp = await cli.get(url, timeout=6)
                resp.raise_for_status()
                title = re.search(r"<title>(.*?)</title>", resp.text, re.I | re.S)
                if cls._is_redirect_challenge(resp.text):
                    return None
                if title and "紳士漫畫" in title.group(1):
                    return resp.url.host
        except Exception:
            return None
        return None

    @classmethod
    def normalize_preview_resource(cls, value: str | None, *, domain: str | None = None, default_scheme: str = "https") -> str | None:
        return cls.parser.normalize_preview_resource(value, domain=domain, default_scheme=default_scheme)

    @classmethod
    def preview_client_config(cls, **context):
        domain = context.get("domain")
        if not domain:
            raise ValueError("preview domain is required for wnacg")
        return {
            "headers": cls.build_site_headers(domain, cls.headers, referer_url=cls.preview_origin(domain)),
        }

    @classmethod
    def preview_transport_config(cls) -> dict:
        return {"verify": False, "retries": 2}

    @classmethod
    def normalize_preview_request_url(cls, url: str) -> str:
        """Prefer www host; apex wnacg.com often fails CF when headers/TLS disagree with browser."""
        parts = urlsplit(str(url))
        host = (parts.hostname or "").casefold()
        if host != "wnacg.com":
            return str(url)
        netloc = parts.netloc.replace("wnacg.com", "www.wnacg.com", 1)
        return urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))
