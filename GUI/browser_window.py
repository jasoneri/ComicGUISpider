#!/usr/bin/python
# -*- coding: utf-8 -*-
import os
import sys
import re
import json
import shiboken6
from PySide6 import QtNetwork
from PySide6.QtCore import QCoreApplication, Qt, QUrl, QEvent, QSize, Signal, QLoggingCategory
from PySide6.QtGui import QColor, QIcon, QKeySequence, QShortcut
from PySide6.QtWebEngineCore import QWebEnginePage, QWebEngineSettings
from PySide6.QtWidgets import QFrame, QHBoxLayout, QVBoxLayout, QWidget
from qfluentwidgets import CaptionLabel, InfoBarIcon, InfoBarPosition, FluentIcon as FIF, IndeterminateProgressBar, PrimaryPushButton, ToolTipFilter, ToolTipPosition
from qframelesswindow import FramelessMainWindow
from qframelesswindow.webengine import FramelessWebEngineView
from qframelesswindow.utils import startSystemMove

from GUI.core.browser.runtime import (
    BrowserRequestInterceptor,
    apply_cookie_sets,
)
from GUI.core.browser.download import BrowserDownloadController
from GUI.core.browser.environment import build_browser_environment
from GUI.core.browser.dedup_status import DedupStatusEntry
from GUI.core.browser.login import BrowserLoginController
from GUI.core.browser.page_runtime import BrowserPageRuntime
from GUI.core.browser.profile import create_browser_window_profile
from GUI.core.browser.subscription import PreviewSubscriptionController
from GUI.core.browser.types import BrowserChallengeSpec, BrowserEnvironmentConfig
from GUI.core.browser.window_mode import BrowserDoHProxyRuntime, BrowserWindowModeController
from GUI.core import notify
from GUI.core.theme import theme_mgr
from GUI.core.timer import safe_single_shot
from GUI.uic.browser import Ui_browser
from GUI.uic.qfluent import MonkeyPatch as FluentMonkeyPatch
from GUI.tools import CopyUnfinished
from utils.i18n import t
from variables import CGS_DOC

_SCHEME_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*:")

def _close_dev_tools_widget(dev_tools) -> None:
    if dev_tools is not None and shiboken6.isValid(dev_tools):
        dev_tools_page = dev_tools.page()
        if dev_tools_page is not None and shiboken6.isValid(dev_tools_page):
            dev_tools_page.setInspectedPage(None)
        dev_tools.close()


def _teardown_window_webengine(page, dev_tools_holder: list, *, delete_page: bool = False) -> None:
    """释放窗口级 WebEngine 引用（拦截器解绑 + 关闭无父 DevTools + 退出期先于共享 profile 销毁 page）。

    模块级函数：`destroyed` 回调闭包捕获引用后直接调用，绝不触碰半销毁的窗口。
    """
    dev_tools = dev_tools_holder[0]
    dev_tools_holder[0] = None
    _close_dev_tools_widget(dev_tools)
    if page is not None and shiboken6.isValid(page):
        page.setUrlRequestInterceptor(None)
        if delete_page:
            shiboken6.delete(page)


class CustomWebEnginePage(QWebEnginePage):
    def __init__(self, profile, parent=None, *, interceptor=None):
        super().__init__(profile, parent)
        self._interceptor = interceptor
        if interceptor is not None:
            self.setUrlRequestInterceptor(interceptor)

    def createWindow(self, _type):
        new_page = CustomWebEnginePage(self.profile(), self.parent(), interceptor=self._interceptor)
        new_page.urlChanged.connect(lambda url: self.setUrl(url) if url.isValid() else None)
        return new_page


class ZoomManager:
    _step = 0.05
    _min = 0.25
    _max = 5.0
    
    def __init__(self, browser):
        self.browser = browser
        self.view = browser.view
        self.gui = browser.gui
        self._current = getattr(self.gui, 'browser_zoom_factor', 1.0)
        self.browser.zoomInBtn.clicked.connect(self._on_zoom_in_clicked)
        self.browser.zoomOutBtn.clicked.connect(self._on_zoom_out_clicked)
        self.view.loadFinished.connect(self._on_load_finished)
    
    @property
    def current(self):
        return self._current
    
    @property
    def can_zoom_in(self):
        return self._current < self._max - 1e-6
    
    @property
    def can_zoom_out(self):
        return self._current > self._min + 1e-6
    
    def set_zoom(self, factor: float):
        factor = round(max(self._min, min(self._max, factor)), 2)
        self._current = factor
        if hasattr(self.gui, 'browser_zoom_factor'):
            self.gui.browser_zoom_factor = factor
        zoom_view = getattr(self.view, "setZoomFactor", None)
        if callable(zoom_view):
            zoom_view(factor)
        else:
            self.view.page().setZoomFactor(factor)
    
    def reset(self):
        self.set_zoom(1.0)
    
    def _on_load_finished(self, ok: bool):
        if ok:
            self.set_zoom(self._current)

    def _on_zoom_in_clicked(self):
        if self.can_zoom_in:
            self.set_zoom(self._current + self._step)
        self._update_zoom_buttons()
    
    def _on_zoom_out_clicked(self):
        if self.can_zoom_out:
            self.set_zoom(self._current - self._step)
        self._update_zoom_buttons()
    
    def _update_zoom_buttons(self):
        self.browser.zoomInBtn.setEnabled(self.can_zoom_in)
        self.browser.zoomOutBtn.setEnabled(self.can_zoom_out)


class BrowserWindow(FramelessMainWindow, Ui_browser):
    pageInteractive = Signal(str, float)
    pageLoadFinishedDetailed = Signal(bool, float)

    def __init__(self, gui, *, skip_env_mode: bool = False, persistent_profile: bool = True, webengine_doh_url: str = ""):
        super(BrowserWindow, self).__init__()
        self.eh_kits = None
        self._set_referer_nterceptor = False
        self._first_show = True
        self.gui = gui
        self.dev_tools = None
        self._dev_tools_holder = [None]
        self._tour_overlay = None
        self._tour_session = None
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        self.interceptor = BrowserRequestInterceptor(self)
        self.interceptor.configure_monitor_vote_header(
            allowed_origins=("http://localhost:5173", CGS_DOC),
            page_path="/deploy/monitor", header_name="X-CGS-Flag", header_value="cgs-vote",
        )
        doh_proxy_bootstrap = BrowserDoHProxyRuntime.prepare_before_webengine(webengine_doh_url)
        self.view = FramelessWebEngineView(self)
        self.profile = create_browser_window_profile(self, persistent=persistent_profile)
        # Qt6 drops downloadRequested unless accepted; station pages (μsPalace etc.) need the save dialog.
        self.download_controller = BrowserDownloadController(self, self.profile)
        # 拦截器按窗口绑在专属 CustomWebEnginePage 上而非共享 profile 上，多窗口共存互不顶替。
        self._web_page = CustomWebEnginePage(self.profile, self.view, interceptor=self.interceptor)
        self.view.setPage(self._web_page)
        self.page_runtime = BrowserPageRuntime(self)
        settings = self.view.settings()
        settings.setAttribute(QWebEngineSettings.WebAttribute.JavascriptEnabled, True)
        settings.setAttribute(QWebEngineSettings.WebAttribute.JavascriptCanOpenWindows, True)
        settings.setAttribute(QWebEngineSettings.WebAttribute.LocalStorageEnabled, True)
        settings.setAttribute(QWebEngineSettings.WebAttribute.PluginsEnabled, True)
        settings.setAttribute(QWebEngineSettings.WebAttribute.FullScreenSupportEnabled, True)
        settings.setAttribute(QWebEngineSettings.WebAttribute.PlaybackRequiresUserGesture, False)
        settings.setAttribute(QWebEngineSettings.WebAttribute.LocalContentCanAccessRemoteUrls, True)
        settings.setAttribute(QWebEngineSettings.WebAttribute.LocalContentCanAccessFileUrls, True)
        settings.setAttribute(QWebEngineSettings.WebAttribute.AutoLoadImages, True)
        settings.setAttribute(QWebEngineSettings.WebAttribute.AllowRunningInsecureContent, True)
        # self.profile.setHttpUserAgent(
        #     "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/87.0.4280.141 Safari/537.36")
        self.window_mode = BrowserWindowModeController(self, self.interceptor, doh_proxy_bootstrap=doh_proxy_bootstrap)
        self.login_controller = BrowserLoginController(self)
        preview_file = getattr(self.gui, "tf", None)
        self.home_url = QUrl.fromLocalFile(str(preview_file)) if preview_file else QUrl("about:blank")
        if not skip_env_mode:
            self.apply_standard_environment()
        self.output = []
        self.setupUi(self)
        self.zoom_mgr = ZoomManager(self)
        self.subscription = PreviewSubscriptionController(self)
        self.dedup_status = DedupStatusEntry(self)
        self._context_book_key = ""
        self._context_book_meta: dict[str, dict] = {}
        self._apply_web_theme()
        _theme_cb = self._apply_web_theme
        theme_mgr.subscribe(_theme_cb)
        self.destroyed.connect(lambda *_args, cb=_theme_cb: theme_mgr.unsubscribe(cb))
        # 兜底清理：不走 closeEvent 的直接析构与进程退出期（先于共享 profile 销毁 page）。
        web_page = self._web_page
        dev_tools_holder = self._dev_tools_holder
        self.destroyed.connect(
            lambda *_args, _page=web_page, _holder=dev_tools_holder:
                _teardown_window_webengine(_page, _holder, delete_page=True)
        )
        app = QCoreApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self._on_app_about_to_quit)

    def _apply_web_theme(self, _theme=None) -> None:
        is_dark = theme_mgr.is_dark
        if shiboken6.isValid(self._web_page):
            self._web_page.setBackgroundColor(QColor("#020617") if is_dark else QColor("#f3f7fb"))
        if not shiboken6.isValid(self.view):
            return
        current_url = self.view.url()
        if current_url.isLocalFile():
            theme_val = "dark" if is_dark else "light"
            self.page_runtime.run_js(
                f"document.documentElement.dataset.previewTheme = {json.dumps(theme_val)};"
            )

    def updateFrameless(self):
        runtime = getattr(self, "page_runtime", None)
        if runtime is None:
            return super().updateFrameless()
        return runtime.update_frameless(super().updateFrameless)

    def apply_environment(self, config: BrowserEnvironmentConfig):
        if config.proxy:
            BrowserWindow.set_proxies(config.proxy)
        self._set_referer_nterceptor = bool(config.referer_url)
        self.interceptor.set_referer_url(config.referer_url or None)
        apply_cookie_sets(self.profile.cookieStore(), config.cookie_sets)

    def apply_standard_environment(self):
        self.apply_environment(build_browser_environment(self))

    def _set_dev_tools(self):
        from PySide6.QtWebEngineWidgets import QWebEngineView
        self._close_dev_tools()
        dev_tools = QWebEngineView()
        dev_tools.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        dev_tools.setWindowTitle("DevTools")
        dev_tools.page().setInspectedPage(self.view.page())
        self.dev_tools = dev_tools
        self._dev_tools_holder[0] = dev_tools
        dev_tools.destroyed.connect(lambda *_args: self._clear_dev_tools_ref(dev_tools))
        dev_tools.show()

    def _clear_dev_tools_ref(self, dev_tools):
        if self._dev_tools_holder[0] is dev_tools:
            self._dev_tools_holder[0] = None
        if self.dev_tools is dev_tools:
            self.dev_tools = None

    def _should_show_cf_challenge_tip(self) -> bool:
        if not self.login_controller.is_active:
            return True
        page_title = str(self.view.title() or "")
        combined = f"{self.windowTitle()} {page_title}".casefold()
        cf_markers = (
            "just a moment",
            "cloudflare",
            "attention required",
            "verify you are human",
            "安全验证",
            "请稍候",
            "真人验证",
        )
        return any(marker in combined for marker in cf_markers)

    def set_login_banner_visible(self, visible: bool) -> None:
        is_vis = bool(visible)
        self.loginSaveBannerBar.setVisible(is_vis)
        self.loginSaveBannerBtn.setVisible(is_vis)

    def showEvent(self, event):
        super(BrowserWindow, self).showEvent(event)
        if not self.window_mode.uses_page_scan and self._should_show_cf_challenge_tip():
            notify.show(
                "info", title='', content=t("cf验证需要人工点击，请耐心等待(空白页则刷新)\n之后首页出现会自动退回界面，全程不要主动关闭内置浏览器"),
                parent=self, icon=InfoBarIcon.INFORMATION, position=InfoBarPosition.BOTTOM_LEFT, duration=-1,
            )
        if self._first_show:
            self._first_show = False
            # Early-open / warmup may have no preview HTML yet. Loading about:blank
            # starts page_ready probes that never succeed and blocks real smoke waits.
            local_preview = self.home_url.toLocalFile() if self.home_url.isLocalFile() else ""
            if local_preview and os.path.exists(local_preview):
                self.load_home()
                if self.window_mode.uses_page_scan:
                    safe_single_shot(260, self._maybe_auto_start_tour)
        self.dedup_status.sync()

    def changeEvent(self, event):
        super(BrowserWindow, self).changeEvent(event)
        # 设置窗保存去重/标识开关后回到预览窗：此刻重新同步悬浮按钮态，无需等下一次预览发布。
        if event.type() == QEvent.Type.WindowActivate:
            self.dedup_status.sync()

    def resizeEvent(self, event):
        super(BrowserWindow, self).resizeEvent(event)
        dedup_status = getattr(self, "dedup_status", None)
        if dedup_status is not None:
            dedup_status.reposition()

    def setupUi(self, _window):
        super(BrowserWindow, self).setupUi(_window)
        self.titleBar.hide()
        self.groupBox.installEventFilter(self)
        self.topHintBox.clicked.connect(self.keep_top_hint)  # remark: setupUi 期间禁止 keep_top_hint ，不然会造成窗口边缘无法点击伸缩
        self.topHintBox.setIcon(FIF.PIN)
        self.homeBtn.setIcon(FIF.HOME)
        self.backBtn.setIcon(FIF.LEFT_ARROW)
        self.forwardBtn.setIcon(FIF.RIGHT_ARROW)
        self.refreshBtn.setIcon(FIF.SYNC)
        self.copyBtn.setIcon(FIF.COPY)
        self.ensureBtn.setIcon(FIF.DOWNLOAD)
        self.zoomInBtn.setIcon(FIF.ZOOM_IN)
        self.zoomOutBtn.setIcon(FIF.ZOOM_OUT)
        self.closeBtn.setIconSize(QSize(20, 20))
        self.closeBtn.setIcon(QIcon(':/close.svg'))

        self.loadingBar = IndeterminateProgressBar(self.groupBox, start=False)
        self.loadingBar.setFixedWidth(120)
        self.loadingBar.hide()
        self.horizontalLayout_2.insertWidget(self.horizontalLayout_2.count() - 3, self.loadingBar)

        self.homeBtn.clicked.connect(self.load_home)
        self.backBtn.clicked.connect(self.view.back)
        self.forwardBtn.clicked.connect(self.view.forward)
        self.refreshBtn.clicked.connect(self.reload_current_view)
        self.ensureBtn.clicked.connect(self.window_mode.on_ensure_clicked)
        self.closeBtn.clicked.connect(self.close)
        
        self._dev_tools_shortcut = QShortcut(QKeySequence(Qt.Key.Key_F12), self)
        self._dev_tools_shortcut.activated.connect(self._set_dev_tools)

        def copy_unfinished_tasks():
            _ = CopyUnfinished(self.gui.task_mgr.unfinished_tasks)
            _.to_clip()
            notify.show(
                "success",
                title='Copied Tip', content=t("后台将复制[%s]条到剪贴板", _.length),
                orient=Qt.Horizontal, is_closable=True, position=InfoBarPosition.TOP,
                duration=2500, parent=self.view
            )

        self.copyBtn.clicked.connect(copy_unfinished_tasks)
        self.setWindowTitle(t("内置浏览器"))
        self.topHintBox.setToolTip(t("窗口置顶"))
        self.homeBtn.setToolTip(t("回到初始页"))
        self.backBtn.setToolTip(t("后退"))
        self.forwardBtn.setToolTip(t("前进"))
        self.refreshBtn.setToolTip(t("刷新页面"))
        self.copyBtn.setToolTip(t("复制未完成"))
        self.ensureBtn.setToolTip(t("下载所选"))
        self.addressEdit.setPlaceholderText(t("输入链接后回车"))
        self.addressEdit.custSignal.connect(self._handle_address_submit)
        self.webContentHost = QWidget(self)
        self.webContentLayout = QVBoxLayout(self.webContentHost)
        self.webContentLayout.setContentsMargins(0, 0, 0, 0)
        self.webContentLayout.setSpacing(4)
        self.loginSaveBannerBar = QFrame(self.webContentHost)
        self.loginSaveBannerBar.setObjectName("loginSaveBannerBar")
        self.loginSaveBannerBar.setStyleSheet(
            "QFrame#loginSaveBannerBar {"
            "background: rgba(128, 128, 128, 0.08);"
            "border: 1px solid rgba(128, 128, 128, 0.22);"
            "border-radius: 8px;"
            "}"
        )
        banner_lay = QHBoxLayout(self.loginSaveBannerBar)
        banner_lay.setContentsMargins(12, 6, 12, 6)
        banner_lay.setSpacing(10)
        banner_lay.addWidget(CaptionLabel(t("完成网页登录后，点击右侧保存当前站点 Cookies"), self.loginSaveBannerBar))
        banner_lay.addStretch(1)
        self.loginSaveBannerBtn = PrimaryPushButton(FIF.SAVE, t("保存 Cookies"), self.loginSaveBannerBar)
        self.loginSaveBannerBtn.setObjectName("loginSaveBannerBtn")
        self.loginSaveBannerBtn.setFixedWidth(176)
        self.loginSaveBannerBtn.hide()
        self.loginSaveBannerBtn.clicked.connect(self.ensureBtn.click)
        banner_lay.addWidget(self.loginSaveBannerBtn)
        self.loginSaveBannerBar.hide()
        self.webContentLayout.addWidget(self.loginSaveBannerBar)
        self.webContentLayout.addWidget(self.view, 1)
        self.horizontalLayout.addWidget(self.webContentHost)

        def _sync_address_bar(url):
            self.addressEdit.setText(url.toString())
            self.addressEdit.setCursorPosition(0)

        self.view.urlChanged.connect(_sync_address_bar)
        self.addressEdit.textChanged.connect(
            lambda _text: self.addressEdit.setCursorPosition(0) if not self.addressEdit.hasFocus() else None
        )
        for button in (
            self.topHintBox, self.homeBtn, self.backBtn, self.forwardBtn, self.refreshBtn, self.copyBtn, self.ensureBtn,
        ):
            button.installEventFilter(ToolTipFilter(button, showDelay=300, position=ToolTipPosition.TOP))
        FluentMonkeyPatch.rbutton_menu_WebEngine(self)
        self._default_window_title = self.windowTitle()
        self._default_ensure_tooltip = self.ensureBtn.toolTip()

    def eventFilter(self, obj, event):
        if obj is getattr(self, "groupBox", None) and event.type() == QEvent.MouseButtonPress:
            child = obj.childAt(event.pos())
            if event.button() == Qt.LeftButton and child is None:
                global_point = event.globalPosition().toPoint()
                startSystemMove(self, global_point)
                return True
        return super().eventFilter(obj, event)

    def set_ensure_handler(self, callback=None, *, result_kind: str = "checked_ids"):
        if self.login_controller.is_active:
            # 登录模式下 preview 刷新也会走 set_ensure_handler，只更新回调不重置页面扫描
            self.window_mode.set_ensure_handler(callback, result_kind=result_kind)
            return
        self.window_mode.reset_standard_mode(
            window_title=self._default_window_title,
            ensure_tooltip=self._default_ensure_tooltip,
        )
        self.window_mode.set_ensure_handler(callback, result_kind=result_kind)

    def set_close_handler(self, callback=None):
        self.window_mode.set_close_handler(callback)

    def log_webengine_diagnostics(self, *, trigger: str):
        merged_rules = []
        seen_rules = set()
        for chunk in (
            os.environ.get("QT_LOGGING_RULES", ""),
            "qt.webenginecontext.debug=true",
            "qt.webengine.compositor.debug=true",
        ):
            for line in str(chunk or "").splitlines():
                normalized = line.strip()
                if normalized and normalized not in seen_rules:
                    seen_rules.add(normalized)
                    merged_rules.append(normalized)
        rules = "\n".join(merged_rules)
        QLoggingCategory.setFilterRules(rules)
        self.page_runtime.log_web_perf(f"webdiag logging_enabled rules={rules!r}")
        env_snapshot = {
            "trigger": trigger,
            "current_url": self.view.url().toString(),
            "home_url": self.home_url.toString(),
            "QSG_RHI_BACKEND": os.environ.get("QSG_RHI_BACKEND", ""),
            "QTWEBENGINE_CHROMIUM_FLAGS": os.environ.get("QTWEBENGINE_CHROMIUM_FLAGS", ""),
            "QT_LOGGING_RULES": os.environ.get("QT_LOGGING_RULES", ""),
        }
        payload = ", ".join(f"{key}={value!r}" for key, value in env_snapshot.items())
        self.page_runtime.log_web_perf(f"webdiag snapshot {payload}")

    def load_home(self):
        self.page_runtime.prepare_navigation()
        if self.login_controller.is_active:
            self.login_controller.apply_context_menu()
        elif getattr(self.gui, "tf", None) and "publish" in str(self.gui.tf).lower():
            FluentMonkeyPatch.rbutton_menu_PulishPage(self)
        else:
            FluentMonkeyPatch.rbutton_menu_WebEngine(self)
        self._bind_page_interceptor()
        self.view.load(self.home_url)

    def reload_current_view(self):
        current_url = self.view.url()
        if not (
            getattr(self.gui, "tf", None)
            and current_url.isLocalFile()
            and current_url.toLocalFile() == str(self.gui.tf)
        ):
            self.view.reload()
            return

        def _write_snapshot_and_reload(html):
            if html and getattr(self.gui, "tf", None):
                with open(self.gui.tf, "w", encoding="utf-8") as f:
                    f.write(html)
            self.view.reload()

        self.page_runtime.page_to_html(
            _write_snapshot_and_reload,
            description="browser refresh HTML snapshot",
            error_callback=lambda _exc: self.view.reload(),
        )

    def _handle_address_submit(self, text: str):
        text = str(text or "").strip()
        if not text:
            return
        lowered = text.casefold()
        if lowered == "dev":
            return self._set_dev_tools()
        if lowered == "gpu":
            return self.view.load(QUrl("chrome://gpu"))
        if lowered in {"diag", "webdiag"}:
            self.log_webengine_diagnostics(trigger="address-bar")
            return self.view.load(QUrl("chrome://gpu"))
        target = text if _SCHEME_RE.match(text) else f"https://{text}"
        url = QUrl.fromUserInput(target)
        if url.isValid() and not url.isEmpty():
            self.view.load(url)

    def keep_top_hint(self, _flag: bool = None):
        flag = _flag if _flag is not None else self.topHintBox.isChecked()
        self.topHintBox.setChecked(flag)
        if sys.platform == "win32" and self.isVisible():
            try:
                import win32con
                import win32gui
            except ImportError:
                pass
            else:
                hwnd = int(self.winId())
                insert_after = win32con.HWND_TOPMOST if flag else win32con.HWND_NOTOPMOST
                win32gui.SetWindowPos(
                    hwnd, insert_after, 0, 0, 0, 0,
                    win32con.SWP_NOMOVE | win32con.SWP_NOSIZE | win32con.SWP_NOACTIVATE
                )
                return
        self.setWindowFlag(Qt.WindowStaysOnTopHint, flag)
        if self.isVisible():
            self.show()

    def current_context_selected_text(self) -> str:
        request_getter = getattr(self.view, "lastContextMenuRequest", None)
        request = request_getter() if callable(request_getter) else None
        if request is None:
            return ""
        return (request.selectedText() or "").strip()

    def page(self, after_callback):
        self.page_runtime.collect_ensure_result(
            after_callback,
            result_kind=self.window_mode.ensure_result_kind,
        )

    ensure = page

    @staticmethod
    def set_proxies(proxy_str):
        """
        :param proxy_str: like 127.0.0.1:8080
        """
        proxy = QtNetwork.QNetworkProxy()
        proxy.setType(QtNetwork.QNetworkProxy.HttpProxy)
        host, port = proxy_str.split(':')
        proxy.setHostName(host)
        proxy.setPort(int(port))
        QtNetwork.QNetworkProxy.setApplicationProxy(proxy)

    @staticmethod
    def clear_proxies():
        proxy = QtNetwork.QNetworkProxy()
        proxy.setType(QtNetwork.QNetworkProxy.NoProxy)
        QtNetwork.QNetworkProxy.setApplicationProxy(proxy)

    def enter_challenge_mode(
        self, spec: BrowserChallengeSpec,
        *,
        ensure_handler=None, close_handler=None,
    ):
        self.window_mode.enter_challenge_mode(
            spec, ensure_handler=ensure_handler, close_handler=close_handler,
        )

    def collect_challenge_result(
        self, spec: BrowserChallengeSpec, callback,
        *,
        current_url: str = "", trigger: str = "manual",
    ):
        self.window_mode.collect_challenge_result(
            spec, callback, current_url=current_url, trigger=trigger,
        )

    def latest_image_request(self, *, url: str = "", path_suffix: str = "") -> dict:
        return self.interceptor.latest_image_request(url=url, path_suffix=path_suffix)

    def tmp_sv_local(self):
        def refresh_tf(html):
            if html:
                with open(self.gui.tf, 'w', encoding='utf-8') as f:
                    f.write(html)

        self.page_runtime.page_to_html(
            refresh_tf, description="browser tmp_sv_local HTML snapshot",
        )

    def show_task_added_toast(self, title: str):
        js_code = f"window.showTaskAddedToast && window.showTaskAddedToast({json.dumps(title)});"
        self.page_runtime.run_js(js_code)

    def start_loading(self):
        self.loadingBar.show()
        if not self.loadingBar.isStarted():
            self.loadingBar.start()

    def stop_loading(self):
        if self.loadingBar.isStarted():
            self.loadingBar.stop()
        self.loadingBar.hide()

    def _bind_page_interceptor(self):
        """确保本窗口专属 page 持有本窗口 interceptor（不污染共享 profile）。"""
        if shiboken6.isValid(self._web_page):
            self._web_page.setUrlRequestInterceptor(self.interceptor)

    def _release_page_interceptor(self):
        """窗口关闭前摘掉 page 上的 interceptor。"""
        if shiboken6.isValid(self._web_page):
            self._web_page.setUrlRequestInterceptor(None)

    def _close_dev_tools(self):
        dev_tools = self.dev_tools
        self.dev_tools = None
        self._dev_tools_holder[0] = None
        _close_dev_tools_widget(dev_tools)

    def _on_app_about_to_quit(self):
        _teardown_window_webengine(self._web_page, self._dev_tools_holder, delete_page=True)

    def _ensure_tour_overlay(self):
        if self._tour_overlay is None:
            from GUI.uic.qfluent.components.tour import CoachmarkTourOverlay
            self._tour_overlay = CoachmarkTourOverlay(self)
        return self._tour_overlay

    def _cleanup_tour_session(self, *, restore_view: bool = True):
        session = self._tour_session
        self._tour_session = None
        if session is not None:
            session.cleanup(restore_view=restore_view)

    def start_tour(self, *, replay: bool = False, on_finished=None) -> bool:
        from GUI.manager.tour import (
            _BrowserTourMockSession,
            build_browser_tour_steps,
            mark_browser_tour_seen,
            should_auto_start_browser_tour,
        )
        if not replay and not should_auto_start_browser_tour():
            return False
        self._cleanup_tour_session(restore_view=False)
        session = _BrowserTourMockSession(self)
        self._tour_session = session
        overlay = self._ensure_tour_overlay()

        def _done(reason: str) -> None:
            self._cleanup_tour_session(restore_view=True)
            mark_browser_tour_seen()
            if callable(on_finished):
                on_finished(reason)

        started = overlay.start(
            build_browser_tour_steps(self, session=session),
            on_complete=_done,
        )
        if not started:
            self._cleanup_tour_session(restore_view=False)
        return started

    def dismiss_tour(self, *, restore_view: bool = True) -> None:
        if self._tour_overlay is not None and self._tour_overlay.is_running:
            self._tour_overlay.dismiss()
        self._cleanup_tour_session(restore_view=restore_view)

    def _maybe_auto_start_tour(self):
        if not shiboken6.isValid(self) or not self.isVisible():
            return
        if not self.window_mode.uses_page_scan:
            return
        self.start_tour(replay=False)

    def closeEvent(self, event):
        self.dismiss_tour(restore_view=False)
        self.page_runtime.shutdown()
        self.window_mode.shutdown()
        self.download_controller.shutdown()
        self.login_controller.shutdown()
        if self.page_runtime.has_activity:
            self.page_runtime.log_js_metrics("closeEvent")
        self.window_mode.invoke_close_handler(event)
        if not event.isAccepted():
            return
        self._release_page_interceptor()
        self._close_dev_tools()
        if getattr(self.gui, "BrowserWindow", None) is self:
            self.gui.BrowserWindow = None
        if getattr(self.gui, "_tour_browser_window", None) is self:
            self.gui._tour_browser_window = None
        super().closeEvent(event)
