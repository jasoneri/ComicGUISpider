import math
import os
import gc
import time
import typing
from copy import deepcopy
from pathlib import Path

from PySide6.QtCore import Qt, QEvent, QObject, QRect, QSignalBlocker, QSize, QUrl, QTimer
from PySide6.QtWidgets import QWidget, QLabel, QFrame, QHBoxLayout, QVBoxLayout
from PySide6.QtGui import QGuiApplication, QPixmap, QDesktopServices, QIcon
from qfluentwidgets import (
    Action, CaptionLabel, ProgressBar, RoundMenu, VBoxLayout, PrimaryToolButton, TransparentToolButton,
    TransparentToggleToolButton, InfoBarPosition, Theme,
    FluentIcon as FIF, TeachingTipTailPosition, ImageLabel,
    BodyLabel, StrongBodyLabel, FlowLayout,
)
from qfluentwidgets.common.style_sheet import setCustomStyleSheet

from GUI.core.anim import ExpandCollapseOrchestrator, ContentTarget
from GUI.core import notify
from GUI.core.timer import safe_single_shot
from GUI.uic.qfluent import exec_menu_at_cursor
from GUI.uic.qfluent.components import DlStatusBadge, CustomTeachingTip
from GUI.uic.qfluent.components.icons import CgsIcon
from utils.i18n import t
from utils import conf, TaskObj, TasksObj, curr_os
from utils.sql import SqlRecorder
from utils.config.qc import cgs_cfg
from GUI.tools.rv.recordTool import rv_web_search_url

_COVER_OVERLAY_BTN_QSS = (
    "TransparentToolButton { background: rgba(20, 20, 20, 0.45); border-radius: 4px; }"
    "TransparentToolButton:hover { background: rgba(20, 20, 20, 0.68); }"
    "TransparentToolButton:pressed { background: rgba(20, 20, 20, 0.80); }"
)

def _task_panel_text(key: str) -> str:
    if key == "rate_limited":
        return t("限流重试中")
    if key == "failed_retryable":
        return t("失败 · 可重试")
    if key == "failed_no_retry":
        return t("失败 · 不可重试")
    if key == "group_other":
        return t("其他站点")
    raise KeyError(key)


class TaskProgress:
    """任务进度状态（不依赖 Qt）"""
    __slots__ = (
        "tasks_obj", "_downloaded_count", "_downloaded_keys", "_downloaded_list_size",
        "last_percent", "completed", "job_successful",
        "backoff_wait_until", "backoff_reason", "backoff_attempt", "backoff_max_attempts",
        "retryable",
    )

    def __init__(self, tasks_obj: TasksObj):
        self.tasks_obj = tasks_obj
        self._sync_downloaded_state()
        self.last_percent = (
            int(self._downloaded_count / self.tasks_count * 100)
            if self.tasks_count > 0 else 0
        )
        self.completed = self.last_percent >= 100
        self.job_successful = self.completed
        self.backoff_wait_until = None
        self.backoff_reason = None
        self.backoff_attempt = 0
        self.backoff_max_attempts = 0
        self.retryable = None

    @staticmethod
    def total_pages(tasks_obj: TasksObj) -> int:
        return int(getattr(tasks_obj, "page_name_count", None) or tasks_obj.tasks_count)

    @property
    def taskid(self) -> str:
        return self.tasks_obj.taskid

    @property
    def tasks_count(self) -> int:
        return self.total_pages(self.tasks_obj)

    @property
    def downloaded(self) -> int:
        return self._downloaded_count

    @property
    def share_ready(self) -> bool:
        return self.completed and self.job_successful

    @staticmethod
    def _downloaded_key(task_obj: TaskObj) -> tuple:
        page = getattr(task_obj, "page", None)
        page_number = TaskProgressEntry.page_number(page)
        if page_number is not None:
            return "page", page_number
        return "raw", page, getattr(task_obj, "url", None)

    @classmethod
    def _build_downloaded_keys(cls, task_objs: list[TaskObj]) -> set[tuple]:
        return {
            cls._downloaded_key(task_obj) for task_obj in task_objs
            if getattr(task_obj, "success", True)
        }

    def _sync_downloaded_state(self):
        self._downloaded_keys = self._build_downloaded_keys(self.tasks_obj.downloaded)
        self._downloaded_count = len(self._downloaded_keys)
        self._downloaded_list_size = len(self.tasks_obj.downloaded)

    def replace_tasks_obj(self, tasks_obj: TasksObj):
        self.tasks_obj = tasks_obj
        self._sync_downloaded_state()
        self.last_percent = (
            int(self._downloaded_count / self.tasks_count * 100)
            if self.tasks_count > 0 else 0
        )
        self.completed = self.last_percent >= 100
        self.job_successful = self.completed

    def apply(self, event: TaskObj) -> int:
        """接收一个下载事件，更新进度，返回百分比"""
        if len(self.tasks_obj.downloaded) != self._downloaded_list_size:
            self._sync_downloaded_state()
        if not getattr(event, "success", True):
            self.completed = False
            self.job_successful = False
            return self.last_percent
        key = self._downloaded_key(event)
        if key not in self._downloaded_keys:
            self.tasks_obj.downloaded.append(event)
            self._downloaded_keys.add(key)
            self._downloaded_count += 1
            self._downloaded_list_size += 1
        self.last_percent = int(self._downloaded_count / self.tasks_count * 100)
        if self.last_percent >= 100:
            self.completed = True
        return self.last_percent

    def record_job_result(self, *, success: bool, error: str | None = None, retryable: bool | None = None) -> bool:
        was_share_ready = self.share_ready
        if success:
            self.job_successful = self.completed
            return was_share_ready != self.share_ready
        self.completed = False
        self.job_successful = False
        self.retryable = retryable
        return was_share_ready != self.share_ready

    def reset_for_resubmit(self) -> None:
        self.completed = False
        self.job_successful = None
        self.clear_backoff()
        self.retryable = None

    def apply_backoff(self, *, wait_sec: float, reason: str, attempt: int, max_attempts: int) -> None:
        self.backoff_wait_until = time.monotonic() + wait_sec if wait_sec > 0 else None
        self.backoff_reason = reason
        self.backoff_attempt = attempt
        self.backoff_max_attempts = max_attempts

    def clear_backoff(self) -> None:
        self.backoff_wait_until = None
        self.backoff_reason = None
        self.backoff_attempt = 0
        self.backoff_max_attempts = 0

    @property
    def backoff_remaining(self) -> float:
        if self.backoff_wait_until is None:
            return 0.0
        return max(0.0, self.backoff_wait_until - time.monotonic())

    @property
    def card_state(self) -> str:
        if self.completed and self.job_successful:
            return "completed"
        if self.job_successful is False:
            if self.retryable:
                return "failed_retryable"
            if self.retryable is False:
                return "failed_no_retry"
        return "in_progress"


class ProgressClass(QFrame):
    MAX_TITLE_LENGTH = 70
    COVER_HEIGHT = 110
    DEFAULT_COVER_WIDTH = 130
    BADGE_MARGIN = 4
    BADGE_SPACING = 3
    ACTION_BUTTON_SIZE = 18
    PROGRESS_BAR_HEIGHT = 4
    PAGE_BADGE_STYLE = (
        "background: rgba(0, 0, 0, 0.6);"
        "color: white;"
        "font-size: 9pt;"
        "padding: 1px 4px;"
        "border-radius: 3px;"
    )

    def __init__(self, parent: QWidget, progress: TaskProgress, gui):
        super().__init__(parent)
        self.gui = gui
        self.progress = progress
        self.taskid = progress.taskid
        self._cover_source = None
        self._share_book_url: str | None = None
        self._queue_menu_open = False
        self.tasks_obj = progress.tasks_obj

        layout = VBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.setSpacing(6)

        self.cover_label = ImageLabel(self)
        self.cover_label.setAlignment(Qt.AlignCenter)
        self.cover_label.setStyleSheet("background: rgba(128, 128, 128, 0.12); border-radius: 4px;")
        self.cover_label.setPixmap(QPixmap())
        self.cover_label.setFixedSize(self.DEFAULT_COVER_WIDTH, self.COVER_HEIGHT)

        for attr, icon, btn_cls, callback in (
            ("folder_btn", FIF.FOLDER, TransparentToolButton, self._open_task_folder),
            ("link_btn", FIF.LINK, TransparentToolButton, self._open_task_link),
            ("reader_btn", FIF.LIBRARY, TransparentToolButton, self._open_in_reader),
            ("share_btn", CgsIcon.MAIN_ADD, TransparentToggleToolButton, self._share_task),
            ("menu_btn", FIF.MORE, TransparentToolButton, self._open_queue_menu),
        ):
            btn_parent = self if attr == "share_btn" else self.cover_label
            btn_icon = icon if attr == "share_btn" else icon.icon(Theme.DARK)
            btn = btn_cls(btn_icon, btn_parent)
            btn.setCursor(Qt.PointingHandCursor)
            btn.setFixedSize(self.ACTION_BUTTON_SIZE, self.ACTION_BUTTON_SIZE)
            btn.setIconSize(QSize(12, 12))
            if attr != "share_btn":
                setCustomStyleSheet(btn, _COVER_OVERLAY_BTN_QSS, _COVER_OVERLAY_BTN_QSS)
            btn.clicked.connect(callback)
            setattr(self, attr, btn)
        self.menu_btn.hide()
        self.page_badge = QLabel(self.cover_label)
        self.page_badge.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.page_badge.setStyleSheet(self.PAGE_BADGE_STYLE)
        self.state_badge = QLabel(self.cover_label)
        self.state_badge.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.state_badge.setStyleSheet(self.PAGE_BADGE_STYLE)
        self.state_badge.hide()
        # C1-M1：限流倒计时每卡一个 QTimer（设计 §AC5 curl 路径需实时倒数）。
        self._countdown_timer = QTimer(self)
        self._countdown_timer.setInterval(1000)
        self._countdown_timer.timeout.connect(self._tick_backoff_countdown)
        self.title_label = CaptionLabel(self)
        self.title_label.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        self.title_label.setWordWrap(False)
        self.progress_bar = ProgressBar(self.cover_label)
        self.progress_bar.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.progress_bar.setTextVisible(False)
        self.progress_bar.setFixedHeight(self.PROGRESS_BAR_HEIGHT)
        self.progress_bar.raise_()

        layout.addWidget(self.cover_label)
        layout.addWidget(self.title_label)

        self.setFixedWidth(self.DEFAULT_COVER_WIDTH + 8)
        self.gui.shares.changed.connect(self._sync_share_checked)
        self.set_tasks_obj(progress.tasks_obj)

    @classmethod
    def _clip_task_name(cls, task_name: str) -> str:
        if len(task_name) <= cls.MAX_TITLE_LENGTH:
            return task_name
        split_mark = " - "
        if split_mark not in task_name:
            return f"{task_name[:cls.MAX_TITLE_LENGTH - 3]}..."
        title, episode_name = task_name.rsplit(split_mark, 1)
        suffix = f"{split_mark}{episode_name}"
        remain = cls.MAX_TITLE_LENGTH - len(suffix) - 3
        if remain > 0:
            return f"{title[:remain]}...{suffix}"
        return f"{title[:15]}...{suffix[:cls.MAX_TITLE_LENGTH - 18]}..."

    def set_tasks_obj(self, tasks_obj: TasksObj):
        self.tasks_obj = tasks_obj
        task_name = tasks_obj.display_title or self.taskid
        self.title_label.setText(self._clip_task_name(task_name))
        self.title_label.setToolTip(task_name)
        self.folder_btn.setEnabled(bool(tasks_obj.local_path))
        self.link_btn.setEnabled(bool(tasks_obj.title_url))
        self.refresh_share_button_visibility()
        self.refresh_reader_button_visibility()
        self.refresh_state_badge()
        self.page_badge.setText(f"{TaskProgress.total_pages(tasks_obj)}P")
        self.page_badge.adjustSize()
        self._relocate_cover_overlays()

    def refresh_share_button_visibility(self):
        token_configured = bool(str(getattr(conf, "discord_share_user_token", "") or "").strip())
        share_visible = self.progress.share_ready and bool(self.tasks_obj.local_path) and token_configured
        self.share_btn.setVisible(share_visible)
        if share_visible:
            self._sync_share_checked()

    def refresh_reader_button_visibility(self):
        entry = self._owner_entry()
        reader_visible = bool(self.progress.share_ready and entry is not None and entry.reader_artifact() is not None)
        self.reader_btn.setVisible(reader_visible)
        # 可见性翻转改变 share/reader 的槽位编排，需要立即重排覆盖层。
        self._relocate_cover_overlays()

    def _owner_entry(self):
        gui = self.gui
        manager = getattr(gui, "task_mgr", None)
        if manager is None:
            return None
        return manager._entries.get(self.taskid)

    def refresh_state_badge(self):
        progress = self.progress
        if progress.backoff_attempt > 0 or progress.backoff_remaining > 0:
            base = _task_panel_text("rate_limited")
            if progress.backoff_remaining > 0:
                self.state_badge.setText(f"{base} {math.ceil(progress.backoff_remaining)}s")
                # 每次 set_progress 都会走这里，不加 isActive 守卫会不停重启间隔、饿死 tick。
                if not self._countdown_timer.isActive():
                    self._countdown_timer.start()
            else:
                self._countdown_timer.stop()
                self.state_badge.setText(f"{base} ({progress.backoff_attempt}/{progress.backoff_max_attempts})")
            self.state_badge.adjustSize()
            self._relocate_cover_overlays()
            self.state_badge.show()
            return
        self._countdown_timer.stop()
        dl_mgr = getattr(self.gui, "dl_mgr", None)
        is_paused = callable(getattr(dl_mgr, "is_task_paused", None)) and dl_mgr.is_task_paused(self.taskid) is True
        state = progress.card_state
        if is_paused and state == "in_progress":
            self.state_badge.setText("已暂停入队")
        elif state == "failed_retryable":
            self.state_badge.setText(_task_panel_text("failed_retryable"))
        elif state == "failed_no_retry":
            self.state_badge.setText(_task_panel_text("failed_no_retry"))
        else:
            self.state_badge.hide()
            return
        self.state_badge.adjustSize()
        self._relocate_cover_overlays()
        self.state_badge.show()

    def _tick_backoff_countdown(self):
        progress = self.progress
        base = _task_panel_text("rate_limited")
        remaining = progress.backoff_remaining
        if remaining <= 0:
            self._countdown_timer.stop()
            self.state_badge.setText(f"{base} ({progress.backoff_attempt}/{progress.backoff_max_attempts})")
        else:
            self.state_badge.setText(f"{base} {math.ceil(remaining)}s")
        self.state_badge.adjustSize()
        self._relocate_cover_overlays()

    def _open_in_reader(self):
        entry = self._owner_entry()
        url = rv_web_search_url(self.tasks_obj.display_title)
        if url is not None:
            QDesktopServices.openUrl(QUrl(url))
            return
        artifact = entry.reader_artifact() if entry is not None else None
        if artifact is not None:
            curr_os.open_file(str(artifact))
            return
        local_path = self.tasks_obj.local_path
        if local_path and os.path.isdir(local_path):
            curr_os.open_folder(local_path)

    def _relocate_cover_overlays(self):
        self.page_badge.adjustSize()
        self.state_badge.adjustSize()
        progress_bar_y = self._relocate_progress_bar()
        badge_y = max(
            self.BADGE_MARGIN,
            progress_bar_y - self.page_badge.height() - self.BADGE_SPACING,
        )
        curr_x = self.BADGE_MARGIN
        for widget in (self.folder_btn, self.link_btn, self.page_badge):
            widget.move(curr_x, badge_y)
            curr_x += widget.width() + self.BADGE_SPACING
        badge_row_y = max(
            self.BADGE_MARGIN,
            badge_y - self.state_badge.height() - self.BADGE_SPACING,
        )
        self.state_badge.move(self.BADGE_MARGIN, badge_row_y)
        # share 与 reader 不能同槽——Discord token 配置且任务完成时二者同显，
        # 叠放会让 childAt 命中 share，reader 永远点不到。
        if not self.share_btn.isHidden():
            self.share_btn.move(self.BADGE_MARGIN, self.BADGE_MARGIN)
            self.reader_btn.move(
                self.BADGE_MARGIN + self.share_btn.width() + self.BADGE_SPACING,
                self.BADGE_MARGIN,
            )
        else:
            self.share_btn.move(self.BADGE_MARGIN, self.BADGE_MARGIN)
            self.reader_btn.move(self.BADGE_MARGIN, self.BADGE_MARGIN)
        menu_x = max(
            self.BADGE_MARGIN,
            self.cover_label.width() - self.menu_btn.width() - self.BADGE_MARGIN,
        )
        self.menu_btn.move(menu_x, self.BADGE_MARGIN)
        self.progress_bar.raise_()

    def build_queue_menu(self) -> RoundMenu:
        menu = RoundMenu(parent=self)
        dl_mgr = getattr(self.gui, "dl_mgr", None)
        queued = bool(dl_mgr is not None and callable(getattr(dl_mgr, "is_task_queued", None)) and dl_mgr.is_task_queued(self.taskid) is True)
        paused = bool(dl_mgr is not None and callable(getattr(dl_mgr, "is_task_paused", None)) and dl_mgr.is_task_paused(self.taskid) is True)

        top_act = Action(FIF.UP, "移至队列顶部", triggered=self._move_task_to_top)
        top_act.setEnabled(queued)
        bottom_act = Action(FIF.DOWN, "移至队列底部", triggered=self._move_task_to_bottom)
        bottom_act.setEnabled(queued)
        pause_label = "继续入队" if paused else "暂停入队"
        pause_act = Action(FIF.PLAY if paused else FIF.PAUSE, pause_label, triggered=self._toggle_task_pause)
        pause_act.setEnabled(queued or paused)
        remove_act = Action(FIF.CLOSE, "跳过/移除任务", triggered=self._skip_or_remove_task)

        menu.addAction(top_act)
        menu.addAction(bottom_act)
        menu.addAction(pause_act)
        menu.addSeparator()
        menu.addAction(remove_act)
        return menu

    def enterEvent(self, event):
        self.menu_btn.show()
        super().enterEvent(event)

    def leaveEvent(self, event):
        if not self._queue_menu_open:
            self.menu_btn.hide()
        super().leaveEvent(event)

    def _open_queue_menu(self):
        self._queue_menu_open = True
        self.menu_btn.show()
        try:
            exec_menu_at_cursor(self.build_queue_menu())
        finally:
            self._queue_menu_open = False
            if not self.underMouse():
                self.menu_btn.hide()

    def _move_task_to_top(self):
        dl_mgr = getattr(self.gui, "dl_mgr", None)
        if dl_mgr is not None and hasattr(dl_mgr, "move_to_queue_top"):
            dl_mgr.move_to_queue_top(self.taskid)

    def _move_task_to_bottom(self):
        dl_mgr = getattr(self.gui, "dl_mgr", None)
        if dl_mgr is not None and hasattr(dl_mgr, "move_to_queue_bottom"):
            dl_mgr.move_to_queue_bottom(self.taskid)

    def _toggle_task_pause(self):
        dl_mgr = getattr(self.gui, "dl_mgr", None)
        if dl_mgr is not None and hasattr(dl_mgr, "toggle_pause_queued_task"):
            dl_mgr.toggle_pause_queued_task(self.taskid)
            self.refresh_state_badge()

    def _skip_or_remove_task(self):
        dl_mgr = getattr(self.gui, "dl_mgr", None)
        if dl_mgr is not None and hasattr(dl_mgr, "skip_or_remove_task"):
            dl_mgr.skip_or_remove_task(self.taskid)
            return
        task_mgr = getattr(self.gui, "task_mgr", None)
        if task_mgr is not None:
            task_mgr.drop_entry(self.taskid)
            task_mgr.sync_toolbar_state()
            task_mgr.sync_progress_badge()
            if getattr(task_mgr, "display_ctrl", None) is not None:
                task_mgr.display_ctrl.request_refresh()

    def _relocate_progress_bar(self) -> int:
        progress_bar_height = max(1, self.progress_bar.height())
        progress_bar_y = max(0, self.cover_label.height() - progress_bar_height)
        self.progress_bar.setGeometry(
            0,
            progress_bar_y,
            self.cover_label.width(),
            progress_bar_height,
        )
        return progress_bar_y

    def _open_task_folder(self):
        curr_os.open_folder(self.tasks_obj.local_path)

    def _open_task_link(self):
        QDesktopServices.openUrl(QUrl(self.tasks_obj.title_url))

    def _share_task(self, checked: bool):
        if checked:
            payload = self.gui.dl_mgr.build_share_payload(self.taskid)
            book = self.gui.shares.rebuild_from_share_payload(payload)
            book.local_path = self.tasks_obj.local_path
            try:
                self.gui.shares.add(book)
            except ValueError as exc:
                self._set_share_checked(False)
                notify.show(
                    "warning", title='', content=str(exc),
                    position=InfoBarPosition.BOTTOM, duration=2500, parent=self.gui,
                )
                return
            self._share_book_url = self.gui.shares._normalize_url(book.url)
            return
        if self._share_book_url:
            self.gui.shares.remove_by_url(self._share_book_url)

    def _sync_share_checked(self):
        if not self.share_btn.isVisible() or not self._share_book_url:
            return
        in_batch = self.gui.shares.contains_url(self._share_book_url)
        if self.share_btn.isChecked() != in_batch:
            self._set_share_checked(in_batch)

    def _set_share_checked(self, checked: bool):
        self.share_btn.blockSignals(True)
        self.share_btn.setChecked(checked)
        self.share_btn.blockSignals(False)

    def _apply_cover_pixmap(self, pixmap: QPixmap) -> bool:
        if pixmap.isNull() or pixmap.height() <= 0:
            return False
        new_w = round(self.COVER_HEIGHT * pixmap.width() / pixmap.height())
        self.cover_label.setImage(pixmap)
        self.cover_label.setFixedSize(new_w, self.COVER_HEIGHT)
        self._relocate_cover_overlays()
        margins = self.layout().contentsMargins()
        self.setFixedWidth(self.cover_label.width() + margins.left() + margins.right())
        return True

    def set_cover(self, path: str):
        if path and self._apply_cover_pixmap(QPixmap(path)):
            self._cover_source = "local"

    def set_preview_cover(self, pixmap: QPixmap):
        if self._cover_source != "local" and self._apply_cover_pixmap(pixmap):
            self._cover_source = "preview"

    def set_progress(self, percent: int):
        self.progress_bar.setValue(percent)
        if percent >= 100:
            self.progress_bar.setCustomBarColor(light="#00ff00", dark="#00cc00")
        self.refresh_share_button_visibility()
        self.refresh_reader_button_visibility()
        self.refresh_state_badge()

    def dispose(self):
        # DeferredDelete 不会被 processEvents 投递：先隐藏，避免旧卡片在同帧盖在新布局上。
        self._countdown_timer.stop()
        self.hide()
        self.deleteLater()


class TaskProgressEntry:
    """单条任务 owner：进度、视图、封面预载、上下文替换都归这里。"""

    __slots__ = ("owner", "progress", "view")

    def __init__(self, owner: "TaskProgressManager", tasks_obj: TasksObj):
        self.owner = owner
        self.progress = TaskProgress(tasks_obj)
        self.view: typing.Optional[ProgressClass] = None

    @property
    def taskid(self) -> str:
        return self.progress.taskid

    @property
    def tasks_obj(self) -> TasksObj:
        return self.progress.tasks_obj

    @staticmethod
    def page_number(page) -> typing.Optional[int]:
        if page is None:
            return None
        page_str = str(page).strip()
        if not page_str:
            return None
        stem, _ext = os.path.splitext(page_str)
        stem = stem.lower()
        if stem.isdigit():
            return int(stem.lstrip("0") or "0")
        return 1 if stem in {"cover", "front", "first"} else None

    @classmethod
    def is_page_one(cls, page) -> bool:
        return cls.page_number(page) == 1

    @staticmethod
    def cover_pixmap(data: bytes) -> QPixmap:
        pixmap = QPixmap()
        pixmap.loadFromData(data)
        return pixmap

    def mount(self):
        if self.view is not None:
            return
        gui = self.owner.gui
        self.view = ProgressClass(gui.scroll_content, self.progress, gui)
        owner = self.owner
        if owner._grouped:
            owner._section_for(self).add_view(self.view)
        else:
            gui.flow_layout.addWidget(self.view)
        self.refresh_view()

    def dispose_view(self, reset_view_ref: bool = False):
        if self.view is None:
            return
        self.view.dispose()
        if reset_view_ref:
            self.view = None

    def replace_tasks_obj(self, tasks_obj: TasksObj):
        next_tasks_obj = deepcopy(tasks_obj)
        if next_tasks_obj.cover_bytes is None:
            next_tasks_obj.cover_bytes = self.tasks_obj.cover_bytes
        if next_tasks_obj.local_path is None:
            next_tasks_obj.local_path = self.tasks_obj.local_path
        if not next_tasks_obj.downloaded:
            next_tasks_obj.downloaded = list(self.tasks_obj.downloaded)
        self.progress.replace_tasks_obj(next_tasks_obj)
        self.refresh_view()

    def apply_task(self, task_obj: TaskObj) -> bool:
        layout_changed = False
        percent = self.progress.apply(task_obj)
        if self.view is not None and self.is_page_one(task_obj.page) and task_obj.success:
            cover = self.cover_path()
            if cover:
                self.view.set_cover(cover)
                layout_changed = True
        if self.view is not None:
            self.view.set_progress(percent)
        return layout_changed

    def record_job_result(self, *, success: bool, error: str | None = None, retryable: bool | None = None) -> bool:
        return self.progress.record_job_result(success=success, error=error, retryable=retryable)

    def refresh_view(self):
        if self.view is None:
            return
        self.view.set_tasks_obj(self.tasks_obj)
        self.view.set_progress(self.progress.last_percent)
        cover = self.cover_path()
        if cover:
            self.view.set_cover(cover)
            return
        if self.tasks_obj.cover_bytes:
            self.view.set_preview_cover(self.cover_pixmap(self.tasks_obj.cover_bytes))
            return
        self.owner.schedule_cover_preload(self)

    _COVER_EXTS = (".jpg", ".webp", ".avif", ".png", ".jpeg")

    def cover_path(self) -> typing.Optional[str]:
        local_path = self.tasks_obj.local_path
        if not local_path or not os.path.isdir(local_path):
            return None
        conf_ext = f".{str(getattr(conf, 'img_sv_type', 'jpg') or 'jpg').lstrip('.').lower()}"
        exts = tuple(dict.fromkeys((conf_ext, *self._COVER_EXTS)))
        stems: list[str] = []
        exact_candidates: list[str] = []
        page_hint = None
        for task_obj in self.tasks_obj.downloaded:
            if not getattr(task_obj, "success", True):
                continue
            page = getattr(task_obj, "page", None)
            if self.is_page_one(page):
                page_hint = page
                break
        if page_hint is None:
            pages = getattr(self.tasks_obj, "pages", None)
            if pages:
                page_hint = pages[0]
        if page_hint is not None:
            page_str = str(page_hint).strip()
            stem, ext = os.path.splitext(page_str)
            if ext:
                exact_candidates.append(page_str)
                stems.append(stem)
            elif page_str:
                digits = len(str(self.tasks_obj.tasks_count))
                stems.append(page_str.zfill(digits))
                if page_str not in stems:
                    stems.append(page_str)
        if not stems:
            digits = len(str(self.tasks_obj.tasks_count))
            stems.append("1".zfill(digits))
            if "1" not in stems:
                stems.append("1")

        for exact in exact_candidates:
            path = os.path.join(local_path, exact)
            if os.path.isfile(path):
                return path
        for stem in stems:
            for ext in exts:
                path = os.path.join(local_path, f"{stem}{ext}")
                if os.path.isfile(path):
                    return path
        try:
            entries = sorted(os.listdir(local_path), key=lambda name: name.lower())
        except OSError:
            return None
        image_files = [
            name for name in entries
            if os.path.splitext(name)[1].lower() in self._COVER_EXTS
            and os.path.isfile(os.path.join(local_path, name))
        ]
        for name in image_files:
            if self.is_page_one(name):
                return os.path.join(local_path, name)
        if image_files:
            return os.path.join(local_path, image_files[0])
        return None

    def repair_page_count(self) -> int:
        page_name_count = getattr(self.tasks_obj, "page_name_count", None)
        return int(page_name_count or self.tasks_obj.tasks_count)

    def repair_candidate_pages(self) -> tuple[int, ...]:
        if download_pages := getattr(self.tasks_obj, "download_pages", None):
            return tuple(int(page) for page in download_pages)
        return tuple(range(1, self.repair_page_count() + 1))

    def downloaded_page_numbers(self) -> set[int]:
        pages = {
            page_number for task_obj in self.tasks_obj.downloaded
            if (
                getattr(task_obj, "success", True)
                and (page_number := self.page_number(getattr(task_obj, "page", None))) is not None
            )
        }
        local_path = self.tasks_obj.local_path
        if local_path and os.path.isdir(local_path):
            pages.update(page_number for filename in os.listdir(local_path) if (page_number := self.page_number(filename)) is not None)
        return pages

    def missing_pages(self) -> tuple[int, ...]:
        downloaded_pages = self.downloaded_page_numbers()
        return tuple(page for page in self.repair_candidate_pages() if page not in downloaded_pages)

    def reader_artifact(self) -> typing.Optional[Path]:
        local_path = self.tasks_obj.local_path
        if not local_path:
            return None
        path = Path(local_path)
        if path.is_dir():
            cbz_files = sorted(path.glob("*.cbz"))
            if cbz_files:
                return cbz_files[0]
            image_exts = {f".{str(getattr(conf, 'img_sv_type', 'jpg') or 'jpg').lstrip('.')}".lower(), ".jpg", ".jpeg", ".png", ".webp", ".avif"}
            images = sorted(
                (child for child in path.iterdir() if child.is_file() and child.suffix.lower() in image_exts),
                key=lambda child: child.name,
            )
            if images:
                return images[0]
            return None
        sibling_cbz = path.with_name(path.name + ".cbz")
        return sibling_cbz if sibling_cbz.is_file() else None

    def on_cover_preload_success(self, data: bytes):
        self.tasks_obj.cover_bytes = data
        if self.view is not None:
            self.view.set_preview_cover(self.cover_pixmap(data))

class TaskPanelDisplayController(QObject):
    def __init__(self, owner: "TaskProgressManager", layout: "TaskPanelLayoutController"):
        super().__init__()
        self.owner = owner
        self.layout = layout
        self._sync_pending = False
        self._stick_to_bottom = False
        self._stick_after_layout = False
        self._viewport = None
        self._vbar = None

    def bind(self):
        scroll_area = self.owner.gui.scroll_area
        self._viewport = scroll_area.viewport()
        self._viewport.installEventFilter(self)
        self._vbar = scroll_area.verticalScrollBar()
        self._vbar.rangeChanged.connect(self._on_vbar_range_changed)
        self._sync_pending = False
        self._stick_to_bottom = False
        self._stick_after_layout = False

    def cleanup(self):
        if self._vbar is not None:
            try:
                self._vbar.rangeChanged.disconnect(self._on_vbar_range_changed)
            except (RuntimeError, TypeError):
                pass
            self._vbar = None
        if self._viewport is not None:
            self._viewport.removeEventFilter(self)
            self._viewport = None
        self._sync_pending = False
        self._stick_to_bottom = False
        self._stick_after_layout = False

    def eventFilter(self, obj, event):
        if obj is self._viewport and event.type() == QEvent.Resize:
            self.request_refresh()
        return False

    def request_refresh(self, *, stick_to_bottom: bool = False):
        self._stick_to_bottom = self._stick_to_bottom or stick_to_bottom
        if not self.owner.gui.scroll_area.isVisible():
            return
        if self._sync_pending:
            return
        self._sync_pending = True
        safe_single_shot(0, self.refresh)

    def hide_panel(self):
        gui = self.owner.gui
        gui.scroll_area.setVisible(False)

    def reset(self):
        gui = self.owner.gui
        self._sync_pending = False
        self._stick_to_bottom = False
        self._stick_after_layout = False
        gui.scroll_content.setMinimumHeight(0)
        gui.scroll_content.resize(gui.scroll_content.width(), 0)

    def _on_vbar_range_changed(self, _min: int, maximum: int):
        if not self._stick_after_layout or self._vbar is None:
            return
        self._vbar.setValue(maximum)

    def _flush_stick_to_bottom(self):
        if not self._stick_after_layout or self._viewport is None:
            return
        self._stick_after_layout = False
        scroll_area = self.owner.gui.scroll_area
        if scroll_area.isVisible():
            native_bar = scroll_area.verticalScrollBar()
            native_bar.setValue(native_bar.maximum())

    def refresh(self):
        self._sync_pending = False
        gui = self.owner.gui
        scroll_area = gui.scroll_area
        if not scroll_area.isVisible():
            return
        native_bar = scroll_area.verticalScrollBar()
        should_stick = self._stick_to_bottom or self._is_at_bottom(native_bar)
        self._stick_to_bottom = False

        viewport = scroll_area.viewport()
        viewport_w = max(1, viewport.width())
        viewport_h = max(0, viewport.height())
        content_w, content_h = self.layout.layout_metrics(viewport_h)
        target_h = max(scroll_area.viewport().height(), content_h)
        gui.scroll_content.setMinimumHeight(target_h)
        gui.scroll_content.resize(viewport_w, target_h)
        if self.owner.grouped:
            for container, geometry in self.layout.section_geometry_targets():
                container.setGeometry(geometry)
                container.show()
        else:
            gui.flow_layout.setGeometry(QRect(0, 0, content_w, content_h))
        gui.scroll_content.updateGeometry()
        scroll_area.widget().updateGeometry()
        viewport.update()
        if should_stick:
            self._stick_after_layout = True
            native_bar.setValue(native_bar.maximum())
            safe_single_shot(0, self._flush_stick_to_bottom)
        else:
            self._stick_after_layout = False

    @staticmethod
    def _is_at_bottom(scroll_bar) -> bool:
        if scroll_bar.maximum() <= 0:
            return True
        return scroll_bar.maximum() - scroll_bar.value() <= 2


class TaskPanelLayoutController(QObject):
    def __init__(self, owner: "TaskProgressManager"):
        super().__init__()
        self.owner = owner

    def panel_target_height(self, available_height: int) -> int:
        _layout_w, content_h = self.layout_metrics(max(0, available_height))
        if content_h <= 0:
            return self.owner.PANEL_MIN_HEIGHT
        return max(self.owner.PANEL_MIN_HEIGHT, min(content_h, available_height))

    def layout_metrics(self, viewport_height: int | None = None) -> tuple[int, int]:
        layout_w = self.content_width()
        content_h = self.content_height_for_width(layout_w)
        if viewport_height is None:
            viewport_height = max(0, self.owner.gui.scroll_area.viewport().height())
        if content_h <= viewport_height:
            return layout_w, content_h
        gutter = self.vertical_overlay_width()
        if gutter <= 0 or layout_w <= gutter:
            return layout_w, content_h
        layout_w = max(1, layout_w - gutter)
        return layout_w, self.content_height_for_width(layout_w)

    def content_height_for_width(self, width: int | None = None) -> int:
        gui = self.owner.gui
        content_w = self.content_width(width)
        if self.owner.grouped:
            m = gui.flow_layout.contentsMargins()
            # 分区行宽与 section_geometry_targets 一致：必须扣除左右 margins，
            # 否则 18px 带跨行边界时高度和 < 实际分区底边，末行被裁掉。
            section_w = max(1, content_w - m.left() - m.right())
            total = m.top() + m.bottom()
            for index, section in enumerate(self.owner.sections):
                if index:
                    total += self.SECTION_GAP
                header_h = section.header_height()
                if section.collapsed:
                    total += header_h
                else:
                    total += header_h + section.flow_layout.heightForWidth(section_w)
                    total += section.container.layout().spacing()
            return max(1, total)
        flow_layout = gui.flow_layout
        if flow_layout.count() == 0:
            return 0
        flow_layout.invalidate()
        return max(1, flow_layout.heightForWidth(content_w))

    SECTION_GAP = 10

    def section_geometry_targets(self) -> list[tuple[object, QRect]]:
        """grouped 态下逐分区给出 (container, geometry)；flat 态返回空表。

        分区容器是 scroll_content 的非托管子控件：几何由本方法手动布置，
        不进 scroll_content 既有 FlowLayout（否则分区会被当卡片横向流动）。
        """
        if not self.owner.grouped:
            return []
        gui = self.owner.gui
        content_w = self.content_width()
        m = gui.flow_layout.contentsMargins()
        targets = []
        y = m.top()
        width = max(1, content_w - m.left() - m.right())
        for section in self.owner.sections:
            header_h = section.header_height()
            if section.collapsed:
                section_h = header_h
            else:
                flow_h = section.flow_layout.heightForWidth(width)
                spacing = section.container.layout().spacing()
                section_h = header_h + spacing + flow_h
            targets.append((section.container, QRect(m.left(), y, width, section_h)))
            y += section_h + self.SECTION_GAP
        return targets

    def content_width(self, width: int | None = None) -> int:
        if width is not None and width > 0:
            return width
        gui = self.owner.gui
        viewport_w = gui.scroll_area.viewport().width()
        if viewport_w > 0:
            return viewport_w
        fallback = gui.scroll_area.width() - 2
        if fallback > 0:
            return fallback
        return max(1, gui.width() - 20)

    def vertical_overlay_width(self) -> int:
        delegate = getattr(self.owner.gui.scroll_area, "scrollDelagate", None)
        if delegate is None:
            return 0
        scroll_bar = getattr(delegate, "vScrollBar", None)
        if scroll_bar is None:
            return 0
        return max(0, scroll_bar.width() + 1)


class ExpandPanelController(QObject):
    PANEL_MAX_SCREEN_RATIO = 0.5

    def __init__(self, owner: "TaskProgressManager", layout: TaskPanelLayoutController, display: TaskPanelDisplayController):
        super().__init__()
        self.owner = owner
        self.layout = layout
        self.display = display
        self.expand_btn = None
        self.orchestrator = None
        self._transitioning = False

    def bind(self, expand_btn):
        gui = self.owner.gui
        self.expand_btn = expand_btn
        self.orchestrator = ExpandCollapseOrchestrator(
            window_target=gui,
            content_targets=[ContentTarget(widget=gui.scroll_area, measure_height=lambda _widget: self._panel_target_height())],
            window_target_height_getter=self._window_target_height, can_expand_window=self._can_expand_window,
            before_expand=self._before_expand, after_expand=self._after_expand, after_collapse=self._after_collapse,
        )
        self._transitioning = False

    def cleanup(self):
        if self.orchestrator is not None:
            self.orchestrator.cleanup()
            self.orchestrator = None
        self._transitioning = False

    def stop_and_reset(self):
        gui = self.owner.gui
        self._transitioning = False
        if self.orchestrator is not None:
            self.orchestrator.stop()
            self.orchestrator.set_content_height(gui.scroll_area, 0)

    def on_expand_clicked(self):
        if self.expand_btn is None:
            return
        if self._transitioning or (self.orchestrator and self.orchestrator.is_transitioning):
            return
        self._transitioning = True
        self.expand_btn.expand()
        if self.orchestrator is None:
            self._transitioning = False
            return
        transition = self.orchestrator.expand if self.expand_btn.expanded else self.orchestrator.collapse
        def finish_transition():
            self._transitioning = False
        if not transition(finish_transition):
            finish_transition()

    def _available_screen_height(self) -> int:
        gui = self.owner.gui
        window_handle = gui.windowHandle()
        screen = window_handle.screen() if window_handle is not None else None
        if screen is None:
            screen = QGuiApplication.screenAt(gui.frameGeometry().center())
        if screen is None:
            screen = QGuiApplication.primaryScreen()
        return screen.availableGeometry().height() if screen is not None else gui.maximumHeight()

    def _max_panel_height(self) -> int:
        screen_h = self._available_screen_height()
        if screen_h <= 0 or screen_h >= 16777215:
            return self.owner.gui.maximumHeight()
        return max(self.owner.PANEL_MIN_HEIGHT, int(screen_h * self.PANEL_MAX_SCREEN_RATIO))

    def _layout_overhead(self) -> int:
        gui = self.owner.gui
        vl4_m = gui.verticalLayout_4.contentsMargins()
        sb_h = gui.statusbar.height() if gui.statusbar.isVisible() else 0
        vl2_spacing = gui.verticalLayout_2.spacing()
        fl_spacing = gui.funcLayout.spacing()
        bv_m = gui.barVLayout.contentsMargins()
        bv_spacing = gui.barVLayout.spacing()
        return (
            vl4_m.top() + vl4_m.bottom()
            + sb_h
            + vl2_spacing
            + gui.funcGroupBox.height()
            + fl_spacing
            + bv_m.top() + bv_m.bottom()
            + bv_spacing
            + gui.barHLayout.sizeHint().height()
        )

    def _panel_target_height(self) -> int:
        gui = self.owner.gui
        max_window = min(gui.maximumHeight(), self._available_screen_height())
        show_area_min = (
            max(gui.showArea.minimumHeight(), gui.showArea.minimumSizeHint().height())
            if gui.showArea.isVisible() else 0
        )
        window_budget = max(0, max_window - self._layout_overhead() - show_area_min)
        available = min(window_budget, self._max_panel_height())
        return self.layout.panel_target_height(available)

    def _can_expand_window(self, panel_h: int) -> bool:
        gui = self.owner.gui
        return panel_h > 0 and gui.height() < min(gui.maximumHeight(), self._available_screen_height())

    def _window_target_height(self, total_expand_delta: int) -> int:
        gui = self.owner.gui
        return min(gui.height() + total_expand_delta + 5, gui.maximumHeight(), self._available_screen_height())

    def _before_expand(self):
        gui = self.owner.gui
        gui.scroll_area.setVisible(True)

    def _after_expand(self):
        self.display.request_refresh(stick_to_bottom=True)

    def _after_collapse(self):
        self.display.hide_panel()


class TaskRepairActionController(QObject):
    """补漏页 owner：人工按钮与批次结束后的自动轮次共用同一缺口来源。"""

    DEFAULT_MAX_ROUNDS = 2

    def __init__(self, owner: "TaskProgressManager"):
        super().__init__()
        self.owner = owner
        self.button = None
        self._visible = None
        self._auto_queued = False
        self._auto_generation: int | None = None
        self._auto_rounds: dict[str, int] = {}
        self.max_auto_rounds = self.DEFAULT_MAX_ROUNDS

    def bind(self, button):
        self.button = button
        self._visible = None
        self.button.clicked.connect(self.submit_repairable_tasks)

    def bind_download_manager(self):
        """由 generation_bind 在 dl_mgr 建成后绑定；重复连接由 _auto_queued 合并。"""
        dl_mgr = self.download_manager()
        dl_mgr.all_jobs_finished.connect(self.on_all_jobs_finished)

    def download_manager(self):
        return self.owner.gui.dl_mgr

    def repair_candidate_entries(self) -> list[tuple[str, TaskProgressEntry]]:
        dl_mgr = self.download_manager()
        if dl_mgr is None:
            return []
        running_ids = dl_mgr.get_running_task_ids()
        return [
            (task_id, entry) for task_id, entry in self.owner._entries.items()
            if task_id not in running_ids and not entry.progress.completed
            and dl_mgr.can_resubmit(task_id)
        ]

    def gap_entries(self) -> list[tuple[str, TaskProgressEntry]]:
        """A 类（缺页）：未完成 ∧ 已有下载 ∧ 有缺口页。"""
        return [
            (task_id, entry) for task_id, entry in self.repair_candidate_entries()
            if entry.downloaded_page_numbers() and entry.missing_pages()
        ]

    def whole_failed_entries(self) -> list[tuple[str, TaskProgressEntry]]:
        """B 类（整 job 失败）：未完成 ∧ job_successful is False ∧ 零下载。与 A 互斥。"""
        return [
            (task_id, entry) for task_id, entry in self.repair_candidate_entries()
            if entry.progress.job_successful is False and not entry.downloaded_page_numbers()
        ]

    def repairable_task_ids(self) -> list[str]:
        return [task_id for task_id, _entry in self.repair_candidate_entries()]

    def sync(self):
        if self.button is None:
            return
        visible = bool(self.gap_entries() or self.whole_failed_entries())
        if visible == self._visible:
            return
        self._visible = visible
        self.button.setVisible(visible)
        self.button.setEnabled(visible)

    def submit_repairable_tasks(self):
        dl_mgr = self.download_manager()
        if dl_mgr is None:
            return
        for task_id, pages, page_count in self._gap_repairs(self.gap_entries()):
            dl_mgr.resubmit_download(task_id, download_pages=pages, page_name_count=page_count)
        for task_id, _entry in self.whole_failed_entries():
            dl_mgr.resubmit_download(task_id)
        self.owner.sync_progress_badge()
        self.owner.sync_toolbar_state()

    @staticmethod
    def _gap_repairs(entries) -> list[tuple[str, tuple[int, ...], int]]:
        repairs = []
        for task_id, entry in entries:
            if pages := entry.missing_pages():
                repairs.append((task_id, pages, entry.repair_page_count()))
        return repairs

    def note_task_submission(self, tasks_obj):
        """整本重下时重置该任务的自动回收轮次；补漏提交不重置。"""
        if getattr(tasks_obj, "download_pages", None):
            return
        self._auto_rounds.pop(tasks_obj.taskid, None)
        # 新批次边界：清闩锁以便本批次结束后可重新排队（不清已排定的 0ms 回调）
        self._auto_queued = False

    def on_all_jobs_finished(self):
        """仅在批次出现失败时推迟回收 —— 成功批次没有缺口，不必扫描条目。"""
        dl_mgr = self.download_manager()
        if not dl_mgr.batch_had_failures:
            return
        if self._auto_queued or self.max_auto_rounds <= 0:
            return
        self._auto_queued = True
        self._auto_generation = dl_mgr.binding_generation
        self.defer_auto_repair()

    def defer_auto_repair(self):
        # 测试 seam：单测 patch 本方法收集推迟，再手动调用 auto_repair_round()
        QTimer.singleShot(0, self.auto_repair_round)

    def auto_repair_round(self) -> list[tuple[str, tuple[int, ...], int]]:
        """批次结束后对仍有缺口页的任务自动重排一轮，返回本轮提交的 (task_id, pages, page_count)。"""
        self._auto_queued = False
        dl_mgr = self.download_manager()
        generation = self._auto_generation
        self._auto_generation = None
        if generation is not None and dl_mgr.binding_generation != generation:
            # 会话已销毁/重建：提交快照不再是本轮对象；仅作废由推迟触发的轮次
            self.owner.gui.log.warning("deferred auto-repair dropped, session generation changed")
            return []
        repairs = self._gap_repairs(self.repair_candidate_entries())
        due = [item for item in repairs if self._auto_rounds.get(item[0], 0) < self.max_auto_rounds]
        exhausted = [item[0] for item in repairs if self._auto_rounds.get(item[0], 0) >= self.max_auto_rounds]
        for task_id, pages, page_count in due:
            dl_mgr.resubmit_download(task_id, download_pages=pages, page_name_count=page_count)
            self._auto_rounds[task_id] = self._auto_rounds.get(task_id, 0) + 1
        if due:
            self._log_auto_repair(due, exhausted)
            self.owner.sync_progress_badge()
            self.owner.sync_toolbar_state()
        elif exhausted:
            # 到顶后不再重排，按钮即刻反映“还剩多少留给人工”
            self._log_auto_repair(due, exhausted)
            self.sync()
        return due

    def _log_auto_repair(self, due, exhausted):
        logger = self.owner.gui.log
        if due:
            detail = ", ".join(f"{task_id}:{len(pages)}p" for task_id, pages, _page_count in due)
            logger.info("auto-repair resubmitted missing pages for {} task(s): {}", len(due), detail)
        if exhausted:
            logger.info(
                "auto-repair round cap {} reached, {} task(s) left for manual repair: {}",
                self.max_auto_rounds, len(exhausted), ", ".join(exhausted),
            )


class _SectionHeaderClickFilter(QObject):
    def __init__(self, section: "_TaskPanelSection"):
        super().__init__(section.container)
        self.section = section

    def eventFilter(self, _obj, event):
        if event.type() == QEvent.MouseButtonPress and event.button() == Qt.LeftButton:
            self.section.toggle_collapsed()
            return True
        return False


class _TaskPanelSection:
    """分组态的单个站点分区：可点击折叠头栏（▾/▸ 站点名 (N)） + 独立 FlowLayout 容器。"""

    def __init__(self, parent: QWidget, title: str, *, on_toggle: typing.Callable[[], None] | None = None):
        self.title = title
        self.collapsed = False
        self._on_toggle = on_toggle
        self.container = QWidget(parent)
        layout = QVBoxLayout(self.container)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        self.header_bar = QFrame(self.container)
        self.header_bar.setObjectName("taskSectionHeaderBar")
        self.header_bar.setMinimumHeight(28)
        self.header_bar.setStyleSheet(
            "QFrame#taskSectionHeaderBar {"
            " background: rgba(128, 128, 128, 0.10);"
            " border: 1px solid rgba(128, 128, 128, 0.18);"
            " border-radius: 6px;"
            " }"
            " QFrame#taskSectionHeaderBar:hover {"
            " background: rgba(128, 128, 128, 0.18);"
            " border-color: rgba(128, 128, 128, 0.30);"
            " }"
            " QLabel#taskSectionCountBadge {"
            " padding: 1px 6px;"
            " border-radius: 9px;"
            " background: rgba(128, 128, 128, 0.18);"
            " }"
        )
        self.header_bar.setCursor(Qt.PointingHandCursor)
        header_row = QHBoxLayout(self.header_bar)
        header_row.setContentsMargins(10, 4, 10, 4)
        header_row.setSpacing(6)
        self.arrow_label = BodyLabel("▾", self.header_bar)
        self.arrow_label.setFixedWidth(14)
        self.arrow_label.setAlignment(Qt.AlignCenter)
        self.header = StrongBodyLabel(title, self.header_bar)
        self.count_label = CaptionLabel("(0)", self.header_bar)
        self.count_label.setObjectName("taskSectionCountBadge")
        header_row.addWidget(self.arrow_label)
        header_row.addWidget(self.header)
        header_row.addWidget(self.count_label)
        header_row.addStretch(1)
        layout.addWidget(self.header_bar)

        self._click_filter = _SectionHeaderClickFilter(self)
        for clickable in (self.header_bar, self.arrow_label, self.header, self.count_label):
            clickable.setCursor(Qt.PointingHandCursor)
            clickable.installEventFilter(self._click_filter)

        self.body = QWidget(self.container)
        self.flow_layout = FlowLayout(self.body)
        self.flow_layout.setContentsMargins(0, 0, 0, 0)
        self.flow_layout.setHorizontalSpacing(8)
        self.flow_layout.setVerticalSpacing(8)
        layout.addWidget(self.body)

    @property
    def summary_text(self) -> str:
        arrow = "▸" if self.collapsed else "▾"
        return f"{arrow} {self.header.text()} ({self.flow_layout.count()})"

    def header_height(self) -> int:
        return max(self.header.sizeHint().height(), self.header_bar.sizeHint().height())

    def sync_header_caption(self) -> None:
        self.arrow_label.setText("▸" if self.collapsed else "▾")
        self.count_label.setText(f"({self.flow_layout.count()})")

    def set_collapsed(self, collapsed: bool) -> None:
        self.collapsed = bool(collapsed)
        self.body.setVisible(not self.collapsed)
        self.sync_header_caption()
        if callable(self._on_toggle):
            self._on_toggle()

    def toggle_collapsed(self) -> bool:
        self.set_collapsed(not self.collapsed)
        return self.collapsed

    def add_view(self, view: QWidget):
        self.flow_layout.addWidget(view)
        self.sync_header_caption()


class TaskProgressManager:
    PANEL_MIN_HEIGHT = 130

    def __init__(self, gui):
        self.gui = gui
        self._entries: typing.Dict[str, TaskProgressEntry] = {}
        self._grouped = False
        self.sections: list[_TaskPanelSection] = []
        self.record_sql = SqlRecorder()
        self._cover_preloads_inflight: set[str] = set()
        self.expandBtn = None
        self.clearBtn = None
        self._dl_status_badge = None
        self.layout_ctrl = TaskPanelLayoutController(self)
        self.display_ctrl = TaskPanelDisplayController(self, self.layout_ctrl)
        self.animation_ctrl = ExpandPanelController(self, self.layout_ctrl, self.display_ctrl)
        self.repair_action = TaskRepairActionController(self)
        self._total_tasks = 0
        self._total_downloaded = 0
        self._completed_entries = 0
        self._toolbar_visible = None
        self._badge_state = None
        self._aggregate_percent = None

    @property
    def grouped(self) -> bool:
        return self._grouped

    @staticmethod
    def _site_display_name(source: str | None) -> str:
        from variables import SPIDERS, SPIDERS_LABELS
        source_str = str(source or "").strip()
        for site_index, spider_name in SPIDERS.items():
            if spider_name == source_str:
                return str(SPIDERS_LABELS.get(site_index) or source_str)
        return _task_panel_text("group_other")

    def _section_for(self, entry: TaskProgressEntry) -> _TaskPanelSection:
        title = self._site_display_name(getattr(entry.tasks_obj, "source", None))
        for section in self.sections:
            if section.header.text() == title:
                return section
        # 分区容器是 scroll_content 的直接子控件，几何由 section_geometry_targets 手动布置；
        # 不能挂进 scroll_content 既有 FlowLayout，否则分区会被当卡片横向流动。
        section = _TaskPanelSection(
            self.gui.scroll_content, title, on_toggle=self._on_section_toggled
        )
        section.container.hide()
        self.sections.append(section)
        return section

    def _on_section_toggled(self) -> None:
        self.display_ctrl.request_refresh()

    def set_all_sections_collapsed(self, collapsed: bool) -> None:
        for section in self.sections:
            section.collapsed = bool(collapsed)
            section.body.setVisible(not section.collapsed)
            section.sync_header_caption()
        self.display_ctrl.request_refresh()

    def set_grouped(self, grouped: bool) -> None:
        grouped = bool(grouped)
        if grouped == self._grouped and not self.sections and not self._entries:
            self._grouped = grouped
            return
        self._dispose_views(reset_view_ref=True)
        self._grouped = grouped
        for entry in self._entries.values():
            entry.mount()
        self.display_ctrl.request_refresh()

    def _reset_cached_state(self):
        self._total_tasks = 0
        self._total_downloaded = 0
        self._completed_entries = 0
        self._toolbar_visible = None
        self._badge_state = None
        self._aggregate_percent = None

    def sync_toolbar_state(self):
        visible = bool(self._entries)
        if visible != self._toolbar_visible:
            self._toolbar_visible = visible
            if self.expandBtn is not None:
                self.expandBtn.setVisible(visible)
            if self.clearBtn is not None:
                self.clearBtn.setVisible(visible)
        self.repair_action.sync()

    def _dispose_views(self, reset_view_ref: bool = False):
        layout = getattr(self.gui, "flow_layout", None)
        if layout is not None:
            while layout.count():
                layout.takeAt(0)
        for section in self.sections:
            while section.flow_layout.count():
                section.flow_layout.takeAt(0)
            section.container.hide()
            section.container.deleteLater()
        self.sections = []
        for entry in self._entries.values():
            entry.dispose_view(reset_view_ref=reset_view_ref)

    def _on_clear_btn_clicked(self):
        accept_btn = PrimaryToolButton(FIF.ACCEPT)
        tip = CustomTeachingTip.create(
            [accept_btn], target=self.gui.clearBtn, parent=self.gui.clearBtn,
            content=t("清空任务列表"), tailPosition=TeachingTipTailPosition.RIGHT,
        )
        accept_btn.clicked.connect(self.zero_task_state)
        accept_btn.clicked.connect(tip.close)

    def drop_entry(self, task_id: str):
        def _unregister_entry(entry: TaskProgressEntry):
            self._total_tasks -= entry.progress.tasks_count
            self._total_downloaded -= entry.progress.downloaded
            if entry.progress.completed:
                self._completed_entries -= 1

        entry = self._entries.pop(task_id, None)
        if entry is None:
            return
        self._cover_preloads_inflight.discard(task_id)
        _unregister_entry(entry)
        if entry.view is not None:
            if self._grouped:
                for section in self.sections:
                    if section.flow_layout.indexOf(entry.view) != -1:
                        section.flow_layout.removeWidget(entry.view)
                        section.sync_header_caption()
                        break
            else:
                self.gui.flow_layout.removeWidget(entry.view)
        entry.dispose_view(reset_view_ref=True)

    def drop_entries(self, task_ids: list[str]):
        for task_id in task_ids:
            self.drop_entry(task_id)

    def sync_progress_badge(self):
        if self._dl_status_badge is None:
            return
        total = len(self._entries)
        if total == 0:
            self._badge_state = None
            self._dl_status_badge.hide()
            return
        badge_state = (self._completed_entries, total)
        if badge_state == self._badge_state:
            return
        self._badge_state = badge_state
        self._dl_status_badge.update_progress(*badge_state)
        self._dl_status_badge.show()

    def schedule_cover_preload(self, entry: TaskProgressEntry):
        tasks_obj = entry.tasks_obj
        if (
            not tasks_obj.cover_url
            or tasks_obj.cover_bytes
            or entry.cover_path()
            or entry.taskid in self._cover_preloads_inflight
        ):
            return
        preview_mgr = self.gui.preview_mgr
        browser_headers = preview_mgr.gui_site_runtime.build_cover_headers(tasks_obj)
        worker = preview_mgr.worker
        self._cover_preloads_inflight.add(entry.taskid)
        worker.enqueue('cover', entry.taskid, tasks_obj, browser_headers)

    def init_native_panel(self):
        self._dispose_views()
        if self._dl_status_badge is not None:
            self._dl_status_badge.hide()
            self._dl_status_badge.badge.deleteLater()
            self._dl_status_badge = None
        self.animation_ctrl.cleanup()
        self.display_ctrl.cleanup()

        self._entries.clear()
        self._reset_cached_state()

        self.expandBtn = self.gui.expandBtn
        self.clearBtn = self.gui.clearBtn
        self.expandBtn.clicked.connect(self.animation_ctrl.on_expand_clicked)
        self.clearBtn.clicked.connect(self._on_clear_btn_clicked)

        self._dl_status_badge = DlStatusBadge(self.gui, target=self.expandBtn)
        self._dl_status_badge.hide()
        self.display_ctrl.bind()
        self.animation_ctrl.bind(self.expandBtn)
        self.repair_action.bind(self.gui.repairBtn)
        self._bind_group_toggle()
        self.sync_toolbar_state()

    def _bind_group_toggle(self):
        initial = bool(cgs_cfg.TaskPanelGroupBySite.value)
        if initial != self._grouped:
            self.set_grouped(initial)
        conf_dia = getattr(self.gui, "conf_dia", None)
        btn = getattr(conf_dia, "groupBySiteBtn", None) if conf_dia is not None else None
        if btn is not None:
            with QSignalBlocker(btn):
                btn.setChecked(initial)

    def handle_backoff(self, task_id: str, event):
        entry = self._entries.get(task_id)
        if entry is None:
            return
        if event.phase == "start":
            entry.progress.apply_backoff(
                wait_sec=event.wait_sec,
                reason=event.reason,
                attempt=event.attempt,
                max_attempts=event.max_attempts,
            )
        else:
            entry.progress.clear_backoff()
        if entry.view is not None:
            entry.view.refresh_state_badge()

    def handle(self, task: typing.Union[TasksObj, TaskObj], is_new: bool = False):
        def _register_entry(entry: TaskProgressEntry):
            self._total_tasks += entry.progress.tasks_count
            self._total_downloaded += entry.progress.downloaded
            if entry.progress.completed:
                self._completed_entries += 1

        def _unregister_entry(entry: TaskProgressEntry):
            self._total_tasks -= entry.progress.tasks_count
            self._total_downloaded -= entry.progress.downloaded
            if entry.progress.completed:
                self._completed_entries -= 1

        if isinstance(task, TasksObj):
            self.repair_action.note_task_submission(task)
            entry = self._entries.get(task.taskid)
            if entry is None:
                entry = TaskProgressEntry(self, task)
                self._entries[task.taskid] = entry
                _register_entry(entry)
                entry.mount()
                browser = getattr(self.gui, "BrowserWindow", None)
                if browser is not None and browser.isVisible():
                    browser.show_task_added_toast(task.display_title)
                self.sync_toolbar_state()
                self.sync_progress_badge()
                self.display_ctrl.request_refresh(stick_to_bottom=True)
                return
            _unregister_entry(entry)
            entry.replace_tasks_obj(task)
            if is_new:
                entry.progress.reset_for_resubmit()
                if entry.view is not None:
                    entry.view.refresh_state_badge()
            _register_entry(entry)
            self.sync_progress_badge()
            self.display_ctrl.request_refresh()
            return

        if isinstance(task, TaskObj):
            entry = self._entries.get(task.taskid)
            if entry is None:
                print(f"{task.taskid}: {task.page}")
                return
            was_completed = entry.progress.completed
            before_downloaded = entry.progress.downloaded
            layout_changed = entry.apply_task(task)
            self._total_downloaded += entry.progress.downloaded - before_downloaded
            if not was_completed and entry.progress.completed:
                self._completed_entries += 1
                self.sync_progress_badge()
            if layout_changed:
                self.display_ctrl.request_refresh()
            aggregate = int(self._total_downloaded * 100 / self._total_tasks) if self._total_tasks else 0
            if aggregate != self._aggregate_percent:
                self._aggregate_percent = aggregate
                self.gui.processbar_load(aggregate)

    def handle_job_finished(self, task_id: str, *, success: bool, error: str | None = None):
        entry = self._entries.get(task_id)
        if entry is None:
            return
        entry.progress.clear_backoff()
        was_completed = entry.progress.completed
        changed = entry.record_job_result(success=success, error=error, retryable=self.gui.dl_mgr.can_resubmit(task_id))
        if was_completed and not entry.progress.completed:
            self._completed_entries -= 1
            self.sync_progress_badge()
        elif not was_completed and entry.progress.completed:
            self._completed_entries += 1
            self.sync_progress_badge()
        if changed:
            entry.refresh_view()
            self.display_ctrl.request_refresh()

    def on_cover_preload_success(self, generation: int, task_id: str, data: bytes):
        self._cover_preloads_inflight.discard(task_id)
        if generation != self.gui.preview_mgr._generation:
            return
        entry = self._entries.get(task_id)
        if entry is not None:
            entry.on_cover_preload_success(data)

    def on_cover_preload_error(self, generation: int, task_id: str, error: str):
        self._cover_preloads_inflight.discard(task_id)
        if generation != self.gui.preview_mgr._generation:
            return
        # Cover preload is best-effort UI decoration; never treat as crawl failure.
        cover_url = ""
        entry = self._entries.get(task_id)
        if entry is not None:
            cover_url = str(getattr(entry.tasks_obj, "cover_url", "") or "")
        self.gui.log.warning(
            "task cover preload skipped task_id={} cover_url={} detail={}",
            task_id, cover_url or "-",
            (error or "").strip().splitlines()[0] if error else "unknown",
        )

    def zero_task_state(self):
        completed_task_ids = [task_id for task_id, entry in self._entries.items() if entry.progress.completed]
        self.drop_entries(completed_task_ids)
        self._dispose_views()
        self._entries.clear()
        self._cover_preloads_inflight.clear()
        self._reset_cached_state()
        dl_mgr = getattr(self.gui, "dl_mgr", None)
        clear_fn = getattr(dl_mgr, "clear_cleared_panel_jobs", None) if dl_mgr is not None else None
        if callable(clear_fn):
            clear_fn()
        if self._dl_status_badge is not None:
            self._dl_status_badge.hide()
        self.sync_toolbar_state()
        self.animation_ctrl.stop_and_reset()
        self.display_ctrl.reset()
        self.display_ctrl.hide_panel()
        if self.expandBtn and self.expandBtn.expanded:
            self.expandBtn.expanded = False
            self.expandBtn._anim_ctrl.rotate_to(0.0)
        gc.collect()
        self.gui.progressBar.setValue(0)

    @property
    def unfinished_tasks(self):
        task_ids = list(self._entries.keys())
        downloaded_taskids = self.record_sql.batch_check_dupe(task_ids)
        un_taskids = set(task_ids) - set(downloaded_taskids)
        return [self._entries[taskid].tasks_obj for taskid in un_taskids]

    def close(self):
        self.animation_ctrl.cleanup()
        self.display_ctrl.cleanup()
        self._dispose_views(reset_view_ref=True)
        self._entries.clear()
        self._cover_preloads_inflight.clear()
        self._reset_cached_state()
        if self._dl_status_badge is not None:
            self._dl_status_badge.hide()
            self._dl_status_badge.badge.deleteLater()
            self._dl_status_badge = None
        record_sql = self.record_sql
        self.record_sql = None
        if record_sql is not None:
            record_sql.close()
