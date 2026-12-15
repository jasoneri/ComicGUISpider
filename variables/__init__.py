#!/usr/bin/python
# -*- coding: utf-8 -*-
from collections.abc import Mapping
from enum import IntEnum


class _LiveMapping(Mapping):
    """Read-only mapping that re-evaluates translations on each lookup."""

    def __init__(self, builder):
        self._builder = builder

    def __getitem__(self, key):
        return self._builder()[key]

    def __iter__(self):
        return iter(self._builder())

    def __len__(self):
        return len(self._builder())

VER = "v2.14.0-beta.2"

LANG = {
    "en_US": "English",
    "zh_CN": "简体中文"
}

class Spider(IntEnum):
    MANGA_COPY = 1   # 🇨🇳
    JM = 2           # 🇨🇳 🔞
    WNACG = 3        # 🇨🇳 🔞
    EHENTAI = 4      # 🌎 🔞
    MANGABZ = 5      # 🇨🇳
    HITOMI = 6       # 🌎 🔞
    H_COMIC = 8      # 🌎 🔞
    NHENTAI = 9     # 🌎 🔞
    JESTFUL = 10      # 🌎
    MANHUAGUI = 11    # 🇨🇳
    DM5 = 12          # 🇨🇳
    COMICABC = 13      # 🇨🇳
    MH1234 = 14        # 🇨🇳
    JCOMIC = 15        # 🌎 🔞
    RUMANHUA = 16      # 🇨🇳
    MANGADEX = 17      # 🌎

    @property
    def spider_name(self): return self.name.lower()

    @classmethod
    def specials(cls):  return frozenset({cls.JM, cls.WNACG, cls.EHENTAI, cls.HITOMI, cls.H_COMIC, cls.NHENTAI, cls.JCOMIC})
    @classmethod
    def mangas(cls):    return frozenset({cls.MANGA_COPY, cls.MANGABZ, cls.JESTFUL, cls.MANHUAGUI, cls.DM5, cls.COMICABC, cls.MH1234, cls.RUMANHUA, cls.MANGADEX})
    @classmethod
    def cn_proxy(cls):  return frozenset({
        cls.WNACG, cls.EHENTAI, cls.HITOMI, cls.H_COMIC, cls.NHENTAI, cls.MANHUAGUI, cls.COMICABC, cls.JCOMIC,
    })
    @classmethod
    def aggr(cls):      return frozenset({cls.JM, cls.WNACG, cls.EHENTAI, cls.H_COMIC, cls.NHENTAI})   # AggrSearchThread._async_run
    @classmethod
    def clip(cls):      return frozenset({cls.JM, cls.WNACG, cls.EHENTAI})                             # ClipTasksThread._async_run


SPIDERS: dict[int, str] = {s.value: s.spider_name for s in Spider}

def _map_spider_values(values_by_spider):
    return {spider.value: values_by_spider[spider] for spider in Spider}

def _label(s: Spider) -> str:  
    """site name show by chooseBox, ⚠️ notice site in Spider.specials will add 🔞(suffix) by MitmMainWindow.apply_translations"""
    match s.spider_name:
        case "manga_copy":
            return f"{s.value}、拷贝漫画"
        case "dm5":
            return f"{s.value}、动漫屋"
        case "comicabc":
            return f"{s.value}、無限動漫"
        case "mh1234":
            return f"{s.value}、漫画1234"
        case "jcomic":
            return f"{s.value}、JComic"
        case "rumanhua":
            return f"{s.value}、如漫画"
        case _:
            return f"{s.value}、{s.spider_name}"

SPIDERS_LABELS = dict(sorted({spider.value: _label(spider) for spider in Spider}.items()))

COOKIES_SUPPORT = {     # only when login required
    'jm': set(),
    'ehentai': {"igneous","ipb_member_id","ipb_pass_hash"},
    'comicabc': set(),
    'nhentai': set(),
    'manhuagui': set(),
    'dm5': set(),
    'mangabz': set(),
}
def get_cookies_placeholder() -> dict[str, str]:
    from utils.i18n import t

    prefix = t("cookies获取方式参考配置说明页此栏目的动图\n需要包含以下字段：\n")
    return {k: f"{prefix}{', '.join(fields)}" for k, fields in COOKIES_SUPPORT.items()}


COOKIES_PLACEHOLDER = _LiveMapping(get_cookies_placeholder)


# only take effect when init (mean value[completer] of conf.yml is null or not exist)
def get_default_completer() -> dict[int, list[str]]:
    from utils.i18n import t

    index_, popular, update = t("首页"), t("热门"), t("更新")
    return dict(sorted(_map_spider_values({
        Spider.MANGA_COPY: ['更新', '排名日', '排名周', '排名月', '排名总'],
        Spider.JM: ['C108', '更新周', '更新月', '点击周', '点击月', '评分周', '评分月', '评论周', '评论月', '收藏周', '收藏月'],
        Spider.WNACG: ['C108', '更新', '汉化'],
        Spider.EHENTAI: [popular, index_, 'C108'],
        Spider.MANGABZ: ['更新', '人气'],
        Spider.HITOMI: ['index-all', 'popular/week-all', 'popular/month-all'],
        Spider.H_COMIC: ['更新'],
        Spider.NHENTAI: [update],
        Spider.JESTFUL: [index_, update],
        Spider.MANHUAGUI: [index_, update],
        Spider.DM5: [update],
        Spider.COMICABC: [index_, update],
        Spider.MH1234: [index_, update],
        Spider.JCOMIC: [index_, update, '隨機', '最近更新'],
        Spider.RUMANHUA: [index_, update],
        Spider.MANGADEX: [index_, update],
    }).items()))


DEFAULT_COMPLETER = _LiveMapping(get_default_completer)
def get_status_tip() -> dict[int, str | None]:
    from utils.i18n import t

    common = t("直接输入关键词搜索 或 预设")
    manga_copy = t('搜索规则补充：排名+日/周/月/总+轻小说/男/女，例如"排名轻小说月"')
    jm = t(r'搜索规则补充：时间维度可选 日/周/月/总，例如"收藏总" Ⅱ. 翻页规则："&page=\d+"')
    wnacg = t(r'翻页规则：搜索是"&p=\d+" 导航页是"-page-\d+" 如不满足请联系开发者')
    hitomi = t('暂时仅支持使用预设 或 `hitomi-tools`生成的词')
    dm5 = t('搜索规则补充：综合榜+周/月/总，默认"周"，榜单可前往官网获取自行查看例如 人气榜')
    return dict(sorted({
        0: None,
        **_map_spider_values({
            Spider.MANGA_COPY: f"manga_copy: {manga_copy}",
            Spider.JM: f"jm: {jm}",
            Spider.WNACG: f"wnacg: {wnacg}",
            Spider.EHENTAI: f"ehentai: {common}",
            Spider.MANGABZ: f"mangabz: {common}",
            Spider.HITOMI: f"hitomi: {hitomi}",
            Spider.H_COMIC: f"h_comic: {common}",
            Spider.NHENTAI: f"nhentai: {common}",
            Spider.JESTFUL: f"jestful: {common}",
            Spider.MANHUAGUI: f"manhuagui: {common}",
            Spider.DM5: f"dm5: {dm5}",
            Spider.COMICABC: f"comicabc: {common}",
            Spider.MH1234: f"mh1234: {common}",
            Spider.JCOMIC: f"jcomic: {common}",
            Spider.RUMANHUA: f"rumanhua: {common}",
            Spider.MANGADEX: f"mangadex: {common}",
        }),
    }.items()))


STATUS_TIP = _LiveMapping(get_status_tip)

PYPI_SOURCE = {
    0: "https://pypi.org/simple",
    1: "https://pypi.tuna.tsinghua.edu.cn/simple/",
    2: "https://mirrors.aliyun.com/pypi/simple/",
    3: "https://repo.huaweicloud.com/repository/pypi/simple/",
}
CGS_DOC = "https://cgs.101114105.xyz"


def cgs_doc_url(path: str = "", *, en_path: str | None = None) -> str:
    from utils.i18n import get_language

    if get_language() != "zh_CN":
        target = en_path if en_path is not None else path
        suffix = f"/{target.lstrip('/')}" if target else "/"
        return f"{CGS_DOC}/en{suffix}"
    return f"{CGS_DOC}{path}"
CGS_DISCORD_SHARE_API = "https://cgs-share.101114105.xyz"
CGS_WORKER_ENDPOINT = "https://cgs-share.101114105.xyz"
CGS_TIMELINE_API = "https://notice.101114105.xyz/v1/boards/cgs"
GITHUB_PRESET_BASE = "https://github.com/jasoneri/ComicGUISpider/releases/download/preset"
CUTIN_LIVE_RELEASE_TAG = "cutin-live"
GITHUB_CUTIN_LIVE_BASE = f"https://github.com/jasoneri/ComicGUISpider/releases/download/{CUTIN_LIVE_RELEASE_TAG}"
ASSETS_FALLBACK = "https://img-cgs.101114105.xyz/file/assets"
CGS_METADATA_CHANNEL_ID = ""
