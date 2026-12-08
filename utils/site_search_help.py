# -*- coding: utf-8 -*-
from __future__ import annotations

from dataclasses import dataclass

from variables import SPIDERS, Spider


@dataclass(frozen=True, slots=True)
class SyntaxExample:
    syntax: str
    desc: str


_SITE_HELP: dict[str, tuple[SyntaxExample, ...]] = {
    "ehentai": (
        SyntaxExample("language:chinese", "仅筛选中文画廊"),
        SyntaxExample("female:stockings -ai_generated", "包含标签并排除 AI 生成"),
        SyntaxExample('parody:original "full color"', "短语精确匹配全彩原创"),
        SyntaxExample("artist:example_name", "按画师精确检索"),
        SyntaxExample("uploader:example_user", "按上传者检索"),
    ),
    "hitomi": (
        SyntaxExample("index-chinese", "浏览全站最新中文索引"),
        SyntaxExample("popular/week-all", "查看本周全站热门榜单"),
        SyntaxExample("tag/female:glasses-chinese", "按女性标签筛选中文画廊"),
        SyntaxExample("type/doujinshi-all", "限定同人志分类浏览"),
        SyntaxExample("language/chinese-all", "按中文语言通道检索"),
    ),
    "nhentai": (
        SyntaxExample("language:chinese", "仅看中文翻译本"),
        SyntaxExample("tag:full_color -tag:netorare", "组合包含与负向排除标签"),
        SyntaxExample('artist:"example name"', "含空格画师名精确检索"),
        SyntaxExample("pages:>30", "限定页数大于 30 页"),
        SyntaxExample("parody:original", "筛选原创分类"),
    ),
    "jm": (
        SyntaxExample("350234", "直接输入 JM 车牌号定位"),
        SyntaxExample("C108", "按漫展届次或关键词搜索"),
        SyntaxExample("汉化", "按汉化或题材关键词检索"),
        SyntaxExample("更新周", "查看本周最新更新榜单"),
        SyntaxExample("收藏月", "查看本月高收藏榜单"),
    ),
    "wnacg": (
        SyntaxExample("汉化", "筛选汉化本子"),
        SyntaxExample("C108", "检索指定漫展新刊"),
        SyntaxExample("全彩", "按全彩关键词筛选"),
        SyntaxExample("单行本", "按单行本分类关键词筛选"),
        SyntaxExample("更新", "浏览最新更新列表"),
    ),
    "manga_copy": (
        SyntaxExample("更新", "浏览拷贝漫画最新更新"),
        SyntaxExample("排名周", "查看本周热门排行"),
        SyntaxExample("排名月", "查看本月热门排行"),
        SyntaxExample("校园", "按题材关键词搜索"),
        SyntaxExample("奇幻", "按分类/标题关键词搜索"),
    ),
    "mangadex": (
        SyntaxExample("更新", "查看近期更新漫画"),
        SyntaxExample("romance", "按英文标题或题材搜索"),
        SyntaxExample("isekai", "按异世界题材关键词搜索"),
    ),
    "default": (
        SyntaxExample("更新", "查看站点最新更新列表"),
        SyntaxExample("首页", "浏览站点首页推荐漫画"),
        SyntaxExample("异世界", "按漫画标题或题材关键词搜索"),
        SyntaxExample("恋爱", "按分类或作品关键词检索"),
    ),
}

_ALIASES: dict[str, str] = {
    "kaobei": "manga_copy",
    "copymanga": "manga_copy",
    "eh": "ehentai",
    "exhentai": "ehentai",
    "nh": "nhentai",
}


def resolve_site_help_key(site: int | str | None) -> str:
    if isinstance(site, Spider):
        name = site.spider_name
    elif isinstance(site, int):
        name = SPIDERS.get(site, "")
    else:
        name = str(site or "").strip().lower()
    name = _ALIASES.get(name, name)
    return name if name in _SITE_HELP else "default"


def get_site_search_help(site: int | str | None) -> list[SyntaxExample]:
    return list(_SITE_HELP[resolve_site_help_key(site)])
