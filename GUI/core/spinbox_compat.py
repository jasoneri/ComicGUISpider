"""qfw SpinBox 在 PySide6 6.11.3+ 下 lineEdit 塌缩成 1px 的兼容层。

根因：qfluentwidgets `SpinBoxBase.__init__` 调 `setButtonSymbols(NoButtons)`，该版本
Qt 据此把 lineEdit 算成 1px。修法两步，缺一不可：
  1. 构造后改回 `UpDownArrows` —— 解塌缩（1px -> 186px）
  2. 通过 qfw `setCustomStyleSheet` 在每个 SpinBox 实例上压掉 Qt 原生箭头 —— 既随
     qfw 主题切换持久生效，又避免 `app.setStyleSheet()` 把 `QFusionStyle` 包进
     `QStyleSheetStyle` 导致全局非 qfw 控件调色板在日夜切换时冻结。

解耦：上游（PySide6 修 NoButtons 布局，或 qfw 不再用 NoButtons）修好后本模块自动短路，
届时删本文件与 3 处 `install_spinbox_compat` 调用即可，无其他残留。
"""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QSpinBox
from qfluentwidgets.common.style_sheet import setCustomStyleSheet
from qfluentwidgets.components.widgets.spin_box import CompactSpinBoxBase, SpinBox, SpinBoxBase


_MARKER = "/* cgs-spinbox-compat */"
_HIDE_NATIVE_SPIN_BUTTONS = _MARKER + """
QSpinBox::up-button, QSpinBox::down-button,
QAbstractSpinBox::up-button, QAbstractSpinBox::down-button {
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


def _sync_line_edit_margins(spin, symbol_visible: bool = True):
    le = spin.lineEdit()
    if le is None:
        return
    right = (26 if isinstance(spin, CompactSpinBoxBase) else 74) if symbol_visible else 8
    le.setTextMargins(8, 0, right, 0)
    le.setAlignment(Qt.AlignVCenter | Qt.AlignLeft)


def install_spinbox_compat(app):
    del app
    if not _patch_needed():
        return

    original_init = SpinBoxBase.__init__
    if not getattr(original_init, "_cgs_native_symbols", False):
        def init_with_native_symbols(self, parent=None):
            original_init(self, parent=parent)
            self.setButtonSymbols(QSpinBox.UpDownArrows)
            setCustomStyleSheet(self, _HIDE_NATIVE_SPIN_BUTTONS, _HIDE_NATIVE_SPIN_BUTTONS)
            _sync_line_edit_margins(self, True)

        init_with_native_symbols._cgs_native_symbols = True
        SpinBoxBase.__init__ = init_with_native_symbols

    original_set_symbol_visible = SpinBoxBase.setSymbolVisible
    if not getattr(original_set_symbol_visible, "_cgs_native_symbols", False):
        def set_symbol_visible_with_margins(self, isVisible: bool):
            original_set_symbol_visible(self, isVisible)
            _sync_line_edit_margins(self, bool(isVisible))

        set_symbol_visible_with_margins._cgs_native_symbols = True
        SpinBoxBase.setSymbolVisible = set_symbol_visible_with_margins
