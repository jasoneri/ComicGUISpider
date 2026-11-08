import base64
import json
import shutil
import time
from datetime import datetime

from qfluentwidgets import QConfig, ConfigItem, RangeConfigItem, RangeValidator, qconfig

from utils.config import WEBDAV_DEFAULT_CONF, ScriptConf, conf_dir, qconfig_dir
from utils.network.doh_policy import normalize_doh_url
from utils.script.entry_migrate import move_entry_identity


def _qconfig_path(name: str):
    target = qconfig_dir.joinpath(name)
    legacy = conf_dir.joinpath(name)
    if legacy.exists() and not target.exists():
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(legacy), str(target))
    return target


def _default_danbooru_view_ratio() -> int:
    danbooru_config = getattr(ScriptConf(iname="img"), "danbooru", {}) or {}
    return int(danbooru_config.get("view_ratio") or 65)


class CgsConfig(QConfig):
    proxyHistory = ConfigItem("Proxy", "History", ["127.0.0.1:7890"], restart=False)
    dohUrl = ConfigItem("DoH", "Url", "", restart=False)
    dohHistory = ConfigItem("DoH", "History", [], restart=False)
    searchHistory = ConfigItem("Search", "History", [], restart=False)
    scriptWinRect = ConfigItem("ScriptWindow", "Rect", [], restart=False)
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


class CbgConfig(QConfig):
    scanRoot = ConfigItem("Scan", "Root", "", restart=False)
    includePrevious = ConfigItem("Random", "IncludePrevious", True, restart=False)
    randomCount = ConfigItem("Random", "Count", 10, restart=False)
    generatedPaths = ConfigItem("History", "GeneratedPaths", [], restart=False)


cbg_cfg = CbgConfig()
qconfig.load(_qconfig_path("qc_cbg.json"), cbg_cfg)


class PawchiveConfig(QConfig):
    """Pawchive配置管理，包含过滤和收藏功能"""
    filterText = ConfigItem("Filter", "FilterText", "", restart=False)
    favoriteAuthors = ConfigItem("Favorites", "Authors", [], restart=False)
    fav: "PawchiveConfig.Favorites"

    class Favorites:
        def __init__(self, cfg: "PawchiveConfig"):
            self._cfg = cfg

        def in_(self, author_id: str) -> bool:
            return author_id in self.get_favorites()

        def faved_(self, author_id: str) -> bool:
            return self.in_(author_id)

        def toggle_favorite(self, author_id: str) -> bool:
            favorites = self.get_favorites()
            if author_id in favorites:
                favorites.remove(author_id)
                is_favorited = False
            else:
                favorites.append(author_id)
                is_favorited = True
            self._cfg.favoriteAuthors.value = favorites
            self._cfg.save()
            return is_favorited

        def get_favorites(self) -> list[str]:
            return list(self._cfg.favoriteAuthors.value or [])


pawchive_cfg = PawchiveConfig()
move_entry_identity()
qconfig.load(_qconfig_path("qc_pawchive.json"), pawchive_cfg)
pawchive_cfg.fav = PawchiveConfig.Favorites(pawchive_cfg)


class DanbooruConfig(QConfig):
    DEFAULT_FAVORITE_GROUP = "normal"
    LEGACY_DEFAULT_FAVORITE_GROUP = "Favorites"
    RESERVED_SEARCH_KEYS = frozenset({"History", LEGACY_DEFAULT_FAVORITE_GROUP, DEFAULT_FAVORITE_GROUP})

    searchHistory = ConfigItem("Search", "History", [], restart=False)
    searchExtra = ConfigItem("Search", "SearchExtra", [], restart=False)
    searchFavorites = ConfigItem("Search", "Favorites", {}, restart=False)
    searchFavoritesTranslateMap = ConfigItem("Search", "FavoritesTranslateMap", {}, restart=False)
    view_ratio = RangeConfigItem("Viewer", "ViewRatio", _default_danbooru_view_ratio(), RangeValidator(30, 85), restart=False)
    player = ConfigItem("Viewer", "Player", {}, restart=False)
    zoom_index = ConfigItem("Viewer", "ZoomIndex", 2, restart=False)
    # Tag 导出面板屏幕几何 [x, y, width, height]；空列表表示尚未记忆，走默认尺寸。
    tagExportPanelRect = ConfigItem("TagExportPanel", "Rect", [], restart=False)
    # Tag 导出面板 Comfy 生成设置：UNET 预设键、图内补全开关、重绘强度，随面板开合记忆。
    tagExportComfyUnet = ConfigItem("TagExportPanel", "ComfyUnet", "turbo", restart=False)
    tagExportWd14Enabled = ConfigItem("TagExportPanel", "Wd14Enabled", False, restart=False)
    tagExportDenoise = RangeConfigItem("TagExportPanel", "Denoise", 100, RangeValidator(10, 100), restart=False)
    # Fav-chip group → PromptDoc section (body/character/artist/series). Preference bag only;
    # never Search/Favorites content — see danbooru-global-push-pattern panel-pref boundary.
    tagExportFavGroupSections = ConfigItem("TagExportPanel", "FavGroupSections", {}, restart=False)

    @staticmethod
    def canonicalize_term(term: str) -> str:
        return " ".join((term or "").split())

    def _normalize_search_favorites_payload(self, payload: object) -> dict[str, list[str]]:
        if not isinstance(payload, dict):
            return {}

        normalized_payload = {}
        for raw_name, raw_tags in payload.items():
            group_name = self.canonicalize_term(str(raw_name))
            if not group_name or group_name == "History":
                continue
            if group_name == self.LEGACY_DEFAULT_FAVORITE_GROUP:
                group_name = self.DEFAULT_FAVORITE_GROUP
            if not isinstance(raw_tags, list):
                continue

            tags = []
            seen_tags = set()
            for raw_tag in raw_tags:
                tag = self.canonicalize_term(str(raw_tag))
                if not tag or tag in seen_tags:
                    continue
                seen_tags.add(tag)
                tags.append(tag)
            normalized_payload[group_name] = tags
        return normalized_payload

    def _normalize_search_favorites_value(self) -> dict[str, list[str]]:
        normalized_payload = self._normalize_search_favorites_payload(self.searchFavorites.value)
        if normalized_payload != self.searchFavorites.value:
            self.searchFavorites.value = normalized_payload
        return normalized_payload

    def _normalize_translate_map_payload(self, payload: object) -> dict[str, str]:
        if not isinstance(payload, dict):
            return {}
        normalized_payload: dict[str, str] = {}
        for raw_origin, raw_translated in payload.items():
            origin = self.canonicalize_term(str(raw_origin))
            translated = self.canonicalize_term(str(raw_translated))
            if not origin or not translated:
                continue
            normalized_payload[origin] = translated
        return normalized_payload

    def get_translate_map(self) -> dict[str, str]:
        normalized_payload = self._normalize_translate_map_payload(self.searchFavoritesTranslateMap.value)
        if normalized_payload != self.searchFavoritesTranslateMap.value:
            self.searchFavoritesTranslateMap.value = normalized_payload
        return dict(normalized_payload)

    def save_translate_map(self, payload: object) -> dict[str, str]:
        normalized_payload = self._normalize_translate_map_payload(payload)
        if normalized_payload != self.searchFavoritesTranslateMap.value:
            self.searchFavoritesTranslateMap.value = normalized_payload
            self.save()
        return dict(normalized_payload)

    def merge_translate_map(self, translations: object) -> dict[str, str]:
        """Background-safe merge: keep existing map entries, overwrite only provided keys."""
        merged = self.get_translate_map()
        if isinstance(translations, dict):
            for raw_origin, raw_translated in translations.items():
                origin = self.canonicalize_term(str(raw_origin))
                translated = self.canonicalize_term(str(raw_translated))
                if not origin or not translated:
                    continue
                merged[origin] = translated
        return self.save_translate_map(merged)

    def drop_translate_keys(self, tags: object) -> dict[str, str]:
        current_map = self.get_translate_map()
        if not current_map:
            return current_map
        drop_keys = {
            canonical
            for raw_tag in (tags or [])
            if (canonical := self.canonicalize_term(str(raw_tag)))
        }
        if not drop_keys:
            return current_map
        next_map = {
            origin: translated
            for origin, translated in current_map.items()
            if origin not in drop_keys
        }
        return self.save_translate_map(next_map)

    def display_tag(self, origin: str) -> str:
        canonical = self.canonicalize_term(origin)
        if not canonical:
            return ""
        return self.get_translate_map().get(canonical) or canonical

    def toDict(self, serialize=True):
        self._normalize_search_favorites_value()
        self.get_translate_map()
        return super().toDict(serialize=serialize)

    def get_view_ratio_percent(self) -> int:
        return int(self.view_ratio.value)

    def get_view_ratio(self) -> float:
        return self.get_view_ratio_percent() / 100

    def get_player(self) -> dict:
        player = self.player.value if isinstance(self.player.value, dict) else {}
        muted = player.get("muted", True)
        volume = player.get("volume", 30)
        normalized = {
            "muted": muted if isinstance(muted, bool) else True,
            "volume": max(0, min(100, volume if isinstance(volume, int) else 30)),
        }
        if normalized != self.player.value:
            self.player.value = dict(normalized)
        return dict(normalized)

    def save_player(self, *, muted=None, volume=None) -> dict:
        player = self.get_player()
        if muted is not None:
            player["muted"] = bool(muted)
        if volume is not None:
            player["volume"] = max(0, min(100, int(volume)))
        if player != self.player.value:
            self.player.value = dict(player)
            self.save()
        return dict(player)

    def get_tag_export_panel_rect(self) -> list[int]:
        raw_rect = self.tagExportPanelRect.value
        if not isinstance(raw_rect, list) or len(raw_rect) < 4:
            return []
        try:
            return [int(value) for value in raw_rect[:4]]
        except (TypeError, ValueError):
            return []

    def save_tag_export_panel_rect(self, x: int, y: int, width: int, height: int) -> list[int]:
        rect = [int(x), int(y), int(width), int(height)]
        if rect != self.tagExportPanelRect.value:
            self.tagExportPanelRect.value = list(rect)
            self.save()
        return list(rect)

    def get_tag_export_comfy_unet(self) -> str:
        """返回存储的 UNET 预设键；预设键合法性由调用方按注册表校验。"""
        return str(self.tagExportComfyUnet.value or "")

    def save_tag_export_comfy_unet(self, preset_name: str) -> str:
        preset_name = str(preset_name or "")
        if preset_name != self.tagExportComfyUnet.value:
            self.tagExportComfyUnet.value = preset_name
            self.save()
        return preset_name

    def get_tag_export_wd14_enabled(self) -> bool:
        return bool(self.tagExportWd14Enabled.value)

    def save_tag_export_wd14_enabled(self, enabled: bool) -> bool:
        enabled = bool(enabled)
        if enabled != self.tagExportWd14Enabled.value:
            self.tagExportWd14Enabled.value = enabled
            self.save()
        return enabled

    def get_tag_export_denoise(self) -> int:
        return int(self.tagExportDenoise.value)

    def save_tag_export_denoise(self, value: int) -> int:
        value = max(10, min(100, int(value)))
        if value != self.tagExportDenoise.value:
            self.tagExportDenoise.value = value
            self.save()
        return value

    _TAG_EXPORT_FAV_SECTIONS = frozenset({"body", "character", "artist", "series"})

    def get_tag_export_fav_group_sections(self) -> dict[str, str]:
        """Panel preference bag: favorite group name → insertion section.

        Dumb read only — no favorites invalidate / no tab push.
        """
        raw_mapping = self.tagExportFavGroupSections.value
        if not isinstance(raw_mapping, dict):
            return {}
        normalized: dict[str, str] = {}
        for raw_group_name, raw_section in raw_mapping.items():
            group_name = str(raw_group_name or "").strip()
            section = str(raw_section or "").strip()
            if not group_name or section not in self._TAG_EXPORT_FAV_SECTIONS:
                continue
            normalized[group_name] = section
        return normalized

    def save_tag_export_fav_group_sections(self, mapping: dict[str, str] | None) -> dict[str, str]:
        """Persist fav-group section map under TagExportPanel; never touches Search/Favorites."""
        normalized: dict[str, str] = {}
        if isinstance(mapping, dict):
            for raw_group_name, raw_section in mapping.items():
                group_name = str(raw_group_name or "").strip()
                section = str(raw_section or "").strip()
                if not group_name or section not in self._TAG_EXPORT_FAV_SECTIONS:
                    continue
                normalized[group_name] = section
        if normalized != self.tagExportFavGroupSections.value:
            self.tagExportFavGroupSections.value = dict(normalized)
            self.save()
        return dict(normalized)

    def get_history(self):
        return list(self.searchHistory.value)

    def add_history(self, term: str):
        canonical = self.canonicalize_term(term)
        if not canonical:
            return []
        history = [item for item in self.searchHistory.value if item != canonical]
        history.insert(0, canonical)
        self.searchHistory.value = history[:50]
        self.save()
        return self.get_history()

    def get_search_extra(self):
        return list(self.searchExtra.value)

    def add_search_extra(self, term: str):
        canonical = self.canonicalize_term(term)
        if not canonical:
            return
        extras = [item for item in self.searchExtra.value if item != canonical]
        extras.insert(0, canonical)
        self.searchExtra.value = extras[:30]
        self.save()

    class Favorites:
        def __init__(self, cfg: "DanbooruConfig"):
            self._cfg = cfg

        @property
        def payload(self) -> dict[str, list[str]]:
            normalized_payload = self._cfg._normalize_search_favorites_value()
            return {group_name: list(tags) for group_name, tags in normalized_payload.items()}

        def save_payload(self, payload: object) -> dict[str, list[str]]:
            normalized_payload = self._cfg._normalize_search_favorites_payload(payload)
            if normalized_payload != self._cfg.searchFavorites.value:
                self._cfg.searchFavorites.value = normalized_payload
            else:
                self._cfg.searchFavorites.value = {group_name: list(tags) for group_name, tags in normalized_payload.items()}
            self._cfg.save()
            return {group_name: list(tags) for group_name, tags in normalized_payload.items()}


danbooru_cfg = DanbooruConfig()
qconfig.load(_qconfig_path("qc_danbooru.json"), danbooru_cfg)
danbooru_cfg.fav = DanbooruConfig.Favorites(danbooru_cfg)
danbooru_cfg._normalize_search_favorites_value()
