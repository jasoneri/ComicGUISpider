# -*- coding: utf-8 -*-
"""addonsInterface：cell 网格页（挂 ToolWorkspaceWindow pivot）。

cell 尺寸恒定、不随窗口伸缩：窗口变宽只增加列数（FlowLayout reflow，行数向下延伸，
溢出走纵向滚动）。所有 cell 共用同一套比例——正方形格（边长 ``CELL_SIZE``）、
背景图 cover 铺满；排布只能改放置，不得改比例。

cell 家族：``RvCell``（redViewer 部署/运行/清理）、``ACGGRCell``（acggr 安装/运行/卸载）与
``CustomCell``（用户新增，定义持久化在 ``cgs_cfg.addonsCells``）为多按钮结构：卡片底 +
闭合边框，右上角方形双钮组（dlBtn / clearBtn）+ 整格点击 run；``BuiltinLogicCell``
是内置 icon-only 单按钮逻辑 cell 父类——只承载结构（正方形几何 / 背景 cover / 整格
点击），业务由子类的 ``activate`` 钩子提供。``SauceCell``（saucenao 以图搜源，按站点
是否 R18 条件可见）即该父类下的子类。另有常驻末位的 ``MgrCell``
（新增 / 清理管理开关）。

全部 cell 于本页首次 show 才构造：页面壳本身不碰 DB、不做扫描，不吃启动路径。
网格顺序：rvCell → acggrCell（常驻）→ sauceCell（条件）→ 自定义 cell（创建序）→ mgrCell。
"""
from __future__ import annotations

import math
import subprocess
from pathlib import Path

from PySide6.QtCore import QSize, Qt, QUrl, QVariantAnimation, Signal
from PySide6.QtGui import QColor, QDesktopServices, QPainter, QPixmap
from PySide6.QtWidgets import (
    QFileDialog,
    QFrame,
    QGraphicsBlurEffect,
    QGraphicsEffect,
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QWidget,
)
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    FluentIcon as FIF,
    FlowLayout,
    ImageLabel,
    InfoBarIcon,
    InfoBarPosition,
    PrimaryToolButton,
    PushButton,
    SingleDirectionScrollArea,
    ToggleToolButton,
    ToolButton,
    ToolTipFilter,
    TransparentToolButton,
    VBoxLayout,
)

from GUI.core import notify
from GUI.core.theme.button_variant import apply_button_variant
from GUI.uic.qfluent import MonkeyPatch as FluentMonkeyPatch
from utils import conf, curr_os
from utils.config.qc import cgs_cfg
from utils.i18n import t
from utils.uv_tools import AcggrUvRuntime
from variables import PYPI_SOURCE
from .dialog import MODE_BIN, CommandEditDialog, CustomCellDialog
from .remap_dialog import RemapRulesDialog

# —— cell 设计系统：所有排布只改放置、不改比例 ——
CELL_SIZE = 147                                 # 正方形边长（恒定）
CELL_BTN_GAP = 5                                # 钮组行间距
GRID_GAP = 12                                   # 网格横纵间距；列数 = floor((宽+间距)/(边长+间距))
CELL_SQ_BTN = 36                                # 右上角方形三钮组边长
CELL_SQ_INSET = 6                               # 三钮组距格顶/右缘
# 清理模式抖动：burst 0.75s + rest 1.35s 循环。burst 后必须 rest——持续 motion 会被动
# 抢占注意力，反而成为干扰；包络取 sin² 使边缘小、中间大、首末严格归零。
WOBBLE_ANGLE = 2.5                              # 抖动峰值幅度（度）
WOBBLE_BURST_MS = 750                           # 单次抖动时长（约 2 个振荡周期）
WOBBLE_REST_MS = 1350                           # 抖动后的停歇
WOBBLE_FREQ_HZ = 3.0                            # 振荡频率
MASK_BTN_SIZE = int(CELL_SIZE * math.sqrt(0.75)) + 1  # rmBtn 边长：占格面积 ≥75%
MASK_BLUR_RADIUS = 16                           # 遮罩冰冻玻璃模糊半径
LOGIC_CELL_BG_OPACITY = 0.85                    # 内置逻辑 cell 背景透明度：无按钮层遮挡，背景即格面本体


class _WobbleEffect(QGraphicsEffect):
    """整格微旋转抖动：源位图（含子按钮与遮罩）绕格心旋转后绘制。

    动 geometry 会跟 FlowLayout 抢位置；effect 只改绘制不改几何，布局零感知。
    角部超出格界的微量裁切即旋转观感；angle=0 时直绘源图（无副作用）。
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self._angle = 0.0

    def setAngle(self, angle: float):
        if angle != self._angle:
            self._angle = angle
            self.update()

    def draw(self, painter: QPainter):
        pix = self.sourcePixmap(Qt.LogicalCoordinates, None, QGraphicsEffect.PadToEffectiveBoundingRect)
        if pix.isNull():
            return
        if not self._angle:
            painter.drawPixmap(0, 0, pix)
            return
        w, h = pix.width(), pix.height()
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        painter.translate(w / 2, h / 2)
        painter.rotate(self._angle)
        painter.drawPixmap(-w / 2, -h / 2, pix)
        painter.restore()


class _WinOS:
    file_type = ".exe"
    script_type = "Script Exe (*.exe)"
    run_cmd = ["start", "/B"]
    run_cmd_kw = dict(start_new_session=True, shell=True, creationflags=0x00000008 | 0x00000200)


class _ElseOS:
    file_type = ".sh"
    script_type = "Script Files (*.sh)"
    run_cmd = [curr_os.shell]
    run_cmd_kw = dict(start_new_session=True, shell=True)


_TmpCurrOs = _WinOS if curr_os.shell == "powershell" else _ElseOS


def _set_cell_background(bg: ImageLabel, icon: str) -> None:
    """把背景图按 cover 铺满整格（所有 cell 共用）。

    ``ImageLabel.setImage()`` 内部会 ``setFixedSize(图片原始尺寸)``，覆盖调用前设好的
    geometry：源图小于格边长时背景会缩成原图大小而铺不满。故先按
    KeepAspectRatioByExpanding 放大到不小于格尺寸、居中裁成正方形，再在 setImage
    之后重新钉回格几何。
    """
    pixmap = QPixmap(icon)
    if pixmap.isNull():
        return
    scaled = pixmap.scaled(CELL_SIZE, CELL_SIZE,
                           Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
    x = (scaled.width() - CELL_SIZE) // 2
    y = (scaled.height() - CELL_SIZE) // 2
    bg.setImage(scaled.copy(x, y, CELL_SIZE, CELL_SIZE))
    # setImage 的 setFixedSize(图片尺寸) 会覆盖先前的 geometry，必须再钉一次
    bg.setGeometry(1, 1, CELL_SIZE - 2, CELL_SIZE - 2)


class ToolCell(QFrame):
    """多按钮卡片 cell 基类：卡片底 + 闭合边框（AddonsCell 规则）+ 右上角双钮组。

    双钮命名固定 dlBtn / clearBtn（PrimaryToolButton / ToolButton），
    边长 CELL_SQ_BTN、整组固定于右上角（inset CELL_SQ_INSET）；点格面触发子类
    ``run``（背景层对鼠标透明，点击才落到本格）；子类只补背景、图标与提示。
    """

    def __init__(self, host_window, parent=None):
        super().__init__(parent)
        self.host_window = host_window
        self.setObjectName("AddonsCell")
        self.setFixedSize(CELL_SIZE, CELL_SIZE)

        self.bg = ImageLabel(self)
        self.bg.setScaledContents(True)
        self.bg.setBorderRadius(9, 9, 9, 9)
        # 背景对鼠标透明：整格点击（run）必须落到本格，不被背景层吃掉
        self.bg.setAttribute(Qt.WA_TransparentForMouseEvents, True)

        self.dlBtn = PrimaryToolButton(self)
        self.clearBtn = ToolButton(self)
        group_w = 2 * CELL_SQ_BTN + CELL_BTN_GAP
        x0 = CELL_SIZE - CELL_SQ_INSET - group_w
        for i, btn in enumerate((self.dlBtn, self.clearBtn)):
            btn.setFixedSize(CELL_SQ_BTN, CELL_SQ_BTN)
            btn.move(x0 + i * (CELL_SQ_BTN + CELL_BTN_GAP), CELL_SQ_INSET)
            btn.raise_()
            btn.installEventFilter(ToolTipFilter(btn))
        self.setCursor(Qt.PointingHandCursor)

    def sizeHint(self):
        # FlowLayout 以 item.sizeHint() 做 reflow 排布：固定尺寸必须由 sizeHint 如实上报。
        return QSize(CELL_SIZE, CELL_SIZE)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.run()
        super().mousePressEvent(event)

    def run(self):
        """整格点击的业务动作（子类实现）。"""
        raise NotImplementedError

    def _infobar_host(self) -> QWidget:
        parent = self.parentWidget()
        if isinstance(parent, _GridHost):
            return parent._page
        return self


class RvCell(ToolCell):
    """redViewer 格：部署 / 运行 / 清理，比例锁定。

    dlBtn = 部署（open releases 页）；clearBtn = 清 rv_script；点格面 = 运行 rV 脚本。
    """

    def __init__(self, host_window, parent=None):
        super().__init__(host_window, parent)
        _set_cell_background(self.bg, ":/tools/rv.png")
        self.bg.lower()

        self.dlBtn.setIcon(FIF.DOWNLOAD)
        self.dlBtn.setToolTip(t("rV 下载"))
        self.dlBtn.setAccessibleName(t("rV 下载"))
        self.clearBtn.setIcon(FIF.BROOM)
        self.clearBtn.setToolTip(t("清除已配置的rV脚本"))
        self.clearBtn.setAccessibleName(t("清除已配置的rV脚本"))
        self.setToolTip(t("运行rV脚本"))
        self._sync_clear_state()

        self.dlBtn.clicked.connect(self.deploy)
        self.clearBtn.clicked.connect(self.broom)

    def _sync_clear_state(self):
        rv = conf.rv_script
        self.clearBtn.setEnabled(bool(rv and str(rv) != "."))

    def deploy(self):
        QDesktopServices.openUrl(QUrl("https://github.com/jasoneri/redViewer/releases"))

    def broom(self):
        conf.update(rv_script="")
        self._sync_clear_state()

    def run(self):
        if _TmpCurrOs is not _WinOS:
            notify.show(
                "info",
                title='', content=t("非 Windows 平台请参考文档使用命令行部署并运行 redViewer"),
                parent=self,
                url="https://rv.101114105.xyz/deploy/#%E2%8C%98-2-%E5%91%BD%E4%BB%A4%E8%A1%8C-%E9%83%A8%E7%BD%B2-%E8%BF%90%E8%A1%8C%E2%80%94%E5%A4%9A%E5%90%88%E4%B8%80%E8%84%9F%E6%9C%AC",
                url_name=t("rV 下载"),
                icon=InfoBarIcon.INFORMATION,
                position=InfoBarPosition.BOTTOM,
                duration=-1,
            )
            return

        rv_script = conf.rv_script
        if not (rv_script and str(rv_script) != "." and rv_script.is_file() and rv_script.suffix == _TmpCurrOs.file_type):
            file, _ = QFileDialog.getOpenFileName(self, t("选择目录"), "", _TmpCurrOs.script_type)
            if not file:
                return
            conf.update(rv_script=file)
            rv_script = conf.rv_script
            self._sync_clear_state()

        cmd = _TmpCurrOs.run_cmd + [str(rv_script)]
        subprocess.Popen(cmd, cwd=str(rv_script.parent), **_TmpCurrOs.run_cmd_kw)
        self.host_window.close()


class BuiltinLogicCell(QFrame):
    """内置 icon-only 单按钮逻辑 cell 父类：结构与业务分离。

    结构（正方形几何 / 背景 cover 铺满 / 整格点击）集中在本父类，与
    cell 设计系统硬约束同源；子类只做两行类属性声明（背景 / 提示）外加一个
    ``activate`` 槽，即"新增一个内置逻辑 cell"的全部工作量。
    """

    bg_resource: str = ""             # 子类：背景资源路径（照 cell 设计系统 cover 铺满）
    tool_tip: str = ""                # 子类：tooltip 与无障碍名

    def __init__(self, gui, parent=None):
        super().__init__(parent)
        self.gui = gui
        # 独立 objectName：本类走 subscribe.qss 的 AddonsLogicCell 规则（无卡片底/边框，全透明）
        self.setObjectName("AddonsLogicCell")
        self.setFixedSize(CELL_SIZE, CELL_SIZE)

        # 背景图与其他 cell 同一套 cover 铺满规范；透明度取 85%——本类无按钮层，
        # 背景即格面本体，压到多按钮 cell 的 0.3 会糊成一片
        self.bg = ImageLabel(self)
        self.bg.setScaledContents(True)
        self.bg.setBorderRadius(9, 9, 9, 9)
        _set_cell_background(self.bg, self.bg_resource)
        bg_opacity = QGraphicsOpacityEffect(self.bg)
        bg_opacity.setOpacity(LOGIC_CELL_BG_OPACITY)
        self.bg.setGraphicsEffect(bg_opacity)
        self.bg.lower()

        # 只留铺满的背景图这一层：不叠同图 icon 按钮，也不挂底部文字说明
        self.setCursor(Qt.PointingHandCursor)
        self.setToolTip(self.tool_tip)
        self.setAccessibleName(self.tool_tip)

    def sizeHint(self):
        return QSize(CELL_SIZE, CELL_SIZE)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.activate()
        super().mousePressEvent(event)

    def activate(self):
        """子类钩子：整格点击的业务动作。"""
        raise NotImplementedError


class SauceCell(BuiltinLogicCell):
    """saucenao 以图搜源格。可见性由 ``AddonsInterface.set_sauce_visible`` 驱动。"""

    bg_resource = ":/tools/saucenao.png"

    @property
    def tool_tip(self) -> str:
        return t("以图搜索")

    def activate(self):
        def callback():
            bro = self.gui.BrowserWindow
            FluentMonkeyPatch.rbutton_menu_sauce(bro)
            target = bro.view.mapToGlobal(bro.view.rect().bottomLeft())
            target.setX(target.x() + 18)
            target.setY(target.y() - 18)
            guide = BodyLabel(t("1) 选择图片后点击搜索，等 saucenao 出结果。\n2) （隐藏可点击展开）选择(标题)文本，然后右键点击菜单项`Search by saucenao`。\n3) 文本将自动发送回主界面搜索框并进行搜索。\n注：saucenao 转如图的 ascii2d 有奇效"))
            img = ImageLabel()
            img.setImage(QPixmap(":/tools/ascii2d.png"))
            notify.show("info", title='', content='', parent=bro.view, icon=InfoBarIcon.INFORMATION, duration=7000,
                position=InfoBarPosition.TOP_LEFT, widgets=[guide, img])
        self.gui.open_url_by_browser("https://saucenao.com/", callback)


class ACGGRCell(ToolCell):
    """acggr 格：基于跨平台 ``uv_exc`` 安装、脱离侧启动与卸载 ``acggr-py``。

    dlBtn = 独立终端执行 ``uv tool install acggr-py --upgrade --force``；
    clearBtn = ``uv tool uninstall acggr-py``（按已安装态启禁）；
    点格面 = 无窗脱离 CGS 启动 ``uv tool run --from acggr-py acggr``。
    """

    def __init__(self, host_window, parent=None, *, runtime: AcggrUvRuntime | None = None):
        super().__init__(host_window, parent)
        self._runtime = runtime or AcggrUvRuntime()
        _set_cell_background(self.bg, ":/tools/acggr.png")
        self.bg.lower()

        self.dlBtn.setIcon(FIF.DOWNLOAD)
        self.dlBtn.setToolTip(t("安装 / 更新 acggr"))
        self.dlBtn.setAccessibleName(t("安装 / 更新 acggr"))
        self.clearBtn.setIcon(FIF.BROOM)
        self.clearBtn.setToolTip(t("卸载 acggr"))
        self.clearBtn.setAccessibleName(t("卸载 acggr"))
        self.setToolTip(t("运行 acggr"))
        self.setAccessibleName(t("运行 acggr"))
        self._sync_clear_state()

        self.dlBtn.clicked.connect(self.deploy)
        self.clearBtn.clicked.connect(self.clear_exe)

    def _sync_clear_state(self):
        self.clearBtn.setEnabled(self._runtime.is_installed())

    def deploy(self):
        index_url = PYPI_SOURCE.get(conf.pypi_source, PYPI_SOURCE[0])
        try:
            self._runtime.deploy(index_url)
        except OSError as exc:
            import logging
            logging.getLogger(__name__).warning("acggr uv install failed: %s", exc)
            notify.show(
                "error",
                title="",
                content=t("无法启动 uv 安装，请查看日志"),
                parent=self._infobar_host(),
                position=InfoBarPosition.TOP,
                duration=4500,
            )

    def clear_exe(self):
        try:
            self._runtime.uninstall()
        except (OSError, RuntimeError) as exc:
            import logging
            logging.getLogger(__name__).warning("acggr uninstall failed: %s", exc)
            self._sync_clear_state()
            notify.show(
                "warning",
                title="",
                content=t("卸载 acggr 失败，请查看日志"),
                parent=self._infobar_host(),
                position=InfoBarPosition.TOP,
                duration=4500,
            )
            return
        self._sync_clear_state()
        notify.show(
            "success",
            title="",
            content=t("已卸载 acggr"),
            parent=self._infobar_host(),
            position=InfoBarPosition.TOP,
            duration=2500,
        )

    def run(self):
        if not self._runtime.is_installed():
            self._sync_clear_state()
            notify.show(
                "warning",
                title="",
                content=t("尚未安装 acggr，请先点击右上角下载按钮安装"),
                parent=self._infobar_host(),
                position=InfoBarPosition.TOP,
                duration=3500,
            )
            return
        self._sync_clear_state()
        try:
            self._runtime.launch()
        except OSError as exc:
            import logging
            logging.getLogger(__name__).warning("acggr launch failed: %s", exc)
            notify.show(
                "error",
                title="",
                content=t("启动 acggr 失败，请查看日志"),
                parent=self._infobar_host(),
                position=InfoBarPosition.TOP,
                duration=4500,
            )
            return
        self.host_window.close()


class _CellMask(QWidget):
    """清理模式遮罩：父格快照模糊 + 压暗 + 居中大 rmBtn。

    用快照而非实时模糊，是因为每个 cell 只有一个 QGraphicsEffect 槽位（已被微旋转
    常驻占用）。快照挂在自己的 backdrop 标签上过 QGraphicsBlurEffect，可随格一同旋转；
    清理模式下内容静态，进入时抓一次即可。
    """

    close_clicked = Signal()

    def __init__(self, parent):
        super().__init__(parent)
        self.setObjectName("AddonsCellMask")
        self.setGeometry(0, 0, CELL_SIZE, CELL_SIZE)
        self.backdrop = QLabel(self)
        self.backdrop.setGeometry(0, 0, CELL_SIZE, CELL_SIZE)
        self.backdrop.setScaledContents(True)
        blur = QGraphicsBlurEffect(self.backdrop)
        blur.setBlurRadius(MASK_BLUR_RADIUS)
        blur.setBlurHints(QGraphicsBlurEffect.QualityHint)
        self.backdrop.setGraphicsEffect(blur)
        self.closeBtn = TransparentToolButton(FIF.CLOSE, self)
        self.closeBtn.setIconSize(QSize(72, 72))
        self.closeBtn.setFixedSize(MASK_BTN_SIZE, MASK_BTN_SIZE)
        offset = (CELL_SIZE - MASK_BTN_SIZE) // 2
        self.closeBtn.setGeometry(offset, offset, MASK_BTN_SIZE, MASK_BTN_SIZE)
        self.closeBtn.setCursor(Qt.PointingHandCursor)
        self.closeBtn.setToolTip(t("删除此 cell"))
        self.closeBtn.setAccessibleName(t("删除"))
        self.closeBtn.installEventFilter(ToolTipFilter(self.closeBtn))
        self.closeBtn.clicked.connect(self.close_clicked)

    def refresh_backdrop(self):
        """抓父格内容（先隐藏自身，避免抓到自己）→ 压暗合成 → 设为模糊底图。"""
        self.hide()
        snapshot = self.parent().grab()
        self.show()
        image = snapshot.toImage()
        painter = QPainter(image)
        painter.fillRect(image.rect(), QColor(120, 120, 120, 96))
        painter.end()
        self.backdrop.setPixmap(QPixmap.fromImage(image))


class CustomCell(ToolCell):
    """用户自定义格：选/换执行文件或命令行，再运行。

    与 ``RvCell`` 同构（``ToolCell`` 基类 + 右上角方形双钮组）：dlBtn = 选/换执行
    指定，clearBtn = 清执行指定，点格面 = 运行；格面下方挂文件名/命令行标签。
    配置改动经 ``changed`` 交页面即时落盘；删除由 ``MgrCell`` 的清理管理模式触发。
    """

    changed = Signal(object)        # (更新后的 cell data dict)
    close_requested = Signal()      # 清理模式点 CLOSE：页面删格并落盘

    def __init__(self, host_window, data: dict, parent=None):
        super().__init__(host_window, parent)
        self.gui = host_window.gui
        self.data = data

        if icon := data.get("icon"):
            _set_cell_background(self.bg, icon)
            self.bg.lower()

        # bin 模式配文件夹图标、命令行模式配终端图标（qfw 无 FIF.COMMAND）
        self.dlBtn.setIcon(FIF.FOLDER if self.data.get("mode") == MODE_BIN else FIF.COMMAND_PROMPT)
        self.dlBtn.setAccessibleName(t("执行方式"))
        self.clearBtn.setIcon(FIF.BROOM)
        self.clearBtn.setToolTip(t("清除已配置的执行文件/命令行（cell 保留，只清执行指定）"))
        self.clearBtn.setAccessibleName(t("清除"))
        self.setToolTip(t("运行"))

        # 底部标签：执行指定（bin 模式文件名含后缀 / cmd 模式全文）
        self.nameLabel = BodyLabel(self)
        self.nameLabel.setAlignment(Qt.AlignHCenter | Qt.AlignBottom)
        self.nameLabel.setGeometry(CELL_SQ_INSET, CELL_SIZE - 42, CELL_SIZE - 2 * CELL_SQ_INSET, 30)

        self.dlBtn.clicked.connect(self.pick_execute)
        self.clearBtn.clicked.connect(self.clear_execute)
        self._sync_state()

        # 清理模式态：遮罩懒建；微旋转 effect 常驻（angle=0 直绘源图，无副作用），动画按需启停
        self._manage_active = False
        self._mask: _CellMask | None = None
        self._wobble_phase = 0                           # 错峰相位：由页面按插入序赋值
        self._wobble = _WobbleEffect(self)
        self.setGraphicsEffect(self._wobble)
        self._wobble_anim = self._make_wobble_anim()

    def _make_wobble_anim(self) -> QVariantAnimation:
        """抖一抖停一会：burst 段用 sin² 包络起落振荡（首末严格归零），rest 段归零静默。

        各 cell 按 ``_wobble_phase`` 前置一段静默（lead），避免整片网格整齐划一地同抖。
        """
        steps = 25                                    # burst 内采样步数（30ms 级）
        burst_s = WOBBLE_BURST_MS / 1000
        total_ms = WOBBLE_BURST_MS + WOBBLE_REST_MS
        lead = (self._wobble_phase % 8) / 8 * WOBBLE_BURST_MS
        keys, last_step = [(0.0, 0.0)], 0.0
        for i in range(steps + 1):
            step = (lead + i * WOBBLE_BURST_MS / steps) / total_ms
            if step <= last_step:
                continue
            t = i / steps
            envelope = math.sin(math.pi * t) ** 2      # 0→1→0：边缘小、中间大、末态归零
            angle = WOBBLE_ANGLE * envelope * math.sin(2 * math.pi * WOBBLE_FREQ_HZ * burst_s * t)
            keys.append((step, angle))
            last_step = step
        keys.append((1.0, 0.0))                        # rest 段恒零（直绘源图，无副作用）
        anim = QVariantAnimation(self)
        anim.setDuration(total_ms)
        anim.setLoopCount(-1)
        anim.setKeyValues(keys)
        anim.valueChanged.connect(lambda v: self._wobble.setAngle(float(v)))
        return anim

    def set_manage_mode(self, active: bool):
        """清理模式：动作钮置灰 + 遮罩 + CLOSE 钮 + 整格微旋转；退出即复原。"""
        self._manage_active = active
        self.dlBtn.setEnabled(not active)
        self.clearBtn.setEnabled(not active and self._is_configured())
        if active:
            if self._mask is None:
                self._mask = _CellMask(self)
                self._mask.close_clicked.connect(self.close_requested)
            self._mask.raise_()
            self._mask.refresh_backdrop()   # 须在 show 前刷新（刷新时要隐藏自身抓父格）
            self._mask.show()
            self._wobble_anim.start()
        else:
            if self._mask is not None:
                self._mask.hide()
            self._wobble_anim.stop()
            self._wobble.setAngle(0.0)

    def sizeHint(self):
        return QSize(CELL_SIZE, CELL_SIZE)

    def _execute_label(self) -> str:
        if self.data.get("mode") == MODE_BIN:
            return Path(self.data["path"]).name if self.data.get("path") else t("选择执行文件")
        return t("命令行")

    def _is_configured(self) -> bool:
        return bool(self.data.get("path") if self.data.get("mode") == MODE_BIN else self.data.get("cmd"))

    def _sync_state(self):
        # dl 钮图标随模式切换；标签与 tooltip 展示执行指定（bin 文件名含后缀 / cmd 全文）
        self.dlBtn.setIcon(FIF.FOLDER if self.data.get("mode") == MODE_BIN else FIF.COMMAND_PROMPT)
        tip = self._execute_label()
        if self.data.get("cmd"):
            tip = self.data["cmd"]
        self.nameLabel.setText(self._execute_label())
        self.nameLabel.setToolTip(tip)
        self.dlBtn.setToolTip(tip)
        self.clearBtn.setEnabled(self._is_configured())

    def pick_execute(self):
        """bin 模式选/换执行文件；cmd 模式编辑命令行。改动经 changed 落盘。"""
        if self.data.get("mode") == MODE_BIN:
            file, _ = QFileDialog.getOpenFileName(self, t("选择目录"))
            if not file:
                return
            self.data["path"] = file
            self._sync_state()
            self.changed.emit(self.data)
            return
        from shiboken6 import isValid

        prev = getattr(self, "_cmd_dialog", None)
        if prev is not None and isValid(prev):
            prev.reject()
        dialog = CommandEditDialog(self.data.get("cmd") or "", self.host_window)
        self._cmd_dialog = dialog

        def _on_accepted(dlg=dialog):
            if not dlg.command:
                return
            self.data["cmd"] = dlg.command
            self._sync_state()
            self.changed.emit(self.data)

        def _on_finished(_code=0, dlg=dialog):
            if getattr(self, "_cmd_dialog", None) is dlg:
                self._cmd_dialog = None
            if isValid(dlg):
                dlg.deleteLater()

        dialog.accepted.connect(_on_accepted)
        dialog.finished.connect(_on_finished)
        dialog.open()

    def clear_execute(self):
        if self.data.get("mode") == MODE_BIN:
            self.data["path"] = ""
        else:
            self.data["cmd"] = ""
        self._sync_state()
        self.changed.emit(self.data)

    def run(self):
        if self.data.get("mode") == MODE_BIN:
            path = Path(self.data["path"])
            if not path.is_file():
                notify.show("warning", title="", content=t("执行文件不存在：%s", path), parent=self,
                                position=InfoBarPosition.TOP, duration=4000)
                return
            subprocess.Popen([str(path)], cwd=str(path.parent), start_new_session=True)
        else:
            cmd = self.data.get("cmd") or ""
            if not cmd:
                notify.show("warning", title="", content=t("请填写命令行"), parent=self,
                                position=InfoBarPosition.TOP, duration=4000)
                return
            # 与 rvCell.run 同款脱离参数（Windows 下 DETACHED_PROCESS 免得闪控制台窗）
            subprocess.Popen(cmd, **_TmpCurrOs.run_cmd_kw)
        self.host_window.close()


class MgrCell(QFrame):
    """常驻网格末位的管理格：上 addBtn 新增自定义 cell，下 rmBtn 切清理管理模式。

    清理模式下自定义 cell 动作钮置灰 + 遮罩 + 居中 CLOSE 钮 + 整格微旋转抖动；
    点 CLOSE 直接删格并落盘，再点 rmBtn 退出。
    """

    clicked = Signal()              # addBtn：弹自定义 cell 创建对话框
    manage_toggled = Signal(bool)   # rmBtn：清理管理模式开关

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("AddonsMgrCell")
        self.setFixedSize(CELL_SIZE, CELL_SIZE)

        col = VBoxLayout(self)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(CELL_BTN_GAP)
        # 上下两钮各占半格、铺满宽高（需显式传 Qt.Alignment()，qfluent VBox 默认 AlignTop 不填充）
        self.addBtn = TransparentToolButton(FIF.ADD)
        self.addBtn.setIconSize(QSize(40, 40))
        self.addBtn.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.addBtn.setToolTip(t("添加自定义 cell"))
        self.addBtn.setAccessibleName(t("添加"))
        self.addBtn.installEventFilter(ToolTipFilter(self.addBtn))
        self.addBtn.clicked.connect(self.clicked.emit)
        col.addWidget(self.addBtn, 1, Qt.Alignment())
        self.rmBtn = ToggleToolButton(FIF.DELETE)
        self.rmBtn.setIconSize(QSize(40, 40))
        self.rmBtn.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.rmBtn.setToolTip(t("清理管理模式（再点退出）"))
        self.rmBtn.setAccessibleName(t("清理管理模式（再点退出）"))
        self.rmBtn.installEventFilter(ToolTipFilter(self.rmBtn))
        self.rmBtn.toggled.connect(self.manage_toggled)
        # 激活态浅红 = subscribe.qss 的 danger 按钮变种（色板规则集中在 qss，py 只标记）
        self.rmBtn.setProperty("variant", "danger")
        apply_button_variant(self.rmBtn)
        col.addWidget(self.rmBtn, 1, Qt.Alignment())

    def sizeHint(self):
        return QSize(CELL_SIZE, CELL_SIZE)


class _GridHost(QWidget):
    """FlowLayout 宿主：widgetResizable 滚动区只认 widget 最小高，故宿主每次变宽/变窄后
    都要重算最小高（行数随宽 reflow）。"""

    def __init__(self, page, parent=None):
        super().__init__(parent)
        self._page = page

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._page._sync_grid_height()


class AddonsInterface(QWidget):
    """addonsInterface 页（挂 ToolWorkspaceWindow pivot，显示名 addons）。"""

    def __init__(self, gui, parent=None, *, host_window=None):
        super().__init__(parent)
        self.gui = gui
        # 动作后关窗的宿主窗口（ToolWorkspaceWindow）。
        self.host_window = host_window or parent
        self.setObjectName("addonsInterface")
        # 懒构造：本页首次 show 才建全部 cell
        self.rvCell = None
        self.acggrCell = None
        self.sauceCell = None
        self.mgrCell = None
        self.customCells: list[CustomCell] = []
        self._cells_built = False
        self._sauce_visible = False
        self._manage_mode = False
        self.init_ui()

    def init_ui(self):
        main = VBoxLayout(self)
        main.setContentsMargins(0, 0, 0, 0)
        main.setSpacing(8)
        self.toolbar_shell = QFrame(self)
        self.toolbar_shell.setObjectName("AddonsToolbarShell")
        toolbar = QHBoxLayout(self.toolbar_shell)
        toolbar.setContentsMargins(12, 6, 12, 6)
        toolbar.setSpacing(8)
        toolbar.addWidget(CaptionLabel(t("标题映射规则"), self.toolbar_shell))
        toolbar.addStretch(1)
        self.remapRulesBtn = PushButton(FIF.EDIT, t("映射规则"), self.toolbar_shell)
        self.remapRulesBtn.setObjectName("AddonsRemapRulesBtn")
        self.remapRulesBtn.clicked.connect(lambda _checked=False: self.open_remap_rules_dialog())
        toolbar.addWidget(self.remapRulesBtn)
        main.addWidget(self.toolbar_shell, 0, Qt.Alignment())
        self.grid_scroll = SingleDirectionScrollArea(self, Qt.Orientation.Vertical)
        self.grid_scroll.setObjectName("AddonsGridScroll")
        self.grid_scroll.setWidgetResizable(True)
        self.grid_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.grid_scroll.enableTransparentBackground()
        self.grid_host = _GridHost(self, self.grid_scroll)
        self.grid_host.setObjectName("AddonsGridHost")
        self.grid_flow = FlowLayout(self.grid_host)
        self.grid_flow.setContentsMargins(0, 0, 0, 0)
        self.grid_flow.setHorizontalSpacing(GRID_GAP)
        self.grid_flow.setVerticalSpacing(GRID_GAP)
        self.grid_scroll.setWidget(self.grid_host)
        # 需显式传 Qt.Alignment()：qfluent VBoxLayout.addWidget 默认 AlignTop，stretch 不填充。
        main.addWidget(self.grid_scroll, 1, Qt.Alignment())

    def showEvent(self, event):
        super().showEvent(event)
        self._ensure_cells()
        self.acggrCell._sync_clear_state()
        self._sync_grid_height()

    def set_sauce_visible(self, visible: bool):
        """sauceCell 按站点是否 R18 条件可见；页尚未构造时只记意图。"""
        self._sauce_visible = bool(visible)
        if self.sauceCell is not None:
            self.sauceCell.setVisible(self._sauce_visible)
        self._sync_grid_height()

    def _ensure_cells(self):
        """网格顺序：rvCell → acggrCell（常驻）→ sauceCell（条件）→ 自定义 cell（创建序）→ mgrCell（末位）。"""
        if self._cells_built:
            return
        self._cells_built = True
        self.rvCell = RvCell(self.host_window, self.grid_host)
        self.grid_flow.addWidget(self.rvCell)
        self.acggrCell = ACGGRCell(self.host_window, self.grid_host)
        self.grid_flow.addWidget(self.acggrCell)
        self.sauceCell = SauceCell(self.gui, self.grid_host)
        self.sauceCell.setVisible(self._sauce_visible)
        self.grid_flow.addWidget(self.sauceCell)
        for data in cgs_cfg.addonsCells.value:
            self._insert_custom_cell(data)
        self.mgrCell = MgrCell(self.grid_host)
        self.mgrCell.clicked.connect(self._on_add_cell)
        self.mgrCell.manage_toggled.connect(self._set_manage_mode)
        self.grid_flow.addWidget(self.mgrCell)

    def _set_manage_mode(self, active: bool):
        """清理模式开关：全部自定义 cell 置灰 + 遮罩 + CLOSE + 微旋转。"""
        self._manage_mode = active
        for cell in self.customCells:
            cell.set_manage_mode(active)

    def _insert_custom_cell(self, data: dict):
        cell = CustomCell(self.host_window, data, self.grid_host)
        cell.changed.connect(self._on_cell_changed)
        cell.close_requested.connect(lambda: self._remove_custom_cell(cell))
        cell._wobble_phase = len(self.customCells)   # 按插入序确定错峰，保证可复现
        cell._wobble_anim = cell._make_wobble_anim()
        cell.set_manage_mode(self._manage_mode)
        self.customCells.append(cell)
        index = self.grid_flow.indexOf(self.mgrCell)
        if index < 0:
            self.grid_flow.addWidget(cell)
        else:
            self.grid_flow.insertWidget(index, cell)

    def _remove_custom_cell(self, cell: CustomCell):
        """清理模式删除：直接移除并同步 yml 记录（无二次确认）。"""
        name = cell.data.get("name")
        self.grid_flow.removeWidget(cell)
        if cell in self.customCells:
            self.customCells.remove(cell)
        cell.hide()
        cell.deleteLater()
        cgs_cfg.addonsCells.value = [c for c in cgs_cfg.addonsCells.value if c.get("name") != name]
        cgs_cfg.save()
        self._sync_grid_height()

    def _on_cell_changed(self, data: dict):
        """cell 内改配置（换执行文件 / 编辑命令行 / 清理）即时落盘。"""
        cgs_cfg.addonsCells.value = [
            data if c.get("name") == data.get("name") else c for c in cgs_cfg.addonsCells.value]
        cgs_cfg.save()

    def _on_add_cell(self):
        from shiboken6 import isValid

        prev = getattr(self, "_add_dialog", None)
        if prev is not None and isValid(prev):
            prev.reject()
        dialog = CustomCellDialog([c.data.get("name") for c in self.customCells], self.host_window)
        self._add_dialog = dialog

        def _on_accepted(dlg=dialog):
            data = dlg.cell_data
            if not data:
                return
            cells = list(cgs_cfg.addonsCells.value)
            cells.append(data)
            cgs_cfg.addonsCells.value = cells
            cgs_cfg.save()
            self._insert_custom_cell(data)
            self._sync_grid_height()

        def _on_finished(_code=0, dlg=dialog):
            if getattr(self, "_add_dialog", None) is dlg:
                self._add_dialog = None
            if isValid(dlg):
                dlg.deleteLater()

        dialog.accepted.connect(_on_accepted)
        dialog.finished.connect(_on_finished)
        dialog.open()

    def open_remap_rules_dialog(self, *, store=None):
        dialog = RemapRulesDialog(self.host_window or self, store=store)
        dialog.exec()
        return dialog

    def _sync_grid_height(self):
        self.grid_host.setMinimumHeight(self.grid_flow.heightForWidth(max(1, self.grid_host.width())))
