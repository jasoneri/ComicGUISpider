import base64
import json
import os
import shutil
import time
from datetime import datetime

from qfluentwidgets import (
    BoolValidator, ConfigItem, OptionsConfigItem, OptionsValidator,
    QConfig, qconfig,
)

from utils.config import WEBDAV_DEFAULT_CONF, conf_dir, qconfig_dir
from utils.network.doh_policy import normalize_doh_url


def _qconfig_path(name: str):
    target = qconfig_dir.joinpath(name)
    legacy = conf_dir.joinpath(name)
    if legacy.exists() and not target.exists():
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(legacy), str(target))
    return target


_MISSING = object()


def _config_item_values(config: QConfig) -> dict:
    """{`Group.Name`: 序列化后的值}，按 ConfigItem 粒度——dict 型配置整体当一个值。

    不递归进 dict 值：``preprocessVerdicts.clear()`` 这类「把字典清空」的写入若按子键
    比对，空字典不会产出任何子键，磁盘上的旧条目就永远删不掉。
    """
    values = {}
    for name in dir(type(config)):
        item = getattr(type(config), name, None)
        if isinstance(item, ConfigItem):
            values[item.key] = item.serialize()
    return values


def _assign_item(target: dict, key: str, value) -> None:
    group, _, name = key.partition(".")
    if not name:
        target[group] = value
        return
    target.setdefault(group, {})[name] = value


class CgsConfig(QConfig):
    proxyHistory = ConfigItem("Proxy", "History", ["127.0.0.1:7890"], restart=False)
    dohUrl = ConfigItem("DoH", "Url", "", restart=False)
    dohHistory = ConfigItem("DoH", "History", [], restart=False)
    searchHistory = ConfigItem("Search", "History", [], restart=False)
    rvFilterHistory = ConfigItem("Search", "RvFilterHistory", [], restart=False)
    # rv web 基址（如 http://127.0.0.1:12345），空 = 不显示「在 rv 中打开」深链动作。
    rvWebUrl = ConfigItem("Search", "RvWebUrl", "", restart=False)
    # 主窗上次的 [x, y, w, h]：启动按此恢复，避免每次固定回默认宽高。
    mainWindowRect = ConfigItem("MainWindow", "Rect", [], restart=False)
    toolWorkspaceWinRect = ConfigItem("ToolWorkspaceWindow", "Rect", [], restart=False)
    # deprecated 旧键：仅保留供一次性迁移读取（新键为空时继承并落盘到 toolWorkspaceWinRect），不再写入。
    subscribeWinRect = ConfigItem("SubscribeWindow", "Rect", [], restart=False)
    # Active subscription binding profile (subscription_{name}.yml); tray + GUI share this.
    activeSubscriptionCustomname = ConfigItem("Subscription", "ActiveCustomname", "default", restart=False)
    # Global catch-up (后巡查) cadence for tray Schedule — off|3h|12h|daily|2d.
    subscriptionCatchupPreset = ConfigItem("Subscription", "CatchupPreset", "off", restart=False)
    hiddenSiteChoices = ConfigItem("MainWindow", "HiddenSiteChoices", [], restart=False)
    # Per-site publish-page URL overrides set from the publish helper page (key = provider name).
    publishUrls = ConfigItem("Publish", "Urls", {}, restart=False)
    webdavConf = ConfigItem("WebDAV", "Conf", dict(WEBDAV_DEFAULT_CONF), restart=False)
    webdavEndpointHistory = ConfigItem("WebDAV", "EndpointHistory", [], restart=False)
    # addonsInterface 用户自定义 cell（模式②）：list of dict {name, icon, mode: cmd|bin, cmd, path}。
    addonsCells = ConfigItem("Addons", "Cells", [], restart=False)
    # hitomiInterface 开合记忆：上次 send 时的各筛选控件状态，重开时还原到历史位置。
    hitomiUiState = ConfigItem("Hitomi", "UiState", {}, restart=False)
    # 站点预处理成功结论缓存（6 小时时隙）：{site_key: {"ok": bool, "slot": int, ...}}。
    preprocessVerdicts = ConfigItem("Preprocess", "Verdicts", {}, restart=False)
    mainTourCompletedVersion = ConfigItem("Tour", "MainCompletedVersion", 0, restart=False)
    confTourCompletedVersion = ConfigItem("Tour", "ConfCompletedVersion", 0, restart=False)
    browserTourCompletedVersion = ConfigItem("Tour", "BrowserCompletedVersion", 0, restart=False)
    toolTourCompletedVersion = ConfigItem("Tour", "ToolCompletedVersion", 0, restart=False)
    # 任务面板「按站点分组」持久化开关。
    TaskPanelGroupBySite = ConfigItem("TaskPanel", "GroupBySite", False, restart=False)
    lastToolTab = ConfigItem("ToolWindow", "LastTab", "rvInterface", restart=False)
    compactHeader = ConfigItem("Window", "CompactHeader", False, BoolValidator(), restart=False)
    postprocessImageFormat = OptionsConfigItem(
        "Postprocess", "ImageFormat", "keep", OptionsValidator(["keep", "webp", "avif"]), restart=False,
    )
    postprocessSkipCorrupt = ConfigItem("Postprocess", "SkipCorruptPages", False, BoolValidator(), restart=False)
    comicInfoEnabled = ConfigItem("Output", "ComicInfoEnabled", True, BoolValidator(), restart=False)
    rvUiState = ConfigItem("Rv", "UiState", {}, restart=False)
    subscribeFilterState = ConfigItem("Subscription", "FilterState", {}, restart=False)
    doh: "CgsConfig.DoH"
    search: "CgsConfig.Search"
    site_choices: "CgsConfig.SiteChoices"
    publish: "CgsConfig.Publish"

    class SiteChoices:
        def __init__(self, cfg: "CgsConfig"):
            self._cfg = cfg

        @staticmethod
        def _normalize(value: object, valid_indexes) -> list[int]:
            valid = {int(index) for index in valid_indexes}
            normalized = []
            for raw_index in list(value or []):
                index = int(raw_index)
                if index in valid and index not in normalized:
                    normalized.append(index)
            return sorted(normalized)

        def hidden(self, valid_indexes) -> set[int]:
            normalized = self._normalize(self._cfg.hiddenSiteChoices.value, valid_indexes)
            if normalized != self._cfg.hiddenSiteChoices.value:
                self._cfg.hiddenSiteChoices.value = normalized
            return set(normalized)

        def set_hidden(self, site_index: int, is_hidden: bool, valid_indexes) -> set[int]:
            valid = {int(index) for index in valid_indexes}
            index = int(site_index)
            if index not in valid:
                raise ValueError(f"invalid site index: {site_index}")
            hidden = self.hidden(valid)
            if is_hidden:
                hidden.add(index)
            else:
                hidden.discard(index)
            self._cfg.hiddenSiteChoices.value = sorted(hidden)
            self._cfg.save()
            return hidden

    class DoH:
        def __init__(self, cfg: "CgsConfig"):
            self._cfg = cfg

        @staticmethod
        def _normalize(value: object) -> str:
            raw_value = str(value or "").strip()
            return normalize_doh_url(raw_value) if raw_value else ""

        def get_url(self) -> str:
            return self._normalize(self._cfg.dohUrl.value)

        def get_history(self) -> list[str]:
            history = []
            for item in list(self._cfg.dohHistory.value or []):
                try:
                    normalized = self._normalize(item)
                except ValueError:
                    continue
                if normalized and normalized not in history:
                    history.append(normalized)
            return history

        def set_url(self, value: object) -> str:
            normalized = self._normalize(value)
            self._cfg.dohUrl.value = normalized
            if normalized:
                history = [item for item in self.get_history() if item != normalized]
                history.insert(0, normalized)
                self._cfg.dohHistory.value = history[:20]
            self._cfg.save()
            return normalized

    class Search:
        """Main-window search keyword history (site-agnostic MRU)."""

        MAX_HISTORY = 35

        def __init__(self, cfg: "CgsConfig"):
            self._cfg = cfg

        @staticmethod
        def canonicalize(term: object) -> str:
            return " ".join(str(term or "").split())

        def get_history(self) -> list[str]:
            history = []
            for item in list(self._cfg.searchHistory.value or []):
                normalized = self.canonicalize(item)
                if normalized and normalized not in history:
                    history.append(normalized)
            return history

        def add_history(self, term: object) -> list[str]:
            canonical = self.canonicalize(term)
            if not canonical or canonical.lower().startswith("dc:"):
                return self.get_history()
            history = [item for item in self.get_history() if item != canonical]
            history.insert(0, canonical)
            self._cfg.searchHistory.value = history[: self.MAX_HISTORY]
            self._cfg.save()
            return self.get_history()

        def remove_history(self, term: object) -> list[str]:
            """Drop one keyword from the history and persist immediately."""
            canonical = self.canonicalize(term)
            history = [item for item in self.get_history() if item != canonical]
            self._cfg.searchHistory.value = history
            self._cfg.save()
            return history

    class Publish:
        """Per-site publish-page URL overrides (set from the publish helper page)."""

        def __init__(self, cfg: "CgsConfig"):
            self._cfg = cfg

        def get_url(self, provider_name: str) -> str:
            urls = self._cfg.publishUrls.value or {}
            return str(urls.get(provider_name) or "").strip()

        def set_url(self, provider_name: str, value: object) -> str:
            normalized = str(value or "").strip()
            urls = dict(self._cfg.publishUrls.value or {})
            if normalized:
                urls[provider_name] = normalized
            else:
                urls.pop(provider_name, None)
            self._cfg.publishUrls.value = urls
            self._cfg.save()
            return normalized


class WebdavSetting:
    """WebDAV 推送配置。存在 qconfig，不进 conf.yml。"""

    MAX_ENDPOINT_HISTORY = 20

    def __init__(self, cfg: CgsConfig):
        self._cfg = cfg

    def get(self) -> dict:
        raw = self._cfg.get(self._cfg.webdavConf)
        return self._normalize(raw if isinstance(raw, dict) else {})

    def set(self, value: dict) -> dict:
        stored = self._normalize({**self.get(), **dict(value or {})})
        self._cfg.set(self._cfg.webdavConf, stored)
        self._record_endpoint(stored["endpoint"])
        return stored

    def get_endpoint_history(self) -> list[str]:
        """服务器地址 MRU（最近保存的排最前），供地址输入框补全。"""
        history = []
        for item in list(self._cfg.webdavEndpointHistory.value or []):
            endpoint = str(item or "").strip()
            if endpoint and endpoint not in history:
                history.append(endpoint)
        return history

    def _record_endpoint(self, endpoint: str) -> None:
        endpoint = str(endpoint or "").strip()
        if not endpoint:
            return
        history = [item for item in self.get_endpoint_history() if item != endpoint]
        history.insert(0, endpoint)
        self._cfg.set(self._cfg.webdavEndpointHistory, history[: self.MAX_ENDPOINT_HISTORY])

    @staticmethod
    def _normalize(raw: dict) -> dict:
        stored = {**WEBDAV_DEFAULT_CONF, **raw}
        stored["enabled"] = bool(stored["enabled"])
        for key in ("endpoint", "user", "root"):
            stored[key] = str(stored.get(key) or "").strip()
        stored["password"] = str(stored.get("password") or "")
        stored["root"] = stored["root"] or "/"
        for key in ("batch_limit", "concurrency"):
            stored[key] = int(stored.get(key) or 0) or int(WEBDAV_DEFAULT_CONF[key])
        stored["use_proxy"] = bool(stored.get("use_proxy"))
        return stored


cgs_cfg = CgsConfig()
qconfig.load(_qconfig_path("qc.json"), cgs_cfg)
cgs_cfg.site_choices = CgsConfig.SiteChoices(cgs_cfg)
cgs_cfg.doh = CgsConfig.DoH(cgs_cfg)
cgs_cfg.search = CgsConfig.Search(cgs_cfg)
cgs_cfg.publish = CgsConfig.Publish(cgs_cfg)
cgs_cfg.webdav = WebdavSetting(cgs_cfg)


class _MergedConfigStore:
    """让 ``cgs_cfg.save()`` 变成三方合并，而不是整文件覆盖本进程快照。

    GUI 与托盘是**两个进程**共写同一份 qc.json。``QConfig.save()`` 只会把本进程内存里的
    快照整体写出；托盘启动时加载一次后长期常驻，它保存任意一个键时就会把 GUI 期间写入的
    ``Search.RvFilterHistory`` 回退成自己的旧值——用户看到的就是「筛选历史没记住/丢失」。

    合并规则：只把本进程**相对启动快照改过**的键写回磁盘，其余键保留磁盘现值，
    因此任一进程的改动都不会被另一进程的陈旧快照抹掉。
    """

    def __init__(self, config: QConfig):
        self._config = config
        self._baseline = _config_item_values(config)

    def _path(self):
        return self._config.file

    def _read_disk(self) -> dict:
        path = self._path()
        if not path.exists():
            return {}
        try:
            return json.loads(path.read_text(encoding="utf-8") or "{}")
        except json.JSONDecodeError:
            return {}

    @staticmethod
    def _disk_item_value(disk_raw: dict, key: str):
        group, _, name = key.partition(".")
        section = disk_raw.get(group)
        if not name:
            return section
        if not isinstance(section, dict) or name not in section:
            return _MISSING
        return section[name]

    def save(self) -> None:
        path = self._path()
        disk_raw = self._read_disk()
        own_values = _config_item_values(self._config)
        for key, value in own_values.items():
            if self._baseline.get(key) == value:
                # 本进程没动过这个键：磁盘上可能是别的进程写的新值，不要覆盖。
                continue
            if self._disk_item_value(disk_raw, key) == value:
                continue
            _assign_item(disk_raw, key, value)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(disk_raw, ensure_ascii=False, indent=4), encoding="utf-8")
        os.replace(tmp, path)
        self._baseline = own_values

    def refresh(self) -> None:
        """重读磁盘，吸收其他进程的写入，并把当前内存状态作为新基线。"""
        path = self._path()
        if not path.exists():
            return
        qconfig.load(path, self._config)
        self._baseline = _config_item_values(self._config)


_config_store = _MergedConfigStore(cgs_cfg)
cgs_cfg.save = _config_store.save
cgs_cfg.refresh_from_disk = _config_store.refresh


class PreprocessVerdictStore:
    """站点预处理成功结论缓存（qconfig 持久化）。

    同一站点在同一 6 小时时隙（0/6/12/18/24 点，按本地时间对齐）内只成功预处理
    一次；命中时 GUI 直接重放首次 success 回调的收尾，不再发第二次任务。失败从不缓存：
    miss 必发一次真实探测，缓存失败会让一次网络抖动锁死 6 小时。

    依赖快照（代理 / DoH / 站点 cookies / 绑定域名）变化即失效重测，无需手动清除。
    """

    SLOT_HOURS = 6

    @staticmethod
    def context_fingerprint(*, proxies, doh_url="", cookies=None, domain=None) -> str:
        payload = {
            "proxies": sorted(str(p or "").strip() for p in (proxies or []) if str(p or "").strip()),
            "doh": str(doh_url or "").strip(),
            "cookies": {str(k): str(v) for k, v in sorted(dict(cookies or {}).items())},
            "domain": str(domain or "").strip(),
        }
        return base64.urlsafe_b64encode(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()).decode()

    @classmethod
    def current_slot(cls, now=None) -> int:
        # 按本地时间对齐到 SLOT_HOURS 整点（epoch 取模在非整除时区会漂移，故用本地日序）
        dt = datetime.fromtimestamp(now if now is not None else time.time())
        return dt.toordinal() * (24 // cls.SLOT_HOURS) + dt.hour // cls.SLOT_HOURS

    def __init__(self, cfg: CgsConfig):
        self._cfg = cfg

    def _entries(self) -> dict:
        raw = self._cfg.preprocessVerdicts.value
        return raw if isinstance(raw, dict) else {}

    @staticmethod
    def _site_key(site_index) -> str:
        return str(site_index)

    def get(self, site_index, **context) -> dict | None:
        """命中返回 verdict dict（含 messages 等），未命中返回 None。"""
        entry = self._entries().get(self._site_key(site_index))
        if not isinstance(entry, dict):
            return None
        if int(entry.get("slot") or -1) != self.current_slot():
            return None
        return entry if entry.get("context_fp") == self.context_fingerprint(**context) else None

    def record(self, site_index, verdict: dict, **context) -> None:
        entries = self._entries()
        entries[self._site_key(site_index)] = {
            **verdict, "slot": self.current_slot(), "context_fp": self.context_fingerprint(**context),
        }
        self._cfg.preprocessVerdicts.value = entries
        self._cfg.save()

    def clear(self, site_index=None) -> None:
        entries = self._entries()
        if site_index is None:
            if not entries:
                return
            entries = {}
        else:
            if entries.pop(self._site_key(site_index), None) is None:
                return
        self._cfg.preprocessVerdicts.value = entries
        self._cfg.save()

    def has_active_entry(self) -> bool:
        return any(
            isinstance(entry, dict) and int(entry.get("slot") or -1) == self.current_slot()
            for entry in self._entries().values()
        )


cgs_cfg.preprocess_verdicts = PreprocessVerdictStore(cgs_cfg)
