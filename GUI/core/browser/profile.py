from __future__ import annotations

from pathlib import Path

import shiboken6
from PySide6.QtCore import QCoreApplication
from PySide6.QtWebEngineCore import QWebEngineProfile

from utils.config import conf_dir


BROWSER_WINDOW_PROFILE_STORAGE_NAME = "cgs-browser-window"
_BROWSER_WINDOW_PROFILE_DIR_NAME = "browser_window_webengine"

# 进程级共享 profile：生产默认路径（base_dir=None）只构造一次，窗口关闭后
# Chromium BrowserContext / SQLite CookieStore / DiskHttpCache 索引保持热态，
# 避免每次重开 BrowserWindow 都关停重开一套 profile 后端。
_shared_profile: QWebEngineProfile | None = None
_shared_profile_owner: QCoreApplication | None = None


def browser_window_profile_paths(*, base_dir: Path | None = None) -> tuple[Path, Path]:
    root_dir = Path(base_dir or conf_dir).joinpath(_BROWSER_WINDOW_PROFILE_DIR_NAME)
    storage_dir = root_dir.joinpath("storage")
    cache_dir = root_dir.joinpath("cache")
    storage_dir.mkdir(parents=True, exist_ok=True)
    cache_dir.mkdir(parents=True, exist_ok=True)
    return storage_dir, cache_dir


def _build_persistent_profile(parent, *, base_dir: Path | None = None) -> QWebEngineProfile:
    storage_dir, cache_dir = browser_window_profile_paths(base_dir=base_dir)
    profile = QWebEngineProfile(BROWSER_WINDOW_PROFILE_STORAGE_NAME, parent)
    profile.setPersistentStoragePath(str(storage_dir))
    profile.setCachePath(str(cache_dir))
    profile.setPersistentCookiesPolicy(QWebEngineProfile.PersistentCookiesPolicy.ForcePersistentCookies)
    profile.setHttpCacheType(QWebEngineProfile.HttpCacheType.DiskHttpCache)
    return profile


def shared_browser_window_profile() -> QWebEngineProfile | None:
    """返回进程级常驻 profile；没有 QCoreApplication 时返回 None（调用方回退）。"""
    global _shared_profile, _shared_profile_owner

    owner = QCoreApplication.instance()
    if owner is None:
        return None
    if _shared_profile is not None and _shared_profile_owner is owner and shiboken6.isValid(_shared_profile):
        return _shared_profile
    _shared_profile = _build_persistent_profile(owner)
    _shared_profile_owner = owner
    return _shared_profile


def create_browser_window_profile(
    parent=None, *, base_dir: Path | None = None, persistent: bool = True,
) -> QWebEngineProfile:
    if not persistent:
        profile = QWebEngineProfile(parent)
        profile.setHttpCacheType(QWebEngineProfile.HttpCacheType.MemoryHttpCache)
        profile.setPersistentCookiesPolicy(QWebEngineProfile.PersistentCookiesPolicy.NoPersistentCookies)
        return profile
    if base_dir is not None:
        # 显式指定存储根目录（单测临时目录）：独立实例，销毁它不会污染全局单例。
        return _build_persistent_profile(parent, base_dir=base_dir)
    shared = shared_browser_window_profile()
    if shared is not None:
        return shared
    return _build_persistent_profile(parent)
