from PySide6.QtCore import Qt, QObject
from qfluentwidgets import InfoBarIcon, InfoBarPosition

from utils.i18n import t
from GUI.core import notify
from GUI.manager import _UpdateLauncher
from GUI.manager.async_task import AsyncTaskManager
from utils import conf
from utils.config.qc import cgs_cfg
from utils.website.contracts import PreprocessResult
from utils.website.site_runtime import GuiSiteRuntime
from utils.website.preprocess import site_db_path
from variables import SPIDERS, VER, Spider

# ehentai 的成功收尾要挂不可序列化的线程 runtime（attach_ehentai_runtime），不进状态机。
_VERDICT_EXCLUDED_SITES = {Spider.EHENTAI}

# custom 通道 level → InfoBarIcon 成员名（InfoBarIcon 无 INFO 成员，直接 [level.upper()] 会 KeyError）。
_ICON_BY_LEVEL = {"success": "SUCCESS", "info": "INFORMATION", "warning": "WARNING", "error": "ERROR"}


class PreprocessManager(QObject):
    def __init__(self, gui):
        super().__init__()
        self.gui = gui
        self.show_err = conf.log_level.lower() == "debug"
        self.task_manager = AsyncTaskManager(gui, gui)
        self._switch_generation = 0
        self._active_preprocess: tuple[int, int] | None = None
        self._infobar_host = self.gui.showArea
        self.last_failed = False

    def _next_generation(self):
        self._switch_generation += 1
        self.task_manager.cancel_all_tasks()
        return self._switch_generation

    def handle_choosebox_changed(self, index: int, gui_site_runtime: GuiSiteRuntime | None):
        generation = self._next_generation()
        self._active_preprocess = (index, generation)
        self._sync_preview_runtime(index, gui_site_runtime, runtime_ready=False)
        self._start_preprocess(index, generation)

        if index in Spider.aggr():
            self._add_aggr_search()
        if index in Spider.clip():
            self.gui.clipBtn.setVisible(True)
            self.gui.clipBtn.setEnabled(1)

    def _sync_preview_runtime(self, index: int, gui_site_runtime: GuiSiteRuntime | None, *, runtime_ready: bool):
        if index not in SPIDERS or gui_site_runtime is None or not runtime_ready:
            return self.gui.preview_mgr.handle_choosebox_changed(index, None)
        self.gui.preview_mgr.handle_choosebox_changed(index, gui_site_runtime)

    def _start_preprocess(self, index: int, generation: int):
        self.last_failed = False
        cached = self._verdict_hit(index)
        if cached is not None:
            self._replay_verdict(index, generation, cached)
            return

        def task(progress_callback=None):
            gui_site_runtime = self.gui.gui_site_runtime
            if gui_site_runtime is None:
                raise RuntimeError("gui_site_runtime unavailable for preprocess flow")
            return gui_site_runtime.preprocess(conf_state=conf, progress_callback=progress_callback)

        self.task_manager.execute_simple_task(
            task_func=task, success_callback=lambda result: self._on_preprocess_success(index, generation, result),
            error_callback=lambda error: self._on_preprocess_error(index, generation, error), show_error_info=self.show_err,
            tooltip_title=t("%s 预处理", SPIDERS.get(index, str(index))), tooltip_content=t("处理中..."),
            task_id=f"preprocess_{index}_{generation}",
        )

    def _verdict_context(self, index: int) -> dict:
        """预处理输入快照：任一项变化（改代理 / 改 DoH / 登录换 cookie / 换域名）都会使 verdict 失效。"""
        runtime = self.gui.gui_site_runtime
        domain = runtime.resolved_gui_domain() if runtime is not None and runtime.site_index == index else None
        return {
            "proxies": conf.proxies, "doh_url": cgs_cfg.doh.get_url(),
            "cookies": conf.cookies.get(SPIDERS[index]), "domain": domain,
        }

    def _verdict_hit(self, index: int) -> dict | None:
        if index in _VERDICT_EXCLUDED_SITES or index not in SPIDERS:
            return None
        return cgs_cfg.preprocess_verdicts.get(index, **self._verdict_context(index))

    def _replay_verdict(self, index: int, generation: int, cached: dict):
        """命中缓存：不发第二次任务，直接重放首次回调的收尾。"""
        if not self._is_current_flow(index, generation):
            return
        result = PreprocessResult(
            ready=True, block_search=bool(cached.get("block_search")), domain=cached.get("domain"),
            runtime_ready=bool(cached.get("runtime_ready")), messages=tuple(cached.get("messages") or ()),
            state_flags={"verdict_cache_hit": True},
        )
        self.last_failed = bool(result.block_search)
        if result.domain and index in SPIDERS:
            self._refresh_runtime_domain(index, result.domain)
        if index == Spider.NHENTAI and result.runtime_ready:
            self._preload_nhentai_catalog()
        self._sync_preview_runtime(index, self.gui.gui_site_runtime, runtime_ready=result.runtime_ready)
        if index == Spider.HITOMI and result.runtime_ready and site_db_path("hitomi").exists():
            self._add_hitomi_tool()
        if result.block_search:
            self.gui.disable_start()
        for message in result.messages:
            self._display_message(message)

    def _record_verdict(self, index: int, result: PreprocessResult | None):
        """只缓存成功态：失败必须让下次探测真发请求，否则网络抖动会锁死 6 小时。"""
        if result is None or not result.ready or index in _VERDICT_EXCLUDED_SITES or index not in SPIDERS:
            return
        verdict = {
            "ok": True, "block_search": bool(result.block_search), "domain": result.domain,
            "runtime_ready": bool(result.runtime_ready), "messages": list(result.messages),
        }
        cgs_cfg.preprocess_verdicts.record(index, verdict, **self._verdict_context(index))

    def _on_preprocess_success(self, index: int, generation: int, result: PreprocessResult):
        try:
            if not self._is_current_flow(index, generation):
                return
            if not isinstance(result, PreprocessResult):
                raise TypeError(f"unexpected preprocess result: {type(result)!r}")

            self.last_failed = bool(result.block_search)
            self._apply_site_preprocess_result(index, result)

            self._record_verdict(index, result)
            for message in result.messages:
                self._display_message(message)
            for action in result.actions:
                self._apply_action(action, index, generation)
        finally:
            self._clear_active_preprocess(index, generation)

    def _apply_site_preprocess_result(self, index: int, result: PreprocessResult):
        if result.domain and index in SPIDERS:
            self._refresh_runtime_domain(index, result.domain)
        self._sync_preview_runtime(index, self.gui.gui_site_runtime, runtime_ready=result.runtime_ready)
        if result.block_search:
            self.gui.disable_start()

    def _on_preprocess_error(self, index: int, generation: int, error: str):
        try:
            if not self._is_current_flow(index, generation):
                return
            self.last_failed = True
            self._sync_preview_runtime(index, None, runtime_ready=False)
            if index != Spider.HITOMI:
                self.gui.disable_start()
            self.gui.say(f"<br>{t('❌ 预处理执行失败，请查看日志')}")
            self.gui.log.error(error)
        finally:
            self._clear_active_preprocess(index, generation)

    def _display_message(self, message: dict):
        channel = message.get("channel", "text")
        level = str(message.get("level", "info")).lower()
        text = str(message.get("text", ""))
        text_key = message.get("text_key")
        if not text and text_key:
            if text_key == "ACCESS_FAIL":
                text = t("当前`配置代理`或`全局代理`等环境无法访问<br>请前往网站访问排查（尚不支持该网站墙内直连）")
            else:
                text = str(text_key)
        if channel == "text":
            self.gui.say(text, ignore_http=bool(message.get("ignore_http", False)))
            return
        if channel == "infobar":
            notify.show(
                level,
                title=message.get("title", ""),
                content=text, position=message.get("position", InfoBarPosition.BOTTOM),
                duration=message.get("duration", -1 if level == "error" else 2500),
                parent=message.get("parent", self.gui.infobar_surface()),
            )
            return
        if channel == "custom":
            notify.show(
                level,
                title=message.get("title", ""), content=text,
                parent=message.get("parent", self.gui.infobar_surface()),
                url=message["url"], url_name=message["url_name"],
                icon=InfoBarIcon[_ICON_BY_LEVEL[level]],
                position=message.get("position", InfoBarPosition.BOTTOM), duration=message.get("duration", -1),
            )
            return
        raise ValueError(f"unsupported preprocess message channel: {channel!r}")

    def _apply_action(self, action: dict, index: int, generation: int):
        action_type = action.get("type")
        if action_type == "open_publish_flow":
            return self.gui.do_publish()
        if action_type == "attach_ehentai_runtime":
            # 局部 import：browser_window 会拉入 PySide6.QtWebEngineCore，
            # 那是 Qt6WebEngineCore.dll（195MB）的冷读，不能挂在启动关键路径上。
            from GUI.browser_window import BrowserWindow

            runtime = action["runtime"]
            self.gui.sut = runtime
            BrowserWindow.eh_kits = runtime
            return
        if action_type == "add_hitomi_tool":
            return self._add_hitomi_tool()
        if action_type == "launch_update_flow":
            _UpdateLauncher(VER).run()
            self.gui.close()
            return
        raise ValueError(f"unsupported preprocess action: {action_type!r}")

    def _is_current_flow(self, index: int, generation: int) -> bool:
        """货币判据：generation 未过期，且 chooseBox 仍选中该站点。"""
        if generation != self._switch_generation:
            return False
        return self.gui.chooseBox.currentIndex() == index

    def _preload_nhentai_catalog(self):
        # catalog 是惰性全局单例：缓存命中不发任务，首次任务里装好的数据在本进程
        # 未必存在，重放时必须本地重载，否则 nhentai 解析拿不到 tag 映射。
        from utils.website.nhentai import NhentaiUtils

        NhentaiUtils.preload_tag_catalog(site_db_path("nhentai"))

    def _add_hitomi_tool(self):
        # CGS011: hitomi.db 受管预设资产的落盘状态即挂载门；CGS006 P4: 窗按需建，页随预处理链路挂。
        if not site_db_path("hitomi").exists():
            return
        self.gui.request_tool_page("htInterface")
        self.gui.htBtn.setVisible(True)

    def _add_aggr_search(self):
        # CGS006 P4: 窗按需建，页随站点选择/预处理链路挂，不等按钮点击。
        self.gui.request_tool_page("asInterface")
        self.gui.aggrBtn.setVisible(True)

    def server_mode_switch_blockers(self) -> list[str]:
        blockers = []
        if self._active_preprocess is not None:
            blockers.append("preprocess")
        preprocess_tasks = [task_id for task_id in self.task_manager.get_running_tasks() if str(task_id).startswith("preprocess_")]
        if preprocess_tasks:
            blockers.append("preprocess task")
        return blockers

    def cleanup(self):
        self._next_generation()
        self._active_preprocess = None
        self.task_manager.reset()

    def _refresh_runtime_domain(self, index: int, domain: str | None):
        if not domain:
            return
        gui_site_runtime = self.gui.gui_site_runtime
        if gui_site_runtime is None or gui_site_runtime.site_index != index:
            return
        updated_runtime = gui_site_runtime.with_domain(domain)
        self.gui.gui_site_runtime = updated_runtime
        if getattr(self.gui, "BrowserWindow", None):
            self.gui.BrowserWindow.apply_standard_environment()
        capsule = getattr(self.gui, "siteLatencyCapsule", None)
        if capsule is not None and getattr(capsule, "_site_index", 0) == index:
            from utils.site_latency import resolve_site_probe_url

            new_url = resolve_site_probe_url(index, gui_site_runtime=updated_runtime)
            prev_url = getattr(capsule, "_last_probe_url", "") or (
                capsule.last_result.target_url if capsule.last_result is not None else ""
            )
            capsule._gui_site_runtime = updated_runtime
            if new_url and new_url != prev_url:
                capsule.probe_site(index, gui_site_runtime=updated_runtime)

    def _clear_active_preprocess(self, index: int, generation: int):
        if self._active_preprocess == (index, generation):
            self._active_preprocess = None
