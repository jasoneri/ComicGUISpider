#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Extract natural-source i18n strings and sync/validate Qt Linguist .ts files.

Runtime compiles plain-text ``.ts`` catalogs on demand into gitignored ``.qm``
files (at first init and in the background during language-switch countdown)
via ``utils.i18n``. Optional manual ``.qm`` compilation via ``pyside6-lrelease``
remains available with ``--compile-qm``.

Usage:
    python scripts/sync_i18n.py [--lang en_US] [--seed-from-yaml] [--compile-qm]
    python scripts/sync_i18n.py --check [--lang en_US]
"""
from __future__ import annotations

import argparse
import ast
from collections import Counter
from dataclasses import dataclass, field
import html
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
from xml.sax.saxutils import escape as xml_escape, quoteattr as xml_quoteattr

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
I18N_DIR = REPO_ROOT / "assets" / "i18n"
LEGACY_LOCALE_DIR = REPO_ROOT / "assets" / "res" / "locale"

PYTHON_SCAN_TARGETS: tuple[str, ...] = (
    "CGS.py",
    "GUI",
    "utils",
    "ComicSpider",
    "deploy",
    "variables",
    "server",
)
WEB_PREVIEW_DIR = REPO_ROOT / "GUI" / "src" / "preview_format"
WEB_CONTEXT = "WebPreview"
DEFAULT_CONTEXT = "CGS"

_GENERATED_UI_MARKER = "Form generated from reading UI file"
_WEB_SKIP_FILES = {"tailwind.js"}

_CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]")

# Printf-style placeholders like %s, %d, %.2f, %(name)s (excluding escaped %%)
_PRINTF_RE = re.compile(
    r"%(?:%|\((?P<key>[^)]+)\)(?P<mflags>[#0\- +]*)(?P<mwidth>\*|\d+)?(?:\.(?P<mprec>\*|\d+))?(?P<mtype>[diouxXeEfFgGcrsa])"
    r"|(?P<flags>[#0\- +]*)(?P<width>\*|\d+)?(?:\.(?P<prec>\*|\d+))?(?P<type>[diouxXeEfFgGcrsa]))"
)

# Python str.format placeholders like {}, {0}, {name}, {name:.2f} (excluding {{ and }})
_BRACE_RE = re.compile(r"\{\{|\}\}|\{([^{}]*)\}")

# JS/HTML extraction regexes
_JS_T_RE = re.compile(
    r"""(?<![A-Za-z0-9_$])(?:(?:window|CgsI18n|i18n)\.)?t\(\s*(['"])((?:\\.|(?!\1).)*)\1"""
)
_HTML_DATA_I18N_RE = re.compile(
    r"""\bdata-i18n(?:-[a-z-]+)?\s*=\s*(['"])((?:(?!\1).)*)\1"""
)

_JS_ESCAPE_RE = re.compile(r"""\\([nrt'"\\]|u[0-9a-fA-F]{4}|x[0-9a-fA-F]{2})""")


@dataclass
class ExtractedMessage:
    context: str
    source: str
    locations: list[tuple[str, int]] = field(default_factory=list)

    def add_location(self, rel_filename: str, line: int) -> None:
        loc = (rel_filename, line)
        if loc not in self.locations:
            self.locations.append(loc)


def has_cjk(text: str) -> bool:
    return bool(_CJK_RE.search(text))


def _unescape_js_string(raw: str) -> str:
    simple = {"n": "\n", "r": "\r", "t": "\t", "'": "'", '"': '"', "\\": "\\"}

    def _repl(match: re.Match[str]) -> str:
        seq = match.group(1)
        if seq in simple:
            return simple[seq]
        if seq.startswith(("u", "x")):
            return chr(int(seq[1:], 16))
        return seq

    return _JS_ESCAPE_RE.sub(_repl, raw)


def _extract_const_str(node: ast.AST) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left = _extract_const_str(node.left)
        right = _extract_const_str(node.right)
        if left is not None and right is not None:
            return left + right
    return None


def _attr_chain(node: ast.AST) -> str:
    parts: list[str] = []
    cur = node
    while isinstance(cur, ast.Attribute):
        parts.append(cur.attr)
        cur = cur.value
    if isinstance(cur, ast.Name):
        parts.append(cur.id)
    else:
        return ""
    return ".".join(reversed(parts))


def _ts_relative_path(file_path: Path) -> str:
    try:
        return Path(os.path.relpath(file_path, I18N_DIR)).as_posix()
    except ValueError:
        return file_path.as_posix()


class _PythonI18nVisitor(ast.NodeVisitor):
    def __init__(self, rel_path: str, records: dict[tuple[str, str], ExtractedMessage]) -> None:
        self._rel_path = rel_path
        self._records = records
        self._class_stack: list[str] = []

    def _record(self, context: str, source: str, lineno: int) -> None:
        if not source:
            return
        ctx = context or DEFAULT_CONTEXT
        key = (ctx, source)
        msg = self._records.get(key)
        if msg is None:
            msg = ExtractedMessage(context=ctx, source=source)
            self._records[key] = msg
        msg.add_location(self._rel_path, lineno)

    def _kw_context(self, node: ast.Call, default: str = DEFAULT_CONTEXT) -> str:
        for kw in node.keywords:
            if kw.arg == "context":
                val = _extract_const_str(kw.value)
                if val:
                    return val
        return default

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        self._class_stack.append(node.name)
        self.generic_visit(node)
        self._class_stack.pop()

    def visit_Call(self, node: ast.Call) -> None:
        func = node.func
        chain = _attr_chain(func)

        if (isinstance(func, ast.Name) and func.id == "t") or chain in ("i18n.t", "utils.i18n.t"):
            if node.args:
                src = _extract_const_str(node.args[0])
                if src:
                    self._record(self._kw_context(node), src, node.lineno)

        elif (isinstance(func, ast.Name) and func.id == "nt") or chain in ("i18n.nt", "utils.i18n.nt"):
            if len(node.args) >= 2:
                ctx = self._kw_context(node)
                for idx in (0, 1):
                    src = _extract_const_str(node.args[idx])
                    if src:
                        self._record(ctx, src, node.lineno)

        elif isinstance(func, ast.Attribute) and func.attr == "tr":
            if node.args:
                src = _extract_const_str(node.args[0])
                if src:
                    ctx = self._class_stack[-1] if self._class_stack else DEFAULT_CONTEXT
                    self._record(ctx, src, node.lineno)

        elif isinstance(func, ast.Attribute) and func.attr == "translate":
            if chain.endswith(("QCoreApplication.translate", "QApplication.translate")) and len(node.args) >= 2:
                ctx = _extract_const_str(node.args[0])
                src = _extract_const_str(node.args[1])
                if ctx and src:
                    self._record(ctx, src, node.lineno)

        self.generic_visit(node)


def _is_generated_ui_file(text: str) -> bool:
    head = "\n".join(text.splitlines()[:15])
    return _GENERATED_UI_MARKER in head


def extract_python_messages(repo_root: Path = REPO_ROOT) -> dict[tuple[str, str], ExtractedMessage]:
    records: dict[tuple[str, str], ExtractedMessage] = {}
    py_files: list[Path] = []
    for target in PYTHON_SCAN_TARGETS:
        p = repo_root / target
        if p.is_file():
            py_files.append(p)
        elif p.is_dir():
            for child in sorted(p.rglob("*.py")):
                if "__pycache__" in child.parts or ".venv" in child.parts:
                    continue
                py_files.append(child)

    for py_file in py_files:
        content = py_file.read_text(encoding="utf-8-sig")
        if _is_generated_ui_file(content):
            continue
        tree = ast.parse(content, filename=str(py_file))
        visitor = _PythonI18nVisitor(_ts_relative_path(py_file), records)
        visitor.visit(tree)

    return records


def extract_web_messages(
    records: dict[tuple[str, str], ExtractedMessage],
    preview_dir: Path = WEB_PREVIEW_DIR,
) -> None:
    if not preview_dir.is_dir():
        return

    for file_path in sorted(preview_dir.rglob("*")):
        if not file_path.is_file():
            continue
        if file_path.suffix.lower() not in (".html", ".js"):
            continue
        if file_path.name in _WEB_SKIP_FILES or file_path.name.endswith(".min.js"):
            continue

        content = file_path.read_text(encoding="utf-8-sig")
        rel_path = _ts_relative_path(file_path)

        for match in _JS_T_RE.finditer(content):
            src = _unescape_js_string(match.group(2))
            if not src:
                continue
            lineno = content.count("\n", 0, match.start()) + 1
            key = (WEB_CONTEXT, src)
            msg = records.get(key)
            if msg is None:
                msg = ExtractedMessage(context=WEB_CONTEXT, source=src)
                records[key] = msg
            msg.add_location(rel_path, lineno)

        if file_path.suffix.lower() == ".html":
            for match in _HTML_DATA_I18N_RE.finditer(content):
                src = html.unescape(match.group(2)).strip()
                if not src:
                    continue
                lineno = content.count("\n", 0, match.start()) + 1
                key = (WEB_CONTEXT, src)
                msg = records.get(key)
                if msg is None:
                    msg = ExtractedMessage(context=WEB_CONTEXT, source=src)
                    records[key] = msg
                msg.add_location(rel_path, lineno)


def extract_all_messages(repo_root: Path = REPO_ROOT) -> dict[tuple[str, str], ExtractedMessage]:
    records = extract_python_messages(repo_root)
    extract_web_messages(records, repo_root / "GUI" / "src" / "preview_format")
    return records


def load_existing_ts(ts_file: Path) -> tuple[dict[tuple[str, str], tuple[str, str]], dict[str, str]]:
    """Load existing translations from a ``.ts`` file.

    Returns ``(by_key, finished_by_source)`` where ``by_key[(ctx, src)] = (text, tr_type)``
    and ``finished_by_source[src] = text`` for cross-context reuse.
    """
    by_key: dict[tuple[str, str], tuple[str, str]] = {}
    finished_by_source: dict[str, str] = {}
    if not ts_file.is_file():
        return by_key, finished_by_source

    tree = ET.parse(ts_file)
    root = tree.getroot()
    for ctx_el in root.findall("context"):
        name_el = ctx_el.find("name")
        ctx_name = (name_el.text or "").strip() if name_el is not None else DEFAULT_CONTEXT
        for msg_el in ctx_el.findall("message"):
            src_el = msg_el.find("source")
            tr_el = msg_el.find("translation")
            if src_el is None or tr_el is None:
                continue
            src = src_el.text or ""
            if not src:
                continue
            tr_type = tr_el.get("type", "")
            tr_text = tr_el.text or ""
            by_key[(ctx_name, src)] = (tr_text, tr_type)
            if tr_type not in ("unfinished", "vanished", "obsolete") and tr_text:
                finished_by_source.setdefault(src, tr_text)
    return by_key, finished_by_source


def _flatten_yaml(data: object, prefix: str = "") -> dict[str, str]:
    flat: dict[str, str] = {}
    if isinstance(data, dict):
        for k, v in data.items():
            key = f"{prefix}.{k}" if prefix else str(k)
            if isinstance(v, dict):
                flat.update(_flatten_yaml(v, key))
            elif isinstance(v, str):
                flat[key] = v
    return flat


def build_yaml_seed(lang: str, locale_dir: Path = LEGACY_LOCALE_DIR) -> dict[str, str]:
    zh_path = locale_dir / "zh_CN.yml"
    dst_path = locale_dir / f"{lang}.yml"
    if not zh_path.is_file() or not dst_path.is_file():
        return {}

    zh_data = yaml.safe_load(zh_path.read_text(encoding="utf-8")) or {}
    dst_data = yaml.safe_load(dst_path.read_text(encoding="utf-8")) or {}
    zh_flat = _flatten_yaml(zh_data)
    dst_flat = _flatten_yaml(dst_data)

    seed: dict[str, str] = {}
    for key, zh_val in zh_flat.items():
        dst_val = dst_flat.get(key)
        if zh_val and dst_val and zh_val not in seed:
            seed[zh_val] = dst_val
    return seed


def render_ts_xml(
    lang: str,
    records: dict[tuple[str, str], ExtractedMessage],
    translations: dict[tuple[str, str], tuple[str, bool]],
) -> str:
    """Render deterministic Qt Linguist TS v2.1 XML."""
    by_context: dict[str, list[ExtractedMessage]] = {}
    for msg in records.values():
        by_context.setdefault(msg.context, []).append(msg)

    lines: list[str] = [
        '<?xml version="1.0" encoding="utf-8"?>',
        "<!DOCTYPE TS>",
        f"<TS version=\"2.1\" language={xml_quoteattr(lang)}>",
    ]
    for ctx_name in sorted(by_context.keys()):
        lines.append("<context>")
        lines.append(f"    <name>{xml_escape(ctx_name)}</name>")
        for msg in sorted(by_context[ctx_name], key=lambda item: item.source):
            lines.append("    <message>")
            for rel_filename, lineno in sorted(msg.locations):
                lines.append(
                    f"        <location filename={xml_quoteattr(rel_filename)} line={xml_quoteattr(str(lineno))}/>"
                )
            lines.append(f"        <source>{xml_escape(msg.source)}</source>")
            tr_text, is_finished = translations[(ctx_name, msg.source)]
            if is_finished and tr_text:
                lines.append(f"        <translation>{xml_escape(tr_text)}</translation>")
            elif tr_text:
                lines.append(f"        <translation type=\"unfinished\">{xml_escape(tr_text)}</translation>")
            else:
                lines.append("        <translation type=\"unfinished\"></translation>")
            lines.append("    </message>")
        lines.append("</context>")
    lines.append("</TS>")
    lines.append("")
    return "\n".join(lines)


def find_lrelease() -> Path:
    exe_dir = Path(sys.executable).resolve().parent
    candidates = [
        exe_dir / "pyside6-lrelease.exe",
        exe_dir / "pyside6-lrelease",
    ]
    for name in ("pyside6-lrelease", "lrelease"):
        found = shutil.which(name)
        if found:
            candidates.append(Path(found))

    for cand in candidates:
        if cand.is_file():
            return cand
    searched = ", ".join(str(c) for c in candidates)
    raise FileNotFoundError(f"pyside6-lrelease not found (checked: {searched})")


def compile_qm(ts_file: Path, qm_file: Path) -> None:
    lrelease = find_lrelease()
    qm_file.parent.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(
        [str(lrelease), "-nounfinished", "-silent", str(ts_file), "-qm", str(qm_file)],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()
        raise RuntimeError(f"pyside6-lrelease failed (rc={proc.returncode}): {detail}")


def _extract_placeholders(text: str) -> tuple[Counter[str], Counter[str]]:
    printf_tokens: Counter[str] = Counter()
    for m in _PRINTF_RE.finditer(text):
        if m.group(0) == "%%":
            continue
        if m.group("key") is not None:
            printf_tokens[f"%({m.group('key')}){m.group('mtype')}"] += 1
        else:
            printf_tokens[f"%{m.group('type')}"] += 1

    brace_tokens: Counter[str] = Counter()
    auto_idx = 0
    for m in _BRACE_RE.finditer(text):
        token = m.group(1)
        if token is None:
            continue
        field_name = token.split("!", 1)[0].split(":", 1)[0].strip()
        if field_name == "":
            brace_tokens[f"{{{auto_idx}}}"] += 1
            auto_idx += 1
        else:
            brace_tokens[f"{{{field_name}}}"] += 1
    return printf_tokens, brace_tokens


def sync_language(lang: str, *, seed_from_yaml: bool, do_compile: bool = False) -> dict[str, int]:
    I18N_DIR.mkdir(parents=True, exist_ok=True)
    ts_file = I18N_DIR / f"cgs.{lang}.ts"

    records = extract_all_messages(REPO_ROOT)
    existing_by_key, existing_by_source = load_existing_ts(ts_file)
    yaml_seed = build_yaml_seed(lang) if seed_from_yaml else {}

    translations: dict[tuple[str, str], tuple[str, bool]] = {}
    stats = {
        "total": len(records),
        "preserved": 0,
        "seeded_yaml": 0,
        "auto_ascii": 0,
        "unfinished": 0,
    }

    for key, msg in records.items():
        existing = existing_by_key.get(key)
        if existing is not None:
            ex_text, ex_type = existing
            if ex_type not in ("unfinished", "vanished", "obsolete") and ex_text:
                translations[key] = (ex_text, True)
                stats["preserved"] += 1
                continue

        if msg.source in existing_by_source:
            translations[key] = (existing_by_source[msg.source], True)
            stats["preserved"] += 1
            continue

        if msg.source in yaml_seed:
            translations[key] = (yaml_seed[msg.source], True)
            stats["seeded_yaml"] += 1
            continue

        if lang.startswith("en") and not has_cjk(msg.source):
            translations[key] = (msg.source, True)
            stats["auto_ascii"] += 1
            continue

        draft = existing[0] if existing is not None else ""
        translations[key] = (draft, False)
        stats["unfinished"] += 1

    xml_text = render_ts_xml(lang, records, translations)
    ts_file.write_text(xml_text, encoding="utf-8", newline="\n")

    if do_compile:
        compile_qm(ts_file, I18N_DIR / f"cgs.{lang}.qm")

    return stats


def check_language(lang: str) -> list[str]:
    ts_file = I18N_DIR / f"cgs.{lang}.ts"
    errors: list[str] = []

    if not ts_file.is_file():
        return [f"Missing translation source file: {ts_file}"]

    records = extract_all_messages(REPO_ROOT)
    existing_by_key, _ = load_existing_ts(ts_file)

    for ctx, src in sorted(records.keys()):
        if (ctx, src) not in existing_by_key:
            errors.append(f"[missing-in-ts] ({ctx}) {src!r} — run scripts/sync_i18n.py")

    for (ctx, src), (tr_text, tr_type) in sorted(existing_by_key.items()):
        if tr_type in ("unfinished", "vanished", "obsolete") or not tr_text:
            errors.append(f"[unfinished] ({ctx}) {src!r}")
            continue

        src_printf, src_brace = _extract_placeholders(src)
        tr_printf, tr_brace = _extract_placeholders(tr_text)
        if src_printf != tr_printf:
            errors.append(
                f"[placeholder-%] ({ctx}) {src!r} -> {tr_text!r} "
                f"(expected {dict(src_printf)}, got {dict(tr_printf)})"
            )
        if src_brace != tr_brace:
            errors.append(
                f"[placeholder-{{}}] ({ctx}) {src!r} -> {tr_text!r} "
                f"(expected {dict(src_brace)}, got {dict(tr_brace)})"
            )

        if lang.startswith("en") and has_cjk(tr_text):
            errors.append(f"[cjk-leak] ({ctx}) {src!r} -> {tr_text!r}")

    return errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Sync and validate CGS Qt Linguist .ts catalogs.")
    parser.add_argument(
        "--lang",
        action="append",
        dest="langs",
        help="Target language code (repeatable, default: en_US).",
    )
    parser.add_argument(
        "--seed-from-yaml",
        action="store_true",
        help="Auto-seed untranslated strings from legacy assets/res/locale/{zh_CN,<lang>}.yml.",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Validate .ts completeness, placeholders, and CJK leaks (non-zero on failure).",
    )
    parser.add_argument(
        "--compile-qm",
        action="store_true",
        help="Optionally compile a local gitignored .qm via pyside6-lrelease.",
    )
    args = parser.parse_args(argv)
    langs = args.langs or ["en_US"]

    if args.check:
        all_errors: list[str] = []
        for lang in langs:
            errs = check_language(lang)
            if errs:
                print(f"[i18n-check] {lang}: FAILED ({len(errs)} issues)", file=sys.stderr)
                for err in errs:
                    print(f"  - {err}", file=sys.stderr)
                all_errors.extend(errs)
            else:
                print(f"[i18n-check] {lang}: OK")
        return 1 if all_errors else 0

    for lang in langs:
        stats = sync_language(
            lang,
            seed_from_yaml=args.seed_from_yaml,
            do_compile=args.compile_qm,
        )
        print(
            f"[i18n-sync] {lang}: total={stats['total']} preserved={stats['preserved']} "
            f"seeded_yaml={stats['seeded_yaml']} auto_ascii={stats['auto_ascii']} "
            f"unfinished={stats['unfinished']}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
