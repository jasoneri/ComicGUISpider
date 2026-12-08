import typing as t
from dataclasses import dataclass, asdict
from utils import md5, TasksObj
from .registry import Uuid


@dataclass
class InfoMinix:
    def __init__(self, **kw):
        for k, v in {**asdict(self), **kw}.items():
            setattr(self, k, v or getattr(self, k, None))


class BookInfo(InfoMinix):
    """每个网站应产生子类以覆盖source等常用属性
    episodes与pages互斥，有episodes则无pages
    """
    id: str = ""
    idx: int = None
    source: str = ""
    url: str = None		     # 程序内使用的最短路径获取下级信息链接
    preview_url: str = None  # 浏览器能打开的链接
    name: str = None
    artist: str = None
    public_date: str = None
    episodes: list = None
    pages: int = None
    btype: str = None        # booktype
    tags: list = []

    @property
    def is_episode_card(self) -> bool:
        return bool(self.episodes)

    @property
    def children_length(self):
        return len(self.episodes or []) or self.pages

    @property
    def uuid(self):
        return Uuid(self.source)

    @property
    def display_title(self):
        return self.name

    def get_id(self, info):
        self.id = self.uuid.get(info, only_id=True)
        return self
    
    def to_sql(self) -> dict:
        return {
            'book': self.name,
            'artist': self.artist, 'source': self.source, 'preview_url': self.preview_url,
            'public_date': getattr(self, 'public_date', None),
            'tags': self.tags, 'pages': self.pages, 'btype': self.btype,
        }


class Manga(BookInfo):
    episodes: list = []
    img_preview: str = None
    latest_sec: str = None
    render_keys: list = []
    popular: t.Any = None
    datetime_updated: str = None
    last_chapter_name: str = None
    other_names: list = None
    other_name_raw: str = None
    description: str = None
    updated_at: str = None
    views: str = None
    status: str = None

    @property
    def is_episode_card(self) -> bool:
        return True

    @property
    def say(self):
        render_vals = [getattr(self, k, '') for k in self.render_keys]
        return (str(self.idx), *render_vals, chr(12288))


class Ero(BookInfo):
    img_preview: str = None  

    @property
    def say(self):
        return str(self.idx), self.name, chr(12288)

    @property
    def preview_args(self):
        return self.idx, self.img_preview, self.name, self.preview_url

    @property
    def uid(self):
        return f"{self.source}-{self.id}"

    @property
    def u_md5(self):
        return md5(self.uid)

    def id_and_md5(self):
        return self.uid, self.u_md5

    def clip_info(self):
        episodes = []
        for episode in (self.episodes or []):
            episodes.append({"ep": episode.name, "idx": episode.idx, "bid": episode.id})
        return self.idx, self.url, self.img_preview, self.name, \
                self.artist or "-", self.pages, self.tags[:20] if self.tags else [], episodes

    def to_tasks_obj(self):
        if self.pages is None:
            raise ValueError(f"cannot build TasksObj without pages for {self.name!r}")
        tasks_obj = TasksObj(
            self.u_md5, self.name, int(self.pages), self.preview_url, None, self.img_preview, source=self.source
        )
        if getattr(self, "_allow_update_redownload", False):
            tasks_obj._allow_update_redownload = True
        if sub_dir := getattr(self, "sub_dir", None):
            tasks_obj.sub_dir = str(sub_dir)
        if getattr(self, "skip_collection", False):
            tasks_obj.skip_collection = True
        return tasks_obj


class Episode(InfoMinix):
    from_book: t.Union[Ero, Manga] = None
    id: str = None
    idx: int = None
    url: str = None
    name: str = None
    pages: t.Union[str, int] = None
    page_urls: t.Optional[t.List[str]] = None
    
    def id_and_md5(self):
        _uuid = f"{self.from_book.source}-{self.id}" if self.id else \
            f"{self.from_book.source}-{self.from_book.name}-{self.name}"
        uuid_md5 = md5(_uuid)
        return _uuid, uuid_md5

    @property
    def display_title(self):
        return f"{self.from_book.name} - {self.name}"

    def __str__(self):
        return str(self.name)

    def to_tasks_obj(self):
        _, u_md5 = self.id_and_md5()
        if self.pages is None:
            raise ValueError(f"cannot build TasksObj without pages for {self.name!r}")
        tasks_obj = TasksObj(
            u_md5, self.from_book.name, int(self.pages), self.from_book.preview_url, self.name,
            self.from_book.img_preview, source=self.from_book.source,
        )
        if getattr(self, "_allow_update_redownload", False) or getattr(self.from_book, "_allow_update_redownload", False):
            tasks_obj._allow_update_redownload = True
        sub_dir = getattr(self, "sub_dir", None) or getattr(self.from_book, "sub_dir", None)
        if sub_dir:
            tasks_obj.sub_dir = str(sub_dir)
        if getattr(self, "skip_collection", False) or getattr(self.from_book, "skip_collection", False):
            tasks_obj.skip_collection = True
        return tasks_obj
# ---

class KbBookInfo(Manga):
    source = "kaobei"


class MangabzBookInfo(Manga):
    source = "mangabz"

class JestfulBookInfo(Manga):
    source = "jestful"

class ManhuaguiBookInfo(Manga):
    source = "manhuagui"


class Dm5BookInfo(Manga):
    source = "dm5"

class ComicabcBookInfo(Manga):
    source = "comicabc"

class Mh1234BookInfo(Manga):
    source = "mh1234"


class RumanhuaBookInfo(Manga):
    source = "rumanhua"


class MangadexBookInfo(Manga):
    source = "mangadex"

# ---

class JmBookInfo(Ero):
    source = "jm"
    likes: int = None
    has_latest: bool = False
    description: str = None
    updated_at: str = None
    views: str = None
    status: str = None
    other_names: list = None

    @property
    def is_episode_card(self) -> bool:
        return bool(
            self.episodes or self.has_latest or "青年漫" in (self.btype or "")
        )


class WnacgBookInfo(Ero):
    source = "wnacg"


class EhBookInfo(Ero):
    source = "ehentai"
    lang: str = None

    @property
    def say(self):
        return str(self.idx), self.pages, self.name, chr(12288)
    
    def get_group_infos(self) -> dict:
        return {'title': self.name,'section': None,'uuid': self.uid,'uuid_md5': self.u_md5}


class HitomiBookInfo(Ero):
    source = "hitomi"
    lang: str = None
    pics: list = []
    
    @property
    def say(self):
        return str(self.idx), self.lang, self.pages, self.name, chr(12288)


class HComicBookInfo(Ero):
    source = "h_comic"


class JComicBookInfo(Ero):
    source = "jcomic"
    page_links: list = None
    preview_img_src: str = None


class NhentaiBookInfo(Ero):
    source = "nhentai"
    media_id: str = None
    lang: str = None
    english_title: str = None
    japanese_title: str = None
    pretty_title: str = None
    pics: list = []

    @property
    def say(self):
        return str(self.idx), self.lang or "-", self.pages, self.name, chr(12288)
