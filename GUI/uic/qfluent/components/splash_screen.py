import io
import os
import random
import sys
from pathlib import Path
from PySide6.QtCore import QRect, QSize, Qt
from PySide6.QtGui import (
    QColor, QFont, QFontDatabase, QFontMetricsF, QIcon, QMovie, QPainter, QPainterPath, QPen, QPixmap
)
from qfluentwidgets import (
    ImageLabel, SplashScreen
)
from utils import ori_path, conf
from utils.i18n import normalize_language, t

cus_p = ori_path.joinpath(r"custom")

_GUIDE_FONT_FAMILIES = (
    "Microsoft YaHei",
    "PingFang SC",
    "Noto Sans CJK SC",
    "Noto Sans CJK",
    "Segoe UI",
    "DejaVu Sans",
    "Sans Serif",
)
_GUIDE_STROKE_RADIUS = 3.0
_GUIDE_RENDER_SCALE = 2.0
_GUIDE_SIDE_MARGIN = 12.0
_GUIDE_MIN_PIXEL_SIZE = 14
_GUIDE_FONT_CHECKED = False


def _ensure_guide_font_loaded() -> None:
    """Register an OS sans-serif font when Qt's platform plugin loads none (e.g. Windows offscreen)."""
    global _GUIDE_FONT_CHECKED
    if _GUIDE_FONT_CHECKED:
        return
    _GUIDE_FONT_CHECKED = True
    if QFontDatabase.families():
        return

    if sys.platform == "win32":
        fonts_dir = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
        candidates = (
            fonts_dir / "msyhbd.ttc",
            fonts_dir / "msyh.ttc",
            fonts_dir / "segoeui.ttf",
        )
    elif sys.platform == "darwin":
        candidates = (
            Path("/System/Library/Fonts/PingFang.ttc"),
            Path("/System/Library/Fonts/Hiragino Sans GB.ttc"),
            Path("/System/Library/Fonts/Helvetica.ttc"),
        )
    else:
        candidates = (
            Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc"),
            Path("/usr/share/fonts/noto-cjk/NotoSansCJK-Bold.ttc"),
            Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
        )

    for font_path in candidates:
        if font_path.is_file() and QFontDatabase.addApplicationFont(str(font_path)) != -1:
            return


def _fit_guide_text_path(text: str, target_px: int, max_width: float) -> tuple[QPainterPath, QFont]:
    """Build a bold glyph path sized to fit within ``max_width`` without clipping."""
    font = QFont()
    font.setFamilies(list(_GUIDE_FONT_FAMILIES))
    font.setStyleHint(QFont.StyleHint.SansSerif)
    font.setWeight(QFont.Weight.Bold)

    path = QPainterPath()
    for size in range(target_px, _GUIDE_MIN_PIXEL_SIZE - 1, -1):
        font.setPixelSize(size)
        path = QPainterPath()
        path.addText(0.0, 0.0, font, text)
        if path.boundingRect().width() <= max_width:
            break
    return path, font


def _render_guide_pixmap(lang: str | None = None) -> QPixmap:
    """Composite localized notice lines with 3px white stroke onto the text-free ``:/guide.png`` base."""
    base = QPixmap(":/guide.png")
    if base.isNull():
        return base

    _ensure_guide_font_loaded()
    target_lang = normalize_language(conf.lang if lang is None else lang)
    line1 = t("CGS 是一款免费开源软件", lang=target_lang)
    line2 = t("仅作为测试编程交流学习之用，切勿用作商业用途", lang=target_lang)

    w, h = base.width(), base.height()
    scale = _GUIDE_RENDER_SCALE
    canvas = QPixmap(int(round(w * scale)), int(round(h * scale)))
    canvas.setDevicePixelRatio(scale)
    canvas.fill(Qt.GlobalColor.transparent)

    painter = QPainter(canvas)
    painter.setRenderHints(
        QPainter.RenderHint.Antialiasing
        | QPainter.RenderHint.TextAntialiasing
        | QPainter.RenderHint.SmoothPixmapTransform
    )
    painter.drawPixmap(QRect(0, 0, w, h), base)

    max_width = max(1.0, w - 2.0 * _GUIDE_SIDE_MARGIN)
    stroke_pen = QPen(
        QColor(255, 255, 255),
        _GUIDE_STROKE_RADIUS * 2.0,
        Qt.PenStyle.SolidLine,
        Qt.PenCapStyle.RoundCap,
        Qt.PenJoinStyle.RoundJoin,
    )
    fill_color = QColor(0, 0, 0)

    for text, target_px, center_y in ((line1, 31, 390.0), (line2, 31, 431.0)):
        if not text:
            continue
        path, font = _fit_guide_text_path(text, target_px, max_width)
        br = path.boundingRect()
        if br.isEmpty():
            continue
        fm = QFontMetricsF(font)
        cap_h = fm.capHeight() if fm.capHeight() > 0 else br.height()
        tx = (w - br.width()) / 2.0 - br.left()
        ty = center_y + cap_h / 2.0
        actual_bottom = ty + br.bottom() + _GUIDE_STROKE_RADIUS
        if actual_bottom > h - 2.0:
            ty -= actual_bottom - (h - 2.0)
        path.translate(tx, ty)
        painter.strokePath(path, stroke_pen)
        painter.fillPath(path, fill_color)

    painter.end()
    return canvas


def _default_guide_icon(lang: str | None = None) -> QIcon:
    pixmap = _render_guide_pixmap(lang)
    if not pixmap.isNull():
        return QIcon(pixmap)
    return QIcon(":/guide.png")


class BgMgr:
    def __init__(self):
        self._bg_fs: list[tuple[str, str]] | None = None
        self._bg_f: str | None = None
        self.ext: str | None = None
        self.start_bg_f, self.start_ext = self._find_start_bg()
        self.movie = None

    def _ensure_bg_loaded(self) -> None:
        if self._bg_fs is not None:
            return
        self._bg_fs = []
        self._bg_f, self.ext = self._find_bg()

    @property
    def bg_fs(self) -> list[tuple[str, str]]:
        self._ensure_bg_loaded()
        return self._bg_fs

    @property
    def bg_f(self) -> str | None:
        self._ensure_bg_loaded()
        return self._bg_f

    def _find_bg(self):
        target_dir = conf.bg_path
        if not target_dir or str(target_dir) == "." or not target_dir.is_dir():
            return None, None
        for file in target_dir.rglob('*.png'):
            self._bg_fs.append((file.as_posix(), file.suffix))
        if self._bg_fs:
            return random.choice(self._bg_fs)
        return None, None

    def _find_start_bg(self, kind: str = "start"):
        valid_exts = ('.gif', '.png')
        matched_files = []
        for file in cus_p.iterdir():
            if file.is_file() and file.suffix.lower() in valid_exts:
                matched_files.append((file.as_posix(), file.suffix))
        if matched_files:
            return random.choice(matched_files)
        return None, None

    def create_edge_blur_image(self, pil_image, fade_distance=50, blur_radius=10):
        """创建边界模糊效果的PIL图片"""
        # CGS 冷启动：PIL 只在真的要对 PNG 启动图做模糊时才导入（默认无自定义启动图/GIF 时
        # 完全不碰 PIL 那 50+ 个模块文件，机械盘上能省几十毫秒到上百毫秒的冷读）。
        from PIL import Image, ImageDraw, ImageFilter
        try:
            img = pil_image.convert('RGBA')
            width, height = img.size

            # 创建渐变遮罩
            mask = Image.new('L', (width, height), 255)
            draw = ImageDraw.Draw(mask)

            # 创建边界渐变效果
            for i in range(fade_distance):
                alpha = int(255 * (i / fade_distance))
                draw.rectangle([i, i, width-1-i, height-1-i], outline=alpha)

            # 应用高斯模糊到遮罩
            mask = mask.filter(ImageFilter.GaussianBlur(blur_radius))
            img.putalpha(mask)

            return img

        except Exception as e:
            print(f"边界模糊处理失败: {e}")
            return pil_image.convert('RGBA')

    def apply_full_blur(self, pil_image, blur_radius=15):
        """在PIL图片基础上应用整体模糊"""
        from PIL import ImageFilter
        return pil_image.filter(ImageFilter.GaussianBlur(blur_radius))

    def create_splash_pil_image(self, fade_distance=80, blur_radius=25):
        """为启动画面创建PIL图片"""
        if not self.start_bg_f or self.start_ext == '.gif':
            return None

        from PIL import Image

        # 打开图像文件并应用边界模糊效果
        pil_image = Image.open(self.start_bg_f)
        return self.create_edge_blur_image(
            pil_image, fade_distance=fade_distance, blur_radius=blur_radius
        )


class CustomSplashScreen(SplashScreen):
    def __init__(self, parent=None, enableShadow=True):
        self.gui = parent
        self.gui.bg_mgr = BgMgr()

        if self.gui.bg_mgr.start_bg_f:
            ico = QIcon()
        else:
            ico = _default_guide_icon()

        super(CustomSplashScreen, self).__init__(ico, parent, enableShadow)
        self.titleBar.minBtn.hide()
        self.titleBar.maxBtn.hide()
        self.titleBar.closeBtn.hide()

        if self.gui.bg_mgr.start_bg_f:
            self._set_start_bg()
        else:
            height = self.gui.height()
            self.setIconSize(QSize(height, height))

    @staticmethod
    def pil_to_qpixmap(pil_image):
        img_bytes = io.BytesIO()
        pil_image.save(img_bytes, format='PNG')
        img_bytes.seek(0)
        pixmap = QPixmap()
        pixmap.loadFromData(img_bytes.getvalue())
        return pixmap

    def _set_start_bg(self):
        def scale_pixmap_to_size(pixmap, target_width, target_height):
            """将QPixmap缩放到指定尺寸"""
            if pixmap.isNull():
                return pixmap
            return pixmap.scaled(
                target_width, target_height, Qt.AspectRatioMode.KeepAspectRatio
            )

        self.iconWidget = ImageLabel(self)
        self.iconWidget.setScaledContents(True)

        target_height = self.gui.height()

        if self.gui.bg_mgr.start_ext == '.gif':
            self.gui.bg_mgr.movie = QMovie(str(self.gui.bg_mgr.start_bg_f))
            self.iconWidget.setMovie(self.gui.bg_mgr.movie)
            self.gui.bg_mgr.movie.start()
            pixmap = self.gui.bg_mgr.movie.currentPixmap()
        else:
            pil_img = self.gui.bg_mgr.create_splash_pil_image()
            pixmap = self.pil_to_qpixmap(pil_img)

        # 先根据原图比例计算正确的容器尺寸
        target_width = target_height if pixmap.isNull() \
            else int(target_height * pixmap.width() / pixmap.height())

        # 设置容器尺寸
        self.iconWidget.setFixedSize(target_width, target_height)
        self.setIconSize(QSize(target_width, target_height))

        # 最后让pixmap适应容器尺寸
        if self.gui.bg_mgr.start_ext != '.gif':
            scaled_pixmap = scale_pixmap_to_size(pixmap, target_width, target_height)
            self.iconWidget.setPixmap(scaled_pixmap)
