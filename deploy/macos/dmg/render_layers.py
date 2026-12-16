#!/usr/bin/env python3
"""Deterministic renderer & QA gate for CGS macOS DMG hybrid 4-layer background."""

from __future__ import annotations

import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

import numpy as np
from PIL import Image

from deploy.macos.dmg import spec


# ---------------------------------------------------------------------------
# Layer 1: Rasterize 01_base_canvas.svg -> 01_base_canvas.png (1320x800 RGBA)
# ---------------------------------------------------------------------------
def rasterize_base_svg(
    svg_path: Path = spec.BASE_SVG_PATH,
    out_png: Path = spec.BASE_PNG_PATH,
) -> Path:
    """Rasterize the @2x SVG base artboard deterministically via rsvg-convert."""
    out_png.parent.mkdir(parents=True, exist_ok=True)
    rsvg = shutil.which("rsvg-convert")
    if not rsvg:
        raise RuntimeError(
            "rsvg-convert is required to rasterize 01_base_canvas.svg (brew install librsvg)."
        )
    cmd = [
        rsvg,
        "-w",
        str(spec.WIDTH_2X),
        "-h",
        str(spec.HEIGHT_2X),
        "-f",
        "png",
        "-o",
        str(out_png),
        str(svg_path),
    ]
    subprocess.run(cmd, check=True)
    with Image.open(out_png) as im:
        rgba = im.convert("RGBA")
        if rgba.size != (spec.WIDTH_2X, spec.HEIGHT_2X):
            raise RuntimeError(f"Expected {spec.WIDTH_2X}x{spec.HEIGHT_2X}, got {rgba.size}")
        rgba.save(out_png, format="PNG", dpi=(spec.DPI_2X, spec.DPI_2X))
    return out_png


# ---------------------------------------------------------------------------
# Layer 3: Procedural 24x24 8-bit Pixel Taiyaki + Cross Sparkles (<=16 colors)
# ---------------------------------------------------------------------------
# Locked 11-color warm caramel-gold pixel palette (strictly <= 16 colors)
TAIYAKI_PALETTE: dict[str, tuple[int, int, int, int]] = {
    ".": (0, 0, 0, 0),          # transparent
    "O": (92, 48, 22, 255),     # dark roasted cocoa outline
    "D": (163, 91, 37, 255),    # toasted crust shadow
    "M": (214, 134, 56, 255),   # warm golden-caramel body
    "L": (240, 178, 92, 255),   # golden batter mid-highlight
    "H": (253, 222, 152, 255),  # crisp top highlight
    "B": (118, 49, 44, 255),    # sweet red-bean (anko) peek
    "E": (54, 29, 17, 255),     # cute pixel eye
    "C": (244, 146, 132, 255),  # warm coral cheek blush
    "S": (255, 225, 118, 255),  # sparkle gold core
    "W": (255, 252, 236, 255),  # sparkle white glint
}

# 24x24 pixel art: adorable golden taiyaki fish swimming rightward + 2 cross sparkles
TAIYAKI_GRID_24 = [
    "....................S...",
    "...................SWS..",
    "....................S...",
    "........................",
    ".........OOOOO..........",
    "........OHHLLMO.........",
    ".......OHHLLMMMO........",
    "..OO..OOHLLMMMMOO.......",
    ".OLMO.OHLLMDMDMMMO......",
    ".OMDMOOHLMMDMDMMEMO.....",
    ".OMDMOOLLMMMDMMMMMO.....",
    "..OMMOOLLMDMDMMMCMO.....",
    "..OMMOOLLMDMDMMMMMO.....",
    ".OMDMOOLMMMMDMMMMO......",
    ".OLMO.ODLMMMDMMMO.......",
    "..OO..OODLMMBMMO........",
    ".......OODLMMOO.........",
    "........OODDOO..........",
    ".........OOOO...........",
    "........................",
    "...S....................",
    "..SWS...................",
    "...S....................",
    "........................",
]


def build_taiyaki_sprite_24() -> Image.Image:
    """Create the 24x24 pixel-art taiyaki sprite with <=16 locked colors."""
    assert len(TAIYAKI_GRID_24) == 24
    sprite = Image.new("RGBA", (24, 24), (0, 0, 0, 0))
    px = sprite.load()
    for y, row in enumerate(TAIYAKI_GRID_24):
        assert len(row) == 24, f"Row {y} length {len(row)} != 24"
        for x, ch in enumerate(row):
            px[x, y] = TAIYAKI_PALETTE[ch]
    return sprite


def render_taiyaki_layer(
    out_png: Path = spec.TAIYAKI_RGBA_PATH,
    center: tuple[int, int] = (660, 278),
    scale: int = 3,
) -> Path:
    """Render Layer 3: 24x24 taiyaki strictly nearest-neighbor upscaled 3x -> 72x72 onto 1320x800."""
    out_png.parent.mkdir(parents=True, exist_ok=True)
    sprite_24 = build_taiyaki_sprite_24()
    sprite_scaled = sprite_24.resize(
        (24 * scale, 24 * scale),
        resample=Image.Resampling.NEAREST,
    )
    canvas = Image.new("RGBA", (spec.WIDTH_2X, spec.HEIGHT_2X), (0, 0, 0, 0))
    x0 = center[0] - sprite_scaled.width // 2
    y0 = center[1] - sprite_scaled.height // 2
    canvas.paste(sprite_scaled, (x0, y0), sprite_scaled)
    canvas.save(out_png, format="PNG", dpi=(spec.DPI_2X, spec.DPI_2X))
    return out_png


# ---------------------------------------------------------------------------
# QA Gate: Safe-zone alpha==0, min_luma>=0.88, and canvas hygiene
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class QAResult:
    passed: bool
    violations: tuple[str, ...]
    metrics: dict[str, float]


def compute_relative_luma(rgb_arr: np.ndarray) -> np.ndarray:
    """Compute Rec.709 relative luminance in [0.0, 1.0] from uint8 RGB/RGBA array."""
    f = rgb_arr[..., :3].astype(np.float32) / 255.0
    return 0.2126 * f[..., 0] + 0.7152 * f[..., 1] + 0.0722 * f[..., 2]


def validate_layers_and_composite(
    composite_img: Image.Image,
    foreground_layers: dict[str, Image.Image],
    min_luma_threshold: float = spec.SAFE_ZONE_MIN_LUMA,
) -> QAResult:
    """Validate foreground safe-zone alpha==0, composite safe-zone min_luma, and dimensions."""
    violations: list[str] = []
    metrics: dict[str, float] = {}

    if composite_img.size != (spec.WIDTH_2X, spec.HEIGHT_2X):
        violations.append(
            f"Composite size {composite_img.size} != ({spec.WIDTH_2X}, {spec.HEIGHT_2X})"
        )

    comp_rgba = np.asarray(composite_img.convert("RGBA"))
    if int(comp_rgba[..., 3].min()) < 255:
        violations.append(f"Composite has transparent pixels: min_alpha={int(comp_rgba[..., 3].min())}")

    luma = compute_relative_luma(comp_rgba)
    for zone_name, rect in spec.SAFE_RECTS_2X.items():
        zone_luma = luma[rect.y0 : rect.y1, rect.x0 : rect.x1]
        z_min = float(zone_luma.min())
        z_mean = float(zone_luma.mean())
        metrics[f"{zone_name}_min_luma"] = round(z_min, 5)
        metrics[f"{zone_name}_mean_luma"] = round(z_mean, 5)
        if z_min < min_luma_threshold:
            violations.append(
                f"Safe zone '{zone_name}' {rect.box} min_luma={z_min:.4f} < {min_luma_threshold:.2f}"
            )

    for layer_name, layer_img in foreground_layers.items():
        if layer_img.size != (spec.WIDTH_2X, spec.HEIGHT_2X):
            violations.append(
                f"Layer '{layer_name}' size {layer_img.size} != ({spec.WIDTH_2X}, {spec.HEIGHT_2X})"
            )
            continue
        arr = np.asarray(layer_img.convert("RGBA"))
        for zone_name, rect in spec.SAFE_RECTS_2X.items():
            alpha_slice = arr[rect.y0 : rect.y1, rect.x0 : rect.x1, 3]
            max_a = int(alpha_slice.max())
            nonzero = int((alpha_slice > 0).sum())
            metrics[f"{layer_name}_{zone_name}_max_alpha"] = float(max_a)
            metrics[f"{layer_name}_{zone_name}_nonzero_px"] = float(nonzero)
            if max_a > 0:
                violations.append(
                    f"Layer '{layer_name}' intrudes into safe zone '{zone_name}' "
                    f"(max_alpha={max_a}, nonzero_px={nonzero})"
                )

    # Check 4-corner border luminance sanity (prevent accidental dark tearing or artifacts)
    corner_lumas = [
        float(luma[0:16, 0:16].min()),
        float(luma[0:16, -16:].min()),
        float(luma[-16:, 0:16].min()),
        float(luma[-16:, -16:].min()),
    ]
    metrics["corners_min_luma"] = round(min(corner_lumas), 5)
    if min(corner_lumas) < 0.70:
        violations.append(f"Corner edge dark artifact detected: corners_min_luma={min(corner_lumas):.4f}")

    return QAResult(passed=len(violations) == 0, violations=tuple(violations), metrics=metrics)


# ---------------------------------------------------------------------------
# HiDPI Multi-Page TIFF Compiler (tiffutil primary + Pillow dual-frame fallback)
# ---------------------------------------------------------------------------
def build_hidpi_tiff(
    bg_1x_path: Path,
    bg_2x_path: Path,
    out_tiff_path: Path,
    prefer_tiffutil: bool = True,
) -> str:
    """Compile a 2-page HiDPI TIFF (660x400@72dpi + 1320x800@144dpi)."""
    out_tiff_path.parent.mkdir(parents=True, exist_ok=True)
    tiffutil = shutil.which("tiffutil") if prefer_tiffutil else None
    if tiffutil:
        subprocess.run(
            [tiffutil, "-cathidpicheck", str(bg_1x_path), str(bg_2x_path), "-out", str(out_tiff_path)],
            check=True,
        )
        return "tiffutil"

    # Pillow multi-page fallback with explicit per-frame DPI tags
    with Image.open(bg_1x_path) as im1, Image.open(bg_2x_path) as im2:
        f1 = im1.convert("RGB")
        f2 = im2.convert("RGB")
        f1.info["dpi"] = (spec.DPI_1X, spec.DPI_1X)
        f2.info["dpi"] = (spec.DPI_2X, spec.DPI_2X)
        f1.save(
            out_tiff_path,
            format="TIFF",
            save_all=True,
            append_images=[f2],
            compression="tiff_lzw",
            dpi=(spec.DPI_1X, spec.DPI_1X),
        )
    return "pillow-fallback"


def composite_background_bundle(
    base_png: Path = spec.BASE_PNG_PATH,
    mascot_png: Path = spec.MASCOT_RGBA_PATH,
    taiyaki_png: Path = spec.TAIYAKI_RGBA_PATH,
    out_1x: Path = spec.OUT_BG_1X_PATH,
    out_2x: Path = spec.OUT_BG_2X_PATH,
    out_tiff: Path = spec.OUT_BG_TIFF_PATH,
    enforce_qa: bool = True,
) -> tuple[QAResult, str]:
    """Alpha-composite layers 1..3, run QA gate, and emit @2x PNG, @1x PNG, and HiDPI TIFF."""
    with Image.open(base_png) as b_im, Image.open(mascot_png) as m_im, Image.open(taiyaki_png) as t_im:
        base_rgba = b_im.convert("RGBA")
        mascot_rgba = m_im.convert("RGBA")
        taiyaki_rgba = t_im.convert("RGBA")

    comp = Image.alpha_composite(base_rgba, mascot_rgba)
    comp = Image.alpha_composite(comp, taiyaki_rgba)

    qa = validate_layers_and_composite(
        composite_img=comp,
        foreground_layers={
            "02_mascot_catgirl": mascot_rgba,
            "03_pixel_taiyaki": taiyaki_rgba,
        },
    )
    if enforce_qa and not qa.passed:
        raise ValueError("DMG background QA failed:\n  - " + "\n  - ".join(qa.violations))

    out_2x.parent.mkdir(parents=True, exist_ok=True)
    out_1x.parent.mkdir(parents=True, exist_ok=True)

    comp_rgb_2x = comp.convert("RGB")
    comp_rgb_2x.save(out_2x, format="PNG", dpi=(spec.DPI_2X, spec.DPI_2X), optimize=True)

    comp_rgb_1x = comp_rgb_2x.resize((spec.WIDTH_1X, spec.HEIGHT_1X), Image.Resampling.LANCZOS)
    comp_rgb_1x.save(out_1x, format="PNG", dpi=(spec.DPI_1X, spec.DPI_1X), optimize=True)

    backend = build_hidpi_tiff(out_1x, out_2x, out_tiff)
    return qa, backend


if __name__ == "__main__":
    p1 = rasterize_base_svg()
    p3 = render_taiyaki_layer()
    print(f"Rendered Layer 1: {p1}")
    print(f"Rendered Layer 3: {p3}")
    if spec.MASCOT_RGBA_PATH.exists():
        qa_res, tiff_backend = composite_background_bundle()
        print(f"Composite QA passed={qa_res.passed} (tiff={tiff_backend}) metrics={qa_res.metrics}")
    else:
        print("Note: Layer 2 mascot not yet generated; skipping final composite.")
