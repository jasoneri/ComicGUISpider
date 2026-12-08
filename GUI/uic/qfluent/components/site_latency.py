# -*- coding: utf-8 -*-
from __future__ import annotations

import threading
from typing import Callable

from PySide6.QtCore import QObject, QSignalBlocker, Qt, Signal
from PySide6.QtGui import QColor
from qfluentwidgets import BodyLabel, FluentIcon as FIF, TeachingTipTailPosition, TogglePushButton, ToolButton
from shiboken6 import isValid

from GUI.uic.qfluent.components.flyout_kit import CustomTeachingTip
from utils import conf
from utils.config.qc import cgs_cfg
from utils.site_latency import LatencyResult, build_proxy_url, probe_site_latency, resolve_site_probe_url
from variables import SPIDERS

_STATE_ICON_COLORS = {
    "ok": "#22c55e",
    "warn": "#f59e0b",
    "bad": "#ef4444",
}


class _ProbeRelay(QObject):
    finished = Signal(int, object)


class SiteLatencyCapsule(ToolButton):
    proxyModeChanged = Signal(bool)

    def __init__(
        self,
        gui=None,
        parent=None,
        *,
        probe_fn: Callable[..., LatencyResult] | None = None,
        on_proxy_changed: Callable[[bool], None] | None = None,
    ):
        super().__init__(parent or gui)
        self.gui = gui
        self._probe_fn = probe_fn or probe_site_latency
        self._on_proxy_changed = on_proxy_changed
        self._generation = 0
        self._site_index = 0
        self._gui_site_runtime = None
        self._last_result: LatencyResult | None = None
        self._state = "probing"
        self._last_proxy_entries: list[str] = []
        self._tip = None
        self._tip_status_label = None
        self._tip_seq = 0

        self.setObjectName("siteLatencyCapsule")
        self.setCursor(Qt.PointingHandCursor)
        self.setFixedSize(38, 38)
        self.setVisible(False)
        self._apply_state_icon()

        self._relay = _ProbeRelay()
        self._relay.finished.connect(self._on_probe_finished, Qt.QueuedConnection)
        self.clicked.connect(self._open_menu)
        self._alive_box = [True]

        def _on_destroyed(*_args, box=self._alive_box):
            box[0] = False

        self.destroyed.connect(_on_destroyed)

    @property
    def last_result(self) -> LatencyResult | None:
        return self._last_result

    def _apply_state_icon(self) -> None:
        color_hex = _STATE_ICON_COLORS.get(self._state)
        if color_hex is None:
            self.setIcon(FIF.SYNC)
        else:
            self.setIcon(FIF.WIFI.icon(color=QColor(color_hex)))

    def status_summary_text(self) -> str:
        is_en = conf.lang == "en_US"
        if self._state == "probing" or self._last_result is None:
            return "Probing…" if is_en else "测速中…"
        result = self._last_result
        if result.status == "bad" and (result.latency_ms is None or result.loss_rate >= 1.0):
            if result.error in ("", "timeout"):
                return "Timeout" if is_en else "超时"
            return "Unreachable" if is_en else "不可达"
        if result.latency_ms is not None:
            return f"{result.latency_ms}ms"
        return "Timeout" if is_en else "超时"

    def _sync_tip_status_label(self) -> None:
        lbl = self._tip_status_label
        if lbl is not None and isValid(lbl):
            lbl.setText(self.status_summary_text())

    def _close_tip(self) -> None:
        tip = self._tip
        self._tip = None
        self._tip_status_label = None
        if tip is not None and isValid(tip):
            tip.close()

    def _on_tip_destroyed(self, seq: int) -> None:
        if self._tip_seq == seq:
            self._tip = None
            self._tip_status_label = None

    def clear_site(self) -> None:
        self._generation += 1
        self._site_index = 0
        self._gui_site_runtime = None
        self._last_result = None
        self._state = "probing"
        self._close_tip()
        self.setVisible(False)

    def probe_site(self, site_index: int, *, gui_site_runtime=None) -> None:
        idx = int(site_index or 0)
        if idx <= 0 or idx not in SPIDERS:
            self.clear_site()
            return
        self._generation += 1
        gen = self._generation
        self._site_index = idx
        self._gui_site_runtime = gui_site_runtime
        self._state = "probing"
        self._apply_state_icon()
        self._sync_tip_status_label()
        self.setVisible(True)

        url = resolve_site_probe_url(idx, gui_site_runtime=gui_site_runtime)
        proxy = build_proxy_url(conf.proxies)

        alive_box = self._alive_box
        relay = self._relay

        def _worker():
            try:
                result = self._probe_fn(idx, url, proxy=proxy)
            except Exception as exc:
                result = LatencyResult(
                    site_index=idx, target_url=url, status="bad",
                    latency_ms=None, via_proxy=bool(proxy), error=type(exc).__name__,
                )
            if alive_box[0]:
                relay.finished.emit(gen, result)

        threading.Thread(target=_worker, daemon=True, name=f"site-latency-{idx}").start()

    def _on_probe_finished(self, generation: int, result: LatencyResult) -> None:
        if not isValid(self):
            return
        if generation != self._generation or self._site_index <= 0:
            return
        self._last_result = result
        self._state = result.status if result.status in ("ok", "warn", "bad") else "bad"
        self._apply_state_icon()
        self._sync_tip_status_label()

    def retest(self) -> None:
        if self._site_index > 0:
            self.probe_site(self._site_index, gui_site_runtime=self._gui_site_runtime)

    def toggle_proxy_mode(self) -> bool:
        current = list(conf.proxies or [])
        if current:
            self._last_proxy_entries = list(current)
            conf.update(proxies=None)
            enabled = False
        else:
            candidates = list(self._last_proxy_entries) or list(cgs_cfg.proxyHistory.value or [])
            candidates = [str(item).strip() for item in candidates if str(item).strip()]
            if candidates:
                conf.update(proxies=[candidates[0]])
                enabled = True
            else:
                if self.gui is not None:
                    self.gui.ensure_conf_dialog().show_self()
                return False
        conf_dia = self.gui.conf_dia if self.gui is not None else None
        if conf_dia is not None:
            proxies_edit = conf_dia.proxiesEdit
            if proxies_edit is not None and (not isinstance(proxies_edit, QObject) or isValid(proxies_edit)):
                text = conf_dia.transfer_to_gui(conf.proxies or "")
                proxies_edit.setText(text)
        self.proxyModeChanged.emit(enabled)
        if callable(self._on_proxy_changed):
            self._on_proxy_changed(enabled)
        self.retest()
        return enabled

    def _open_menu(self) -> None:
        self._close_tip()
        is_en = conf.lang == "en_US"
        tip_parent = self.gui if self.gui is not None else self.window()

        status_lbl = BodyLabel(self.status_summary_text(), tip_parent)
        status_lbl.setMinimumWidth(72)

        retest_btn = ToolButton(FIF.SYNC, tip_parent)
        retest_btn.setObjectName("latencyRetestBtn")
        retest_btn.clicked.connect(self.retest)

        proxy_btn = TogglePushButton(FIF.GLOBE, "Proxy" if is_en else "开启代理", tip_parent)
        proxy_btn.setObjectName("latencyProxyToggleBtn")
        proxy_btn.setChecked(bool(conf.proxies))

        def _on_proxy_toggled(checked: bool, btn=proxy_btn) -> None:
            enabled = self.toggle_proxy_mode()
            if checked and not bool(conf.proxies):
                with QSignalBlocker(btn):
                    btn.setChecked(False)
            elif bool(enabled) != bool(btn.isChecked()):
                with QSignalBlocker(btn):
                    btn.setChecked(bool(enabled))

        proxy_btn.toggled.connect(_on_proxy_toggled)

        dedup_btn = TogglePushButton(FIF.FILTER, "Dedup" if is_en else "去重过滤", tip_parent)
        dedup_btn.setObjectName("latencyDedupToggleBtn")
        dedup_btn.setChecked(bool(conf.isDeduplicate))

        def _on_dedup_toggled(checked: bool) -> None:
            conf.update(isDeduplicate=bool(checked))
            if self.gui is not None:
                self.gui._on_conf_saved_sync()
                conf_dia = self.gui.conf_dia
                if conf_dia is not None:
                    with QSignalBlocker(conf_dia.isDeduplicate):
                        conf_dia.isDeduplicate.setChecked(bool(checked))

        dedup_btn.toggled.connect(_on_dedup_toggled)

        self._tip_seq += 1
        seq = self._tip_seq
        tip = CustomTeachingTip.create(
            [status_lbl, retest_btn, proxy_btn, dedup_btn],
            target=self,
            parent=tip_parent,
            tailPosition=TeachingTipTailPosition.TOP,
        )
        self._tip = tip
        self._tip_status_label = status_lbl
        tip.destroyed.connect(lambda *_a, s=seq: self._on_tip_destroyed(s))
