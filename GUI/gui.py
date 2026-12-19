import os
import pathlib
import sys
import time
import random
import threading
import traceback
import contextlib
import warnings
from PySide6.QtGui import QColor, QIcon, QKeySequence, QGuiApplication, QPainter, QPixmap, QShortcut, QTextCursor
from PySide6.QtCore import (
    QObject, QThread, Qt, QCoreApplication, QUrl, QRect, QTimer,
    QEventLoop, QSignalBlocker, Signal,
)
from GUI.core import notify
from GUI.core.timer import safe_single_shot
from PySide6.QtWidgets import QApplication, QMainWindow, QToolButton
from qfluentwidgets import Action, FluentIcon as FIF, InfoBarPosition

from GUI.uic.qfluent import (
    MonkeyPatch as FluentMonkeyPatch, CustomSplashScreen
)
from GUI.uic.qfluent.components.search_suggest_controller import SearchSuggestController
from GUI.mainwindow import MitmMainWindow
from GUI.core.font import font_color
from GUI.core.theme import setupTheme, theme_mgr
from GUI.core.anim import PopupAnimator
from GUI.types import GUIFlowStage, PreviewRequestState, SearchLifecycleState, SearchUiState
from utils.config.qc import cgs_cfg
from variables import *
from utils import conf, p, curr_os, select, bs_theme, ori_path
from utils.i18n import get_language, set_language, t
_UNSET = object()

_PAGE_BTN_ICON_RESOURCES = (
    ("previousPageBtn", ":/page/previous_page.png"),
    ("nextPageBtn", ":/page/next_page.png"),
    ("pageJumpBtn", ":/page/jump_page.png"),
)


def _build_tinted_page_icon(resource_path: str, is_dark: bool) -> QIcon:
    src = QPixmap(resource_path)
    if src.isNull():
        return QIcon(resource_path)
    if src.width() > 64 or src.height() > 64:
        src = src.scaled(64, 64, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)

    def _tint(color: QColor) -> QPixmap:
        pm = QPixmap(src.size())
        pm.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pm)
        painter.drawPixmap(0, 0, src)
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceIn)
        painter.fillRect(pm.rect(), color)
        painter.end()
        return pm

    normal_color = QColor("#f1f5f9") if is_dark else QColor("#1f2328")
    disabled_color = QColor(241, 245, 249, 85) if is_dark else QColor(31, 35, 40, 80)
    icon = QIcon()
    icon.addPixmap(_tint(normal_color), QIcon.Mode.Normal, QIcon.State.Off)
    icon.addPixmap(_tint(disabled_color), QIcon.Mode.Disabled, QIcon.State.Off)
    return icon

def _safe_disconnect(signal, slot=None):
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        with contextlib.suppress(TypeError, RuntimeError):
            if slot is None:
                signal.disconnect()
            else:
                signal.disconnect(slot)


class _EnvPreflightRelay(QObject):
    """Thread-safe unparented relay delivering background env-fingerprint probes to GUI thread."""

    finished = Signal(object)


class SpiderGUI(QMainWindow, MitmMainWindow):
    setup_finished = Signal()
    exception_feedback_requested = Signal(str, str)
    # Background fetch → main-thread publish (must be QueuedConnection; QTimer from
    # worker threads does not reliably schedule on the GUI thread).
    online_favorites_ready = Signal(str, int, object)  # provider_name, site_index, books
    BrowserWindow = None  # CGS001 browser init/show flow
    toolWorkspaceWindow = None
    conf_dia = None  # CGS006: construct on demand (P4)
    web_is_r18 = False
    gui_site_runtime = None  # CGS001 choose-box site flow
    dl_mgr = None
    sut = None
    bsm = None  # rv 表数据缓存（utils.redViewer_tools.ShowIndex | None）
    flow_stage: GUIFlowStage = GUIFlowStage.IDLE
    sv_path = None
    rv_tools = None
    splashWait = 3

    def __init__(self, parent=None):
        self.st = time.time()
        if (app := QApplication.instance()) is not None:
            app.setAttribute(Qt.ApplicationAttribute.AA_DontCreateNativeWidgetSiblings, True)
        super(SpiderGUI, self).__init__(parent)
        self.log = conf.cLog(name="GUI")
        self.log.debug(f"{conf.settings=}")
        self.log.debug(f"{cgs_cfg.doh.get_url()=}")
        self._post_first_paint_setup_requested = False
        self._post_first_paint_setup_started = False
        self._early_shell_prepared = False
        self._shell_geometry_locked = False
        self._server_mode_switch_requested = False
        self._closing = False
        self._shortcut_cheatsheet = None
        self.timeline_tip_mgr = None
        self._tour_overlay = None
        self._tour_browser_window = None
        self._pending_rv_sauce_visible = False  # CGS006: 工作区窗建窗时应用（addonsInterface.sauceCell）
        self._pending_tool_pages: set[str] = set()
        self._conf_accept_bound = False
        self._splash_finished = False
        self._warmup_started = False
        self._rv_startup_scan_done = False
        self._env_preflight_relay: _EnvPreflightRelay | None = None
        self._l2d_awaiting_ready_notice = False
        self._pending_l2d_return_cue = False
        self._pending_l2d_degrade_reason: str | None = None
        self._l2d_infobar = None
        # self.log.debug(f'-*- 主进程id {os.getpid()}')
        self.setupUi(self)
        self.exception_feedback_requested.connect(self._show_exception_feedback, Qt.QueuedConnection)
        self.online_favorites_ready.connect(self._on_online_favorites_ready, Qt.QueuedConnection)

    def _pick_sleep_widget_image(self, *, allow_random: bool) -> str | None:
        if allow_random and getattr(self.bg_mgr, "bg_fs", []):
            return random.choice(self.bg_mgr.bg_fs)[0]
        return self.bg_mgr.bg_f

    def resize(self, *args):
        if self._shell_geometry_locked:
            return
        return super().resize(*args)

    def setMaximumSize(self, *args):
        if self._shell_geometry_locked:
            return
        return super().setMaximumSize(*args)

    def setupUi(self, MainWindow):
        try:
            conf.sv_path.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            self.log.warning(f"failed creating sv_path {conf.sv_path}: {exc}")
        # 单主窗同壳早显：先激活主题与记忆几何，挂原生 CustomSplashScreen 直接在最终位置上屏首绘；
        # 再在遮罩背后装配整棵 Ui_MainWindow、扫描壁纸目录、加载翻译与样式，全程单窗口零跳变。
        theme_mgr._ensure_bootstrapped()
        self.prepare_early_shell()
        self.splashScreen = CustomSplashScreen(self)
        self.splashScreen.resize(self.size())
        self.show()
        QApplication.processEvents(QEventLoop.ProcessEventsFlag.ExcludeUserInputEvents)
        super(SpiderGUI, self).setupUi(MainWindow)
        # C3: single suggest popup owner for the search box; needs searchinput
        # from the generated setupUi above, and set_completer (chooseBox flow)
        # routes through it afterwards.
        self.suggest = SearchSuggestController(self, self.searchinput)
        self.setup_sleep_widget(self._pick_sleep_widget_image(allow_random=False))
        set_language(conf.lang)
        self.apply_translations()
        setupTheme(self)
        self._apply_page_frame_theme()
        _page_theme_cb = self._apply_page_frame_theme
        theme_mgr.subscribe(_page_theme_cb)
        self.destroyed.connect(lambda _obj=None, cb=_page_theme_cb: theme_mgr.unsubscribe(cb))
        self.splashScreen.raise_()

    def start_post_first_paint_setup(self):
        if self._post_first_paint_setup_requested or self._post_first_paint_setup_started:
            return
        self._post_first_paint_setup_requested = True
        safe_single_shot(10, self.setupUi_)

    def setupUi_(self):
        if self._post_first_paint_setup_started:
            return
        self._post_first_paint_setup_started = True
        # CGS006: import only the submodules needed for P2 — not GUI.manager barrel.
        from utils.redViewer_tools import Handler as rVtools
        from GUI.manager.task_progress import TaskProgressManager
        from GUI.manager.rv import RVManager
        self.task_init()
        self.task_mgr = TaskProgressManager(self)
        self.task_mgr.init_native_panel()
        self.rv_tools = rVtools()
        self.rv_mgr = RVManager(self)
        self.rv_mgr.busy_changed.connect(self._on_rv_busy_changed_for_warmup)
        # 不在启动关键路径上同步扫描 —— 与导入风暴重叠会因 GIL 争用拖出秒级卡顿
        self.rv_mgr.schedule_startup_scan()
        self.browser_zoom_factor = 1.0  # WebEngine 用户缩放率，生命周期同 SpiderGUI
        self.textBrowser.clear()
        self.finish_setup()

    def finish_setup(self):
        # Splash must always be scheduled even if P2 bind fails (conf/schema).
        # Otherwise a single ValueError in generation_bind leaves CustomSplashScreen stuck.
        try:
            self.generation_bind()
        except Exception:
            if not hasattr(self, "tf"):
                self.tf = None
            import sys
            sys.excepthook(*sys.exc_info())
        if not getattr(self, "_startup_completed", False):
            # Import warmup is staggered until splash + RvThread finish (or chooseBox / fallback)
            # so cold HDD startup does not contend on GIL & disk platter during setupUi_/L2D/RV.
            self.startup_only()
            safe_single_shot(250, self._mount_l2d_stage)
            self._startup_completed = True

    def _mount_l2d_stage(self):
        if self._closing or getattr(self, "l2d_stage", None) is not None:
            return
        from GUI.manager.cutin_director import CutinDirector
        from GUI.uic.qfluent.components.cutin_bubble import CutinDialogueController, is_sleep_widget_active
        from GUI.uic.qfluent.components.l2d_stage_host import CgsL2dStageWidget

        self.l2d_stage = CgsL2dStageWidget(self, mount_delay_ms=0)
        self.l2d_stage.set_splash_active(not getattr(self, "_splash_finished", False))

        sample_cutin_manifest = ori_path.joinpath("assets", "stage", "@cgs", "sample_cutin_manifest.json")
        cutin_clips_dir = ori_path.joinpath("GUI", "src", "l2d_stage", "assets")
        if sample_cutin_manifest.is_file():
            cutin_url = "cgs-stage://app/index.html?mode=cutin&manifest=cgs-stage://assets/@cgs/sample_cutin_manifest.json"
        elif cutin_clips_dir.is_dir() and any(cutin_clips_dir.glob("cutin_*.webm")):
            cutin_url = "cgs-stage://app/index.html?mode=cutin"
        else:
            cutin_url = ""

        if cutin_url:
            from GUI.uic.qfluent.components.l2d_stage_host import CgsCutinOverlay

            self.cutin_overlay = CgsCutinOverlay(
                self,
                cutin_url=cutin_url,
                mount_delay_ms=0,
            )
        else:
            self.cutin_overlay = None

        self.cutin_director = CutinDirector(self, reduced_motion=self.l2d_stage.settings.reduced_motion, stage_enabled=self.l2d_stage.settings.stage_enabled)
        bridge = "(function(){var b=function(){var r=window.CgsL2dStage;if(!r||window.__cgsCutinPlay)return;window.__cgsStageConfigure=c=>r.setOptions(c||{});window.__cgsStageSetPaused=p=>r.setActive(!p);window.__cgsStageSetGaze=(x,y)=>r.setGaze(x,y);window.__cgsCutinPlay=e=>Promise.resolve(r.playCutin(e)).catch(()=>{});window.__cgsCutinStop=()=>r.stopCutin();};if(window.CgsL2dStage)b();else window.addEventListener('cgs-stage-ready',b,{once:true});})();"
        self.l2d_stage.stage_ready.connect(lambda h=self.l2d_stage: h.web_page and h.web_page.runJavaScript(bridge))
        if self.cutin_overlay is not None:
            self.cutin_overlay.overlay_ready.connect(lambda h=self.cutin_overlay: h.web_page and h.web_page.runJavaScript(bridge))
        if callable(getattr(self, "_on_l2d_atlas_download_started", None)):
            self.l2d_stage.atlas_download_started.connect(self._on_l2d_atlas_download_started)
        self.l2d_stage.stage_ready.connect(lambda: self.cutin_director.set_stage_available(True))
        self.l2d_stage.stage_ready.connect(self.sync_mascot_bubble_surface)
        if callable(getattr(self, "_on_l2d_stage_ready_for_guidance", None)):
            self.l2d_stage.stage_ready.connect(self._on_l2d_stage_ready_for_guidance)
        self.l2d_stage.degraded_to_static.connect(self._on_stage_degraded_to_static)
        self.mid_mgr.state_changed.connect(self._on_mid_state_changed_for_stage)
        self.dl_mgr.all_jobs_finished.connect(self._on_all_jobs_finished_for_stage)
        self.l2d_stage.headpat_combo_triggered.connect(lambda _n: [self.cutin_director.notify_headpat() for _ in range(5)])
        if self.cutin_overlay is not None:
            self.cutin_director.cutin_triggered.connect(lambda ev, dur: self.cutin_overlay.play_cutin(ev, duration_sec=dur))
        self.l2d_stage.mount(self)
        if self.cutin_overlay is not None:
            self.cutin_overlay.mount(self)
        if not self.l2d_stage.is_live:
            self.refresh_sleep_label_size()
        self.cutin_dialogue_ctrl = CutinDialogueController(self)
        self.bind_mascot_bubble_controller(self.cutin_dialogue_ctrl)
        if is_sleep_widget_active(self):
            safe_single_shot(1500, self.cutin_dialogue_ctrl.maybe_sync_in_background)

    def _on_mid_state_changed_for_stage(self, st, _s):
        self.cutin_director.burst_crawl_started.emit(st)
        l2d_stage = getattr(self, "l2d_stage", None)
        if l2d_stage is not None:
            state_val = str(getattr(st, "value", st)).lower()
            if state_val == "running":
                l2d_stage.dispatch_event("BURST_CRAWL_START")
            elif state_val == "idle" and getattr(l2d_stage, "current_state", None) == "WORKING":
                l2d_stage.set_state("IDLE")

    def _is_conf_dialog_visible(self) -> bool:
        from shiboken6 import isValid

        dia = getattr(self, "conf_dia", None)
        return dia is not None and isValid(dia) and dia.isVisible()

    def _close_l2d_infobar(self):
        from shiboken6 import isValid

        bar = getattr(self, "_l2d_infobar", None)
        self._l2d_infobar = None
        if bar is not None and isValid(bar):
            bar.close()

    def _on_l2d_atlas_download_started(self):
        self._l2d_awaiting_ready_notice = True
        self._pending_l2d_degrade_reason = None
        if (
            self._splash_finished
            and not self._closing
            and os.environ.get("CGS_STARTUP_PROBE") != "1"
            and self.isVisible()
            and not self._is_conf_dialog_visible()
            and not self.sleepWidget.isVisible()
        ):
            self._show_l2d_fetching_infobar()

    def _show_l2d_fetching_infobar(self):
        self._close_l2d_infobar()
        self._l2d_infobar = notify.show(
            "info",
            title="",
            content=t("正在后台下载 L2D 素材，完成后将自动切换"),
            parent=self.infobar_surface(),
            position=InfoBarPosition.TOP,
            duration=3500,
            category="l2d_stage",
        )

    def _on_l2d_stage_ready_for_guidance(self):
        self._pending_l2d_degrade_reason = None
        self._close_l2d_infobar()
        if not self._l2d_awaiting_ready_notice:
            return
        self._l2d_awaiting_ready_notice = False
        if self._closing or os.environ.get("CGS_STARTUP_PROBE") == "1":
            return
        if self._is_conf_dialog_visible() or not self._splash_finished or not self.isVisible():
            self._pending_l2d_return_cue = True
            return
        self._announce_l2d_ready_on_main_window()

    def _consume_pending_l2d_return_cue(self):
        from shiboken6 import isValid

        if not isValid(self) or self._closing or self._is_conf_dialog_visible() or not self._pending_l2d_return_cue:
            return
        l2d_stage = getattr(self, "l2d_stage", None)
        self._pending_l2d_return_cue = False
        if l2d_stage is not None and l2d_stage.is_live and self.isVisible():
            self._announce_l2d_ready_on_main_window()

    def _announce_l2d_ready_on_main_window(self):
        self._close_l2d_infobar()
        l2d_stage = getattr(self, "l2d_stage", None)
        if l2d_stage is not None and l2d_stage.is_live:
            l2d_stage.set_state("HAPPY")
        self._l2d_infobar = notify.show(
            "success",
            title="",
            content=t("L2D 看板娘已就绪 · 点击可互动"),
            parent=self.infobar_surface(),
            position=InfoBarPosition.TOP,
            duration=3200,
            category="l2d_stage",
        )

    def _announce_l2d_degrade_warning(self, reason: str):
        if reason in ("disabled", "reduced_motion"):
            return
        self._close_l2d_infobar()
        self._l2d_infobar = notify.show(
            "warning",
            title="",
            content=t("L2D 看板娘素材下载失败，已保持静态看板图；请在配置检查代理后切换 L2D 重试"),
            parent=self.infobar_surface(),
            position=InfoBarPosition.TOP,
            duration=6000,
            category="l2d_stage",
        )

    def _retry_l2d_stage_if_needed(self):
        l2d_stage = getattr(self, "l2d_stage", None)
        if l2d_stage is not None and hasattr(l2d_stage, "retry_if_needed"):
            l2d_stage.retry_if_needed()

    def _on_stage_degraded_to_static(self, reason):
        # _degrade() 只 show() sleepLabel；它被 QStackedLayout 接管期间几何被挪到 (0,0)，
        # 不触发宿主 Resize 就没人调 refresh_sleep_label_size，静态图会顶在顶部。
        self.refresh_sleep_label_size()
        self.sync_mascot_bubble_surface()
        self._l2d_awaiting_ready_notice = False
        if reason in ("disabled", "reduced_motion"):
            self._pending_l2d_return_cue = False
            self._pending_l2d_degrade_reason = None
            return
        if self._closing or os.environ.get("CGS_STARTUP_PROBE") == "1" or not hasattr(self, "infobar_surface"):
            return
        if not getattr(self, "_splash_finished", False):
            self._pending_l2d_degrade_reason = reason
            return
        if self.isVisible() and not self._is_conf_dialog_visible():
            self._announce_l2d_degrade_warning(reason)

    def _on_all_jobs_finished_for_stage(self):
        es = list(self.task_mgr._entries.values())
        if not es:
            return
        l2d_stage = getattr(self, "l2d_stage", None)
        if all(e.progress.completed and e.progress.job_successful for e in es):
            self.cutin_director.notify_all_tasks_complete(
                {"total": len(es), "completed": len(es), "remaining": 0, "job_successful": True}
            )
            if l2d_stage is not None:
                l2d_stage.dispatch_event("ALL_TASKS_COMPLETE")
        elif any(not e.progress.job_successful for e in es):
            if l2d_stage is not None:
                l2d_stage.dispatch_event("DOWNLOAD_ERROR")

    def _restore_feedback_panel(self):
        from GUI.tools.chore import TextUtils
        self.textBrowser.clear()
        self.textBrowser.append(TextUtils.description())
        self.textBrowser.moveCursor(QTextCursor.MoveOperation.End)

    def _finish_splash_and_announce_l2d(self):
        from shiboken6 import isValid

        if not isValid(self):
            return
        self.splashScreen.finish()
        self._splash_finished = True
        l2d_stage = getattr(self, "l2d_stage", None)
        if l2d_stage is not None and hasattr(l2d_stage, "set_splash_active"):
            l2d_stage.set_splash_active(False)
        self._maybe_start_import_warmup()
        if self._closing or os.environ.get("CGS_STARTUP_PROBE") == "1" or not self.isVisible():
            return
        if l2d_stage is not None and l2d_stage.is_atlas_fetching:
            self._l2d_awaiting_ready_notice = True
            if not self.sleepWidget.isVisible():
                self._show_l2d_fetching_infobar()
        elif self._pending_l2d_degrade_reason:
            reason = self._pending_l2d_degrade_reason
            self._pending_l2d_degrade_reason = None
            self._announce_l2d_degrade_warning(reason)
        elif self._pending_l2d_return_cue:
            self._consume_pending_l2d_return_cue()

    def startup_only(self):
        from GUI.manager import UpdateNotifier
        from GUI.manager.timeline_tip import TimelineTipManager
        self.update_notifier = UpdateNotifier(self)
        self.update_notifier.check_on_startup()
        self.timeline_tip_mgr = TimelineTipManager(self)
        self.timeline_tip_mgr.check_on_startup()
        past = time.time() - self.st
        delay_ms = int((0 if past >= self.splashWait else self.splashWait - past) * 1000)
        safe_single_shot(delay_ms, self._finish_splash_and_announce_l2d)
        safe_single_shot(delay_ms + 260, self._maybe_auto_start_tour)
        safe_single_shot(delay_ms + 380, self._schedule_env_preflight)
        safe_single_shot(delay_ms + 3500, lambda: self._maybe_start_import_warmup(force=True))
        if os.environ.get("CGS_STARTUP_PROBE") != "1":
            # 错峰到 4.5s，避开启动前 4 秒的 import / RV 扫库窗口；
            # 只排队一次后台页缓存顺序预读，不导入 QtWebEngine、不阻塞主线程。
            safe_single_shot(4500, self.schedule_webengine_pread)

    def _handle_env_preflight_report(self, report):
        from shiboken6 import isValid

        if not isValid(self) or report is None:
            return report
        self.log.info(report.fingerprint)
        if getattr(self, "_closing", False) or os.environ.get("CGS_STARTUP_PROBE") == "1" or not self.isVisible():
            return report
        if report.low_integrity:
            notify.show(
                "warning",
                title="",
                content=t("检测到当前进程处于 Windows 低完整性（沙箱）权限，配置文件和下载目录可能无法写入，请以正常权限重新启动"),
                parent=self.infobar_surface(),
                position=InfoBarPosition.TOP,
                duration=8000,
                category="env_preflight",
            )
        elif not report.sv_probe.writable:
            notify.show(
                "warning",
                title="",
                content=t("当前存储路径不可写（%s），下载将无法保存，请在配置中重新选择目录", report.sv_probe.error or report.sv_probe.reason),
                parent=self.infobar_surface(),
                position=InfoBarPosition.TOP,
                duration=8000,
                category="env_preflight",
            )
        return report

    def _schedule_env_preflight(self):
        if getattr(self, "_closing", False):
            return
        from shiboken6 import isValid
        from utils import conf_dir

        sv_path = conf.sv_path
        lock = threading.Lock()
        alive_box = [True]
        running_box = [True]
        relay = _EnvPreflightRelay()
        self._env_preflight_relay = relay

        def _on_report(report, r=relay):
            if isValid(self) and self._env_preflight_relay is r:
                self._env_preflight_relay = None
            with lock:
                alive_box[0] = False
                should_delete = not running_box[0]
            if should_delete and isValid(r):
                r.deleteLater()
            if isValid(self):
                self._handle_env_preflight_report(report)

        def _on_owner_destroyed(*_args, r=relay):
            with lock:
                alive_box[0] = False
                should_delete = not running_box[0]
            if should_delete and isValid(r):
                r.deleteLater()

        relay.finished.connect(_on_report, Qt.ConnectionType.QueuedConnection)
        self.destroyed.connect(_on_owner_destroyed)

        def _worker():
            from utils.env_probe import collect_env_fingerprint

            report = None
            try:
                report = collect_env_fingerprint(conf_dir, sv_path)
            except Exception as exc:
                self.log.warning(f"[env-preflight] probe failed: {exc}")
            finally:
                with lock:
                    running_box[0] = False
                    should_emit = alive_box[0]
                if should_emit and isValid(relay):
                    relay.finished.emit(report)
                elif isValid(relay):
                    relay.deleteLater()

        threading.Thread(target=_worker, name="cgs-env-preflight", daemon=True).start()

    def _run_env_preflight(self):
        from utils import conf_dir
        from utils.env_probe import collect_env_fingerprint

        report = collect_env_fingerprint(conf_dir, conf.sv_path)
        return self._handle_env_preflight_report(report)

    def _on_rv_busy_changed_for_warmup(self, busy: bool):
        if not busy:
            self._rv_startup_scan_done = True
            self._maybe_start_import_warmup()

    def _maybe_start_import_warmup(self, *, force: bool = False):
        if getattr(self, "_closing", False) or getattr(self, "_warmup_started", False):
            return
        if not force and not (getattr(self, "_splash_finished", False) and getattr(self, "_rv_startup_scan_done", False)):
            return
        try:
            self._start_import_warmup()
        except Exception:
            import sys
            sys.excepthook(*sys.exc_info())

    def _start_import_warmup(self):
        """Background-import what startup deferred (providers + scrapy stack)."""
        if getattr(self, "_warmup_started", False):
            return
        self._warmup_started = True
        from GUI.core.warmup import ImportWarmupThread

        self.warmup_thread = ImportWarmupThread(self)
        self.warmup_thread.start()

    def generation_bind(self):
        # CGS006 P2: interactive-minimum only — ConfDialog/ToolWorkspaceWindow are P4.
        from utils.sql.download_state import DownloadStateStore
        from GUI.tools.chore import TextUtils
        from GUI.manager.clip import ClipGUIManager
        from GUI.manager.ags import AggrSearchManager
        from GUI.manager.mid import CGSMidManagerGUI
        from GUI.manager.preview import PreviewMgr
        from GUI.manager.publish import PublishDomainManager
        from GUI.manager.selection import SelectionFlowManager
        from GUI.manager.download import DownloadRuntimeManager
        from GUI.manager.share import Shares
        from GUI.manager.preprocess import PreprocessManager
        from GUI.manager.login import LoginManager
        self.flow_stage = GUIFlowStage.IDLE
        self.pageFrameClickCnt = 0
        self.conf_dia = None
        self.textBrowser.append(TextUtils.description())

        self.clip_mgr = ClipGUIManager(self)
        self.ags_mgr = AggrSearchManager(self)
        self.preview_mgr = PreviewMgr(self)
        self.publish_mgr = PublishDomainManager(self)
        self.shares = Shares(self)
        self.download_state = DownloadStateStore()
        self.dl_mgr = DownloadRuntimeManager(self)
        self.task_mgr.repair_action.bind_download_manager()
        self.sel_mgr = SelectionFlowManager(self)
        self.mid_mgr = CGSMidManagerGUI(self)
        self.login_mgr = LoginManager(self)
        self.dl_mgr.process_stage_changed.connect(self.mid_mgr.on_process_stage)
        if self.dl_mgr.process_stage:
            self.mid_mgr.on_process_stage(self.dl_mgr.process_stage)
        self.sel_mgr.decision_made.connect(self._on_decision_made)
        self.sel_mgr.skip_notified.connect(self._show_skip_info)

        self.sv_path = conf.sv_path
        # Set before any later bind that may throw (closeEvent uses self.tf).
        self.tf = None
        self.gui_site_runtime = None
        self.BrowserWindow = None
        self.bsm = None
        self.search_ui_state = SearchUiState()
        self.btn_logic_bind()
        self.set_shortcut()

        self.preprocess_mgr = PreprocessManager(self)
        _safe_disconnect(self.chooseBox.currentIndexChanged, self._chooseBox_changed_handle)
        self.chooseBox.currentIndexChanged.connect(self._chooseBox_changed_handle)
        self.refresh_lifecycle_state()
        self.setup_finished.emit()

    def ensure_conf_dialog(self):
        """CGS006 P4: build ConfDialog only when configuration UI is needed."""
        if self.conf_dia is None:
            from GUI.conf_dialog import ConfDialog
            self.conf_dia = ConfDialog(self)
            self._last_synced_proxies = list(conf.proxies or [])
            if not self._conf_accept_bound:
                self.conf_dia.confSaved.connect(self.set_completer)
                self.conf_dia.confSaved.connect(self._on_conf_saved_sync)
                self._conf_accept_bound = True
            update_notifier = getattr(self, "update_notifier", None)
            if update_notifier is not None:
                update_notifier.refresh_badges()
        return self.conf_dia

    def ensure_toolWorkspaceWindow(self, initial_tab: str | None = None):
        window = getattr(self, "toolWorkspaceWindow", None)
        if window is not None:
            return window
        from GUI.tools.workspace import ToolWorkspaceWindow
        self.toolWorkspaceWindow = ToolWorkspaceWindow(self, initial_tab=initial_tab)
        # sauce 已改由 addonsInterface 的 sauceCell 承载（按站点 R18 条件可见）。
        self.toolWorkspaceWindow.addons_interface.set_sauce_visible(self._pending_rv_sauce_visible)
        self.toolWorkspaceWindow.ensure_pending_pages(self._pending_tool_pages)
        self.toolWorkspaceWindow.destroyed.connect(lambda *_args: setattr(self, "toolWorkspaceWindow", None))
        return self.toolWorkspaceWindow

    def infobar_surface(self):
        """本窗的提示承载面：常态为 showArea，紧凑折叠态回退 centralwidget。"""
        if self.showArea.isVisible():
            return self.showArea
        return self.centralwidget

    def request_tool_page(self, page_key: str) -> None:
        """登记工具页挂载意图：窗已存在则立刻挂页，否则等首次建窗补挂。"""
        self._pending_tool_pages.add(page_key)
        window = getattr(self, "toolWorkspaceWindow", None)
        if window is not None:
            window.ensure_pending_pages((page_key,))

    def open_subscribe_window(self) -> None:
        existing = getattr(self, "toolWorkspaceWindow", None)
        # 页已构造才是「重开」：首次进页由 showEvent 自行 hydrate，再刷一遍是白付一遍。
        was_open = existing is not None and existing.subscribe_interface is not None
        window = self.ensure_toolWorkspaceWindow(initial_tab="subscribeInterface")
        window.show_page("subscribeInterface")
        if was_open:
            window.refresh_library()

    def open_subscribe_with_books(self, books) -> None:
        self.ensure_toolWorkspaceWindow(initial_tab="subscribeInterface").receive_pushed_books(list(books or []))

    def update_search_ui(self, *, session=_UNSET, request=_UNSET, controls_blocked=_UNSET):
        if session is not _UNSET:
            self.search_ui_state.session = session
        if request is not _UNSET:
            self.search_ui_state.request = request
        if controls_blocked is not _UNSET:
            self.search_ui_state.controls_blocked = bool(controls_blocked)
            self.clipBtn.setDisabled(self.search_ui_state.controls_blocked)
        self._apply_lifecycle_state()

    def refresh_lifecycle_state(self):
        self._apply_lifecycle_state()

    def _apply_lifecycle_state(self):
        has_selected_site = self.chooseBox.currentIndex() > 0
        has_search_site = self.chooseBox.currentIndex() in SPIDERS
        ui_state = self.search_ui_state
        request_running = ui_state.request is PreviewRequestState.Running
        choose_enabled = not has_selected_site
        search_enabled = (
            has_search_site
            and ui_state.session is SearchLifecycleState.Unlocked
            and not ui_state.controls_blocked
        )
        preview_enabled = has_search_site and not request_running and not ui_state.controls_blocked
        retry_enabled = has_selected_site
        if not has_search_site:
            show_ero = False
            show_manga = False
        else:
            show_ero = self.web_is_r18
            show_manga = not self.web_is_r18
        preview_mgr = getattr(self, "preview_mgr", None)
        preview_pageable = bool(has_search_site and preview_mgr and preview_mgr.is_pageable)
        preview_visible = preview_pageable and (
            self.flow_stage is GUIFlowStage.SEARCHED
            or (request_running and bool(getattr(self, "BrowserWindow", None)))
        )
        page_enabled = preview_visible and self.flow_stage is GUIFlowStage.SEARCHED and not request_running

        self.chooseBox.setEnabled(choose_enabled)
        self.searchinput.setEnabled(search_enabled)
        self.previewBtn.setVisible(show_ero)
        self.mpreviewBtn.setVisible(show_manga)
        self.retrybtn.setEnabled(retry_enabled)
        self.confBtn.setEnabled(True)
        self._set_page_frame_enabled(bool(page_enabled), visible=bool(preview_visible))

    def _apply_page_frame_theme(self, _theme=None):
        is_dark = theme_mgr.is_dark
        if is_dark:
            qss = (
                "QToolButton#previousPageBtn, QToolButton#nextPageBtn, QToolButton#pageJumpBtn {"
                " background-color: rgba(255, 255, 255, 0.08);"
                " border: 1px solid rgba(255, 255, 255, 0.14);"
                " border-radius: 5px;"
                " }"
                "QToolButton#previousPageBtn:hover, QToolButton#nextPageBtn:hover, QToolButton#pageJumpBtn:hover {"
                " background-color: rgba(255, 255, 255, 0.15);"
                " border-color: rgba(255, 255, 255, 0.22);"
                " }"
                "QToolButton#previousPageBtn:pressed, QToolButton#nextPageBtn:pressed, QToolButton#pageJumpBtn:pressed {"
                " background-color: rgba(255, 255, 255, 0.05);"
                " }"
                "QToolButton#previousPageBtn:disabled, QToolButton#nextPageBtn:disabled, QToolButton#pageJumpBtn:disabled {"
                " background-color: rgba(255, 255, 255, 0.03);"
                " border-color: rgba(255, 255, 255, 0.07);"
                " }"
            )
        else:
            qss = (
                "QToolButton#previousPageBtn, QToolButton#nextPageBtn, QToolButton#pageJumpBtn {"
                " background-color: rgba(255, 255, 255, 0.88);"
                " border: 1px solid rgba(0, 0, 0, 0.12);"
                " border-radius: 5px;"
                " }"
                "QToolButton#previousPageBtn:hover, QToolButton#nextPageBtn:hover, QToolButton#pageJumpBtn:hover {"
                " background-color: rgba(0, 0, 0, 0.05);"
                " border-color: rgba(0, 0, 0, 0.18);"
                " }"
                "QToolButton#previousPageBtn:pressed, QToolButton#nextPageBtn:pressed, QToolButton#pageJumpBtn:pressed {"
                " background-color: rgba(0, 0, 0, 0.09);"
                " }"
                "QToolButton#previousPageBtn:disabled, QToolButton#nextPageBtn:disabled, QToolButton#pageJumpBtn:disabled {"
                " background-color: rgba(0, 0, 0, 0.04);"
                " border-color: rgba(0, 0, 0, 0.08);"
                " }"
            )
        self.pageFrame.setStyleSheet(qss)
        if QApplication.instance() is None:
            return
        cache = getattr(self, "_page_icon_cache", None)
        if cache is None:
            cache = {}
            self._page_icon_cache = cache
        for attr, resource_path in _PAGE_BTN_ICON_RESOURCES:
            btn = getattr(self, attr, None)
            if isinstance(btn, QToolButton):
                key = (resource_path, is_dark)
                icon = cache.get(key)
                if icon is None:
                    icon = _build_tinted_page_icon(resource_path, is_dark)
                    cache[key] = icon
                btn.setIcon(icon)

    def _set_page_frame_enabled(self, enabled: bool, *, visible: bool | None = None):
        is_visible = bool(enabled) if visible is None else bool(visible)
        self.pageFrame.setVisible(is_visible)
        self.pageFrame.setEnabled(enabled)
        self._apply_page_frame_theme()

    def _create_gui_site_runtime(self, site_index: int):
        from utils.website.registry import create_gui_site_runtime
        if site_index in SPIDERS:
            return create_gui_site_runtime(site_index, conf_state=conf, default_doh_url=cgs_cfg.doh.get_url())

    def _destroy_browser_window(self):
        browser = self.BrowserWindow
        if not browser:
            return
        browser.set_close_handler(None)
        browser.close()
        browser.deleteLater()
        self.BrowserWindow = None

    def _chooseBox_changed_handle(self, index):
        self._pending_tool_pages.clear()
        l2d_stage = getattr(self, "l2d_stage", None)
        if index <= 0:
            self.search_ui_state = SearchUiState()
            self.web_is_r18 = False
            self.flow_stage = GUIFlowStage.IDLE
            self.login_mgr.on_site_changed(0)
            self.preview_mgr.handle_choosebox_changed(index, None)
            self.siteLatencyCapsule.clear_site()
            self.presetChipsBar.set_site_presets(0, [])
            if (
                l2d_stage is not None
                and l2d_stage.is_live
                and getattr(l2d_stage, "current_state", None) in ("DROWSY", "WORKING")
            ):
                l2d_stage.set_state("IDLE")
            self.refresh_lifecycle_state()
            return

        self._maybe_start_import_warmup(force=True)
        self.gui_site_runtime = self._create_gui_site_runtime(index)
        self.search_ui_state = SearchUiState()
        self.rv_tools.ero = 0
        self.web_is_r18 = index in Spider.specials()
        self._pending_rv_sauce_visible = self.web_is_r18
        # sauce 可见性走工作区窗的 addonsInterface.sauceCell。
        tool_workspace_window = getattr(self, "toolWorkspaceWindow", None)
        if tool_workspace_window is not None:
            tool_workspace_window.addons_interface.set_sauce_visible(self.web_is_r18)
        self.mid_mgr.set_lane_hidden("EP", self.web_is_r18)
        self.sut = None
        if index in (Spider.JM, Spider.WNACG) and not conf.proxies:
            self.domainBtn.setVisible(True)
        self.login_mgr.on_site_changed(index)
        if self.web_is_r18:
            self.rv_tools.ero = 1
        self.searchinput.setStatusTip(QCoreApplication.translate("MainWindow", STATUS_TIP.get(index) or ""))
        self._set_search_context_menu()
        if index in SPIDERS and not self.dl_mgr.spider_runtime:
            self.dl_mgr.start_runtime(index)
        self.chooseBox_changed_tips(index)
        if self.web_is_r18:
            self.sv_path = conf.sv_path.joinpath(t("_本子"))
        else:
            self.sv_path = conf.sv_path
        self.rv_mgr.sync_context()
        self.set_completer()
        self.siteLatencyCapsule.probe_site(index, gui_site_runtime=self.gui_site_runtime)
        self.flow_stage = GUIFlowStage.IDLE
        if l2d_stage is not None and l2d_stage.is_live:
            l2d_stage.dispatch_event("SITE_SELECT_R18" if self.web_is_r18 else "SITE_SELECT_NORMAL")
        self.preprocess_mgr.handle_choosebox_changed(index, self.gui_site_runtime)
        # 趁预处理 / 用户输入空档，把 Qt6WebEngineCore.dll 顺序扫进系统页缓存。
        self.schedule_webengine_pread()
        self.refresh_lifecycle_state()

    def chooseBox_changed_tips(self, index):
        self.pageEdit.setEnabled(index != Spider.EHENTAI)
        match index:
            case 1:
                self.pageEdit.setStatusTip(
                    self.pageEdit.statusTip() + f"  {t('拷贝漫画的翻页数使用的offset/序号，一页30条，想翻到第3页就填60(输出60-89)，类推')}"
                )
                self.say(font_color(t("拷贝已解锁章节，例如福利连<br>可用 recordTool 的 `显示记录` 进行快速操作"), cls='theme-highlight'))
            case 3:
                if not conf.proxies:
                    self.say(
                        font_color(
                            t("wancg 国内源偶尔会很慢抽风，报错的优先排查日志 <br>网络问题重启重试几次后还是一直出现同一种错误的话 加群反映/提issue<br>蓝色的`域名管理`按钮可换域名"),
                            cls='theme-highlight',
                        ),
                        ignore_http=True,
                    )
            case 4:
                self.say(
                    font_color(
                        t("exhentai使用指引（里站，非表站）<br>1. 确保你有一个能访问`exhentai.org`的账号<br> - 配置需设置`cookies-eh`的值，值生成参考配置详情里该字段说明。<br>2. (国内)确保你有一个可以使用的代理（不支持无代理直连）<br> - 可使用全局代理，或者配置代理"),
                        cls='theme-highlight',
                    )
                )
            case _:
                if self.gui_site_runtime is not None:
                    site_descs = {
                        "jm": t("支持多车号输入，例如`123456，654321，114514`（逗号分隔）<br>支持章节下载，点击下方区域卡片即可<br>设置cookies能解锁游客隐藏，解决无效车号等，但CGS暂不会自动更新cookie，按需时粘贴curl用"),
                        "mangabz": t("Māngabz 使用源为iphone网页版，逆天章节只有数字，例如第一卷和第一话都是1，需要根据相邻章节自己鉴别"),
                        "hitomi": t("除预设外，输入请使用 hitomi-tools ，<a href='https://img-cgs.101114105.xyz/file/1764957586207_hitomi-tools-usage.gif'>📹参考用法</a><br>1.不建议使用搜索，你的关键字极大可能无效 <br>2.hitomi无法使用映射<br>【国内Tip】不用代理也能跑哦(￣﹃￣)震惊吧，不过预览时访问链接涉及官网域名的就不行了"),
                        "h_comic": t("h-comic 为前端渲染站，建议优先使用简短关键词（如作品名核心词）进行搜索；搜索结果为空时可换同义词重试"),
                        "dm5": t("dm5 热门版权漫画几率不提供阅读"),
                    }
                    desc = site_descs.get(self.gui_site_runtime.name)
                    if desc:
                        self.say(font_color(desc, cls='theme-highlight'), ignore_http=True)
        if index in Spider.mangas():
            self.say(font_color(t("点击卡片右上角 ★ 加进本地收藏"), cls='theme-tip'))

    def set_shortcut(self):
        shortcut_pairs = (
            ("previousPageShort", "Ctrl+,", self.previousPageBtn.click),
            ("nextPageShort", "Ctrl+.", self.nextPageBtn.click),
        )
        for attr_name, key, slot in shortcut_pairs:
            shortcut = getattr(self, attr_name, None)
            if shortcut is None:
                shortcut = QShortcut(QKeySequence(key), self)
                shortcut.setContext(Qt.ApplicationShortcut)
                setattr(self, attr_name, shortcut)
            else:
                _safe_disconnect(shortcut.activated)
            shortcut.activated.connect(slot)
        self._install_shortcut_cheatsheet_hotkeys()

    def _install_shortcut_cheatsheet_hotkeys(self) -> None:
        """Bind ``?`` and ``Ctrl+/`` via C++-side ``QShortcut`` (zero eventFilter)."""
        shortcut_specs = (
            ("cheatsheetSingleKeyShort", "?", True),
            ("cheatsheetCtrlSlashShort", "Ctrl+/", False),
        )
        self._cheatsheet_shortcuts = []
        for attr_name, key, from_single_key in shortcut_specs:
            shortcut = getattr(self, attr_name, None)
            if shortcut is None:
                shortcut = QShortcut(QKeySequence(key), self)
                shortcut.setContext(Qt.ShortcutContext.ApplicationShortcut)
                setattr(self, attr_name, shortcut)
            else:
                _safe_disconnect(shortcut.activated)
            shortcut.activated.connect(
                lambda single=from_single_key: self.toggle_shortcut_cheatsheet(from_single_key=single)
            )
            self._cheatsheet_shortcuts.append(shortcut)

    def _any_tour_running(self) -> bool:
        for owner in (self, getattr(self, "BrowserWindow", None), getattr(self, "toolWorkspaceWindow", None)):
            overlay = getattr(owner, "_tour_overlay", None) if owner is not None else None
            if overlay is not None and overlay.isVisible():
                return True
        return False

    def _resolve_cheatsheet_host(self):
        from PySide6.QtWidgets import QDialog
        from shiboken6 import isValid
        from GUI.uic.qfluent.components.in_window_dialog import InWindowModalLayer

        existing = getattr(self, "_shortcut_cheatsheet", None)
        active_modal = QApplication.activeModalWidget()
        if active_modal is not None and active_modal is not existing:
            return None
        active_win = QApplication.activeWindow()
        host = self if self.isVisible() else None
        for candidate in (
            getattr(self, "conf_dia", None),
            getattr(self, "BrowserWindow", None),
            getattr(self, "toolWorkspaceWindow", None),
        ):
            if candidate is not None and candidate is active_win and candidate.isVisible():
                host = candidate
                break
        if host is None:
            return None
        direct_layers = (
            *host.findChildren(InWindowModalLayer, options=Qt.FindChildOption.FindDirectChildrenOnly),
            *(
                d
                for d in host.findChildren(QDialog, options=Qt.FindChildOption.FindDirectChildrenOnly)
                if isValid(d) and d.isModal()
            ),
        )
        if any(d is not existing and isValid(d) and d.isVisible() for d in direct_layers):
            return None
        return host

    def toggle_shortcut_cheatsheet(self, *, from_single_key: bool = False) -> bool:
        """Open or close the read-only keyboard shortcut cheatsheet overlay."""
        from shiboken6 import isValid
        from GUI.uic.qfluent.components.shortcut_cheatsheet import (
            ShortcutCheatsheetDialog,
            is_editable_focus_widget,
        )

        existing = getattr(self, "_shortcut_cheatsheet", None)
        if existing is not None:
            if isValid(existing):
                if existing.isVisible() and not getattr(existing, "_closing", False):
                    existing.accept()
                    return False
                if getattr(existing, "_closing", False):
                    self._shortcut_cheatsheet = None
            else:
                self._shortcut_cheatsheet = None
        if from_single_key and is_editable_focus_widget(QApplication.focusWidget()):
            return False
        if self._any_tour_running():
            return False
        host = self._resolve_cheatsheet_host()
        if host is None:
            return False
        prev_focus = QApplication.focusWidget()
        dialog = ShortcutCheatsheetDialog(host)
        self._shortcut_cheatsheet = dialog
        shortcuts = tuple(getattr(self, "_cheatsheet_shortcuts", ()))
        for sc in shortcuts:
            if isValid(sc):
                sc.setEnabled(False)

        def _on_closed(_code: int = 0, dlg=dialog, prev=prev_focus) -> None:
            for sc in shortcuts:
                if isValid(sc):
                    sc.setEnabled(True)
            self._forget_shortcut_cheatsheet(dlg)
            if prev is not None and isValid(prev) and prev.isVisible():
                prev.setFocus(Qt.FocusReason.OtherFocusReason)

        dialog.finished.connect(_on_closed)
        dialog.open()
        return True

    def _forget_shortcut_cheatsheet(self, dialog) -> None:
        from shiboken6 import isValid

        if getattr(self, "_shortcut_cheatsheet", None) is dialog:
            self._shortcut_cheatsheet = None
        if isValid(dialog):
            dialog.deleteLater()

    @property
    def server_mode_switch_requested(self) -> bool:
        return self._server_mode_switch_requested

    def request_server_mode_switch(self, conf_dialog):
        blockers = self.server_mode_switch_blockers()
        if blockers:
            notify.show(
                "warning", title="", content=t("请先停止或完成当前任务：%s", ", ".join(blockers)),
                position=InfoBarPosition.TOP, duration=5000, parent=conf_dialog,
            )
            return False
        conf_dialog.save_conf(raise_on_invalid=True)
        self._server_mode_switch_requested = True
        conf_dialog.hide()
        self.close()
        return True

    def server_mode_switch_blockers(self) -> list[str]:
        blockers = []
        if self.dl_mgr.has_active_download():
            blockers.append("download")
        if self.search_ui_state.request is PreviewRequestState.Running:
            blockers.append("preview/search")
        blockers.extend(self.preprocess_mgr.server_mode_switch_blockers())
        blockers.extend(self.shares.server_mode_switch_blockers())
        tool_workspace_window = getattr(self, "toolWorkspaceWindow", None)
        if tool_workspace_window is not None:
            blockers.extend(tool_workspace_window.server_mode_switch_blockers())
        blockers.extend(self.publish_mgr.server_mode_switch_blockers())
        blockers.extend(self.clip_mgr.server_mode_switch_blockers())
        blockers.extend(self.ags_mgr.server_mode_switch_blockers())
        return list(dict.fromkeys(blockers))

    def show_history_completer(self):
        self.suggest.show_history()

    def _set_search_context_menu(self):
        """Attach search-input right-click menu (online favorites + standard edit actions).

        Presets and history are now exposed directly in ``SearchSuggestMenu``'s Pivot panel.
        """
        online_fav_action = Action(
            FIF.HEART,
            text=t("拉取线上收藏"),
            triggered=lambda: self._fetch_online_favorites(),
        )
        FluentMonkeyPatch.rbutton_menu_lineEdit(
            self.searchinput,
            extra_actions=[online_fav_action],
        )

    def _fetch_online_favorites(self):
        """登录态拉取当前站点收藏列表 → 正式预览网格 (与搜索/本地收藏同交互)。

        产品入口: 搜索框右键「拉取线上收藏」/ completer online_fav。
        成功路径必须: run_fetch_favorites → (QueuedConnection 回主线程) →
        preview publish → present_browser 打开并加载 gui.tf。禁止平行 Dialog。

        线程约束: 网络在后台线程; UI 只经 online_favorites_ready 信号进主线程。
        禁止在 worker 里 QTimer.singleShot(GUI) — 那不会可靠调度到 GUI 线程,
        表现为菜单点了没反应 / browser 不弹 (用户实测根因)。
        """
        if self.gui_site_runtime is None:
            self.say(font_color(t("请先选择站点并等待预处理完成"), cls="theme-warning"), ignore_http=True)
            return
        provider_name = self.gui_site_runtime.name
        site_index = self.chooseBox.currentIndex()
        from utils.website.account import resolve_favorites_spec, run_fetch_favorites

        if resolve_favorites_spec(provider_name) is None:
            self.say(font_color(t("当前站点不支持拉取线上收藏"), cls="theme-warning"), ignore_http=True)
            return
        if not conf.cookies.get(provider_name):
            self.say(font_color(t("请先点击登录按钮保存该站点 cookies"), cls="theme-warning"), ignore_http=True)
            return

        # Same chrome loader path as search_initial (open browser shell + loading bar).
        from GUI.manager.preview.loading import PreviewLoadingReason

        self.preview_mgr.loading.begin(PreviewLoadingReason.SEARCH_INITIAL)
        self.say(font_color(t("正在拉取 %s 线上收藏…", provider_name), cls="theme-highlight"), ignore_http=True)

        def worker():
            try:
                books = run_fetch_favorites(provider_name)
            except Exception:
                self.log.exception("fetch online favorites failed")
                books = []
            # Cross-thread: QueuedConnection delivers on GUI thread.
            self.online_favorites_ready.emit(provider_name, int(site_index), books or [])

        threading.Thread(target=worker, daemon=True, name=f"online-fav-{provider_name}").start()

    def _on_online_favorites_ready(self, provider_name: str, site_index: int, books):
        """Main-thread slot: publish online favorites into formal preview browser."""
        from GUI.manager.preview.loading import PreviewLoadingReason

        runtime = self.gui_site_runtime
        if runtime is None or runtime.name != provider_name:
            self.preview_mgr.loading.end(PreviewLoadingReason.SEARCH_INITIAL)
            self.say(font_color(t("站点已切换，已丢弃线上收藏结果"), cls="theme-warning"), ignore_http=True)
            return
        if self.chooseBox.currentIndex() != site_index:
            self.preview_mgr.loading.end(PreviewLoadingReason.SEARCH_INITIAL)
            self.say(font_color(t("站点已切换，已丢弃线上收藏结果"), cls="theme-warning"), ignore_http=True)
            return
        if not books:
            self.preview_mgr.loading.end(PreviewLoadingReason.SEARCH_INITIAL)
            self.say(
                font_color(
                    t("未拉取到线上收藏（登录态失效 / CF 拦截 / 收藏为空）"),
                    cls="theme-warning",
                ),
                ignore_http=True,
            )
            return
        try:
            self.preview_mgr.show_online_favorites(books)
            active = self.preview_mgr._active
            if hasattr(active, "_ensure_online_fav_completer"):
                active._ensure_online_fav_completer()
        finally:
            self.preview_mgr.loading.end(PreviewLoadingReason.SEARCH_INITIAL)
        browser = getattr(self, "BrowserWindow", None)
        tf_path = getattr(self, "tf", None)
        if browser is None or not tf_path:
            self.log.error(
                "online favorites publish did not open browser: browser=%s tf=%s",
                browser is not None,
                bool(tf_path),
            )
            self.say(
                font_color(t("线上收藏已解析但预览窗口未打开，请看日志"), cls="theme-err"),
                ignore_http=True,
            )
            return
        if not browser.isVisible():
            browser.show()
            browser.raise_()
            browser.activateWindow()
        with_cover = sum(1 for book in books if getattr(book, "img_preview", None))
        self.say(
            font_color(
                t("线上收藏已打开预览（%s 本，封面 %s）", len(books), with_cover),
                cls="theme-success",
            ),
            ignore_http=True,
        )

    def set_completer(self):
        """Refresh the suggest popup's preset cache for the selected site.

        Name kept: six call sites across preview managers and the conf dialog
        treat this as the stable boundary for "presets changed".
        """
        idx = self.chooseBox.currentIndex()
        if idx == 0:
            self.suggest.set_presets([])
            self.presetChipsBar.set_site_presets(0, [])
            return
        this_completer = list(conf.completer[idx] if idx in conf.completer else DEFAULT_COMPLETER[idx])
        self.suggest.set_presets(this_completer)
        self.presetChipsBar.set_site_presets(idx, this_completer)

    def _prewarm_tool_workspace(self):
        if getattr(self, "_closing", False) or getattr(self, "toolWorkspaceWindow", None) is not None:
            return
        safe_single_shot(0, self._finish_prewarm_tool_workspace)

    def _finish_prewarm_tool_workspace(self):
        if getattr(self, "_closing", False) or getattr(self, "toolWorkspaceWindow", None) is not None:
            return
        self.ensure_toolWorkspaceWindow()

    def _present_tool_workspace(self):
        self.ensure_toolWorkspaceWindow().present_workspace()

    def btn_logic_bind(self):
        self.retrybtn.clicked.connect(self.retry_schedule)
        self.confBtn.clicked.connect(lambda: self.ensure_conf_dialog().show_self())
        self.clipBtn.clicked.connect(self.clip_mgr.read_clip)
        if hasattr(self.toolBtn, "preloadRequested"):
            _safe_disconnect(self.toolBtn.preloadRequested, self._prewarm_tool_workspace)
            self.toolBtn.preloadRequested.connect(self._prewarm_tool_workspace)
        _safe_disconnect(self.toolBtn.clicked, self._present_tool_workspace)
        self.toolBtn.clicked.connect(self._present_tool_workspace)
        self.aggrBtn.clicked.connect(lambda: self.ensure_toolWorkspaceWindow(initial_tab="asInterface").show_page("asInterface"))
        self.htBtn.clicked.connect(lambda: self.ensure_toolWorkspaceWindow(initial_tab="htInterface").show_page("htInterface"))
        self.openPBtn.clicked.connect(self._open_save_folder)
        self.shareBtn.clicked.connect(self.shares.upload)
        self.shares.changed.connect(self._sync_share_btn_visible)
        self._sync_share_btn_visible()
        self.domainBtn.clicked.connect(self.do_publish)
        self.login_mgr.bind()
        _safe_disconnect(self.siteLatencyCapsule.proxyModeChanged, self._on_capsule_proxy_mode_changed)
        self.siteLatencyCapsule.proxyModeChanged.connect(self._on_capsule_proxy_mode_changed)

        _safe_disconnect(self.mpreviewBtn.clicked)
        self.mpreviewBtn.clicked.connect(self.show_preview)

        # 搜索框回车 = 点「搜索并预览」；弹层高亮态由 _on_search_enter 归候选填入。
        _safe_disconnect(self.searchinput.returnPressed)
        self.searchinput.returnPressed.connect(self._on_search_enter)

        self.page_turn_frame()

    def _on_search_enter(self):
        # 候选弹层有高亮时回车归候选填入（弹层事件过滤器自处理，不发 returnPressed）；
        # 无高亮时提交输入框当前文本并写历史（与原行为一致）。
        if self.suggest.has_highlighted_candidate():
            return
        self.suggest.close_popup()
        self.mpreviewBtn.click()

    def _sync_share_btn_visible(self):
        self.shareBtn.setVisible(not self.shares.is_empty())

    def page_turn_frame(self):
        def page_turn(_p):
            if not hasattr(self, "preview_mgr"):
                return
            current = self.preview_mgr._current_page
            if _p.startswith("next"):
                target = current + 1
            elif _p.startswith("previous"):
                target = max(1, current - 1)
            else:
                target = int(self.pageEdit.value())
            self.preview_mgr.navigate_to(target)

        _ = lambda arg: self.BrowserWindow.page(lambda: page_turn(arg)) if self.BrowserWindow else page_turn(arg)
        self.nextPageBtn.clicked.connect(lambda: _(f"next{self.pageFrameClickCnt}"))
        self.previousPageBtn.clicked.connect(lambda: _(f"previous{self.pageFrameClickCnt}"))
        self.pageJumpBtn.clicked.connect(lambda: _(str(self.pageEdit.value())))

        def page_edit(_):
            self.pageJumpBtn.setEnabled(True)

        self.pageEdit.valueChanged.connect(page_edit)
    
    def set_preview(self, rect=None, *, skip_env_mode: bool = False):
        from GUI.browser_window import BrowserWindow as BrowserWindowCls
        if self.BrowserWindow:
            self._destroy_browser_window()
        sb = self.BrowserWindow = BrowserWindowCls(self, skip_env_mode=skip_env_mode)
        preview_y = self.y() + self.funcGroupBox.y() - sb.height() + 25
        if rect:
            self.BrowserWindow.setGeometry(rect)
        else:
            self.BrowserWindow.move(self.x()+100, preview_y if preview_y > 0 else 200)
        if self.chooseBox.currentIndex() in Spider.mangas():
            self.BrowserWindow.setMinimumWidth(self.BrowserWindow.minimumWidth() + 30)
            self.BrowserWindow.setMinimumHeight(self.BrowserWindow.minimumHeight() + 30)
            self.BrowserWindow.move(self.BrowserWindow.x(), max(0,self.BrowserWindow.y() - 20))
        self.refresh_lifecycle_state()

    def schedule_webengine_pread(self) -> bool:
        """把 Qt6WebEngineCore.dll 顺序预读进系统页缓存（非阻塞、只接线）。

        真正的读盘/扫页缓存跑在 utils.cold_pread 的后台线程里；本方法绝不在主线程做 IO，
        也绝不导入 QtWebEngine（避免重置/选站时误拉起 195MB WebEngine）。
        """
        from utils.cold_pread import pread_webengine_async

        return pread_webengine_async()

    def present_browser(
        self, *,
        ensure_handler=_UNSET,
        ensure_result_kind="checked_ids",
        close_handler=None,
        enable_page_frame=False,
        reload_tf=False,
        rect=None,
    ):
        """Unified BrowserWindow init ceremony + animated presentation.

        When ``reload_tf`` is true (search / online-fav / local-fav publish path),
        always bind ``gui.tf`` into ``home_url`` and load it. Warmup may have
        already constructed BrowserWindow on about:blank; without this branch the
        new HTML never becomes the visible page even though books_cache is filled.
        """
        browser = self.BrowserWindow
        browser_created = False
        if not browser:
            self.set_preview(rect)
            browser = self.BrowserWindow
            browser_created = True

        preview_file = getattr(self, "tf", None)
        if reload_tf and preview_file:
            browser.home_url = QUrl.fromLocalFile(str(preview_file))
            # Warmup / prior show may have already consumed _first_show; always load.
            browser._first_show = False
            browser.load_home()
        elif browser_created and preview_file:
            # Fresh window: showEvent would load home_url, but re-bind in case set_preview
            # raced before gui.tf was assigned (callers should set tf first).
            browser.home_url = QUrl.fromLocalFile(str(preview_file))

        if ensure_handler is not _UNSET:
            browser.set_ensure_handler(ensure_handler, result_kind=ensure_result_kind)
        if close_handler:
            browser.set_close_handler(close_handler)
        final_rect = browser.geometry()
        if enable_page_frame:
            self.refresh_lifecycle_state()
        # Always present when caller asked to reload preview HTML, or window not visible.
        if browser_created or reload_tf or not browser.isVisible():
            PopupAnimator.show(browser, final_rect, duration_ms=220, direction="right")
            if not browser.isVisible():
                browser.show()
                browser.raise_()
                browser.activateWindow()
        return browser

    def show_preview(self):
        def _has_cached_preview():
            if self.flow_stage is GUIFlowStage.SEARCHED:
                return True
            preview_file = getattr(self, "tf", None)
            if not preview_file or not p.Path(preview_file).exists():
                return False
            return any(bool(mgr.is_triggered and mgr.infos) for mgr in (self.clip_mgr, self.ags_mgr))
    
        if self.search_ui_state.request is PreviewRequestState.Running:
            return
        if not _has_cached_preview():
            self.start_and_search()
            return
        return self.preview_mgr._active.show_cached()

    def clean_preview(self):
        self.clean_temp_file()
        self._destroy_browser_window()

    def clean_temp_file(self):
        """when: 1. preview BrowserWindow destroy; 2. pageTurn btn group clicked"""
        if getattr(self, "tf") and p.Path(self.tf).exists():
            os.remove(self.tf)

    def retry_schedule(self):
        image = self._pick_sleep_widget_image(allow_random=True)
        self.reset_search_context()
        self.setup_sleep_widget(image)

    def reset_search_context(self):
        reset_tip = font_color(t("♻️ 正在重置当前搜索上下文..."), cls='theme-highlight', size=4)
        self.textBrowser.append(reset_tip)
        if hasattr(self, 'preprocess_mgr'):
            self.preprocess_mgr.cleanup()
        if getattr(self, "preview_mgr", None):
            self.preview_mgr.shutdown()
            self.preview_mgr.handle_choosebox_changed(0, None)
        if self.timeline_tip_mgr is not None:
            self.timeline_tip_mgr.close()
        self.clean_temp_file()
        self._destroy_browser_window()
        # 只有本次会话真加载过 BrowserWindow 才去清代理；否则一次 reset 会硬导入
        # Qt6WebEngineCore.dll（195MB），而用户根本没开过浏览器窗口。
        if "GUI.browser_window" in sys.modules:
            from GUI.browser_window import BrowserWindow as BrowserWindowCls
            BrowserWindowCls.clear_proxies()
        self.clip_mgr.reset()
        self.ags_mgr.reset()
        # self.tf = None
        # self.sut = None
        # self.web_is_r18 = False
        self.gui_site_runtime = None
        self.domainBtn.setVisible(False)
        self.loginBtn.setVisible(False)
        self.rv_tools.ero = 0
        self.bsm = None
        self.sv_path = conf.sv_path
        self.rv_mgr.sync_context()
        self.flow_stage = GUIFlowStage.IDLE
        self.search_ui_state = SearchUiState()
        self.searchinput.clear()
        self.searchinput.setStatusTip("")
        self.pageEdit.setEnabled(True)
        self.pageEdit.setValue(1)
        self.chooseBox.blockSignals(True)
        self.chooseBox.setCurrentIndex(0)
        self.chooseBox.blockSignals(False)
        self.siteLatencyCapsule.clear_site()
        self.presetChipsBar.set_site_presets(0, [])
        self._pending_tool_pages.clear()
        self.aggrBtn.setVisible(False)
        self.htBtn.setVisible(False)
        self.clipBtn.setVisible(False)
        self.refresh_lifecycle_state()
        self._restore_feedback_panel()
        self.log.info('===--→ reset_search_context end\n')

    def disable_start(self):
        self.update_search_ui(controls_blocked=True)

    def start_and_search(self, keyword=None, site_index=None):
        self.log.info('===--→ -*- searching')
        if self.search_ui_state.request is PreviewRequestState.Running:
            return
        if site_index is not None:
            self.chooseBox.setCurrentIndex(site_index)
        if keyword:
            self.searchinput.setText(keyword)
        kw = self.searchinput.text().strip()
        if kw.startswith("dc:"):
            share_id = kw[3:].strip()
            self.shares.download(share_id)
            return
        if not kw:
            return notify.show(
                "info", title='', content=t("先输入搜索词吧"),
                position=InfoBarPosition.BOTTOM, duration=2000, parent=self.textBrowser,
            )
        site = self.chooseBox.currentIndex()
        if site not in SPIDERS or not getattr(self.preview_mgr, "worker", None):
            self.refresh_lifecycle_state()
            return
        cgs_cfg.search.add_history(kw)
        self._set_search_context_menu()
        self.log.debug(f'[search] site :[{site}], keyword [{kw}] ')
        self.preview_mgr.on_spreview_clicked(keyword=kw)

    def next(self):
        self.log.info('===--→ nexting')
        if self.clip_mgr.is_triggered:
            self.clip_mgr.submit_browser_selection()
            return
        if hasattr(self, "ags_mgr") and self.ags_mgr.is_triggered:
            self.ags_mgr.submit_browser_selection()
            return
        self.preview_mgr.submit_browser_selection()

    def crawl(self, episodes=None):
        if episodes is None:
            all_eps = {}
            for book_key, book_eps in getattr(self.preview_mgr, "episodes_cache", {}).items():
                for ep in book_eps or []:
                    all_eps[f"{book_key}-{getattr(ep, 'idx', len(all_eps))}"] = ep
            episodes = select("123456465465464", all_eps)
        if not episodes:
            self.say(font_color(r'selected idxes error!!!', cls='theme-err', size=5))
            return
        book = episodes[0].from_book
        book.episodes = episodes

        QThread.msleep(10)
        self.sel_mgr.submit_decision("EP", book)

        self.log.debug(f'book_num remain: {self.sel_mgr.book_num}')
        self.log.info("===--→ crawl finish\n")

    def _open_save_folder(self):
        target = pathlib.Path(self.sv_path)
        target.mkdir(parents=True, exist_ok=True)
        curr_os.open_folder(target)

    def _on_conf_saved_sync(self):
        base_sv = pathlib.Path(conf.sv_path)
        self.sv_path = base_sv.joinpath(t("_本子")) if getattr(self, "web_is_r18", False) else base_sv
        browser = self.BrowserWindow
        if browser is not None:
            browser.dedup_status.sync()
            if getattr(self, "preview_mgr", None) is not None:
                self.preview_mgr.apply_dedup_state(bool(conf.isDeduplicate))
        cur_proxies = list(conf.proxies or [])
        prev_proxies = getattr(self, "_last_synced_proxies", None)
        if prev_proxies is None:
            self._last_synced_proxies = cur_proxies
        elif cur_proxies != prev_proxies:
            self._last_synced_proxies = cur_proxies
            self._sync_proxy_runtime_from_conf(cur_proxies)

    def _sync_proxy_runtime_from_conf(self, proxies: list[str]):
        from urllib.parse import urlparse
        from GUI.browser_window import BrowserWindow as BrowserWindowCls

        if proxies:
            first = str(proxies[0]).strip()
            host_port = first
            if "://" in first:
                parsed = urlparse(first)
                host_port = f"{parsed.hostname}:{parsed.port}" if parsed.hostname and parsed.port else ""
            if host_port and ":" in host_port:
                BrowserWindowCls.set_proxies(host_port)
        else:
            BrowserWindowCls.clear_proxies()
        idx = self.chooseBox.currentIndex()
        browser = self.BrowserWindow
        if idx in SPIDERS:
            self.gui_site_runtime = self._create_gui_site_runtime(idx)
            capsule = getattr(self, "siteLatencyCapsule", None)
            if capsule is not None:
                capsule._gui_site_runtime = self.gui_site_runtime
                if capsule._site_index > 0:
                    capsule.retest()
            if idx in (Spider.JM, Spider.WNACG) and hasattr(self, "domainBtn"):
                self.domainBtn.setVisible(not bool(proxies))
            if getattr(self, "preview_mgr", None) is not None:
                self.preview_mgr.gui_site_runtime = self.gui_site_runtime
                if self.preview_mgr.worker is not None:
                    self.preview_mgr.create_worker(self.gui_site_runtime)
        if browser is not None:
            browser.apply_standard_environment()
        self._retry_l2d_stage_if_needed()

    def _on_capsule_proxy_mode_changed(self, enabled: bool):
        from GUI.browser_window import BrowserWindow as BrowserWindowCls

        surface = self.infobar_surface()
        notify.close_all(surface)
        if surface is not self.showArea:
            notify.close_all(self.showArea)
        proxies = list(conf.proxies or [])
        self._last_synced_proxies = proxies
        if enabled and proxies:
            BrowserWindowCls.set_proxies(str(proxies[0]).strip())
        else:
            BrowserWindowCls.clear_proxies()
        idx = self.chooseBox.currentIndex()
        browser = self.BrowserWindow
        if idx in SPIDERS:
            self.gui_site_runtime = self._create_gui_site_runtime(idx)
            self.siteLatencyCapsule._gui_site_runtime = self.gui_site_runtime
            if idx in (Spider.JM, Spider.WNACG):
                self.domainBtn.setVisible(not bool(conf.proxies))
            need_repreprocess = (
                bool(self.search_ui_state.controls_blocked)
                or bool(self.preprocess_mgr.last_failed)
                or (
                    self.flow_stage == GUIFlowStage.IDLE
                    and self.search_ui_state.request != PreviewRequestState.Running
                )
            )
            if need_repreprocess:
                self.update_search_ui(controls_blocked=False)
                self.preprocess_mgr.handle_choosebox_changed(idx, self.gui_site_runtime)
                notify.show(
                    "info",
                    title="",
                    content=t("已开启代理，正在重新检测站点…") if enabled else t("已切换直连，正在重新检测站点…"),
                    position=InfoBarPosition.TOP,
                    duration=2500,
                    parent=surface,
                )
            else:
                if getattr(self, "preview_mgr", None) is not None:
                    self.preview_mgr.gui_site_runtime = self.gui_site_runtime
                    if self.preview_mgr.worker is not None:
                        self.preview_mgr.create_worker(self.gui_site_runtime)
                if browser is not None:
                    browser.apply_standard_environment()
                notify.show(
                    "info",
                    title="",
                    content=t("已开启代理，后续请求生效") if enabled else t("已切换直连，后续请求生效"),
                    position=InfoBarPosition.TOP,
                    duration=2500,
                    parent=surface,
                )
        elif browser is not None:
            browser.apply_standard_environment()
        self._retry_l2d_stage_if_needed()

    def crawl_end(self, imgs_path):
        self.refresh_lifecycle_state()
        self.say(font_color("…… (*￣▽￣)(￣▽:;.…::;.:.:::;..::;.:..."))
        self.log.info("-*-*- crawl_end finish, spider closed \n")

    def say(self, string, ignore_http=False):
        fin_s = ""
        if isinstance(string, str) and string.startswith('[httpok]'):
            string = string[len('[httpok]'):]
            ignore_http = True
        if not ignore_http and 'http' in string:
            if self.web_is_r18:
                fin_s = t('<font color="black"> 或者 </font><a href="%s" ><b style="font-size:20px;">浏览器查看结果</b></a>', string)
        else:
            fin_s = string
        if fin_s:
            self.textBrowser.append(fin_s)
        self.textBrowser.moveCursor(QTextCursor.MoveOperation.End)

    def _show_exception_feedback(self, headline: str, guidance: str):
        self.say(headline, ignore_http=True)
        self.say(guidance)

    def processbar_load(self, i):
        self.progressBar.setValue(i)

    def _ensure_tour_overlay(self):
        if self._tour_overlay is None:
            from GUI.uic.qfluent.components.tour import CoachmarkTourOverlay
            self._tour_overlay = CoachmarkTourOverlay(self)
        return self._tour_overlay

    def start_tour(self, *, replay: bool = False) -> bool:
        from GUI.manager.tour import (
            build_main_tour_steps,
            mark_main_tour_seen,
            should_auto_start_main_tour,
        )
        if not replay and not should_auto_start_main_tour():
            return False
        overlay = self._ensure_tour_overlay()
        return overlay.start(
            build_main_tour_steps(self),
            on_complete=lambda _reason: mark_main_tour_seen(),
        )

    def _maybe_auto_start_tour(self):
        if self._closing or not self.isVisible():
            return
        self.start_tour(replay=False)

    def replay_browser_tour(self) -> bool:
        """Replay the BrowserWindow tour on an open preview window or an ephemeral mock window."""
        from shiboken6 import isValid

        existing = getattr(self, "BrowserWindow", None)
        if existing is not None and isValid(existing) and existing.isVisible():
            existing.raise_()
            existing.activateWindow()
            return existing.start_tour(replay=True)

        demo = getattr(self, "_tour_browser_window", None)
        if demo is not None and isValid(demo):
            demo.close()
        self._tour_browser_window = None

        from GUI.browser_window import BrowserWindow as BrowserWindowCls
        demo = BrowserWindowCls(self, skip_env_mode=True, persistent_profile=False)
        screen = QGuiApplication.primaryScreen()
        if screen is not None:
            avail = screen.availableGeometry()
            w = min(1080, max(1040, avail.width() - 40))
            h = min(700, max(560, avail.height() - 60))
            demo.resize(w, h)
        else:
            demo.resize(1080, 700)
        self._tour_browser_window = demo
        demo.show()
        demo.raise_()
        demo.activateWindow()

        def _close_demo(_reason: str) -> None:
            if isValid(demo):
                demo.close()

        return demo.start_tour(replay=True, on_finished=_close_demo)

    def replay_tool_tour(self) -> bool:
        """Open or raise ToolWorkspaceWindow and replay its 13-step guided tour."""
        window = self.ensure_toolWorkspaceWindow()
        window.show()
        window.raise_()
        window.activateWindow()
        return window.start_tour(replay=True)

    def closeEvent(self, event):
        from shiboken6 import isValid

        if self._tour_overlay is not None and self._tour_overlay.is_running:
            self._tour_overlay.dismiss()
        demo_browser = getattr(self, "_tour_browser_window", None)
        if demo_browser is not None and isValid(demo_browser):
            demo_browser.close()
        self._tour_browser_window = None
        tool_workspace_window = getattr(self, "toolWorkspaceWindow", None)
        if tool_workspace_window is not None and not tool_workspace_window.close():
            event.ignore()
            return
        self._closing = True
        self.toolWorkspaceWindow = None
        warmup_thread = getattr(self, "warmup_thread", None)
        if warmup_thread is not None and isValid(warmup_thread) and warmup_thread.isRunning():
            warmup_thread.requestInterruption()
        if hasattr(self, 'rv_mgr'):
            self.rv_mgr.stop_scan()
        if hasattr(self, 'task_mgr'):
            self.task_mgr.close()
        if hasattr(self, 'preprocess_mgr'):
            self.preprocess_mgr.cleanup()
        if getattr(self, "preview_mgr", None):
            self.preview_mgr.shutdown()
        [getattr(self, a).shutdown() for a in ("cutin_dialogue_ctrl", "l2d_stage", "cutin_overlay") if getattr(self, a, None)]
        event.accept()
        self.destroy()  # 窗口关闭销毁
        if self.dl_mgr is not None:
            self.dl_mgr.close_runtime()
        app = QApplication.instance()
        if app is not None:
            app.quit()

    def hook_exception(self, exc_type, exc_value, exc_traceback):
        if issubclass(exc_type, KeyboardInterrupt):
            return sys.__excepthook__(exc_type, exc_value, exc_traceback)
        exception = str("".join(traceback.format_exception(exc_type, exc_value, exc_traceback)))
        self.log.error(exception)
        headline = font_color(rf"{type(exc_value)}{exc_value}", cls='theme-err', size=4)
        guidance = font_color(rf"<br>{t('刚才操作导致 GUI 发生异常, 详细查阅 GUI 日志')} <br>[{conf.log_path}\GUI.log]<br>", cls='theme-err', size=3)
        if QThread.currentThread() is self.thread():
            self._show_exception_feedback(headline, guidance)
            return
        self.exception_feedback_requested.emit(headline, guidance)

    def do_publish(self):
        from utils.processed_class import TmpFormatHtml
        gui_site_runtime = self.gui_site_runtime
        if gui_site_runtime is None:
            raise RuntimeError("gui_site_runtime unavailable for publish flow")
        cached = gui_site_runtime.peek_cached_domain() or ""
        provider_cls = gui_site_runtime.provider_cls
        publish_candidates = provider_cls.candidate_publish_urls()
        static_first = publish_candidates[0] if publish_candidates else ""
        # 发布页地址写入输入框：用户设置优先（自愈已退役旧址），回退静态候选首位。
        publish_addr = provider_cls.resolve_user_publish_url() or static_first
        self.tf = TmpFormatHtml.created_temp_html(
            "publish",
            bs_theme=bs_theme(),
            __cached_domain__=cached,
            __user_publish_addr__=publish_addr,
            # 下拉候选只喂静态默认（publish_urls）；用户自己的设置已在输入框里，不重复列出。
            publish_candidates=list(provider_cls.publish_urls),
        )
        provider_domain = getattr(gui_site_runtime.provider_cls, "domain", None)
        self.set_preview(skip_env_mode=not bool(cached or provider_domain))
        self.publish_mgr.setup_channel(self.BrowserWindow.view.page())
        screen_width = QGuiApplication.primaryScreen().availableGeometry().width()
        o_h = self.BrowserWindow.height()
        o_w = int(screen_width * 0.75) if self.BrowserWindow.width() < screen_width * 0.75 else self.BrowserWindow.width()
        self.BrowserWindow.resize(o_w, o_h+150)
        final_rect = self.BrowserWindow.geometry()
        PopupAnimator.show(self.BrowserWindow, final_rect, duration_ms=220, direction="right")

    def open_url_by_browser(self, url, callback=None):
        screen_height = QGuiApplication.primaryScreen().availableGeometry().height()
        rect = QRect(self.x(), int(screen_height*0.05), self.width(), int(screen_height*0.9))
        if not getattr(self, 'BrowserWindow'):
            site_index = (
                self.gui_site_runtime.site_index
                if self.gui_site_runtime is not None
                else self.chooseBox.currentIndex()
            )
            skip_env_mode = self.gui_site_runtime is None or site_index not in SPIDERS
            self.set_preview(rect, skip_env_mode=skip_env_mode)
        else:
            self.BrowserWindow.setGeometry(rect)
            # 复用浏览器时刷新当前站点环境 (cookies/referer/proxy):
            # 否则 conf.cookies 变化 (登录保存/清除) 不会反映到浏览器
            if self.gui_site_runtime is not None:
                self.BrowserWindow.apply_standard_environment()
        final_rect = self.BrowserWindow.geometry()
        PopupAnimator.show(self.BrowserWindow, final_rect, duration_ms=220, direction="right")
        self.BrowserWindow.view.load(QUrl(url))
        if callback:
            callback()

    def say_show_max(self):
        """.discard()"""

    def _on_decision_made(self, lane: str, indexes: list):
        from utils.middleware.timeline import EventSource, TimelineStage
        mgr = getattr(self, "mid_mgr", None)
        if mgr and mgr.enabled:
            stage_map = {"BOOK": TimelineStage.BOOK_SENT, "EP": TimelineStage.EP_SENT}
            if stage := stage_map.get(lane):
                mgr.dispatch_stage(stage, EventSource.UI, {"lane": lane})

    def _show_skip_info(self, skip_info: dict):
        tips = []
        if skip_info.get("running"):
            tips.append(t("跳过 %s 个下载中", skip_info['running']))
        if skip_info.get("downloaded"):
            tips.append(t("跳过 %s 个已下载", skip_info['downloaded']))
        if tips:
            sep = "，" if get_language() == "zh_CN" else ", "
            self.say(font_color(sep.join(tips), cls='theme-tip'), ignore_http=True)

    def publish_share_books(self, books):
        self.preview_mgr.publish_share_books(books)

# ---
