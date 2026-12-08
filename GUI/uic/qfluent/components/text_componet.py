from PySide6.QtCore import QSize
from PySide6.QtGui import QPixmap, QDesktopServices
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


class TextEditWithBg(TextEdit):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.image_label = None
        self.image_path = None
        self.image_margin = 0

    def set_fixed_image(self, image_path, height=None, margin=0):
        self.image_path = image_path
        self.image_margin = margin
        if self.image_label:
            self.image_label.setParent(None)
            self.image_label.deleteLater()
            safe_single_shot(20, lambda: self.set_fixed_image(image_path, height, margin))
        else:
            self.image_label = ImageLabel(self)
            self.image_label.hide()  
            self.image_label.setScaledContents(True)
        pixmap = QPixmap(self.image_path)
        if pixmap.isNull():
            self.image_label.hide()
            return
        self.image_label.setImage(pixmap)
        self.image_label.lower()

    def img_resize_and_repos(self):
        if not self.image_label or not self.image_path:
            return
        pixmap = self.image_label.pixmap()
        if not pixmap or pixmap.isNull() or pixmap.height() == 0:
            return
        # resize
        current_height = self.height() - self.image_margin
        new_width = int(current_height * pixmap.width() / pixmap.height())
        self.image_label.setFixedSize(QSize(new_width, current_height))
        # repos
        rect = self.rect()
        x = rect.width() - self.image_label.width() - self.image_margin
        y = rect.height() - self.image_label.height() - self.image_margin
        self.image_label.move(x, y)
        if not self.image_label.isVisible():
            self.image_label.show()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self.image_label:
            safe_single_shot(0, self.img_resize_and_repos)
