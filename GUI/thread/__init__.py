import traceback
import asyncio
import queue
import threading
from PySide6.QtCore import QThread, Signal
from utils import conf, get_loop, code_env
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from utils.redViewer_tools import ScanContext
from utils.website.info import InfoMinix
from utils.i18n import t
from deploy.update import Proj
from GUI.core.font import font_color
from utils.protocol import JobAcceptedEvent, LogEvent, ProcessStateEvent, TasksObjEvent, BarProgressEvent, JobFinishedEvent, ErrorEvent, BackoffEvent

from .ags import AggrSearchThread   # noqa


class ClipTasksThread(QThread):
    info_signal = Signal(InfoMinix)
    total_signal = Signal(object)

    def __init__(self, gui, tasks, *, thread_site_runtime):
        super(ClipTasksThread, self).__init__(gui)  # 设置GUI为parent，确保正确的线程上下文
        self.gui = gui
        self.tasks = tasks
        self.thread_site_runtime = thread_site_runtime

    def run(self):
        self.msleep(500)  # 延时，否则子线程太快导致主界面没跟上
        loop = get_loop()
        total = loop.run_until_complete(self._async_run())
        self.handle_total(total)

    async def _async_run(self):
        try:
            async with self.thread_site_runtime.reqer.get_cli(conf, is_async=True) as cli:
                total = {}
                async def fetch_single(idx, url):
                    _idx = idx + 1
                    try:
                        resp = await cli.get(url, follow_redirects=True, timeout=6)
                        book = self.thread_site_runtime.parser.parse_book(resp.text)
                        self.msleep(30)
                        book.idx = _idx
                        book.preview_url = book.url = url
                        self.info_signal.emit(book)
                        return _idx, book
                    except Exception as e:
                        err_msg = rf"{t('获取信息失败')}({url}): [{type(e).__name__}] {str(e)}"
                        self.gui.log.exception(e)
                        self.gui.say(font_color(err_msg + '<br>', cls='theme-err'), ignore_http=True)
                        return _idx, None

                tasks = [fetch_single(idx, url) for idx, url in enumerate(self.tasks)]
                results = await asyncio.gather(*tasks, return_exceptions=True)
                for result in results:
                    if isinstance(result, Exception):
                        continue
                    if result[1] is not None:
                        total[result[0]] = result[1]
                return total
        finally:
            await self.thread_site_runtime.aclose()

    def check_condition_and_run_js(self):
        if self.iterations >= self.max_iterations:
            print("[clip tasks loop]❌over max_iterations, fail.")
            self.total_signal.emit(self.total)
            return
        self.iterations += 1
        self.gui.BrowserWindow.page_runtime.run_js("checkDoneTasks();", self.handle_js_result)

    def handle_js_result(self, num):
        if num and num >= len(self.total):
            print("[clip tasks loop]✅finsh.")
            self.total_signal.emit(self.total)
            return
        self.msleep(250)
        self.check_condition_and_run_js()

    def handle_total(self, total):
        self.max_iterations = 7 * len(self.tasks)
        self.iterations = 0
        self.total = total
        if not total:
            self.total_signal.emit({})
            self.gui.say(font_color(t("没有一个成功的任务，如http错误请更新配置如代理/cookies后重新运行此功能，若总是失败提issue"), cls='theme-err'), ignore_http=True)
            self.gui.say(font_color(rf"<br>{t('在日志文件查看详细报错堆栈')} [{conf.log_path}\GUI.log]", cls='theme-err', size=3))
        else:
            self.msleep(1200 if len(self.total) == 1 else 350)
            self.check_condition_and_run_js()


class WorkThread(QThread):
    """Consume runtime events and forward only the active job to current GUI bindings."""
    item_count_signal = Signal(int, object, int)
    print_signal = Signal(int, object, str)
    tasks_signal = Signal(int, object, object)
    process_state_signal = Signal(int, object, str)
    worker_finished_signal = Signal(int, object, str, bool, object)
    backoff_signal = Signal(int, object, object)

    def __init__(self, gui, event_q: queue.Queue, authority=None):
        super(WorkThread, self).__init__(gui)
        self.gui = gui
        self.event_q = event_q
        self.authority = authority
        self.active = True
        self._bind_lock = threading.Lock()
        self._bind_generation = 0
        self._dispatch_enabled = True
        self._dispatching = False
        self._rebind_cutoff_seq = 0

    def rebind(self, gui):
        with self._bind_lock:
            self.gui = gui
            self._bind_generation += 1
            self._rebind_cutoff_seq = getattr(self.event_q, "last_sequence", lambda: 0)()
        self.setParent(gui)

    def suspend_dispatch(self):
        while True:
            with self._bind_lock:
                self._dispatch_enabled = False
                if not self._dispatching:
                    return
            self.msleep(1)

    def resume_dispatch(self):
        with self._bind_lock:
            self._dispatch_enabled = True

    def _capture_binding(self):
        with self._bind_lock:
            return self._bind_generation, self.gui

    def _is_current_binding(self, generation: int) -> bool:
        with self._bind_lock:
            return generation == self._bind_generation

    def _is_dispatch_enabled(self) -> bool:
        with self._bind_lock:
            return self._dispatch_enabled

    def _begin_dispatch(self, event, generation: int) -> bool:
        with self._bind_lock:
            if not self._dispatch_enabled:
                return False
            if generation != self._bind_generation:
                return False
            if isinstance(event, JobAcceptedEvent):
                if self.authority is not None:
                    event_job_id = getattr(event, "job_id", None)
                    is_pending = getattr(self.authority, "is_job_pending", None)
                    if callable(is_pending):
                        if not is_pending(event_job_id):
                            return False
            event_seq = getattr(event, "_event_seq", 0)
            if self._rebind_cutoff_seq and event_seq and event_seq <= self._rebind_cutoff_seq:
                return False
            self._dispatching = True
            return True

    def _end_dispatch(self):
        with self._bind_lock:
            self._dispatching = False

    def run(self):
        while self.active:
            try:
                event = self.event_q.get(timeout=0.05)
            except queue.Empty:
                continue

            generation, gui = self._capture_binding()

            if not self._begin_dispatch(event, generation):
                continue
            try:
                if isinstance(event, JobAcceptedEvent):
                    if self.authority is not None:
                        self.authority.accept_job(event.job_id)
                elif isinstance(event, LogEvent):
                    msg = event.message if isinstance(event.message, str) else str(event.message)
                    self.print_signal.emit(generation, event.job_id, msg)
                elif isinstance(event, ProcessStateEvent):
                    self.process_state_signal.emit(generation, event.job_id, event.process)
                elif isinstance(event, TasksObjEvent):
                    if self.authority is not None and event.is_new:
                        self.authority.track_task(event.job_id, event.task_obj)
                    self.tasks_signal.emit(generation, event.job_id, event.task_obj)
                elif isinstance(event, BarProgressEvent):
                    self.item_count_signal.emit(generation, event.job_id, event.percent)
                elif isinstance(event, BackoffEvent):
                    self.backoff_signal.emit(generation, event.job_id, event)
                elif isinstance(event, JobFinishedEvent):
                    imgs_path = str(getattr(gui, "sv_path", conf.sv_path))
                    self.worker_finished_signal.emit(generation, event.job_id, imgs_path, event.success, event.error)
                elif isinstance(event, ErrorEvent):
                    if self.authority is not None:
                        self.authority.reject_job(event.job_id)
                    self.print_signal.emit(generation, event.job_id, font_color(f"[Error] {event.error}", cls='theme-err'))
            finally:
                self._end_dispatch()

    def stop(self):
        self.active = False


class ProjUpdateThread(QThread):
    checked_signal = Signal(object)
    update_signal = Signal()
    toupdate_signal = Signal(object)
    update_failed_signal = Signal(str)
    debug_signal = Signal(str)

    def __init__(self, conf_dia):
        self.proj = None
        self.prepare_fn = None
        super(ProjUpdateThread, self).__init__(conf_dia)
        self.conf_dia = conf_dia
        self.is_update_requested = False
        self.log = conf.cLog(name="GUI")
        self.debug_signal.connect(self.conf_dia.gui.say)

    def run(self):
        try:
            self.proj = Proj(debug_signal=self.debug_signal)
            self.proj.check()
            self.checked_signal.emit(self.proj)
            while not self.is_update_requested and not self.isInterruptionRequested():
                self.msleep(100)  # 休眠100毫秒，减少CPU使用
            if self.is_update_requested and not self.isInterruptionRequested():
                self.run_update()
        except Exception as e:
            self.log.exception(f"ProjCheckError: {e}")
            self.checked_signal.emit(traceback.format_exc())

    def request_update(self):
        self.is_update_requested = True

    def stop(self):
        self.requestInterruption()
        self.quit()
        if self.isRunning() and QThread.currentThread() is not self:
            self.wait(2000)

    def run_update(self):
        if callable(self.prepare_fn):
            try:
                self.prepare_fn(self.proj)
            except Exception as e:
                self.log.exception(f"ProjUpdatePrepareError: {e}")
                self.update_failed_signal.emit(traceback.format_exc())
                return
        self.toupdate_signal.emit(self.proj)


class RvThread(QThread):
    scan_completed = Signal(int)
    scan_progress = Signal(str)
    scan_result = Signal(object)
    scan_failed = Signal(str)

    def __init__(self, gui, show_progress: bool = False, *, context: "ScanContext"):
        from utils.redViewer_tools import Handler
        super().__init__(gui)
        self.log = gui.log
        self.context = context
        self.handler = Handler(scan_context=context)
        self.show_progress = show_progress
        self.snapshot = None
        self.show_index = None
        self.total = None
        self.error = ""

    def run(self):
        try:
            # 信号只汇报事实,是否弹 InfoBar 由 RVManager 决定
            self.scan_progress.emit("backend scaning local...")
            self.log.info(f"RvThread started, show_progress={self.show_progress}")
            self.total = self.handler.scan(conf, init=False)
            self.snapshot = self.handler.snapshot
            self.log.info(f"RvThread completed: scanned {self.total} books/episodes")
            self.scan_result.emit(self.snapshot)
            self.scan_completed.emit(self.total)
        except Exception:
            self.error = traceback.format_exc()
            self.scan_failed.emit(self.error)
            return
        # 表数据是同一次扫描的派生结果：在这里顺手算，点击时大概率命中「已就绪」。
        # 失败不影响扫描结论（快照已成立），页面会走 request_show_index 独立重读。
        try:
            self.show_index = self.handler.build_show_index()
        except Exception:
            self.log.exception("rv show index build failed")


class RvShowIndexThread(QThread):
    """rv 表数据的独立后台读取：扫描尚未跑完 / 缓存被站点重置清空时补位。"""
    show_index_ready = Signal(object)
    show_index_failed = Signal(str)

    def __init__(self, gui, *, context: "ScanContext"):
        from utils.redViewer_tools import Handler
        super().__init__(gui)
        self.log = gui.log
        self.context = context
        self.handler = Handler(scan_context=context)
        self.show_index = None

    def run(self):
        try:
            self.show_index = self.handler.build_show_index()
        except Exception:
            self.show_index_failed.emit(traceback.format_exc())
            return
        self.show_index_ready.emit(self.show_index)
