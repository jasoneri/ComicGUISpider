import importlib
import pathlib
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Optional
from PySide6 import QtWidgets
from PySide6.QtCore import Qt, QSize
from PySide6.QtGui import QPixmap
from GUI.core.timer import safe_single_shot
from PySide6.QtWidgets import QApplication, QHBoxLayout, QSizePolicy, QWidget, QFileDialog
from qfluentwidgets import (
    VBoxLayout, PrimaryPushButton, PushButton, PrimaryToolButton,
    SmoothScrollArea,TeachingTip,TeachingTipTailPosition,
    FluentIcon as FIF, InfoBarIcon, InfoBarPosition,
    LineEdit, SearchLineEdit, HorizontalSeparator, TransparentToggleToolButton, TransparentToolButton, ImageLabel,
    ToolTipFilter, ToolTipPosition, BodyLabel, CompactSpinBox, SplitPushButton,
    RoundMenu, Action
)

from GUI.core import notify
from variables import CGS_DOC, cgs_doc_url
from utils import conf
from utils.ags import Extractor, parse, SearchKey
from utils.i18n import t
from utils.processed_class import ClipSqlHandler
from utils.zh_conv import zh_match

methods = Extractor.get_available_methods()


@dataclass
class DisplayConfig:
    image_path: str
    is_centered: bool
    text: str = ""


class PicMgr:
    # 图像高度锚定左侧按钮组总高，不按窗高：按窗高比例在竖版高窗下会让 guide.png 异常巨大。
    IMAGE_HEIGHT_RATIO = 0.75  # 空态图高度占按钮组总高的比例
    TEXT_MARGIN = 10  # 文字与图片的间距
    
    def __init__(self, view):
        self.view = view
        self.image_label: Optional[ImageLabel] = None
        self.text_label: Optional[BodyLabel] = None
        self.display_cfg: DisplayConfig = None

    def set_success(self):
        self._clear_widgets()

    def set_empty(self):
        self.view._set_filter_visible(False)
        cfg = DisplayConfig(
            image_path=":/ags/empty.png", is_centered=True, text=t("杂鱼~ 八嘎www 你真有看说明搞懂了吗~ (≧▽≦*)o☝")
        )
        self.display_cfg = cfg
        self._show_display()

    def set_guide(self):
        self.view._set_filter_visible(False)
        cfg = DisplayConfig(
            image_path=":/ags/guide.png", is_centered=False, text=t("选一种输入方式吧 ♬")
        )
        # 引导图高度 = 按钮组总高
        cfg.height_ratio = 1.0
        self.display_cfg = cfg
        self._show_display()

    def _clear_widgets(self):
        for widget in [self.image_label, self.text_label]:
            if widget:
                try:
                    widget.setParent(None)
                    widget.deleteLater()
                except RuntimeError:
                    pass
        self.image_label = None
        self.text_label = None

    def _show_display(self):
        self._clear_widgets()

        parent = self._get_or_create_scroll_widget()
        pixmap = self._load_pixmap(self.display_cfg.image_path)
        if not pixmap:
            return

        self.image_label = self._create_image_label(parent, pixmap)
        safe_single_shot(0, self._apply_layout)

    def _get_or_create_scroll_widget(self) -> QWidget:
        scroll_widget = self.view.selectScrollingRegion.widget()
        if not scroll_widget:
            scroll_widget = QWidget()
            scroll_widget.setStyleSheet("QWidget {background-color: transparent;}")
            self.view.selectScrollingRegion.setWidget(scroll_widget)
        return scroll_widget

    def _load_pixmap(self, image_path: str) -> Optional[QPixmap]:
        pixmap = QPixmap(image_path)
        return pixmap if not pixmap.isNull() else None

    def _create_image_label(self, parent: QWidget, pixmap: QPixmap) -> ImageLabel:
        label = ImageLabel(parent)
        label.setScaledContents(True)
        label.setImage(pixmap)
        label.lower()
        return label

    def _create_text_label(self, parent: QWidget, text: str, is_centered: bool) -> BodyLabel:
        label = BodyLabel(text, parent)
        label.setAlignment(Qt.AlignCenter if is_centered else Qt.AlignLeft)
        if is_centered:
            scroll_width = self.view.selectScrollingRegion.width()
            label.setFixedWidth(scroll_width)
        return label

    def _calculate_image_size(self, pixmap: QPixmap) -> QSize:
        # 基准 = 左侧按钮组四组总高（file/clip/methodSplit/extend 的 sizeHint 合计），
        # 不按窗高比例——竖版高窗下窗高比例会失控。
        base_height = self.view.inputBtnLayout.sizeHint().height()
        if hasattr(self.display_cfg, "height_ratio"):
            height_ratio = self.display_cfg.height_ratio
        else:
            height_ratio = self.IMAGE_HEIGHT_RATIO
        target_height = int(base_height * height_ratio)
        target_width = int(target_height * pixmap.width() / pixmap.height())
        return QSize(target_width, target_height)

    def _calculate_layout_positions(self, image_size: QSize, is_centered: bool,
                                    has_text: bool) -> dict:
        scroll_area = self.view.selectScrollingRegion
        scroll_width = scroll_area.width()
        scroll_height = scroll_area.height()

        img_width = image_size.width()
        img_height = image_size.height()
        if is_centered:
            img_x = (scroll_width - img_width) // 2
            if has_text:
                text_height = self.text_label.fontMetrics().height() if self.text_label else 0
                total_height = img_height + self.TEXT_MARGIN + text_height
                img_y = (scroll_height - total_height) // 2
                text_x = 0
                text_y = img_y + img_height + self.TEXT_MARGIN
            else:
                img_y = (scroll_height - img_height) // 2
                text_x = text_y = 0
        else:
            img_x = img_y = 0
            text_x = 0
            text_y = img_height + self.TEXT_MARGIN if has_text else 0

        return {
            'image_pos': (img_x, img_y),
            'text_pos': (text_x, text_y)
        }

    def _apply_layout(self):
        if not self.image_label:
            return
        pixmap = self.image_label.pixmap()
        if not pixmap or pixmap.isNull():
            return
        parent = self.image_label.parent()
        if not parent:
            return
        # 1. 计算图片尺寸并设置
        image_size = self._calculate_image_size(pixmap)
        self.image_label.setFixedSize(image_size)
        # 2. 创建文字标签（如果需要）
        if self.display_cfg.text:
            self.text_label = self._create_text_label(parent, self.display_cfg.text, self.display_cfg.is_centered)
        # 3. 计算位置
        positions = self._calculate_layout_positions(
            image_size,
            self.display_cfg.is_centered,
            bool(self.display_cfg.text)
        )
        # 4. 应用位置
        self.image_label.move(*positions['image_pos'])
        if self.text_label:
            self.text_label.move(*positions['text_pos'])
            self.text_label.show()

        self.image_label.show()


class AgsFromFileLayout(QHBoxLayout):
    def __init__(self, parent=None):
        super().__init__()
        self.view = parent
        self.gui = parent.gui
        self.extractor = Extractor()
        self.init_ui()

    def init_ui(self):
        self.fileSet = TransparentToolButton(FIF.FOLDER)
        self.fileSet.clicked.connect(self._onSelectFile)
        self.fromFileBtn = PushButton(f"from {t('文件')}", self.view)
        self.fromFileBtn.clicked.connect(self._onLoadFromFile)
        self.addWidget(self.fileSet)
        self.addWidget(self.fromFileBtn)

    def _onSelectFile(self):
        file, _ = QFileDialog.getOpenFileName(
            self.view, t("选择聚合搜索任务文件"), "", "Text Files (*.txt);;All Files (*)"
        )
        if file:
            conf.update(ags_file=file)
            self.fromFileBtn.setEnabled(True)
            TeachingTip.create(
                target=self.fileSet, title='', icon=InfoBarIcon.SUCCESS,
                content=f"{t('已设置并记录进配置')}:\n{file}",
                tailPosition=TeachingTipTailPosition.TOP_LEFT,
                duration=5000, parent=self.fromFileBtn
            )

    def _onLoadFromFile(self):
        if conf.ags_file.name == "":
            TeachingTip.create(
                target=self.fromFileBtn, title='', isClosable=False,
                content=t("先点击左侧按钮选择文本文件"),
                tailPosition=TeachingTipTailPosition.LEFT,
                duration=2000, parent=self.fromFileBtn
            )
            return
        try:
            content_obj = self.extractor.change_file(conf.ags_file).load()  # extractor 初始化没设 file，在读时统一处理 change_file
            def make_search_tasks_from_file(text):
                return content_obj.extracted
            self.view.set_select(make_search_tasks_func=make_search_tasks_from_file)
        except Exception as e:
            notify.show(
                "error",
                title='', content=f"{t('加载失败')}: {str(e)}",
                orient=Qt.Horizontal, is_closable=True, position=InfoBarPosition.BOTTOM,
                duration=-1, parent=self.view
            )


class AgsFromClipLayout(QHBoxLayout):
    def __init__(self, parent=None):
        super().__init__()
        self.view = parent
        self.gui = parent.gui
        self.init_ui()

    def init_ui(self):
        self.clipNumSpinBox = CompactSpinBox(self.view)
        self.clipNumSpinBox.setRange(1, 10)
        self.clipNumSpinBox.setValue(5)

        self.fromClipBtn = PushButton(f"from {t('剪贴板')}", self.view)
        self.fromClipBtn.clicked.connect(self._onLoadFromClip)

        self.addWidget(self.clipNumSpinBox)
        self.addWidget(self.fromClipBtn)

    def _onLoadFromClip(self):
        limit = self.clipNumSpinBox.value()
        handler = ClipSqlHandler(
            conf.clip_db,
            f"{conf.clip_sql} limit {limit}",
            r".*"  # Match all - no regex filtering
        )
        items = handler.get_clip_items()
        filtered = [item.strip() for item in items if item and item.strip()]

        def make_search_tasks_from_clip(_text):
            return filtered
        self.view.set_select(make_search_tasks_func=make_search_tasks_from_clip)


class AggrSearchView(QWidget):
    def __init__(self, parent=None, *, host_window=None):
        QWidget.__init__(self)
        self.gui = parent
        # 动作后关窗的宿主窗口（ToolWorkspaceWindow），由挂页方注入。
        self.host_window = host_window
        self.pic_mgr = PicMgr(self)
        self.init_ui()

    def init_ui(self):
        self.main_layout = VBoxLayout(self)

        first_row = QHBoxLayout()
        self.inputBtnLayout = QtWidgets.QVBoxLayout()
        self.selection_widgets = []
        self.set_inputBtn()
        
        selectLayout = QtWidgets.QVBoxLayout()
        self.selectScrollingRegion = SmoothScrollArea()
        self.selectScrollingRegion.setWidgetResizable(True)
        # 竖窗：右列撑满高度（expanding + stretch 1），壁纸因此锚定区域左上。
        self.selectScrollingRegion.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        selectLayout.addWidget(self.selectScrollingRegion, 1)
        
        first_row.addLayout(self.inputBtnLayout)
        first_row.addLayout(selectLayout, 1)

        second_row = QHBoxLayout()
        self.runBtn = PrimaryPushButton(FIF.PLAY, t("运行"), self)
        self.runBtn.clicked.connect(self.run)
        self.runBtn.setDisabled(1)
        second_row.addWidget(self.runBtn)

        # first_row 占 stretch：左右两列撑满窗口高度；runBtn 行不占。
        self.main_layout.addLayout(first_row, 1)
        self.main_layout.addLayout(second_row)
        self.setLayout(self.main_layout)
        self.pic_mgr.set_guide()

    def set_inputBtn(self):
        self.fileLayout = AgsFromFileLayout(self)
        self.inputBtnLayout.addLayout(self.fileLayout)

        if pathlib.Path(conf.clip_db).exists():
            self.clipLayout = AgsFromClipLayout(self)
            self.inputBtnLayout.addLayout(self.clipLayout)

        extractor_module = importlib.import_module('utils.ags.extractor')
        default_method = methods[0]
        self._current_method_func = getattr(extractor_module, default_method)

        self.methodSplitBtn = SplitPushButton(f"from {default_method}", self)
        self.methodSplitBtn.setMaximumWidth(165)
        self.methodSplitBtn.hBoxLayout.itemAt(0).setAlignment(Qt.Alignment())
        self.methodSplitBtn.clicked.connect(
            lambda: self.set_select(make_search_tasks_func=self._current_method_func)
        )

        menu = RoundMenu(parent=self.methodSplitBtn)
        for method in methods:
            func = getattr(extractor_module, method)
            menu.addAction(Action(f"from {method}", triggered=lambda checked, m=method, f=func: self._switch_method(m, f)))
        self.methodSplitBtn.setFlyout(menu)

        self.inputBtnLayout.addWidget(self.methodSplitBtn)
        
        extendLayout = QHBoxLayout()
        self.agsDocBtn = PrimaryToolButton(FIF.QUESTION)
        self.agsDocBtn.clicked.connect(lambda: self.gui.open_url_by_browser(cgs_doc_url('/feat/ags')))
        self.extendBtn = PushButton(FIF.ADD, t("待扩展.."), self)
        self.extendBtn.setDisabled(1)
        extendLayout.addWidget(self.agsDocBtn)
        extendLayout.addWidget(self.extendBtn)
        
        self.inputBtnLayout.addLayout(extendLayout)

        self.filterSeparator = HorizontalSeparator(self)
        self.filterSeparator.setObjectName("AgsFilterSeparator")
        self.filterEdit = SearchLineEdit(self)
        self.filterEdit.setObjectName("AgsLiveFilterEdit")
        self.filterEdit.setPlaceholderText(t("筛选待搜关键词"))
        self.filterEdit.setClearButtonEnabled(True)
        self.filterEdit.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.filterEdit.textChanged.connect(self.filter_selection_keywords)
        self.filterEdit.searchSignal.connect(self.filter_selection_keywords)
        self.filterEdit.clearSignal.connect(lambda: self.filter_selection_keywords(""))
        self.inputBtnLayout.addWidget(self.filterSeparator)
        self.inputBtnLayout.addWidget(self.filterEdit)
        self._set_filter_visible(False)

        self.inputBtnLayout.addStretch()

    def _set_filter_visible(self, visible: bool) -> None:
        show = bool(visible)
        self.filterSeparator.setVisible(show)
        self.filterEdit.setVisible(show)
        if not show and self.filterEdit.text():
            self.filterEdit.clear()

    def _switch_method(self, method_name, func):
        self._current_method_func = func
        self.methodSplitBtn.button.setText(f"from {method_name}")
        self.set_select(make_search_tasks_func=func)

    def _populate_search_keys(self, skeys: list[SearchKey]) -> None:
        self.selection_widgets = []
        scroll_content_widget = QWidget()
        content_layout = QtWidgets.QVBoxLayout(scroll_content_widget)
        content_layout.setAlignment(Qt.AlignTop)

        def add_select(search_key):
            row_widget = QWidget(scroll_content_widget)
            row = QHBoxLayout(row_widget)
            toggleBtn = TransparentToggleToolButton(FIF.ACCEPT_MEDIUM, row_widget)
            toggleBtn.setChecked(1)
            resetBtn = TransparentToolButton(FIF.CANCEL, row_widget)
            resetBtn.setToolTip(t("还原文本"))
            resetBtn.installEventFilter(ToolTipFilter(resetBtn, showDelay=300, position=ToolTipPosition.TOP))
            edit = LineEdit(row_widget)
            edit.group_idx = search_key.group_idx
            edit._row_widget = row_widget
            edit.setText(parse(search_key))
            edit.setClearButtonEnabled(True)
            edit.setMinimumWidth(160)
            edit.textChanged.connect(
                lambda _t: self.filter_selection_keywords(self.filterEdit.text()) if self.filterEdit.text().strip() else None
            )
            resetBtn.clicked.connect(lambda: edit.setText(search_key))
            for _ in (toggleBtn, edit, resetBtn):
                row.addWidget(_)
            content_layout.addWidget(row_widget)
            self.selection_widgets.append((toggleBtn, edit))

        for _ in skeys:
            add_select(_)

        self.selectScrollingRegion.setWidget(scroll_content_widget)
        if self.selection_widgets:
            self.pic_mgr.set_success()
            self.runBtn.setEnabled(1)
            self._set_filter_visible(True)
            if self.filterEdit.text().strip():
                self.filter_selection_keywords(self.filterEdit.text())
        else:
            self._set_filter_visible(False)
            self.runBtn.setDisabled(1)
            self.pic_mgr.set_empty()

    def set_select(self, make_search_tasks_func):
        clipboard = QApplication.clipboard()
        text = clipboard.text()
        skeys = [SearchKey(_, i) for i, _ in enumerate(make_search_tasks_func(text))]
        self._populate_search_keys(skeys)

    def inject_keywords(self, keywords: Sequence[str]) -> None:
        skeys = [
            SearchKey(str(kw).strip(), i)
            for i, kw in enumerate(keywords or ())
            if str(kw or "").strip()
        ]
        self._populate_search_keys(skeys)

    def clear_select(self) -> None:
        """Clear selection rows back to empty state and hide the live filter."""
        self.set_select(make_search_tasks_func=lambda _text: [])

    def get_select(self):
        selected_texts = []
        for toggleBtn, edit in self.selection_widgets:
            if toggleBtn.isChecked() and edit.text():
                selected_texts.append(SearchKey(edit.text(), edit.group_idx))
        return selected_texts

    def filter_selection_keywords(self, query: str = "") -> list[str]:
        """Live-filter aggregated search rows with bidirectional Trad/Simp zh_match."""
        needle = str(query or "").strip()
        matched: list[str] = []
        for _toggle, edit in self.selection_widgets:
            text = edit.text().strip()
            is_match = bool(text and zh_match(text, needle)) if needle else True
            row_widget = edit._row_widget
            row_widget.setVisible(is_match)
            if text and zh_match(text, needle):
                matched.append(text)
        return matched

    def trigger_external_search(self, keyword: str, *, auto_run: bool = True) -> list:
        """Populate an external keyword (e.g. preview tag middle/Ctrl click) and start aggregated search."""
        clean = str(keyword or "").strip()
        if not clean:
            return []
        self.last_external_keyword = clean
        self.set_select(make_search_tasks_func=lambda _text, _kw=clean: [_kw])
        selected = self.get_select()
        if auto_run and selected and getattr(self.gui, "ags_mgr", None) is not None:
            self.run()
        return selected

    def run(self):
        selected_items = self.get_select()
        print(selected_items)
        self.gui.ags_mgr.extractor = self.fileLayout.extractor  # 传递 extractor 引用给 manager
        self.gui.ags_mgr.run(selected_items)
        self.host_window.close()
