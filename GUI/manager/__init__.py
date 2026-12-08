"""GUI managers package.

Keep this module light. Submodules (clip, preview, …) must be imported
from their own paths on the startup critical path — not via eager re-exports.
"""
from __future__ import annotations

import contextlib
import os
import shutil
import subprocess
from datetime import date
from pathlib import Path

from PySide6.QtCore import QCoreApplication
from packaging.version import InvalidVersion, parse
from qfluentwidgets import (
    InfoBarIcon, InfoBarPosition, StateToolTip
)

from utils.i18n import t
from variables import PYPI_SOURCE, CGS_DOC, VER, cgs_doc_url
from deploy.update import InstallerAssetUpdater, Proj, UpdateState, updater_logger
from utils import conf, env, uv_exc, exc_p
from GUI.core import notify
from GUI.core.timer import safe_single_shot
from GUI.manager.async_task import AsyncTaskManager, TaskConfig

__all__ = [
    'Updater', 'UpdateNotifier', 'TaskConfig', 'AsyncTaskManager',
    'RVManager', 'TaskProgressManager',
    'ClipGUIManager', 'AggrSearchManager', 'CGSMidManagerGUI',
    'PreviewMgr', 'PublishDomainManager',
    'SelectionFlowManager', 'DownloadRuntimeManager', 'Shares',
]

_LAZY_MANAGER_EXPORTS = {
    'RVManager': 'GUI.manager.rv',
    'TaskProgressManager': 'GUI.manager.task_progress',
    'ClipGUIManager': 'GUI.manager.clip',
    'AggrSearchManager': 'GUI.manager.ags',
    'CGSMidManagerGUI': 'GUI.manager.mid',
    'PreviewMgr': 'GUI.manager.preview',
    'PublishDomainManager': 'GUI.manager.publish',
    'SelectionFlowManager': 'GUI.manager.selection',
    'DownloadRuntimeManager': 'GUI.manager.download',
    'Shares': 'GUI.manager.share',
}


def __getattr__(name: str):
    module_path = _LAZY_MANAGER_EXPORTS.get(name)
    if module_path is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    import importlib
    module = importlib.import_module(module_path)
    value = getattr(module, name)
    globals()[name] = value
    return value


class UpdateNotifier:
    def __init__(self, gui):
        self.gui = gui
        self.state = UpdateState()
        self._badges = []

    def check_on_startup(self):
        self.refresh_badges()
        if not self.state.needs_check_today():
            return
        self.gui.preprocess_mgr.task_manager.execute_simple_task(
            task_func=self._do_check,
            success_callback=self.on_check_done,
            error_callback=None,
            show_tooltip=False,
            show_success_info=False,
            show_error_info=False,
            task_id="update_check_startup",
        )

    @staticmethod
    def _do_check():
        proj = Proj()
        proj.check()
        return proj

    def on_check_done(self, proj):
        self.state.last_check_date = date.today().isoformat()
        self.state.update_flag = proj.update_flag
        info = proj.update_info or {}
        self.state.update_info = {
            "tag_name": info.get("tag_name") or "",
            "body": info.get("body") or "",
            "html_url": info.get("html_url") or "",
        }
        self.state.save()
        self.refresh_badges()

    def refresh_badges(self):
        flag = self.state.update_flag
        info = self.state.update_info or {}
        tag_name = info.get("tag_name", "")

        if flag == "dev" and conf.skipDev:
            flag = "local"
        if flag != "local" and tag_name and tag_name == conf.skipped_version:
            flag = "local"
        if flag != "local" and self._is_already_on_or_beyond(tag_name):
            self._mark_local_and_persist()
            flag = "local"

        self._clear_badges()
        if flag in ("stable", "dev"):
            self._show_badges()

    def _show_badges(self):
        from GUI.uic.qfluent.components import CustomBadge

        badge = CustomBadge.make_ani_dot(self.gui.funcGroupBox, target=self.gui.confBtn)
        badge.show()
        self._badges.append(badge)
        conf_dia = getattr(self.gui, "conf_dia", None)
        if conf_dia is not None:
            badge2 = CustomBadge.make_ani_dot(conf_dia, target=conf_dia.updateBtn)
            badge2.show()
            self._badges.append(badge2)

    def _clear_badges(self):
        for badge in self._badges:
            with contextlib.suppress(RuntimeError):
                badge.hide()
                badge.deleteLater()
        self._badges.clear()

    @staticmethod
    def _is_already_on_or_beyond(tag_name: str) -> bool:
        if not tag_name or not isinstance(tag_name, str):
            return False
        cleaned = tag_name.strip().lstrip("vV")
        if not cleaned:
            return False
        try:
            return parse(VER.lstrip("vV")) >= parse(cleaned)
        except InvalidVersion:
            return False

    def _mark_local_and_persist(self):
        self.state.update_flag = "local"
        self.state.update_info = {}
        self.state.save()

    def on_version_skipped(self, tag_name: str):
        conf.update(skipped_version=tag_name)
        self.refresh_badges()

    def on_updated_or_dismissed(self):
        self._mark_local_and_persist()
        self._clear_badges()


class Updater:
    proj = None
    version = None
    stateTooltip = None

    @property
    def changelog_url(self):
        return cgs_doc_url('/changelog/history')

    def __init__(self, gui):
        self.gui = gui
        self.conf_dia = self.gui.ensure_conf_dialog()
        self._prepared_launcher: _UpdateLauncher | None = None

    def _conf_overlay_host(self):
        """Return ConfDialog's always-visible center canvas (completerEdit) to avoid occluding form controls."""
        return self.conf_dia.completerEdit

    def _dismiss_checking_tip(self):
        tip, self.stateTooltip = self.stateTooltip, None
        if tip is not None:
            with contextlib.suppress(RuntimeError):
                tip.setState(True)

    def _dismiss_updating_tip(self, content: str = ""):
        tip = getattr(self.gui, "updaterStateTooltip", None)
        self.gui.updaterStateTooltip = None
        if tip is not None:
            with contextlib.suppress(RuntimeError):
                if content:
                    tip.setContent(content)
                tip.setState(True)

    def _prepare_launcher(self, recv) -> None:
        info = recv.update_info or {}
        ver = info.get("tag_name") or ""
        launcher = _UpdateLauncher(
            ver,
            installer_manifest=recv.installer_manifest,
            release_assets=info.get("assets"),
            manifest_status=recv.manifest_status,
        )
        launcher.prepare()
        self._prepared_launcher = launcher

    def run(self):
        def _close_thread():
            if app is not None:
                with contextlib.suppress(RuntimeError, TypeError):
                    app.aboutToQuit.disconnect(_cleanup_on_exit)
            pu_thread = self.conf_dia.puThread
            if pu_thread is not None:
                with contextlib.suppress(RuntimeError):
                    pu_thread.stop()
            with contextlib.suppress(RuntimeError):
                self.conf_dia.updateBtn.setEnabled(True)

        def _cleanup_on_exit(*_args):
            if self._prepared_launcher is not None:
                self._prepared_launcher.cleanup()
                self._prepared_launcher = None
            _close_thread()

        def on_update_failed(err_tb: str):
            self._dismiss_updating_tip()
            if self._prepared_launcher is not None:
                self._prepared_launcher.cleanup()
                self._prepared_launcher = None
            self.gui.textBrowser.append(err_tb)
            release_url = ((self.proj.update_info if self.proj else None) or {}).get("html_url") or f"{Proj.url}/releases"
            notify.show(
                "error", title="", content=t("检查版本失败，可重试或前往releases页面查看"), parent=self.gui.showArea,
                url=release_url, url_name="access releases", icon=InfoBarIcon.ERROR,
                position=InfoBarPosition.BOTTOM, duration=-1,
            )
            _close_thread()

        def to_update(recv):
            info = recv.update_info or {}
            ver = info.get("tag_name") or ""
            release_url = info.get("html_url") or f"{Proj.url}/releases"
            launcher = self._prepared_launcher
            if launcher is not None and not launcher.can_auto_update():
                self._dismiss_updating_tip()
                launcher.cleanup()
                self._prepared_launcher = None
                notify.show(
                    "warning", title="", content=t("检查版本失败，可重试或前往releases页面查看"), parent=self.gui.showArea,
                    url=release_url, url_name=f"<{ver}>", icon=InfoBarIcon.WARNING,
                    position=InfoBarPosition.BOTTOM, duration=-1,
                )
                _close_thread()
                return
            self._dismiss_updating_tip(t("更新完毕"))
            notify.show(
                "success", title="", content=t("🚧 即将关闭主进程进行更新，重启看版本号即可判断是否更新成功"), parent=self.gui.showArea,
                url=release_url, url_name=f"<{ver}>", icon=InfoBarIcon.SUCCESS,
                position=InfoBarPosition.BOTTOM, duration=-1,
            )
            _close_thread()
            safe_single_shot(4000, lambda: self.to_update(ver))

        def checked(recv):
            self._dismiss_checking_tip()
            overlay_host = self._conf_overlay_host()
            if isinstance(recv, str):
                self.gui.textBrowser.append(recv)
                err_parent = overlay_host if self.conf_dia.isVisible() else self.gui.showArea
                err_pos = InfoBarPosition.TOP_LEFT if err_parent is overlay_host else InfoBarPosition.BOTTOM
                notify.show(
                    "error", title="", content=t("检查版本失败，可重试或前往releases页面查看"), parent=err_parent,
                    url=f"{Proj.url}/releases", url_name="access releases", icon=InfoBarIcon.ERROR,
                    position=err_pos, duration=-1,
                )
                _close_thread()
                return
            self.proj = recv
            if recv.update_flag == "local":
                notify.show(
                    "success", title="", content=t("本地版本已是最新.."), parent=overlay_host,
                    url=f"https://github.com/jasoneri/ComicGUISpider/releases/tag/{recv.local_ver}",
                    url_name=f"updateInfo-<{recv.local_ver}> ", icon=InfoBarIcon.SUCCESS,
                    duration=7000, position=InfoBarPosition.TOP_LEFT,
                )
                self.gui.update_notifier.on_check_done(recv)
                _close_thread()
                return
            from GUI.uic.qfluent.components import UpdaterMessageBox

            match recv.update_flag:
                case "stable":
                    title = f"📫{t('检测到最新稳定版')} ⭐️{recv.update_info.get('tag_name')}"
                case "dev":
                    title = f"📫{t('检测到最新开发版')} 🧪{recv.update_info.get('tag_name')}"
                case _:
                    title = ""
            self.conf_dia.updateBtn.setEnabled(True)
            self.gui.update_dialog = UpdaterMessageBox(title, self.gui, tag_name=recv.update_info.get("tag_name", ""))
            self.gui.update_dialog.rejected.connect(_close_thread)
            self.gui.update_dialog.show_release_note(recv.update_info.get("body") or "")
            self.gui.update_notifier.on_check_done(recv)

        self.conf_dia.updateBtn.setEnabled(False)
        overlay_host = self._conf_overlay_host()
        self.stateTooltip = StateToolTip(t("检查版本中"), "", overlay_host)
        self.stateTooltip.move(16, 16)
        self.stateTooltip.show()

        app = QCoreApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(_cleanup_on_exit)
        self.gui.destroyed.connect(_cleanup_on_exit)

        self.conf_dia.puThread.prepare_fn = self._prepare_launcher
        self.conf_dia.puThread.checked_signal.connect(checked)
        self.conf_dia.puThread.update_signal.connect(self.conf_dia.puThread.request_update)
        self.conf_dia.puThread.toupdate_signal.connect(to_update)
        self.conf_dia.puThread.update_failed_signal.connect(on_update_failed)
        self.conf_dia.puThread.start()

    def rerun(self):
        cmd = ["cgs"]
        popen_kw: dict = {"cwd": exc_p, "env": env}
        if os.name == "nt" and hasattr(subprocess, "CREATE_NO_WINDOW"):
            popen_kw["creationflags"] = subprocess.CREATE_NO_WINDOW
        subprocess.Popen(cmd, **popen_kw)
        safe_single_shot(1000, self.gui.close)

    def to_update(self, ver):
        launcher = self._prepared_launcher
        self._prepared_launcher = None
        if launcher is None:
            info = (self.proj.update_info if self.proj else None) or {}
            launcher = _UpdateLauncher(
                ver,
                installer_manifest=self.proj.installer_manifest if self.proj else {},
                release_assets=info.get("assets"),
                manifest_status=self.proj.manifest_status if self.proj else "none",
            )
        release_url = ((self.proj.update_info if self.proj else None) or {}).get("html_url") or f"{Proj.url}/releases"
        try:
            launched = launcher.run()
        except Exception as exc:
            updater_logger.exception(f"Updater handoff failed: {exc}")
            launcher.cleanup()
            notify.show(
                "error", title="", content=t("检查版本失败，可重试或前往releases页面查看"), parent=self.gui.showArea,
                url=release_url, url_name="access releases", icon=InfoBarIcon.ERROR,
                position=InfoBarPosition.BOTTOM, duration=-1,
            )
            return
        if not launched:
            launcher.cleanup()
            notify.show(
                "error", title="", content=t("检查版本失败，可重试或前往releases页面查看"), parent=self.gui.showArea,
                url=release_url, url_name="access releases", icon=InfoBarIcon.ERROR,
                position=InfoBarPosition.BOTTOM, duration=-1,
            )
            return
        self.gui.update_notifier.on_updated_or_dismissed()
        # closeEvent is the single lifecycle owner for stop_engine (and other cleanup).
        self.gui.close()


class _UpdateLauncher:
    def __init__(
        self,
        ver: str,
        installer_manifest: dict | None = None,
        release_assets: list | None = None,
        *,
        script: bool = False,
        manifest_status: str = "none",
    ):
        self.ver = ver
        self.script = bool(script)
        self.installer_manifest = installer_manifest if isinstance(installer_manifest, dict) else {}
        self.release_assets = release_assets if isinstance(release_assets, list) else []
        self.manifest_status = manifest_status
        pkg = "ComicGUISpider[script]" if self.script else "ComicGUISpider"
        self.install_spec = f"{pkg}=={ver}"
        self.index_url = PYPI_SOURCE[conf.pypi_source]
        self.log_path = exc_p / "cgs_update.log"
        self.installer_exe = exc_p / "runtime" / "installer.exe"
        self._prepared = False
        self._dmg_asset_path: Path | None = None
        self._dmg_dest_dir: Path | None = None
        self._dmg_resolved_manifest: dict | None = None

    def cleanup(self) -> None:
        if self._dmg_dest_dir is not None:
            shutil.rmtree(self._dmg_dest_dir, ignore_errors=True)
            self._dmg_dest_dir = None
            self._dmg_asset_path = None

    def can_auto_update(self) -> bool:
        if self.manifest_status == "invalid":
            return False
        import sys

        if os.name != "nt" and sys.platform == "darwin":
            from deploy.update_unified import (
                SCHEMA_V2,
                detect_form,
                detect_macos_app_bundle,
                is_writable_macos_app_bundle,
            )

            if detect_form() == "dmg":
                if self.installer_manifest.get("schema") != SCHEMA_V2:
                    return False
                enclosures = self.installer_manifest.get("enclosures")
                if not isinstance(enclosures, dict) or not isinstance(enclosures.get("dmg"), dict):
                    return False
                if not is_writable_macos_app_bundle(detect_macos_app_bundle()):
                    return False
                if self._prepared and self._dmg_asset_path is None:
                    return False
        return True

    def prepare(self) -> None:
        """Pre-flight download & verification safe to execute on a background QThread."""
        if not self.can_auto_update():
            self._prepared = True
            return
        if os.name == "nt":
            if self.installer_exe.exists():
                InstallerAssetUpdater(self.installer_manifest, self.installer_exe).update_if_needed()
            self._prepared = True
            return
        import sys

        if sys.platform == "darwin":
            from deploy.update_unified import (
                SCHEMA_V2,
                check_version,
                detect_form,
                fetch_release_asset,
                resolve_enclosure_url,
            )

            if detect_form() == "dmg" and self.installer_manifest.get("schema") == SCHEMA_V2:
                self._prepare_dmg_asset(check_version, fetch_release_asset, resolve_enclosure_url)
        self._prepared = True

    def _prepare_dmg_asset(self, check_version_fn, fetch_asset_fn, resolve_url_fn) -> None:
        import tempfile
        from deploy.update_unified import detect_macos_app_bundle, is_writable_macos_app_bundle

        if not is_writable_macos_app_bundle(detect_macos_app_bundle()):
            updater_logger.warning("dmg target bundle is read-only or translocated -> notify-only")
            return
        manifest = self.installer_manifest
        enclosures = manifest.get("enclosures")
        if not isinstance(enclosures, dict) or not isinstance(enclosures.get("dmg"), dict):
            return
        enc = dict(enclosures["dmg"])
        tag = str(manifest.get("tag") or self.ver or "").strip()
        if not check_version_fn(VER, tag):
            return
        try:
            enc["url"] = resolve_url_fn(enc, self.release_assets)
        except ValueError as exc:
            updater_logger.warning(f"dmg enclosure url resolution failed: {exc}")
            return
        dest_dir = Path(tempfile.mkdtemp(prefix="cgs-dmg-update-"))
        try:
            asset_path = fetch_asset_fn(enc, dest_dir)
        except Exception as exc:
            updater_logger.warning(f"dmg asset download/verify failed: {exc}")
            shutil.rmtree(dest_dir, ignore_errors=True)
            return
        self._dmg_dest_dir = dest_dir
        self._dmg_asset_path = asset_path
        self._dmg_resolved_manifest = {
            **manifest,
            "enclosures": {**enclosures, "dmg": enc},
        }

    def run(self) -> bool:
        if self.manifest_status == "invalid":
            updater_logger.error("refusing update: release manifest failed verification -> notify-only")
            self.cleanup()
            return False
        if os.name == "nt" and self.installer_exe.exists():
            if not self._prepared:
                InstallerAssetUpdater(self.installer_manifest, self.installer_exe).update_if_needed()
            self._run_installer()
            return True
        if os.name == "nt":
            self._run_windows_fallback()
            return True

        import sys

        if sys.platform == "darwin":
            from deploy.update_unified import SCHEMA_V2, detect_form

            if detect_form() == "dmg":
                if self.installer_manifest.get("schema") != SCHEMA_V2:
                    updater_logger.warning("dmg install form requires verified schema v2 manifest -> notify-only")
                    return False
                return self._run_dmg_update()
        self._run_posix_fallback()
        return True

    def _run_dmg_update(self) -> bool:
        from deploy.update_unified import (
            DmgAdapter,
            check_version,
            fetch_release_asset,
            resolve_enclosure_url,
            run_unified_update,
        )

        if not self._prepared:
            self._prepare_dmg_asset(check_version, fetch_release_asset, resolve_enclosure_url)
            self._prepared = True
        if self._dmg_asset_path is None or self._dmg_resolved_manifest is None:
            self.cleanup()
            return False
        cached_path = self._dmg_asset_path
        spawned = False

        def _spawn(cmd: list[str]) -> None:
            nonlocal spawned
            subprocess.Popen(cmd, start_new_session=True)
            spawned = True

        adapter = DmgAdapter(
            fetch_asset_fn=lambda _enc: cached_path,
            popen_fn=_spawn,
        )
        rc = run_unified_update(self._dmg_resolved_manifest, adapter, local_version=VER)
        if rc != 0 or not spawned:
            self.cleanup()
            return False
        return True

    def _run_installer(self):
        args = [
            str(self.installer_exe),
            "--cgs-ver", self.ver,
        ]
        if self.script:
            args.append("--script")
        args.extend([
            "--uv-exc", uv_exc,
            "--index-url", self.index_url,
            "--parent-pid", str(os.getpid()),
        ])
        for key in ("UV_TOOL_DIR", "UV_TOOL_BIN_DIR"):
            value = os.environ.get(key) or env.get(key)
            if value:
                args.extend([f"--{key.lower().replace('_', '-')}", value])
        subprocess.Popen(args, creationflags=subprocess.CREATE_NEW_CONSOLE, env=env)

    def _run_windows_fallback(self):
        ps1_path = exc_p / "updater.ps1"
        script = r"""param(
    [Parameter(Mandatory = $true)][string]$UvExe,
    [Parameter(Mandatory = $true)][string]$InstallSpec,
    [Parameter(Mandatory = $true)][string]$IndexUrl,
    [Parameter(Mandatory = $true)][string]$LogPath,
    [Parameter(Mandatory = $true)][int]$ParentPid,
    [string]$UvToolDir = "",
    [string]$UvToolBinDir = ""
)

if ($UvToolDir) { $env:UV_TOOL_DIR = $UvToolDir }
if ($UvToolBinDir) { $env:UV_TOOL_BIN_DIR = $UvToolBinDir }

if ($ParentPid -gt 0) {
    try {
        Wait-Process -Id $ParentPid -Timeout 30 -ErrorAction SilentlyContinue
    } catch {}
    Start-Sleep -Seconds 1
}

& $UvExe tool install $InstallSpec --force --index-url $IndexUrl 2>&1 |
    Tee-Object -LiteralPath $LogPath

if ($LASTEXITCODE -ne 0) {
    Write-Host "`nUpdate failed (exit code: $LASTEXITCODE)" -ForegroundColor Red
}

Read-Host "Press Enter to close"
"""
        self._write(ps1_path, script)
        cmd = [
            "powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-NoExit",
            "-File", str(ps1_path),
            "-UvExe", uv_exc,
            "-InstallSpec", self.install_spec,
            "-IndexUrl", self.index_url,
            "-LogPath", str(self.log_path),
            "-ParentPid", str(os.getpid()),
        ]
        uv_tool_dir = os.environ.get("UV_TOOL_DIR") or env.get("UV_TOOL_DIR", "")
        if uv_tool_dir:
            cmd.extend(["-UvToolDir", uv_tool_dir])
        uv_tool_bin_dir = os.environ.get("UV_TOOL_BIN_DIR") or env.get("UV_TOOL_BIN_DIR", "")
        if uv_tool_bin_dir:
            cmd.extend(["-UvToolBinDir", uv_tool_bin_dir])
        subprocess.Popen(
            cmd,
            creationflags=subprocess.CREATE_NEW_CONSOLE,
            env=env,
        )

    def _run_posix_fallback(self):
        sh_path = exc_p / "updater.sh"
        script = """#!/bin/sh
uv_exe="$1"
install_spec="$2"
index_url="$3"
log_path="$4"
parent_pid="${5:-0}"

if [ "$parent_pid" -gt 0 ] 2>/dev/null; then
    i=0
    while kill -0 "$parent_pid" 2>/dev/null; do
        i=$((i + 1))
        [ "$i" -ge 30 ] && break
        sleep 1
    done
    sleep 1
fi

"$uv_exe" tool install "$install_spec" --force --index-url "$index_url" 2>&1 | tee -a "$log_path"
echo "done"
printf "Press any key to close..."
if [ -t 0 ]; then
    stty -icanon -echo
    dd bs=1 count=1 >/dev/null 2>&1
    stty icanon echo
else
    read -r _ || true
fi
"""
        self._write(sh_path, script)
        os.chmod(sh_path, 0o755)
        subprocess.Popen(
            ["/bin/sh", str(sh_path), uv_exc, self.install_spec, self.index_url, str(self.log_path), str(os.getpid())],
            start_new_session=True,
            env=env,
        )

    @staticmethod
    def _write(path, content: str):
        path.write_text(content, encoding="utf-8")
