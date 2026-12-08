# -*- coding: utf-8 -*-
"""Windows illegal-character sanitizer, MAX_PATH (260-char) length guard, and cross-process atomic file I/O."""
from __future__ import annotations

import contextlib
import hashlib
import os
import re
import tempfile
import threading
import time
from pathlib import Path

DEFAULT_MAX_PATH = 247
_ILLEGAL_CHARS_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_WHITESPACE_RUN_RE = re.compile(r"\s+")
_UUID_SUFFIX_RE = re.compile(r"(\[[a-f0-9]{32}\])$", re.IGNORECASE)
WINDOWS_RESERVED_NAMES = frozenset({
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
})

_INPROC_LOCKS_GUARD = threading.Lock()
_INPROC_LOCKS: dict[str, threading.RLock] = {}


def _get_inproc_lock(lock_path: Path) -> threading.RLock:
    key = str(lock_path.resolve())
    with _INPROC_LOCKS_GUARD:
        lock = _INPROC_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _INPROC_LOCKS[key] = lock
        return lock


@contextlib.contextmanager
def cross_process_file_lock(target: Path | str, *, timeout: float = 10.0):
    """Acquire both an in-process RLock and an OS-level sibling .lock file."""
    target_path = Path(target)
    target_path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = target_path.with_name(f".{target_path.name}.lock")
    inproc_lock = _get_inproc_lock(lock_path)
    with inproc_lock:
        fh = open(lock_path, "a+b")
        locked = False
        try:
            if os.name == "nt":
                import msvcrt

                if os.fstat(fh.fileno()).st_size == 0:
                    fh.write(b"\0")
                    fh.flush()
                deadline = time.monotonic() + max(0.1, float(timeout))
                while True:
                    try:
                        fh.seek(0)
                        msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                        locked = True
                        break
                    except OSError:
                        if time.monotonic() >= deadline:
                            raise TimeoutError(f"timed out acquiring file lock: {lock_path}")
                        time.sleep(0.01)
            else:
                import fcntl

                fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
                locked = True
            yield
        finally:
            try:
                if locked:
                    if os.name == "nt":
                        import msvcrt

                        fh.seek(0)
                        msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
                    else:
                        import fcntl

                        fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
            finally:
                fh.close()


def atomic_write_bytes(target: Path | str, data: bytes) -> None:
    """Write bytes via a unique sibling temp file and atomically replace target, cleaning up on error."""
    dest = Path(target)
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_str = tempfile.mkstemp(prefix=f".{dest.name[:8]}.", suffix=".tmp", dir=str(dest.parent))
    tmp_path = Path(tmp_str)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
        for attempt in range(10):
            try:
                os.replace(tmp_path, dest)
                break
            except PermissionError:
                if attempt >= 9:
                    raise
                time.sleep(0.015)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


def atomic_write_text(target: Path | str, text: str, *, encoding: str = "utf-8") -> None:
    atomic_write_bytes(target, text.encode(encoding))


def _split_uuid_tail(stem: str) -> tuple[str, str]:
    match = _UUID_SUFFIX_RE.search(stem)
    if not match:
        return stem, ""
    return stem[: match.start()], match.group(1)


def _is_reserved_win_name(segment: str) -> bool:
    return segment.split(".", 1)[0].rstrip(" ").upper() in WINDOWS_RESERVED_NAMES


def sanitize_segment(name: str, *, replacement: str = "_", fallback: str = "_", is_file: bool = False) -> str:
    """Clean Windows illegal characters, control chars, trailing dots/spaces, and reserved device names."""
    raw = str(name or "")
    cleaned = _ILLEGAL_CHARS_RE.sub(replacement, raw)
    cleaned = _WHITESPACE_RUN_RE.sub(" ", cleaned).strip()
    if is_file and "." in cleaned and not cleaned.startswith("."):
        stem, ext = os.path.splitext(cleaned)
        ext = _ILLEGAL_CHARS_RE.sub("", ext).rstrip(" .")
        stem = stem.rstrip(" .")
        if _is_reserved_win_name(stem):
            stem = f"_{stem}"
        result = f"{stem or fallback}{ext}".rstrip(" .")
    else:
        body, uuid_tail = _split_uuid_tail(cleaned)
        body = body.rstrip(" .")
        if _is_reserved_win_name(body):
            body = f"_{body}"
        result = f"{body}{uuid_tail}".rstrip(" .")
        if _is_reserved_win_name(result):
            result = f"_{result}"
    return result or fallback


def truncate_segment(name: str, max_len: int, *, preserve_ext: bool = False) -> str:
    """Truncate a path segment to <= max_len while preserving [uuid]/extension and avoiding collisions."""
    max_len = int(max_len)
    if max_len < 1:
        raise ValueError(f"max_len must be >= 1, got {max_len}")
    text = str(name or "")
    if len(text) <= max_len:
        cleaned = text.rstrip(" .")
        if _is_reserved_win_name(cleaned):
            cleaned = (f"_{cleaned[:-1]}" if len(cleaned) >= max_len else f"_{cleaned}").rstrip(" .")
        return cleaned or ("_" if max_len >= 1 else "")

    ext = ""
    stem = text
    if preserve_ext and "." in text and not text.startswith("."):
        stem, ext = os.path.splitext(text)
        ext = ext.rstrip(" .")

    digest = hashlib.sha1(text.encode("utf-8", errors="surrogatepass")).hexdigest()
    short_hash = f"~{digest[:6]}"
    body, uuid_tail = _split_uuid_tail(stem)
    protected = f"{uuid_tail}{ext}"
    if len(protected) >= max_len:
        if ext and len(ext) < max_len:
            avail = max_len - len(ext)
            if avail >= len(short_hash) + 1:
                clipped_body = (body or uuid_tail)[: avail - len(short_hash)].rstrip(" .") or "_"
                cand = f"{clipped_body}{short_hash}{ext}".rstrip(" .")
            else:
                cand = f"{digest[:avail]}{ext}".rstrip(" .")
            if _is_reserved_win_name(cand):
                head_len = avail - 1
                if head_len >= len(short_hash) + 1:
                    clipped_body = (body or uuid_tail)[: head_len - len(short_hash)].rstrip(" .") or "_"
                    cand = f"_{clipped_body}{short_hash}{ext}".rstrip(" .")
                else:
                    cand = f"_{digest[:max(0, head_len)]}{ext}".rstrip(" .")
            return cand[:max_len].rstrip(" .") or "_"
        if max_len >= len(short_hash) + 1:
            clipped_body = (body or text)[: max_len - len(short_hash)].rstrip(" .") or "_"
            raw_clip = f"{clipped_body}{short_hash}".rstrip(" .")
        else:
            raw_clip = digest[:max_len]
        if _is_reserved_win_name(raw_clip):
            raw_clip = (f"_{raw_clip[:-1]}" if len(raw_clip) >= max_len else f"_{raw_clip}").rstrip(" .") or "_"
        return raw_clip[:max_len]

    budget = max_len - len(protected)
    if not uuid_tail:
        if budget >= len(short_hash) + 1:
            clipped_body = body[: budget - len(short_hash)].rstrip(" .") or "_"
            candidate = f"{clipped_body}{short_hash}{protected}".rstrip(" .")
        else:
            clipped_body = digest[:budget]
            candidate = f"{clipped_body}{protected}".rstrip(" .")
    else:
        clipped_body = body[:budget].rstrip(" .")
        candidate = f"{clipped_body}{protected}".rstrip(" .")

    if _is_reserved_win_name(candidate):
        if len(candidate) >= max_len and clipped_body:
            clipped_body = clipped_body[:-1].rstrip(" .")
        candidate = f"_{clipped_body}{protected}".rstrip(" .")
        if len(candidate) > max_len:
            candidate = candidate[:max_len].rstrip(" .")
    return candidate or "_"


def guard_folder_path(
    base_dir: Path | str,
    *segments: str,
    max_path: int = DEFAULT_MAX_PATH,
    reserve_filename_len: int = 24,
) -> Path:
    """Sanitize and truncate directory segments under base_dir so full path stays strictly <= max_path."""
    limit = int(max_path)
    base = Path(base_dir)
    if len(str(base)) > limit:
        raise ValueError(f"base_dir length ({len(str(base))}) exceeds max_path ({limit}): {base}")
    clean_segments = [sanitize_segment(seg) for seg in segments if str(seg or "").strip()]
    if not clean_segments:
        return base

    min_possible = len(str(base)) + 2 * len(clean_segments)
    effective_reserve = max(int(reserve_filename_len), 20)
    budget_total = limit - effective_reserve
    if budget_total < min_possible:
        raise ValueError(
            f"base_dir leaves insufficient room for {len(clean_segments)} segment(s) "
            f"with reserve={effective_reserve} within max_path={limit}: {base}"
        )

    candidate = base.joinpath(*clean_segments)
    if len(str(candidate)) <= budget_total:
        return candidate

    adjusted = list(clean_segments)
    for min_floor_mode in ("preserve_uuid", "strict"):
        for idx in range(len(adjusted) - 1, -1, -1):
            current_len = len(str(base.joinpath(*adjusted)))
            if current_len <= budget_total:
                break
            overflow = current_len - budget_total
            seg = adjusted[idx]
            _, uuid_tail = _split_uuid_tail(seg)
            if min_floor_mode == "preserve_uuid":
                min_seg_len = (len(uuid_tail) + 2) if uuid_tail else 8
            else:
                min_seg_len = 1
            target_len = max(min_seg_len, len(seg) - overflow)
            adjusted[idx] = truncate_segment(seg, target_len, preserve_ext=False)
        if len(str(base.joinpath(*adjusted))) <= budget_total:
            break

    final_path = base.joinpath(*adjusted)
    if len(str(final_path)) > budget_total:
        raise ValueError(
            f"guarded folder path still exceeds budget={budget_total} (max_path={limit}, reserve={effective_reserve}): {final_path}"
        )
    return final_path


def guard_file_path(folder: Path | str, filename: str, *, max_path: int = DEFAULT_MAX_PATH) -> Path:
    """Sanitize filename and enforce full file path length strictly <= max_path."""
    limit = int(max_path)
    folder_path = Path(folder)
    clean_name = sanitize_segment(filename, is_file=True)
    full = folder_path.joinpath(clean_name)
    if len(str(full)) <= limit:
        return full
    overhead = len(str(folder_path)) + 1
    name_budget = limit - overhead
    ext = os.path.splitext(clean_name)[1] if "." in clean_name and not clean_name.startswith(".") else ""
    min_needed = (len(ext) + 1) if ext else 1
    if name_budget < min_needed:
        raise ValueError(
            f"folder path leaves insufficient room ({name_budget}) for {clean_name!r} within max_path={limit}: {folder_path}"
        )
    truncated_name = truncate_segment(clean_name, name_budget, preserve_ext=True)
    result = folder_path.joinpath(truncated_name)
    if len(str(result)) > limit:
        raise ValueError(f"guarded file path exceeds max_path={limit}: {result}")
    return result
