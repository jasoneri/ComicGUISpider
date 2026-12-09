import asyncio
import json
import re
from datetime import datetime, timezone
from urllib.parse import quote

import httpx

from utils.website.core import EroUtils, Previewer, Req
from utils.website.info import HComicBookInfo


class HComicParseError(ValueError):
    """h-comic 解析异常，直接抛出给上层做统一错误展示。"""


class _HComicContract:
    name = "h_comic"
    proxy_policy = "proxy"
    domain = "h-comic.com"
    index = "https://h-comic.com"
    image_server = "https://h-comic.link/api"
    search_url_head = f"https://{domain}/?q="
    mappings = {"更新": index}
    turn_page_info = (r"page=\d+",)
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:140.0) Gecko/20100101 Firefox/140.0",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "zh-CN,zh;q=0.8,zh-TW;q=0.7,en-US;q=0.5,en;q=0.3",
    }
    book_hea = headers
    uuid_regex = re.compile(r"[?&]id=(\d+)")
    book_url_regex = r"^https://h-comic\.com/comics/.+\?id=\d+"
    payload_start_regex = re.compile(r"\bdata\s*:\s*\[\s*null\s*,\s*(?=\{)")
    # Match strings first so colons/brackets inside titles (`[HIGH:LAND]`, `[Re:...]`) stay untouched.
    _jsobj_token_regex = re.compile(
        r'("(?:\\.|[^"\\]+)*")'
        r"|('(?:\\.|[^'\\]+)*')"
        r"|([{\[,]\s*)([A-Za-z_$][\w$]*)\s*:"
        r"|,\s*([}\]])"
        r"|\b(?:undefined|void\s+0)\b",
        re.S,
    )
    _str_escape_regex = re.compile(r'\\(.)|"')
    _raw_json_decoder = json.JSONDecoder(strict=False)


class HComicParser(_HComicContract):
    @classmethod
    def _format_public_date(cls, unix_ts):
        try:
            ts = int(float(unix_ts))
            if ts > 10_000_000_000:
                ts = ts // 1000
            return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d")
        except (TypeError, ValueError, OSError, OverflowError):
            return None

    @classmethod
    def _jsobj_to_dict(cls, js_obj_text):
        """Convert a SvelteKit JS object literal into a dict without mutating quoted strings."""
        def _replace(m):
            if m.group(1) is not None:
                return cls._str_escape_regex.sub(
                    lambda q: "'" if q.group(1) == "'" else q.group(0),
                    m.group(1),
                )
            if m.group(2) is not None:
                inner = cls._str_escape_regex.sub(
                    lambda q: r'\"' if q.group(0) == '"' else ("'" if q.group(1) == "'" else q.group(0)),
                    m.group(2)[1:-1],
                )
                return f'"{inner}"'
            if m.group(4) is not None:
                return f'{m.group(3)}"{m.group(4)}":'
            if m.group(5) is not None:
                return m.group(5)
            return "null"

        json_ready = cls._jsobj_token_regex.sub(_replace, js_obj_text)
        obj, _ = cls._raw_json_decoder.raw_decode(json_ready.lstrip())
        return obj

    @classmethod
    def _extract_payload_data(cls, resp_text):
        m = cls.payload_start_regex.search(resp_text)
        if not m:
            raise ValueError("h-comic payload not found")
        start = m.end()
        script_end = resp_text.find("</script>", start)
        snippet = resp_text[start : script_end if script_end != -1 else None]
        payload_obj = cls._jsobj_to_dict(snippet)
        if not isinstance(payload_obj, dict):
            raise ValueError("h-comic payload root is not an object")
        data = payload_obj.get("data")
        if not isinstance(data, dict):
            raise ValueError("h-comic payload missing `data` object")
        return data

    @classmethod
    def get_image_prefix(cls, comic_source):
        source_upper = (comic_source or "").upper()
        if source_upper == "MMCG_SHORT":
            suffix = "mms"
        elif source_upper == "MMCG_LONG":
            suffix = "mml"
        else:
            suffix = "nh"
        return f"{cls.image_server}/{suffix}"

    @classmethod
    def _build_cover_url(cls, comic):
        media_id = comic.get("media_id")
        if not media_id:
            return None
        return f"{cls.get_image_prefix(comic.get('comic_source'))}/{media_id}"

    @classmethod
    def _build_book_urls(cls, comic):
        title_info = comic.get("title") or {}
        comic_id = comic.get("id")
        slug_source = title_info.get("japanese") or title_info.get("english") or str(comic_id)
        slug = quote(slug_source, safe="")
        preview_url = f"{cls.index}/comics/{slug}?id={comic_id}"
        url = f"{cls.index}/comics/{slug}/1?id={comic_id}"
        return preview_url, url

    @classmethod
    def parse_search_item(cls, target):
        title_info = target.get("title") or {}
        tags = target.get("tags") or []
        artist = next((t.get("name") for t in tags if t.get("type") == "artist"), None)
        category = next((t.get("name_zh") or t.get("name") for t in tags if t.get("type") == "category"), None)
        tag_names = [t.get("name_zh") or t.get("name") for t in tags if t.get("type") == "tag"]
        preview_url, url = cls._build_book_urls(target)
        pages = target.get("num_pages") or len((target.get("images") or {}).get("pages") or [])
        book = HComicBookInfo(
            name=title_info.get("display") or title_info.get("japanese") or title_info.get("english") or "未知标题",
            preview_url=preview_url,
            url=url,
            pages=pages,
            artist=artist,
            tags=[tag for tag in tag_names if tag],
            btype=category,
            public_date=cls._format_public_date(target.get("upload_date")),
            img_preview=cls._build_cover_url(target),
            id=str(target.get("id") or ""),
            media_id=str(target.get("media_id") or ""),
            comic_source=target.get("comic_source"),
        ).get_id(url)
        return book

    @classmethod
    def _extract_payload_or_raise(cls, resp_text, *, context: str):
        try:
            return cls._extract_payload_data(resp_text)
        except (ValueError, json.JSONDecodeError, TypeError) as exc:
            raise HComicParseError(f"{context}: {exc}") from exc

    @classmethod
    def parse_search(cls, resp_text):
        data = cls._extract_payload_or_raise(resp_text, context="h-comic 搜索页解析失败")
        targets = data.get("comics")
        if not isinstance(targets, list):
            raise HComicParseError("h-comic 搜索页解析失败: `comics` 字段不是列表")
        books = []
        for idx, target in enumerate(targets, start=1):
            if not isinstance(target, dict):
                raise HComicParseError(f"h-comic 搜索页解析失败: 第 {idx} 项不是对象")
            try:
                books.append(cls.parse_search_item(target))
            except (KeyError, TypeError, ValueError) as exc:
                raise HComicParseError(f"h-comic 搜索条目解析失败(第 {idx} 项): {exc}") from exc
        return books

    @classmethod
    def parse_book(cls, resp_text):
        data = cls._extract_payload_or_raise(resp_text, context="h-comic 详情页解析失败")
        comic = data.get("comic")
        if not isinstance(comic, dict) or not comic:
            raise HComicParseError("h-comic 详情页解析失败: `comic` 字段缺失")
        try:
            return cls.parse_search_item(comic)
        except (KeyError, TypeError, ValueError) as exc:
            raise HComicParseError(f"h-comic 详情页解析失败: {exc}") from exc

    @classmethod
    def parse_preview_books(cls, text):
        data = cls._extract_payload_or_raise(text, context="h-comic 预览页解析失败")
        targets = data.get("comics")
        if not isinstance(targets, list):
            return []
        books = []
        for idx, target in enumerate(targets, start=1):
            if not isinstance(target, dict):
                continue
            try:
                book = cls.parse_search_item(target)
            except (KeyError, TypeError, ValueError):
                continue
            book.idx = idx
            books.append(book)
        return books


class HComicReqer(_HComicContract, Req):
    def __init__(self, _conf):
        self.cli = self.get_cli(_conf)

    def test_index(self):
        try:
            resp = self.cli.head(self.index, follow_redirects=True, timeout=3.5)
            resp.raise_for_status()
        except httpx.HTTPError:
            try:
                resp = self.cli.get(self.index, follow_redirects=True, timeout=3.5)
                resp.raise_for_status()
            except httpx.HTTPError:
                return False
        return True

    async def preview_search(self, keyword: str, *, page: int = 1):
        owner = self._require_preview_owner()
        owner_type = type(owner)
        site_kw = self.preview_site_kwargs()
        domain = owner_type.domain
        spec = owner_type.build_basic_search_request(
            keyword,
            page=max(1, int(page or 1)),
            domain=domain,
            search_url_head=f"https://{domain}/?q=",
            turn_page_info=self.turn_page_info,
            mappings=self.mappings,
            custom_map=site_kw.get("custom_map"),
            headers=self.headers,
        )
        resp = await owner_type.perform_preview_request(self.ensure_preview_client(), spec)
        return await asyncio.to_thread(owner.parser.parse_preview_books, resp.text)


class HComicUtils(_HComicContract, EroUtils, Previewer):
    parser = HComicParser
    reqer_cls = HComicReqer

    def __init__(self, _conf):
        self.reqer = self.reqer_cls(_conf)
        self.parser = self.__class__.parser

    @classmethod
    def preview_client_config(cls, **context):
        return {"headers": cls.headers}

    @classmethod
    def preview_transport_config(cls) -> dict:
        return {"verify": False}
