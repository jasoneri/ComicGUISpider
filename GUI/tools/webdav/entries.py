from collections import Counter
from dataclasses import dataclass, replace
from enum import StrEnum
from os.path import dirname
from pathlib import Path
from utils.i18n import t


REMOTE_NAMESPACE = "cgs-webdav"
# 本子侧的本地归属目录：只区分语言版本，不是远端层级（D2：远端一律丢掉该层）。
ERO_FOLDERS = ("_本子", "_Doujinshi")
MODE_MANGA = "manga"
MODE_DOUJIN = "doujinshi"
MODE_OF_SCAN = {0: MODE_MANGA, 1: MODE_DOUJIN}
SCAN_MODE_OF = {MODE_MANGA: 0, MODE_DOUJIN: 1}


class UploadStatus(StrEnum):
    PENDING = "pending"
    UPLOADING = "uploading"
    PUSHED = "pushed"
    SKIPPED = "skipped"
    FAILED = "failed"
    LOCAL_MISSING = "local_missing"    # 本机外部增删的冲突预演（R-H5）
    LOCAL_MODIFIED = "local_modified"


def status_text(status: UploadStatus) -> str:
    match status:
        case UploadStatus.PENDING:
            return ""
        case UploadStatus.UPLOADING:
            return t("上传中")
        case UploadStatus.PUSHED:
            return t("✅️已上传")
        case UploadStatus.SKIPPED:
            return t("同路径同大小，已跳过")
        case UploadStatus.FAILED:
            return t("上传失败")
        case UploadStatus.LOCAL_MISSING:
            return t("⚠️本地已删除")
        case UploadStatus.LOCAL_MODIFIED:
            return t("⚠️本地已修改")
    return ""


# 状态列 tooltip 补充说明（文案单点定义，与枚举一起回退）；结构化 reason 优先。
def status_tooltip(status: UploadStatus) -> str:
    match status:
        case UploadStatus.LOCAL_MISSING:
            return t("本地文件已被外部删除或移动；推送时将失败")
        case UploadStatus.LOCAL_MODIFIED:
            return t("本地大小与上传记录不符，下次推送将重传")
        case UploadStatus.FAILED:
            return t("上传失败，可点「重推失败项」重试")
    return ""


@dataclass(frozen=True)
class UploadState:
    """状态 + 结构化原因。原因只用于提示，不参与任何状态判断。

    `batch` = 状态来源批次号（0 = 无批次上下文，如纯会话内待上传）；
    状态列文本格式 `「batch.N」, {status}`（R-H2），诚实呈现 provenance。
    """

    status: UploadStatus
    reason: str = ""
    batch: int = 0

    def text(self) -> str:
        if self.batch:
            return f"{status_text(self.status)},「batch.{self.batch}」"
        return status_text(self.status)


ERR_INVALID_PATH = "invalid_relative_path"
ERR_UNSUPPORTED_KIND = "unsupported_kind"
ERR_REMOTE_CONFLICT = "remote_path_conflict"


def entry_error_text(error_code: str) -> str:
    if error_code == ERR_INVALID_PATH:
        return t("无效的相对路径")
    if error_code == ERR_UNSUPPORTED_KIND:
        return t("不支持的上传类型")
    if error_code == ERR_REMOTE_CONFLICT:
        return t("远端路径冲突")
    return ""


@dataclass(frozen=True)
class UploadEntry:
    local_path: str
    remote_relative_path: str
    group_key: str
    book: str
    ep: str
    title: str
    kind: str
    library_root: str
    relative_path: str
    error_code: str = ""

    @property
    def is_uploadable(self) -> bool:
        return not self.error_code

    @property
    def error_text(self) -> str:
        return entry_error_text(self.error_code)

    def payload(self) -> dict:
        keys = ("local_path", "remote_relative_path", "book", "ep", "title", "kind", "library_root", "relative_path")
        return {key: getattr(self, key) for key in keys}


def map_snapshot(snapshot, mode: str) -> tuple[UploadEntry, ...]:
    root = str(snapshot.root)
    scan_mode = SCAN_MODE_OF[mode]
    entries = {}
    for source in snapshot.entries:
        if source.mode != scan_mode:
            continue
        local = str(source.local_path)
        relative = source.relative_path
        parts = relative.parts
        remote = f"{REMOTE_NAMESPACE}/{mode}/{'/'.join(parts)}"
        code = ""
        if relative.anchor or not parts or any(part in (".", "..") for part in parts):
            code = ERR_INVALID_PATH
        elif source.kind not in ("cbz", "dir"):
            code = ERR_UNSUPPORTED_KIND
        group = dirname(local) if len(parts) > 1 else local
        try:
            root_relative = Path(local).relative_to(root).as_posix()
        except ValueError:
            # 本地路径在库根之外（推送时由 pusher _collect 显式拒绝）：键取扫描侧相对路径兜底，
            # 不阻断投影——该条目不落地、无记录可匹配，键值实际惰性。
            root_relative = relative.as_posix()
        entries[local] = UploadEntry(
            local, remote, group, source.book, source.ep or "", source.ep or source.book, source.kind, root,
            root_relative, code,
        )
    return _mark_remote_conflicts(entries)


def map_episodes(library_root: str, rows, mode: str) -> tuple[UploadEntry, ...]:
    """`episodes` 表行 → 树条目（R-4 读取路径）。零文件系统访问。

    rows: `[(book, ep, relative_path, exist), ...]`（由 `SqlrV.get_library_entries` 提供）。
    kind 由路径后缀决定，与 `ScanStrategy` 的分流依据同源；`local_path` 由库根拼回，
    键与 `map_snapshot` 一致，选择集 / 历史匹配 / 推送 payload 全部照旧。
    """
    root = Path(library_root)
    library_root = str(root)
    entries = {}
    for book, ep, relative_path, _exist in rows:
        # 存库时已统一为 posix；按 / 切分以避开 Windows 反斜杠解析差异。
        parts = tuple(part for part in str(relative_path or "").split("/") if part)
        if not parts or any(part in (".", "..") for part in parts) or Path(relative_path).is_absolute():
            continue
        local = str(root.joinpath(*parts))
        kind = "cbz" if parts[-1].lower().endswith(".cbz") else "dir"
        _book, _ep = book, ep or ""
        # 目录/文件都有 name，章节展示名沿用 episodes 的 ep（strip_uuid 后），空则回退书名。
        title = _ep or _book
        # 本子侧 `_本子` / `_Doujinshi` 只是本地归属层：远端目标（D2）与分组层级都不含它。
        side = parts[0] in ERO_FOLDERS
        logical = parts[1:] if side else parts
        group = dirname(local) if len(logical) > 1 else local
        entries[local] = UploadEntry(
            local, f"{REMOTE_NAMESPACE}/{mode}/{'/'.join(logical)}", group, _book, _ep, title, kind,
            library_root, "/".join(parts),
        )
    return _mark_remote_conflicts(entries)


def _mark_remote_conflicts(entries: dict) -> tuple[UploadEntry, ...]:
    """同一远端目标出现多次 ⇒ 全部标冲突（两条路径不可能同步成功）。"""
    counts = Counter(item.remote_relative_path for item in entries.values())
    return tuple(replace(item, error_code=item.error_code or ERR_REMOTE_CONFLICT)
                 if counts[item.remote_relative_path] > 1 else item
                 for item in entries.values())
