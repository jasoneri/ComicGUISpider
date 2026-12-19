"""PySide6 frameless transparent always-on-top desktop pet for CGS Sleep Pet."""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import math
import sys
import time
from dataclasses import dataclass, replace as _dc_replace
from pathlib import Path
from typing import Any, Mapping, Sequence

from PySide6.QtCore import QBuffer, QIODevice, QPoint, QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (
    QAction,
    QActionGroup,
    QColor,
    QFont,
    QFontDatabase,
    QImage,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QTransform,
    qAlpha,
)
from PySide6.QtWidgets import QApplication, QMenu, QWidget

PROJECT_ROOT = Path(__file__).resolve().parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from protocol.rig_protocol import (  # noqa: E402
    AFFINE_IDENTITY,
    DEFAULT_HOT_ZONES,
    EvaluatedLayer,
    RigAnimator,
    TierResolution,
    collect_required_sprite_names,
    invert_affine,
    iter_split_sample_u,
    load_manifest,
    normalize_manifest,
    normalize_slot_value,
    resolve_manifest_atlas_spec,
    resolve_tier_assets,
    smoothstep,
    transform_point,
)

LOGGER = logging.getLogger(__name__)

DEFAULT_MANIFEST_PATH = PROJECT_ROOT / "protocol" / "rig_manifest.json"
DEFAULT_SCALE = 0.45
MIN_SCALE = 0.2
MAX_SCALE = 1.5
WHEEL_ZOOM_IN_FACTOR = 1.1
WHEEL_ZOOM_OUT_FACTOR = 0.9
DRAG_THRESHOLD_PX = 4.0
FRAME_INTERVAL_MS = 16
RELOAD_POLL_INTERVAL_SEC = 0.5

HEAD_REACTION_DURATION = 2.4
LEG_BOOST_DURATION = 3.0
LEG_BOOST_HOLD_SEC = 0.8
LEG_BOOST_PEAK = 2.8
LEG_DELIGHT_DURATION = 1.2
HIT_ALPHA_THRESHOLD = 16
AMBIENT_FRAME_INTERVAL_MS = 55  # ~18fps low-power cadence when unfocused but visible
QUIESCENT_SLEEP_INTERVAL_MS = 83  # ~12fps quiescent cadence during embedded SLEEP
EMBEDDED_IDLE_SLEEP_SEC = 45.0  # auto-transition to SLEEP after idle inactivity

# Optional friendly display titles; dynamic manifest keys not in these maps fall back verbatim.
_SLOT_MENU_TITLES: dict[str, str] = {
    "eye_slot": "眼神 (Eyes)",
    "mouth_slot": "嘴型 (Mouth)",
    "blush_slot": "腮红 (Blush)",
    "fx_slot": "特效 (FX)",
}

_OPTION_LABEL_HINTS: dict[str, str] = {
    "none": "无 (none)",
    "eye_open": "睁眼 (eye_open)",
    "eye_half": "半睁 (eye_half)",
    "eye_closed": "闭眼 (eye_closed)",
    "eye_smile": "笑眼 (eye_smile)",
    "eye_shy": "害羞 (eye_shy)",
    "eye_teary": "泪眼 (eye_teary)",
    "eye_dot": "豆豆眼 (eye_dot)",
    "mouth_cat": "猫嘴 (mouth_cat)",
    "mouth_open_s": "小张嘴 (mouth_open_s)",
    "mouth_fang": "小虎牙 (mouth_fang)",
    "mouth_o": "惊讶O嘴 (mouth_o)",
    "mouth_pout": "嘟嘴 (mouth_pout)",
    "mouth_tongue": "吐舌 (mouth_tongue)",
    "blush_normal": "常规腮红 (blush_normal)",
    "blush_shy": "害羞红晕 (blush_shy)",
    "fx_gloom": "黑线 (fx_gloom)",
    "fx_tear": "泪滴 (fx_tear)",
    "fx_sweat": "冷汗 (fx_sweat)",
    "fx_anger": "井号生气 (fx_anger)",
    "fx_bubble": "鼻涕泡 (fx_bubble)",
    "fx_heart": "爱心 (fx_heart)",
}

_SLOT_KEY_TO_SHORT: dict[str, str] = {
    "eye_slot": "eye",
    "mouth_slot": "mouth",
    "blush_slot": "blush",
    "fx_slot": "fx",
}
_SHORT_TO_SLOT_KEY: dict[str, str] = {v: k for k, v in _SLOT_KEY_TO_SHORT.items()}
_SLOT_NODE_IDS: dict[str, str] = dict(_SHORT_TO_SLOT_KEY)
_SLOT_CROSSFADE_DURATIONS: dict[str, float] = {
    "eye": 0.11,
    "mouth": 0.11,
    "blush": 0.11,
    "fx": 0.16,
}

_BUBBLE_FONT_FAMILY: str | None = None


def _resolve_bubble_font_family() -> str:
    """Return a crisp CJK-capable font family, loading Windows font files when offscreen."""
    global _BUBBLE_FONT_FAMILY
    if _BUBBLE_FONT_FAMILY is not None:
        return _BUBBLE_FONT_FAMILY

    available = set(QFontDatabase.families())
    preferred = ("Microsoft YaHei UI", "Microsoft YaHei", "SimHei", "PingFang SC")
    for fam in preferred:
        if fam in available:
            _BUBBLE_FONT_FAMILY = fam
            return fam

    if sys.platform == "win32":
        win_fonts = Path(r"C:\Windows\Fonts")
        for fname in ("msyhbd.ttc", "msyh.ttc", "simhei.ttf", "arialuni.ttf"):
            fpath = win_fonts / fname
            if fpath.is_file():
                fid = QFontDatabase.addApplicationFont(str(fpath))
                if fid >= 0:
                    loaded = QFontDatabase.applicationFontFamilies(fid)
                    if loaded:
                        _BUBBLE_FONT_FAMILY = loaded[0]
                        return _BUBBLE_FONT_FAMILY

    _BUBBLE_FONT_FAMILY = "Microsoft YaHei UI"
    return _BUBBLE_FONT_FAMILY


def slice_atlas_qimages(
    atlas_img: QImage,
    rects: Mapping[str, Sequence[int]],
) -> dict[str, QImage]:
    """Slice sprite ``QImage`` instances from a single packed atlas in memory."""
    if atlas_img.isNull():
        return {}
    if atlas_img.format() != QImage.Format.Format_ARGB32_Premultiplied:
        atlas_img = atlas_img.convertToFormat(QImage.Format.Format_ARGB32_Premultiplied)
    sliced: dict[str, QImage] = {}
    for name, rect in rects.items():
        if len(rect) < 4:
            continue
        x, y, w, h = int(rect[0]), int(rect[1]), int(rect[2]), int(rect[3])
        if w <= 0 or h <= 0 or x < 0 or y < 0 or x + w > atlas_img.width() or y + h > atlas_img.height():
            continue
        img = atlas_img.copy(x, y, w, h)
        if img.isNull():
            continue
        if img.format() != QImage.Format.Format_ARGB32_Premultiplied:
            img = img.convertToFormat(QImage.Format.Format_ARGB32_Premultiplied)
        sliced[str(name)] = img
    return sliced


@dataclass(frozen=True)
class PreloadedSleepPetAssets:
    """Thread-safe decoded sleep-pet assets ready for fast GUI-thread QPixmap upload."""

    manifest_path: Path
    manifest_mtime_ns: int | None
    manifest: dict[str, Any]
    tier_resolution: TierResolution
    sprite_images: dict[str, QImage]
    atlas_path: Path | None = None


def _resolve_atlas_candidate_for(
    target: Path,
    asset_name: str,
    atlas_path: Path | None = None,
) -> Path | None:
    candidates: list[Path] = []
    if atlas_path is not None:
        candidates.append(atlas_path)
    resolved = Path(target).resolve()
    if len(resolved.parents) > 3:
        candidates.append(resolved.parents[3] / "__temp" / asset_name)
    if len(resolved.parents) > 1:
        candidates.append(resolved.parents[1] / "assets" / asset_name)
    for cand in candidates:
        if cand.is_file():
            return cand
    return None


def preload_sleep_pet_assets(
    manifest_path: str | Path,
    *,
    atlas_path: str | Path | None = None,
    expected_atlas_sha256: str | None = None,
    tier: str | None = None,
) -> PreloadedSleepPetAssets:
    """Decode manifest + sprite/atlas QImages off the GUI thread (zero QPixmap/QWidget calls)."""
    target = Path(manifest_path)
    resolved_atlas = Path(atlas_path) if atlas_path else None
    raw_manifest = load_manifest(target)
    manifest = normalize_manifest(raw_manifest)
    chosen_tier = tier if tier is not None else manifest["active_tier"]
    manifest["active_tier"] = chosen_tier

    try:
        mtime_ns: int | None = target.stat().st_mtime_ns
    except OSError:
        mtime_ns = None

    tier_res = resolve_tier_assets(manifest, target, tier=chosen_tier)
    new_images: dict[str, QImage] = {}

    for name, png_path in tier_res.sprite_paths.items():
        if not png_path.is_file():
            continue
        img = QImage(str(png_path))
        if img.isNull():
            LOGGER.warning("Failed to load sprite image: %s", png_path)
            continue
        if img.format() != QImage.Format_ARGB32_Premultiplied:
            img = img.convertToFormat(QImage.Format_ARGB32_Premultiplied)
        new_images[name] = img

    required_names = set(collect_required_sprite_names(manifest)) | set(tier_res.sprite_sizes.keys())
    missing_names = [name for name in sorted(required_names) if name not in new_images]
    used_atlas: Path | None = resolved_atlas
    if missing_names:
        atlas_spec = resolve_manifest_atlas_spec(manifest)
        if atlas_spec is not None:
            cand = _resolve_atlas_candidate_for(target, atlas_spec["asset_name"], resolved_atlas)
            if cand is not None:
                used_atlas = cand
                raw_bytes = cand.read_bytes()
                if expected_atlas_sha256:
                    actual_sha = hashlib.sha256(raw_bytes).hexdigest().lower()
                    if actual_sha != str(expected_atlas_sha256).strip().lower():
                        raise ValueError(
                            f"atlas_sha256_mismatch: expected {expected_atlas_sha256}, got {actual_sha}"
                        )
                atlas_qimg = QImage.fromData(raw_bytes)
                if atlas_qimg.isNull():
                    LOGGER.warning("Failed to load atlas image: %s", cand)
                else:
                    missing_rects = {
                        name: atlas_spec["rects"][name]
                        for name in missing_names
                        if name in atlas_spec["rects"]
                    }
                    new_images.update(slice_atlas_qimages(atlas_qimg, missing_rects))

    return PreloadedSleepPetAssets(
        manifest_path=target,
        manifest_mtime_ns=mtime_ns,
        manifest=manifest,
        tier_resolution=tier_res,
        sprite_images=new_images,
        atlas_path=used_atlas,
    )


def format_option_label(key: str) -> str:
    """Return friendly label for slot option key, falling back cleanly for new options."""
    return _OPTION_LABEL_HINTS.get(key, key)


def clamp_scale(scale: float) -> float:
    """Clamp display scale strictly within [MIN_SCALE, MAX_SCALE]."""
    return max(MIN_SCALE, min(MAX_SCALE, float(scale)))


def compute_leg_boost_multiplier(remaining_sec: float) -> float:
    """Return smooth leg kick speed multiplier in [1.0, LEG_BOOST_PEAK]."""
    if remaining_sec <= 0.0:
        return 1.0
    elapsed = max(0.0, LEG_BOOST_DURATION - remaining_sec)
    if elapsed <= LEG_BOOST_HOLD_SEC:
        return LEG_BOOST_PEAK
    decay_span = max(1e-6, LEG_BOOST_DURATION - LEG_BOOST_HOLD_SEC)
    progress = min(1.0, (elapsed - LEG_BOOST_HOLD_SEC) / decay_span)
    ease = 0.5 * (1.0 + math.cos(math.pi * progress))
    return 1.0 + (LEG_BOOST_PEAK - 1.0) * ease


def compute_bubble_state(remaining_sec: float, duration_sec: float = HEAD_REACTION_DURATION) -> tuple[float, float]:
    """Return (opacity, canvas_y_offset) for the floating head-click speech bubble."""
    if remaining_sec <= 0.0:
        return 0.0, 0.0
    dur = max(0.2, float(duration_sec))
    elapsed = max(0.0, min(dur, dur - remaining_sec))
    fade_in = min(0.12, dur * 0.2)
    fade_out_start = max(fade_in, dur - 0.65)
    if elapsed < fade_in:
        opacity = 0.35 + 0.65 * (elapsed / fade_in)
    elif elapsed > fade_out_start:
        opacity = max(0.0, (dur - elapsed) / max(1e-6, dur - fade_out_start))
    else:
        opacity = 1.0
    drift_y = -24.0 * (elapsed / dur)
    return max(0.0, min(1.0, opacity)), drift_y


def classify_layer_zone(
    layer_id: str,
    hot_zones: Mapping[str, list[str]] | None = None,
) -> str:
    """Map a non-decorative layer ID to an interaction zone from manifest hot_zones."""
    zones = hot_zones or DEFAULT_HOT_ZONES
    for zone_name in ("head", "legs", "torso"):
        if layer_id in (zones.get(zone_name) or ()):
            return zone_name
    for zone_name, node_ids in zones.items():
        if zone_name == "skip_hit":
            continue
        if layer_id in (node_ids or ()):
            return zone_name
    return "torso"


def hit_test_layers(
    layers: list[EvaluatedLayer],
    canvas_x: float,
    canvas_y: float,
    images_by_sprite: dict[str, QImage],
    *,
    alpha_threshold: int = HIT_ALPHA_THRESHOLD,
    hot_zones: Mapping[str, list[str]] | None = None,
    search_radius: float = 0.0,
) -> tuple[EvaluatedLayer | None, str | None]:
    """Pixel-accurate top-down hit test in canvas coordinates.

    Returns ``(layer, zone)`` where ``zone`` is resolved dynamically from
    ``hot_zones`` (e.g. ``"head"``, ``"legs"``, ``"torso"``), or ``None`` if no
    opaque interactive sprite pixel lies under ``(canvas_x, canvas_y)``.
    When ``search_radius > 0``, falls back to an 8-point neighborhood probe so
    tiny transparent hair-strand gaps at small embedded scale do not drop clicks.
    """
    zones = hot_zones or DEFAULT_HOT_ZONES
    skip_ids = set(zones.get("skip_hit") or ())

    def _probe(px: float, py: float) -> tuple[EvaluatedLayer | None, str | None]:
        for layer in reversed(layers):
            if not layer.visible or layer.id in skip_ids:
                continue
            inv = invert_affine(layer.transform)
            if inv is None:
                continue
            u, v = transform_point(inv, px, py)
            img = images_by_sprite.get(layer.sprite)
            if img is not None and not img.isNull():
                iy = int(math.floor(v))
                if 0 <= iy < img.height():
                    for u_src in iter_split_sample_u(u, img.width(), layer.split_x, layer.split_spacing_x):
                        ix = int(math.floor(u_src))
                        if 0 <= ix < img.width() and qAlpha(img.pixel(ix, iy)) >= alpha_threshold:
                            return layer, classify_layer_zone(layer.id, zones)
            else:
                sw, sh = layer.sprite_size
                if 0.0 <= v < sh and iter_split_sample_u(u, sw, layer.split_x, layer.split_spacing_x):
                    return layer, classify_layer_zone(layer.id, zones)
        return None, None

    hit = _probe(canvas_x, canvas_y)
    if hit[0] is not None or search_radius <= 0.0:
        return hit

    r = float(search_radius)
    d = r * 0.70710678
    for dx, dy in (
        (r, 0.0),
        (-r, 0.0),
        (0.0, r),
        (0.0, -r),
        (d, d),
        (-d, d),
        (d, -d),
        (-d, -d),
    ):
        hit = _probe(canvas_x + dx, canvas_y + dy)
        if hit[0] is not None:
            return hit
    return None, None


class SleepPetWidget(QWidget):
    """Frameless transparent always-on-top or embedded stage pet rendered at 60fps."""

    head_clicked = Signal()
    leg_clicked = Signal()
    state_changed = Signal(str)

    def __init__(
        self,
        manifest_path: str | Path | None = None,
        *,
        atlas_path: str | Path | None = None,
        tier: str | None = None,
        scale: float = DEFAULT_SCALE,
        start_timer: bool = True,
        paused: bool = False,
        watch_manifest: bool = True,
        embedded: bool = False,
        frame_interval_ms: int = FRAME_INTERVAL_MS,
        show_builtin_bubble: bool | None = None,
        preloaded_assets: PreloadedSleepPetAssets | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._embedded = bool(embedded)
        self._show_builtin_bubble = (not self._embedded) if show_builtin_bubble is None else bool(show_builtin_bubble)
        self._start_timer = bool(start_timer)
        if not self._embedded:
            self.setWindowFlags(Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_NoSystemBackground, True)
        self.setAutoFillBackground(False)
        self.setMouseTracking(False)

        self._manifest_path = Path(manifest_path) if manifest_path is not None else DEFAULT_MANIFEST_PATH
        self._atlas_path: Path | None = Path(atlas_path) if atlas_path else None
        self._tier_override: str | None = tier
        self._manifest_mtime_ns: int | None = None
        self._watch_manifest = watch_manifest
        self._reload_poll_acc = 0.0

        self._scale = clamp_scale(scale)
        self._canvas_width = 1280
        self._canvas_height = 720
        self._manifest: dict[str, Any] = {}
        self._tier_resolution: TierResolution | None = None
        self._sprite_images: dict[str, QImage] = {}
        self._sprite_pixmaps: dict[str, QPixmap] = {}
        self._sprite_sizes: dict[str, tuple[int, int]] = {}
        self._animator: RigAnimator | None = None

        # User-selected base slots for IDLE state (restored when temporary reactions / sleep end).
        self._base_slots: dict[str, str] = {
            "eye_slot": "eye_open",
            "mouth_slot": "mouth_cat",
            "blush_slot": "blush_normal",
            "fx_slot": "none",
        }
        self._sleep_mode = False
        self._auto_blink = True

        # Interactive transient timers & continuous animation clocks.
        self._head_reaction_remaining = 0.0
        self._bubble_duration = HEAD_REACTION_DURATION
        self._bubble_text = "喵~"
        self._leg_boost_remaining = 0.0
        self._leg_delight_remaining = 0.0
        self._anim_time = 0.0
        self._leg_phase = 0.0
        self._animate = True
        self._pose_overrides: dict[str, dict[str, Any]] | None = None
        self._last_layers: list[EvaluatedLayer] = []
        self._active_logical_slots: dict[str, str] = {}
        self._slot_fades: dict[str, dict[str, Any]] = {}

        # Drag & embedded click/render state.
        self._press_global_pos: QPointF | None = None
        self._press_local_pos: QPointF | None = None
        self._window_origin_pos: QPoint | None = None
        self._dragging = False
        self._embedded_click_handled = False
        self._embedded_frame_buf: QImage | None = None

        # Visibility-aware 3-tier cadence & embedded idle auto-sleep.
        self._base_frame_interval_ms = max(8, int(frame_interval_ms))
        self._ambient_throttled = False
        self._idle_elapsed_sec = 0.0
        self._idle_sleep_timeout_sec = EMBEDDED_IDLE_SLEEP_SEC

        if preloaded_assets is not None:
            self._apply_preloaded_assets(preloaded_assets, initialize_defaults=True)
        else:
            self.reload_rig(self._manifest_path, tier=self._tier_override, initialize_defaults=True)
        self._apply_window_size(keep_center=False)
        self.evaluate_current_layers()

        self._last_tick = time.monotonic()
        self._timer = QTimer(self)
        self._timer.setInterval(self._desired_frame_interval_ms())
        self._timer.timeout.connect(self._on_tick)
        if start_timer and not paused:
            self._timer.start()

    # ------------------------------------------------------------------
    # Properties & public state accessors
    # ------------------------------------------------------------------
    @property
    def scale_factor(self) -> float:
        return self._scale

    @property
    def canvas_size(self) -> tuple[int, int]:
        return self._canvas_width, self._canvas_height

    @property
    def sleep_mode(self) -> bool:
        return self._sleep_mode or (self._animator is not None and self._animator.current_state == "SLEEP")

    @property
    def current_state(self) -> str:
        return self._animator.current_state if self._animator is not None else "IDLE"

    @property
    def active_expression(self) -> str | None:
        return self._animator.active_expression if self._animator is not None else None

    @property
    def active_tier(self) -> str:
        if self._tier_resolution is not None:
            return self._tier_resolution.active_tier
        return str(self._manifest.get("active_tier", "local-1k"))

    @property
    def ambient_throttled(self) -> bool:
        return self._ambient_throttled

    @property
    def hot_zones(self) -> dict[str, list[str]]:
        if self._animator is not None:
            return self._animator.hot_zones
        return dict(DEFAULT_HOT_ZONES)

    @property
    def sprite_tiers(self) -> dict[str, str]:
        return dict(self._tier_resolution.sprite_tiers) if self._tier_resolution is not None else {}

    @property
    def head_reaction_remaining(self) -> float:
        return self._head_reaction_remaining

    @property
    def leg_boost_remaining(self) -> float:
        return self._leg_boost_remaining

    @property
    def last_layers(self) -> list[EvaluatedLayer]:
        return list(self._last_layers)

    def base_slots(self) -> dict[str, str]:
        return {
            "eye": self._base_slots.get("eye_slot", "eye_open"),
            "mouth": self._base_slots.get("mouth_slot", "mouth_cat"),
            "blush": self._base_slots.get("blush_slot", "blush_normal"),
            "fx": self._base_slots.get("fx_slot", "none"),
        }

    def effective_slots(self) -> dict[str, str]:
        """Compute active slots considering state, expression, reactions, and sleep mode."""
        assert self._animator is not None
        if self._animator.current_state == "IDLE" and not self._sleep_mode:
            eye = self._base_slots.get("eye_slot", "eye_open")
            mouth = self._base_slots.get("mouth_slot", "mouth_cat")
            blush = self._base_slots.get("blush_slot", "blush_normal")
            fx = self._base_slots.get("fx_slot", "none")
        else:
            expr_slots = self._animator.resolve_expression_slots()
            eye = expr_slots["eye_slot"]
            mouth = expr_slots["mouth_slot"]
            blush = expr_slots["blush_slot"]
            fx = expr_slots["fx_slot"]

        if self._sleep_mode or self._animator.current_state == "SLEEP":
            eye = "eye_closed"
            if fx in ("", "none"):
                fx = "fx_bubble"

        if self._leg_delight_remaining > 0.0 and self._head_reaction_remaining <= 0.0:
            eye = "eye_smile"
            fx = "fx_heart"

        if self._head_reaction_remaining > 0.0 and self._animator.current_state == "IDLE":
            eye = "eye_smile"
            mouth = "mouth_fang"
            fx = "fx_heart"

        return {"eye": eye, "mouth": mouth, "blush": blush, "fx": fx}

    def current_leg_speed_multiplier(self) -> float:
        return compute_leg_boost_multiplier(self._leg_boost_remaining)

    def current_leg_speed(self) -> float:
        base_speed = float(self._manifest.get("animation", {}).get("leg_speed", 1.0))
        state_mul = (
            float(self._animator.current_motion_profile().get("leg_speed_mul", 1.0))
            if self._animator is not None
            else 1.0
        )
        return base_speed * state_mul * self.current_leg_speed_multiplier()

    # ------------------------------------------------------------------
    # Rig & sprite loading / hot reload / tier hot-swap
    # ------------------------------------------------------------------
    def _resolve_atlas_candidate(self, target: Path, asset_name: str) -> Path | None:
        return _resolve_atlas_candidate_for(target, asset_name, self._atlas_path)

    def _apply_preloaded_assets(
        self,
        preloaded: PreloadedSleepPetAssets,
        *,
        initialize_defaults: bool = False,
    ) -> None:
        manifest = preloaded.manifest
        tier_res = preloaded.tier_resolution
        self._manifest_path = preloaded.manifest_path
        if preloaded.atlas_path is not None:
            self._atlas_path = preloaded.atlas_path
        self._manifest_mtime_ns = preloaded.manifest_mtime_ns
        self._manifest = manifest
        self._tier_resolution = tier_res
        canvas = manifest.get("canvas", {})
        self._canvas_width = int(canvas.get("width", 1280))
        self._canvas_height = int(canvas.get("height", 720))

        self._sprite_images = dict(preloaded.sprite_images)
        self._sprite_pixmaps = {
            name: QPixmap.fromImage(img)
            for name, img in preloaded.sprite_images.items()
        }
        self._sprite_sizes = dict(tier_res.sprite_sizes)

        if self._animator is None:
            self._animator = RigAnimator(
                manifest,
                sprite_sizes=tier_res.sprite_sizes,
                base_sprite_sizes=tier_res.base_sprite_sizes,
            )
        else:
            self._animator.sprite_sizes = dict(tier_res.sprite_sizes)
            self._animator.base_sprite_sizes = dict(tier_res.base_sprite_sizes)
            self._animator.update_manifest(manifest)

        if initialize_defaults:
            slots_cfg = manifest.get("slots", {})
            self._base_slots = {
                slot_key: normalize_slot_value(cfg.get("default"), default="none")
                for slot_key, cfg in slots_cfg.items()
                if isinstance(cfg, Mapping)
            }
            self._base_slots.setdefault("eye_slot", "eye_open")
            self._base_slots.setdefault("mouth_slot", "mouth_cat")
            self._base_slots.setdefault("blush_slot", "blush_normal")
            self._base_slots.setdefault("fx_slot", "none")

        if initialize_defaults or not self._active_logical_slots:
            self._slot_fades.clear()
            self._active_logical_slots = dict(self.effective_slots())

        if not self._embedded:
            self._apply_window_size(keep_center=True)
        self.evaluate_current_layers(force_slots=initialize_defaults)
        self.update()

    def _load_images_for_tier(self, manifest: dict[str, Any], target: Path, tier: str | None) -> tuple[TierResolution, dict[str, QImage], dict[str, QPixmap]]:
        tier_res = resolve_tier_assets(manifest, target, tier=tier)
        new_images: dict[str, QImage] = {}
        new_pixmaps: dict[str, QPixmap] = {}

        # Dev-first: load individual PNGs from disk whenever present.
        for name, png_path in tier_res.sprite_paths.items():
            if not png_path.is_file():
                continue
            img = QImage(str(png_path))
            if img.isNull():
                LOGGER.warning("Failed to load sprite image: %s", png_path)
                continue
            if img.format() != QImage.Format_ARGB32_Premultiplied:
                img = img.convertToFormat(QImage.Format_ARGB32_Premultiplied)
            new_images[name] = img
            new_pixmaps[name] = QPixmap.fromImage(img)

        # User-mode fallback: slice any missing sprites in memory from the single packed atlas.
        required_names = set(collect_required_sprite_names(manifest)) | set(tier_res.sprite_sizes.keys())
        missing_names = [name for name in sorted(required_names) if name not in new_images]
        if missing_names:
            atlas_spec = resolve_manifest_atlas_spec(manifest)
            if atlas_spec is not None:
                cand = self._resolve_atlas_candidate(target, atlas_spec["asset_name"])
                if cand is not None:
                    atlas_qimg = QImage(str(cand))
                    if atlas_qimg.isNull():
                        LOGGER.warning("Failed to load atlas image: %s", cand)
                    else:
                        missing_rects = {
                            name: atlas_spec["rects"][name]
                            for name in missing_names
                            if name in atlas_spec["rects"]
                        }
                        for name, img in slice_atlas_qimages(atlas_qimg, missing_rects).items():
                            new_images[name] = img
                            new_pixmaps[name] = QPixmap.fromImage(img)

        return tier_res, new_images, new_pixmaps

    def reload_rig(
        self,
        manifest_path: Path | None = None,
        *,
        tier: str | None = None,
        initialize_defaults: bool = False,
    ) -> bool:
        """Load or hot-reload manifest and active-tier PNG sprites into QPixmap/QImage caches."""
        target = Path(manifest_path) if manifest_path is not None else self._manifest_path
        raw_manifest = load_manifest(target)
        manifest = normalize_manifest(raw_manifest)
        chosen_tier = tier if tier is not None else self._tier_override
        if chosen_tier is None:
            chosen_tier = manifest["active_tier"]
        manifest["active_tier"] = chosen_tier

        tier_res, new_images, new_pixmaps = self._load_images_for_tier(manifest, target, chosen_tier)

        self._manifest_path = target
        try:
            self._manifest_mtime_ns = target.stat().st_mtime_ns
        except OSError:
            self._manifest_mtime_ns = None

        self._manifest = manifest
        self._tier_resolution = tier_res
        canvas = manifest.get("canvas", {})
        self._canvas_width = int(canvas.get("width", 1280))
        self._canvas_height = int(canvas.get("height", 720))

        self._sprite_images = new_images
        self._sprite_pixmaps = new_pixmaps
        self._sprite_sizes = dict(tier_res.sprite_sizes)

        if self._animator is None:
            self._animator = RigAnimator(
                manifest,
                sprite_sizes=tier_res.sprite_sizes,
                base_sprite_sizes=tier_res.base_sprite_sizes,
            )
        else:
            self._animator.sprite_sizes = dict(tier_res.sprite_sizes)
            self._animator.base_sprite_sizes = dict(tier_res.base_sprite_sizes)
            self._animator.update_manifest(manifest)

        if initialize_defaults:
            slots_cfg = manifest.get("slots", {})
            self._base_slots = {
                slot_key: normalize_slot_value(cfg.get("default"), default="none")
                for slot_key, cfg in slots_cfg.items()
                if isinstance(cfg, Mapping)
            }
            self._base_slots.setdefault("eye_slot", "eye_open")
            self._base_slots.setdefault("mouth_slot", "mouth_cat")
            self._base_slots.setdefault("blush_slot", "blush_normal")
            self._base_slots.setdefault("fx_slot", "none")

        if initialize_defaults or not self._active_logical_slots:
            self._slot_fades.clear()
            self._active_logical_slots = dict(self.effective_slots())

        if not self._embedded:
            self._apply_window_size(keep_center=True)
        self.evaluate_current_layers(force_slots=initialize_defaults)
        self.update()
        return True

    def set_tier(self, tier_name: str) -> str:
        """Hot-swap asset tier (e.g. ``local-1k`` -> ``flow-2k``) without drift."""
        tiers = self._manifest.get("tiers") or {}
        if tier_name not in tiers:
            raise ValueError(f"Unknown tier {tier_name!r}; available: {sorted(tiers)}")
        self._tier_override = tier_name
        self.reload_rig(self._manifest_path, tier=tier_name, initialize_defaults=False)
        return self.active_tier

    def _poll_manifest_mtime(self, dt: float) -> None:
        if not self._watch_manifest:
            return
        self._reload_poll_acc += dt
        if self._reload_poll_acc < RELOAD_POLL_INTERVAL_SEC:
            return
        self._reload_poll_acc = 0.0
        try:
            mtime_ns = self._manifest_path.stat().st_mtime_ns
        except OSError:
            return
        if self._manifest_mtime_ns is not None and mtime_ns == self._manifest_mtime_ns:
            return
        try:
            self.reload_rig(self._manifest_path, tier=self._tier_override, initialize_defaults=False)
        except (OSError, json.JSONDecodeError, KeyError, ValueError) as exc:
            LOGGER.warning("Skipped hot-reload while manifest was updating: %s", exc)

    # ------------------------------------------------------------------
    # State machine, expressions, slots & interactive reactions
    # ------------------------------------------------------------------
    def set_slot(self, slot_name: str, value: str) -> None:
        """Update a base expression/fx slot from menu or API."""
        slot_key = _SHORT_TO_SLOT_KEY.get(slot_name, slot_name)
        slots_cfg = self._manifest.get("slots") or {}
        if slot_key not in slots_cfg:
            raise ValueError(f"Unknown slot name: {slot_name!r}")

        norm_val = normalize_slot_value(value)
        self._base_slots[slot_key] = norm_val

        assert self._animator is not None
        if slot_key == "eye_slot" and self.sleep_mode and norm_val != "eye_closed":
            self._sleep_mode = False
            self._animator.set_state("IDLE")
        elif self._animator.current_state != "IDLE":
            self._animator.set_state("IDLE")

        self._sync_timer_and_clamp_tick()
        self.evaluate_current_layers()
        self.update()

    def set_expression(self, expr_name: str) -> dict[str, str]:
        """Apply a named expression preset from ``manifest['expressions']``."""
        assert self._animator is not None
        self._idle_elapsed_sec = 0.0
        resolved = self._animator.set_expression(expr_name)
        if expr_name == "sleep_deep":
            self._sleep_mode = True
            if self._animator.current_state != "SLEEP":
                self._animator.set_state("SLEEP", expression=expr_name)
        else:
            if self._sleep_mode or self._animator.current_state == "SLEEP":
                self._sleep_mode = False
                self._animator.set_state("IDLE", expression=expr_name)
            if self._animator.current_state == "IDLE":
                self._base_slots.update(resolved)
        self._sync_timer_and_clamp_tick()
        self.evaluate_current_layers()
        self.update()
        return resolved

    def set_state(
        self,
        state_name: str,
        force: bool = False,
        *,
        expression: str | None = None,
        duration_ms: float | None = None,
    ) -> str:
        """Transition state machine to ``state_name``."""
        assert self._animator is not None
        self._idle_elapsed_sec = 0.0
        self._animator.set_state(
            state_name, force=force, expression=expression, duration_ms=duration_ms
        )
        self._sleep_mode = state_name == "SLEEP"
        if state_name != "HAPPY":
            self._head_reaction_remaining = 0.0
        if state_name == "SLEEP":
            self._leg_delight_remaining = 0.0
        self._sync_timer_and_clamp_tick()
        self.evaluate_current_layers(force_slots=force)
        self.update()
        self.state_changed.emit(self._animator.current_state)
        return self._animator.current_state

    def dispatch_event(self, event_name: str) -> dict[str, Any]:
        """Dispatch a CGS event defined in ``manifest['cgs_event_map']``."""
        assert self._animator is not None
        self._idle_elapsed_sec = 0.0
        res = self._animator.dispatch_event(event_name)
        self._sleep_mode = res["state"] == "SLEEP"
        bubble = res.get("bubble_text")
        if bubble:
            dur_ms = res.get("duration_ms") or (HEAD_REACTION_DURATION * 1000.0)
            self._bubble_text = str(bubble)
            self._bubble_duration = max(0.2, float(dur_ms) / 1000.0)
            self._head_reaction_remaining = self._bubble_duration
        else:
            self._head_reaction_remaining = 0.0
        if res["state"] == "SLEEP":
            self._leg_delight_remaining = 0.0
        self._sync_timer_and_clamp_tick()
        self.evaluate_current_layers()
        self.update()
        self.state_changed.emit(self._animator.current_state)
        return res

    def _desired_frame_interval_ms(self) -> int:
        if self._embedded and self.sleep_mode:
            return max(self._base_frame_interval_ms, QUIESCENT_SLEEP_INTERVAL_MS)
        if self._ambient_throttled:
            return max(self._base_frame_interval_ms, AMBIENT_FRAME_INTERVAL_MS)
        return self._base_frame_interval_ms

    def _sync_timer_interval(self) -> None:
        if not hasattr(self, "_timer"):
            return
        target = self._desired_frame_interval_ms()
        if self._timer.interval() != target:
            self._timer.setInterval(target)

    def _sync_timer_and_clamp_tick(self) -> None:
        """Sync timer interval and clamp stale ``_last_tick`` so wake frames do not leap."""
        self._sync_timer_interval()
        now = time.monotonic()
        if now - self._last_tick > 0.025:
            self._last_tick = now

    def set_ambient_throttle(self, enabled: bool) -> None:
        """Throttle animation to low-power ambient FPS (~18fps) when unfocused but visible."""
        flag = bool(enabled)
        if self._ambient_throttled == flag:
            return
        self._ambient_throttled = flag
        if not flag:
            self._idle_elapsed_sec = 0.0
        self._last_tick = time.monotonic()
        self._sync_timer_interval()

    def set_paused(self, paused: bool) -> None:
        """Pause or resume the animation tick timer without leaking elapsed dt."""
        if paused:
            self._timer.stop()
            return
        self._last_tick = time.monotonic()
        self._sync_timer_interval()
        if self._start_timer and not self._timer.isActive():
            self._timer.start()

    def set_sleep_mode(self, enabled: bool) -> None:
        """Enable or disable sleep mode while preserving user base slots."""
        self._sleep_mode = bool(enabled)
        self._idle_elapsed_sec = 0.0
        assert self._animator is not None
        if self._sleep_mode:
            self._head_reaction_remaining = 0.0
            self._leg_delight_remaining = 0.0
            self._animator.set_state("SLEEP")
        else:
            self._animator.set_state("IDLE")
        self._sync_timer_and_clamp_tick()
        self.evaluate_current_layers()
        self.update()

    def set_builtin_bubble_enabled(self, enabled: bool) -> None:
        """Enable or disable the pet's built-in floating '喵~' speech bubble."""
        self._show_builtin_bubble = bool(enabled)
        self.update()

    def trigger_head_reaction(self) -> None:
        """Trigger happy head-pat reaction: smile + fang + heart + floating '喵~' bubble."""
        self.dispatch_event("HEADPAT")

    def trigger_leg_boost(self) -> None:
        """Trigger smooth 2.8x leg-kick speed boost + brief happy delight."""
        self._sleep_mode = False
        self._idle_elapsed_sec = 0.0
        if self._animator is not None and self._animator.current_state == "SLEEP":
            self._animator.set_state("IDLE")
        self._leg_boost_remaining = LEG_BOOST_DURATION
        self._leg_delight_remaining = LEG_DELIGHT_DURATION
        self._sync_timer_and_clamp_tick()
        self.evaluate_current_layers()
        self.update()

    def set_scale(self, scale: float, *, keep_center: bool = True) -> float:
        """Resize window to clamped scale factor, optionally keeping center steady."""
        clamped = clamp_scale(scale)
        if abs(clamped - self._scale) < 1e-6:
            return self._scale
        self._scale = clamped
        self._apply_window_size(keep_center=keep_center)
        self.update()
        return self._scale

    def zoom_by_wheel(self, angle_delta_y: int) -> float:
        """Zoom pet scale smoothly from mouse wheel delta."""
        if angle_delta_y > 0:
            return self.set_scale(self._scale * WHEEL_ZOOM_IN_FACTOR, keep_center=True)
        if angle_delta_y < 0:
            return self.set_scale(self._scale * WHEEL_ZOOM_OUT_FACTOR, keep_center=True)
        return self._scale

    def _apply_window_size(self, *, keep_center: bool) -> None:
        if self._embedded:
            return
        new_w = max(1, int(round(self._canvas_width * self._scale)))
        new_h = max(1, int(round(self._canvas_height * self._scale)))
        if keep_center and self.width() > 0 and self.height() > 0:
            old_center = self.geometry().center()
            self.resize(new_w, new_h)
            new_top_left = QPoint(old_center.x() - new_w // 2, old_center.y() - new_h // 2)
            self.move(new_top_left)
        else:
            self.resize(new_w, new_h)

    # ------------------------------------------------------------------
    # Continuous 60fps stepping & evaluation
    # ------------------------------------------------------------------
    def _on_tick(self) -> None:
        now = time.monotonic()
        dt = max(0.0, min(0.1, now - self._last_tick))
        self._last_tick = now
        self.advance(dt)

    def advance(self, dt: float) -> list[EvaluatedLayer]:
        """Advance timers, state transitions, and continuous animation phase by ``dt`` seconds."""
        dt = max(0.0, float(dt))
        if self._head_reaction_remaining > 0.0:
            self._head_reaction_remaining = max(0.0, self._head_reaction_remaining - dt)
        if self._leg_boost_remaining > 0.0:
            self._leg_boost_remaining = max(0.0, self._leg_boost_remaining - dt)
        if self._leg_delight_remaining > 0.0:
            self._leg_delight_remaining = max(0.0, self._leg_delight_remaining - dt)

        speed_mult = self.current_leg_speed_multiplier()
        assert self._animator is not None
        prev_state = self._animator.current_state
        self._anim_time, self._leg_phase = self._animator.step(
            dt,
            speed_scale=speed_mult,
            sleep_mode=self._sleep_mode,
        )
        self._sleep_mode = self._animator.current_state == "SLEEP"

        if (
            self._embedded
            and self._idle_sleep_timeout_sec > 0.0
            and self._animator.current_state == "IDLE"
            and self._head_reaction_remaining <= 0.0
            and self._leg_boost_remaining <= 0.0
            and self._leg_delight_remaining <= 0.0
        ):
            self._idle_elapsed_sec += dt
            if self._idle_elapsed_sec >= self._idle_sleep_timeout_sec:
                self._idle_elapsed_sec = 0.0
                self._animator.dispatch_event("IDLE_TIMEOUT")
                self._sleep_mode = self._animator.current_state == "SLEEP"
        else:
            self._idle_elapsed_sec = 0.0

        if self._animator.current_state != prev_state:
            if self._animator.current_state != "HAPPY":
                self._head_reaction_remaining = 0.0
            self.state_changed.emit(self._animator.current_state)
        self._sync_timer_interval()

        self._advance_slot_fades(dt)
        self._poll_manifest_mtime(dt)
        layers = self.evaluate_current_layers()
        self.update()
        return layers

    def _slot_in_alpha(self, short_key: str) -> float:
        fade = self._slot_fades.get(short_key)
        if not fade:
            return 1.0
        u = max(0.0, min(1.0, fade["elapsed"] / max(1e-6, fade["duration"])))
        if short_key == "fx":
            return smoothstep(u)
        return smoothstep(min(1.0, u * 1.4))

    def _advance_slot_fades(self, dt: float) -> None:
        if not self._slot_fades or dt <= 0.0:
            return
        expired: list[str] = []
        for sk, fade in self._slot_fades.items():
            fade["elapsed"] += dt
            if fade["elapsed"] >= fade["duration"]:
                expired.append(sk)
        for sk in expired:
            del self._slot_fades[sk]

    def _sync_slot_fades(self, slots: Mapping[str, str], *, force: bool = False) -> None:
        if force or not self._animate or self._animator is None:
            self._slot_fades.clear()
            self._active_logical_slots = {
                sk: normalize_slot_value(slots.get(sk)) for sk in _SLOT_NODE_IDS
            }
            return

        if not self._active_logical_slots:
            self._active_logical_slots = {
                sk: normalize_slot_value(slots.get(sk)) for sk in _SLOT_NODE_IDS
            }
            return

        for sk in _SLOT_NODE_IDS:
            new_sp = normalize_slot_value(slots.get(sk))
            old_sp = normalize_slot_value(self._active_logical_slots.get(sk))
            if new_sp == old_sp:
                continue
            existing = self._slot_fades.get(sk)
            if existing is not None and not existing.get("rendered", False):
                if new_sp == existing["old_sprite"]:
                    del self._slot_fades[sk]
                else:
                    existing["new_sprite"] = new_sp
                    existing["elapsed"] = 0.0
            else:
                start_alpha = self._slot_in_alpha(sk) if existing is not None else 1.0
                if old_sp != "none" or new_sp != "none":
                    self._slot_fades[sk] = {
                        "old_sprite": old_sp,
                        "new_sprite": new_sp,
                        "elapsed": 0.0,
                        "duration": _SLOT_CROSSFADE_DURATIONS.get(sk, 0.12),
                        "start_alpha": start_alpha,
                        "rendered": False,
                    }
            self._active_logical_slots[sk] = new_sp

    def _build_outgoing_fade_layer(
        self,
        node_id: str,
        short_key: str,
        fade: Mapping[str, Any],
        parent_jt: tuple[float, float, float, float, float, float],
    ) -> EvaluatedLayer | None:
        assert self._animator is not None
        old_sp = str(fade.get("old_sprite") or "")
        if old_sp in ("", "none"):
            return None
        u = max(0.0, min(1.0, fade["elapsed"] / max(1e-6, fade["duration"])))
        e = smoothstep(u)
        out_alpha = float(fade.get("start_alpha", 1.0)) * (1.0 - e)
        if out_alpha <= 0.005:
            return None
        out_scale = (1.0 - 0.12 * e) if short_key == "fx" else 1.0
        return self._animator.evaluate_sprite_layer(
            node_id,
            old_sp,
            parent_jt,
            t=self._anim_time,
            sleep_mode=self.sleep_mode,
            pose_overrides=self._pose_overrides,
            animate=self._animate,
            opacity_mul=out_alpha,
            scale_mul=out_scale,
        )

    def _compose_paint_layers(self) -> list[EvaluatedLayer]:
        if not self._slot_fades or self._animator is None or not self._animate:
            return self._last_layers

        parent_joints = {layer.id: layer.joint_transform for layer in self._last_layers}
        head_joint = parent_joints.get("head", AFFINE_IDENTITY)
        nodes = self._animator.manifest.get("nodes") or []
        node_index_map = {n["id"]: (idx, n) for idx, n in enumerate(nodes) if isinstance(n, Mapping) and "id" in n}
        fade_by_node = {_SLOT_NODE_IDS[sk]: (sk, fade) for sk, fade in self._slot_fades.items()}

        items: list[tuple[float, int, int, EvaluatedLayer]] = []
        seen_nodes: set[str] = set()

        for layer in self._last_layers:
            node_idx = node_index_map.get(layer.id, (999, {}))[0]
            fade_entry = fade_by_node.get(layer.id)
            if fade_entry is None:
                items.append((layer.z, node_idx, 1, layer))
                continue

            sk, fade = fade_entry
            fade["rendered"] = True
            u = max(0.0, min(1.0, fade["elapsed"] / max(1e-6, fade["duration"])))
            e = smoothstep(u)
            parent_jt = parent_joints.get(
                layer.parent,
                head_joint if layer.parent == "head" else AFFINE_IDENTITY,
            )

            ghost = self._build_outgoing_fade_layer(layer.id, sk, fade, parent_jt)
            if ghost is not None:
                items.append((ghost.z, node_idx, 0, ghost))

            in_alpha = e if sk == "fx" else smoothstep(min(1.0, u * 1.4))
            in_scale = (0.88 + 0.12 * e) if sk == "fx" else 1.0
            if sk == "fx" and abs(in_scale - 1.0) > 1e-4:
                scaled_in = self._animator.evaluate_sprite_layer(
                    layer.id,
                    layer.sprite,
                    parent_jt,
                    t=self._anim_time,
                    sleep_mode=self.sleep_mode,
                    pose_overrides=self._pose_overrides,
                    animate=self._animate,
                    opacity_mul=in_alpha,
                    scale_mul=in_scale,
                )
                in_layer = scaled_in or layer
            else:
                in_layer = _dc_replace(
                    layer,
                    opacity=max(0.0, min(1.0, layer.opacity * in_alpha)),
                )
            items.append((in_layer.z, node_idx, 1, in_layer))
            seen_nodes.add(layer.id)

        for nid, (sk, fade) in fade_by_node.items():
            if nid in seen_nodes:
                continue
            fade["rendered"] = True
            node_idx, ncfg = node_index_map.get(nid, (999, {}))
            parent_id = ncfg.get("parent")
            parent_jt = parent_joints.get(
                parent_id,
                head_joint if parent_id == "head" else AFFINE_IDENTITY,
            )
            ghost = self._build_outgoing_fade_layer(nid, sk, fade, parent_jt)
            if ghost is not None:
                items.append((ghost.z, node_idx, 0, ghost))

        items.sort(key=lambda it: (it[0], it[1], it[2]))
        return [it[3] for it in items]

    def evaluate_current_layers(self, *, force_slots: bool = False) -> list[EvaluatedLayer]:
        """Evaluate current rig layers via RigAnimator."""
        assert self._animator is not None
        slots = self.effective_slots()
        self._sync_slot_fades(slots, force=force_slots)
        self._last_layers = self._animator.evaluate(
            self._anim_time,
            eye=slots["eye"],
            mouth=slots["mouth"],
            blush=slots["blush"],
            fx=slots["fx"],
            leg_phase=self._leg_phase,
            auto_blink=self._auto_blink,
            sleep_mode=self.sleep_mode,
            pose_overrides=self._pose_overrides,
            animate=self._animate,
        )
        return self._last_layers

    def _embedded_canvas_size(self) -> tuple[int, int]:
        """Include extended-leg right margin when fitting embedded widget cleanly."""
        return max(1, int(self._canvas_width)) + 56, max(1, int(self._canvas_height))

    def _paint_layout_metrics(
        self,
        width: int | None = None,
        height: int | None = None,
    ) -> tuple[float, float, float]:
        """Return ``(draw_scale, offset_x, offset_y)`` in widget coordinates."""
        if not self._embedded:
            return self._scale, 0.0, 0.0
        ww = max(1, int(width if width is not None else self.width()))
        hh = max(1, int(height if height is not None else self.height()))
        cw, ch = self._embedded_canvas_size()
        draw_scale = max(0.05, min(MAX_SCALE, min(ww / float(cw), hh / float(ch))))
        rw = cw * draw_scale
        rh = ch * draw_scale
        offset_x = (ww - rw) * 0.5
        offset_y = max(0.0, hh - rh)
        return draw_scale, offset_x, offset_y

    # ------------------------------------------------------------------
    # Hit testing
    # ------------------------------------------------------------------
    def _embedded_hit_search_radius(self, draw_scale: float) -> float:
        if not self._embedded:
            return 0.0
        return max(8.0, min(20.0, 2.5 / max(0.05, draw_scale)))

    def hit_test_layer(self, widget_x: float, widget_y: float) -> EvaluatedLayer | None:
        draw_scale, offset_x, offset_y = self._paint_layout_metrics()
        canvas_x = (widget_x - offset_x) / draw_scale
        canvas_y = (widget_y - offset_y) / draw_scale
        layer, _ = hit_test_layers(
            self._last_layers,
            canvas_x,
            canvas_y,
            self._sprite_images,
            hot_zones=self.hot_zones,
            search_radius=self._embedded_hit_search_radius(draw_scale),
        )
        return layer

    def hit_test_zone(self, widget_x: float, widget_y: float) -> str | None:
        draw_scale, offset_x, offset_y = self._paint_layout_metrics()
        canvas_x = (widget_x - offset_x) / draw_scale
        canvas_y = (widget_y - offset_y) / draw_scale
        _, zone = hit_test_layers(
            self._last_layers,
            canvas_x,
            canvas_y,
            self._sprite_images,
            hot_zones=self.hot_zones,
            search_radius=self._embedded_hit_search_radius(draw_scale),
        )
        return zone

    # ------------------------------------------------------------------
    # Painting & offscreen export
    # ------------------------------------------------------------------
    def paint_pet(
        self,
        painter: QPainter,
        scale: float | None = None,
        *,
        include_bubble: bool = True,
    ) -> None:
        """Render the rig layers and optional floating speech bubble onto ``painter``."""
        s = self._scale if scale is None else max(0.05, min(MAX_SCALE, float(scale)))
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setRenderHint(QPainter.SmoothPixmapTransform, True)

        painter.save()
        painter.scale(s, s)
        for layer in self._compose_paint_layers():
            if not layer.visible:
                continue
            pixmap = self._sprite_pixmaps.get(layer.sprite)
            if pixmap is None or pixmap.isNull():
                continue
            painter.save()
            a, b, c, d, tx, ty = layer.transform
            painter.setTransform(QTransform(a, b, c, d, tx, ty), combine=True)
            if layer.opacity < 1.0:
                painter.setOpacity(max(0.0, min(1.0, layer.opacity)))
            spx = layer.split_x
            gap = layer.split_spacing_x
            if spx > 0.0 and abs(gap) > 1e-4 and spx < pixmap.width():
                half = 0.5 * gap
                pw = float(pixmap.width())
                ph = float(pixmap.height())
                painter.drawPixmap(QRectF(-half, 0.0, spx, ph), pixmap, QRectF(0.0, 0.0, spx, ph))
                painter.drawPixmap(QRectF(spx + half, 0.0, pw - spx, ph), pixmap, QRectF(spx, 0.0, pw - spx, ph))
            else:
                painter.drawPixmap(0, 0, pixmap)
            painter.restore()

        if include_bubble and self._show_builtin_bubble and self._head_reaction_remaining > 0.0:
            self._paint_meow_bubble(painter)
        painter.restore()

    def _find_head_anchor_canvas(self) -> tuple[float, float]:
        for layer in self._last_layers:
            if layer.id == "head":
                jx, jy = layer.joint_world
                return jx + 172.0, jy - 352.0
        return self._canvas_width * 0.34, self._canvas_height * 0.10

    def _paint_meow_bubble(self, painter: QPainter) -> None:
        opacity, drift_y = compute_bubble_state(self._head_reaction_remaining, self._bubble_duration)
        if opacity <= 0.01:
            return

        ax, ay = self._find_head_anchor_canvas()
        bubble_w = 136.0
        bubble_h = 58.0
        margin = 16.0
        bx = max(margin, min(self._canvas_width - bubble_w - margin, ax))
        by = max(margin, min(self._canvas_height - bubble_h - 24.0, ay + drift_y))
        rect = QRectF(bx, by, bubble_w, bubble_h)

        painter.save()
        painter.setOpacity(opacity)

        path = QPainterPath()
        path.addRoundedRect(rect, 24.0, 24.0)

        tail = QPainterPath()
        tail.moveTo(bx + 18.0, by + bubble_h - 4.0)
        tail.lineTo(bx - 12.0, by + bubble_h + 16.0)
        tail.lineTo(bx + 36.0, by + bubble_h - 2.0)
        tail.closeSubpath()
        path = path.united(tail)

        painter.setBrush(QColor(255, 250, 246, 236))
        painter.setPen(QPen(QColor("#43302F"), 3.2, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        painter.drawPath(path)

        font = QFont(_resolve_bubble_font_family(), 24, QFont.Bold)
        painter.setFont(font)
        painter.setPen(QColor("#43302F"))
        painter.drawText(rect, Qt.AlignCenter, self._bubble_text)
        painter.restore()

    def _paint_embedded_bubble(
        self,
        painter: QPainter,
        draw_scale: float,
        offset_x: float,
        offset_y: float,
        ww: int,
        hh: int,
    ) -> None:
        opacity, drift_y = compute_bubble_state(self._head_reaction_remaining, self._bubble_duration)
        if opacity <= 0.01:
            return
        ax, ay = self._find_head_anchor_canvas()
        text = self._bubble_text or "喵~"
        bubble_w = max(54.0, min(float(ww) - 12.0, 22.0 + len(text) * 11.0))
        bubble_h = 24.0
        margin = 6.0
        bx = max(margin, min(float(ww) - bubble_w - margin, offset_x + ax * draw_scale - bubble_w * 0.25))
        by = max(margin, min(float(hh) - bubble_h - 10.0, offset_y + (ay + drift_y) * draw_scale - 6.0))
        rect = QRectF(bx, by, bubble_w, bubble_h)

        painter.save()
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setOpacity(opacity)
        path = QPainterPath()
        path.addRoundedRect(rect, 11.0, 11.0)
        tail = QPainterPath()
        tail.moveTo(bx + 12.0, by + bubble_h - 2.0)
        tail.lineTo(bx + 2.0, by + bubble_h + 7.0)
        tail.lineTo(bx + 22.0, by + bubble_h - 1.0)
        tail.closeSubpath()
        path = path.united(tail)
        painter.setBrush(QColor(255, 250, 246, 238))
        painter.setPen(QPen(QColor("#43302F"), 1.6, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        painter.drawPath(path)
        font = QFont(_resolve_bubble_font_family(), 10, QFont.Bold)
        painter.setFont(font)
        painter.setPen(QColor("#43302F"))
        painter.drawText(rect, Qt.AlignCenter, text)
        painter.restore()

    def _render_embedded_buffer(self, draw_scale: float) -> QImage:
        """Render embedded frame into a reused 2x supersampled buffer to avoid per-frame 1336x720 allocation."""
        cw, ch = self._embedded_canvas_size()
        buf_scale = min(1.0, max(0.1, draw_scale * 2.0))
        buf_w = max(1, int(round(cw * buf_scale)))
        buf_h = max(1, int(round(ch * buf_scale)))
        buf = self._embedded_frame_buf
        if buf is None or buf.width() != buf_w or buf.height() != buf_h:
            buf = QImage(buf_w, buf_h, QImage.Format_ARGB32_Premultiplied)
            self._embedded_frame_buf = buf
        buf.fill(Qt.transparent)
        bp = QPainter(buf)
        self.paint_pet(bp, buf_scale, include_bubble=False)
        bp.end()
        return buf

    def paintEvent(self, event) -> None:  # noqa: N802
        if self._embedded:
            draw_scale, offset_x, offset_y = self._paint_layout_metrics()
            cw, ch = self._embedded_canvas_size()
            buf = self._render_embedded_buffer(draw_scale)
            painter = QPainter(self)
            painter.setRenderHint(QPainter.SmoothPixmapTransform, True)
            painter.drawImage(QRectF(offset_x, offset_y, cw * draw_scale, ch * draw_scale), buf)
            if self._show_builtin_bubble and self._head_reaction_remaining > 0.0:
                self._paint_embedded_bubble(painter, draw_scale, offset_x, offset_y, self.width(), self.height())
            painter.end()
            return
        if self._scale < 0.95:
            img = self.render_to_image(self._scale)
            painter = QPainter(self)
            painter.drawImage(0, 0, img)
            painter.end()
        else:
            painter = QPainter(self)
            self.paint_pet(painter, self._scale)
            painter.end()

    def render_to_image(
        self,
        scale: float | None = None,
        *,
        include_bubble: bool = True,
    ) -> QImage:
        """Render current pet frame into a transparent ARGB32_Premultiplied QImage."""
        s = self._scale if scale is None else max(0.05, min(MAX_SCALE, float(scale)))
        cw, ch = self._embedded_canvas_size() if self._embedded else (self._canvas_width, self._canvas_height)
        w = max(1, int(round(cw * s)))
        h = max(1, int(round(ch * s)))
        if s < 0.95:
            full = QImage(
                cw,
                ch,
                QImage.Format_ARGB32_Premultiplied,
            )
            full.fill(Qt.transparent)
            painter = QPainter(full)
            self.paint_pet(painter, 1.0, include_bubble=include_bubble)
            painter.end()
            return full.scaled(w, h, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
        image = QImage(w, h, QImage.Format_ARGB32_Premultiplied)
        image.fill(Qt.transparent)
        painter = QPainter(image)
        self.paint_pet(painter, s, include_bubble=include_bubble)
        painter.end()
        return image

    def closeEvent(self, event) -> None:  # noqa: N802
        self._timer.stop()
        super().closeEvent(event)

    # ------------------------------------------------------------------
    # Mouse & dynamic context menu interactions
    # ------------------------------------------------------------------
    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.LeftButton:
            if self._embedded:
                self._embedded_click_handled = True
                pos = event.position()
                self.handle_click_at(pos.x(), pos.y())
                event.accept()
                return
            self._press_global_pos = event.globalPosition()
            self._press_local_pos = event.position()
            self._window_origin_pos = self.frameGeometry().topLeft()
            self._dragging = False
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if (
            not self._embedded
            and (event.buttons() & Qt.LeftButton)
            and self._press_global_pos is not None
            and self._window_origin_pos is not None
        ):
            delta = event.globalPosition() - self._press_global_pos
            if not self._dragging and math.hypot(delta.x(), delta.y()) > DRAG_THRESHOLD_PX:
                self._dragging = True
            if self._dragging:
                target = self._window_origin_pos + QPoint(round(delta.x()), round(delta.y()))
                self.move(target)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.LeftButton:
            if self._embedded:
                self._embedded_click_handled = False
                event.accept()
                return
            was_dragging = self._dragging
            self._press_global_pos = None
            self._press_local_pos = None
            self._window_origin_pos = None
            self._dragging = False
            if not was_dragging:
                pos = event.position()
                self.handle_click_at(pos.x(), pos.y())
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def handle_click_at(self, widget_x: float, widget_y: float) -> str | None:
        """Process a left-click at widget coordinates and return hit zone."""
        self._idle_elapsed_sec = 0.0
        zone = self.hit_test_zone(widget_x, widget_y)
        if zone == "head":
            self.trigger_head_reaction()
            self.head_clicked.emit()
        elif zone == "legs":
            self.trigger_leg_boost()
            self.leg_clicked.emit()
        elif zone == "torso" and self._embedded and self.sleep_mode:
            self.dispatch_event("WAKE_UP")
        return zone

    def wheelEvent(self, event) -> None:  # noqa: N802
        if self._embedded:
            super().wheelEvent(event)
            return
        delta_y = event.angleDelta().y()
        if delta_y != 0:
            self.zoom_by_wheel(delta_y)
            event.accept()
            return
        super().wheelEvent(event)

    def _add_slot_submenu(
        self,
        parent_menu: QMenu,
        title: str,
        slot_key: str,
        options: list[str],
        current_value: str,
    ) -> QMenu:
        sub = parent_menu.addMenu(title)
        group = QActionGroup(sub)
        group.setExclusive(True)
        for opt in options:
            action = QAction(format_option_label(opt), sub)
            action.setCheckable(True)
            action.setChecked(opt == current_value)
            action.setData(opt)
            action.triggered.connect(lambda _checked=False, s=slot_key, v=opt: self.set_slot(s, v))
            group.addAction(action)
            sub.addAction(action)
        return sub

    def build_context_menu(self) -> QMenu:
        """Construct the right-click context menu dynamically from rig_manifest.json."""
        menu = QMenu(self)

        # 1. State Machine submenu
        states_cfg = self._manifest.get("states") or {}
        if states_cfg:
            state_sub = menu.addMenu("状态切换 (States)")
            state_group = QActionGroup(state_sub)
            state_group.setExclusive(True)
            cur_state = self.current_state
            for sname, scfg in states_cfg.items():
                label = str(scfg.get("label") or sname) if isinstance(scfg, Mapping) else str(sname)
                act = QAction(label, state_sub)
                act.setCheckable(True)
                act.setChecked(sname == cur_state)
                act.setData(sname)
                act.triggered.connect(lambda _checked=False, st=sname: self.set_state(st))
                state_group.addAction(act)
                state_sub.addAction(act)

        # 2. Expression presets submenu
        exprs_cfg = self._manifest.get("expressions") or {}
        if exprs_cfg:
            expr_sub = menu.addMenu("表情预设 (Expressions)")
            expr_group = QActionGroup(expr_sub)
            expr_group.setExclusive(True)
            cur_expr = self.active_expression
            for ename, ecfg in exprs_cfg.items():
                label = str(ecfg.get("label") or ename) if isinstance(ecfg, Mapping) else str(ename)
                act = QAction(label, expr_sub)
                act.setCheckable(True)
                act.setChecked(ename == cur_expr)
                act.setData(ename)
                act.triggered.connect(lambda _checked=False, ex=ename: self.set_expression(ex))
                expr_group.addAction(act)
                expr_sub.addAction(act)

        menu.addSeparator()

        # 3. Dynamic 4-slot individual pickers from manifest['slots']
        slots_cfg = self._manifest.get("slots") or {}
        eff_slots = self.effective_slots()
        for slot_key, cfg in slots_cfg.items():
            if not isinstance(cfg, Mapping):
                continue
            opts = [str(o) for o in (cfg.get("options") or [])]
            short_key = _SLOT_KEY_TO_SHORT.get(slot_key, slot_key)
            current_val = eff_slots.get(short_key, self._base_slots.get(slot_key, str(cfg.get("default", ""))))
            title = _SLOT_MENU_TITLES.get(slot_key, slot_key)
            self._add_slot_submenu(menu, title, slot_key, opts, current_val)

        menu.addSeparator()

        # 4. Dynamic asset tier switcher (standalone / dev mode only)
        tiers_cfg = self._manifest.get("tiers") or {}
        if tiers_cfg and not self._embedded:
            tier_sub = menu.addMenu("资产档位 (Tier)")
            tier_group = QActionGroup(tier_sub)
            tier_group.setExclusive(True)
            cur_tier = self.active_tier
            for tname, tcfg in tiers_cfg.items():
                label = str(tcfg.get("label") or tname) if isinstance(tcfg, Mapping) else str(tname)
                act = QAction(label, tier_sub)
                act.setCheckable(True)
                act.setChecked(tname == cur_tier)
                act.setData(tname)
                act.triggered.connect(lambda _checked=False, tn=tname: self.set_tier(tn))
                tier_group.addAction(act)
                tier_sub.addAction(act)

        sleep_action = QAction("睡眠模式 (Sleep Mode)", menu)
        sleep_action.setCheckable(True)
        sleep_action.setChecked(self.sleep_mode)
        sleep_action.toggled.connect(self.set_sleep_mode)
        menu.addAction(sleep_action)

        if not self._embedded:
            menu.addSeparator()

            reset_action = QAction("重置缩放 (Reset Scale)", menu)
            reset_action.triggered.connect(lambda _checked=False: self.set_scale(DEFAULT_SCALE, keep_center=True))
            menu.addAction(reset_action)

            reload_action = QAction("热重载 Manifest (Reload Rig)", menu)
            reload_action.triggered.connect(lambda _checked=False: self.reload_rig())
            menu.addAction(reload_action)

            menu.addSeparator()

            quit_action = QAction("退出 (Quit)", menu)
            quit_action.triggered.connect(self._quit_app)
            menu.addAction(quit_action)
        return menu

    def _quit_app(self) -> None:
        self._timer.stop()
        self.close()
        app = QApplication.instance()
        if app is not None:
            app.quit()

    def contextMenuEvent(self, event) -> None:  # noqa: N802
        menu = self.build_context_menu()
        menu.exec(event.globalPos())
        event.accept()


def _save_qimage_png(img: QImage, out_path: Path) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if img.save(str(out_path), "PNG"):
        return
    buf = QBuffer()
    buf.open(QIODevice.WriteOnly)
    ok = img.save(buf, "PNG")
    buf.close()
    if not ok:
        raise RuntimeError(f"Failed to encode PNG for {out_path}")
    out_path.write_bytes(bytes(buf.data()))


def render_states_grid(
    manifest_path: Path,
    state_names: list[str],
    out_path: Path,
    *,
    tier: str | None = None,
    time_sec: float = 0.35,
    animate: bool = True,
) -> tuple[int, int]:
    """Render requested states into a 3-column comparison grid image with title badges."""
    if not state_names:
        raise ValueError("state_names must not be empty")

    pet = SleepPetWidget(
        manifest_path=manifest_path,
        tier=tier,
        scale=0.5,
        start_timer=False,
        watch_manifest=False,
    )
    try:
        pet._animate = animate
        cw, ch = pet.canvas_size
        # Cell width >= 320px (half canvas = 640x360 for 1280x720)
        cell_scale = max(0.5, 360.0 / max(1, cw))
        cell_w = max(320, int(round(cw * cell_scale)))
        cell_h = max(180, int(round(cell_w * ch / max(1, cw))))
        cols = min(3, len(state_names))
        rows = math.ceil(len(state_names) / cols)
        pad = 16
        total_w = cols * cell_w + (cols + 1) * pad
        total_h = rows * cell_h + (rows + 1) * pad

        sheet = QImage(total_w, total_h, QImage.Format_ARGB32_Premultiplied)
        sheet.fill(QColor("#e8edf5"))

        painter = QPainter(sheet)
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setRenderHint(QPainter.SmoothPixmapTransform, True)

        badge_font = QFont(_resolve_bubble_font_family(), 13, QFont.Bold)
        sub_font = QFont(_resolve_bubble_font_family(), 10)

        for idx, sname in enumerate(state_names):
            row = idx // cols
            col = idx % cols
            x0 = pad + col * (cell_w + pad)
            y0 = pad + row * (cell_h + pad)

            pet.set_state(sname, force=True)
            if sname == "HAPPY":
                pet._bubble_text = "喵~"
                pet._bubble_duration = HEAD_REACTION_DURATION
                pet._head_reaction_remaining = HEAD_REACTION_DURATION - 0.3
            else:
                pet._head_reaction_remaining = 0.0
            pet._anim_time = time_sec
            pet._leg_phase = 2.75
            pet.evaluate_current_layers()

            # Fit full rig width (including extended right-edge toes up to ~1340px) inside card with clean margins
            fit_scale = cell_w / max(1.0, cw + 72.0)
            y_offset = (cell_h - ch * fit_scale) * 0.5 + 8.0
            cell_img = QImage(cell_w, cell_h, QImage.Format_ARGB32_Premultiplied)
            cell_img.fill(Qt.transparent)
            cell_painter = QPainter(cell_img)
            cell_painter.translate(12.0, y_offset)
            pet.paint_pet(cell_painter, scale=fit_scale)
            cell_painter.end()

            # Card background
            card_rect = QRectF(x0, y0, cell_w, cell_h)
            painter.setBrush(QColor("#ffffff"))
            painter.setPen(QPen(QColor("#cbd5e1"), 2.0))
            painter.drawRoundedRect(card_rect, 10.0, 10.0)

            painter.drawImage(x0, y0, cell_img)

            # Top-left title badge
            expr_name = pet.active_expression or "-"
            title_text = f"{sname} · {expr_name}"
            painter.setFont(badge_font)
            fm = painter.fontMetrics()
            tw = fm.horizontalAdvance(title_text) + 22
            th = 30
            badge_rect = QRectF(x0 + 10, y0 + 10, tw, th)
            painter.setBrush(QColor("#1e293b"))
            painter.setPen(Qt.NoPen)
            painter.drawRoundedRect(badge_rect, 6.0, 6.0)
            painter.setPen(QColor("#f8fafc"))
            painter.drawText(badge_rect, Qt.AlignCenter, title_text)

            # Bottom-right state metadata chip
            st_cfg = (pet._manifest.get("states") or {}).get(sname) or {}
            blink_mode = st_cfg.get("blink_mode", "normal")
            trans_ms = int(round(float(st_cfg.get("transition_ms", 300))))
            meta_text = f"blink:{blink_mode} | {trans_ms}ms | {pet.active_tier}"
            painter.setFont(sub_font)
            sfm = painter.fontMetrics()
            mw = sfm.horizontalAdvance(meta_text) + 16
            meta_rect = QRectF(x0 + cell_w - mw - 10, y0 + cell_h - 32, mw, 22)
            painter.setBrush(QColor(15, 23, 42, 195))
            painter.setPen(Qt.NoPen)
            painter.drawRoundedRect(meta_rect, 5.0, 5.0)
            painter.setPen(QColor("#cbd5e1"))
            painter.drawText(meta_rect, Qt.AlignCenter, meta_text)

        painter.end()
        _save_qimage_png(sheet, out_path)
        return total_w, total_h
    finally:
        pet.close()


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="CGS Sleep Pet transparent PySide6 desktop pet.")
    parser.add_argument(
        "--scale",
        type=float,
        default=DEFAULT_SCALE,
        help=f"Initial display scale clamped to [{MIN_SCALE}, {MAX_SCALE}] (default: {DEFAULT_SCALE}).",
    )
    parser.add_argument(
        "--manifest",
        type=Path,
        default=DEFAULT_MANIFEST_PATH,
        help="Path to protocol/rig_manifest.json.",
    )
    parser.add_argument(
        "--tier",
        type=str,
        default=None,
        help="Asset tier override (e.g. local-1k, flow-2k, flow-4k).",
    )
    parser.add_argument(
        "--state",
        type=str,
        default=None,
        help="Initial state machine state (e.g. SLEEP, IDLE, HAPPY).",
    )
    parser.add_argument(
        "--expression",
        type=str,
        default=None,
        help="Initial expression preset name.",
    )
    parser.add_argument(
        "--render-out",
        type=Path,
        default=None,
        help="Render a single transparent PNG frame headlessly without showing a window, then exit.",
    )
    parser.add_argument(
        "--render-states",
        type=str,
        default=None,
        help="Comma-separated state list to export as a 3xN comparison grid PNG.",
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=None,
        help="Output PNG path for --render-states mode.",
    )
    parser.add_argument("--time", type=float, default=0.0, help="Animation timestamp (seconds) for --render-out.")
    parser.add_argument("--eye", type=str, default=None, help="Initial eye sprite override.")
    parser.add_argument("--mouth", type=str, default=None, help="Initial mouth sprite override.")
    parser.add_argument("--blush", type=str, default=None, help="Initial blush sprite override.")
    parser.add_argument("--fx", type=str, default=None, help="Initial fx sprite override.")
    parser.add_argument("--sleep", action="store_true", help="Start in sleep mode.")
    parser.add_argument("--head-click", action="store_true", help="Trigger head-click reaction before rendering.")
    parser.add_argument("--leg-click", action="store_true", help="Trigger leg-click boost before rendering.")
    parser.add_argument("--no-animate", action="store_true", help="Disable procedural animation deltas.")
    parser.add_argument("--pose", type=str, default=None, help="Optional JSON pose_overrides dict for --render-out.")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    app = QApplication.instance()
    owns_app = app is None
    if app is None:
        app = QApplication(sys.argv if argv is None else ["desktop_pet.py", *argv])

    if args.render_states:
        state_list = [s.strip() for s in args.render_states.split(",") if s.strip()]
        out_path = Path(args.out) if args.out is not None else (PROJECT_ROOT / "verify_states_v14.png")
        render_states_grid(
            args.manifest,
            state_list,
            out_path,
            tier=args.tier,
            time_sec=args.time if args.time > 0.0 else 0.35,
            animate=not args.no_animate,
        )
        return 0

    headless = args.render_out is not None
    pet = SleepPetWidget(
        manifest_path=args.manifest,
        tier=args.tier,
        scale=args.scale,
        start_timer=not headless,
        watch_manifest=not headless,
    )

    if args.state is not None:
        pet.set_state(args.state, force=True)
    if args.expression is not None:
        pet.set_expression(args.expression)
    if args.eye is not None:
        pet.set_slot("eye", args.eye)
    if args.mouth is not None:
        pet.set_slot("mouth", args.mouth)
    if args.blush is not None:
        pet.set_slot("blush", args.blush)
    if args.fx is not None:
        pet.set_slot("fx", args.fx)
    if args.sleep:
        pet.set_sleep_mode(True)
    if args.no_animate:
        pet._animate = False
    if args.pose:
        pet._pose_overrides = json.loads(args.pose)
    if args.head_click:
        pet.trigger_head_reaction()
    if args.leg_click:
        pet.trigger_leg_boost()
    if args.time > 0.0:
        pet.advance(args.time)
    elif headless and args.head_click:
        pet.advance(0.2)
    else:
        pet.evaluate_current_layers()

    if headless:
        out_path = Path(args.render_out)
        img = pet.render_to_image(scale=pet.scale_factor)
        _save_qimage_png(img, out_path)
        pet.close()
        return 0

    pet.show()
    if owns_app:
        return int(app.exec())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
