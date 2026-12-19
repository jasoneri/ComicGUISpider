# -*- coding: utf-8 -*-
from __future__ import annotations

import contextlib
from dataclasses import dataclass
import logging
from pathlib import Path
import random
from typing import Callable

from PySide6.QtCore import QFile, QSize, Qt, Signal
from PySide6.QtGui import QImage, QImageReader, QMovie, QPainter, QPixmap
from PySide6.QtWidgets import QFrame, QLabel, QSizePolicy, QWidget
from qfluentwidgets import ImageLabel
from qfluentwidgets.common.style_sheet import setCustomStyleSheet
from shiboken6 import isValid

import GUI.src.material_ct  # noqa: F401

logger = logging.getLogger(__name__)

_SLOT_SIZE_NORMAL = QSize(55, 55)
_SLOT_SIZE_COMPACT = QSize(44, 44)
_DEFAULT_RESOURCE_PREFIX = ":/tool_btn"
_IDLE_FILENAME = "idle_300x300.webp"
_FALLBACK_RESOURCE = ":/tools/rv.png"
_TRANSPARENT_QSS = "ImageLabel { background: transparent; border: none; padding: 0px; }"

_CLICK_VARIANT_SPECS: tuple[tuple[str, float, str], ...] = (
    ("taiyaki", 0.50, "click_taiyaki_300x300.webp"),
    ("baguette", 0.30, "click_baguette_300x300.webp"),
    ("gyro_gold", 0.20, "click_gyro_gold_300x300.webp"),
)


def default_tool_button_resource_prefix() -> str:
    """Return the compiled Qt resource prefix for the 8-bit tool button animations."""
    return _DEFAULT_RESOURCE_PREFIX


def _supports_webp_movie() -> bool:
    return any(bytes(fmt).lower() == b"webp" for fmt in QMovie.supportedFormats())


def _supports_webp_image() -> bool:
    return any(bytes(fmt).lower() == b"webp" for fmt in QImageReader.supportedImageFormats())


@dataclass(frozen=True, slots=True)
class _ClickVariant:
    key: str
    weight: float
    movie: QMovie


class Cgs8BitToolButton(ImageLabel):
    """Autonomous 8-bit animated catgirl entry button for the main toolbar's ``toolBtn`` slot.

    Matches the original ``toolBtn`` footprint (``55x55`` normal, ``44x44`` compact) in row 0,
    loops ``idle_300x300.webp`` (24F, 10 FPS) at rest, switches to a weighted non-repeating
    ``click_<variant>_300x300.webp`` (15F, 10 FPS, single-shot) on left click while prewarming
    the workspace, and emits ``openToolWindowRequested`` + ``clicked`` when finished—or
    immediately on a second click.
    """

    openToolWindowRequested = Signal()
    preloadRequested = Signal()

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        asset_dir: str | Path | None = None,
        slot_size: QSize | int | None = None,
        on_open: Callable[[], object] | None = None,
        rng: random.Random | None = None,
    ):
        super().__init__(parent)
        self._asset_source = str(asset_dir) if asset_dir is not None else default_tool_button_resource_prefix()
        self._slot_size = self._coerce_slot_size(slot_size)
        self._compact_mode = self._slot_size == _SLOT_SIZE_COMPACT
        self._rng = rng
        self._playing_click = False
        self._paused_by_hide = False
        self._fallback_mode = False
        self._last_variant: str | None = None
        self._active_click_variant: str | None = None
        self._active_click_movie: QMovie | None = None
        self._connected_movie: QMovie | None = None
        self._idle_movie: QMovie | None = None
        self._variants: list[_ClickVariant] = []
        self._click_variants_loaded = False
        self._active_movies_ref: list[QMovie] = []

        self.setObjectName("toolBtn")
        self.setFixedSize(self._slot_size)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setFrameShadow(QFrame.Shadow.Plain)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAutoFillBackground(False)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        setCustomStyleSheet(self, _TRANSPARENT_QSS, _TRANSPARENT_QSS)

        if on_open is not None:
            self.openToolWindowRequested.connect(on_open)

        self._load_assets()
        self.destroyed.connect(lambda *_args, items=self._active_movies_ref: Cgs8BitToolButton._on_destroyed(items))

    @staticmethod
    def _coerce_slot_size(slot_size: QSize | int | None) -> QSize:
        if slot_size is None:
            return QSize(_SLOT_SIZE_NORMAL)
        if isinstance(slot_size, int):
            side = max(16, int(slot_size))
            return QSize(side, side)
        return QSize(max(16, slot_size.width()), max(16, slot_size.height()))

    @property
    def slot_size(self) -> QSize:
        return QSize(self._slot_size)

    @property
    def compact_mode(self) -> bool:
        return self._compact_mode

    @property
    def is_playing_click(self) -> bool:
        return self._playing_click

    @property
    def is_fallback_mode(self) -> bool:
        return self._fallback_mode

    @property
    def idle_movie(self) -> QMovie | None:
        return self._idle_movie

    @property
    def click_variants(self) -> tuple[tuple[str, float, QMovie], ...]:
        self._ensure_click_variants_loaded()
        return tuple((v.key, v.weight, v.movie) for v in self._variants)

    @property
    def last_variant(self) -> str | None:
        return self._last_variant

    @property
    def current_variant(self) -> str | None:
        return self._active_click_variant if self._playing_click else None

    def sizeHint(self) -> QSize:
        return QSize(self._slot_size)

    def minimumSizeHint(self) -> QSize:
        return QSize(self._slot_size)

    def set_compact_mode(self, compact: bool) -> None:
        is_compact = bool(compact)
        self._compact_mode = is_compact
        self.set_slot_size(_SLOT_SIZE_COMPACT if is_compact else _SLOT_SIZE_NORMAL)

    def set_slot_size(self, slot_size: QSize | int) -> None:
        target = self._coerce_slot_size(slot_size)
        if target == self._slot_size and (self.width(), self.height()) == (target.width(), target.height()):
            return
        self._slot_size = target
        self.setFixedSize(target)
        self.updateGeometry()
        # QMovie with CacheAll keeps previously decoded frame sizes; rebuild cleanly on slot resize.
        self._discard_movies()
        self._load_assets()

    def _discard_movies(self) -> None:
        self._playing_click = False
        self._active_click_variant = None
        self._active_click_movie = None
        if self._connected_movie is not None:
            with contextlib.suppress(RuntimeError, TypeError):
                self._connected_movie.frameChanged.disconnect(self._onFrameChanged)
            self._connected_movie = None
        super(ImageLabel, self).setMovie(None)
        if self._idle_movie is not None:
            self._idle_movie.stop()
            self._idle_movie.deleteLater()
            self._idle_movie = None
        for variant in self._variants:
            variant.movie.stop()
            variant.movie.deleteLater()
        self._variants = []
        self._click_variants_loaded = False
        self._active_movies_ref.clear()

    def _load_assets(self) -> None:
        self._click_variants_loaded = False
        if _supports_webp_movie():
            idle_mv = self._make_valid_movie(_IDLE_FILENAME)
            has_click_assets = any(
                self._asset_exists(self._resolve_asset_path(filename))
                for _key, _weight, filename in _CLICK_VARIANT_SPECS
            )
            if idle_mv is not None and has_click_assets:
                self._idle_movie = idle_mv
                self._variants = []
                self._active_movies_ref[:] = [idle_mv]
                self._fallback_mode = False
                self._switch_to_idle()
                return
            if idle_mv is not None:
                idle_mv.deleteLater()

        self._enter_static_fallback()

    def _ensure_click_variants_loaded(self) -> None:
        if self._click_variants_loaded or self._fallback_mode:
            return
        self._click_variants_loaded = True
        if not _supports_webp_movie():
            return
        variants: list[_ClickVariant] = []
        for key, weight, filename in _CLICK_VARIANT_SPECS:
            mv = self._make_valid_movie(filename)
            if mv is not None:
                mv.finished.connect(self._on_click_anim_finished)
                variants.append(_ClickVariant(key=key, weight=weight, movie=mv))
        self._variants = variants
        for variant in variants:
            self._active_movies_ref.append(variant.movie)

    def _resolve_asset_path(self, filename: str) -> str:
        if self._asset_source.startswith(":/"):
            return f"{self._asset_source.rstrip('/')}/{filename}"
        return str(Path(self._asset_source) / filename)

    @staticmethod
    def _asset_exists(asset_path: str) -> bool:
        if asset_path.startswith(":/"):
            return QFile.exists(asset_path)
        return Path(asset_path).is_file()

    def _make_valid_movie(self, filename: str) -> QMovie | None:
        asset_path = self._resolve_asset_path(filename)
        if not self._asset_exists(asset_path):
            logger.warning("8-bit tool button asset missing: %s", asset_path)
            return None
        mv = QMovie(asset_path, parent=self)
        mv.setScaledSize(QSize(self._slot_size))
        mv.setCacheMode(QMovie.CacheMode.CacheAll)
        if not mv.isValid() or mv.frameCount() <= 1 or not mv.jumpToFrame(0) or mv.currentImage().isNull():
            logger.warning("8-bit tool button movie invalid or unsupported: %s", asset_path)
            mv.deleteLater()
            return None
        return mv

    def _enter_static_fallback(self) -> None:
        self._fallback_mode = True
        self._playing_click = False
        self._idle_movie = None
        self._variants = []
        img = self._load_static_fallback_image()
        if not img.isNull():
            self.image = img
        self.update()
        logger.warning("Cgs8BitToolButton running in static fallback mode (asset_source=%s)", self._asset_source)

    def _load_static_fallback_image(self) -> QImage:
        idle_path = self._resolve_asset_path(_IDLE_FILENAME)
        if _supports_webp_image() and self._asset_exists(idle_path):
            reader = QImageReader(idle_path)
            img = reader.read()
            if not img.isNull():
                return self._scale_static_image(img)
        pixmap = QPixmap(_FALLBACK_RESOURCE)
        if not pixmap.isNull():
            return self._scale_static_image(pixmap.toImage())
        return QImage()

    def _scale_static_image(self, img: QImage) -> QImage:
        target = self._slot_size
        if img.size() == target:
            return img
        mode = (
            Qt.TransformationMode.FastTransformation
            if img.width() % target.width() == 0 and img.height() % target.height() == 0
            else Qt.TransformationMode.SmoothTransformation
        )
        return img.scaled(target, Qt.AspectRatioMode.KeepAspectRatio, mode)

    def _attach_movie(self, movie: QMovie) -> None:
        if self._connected_movie is not None and self._connected_movie is not movie:
            with contextlib.suppress(RuntimeError, TypeError):
                self._connected_movie.frameChanged.disconnect(self._onFrameChanged)
            self._connected_movie.stop()
            self._connected_movie = None
        super(ImageLabel, self).setMovie(movie)
        if self._connected_movie is not movie:
            movie.frameChanged.connect(self._onFrameChanged)
            self._connected_movie = movie
        movie.jumpToFrame(0)
        frame = movie.currentImage()
        if not frame.isNull():
            self.image = frame
        if not self._paused_by_hide:
            movie.start()
        self.update()

    def setMovie(self, movie: QMovie) -> None:
        self._attach_movie(movie)

    def _onFrameChanged(self, _index: int) -> None:
        if not isValid(self):
            return
        mv = self.movie()
        if mv is None:
            return
        frame = mv.currentImage()
        if not frame.isNull():
            self.image = frame
        self.update()

    def _pick_click_variant(self) -> _ClickVariant:
        pool = [v for v in self._variants if v.key != self._last_variant] or self._variants
        chooser = self._rng.choices if self._rng is not None else random.choices
        chosen = chooser(pool, weights=[v.weight for v in pool], k=1)[0]
        self._last_variant = chosen.key
        return chosen

    def _switch_to_idle(self) -> None:
        self._playing_click = False
        self._active_click_variant = None
        self._active_click_movie = None
        if self._idle_movie is None:
            return
        self._idle_movie.stop()
        self._attach_movie(self._idle_movie)

    def _stop_active_click_movie(self) -> None:
        mv = self._active_click_movie or self.movie()
        if mv is not None and mv is not self._idle_movie:
            if self._connected_movie is mv:
                with contextlib.suppress(RuntimeError, TypeError):
                    mv.frameChanged.disconnect(self._onFrameChanged)
                self._connected_movie = None
            mv.stop()
        self._active_click_movie = None
        self._active_click_variant = None

    def _emit_open_requested(self) -> None:
        self.openToolWindowRequested.emit()
        self.clicked.emit()

    def _on_click_anim_finished(self) -> None:
        if not isValid(self) or not self._playing_click:
            return
        sender = self.sender()
        if sender is not None and self._active_click_movie is not None and sender is not self._active_click_movie:
            return
        self._switch_to_idle()
        self._emit_open_requested()

    def enterEvent(self, event) -> None:
        self._ensure_click_variants_loaded()
        super().enterEvent(event)

    def _handle_left_click(self) -> None:
        if not self.isEnabled():
            return
        self._ensure_click_variants_loaded()
        if self._fallback_mode or not self._variants:
            self.preloadRequested.emit()
            self._emit_open_requested()
            return
        if self._playing_click:
            # Second click during animation skips remaining frames immediately to avoid stalling UX.
            self._stop_active_click_movie()
            self._switch_to_idle()
            self._emit_open_requested()
            return
        self._playing_click = True
        if self._idle_movie is not None:
            self._idle_movie.stop()
        variant = self._pick_click_variant()
        self._active_click_variant = variant.key
        self._active_click_movie = variant.movie
        self._attach_movie(variant.movie)
        self.preloadRequested.emit()

    def click(self) -> None:
        """Programmatic QToolButton-compatible trigger."""
        self._handle_left_click()

    def mouseReleaseEvent(self, event) -> None:
        if (
            event is not None
            and event.button() == Qt.MouseButton.LeftButton
            and self.rect().contains(event.position().toPoint())
        ):
            self._handle_left_click()
            event.accept()
        # Call QLabel.mouseReleaseEvent directly; ImageLabel.mouseReleaseEvent emits clicked unconditionally.
        super(ImageLabel, self).mouseReleaseEvent(event)

    def hideEvent(self, event) -> None:
        self._paused_by_hide = True
        if self._playing_click:
            self._stop_active_click_movie()
            self._playing_click = False
            self._switch_to_idle()
        if self._idle_movie is not None:
            self._idle_movie.stop()
        super().hideEvent(event)

    def showEvent(self, event) -> None:
        self._paused_by_hide = False
        if not self._fallback_mode and not self._playing_click and self._idle_movie is not None:
            if self.movie() is not self._idle_movie or self._idle_movie.state() != QMovie.MovieState.Running:
                self._switch_to_idle()
        super().showEvent(event)

    @staticmethod
    def _on_destroyed(movies: list[QMovie]) -> None:
        for mv in movies:
            if isValid(mv):
                with contextlib.suppress(RuntimeError):
                    mv.stop()

    def paintEvent(self, _event) -> None:
        if self.isNull():
            return
        painter = QPainter(self)
        try:
            if not self.isEnabled():
                painter.setOpacity(0.45)
            target = self.rect()
            dpr = float(self.devicePixelRatioF() or 1.0)
            target_px = QSize(max(1, round(target.width() * dpr)), max(1, round(target.height() * dpr)))
            img = self.image
            if img.size() != target_px:
                is_integer_upscale = (
                    img.width() > 0
                    and img.height() > 0
                    and target_px.width() % img.width() == 0
                    and target_px.height() % img.height() == 0
                )
                mode = (
                    Qt.TransformationMode.FastTransformation
                    if is_integer_upscale
                    else Qt.TransformationMode.SmoothTransformation
                )
                img = img.scaled(target_px, Qt.AspectRatioMode.IgnoreAspectRatio, mode)
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, False)
            painter.drawImage(target, img)
        finally:
            painter.end()
