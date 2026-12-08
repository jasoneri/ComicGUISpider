# -*- coding: utf-8 -*-
"""Local downloaded folder & offline first-image cover resolver for preview cards."""
from __future__ import annotations

import hashlib
import logging
import re
import tempfile
import zipfile
from pathlib import Path

from PySide6.QtCore import QObject, QRunnable, Signal

from assets import res as ori_res
from utils import conf
from utils.chore import set_author_ahead
from utils.core import sanitize_for_path
from utils.redViewer_tools import resolveAnchor

_log = logging.getLogger(__name__)
_IMG_EXTS = frozenset({".jpg", ".jpeg", ".png", ".webp", ".avif", ".gif", ".bmp"})
_UUID_SUFFIX_RE = r"\[[0-9a-fA-F]{32}\]"


def _extract_cbz_first_image(cbz_path: Path) -> Path | None:
    if not cbz_path.is_file() or cbz_path.suffix.lower() != ".cbz":
        return None
    try:
        stat = cbz_path.stat()
        with zipfile.ZipFile(cbz_path, "r") as zf:
            members = sorted(
                (
                    name for name in zf.namelist()
                    if not name.endswith("/") and Path(name).suffix.lower() in _IMG_EXTS
                ),
                key=lambda s: s.lower(),
            )
            if not members:
                return None
            member = members[0]
            ext = Path(member).suffix.lower()
            digest = hashlib.sha1(
                f"{cbz_path.resolve()}:{stat.st_mtime_ns}:{stat.st_size}:{member}".encode("utf-8")
            ).hexdigest()[:16]
            cache_dir = Path(tempfile.gettempdir()).joinpath("cgs_cbz_covers")
            cache_dir.mkdir(parents=True, exist_ok=True)
            out_path = cache_dir.joinpath(f"{digest}{ext}")
            if out_path.is_file() and out_path.stat().st_size > 0:
                return out_path
            out_path.write_bytes(zf.read(member))
            return out_path
    except (OSError, zipfile.BadZipFile, KeyError, RuntimeError) as exc:
        _log.debug("Skipping unreadable CBZ cover %s: %s", cbz_path, exc)
        return None


def _find_loose_image(folder: Path) -> Path | None:
    if not folder.is_dir():
        return None
    try:
        entries = sorted(folder.iterdir(), key=lambda p: p.name.lower())
    except OSError as exc:
        _log.debug("Failed listing local folder %s: %s", folder, exc)
        return None
    subdirs: list[Path] = []
    for item in entries:
        if item.is_file() and item.suffix.lower() in _IMG_EXTS:
            return item
        if item.is_dir():
            subdirs.append(item)
    for sub in subdirs:
        nested = _find_loose_image(sub)
        if nested is not None:
            return nested
    return None


def _find_cbz_cover(folder: Path) -> Path | None:
    if not folder.is_dir():
        return None
    try:
        entries = sorted(folder.iterdir(), key=lambda p: p.name.lower())
    except OSError as exc:
        _log.debug("Failed listing CBZ folder %s: %s", folder, exc)
        return None
    subdirs: list[Path] = []
    for item in entries:
        if item.is_file() and item.suffix.lower() == ".cbz":
            cover = _extract_cbz_first_image(item)
            if cover is not None:
                return cover
        elif item.is_dir():
            subdirs.append(item)
    for sub in subdirs:
        cover = _find_cbz_cover(sub)
        if cover is not None:
            return cover
    return None


def _find_first_image(folder: Path) -> Path | None:
    if folder.is_file():
        return _extract_cbz_first_image(folder) if folder.suffix.lower() == ".cbz" else None
    loose = _find_loose_image(folder)
    if loose is not None:
        return loose
    return _find_cbz_cover(folder)


def _file_url(path: Path) -> str:
    return path.resolve().as_uri()


def _list_subdirs(parent: Path, cache: dict[Path, list[Path]] | None) -> list[Path]:
    if cache is not None and parent in cache:
        return cache[parent]
    if not parent.is_dir():
        dirs: list[Path] = []
    else:
        try:
            dirs = [entry for entry in parent.iterdir() if entry.is_dir()]
        except OSError as exc:
            _log.debug("Failed listing subdirs in %s: %s", parent, exc)
            dirs = []
    if cache is not None:
        cache[parent] = dirs
    return dirs


def _list_cbz_files(parent: Path, cache: dict[Path, list[Path]] | None) -> list[Path]:
    if cache is not None and parent in cache:
        return cache[parent]
    if not parent.is_dir():
        files: list[Path] = []
    else:
        try:
            files = [entry for entry in parent.iterdir() if entry.is_file() and entry.suffix.lower() == ".cbz"]
        except OSError as exc:
            _log.debug("Failed listing CBZ files in %s: %s", parent, exc)
            files = []
    if cache is not None:
        cache[parent] = files
    return files


def resolve_local_book_dir(
    book,
    *,
    sv_path: Path | None = None,
    _dir_cache: dict[Path, list[Path]] | None = None,
    _cbz_cache: dict[Path, list[Path]] | None = None,
) -> Path | None:
    """Resolve existing local folder (or .cbz archive) for a downloaded book without touching network."""
    explicit = getattr(book, "local_path", None)
    if explicit:
        cand = Path(explicit)
        if cand.exists():
            if cand.is_dir() or cand.suffix.lower() == ".cbz":
                return cand
            return cand.parent
    root = Path(sv_path) if sv_path is not None else Path(conf.sv_path)
    if not root.exists():
        return None
    raw_name = str(getattr(book, "name", "") or "").strip()
    if not raw_name:
        return None
    clean_name = sanitize_for_path(raw_name)
    author_ahead = sanitize_for_path(set_author_ahead(raw_name))
    names = tuple(dict.fromkeys(name for name in (clean_name, author_ahead) if name))
    if not names:
        return None
    ero_root = root.joinpath(str(ori_res.SPIDER.ERO_BOOK_FOLDER))
    top_parents = [root, ero_root]
    one_level_parents = [
        *[sub for sub in _list_subdirs(root, _dir_cache) if sub != ero_root],
        *_list_subdirs(ero_root, _dir_cache),
    ]
    search_parents = [*top_parents, *one_level_parents]

    for parent in search_parents:
        for name in names:
            cand = parent.joinpath(name)
            if cand.is_dir():
                return cand

    # Support addUuid-suffixed directories strictly anchored to `<name>[<32hex>]`.
    dir_patterns = [
        re.compile(rf"^{re.escape(prefix)}{_UUID_SUFFIX_RE}$")
        for prefix in names
    ]
    uuid_parents = [ero_root, root, *one_level_parents]
    for parent in uuid_parents:
        for entry in _list_subdirs(parent, _dir_cache):
            if any(pat.fullmatch(entry.name) for pat in dir_patterns):
                return entry

    for parent in search_parents:
        for name in names:
            cbz_cand = parent.joinpath(f"{name}.cbz")
            if cbz_cand.is_file():
                return cbz_cand

    cbz_patterns = [
        re.compile(rf"^{re.escape(prefix)}{_UUID_SUFFIX_RE}\.cbz$", re.IGNORECASE)
        for prefix in names
    ]
    for parent in uuid_parents:
        for entry in _list_cbz_files(parent, _cbz_cache):
            if any(pat.fullmatch(entry.name) for pat in cbz_patterns):
                return entry
    return None


def build_local_assets_payload(books_cache: dict, *, sv_path: Path | None = None) -> list[dict]:
    """Build per-card local cover fallback, local folder path, and clickable tag metadata."""
    items: list[dict] = []
    dir_cache: dict[Path, list[Path]] = {}
    cbz_cache: dict[Path, list[Path]] = {}
    for book_key, book in (books_cache or {}).items():
        local_target = resolve_local_book_dir(
            book, sv_path=sv_path, _dir_cache=dir_cache, _cbz_cache=cbz_cache
        )
        first_img = _find_first_image(local_target) if local_target is not None else None
        raw_tags = getattr(book, "tags", None) or ()
        tags = [str(tag).strip() for tag in raw_tags if str(tag).strip()][:8]
        if not tags:
            artist = str(getattr(book, "artist", "") or "").strip()
            if artist and artist != "-":
                tags = [part.strip() for part in artist.split(",") if part.strip()][:3]
        if local_target is None and not tags:
            continue
        local_dir = (
            str(local_target.parent if local_target.is_file() else local_target)
            if local_target is not None
            else ""
        )
        items.append({
            "bookKey": str(book_key),
            "hasLocal": local_target is not None,
            "localDir": local_dir,
            "localCoverUrl": _file_url(first_img) if first_img is not None else "",
            "tags": tags,
        })
    return items


def _clean_book_meta_attr(book, *attrs: str) -> str | None:
    for attr in attrs:
        val = str(getattr(book, attr, "") or "").strip()
        if val and val != "-":
            return val
    return None


def build_context_menu_entry(book, *, local_dir: str = "") -> dict:
    """Precompute right-click menu anchors and resolved local directory for a book."""
    book_name = str(getattr(book, "name", "") or "").strip()
    meta = {
        "artist": _clean_book_meta_attr(book, "artist", "author"),
        "group": _clean_book_meta_attr(book, "group"),
        "series": _clean_book_meta_attr(book, "series"),
    }
    anchors = {
        point: str(resolveAnchor(book_name, point, meta) or "").strip()
        for point in ("artist", "group", "series")
    }
    return {
        "anchors": anchors,
        "localDir": str(local_dir or ""),
    }


def build_context_menu_cache(books_cache: dict, items: list[dict] | None = None) -> dict[str, dict]:
    """Build `{bookKey: {anchors, localDir}}` for all books reusing `build_local_assets_payload` items."""
    local_dir_by_key = {
        str(item["bookKey"]): str(item.get("localDir") or "")
        for item in (items or ())
        if item.get("bookKey") is not None
    }
    cache: dict[str, dict] = {}
    for book_key, book in (books_cache or {}).items():
        key = str(book_key)
        cache[key] = build_context_menu_entry(book, local_dir=local_dir_by_key.get(key, ""))
    return cache


class _LocalAssetsSignals(QObject):
    done = Signal(int, list)
    context_ready = Signal(int, dict)


class LocalAssetsRunnable(QRunnable):
    """Off-GUI-thread builder for preview card local covers/folders/tags."""

    def __init__(self, session_id: int, books_snapshot: dict, *, sv_path: Path | None = None) -> None:
        super().__init__()
        self.session_id = session_id
        self.books_snapshot = dict(books_snapshot or {})
        self.sv_path = sv_path
        self.signals = _LocalAssetsSignals()

    def run(self) -> None:
        try:
            items = build_local_assets_payload(self.books_snapshot, sv_path=self.sv_path)
            context_meta = build_context_menu_cache(self.books_snapshot, items)
        except Exception:
            _log.exception("Failed building local preview assets payload")
            items = []
            context_meta = {}
        self.signals.context_ready.emit(self.session_id, context_meta)
        self.signals.done.emit(self.session_id, items)
