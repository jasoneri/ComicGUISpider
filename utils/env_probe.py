#!/usr/bin/python
# -*- coding: utf-8 -*-
"""Zero-UI-bloat runtime environment probing and sanitized diagnostic fingerprint."""
from __future__ import annotations

from dataclasses import dataclass
import errno
import logging
import os
from pathlib import Path
import platform
import sqlite3
import sys
import uuid

from utils.sql import WIN_MEDIUM_INTEGRITY_RID, get_windows_integrity_level

_logger = logging.getLogger(__name__)

_PROGRAM_FILES_SEGMENTS = frozenset({"program files", "program files (x86)"})
_PROGRAM_FILES_ENV_KEYS = ("ProgramFiles", "ProgramFiles(x86)", "ProgramW6432")
_ONEDRIVE_ENV_KEYS = ("OneDrive", "OneDriveConsumer", "OneDriveCommercial")

_IL_LABELS = {
    0x0000: "Untrusted",
    0x1000: "Low",
    0x2000: "Medium",
    0x2100: "MediumPlus",
    0x3000: "High",
    0x4000: "System",
}


@dataclass(frozen=True)
class DirProbeResult:
    path: Path
    writable: bool
    reason: str
    flags: tuple[str, ...]
    error: str = ""


@dataclass(frozen=True)
class EnvPreflightReport:
    fingerprint: str
    integrity_level: int | None
    low_integrity: bool
    sv_probe: DirProbeResult


def _is_under_root(target: Path, root_raw: str | None) -> bool:
    if not root_raw:
        return False
    norm_target = os.path.normcase(os.path.normpath(str(target)))
    norm_root = os.path.normcase(os.path.normpath(root_raw)).rstrip("\\/")
    if not norm_root:
        return False
    if norm_target == norm_root:
        return True
    return norm_target.startswith(norm_root + os.sep) or norm_target.startswith(norm_root + "/")


def _is_low_integrity(level: int | None) -> bool:
    return level is not None and level < WIN_MEDIUM_INTEGRITY_RID


def _format_integrity_level(level: int | None) -> str:
    if level is None:
        return "N/A"
    label = _IL_LABELS.get(level)
    if label is None:
        if level < WIN_MEDIUM_INTEGRITY_RID:
            label = "Low"
        elif level < 0x3000:
            label = "Medium"
        else:
            label = "High"
    return f"{label}(0x{level:04x})"


def _classify_conf_location(conf_dir_path: Path | str) -> str:
    p = Path(conf_dir_path)
    lower_parts = {part.lower() for part in p.parts}
    if "locallow" in lower_parts:
        return "LocalLow"
    if "local" in lower_parts or _is_under_root(p, os.environ.get("LOCALAPPDATA")):
        return "Local"
    return "Custom"


def detect_path_risk_flags(path: Path) -> tuple[str, ...]:
    """Detect environmental risk flags for a candidate path without touching disk."""
    p = Path(path)
    raw = str(path)
    flags: list[str] = []

    if _is_low_integrity(get_windows_integrity_level()):
        flags.append("low_integrity")

    lower_parts = tuple(part.lower() for part in p.parts)
    if (
        any(part in _PROGRAM_FILES_SEGMENTS for part in lower_parts)
        or any(_is_under_root(p, os.environ.get(key)) for key in _PROGRAM_FILES_ENV_KEYS)
    ):
        flags.append("program_files")

    if (
        any("onedrive" in part for part in lower_parts)
        or any(_is_under_root(p, os.environ.get(key)) for key in _ONEDRIVE_ENV_KEYS)
    ):
        flags.append("onedrive")

    if raw.startswith("\\\\") or raw.startswith("//") or str(p).startswith("\\\\"):
        flags.append("unc_network")

    return tuple(flags)


def probe_dir_writable(path: Path | str | None, *, create_if_missing: bool = True) -> DirProbeResult:
    """Verify real directory writability by creating and removing a temporary probe file."""
    if path is None or not str(path).strip():
        empty_flags = ("low_integrity",) if _is_low_integrity(get_windows_integrity_level()) else ()
        return DirProbeResult(
            path=Path(),
            writable=False,
            reason="empty",
            flags=empty_flags,
            error="empty path",
        )

    raw = str(path)
    p = Path(path)
    flags = detect_path_risk_flags(p)

    if sys.platform == "win32" and p.drive and not (raw.startswith("\\\\") or raw.startswith("//") or str(p).startswith("\\\\")):
        drive_root = Path(f"{p.drive}\\")
        try:
            drive_exists = drive_root.exists()
        except OSError as exc:
            return DirProbeResult(
                path=p,
                writable=False,
                reason="drive_missing",
                flags=flags,
                error=str(exc) or f"drive {p.drive} unavailable",
            )
        if not drive_exists:
            return DirProbeResult(
                path=p,
                writable=False,
                reason="drive_missing",
                flags=flags,
                error=f"drive {p.drive} does not exist",
            )

    try:
        if p.exists():
            if not p.is_dir():
                return DirProbeResult(
                    path=p,
                    writable=False,
                    reason="os_error",
                    flags=flags,
                    error="path is not a directory",
                )
        elif create_if_missing:
            p.mkdir(parents=True, exist_ok=True)
        else:
            return DirProbeResult(
                path=p,
                writable=False,
                reason="os_error",
                flags=flags,
                error="directory does not exist",
            )

        probe_file = p / f".cgs_write_probe_{os.getpid()}_{uuid.uuid4().hex[:8]}.tmp"
        fd: int | None = None
        try:
            fd = os.open(str(probe_file), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(fd, b"")
        finally:
            if fd is not None:
                try:
                    os.close(fd)
                except OSError as close_exc:
                    _logger.warning("failed closing write probe fd for %s: %s", probe_file, close_exc)
                try:
                    os.unlink(str(probe_file))
                except FileNotFoundError:
                    pass
                except OSError as unlink_exc:
                    _logger.warning("failed removing write probe file %s: %s", probe_file, unlink_exc)
    except (PermissionError, OSError) as exc:
        if _is_low_integrity(get_windows_integrity_level()):
            reason = "low_integrity"
            if "low_integrity" not in flags:
                flags = ("low_integrity", *flags)
        elif isinstance(exc, PermissionError) or getattr(exc, "errno", None) in (errno.EACCES, errno.EPERM):
            reason = "permission_denied"
        else:
            reason = "os_error"
        return DirProbeResult(
            path=p,
            writable=False,
            reason=reason,
            flags=flags,
            error=str(exc),
        )

    return DirProbeResult(
        path=p,
        writable=True,
        reason="ok",
        flags=flags,
        error="",
    )


def collect_env_fingerprint(conf_dir_path: Path | str, sv_path: Path | str | None) -> EnvPreflightReport:
    """Collect a sanitized one-line diagnostic fingerprint and sv_path writability report."""
    level = get_windows_integrity_level()
    low_integrity = _is_low_integrity(level)
    sv_probe = probe_dir_writable(sv_path, create_if_missing=True)

    merged_flags: list[str] = []
    if low_integrity:
        merged_flags.append("low_integrity")
    for flag in sv_probe.flags:
        if flag not in merged_flags:
            merged_flags.append(flag)

    os_label = platform.platform().replace("\r", " ").replace("\n", " ")
    py_ver = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
    il_label = _format_integrity_level(level)
    conf_loc = _classify_conf_location(conf_dir_path)
    flags_label = ",".join(merged_flags) if merged_flags else "none"

    fingerprint = (
        f"[env-fingerprint] os={os_label} py={py_ver} sqlite={sqlite3.sqlite_version} "
        f"il={il_label} conf_loc={conf_loc} sv_writable={sv_probe.writable} "
        f"sv_reason={sv_probe.reason} flags={flags_label}"
    )
    return EnvPreflightReport(
        fingerprint=fingerprint,
        integrity_level=level,
        low_integrity=low_integrity,
        sv_probe=sv_probe,
    )
