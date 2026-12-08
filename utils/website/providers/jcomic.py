# -*- coding: utf-8 -*-
import asyncio
import base64
import binascii
import logging
import re
from pathlib import Path
from urllib.parse import quote

import httpx
from scrapy import Selector

from utils.i18n import t
from utils import temp_p
from utils.website.core import EroUtils, Previewer, Req
from utils.website.info import JComicBookInfo

logger = logging.getLogger(__name__)


class JComicParseError(ValueError):
    pass


class _JComicContract:
    name = "jcomic"
    domain = "jcomic.net"
    index = "https://jcomic.net"
    proxy_policy = "proxy"
    browser_referer_mode = "provider_index"
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:140.0) Gecko/20100101 Firefox/140.0",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "zh-CN,zh;q=0.9,zh-TW;q=0.8,zh-HK;q=0.7,en-US;q=0.6,en;q=0.5",
    }
    book_hea = headers
    search_url_head = f"{index}/search/"
    mappings = {
        t("首页"): f"{index}/cat/隨機/1",
        t("热门"): f"{index}/cat/隨機/1",
        t("更新"): f"{index}/cat/最近更新/1",
        "隨機": f"{index}/cat/隨機/1",
        "最近更新": f"{index}/cat/最近更新/1",
    }
    turn_page_info = (r"/\d+$",)
    turn_page_search = r"/\d+$"
    book_id_url = f"{index}/eps/%s"
    uuid_regex = re.compile(r"/(?:eps|page)/([^/?#]+)")
    page_count_regex = re.compile(r"\((\d+)\)\s*$")
    # 站点图片保护字段前缀。2026-10-21 实测站点取值为 JCOMIC_TRAPS_(带 S),此前写成
    # JCOMIC_TRAP_ 会让整页图片 URL 解析失败。兼容新旧两代前缀，前缀再轮换时仍报错暴露实际值。
    locked_image_prefix = "JCOMIC_TRAPS_"
    locked_image_prefixes = ("JCOMIC_TRAPS_", "JCOMIC_TRAP_")
    onerror_src_regex = re.compile(r"""this\.src\s*=\s*['"]([^'"]+)['"]""")
    book_url_regex = r"^https://jcomic\.net/(?:eps|page)/.+"
    image_url_host_markers = (
        "img.jcomic.net",
        "images.jcomic.net",
        "jcomic-content",
        "cloudflarestorage.com",
    )

    @classmethod
    def _is_comic_image_url(cls, value: str) -> bool:
        candidate = str(value or "").strip()
        if not candidate.lower().startswith(("http://", "https://")):
            return False
        lowered = candidate.casefold()
        return any(marker in lowered for marker in cls.image_url_host_markers)


class JComicParser(_JComicContract, Previewer):
    @classmethod
    def _selector(cls, html_text: str) -> Selector:
        return Selector(text=html_text)

    @classmethod
    def _strip_title_count(cls, title: str) -> tuple[str, int | None]:
        raw_title = str(title or "").strip()
        match = cls.page_count_regex.search(raw_title)
        if not match:
            return raw_title, None
        return cls.page_count_regex.sub("", raw_title).strip(), int(match.group(1))

    @classmethod
    def _normalize_url(cls, value: str, *, domain: str | None = None) -> str:
        normalized = cls.normalize_preview_resource(value, domain=domain or cls.domain)
        if not isinstance(normalized, str) or not normalized:
            raise JComicParseError("jcomic URL 解析失败")
        return normalized

    @classmethod
    def _book_url_from_href(cls, href: str, *, domain: str | None = None) -> str:
        normalized = cls._normalize_url(href, domain=domain)
        return normalized.replace("/page/", "/eps/", 1)

    @classmethod
    def _page_url_from_href(cls, href: str, *, domain: str | None = None) -> str:
        normalized = cls._normalize_url(href, domain=domain)
        return normalized.replace("/eps/", "/page/", 1)

    @classmethod
    def _extract_onerror_src(cls, onerror: str | None) -> str | None:
        matched = cls.onerror_src_regex.search(str(onerror or ""))
        return matched.group(1).strip() if matched else None

    @classmethod
    def parse_search_item(cls, target, *, domain: str | None = None):
        href = target.xpath("./a[1]/@href").get()
        title_text = target.xpath(".//*[contains(@class, 'comic-title')]/text()").get()
        cover = target.xpath(".//*[contains(@class, 'comic-thumb')]/@src").get()
        cover_onerror = target.xpath(".//*[contains(@class, 'comic-thumb')]/@onerror").get()
        cover_fallback = cls._extract_onerror_src(cover_onerror)
        date_text = target.xpath(".//*[contains(@class, 'comic-date')]/text()").get()
        list_links = target.xpath(".//*[contains(@class, 'list-content')]/a")
        if not href or not title_text:
            raise JComicParseError("jcomic 列表条目缺少标题或链接")
        title, pages = cls._strip_title_count(title_text)
        tags = [text.strip() for text in list_links.xpath("string(.)").getall() if text.strip()]
        artist = tags[0] if tags else None
        book = JComicBookInfo(
            name=title, preview_url=cls._book_url_from_href(href, domain=domain), url=cls._book_url_from_href(href, domain=domain),
            pages=pages, artist=artist, tags=tags[1:],
            public_date=str(date_text or "").replace("最後更新:", "").strip() or None,
            img_preview=cls._normalize_url(cover, domain=domain) if cover else None,
        ).get_id(href)
        if cover_fallback:
            book.cover_fallback = cls._normalize_url(cover_fallback, domain=domain)
        return book

    @classmethod
    def parse_preview_books(cls, html_text: str, *, domain: str | None = None) -> list[JComicBookInfo]:
        card_xpath = (
            "//div[contains(@class, 'container')]"
            "//*[contains(concat(' ', normalize-space(@class), ' '), ' col-lg-4 ')]"
        )
        targets = cls._selector(html_text).xpath(card_xpath)
        if not targets:
            raise JComicParseError("jcomic 列表页未解析到作品卡片")
        books = []
        for idx, target in enumerate(targets, start=1):
            book = cls.parse_search_item(target, domain=domain)
            book.idx = idx
            books.append(book)
        return books

    @classmethod
    def parse_book(cls, html_text: str, *, request_url: str | None = None, domain: str | None = None) -> JComicBookInfo:
        doc = cls._selector(html_text)
        title_text = doc.xpath("normalize-space(//p[contains(@class, 'comic-title')][1])").get()
        if not title_text:
            title_text = doc.xpath("normalize-space(//h1[1])").get()
        if not title_text:
            raise JComicParseError("jcomic 书页未解析到标题")
        title, pages = cls._strip_title_count(title_text)
        cover = doc.xpath("(//img[contains(@class, 'comic-thumb')]/@src)[1]").get()
        tag_texts = doc.xpath("//p[contains(@class, 'comic-category')]/following-sibling::a/text()").getall()
        tags = [text.strip() for text in tag_texts if text.strip()]
        artist = doc.xpath("normalize-space(//p[contains(@class, 'comic-author')]/following-sibling::a[1])").get() or None
        page_links = cls.parse_chapter_links(html_text, domain=domain)
        url = cls._book_url_from_href(request_url or doc.xpath("(//a[contains(@href, '/eps/')]/@href)[1]").get(), domain=domain)
        return JComicBookInfo(
            name=title, preview_url=url, url=url, pages=pages, artist=artist, tags=tags,
            img_preview=cls._normalize_url(cover, domain=domain) if cover else None, page_links=page_links,
        ).get_id(url)

    @classmethod
    def parse_chapter_links(cls, html_text: str, *, domain: str | None = None) -> list[dict]:
        doc = cls._selector(html_text)
        anchors = doc.xpath("//div[contains(concat(' ', normalize-space(@class), ' '), ' col-md-6 ')][2]//a[contains(@href, '/page/')]")
        if not anchors:
            page_href = doc.xpath("(//a[contains(@href, '/eps/')]/@href)[1]").get()
            if page_href and doc.xpath("//img[contains(@class, 'comic-thumb')]/@src").getall():
                return [{"url": cls._page_url_from_href(page_href, domain=domain), "name": "单章节"}]
            raise JComicParseError("jcomic 书页未解析到章节链接")
        links = []
        for anchor in anchors:
            href = anchor.xpath("./@href").get()
            name = anchor.xpath("normalize-space(.)").get()
            if not href:
                raise JComicParseError("jcomic 章节条目缺少链接")
            links.append({"url": cls._page_url_from_href(href, domain=domain), "name": name or "未命名章节"})
        return links

    @classmethod
    def _decode_locked_image_url(cls, value: str) -> str:
        encoded = str(value or "").strip()
        matched_prefix = next((prefix for prefix in cls.locked_image_prefixes if encoded.startswith(prefix)), None)
        if matched_prefix is None:
            raise JComicParseError(
                f"jcomic 图片保护字段前缀无效: expected={cls.locked_image_prefix!r} value={encoded[:32]!r}"
            )
        try:
            payload = encoded.removeprefix(matched_prefix)[::-1]
            return base64.b64decode(payload, validate=True).decode("utf-8")
        except (binascii.Error, UnicodeDecodeError) as exc:
            raise JComicParseError("jcomic 图片保护字段解码失败") from exc

    @classmethod
    def parse_page_urls_from_html(cls, html_text: str) -> list[str]:
        doc = cls._selector(html_text)
        image_nodes = doc.xpath(
            "//div[contains(@class, 'container')]//img["
            "contains(concat(' ', normalize-space(@class), ' '), ' comic-thumb ')"
            "]"
        )
        urls = []
        for image_node in image_nodes:
            locked_value = str(image_node.xpath("./@data-locked").get() or "").strip()
            # data-locked 出现即为保护字段,必须按当前前缀解码;前缀轮换时直接报错暴露实际取值,
            # 不静默回退 src(实测该节点 src 为空,回退只会把根因伪装成"未解析到图片 URL")。
            if locked_value:
                image_url = cls._decode_locked_image_url(locked_value)
            else:
                image_url = (
                    image_node.xpath("./@data-src").get()
                    or image_node.xpath("./@src").get()
                    or image_node.xpath("./@data-fallback").get()
                    or cls._extract_onerror_src(image_node.xpath("./@onerror").get())
                )
            image_url = image_url.strip() if image_url else image_url
            if image_url and cls._is_comic_image_url(image_url):
                urls.append(image_url)
        if not urls:
            raise JComicParseError("jcomic 图片页未解析到图片 URL")
        return urls

    @classmethod
    def build_search_url(cls, keyword: str, *, page: int = 1, domain: str | None = None, mappings: dict | None = None) -> str:
        page = max(1, int(page or 1))
        merged = cls.merge_search_mappings(cls.mappings, mappings)
        if keyword in merged:
            base = cls.normalize_preview_resource(merged[keyword], domain=domain or cls.domain)
            return re.sub(r"/\d+$", f"/{page}", str(base))
        return f"{cls.preview_origin(domain or cls.domain)}/search/{quote(keyword, safe='')}/{page}"


class JComicReqer(_JComicContract, Req):
    def __init__(self, _conf):
        self.cli = self.get_cli(_conf, follow_redirects=True, timeout=12, verify=False)

    def test_index(self):
        try:
            resp = self.cli.get(self.index, timeout=6)
            resp.raise_for_status()
        except httpx.HTTPError:
            return False
        return True

    async def preview_search(self, keyword: str, *, page: int = 1):
        owner = self._require_preview_owner()
        site_kw = self.preview_site_kwargs()
        domain = site_kw.get("domain") or getattr(self, "domain", None) or type(owner).domain
        url = owner.parser.build_search_url(keyword, page=page, domain=domain, mappings=site_kw.get("custom_map"))
        preview_client = self.ensure_preview_client()
        resp = await preview_client.get(url, headers=self.headers, follow_redirects=True, timeout=12)
        resp.raise_for_status()
        books = await asyncio.to_thread(owner.parser.parse_preview_books, resp.text, domain=domain)
        await self._cache_preview_covers(books, preview_client=preview_client, referer_url=str(resp.url))
        return books

    async def _cache_preview_covers(self, books, *, preview_client: httpx.AsyncClient, referer_url: str) -> None:
        cache_root = temp_p.joinpath("jcomic_preview_covers")
        cache_root.mkdir(parents=True, exist_ok=True)
        request_headers = dict(self.headers)
        request_headers["Referer"] = referer_url
        concurrency_limit = asyncio.Semaphore(6)

        async def cache_cover(book) -> tuple[bool, Exception | None]:
            cover_url = str(book.img_preview or "").strip()
            if not cover_url:
                raise JComicParseError(f"jcomic 作品 {book.id!r} 缺少预览封面")
            candidates = [cover_url]
            fallback_url = str(getattr(book, "cover_fallback", None) or "").strip()
            if fallback_url and fallback_url not in candidates:
                candidates.append(fallback_url)
            last_exc: Exception | None = None
            async with concurrency_limit:
                for candidate_url in candidates:
                    try:
                        response = await preview_client.get(
                            candidate_url,
                            headers=request_headers,
                            follow_redirects=True,
                            timeout=12,
                        )
                        response.raise_for_status()
                        content_type = str(response.headers.get("content-type") or "").casefold()
                        if not content_type.startswith("image/"):
                            raise JComicParseError(
                                f"jcomic 封面响应不是图片: content_type={content_type!r}, url={candidate_url}"
                            )
                        suffix = Path(httpx.URL(candidate_url).path).suffix.casefold() or ".jpg"
                        cover_path = cache_root.joinpath(f"{book.u_md5}{suffix}")
                        await asyncio.to_thread(cover_path.write_bytes, response.content)
                        book.preview_img_src = cover_path.resolve().as_uri()
                        return True, None
                    except (httpx.HTTPError, JComicParseError) as exc:
                        last_exc = exc
            logger.warning("jcomic preview cover failed for book=%r (%s): %s", book.id, cover_url, last_exc)
            return False, last_exc

        results = await asyncio.gather(*(cache_cover(book) for book in books))
        if books and not any(ok for ok, _ in results):
            first_error = next((exc for ok, exc in results if not ok and exc is not None), None)
            raise JComicParseError(f"jcomic 所有预览封面缓存均失败: {first_error}") from first_error

    async def preview_fetch_episodes(self, book):
        return [book]


class JComicUtils(_JComicContract, EroUtils, Previewer):
    parser = JComicParser
    reqer_cls = JComicReqer

    def __init__(self, _conf):
        self.reqer = self.reqer_cls(_conf)
        self.parser = self.__class__.parser

    @classmethod
    def preview_client_config(cls, **context):
        return {"headers": cls.headers, "follow_redirects": True}

    @classmethod
    def preview_transport_config(cls) -> dict:
        return {"verify": False, "retries": 1}
