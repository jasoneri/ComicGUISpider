# -*- coding: utf-8 -*-
"""Out-of-process postprocessing worker: CBZ packing, WebP/AVIF conversion, corrupt-page manifest."""
from __future__ import annotations

import atexit
from concurrent.futures import Future, ProcessPoolExecutor, wait as wait_futures
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import tempfile
import threading
from typing import Any, Iterable
import zipfile

from PIL import Image

from utils.path_guard import atomic_write_text, cross_process_file_lock, guard_file_path

try:
    import pillow_avif  # noqa: F401
except ImportError:
    pillow_avif = None

IMAGE_EXTENSIONS = frozenset({".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp", ".avif", ".tiff", ".tif"})
VALID_IMAGE_FORMATS = frozenset({"keep", "webp", "avif"})
MISSING_PAGES_FILENAME = "missing_pages.json"


class CorruptImageError(RuntimeError):
    """Raised when corrupt images are found and skip_corrupt is disabled."""


def _read_cgs_cfg_value(attr_names: tuple[str, ...], item_key: str, default: Any) -> Any:
    from utils.config.qc import cgs_cfg

    for attr in attr_names:
        item = getattr(cgs_cfg, attr, None)
        if item is not None and hasattr(item, "value"):
            return item.value
    for name in dir(type(cgs_cfg)):
        item = getattr(type(cgs_cfg), name, None)
        if getattr(item, "key", None) == item_key and hasattr(item, "value"):
            return item.value
    return default


def get_postprocess_image_format() -> str:
    raw = str(_read_cgs_cfg_value(("postprocessImageFormat",), "Postprocess.ImageFormat", "keep") or "keep").strip().lower()
    return raw if raw in VALID_IMAGE_FORMATS else "keep"


def get_postprocess_skip_corrupt() -> bool:
    return bool(_read_cgs_cfg_value(("postprocessSkipCorrupt",), "Postprocess.SkipCorruptPages", False))


def _verify_image(path: Path) -> tuple[bool, str]:
    try:
        with Image.open(path) as img:
            img.verify()
        with Image.open(path) as img:
            img.load()
        return True, ""
    except Exception as exc:
        return False, f"{type(exc).__name__}: {exc}"


def _resolve_convert_target(path: Path, ext: str) -> Path:
    target = guard_file_path(path.parent, f"{path.stem}{ext}")
    if target == path or not target.exists():
        return target
    src_ext_tag = path.suffix.lstrip(".").lower() or "img"
    candidate = guard_file_path(path.parent, f"{path.stem}_{src_ext_tag}{ext}")
    if not candidate.exists() or candidate == path:
        return candidate
    idx = 2
    while True:
        numbered = guard_file_path(path.parent, f"{path.stem}_{src_ext_tag}_{idx}{ext}")
        if not numbered.exists() or numbered == path:
            return numbered
        idx += 1


def _convert_image(path: Path, target_format: str) -> Path:
    fmt_map = {"webp": ("WEBP", ".webp"), "avif": ("AVIF", ".avif")}
    pil_fmt, ext = fmt_map[target_format]
    if path.suffix.lower() == ext:
        return path
    with Image.open(path) as img:
        is_animated = bool(getattr(img, "is_animated", False)) and int(getattr(img, "n_frames", 1) or 1) > 1
        if is_animated and target_format != "webp":
            return path
        target = _resolve_convert_target(path, ext)
        fd, tmp_str = tempfile.mkstemp(prefix=f".{target.stem[:6]}.", suffix=f".tmp{ext}", dir=str(target.parent))
        os.close(fd)
        tmp_target = Path(tmp_str)
        try:
            if is_animated:
                img.save(tmp_target, format=pil_fmt, save_all=True, quality=85)
            else:
                has_alpha = img.mode in ("RGBA", "LA", "PA") or (img.mode == "P" and "transparency" in img.info)
                if img.mode not in ("RGB", "RGBA"):
                    converted = img.convert("RGBA" if has_alpha else "RGB")
                else:
                    converted = img
                converted.save(tmp_target, format=pil_fmt, quality=85)
            if not tmp_target.exists() or tmp_target.stat().st_size == 0:
                raise RuntimeError(f"converted image is empty: {target}")
            os.replace(tmp_target, target)
        except BaseException:
            tmp_target.unlink(missing_ok=True)
            raise
    if target != path:
        path.unlink(missing_ok=True)
    return target


def _write_missing_manifest(
    dest_dir: Path,
    book_name: str,
    missing: list[dict[str, Any]],
    *,
    episode_name: str | None = None,
) -> Path:
    dest_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = dest_dir.joinpath(MISSING_PAGES_FILENAME)
    stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
    with cross_process_file_lock(manifest_path):
        if episode_name is not None:
            existing: dict[str, Any] = {}
            if manifest_path.is_file():
                try:
                    loaded = json.loads(manifest_path.read_text(encoding="utf-8", errors="replace") or "{}")
                    if isinstance(loaded, dict):
                        existing = loaded
                except json.JSONDecodeError:
                    existing = {}
            episodes_map = dict(existing.get("episodes")) if isinstance(existing.get("episodes"), dict) else {}
            episodes_map[episode_name] = [{**entry, "episode": episode_name} for entry in missing]
            aggregated = [
                item for ep_items in episodes_map.values() if isinstance(ep_items, list) for item in ep_items
            ]
            payload = {
                "book": book_name,
                "generated_at": stamp,
                "episodes": episodes_map,
                "missing_count": len(aggregated),
                "missing_pages": aggregated,
            }
        else:
            payload = {
                "book": book_name,
                "generated_at": stamp,
                "missing_count": len(missing),
                "missing_pages": missing,
            }
        atomic_write_text(manifest_path, json.dumps(payload, ensure_ascii=False, indent=2))
    return manifest_path


def run_postprocess_job(
    src_dir: str | Path,
    *,
    is_ep: bool = False,
    create_cbz: bool = True,
    image_format: str = "keep",
    skip_corrupt: bool = False,
    expected_pages: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Isolated postprocess entry (safe to run inside ProcessPoolExecutor)."""
    src = Path(src_dir)
    if not src.exists() or not src.is_dir():
        raise FileNotFoundError(f"postprocess source directory missing: {src}")

    fmt = str(image_format or "keep").strip().lower()
    if fmt not in VALID_IMAGE_FORMATS:
        raise ValueError(f"unsupported postprocess image_format: {image_format!r}")

    missing_entries: list[dict[str, Any]] = []
    files = sorted(item for item in src.iterdir() if item.is_file() and not item.name.startswith("."))
    image_files = [item for item in files if item.suffix.lower() in IMAGE_EXTENSIONS]
    present_names = {item.name for item in image_files}

    # Record expected pages that failed to download before postprocessing.
    for spec in expected_pages or []:
        if not isinstance(spec, dict):
            continue
        fname = str(spec.get("filename") or "")
        if fname and fname not in present_names:
            missing_entries.append({
                "page": spec.get("page"),
                "filename": fname,
                "url": str(spec.get("url") or ""),
                "reason": str(spec.get("reason") or "missing"),
            })

    valid_images: list[Path] = []
    corrupt_count = 0
    for img_path in image_files:
        ok, err = _verify_image(img_path)
        if not ok:
            corrupt_count += 1
            if not skip_corrupt:
                raise CorruptImageError(f"corrupt image {img_path.name}: {err}")
            missing_entries.append({
                "page": img_path.stem,
                "filename": img_path.name,
                "url": "",
                "reason": f"corrupt: {err}",
            })
            img_path.unlink(missing_ok=True)
            continue
        valid_images.append(img_path)

    converted_count = 0
    if fmt in ("webp", "avif"):
        for img_path in list(valid_images):
            try:
                new_path = _convert_image(img_path, fmt)
                if new_path != img_path:
                    converted_count += 1
            except Exception as exc:
                corrupt_count += 1
                if not skip_corrupt:
                    raise CorruptImageError(f"convert failed for {img_path.name}: {exc}") from exc
                missing_entries.append({
                    "page": img_path.stem,
                    "filename": img_path.name,
                    "url": "",
                    "reason": f"convert_error: {exc}",
                })

    output_path: Path = src
    manifest_path: Path | None = None
    if create_cbz:
        target_cbz = guard_file_path(src.parent, f"{src.name}.cbz") if is_ep else guard_file_path(src, f"{src.name}.cbz")
        pack_files = [
            item
            for item in sorted(src.iterdir())
            if item.is_file()
            and item != target_cbz
            and item.suffix.lower() != ".cbz"
            and item.name != MISSING_PAGES_FILENAME
            and not item.name.startswith(".")
        ]
        fd, tmp_cbz_str = tempfile.mkstemp(prefix=".pp_", suffix=".cbz.tmp", dir=str(src.parent))
        os.close(fd)
        tmp_cbz = Path(tmp_cbz_str)
        try:
            with zipfile.ZipFile(tmp_cbz, "w", zipfile.ZIP_DEFLATED) as zipf:
                for item in pack_files:
                    zipf.write(item, arcname=item.name)
            with zipfile.ZipFile(tmp_cbz, "r") as verify_zf:
                bad_member = verify_zf.testzip()
                if bad_member is not None:
                    raise RuntimeError(f"corrupt cbz archive entry: {bad_member}")
            if not is_ep:
                os.replace(tmp_cbz, target_cbz)
                for item in pack_files:
                    if item != target_cbz:
                        item.unlink(missing_ok=True)
                output_path = target_cbz
                manifest_dir = src
            else:
                os.replace(tmp_cbz, target_cbz)
                for item in pack_files:
                    item.unlink(missing_ok=True)
                if next(src.iterdir(), None) is None:
                    src.rmdir()
                output_path = target_cbz
                manifest_dir = src.parent
        except BaseException:
            tmp_cbz.unlink(missing_ok=True)
            raise
    else:
        manifest_dir = src.parent if is_ep else src

    if missing_entries and skip_corrupt:
        book_label = src.parent.name if is_ep else src.name
        manifest_path = _write_missing_manifest(
            manifest_dir,
            book_label,
            missing_entries,
            episode_name=src.name if is_ep else None,
        )

    return {
        "ok": True,
        "output_path": str(output_path),
        "converted_count": converted_count,
        "corrupt_count": corrupt_count,
        "missing_pages_path": str(manifest_path) if manifest_path else None,
        "missing_pages": missing_entries,
    }


class PostprocessExecutor:
    """Process-pool owner for non-blocking postprocessing off the GUI/reactor thread."""

    def __init__(self, max_workers: int = 2) -> None:
        self._max_workers = max(1, int(max_workers))
        self._pool: ProcessPoolExecutor | None = None
        self._lock = threading.Lock()
        self._pending: set[Future] = set()

    def _ensure_pool(self) -> ProcessPoolExecutor:
        if self._pool is None:
            self._pool = ProcessPoolExecutor(max_workers=self._max_workers)
        return self._pool

    def _discard_future(self, fut: Future) -> None:
        with self._lock:
            self._pending.discard(fut)

    def submit(
        self,
        src_dir: str | Path,
        *,
        is_ep: bool = False,
        create_cbz: bool = True,
        image_format: str | None = None,
        skip_corrupt: bool | None = None,
        expected_pages: list[dict[str, Any]] | None = None,
    ) -> Future:
        fmt = get_postprocess_image_format() if image_format is None else image_format
        skip = get_postprocess_skip_corrupt() if skip_corrupt is None else bool(skip_corrupt)
        with self._lock:
            fut = self._ensure_pool().submit(
                run_postprocess_job,
                str(src_dir),
                is_ep=is_ep,
                create_cbz=create_cbz,
                image_format=fmt,
                skip_corrupt=skip,
                expected_pages=expected_pages,
            )
            self._pending.add(fut)
        fut.add_done_callback(self._discard_future)
        return fut

    def has_pending(self) -> bool:
        with self._lock:
            return any(not f.done() for f in self._pending)

    def wait_pending(self, futures: Iterable[Future] | None = None, timeout: float | None = None) -> list[BaseException]:
        if futures is None:
            with self._lock:
                all_targets = list(self._pending)
        else:
            all_targets = list(futures)
        if not all_targets:
            return []
        pending_targets = [f for f in all_targets if not f.done()]
        done_set: set[Future] = set()
        if pending_targets:
            done_set, _ = wait_futures(pending_targets, timeout=timeout)
        errors: list[BaseException] = []
        for fut in all_targets:
            if (fut.done() or fut in done_set) and not fut.cancelled():
                exc = fut.exception()
                if exc is not None:
                    errors.append(exc)
        return errors

    def shutdown(self, wait: bool = True) -> None:
        with self._lock:
            pool = self._pool
            self._pool = None
            self._pending.clear()
        if pool is not None:
            pool.shutdown(wait=wait)


_EXECUTOR_LOCK = threading.Lock()
_DEFAULT_EXECUTOR: PostprocessExecutor | None = None


def get_postprocess_executor() -> PostprocessExecutor:
    global _DEFAULT_EXECUTOR
    with _EXECUTOR_LOCK:
        if _DEFAULT_EXECUTOR is None:
            _DEFAULT_EXECUTOR = PostprocessExecutor()
        return _DEFAULT_EXECUTOR


def _atexit_shutdown_executor() -> None:
    with _EXECUTOR_LOCK:
        executor = _DEFAULT_EXECUTOR
    if executor is not None:
        executor.shutdown(wait=executor.has_pending())


atexit.register(_atexit_shutdown_executor)
