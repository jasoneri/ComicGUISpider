# -*- coding: utf-8 -*-
"""Compact Bento surface switch tile with GSAP-inspired spring micro-interactions.

Harmonizes ConfDialog's expanded boolean toggles with Row 1's 32px Fluent 2
ComboBox cards while preserving 100% of qfluentwidgets.SwitchButton's API and
isinstance(..., SwitchButton) / isinstance(..., Indicator) contracts.
"""
from __future__ import annotations

from PySide6.QtCore import (
    QEasingCurve,
    QEvent,
    QPropertyAnimation,
    QRectF,
    QSize,
    Qt,
    Property,
)
from PySide6.QtGui import QColor, QFont, QKeyEvent, QMouseEvent, QPainter, QPalette, QPen
from PySide6.QtWidgets import QSizePolicy, QWidget
from qfluentwidgets import ThemeColor, isDarkTheme, qconfig
from qfluentwidgets.common.font import setFont
from qfluentwidgets.common.style_sheet import styleSheetManager
from qfluentwidgets.components.widgets.switch_button import (
    Indicator,
    IndicatorPosition,
    SwitchButton,
)


def _clamp(value: float, lo: float, hi: float) -> float:
    return lo if value < lo else (hi if value > hi else value)


def _lerp(a: float, b: float, t: float) -> float:
    t = _clamp(float(t), 0.0, 1.0)
    return a + (b - a) * t


def _lerp_color(c0: QColor, c1: QColor, t: float) -> QColor:
    t = _clamp(float(t), 0.0, 1.0)
    return QColor(
        round(_lerp(c0.red(), c1.red(), t)),
        round(_lerp(c0.green(), c1.green(), t)),
        round(_lerp(c0.blue(), c1.blue(), t)),
        round(_lerp(c0.alpha(), c1.alpha(), t)),
    )


def _blend_rgb(base: QColor, target: QColor, ratio: float, alpha: int = 255) -> QColor:
    r = _clamp(float(ratio), 0.0, 1.0)
    return QColor(
        round(_lerp(base.red(), target.red(), r)),
        round(_lerp(base.green(), target.green(), r)),
        round(_lerp(base.blue(), target.blue(), r)),
        int(_clamp(alpha, 0, 255)),
    )


def _composite_over(fg: QColor, bg: QColor) -> QColor:
    """Exact Porter-Duff source-over compositing into a single QColor."""
    af = fg.alpha() / 255.0
    ab = bg.alpha() / 255.0
    a_out = af + ab * (1.0 - af)
    if a_out <= 1e-6:
        return QColor(0, 0, 0, 0)
    r = (fg.red() * af + bg.red() * ab * (1.0 - af)) / a_out
    g = (fg.green() * af + bg.green() * ab * (1.0 - af)) / a_out
    b = (fg.blue() * af + bg.blue() * ab * (1.0 - af)) / a_out
    return QColor(
        round(_clamp(r, 0.0, 255.0)),
        round(_clamp(g, 0.0, 255.0)),
        round(_clamp(b, 0.0, 255.0)),
        round(_clamp(a_out * 255.0, 0.0, 255.0)),
    )


class SpringIndicator(Indicator):
    """34x18 pill switch indicator with GSAP back.out travel & press pill morph."""

    TRACK_W = 34
    TRACK_H = 18
    THUMB_D = 12.0
    PRESS_THUMB_W = 15.5
    INSET = 3.0
    OFF_X = 3.0
    ON_X = 19.0  # 34 - 3 - 12

    SLIDE_DURATION_MS = 220
    SLIDE_OVERSHOOT = 1.35
    PRESS_IN_MS = 110
    PRESS_OUT_MS = 160
    COLOR_DURATION_MS = 180

    _DARK_SLATE_ANCHOR = QColor("#1E293B")
    _LIGHT_OFF_THUMB = QColor("#64748B")
    _LIGHT_OFF_THUMB_HOVER = QColor("#475569")
    _PURE_WHITE = QColor("#FFFFFF")

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent=parent)
        styleSheetManager.deregister(self)
        self.setStyleSheet("")
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedSize(self.TRACK_W, self.TRACK_H)

        self._sliderX = float(self.OFF_X)
        self._thumbWidth = float(self.THUMB_D)
        self._colorProgress = 0.0

        old_slide = getattr(self, "slideAni", None)
        if old_slide is not None:
            old_slide.stop()
            old_slide.deleteLater()

        self.slideAni = QPropertyAnimation(self, b"sliderX", self)
        self.slideAni.setDuration(self.SLIDE_DURATION_MS)
        slide_curve = QEasingCurve(QEasingCurve.Type.OutBack)
        slide_curve.setOvershoot(self.SLIDE_OVERSHOOT)
        self.slideAni.setEasingCurve(slide_curve)

        self.thumbWidthAni = QPropertyAnimation(self, b"thumbWidth", self)
        self.thumbWidthAni.setDuration(self.PRESS_IN_MS)
        self.thumbWidthAni.setEasingCurve(QEasingCurve.Type.OutCubic)

        self.colorAni = QPropertyAnimation(self, b"colorProgress", self)
        self.colorAni.setDuration(self.COLOR_DURATION_MS)
        self.colorAni.setEasingCurve(QEasingCurve.Type.OutCubic)

        self.destroyed.connect(self._cleanup_animations)

    def _cleanup_animations(self, *_args) -> None:
        for attr in ("slideAni", "thumbWidthAni", "colorAni"):
            ani = getattr(self, attr, None)
            if ani is not None:
                ani.stop()

    def snap_to_state(self, checked: bool | None = None) -> None:
        state = self.isChecked() if checked is None else bool(checked)
        self.slideAni.stop()
        self.colorAni.stop()
        self.thumbWidthAni.stop()
        self._sliderX = self.ON_X if state else self.OFF_X
        self._colorProgress = 1.0 if state else 0.0
        self._thumbWidth = self.THUMB_D
        self.update()

    def _toggleSlider(self) -> None:
        checked = self.isChecked()
        target_x = self.ON_X if checked else self.OFF_X
        target_c = 1.0 if checked else 0.0

        parent = self.parentWidget()
        hydrating_hidden = (
            not self.isVisible()
            and parent is not None
            and parent.signalsBlocked()
        )
        if hydrating_hidden or not self.isEnabled():
            self.slideAni.stop()
            self.colorAni.stop()
            self._sliderX = target_x
            self._colorProgress = target_c
            self.update()
            return

        self.slideAni.stop()
        self.slideAni.setStartValue(float(self._sliderX))
        self.slideAni.setEndValue(target_x)
        self.slideAni.start()

        self.colorAni.stop()
        self.colorAni.setStartValue(float(self._colorProgress))
        self.colorAni.setEndValue(target_c)
        self.colorAni.start()

    def _animate_thumb_press(self, pressed: bool) -> None:
        if not self.isEnabled():
            self.thumbWidthAni.stop()
            self._thumbWidth = self.THUMB_D
            return
        self.thumbWidthAni.stop()
        self.thumbWidthAni.setStartValue(float(self._thumbWidth))
        if pressed:
            self.thumbWidthAni.setDuration(self.PRESS_IN_MS)
            self.thumbWidthAni.setEasingCurve(QEasingCurve.Type.OutCubic)
            self.thumbWidthAni.setEndValue(self.PRESS_THUMB_W)
        else:
            self.thumbWidthAni.setDuration(self.PRESS_OUT_MS)
            release_curve = QEasingCurve(QEasingCurve.Type.OutBack)
            release_curve.setOvershoot(1.25)
            self.thumbWidthAni.setEasingCurve(release_curve)
            self.thumbWidthAni.setEndValue(self.THUMB_D)
        self.thumbWidthAni.start()

    def setDown(self, isDown: bool) -> None:
        was_pressed = bool(getattr(self, "isPressed", False))
        is_down = bool(isDown)
        self.isPressed = is_down
        super().setDown(is_down)
        if was_pressed != is_down:
            self._animate_thumb_press(is_down)
            parent = self.parentWidget()
            if parent is not None:
                parent.update()
        self.update()

    def mousePressEvent(self, e: QMouseEvent) -> None:
        if e.button() == Qt.MouseButton.LeftButton and self.isEnabled():
            was_pressed = bool(getattr(self, "isPressed", False))
            super().mousePressEvent(e)
            self.isPressed = True
            if not was_pressed:
                self._animate_thumb_press(True)
                parent = self.parentWidget()
                if parent is not None:
                    parent.update()
            e.accept()
            return
        super().mousePressEvent(e)

    def mouseReleaseEvent(self, e: QMouseEvent) -> None:
        if e.button() == Qt.MouseButton.LeftButton:
            was_pressed = bool(getattr(self, "isPressed", False))
            super().mouseReleaseEvent(e)
            self.isPressed = False
            if was_pressed:
                self._animate_thumb_press(False)
                parent = self.parentWidget()
                if parent is not None:
                    parent.update()
            e.accept()
            return
        super().mouseReleaseEvent(e)

    def leaveEvent(self, e: QEvent) -> None:
        parent = self.parentWidget()
        if isinstance(parent, CompactSwitchTile) and parent._is_hovered:
            # Cursor moved from indicator back onto parent tile: stay unified hovered.
            self.isHover = True
            self.update()
            return
        super().leaveEvent(e)

    def _resolved_accent(self, dark: bool) -> QColor:
        custom = self.darkCheckedColor if dark else self.lightCheckedColor
        if custom.isValid():
            return QColor(custom)
        cfg_color = QColor(qconfig.themeColor.value)
        if dark:
            # In dark mode, ThemeColor.PRIMARY boosts #009faa to neon #29f1ff (meant for
            # black text/dots). Anchor to qconfig.themeColor.value (#009faa) nudged slightly
            # toward DARK_3 (#24a9b3) & slate so the crisp #FFFFFF thumb exceeds 3:1 contrast.
            toned = _blend_rgb(cfg_color, QColor(ThemeColor.DARK_3.color()), 0.28)
            return _blend_rgb(toned, self._DARK_SLATE_ANCHOR, 0.08)
        return cfg_color

    def _track_colors(self) -> tuple[QColor, QColor]:
        dark = isDarkTheme()
        cp = _clamp(self._colorProgress, 0.0, 1.0)

        if not self.isEnabled():
            if dark:
                fill = _lerp_color(QColor(255, 255, 255, 10), QColor(255, 255, 255, 28), cp)
                border = QColor(255, 255, 255, 28)
            else:
                fill = _lerp_color(QColor(0, 0, 0, 10), QColor(0, 0, 0, 36), cp)
                border = QColor(0, 0, 0, 32)
            return fill, border

        accent = self._resolved_accent(dark)
        if dark:
            if self.isPressed:
                off_fill = QColor(255, 255, 255, 15)
                off_border = QColor(255, 255, 255, 50)
                on_fill = _blend_rgb(accent, QColor("#0F172A"), 0.14)
            elif self.isHover:
                off_fill = QColor(255, 255, 255, 28)
                off_border = QColor(255, 255, 255, 72)
                on_fill = _blend_rgb(accent, self._PURE_WHITE, 0.10)
            else:
                off_fill = QColor(255, 255, 255, 20)   # rgba(255,255,255,0.08)
                off_border = QColor(255, 255, 255, 56)  # rgba(255,255,255,0.22)
                on_fill = accent
            on_border = _blend_rgb(on_fill, self._PURE_WHITE, 0.16, 238)
        else:
            if self.isPressed:
                off_fill = QColor(0, 0, 0, 26)
                off_border = QColor(0, 0, 0, 56)
                on_fill = accent.darker(108)
            elif self.isHover:
                off_fill = QColor(0, 0, 0, 21)
                off_border = QColor(0, 0, 0, 76)
                on_fill = _blend_rgb(accent, self._PURE_WHITE, 0.08)
            else:
                off_fill = QColor(0, 0, 0, 15)   # rgba(0,0,0,0.06)
                off_border = QColor(0, 0, 0, 61)  # rgba(0,0,0,0.24)
                on_fill = accent
            on_border = on_fill.darker(108)

        return _lerp_color(off_fill, on_fill, cp), _lerp_color(off_border, on_border, cp)

    def _thumb_color(self) -> QColor:
        dark = isDarkTheme()
        cp = _clamp(self._colorProgress, 0.0, 1.0)

        if not self.isEnabled():
            if dark:
                return QColor(255, 255, 255, round(_lerp(82.0, 128.0, cp)))
            return _lerp_color(QColor(148, 163, 184, 155), QColor(255, 255, 255, 215), cp)

        if dark:
            off_thumb = QColor(255, 255, 255, 222 if self.isHover else 199)  # 0.78 resting
            return _lerp_color(off_thumb, self._PURE_WHITE, cp)

        off_thumb = self._LIGHT_OFF_THUMB_HOVER if self.isHover else self._LIGHT_OFF_THUMB
        return _lerp_color(off_thumb, self._PURE_WHITE, cp)

    def paintEvent(self, e) -> None:
        painter = QPainter(self)
        painter.setRenderHints(QPainter.RenderHint.Antialiasing)

        fill_color, border_color = self._track_colors()
        track_rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        track_radius = track_rect.height() / 2.0

        pen = QPen(border_color, 1.0)
        painter.setPen(pen)
        painter.setBrush(fill_color)
        painter.drawRoundedRect(track_rect, track_radius, track_radius)

        # Continuous anchor interpolation prevents 1-frame jump on release:
        # at OFF_X (p=0) left edge is pinned; at ON_X (p=1) right edge is pinned.
        travel_span = max(1e-6, self.ON_X - self.OFF_X)
        travel_p = _clamp((self._sliderX - self.OFF_X) / travel_span, 0.0, 1.0)
        w = _clamp(self._thumbWidth, 10.5, 17.5)
        h = self.THUMB_D
        draw_x = self._sliderX - travel_p * (w - self.THUMB_D)
        draw_x = _clamp(draw_x, 1.2, self.TRACK_W - 1.2 - w)
        draw_y = (self.TRACK_H - h) / 2.0
        thumb_rect = QRectF(draw_x, draw_y, w, h)
        thumb_radius = h / 2.0

        if self.isEnabled():
            cp = _clamp(self._colorProgress, 0.0, 1.0)
            halo_alpha = round(_lerp(28.0, 71.0, cp))  # 0.28 * 255 = 71 when ON
            shadow_rect = thumb_rect.translated(0.0, 0.55).adjusted(-0.55, -0.35, 0.55, 0.65)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(0, 0, 0, halo_alpha))
            painter.drawRoundedRect(shadow_rect, thumb_radius + 0.5, thumb_radius + 0.5)

        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(self._thumb_color())
        painter.drawRoundedRect(thumb_rect, thumb_radius, thumb_radius)

    def getSliderX(self) -> float:
        return float(self._sliderX)

    def setSliderX(self, x: float) -> None:
        # Softly bounded inside 1px border while allowing full OutBack(1.35) settle (~1.06px).
        self._sliderX = _clamp(float(x), 1.2, self.TRACK_W - self.THUMB_D - 1.2)
        self.update()

    def getThumbWidth(self) -> float:
        return float(self._thumbWidth)

    def setThumbWidth(self, width: float) -> None:
        self._thumbWidth = _clamp(float(width), 10.5, 17.5)
        self.update()

    def getColorProgress(self) -> float:
        return float(self._colorProgress)

    def setColorProgress(self, progress: float) -> None:
        self._colorProgress = _clamp(float(progress), 0.0, 1.0)
        self.update()

    sliderX = Property(float, getSliderX, setSliderX)
    thumbWidth = Property(float, getThumbWidth, setThumbWidth)
    colorProgress = Property(float, getColorProgress, setColorProgress)


class CompactSwitchTile(SwitchButton):
    """Fluent 2 / Linear 32px surface card toggle tile with full-card click target."""

    TILE_HEIGHT = 32
    CORNER_RADIUS = 6.0
    HOVER_DURATION_MS = 150
    CHECKED_DURATION_MS = 180
    LABEL_FONT_PX = 13

    _DARK_TEXT_OFF = QColor("#CBD5E1")
    _DARK_TEXT_ON = QColor("#F1F5F9")
    _LIGHT_TEXT_OFF = QColor("#334155")
    _LIGHT_TEXT_ON = QColor("#0F172A")
    _DARK_SLATE_ANCHOR = QColor("#1E293B")

    def __init__(self, *args, **kwargs):
        text_arg: str | None = None
        parent_arg: QWidget | None = kwargs.pop("parent", None)
        ind_pos = kwargs.pop("indicatorPos", IndicatorPosition.RIGHT)

        if args:
            if isinstance(args[0], str):
                text_arg = args[0]
                if len(args) > 1:
                    parent_arg = args[1]
                if len(args) > 2:
                    ind_pos = args[2]
            else:
                parent_arg = args[0]
                if len(args) > 1:
                    ind_pos = args[1]

        self._tile_pressed = False
        self._is_hovered = False
        self._hoverProgress = 0.0
        self._checkedProgress = 0.0
        self._custom_light_text: QColor | None = None
        self._custom_dark_text: QColor | None = None
        self._theme_disconnected = False

        super().__init__(parent_arg, ind_pos)

        # Remove stock SwitchButton QSS & self-eventFilter (prevents QSS overrides & double-toggle).
        self.removeEventFilter(self)
        styleSheetManager.deregister(self)
        styleSheetManager.deregister(self.label)
        self.setStyleSheet("")
        self.label.setStyleSheet("")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.setFixedHeight(self.TILE_HEIGHT)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

        # Replace stock 42x22 Indicator with 34x18 SpringIndicator.
        old_indicator = self.indicator
        if old_indicator is not None:
            try:
                old_indicator.toggled.disconnect()
            except (RuntimeError, TypeError):
                pass
            styleSheetManager.deregister(old_indicator)
            self.hBox.removeWidget(old_indicator)
            old_indicator.hide()
            old_indicator.setParent(None)
            old_indicator.deleteLater()

        self.hBox.removeWidget(self.label)
        while self.hBox.count():
            self.hBox.takeAt(0)

        self.indicator = SpringIndicator(self)
        setFont(self.label, self.LABEL_FONT_PX, QFont.Weight.Normal)
        self.label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

        self.hBox.setAlignment(Qt.AlignmentFlag(0))
        self.hBox.setContentsMargins(10, 0, 8, 0)
        self.hBox.setSpacing(8)
        if self.indicatorPos == IndicatorPosition.LEFT:
            self.hBox.addWidget(self.indicator, 0, Qt.AlignmentFlag.AlignVCenter)
            self.hBox.addWidget(self.label, 0, Qt.AlignmentFlag.AlignVCenter)
            self.hBox.addStretch(1)
        else:
            self.hBox.addWidget(self.label, 0, Qt.AlignmentFlag.AlignVCenter)
            self.hBox.addStretch(1)
            self.hBox.addWidget(self.indicator, 0, Qt.AlignmentFlag.AlignVCenter)

        self._hoverAni = QPropertyAnimation(self, b"hoverProgress", self)
        self._hoverAni.setDuration(self.HOVER_DURATION_MS)
        self._hoverAni.setEasingCurve(QEasingCurve.Type.OutCubic)

        self._checkedAni = QPropertyAnimation(self, b"checkedProgress", self)
        self._checkedAni.setDuration(self.CHECKED_DURATION_MS)
        self._checkedAni.setEasingCurve(QEasingCurve.Type.OutCubic)

        self.indicator.toggled.connect(self._on_indicator_toggled)
        self.indicator.toggled.connect(self.checkedChanged)

        if text_arg is not None:
            self._offText = text_arg
            self._onText = text_arg
            self.setText(text_arg)

        self._sync_label_palette()

        qconfig.themeChanged.connect(self._on_theme_changed)
        theme_color_sig = getattr(qconfig, "themeColorChanged", None)
        if theme_color_sig is not None:
            theme_color_sig.connect(self._on_theme_changed)
        self.destroyed.connect(self._on_destroyed)

    def _on_destroyed(self, *_args) -> None:
        if self._theme_disconnected:
            return
        self._theme_disconnected = True
        for ani_name in ("_hoverAni", "_checkedAni"):
            ani = getattr(self, ani_name, None)
            if ani is not None:
                ani.stop()
        try:
            qconfig.themeChanged.disconnect(self._on_theme_changed)
        except (RuntimeError, TypeError):
            pass
        theme_color_sig = getattr(qconfig, "themeColorChanged", None)
        if theme_color_sig is not None:
            try:
                theme_color_sig.disconnect(self._on_theme_changed)
            except (RuntimeError, TypeError):
                pass

    def _on_theme_changed(self, *_args) -> None:
        self._sync_label_palette()
        self.indicator.update()
        self.update()

    def eventFilter(self, obj, e: QEvent) -> bool:
        # Bypass SwitchButton.eventFilter so clicks on tile never double-toggle.
        return QWidget.eventFilter(self, obj, e)

    def _on_indicator_toggled(self, checked: bool) -> None:
        self._updateText()
        target = 1.0 if checked else 0.0
        if (not self.isVisible() and self.signalsBlocked()) or not self.isEnabled():
            self._checkedAni.stop()
            self._checkedProgress = target
            self._sync_label_palette()
            self.update()
            return
        self._checkedAni.stop()
        self._checkedAni.setStartValue(float(self._checkedProgress))
        self._checkedAni.setEndValue(target)
        self._checkedAni.start()

    def setChecked(self, isChecked: bool) -> None:
        target = bool(isChecked)
        self.indicator.setChecked(target)
        self._updateText()
        if (not self.isVisible() and self.signalsBlocked()) or not self.isEnabled():
            self.indicator.snap_to_state(target)
            self._checkedAni.stop()
            self._checkedProgress = 1.0 if target else 0.0
            self._sync_label_palette()
            self.update()

    def setText(self, text: str) -> None:
        new_text = str(text)
        if new_text == self._text and self.label.text() == new_text:
            return
        self._text = new_text
        self.label.setText(new_text)
        # Notify parent layout without adjustSize() self-resize jitter!
        self.updateGeometry()
        self.update()

    def _updateText(self) -> None:
        self.setText(self.onText if self.isChecked() else self.offText)

    def setTextColor(self, light, dark) -> None:
        self.lightTextColor = QColor(light)
        self.darkTextColor = QColor(dark)
        self._custom_light_text = self.lightTextColor
        self._custom_dark_text = self.darkTextColor
        self._sync_label_palette()

    def _current_label_color(self) -> QColor:
        dark = isDarkTheme()
        if not self.isEnabled():
            return QColor(255, 255, 255, 92) if dark else QColor(15, 23, 42, 92)
        if dark and self._custom_dark_text is not None:
            return self._custom_dark_text
        if (not dark) and self._custom_light_text is not None:
            return self._custom_light_text
        cp = _clamp(self._checkedProgress, 0.0, 1.0)
        if dark:
            return _lerp_color(self._DARK_TEXT_OFF, self._DARK_TEXT_ON, cp)
        return _lerp_color(self._LIGHT_TEXT_OFF, self._LIGHT_TEXT_ON, cp)

    def _sync_label_palette(self) -> None:
        color = self._current_label_color()
        pal = self.label.palette()
        pal.setColor(QPalette.ColorRole.WindowText, color)
        pal.setColor(QPalette.ColorRole.Text, color)
        self.label.setPalette(pal)

    def changeEvent(self, e: QEvent) -> None:
        super().changeEvent(e)
        if e.type() in (QEvent.Type.EnabledChange, QEvent.Type.PaletteChange):
            if not self.isEnabled():
                self._tile_pressed = False
                self._is_hovered = False
                self._hoverAni.stop()
                self._hoverProgress = 0.0
            self._sync_label_palette()
            self.indicator.update()
            self.update()

    def enterEvent(self, e: QEvent) -> None:
        self._is_hovered = True
        if self.isEnabled():
            self.indicator.setHover(True)
            self._hoverAni.stop()
            self._hoverAni.setStartValue(float(self._hoverProgress))
            self._hoverAni.setEndValue(1.0)
            self._hoverAni.start()
        super().enterEvent(e)

    def leaveEvent(self, e: QEvent) -> None:
        self._is_hovered = False
        self.indicator.setHover(False)
        self._hoverAni.stop()
        self._hoverAni.setStartValue(float(self._hoverProgress))
        self._hoverAni.setEndValue(0.0)
        self._hoverAni.start()
        super().leaveEvent(e)

    def mousePressEvent(self, e: QMouseEvent) -> None:
        if e.button() == Qt.MouseButton.LeftButton and self.isEnabled():
            self._tile_pressed = True
            self.indicator.setDown(True)
            self.update()
            e.accept()
            return
        super().mousePressEvent(e)

    def mouseMoveEvent(self, e: QMouseEvent) -> None:
        if self._tile_pressed:
            inside = self.rect().contains(e.position().toPoint())
            if self.indicator.isDown() != inside:
                self.indicator.setDown(inside)
                self.update()
            e.accept()
            return
        super().mouseMoveEvent(e)

    def mouseReleaseEvent(self, e: QMouseEvent) -> None:
        if e.button() == Qt.MouseButton.LeftButton and self._tile_pressed:
            self._tile_pressed = False
            inside = self.rect().contains(e.position().toPoint())
            self.indicator.setDown(False)
            if self.isEnabled() and inside:
                self.indicator.toggle()
            self.update()
            e.accept()
            return
        super().mouseReleaseEvent(e)

    def keyPressEvent(self, e: QKeyEvent) -> None:
        if self.isEnabled() and e.key() in (
            Qt.Key.Key_Space,
            Qt.Key.Key_Return,
            Qt.Key.Key_Enter,
        ):
            self.indicator.toggle()
            e.accept()
            return
        super().keyPressEvent(e)

    def _is_pressed_visual(self) -> bool:
        return bool(self._tile_pressed or getattr(self.indicator, "isPressed", False))

    def _surface_colors(self) -> tuple[QColor, QColor]:
        dark = isDarkTheme()
        hp = _clamp(self._hoverProgress, 0.0, 1.0)
        cp = _clamp(self._checkedProgress, 0.0, 1.0)
        pressed = self._is_pressed_visual()

        if not self.isEnabled():
            if dark:
                return QColor(255, 255, 255, 9), QColor(255, 255, 255, 14)
            return QColor(255, 255, 255, 115), QColor(0, 0, 0, 14)

        if dark:
            cfg_accent = QColor(qconfig.themeColor.value)
            accent = _blend_rgb(cfg_accent, QColor(ThemeColor.DARK_3.color()), 0.30)
            # Dark OFF: fill rgba(255,255,255, 0.048 -> 0.085), border rgba(255,255,255, 0.085 -> 0.15)
            off_fill_a = 8 if pressed else round(_lerp(13.0, 22.0, hp))
            off_border_a = 16 if pressed else round(_lerp(22.0, 38.0, hp))
            off_fill = QColor(255, 255, 255, off_fill_a)
            off_border = QColor(255, 255, 255, off_border_a)

            # Dark ON: subtle accent wash (~0.11 -> 0.16 alpha) composited over base surface
            wash_a = 22 if pressed else round(_lerp(28.0, 41.0, hp))
            on_wash = QColor(accent.red(), accent.green(), accent.blue(), wash_a)
            on_fill = _composite_over(on_wash, QColor(255, 255, 255, 13))
            border_tint = _blend_rgb(accent, QColor(ThemeColor.DARK_2.color()), 0.40)
            on_border_a = 76 if pressed else round(_lerp(92.0, 130.0, hp))  # ~0.36 -> 0.51
            on_border = QColor(border_tint.red(), border_tint.green(), border_tint.blue(), on_border_a)
        else:
            accent = QColor(ThemeColor.PRIMARY.color())
            # Light OFF: fill rgba(255,255,255, 0.72 -> 0.92), border rgba(0,0,0, 0.08 -> 0.14)
            off_fill_a = 158 if pressed else round(_lerp(184.0, 235.0, hp))
            off_border_a = 18 if pressed else round(_lerp(20.0, 36.0, hp))
            off_fill = QColor(248, 250, 252, off_fill_a) if pressed else QColor(255, 255, 255, off_fill_a)
            off_border = QColor(0, 0, 0, off_border_a)

            # Light ON: subtle accent wash (~0.08 -> 0.125 alpha) over crisp white surface
            wash_a = 16 if pressed else round(_lerp(20.0, 32.0, hp))
            on_wash = QColor(accent.red(), accent.green(), accent.blue(), wash_a)
            on_fill = _composite_over(on_wash, QColor(255, 255, 255, 226))
            on_border_a = 76 if pressed else round(_lerp(88.0, 124.0, hp))
            on_border = QColor(accent.red(), accent.green(), accent.blue(), on_border_a)

        fill = _lerp_color(off_fill, on_fill, cp)
        border = _lerp_color(off_border, on_border, cp)
        if self.hasFocus() and self.isEnabled():
            focus_c = QColor(accent.red(), accent.green(), accent.blue(), 175)
            border = _lerp_color(border, focus_c, 0.75)
        return fill, border

    def paintEvent(self, e) -> None:
        painter = QPainter(self)
        painter.setRenderHints(QPainter.RenderHint.Antialiasing)

        fill, border = self._surface_colors()
        card_rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        painter.setPen(QPen(border, 1.0))
        painter.setBrush(fill)
        painter.drawRoundedRect(card_rect, self.CORNER_RADIUS, self.CORNER_RADIUS)

    def _measured_width(self) -> int:
        margins = self.hBox.contentsMargins()
        fm = self.label.fontMetrics()
        candidates = (self.label.text(), self._onText, self._offText)
        text_w = max((fm.horizontalAdvance(t or "") for t in candidates), default=0)
        spacing = self.hBox.spacing() if text_w > 0 else 0
        return margins.left() + text_w + 4 + spacing + self.indicator.width() + margins.right()

    def sizeHint(self) -> QSize:
        return QSize(self._measured_width(), self.TILE_HEIGHT)

    def minimumSizeHint(self) -> QSize:
        return QSize(self._measured_width(), self.TILE_HEIGHT)

    def getHoverProgress(self) -> float:
        return float(self._hoverProgress)

    def setHoverProgress(self, value: float) -> None:
        self._hoverProgress = _clamp(float(value), 0.0, 1.0)
        self.update()

    def getCheckedProgress(self) -> float:
        return float(self._checkedProgress)

    def setCheckedProgress(self, value: float) -> None:
        self._checkedProgress = _clamp(float(value), 0.0, 1.0)
        self._sync_label_palette()
        self.update()

    hoverProgress = Property(float, getHoverProgress, setHoverProgress)
    checkedProgress = Property(float, getCheckedProgress, setCheckedProgress)
