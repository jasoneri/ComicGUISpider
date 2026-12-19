#!/usr/bin/env python3
"""Headless, AppleScript-free macOS DMG builder for ComicGUISpider.

Generates:
  - Standard multi-resolution CGS.icns via sips + iconutil
  - Multi-page HiDPI .background/background.tiff (660x400@72dpi + 1320x800@144dpi)
  - Pure-Python Finder .DS_Store (icnv, 660x400 content, 128pt icons, exact coordinates, background Alias)
  - Minimal double-clickable CGS.app bundle (when --app-bundle is omitted)
  - Compressed HFS+ UDZO ComicGUISpider-macOS.dmg with fixed unversioned volume name "ComicGUISpider"
"""

from __future__ import annotations

import argparse
import datetime
import os
import plistlib
import shutil
import stat
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from ds_store import DSStore
from mac_alias import (
    ALIAS_EJECTABLE_DISK,
    ALIAS_HFS_VOLUME_SIGNATURE,
    ALIAS_KIND_FILE,
    ALIAS_NO_CNID,
    Alias,
    TargetInfo,
    VolumeInfo,
)
from PIL import Image, ImageDraw, ImageFilter

from deploy.macos.dmg import render_layers, spec


# ---------------------------------------------------------------------------
# 1. macOS Multi-Resolution .icns Builder (sips + iconutil)
# ---------------------------------------------------------------------------
ICONSET_SPECS = [
    ("icon_16x16.png", 16),
    ("icon_16x16@2x.png", 32),
    ("icon_32x32.png", 32),
    ("icon_32x32@2x.png", 64),
    ("icon_128x128.png", 128),
    ("icon_128x128@2x.png", 256),
    ("icon_256x256.png", 256),
    ("icon_256x256@2x.png", 512),
    ("icon_512x512.png", 512),
    ("icon_512x512@2x.png", 1024),
]


def render_macos_squircle_icon_1024(src_icon_png: Path) -> Image.Image:
    """Wrap the official CGS mascot icon cleanly in a macOS HIG 1024x1024 squircle tile."""
    size = 1024
    plate_margin = 100  # Apple HIG ~824x824 visual icon tile inside 1024x1024 canvas
    plate_box = (plate_margin, plate_margin, size - plate_margin, size - plate_margin)
    radius = 186

    canvas = Image.new("RGBA", (size, size), (0, 0, 0, 0))

    # Soft macOS icon drop shadow
    shadow_layer = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    sdraw = ImageDraw.Draw(shadow_layer)
    sdraw.rounded_rectangle(
        (plate_box[0], plate_box[1] + 18, plate_box[2], plate_box[3] + 18),
        radius=radius,
        fill=(62, 42, 26, 72),
    )
    shadow_layer = shadow_layer.filter(ImageFilter.GaussianBlur(radius=24))
    canvas = Image.alpha_composite(canvas, shadow_layer)

    # Warm cream gradient squircle tile
    tile = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    grad = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    gdraw = ImageDraw.Draw(grad)
    top_rgb = (255, 253, 248)
    bot_rgb = (247, 236, 220)
    for y in range(plate_box[1], plate_box[3]):
        t = (y - plate_box[1]) / max(plate_box[3] - plate_box[1] - 1, 1)
        r = int(top_rgb[0] * (1 - t) + bot_rgb[0] * t)
        g = int(top_rgb[1] * (1 - t) + bot_rgb[1] * t)
        b = int(top_rgb[2] * (1 - t) + bot_rgb[2] * t)
        gdraw.line([(plate_box[0], y), (plate_box[2], y)], fill=(r, g, b, 255))

    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).rounded_rectangle(plate_box, radius=radius, fill=255)
    tile.paste(grad, (0, 0), mask)

    # Warm champagne border + inner top sheen
    tdraw = ImageDraw.Draw(tile)
    tdraw.rounded_rectangle(plate_box, radius=radius, outline=(228, 206, 178, 255), width=8)
    tdraw.rounded_rectangle(
        (plate_box[0] + 8, plate_box[1] + 8, plate_box[2] - 8, plate_box[3] - 8),
        radius=radius - 8,
        outline=(255, 255, 255, 170),
        width=4,
    )

    # Center CGS-logo.png artwork cleanly inside squircle
    with Image.open(src_icon_png) as src_im:
        logo = src_im.convert("RGBA")
        bbox = logo.getbbox()
        if bbox:
            logo = logo.crop(bbox)
        target_max = 640
        scale = min(target_max / logo.width, target_max / logo.height)
        nw = max(1, int(round(logo.width * scale)))
        nh = max(1, int(round(logo.height * scale)))
        logo_big = logo.resize((nw, nh), Image.Resampling.LANCZOS)
        ox = (size - nw) // 2
        oy = (size - nh) // 2 + 8
        tile.alpha_composite(logo_big, (ox, oy))

    return Image.alpha_composite(canvas, tile)


def build_icns(
    src_icon_png: Path = spec.ICON_SOURCE_PATH,
    out_icns: Path = spec.OUT_ICNS_PATH,
) -> Path:
    """Build standard macOS multi-resolution .icns using sips + iconutil."""
    sips = shutil.which("sips")
    iconutil = shutil.which("iconutil")
    if not sips or not iconutil:
        raise RuntimeError("macOS sips and iconutil are required to build .icns")

    out_icns.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="cgs-icns-") as td:
        td_path = Path(td)
        master_png = td_path / "master_1024.png"
        iconset_dir = td_path / "CGS.iconset"
        iconset_dir.mkdir()

        master_im = render_macos_squircle_icon_1024(src_icon_png)
        master_im.save(master_png, format="PNG")

        for filename, px in ICONSET_SPECS:
            dst = iconset_dir / filename
            subprocess.run(
                [sips, "-z", str(px), str(px), str(master_png), "--out", str(dst)],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )

        subprocess.run(
            [iconutil, "-c", "icns", str(iconset_dir), "-o", str(out_icns)],
            check=True,
        )
    return out_icns


# ---------------------------------------------------------------------------
# 2. Pure-Python Finder .DS_Store & Volume Background Alias Builder
# ---------------------------------------------------------------------------
def build_background_alias_bytes(
    volume_name: str = spec.VOLUME_NAME,
    folder_name: str = ".background",
    filename: str = "background.tiff",
    mounted_bg_path: Path | None = None,
) -> bytes:
    """Create a macOS Alias record referencing /Volumes/<volume_name>/.background/background.tiff."""
    if mounted_bg_path is not None and mounted_bg_path.exists():
        return Alias.for_file(str(mounted_bg_path)).to_bytes()

    now = datetime.datetime(2026, 12, 14, 0, 0, 0, tzinfo=datetime.timezone.utc)
    vol = VolumeInfo(
        name=volume_name,
        creation_date=now,
        fs_type=ALIAS_HFS_VOLUME_SIGNATURE,
        disk_type=ALIAS_EJECTABLE_DISK,
        attribute_flags=0,
        fs_id=b"\x00\x00",
        posix_path=f"/Volumes/{volume_name}",
    )
    target = TargetInfo(
        kind=ALIAS_KIND_FILE,
        filename=filename,
        folder_cnid=2,
        cnid=ALIAS_NO_CNID,
        creation_date=now,
        creator_code=b"\x00\x00\x00\x00",
        type_code=b"TIFF",
        levels_from=0,
        levels_to=2,
        folder_name=folder_name,
        carbon_path=f"{volume_name}:{folder_name}:{filename}",
        posix_path=f"/{folder_name}/{filename}",
    )
    alias = Alias(volume=vol, target=target)
    return alias.to_bytes()


def write_ds_store(
    ds_store_path: Path,
    volume_name: str = spec.VOLUME_NAME,
    mounted_bg_path: Path | None = None,
) -> Path:
    """Deterministically generate Finder .DS_Store without AppleScript."""
    ds_store_path.parent.mkdir(parents=True, exist_ok=True)
    if ds_store_path.exists():
        ds_store_path.unlink()

    bg_alias_bytes = build_background_alias_bytes(
        volume_name=volume_name,
        folder_name=".background",
        filename="background.tiff",
        mounted_bg_path=mounted_bg_path,
    )

    x0, y0, x1, y1 = spec.WINDOW_BOUNDS_PT
    win_w = x1 - x0
    win_h = y1 - y0  # 400 content + 32 Finder titlebar = 432

    with DSStore.open(str(ds_store_path), "w+") as d:
        d["."]["vSrn"] = ("long", 1)
        d["."]["vstl"] = ("type", b"icnv")
        d["."]["bwsp"] = {
            "ContainerShowSidebar": False,
            "ShowPathbar": False,
            "ShowSidebar": False,
            "ShowStatusBar": False,
            "ShowTabView": False,
            "ShowToolbar": False,
            "WindowBounds": f"{{{{{x0}, {y0}}}, {{{win_w}, {win_h}}}}}",
        }
        d["."]["icvp"] = {
            "viewOptionsVersion": 1,
            "backgroundType": 2,
            "backgroundColorRed": 0.9686,
            "backgroundColorGreen": 0.9490,
            "backgroundColorBlue": 0.9137,
            "backgroundImageAlias": bg_alias_bytes,
            "gridOffsetX": 0.0,
            "gridOffsetY": 0.0,
            "gridSpacing": 100.0,
            "arrangeBy": "none",
            "showIconPreview": True,
            "showItemInfo": False,
            "labelOnBottom": True,
            "textSize": float(spec.TEXT_SIZE_PT),
            "iconSize": float(spec.ICON_SIZE_PT),
        }
        d[spec.APP_BUNDLE_NAME]["Iloc"] = spec.APP_ICON_POS_PT
        d[spec.APPLICATIONS_LINK_NAME]["Iloc"] = spec.APPLICATIONS_ICON_POS_PT
        # Keep hidden support entries out of view
        d[".background"]["Iloc"] = (1000, 1000)
        d[".VolumeIcon.icns"]["Iloc"] = (1000, 1000)
        d[".fseventsd"]["Iloc"] = (1000, 1000)

    return ds_store_path


def _unwrap_ds_value(val: Any) -> Any:
    if isinstance(val, tuple) and len(val) == 2 and isinstance(val[0], (bytes, str)):
        return val[1]
    return val


def read_ds_store_summary(ds_store_path: Path) -> dict[str, Any]:
    """Read back binary .DS_Store records for deterministic verification."""
    summary: dict[str, Any] = {}
    with DSStore.open(str(ds_store_path), "r") as d:
        summary["vstl"] = _unwrap_ds_value(d["."]["vstl"])
        summary["vSrn"] = _unwrap_ds_value(d["."]["vSrn"])
        summary["bwsp"] = dict(d["."]["bwsp"])
        icvp = dict(d["."]["icvp"])
        alias_raw = icvp.get("backgroundImageAlias")
        if isinstance(alias_raw, (bytes, bytearray)):
            parsed_alias = Alias.from_bytes(bytes(alias_raw))
            summary["alias_volume_name"] = parsed_alias.volume.name
            summary["alias_posix_path"] = parsed_alias.target.posix_path
            summary["alias_filename"] = parsed_alias.target.filename
        summary["icvp"] = icvp
        summary["app_iloc"] = d[spec.APP_BUNDLE_NAME]["Iloc"]
        summary["applications_iloc"] = d[spec.APPLICATIONS_LINK_NAME]["Iloc"]
    return summary


# ---------------------------------------------------------------------------
# 3. Minimal Double-Clickable CGS.app Bundle Builder
# ---------------------------------------------------------------------------
DEFAULT_LAUNCHER_SCRIPT = r"""#!/bin/bash
set -euo pipefail

export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"
if command -v uv >/dev/null 2>&1; then
    UV_BIN_DIR="$(uv tool dir --bin 2>/dev/null || true)"
    if [ -n "$UV_BIN_DIR" ]; then
        export PATH="$UV_BIN_DIR:$PATH"
    fi
fi

if command -v cgs >/dev/null 2>&1; then
    exec cgs "$@"
fi

CHOICE="$(osascript -e 'button returned of (display dialog "检测到首次运行：尚未安装 ComicGUISpider 运行环境（uv + cgs）。\n\n是否立即打开终端自动完成初始化？" buttons {"取消", "立即初始化"} default button "立即初始化" with title "ComicGUISpider")' 2>/dev/null || echo "取消")"
if [ "$CHOICE" = "立即初始化" ]; then
    osascript -e 'tell application "Terminal"
        activate
        do script "CGS_SKIP_APP_INSTALL=1 bash -c '\''(curl -fsSL --connect-timeout 10 https://gitee.com/json_eri/ComicGUISpider/raw/GUI/deploy/launcher/mac/init.bash || curl -fsSL https://raw.githubusercontent.com/jasoneri/ComicGUISpider/GUI/deploy/launcher/mac/init.bash) | bash -s 1'\''"
    end tell'
fi
exit 0
"""


DEFAULT_APP_VERSION = "1.0.0"


def _normalize_app_version(app_version: str | None) -> str:
    """Strip leading 'v' from tag strings and fallback to '1.0.0' when empty."""
    cleaned = (app_version or "").strip()
    if cleaned.startswith("v"):
        cleaned = cleaned[1:].strip()
    return cleaned or DEFAULT_APP_VERSION


def build_minimal_app_bundle(
    dest_app_dir: Path,
    icns_path: Path,
    launcher_mac_dir: Path | None = None,
    app_version: str = DEFAULT_APP_VERSION,
) -> Path:
    """Create a minimal double-clickable macOS CGS.app bundle."""
    if dest_app_dir.exists():
        shutil.rmtree(dest_app_dir)

    macos_dir = dest_app_dir / "Contents" / "MacOS"
    res_dir = dest_app_dir / "Contents" / "Resources"
    macos_dir.mkdir(parents=True, exist_ok=True)
    res_dir.mkdir(parents=True, exist_ok=True)

    shutil.copy2(icns_path, res_dir / "CGS.icns")

    # Prefer repo's deploy/launcher/mac/CGS.bash if present
    candidate_bash = (
        launcher_mac_dir / "CGS.bash"
        if launcher_mac_dir
        else spec.DMG_DIR.parents[1] / "launcher" / "mac" / "CGS.bash"
    )
    exec_path = macos_dir / "CGS"
    if candidate_bash.exists():
        shutil.copy2(candidate_bash, exec_path)
    else:
        exec_path.write_text(DEFAULT_LAUNCHER_SCRIPT, encoding="utf-8")
    exec_path.chmod(exec_path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

    normalized_version = _normalize_app_version(app_version)
    info_plist = {
        "CFBundleDevelopmentRegion": "en",
        "CFBundleDisplayName": "CGS",
        "CFBundleExecutable": "CGS",
        "CFBundleIconFile": "CGS",
        "CFBundleIdentifier": "com.jsoneri.ComicGUISpider",
        "CFBundleInfoDictionaryVersion": "6.0",
        "CFBundleName": "CGS",
        "CFBundlePackageType": "APPL",
        "CFBundleShortVersionString": normalized_version,
        "CFBundleVersion": normalized_version,
        "LSMinimumSystemVersion": "12.0",
        "NSHighResolutionCapable": True,
    }
    with open(dest_app_dir / "Contents" / "Info.plist", "wb") as fp:
        plistlib.dump(info_plist, fp)

    return dest_app_dir


# ---------------------------------------------------------------------------
# 4. End-to-End DMG Assembler
# ---------------------------------------------------------------------------
def build_dmg(
    out_dmg: Path,
    app_bundle: Path | None = None,
    bg_tiff: Path = spec.OUT_BG_TIFF_PATH,
    icns_path: Path = spec.OUT_ICNS_PATH,
    volume_name: str = spec.VOLUME_NAME,
    rebuild_assets: bool = False,
    app_version: str = DEFAULT_APP_VERSION,
) -> Path:
    """Build compressed UDZO macOS DMG with fixed unversioned volume name."""
    if volume_name != spec.VOLUME_NAME:
        raise ValueError(
            f"Volume name must stay fixed as '{spec.VOLUME_NAME}' (got '{volume_name}') "
            "to keep .DS_Store background alias stable across releases."
        )

    if rebuild_assets or not bg_tiff.exists():
        if rebuild_assets or not spec.BASE_PNG_PATH.exists():
            render_layers.rasterize_base_svg()
        if rebuild_assets or not spec.TAIYAKI_RGBA_PATH.exists():
            render_layers.render_taiyaki_layer()
        render_layers.composite_background_bundle(out_tiff=bg_tiff)

    if rebuild_assets or not icns_path.exists():
        build_icns(spec.ICON_SOURCE_PATH, icns_path)

    hdiutil = shutil.which("hdiutil")
    if not hdiutil:
        raise RuntimeError("macOS hdiutil is required to package .dmg")

    out_dmg.parent.mkdir(parents=True, exist_ok=True)
    if out_dmg.exists():
        out_dmg.unlink()

    with tempfile.TemporaryDirectory(prefix="cgs-dmg-stage-") as td:
        stage = Path(td) / "stage"
        stage.mkdir()

        # 1. Hidden background HiDPI TIFF
        bg_dir = stage / ".background"
        bg_dir.mkdir()
        shutil.copy2(bg_tiff, bg_dir / "background.tiff")

        # 2. Custom volume icon
        shutil.copy2(icns_path, stage / ".VolumeIcon.icns")

        # 3. CGS.app (provided or minimal bundle)
        dest_app = stage / spec.APP_BUNDLE_NAME
        if app_bundle is not None:
            if not app_bundle.exists():
                raise FileNotFoundError(f"--app-bundle not found: {app_bundle}")
            shutil.copytree(app_bundle, dest_app, symlinks=True)
        else:
            build_minimal_app_bundle(dest_app, icns_path, app_version=app_version)

        # Ad-hoc codesign CGS.app so Apple Silicon accepts the bundle seal once quarantine is cleared
        codesign = shutil.which("codesign")
        if codesign:
            subprocess.run(
                [codesign, "--force", "--deep", "--sign", "-", str(dest_app)],
                check=True,
            )

        # 4. Applications symlink
        os.symlink("/Applications", stage / spec.APPLICATIONS_LINK_NAME)

        # 5. Pure-Python .DS_Store (headless, deterministic)
        write_ds_store(stage / ".DS_Store", volume_name=volume_name)

        # 6. Create compressed HFS+ UDZO disk image directly via hdiutil
        cmd = [
            hdiutil,
            "create",
            "-volname",
            volume_name,
            "-fs",
            "HFS+",
            "-srcfolder",
            str(stage),
            "-ov",
            "-format",
            "UDZO",
            "-imagekey",
            "zlib-level=9",
            str(out_dmg),
        ]
        subprocess.run(cmd, check=True)

    return out_dmg


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build ComicGUISpider macOS DMG (headless, zero AppleScript).")
    parser.add_argument(
        "--out",
        type=Path,
        default=spec.BUILT_DIR / "ComicGUISpider-macOS.dmg",
        help="Output .dmg path",
    )
    parser.add_argument(
        "--app-bundle",
        type=Path,
        default=None,
        help="Optional pre-built CGS.app bundle path (defaults to minimal bundle).",
    )
    parser.add_argument(
        "--app-version",
        type=str,
        default=DEFAULT_APP_VERSION,
        help="Launcher shell version stamped into Info.plist (leading 'v' is stripped; defaults to 1.0.0).",
    )
    parser.add_argument(
        "--rebuild-assets",
        action="store_true",
        help="Force rebuild of background layers, HiDPI TIFF, and CGS.icns before packaging.",
    )
    args = parser.parse_args(argv)

    dmg_path = build_dmg(
        out_dmg=args.out,
        app_bundle=args.app_bundle,
        rebuild_assets=args.rebuild_assets,
        app_version=args.app_version,
    )
    print(f"[build_dmg] Built DMG: {dmg_path} ({dmg_path.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
