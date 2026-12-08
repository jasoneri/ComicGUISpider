#!/usr/bin/python
# -*- coding: utf-8 -*-
import os
import pickle
import pathlib as p
import typing as t
from collections.abc import Mapping
from dataclasses import dataclass, asdict, field

import yaml
from loguru import logger as lg
from PySide6.QtCore import QStandardPaths

from utils.i18n import get_language
from variables import DEFAULT_COMPLETER, COOKIES_SUPPORT
from deploy import curr_os
from utils.log_redaction import redacting_sink
from utils.uv_tools import resolve_uv_runtime

ori_path = p.Path(__file__).parent.parent.parent
_uv_runtime = resolve_uv_runtime(ori_path)
code_env = _uv_runtime.code_env
exc_p = _uv_runtime.exc_p
uv_exc = _uv_runtime.uv_exc
env = _uv_runtime.env
conf_dir = p.Path(QStandardPaths.writableLocation(QStandardPaths.StandardLocation.AppConfigLocation)).joinpath("CGS")
conf_dir.mkdir(parents=True, exist_ok=True)
qconfig_dir = conf_dir.joinpath("qconfig")
qconfig_dir.mkdir(parents=True, exist_ok=True)
yaml.warnings({'YAMLLoadWarning': False})

WEBDAV_DEFAULT_CONF = {
    "enabled": False,
    "endpoint": "",
    "user": "",
    "password": "",
    "root": "/",
    "batch_limit": 20,
    "concurrency": 4,
    "use_proxy": False,
}


def _materialize_yaml_value(value):
    if isinstance(value, Mapping):
        return {k: _materialize_yaml_value(v) for k, v in value.items()}
    if isinstance(value, tuple):
        return [_materialize_yaml_value(v) for v in value]
    if isinstance(value, list):
        return [_materialize_yaml_value(v) for v in value]
    return value


def yaml_update(_f, dic):
    from utils.path_guard import atomic_write_text, cross_process_file_lock

    target = p.Path(_f)
    with cross_process_file_lock(target):
        cfg = target.read_text(encoding='utf-8') if target.exists() else ""
        ori_yml_config = yaml.safe_load(cfg) or {}
        if not isinstance(ori_yml_config, dict):
            ori_yml_config = {}
        ori_yml_config.update(dic)
        yaml_data = yaml.dump(ori_yml_config, allow_unicode=True, sort_keys=False)
        atomic_write_text(target, yaml_data)


class ConfCookie:
    """Cookie配置管理类，承担所有cookie的缓存、管理、展示和保存"""
    support_key = list(COOKIES_SUPPORT.keys())
    pickle_file = conf_dir.joinpath("cookies.pkl")

    def __init__(self, cookies_data=None):
        self.cache = cookies_data or self.empty_cache()  # 所有cookie类型的缓存
        self.current_type = self.support_key[0]
        self.load_from_pickle()

    def empty_cache(self):
        return {cookie_type: {} for cookie_type in self.support_key}

    def switch(self, cookie_type):
        """切换当前选中的cookie类型"""
        if cookie_type in self.support_key:
            self.current_type = cookie_type
            return True
        return False

    def show(self):
        """返回当前选中的cookie配置用于显示"""
        return self.cache.get(self.current_type, {})

    def update_current(self, cookie_data):
        if isinstance(cookie_data, dict):
            self.cache[self.current_type] = cookie_data
        else:
            self.cache[self.current_type] = {}
        self.save_to_pickle()

    def save_to_pickle(self):
        from utils.path_guard import atomic_write_bytes

        atomic_write_bytes(self.pickle_file, pickle.dumps(self.cache, protocol=pickle.HIGHEST_PROTOCOL))

    def load_from_pickle(self):
        import time

        if not self.pickle_file.exists():
            return False
        loaded = None
        try:
            with open(self.pickle_file, 'rb') as f:
                loaded = pickle.load(f)
        except (EOFError, pickle.UnpicklingError, ValueError, TypeError, AttributeError):
            loaded = None
        if isinstance(loaded, dict):
            self.cache = loaded
            return True
        stamp = int(time.time())
        corrupt_bak = self.pickle_file.with_name(f"{self.pickle_file.name}.corrupt.{stamp}")
        seq = 1
        while corrupt_bak.exists():
            corrupt_bak = self.pickle_file.with_name(f"{self.pickle_file.name}.corrupt.{stamp}.{seq}")
            seq += 1
        os.replace(self.pickle_file, corrupt_bak)
        self.cache = self.empty_cache()
        return False

    def get(self, name):
        return self.cache.get(name, {})

    def save(self):
        """返回用于保存到yaml的字典格式"""
        return {"cookies": self.cache.copy()}


class BaseConf:
    log_path = ori_path.joinpath('log')
    file = None

    def __init__(self, path=None, iname=None):
        self.init_conf()

    def cLog(self, name: str, level: str = None, **kw):
        if not hasattr(self.__class__, '_loggers'):
            self.__class__._loggers = {}
        if name in self.__class__._loggers:
            return self.__class__._loggers[name]
        self.log_path.mkdir(parents=True, exist_ok=True)
        log_file = self.log_path.joinpath(f'{name}.log')
        log_file_str = str(log_file)
        # sink 包装后 loguru 会套一层 StreamSink，_file_path 在内层
        already_exists = any(
            hasattr(getattr(h._sink, '_stream', None) or h._sink, '_file_path')
            and str((getattr(h._sink, '_stream', None) or h._sink)._file_path) == log_file_str
            for h in lg._core.handlers.values()
        )
        if not already_exists:
            lg.add(
                redacting_sink(log_file, retention='5 days', encoding='utf-8'),
                filter=lambda record, _n=name: _n in record["extra"],
                format="{time:YYYY-MM-DD HH:mm:ss} | {level} | [{name}]: {message}", level=level or getattr(self, 'log_level', 'WARNING'))
        logger = lg.bind(**{name: True})
        self.__class__._loggers[name] = logger
        return logger

    def init_conf(self):  # 脱敏，储存路径和代理等用外部文件读
        ...

    @classmethod
    def duel_conf(cls, ori_conf_yml, iname):
        _i = f"_instance_{iname}" if iname else "_instance"
        return _i, conf_dir.joinpath(ori_conf_yml.name)

    def __new__(cls, *args, path: t.Optional[p.Path] = None, iname: str = None, **kwargs):
        _ori_conf_yml = (path or ori_path).joinpath("conf.yml" if not iname else f"conf_{iname}.yml")
        _instance, file = cls.duel_conf(_ori_conf_yml, iname)
        if not hasattr(cls, _instance):
            setattr(cls, _instance, object.__new__(cls))
            getattr(cls, _instance).file = file
        return getattr(cls, _instance)


@dataclass
class Conf(BaseConf):
    sv_path: t.Union[p.Path, str] = curr_os.default_sv_path
    proxies: list = field(default_factory=list)
    log_level: str = 'WARNING'
    downloaded_handle: str = '-'
    lang: str = ''
    pypi_source: int = 0
    addUuid: bool = False
    isDeduplicate: bool = False
    custom_map: dict = field(default_factory=dict)
    completer: dict = field(default_factory=dict)
    cookies = None
    clip_db: t.Union[p.Path, str] = curr_os.default_clip_db
    rv_script: t.Union[p.Path, str] = ''
    bg_path: t.Union[p.Path, str] = ''
    ags_file: t.Union[p.Path, str] = ''
    clip_read_num: str = '20'
    concurr_num: str = '4'
    clip_sql = curr_os.clip_sql
    kbShowDhb: bool = False
    active_workflow: str = ''
    skipDev: bool = False
    skipped_version: str = ''
    discord_share_user_token: str = ''

    def __init__(self, path=None, iname=None):
        self.init_conf()

    def init_conf(self):
        import time
        from utils.path_guard import atomic_write_text

        sample_path = ori_path.joinpath('assets/conf_sample.yml')
        sample_text = sample_path.read_text(encoding='utf-8')
        if not self.file.exists():
            atomic_write_text(self.file, sample_text)
        try:
            with open(self.file, 'r', encoding='utf-8') as fp:
                yml_config = yaml.safe_load(fp.read())
            if yml_config is None:
                yml_config = {}
        except (yaml.YAMLError, UnicodeDecodeError):
            yml_config = None
        if not isinstance(yml_config, dict):
            stamp = int(time.time())
            corrupt_bak = self.file.with_name(f"{self.file.name}.corrupt.{stamp}")
            seq = 1
            while corrupt_bak.exists():
                corrupt_bak = self.file.with_name(f"{self.file.name}.corrupt.{stamp}.{seq}")
                seq += 1
            os.replace(self.file, corrupt_bak)
            atomic_write_text(self.file, sample_text)
            yml_config = yaml.safe_load(sample_text) or {}
        # Initialize dataclass default_factory fields explicitly because Conf.__init__ bypasses dataclass.__init__.
        self.proxies = []
        self.custom_map = {}
        self.completer = {}

        yml_config['lang'] = yml_config.get('lang', get_language())
        for k, v in yml_config.items():
            # 跳过cookie相关字段，由ConfCookie处理
            if k == "cookies":
                continue
            if k == "proxies":
                setattr(self, k, list(v) if isinstance(v, (list, tuple)) else [])
            elif k in ("custom_map", "completer"):
                setattr(self, k, _materialize_yaml_value(v) if isinstance(v, Mapping) else {})
            elif v is None or (isinstance(v, str) and not v.strip() and k in ("sv_path", "lang", "log_level", "downloaded_handle", "clip_db")):
                setattr(self, k, getattr(self, k, None))
            else:
                setattr(self, k, v)
        if self.pypi_source == 0 and self.lang == "zh_CN":
            setattr(self, "pypi_source", yml_config.get("pypi_source", 1))
        if not str(getattr(self, "sv_path", "") or "").strip():
            self.sv_path = curr_os.default_sv_path
        for _ in ("sv_path", "clip_db", "rv_script", "bg_path", "ags_file"):
            setattr(self, _, p.Path(getattr(self, _)))
        if not self.completer:
            self.completer = _materialize_yaml_value(DEFAULT_COMPLETER)
        elif isinstance(self.completer, Mapping) and not isinstance(self.completer, dict):
            self.completer = _materialize_yaml_value(self.completer)
        self.cookies = ConfCookie()

    def update(self, **kwargs):
        def path_like_handle(_p):
            return str(_p) if isinstance(_p, p.Path) else _p
        for k, v in kwargs.items():
            if k == "sv_path":
                raw_sv = str(v or "").strip()
                setattr(self, k, p.Path(raw_sv) if raw_sv else p.Path(curr_os.default_sv_path))
            elif k in ("rv_script", "bg_path", "ags_file"):
                setattr(self, k, p.Path(v))
            elif k in ("completer", "custom_map") and isinstance(v, Mapping):
                setattr(self, k, _materialize_yaml_value(v))
            else:
                setattr(self, k, v)
        props = asdict(self)
        for _ in ("sv_path", "clip_db", "rv_script", "bg_path", "ags_file"):
            props[_] = path_like_handle(props[_])
        for _ in ("completer", "custom_map"):
            if isinstance(props.get(_), Mapping):
                props[_] = _materialize_yaml_value(props[_])
        self.chain_rv()
        yaml_update(self.file, props)

    def chain_rv(self):
        # 储存目录更改单向联动 rV path值
        if self.rv_script and str(self.rv_script) != ".":
            rv_conf = self.rv_script.parent.joinpath(r"redViewer/backend/conf.yml")
            if rv_conf.exists():
                yaml_update(rv_conf,  {"path": str(self.sv_path)})

    @property
    def settings(self):
        return self.sv_path, self.log_path, self.proxies, self.log_level, self.custom_map, self.concurr_num
