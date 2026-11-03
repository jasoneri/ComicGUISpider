#!/usr/bin/python
# -*- coding: utf-8 -*-
import json
from pathlib import Path
from typing import Tuple


class CgsRuleMgr:
    RULE_FILENAME = ".cgsRule.json"
    # sv_path -> (mtime_ns, rule_data)；以 mtime 为失效凭据，文件被外部删改无需重启即可生效
    _cached_rules = {}

    @classmethod
    def _get_rule_file(cls, sv_path: Path) -> Path:
        return sv_path / cls.RULE_FILENAME

    @classmethod
    def exists(cls, sv_path: Path) -> bool:
        return cls._get_rule_file(sv_path).exists()

    @classmethod
    def _load(cls, sv_path: Path):
        """读取规则内容（带 mtime 校验的缓存）；文件缺失或损坏返回 None。"""
        file = cls._get_rule_file(sv_path)
        try:
            mtime = file.stat().st_mtime_ns
        except OSError:
            cls._cached_rules.pop(sv_path, None)
            return None
        cached = cls._cached_rules.get(sv_path)
        if cached and cached[0] == mtime:
            return cached[1]
        try:
            with open(file, 'r', encoding='utf-8') as f:
                rule_data = json.load(f)
        except Exception:
            return None
        cls._cached_rules[sv_path] = (mtime, rule_data)
        return rule_data

    @classmethod
    def create(cls, sv_path: Path, conf_dh) -> bool:
        if cls.exists(sv_path):
            return False
        try:
            with open(cls._get_rule_file(sv_path), 'w', encoding='utf-8') as f:
                json.dump({"downloaded_handle": conf_dh}, f, ensure_ascii=False, indent=2)
            return True
        except Exception:
            return False

    @classmethod
    def get_download_handle(cls, _conf) -> str:
        rule_data = cls._load(_conf.sv_path)
        if rule_data is None:
            return _conf.downloaded_handle
        return rule_data.get("downloaded_handle", "-")

    @classmethod
    def validate(cls, sv_path: Path, new_handle: str) -> Tuple[bool, str]:
        rule_data = cls._load(sv_path)
        if rule_data is None:
            return True, ""
        stored_handle = rule_data.get("downloaded_handle", "-")
        if stored_handle != new_handle:
            error_msg = f"「{sv_path}」 已存后处理规则：'{stored_handle}'\n请更换储存目录或删除 「{sv_path}/.cgsRule.json」"
            return False, error_msg
        return True, ""
