# -*- coding: utf-8 -*-
"""Persistent Remap Rules (site + source pattern/book_id -> target title / skip collection)."""
from __future__ import annotations

import json
import os
import re
import threading
import time
import uuid
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import utils.config as _cfg_mod
from utils.path_guard import atomic_write_text, cross_process_file_lock
from utils.zh_conv import zh_match


_SITE_ALIASES: dict[str, str] = {
    "kaobei": "manga_copy",
    "copymanga": "manga_copy",
}


def _normalize_site_name(site: str) -> str:
    raw = str(site or "").strip().lower()
    return _SITE_ALIASES.get(raw, raw)


def _validate_rule_fields(site: str, source_pattern: str, book_id: str) -> tuple[str, str, str]:
    norm_site = str(site or "*").strip() or "*"
    norm_pattern = str(source_pattern or "").strip()
    norm_book_id = str(book_id or "").strip()
    if not norm_pattern and not norm_book_id:
        raise ValueError("source_pattern or book_id is required")
    if norm_pattern.startswith("re:"):
        expr = norm_pattern[3:]
        if not expr:
            raise ValueError("regex source_pattern cannot be empty")
        try:
            re.compile(expr, re.IGNORECASE)
        except re.error as exc:
            raise ValueError(f"invalid regex in source_pattern: {exc}") from exc
    return norm_site, norm_pattern, norm_book_id


def default_remap_rules_path() -> Path:
    return Path(_cfg_mod.conf_dir).joinpath("remap_rules.json")


@dataclass
class RemapRule:
    id: str
    site: str
    source_pattern: str = ""
    book_id: str = ""
    target_title: str = ""
    skip_collection: bool = False
    enabled: bool = True

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "RemapRule":
        return cls(
            id=str(raw.get("id") or uuid.uuid4().hex[:12]),
            site=str(raw.get("site") or "*").strip() or "*",
            source_pattern=str(raw.get("source_pattern") or "").strip(),
            book_id=str(raw.get("book_id") or "").strip(),
            target_title=str(raw.get("target_title") or "").strip(),
            skip_collection=bool(raw.get("skip_collection", False)),
            enabled=bool(raw.get("enabled", True)),
        )

    def matches(self, site: str, title: str, book_id: str = "") -> bool:
        if not self.enabled:
            return False
        norm_site = _normalize_site_name(site)
        rule_site = _normalize_site_name(self.site)
        if rule_site not in ("", "*", "all") and rule_site != norm_site:
            return False
        if self.book_id:
            if str(book_id or "").strip() == self.book_id:
                return True
            if not self.source_pattern:
                return False
        if not self.source_pattern:
            return False
        if self.source_pattern.startswith("re:"):
            expr = self.source_pattern[3:]
            return bool(expr and re.search(expr, str(title or ""), re.IGNORECASE))
        return zh_match(str(title or ""), self.source_pattern)


class RemapRuleStore:
    """JSON-backed CRUD and application engine for download title/collection remap rules."""

    def __init__(self, path: Path | str | None = None) -> None:
        self._explicit_path = Path(path) if path is not None else None
        self._lock = threading.RLock()

    @property
    def path(self) -> Path:
        return self._explicit_path if self._explicit_path is not None else default_remap_rules_path()

    @staticmethod
    def _backup_path(target: Path) -> Path:
        return target.with_name(f"{target.name}.bak")

    @staticmethod
    def _quarantine_corrupt(target: Path) -> Path:
        stamp = int(time.time())
        corrupt_path = target.with_suffix(f"{target.suffix}.corrupt.{stamp}")
        seq = 1
        while corrupt_path.exists():
            corrupt_path = target.with_suffix(f"{target.suffix}.corrupt.{stamp}.{seq}")
            seq += 1
        os.replace(target, corrupt_path)
        return corrupt_path

    def _restore_corrupt_unlocked(self, target: Path) -> list[RemapRule]:
        bak_path = self._backup_path(target)
        if bak_path.is_file():
            try:
                bak_text = bak_path.read_text(encoding="utf-8")
                raw = json.loads(bak_text or "[]")
            except (UnicodeDecodeError, json.JSONDecodeError):
                raw = None
            if isinstance(raw, list):
                atomic_write_text(target, bak_text)
                return [RemapRule.from_dict(item) for item in raw if isinstance(item, dict)]
        return []

    def _load_unlocked(self) -> list[RemapRule]:
        target = self.path
        if not target.exists():
            return []
        try:
            raw = json.loads(target.read_text(encoding="utf-8") or "[]")
        except (UnicodeDecodeError, json.JSONDecodeError):
            self._quarantine_corrupt(target)
            return self._restore_corrupt_unlocked(target)
        if not isinstance(raw, list):
            self._quarantine_corrupt(target)
            return self._restore_corrupt_unlocked(target)
        return [RemapRule.from_dict(item) for item in raw if isinstance(item, dict)]

    def _save_unlocked(self, rules: list[RemapRule]) -> None:
        target = self.path
        payload = json.dumps([rule.to_dict() for rule in rules], ensure_ascii=False, indent=2)
        atomic_write_text(target, payload)
        atomic_write_text(self._backup_path(target), payload)

    def list_rules(self, query: str = "") -> list[RemapRule]:
        with self._lock, cross_process_file_lock(self.path):
            rules = self._load_unlocked()
        if not str(query or "").strip():
            return rules
        return [
            rule for rule in rules
            if zh_match(f"{rule.site} {rule.source_pattern} {rule.book_id} {rule.target_title}", query)
        ]

    def add_rule(
        self,
        *,
        site: str = "*",
        source_pattern: str = "",
        book_id: str = "",
        target_title: str = "",
        skip_collection: bool = False,
        enabled: bool = True,
    ) -> RemapRule:
        norm_site, norm_pattern, norm_book_id = _validate_rule_fields(site, source_pattern, book_id)
        rule = RemapRule(
            id=uuid.uuid4().hex[:12],
            site=norm_site,
            source_pattern=norm_pattern,
            book_id=norm_book_id,
            target_title=str(target_title or "").strip(),
            skip_collection=bool(skip_collection),
            enabled=bool(enabled),
        )
        with self._lock, cross_process_file_lock(self.path):
            rules = self._load_unlocked()
            rules.append(rule)
            self._save_unlocked(rules)
        return rule

    def update_rule(self, rule_id: str, **changes) -> RemapRule | None:
        target_id = str(rule_id or "").strip()
        if not target_id:
            return None
        with self._lock, cross_process_file_lock(self.path):
            rules = self._load_unlocked()
            updated = None
            for rule in rules:
                if rule.id != target_id:
                    continue
                cand_site = changes.get("site", rule.site)
                cand_pattern = changes.get("source_pattern", rule.source_pattern)
                cand_book_id = changes.get("book_id", rule.book_id)
                norm_site, norm_pattern, norm_book_id = _validate_rule_fields(cand_site, cand_pattern, cand_book_id)
                rule.site = norm_site
                rule.source_pattern = norm_pattern
                rule.book_id = norm_book_id
                if "target_title" in changes:
                    rule.target_title = str(changes["target_title"] or "").strip()
                if "skip_collection" in changes:
                    rule.skip_collection = bool(changes["skip_collection"])
                if "enabled" in changes:
                    rule.enabled = bool(changes["enabled"])
                updated = rule
                break
            if updated is not None:
                self._save_unlocked(rules)
            return updated

    def delete_rule(self, rule_id: str) -> bool:
        target_id = str(rule_id or "").strip()
        if not target_id:
            return False
        with self._lock, cross_process_file_lock(self.path):
            rules = self._load_unlocked()
            kept = [rule for rule in rules if rule.id != target_id]
            if len(kept) == len(rules):
                return False
            self._save_unlocked(kept)
            return True

    @staticmethod
    def _extract_book_identity(book_info) -> tuple[object, str, str]:
        owner = getattr(book_info, "from_book", None) or book_info
        title = str(getattr(owner, "name", "") or getattr(book_info, "name", "") or "")
        book_id = str(
            getattr(owner, "id", "")
            or getattr(owner, "url", "")
            or getattr(owner, "preview_url", "")
            or ""
        )
        return owner, title, book_id

    def match_rule(self, site: str, book_info) -> RemapRule | None:
        _, title, book_id = self._extract_book_identity(book_info)
        with self._lock, cross_process_file_lock(self.path):
            rules = self._load_unlocked()
        for rule in rules:
            if rule.matches(site, title, book_id):
                return rule
        return None

    def apply_remap(self, site: str, book_info):
        rule = self.match_rule(site, book_info)
        if rule is None:
            return book_info, None
        owner, _, _ = self._extract_book_identity(book_info)
        if rule.target_title:
            if hasattr(owner, "name"):
                setattr(owner, "name", rule.target_title)
            elif hasattr(book_info, "name"):
                setattr(book_info, "name", rule.target_title)
        if rule.skip_collection:
            setattr(book_info, "skip_collection", True)
            if owner is not book_info:
                setattr(owner, "skip_collection", True)
        return book_info, rule


_DEFAULT_STORE = RemapRuleStore()


def get_remap_store(path: Path | str | None = None) -> RemapRuleStore:
    return RemapRuleStore(path) if path is not None else _DEFAULT_STORE


def apply_remap(site: str, book_info, *, store: RemapRuleStore | None = None):
    """Apply matching remap rule to book_info in-place; return (book_info, matched_rule)."""
    return (store or _DEFAULT_STORE).apply_remap(site, book_info)
