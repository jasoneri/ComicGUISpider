#!/usr/bin/python
# -*- coding: utf-8 -*-
"""Relaunch ComicGUISpider as a fresh detached process.

Used when a setting (currently UI language) requires restarting the Qt app so
``CGS.py`` re-runs ``install_qt_translators(app, conf.lang)`` before building
widgets.

Spawning a detached replacement right before ``QApplication.instance().quit()``
is safe with ``CGS.ServerForegroundClaim``: ``ServerRuntime.enter_foreground``
is cooperative and idempotent (not a single-instance lock; it only rejects
while a server download job is active), and the exiting parent leaves
foreground in its ``finally`` block well before the new Python/PySide6 child
finishes startup.
"""
from __future__ import annotations

import os
import sys
from typing import Sequence

#: Non-zero exit code for callers that want to distinguish restart from plain close.
RESTART_EXIT_CODE = 75


def _absolutize_executable(executable: str) -> str:
    if not executable:
        return executable
    if os.path.sep in executable or (os.path.altsep and os.path.altsep in executable) or os.path.exists(executable):
        return os.path.abspath(executable)
    return executable


def relaunch_command(
    argv: Sequence[str] | None = None,
    executable: str | None = None,
    frozen: bool | None = None,
) -> list[str]:
    """Build the argv that re-runs CGS the same way it was launched.

    Handles four launch shapes:
    - frozen bundle (PyInstaller / portable exe): ``[executable, *extra]``
    - ``python -m CGS`` (empty ``argv[0]`` or ``argv[0] == "-m"``): ``[executable, "-m", "CGS", *extra]``
    - ``python CGS.py`` (``.py`` / ``.pyw`` script): ``[executable, abspath(entry), *extra]``
    - installed console/gui script shim (e.g. ``cgs.exe``): ``[abspath(entry), *extra]``
    """
    args = list(sys.argv if argv is None else argv)
    exe = _absolutize_executable(sys.executable if executable is None else str(executable))
    is_frozen = bool(getattr(sys, "frozen", False)) if frozen is None else bool(frozen)
    extra = list(args[1:])

    if is_frozen:
        return [exe, *extra]

    first = str(args[0]) if args and args[0] is not None else ""
    if not first:
        return [exe, "-m", "CGS", *extra]
    if first == "-m":
        return [exe, "-m", *(extra if extra else ["CGS"])]

    entry = os.path.abspath(first)
    if not entry.lower().endswith((".py", ".pyw")):
        return [entry, *extra]
    return [exe, entry, *extra]


def spawn_replacement(working_dir: str | None = None) -> int:
    """Start a detached copy of CGS and return its PID.

    Raises ``OSError`` if the OS refuses to launch the replacement so the
    caller can surface a target-language error toast instead of quitting.
    """
    from PySide6.QtCore import QProcess

    command = relaunch_command()
    program, args = command[0], command[1:]
    if working_dir is not None:
        cwd = str(working_dir)
    elif len(command) >= 2 and command[1].lower().endswith((".py", ".pyw")):
        cwd = os.path.dirname(command[1]) or os.getcwd()
    else:
        cwd = os.getcwd()

    ok, pid = QProcess.startDetached(program, args, cwd)
    if not ok:
        raise OSError(f"could not start {program!r}")
    return int(pid)


def schedule_relaunch_and_quit(app, *, delay_ms: int = 0) -> None:
    """Quit ``app`` after spawning the replacement (optionally after a delay)."""
    from PySide6.QtCore import QTimer

    def _go():
        spawn_replacement()
        app.quit()

    if delay_ms > 0:
        QTimer.singleShot(delay_ms, _go)
    else:
        _go()
