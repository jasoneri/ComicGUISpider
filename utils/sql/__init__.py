#!/usr/bin/python
# -*- coding: utf-8 -*-
from __future__ import annotations

import os
import sqlite3
import stat
import sys
import threading
from dataclasses import dataclass
from pathlib import Path

from loguru import logger as lg

from utils import conf, conf_dir, md5
from utils.chore import set_author_ahead

_POOL_LOCK = threading.Lock()
# (resolved_db, table) -> {lock, conn, cursor, md5_set, pages_map, data_version}
_POOL: dict[tuple[str, str], dict] = {}
_WAL_UNAVAILABLE_BASE_CODES = frozenset({
    getattr(sqlite3, "SQLITE_CANTOPEN", 14),
    getattr(sqlite3, "SQLITE_IOERR", 10),
    getattr(sqlite3, "SQLITE_PROTOCOL", 15),
})
_READONLY_BASE_CODE = getattr(sqlite3, "SQLITE_READONLY", 8)
WIN_MEDIUM_INTEGRITY_RID = 0x2000


def get_windows_integrity_level() -> int | None:
    """Return current process Windows Mandatory Integrity Level RID (e.g. 0x1000 Low, 0x2000 Medium)."""
    if sys.platform != "win32":
        return None
    import ctypes
    from ctypes import wintypes

    TOKEN_QUERY = 0x0008
    TOKEN_INTEGRITY_LEVEL = 25
    ERROR_INSUFFICIENT_BUFFER = 122

    class SID_AND_ATTRIBUTES(ctypes.Structure):
        _fields_ = [
            ("Sid", ctypes.c_void_p),
            ("Attributes", wintypes.DWORD),
        ]

    class TOKEN_MANDATORY_LABEL(ctypes.Structure):
        _fields_ = [
            ("Label", SID_AND_ATTRIBUTES),
        ]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)

    kernel32.GetCurrentProcess.argtypes = []
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    advapi32.OpenProcessToken.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.HANDLE),
    ]
    advapi32.OpenProcessToken.restype = wintypes.BOOL
    advapi32.GetTokenInformation.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
    ]
    advapi32.GetTokenInformation.restype = wintypes.BOOL
    advapi32.GetSidSubAuthorityCount.argtypes = [ctypes.c_void_p]
    advapi32.GetSidSubAuthorityCount.restype = ctypes.POINTER(ctypes.c_ubyte)
    advapi32.GetSidSubAuthority.argtypes = [ctypes.c_void_p, wintypes.DWORD]
    advapi32.GetSidSubAuthority.restype = ctypes.POINTER(wintypes.DWORD)

    token = wintypes.HANDLE()
    try:
        if not advapi32.OpenProcessToken(
            kernel32.GetCurrentProcess(),
            TOKEN_QUERY,
            ctypes.byref(token),
        ):
            return None
        needed = wintypes.DWORD(0)
        ok = advapi32.GetTokenInformation(
            token,
            TOKEN_INTEGRITY_LEVEL,
            None,
            0,
            ctypes.byref(needed),
        )
        if not ok and ctypes.get_last_error() != ERROR_INSUFFICIENT_BUFFER:
            return None
        if needed.value == 0:
            return None
        buf = ctypes.create_string_buffer(needed.value)
        if not advapi32.GetTokenInformation(
            token,
            TOKEN_INTEGRITY_LEVEL,
            buf,
            needed.value,
            ctypes.byref(needed),
        ):
            return None
        tml = ctypes.cast(buf, ctypes.POINTER(TOKEN_MANDATORY_LABEL)).contents
        sid = tml.Label.Sid
        if not sid:
            return None
        count_ptr = advapi32.GetSidSubAuthorityCount(sid)
        if not count_ptr or count_ptr.contents.value == 0:
            return None
        rid_ptr = advapi32.GetSidSubAuthority(sid, count_ptr.contents.value - 1)
        if not rid_ptr:
            return None
        return int(rid_ptr.contents.value)
    except (OSError, ValueError, AttributeError, ctypes.ArgumentError):
        return None
    finally:
        if token.value:
            kernel32.CloseHandle(token)


def is_windows_low_integrity() -> bool:
    level = get_windows_integrity_level()
    return level is not None and level < WIN_MEDIUM_INTEGRITY_RID


def _is_wal_unavailable_error(exc: sqlite3.OperationalError) -> bool:
    code = getattr(exc, "sqlite_errorcode", None)
    if code is not None:
        return (int(code) & 0xFF) in _WAL_UNAVAILABLE_BASE_CODES
    msg = str(exc).lower()
    return "unable to open database file" in msg or "disk i/o error" in msg


def _is_readonly_error(exc: sqlite3.OperationalError) -> bool:
    code = getattr(exc, "sqlite_errorcode", None)
    if code is not None:
        return (int(code) & 0xFF) == _READONLY_BASE_CODE
    return "readonly" in str(exc).lower()


def _clear_readonly_attr(db_path: Path) -> bool:
    """Clear stale read-only file attribute on db/wal/shm when parent dir is writable."""
    if not os.access(str(db_path.parent), os.W_OK):
        return False
    cleared = False
    for target in (
        db_path,
        db_path.parent / f"{db_path.name}-wal",
        db_path.parent / f"{db_path.name}-shm",
    ):
        try:
            if not target.exists():
                continue
            mode = target.stat().st_mode
            if not (mode & stat.S_IWRITE):
                os.chmod(target, mode | stat.S_IWRITE)
                cleared = True
        except OSError as exc:
            lg.warning(f"failed clearing read-only attribute on {target}: {exc}")
    return cleared


def _probe_writable(conn: sqlite3.Connection, cursor: sqlite3.Cursor, table_name: str) -> None:
    """Verify connection is genuinely writable (SQLite silently downgrades RW opens to RO on Windows)."""
    try:
        cursor.execute(f"DELETE FROM `{table_name}` WHERE 0")
    finally:
        if conn.in_transaction:
            conn.rollback()


def _readonly_diagnostic(db_path: Path, exc: sqlite3.OperationalError) -> sqlite3.OperationalError:
    error_name = getattr(exc, "sqlite_errorname", None)
    error_tag = f" [{error_name}]" if error_name else ""
    level = get_windows_integrity_level()
    if level is not None and level < WIN_MEDIUM_INTEGRITY_RID:
        msg = (
            f"attempt to write a readonly database{error_tag}: {db_path} "
            f"(process is running at Windows Low Integrity (0x{level:04x}) and cannot write "
            f"Medium-integrity path; launcher {sys.executable} likely inherited "
            f"Mandatory Label\\Low Mandatory Level from a sandboxed workspace; "
            f"launch from a Medium-integrity Python or reset integrity level via "
            f"`icacls <dir_or_exe> /setintegritylevel M`)"
        )
    else:
        msg = (
            f"attempt to write a readonly database{error_tag}: {db_path} "
            f"(check write permissions on {db_path.parent})"
        )
    err = sqlite3.OperationalError(msg)
    if hasattr(exc, "sqlite_errorcode"):
        err.sqlite_errorcode = exc.sqlite_errorcode
    if hasattr(exc, "sqlite_errorname"):
        err.sqlite_errorname = exc.sqlite_errorname
    return err


def _enable_wal_mode(cursor: sqlite3.Cursor, db_path: Path) -> str:
    try:
        row = cursor.execute("PRAGMA journal_mode=WAL").fetchone()
        return str(row[0]).lower() if row and row[0] else "wal"
    except sqlite3.OperationalError as exc:
        if not _is_wal_unavailable_error(exc):
            raise
        lg.warning(
            f"sqlite WAL unavailable for {db_path} ({exc}); falling back to DELETE journal mode"
        )
        row = cursor.execute("PRAGMA journal_mode=DELETE").fetchone()
        return str(row[0]).lower() if row and row[0] else "delete"


def _sqlite_ro_uri(db_path: Path, *, immutable: bool = False) -> str:
    suffix = "?mode=ro&immutable=1" if immutable else "?mode=ro"
    return f"{db_path.resolve().as_uri()}{suffix}"


def _has_uncheckpointed_wal(db_path: Path) -> bool:
    wal_path = db_path.parent / f"{db_path.name}-wal"
    try:
        return wal_path.exists() and wal_path.stat().st_size > 0
    except OSError:
        return True


def _pool_entry(db_path: Path, table: str) -> dict:
    key = (str(Path(db_path).resolve()), table)
    with _POOL_LOCK:
        entry = _POOL.get(key)
        if entry is None:
            entry = {
                "lock": threading.RLock(),
                "conn": None,
                "cursor": None,
                "md5_set": None,
                "pages_map": None,
                "data_version": None,
                "db": Path(db_path),
                "table": table,
            }
            _POOL[key] = entry
        return entry


def _open_entry(entry: dict) -> None:
    if entry["conn"] is not None:
        return
    db_path: Path = entry["db"]
    table: str = entry["table"]
    os.makedirs(str(db_path.parent), exist_ok=True)
    for attempt in range(2):
        conn = sqlite3.connect(str(db_path), check_same_thread=False, timeout=30.0)
        cursor = None
        try:
            cursor = conn.cursor()
            cursor.execute("PRAGMA busy_timeout=5000")
            _enable_wal_mode(cursor, db_path)
            cursor.execute("PRAGMA synchronous=NORMAL")
            cursor.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name=?",
                (table,),
            )
            if cursor.fetchone() is None:
                cursor.execute(
                    f"""CREATE TABLE IF NOT EXISTS `{table}` (
                        `id` INTEGER PRIMARY KEY AUTOINCREMENT,
                        `identity_md5` TEXT NOT NULL UNIQUE,
                        `pages_count` INTEGER NOT NULL DEFAULT 0
                    );"""
                )
                conn.commit()
            else:
                cursor.execute(f"PRAGMA table_info(`{table}`)")
                cols = {row[1] for row in cursor.fetchall()}
                if "pages_count" not in cols:
                    cursor.execute(f"ALTER TABLE `{table}` ADD COLUMN `pages_count` INTEGER NOT NULL DEFAULT 0")
                    conn.commit()
            _probe_writable(conn, cursor, table)
            entry["data_version"] = _read_data_version(cursor)
        except sqlite3.OperationalError as exc:
            try:
                if cursor is not None:
                    cursor.close()
            finally:
                conn.close()
            if _is_readonly_error(exc):
                if attempt == 0 and _clear_readonly_attr(db_path):
                    lg.warning(f"cleared stale read-only attribute on {db_path}; reopening writable")
                    continue
                raise _readonly_diagnostic(db_path, exc) from exc
            raise
        except BaseException:
            try:
                if cursor is not None:
                    cursor.close()
            finally:
                conn.close()
            raise
        entry["conn"] = conn
        entry["cursor"] = cursor
        return


def _read_data_version(cursor) -> int:
    cursor.execute("PRAGMA data_version;")
    row = cursor.fetchone()
    return int(row[0]) if row else 0


def _sync_entry_cache(entry: dict) -> None:
    ver = _read_data_version(entry["cursor"])
    if entry["data_version"] is not None and entry["data_version"] != ver:
        entry["md5_set"] = None
        entry["pages_map"] = None
    entry["data_version"] = ver


@dataclass(frozen=True)
class BookMeta:
    """metainfos 的检索相关字段（tags 已还原为元组）。"""
    artist: str = ""
    tags: tuple[str, ...] = ()
    btype: str = ""


class SqlRecorder:
    """identity_md5 owner: shared connection per (db, table), real batch_check_dupe."""

    init_flag = False

    def __init__(self, table: str = "identity_md5_table", *, db_path: Path | None = None):
        self.db = Path(db_path) if db_path is not None else conf_dir.joinpath("record.db")
        self.table = table
        self._entry = _pool_entry(self.db, self.table)
        self.init_flag = not self.db.exists()
        with self._entry["lock"]:
            _open_entry(self._entry)
        self.conn = self._entry["conn"]
        self.cursor = self._entry["cursor"]

    def table_exists(self):
        with self._entry["lock"]:
            _open_entry(self._entry)
            self._entry["cursor"].execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name=?",
                (self.table,),
            )
            return self._entry["cursor"].fetchone() is not None

    def create(self):
        with self._entry["lock"]:
            _open_entry(self._entry)
            self._entry["cursor"].execute(
                f"""CREATE TABLE IF NOT EXISTS `{self.table}` (
                    `id` INTEGER PRIMARY KEY AUTOINCREMENT,
                    `identity_md5` TEXT NOT NULL UNIQUE,
                    `pages_count` INTEGER NOT NULL DEFAULT 0
                );"""
            )
            self._entry["conn"].commit()

    def add(self, identity_md5, pages_count: int | None = None):
        with self._entry["lock"]:
            _open_entry(self._entry)
            if pages_count is None:
                self._entry["cursor"].execute(
                    f"INSERT OR IGNORE INTO `{self.table}` (identity_md5) VALUES (?);",
                    (identity_md5,),
                )
            else:
                normalized_pages = max(0, int(pages_count))
                self._entry["cursor"].execute(
                    f"""INSERT INTO `{self.table}` (identity_md5, pages_count) VALUES (?, ?)
                        ON CONFLICT(identity_md5) DO UPDATE SET
                            pages_count = CASE
                                WHEN excluded.pages_count > COALESCE(pages_count, 0) THEN excluded.pages_count
                                ELSE COALESCE(pages_count, 0)
                            END;""",
                    (identity_md5, normalized_pages),
                )
            self._entry["conn"].commit()
            self._entry["data_version"] = _read_data_version(self._entry["cursor"])
            cached = self._entry["md5_set"]
            if cached is not None:
                cached.add(identity_md5)
            pages_map = self._entry["pages_map"]
            if pages_map is not None:
                prev = int(pages_map.get(identity_md5, 0) or 0)
                incoming = max(0, int(pages_count)) if pages_count is not None else prev
                pages_map[identity_md5] = max(prev, incoming)
        return identity_md5

    def batch_get_pages(self, identity_md5s) -> dict[str, int]:
        if not identity_md5s:
            return {}
        wanted = [value for value in dict.fromkeys(identity_md5s) if value]
        if not wanted:
            return {}
        with self._entry["lock"]:
            _open_entry(self._entry)
            _sync_entry_cache(self._entry)
            pages_map = self._entry["pages_map"]
            if pages_map is None:
                self._entry["cursor"].execute(
                    f"SELECT identity_md5, COALESCE(pages_count, 0) FROM `{self.table}`;"
                )
                pages_map = {row[0]: int(row[1] or 0) for row in self._entry["cursor"].fetchall()}
                self._entry["pages_map"] = pages_map
            return {value: pages_map[value] for value in wanted if value in pages_map}

    def batch_check_dupe(self, identity_md5s):
        if not identity_md5s:
            return set()
        wanted = [value for value in dict.fromkeys(identity_md5s) if value]
        if not wanted:
            return set()
        with self._entry["lock"]:
            _open_entry(self._entry)
            _sync_entry_cache(self._entry)
            cached = self._entry["md5_set"]
            if cached is None:
                self._entry["cursor"].execute(f"SELECT identity_md5 FROM `{self.table}`;")
                cached = {row[0] for row in self._entry["cursor"].fetchall()}
                self._entry["md5_set"] = cached
            return {value for value in wanted if value in cached}

    def check_dupe(self, identity_md5):
        return bool(self.batch_check_dupe([identity_md5]))

    def close(self):
        # Shared pool connection; historical construct/close pairs must not thrash WAL.
        return


class SqlrV:
    init_flag = False

    def __init__(self, ero=0, *, read_only: bool = False, db_path: Path | str | None = None):
        self.db = Path(db_path) if db_path is not None else Path(conf.sv_path).joinpath("rV.db")
        self.read_only = bool(read_only)
        self.init_flag = not self.db.exists()
        self.written_meta = set()
        self.conn = None
        self.cursor = None
        self.meta_tb = "metainfos"
        self.eps_tb = "episodes"
        self.ero = ero

    def _enter_read_only(self, db_path: Path) -> None:
        self.init_flag = False
        if not db_path.exists():
            raise FileNotFoundError(f"rV.db does not exist: {db_path}")
        self.conn = sqlite3.connect(_sqlite_ro_uri(db_path, immutable=False), uri=True, timeout=30.0)
        try:
            self.cursor = self.conn.cursor()
            self.cursor.execute("PRAGMA busy_timeout=5000")
            self.cursor.execute("PRAGMA query_only=ON")
            self.cursor.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone()
        except sqlite3.OperationalError as exc:
            self.close()
            if not _is_wal_unavailable_error(exc) or _has_uncheckpointed_wal(db_path):
                raise
            lg.warning(
                f"sqlite read-only WAL/SHM unavailable for {db_path} ({exc}); "
                "reopening cleanly checkpointed DB with immutable=1"
            )
            self.conn = sqlite3.connect(_sqlite_ro_uri(db_path, immutable=True), uri=True, timeout=30.0)
            try:
                self.cursor = self.conn.cursor()
                self.cursor.execute("PRAGMA query_only=ON")
                self.cursor.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone()
            except BaseException:
                self.close()
                raise
        except BaseException:
            self.close()
            raise

    def __enter__(self):
        db_path = Path(self.db)
        self.db = db_path
        if self.read_only:
            self._enter_read_only(db_path)
            return self
        os.makedirs(str(db_path.parent), exist_ok=True)
        for attempt in range(2):
            self.init_flag = not db_path.exists()
            self.conn = sqlite3.connect(str(db_path), timeout=30.0)
            try:
                self.cursor = self.conn.cursor()
                self.cursor.execute("PRAGMA busy_timeout=5000")
                _enable_wal_mode(self.cursor, db_path)
                if self.init_flag or not self.table_exists():
                    self.create()
                self._migrate()
                _probe_writable(self.conn, self.cursor, self.meta_tb)
            except sqlite3.OperationalError as exc:
                self.close()
                if _is_readonly_error(exc):
                    if attempt == 0 and _clear_readonly_attr(db_path):
                        lg.warning(f"cleared stale read-only attribute on {db_path}; reopening writable")
                        continue
                    raise _readonly_diagnostic(db_path, exc) from exc
                raise
            except BaseException:
                self.close()
                raise
            return self
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.close()
        return False

    def connect(self):
        if self.conn is None:
            return self.__enter__()
        return self

    def _has_table(self, table_name: str) -> bool:
        self.cursor.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
            (table_name,),
        )
        return self.cursor.fetchone() is not None

    def _table_columns(self, table_name: str) -> set[str]:
        self.cursor.execute(f"PRAGMA table_info(`{table_name}`)")
        return {row[1] for row in self.cursor.fetchall()}

    def table_exists(self):
        """检查两个表是否都存在"""
        self.cursor.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name IN (?, ?)",
            (self.meta_tb, self.eps_tb)
        )
        return len(self.cursor.fetchall()) == 2

    def create(self):
        """创建 metainfos 和 episodes 表"""
        # metainfos 表：存储漫画元数据信息
        meta_tb_sql = f'''CREATE TABLE IF NOT EXISTS `{self.meta_tb}` (
            `md5` TEXT PRIMARY KEY,
            `book` TEXT NOT NULL,
            `artist` TEXT,
            `source` TEXT,
            `preview_url` TEXT,
            `public_date` TEXT,
            `tags` TEXT,
            `pages` INTEGER,
            `btype` TEXT,
            `ero` INTEGER NOT NULL DEFAULT 0
        );'''
        
        # episodes 表：存储章节/本子信息，(book, ep) 组合为唯一键
        eps_tb_sql = f'''CREATE TABLE IF NOT EXISTS `{self.eps_tb}` (
            `id` INTEGER PRIMARY KEY AUTOINCREMENT,
            `book` TEXT NOT NULL,
            `ep` TEXT NOT NULL DEFAULT '',
            `exist` INTEGER NOT NULL DEFAULT 1,
            `rv_handle` TEXT,
            `ero` INTEGER NOT NULL DEFAULT 0,
            `mtime` REAL,
            `first_img` TEXT,
            `relative_path` TEXT,
            UNIQUE(`book`, `ep`)
        );'''
        
        self.cursor.execute(meta_tb_sql)
        self.cursor.execute(eps_tb_sql)
        self.conn.commit()

    def _migrate(self):
        """幂等列迁移：老库补 relative_path，新库已是 DDL 一部分直接跳过。"""
        self.cursor.execute(f"PRAGMA table_info(`{self.eps_tb}`)")
        columns = {row[1] for row in self.cursor.fetchall()}
        if "relative_path" not in columns:
            self.cursor.execute(f"ALTER TABLE `{self.eps_tb}` ADD COLUMN `relative_path` TEXT")
            self.conn.commit()

    def _require_writable(self) -> None:
        if self.read_only:
            raise sqlite3.OperationalError(f"SqlrV is read-only and cannot write: {self.db}")

    def write_meta(self, **sql_kw):
        """严格对应 self.meta_tb 表字段名的参数"""
        self._require_writable()
        book_name = sql_kw.get('book')
        if not book_name:
            raise ValueError("book_name is required")
        book_name = set_author_ahead(book_name)
        book_md5 = md5(book_name)
        if book_md5 in self.written_meta:
            return
        raw_tags = sql_kw.get('tags') or []
        tags_str = ','.join(str(tag) for tag in raw_tags) if not isinstance(raw_tags, str) else raw_tags
        tags_str = tags_str or None
        
        sql = f'''INSERT OR REPLACE INTO {self.meta_tb}
                  (md5, book, artist, source, preview_url, public_date, tags, pages, btype, ero)
                  VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?);'''
        self.cursor.execute(sql, (
            book_md5, book_name,
            sql_kw.get('artist'), sql_kw.get('source'), sql_kw.get('preview_url'), sql_kw.get('public_date'),
            tags_str, sql_kw.get('pages'), sql_kw.get('btype'), self.ero))
        self.conn.commit()
        self.written_meta.add(book_md5)

    def write_episode(self, book: str, ep: str = None, exist: int = 1, relative_path: str = None):
        self._require_writable()
        sql = f'''INSERT INTO {self.eps_tb} (book, ep, exist, rv_handle, ero, relative_path)
                  VALUES (?, ?, ?, ?, ?, ?)
                  ON CONFLICT(book, ep) DO UPDATE SET
                      exist = excluded.exist,
                      rv_handle = excluded.rv_handle,
                      ero = excluded.ero,
                      relative_path = COALESCE(excluded.relative_path, {self.eps_tb}.relative_path);'''
        self.cursor.execute(sql, (set_author_ahead(book), ep or '', exist, None, self.ero, relative_path))
        self.conn.commit()

    def batch_write_episodes(self, episodes: list):
        """episodes: [(book, ep, exist, rv_handle, ero[, relative_path]), ...]

        relative_path 可省（下载侧写库不持有该值）；省略时保留库里已有值。
        """
        self._require_writable()
        normalized_episodes = [
            (row[0], row[1] or '', row[2], row[3], row[4], row[5] if len(row) > 5 else None)
            for row in episodes
        ]
        sql = f'''INSERT INTO {self.eps_tb} (book, ep, exist, rv_handle, ero, relative_path)
                  VALUES (?, ?, ?, ?, ?, ?)
                  ON CONFLICT(book, ep) DO UPDATE SET
                      exist = excluded.exist,
                      rv_handle = excluded.rv_handle,
                      ero = excluded.ero,
                      relative_path = COALESCE(excluded.relative_path, {self.eps_tb}.relative_path);'''
        self.cursor.executemany(sql, normalized_episodes)
        self.conn.commit()

    def get_meta(self) -> dict:
        """used by rv: 全表 {book: artist}（仅含有标注的行）。

        metainfos.book 是 set_author_ahead 改写后的形式，episodes.book 是原始目录名，
        两边不保证一致，故全量返回由调用方做变体匹配。
        """
        if self.read_only and not self._has_table(self.meta_tb):
            return {}
        self.cursor.execute(
            f'SELECT book, artist FROM `{self.meta_tb}` '
            f'WHERE artist IS NOT NULL AND artist != "";'
        )
        return dict(self.cursor.fetchall())

    def get_meta_index(self) -> dict[str, BookMeta]:
        """全表 {book: BookMeta}，已剔除三项全空的行。"""
        if self.read_only and not self._has_table(self.meta_tb):
            return {}
        self.cursor.execute(
            f'SELECT book, artist, tags, btype FROM `{self.meta_tb}`;'
        )
        index: dict[str, BookMeta] = {}
        for book, artist, tags, btype in self.cursor.fetchall():
            tag_tuple = tuple(tag for tag in (tags or '').split(',') if tag)
            meta = BookMeta(artist=(artist or '').strip(), tags=tag_tuple, btype=(btype or '').strip())
            if meta.artist or meta.tags or meta.btype:
                index[book] = meta
        return index

    def get_episodes(self, book: str = None) -> list:
        """获取章节信息
        返回: [(book, ep, exist, rv_handle, ero), ...]
        """
        if self.read_only and not self._has_table(self.eps_tb):
            return []
        conditions = []
        params = []
        
        if book is not None:
            conditions.append("book = ?")
            params.append(book)
        if self.ero is not None:
            conditions.append("ero = ?")
            params.append(self.ero)
        
        where_clause = f"WHERE {' AND '.join(conditions)}" if conditions else ""
        sql = f'''SELECT book, ep, exist, rv_handle, ero
                  FROM {self.eps_tb} {where_clause}
                  ORDER BY book, ep;'''
        
        self.cursor.execute(sql, params)
        return self.cursor.fetchall()

    def delete_episodes(self, book: str):
        self._require_writable()
        sql = f'''DELETE FROM {self.eps_tb} WHERE book = ?;'''
        self.cursor.execute(sql, (book,))
        self.conn.commit()

    def reset_exist(self):
        self._require_writable()
        if self.ero is not None:
            sql = f'''UPDATE {self.eps_tb} SET exist = 0 WHERE ero = ?;'''
            self.cursor.execute(sql, (self.ero,))
        else:
            sql = f'''UPDATE {self.eps_tb} SET exist = 0;'''
            self.cursor.execute(sql)
        self.conn.commit()

    def sync_episodes(self, fs_episodes):
        """同步文件系统状态到数据库

        Args:
            fs_episodes: 文件系统中的章节集合，元素为 `(book, ep, ero)` 或
                `(book, ep, ero, relative_path)`；relative_path 为相对库根的 posix 路径

        职责：
        1. 新增：本地存在但表中没有的记录
        2. 更新：表中存在且本地存在的记录（exist=1，同时刷新 relative_path）
        3. 标记删除：表中存在但本地已删的记录（exist=0）

        relative_path 只记录扫描观察到的结果，不做格式推断——addUuid 开启时磁盘名带
        后缀而 book 已 strip，只有真实路径可用。
        """
        fs_map = {}
        for row in fs_episodes:
            book, ep, ero = row[0], row[1] or '', row[2]
            fs_map[(book, ep, ero)] = row[3] if len(row) > 3 else None
        db_episodes = self.get_episodes()
        db_episodes_map = {(book, ep, ero): (exist, rv_handle)
                         for book, ep, exist, rv_handle, ero in db_episodes}
        episodes_to_update = []

        for key, relative_path in fs_map.items():
            book, ep, ero = key
            if key in db_episodes_map:
                old_exist, rv_handle = db_episodes_map[key]
                # exist 归位与路径刷新分开判断：任一项有变化就必须落库。
                if old_exist != 1 or relative_path is not None:
                    episodes_to_update.append((book, ep, 1, rv_handle, ero, relative_path))
            else:
                episodes_to_update.append((book, ep, 1, None, ero, relative_path))
        # 检查数据库中存在但文件系统中不存在的记录，将 exist 设为 0
        for (book, ep, ero), (exist, rv_handle) in db_episodes_map.items():
            if (book, ep, ero) not in fs_map and exist != 0:
                # 文件已被删除，更新 exist=0；路径清空以免被误当作可投影行
                episodes_to_update.append((book, ep, 0, rv_handle, ero, None))
        # 批量写入/更新
        if episodes_to_update:
            self.batch_write_episodes(episodes_to_update)

    def get_library_entries(self) -> list:
        """webdav 书库投影的纯 sqlite 读取路径（R-4）：零文件系统访问。

        返回 `[(book, ep, relative_path, exist), ...]`，已按当前 ero 过滤。
        回填窗口期的行（exist=1 但 relative_path 为 NULL）不返回（R-5）。
        """
        if self.read_only and "relative_path" not in self._table_columns(self.eps_tb):
            return []
        conditions = ["exist = 1", "relative_path IS NOT NULL"]
        params = []
        if self.ero is not None:
            conditions.append("ero = ?")
            params.append(self.ero)
        self.cursor.execute(
            f'''SELECT book, ep, relative_path, exist FROM `{self.eps_tb}`
                WHERE {' AND '.join(conditions)}
                ORDER BY book, ep;''',
            params,
        )
        return self.cursor.fetchall()

    def close(self):
        cursor, conn = self.cursor, self.conn
        self.cursor = None
        self.conn = None
        try:
            if cursor is not None:
                cursor.close()
        finally:
            if conn is not None:
                conn.close()
