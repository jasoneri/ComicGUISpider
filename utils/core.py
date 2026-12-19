import json
import re
import threading
import time
import typing as t
import urllib.request
from dataclasses import asdict, dataclass
from pathlib import Path
from urllib.parse import urlparse

from loguru import logger

from variables import ASSETS_FALLBACK, GITHUB_PRESET_BASE
from utils.config import conf_dir

ILLEGAL_FILENAME_RE = re.compile(r'[|:<>?*"\\/]')

#（仅仓库所有者可改，不随源码发版）。describe 末尾追加一行 ``manifest={"<logical>":"<object>",...}``。
PRESET_RELEASE_API = "https://api.github.com/repos/jasoneri/ComicGUISpider/releases/tags/preset"
PRESET_MANIFEST_CACHE_NAME = "preset_manifest.json"
PRESET_MANIFEST_TTL_S = 24 * 3600
PRESET_MANIFEST_TIMEOUT_S = 3.0
# 多行匹配取最后一次出现：describe 是追加式更新，最新 manifest 在末尾。
_MANIFEST_LINE_RE = re.compile(r"^manifest=(\{.*\})\s*$", re.M)

_MANIFEST_CACHE: t.Dict[str, str] = {}
_MANIFEST_LOCK = threading.Lock()


def detect_system_http_proxies() -> list[str]:
    """Return system/env HTTP(S) proxy endpoints as ``host:port`` strings, ignoring SOCKS."""
    found: list[str] = []
    for key in ("https", "http", "all"):
        raw = str(urllib.request.getproxies().get(key) or "").strip()
        if not raw:
            continue
        parsed = urlparse(raw if "://" in raw else f"http://{raw}")
        if parsed.scheme.lower() in ("http", "https") and parsed.netloc and parsed.netloc not in found:
            found.append(parsed.netloc)
    return found


def sanitize_filename(name: str, repl: str = '_') -> str:
    """清理文件名中的非法字符"""
    return ILLEGAL_FILENAME_RE.sub(repl, name).strip() or "unnamed"


def sanitize_for_path(name: str) -> str:
    return ILLEGAL_FILENAME_RE.sub('-', name)


def preset_manifest_map(force_refresh: bool = False) -> t.Dict[str, str]:
    def parse_preset_manifest(body: str) -> t.Dict[str, str]:
        """从 preset release describe 解析 ``manifest={...}`` 行。
        解析不出来的形态一律视作"无兜底映射"，而不是回退到源码常量：真相源只有 describe。
        """
        matches = _MANIFEST_LINE_RE.findall(body or "")
        if not matches:
            return {}
        try:
            payload = json.loads(matches[-1])
        except ValueError:
            logger.warning("[preset] manifest 行不是合法 JSON")
            return {}
        if not isinstance(payload, dict):
            return {}
        return {str(key): str(value) for key, value in payload.items() if isinstance(value, str)}

    def _fetch_preset_manifest() -> t.Dict[str, str]:
        # httpx 故意不在模块顶层导入：`from utils.core import *` 会把它连同 rich/click/
        # pygments/attr/brotli（实测 118 个顶层包）一起压进启动关键路径，冷启动多付秒级磁盘读。
        import httpx

        def _request_kwargs(proxy_host: str | None = None) -> dict:
            from utils import conf, get_httpx_verify
            proxies = [item for item in (getattr(conf, "proxies", None) or []) if item]
            kwargs: dict[str, t.Any] = {"verify": get_httpx_verify(), "trust_env": False}
            chosen = proxy_host or (proxies[0] if proxies else None)
            if chosen:
                kwargs["proxy"] = chosen if "://" in str(chosen) else f"http://{chosen}"
            return kwargs

        def _get(proxy_host: str | None = None):
            response = httpx.get(
                PRESET_RELEASE_API,
                timeout=httpx.Timeout(PRESET_MANIFEST_TIMEOUT_S, connect=min(2.0, PRESET_MANIFEST_TIMEOUT_S)),
                headers={"Accept": "application/vnd.github+json"},
                follow_redirects=True,
                **_request_kwargs(proxy_host),
            )
            response.raise_for_status()
            return response

        try:
            response = _get()
        except Exception as exc:
            from utils import conf
            proxies = [item for item in (getattr(conf, "proxies", None) or []) if item]
            sys_proxies = detect_system_http_proxies() if not proxies else []
            if sys_proxies:
                try:
                    response = _get(sys_proxies[0])
                except Exception as retry_exc:
                    logger.warning(f"[preset] 拉取 release describe 失败: {retry_exc}")
                    return {}
            else:
                logger.warning(f"[preset] 拉取 release describe 失败: {exc}")
                return {}
        return parse_preset_manifest(response.json().get("body", ""))
        
    with _MANIFEST_LOCK:
        if _MANIFEST_CACHE and not force_refresh:
            return dict(_MANIFEST_CACHE)

        cache_path = Path(conf_dir).joinpath(PRESET_MANIFEST_CACHE_NAME)
        mapping: t.Dict[str, str] = {}
        stale = True
        if cache_path.is_file():
            try:
                cached = json.loads(cache_path.read_text(encoding="utf-8"))
                mapping = dict(cached.get("map") or {})
                stale = time.time() - float(cached.get("fetched_at", 0)) > PRESET_MANIFEST_TTL_S
            except (ValueError, OSError, TypeError):
                mapping = {}

        if force_refresh or stale or not mapping:
            fetched = _fetch_preset_manifest()
            if fetched:
                mapping = fetched
                try:
                    from utils.path_guard import atomic_write_text

                    atomic_write_text(
                        cache_path,
                        json.dumps({"fetched_at": time.time(), "map": mapping}, ensure_ascii=False),
                    )
                except OSError as exc:
                    logger.warning(f"[preset] manifest 缓存写入失败: {exc}")
            elif not mapping:
                logger.warning("[preset] 无 manifest 映射可用，本次仅走 GitHub 主源")

        _MANIFEST_CACHE.clear()
        _MANIFEST_CACHE.update(mapping)
        return dict(_MANIFEST_CACHE)


@dataclass(frozen=True)
class ManagedAsset:
    """托管 preset 下载源 (GitHub preset 主源，ImgBed assets 兜底)。"""

    logical_name: str

    @property
    def github_url(self) -> str:
        return f"{GITHUB_PRESET_BASE.rstrip('/')}/{self.logical_name.lstrip('/')}"

    @property
    def fallback_url(self) -> t.Optional[str]:
        object_name = preset_manifest_map().get(self.logical_name.strip())
        if not object_name:
            return None
        return f"{ASSETS_FALLBACK.rstrip('/')}/{object_name.lstrip('/')}"

    @property
    def urls(self) -> t.Tuple[str, ...]:
        """Ordered download URLs: GitHub preset first, ImgBed assets fallback when mapped."""
        urls = [self.github_url]
        fallback_url = self.fallback_url
        if fallback_url:
            urls.append(fallback_url)
        return tuple(urls)

    @property
    def sources(self) -> t.Tuple[t.Dict[str, str], ...]:
        """Ordered (id, url) sources for bootstrap-style failover loops."""
        sources = [{"id": "github", "url": self.github_url}]
        fallback_url = self.fallback_url
        if fallback_url:
            sources.append({"id": "imgbed", "url": fallback_url})
        return tuple(sources)


class State:
    """gui与后端需要共用的一个状态变量时，使用此类；
    由于处于不同进程，需要创建一个对应的Queues做通讯"""
    buffer: dict = None

    def sv_cache(self):
        """take snapshot when sth occur
        run before sent
        """
        try:
            self.buffer = asdict(self)
        except AttributeError:
            ...

    def __eq__(self, other):
        return asdict(self) == other.buffer

    def __setattr__(self, key, value):
        super().__setattr__(key, value)
        if key != 'buffer':
            self.sv_cache()


class Queues:
    @staticmethod
    def send(queue, state: State, wait=False):
        try:
            if wait:
                while not queue.empty():
                    time.sleep(0.01)
            else:
                if not queue.empty():
                    queue.get()
        except Exception as e:
            raise e
        queue.put(state)

    @staticmethod
    def recv(queue) -> t.Optional[State]:
        try:
            if queue.empty():
                return None
            state = queue.get()
            queue.put_nowait(state)
        except Exception as e:
            raise e
        return state

    @staticmethod
    def clear(queue):
        try:
            while True:
                queue.get_nowait()
        except Exception:
            pass


class TasksObj:
    def __init__(self, taskid: str, title: str, tasks_count: int, title_url: str = None,
                 episode_name: str = None, cover_url: str = None, meta_info=None, source: str = None):
        self.taskid = taskid
        self.title = title
        self.tasks_count = tasks_count
        self.title_url = title_url
        self.episode_name = episode_name
        self.cover_url = cover_url
        self.source = source
        self.cover_bytes = None
        self.downloaded = []
        self.meta_info = meta_info
        self.local_path = None
        self.share_payload = None

    @property
    def display_title(self) -> str:
        return f"{self.title} - {self.episode_name}" if self.episode_name else self.title


class TaskObj:
    success: bool = True

    def __init__(self, taskid: str, page: str, url: str = None):
        self.taskid = taskid
        self.page = page
        self.url = url
