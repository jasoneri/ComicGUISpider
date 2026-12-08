# -*- coding: utf-8 -*-
"""Lightweight compatibility shim delegating legacy ``assets.res`` APIs to ``utils.i18n``.

Supported locales (``zh_CN``, ``en_US``) are served by ``utils.i18n`` without
``gettext``, ``polib``, or YAML compilation.
"""
from __future__ import annotations

from utils.i18n import (
    accept_language_header,
    detect_system_language,
    get_language,
    set_language as _i18n_set_language,
    t,
)


class _VarsProxy:
    @property
    def ua_accept_language(self) -> str:
        return accept_language_header()


class _CompleterProxy:
    @property
    def index(self) -> str:
        return t("首页")

    @property
    def index_(self) -> str:
        return t("首页")

    @property
    def popular(self) -> str:
        return t("热门")

    @property
    def update(self) -> str:
        return t("更新")


class _SpiderProxy:
    Completer = _CompleterProxy()


Vars = _VarsProxy()
SPIDER = _SpiderProxy()
lang = get_language()


def getUserLanguage() -> str:
    return detect_system_language()


def set_language(new_lang: str) -> None:
    global lang
    _i18n_set_language(new_lang)
    lang = get_language()
