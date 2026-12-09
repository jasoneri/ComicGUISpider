from PySide6.QtCore import QPoint, QSize, Qt
from PySide6.QtGui import QDesktopServices, QPainter, QPixmap
from qfluentwidgets import ImageLabel, TextBrowser, TextEdit
from qfluentwidgets.common.style_sheet import setCustomStyleSheet

from GUI.core.timer import safe_single_shot
from variables import Spider

_TEXT_BROWSER_LITE_QSS = "QTextBrowser, TextBrowser { background: transparent; border: none; }"
_TEXT_BROWSER_BG_QSS = "QTextBrowser, TextBrowser { background-color: transparent; }"

class TextBrowserLite(TextBrowser):
    def __init__(self, parent=None):
        self.gui = parent
        super().__init__(self.gui.tbWidget)
        self.image_label = None
        setCustomStyleSheet(self, _TEXT_BROWSER_LITE_QSS, _TEXT_BROWSER_LITE_QSS)

    def _open_source_url(self, url):
        if url.isEmpty():
            return
        if self.gui.chooseBox.currentIndex() == Spider.JM:
            QDesktopServices.openUrl(url)
        else:
            self.gui.open_url_by_browser(url.toString())

    def setSource(self, url):
        self._open_source_url(url)

    def doSetSource(self, url, *_args):
        self._open_source_url(url)


class TextBrowserWithBg(TextBrowser):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.image_label = None
        self.gui = parent
        setCustomStyleSheet(self, _TEXT_BROWSER_BG_QSS, _TEXT_BROWSER_BG_QSS)

    def set_fixed_image(self, image_path, height=None, margin=0):
        if self.image_label:
            self.image_label.setParent(None)
            self.image_label.deleteLater()

        # 创建新的图片标签
        self.image_label = ImageLabel(self)
        self.image_label.setImage(image_path)
        if not height:
            height = int(self.height()*1.0)
        pixmap = self.image_label.pixmap()
        if pixmap.isNull() or pixmap.height() == 0:
            self.image_label = None
            return
        self.image_label.setFixedSize(int(height * (pixmap.width() / pixmap.height())), height)
        self.image_label.setScaledContents(True)

        self.image_margin = margin

        self.position_image()
        self.image_label.lower()
        self.image_label.show()

    def position_image(self):
        if not self.image_label:
            return
        rect = self.rect()
        margin = getattr(self, 'image_margin', 15)
        x = rect.width() - self.image_label.width() - margin
        y = rect.height() - self.image_label.height() - margin

        self.image_label.move(x, y)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self.image_label:
            safe_single_shot(0, self.position_image)


class _CachedImageLabel(ImageLabel):
    """ImageLabel that caches its SmoothTransformation scaled QPixmap across repaints."""

    def __init__(self, parent=None):
        self._cached_pixmap: QPixmap | None = None
        self._cached_px_size = QSize()
        self._cached_dpr = 0.0
        super().__init__(parent)

    def _invalidate_cache(self) -> None:
        self._cached_pixmap = None
        self._cached_px_size = QSize()
        self._cached_dpr = 0.0

    def setImage(self, image=None):
        self._invalidate_cache()
        super().setImage(image)

    def setBorderRadius(self, topLeft: int, topRight: int, bottomLeft: int, bottomRight: int):
        self._invalidate_cache()
        super().setBorderRadius(topLeft, topRight, bottomLeft, bottomRight)

    def paintEvent(self, e):
        if self.isNull() or self.width() <= 0 or self.height() <= 0:
            return
        if (
            self.movie() is not None
            or self.topLeftRadius
            or self.topRightRadius
            or self.bottomLeftRadius
            or self.bottomRightRadius
        ):
            super().paintEvent(e)
            return
        dpr = float(self.devicePixelRatioF() or 1.0)
        target_px = QSize(max(1, round(self.width() * dpr)), max(1, round(self.height() * dpr)))
        if (
            self._cached_pixmap is None
            or self._cached_px_size != target_px
            or abs(self._cached_dpr - dpr) > 1e-4
        ):
            scaled = self.image.scaled(
                target_px,
                Qt.AspectRatioMode.IgnoreAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            pix = QPixmap.fromImage(scaled)
            pix.setDevicePixelRatio(dpr)
            self._cached_pixmap = pix
            self._cached_px_size = target_px
            self._cached_dpr = dpr
        painter = QPainter(self)
        painter.drawPixmap(0, 0, self._cached_pixmap)


class TextEditWithBg(TextEdit):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.image_label = None
        self.image_path = None
        self.image_margin = 0

    def set_fixed_image(self, image_path, height=None, margin=0):
        _ = height
        self.image_path = image_path
        self.image_margin = margin
        if self.image_label is None:
            self.image_label = _CachedImageLabel(self)
            self.image_label.hide()
            self.image_label.setScaledContents(True)
        pixmap = QPixmap(self.image_path)
        if pixmap.isNull():
            self.image_label.hide()
            return
        self.image_label.setImage(pixmap)
        self.image_label.lower()
        if self.width() > 0 and self.height() > 0:
            self.img_resize_and_repos()

    def img_resize_and_repos(self):
        if not self.image_label or not self.image_path or self.image_label.isNull():
            return
        src_w = self.image_label.image.width()
        src_h = self.image_label.image.height()
        if src_w <= 0 or src_h <= 0:
            return
        current_height = max(0, self.height() - self.image_margin)
        if current_height <= 0:
            return
        new_width = max(1, int(current_height * src_w / src_h))
        target_size = QSize(new_width, current_height)
        if self.image_label.size() != target_size:
            self.image_label.setFixedSize(target_size)
        rect = self.rect()
        x = rect.width() - new_width - self.image_margin
        y = rect.height() - current_height - self.image_margin
        target_pos = QPoint(x, y)
        if self.image_label.pos() != target_pos:
            self.image_label.move(target_pos)
        if not self.image_label.isVisible():
            self.image_label.show()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self.image_label is not None:
            self.img_resize_and_repos()
