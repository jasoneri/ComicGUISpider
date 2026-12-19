"""Single source of truth for CGS macOS DMG geometry and Finder safe zones."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

# Root paths (resolved relative to this file so worktree stays self-contained)
DMG_DIR = Path(__file__).resolve().parent
ASSETS_DIR = DMG_DIR / "assets"
CANDIDATES_DIR = ASSETS_DIR / "candidates"


def get_ext_assets_dir() -> Path | None:
    """Return configured external DMG asset library via ``CGS_DMG_ASSETS_DIR`` when mounted."""
    env_val = os.environ.get("CGS_DMG_ASSETS_DIR", "").strip()
    if env_val and Path(env_val).exists():
        return Path(env_val)
    return None


def get_ext_root_icon() -> Path | None:
    """Return optional external icon override via ``CGS_DMG_ICON_PATH`` when set."""
    env_val = os.environ.get("CGS_DMG_ICON_PATH", "").strip()
    return Path(env_val) if env_val else None


DEFAULT_EXT_ROOT_ICON = get_ext_root_icon()


def resolve_asset_path(filename: str, extra_fallbacks: tuple[Path | None, ...] = ()) -> Path:
    """Resolve an asset from local assets/, external dir, optional fallbacks, or default target."""
    local = ASSETS_DIR / filename
    if local.exists():
        return local
    ext_dir = get_ext_assets_dir()
    if ext_dir is not None:
        ext_candidate = ext_dir / filename
        if ext_candidate.exists():
            return ext_candidate
    if "CGS_DMG_ASSETS_DIR" not in os.environ:
        for fb in extra_fallbacks:
            if fb is not None and fb.exists():
                return fb
    return (ext_dir or ASSETS_DIR) / filename


_EXT_DIR = get_ext_assets_dir()
BUILT_DIR = (_EXT_DIR / "built") if _EXT_DIR is not None else (ASSETS_DIR / "built")

# Volume & Finder contract (Scheme A: 660x400 pt / @2x 1320x800 px)
VOLUME_NAME = "ComicGUISpider"
APP_BUNDLE_NAME = "CGS.app"
APPLICATIONS_LINK_NAME = "Applications"

LOGICAL_WIDTH_PT = 660
LOGICAL_HEIGHT_PT = 400
FINDER_TITLEBAR_PT = 32
WINDOW_ORIGIN_X_PT = 200
WINDOW_ORIGIN_Y_PT = 120
WINDOW_BOUNDS_PT = (
    WINDOW_ORIGIN_X_PT,
    WINDOW_ORIGIN_Y_PT,
    WINDOW_ORIGIN_X_PT + LOGICAL_WIDTH_PT,
    WINDOW_ORIGIN_Y_PT + LOGICAL_HEIGHT_PT + FINDER_TITLEBAR_PT,
)  # (200, 120, 860, 552)

SCALE_2X = 2
WIDTH_1X = LOGICAL_WIDTH_PT
HEIGHT_1X = LOGICAL_HEIGHT_PT
WIDTH_2X = LOGICAL_WIDTH_PT * SCALE_2X   # 1320
HEIGHT_2X = LOGICAL_HEIGHT_PT * SCALE_2X  # 800
DPI_1X = 72
DPI_2X = 144

ICON_SIZE_PT = 128
TEXT_SIZE_PT = 12

# Icon center positions in Finder logical points (top-left origin of content area)
APP_ICON_POS_PT = (175, 190)
APPLICATIONS_ICON_POS_PT = (485, 190)
APP_ICON_POS_2X = (APP_ICON_POS_PT[0] * SCALE_2X, APP_ICON_POS_PT[1] * SCALE_2X)
APPLICATIONS_ICON_POS_2X = (
    APPLICATIONS_ICON_POS_PT[0] * SCALE_2X,
    APPLICATIONS_ICON_POS_PT[1] * SCALE_2X,
)


@dataclass(frozen=True)
class Rect:
    x0: int
    y0: int
    x1: int
    y1: int

    @property
    def width(self) -> int:
        return self.x1 - self.x0

    @property
    def height(self) -> int:
        return self.y1 - self.y0

    @property
    def box(self) -> tuple[int, int, int, int]:
        return (self.x0, self.y0, self.x1, self.y1)


# Finder forced-black-label safe pedestal rectangles (156x184 pt -> 312x368 px @2x)
LEFT_SAFE_PT = Rect(97, 114, 253, 298)
RIGHT_SAFE_PT = Rect(407, 114, 563, 298)
SAFE_RECTS_PT = {
    "left_app_slot": LEFT_SAFE_PT,
    "right_applications_slot": RIGHT_SAFE_PT,
}

LEFT_SAFE_2X = Rect(
    LEFT_SAFE_PT.x0 * SCALE_2X,
    LEFT_SAFE_PT.y0 * SCALE_2X,
    LEFT_SAFE_PT.x1 * SCALE_2X,
    LEFT_SAFE_PT.y1 * SCALE_2X,
)  # (194, 228, 506, 596)
RIGHT_SAFE_2X = Rect(
    RIGHT_SAFE_PT.x0 * SCALE_2X,
    RIGHT_SAFE_PT.y0 * SCALE_2X,
    RIGHT_SAFE_PT.x1 * SCALE_2X,
    RIGHT_SAFE_PT.y1 * SCALE_2X,
)  # (814, 228, 1126, 596)
SAFE_RECTS_2X = {
    "left_app_slot": LEFT_SAFE_2X,
    "right_applications_slot": RIGHT_SAFE_2X,
}

# Minimum relative luminance inside safe zones for Finder black text legibility
SAFE_ZONE_MIN_LUMA = 0.88

# Canonical layer file paths
BASE_SVG_PATH = resolve_asset_path("01_base_canvas.svg")
BASE_PNG_PATH = resolve_asset_path("01_base_canvas.png")
MASCOT_RGBA_PATH = resolve_asset_path("02_mascot_catgirl_rgba.png")
TAIYAKI_RGBA_PATH = resolve_asset_path("03_pixel_taiyaki_rgba.png")
ICON_SOURCE_PATH = resolve_asset_path("cgs_icon_source.png", extra_fallbacks=(DEFAULT_EXT_ROOT_ICON,))

OUT_BG_1X_PATH = BUILT_DIR / "background.png"
OUT_BG_2X_PATH = BUILT_DIR / "background@2x.png"
OUT_BG_TIFF_PATH = BUILT_DIR / "background.tiff"
OUT_ICNS_PATH = BUILT_DIR / "CGS.icns"
