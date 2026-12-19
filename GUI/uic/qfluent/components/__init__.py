#!/usr/bin/python
# -*- coding: utf-8 -*-
"""qfluent 自定义组件导出面。

首屏（P1）能不用到的一律走 `_lazy`：模块属性访问时才真正导入子模块，
既保住 `from GUI.uic.qfluent.components import X` 与
`from .components import *`（`GUI/uic/qfluent/__init__.py` 依赖它取
`CustomFlyout` / `CustomInfoBar` / `CgsIcon` / `CustomSplashScreen`）两套语义，
又不在冷启动导入风暴里白读盘。

注意：`__all__` 只登记**已经导入**的名字。PEP 562 的 `__getattr__` 会被
`from module import *` 逐名 getattr 触发，把延迟名写进 `__all__` 等于当场
把它们全部导入，延迟机制就失效了。因此延迟名不进 `__all__`。
"""
from .splash_screen import *
from .text_componet import *
from .icons import *
from .flyout_kit import *
from .cust import *

# 非首屏重组件（badge / busy_ring 只被工具页、工作区、webdav 设置等 P3/P4 路径使用）
# 与既有 UpdaterMessageBox 一起延迟到属性访问时再导入。
_lazy = {
    # updater exports UpdaterMessageBox — deferred to avoid pulling in
    # all GUI.manager + deploy.update at import time.
    'UpdaterMessageBox': '.updater',
    # badge.py → GUI.core.theme/anim（首屏由 GUI.gui/gui.py 自己导入，这里不抢先）
    'ClickableIconInfoBadge': '.badge',
    'CustomBadge': '.badge',
    'CountBadge': '.badge',
    'DlStatusBadge': '.badge',
    # busy_ring.py → qfluentwidgets ProgressRing，只有 webdav/工具页要
    'BusyRingHost': '.busy_ring',
    'DualBusyRingHost': '.busy_ring',
    # shortcut_cheatsheet.py → 仅在用户按 ? / Ctrl+/ 时按需加载
    'ShortcutCheatsheetDialog': '.shortcut_cheatsheet',
    # cgs_8bit_tool_button.py → 主窗 toolBtn 8-bit 动态入口按钮
    'Cgs8BitToolButton': '.cgs_8bit_tool_button',
}


def __getattr__(name):
    module_name = _lazy.get(name)
    if module_name is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    from importlib import import_module

    module = import_module(module_name, __name__)
    value = getattr(module, name)
    globals()[name] = value
    return value


def __dir__():
    return sorted(set(globals()) | set(_lazy))
