from __future__ import annotations

from pathlib import Path

from utils.config import ori_path


def site_db_path(name: str) -> Path:
    """站点 db 落盘路径（单一事实源）：预处理下载目标与 GUI 侧挂载门读同一路径。"""
    return ori_path.joinpath(f"__temp/{name}.db")
