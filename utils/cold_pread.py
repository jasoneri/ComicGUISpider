"""冷盘顺序预读：把 QtWebEngine 运行期文件提前扫进系统页缓存。

背景：机械盘上首次拉起 `BrowserWindow` 时，`Qt6WebEngineCore.dll`（约 195MB）
加 icudtl/pak 资源要现场从盘上读，单次建窗可卡数秒。这里在**后台 daemon 线程**里用
Windows 内核级 `PrefetchVirtualMemory`（顺序扫描标志 `FILE_FLAG_SEQUENTIAL_SCAN`）
让系统按顺序把这些文件读进页缓存，等真正加载 DLL 时就是内存命中。

铁律：
* 只依赖标准库（`ctypes`/`os`/`sys`/`threading`/`importlib`/`pathlib`），**绝不导入**
  `PySide6.QtWebEngineCore` —— 预读本身不允许触发 195MB 的 DLL 加载。
* `pread_files_async()` 启动线程后立即返回（禁止 `join()`），调用方永不被阻塞。
* 句柄必须严格释放：预读结束后这些文件在 Windows 上必须能被删除（单测直接断言）。

对外契约（兄弟模块按此调用，勿改签名）：

    pread_files_async(paths) -> threading.Thread | None
    resolve_webengine_pread_files() -> list[Path]
    pread_webengine_async() -> bool
"""

from __future__ import annotations

import ctypes
import importlib.util
import os
import sys
import threading
from pathlib import Path
from typing import Iterable

_WIN32 = sys.platform == "win32"

#: 顺序读回退分块大小（2MB）。
CHUNK_SIZE = 2 * 1024 * 1024

#: WebEngine 运行期真正会被 mmap/读到的二进制与资源（相对 PySide6 包目录）。
#: 严禁加入 `*.debug.pak` / `*.pdb` —— 那些只在调试符号场景使用，预读纯属浪费 IO。
PREFETCH_RELATIVE_PATHS: tuple[str, ...] = (
    "Qt6WebEngineCore.dll",
    "Qt6WebEngineWidgets.dll",
    "Qt6Quick.dll",
    "Qt6QuickWidgets.dll",
    "Qt6Qml.dll",
    "Qt6QmlModels.dll",
    "Qt6WebChannel.dll",
    "Qt6Positioning.dll",
    "QtWebEngineProcess.exe",
    "resources/icudtl.dat",
    "resources/qtwebengine_resources.pak",
    "resources/qtwebengine_resources_100p.pak",
    "resources/qtwebengine_resources_200p.pak",
)

_FORBIDDEN_MARKERS: tuple[str, ...] = (".debug.pak", ".pdb")

_OFFSCREEN_PLATFORMS = frozenset({"offscreen", "minimal"})

# --- 可观测性 -------------------------------------------------------------
# 预读在后台线程里跑，结果只能用计数器观测；单测用它断言 Win32 路径真实走通。
_STATS_LOCK = threading.Lock()
_STATS: dict[str, int] = {"prefetched": 0, "read": 0, "skipped": 0}

# --- 幂等调度状态 ---------------------------------------------------------
_SCHEDULE_LOCK = threading.Lock()
_scheduled = False


def pread_stats() -> dict[str, int]:
    """返回预读计数器快照（只读副本）：prefetched=走内核预读，read=分块顺序读回退，skipped=跳过。"""
    with _STATS_LOCK:
        return dict(_STATS)


def _bump(key: str) -> None:
    with _STATS_LOCK:
        _STATS[key] = _STATS.get(key, 0) + 1


def _offscreen_platform() -> bool:
    return os.environ.get("QT_QPA_PLATFORM", "").strip().lower() in _OFFSCREEN_PLATFORMS


def _pyside6_root() -> Path | None:
    """用 `find_spec` 定位 PySide6 目录 —— 不执行 PySide6/__init__，更不碰 QtWebEngineCore。"""
    try:
        spec = importlib.util.find_spec("PySide6")
    except (ImportError, ValueError):
        return None
    if spec is None:
        return None
    locations = list(spec.submodule_search_locations or ())
    if locations:
        return Path(locations[0])
    if spec.origin:
        return Path(spec.origin).parent
    return None


def _is_forbidden(relative: str) -> bool:
    lowered = relative.lower()
    return any(marker in lowered for marker in _FORBIDDEN_MARKERS)


def resolve_webengine_pread_files() -> list[Path]:
    """收集真实存在的 WebEngine 运行期文件（只做路径判断，不导入任何 Qt 子模块）。"""
    root = _pyside6_root()
    if root is None:
        return []
    resolved: list[Path] = []
    seen: set[Path] = set()
    for relative in PREFETCH_RELATIVE_PATHS:
        if _is_forbidden(relative):
            continue
        candidate = root.joinpath(*relative.split("/"))
        try:
            if not candidate.is_file():
                continue
        except OSError:
            continue
        if candidate in seen:
            continue
        seen.add(candidate)
        resolved.append(candidate)
    return resolved


# --- Win32 内核级预读 -----------------------------------------------------

_GENERIC_READ = 0x80000000
_FILE_SHARE_ALL = 0x00000001 | 0x00000002 | 0x00000004
_OPEN_EXISTING = 3
_FILE_ATTRIBUTE_NORMAL = 0x00000080
_FILE_FLAG_SEQUENTIAL_SCAN = 0x08000000
_PAGE_READONLY = 0x02
_FILE_MAP_READ = 0x0004
_INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value


class _MemoryRangeEntry(ctypes.Structure):
    """WIN32_MEMORY_RANGE_ENTRY"""

    _fields_ = [
        ("VirtualAddress", ctypes.c_void_p),
        ("NumberOfBytes", ctypes.c_size_t),
    ]


_kernel32_lock = threading.Lock()
_kernel32 = None


def _win32_kernel32():
    """按需配置 kernel32 原型（必须显式声明，否则 64 位句柄会被截断成 int32）。"""
    global _kernel32
    with _kernel32_lock:
        if _kernel32 is not None:
            return _kernel32
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        handle = ctypes.c_void_p
        dword = ctypes.c_uint32
        kernel32.CreateFileW.restype = handle
        kernel32.CreateFileW.argtypes = (
            ctypes.c_wchar_p, dword, dword, ctypes.c_void_p, dword, dword, ctypes.c_void_p,
        )
        kernel32.CreateFileMappingW.restype = handle
        kernel32.CreateFileMappingW.argtypes = (
            handle, ctypes.c_void_p, dword, dword, dword, ctypes.c_wchar_p,
        )
        kernel32.MapViewOfFile.restype = ctypes.c_void_p
        kernel32.MapViewOfFile.argtypes = (
            handle, dword, dword, dword, ctypes.c_size_t,
        )
        kernel32.UnmapViewOfFile.restype = ctypes.c_int
        kernel32.UnmapViewOfFile.argtypes = (ctypes.c_void_p,)
        kernel32.CloseHandle.restype = ctypes.c_int
        kernel32.CloseHandle.argtypes = (handle,)
        kernel32.GetCurrentProcess.restype = handle
        kernel32.GetCurrentProcess.argtypes = ()
        prefetch = getattr(kernel32, "PrefetchVirtualMemory", None)
        if prefetch is not None:  # Win8+ 才有；老系统直接走分块读回退
            prefetch.restype = ctypes.c_int
            prefetch.argtypes = (handle, ctypes.c_size_t, ctypes.POINTER(_MemoryRangeEntry), dword)
        _kernel32 = kernel32
        return kernel32


def _win32_try_prefetch(path: Path) -> bool:
    """映射文件并请求内核预读；返回 False 表示需要调用方回退到分块顺序读。"""
    kernel32 = _win32_kernel32()
    prefetch = getattr(kernel32, "PrefetchVirtualMemory", None)
    if prefetch is None:
        return False

    size = path.stat().st_size
    if size <= 0:
        # 空文件无法建 mapping；也没有内容需要读。
        return True

    file_handle = kernel32.CreateFileW(
        str(path),
        _GENERIC_READ,
        _FILE_SHARE_ALL,
        None,
        _OPEN_EXISTING,
        _FILE_ATTRIBUTE_NORMAL | _FILE_FLAG_SEQUENTIAL_SCAN,
        None,
    )
    if not file_handle or file_handle == _INVALID_HANDLE_VALUE:
        raise ctypes.WinError(ctypes.get_last_error())

    mapping = None
    view = None
    try:
        mapping = kernel32.CreateFileMappingW(file_handle, None, _PAGE_READONLY, 0, 0, None)
        if not mapping:
            raise ctypes.WinError(ctypes.get_last_error())
        view = kernel32.MapViewOfFile(mapping, _FILE_MAP_READ, 0, 0, 0)
        if not view:
            raise ctypes.WinError(ctypes.get_last_error())
        entry = _MemoryRangeEntry(view, size)
        return bool(prefetch(kernel32.GetCurrentProcess(), 1, ctypes.byref(entry), 0))
    finally:
        if view:
            kernel32.UnmapViewOfFile(view)
        if mapping:
            kernel32.CloseHandle(mapping)
        kernel32.CloseHandle(file_handle)


def _sequential_read(path: Path) -> None:
    """非 Windows / 预读失败时的回退：2MB 分块顺序读，喂满文件系统预读窗口。"""
    with open(path, "rb", buffering=0) as stream:
        while stream.read(CHUNK_SIZE):
            pass


def _pread_one(path: Path) -> None:
    try:
        prefetched = _win32_try_prefetch(path) if _WIN32 else False
        if not prefetched:
            _sequential_read(path)
    except OSError:
        # 文件不存在 / 权限拒绝：跳过该文件即可（编程错误不属于 OSError，会照常抛出）。
        _bump("skipped")
        return
    _bump("prefetched" if prefetched else "read")


def _pread_worker(paths: tuple[Path, ...]) -> None:
    for path in paths:
        _pread_one(path)


def pread_files_async(paths: Iterable[Path]) -> threading.Thread | None:
    """后台 daemon 线程顺序预读给定文件，立即返回线程句柄（绝不 join）。"""
    targets = tuple(Path(path) for path in paths)
    if not targets:
        return None
    thread = threading.Thread(
        target=_pread_worker,
        args=(targets,),
        name="CGSColdPread",
        daemon=True,
    )
    thread.start()
    return thread


def pread_webengine_async() -> bool:
    """调度一次 WebEngine 顺序预读；进程内只调度一次。

    返回 True 表示本次真正起了预读线程；已调度过、无可用文件、或
    `QT_QPA_PLATFORM` 为 offscreen/minimal（单测/无头环境不该扫 200MB 盘）时返回 False。
    """
    if _offscreen_platform():
        return False
    global _scheduled
    with _SCHEDULE_LOCK:
        if _scheduled:
            return False
        _scheduled = True
    files = resolve_webengine_pread_files()
    if not files:
        return False
    return pread_files_async(files) is not None
