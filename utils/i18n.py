# -*- coding: utf-8 -*-
"""Qt-native natural-source i18n runtime for ComicGUISpider.

Source strings in Python/JS/HTML are written directly in Simplified Chinese
(``zh_CN``) with zero manual translation key naming. Translations for other
locales (currently ``en_US``) are tracked as plain-text Qt Linguist ``.ts``
files under ``assets/i18n/`` and compiled on demand (at first init or in the
background during language-switch countdown) to gitignored ``.qm`` catalogs
loaded by native Qt ``QTranslator``. An in-memory ``.ts`` ``QTranslator``
subclass serves as fallback only if compilation or cache writes fail.

Module import is strictly stdlib-only so GUI, Spider, CLI, ``crawl_only``,
``server``, and headless tests pay zero startup cost.
"""
from __future__ import annotations

from collections.abc import Mapping
import ctypes
import hashlib
import locale
import logging
import os
from pathlib import Path
import struct
import sys
import tempfile
import threading
import time
import xml.etree.ElementTree as ET
from typing import Any

SOURCE_LANG = "zh_CN"
DEFAULT_CONTEXT = "CGS"
SUPPORTED_LANGUAGES: tuple[str, ...] = ("zh_CN", "en_US")

_REPO_ROOT = Path(__file__).resolve().parent.parent
I18N_DIR = _REPO_ROOT / "assets" / "i18n"
_QM_CACHE_DIR: Path | None = None
_LOG = logging.getLogger(__name__)
_QM_MAGIC = bytes.fromhex("3cb86418caef9c95cd211cbf60a1bddd")

_TsValue = str | tuple[str, ...]
_TsCatalog = tuple[dict[str, dict[str, _TsValue]], dict[tuple[str, str, str], _TsValue]]
_EMPTY_CATALOG: _TsCatalog = ({}, {})

_LOCK = threading.RLock()
_COMPILE_LOCK = threading.Lock()
_current_lang: str = ""
_qt_translators: dict[str, tuple[tuple[int, int], Any]] = {}
_ts_cache: dict[str, tuple[tuple[int, int], _TsCatalog]] = {}
_ts_translator_cls: type | None = None


def ts_path(lang: str) -> Path:
    return I18N_DIR / f"cgs.{lang}.ts"


def _fallback_qm_cache_dir() -> Path:
    if _QM_CACHE_DIR is not None:
        return _QM_CACHE_DIR
    override = os.environ.get("CGS_I18N_CACHE_DIR", "").strip()
    if override:
        return Path(override)
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local"))
        return base / "CGS" / "i18n"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Caches" / "CGS" / "i18n"
    base = Path(os.environ.get("XDG_CACHE_HOME") or (Path.home() / ".cache"))
    return base / "CGS" / "i18n"


def _qm_candidate_dirs() -> list[Path]:
    dirs = [I18N_DIR]
    fallback = _fallback_qm_cache_dir()
    if fallback != I18N_DIR:
        dirs.append(fallback)
    return dirs


def qm_path(lang: str) -> Path:
    """Return the active compiled ``.qm`` path (in ``I18N_DIR`` or user cache dir)."""
    filename = f"cgs.{lang}.qm"
    for directory in _qm_candidate_dirs():
        candidate = directory / filename
        if candidate.is_file():
            return candidate
    return I18N_DIR / filename


def _qm_hash_path(qm_file: Path) -> Path:
    return qm_file.with_name(f"{qm_file.name}.hash")


def _atomic_write_bytes(target: Path, data: bytes) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_str = tempfile.mkstemp(prefix=f".{target.name[:12]}.", suffix=".tmp", dir=str(target.parent))
    tmp_path = Path(tmp_str)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
        for attempt in range(10):
            try:
                os.replace(tmp_path, target)
                return
            except PermissionError:
                if attempt >= 9:
                    raise
                time.sleep(0.015)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


def _qt_elf_hash(data: bytes) -> int:
    """Qt's ``elfHash`` used by ``QTranslator`` to index ``.qm`` message entries."""
    h = 0
    for b in data:
        h = ((h << 4) + b) & 0xFFFFFFFF
        g = h & 0xF0000000
        if g:
            h ^= g >> 24
        h &= ~g & 0xFFFFFFFF
    return h or 1


def compile_ts_to_qm_bytes(ts_file: Path, lang: str = "", *, ts_bytes: bytes | None = None) -> bytes:
    """Compile a Qt Linguist ``.ts`` XML file into native Qt ``.qm`` binary bytes.

    Pure-Python zero-dependency compiler producing Qt ``QTranslator``-native
    sections: Language (``0xa7``), Hashes (``0x42``), Messages (``0x69``), and
    English NumerusRules (``0x88``).
    """
    raw = ts_bytes if ts_bytes is not None else ts_file.read_bytes()
    root = ET.fromstring(raw)
    if root.tag != "TS":
        raise ValueError(f"Unexpected root tag {root.tag!r} in i18n catalog {ts_file} (expected 'TS')")

    lang_str = lang or (root.get("language") or "").strip()
    msg_buf = bytearray()
    hash_entries: list[tuple[int, int]] = []

    for ctx_el in root.findall("context"):
        name_el = ctx_el.find("name")
        ctx_name = (name_el.text or "").strip() if name_el is not None else DEFAULT_CONTEXT
        if not ctx_name:
            ctx_name = DEFAULT_CONTEXT
        ctx_bytes = ctx_name.encode("utf-8")

        for msg_el in ctx_el.findall("message"):
            src_el = msg_el.find("source")
            tr_el = msg_el.find("translation")
            if src_el is None or tr_el is None:
                continue
            src_text = src_el.text or ""
            if not src_text:
                continue
            if tr_el.get("type", "") in ("unfinished", "vanished", "obsolete"):
                continue

            numerus_els = tr_el.findall("numerusform")
            if numerus_els or msg_el.get("numerus") == "yes":
                forms = [(el.text or "") for el in numerus_els]
                if not any(forms):
                    continue
            else:
                tr_text = tr_el.text or ""
                if not tr_text:
                    continue
                forms = [tr_text]

            comment_el = msg_el.find("comment")
            comment = (comment_el.text or "") if comment_el is not None else ""
            src_bytes = src_text.encode("utf-8")
            comment_bytes = comment.encode("utf-8")

            offset = len(msg_buf)
            for form in forms:
                form_bytes = form.encode("utf-16-be")
                msg_buf.append(0x03)
                msg_buf.extend(struct.pack(">I", len(form_bytes)))
                msg_buf.extend(form_bytes)
            msg_buf.append(0x08)
            msg_buf.extend(struct.pack(">I", len(comment_bytes)))
            msg_buf.extend(comment_bytes)
            msg_buf.append(0x06)
            msg_buf.extend(struct.pack(">I", len(src_bytes)))
            msg_buf.extend(src_bytes)
            msg_buf.append(0x07)
            msg_buf.extend(struct.pack(">I", len(ctx_bytes)))
            msg_buf.extend(ctx_bytes)
            msg_buf.append(0x01)
            hash_entries.append((_qt_elf_hash(src_bytes + comment_bytes), offset))

    if not hash_entries:
        return b""

    hash_entries.sort(key=lambda pair: (pair[0], pair[1]))
    hash_buf = b"".join(struct.pack(">II", h, off) for h, off in hash_entries)

    out = bytearray(_QM_MAGIC)

    def _append_section(tag: int, payload: bytes) -> None:
        out.append(tag)
        out.extend(struct.pack(">I", len(payload)))
        out.extend(payload)

    if lang_str:
        _append_section(0xA7, lang_str.encode("utf-8"))
    _append_section(0x42, hash_buf)
    _append_section(0x69, bytes(msg_buf))
    if lang_str.lower().startswith("en"):
        # Qt numerus bytecode: Q_EQ(0x01) 1 -> singular form 0 when n == 1, plural form 1 otherwise.
        _append_section(0x88, b"\x01\x01")
    return bytes(out)


def _is_qm_fresh(qm_file: Path, expected_sha: str) -> bool:
    hash_file = _qm_hash_path(qm_file)
    try:
        if not (qm_file.is_file() and hash_file.is_file()):
            return False
        if qm_file.stat().st_size <= len(_QM_MAGIC):
            return False
        if hash_file.read_text(encoding="utf-8").strip() != expected_sha:
            return False
        with qm_file.open("rb") as handle:
            return handle.read(len(_QM_MAGIC)) == _QM_MAGIC
    except OSError:
        return False


def ensure_qm_compiled(lang: str) -> Path | None:
    """Ensure a fresh gitignored ``.qm`` catalog exists for ``lang`` and return its path.

    Compiles ``assets/i18n/cgs.<lang>.ts`` atomically on first use or when the
    ``.ts`` SHA-256 changes. Prefers ``assets/i18n/`` when writable and falls
    back to the per-user cache directory on read-only installs. Returns ``None``
    (logging a warning) if the ``.ts`` is missing/corrupt or no cache directory
    is writable.
    """
    target_lang = normalize_language(lang)
    if target_lang == SOURCE_LANG:
        return None
    ts_file = ts_path(target_lang)
    if not ts_file.is_file():
        return None

    with _COMPILE_LOCK:
        try:
            ts_bytes = ts_file.read_bytes()
        except OSError as exc:
            _LOG.warning("Failed to read i18n source %s: %s", ts_file, exc)
            return None

        ts_sha = hashlib.sha256(ts_bytes).hexdigest()
        filename = f"cgs.{target_lang}.qm"
        candidates = _qm_candidate_dirs()
        for directory in candidates:
            existing = directory / filename
            if _is_qm_fresh(existing, ts_sha):
                return existing

        try:
            qm_bytes = compile_ts_to_qm_bytes(ts_file, lang=target_lang, ts_bytes=ts_bytes)
        except (ET.ParseError, ValueError, OSError) as exc:
            _LOG.warning("Failed to compile i18n catalog %s: %s", ts_file, exc)
            return None

        if not qm_bytes:
            return None

        for directory in candidates:
            dest = directory / filename
            try:
                _atomic_write_bytes(dest, qm_bytes)
                _atomic_write_bytes(_qm_hash_path(dest), (ts_sha + "\n").encode("utf-8"))
                return dest
            except OSError as exc:
                _LOG.warning("Could not write compiled i18n catalog %s: %s", dest, exc)
        return None


def compile_qm_async(lang: str) -> threading.Thread | None:
    """Start background ``.qm`` compilation for ``lang`` (e.g. during restart countdown)."""
    target_lang = normalize_language(lang)
    if target_lang == SOURCE_LANG or not ts_path(target_lang).is_file():
        return None

    def _worker() -> None:
        try:
            ensure_qm_compiled(target_lang)
        except Exception as exc:  # noqa: BLE001
            _LOG.warning("Background .qm compilation failed for %s: %s", target_lang, exc)

    thread = threading.Thread(
        target=_worker,
        name=f"cgs-i18n-compile-{target_lang}",
        daemon=True,
    )
    thread.start()
    return thread


def normalize_language(lang: str | None) -> str:
    """Normalize a locale string to a supported CGS language code."""
    if not lang:
        return detect_system_language()
    cleaned = str(lang).strip().replace("-", "_")
    if not cleaned:
        return detect_system_language()
    if cleaned in SUPPORTED_LANGUAGES:
        return cleaned
    if ts_path(cleaned).is_file():
        return cleaned
    low = cleaned.lower()
    if low == "zh" or low.startswith(("zh_cn", "zh_hans", "zh_sg", "chinese (simplified)")):
        return "zh_CN"
    if low.startswith(("en", "english")):
        return "en_US"
    return "en_US"


def detect_system_language() -> str:
    """Detect the OS UI language without eagerly importing PySide6."""
    qt_core = sys.modules.get("PySide6.QtCore")
    if qt_core is not None and hasattr(qt_core, "QLocale"):
        return normalize_language(qt_core.QLocale.system().name())

    if sys.platform == "win32":
        try:
            lcid = ctypes.windll.kernel32.GetUserDefaultUILanguage()
            win_name = locale.windows_locale.get(lcid)
            if win_name:
                return normalize_language(win_name)
        except (AttributeError, OSError):
            pass

    for env_key in ("LC_ALL", "LC_MESSAGES", "LANG"):
        raw = os.environ.get(env_key, "").strip()
        if raw and raw.upper() not in ("C", "POSIX"):
            return normalize_language(raw.split(".", 1)[0])

    loc_name, _ = locale.getlocale()
    if loc_name:
        return normalize_language(loc_name)
    return "en_US"


def get_language() -> str:
    """Return the active normalized language code (e.g. ``zh_CN`` or ``en_US``)."""
    global _current_lang
    with _LOCK:
        if not _current_lang:
            _current_lang = detect_system_language()
        return _current_lang


def _file_signature(path: Path) -> tuple[int, int] | None:
    try:
        st = path.stat()
    except OSError:
        return None
    return (st.st_mtime_ns, st.st_size)


def _parse_ts_file(path: Path) -> _TsCatalog | None:
    """Parse a Qt Linguist ``.ts`` XML file into ``(messages, disambiguated)``."""
    try:
        tree = ET.parse(path)
    except (ET.ParseError, OSError) as exc:
        _LOG.warning("Failed to parse i18n catalog %s: %s", path, exc)
        return None

    root = tree.getroot()
    if root.tag != "TS":
        _LOG.warning("Unexpected root tag %r in i18n catalog %s (expected 'TS')", root.tag, path)
        return None

    messages: dict[str, dict[str, _TsValue]] = {}
    disambiguated: dict[tuple[str, str, str], _TsValue] = {}
    for ctx_el in root.findall("context"):
        name_el = ctx_el.find("name")
        ctx_name = (name_el.text or "").strip() if name_el is not None else DEFAULT_CONTEXT
        if not ctx_name:
            ctx_name = DEFAULT_CONTEXT
        entries = messages.setdefault(ctx_name, {})
        for msg_el in ctx_el.findall("message"):
            src_el = msg_el.find("source")
            tr_el = msg_el.find("translation")
            if src_el is None or tr_el is None:
                continue
            src_text = src_el.text or ""
            if not src_text:
                continue
            tr_type = tr_el.get("type", "")
            if tr_type in ("unfinished", "vanished", "obsolete"):
                continue
            numerus_els = tr_el.findall("numerusform")
            if numerus_els or msg_el.get("numerus") == "yes":
                forms = tuple((el.text or "") for el in numerus_els)
                if not any(forms):
                    continue
                value: _TsValue = forms
            else:
                tr_text = tr_el.text or ""
                if not tr_text:
                    continue
                value = tr_text
            comment_el = msg_el.find("comment")
            comment = (comment_el.text or "") if comment_el is not None else ""
            if comment:
                disambiguated[(ctx_name, src_text, comment)] = value
            else:
                entries[src_text] = value

    return messages, disambiguated


def _load_ts_catalog(lang: str) -> _TsCatalog:
    """Load ``assets/i18n/cgs.<lang>.ts`` with mtime/size caching."""
    path = ts_path(lang)
    sig = _file_signature(path)
    if sig is None:
        return _EMPTY_CATALOG

    with _LOCK:
        cached = _ts_cache.get(lang)
        if cached is not None and cached[0] == sig:
            return cached[1]

    catalog = _parse_ts_file(path)
    if catalog is None:
        return _EMPTY_CATALOG

    with _LOCK:
        _ts_cache[lang] = (sig, catalog)
    return catalog


def _select_form(value: _TsValue, n: int) -> str:
    if isinstance(value, tuple):
        if n < 0 or len(value) == 1:
            return value[0]
        return value[0] if n == 1 else value[min(1, len(value) - 1)]
    return value


def _catalog_lookup(
    catalog: _TsCatalog,
    context: str,
    source: str,
    disambiguation: str = "",
    n: int = -1,
) -> str | None:
    messages, disambiguated = catalog
    if disambiguation:
        hit = disambiguated.get((context, source, disambiguation))
        if hit is not None:
            return _select_form(hit, n)
    hit = messages.get(context, {}).get(source)
    if hit is not None:
        return _select_form(hit, n)
    return None


def _get_ts_translator_class() -> type | None:
    """Lazily define a lightweight ``QTranslator`` subclass backed by ``.ts`` XML."""
    global _ts_translator_cls
    with _LOCK:
        if _ts_translator_cls is not None:
            return _ts_translator_cls

    try:
        from PySide6.QtCore import QTranslator
    except ImportError:
        return None

    class _TsTranslator(QTranslator):
        def __init__(self, target_lang: str, catalog: _TsCatalog, file_path: str = "", parent: Any = None) -> None:
            super().__init__(parent)
            self._lang = target_lang
            self._catalog = catalog
            self._file_path = file_path

        def isEmpty(self) -> bool:
            return not (any(self._catalog[0].values()) or bool(self._catalog[1]))

        def language(self) -> str:
            return self._lang

        def filePath(self) -> str:
            return self._file_path

        def translate(
            self,
            context: str,
            sourceText: str,
            disambiguation: str | None = None,
            n: int = -1,
        ) -> str | None:
            if not sourceText:
                return None
            # Return None on miss so Qt falls through to FluentTranslator / source text.
            return _catalog_lookup(self._catalog, context or DEFAULT_CONTEXT, sourceText, disambiguation or "", n)

    with _LOCK:
        if _ts_translator_cls is None:
            _ts_translator_cls = _TsTranslator
        return _ts_translator_cls


def _get_qt_translator(lang: str) -> Any | None:
    """Return a cached native ``QTranslator`` for ``lang`` compiled on demand from ``.ts``.

    Compiles ``cgs.<lang>.ts`` to a gitignored ``.qm`` when absent or stale and
    loads it via Qt's native ``QTranslator.load()``. Falls back to the in-memory
    ``_TsTranslator`` subclass (with a logged warning) only if compilation or
    disk caching fails.
    """
    if lang == SOURCE_LANG:
        return None
    ts_file = ts_path(lang)
    sig = _file_signature(ts_file)
    if sig is None:
        return None

    with _LOCK:
        cached = _qt_translators.get(lang)
        if cached is not None and cached[0] == sig:
            return cached[1]

    try:
        from PySide6.QtCore import QTranslator
    except ImportError:
        return None

    tr: Any | None = None
    compiled = ensure_qm_compiled(lang)
    if compiled is not None:
        native_tr = QTranslator()
        if native_tr.load(str(compiled)) and not native_tr.isEmpty():
            tr = native_tr
        else:
            _LOG.warning(
                "Native QTranslator failed to load %s; falling back to in-memory .ts translator",
                compiled,
            )

    if tr is None:
        tr_cls = _get_ts_translator_class()
        if tr_cls is None:
            return None
        catalog = _load_ts_catalog(lang)
        fallback_tr = tr_cls(lang, catalog, str(ts_file))
        if fallback_tr.isEmpty():
            return None
        _LOG.warning("Using in-memory .ts QTranslator fallback for %s", lang)
        tr = fallback_tr

    with _LOCK:
        _qt_translators[lang] = (sig, tr)
    return tr


def _lookup_in_ts(text: str, context: str, lang: str, n: int = -1) -> str:
    catalog = _load_ts_catalog(lang)
    translated = _catalog_lookup(catalog, context, text, n=n)
    if translated is None and context != DEFAULT_CONTEXT:
        translated = _catalog_lookup(catalog, DEFAULT_CONTEXT, text, n=n)
    if not translated:
        return text
    if n >= 0 and "%n" in translated:
        return translated.replace("%n", str(n))
    return translated


def _lookup(text: str, context: str, lang: str, n: int = -1) -> str:
    if not text or lang == SOURCE_LANG:
        return text
    return _lookup_in_ts(text, context, lang, n=n)


def _format_text(template: str, args: tuple[Any, ...], kwargs: dict[str, Any]) -> str:
    if args:
        if len(args) == 1 and isinstance(args[0], Mapping) and "%(" in template:
            template = template % args[0]
        else:
            template = template % args
    if kwargs:
        template = template.format(**kwargs)
    return template


def t(
    text: str,
    /,
    *args: Any,
    context: str = DEFAULT_CONTEXT,
    lang: str | None = None,
    **kwargs: Any,
) -> str:
    """Translate a natural Chinese source string for the active or target language.

    When ``lang`` is explicitly provided, translates into that target language
    using its cached catalog without mutating the active process language.
    Falls back to ``text`` when target language is ``zh_CN`` or when no
    translation exists yet. Preserves standard Python ``%`` and ``.format``
    formatting and leaves unformatted strings (including lone ``%``) untouched.
    """
    if not text:
        return text
    target_lang = normalize_language(lang) if lang is not None else get_language()
    translated = text if target_lang == SOURCE_LANG else _lookup(text, context, target_lang)
    if args or kwargs:
        return _format_text(translated, args, kwargs)
    return translated


def nt(
    singular: str,
    plural: str,
    n: int,
    /,
    *args: Any,
    context: str = DEFAULT_CONTEXT,
    **kwargs: Any,
) -> str:
    """Translate a singular/plural pair using Qt numerus or form selection."""
    lang = get_language()
    chosen = singular if n == 1 else plural
    if lang == SOURCE_LANG:
        translated = chosen
    else:
        translated = _lookup(singular, context, lang, n=n) if singular == plural else _lookup(chosen, context, lang)
    if args or kwargs:
        return _format_text(translated, args, kwargs)
    return translated


def install_qt_translators(app: Any, lang: str | None = None) -> list[Any]:
    """Install ``FluentTranslator`` + CGS ``QTranslator`` onto ``app``.

    Removes any previously installed CGS translators stored on
    ``app._cgs_translators`` and stores the newly installed list back on
    ``app._cgs_translators`` so Python GC never collects them.
    """
    global _current_lang

    if app is None:
        raise ValueError("install_qt_translators requires a QCoreApplication/QApplication instance")

    target_lang = normalize_language(lang) if lang is not None else get_language()
    with _LOCK:
        _current_lang = target_lang

    previous = getattr(app, "_cgs_translators", ()) or ()
    for old_tr in previous:
        app.removeTranslator(old_tr)

    from PySide6.QtCore import QLocale
    from qfluentwidgets import FluentTranslator

    installed: list[Any] = []
    fluent_tr = FluentTranslator(QLocale(target_lang))
    app.installTranslator(fluent_tr)
    installed.append(fluent_tr)

    if target_lang != SOURCE_LANG:
        app_tr = _get_qt_translator(target_lang)
        if app_tr is not None:
            app.installTranslator(app_tr)
            installed.append(app_tr)

    app._cgs_translators = installed
    app._cgs_i18n_lang = target_lang
    return installed


def set_language(lang: str) -> None:
    """Switch the active language and refresh running Qt translators if any."""
    global _current_lang

    target_lang = normalize_language(lang)
    with _LOCK:
        _current_lang = target_lang

    qt_core = sys.modules.get("PySide6.QtCore")
    if qt_core is not None and hasattr(qt_core, "QCoreApplication"):
        app = qt_core.QCoreApplication.instance()
        if app is not None:
            install_qt_translators(app, target_lang)


def export_web_catalog(context: str = "WebPreview", lang: str | None = None) -> dict[str, str]:
    """Return ``{source_zh: translated_str}`` for WebView JS/HTML injection."""
    target_lang = normalize_language(lang) if lang is not None else get_language()
    if target_lang == SOURCE_LANG:
        return {}
    messages, _ = _load_ts_catalog(target_lang)
    return {
        src: (val[0] if isinstance(val, tuple) else val)
        for src, val in messages.get(context, {}).items()
    }


def accept_language_header(lang: str | None = None) -> str:
    """Return an HTTP ``Accept-Language`` header value for ``lang``."""
    target_lang = normalize_language(lang) if lang is not None else get_language()
    if target_lang == SOURCE_LANG:
        return "zh-CN,zh;q=0.8,zh-TW;q=0.7,zh-HK;q=0.5,en-US;q=0.3,en;q=0.2"
    return "en-US,en;q=0.9"


__all__ = [
    "DEFAULT_CONTEXT",
    "I18N_DIR",
    "SOURCE_LANG",
    "SUPPORTED_LANGUAGES",
    "accept_language_header",
    "compile_qm_async",
    "compile_ts_to_qm_bytes",
    "detect_system_language",
    "ensure_qm_compiled",
    "export_web_catalog",
    "get_language",
    "install_qt_translators",
    "normalize_language",
    "nt",
    "qm_path",
    "set_language",
    "t",
    "ts_path",
]
