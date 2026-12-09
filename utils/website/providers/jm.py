import asyncio
import hashlib
import math
import re
import typing
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from urllib.parse import quote_plus, urlencode, urlsplit

from curl_cffi import requests as curl_requests
from PIL import Image
from lxml import etree
from scrapy import Selector

from utils.i18n import t
from utils import conf, convert_punctuation, ori_path
from utils.website.core import Cookies, DomainUtils, EroUtils, Previewer, PreviewRequestSpec, Req
from utils.website.info import Episode, JmBookInfo
from variables import COOKIES_SUPPORT


class _JmContract:
    name = "jm"
    domain = "18comic.vip"  # REMARK(CGS001): Keep a static fallback domain so GUI/runtime can bind before jm_domain.txt is rebuilt.
    forever_url = "https://jm-uu.cc/3YeBdF"
    publish_urls = ("https://jmcomicvv.site", "https://jmcomicne.net")
    retired_publish_hosts = ("jmcomicws.cc",)
    status_forever = True
    status_publish = True
    cookies_field = COOKIES_SUPPORT[name]
    publish_headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:151.0) Gecko/20100101 Firefox/151.0",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "zh-CN,zh;q=0.8,zh-TW;q=0.7,zh-HK;q=0.5,en-US;q=0.3,en;q=0.2",
    }
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:151.0) Gecko/20100101 Firefox/151.0",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "zh-CN,zh;q=0.8,zh-TW;q=0.7,zh-HK;q=0.5,en-US;q=0.3,en;q=0.2",
        "Connection": "keep-alive",
        "Upgrade-Insecure-Requests": "1",
        "Sec-Fetch-Dest": "document",
        "Sec-Fetch-Mode": "navigate",
        "Sec-Fetch-Site": "same-origin",
        "Sec-Fetch-User": "?1",
        "Priority": "u=0, i",
        "Pragma": "no-cache",
        "Cache-Control": "no-cache",
    }
    book_hea = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:151.0) Gecko/20100101 Firefox/151.0",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "zh-CN,zh;q=0.8,zh-TW;q=0.7,zh-HK;q=0.5,en-US;q=0.3,en;q=0.2",
        "Accept-Encoding": "gzip, deflate",
    }
    uuid_regex = re.compile(r"[^/]+/(\d+)")
    search_url_head = f"https://{domain}/search/photos?main_tag=0&search_query="
    mappings = {}
    time_regex = re.compile(r".*?([日周月总])")
    kind_regex = re.compile(r".*?(更新|点击|评分|评论|收藏)")
    expand_map: typing.Dict[str, dict] = {
        "日": {"t": "t"},
        "周": {"t": "w"},
        "月": {"t": "m"},
        "总": {"t": "a"},
        "更新": {"o": "mr"},
        "点击": {"o": "mv"},
        "评分": {"o": "tr"},
        "评论": {"o": "md"},
        "收藏": {"o": "tf"},
    }
    turn_page_info = (r"page=\d+",)
    book_url_regex = r"^https://.*?(18|jm).*?/album/\d+"
    
    proxy_policy = "direct"
    browser_referer_mode = "domain_origin"
    browser_cookie_set_enabled = True
    cover_preload_requires_browser_headers = True
    cover_preload_transport = "curl_cffi"
    cover_preload_proxy_policy = "direct"
    cover_preload_impersonate = "chrome146"
    # jm's publish redirector and site edge RST bare Python TLS (httpx and plain curl);
    # align preview HTML with the Chrome TLS profile cover preload already uses.
    preview_html_transport = "curl_cffi"
    preview_html_impersonate = "chrome146"
    preview_html_proxy_policy = "direct"
    preview_html_verify = False

    class JmImage:
        regex = re.compile(r"(\d+)/(\d+)")
        epsId = None
        scramble_id = None

        def convert_img(self, img_content: bytes) -> Image:
            self.epsId = int(self.epsId)

            def get_num():
                def _get_num(limit: int):
                    string = str(self.epsId) + self.scramble_id
                    string = string.encode()
                    string = hashlib.md5(string).hexdigest()
                    ret = ord(string[-1])
                    ret %= limit
                    return ret * 2 + 2

                if self.epsId < 220980:
                    return 0
                if self.epsId < 268850:
                    return 10
                if self.epsId > 421926:
                    return _get_num(8)
                return _get_num(10)

            num = get_num()
            img = BytesIO(img_content)
            src_img = Image.open(img)
            if not num:
                return src_img
            size = (width, height) = src_img.size
            des_img = Image.new(src_img.mode, size)
            rem = height % num
            copy_height = math.floor(height / num)
            block = []
            total_h = 0
            for i in range(num):
                h = copy_height * (i + 1)
                if i == num - 1:
                    h += rem
                block.append((total_h, h))
                total_h = h
            h = 0
            for start, end in reversed(block):
                co_h = end - start
                temp_img = src_img.crop((0, start, width, end))
                des_img.paste(temp_img, (0, h, width, h + co_h))
                h += co_h
            src_img.close()
            del img
            return des_img

        @classmethod
        def by_url(cls, url):
            obj = cls()
            obj.epsId, obj.scramble_id = cls.regex.search(url).groups()
            return obj


class JmParser(_JmContract, Previewer):
    _pages_label_re = re.compile(r"[頁页][數数]\s*[:：]?\s*(\d+)")
    _description_prefix_re = re.compile(r"^[敘叙]述\s*[:：]\s*")
    _DOMAIN_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+$")
    _LEGACY_EXCLUDED_PUBLISH_HOSTS = (
        "jmcomicws.cc",
        "jm365.work",
        "jm-88.cc",
        "jm-uu.cc",
        "discord.gg",
        "discord.com",
        "t.me",
        "telegram.me",
        "google.com",
        "googletagmanager.com",
        "blanmanager.com",
    )

    @classmethod
    def _normalize_publish_host(cls, raw_value: str | None) -> str | None:
        if not isinstance(raw_value, str):
            return None
        text = raw_value.strip()
        if not text or any(ch.isspace() for ch in text) or any(ch in text for ch in ("@", "＠", "<", ">")):
            return None
        candidate = text if "://" in text else f"https://{text}"
        try:
            parsed = urlsplit(candidate)
        except ValueError:
            return None
        if parsed.scheme.casefold() not in {"http", "https"} or not parsed.hostname:
            return None
        host = parsed.hostname.casefold().rstrip(".")
        if not cls._DOMAIN_RE.match(host) or host.rsplit(".", 1)[-1].isdigit():
            return None
        return host

    @classmethod
    def _excluded_publish_hosts(cls, extra_urls: tuple[str, ...] = ()) -> set[str]:
        hosts = {host.casefold().rstrip(".") for host in cls._LEGACY_EXCLUDED_PUBLISH_HOSTS}
        candidate_urls = JmUtils.candidate_publish_urls() if "JmUtils" in globals() else cls.publish_urls
        for raw_url in (*cls.publish_urls, *candidate_urls, cls.forever_url, *extra_urls):
            host = cls._normalize_publish_host(raw_url)
            if host:
                hosts.add(host)
        return hosts

    @staticmethod
    def _is_excluded_publish_host(host: str, excluded_hosts: set[str]) -> bool:
        return any(host == excluded or host.endswith(f".{excluded}") for excluded in excluded_hosts)

    @classmethod
    def _collect_node_domains(cls, nodes, excluded_hosts: set[str]) -> list[str]:
        domains: list[str] = []
        for node in nodes:
            for raw in (*node.xpath(".//text()"), *node.xpath(".//a/@href")):
                host = cls._normalize_publish_host(raw)
                if host and not cls._is_excluded_publish_host(host, excluded_hosts):
                    domains.append(host)
        return list(dict.fromkeys(domains))

    @classmethod
    def _extract_publish_domain_groups(
        cls,
        html_text,
        *,
        extra_publish_urls: tuple[str, ...] = (),
    ) -> tuple[list[str], list[str]]:
        text = str(html_text or "")
        if not text.strip():
            return [], []
        html_doc = etree.HTML(text)
        if html_doc is None:
            return [], []

        excluded_hosts = cls._excluded_publish_hosts(extra_publish_urls)
        ps = html_doc.xpath('//div[@class="wrap"]//p')
        primary: list[str] = []

        def get_text(p):
            return "".join(p.xpath(".//text()"))

        idx_start = next((i for i, p in enumerate(ps) if "內地" in get_text(p) or "内地" in get_text(p)), None)
        idx_end = next((i for i, p in enumerate(ps) if get_text(p).strip().lower().startswith("app")), len(ps))
        if idx_start is not None:
            if idx_end <= idx_start:
                idx_end = len(ps)
            for p in ps[idx_start:idx_end]:
                primary.extend(cls._collect_node_domains(p.xpath("./following-sibling::div"), excluded_hosts))

        class_mainland_nodes = html_doc.xpath(
            '//div[@class="wrap"]//div[@class="china" or @class="first_line" or @class="second_line" or contains(@class, "_line")]'
        )
        primary.extend(cls._collect_node_domains(class_mainland_nodes, excluded_hosts))
        primary = list(dict.fromkeys(primary))

        secondary_nodes = [
            *html_doc.xpath('//div[@class="wrap"]//div[@class="southeast_asia"]'),
            *html_doc.xpath('//div[@class="wrap"]//div[@class="international"]'),
        ]
        secondary = [
            host for host in cls._collect_node_domains(secondary_nodes, excluded_hosts)
            if host not in primary
        ]
        return primary, secondary

    @classmethod
    def extract_publish_domains(cls, html_text, *, extra_publish_urls: tuple[str, ...] = ()) -> list[str]:
        primary, secondary = cls._extract_publish_domain_groups(html_text, extra_publish_urls=extra_publish_urls)
        return [*primary, *secondary]

    @classmethod
    async def parse_publish_(cls, html_text):
        primary, secondary = cls._extract_publish_domain_groups(html_text)
        for group in (primary, secondary):
            if not group:
                continue
            hosts = await asyncio.gather(*[JmUtils.test_aviable_domain(domain) for domain in group])
            for host in hosts:
                if host:
                    return host
        domains = [*primary, *secondary]
        JmUtils.status_publish = False
        candidates = JmUtils.candidate_publish_urls()
        raise ConnectionError(
            t('<a href="%s">发布页</a>清洗出的域名%s访问失效，<br>参考<a href="https://cgs.101114105.xyz/faq/extra">📒域名相关</a>处理[%s]', candidates[0] if candidates else "", domains, str(ori_path.joinpath(f"__temp/{cls.name}_domain.txt")))
        )

    @classmethod
    def parse_search_item(cls, target):
        parent_div = target.xpath("./parent::*/parent::div")
        pre_url = "/".join(target.xpath("../@href | ./a/@href").get().split("/")[:-1])
        img_preview = target.xpath("./a/img/@src | ./img/@src").get()
        if (img_preview or "").endswith("blank.jpg"):
            img_preview = target.xpath("./a/img/@data-original | ./img/@data-original").get()
        likes = target.xpath('.//span[contains(@id,"albim_likes")]/text()').get()
        btypes = target.xpath('.//div[@class="category-icon"]/div/text()').getall()
        artist = parent_div.xpath('.//div//a[contains(@href, "main_tag=2")]/text()').get()
        tags = parent_div.xpath('.//div[contains(@class, "tags")]//a[@class="tag"]/text()').getall()
        has_latest = bool(target.xpath('.//div[contains(@class,"label-latest")]/*'))
        return JmBookInfo(
            name=target.xpath('.//img/@title').get().strip().replace("\n", ""),
            preview_url=pre_url,
            url=pre_url.replace("album", "photo"),
            btype=" ".join(map(str.strip, btypes)).strip(),
            img_preview=cls.normalize_preview_resource(img_preview),
            artist=(artist or "").strip() or None,
            tags=tags,
            likes=likes.strip() if likes else 0,
            has_latest=has_latest,
        ).get_id(pre_url)

    @classmethod
    def parse_search(cls, resp_text, *, domain: str | None = None):
        if not domain:
            raise ValueError("domain is required for jm search parsing")
        html_doc = Selector(text=resp_text)
        targets = html_doc.xpath('//div[contains(@class,"thumb-overlay") and not(@class="thumb-overlay-guess_likes")]')
        with ThreadPoolExecutor() as executor:
            books = list(executor.map(cls.parse_search_item, targets))
        for book in books:
            cls.normalize_preview_fields(book, domain=domain)
        return books

    @classmethod
    def parse_preview_books(cls, text, domain):
        html_doc = Selector(text=text)
        targets = html_doc.xpath('//div[contains(@class,"thumb-overlay") and not(@class="thumb-overlay-guess_likes")]')
        with ThreadPoolExecutor() as executor:
            books = list(executor.map(cls.parse_search_item, targets))
        for idx, book in enumerate(books, start=1):
            book.idx = idx
            cls.normalize_preview_fields(book, domain=domain)
        return books

    @classmethod
    def parse_preview_search_response(cls, resp_text, domain):
        if "album_photo_cover" in (resp_text or "") and bool(re.search(r"var aid = (\d+);", resp_text or "")):
            book = cls.parse_book(resp_text, domain=domain)
            book.idx = 1
            return [book]
        return cls.parse_preview_books(resp_text, domain)

    @classmethod
    def parse_book(cls, resp_text, *, domain: str | None = None):
        if "Just a moment..." in resp_text[:100]:
            raise ValueError("触发5秒盾")
        html_doc = Selector(text=resp_text)
        cover_el = html_doc.xpath('//div[@id="album_photo_cover"]')[-1]
        info_el = cover_el.xpath("./following-sibling::div")[0]
        info_blob = " ".join(text.strip() for text in info_el.xpath(".//text()").getall() if text.strip())
        pages = cls._pages_label_re.search(info_blob).group(1)
        jm_id = re.search(r"var aid = (\d+);", resp_text).group(1)
        epa_els = html_doc.xpath('(//div[@class="episode"])[last()]/ul/a')
        public_date = info_el.xpath('.//span[@itemprop="datePublished"][contains(text(), "上架日期")]/@content').get()
        description = None
        for heading in html_doc.xpath("//h2"):
            heading_text = " ".join(text.strip() for text in heading.xpath(".//text()").getall() if text.strip()).strip()
            if not cls._description_prefix_re.match(heading_text):
                continue
            description = cls._description_prefix_re.sub("", heading_text, count=1).strip() or None
            break
        updated_at = html_doc.xpath('(//span[@itemprop="datePublished"][contains(normalize-space(.), "更新日期")]/@content)[1]').get()
        views = html_doc.xpath('string((//*[contains(@class,"fa-eye")]/following-sibling::*[1])[1])').get()
        likes = html_doc.xpath('string((//span[starts-with(@id,"albim_likes_")])[1])').get()
        book = JmBookInfo(
            name=html_doc.xpath("//h1/text()").get(),
            artist=(info_el.xpath('.//span[@data-type="author"]/a/text()').getall() or [None])[-1],
            id=jm_id,
            preview_url=f"/album/{jm_id}",
            url=f"/photo/{jm_id}",
            tags=info_el.xpath('.//span[@data-type="tags"]/a/text()').getall(),
            img_preview=cls.normalize_preview_resource(
                cover_el.xpath('.//div[@class="thumb-overlay"]/img[contains(@class,"img-responsive")]/@src').get(),
                domain=domain,
            ),
            pages=pages,
            public_date=public_date,
            description=description,
            updated_at=updated_at, views=(views or "").strip() or None,
            likes=(likes or "").strip() or None,
        )
        book.episodes = []
        for epa_el in epa_els:
            title = epa_el.xpath(".//h3/text()[normalize-space()]").get().strip()
            episode = Episode(
                from_book=book,
                id=epa_el.xpath("./@data-album").get(),
                idx=int(epa_el.xpath("./@data-index").get()) + 1,
                url=f"/photo/{epa_el.xpath('./@data-album').get()}",
                name=re.split(r"\s+", title)[0],
            )
            book.episodes.append(episode)
        if domain:
            cls.normalize_preview_fields(book, domain=domain)
            for episode in book.episodes:
                cls.normalize_preview_fields(episode, domain=domain, attrs=("url",))
        return book

    @classmethod
    def parse_book_episodes(cls, resp_text, book, domain):
        parsed = cls.parse_book(resp_text, domain=domain)
        cls.merge_book_detail(book, parsed, domain)
        if parsed.episodes:
            for episode in parsed.episodes:
                episode.from_book = book
                if not episode.url and episode.id:
                    episode.url = f"/photo/{episode.id}"
                cls.normalize_preview_fields(episode, domain=domain, attrs=("url",))
            return parsed.episodes
        return []

    @classmethod
    def merge_book_detail(cls, book, parsed, domain):
        for attr in ("name", "artist", "public_date", "pages", "btype", "likes", "description", "updated_at", "views"):
            value = getattr(parsed, attr, None)
            if value is not None:
                setattr(book, attr, value)
        if parsed.tags:
            book.tags = parsed.tags
        if parsed.img_preview:
            book.img_preview = parsed.img_preview
        if parsed.preview_url and not getattr(book, "preview_url", None):
            book.preview_url = parsed.preview_url
        if parsed.url and not getattr(book, "url", None):
            book.url = parsed.url
        cls.normalize_preview_fields(book, domain=domain)

    @classmethod
    def parse_page_urls_from_html(cls, resp_text):
        html_doc = Selector(text=resp_text)
        urls = []
        for target in html_doc.xpath(".//img[contains(@id,'album_photo_')]"):
            img_url = target.xpath("./@data-original").get() or target.xpath("./@src").get()
            if not img_url or img_url.endswith("blank.jpg"):
                continue
            urls.append(img_url)
        return urls


class JmReqer(_JmContract, Req, Cookies, Previewer):
    def __init__(self, _conf):
        self.domain = None
        self.cli = self.get_cli(_conf)

    @classmethod
    def get_cli(cls, _conf, is_async=False, **kwargs):
        domain = kwargs.pop("domain", None)
        headers = dict(kwargs.pop("headers", cls.book_hea))
        if domain:
            headers["Referer"] = f"https://{domain}"
        headers["Cookie"] = cls.to_str_(_conf.cookies.get(cls.name))
        return super().get_cli(_conf, is_async=is_async, headers=headers, **kwargs)

    @classmethod
    def preview_headers(cls, domain: str, cookies: dict | None = None) -> dict[str, str]:
        return cls.build_site_headers(
            domain,
            cls.headers,
            referer_url=cls.preview_origin(domain),
            cookies=cookies,
            cookie_serializer=cls.to_str_,
        )

    async def _perform_preview_html_request(self, url: str, headers: dict[str, str]):
        """Route jm preview HTML through the shared preview transport dispatch.

        proxy_policy is direct, so `perform_preview_request` ignores the httpx
        client and fetches via curl_cffi with the Chrome TLS profile that jm's
        edge accepts.
        """
        owner = self._require_preview_owner()
        spec = PreviewRequestSpec(url=url, headers=dict(headers or {}))
        return await type(owner).perform_preview_request(self.ensure_preview_client(), spec)

    @classmethod
    def build_preview_search_url(cls, keyword: str, *, domain: str, custom_map: dict | None = None, page: int = 1) -> str:
        keyword = convert_punctuation(keyword).replace(" ", "")
        mappings = cls.merge_search_mappings(cls.mappings, custom_map)
        if keyword in mappings:
            url = cls.normalize_mapping_url(domain, mappings[keyword])
        else:
            time_match = cls.time_regex.search(keyword)
            kind_match = cls.kind_regex.search(keyword)
            if not kind_match:
                url = f"https://{domain}/search/photos?main_tag=0&search_query={keyword}"
            else:
                time_key = time_match.group(1) if time_match else "周"
                kind_key = kind_match.group(1) if kind_match else "点击"
                params = {**cls.expand_map[time_key], **cls.expand_map[kind_key]}
                url = f"https://{domain}/albums?{urlencode(params)}"
                # 排行榜关键词可带 "&page=N" 后缀指定起始页。空格已在上面剥离，
                # 按固定长度切片会漏掉 & 分隔符（"收藏总&page=2"[4:] → "page=2"
                # 拼成 o=tfpage=2），故按字面提取页码覆盖并补回 &。
                page_override = re.search(r"page=\d+", keyword)
                if page_override:
                    url += f"&{page_override.group()}"
        return cls.build_page_url(url, page, cls.turn_page_info)

    @classmethod
    def build_preview_feature_search_url(cls, *, kind: str, value: str, domain: str, page: int = 1) -> str:
        if kind != "artist":
            raise ValueError(f"jm preview_feature_search only supports artist, got {kind!r}")
        query = quote_plus(convert_punctuation(value).replace(" ", ""))
        if not query:
            raise ValueError("jm preview_feature_search artist value is required")
        return cls.build_page_url(f"https://{domain}/search/photos?main_tag=2&search_query={query}", page, cls.turn_page_info)

    async def preview_search(self, keyword: str, *, page: int = 1):
        owner = self._require_preview_owner()
        site_kw = self.preview_site_kwargs()
        domain = site_kw.get("domain") or getattr(self, "domain", None)
        if not domain:
            raise ValueError("preview domain is required for jm")
        headers = self.preview_headers(domain, site_kw.get("cookies"))
        url = self.build_preview_search_url(keyword, domain=domain, custom_map=site_kw.get("custom_map"), page=max(1, int(page or 1)))
        resp = await self._perform_preview_html_request(url, headers)
        return await asyncio.to_thread(owner.parser.parse_preview_search_response, resp.text, domain)

    async def preview_feature_search(self, *, kind: str, value: str, page: int = 1):
        owner = self._require_preview_owner()
        site_kw = self.preview_site_kwargs()
        domain = site_kw.get("domain") or getattr(self, "domain", None)
        if not domain:
            raise ValueError("preview domain is required for jm")
        headers = self.preview_headers(domain, site_kw.get("cookies"))
        url = self.build_preview_feature_search_url(kind=kind, value=value, domain=domain, page=max(1, int(page or 1)))
        resp = await self._perform_preview_html_request(url, headers)
        return await asyncio.to_thread(owner.parser.parse_preview_search_response, resp.text, domain)

    async def preview_fetch_episodes(self, book):
        owner = self._require_preview_owner()
        site_kw = self.preview_site_kwargs()
        domain = site_kw.get("domain") or getattr(self, "domain", None)
        if not domain:
            raise ValueError("preview domain is required for jm")
        headers = self.preview_headers(domain, site_kw.get("cookies"))
        target_url = owner.normalize_preview_resource(book.preview_url or book.url, domain=domain)
        if not target_url:
            raise ValueError("jm book preview url is required for preview_fetch_episodes")
        resp = await self._perform_preview_html_request(target_url, headers)
        return await asyncio.to_thread(owner.parser.parse_book_episodes, resp.text, book, domain)

    async def preview_fetch_pages(self, item):
        owner = self._require_preview_owner()
        site_kw = self.preview_site_kwargs()
        domain = site_kw.get("domain") or getattr(self, "domain", None)
        if not domain:
            raise ValueError("preview domain is required for jm")
        headers = self.preview_headers(domain, site_kw.get("cookies"))
        if isinstance(item, JmBookInfo):
            target_url = owner.normalize_preview_resource(item.url or item.preview_url, domain=domain)
            if not target_url:
                raise ValueError("jm book url is required for preview_fetch_pages")
        else:
            target_url = owner.normalize_preview_resource(item.url or (f"/photo/{item.id}" if item.id else None), domain=domain)
            if not target_url:
                raise ValueError("jm episode url is required for preview_fetch_pages")
        resp = await self._perform_preview_html_request(target_url, headers)
        urls = await asyncio.to_thread(owner.parser.parse_page_urls_from_html, resp.text)
        item.url = str(resp.url)
        item.pages = len(urls)
        return urls


class JmUtils(_JmContract, EroUtils, DomainUtils, Cookies, Previewer):
    parser = JmParser
    reqer_cls = JmReqer

    def __init__(self, _conf):
        self.reqer = self.reqer_cls(_conf)
        self.parser = self.__class__.parser

    @classmethod
    def _curl_get(cls, url: str, *, headers: dict | None = None, timeout: float = 15):
        """GET through the Chrome TLS profile that jm's edge requires."""
        request_kw = {
            "impersonate": cls.preview_html_impersonate,
            "timeout": timeout,
            "verify": False,
            "allow_redirects": True,
        }
        if headers:
            request_kw["headers"] = dict(headers)
        return curl_requests.get(url, **request_kw)

    @staticmethod
    def _is_challenge_page(html_text: str | None) -> bool:
        head = str(html_text or "")[:512]
        return "Just a moment..." in head or "<title>Attention Required!" in head

    @classmethod
    async def by_forever(cls):
        if not cls.forever_url:
            return None

        def _probe():
            excluded = cls.parser._excluded_publish_hosts()
            try:
                resp = cls._curl_get(cls.forever_url, timeout=15)
            except Exception:
                return None, None
            if not str(resp.status_code).startswith("2"):
                return None, None
            body = str(getattr(resp, "text", "") or "")
            if cls._is_challenge_page(body):
                return None, None
            final_host = cls.parser._normalize_publish_host(
                str(getattr(resp, "url", cls.forever_url) or cls.forever_url)
            )
            if not final_host:
                return None, None
            if cls.parser._is_excluded_publish_host(final_host, excluded):
                return None, body
            return final_host, None

        host, publish_html = await asyncio.to_thread(_probe)
        if host:
            return host
        if publish_html:
            try:
                return await cls.parse_publish(publish_html)
            except ConnectionError:
                cls.status_forever = False
                return None
        cls.status_forever = False
        print(f"永久网址[{cls.forever_url}]失效了")
        return None

    @classmethod
    async def _probe_publish_candidate(cls, url: str) -> str | None:
        """jm 的发布页抓取必须走 chrome146 curl_cffi，否则被边缘 RST。"""
        try:
            resp = await asyncio.to_thread(cls._curl_get, url)
            if str(resp.status_code).startswith("2") and not cls._is_challenge_page(getattr(resp, "text", "")):
                return await cls.parse_publish(resp.text)
        except Exception:
            return None
        return None

    @classmethod
    async def test_aviable_domain(cls, domain):
        normalized = cls.parser._normalize_publish_host(domain)
        excluded = cls.parser._excluded_publish_hosts()
        if not normalized or cls.parser._is_excluded_publish_host(normalized, excluded):
            return None
        url = f"https://{normalized}"

        def _probe():
            try:
                resp = cls._curl_get(url, headers={"Referer": url}, timeout=6)
            except Exception:
                return None
            if not str(resp.status_code).startswith("2") or cls._is_challenge_page(getattr(resp, "text", "")):
                return None
            final_host = cls.parser._normalize_publish_host(str(getattr(resp, "url", url) or url))
            if not final_host or cls.parser._is_excluded_publish_host(final_host, excluded):
                return None
            return final_host

        return await asyncio.to_thread(_probe)

    @classmethod
    async def parse_publish_(cls, html_text):
        return await cls.parser.parse_publish_(html_text)

    @classmethod
    def preview_client_config(cls, **context):
        domain = context.get("domain")
        if not domain:
            raise ValueError("preview domain is required for jm")
        return {"headers": cls.reqer_cls.preview_headers(domain, context.get("cookies"))}

    @classmethod
    def preview_transport_config(cls) -> dict:
        return {"verify": False}
