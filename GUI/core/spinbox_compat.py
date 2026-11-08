"""qfw SpinBox 在 PySide6 6.11.3+ 下 lineEdit 塌缩成 1px 的兼容层。

根因：qfluentwidgets `SpinBoxBase.__init__` 调 `setButtonSymbols(NoButtons)`，该版本
Qt 据此把 lineEdit 算成 1px。修法两步，缺一不可：
  1. 构造后改回 `UpDownArrows` —— 解塌缩（1px -> 186px）
  2. app 级 QSS 压掉随之出现的 Qt 原生箭头 —— 否则与 qfw 自绘 SpinButton 重叠（186px -> 200px）
第 2 步只能用 app 级：实例级 QSS 会被 qfw 主题切换重设冲掉。

解耦：上游（PySide6 修 NoButtons 布局，或 qfw 不再用 NoButtons）修好后本模块自动短路，
届时删本文件与 3 处 `install_spinbox_compat` 调用即可，无其他残留。
"""
from PySide6.QtWidgets import QSpinBox
from qfluentwidgets.components.widgets.spin_box import SpinBox, SpinBoxBase


_MARKER = "/* cgs-spinbox-compat */"
_HIDE_NATIVE_SPIN_BUTTONS = _MARKER + """
QSpinBox::up-button, QSpinBox::down-button {
    width: 0px; height: 0px; border: none; background: transparent;
}
"""


def _patch_needed() -> bool:
    """探测上游默认值是否仍会塌缩；已修则整层修补不再安装（也保证重复调用幂等）。"""
    probe = SpinBox()
    try:
        return probe.buttonSymbols() == QSpinBox.NoButtons
    finally:
        probe.deleteLater()


def install_spinbox_compat(app):
    if not _patch_needed():
        return
    if _MARKER not in app.styleSheet():
        app.setStyleSheet(app.styleSheet() + "\n" + _HIDE_NATIVE_SPIN_BUTTONS)

    original_init = SpinBoxBase.__init__
    if getattr(original_init, "_cgs_native_symbols", False):
        return

    def init_with_native_symbols(self, parent=None):
        original_init(self, parent=parent)
        self.setButtonSymbols(QSpinBox.UpDownArrows)

    init_with_native_symbols._cgs_native_symbols = True
    SpinBoxBase.__init__ = init_with_native_symbols
