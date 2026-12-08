from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import typing as t

import httpx

from utils import conf, i18n, ori_path
from utils.core import ManagedAsset
from utils.network.doh import build_http_transport
from variables import Spider

from .contracts import PreprocessResult
from .core import Cache

if t.TYPE_CHECKING:
    from .site_runtime import GuiSiteRuntime


DB_CACHE_TTL_HOURS = 480
# GitHub preset primary; ImgBed ASSETS_FALLBACK when mapped in the preset release
# describe manifest (see utils.core.preset_manifest_map).
# 映射解析必须在预处理运行时才发生：模块级求值会把一次网络 GET 带进 import 路径
# （路径/源解析必须 import-safe）。


def site_db_path(name: str) -> Path:
    """站点 db 落盘路径（单一事实源）：预处理下载目标与 GUI 侧挂载门读同一路径。"""
    return ori_path.joinpath(f"__temp/{name}.db")


async def run_site_preprocess(
    gui_site_runtime: "GuiSiteRuntime", *, conf_state=conf, data_client: httpx.AsyncClient | None = None, progress_callback=None
) -> PreprocessResult:
    owns_data_client = data_client is None
    resolved_data_client = data_client
    site_key = gui_site_runtime.site_index
    try:
        if site_key == Spider.MANGA_COPY:
            return await _preprocess_manga_copy(gui_site_runtime)
        if site_key == Spider.JM:
            return _preprocess_jm_like(gui_site_runtime)
        if site_key == Spider.WNACG:
            return _preprocess_wnacg(gui_site_runtime, conf_state=conf_state)
        if site_key == Spider.EHENTAI:
            return await _preprocess_ehentai(gui_site_runtime, conf_state=conf_state)
        if site_key == Spider.HITOMI:
            resolved_data_client = _ensure_data_client(resolved_data_client, gui_site_runtime=gui_site_runtime)
            return await _preprocess_hitomi(gui_site_runtime, data_client=resolved_data_client, progress_callback=progress_callback)
        if site_key == Spider.NHENTAI:
            resolved_data_client = _ensure_data_client(resolved_data_client, gui_site_runtime=gui_site_runtime)
            return await _preprocess_nhentai(gui_site_runtime, data_client=resolved_data_client, progress_callback=progress_callback)
        return await _preprocess_test_index(gui_site_runtime)
    finally:
        if owns_data_client and resolved_data_client is not None:
            await resolved_data_client.aclose()


def _ensure_data_client(
    data_client: httpx.AsyncClient | None,
    *,
    gui_site_runtime: "GuiSiteRuntime",
) -> httpx.AsyncClient:
    if data_client is not None:
        return data_client
    transport_config = gui_site_runtime.runtime_context.transport
    proxies = list(transport_config.proxies)
    doh_url = transport_config.doh_url
    transport, trust_env = build_http_transport("proxy", proxies, doh_url=doh_url, is_async=True, retries=2)
    return httpx.AsyncClient(transport=transport, trust_env=trust_env)


def _message(level: str, text: str, *, channel: str = "text", **kwargs) -> dict[str, t.Any]:
    return {"level": level, "text": text, "channel": channel, **kwargs}


def _action(action_type: str, **kwargs) -> dict[str, t.Any]:
    return {"type": action_type, **kwargs}


@dataclass(frozen=True, slots=True)
class ReleaseAssetResult:
    ready: bool
    cache_hit: bool
    cache_expired: bool
    db_path: Path
    errors: tuple[str, ...] = ()


class ReleaseAssetCache:
    def __init__(
        self, *, name: str, db_path: Path, download_urls: tuple[str, ...], data_client: httpx.AsyncClient,
        progress_callback=None, label: str | None = None, timeout: int = 30, cache_ttl_hours: int = DB_CACHE_TTL_HOURS,
    ):
        self.name = name
        self.db_path = db_path
        self.download_urls = download_urls
        self.data_client = data_client
        self.progress_callback = progress_callback
        self.label = label or f"{name} db"
        self.timeout = timeout
        self.cache_ttl_hours = cache_ttl_hours
        self.cache = Cache(f"{name}.db")

    async def ensure(self) -> ReleaseAssetResult:
        cached_db_path = self.cache.run(lambda: None, self.cache_ttl_hours)
        if cached_db_path:
            return ReleaseAssetResult(True, True, False, t.cast(Path, cached_db_path))
        self._emit_legacy_download_start()
        ready, errors = await self._download()
        return ReleaseAssetResult(ready, False, self.cache.state == "expired", self.db_path, tuple(errors))

    def _emit_legacy_download_start(self) -> None:
        progress_start = getattr(self.progress_callback, "download_start", None)
        if callable(self.progress_callback) and not callable(progress_start):
            self.progress_callback(f"{self.label} dling...")

    async def _download(self) -> tuple[bool, list[str]]:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = self.db_path.with_suffix(".db.tmp")
        errors: list[str] = []
        progress_reset = getattr(self.progress_callback, "download_reset", None)
        progress_start = getattr(self.progress_callback, "download_start", None)
        progress_advance = getattr(self.progress_callback, "download_advance", None)
        progress_finish = getattr(self.progress_callback, "download_finish", None)
        try:
            for url in self.download_urls:
                try:
                    if callable(progress_reset):
                        progress_reset(label=self.label)
                    async with self.data_client.stream("GET", url, follow_redirects=True, timeout=self.timeout) as resp:
                        resp.raise_for_status()
                        total_header = resp.headers.get("Content-Length", "").strip()
                        # Use 0 for unknown size so every progress reporter receives
                        # the same integer-only byte-count contract.
                        total_bytes = int(total_header) if total_header.isdigit() else 0
                        if callable(progress_start):
                            progress_start(label=self.label, total_bytes=total_bytes)
                        with open(tmp_path, "wb") as file_obj:
                            async for chunk in resp.aiter_bytes(chunk_size=8192):
                                file_obj.write(chunk)
                                if callable(progress_advance):
                                    progress_advance(len(chunk), label=self.label, total_bytes=total_bytes)
                    os.replace(str(tmp_path), str(self.db_path))
                    if callable(progress_finish):
                        progress_finish(label=self.label)
                    return True, errors
                except Exception as exc:
                    tmp_path.unlink(missing_ok=True)
                    errors.append(f"{url}: {exc}")
            return False, errors
        finally:
            tmp_path.unlink(missing_ok=True)


class PreprocessRuntimeProbe:
    def __init__(self, gui_site_runtime: "GuiSiteRuntime"):
        self.gui_site_runtime = gui_site_runtime

    async def manga_copy_cache_hit(self) -> bool:
        runtime = self.gui_site_runtime.create_thread_site_runtime()
        try:
            return runtime.reqer.aes_cache_hit()
        finally:
            await runtime.aclose()

    async def manga_copy_access(self) -> tuple[bool, str]:
        runtime = self.gui_site_runtime.create_thread_site_runtime()
        try:
            return await runtime.reqer.probe_access()
        finally:
            await runtime.aclose()

    async def access_ready(self) -> bool:
        runtime = self.gui_site_runtime.create_thread_site_runtime()
        try:
            test_index = getattr(runtime.reqer, "test_index", None)
            if not callable(test_index):
                raise RuntimeError(f"{self.gui_site_runtime.name} preprocess access probe requires reqer.test_index()")
            return bool(test_index())
        finally:
            await runtime.aclose()

    async def verified_runtime(self):
        runtime = self.gui_site_runtime.create_thread_site_runtime()
        try:
            test_index = getattr(runtime.reqer, "test_index", None)
            if not callable(test_index):
                raise RuntimeError(f"{self.gui_site_runtime.name} preprocess access probe requires reqer.test_index()")
            if test_index():
                return runtime
        except Exception:
            await runtime.aclose()
            raise
        await runtime.aclose()
        return None


def _domain_cache_hit(gui_site_runtime: "GuiSiteRuntime") -> bool:
    # CGS018: site preprocess daily-cache gate (manga_copy/jm/wnacg).
    return bool(gui_site_runtime.peek_cached_domain())


async def _preprocess_manga_copy(gui_site_runtime: "GuiSiteRuntime") -> PreprocessResult:
    probe = PreprocessRuntimeProbe(gui_site_runtime)
    if await probe.manga_copy_cache_hit():
        return PreprocessResult(ready=True, runtime_ready=True,
            messages=(_message("success", "<br>➖ 缓存处于有效期内，跳过测试"),),
            state_flags={"cache_hit": True, "access_ready": True})
    ready, detail = await probe.manga_copy_access()
    if not ready:
        return PreprocessResult(
            ready=False, block_search=True,
            messages=(_message("error", f"<br>❌ 拷贝访问检测失败：{detail}"),),
            state_flags={"cache_hit": False, "access_ready": False, "error": detail},
        )
    return PreprocessResult(ready=True, runtime_ready=True,
        messages=(_message("success", "<br>✅ 拷贝预处理完成"),), state_flags={"cache_hit": False, "access_ready": True})


def _preprocess_jm_like(gui_site_runtime: "GuiSiteRuntime") -> PreprocessResult:
    cache_hit = _domain_cache_hit(gui_site_runtime)
    try:
        domain = gui_site_runtime.get_domain()
    except (httpx.HTTPError, ConnectionError, RuntimeError, ValueError) as exc:
        return PreprocessResult(ready=False, block_search=True, messages=(_message("error", "<br>❌ 域名获取/测试失效，按内置浏览器引导操作"),),
            actions=(_action("open_publish_flow"),), state_flags={"cache_hit": cache_hit, "domain_ready": False, "error": str(exc)})
    message = ("<br>➖ 缓存处于有效期内，跳过测试" if cache_hit else "<br>✅ 已设置有效域名")
    return PreprocessResult(ready=True, domain=domain, runtime_ready=True, messages=(_message("success", message),),
        state_flags={"cache_hit": cache_hit, "domain_ready": True})


def _preprocess_wnacg(gui_site_runtime: "GuiSiteRuntime", *, conf_state=conf) -> PreprocessResult:
    if conf_state.proxies:
        domain = gui_site_runtime.provider_cls.domain  # remark wnacg 代理下不能锁 国内域名 前置
        return PreprocessResult(ready=True, domain=domain, runtime_ready=True, messages=(_message("info", "🔔 已设置代理，跳过域名缓存处理"),),
            state_flags={"proxy_configured": True, "domain_ready": True})
    return _preprocess_jm_like(gui_site_runtime)


async def _preprocess_ehentai(gui_site_runtime: "GuiSiteRuntime", *, conf_state=conf) -> PreprocessResult:
    cookies_ready = bool(conf_state.cookies.get("ehentai"))
    if not cookies_ready:
        return PreprocessResult(ready=False, block_search=True,
            messages=(_message("error", i18n.t("访问 exhentai 必须设置`cookies-eh`"), channel="infobar"),),
            state_flags={"cookies_ready": False, "access_ready": False})

    verified_runtime = await PreprocessRuntimeProbe(gui_site_runtime).verified_runtime()
    provider_index = gui_site_runtime.provider_cls.index
    provider_domain = gui_site_runtime.provider_cls.domain
    if verified_runtime is None:
        return PreprocessResult(ready=False, block_search=True,
            messages=(_message("error", i18n.t("当前`cookies-eh`或`配置代理`或`全局代理`等环境无法访问<br>请前往网站访问排查（尚不支持该网站墙内直连）"), channel="custom", url=provider_index, url_name=gui_site_runtime.name),),
            state_flags={"cookies_ready": True, "access_ready": False})

    attach_runtime_action = _action("attach_ehentai_runtime", runtime=verified_runtime)
    return PreprocessResult(ready=True, domain=provider_domain, runtime_ready=True,
        messages=(_message("success", "<br>✅ exhentai access pass"),), actions=(attach_runtime_action,),
        state_flags={"cookies_ready": True, "access_ready": True})

async def _preprocess_hitomi(
    gui_site_runtime: "GuiSiteRuntime", *, data_client: httpx.AsyncClient, progress_callback=None,
) -> PreprocessResult:
    return await HitomiDatabasePreprocess(gui_site_runtime, data_client, progress_callback).run()


async def _preprocess_nhentai(
    gui_site_runtime: "GuiSiteRuntime", *, data_client: httpx.AsyncClient, progress_callback=None
) -> PreprocessResult:
    return await NhentaiDatabasePreprocess(gui_site_runtime, data_client, progress_callback).run()


async def _preprocess_test_index(gui_site_runtime: "GuiSiteRuntime") -> PreprocessResult:
    access_ready = await PreprocessRuntimeProbe(gui_site_runtime).access_ready()
    if not access_ready:
        return PreprocessResult(
            ready=False, block_search=True,
            messages=(_message("error", i18n.t("当前`配置代理`或`全局代理`等环境无法访问<br>请前往网站访问排查（尚不支持该网站墙内直连）"), channel="custom",
                url=gui_site_runtime.provider_cls.index, url_name=gui_site_runtime.name),),
            state_flags={"access_ready": False},
        )
    return PreprocessResult(ready=True, runtime_ready=True,
        messages=(_message("success", f"<br>✅ {gui_site_runtime.name} 访问检测通过"),), state_flags={"access_ready": True})


class SiteDatabasePreprocess:
    CACHE_TTL_HOURS = DB_CACHE_TTL_HOURS

    name: str
    download_urls: tuple[str, ...]
    data_required = True
    data_ready_action: str | None = None

    def __init__(self, gui_site_runtime: "GuiSiteRuntime", data_client: httpx.AsyncClient, progress_callback=None):
        self.gui_site_runtime = gui_site_runtime
        self.runtime_probe = PreprocessRuntimeProbe(gui_site_runtime)
        self.asset_cache = ReleaseAssetCache(
            name=self.name, db_path=ori_path.joinpath(f"__temp/{self.name}.db"), download_urls=self.download_urls,
            data_client=data_client, progress_callback=progress_callback, timeout=30, cache_ttl_hours=self.CACHE_TTL_HOURS,
        )
        self.db_path = self.asset_cache.db_path
        self.messages: list[dict[str, t.Any]] = []
        self.actions: list[dict[str, t.Any]] = []
        self.state_flags: dict[str, t.Any] = {}

    async def run(self) -> PreprocessResult:
        access_ready = await self.runtime_probe.access_ready()
        self.state_flags["access_ready"] = access_ready
        if access_ready:
            self.messages.append(_message("success", f"<br>✅ {self.name} access pass"))
        else:
            self.messages.append(_message("error", i18n.t("当前`配置代理`或`全局代理`等环境无法访问<br>请前往网站访问排查（尚不支持该网站墙内直连）"), channel="custom",
                url=self.gui_site_runtime.provider_cls.index, url_name=self.gui_site_runtime.name))

        asset_result = await self.asset_cache.ensure()
        data_ready = asset_result.ready
        self.db_path = asset_result.db_path
        self.state_flags["cache_hit"] = asset_result.cache_hit
        self.state_flags["cache_expired"] = asset_result.cache_expired
        if asset_result.errors:
            self.state_flags[f"{self.name}_db_errors"] = asset_result.errors
        if self.state_flags["cache_hit"]:
            self.messages.append(_message("info", f"➖ {self.name} db 缓存有效，跳过下载"))
        elif data_ready:
            self.messages.append(_message("success", f"<br>✅ {self.name} db downloaded"))
        else:
            self.messages.append(_message("error", f"<br>❌ {self.name}-db download failed"))
        if data_ready:
            data_ready = await self.after_data_ready()
        if data_ready and self.data_ready_action is not None:
            self.actions.append(_action(self.data_ready_action))
        self.state_flags["data_ready"] = data_ready

        ready = access_ready and data_ready if self.data_required else access_ready
        return PreprocessResult(ready=ready, block_search=False, runtime_ready=ready, messages=tuple(self.messages),
            actions=tuple(self.actions), state_flags=self.state_flags)

    async def after_data_ready(self) -> bool:
        return True


class HitomiDatabasePreprocess(SiteDatabasePreprocess):
    name = "hitomi"
    data_required = False
    data_ready_action = "add_hitomi_tool"

    @property
    def download_urls(self) -> tuple:
        return ManagedAsset("hitomi.db").urls


class NhentaiDatabasePreprocess(SiteDatabasePreprocess):
    name = "nhentai"

    @property
    def download_urls(self) -> tuple:
        return ManagedAsset("nhentai.db").urls

    async def after_data_ready(self) -> bool:
        from .nhentai import NhentaiUtils

        try:
            self.state_flags["nhentai_tag_catalog_counts"] = NhentaiUtils.preload_tag_catalog(self.db_path)
        except Exception as exc:
            self.state_flags["nhentai_db_preload_error"] = str(exc)
            self.messages.append(_message("error", f"<br>❌ nhentai tag catalog preload failed: {exc}"))
            return False
        return True

