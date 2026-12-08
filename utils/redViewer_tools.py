#!/usr/bin/python
# -*- coding: utf-8 -*-
import html
import os
import typing as t
import pathlib
import re
from abc import ABC, abstractmethod
from dataclasses import dataclass, field

from utils import conf
from utils.chore import set_author_ahead
from utils.config.rule import CgsRuleMgr
from utils.core import sanitize_for_path
from utils.path_guard import sanitize_segment
from utils.sql import BookMeta, SqlrV

expect_dir_regex = re.compile(r"^_")
accpect_dir = lambda _: not bool(expect_dir_regex.search(_))
uuid_suffix_regex = re.compile(r'\[([a-f0-9]{32})\]$')
_MEDIA_EXTENSIONS = frozenset({".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp", ".avif", ".tiff", ".tif", ".cbz"})
_COMICINFO_SERIES_RE = re.compile(r"<Series>\s*(.*?)\s*</Series>", re.DOTALL)
_COMICINFO_NUMBER_RE = re.compile(r"<Number>\s*(.*?)\s*</Number>", re.DOTALL)
_LEAD_EVENT_PAREN_RE = re.compile(r"^\(.*?\)")
record_file = conf.sv_path.joinpath("web_handle/record.txt")


def strip_uuid(name: str) -> str:
    """书籍/章节目录名去掉下载器附加的 `[32位hex]` 标记"""
    return uuid_suffix_regex.sub('', str(name or '')).strip()


# 前置 `[...]` / `(...)` 头段；内容可含内嵌括号，止于第一个闭合括号。
_lead_bracket_regex = re.compile(r'^[\[(]([^\[\]]+)[\])]')
# 头段内部括号：约定 `[社团 (作者)]` 括号内是作者，多括号时最后一个才是作者（社团名可带 `(仮)`）。
_inner_paren_regex = re.compile(r'[（(]\s*([^）)]+?)\s*[）)]')
# 头段出现这些标记时不是作者（平台/更新源/翻译前缀）。
_artist_meta_regex = re.compile(r'(?i)fanbox|fantia|pixiv|patreon|gumroad|翻译|翻譯|翻訳|漢化|汉化|chinese|中文')
# 同人活动/展会/同人志分类标签，不可当作作者名。
_event_tag_regex = re.compile(
    r'^(?:c\d{2,3}|comitia\s*\d*|例大祭\d*|ff\d+|sc\d+|红楼梦|紅楼夢|'
    r'サンクリ|comic1(?:☆\d+)?|コミックマーケット\d*|同人誌|同人志)$',
    re.IGNORECASE,
)
# 多作者分隔符。
_author_split_regex = re.compile(r'[|&/／、,]')


def _is_non_artist_token(token: str) -> bool:
    cleaned = str(token or '').strip()
    if not cleaned or cleaned == '-':
        return True
    return bool(_artist_meta_regex.search(cleaned) or _event_tag_regex.fullmatch(cleaned))
# 末段 "(汉化组)" / "[汉化组]"，含常见 group/teams 变体。
_group_suffix_regex = re.compile(
    r'[\[\(]\s*(?P<group>[^\]\)]*(?:group|team|汉化|工房|社|組|组合)[^\]\)]*)\s*[\]\)]\s*$',
    re.IGNORECASE,
)
# 系列名去编号：去末尾卷号/章号（"第3卷" / "3話" / "1-5話"）、C 型尾号括号与中英卷标记。
_volume_suffix_regex = re.compile(
    r'\s*(?:第\s*[\d一二三四五六七八九十百]+\s*(?:-\s*\d+\s*)?[卷話话話章回]|[\d一二三四五六七八九十百]+\s*(?:-\s*\d+\s*)?[卷話话話章回]|[（(]\s*[Cc]\s*\d+\s*[)）]|[vV]ol\.?\s*\d+|[cC]h(?:apter)?\.?\s*\d+)\s*$'
)


def extractPoint(name: str, point: str = 'name'):
    """从下载目录名提取检索锚点。

    point:
      - ``artist``  → 头段 `[社团 (作者)]` 取括号内作者，`[作者]` 取整段；
        多作者（``|``/``&``/``/`` 分隔）取第一个。
      - ``group``   → 末尾 `[汉化组]` 段。
      - ``name``    → 系列去编号名：剥前后括号段与卷/章号尾巴。
      - ``raw``     → 原名（strip_uuid 后）。
    """
    text = strip_uuid(name)
    if point == 'raw':
        return text
    if point == 'group':
        match = _group_suffix_regex.search(text)
        return match.group('group').strip() if match else ''
    if point == 'artist':
        normalized = set_author_ahead(text)
        # 优先扫描 `[...]` 方括号作者标签，避免前置 `(C108)` 等展会标签误命中为作者。
        for match in re.finditer(r'\[([^\[\]]+)\]', normalized):
            head_content = match.group(1).strip()
            if _is_non_artist_token(head_content):
                continue
            parens = _inner_paren_regex.findall(head_content)
            artist = (parens[-1] if parens else head_content).strip()
            if _is_non_artist_token(artist):
                continue
            first_artist = _author_split_regex.split(artist)[0].strip()
            if not _is_non_artist_token(first_artist):
                return first_artist
        head = normalized
        # 无 `[...]` 作者标签时，再检查前置 `(...)` 头段，跳过展会/元信息前缀。
        for _ in range(3):
            match = re.match(r'^[\[(]([^()\[\]]+)[\])]', head)
            if not match:
                return ''
            head_content = match.group(1).strip()
            if not _is_non_artist_token(head_content):
                first_artist = _author_split_regex.split(head_content)[0].strip()
                if not _is_non_artist_token(first_artist):
                    return first_artist
            head = head[match.end():].lstrip()
        return ''
    # point == 'name'：循环剥尾部（组名/卷号可交错出现，如 "(汉化组) 第3卷"）。
    body = _lead_bracket_regex.sub('', text, count=1)
    for _ in range(3):
        stripped = _group_suffix_regex.sub('', body)
        stripped = _volume_suffix_regex.sub('', stripped)
        if stripped == body:
            break
        body = stripped
    return body.strip(' -_·～~') or text


# 作者名里不该出现的分隔符：DB 里的多作者（逗号/顿号/竖线拼接）取首作者。
_meta_author_split_regex = re.compile(r'[,，、|&/／]')


def _first_author(raw: str) -> str:
    """DB 作者取首作者，只按显式分隔符切。"""
    return _meta_author_split_regex.split(raw.strip())[0].strip()


def resolveAnchor(book_name: str, point: str, meta: "BookMeta | dict | None",
                  series_hint: str | None = None) -> str:
    """按 DB → 挖掘词表 → 文件名 解析检索锚点。"""
    def _meta_val(key: str):
        if meta is None:
            return None
        return meta.get(key) if isinstance(meta, dict) else getattr(meta, key, None)

    if point == 'artist':
        for key in ('artist', 'author'):
            raw = str(_meta_val(key) or '').strip()
            if raw and raw != '-':
                return _first_author(raw)
        return extractPoint(book_name, 'artist')
    if point == 'group':
        raw_group = str(_meta_val('group') or '').strip()
        if raw_group and raw_group != '-':
            return raw_group
        return extractPoint(book_name, 'group')
    if point == 'series':
        raw_series = str(_meta_val('series') or '').strip()
        if raw_series and raw_series != '-':
            return raw_series
        tags = _meta_val('tags')
        if tags:
            first_tag = str(tags[0] or '').strip()
            if first_tag:
                return first_tag
        return series_hint or extractPoint(book_name, 'name')
    return extractPoint(book_name, point)


# 头段之后的括号里，这些是活动/杂志/元信息，不是系列。
_series_exclude_regex = re.compile(
    r'(?i)^(?:C\d+|COMITIA|コミティア|こみトレ|例大祭|FF\d+|COMIC\s|コミック|COMIC1?|WEEKLY|月刊|Young|'
    r'二次元コミックマガジン|アナンガ・ランガ|永遠娘|decensored|uncensored|DL版|英語|中国語|日本語|中文|'
    r'chinese|english|webp|サンプル|完結|前編|後編|更新中|進行中|再临?|Patreon|Fanbox|'
    r'.*翻訳|.*翻译|.*漢化|.*汉化|.*個人|.*个人|.*上色)'
)


def analyzeSeries(books, min_freq=2, prior=None):
    """批量判断书名的系列类目。

    结构解析与 extractPoint 同源：头段 `[社团 (作者)]` 内括号进作者集；头段后的
    非活动/杂志/元信息且不在作者集的括号 = 系列候选。两遍算法：先统计候选词频
    （NFKC 归一做变体合并，如 `Fate／Grand Order` ↔ `Fate/Grand Order`），词频
    >= min_freq 判为已知系列；再逐名取第一个命中已知集的括号，无则 None（词频
    过滤掉角色名/单次噪声）。prior 为历史缓存词表 {归一键: 原词}，合并进已知集
    使积累的系列不因书删减而丢失。

    返回 (series_map, known_series)：
      series_map    {原名: 系列名或 None}
      known_series  {归一键: 原词}，可缓存复用
    """
    import unicodedata
    from collections import Counter

    def norm_key(token):
        return unicodedata.normalize('NFKC', token).strip().lower()

    artist_vocab = set()
    name_parens = {}   # raw -> 头段后的合法系列候选列表
    for raw in books:
        text = strip_uuid(raw)
        head = _lead_bracket_regex.match(text)
        pos = head.end() if head else 0
        if head:
            artist_vocab.update(norm_key(p) for p in _inner_paren_regex.findall(head.group(1)))
        tokens = []
        for m in _inner_paren_regex.finditer(text, pos):
            token = m.group(1).strip()
            if _series_exclude_regex.match(token) or norm_key(token) in artist_vocab:
                continue
            tokens.append(token)
        name_parens[raw] = tokens

    freq = Counter(norm_key(t) for tokens in name_parens.values() for t in tokens)
    known = dict(prior) if prior else {}
    for raw, tokens in name_parens.items():
        for t in tokens:
            key = norm_key(t)
            # 首个出现形态作展示词；prior 已有的键不覆盖（跨会话形态稳定）。
            if freq[key] >= min_freq and key not in known:
                known[key] = t
    series_map = {}
    for raw, tokens in name_parens.items():
        for t in tokens:
            if norm_key(t) in known:
                series_map[raw] = known[norm_key(t)]
                break
        else:
            series_map[raw] = None
    return series_map, known


# 系列词表缓存：analyzeSeries 挖掘结果落盘，跨会话复用并持续积累（自进化）。
_series_vocab_file = conf.sv_path.joinpath("web_handle/rv_vocab.json")
_import_time_series_vocab_file = _series_vocab_file


def _resolve_series_vocab_file(sv_path: pathlib.Path | None = None) -> pathlib.Path:
    if _series_vocab_file != _import_time_series_vocab_file:
        return pathlib.Path(_series_vocab_file)
    root = pathlib.Path(sv_path) if sv_path is not None else pathlib.Path(conf.sv_path)
    return root.joinpath("web_handle/rv_vocab.json")


def mineSeries(books, min_freq=2, *, sv_path: pathlib.Path | None = None) -> dict:
    """analyzeSeries + 词表缓存合并落盘，返回 {原名: 系列名或 None}。

    缓存损坏/缺失按无缓存处理（词表是可再生的派生数据）。
    """
    import json
    vocab_file = _resolve_series_vocab_file(sv_path)
    cached = {}
    if vocab_file.exists():
        # 缓存是可再生的派生数据，损坏按无缓存处理（下次挖掘重写）。
        try:
            cached = json.loads(vocab_file.read_text(encoding='utf-8'))
        except json.JSONDecodeError:
            cached = {}
    series_map, known = analyzeSeries(books, min_freq=min_freq, prior=cached)
    if known != cached:
        vocab_file.parent.mkdir(parents=True, exist_ok=True)
        vocab_file.write_text(
            json.dumps(known, ensure_ascii=False, sort_keys=True), encoding='utf-8')
    return series_map


@dataclass(frozen=True)
class DirEntryInfo:
    """`os.DirEntry` 仅在 scandir 迭代期间有效,这里只保留后续需要的字段"""
    name: str
    is_dir: bool
    is_file: bool


@dataclass(frozen=True)
class ScanContext:
    root: pathlib.Path
    mode: int | None
    rule: str

    @classmethod
    def capture(cls, _conf, mode: int | None):
        """完整捕获（含读 .cgsRule.json 的一次 stat）：扫描启动 / 扫描收尾路径使用。"""
        return cls(pathlib.Path(_conf.sv_path), mode, CgsRuleMgr.get_download_handle(_conf))

    @classmethod
    def capture_cached(cls, _conf, mode: int | None):
        """无文件系统访问的捕获：库根 + ero 模式变化可判，规则读上次解析值。

        GUI 开窗路径用它——机械盘冷起转时单次 stat 就能把主线程拖出可感停顿。
        """
        return cls(pathlib.Path(_conf.sv_path), mode, CgsRuleMgr.cached_download_handle(_conf))


@dataclass(frozen=True)
class ScanEntry:
    local_path: pathlib.Path
    relative_path: pathlib.Path
    mode: int
    kind: t.Literal["dir", "cbz"]
    book: str
    ep: str | None


@dataclass(frozen=True)
class ScanSnapshot:
    root: pathlib.Path
    mode: int | None
    rule: str
    entries: tuple[ScanEntry, ...]


@dataclass
class BookShow:
    name: str
    show_max: str = ""
    dl_max: str = ""
    artist: str = ""   # metainfos 标注作者；空则由 GUI 侧 extractPoint 兜底

    @property
    def show(self):
        return f"🔖matched-record「{self.name}」\treaded: 【{self.show_max}】\tdownloaded: 【{self.dl_max}】"


@dataclass(frozen=True)
class ShowIndex:
    """rv 表数据源（不可变）：书表 + 锚点映射，全部在后台线程产出，GUI 线程只消费。

    ``context`` 是产出时的扫描上下文：库根 / ero 模式 / 规则任一变化都必须丢弃整份结果，
    否则会把上一套库的行填进当前站点。
    """
    context: ScanContext
    books: dict[str, BookShow]
    artist_map: dict[str, str]
    series_map: dict[str, str | None]
    meta_map: dict[str, BookMeta] = field(default_factory=dict)


class Handler:
    def __init__(self, ero=None, *, scan_context: ScanContext | None = None):
        self.ero = ero if scan_context is None else scan_context.mode
        self.scan_context = scan_context
        self.strategy = None
        self.snapshot: ScanSnapshot | None = None

    def sql(self, *, read_only: bool = False):
        sql = SqlrV(self.ero, read_only=read_only)
        if self.scan_context is not None:
            sql.db = self.scan_context.root / "rV.db"
        return sql

    def scan(self, _conf, init: bool = False) -> int:
        context = self.scan_context or ScanContext.capture(_conf, self.ero)
        self.strategy = ScanStrategyFactory.create(context.rule)
        entries = self._scan_filesystem(context.root)
        # relative_path 必须是相对库根：ScanEntry.relative_path 在本子侧相对 `_本子`，
        # 前缀已丢失，直接复用会让 webdav_uploads 的历史全部匹配不上。
        fs_episodes = {
            (entry.book, entry.ep, entry.mode, self._root_relative(entry.local_path, context.root))
            for entry in entries
        }

        database = self.sql()
        database.db = context.root / "rV.db"
        root_resolved = context.root.resolve()
        with database as sql:
            conds = ["exist = 1", "relative_path IS NOT NULL"]
            params: list = []
            if sql.ero is not None:
                conds.append("ero = ?")
                params.append(sql.ero)
            sql.cursor.execute(
                f"SELECT book, ep, ero, relative_path FROM `{sql.eps_tb}` WHERE {' AND '.join(conds)};",
                params,
            )
            preserved = sql.cursor.fetchall()
            fs_keys = {(b, e or "", m) for b, e, m, _ in fs_episodes}
            for book, ep, row_ero, rel_path in preserved:
                if (book, ep or "", row_ero) in fs_keys or not rel_path:
                    continue
                candidate = (context.root / rel_path).resolve()
                if candidate.is_relative_to(root_resolved) and candidate.exists():
                    fs_episodes.add((book, ep or None, row_ero, rel_path))
                    fs_keys.add((book, ep or "", row_ero))
            if init:
                sql.reset_exist()
            sql.sync_episodes(fs_episodes)

        self.snapshot = ScanSnapshot(context.root, context.mode, context.rule, entries)
        return len({(book, ep, mode) for book, ep, mode, _ in fs_episodes})

    @staticmethod
    def _root_relative(local_path: pathlib.Path, root: pathlib.Path) -> str:
        try:
            return local_path.relative_to(root).as_posix()
        except ValueError:
            # 库根之外（不该发生）：退回绝对 posix，让读取侧按无效路径丢弃而不是编造相对路径。
            return local_path.as_posix()

    def _scan_filesystem(self, sv_path: pathlib.Path) -> tuple[ScanEntry, ...]:
        entries = []
        roots = self._list_entries(sv_path)
        if self.ero != 1:
            entries.extend(self._scan_normal_comics(sv_path, roots))
        if self.ero != 0:
            for root in roots:
                if root.is_dir and root.name in ("_本子", "_Doujinshi"):
                    entries.extend(self._scan_ero_books(sv_path / root.name))
        return tuple(entries)

    def _known_library_subdirs(self) -> set[str]:
        from utils.subscription.library import LocalLibraryStore
        from variables import SPIDERS

        store = LocalLibraryStore()
        out: set[str] = set()
        for site_index in SPIDERS:
            pkl_path = store._repo.path_for(int(site_index))
            if pkl_path is None or not pkl_path.exists():
                continue
            for book in store.load(int(site_index)):
                raw = str(getattr(book, "sub_dir", "") or "").strip()
                if not raw:
                    continue
                first = re.split(r"[\\/]+", raw)[0].strip()
                if first:
                    out.add(first)
                    out.add(sanitize_segment(first, is_file=False))
        return out

    def _scan_normal_comics(self, sv_path: pathlib.Path, roots: list[DirEntryInfo]):
        for d in roots:
            if not d.is_dir or not accpect_dir(d.name):
                continue
            d_path = sv_path / d.name
            children = self._list_entries(d_path)
            if isinstance(self.strategy, CbzStrategy):
                direct_eps = [ep for ep in children if self.strategy.should_scan_as_episode(ep)]
                if direct_eps:
                    for episode in direct_eps:
                        relative = pathlib.Path(d.name, episode.name)
                        yield ScanEntry(
                            sv_path / relative, relative, 0, "cbz",
                            d.name, self.strategy.get_episode_name(episode),
                        )
                    continue
                for book_dir in children:
                    if not book_dir.is_dir or not accpect_dir(book_dir.name):
                        continue
                    for episode in self._list_entries(d_path / book_dir.name):
                        if self.strategy.should_scan_as_episode(episode):
                            relative = pathlib.Path(d.name, book_dir.name, episode.name)
                            yield ScanEntry(
                                sv_path / relative, relative, 0, "cbz",
                                book_dir.name, self.strategy.get_episode_name(episode),
                            )
                continue

            dir_children = [c for c in children if self.strategy.should_scan_as_episode(c)]
            if not dir_children:
                continue
            child_infos: list[tuple[DirEntryInfo, bool, list[DirEntryInfo]]] = []
            for child in dir_children:
                child_path = d_path / child.name
                grandchildren = self._list_entries(child_path) if child.is_dir else []
                has_media = any(
                    gc.is_file and pathlib.Path(gc.name).suffix.lower() in _MEDIA_EXTENSIONS
                    for gc in grandchildren
                )
                grand_eps = [
                    gc for gc in grandchildren
                    if self.strategy.should_scan_as_episode(gc) and (not gc.is_dir or accpect_dir(gc.name))
                ]
                child_infos.append((child, has_media, grand_eps))

            is_subdir_container = (
                not any(has_media for _, has_media, _ in child_infos)
                and any(grand_eps for _, _, grand_eps in child_infos)
            )
            if is_subdir_container:
                for book_dir, _, grand_eps in child_infos:
                    if not accpect_dir(book_dir.name):
                        continue
                    for episode in grand_eps:
                        relative = pathlib.Path(d.name, book_dir.name, episode.name)
                        yield ScanEntry(
                            sv_path / relative, relative, 0, "dir" if episode.is_dir else "cbz",
                            book_dir.name, self.strategy.get_episode_name(episode),
                        )
            else:
                for episode, _, _ in child_infos:
                    relative = pathlib.Path(d.name, episode.name)
                    yield ScanEntry(
                        sv_path / relative, relative, 0, "dir" if episode.is_dir else "cbz",
                        d.name, self.strategy.get_episode_name(episode),
                    )

    @staticmethod
    def _normalize_series_candidates(raw_series: str) -> set[str]:
        unescaped = strip_uuid(html.unescape(raw_series).strip())
        if not unescaped:
            return set()
        candidates: set[str] = {unescaped}
        for base in (unescaped, sanitize_for_path(unescaped)):
            cleaned = strip_uuid(base)
            ahead = set_author_ahead(cleaned)
            no_event_ahead = _LEAD_EVENT_PAREN_RE.sub("", ahead).strip()
            no_event_cleaned = _LEAD_EVENT_PAREN_RE.sub("", cleaned).strip()
            for item in (cleaned, ahead, no_event_ahead, no_event_cleaned):
                if item:
                    candidates.add(item)
                    candidates.add(sanitize_segment(item, is_file=False))
        return {item for item in candidates if item}

    @staticmethod
    def _comicinfo_indicates_subdir(child_dir: pathlib.Path, parent_name: str) -> bool | None:
        ci_path = child_dir / "ComicInfo.xml"
        if not ci_path.is_file():
            return None
        try:
            text = ci_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return None
        m_num = _COMICINFO_NUMBER_RE.search(text)
        if m_num and html.unescape(m_num.group(1)).strip():
            return False
        m_series = _COMICINFO_SERIES_RE.search(text)
        if m_series:
            raw_series = m_series.group(1).strip()
            if raw_series:
                series_candidates = Handler._normalize_series_candidates(raw_series)
                parent_keys = Handler._normalize_series_candidates(parent_name)
                child_raw = strip_uuid(child_dir.name)
                child_keys = {child_raw, sanitize_segment(child_raw, is_file=False)} - {""}
                if series_candidates & parent_keys:
                    return False
                if series_candidates & child_keys:
                    return True
        return None

    def _scan_ero_books(self, ero_folder: pathlib.Path, *, _rel_prefix: pathlib.Path | None = None, _depth: int = 0):
        prefix = _rel_prefix or pathlib.Path()
        known_subdirs: set[str] | None = None
        for entry in self._list_entries(ero_folder):
            entry_path = ero_folder / entry.name
            if entry.is_dir and accpect_dir(entry.name):
                book_name = strip_uuid(entry.name)
                children = self._list_entries(entry_path)
                if isinstance(self.strategy, CbzStrategy):
                    episodes = [ep for ep in children if self.strategy.should_scan_as_episode(ep)]
                    if episodes:
                        for episode in episodes:
                            episode_alias = strip_uuid(self.strategy.get_episode_name(episode))
                            relative = prefix / entry.name / episode.name
                            yield ScanEntry(entry_path / episode.name, relative, 1, "cbz",
                                book_name, None if episode_alias == book_name else episode_alias)
                        continue
                    if _depth == 0:
                        child_dirs = [c for c in children if c.is_dir and accpect_dir(c.name)]
                        has_nested_cbz = any(
                            self.strategy.should_scan_as_episode(gc)
                            or (gc.is_dir and any(self.strategy.should_scan_as_episode(ggc) for ggc in self._list_entries(entry_path / c.name / gc.name)))
                            for c in child_dirs
                            for gc in self._list_entries(entry_path / c.name)
                        )
                        if has_nested_cbz:
                            yield from self._scan_ero_books(entry_path, _rel_prefix=prefix / entry.name, _depth=1)
                            continue
                    yield ScanEntry(entry_path, prefix / entry.name, 1, "dir", book_name, None)
                    continue

                # FolderStrategy
                has_direct_media = any(
                    c.is_file and pathlib.Path(c.name).suffix.lower() in _MEDIA_EXTENSIONS
                    for c in children
                )
                episodes = [ep for ep in children if self.strategy.should_scan_as_episode(ep) and accpect_dir(ep.name)]
                if has_direct_media or not episodes:
                    yield ScanEntry(entry_path, prefix / entry.name, 1, "dir", book_name, None)
                    continue

                if _depth == 0:
                    has_nested_book_dirs = False
                    ci_hints: list[bool | None] = []
                    for ep in episodes:
                        ep_children = self._list_entries(entry_path / ep.name)
                        ep_has_media = any(
                            gc.is_file and pathlib.Path(gc.name).suffix.lower() in _MEDIA_EXTENSIONS
                            for gc in ep_children
                        )
                        ep_subdirs = [gc for gc in ep_children if gc.is_dir and accpect_dir(gc.name)]
                        if not ep_has_media and ep_subdirs:
                            has_nested_book_dirs = True
                            break
                        ci_hints.append(self._comicinfo_indicates_subdir(entry_path / ep.name, entry.name))
                    if has_nested_book_dirs:
                        is_subdir = True
                    elif any(hint is False for hint in ci_hints):
                        is_subdir = False
                    elif any(hint is True for hint in ci_hints):
                        is_subdir = True
                    else:
                        if known_subdirs is None:
                            known_subdirs = self._known_library_subdirs()
                        is_subdir = entry.name in known_subdirs or book_name in known_subdirs
                    if is_subdir:
                        yield from self._scan_ero_books(entry_path, _rel_prefix=prefix / entry.name, _depth=1)
                        continue

                for episode in episodes:
                    episode_alias = strip_uuid(self.strategy.get_episode_name(episode))
                    relative = prefix / entry.name / episode.name
                    yield ScanEntry(entry_path / episode.name, relative, 1, "dir" if episode.is_dir else "cbz",
                        book_name, None if episode_alias == book_name else episode_alias)
            elif self.strategy.should_scan_as_episode(entry):
                yield ScanEntry(entry_path, prefix / entry.name, 1, "dir" if entry.is_dir else "cbz",
                    strip_uuid(self.strategy.get_episode_name(entry)), None)

    def _list_entries(self, root: pathlib.Path) -> list[DirEntryInfo]:
        try:
            with os.scandir(root) as entries:
                return [DirEntryInfo(entry.name, entry.is_dir(), entry.is_file()) for entry in entries]
        except FileNotFoundError:
            return []

    def read_library(self) -> list:
        """episodes 表的纯 sqlite 书库读取（R-4）：零文件系统访问。

        返回 `[(book, ep, relative_path, exist), ...]`。rV.db 不存在时返回空表，
        不为了读而创建文件——建库是扫描/下载的职责。
        """
        database = self.sql(read_only=True)
        if not database.db.exists():
            return []
        with database as sql:
            return sql.get_library_entries()

    def show_max(self, meta_index: dict[str, BookMeta] | None = None) -> t.Dict[str, BookShow]:
        """读 episodes 的最大章节；meta_index 可外部传入以复用一次读库。"""
        database = self.sql(read_only=True)
        if not database.db.exists():
            return {}
        sec_regex = re.compile(r'.*?(\d+\.?\d*)')

        with database as sql:
            all_episodes = sql.get_episodes()
            if meta_index is None:
                meta_index = sql.get_meta_index()

        show_map_raw = {}  # 已读记录(rv_handle 非空)
        dl_map_raw = {}    # 已下载记录(exist=1)

        for book, ep, exist, rv_handle, _ in all_episodes:
            if rv_handle:
                if book not in show_map_raw:
                    show_map_raw[book] = []
                show_map_raw[book].append(ep)
            if exist:
                if book not in dl_map_raw:
                    dl_map_raw[book] = []
                dl_map_raw[book].append(ep)

        def _get_max_sections(raw_map):
            """提取每本书的最大章节"""
            processed_map = {}
            for book, sections in raw_map.items():
                if not sections:
                    continue
                processed_map[book] = max(sections, key=lambda x: float(sec_regex.search(x).group(1)) if sec_regex.search(x) else 0)
            return processed_map

        show_map = _get_max_sections(show_map_raw)
        dl_map = _get_max_sections(dl_map_raw)

        all_books = show_map.keys() | dl_map.keys()
        result = {}
        for book in all_books:
            # metainfos.book 是 set_author_ahead 改写形式，两种形态都试。
            meta = meta_index.get(book) or meta_index.get(set_author_ahead(book))
            result[book] = BookShow(name=book, show_max=show_map.get(book, ""),
                                    dl_max=dl_map.get(book, ""), artist=meta.artist if meta else "")
        return result

    def delete_record(self, bn):
        database = self.sql()
        if not database.db.exists():
            return
        with database as sql:
            sql.delete_episodes(bn)

    def build_show_index(self) -> ShowIndex:
        """后台线程产出 rv 表数据源：sqlite 读取 + 系列锚点挖掘 + 作者映射。

        库根 / ero 模式在产出时捕获进 ``ShowIndex.context``，GUI 线程消费前必须比对，
        失配即丢弃。`mineSeries` 会读写 `rv_vocab.json`，同样只在后台线程执行。
        """
        context = self.scan_context or ScanContext.capture(conf, self.ero)
        handler = self if self.scan_context is not None else Handler(scan_context=context)
        meta_index = handler.sql_meta_index()
        books = handler.show_max(meta_index)
        return ShowIndex(
            context=context,
            books=books,
            artist_map={book.name: book.artist for book in books.values() if book.artist},
            series_map=mineSeries(list(books.keys()), sv_path=context.root) if books else {},
            meta_map=meta_index,
        )

    def sql_meta_index(self) -> dict[str, BookMeta]:
        """一次读出 metainfos 检索字段；库不存在返回空表且不建库。"""
        database = self.sql(read_only=True)
        if not database.db.exists():
            return {}
        with database as sql:
            return sql.get_meta_index()


# Strategy
class ScanStrategy(ABC):
    @abstractmethod
    def should_scan_as_episode(self, item: DirEntryInfo) -> bool:
        pass

    @abstractmethod
    def get_episode_name(self, item: DirEntryInfo) -> str:
        pass


class FolderStrategy(ScanStrategy):
    def should_scan_as_episode(self, item: DirEntryInfo) -> bool:
        return item.is_dir

    def get_episode_name(self, item: DirEntryInfo) -> str:
        return item.name


class CbzStrategy(ScanStrategy):
    def should_scan_as_episode(self, item: DirEntryInfo) -> bool:
        return item.is_file and item.name.lower().endswith('.cbz')

    def get_episode_name(self, item: DirEntryInfo) -> str:
        return item.name[:-4]


class ScanStrategyFactory:
    _strategies = {"-": FolderStrategy, ".cbz": CbzStrategy}

    @classmethod
    def create(cls, downloaded_handle: str) -> ScanStrategy:
        return cls._strategies.get(downloaded_handle, FolderStrategy)()
