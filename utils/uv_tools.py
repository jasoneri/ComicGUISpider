# -*- coding: utf-8 -*-
"""Cross-platform ``uv`` runtime resolution and detached ``acggr-py`` tool runner."""
from __future__ import annotations

import os
import shlex
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable, Mapping

ACGGR_PACKAGE = "acggr-py"
ACGGR_ENTRY = "acggr"
PYSTAND_MARKER = "_pystand_static.int"

_DETACHED_PROCESS = 0x00000008
_CREATE_NEW_CONSOLE = 0x00000010
_CREATE_NEW_PROCESS_GROUP = 0x00000200
_CREATE_NO_WINDOW = 0x08000000

_WIN_INSTALL_PS = (
    "& $env:_CGS_UV_EXC tool install "
    f"{ACGGR_PACKAGE} --upgrade --force --index-url $env:_CGS_INDEX_URL\n"
    "if ($LASTEXITCODE -ne 0) {\n"
    '    Write-Host "`nacggr install failed (exit code: $LASTEXITCODE)" -ForegroundColor Red\n'
    "} else {\n"
    '    Write-Host "`nacggr installed successfully." -ForegroundColor Green\n'
    "}\n"
    'Read-Host "Press Enter to close"\n'
)

_LINUX_TERMINALS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("x-terminal-emulator", ("-e",)),
    ("ptyxis", ("--",)),
    ("kgx", ("--",)),
    ("gnome-terminal", ("--",)),
    ("konsole", ("-e",)),
    ("xfce4-terminal", ("-x",)),
    ("kitty", ("--",)),
    ("alacritty", ("-e",)),
    ("foot", ("--",)),
    ("wezterm", ("start", "--")),
    ("xterm", ("-e",)),
)


@dataclass(frozen=True, slots=True)
class UvRuntime:
    code_env: str
    exc_p: Path
    uv_exc: str
    env: dict[str, str]


def _pathsep(os_name: str) -> str:
    return ";" if os_name == "nt" else ":"


def _norm_entry(entry: str, os_name: str) -> str:
    cleaned = entry.strip().strip('"').rstrip("/\\")
    return cleaned.replace("\\", "/").lower() if os_name == "nt" else cleaned


def _split_path(path_value: str, os_name: str) -> list[str]:
    sep = _pathsep(os_name)
    return [part.strip().strip('"') for part in path_value.split(sep) if part.strip().strip('"')]


def _merge_path_entries(
    path_value: str,
    entries: Iterable[Path | str],
    os_name: str,
    *,
    prepend: bool,
) -> str:
    existing = _split_path(path_value, os_name)
    seen = {_norm_entry(item, os_name) for item in existing}
    additions: list[str] = []
    for raw in entries:
        text = (raw.as_posix() if isinstance(raw, Path) and os_name != "nt" else str(raw or "")).strip()
        if not text:
            continue
        key = _norm_entry(text, os_name)
        if key and key not in seen:
            seen.add(key)
            additions.append(text)
    merged = (additions + existing) if prepend else (existing + additions)
    return _pathsep(os_name).join(merged)


def _is_executable_file(candidate: Path, os_name: str) -> bool:
    try:
        if not candidate.is_file():
            return False
        if os_name != "nt" and os_name == os.name:
            return os.access(candidate, os.X_OK)
        return True
    except OSError:
        return False


def _find_binary_in_dirs(names: Iterable[str], dirs: Iterable[Path | str], os_name: str) -> Path | None:
    for raw_dir in dirs:
        text = str(raw_dir or "").strip()
        if not text:
            continue
        folder = Path(text)
        for name in names:
            candidate = folder / name
            if _is_executable_file(candidate, os_name):
                return candidate
    return None


def _find_portable_root(ori_path: Path, exe_path: Path) -> Path | None:
    exe_dir = exe_path.parent
    candidates = (
        ori_path.parent.parent.parent,
        ori_path.parent,
        ori_path,
        exe_dir.parent,
        exe_dir.parent.parent,
        exe_dir,
    )
    seen: set[Path] = set()
    for root in candidates:
        try:
            if root in seen:
                continue
            seen.add(root)
            if root.joinpath(PYSTAND_MARKER).is_file():
                return root
        except (OSError, ValueError):
            continue
    return None


def _default_tool_bin_dir(env: Mapping[str, str], home_dir: Path) -> Path:
    for key in ("UV_TOOL_BIN_DIR", "XDG_BIN_HOME"):
        raw = str(env.get(key) or "").strip()
        if raw:
            return Path(raw)
    xdg_data = str(env.get("XDG_DATA_HOME") or "").strip()
    if xdg_data:
        return Path(xdg_data).parent / "bin"
    return home_dir / ".local" / "bin"


def _default_tool_dir(env: Mapping[str, str], home_dir: Path, os_name: str) -> Path:
    explicit = str(env.get("UV_TOOL_DIR") or "").strip()
    if explicit:
        return Path(explicit)
    if os_name == "nt":
        appdata = str(env.get("APPDATA") or "").strip()
        base = Path(appdata) if appdata else (home_dir / "AppData" / "Roaming")
        return base / "uv" / "tools"
    xdg_data = str(env.get("XDG_DATA_HOME") or "").strip()
    base = Path(xdg_data) if xdg_data else (home_dir / ".local" / "share")
    return base / "uv" / "tools"


def _candidate_uv_dirs(
    env: Mapping[str, str],
    exe_path: Path,
    home_dir: Path,
    os_name: str,
    sys_platform: str,
) -> list[Path]:
    dirs: list[Path] = []
    for key in ("UV_INSTALL_DIR", "UV_TOOL_BIN_DIR", "XDG_BIN_HOME"):
        raw = str(env.get(key) or "").strip()
        if raw:
            dirs.append(Path(raw))
    cargo_home = str(env.get("CARGO_HOME") or "").strip()
    if cargo_home:
        dirs.append(Path(cargo_home) / "bin")
    dirs.append(exe_path.parent)
    dirs.append(home_dir / ".local" / "bin")
    dirs.append(home_dir / ".cargo" / "bin")
    if sys_platform == "darwin":
        dirs.extend((Path("/opt/homebrew/bin"), Path("/usr/local/bin")))
    elif os_name == "nt":
        local_appdata = str(env.get("LOCALAPPDATA") or "").strip()
        if local_appdata:
            dirs.append(Path(local_appdata) / "Microsoft" / "WinGet" / "Links")
        dirs.append(home_dir / "scoop" / "shims")
    else:
        dirs.extend((Path("/home/linuxbrew/.linuxbrew/bin"), Path("/usr/local/bin")))
    return dirs


def _normalize_env_dict(source: Mapping[str, str], os_name: str) -> dict[str, str]:
    normalized: dict[str, str] = {}
    for raw_key, raw_val in source.items():
        if raw_val is None:
            continue
        key = str(raw_key)
        if os_name == "nt" and key.upper() == "PATH":
            key = "PATH"
        normalized[key] = str(raw_val)
    return normalized


def resolve_uv_runtime(
    ori_path: Path,
    base_env: Mapping[str, str] | None = None,
    *,
    sys_executable: str | Path | None = None,
    os_name: str | None = None,
    sys_platform: str | None = None,
    home_dir: Path | None = None,
) -> UvRuntime:
    """Resolve ``(code_env, exc_p, uv_exc, env)`` across Win portable, macOS brew, and uv/git."""
    actual_os = os_name or os.name
    actual_platform = sys_platform or sys.platform
    actual_home = Path(home_dir) if home_dir is not None else Path.home()
    actual_exe = Path(sys_executable) if sys_executable is not None else Path(sys.executable)
    resolved_env = _normalize_env_dict(os.environ if base_env is None else base_env, actual_os)

    portable_root = _find_portable_root(ori_path, actual_exe)
    if portable_root is not None:
        runtime_dir = portable_root / "runtime"
        bin_dir = portable_root / "bin"
        uv_name = "uv.exe" if actual_os == "nt" else "uv"
        resolved_env["UV_TOOL_DIR"] = str(portable_root)
        resolved_env["UV_TOOL_BIN_DIR"] = str(bin_dir)
        resolved_env["UV_NO_MANAGED_PYTHON"] = "1"
        resolved_env["PATH"] = _merge_path_entries(
            resolved_env.get("PATH", ""),
            (runtime_dir, bin_dir),
            actual_os,
            prepend=True,
        )
        return UvRuntime("portable", portable_root, str(runtime_dir / uv_name), resolved_env)

    code_env = "uv" if ori_path.name == "site-packages" else "git"
    uv_names = ("uv.exe",) if actual_os == "nt" else ("uv",)
    path_dirs = _split_path(resolved_env.get("PATH", ""), actual_os)
    found_uv = _find_binary_in_dirs(uv_names, path_dirs, actual_os)
    if found_uv is None:
        extra_dirs = _candidate_uv_dirs(resolved_env, actual_exe, actual_home, actual_os, actual_platform)
        found_uv = _find_binary_in_dirs(uv_names, extra_dirs, actual_os)

    append_dirs: list[Path] = []
    if found_uv is not None:
        uv_exc = str(found_uv)
        append_dirs.append(found_uv.parent)
    else:
        uv_exc = "uv"

    tool_bin = _default_tool_bin_dir(resolved_env, actual_home)
    append_dirs.append(tool_bin)

    resolved_env["PATH"] = _merge_path_entries(
        resolved_env.get("PATH", ""),
        append_dirs,
        actual_os,
        prepend=False,
    )
    return UvRuntime(code_env, ori_path, uv_exc, resolved_env)


class AcggrUvRuntime:
    """Lifecycle owner for installing, side-launching, and uninstalling ``acggr-py`` via ``uv``."""

    def __init__(
        self,
        *,
        uv_exc: str | None = None,
        env: Mapping[str, str] | None = None,
        code_env: str | None = None,
        os_name: str | None = None,
        sys_platform: str | None = None,
        home_dir: Path | None = None,
        popen: Callable[..., subprocess.Popen] = subprocess.Popen,
        runner: Callable[..., subprocess.CompletedProcess] = subprocess.run,
    ):
        if uv_exc is None or env is None or code_env is None:
            from utils import config as _cfg

            uv_exc = _cfg.uv_exc if uv_exc is None else uv_exc
            env = _cfg.env if env is None else env
            code_env = _cfg.code_env if code_env is None else code_env
        self.uv_exc = str(uv_exc)
        self.os_name = os_name or os.name
        self.env = _normalize_env_dict(env, self.os_name)
        self.code_env = str(code_env)
        self.sys_platform = sys_platform or sys.platform
        self.home_dir = Path(home_dir) if home_dir is not None else Path.home()
        self._popen = popen
        self._runner = runner

    def child_env(self) -> dict[str, str]:
        child = dict(self.env)
        child.pop("PYTHONPATH", None)
        if self.code_env != "portable":
            child.pop("VIRTUAL_ENV", None)
        else:
            portable_root = str(child.get("UV_TOOL_DIR") or "").strip()
            venv_raw = str(child.get("VIRTUAL_ENV") or "").strip()
            if portable_root and venv_raw:
                expected_rt = _norm_entry(str(Path(portable_root) / "runtime"), self.os_name)
                if _norm_entry(venv_raw, self.os_name) != expected_rt:
                    child.pop("VIRTUAL_ENV", None)
        if self.os_name == "nt":
            child.setdefault("UV_SYSTEM_CERTS", "true")
            child.setdefault("UV_NATIVE_TLS", "1")
        return child

    def is_installed(self) -> bool:
        exe_names = ("acggr.exe", "acggr-py.exe") if self.os_name == "nt" else ("acggr", "acggr-py")
        scripts_subdir = "Scripts" if self.os_name == "nt" else "bin"
        pinned_tool_raw = str(self.env.get("UV_TOOL_DIR") or "").strip()
        if pinned_tool_raw:
            tool_dir = Path(pinned_tool_raw)
            pinned_bin_raw = str(self.env.get("UV_TOOL_BIN_DIR") or "").strip()
            bin_dir = Path(pinned_bin_raw) if pinned_bin_raw else (tool_dir / "bin")
        else:
            tool_dir = _default_tool_dir(self.env, self.home_dir, self.os_name)
            bin_dir = _default_tool_bin_dir(self.env, self.home_dir)
        return (
            _find_binary_in_dirs(exe_names, (bin_dir, tool_dir / ACGGR_PACKAGE / scripts_subdir), self.os_name)
            is not None
        )

    def install_command(self, index_url: str) -> list[str]:
        return [
            self.uv_exc,
            "tool",
            "install",
            ACGGR_PACKAGE,
            "--upgrade",
            "--force",
            "--index-url",
            index_url,
        ]

    def launch_command(self) -> list[str]:
        return [self.uv_exc, "tool", "run", "--from", ACGGR_PACKAGE, ACGGR_ENTRY]

    def uninstall_command(self) -> list[str]:
        return [self.uv_exc, "tool", "uninstall", ACGGR_PACKAGE]

    def deploy(self, index_url: str) -> subprocess.Popen:
        cmd_env = self.child_env()
        install_cmd = self.install_command(index_url)
        if self.os_name == "nt":
            win_env = dict(cmd_env, _CGS_UV_EXC=self.uv_exc, _CGS_INDEX_URL=index_url)
            return self._popen(
                ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", _WIN_INSTALL_PS],
                env=win_env,
                cwd=str(self.home_dir),
                close_fds=True,
                creationflags=_CREATE_NEW_CONSOLE | _CREATE_NEW_PROCESS_GROUP,
            )

        if self.sys_platform == "darwin":
            exports = []
            for key in ("PATH", "UV_TOOL_DIR", "UV_TOOL_BIN_DIR", "UV_NO_MANAGED_PYTHON"):
                val = cmd_env.get(key)
                if val:
                    exports.append(f"export {key}={shlex.quote(val)}")
            shell_line = "; ".join([*exports, shlex.join(install_cmd)])
            escaped = shell_line.replace("\\", "\\\\").replace('"', '\\"')
            applescript = f'tell application "Terminal"\nactivate\ndo script "{escaped}"\nend tell'
            return self._popen(
                ["osascript", "-e", applescript],
                **self._detached_gui_kwargs(cmd_env),
            )

        path_dirs = _split_path(cmd_env.get("PATH", ""), self.os_name)
        shell_hold = f"{shlex.join(install_cmd)}; printf '\\nPress Enter to close...'; read -r _"
        for term_bin, prefix_args in _LINUX_TERMINALS:
            found_term = _find_binary_in_dirs((term_bin,), path_dirs, self.os_name)
            if found_term is not None:
                return self._popen(
                    [str(found_term), *prefix_args, "sh", "-c", shell_hold],
                    **self._detached_gui_kwargs(cmd_env),
                )
        raise FileNotFoundError("未检测到可用终端模拟器，请手动运行: " + shlex.join(install_cmd))

    def launch(self) -> subprocess.Popen:
        return self._popen(
            self.launch_command(),
            **self._detached_gui_kwargs(self.child_env()),
        )

    def uninstall(self) -> None:
        kwargs: dict = {
            "env": self.child_env(),
            "cwd": str(self.home_dir),
            "capture_output": True,
            "text": True,
            "check": False,
            "timeout": 30,
        }
        if self.os_name == "nt":
            kwargs["creationflags"] = _CREATE_NO_WINDOW
        try:
            completed = self._runner(self.uninstall_command(), **kwargs)
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError("卸载超时，请先关闭正在运行的 acggr") from exc
        if completed.returncode != 0:
            detail = (completed.stderr or completed.stdout or f"exit {completed.returncode}").strip()
            raise RuntimeError(detail)

    def _detached_gui_kwargs(self, cmd_env: dict[str, str]) -> dict:
        kwargs: dict = {
            "env": cmd_env,
            "cwd": str(self.home_dir),
            "close_fds": True,
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.DEVNULL,
            "stderr": subprocess.DEVNULL,
        }
        if self.os_name == "nt":
            kwargs["creationflags"] = _DETACHED_PROCESS | _CREATE_NEW_PROCESS_GROUP
        else:
            kwargs["start_new_session"] = True
        return kwargs
