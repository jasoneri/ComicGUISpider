import atexit
from collections import OrderedDict
from enum import Enum
import re

from PySide6.QtCore import QByteArray, QCoreApplication, QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QImage, QPainter, QPixmap, QTransform
from PySide6.QtSvg import QSvgRenderer
from qfluentwidgets import FluentIconBase, Theme
import qfluentwidgets.common.icon as _qf_icon_mod
from qfluentwidgets.common.icon import SvgIconEngine, getIconColor

_ORIG_DRAW_SVG_ICON = _qf_icon_mod.drawSvgIcon
_ORIG_WRITE_SVG = _qf_icon_mod.writeSvg
_ORIG_FLUENT_ICON_METHOD = FluentIconBase.icon
_SVG_PIXMAP_CACHE: "OrderedDict[tuple, QPixmap]" = OrderedDict()
_SVG_XML_CACHE: "OrderedDict[tuple, str]" = OrderedDict()
_QICON_CACHE: "OrderedDict[tuple, QIcon]" = OrderedDict()
_SVG_PIXMAP_CACHE_MAX = 384
_SVG_XML_CACHE_MAX = 256
_QICON_CACHE_MAX = 256
_CLEANUP_HOOKED = False


def _clear_qt_icon_caches() -> None:
    _SVG_PIXMAP_CACHE.clear()
    _QICON_CACHE.clear()


atexit.register(_clear_qt_icon_caches)


def _ensure_cleanup_hook() -> None:
    global _CLEANUP_HOOKED
    if _CLEANUP_HOOKED:
        return
    app = QCoreApplication.instance()
    if app is not None:
        _CLEANUP_HOOKED = True
        app.aboutToQuit.connect(_clear_qt_icon_caches)


def _cached_fluent_icon(self, theme=Theme.AUTO, color: QColor = None) -> QIcon:
    path = self.path(theme)
    if isinstance(path, str) and path.startswith(":/"):
        _ensure_cleanup_hook()
        color_key = QColor(color).name() if color else None
        key = (path, color_key)
        cached = _QICON_CACHE.get(key)
        if cached is not None:
            _QICON_CACHE.move_to_end(key)
            return cached
        qicon = _ORIG_FLUENT_ICON_METHOD(self, theme=theme, color=color)
        _QICON_CACHE[key] = qicon
        if len(_QICON_CACHE) > _QICON_CACHE_MAX:
            _QICON_CACHE.popitem(last=False)
        return qicon
    return _ORIG_FLUENT_ICON_METHOD(self, theme=theme, color=color)


def _cached_write_svg(icon_path: str, indexes=None, **attributes) -> str:
    if isinstance(icon_path, str) and icon_path.startswith(":/"):
        key = (
            icon_path,
            tuple(indexes) if indexes is not None else None,
            tuple(sorted((k, str(v)) for k, v in attributes.items())),
        )
        cached = _SVG_XML_CACHE.get(key)
        if cached is not None:
            _SVG_XML_CACHE.move_to_end(key)
            return cached
        rendered = _ORIG_WRITE_SVG(icon_path, indexes, **attributes)
        _SVG_XML_CACHE[key] = rendered
        if len(_SVG_XML_CACHE) > _SVG_XML_CACHE_MAX:
            _SVG_XML_CACHE.popitem(last=False)
        return rendered
    return _ORIG_WRITE_SVG(icon_path, indexes, **attributes)


def drawSvgIcon(icon, painter: QPainter, rect):
    rect_f = QRectF(rect)
    w, h = rect_f.width(), rect_f.height()
    if w <= 0 or h <= 0:
        return
    cache_id = None
    if isinstance(icon, bytes):
        cache_id = icon
    elif isinstance(icon, QByteArray):
        cache_id = bytes(icon)
    elif isinstance(icon, str) and (icon.startswith(":/") or icon.lstrip().startswith("<")):
        cache_id = icon

    dev = painter.device()
    if (
        cache_id is not None
        and dev is not None
        and painter.transform().type()
        in (QTransform.TransformationType.TxNone, QTransform.TransformationType.TxTranslate)
    ):
        dpr = float(dev.devicePixelRatioF() or 1.0)
        _ensure_cleanup_hook()
        px_w = max(1, round(w * dpr))
        px_h = max(1, round(h * dpr))
        key = (cache_id, px_w, px_h, round(dpr * 100))
        pix = _SVG_PIXMAP_CACHE.get(key)
        if pix is not None:
            _SVG_PIXMAP_CACHE.move_to_end(key)
        else:
            img = QImage(px_w, px_h, QImage.Format.Format_ARGB32_Premultiplied)
            img.fill(Qt.GlobalColor.transparent)
            svg_painter = QPainter(img)
            svg_painter.setRenderHints(
                QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform
            )
            QSvgRenderer(icon).render(svg_painter, QRectF(0.0, 0.0, float(px_w), float(px_h)))
            svg_painter.end()
            pix = QPixmap.fromImage(img)
            pix.setDevicePixelRatio(dpr)
            _SVG_PIXMAP_CACHE[key] = pix
            if len(_SVG_PIXMAP_CACHE) > _SVG_PIXMAP_CACHE_MAX:
                _SVG_PIXMAP_CACHE.popitem(last=False)
        painter.drawPixmap(QPointF(rect_f.x(), rect_f.y()), pix)
        return

    _ORIG_DRAW_SVG_ICON(icon, painter, rect)


_qf_icon_mod.writeSvg = _cached_write_svg
_qf_icon_mod.drawSvgIcon = drawSvgIcon
FluentIconBase.icon = _cached_fluent_icon


FIXED_LIGHT_SURFACE_ICON = "#111111"
_PAINT_ATTR_RE = re.compile(r'\b(?P<name>fill|stroke)="(?P<value>[^"]+)"')
_SKIP_VALUES = {"none", "transparent"}


_SVG_SOURCES = {
    "configDialog/discord": """<svg xmlns="http://www.w3.org/2000/svg" width="96" height="96" viewBox="0 0 24 24"><path fill="currentColor" d="M19.303 5.337A17.3 17.3 0 0 0 14.963 4c-.191.329-.403.775-.552 1.125a16.6 16.6 0 0 0-4.808 0C9.454 4.775 9.23 4.329 9.05 4a17 17 0 0 0-4.342 1.337C1.961 9.391 1.218 13.35 1.59 17.255a17.7 17.7 0 0 0 5.318 2.664a13 13 0 0 0 1.136-1.836c-.627-.234-1.22-.52-1.794-.86c.149-.106.297-.223.435-.34c3.46 1.582 7.207 1.582 10.624 0c.149.117.287.234.435.34c-.573.34-1.167.626-1.793.86a13 13 0 0 0 1.135 1.836a17.6 17.6 0 0 0 5.318-2.664c.457-4.52-.722-8.448-3.1-11.918M8.52 14.846c-1.04 0-1.889-.945-1.889-2.101s.828-2.102 1.89-2.102c1.05 0 1.91.945 1.888 2.102c0 1.156-.838 2.1-1.889 2.1m6.974 0c-1.04 0-1.89-.945-1.89-2.101s.828-2.102 1.89-2.102c1.05 0 1.91.945 1.889 2.102c0 1.156-.828 2.1-1.89 2.1"/></svg>""",
    "configDialog/qq": """<svg role="img" viewBox="0 0 24 24" xmlns="http://www.w3.org/2000/svg"><title>QQ</title><path fill="currentColor" d="M21.395 15.035a40 40 0 0 0-.803-2.264l-1.079-2.695c.001-.032.014-.562.014-.836C19.526 4.632 17.351 0 12 0S4.474 4.632 4.474 9.241c0 .274.013.804.014.836l-1.08 2.695a39 39 0 0 0-.802 2.264c-1.021 3.283-.69 4.643-.438 4.673c.54.065 2.103-2.472 2.103-2.472c0 1.469.756 3.387 2.394 4.771c-.612.188-1.363.479-1.845.835c-.434.32-.379.646-.301.778c.343.578 5.883.369 7.482.189c1.6.18 7.14.389 7.483-.189c.078-.132.132-.458-.301-.778c-.483-.356-1.233-.646-1.846-.836c1.637-1.384 2.393-3.302 2.393-4.771c0 0 1.563 2.537 2.103 2.472c.251-.03.581-1.39-.438-4.673"/></svg>""",
    "tools/merge": """<svg xmlns="http://www.w3.org/2000/svg" width="60" height="60" viewBox="0 0 24 24"><path fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M7 8.25a2.75 2.75 0 1 0 0-5.5a2.75 2.75 0 0 0 0 5.5m0 0v7.5m0-7.5c0 2.9 2.35 5.25 5.25 5.25h2M7 15.75a2.75 2.75 0 1 0 0 5.5a2.75 2.75 0 0 0 0-5.5m7.25-2.25a2.75 2.75 0 1 0 5.5 0a2.75 2.75 0 0 0-5.5 0"/></svg>""",
    "tools/book_marked": """<svg xmlns="http://www.w3.org/2000/svg" width="60" height="60" viewBox="0 0 24 24"><g fill="none" stroke="currentColor" stroke-linejoin="round" stroke-width="2"><path stroke-linecap="round" d="M4.5 16.25V5.75a3 3 0 0 1 3-3h11a1 1 0 0 1 1 1v12.5H7.375M4.5 16.245v2.38"/><path stroke-linecap="round" d="M18.5 21.25H7a2.5 2.5 0 0 1 0-5h12.5v4a1 1 0 0 1-1 1"/><path d="M15.5 2.75h-6v7.517a.2.2 0 0 0 .341.142l1.952-1.952a1 1 0 0 1 1.414 0l1.952 1.952a.2.2 0 0 0 .341-.142z"/></g></svg>""",
    "tools/reboot_icon": """<svg xmlns="http://www.w3.org/2000/svg" width="1em" height="1em" viewBox="0 0 24 24"><path d="M0 0h24v24H0z" fill="none" /><g fill="none" stroke="currentColor" stroke-linecap="round" stroke-width="1.5"><path stroke-linejoin="round" d="m15.978 8.715l-.442-.453a4.92 4.92 0 0 0-7.072 0c-1.952 1.999-1.952 5.24 0 7.239a4.92 4.92 0 0 0 7.072 0a5.18 5.18 0 0 0 1.425-4.259m-.983-2.527h-2.652m2.651 0V6" /><path d="M7 3.338A9.95 9.95 0 0 1 12 2c5.523 0 10 4.477 10 10s-4.477 10-10 10S2 17.523 2 12c0-1.821.487-3.53 1.338-5" /></g></svg>""",
    "tools/rss": """<svg xmlns="http://www.w3.org/2000/svg" width="1em" height="1em" viewBox="0 0 100 100"><path d="M0 0h100v100H0z" fill="none" /><path fill="currentColor" d="M26.258 64.949a8.78 8.78 0 0 0-8.78 8.784a8.782 8.782 0 1 0 17.564 0a8.78 8.78 0 0 0-8.784-8.784" /><path fill="currentColor" d="M23.536 40.801c-.046 0-.09.006-.135.007v-.007h-3.464v.039a3.44 3.44 0 0 0-3.056 3.344h-.007v6.159h.041a3.43 3.43 0 0 0 3.021 3.002v.039H23.4v-.048c.045.001.09.007.135.007c12.772 0 23.173 10.321 23.311 23.061h-.033v3.464h.039a3.44 3.44 0 0 0 3.344 3.056v.007h6.158v-.041a3.43 3.43 0 0 0 3.002-3.021h.039v-3.464h-.006c-.137-19.657-16.166-35.604-35.853-35.604" /><path fill="currentColor" d="M83.119 76.403C82.98 43.664 56.308 17.07 23.536 17.07c-.046 0-.09.006-.135.007v-.007h-3.464v.039a3.44 3.44 0 0 0-3.056 3.344h-.007v6.159h.041a3.43 3.43 0 0 0 3.021 3.002v.039H23.4v-.048c.045.001.09.007.135.007c25.857 0 46.902 20.967 47.041 46.792h-.035v3.464h.039a3.44 3.44 0 0 0 3.344 3.056v.007h6.159v-.041a3.43 3.43 0 0 0 3.002-3.021h.039v-3.464h-.005z" /></svg>""",
    "configDialog/log": """<svg xmlns="http://www.w3.org/2000/svg" width="1em" height="1em" viewBox="0 0 512 512"><path d="M0 0h512v512H0z" fill="none" /><path fill="currentColor" fill-rule="evenodd" d="M321.923 42.667H87.256v234.667h42.667v-192h174.293l81.707 81.706v110.294h42.666v-128zM85.573 448V320.028h28.81v105.394h55V448zm153.17-130.23q30.165 0 46.24 19.146q15.444 18.334 15.443 47.143q0 31.519-18.243 50.124q-15.714 16.075-43.44 16.075q-30.165 0-46.24-19.146q-15.443-18.334-15.443-47.866q0-30.887 18.243-49.491q15.804-15.985 43.44-15.985m-.09 22.578q-15.624 0-24.114 13.005q-7.676 11.74-7.676 30.164q0 21.315 9.121 33.055q8.58 11.108 22.759 11.108q15.534 0 24.204-13.095q7.676-11.56 7.676-30.526q0-20.862-9.121-32.603q-8.58-11.108-22.85-11.108m190.83 36.035v65.295q-11.018 3.704-15.534 4.877q-13.998 3.703-30.074 3.703q-31.61 0-48.136-15.895q-18.334-17.52-18.334-48.859q0-36.035 22.759-54.368q16.527-13.365 44.614-13.366q24.024 0 44.705 8.76l-9.844 22.488q-9.754-4.876-17.07-6.819q-7.315-1.941-16.075-1.941q-20.952 0-30.887 13.637q-8.399 11.559-8.399 30.435q0 22.669 12.644 34.138q10.115 9.212 25.107 9.212q8.76 0 16.617-2.98v-25.74H379.54v-22.577z" /></svg>""",
    "configDialog/monitor": """<svg xmlns="http://www.w3.org/2000/svg" width="1em" height="1em" viewBox="0 0 48 48"><path d="M0 0h48v48H0z" fill="none" /><path fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="4" d="M4 22h4l4-11l5 26l6-17l4 8l7-13l4 14l2-7h4" /></svg>""",
    "main/publish": """<svg xmlns="http://www.w3.org/2000/svg" width="1em" height="1em" viewBox="0 0 64 64"><path d="M0 0h64v64H0z" fill="none" /><path fill="currentColor" d="m38.301 7.752l-25.96 7.462a26 26 0 0 1 1.304 2.116q12.843-3.953 25.688-7.903q-.474-.858-1.032-1.675m2.499 4.872l-25.299 8.75q.438 1.16.806 2.353q12.566-4.622 25.13-9.241a33 33 0 0 0-.637-1.862M17.459 28.101c.189.821.361 1.65.527 2.482L42.738 19.92a89 89 0 0 0-.416-1.964z" /><path fill="currentColor" d="M61.228 33.155c-2.256-2.472-3.539-5.399-4.419-8.518q-4.09 2.313-7.747 4.385C46.392 19.556 47.121 8.488 38.121 2L2 10.253c15.272 11.005 11.144 39.508 22.041 50.212c.911.895 4.324 2.588 9.068.628c7.352-3.038 4.657-6.484 27.185-22.907c1.987-1.45 2.156-3.67.934-5.031M24.701 42.81c1.234 4.375 9.551 6.745 8.115 13.259c-.872 3.961-5.77 4.762-7.461 3.064c-4.45-4.466-6.291-12.502-8.191-21.061c-2.199-9.904-4.463-20.106-11.129-26.824l31.65-7.23c5.485 4.371 6.664 10.884 7.909 17.765c.491 2.715 1.014 5.497 1.804 8.182z" /></svg>""",
    "main/repair": """<svg xmlns="http://www.w3.org/2000/svg" width="1em" height="1em" viewBox="0 0 512 512"><path d="M0 0h512v512H0z" fill="none" /><path fill="currentColor" d="M477.2 477.2c-46.4 46.4-121.631 46.4-168.032 0L34.8 202.832c-46.401-46.4-46.401-121.631 0-168.032c46.4-46.4 121.631-46.4 168.032 0l274.366 274.366c46.4 46.4 46.4 121.631 0 168.032M221.92 128.381l-93.54 93.54l158.913 158.912l93.54-93.54zM86.838 180.384c-5.569 5.569-5.569 14.597 0 20.166c5.568 5.569 14.597 5.569 20.166 0c5.568-5.569 5.568-14.597 0-20.166c-5.569-5.569-14.598-5.569-20.166 0m47.231-47.232c-5.568 5.569-5.568 14.597 0 20.166c5.57 5.569 14.598 5.569 20.167 0c5.568-5.569 5.568-14.597 0-20.166c-5.57-5.569-14.598-5.569-20.167 0m47.232-47.232c-5.568 5.569-5.568 14.598 0 20.166c5.569 5.57 14.598 5.57 20.166 0c5.569-5.568 5.569-14.597 0-20.166s-14.597-5.568-20.166 0m-57.25-8.587c-5.57 5.568-5.57 14.597 0 20.166c5.568 5.568 14.597 5.568 20.166 0c5.568-5.569 5.568-14.598 0-20.166c-5.57-5.569-14.598-5.569-20.166 0m-45.8 45.8c-5.57 5.569-5.57 14.598 0 20.166c5.568 5.569 14.596 5.569 20.165 0c5.569-5.568 5.569-14.597 0-20.166c-5.569-5.568-14.597-5.568-20.166 0M65.368 64.451c-5.569 5.569-5.569 14.598 0 20.166c5.568 5.57 14.597 5.57 20.166 0c5.568-5.568 5.568-14.597 0-20.166c-5.569-5.568-14.598-5.568-20.166 0m359.376 264.913c5.569-5.569 5.569-14.598 0-20.166c-5.569-5.569-14.598-5.569-20.166 0c-5.569 5.568-5.569 14.597 0 20.166c5.568 5.569 14.597 5.569 20.166 0m-47.232 47.232c5.569-5.57 5.569-14.598 0-20.166c-5.569-5.57-14.597-5.57-20.166 0c-5.569 5.568-5.569 14.597 0 20.166c5.569 5.568 14.597 5.568 20.166 0m-47.232 47.231c5.569-5.568 5.569-14.597 0-20.166c-5.569-5.568-14.597-5.568-20.166 0c-5.569 5.569-5.569 14.598 0 20.166c5.569 5.57 14.597 5.57 20.166 0m57.25 8.588c5.57-5.569 5.57-14.597 0-20.166c-5.568-5.569-14.596-5.569-20.165 0s-5.569 14.597 0 20.166s14.597 5.569 20.166 0m45.801-45.8c5.57-5.57 5.57-14.598 0-20.167c-5.568-5.568-14.597-5.568-20.166 0c-5.568 5.57-5.568 14.598 0 20.166c5.57 5.57 14.598 5.57 20.166 0m12.882 58.681c5.569-5.568 5.569-14.597 0-20.166c-5.569-5.568-14.598-5.568-20.166 0c-5.569 5.57-5.569 14.598 0 20.166c5.568 5.57 14.597 5.57 20.166 0m-12.675-198.803l43.66-43.66c46.401-46.4 46.401-121.631 0-168.032c-46.4-46.401-121.631-46.401-168.032 0l-43.66 43.66zM78.461 265.507l-43.66 43.66c-46.401 46.4-46.401 121.631 0 168.032c46.4 46.401 121.631 46.401 168.032 0l43.66-43.66z" /></svg>""",
    "main/add": """<svg xmlns="http://www.w3.org/2000/svg" width="1em" height="1em" viewBox="0 0 24 24"><path d="M0 0h24v24H0z" fill="none" /><path fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5" d="M12.001 20.009a1.5 1.5 0 0 0 1.499-1.5v-5.002h5.002a1.499 1.499 0 0 0 0-2.998H13.5V5.507a1.499 1.499 0 1 0-2.998 0v5.002H5.499a1.499 1.499 0 1 0 0 2.998h5.003v5.003c0 .828.671 1.499 1.499 1.499" /></svg>""",
    "main/login": """<svg xmlns="http://www.w3.org/2000/svg" width="1em" height="1em" viewBox="0 0 24 24"><path d="M0 0h24v24H0z" fill="none" /><g class="login-outline"><g fill="currentColor" fill-rule="evenodd" class="Vector" clip-rule="evenodd"><path d="M21 17a5 5 0 0 1-5 5h-5a1 1 0 1 1 0-2h5a3 3 0 0 0 3-3V7a3 3 0 0 0-3-3h-5a1 1 0 1 1 0-2h5a5 5 0 0 1 5 5z" /><path d="M10.47 7.316a1 1 0 0 1 1.414-.046l4.8 4.5a1 1 0 0 1 0 1.46l-4.8 4.5a1 1 0 1 1-1.368-1.46l2.955-2.77H4a1 1 0 1 1 0-2h9.471l-2.955-2.77a1 1 0 0 1-.046-1.414" /></g></g></svg>""",
    "main/share": """<svg xmlns="http://www.w3.org/2000/svg" width="1em" height="1em" viewBox="0 0 24 24"><path d="M0 0h24v24H0z" fill="none" /><path fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M3 12a3 3 0 1 0 6 0a3 3 0 1 0-6 0m12-6a3 3 0 1 0 6 0a3 3 0 1 0-6 0m0 12a3 3 0 1 0 6 0a3 3 0 1 0-6 0m-6.3-7.3l6.6-3.4m-6.6 6l6.6 3.4" /></svg>""",
    "expand": """<svg xmlns="http://www.w3.org/2000/svg" width="1em" height="1em" viewBox="0 0 24 24"><path d="M0 0h24v24H0z" fill="none" /><path fill="currentColor" d="M9.17 10.17a1 1 0 0 0 .71-.29a1 1 0 0 0 0-1.42L5.41 4H7a1 1 0 0 0 0-2H3a1 1 0 0 0-.38.08a1 1 0 0 0-.54.54A1 1 0 0 0 2 3v4a1 1 0 0 0 2 0V5.41l4.46 4.47a1 1 0 0 0 .71.29m6.37-1.71a1 1 0 0 0-1.42 0l-5.66 5.66a1 1 0 0 0 0 1.42a1 1 0 0 0 .71.29a1 1 0 0 0 .71-.29l5.66-5.66a1 1 0 0 0 0-1.42M21 16a1 1 0 0 0-1 1v1.59l-4.46-4.47a1 1 0 1 0-1.42 1.42L18.59 20H17a1 1 0 0 0 0 2h4a1 1 0 0 0 .38-.08a1 1 0 0 0 .54-.54A1 1 0 0 0 22 21v-4a1 1 0 0 0-1-1" /></svg>""",
    "notice/timeline": """<svg xmlns="http://www.w3.org/2000/svg" width="1em" height="1em" viewBox="0 0 24 24"><g fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="2"><path d="M3 12a9 9 0 1 0 9-9a9.75 9.75 0 0 0-6.74 2.74L3 8" /><path d="M3 3v5h5m4-1v5l4 2" /></g></svg>""",
    "notice/link": """<svg xmlns="http://www.w3.org/2000/svg" width="1em" height="1em" viewBox="0 0 24 24"><path fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M15 3h6v6m-11 5L21 3m-3 10v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6" /></svg>""",
    "upload": """<svg xmlns="http://www.w3.org/2000/svg" width="1em" height="1em" viewBox="0 0 24 24"><path d="M0 0h24v24H0z" fill="none" /><path fill="currentColor" d="M13 19v-4h3l-4-5l-4 5h3v4z" /><path fill="currentColor" d="M7 19h2v-2H7c-1.654 0-3-1.346-3-3c0-1.404 1.199-2.756 2.673-3.015l.581-.102l.192-.558C8.149 8.274 9.895 7 12 7c2.757 0 5 2.243 5 5v1h1c1.103 0 2 .897 2 2s-.897 2-2 2h-3v2h3c2.206 0 4-1.794 4-4a4.01 4.01 0 0 0-3.056-3.888C18.507 7.67 15.56 5 12 5C9.244 5 6.85 6.611 5.757 9.15C3.609 9.792 2 11.82 2 14c0 2.757 2.243 5 5 5" /></svg>""",
    "authScan": """<svg xmlns="http://www.w3.org/2000/svg" width="1em" height="1em" viewBox="0 0 24 24"><path d="M0 0h24v24H0z" fill="none" /><g fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.8"><path d="M2.5 8.187c.104-2.1.415-3.41 1.347-4.34c.93-.932 2.24-1.243 4.34-1.347M21.5 8.187c-.104-2.1-.415-3.41-1.347-4.34c-.93-.932-2.24-1.243-4.34-1.347m0 19c2.1-.104 3.41-.415 4.34-1.347c.932-.93 1.243-2.24 1.347-4.34M8.187 21.5c-2.1-.104-3.41-.415-4.34-1.347c-.932-.93-1.243-2.24-1.347-4.34m14-.313V11a4.5 4.5 0 1 0-9 0v4.5" /><path d="M13.5 12.5V11a1.5 1.5 0 0 0-3 0v5.5m3-1v2" /></g></svg>""",
}


class CgsIcon(FluentIconBase, Enum):
    DISCORD = "configDialog/discord"
    QQ = "configDialog/qq"
    TOOL_MERGE = "tools/merge"
    TOOL_BOOK_MARKED = "tools/book_marked"
    TOOL_RSS = "tools/rss"
    REBOOT = "tools/reboot_icon"
    CONFIG_LOG = "configDialog/log"
    CONFIG_MONITOR = "configDialog/monitor"
    MAIN_PUBLISH = "main/publish"
    MAIN_REPAIR = "main/repair"
    MAIN_ADD = "main/add"
    MAIN_LOGIN = "main/login"
    MAIN_SHARE = "main/share"
    EXPAND = "expand"
    NOTICE_TIMELINE = "notice/timeline"
    NOTICE_LINK = "notice/link"
    UPLOAD = "upload"
    AUTH_SCAN = "authScan"

    def path(self, theme=Theme.AUTO):
        return self.value

    def icon(self, theme=Theme.AUTO, color: QColor = None) -> QIcon:
        _ensure_cleanup_hook()
        resolved = QColor(color or getIconColor(theme)).name()
        key = ("cgs", self.value, resolved)
        cached = _QICON_CACHE.get(key)
        if cached is not None:
            _QICON_CACHE.move_to_end(key)
            return cached
        qicon = QIcon(SvgIconEngine(self._svg(resolved)))
        _QICON_CACHE[key] = qicon
        if len(_QICON_CACHE) > _QICON_CACHE_MAX:
            _QICON_CACHE.popitem(last=False)
        return qicon

    def render(self, painter, rect, theme=Theme.AUTO, indexes=None, **attributes):
        color = attributes.get("fill") or attributes.get("stroke") or getIconColor(theme)
        drawSvgIcon(self._svg(color).encode(), painter, rect)

    def fixed_light_surface_icon(self) -> QIcon:
        return self.icon(color=FIXED_LIGHT_SURFACE_ICON)

    def source_svg(self) -> str:
        return _SVG_SOURCES[self.value]

    def _svg(self, color) -> str:
        resolved = QColor(color).name()
        svg = self.source_svg().replace("currentColor", resolved)

        def replace_attr(match):
            value = match.group("value")
            if value in _SKIP_VALUES or value.startswith("url("):
                return match.group(0)
            return f'{match.group("name")}="{resolved}"'

        return _PAINT_ATTR_RE.sub(replace_attr, svg)
