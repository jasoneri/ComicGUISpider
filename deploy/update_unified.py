"""Cross-form unified updater primitives (schema v2, Ed25519 verification, form adapters)."""

from __future__ import annotations

import base64
import contextlib
import hashlib
import json
import os
import plistlib
import re
import shutil
import subprocess
import sys
import zipfile
from dataclasses import dataclass
from pathlib import Path

from loguru import logger
from packaging.version import InvalidVersion, Version

try:
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    _HAVE_CRYPTO = True
except ImportError:
    InvalidSignature = Exception  # type: ignore[assignment,misc]
    _HAVE_CRYPTO = False

SCHEMA_V2 = "cgs-update-manifest/2"
CGS_APP_PATH = "/Applications/CGS.app"
_MAX_UNBOUNDED_ASSET_BYTES = 512 << 20  # 512 MiB ceiling when enclosure omits explicit size

# Production Ed25519 public keys keyed by manifest.key_id (private key lives only in CI secret).
UPDATE_PUBLIC_KEYS: dict[str, str] = {}

# Ephemeral staging key gated behind explicit CGS_UPDATE_ALLOW_TEST_KEY=1; never active in production.
_TEST_PUBLIC_KEYS: dict[str, str] = {
    "cgs-test-ed25519-20261119": "qFvB3KcKOSoDnGKGx80cZLvYsU/TdC8rNmRCeuntOA4=",
}

_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")


@dataclass
class VerifiedManifest:
    tag: str
    channel: str
    body: dict
    raw: bytes
    key_id: str = ""


def _parse_pep440(raw_version: object) -> Version | None:
    if not isinstance(raw_version, str):
        return None
    cleaned = raw_version.strip().lstrip("vV")
    if not cleaned:
        return None
    try:
        return Version(cleaned)
    except InvalidVersion:
        return None


def _normalize_sha256(raw_sha256: object) -> str:
    digest = str(raw_sha256 or "").strip().lower()
    return digest if _SHA256_HEX_RE.match(digest) else ""


def _resolve_public_key(key_id: str, public_key_b64: str = "") -> str:
    if public_key_b64:
        return public_key_b64.strip()
    if not key_id:
        return ""
    pub = UPDATE_PUBLIC_KEYS.get(key_id, "")
    if pub:
        return pub
    if os.environ.get("CGS_UPDATE_ALLOW_TEST_KEY") == "1":
        return _TEST_PUBLIC_KEYS.get(key_id, "")
    return ""


def verify_manifest_bytes(manifest_raw: bytes, sig_b64: str, public_key_b64: str) -> bool:
    """Verify detached Ed25519 signature over exact manifest.json bytes."""
    if not _HAVE_CRYPTO or not sig_b64 or not public_key_b64:
        return False
    try:
        pub_bytes = base64.b64decode(public_key_b64.strip(), validate=True)
        sig_bytes = base64.b64decode(sig_b64.strip(), validate=True)
        if len(pub_bytes) != 32 or len(sig_bytes) != 64:
            return False
        pub = Ed25519PublicKey.from_public_bytes(pub_bytes)
        pub.verify(sig_bytes, manifest_raw)
        return True
    except (InvalidSignature, ValueError, TypeError) as exc:
        logger.warning(f"[updater] manifest signature check failed: {type(exc).__name__}")
        return False


def load_signed_manifest(
    manifest_raw: bytes,
    sig_raw: bytes,
    public_key_b64: str = "",
    key_id: str = "",
    *,
    expected_tag: str = "",
) -> VerifiedManifest | None:
    """Verify and parse a v2 signed manifest; returns None on any trust or schema failure."""
    if not _HAVE_CRYPTO or not isinstance(manifest_raw, (bytes, bytearray)) or not isinstance(sig_raw, (bytes, bytearray)):
        return None
    try:
        sig_b64 = bytes(sig_raw).decode("utf-8").strip()
        body = json.loads(bytes(manifest_raw).decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        logger.warning(f"[updater] malformed manifest or signature encoding: {exc}")
        return None
    if not isinstance(body, dict) or body.get("schema") != SCHEMA_V2:
        return None
    enclosures = body.get("enclosures")
    if enclosures is not None and not isinstance(enclosures, dict):
        logger.warning("[updater] manifest enclosures must be a JSON object")
        return None
    tag = str(body.get("tag") or "").strip()
    parsed_tag = _parse_pep440(tag)
    if parsed_tag is None:
        logger.warning(f"[updater] manifest has invalid PEP 440 tag: {tag!r}")
        return None
    if expected_tag:
        parsed_expected = _parse_pep440(expected_tag)
        if parsed_expected is None or parsed_tag != parsed_expected:
            logger.warning(f"[updater] manifest tag {tag!r} does not match release tag {expected_tag!r}")
            return None
    kid = (key_id or str(body.get("key_id") or "")).strip()
    pub = _resolve_public_key(kid, public_key_b64)
    if not pub:
        logger.warning(f"[updater] untrusted or missing manifest key_id: {kid!r}")
        return None
    if not verify_manifest_bytes(bytes(manifest_raw), sig_b64, pub):
        return None
    return VerifiedManifest(
        tag=tag,
        channel=str(body.get("channel") or "stable"),
        body=body,
        raw=bytes(manifest_raw),
        key_id=kid,
    )


def check_version(local_version: str, tag: str) -> bool:
    """Return True iff tag is a valid PEP 440 version strictly newer than local_version."""
    v_local = _parse_pep440(local_version)
    v_remote = _parse_pep440(tag)
    if v_local is None or v_remote is None:
        return False
    return v_local < v_remote


def _validate_pystand_args(args: object) -> list[str] | None:
    """Allow only safe PyStand version/index flags (`-v <pep440>` and optional `-i <https-url>`)."""
    if not isinstance(args, (list, tuple)) or not args:
        return None
    tokens = [str(item) for item in args]
    idx = 0
    saw_version = False
    while idx < len(tokens):
        flag = tokens[idx]
        if flag in ("-v", "--version"):
            if idx + 1 >= len(tokens) or _parse_pep440(tokens[idx + 1]) is None:
                return None
            saw_version = True
            idx += 2
        elif flag in ("-i", "--index"):
            if idx + 1 >= len(tokens):
                return None
            index_url = tokens[idx + 1].strip()
            if not index_url.startswith(("https://", "http://")):
                return None
            idx += 2
        else:
            return None
    return tokens if saw_version else None


def _read_plist_dict(app_bundle: Path) -> dict:
    plist_path = app_bundle / "Contents" / "Info.plist"
    if not plist_path.is_file():
        return {}
    try:
        with open(plist_path, "rb") as fp:
            data = plistlib.load(fp)
        return data if isinstance(data, dict) else {}
    except (OSError, plistlib.InvalidFileException, ValueError):
        return {}


def detect_macos_app_bundle(
    *,
    executable: str | Path | None = None,
    module_file: str | Path | None = None,
    app_path: str | Path | None = None,
    allow_default_fallback: bool = True,
) -> Path | None:
    """Locate the running .app bundle from executable/module path, with optional CGS_APP_PATH fallback."""
    candidates: list[Path] = []
    for raw in (executable or sys.executable, module_file or __file__):
        if not raw:
            continue
        p = Path(raw)
        candidates.append(p)
        with contextlib.suppress(OSError):
            resolved = p.resolve()
            if resolved != p:
                candidates.append(resolved)
    for candidate in candidates:
        parts = candidate.parts
        for i in range(len(parts) - 1):
            if parts[i].endswith(".app") and parts[i + 1] == "Contents":
                return Path(*parts[: i + 1])
    if not allow_default_fallback:
        return None
    fallback_raw = CGS_APP_PATH if app_path is None else str(app_path).strip()
    if not fallback_raw:
        return None
    fallback = Path(fallback_raw)
    return fallback if fallback.is_dir() else None


def is_writable_macos_app_bundle(app_bundle: Path | None) -> bool:
    """Reject read-only mounted DMG (/Volumes/...) and Gatekeeper AppTranslocation paths."""
    if app_bundle is None:
        return False
    posix = app_bundle.as_posix()
    if posix.startswith("/Volumes/") or "/AppTranslocation/" in posix:
        return False
    parent = app_bundle.parent
    return parent.is_dir() and os.access(parent, os.W_OK)


class BaseAdapter:
    form = ""

    def local_version(self) -> str:  # pragma: no cover
        raise NotImplementedError

    def install_action(self, manifest: dict) -> int:  # pragma: no cover
        raise NotImplementedError


class UvAdapter(BaseAdapter):
    form = "uv"

    def __init__(self, local_version_fn=None, install_fn=None):
        self._local_version_fn = local_version_fn
        self._install_fn = install_fn

    def local_version(self) -> str:
        if self._local_version_fn is not None:
            return str(self._local_version_fn() or "")
        import importlib.metadata

        try:
            return importlib.metadata.version("comicguispider")
        except importlib.metadata.PackageNotFoundError:
            return ""

    def install_action(self, manifest: dict) -> int:
        if self._install_fn is None:
            return 1
        return int(self._install_fn() or 0)


class PyStandAdapter(BaseAdapter):
    form = "pystand"

    def __init__(self, local_version_fn=None, exe_path=None, popen_fn=None):
        self._local_version_fn = local_version_fn
        self._exe_path = exe_path
        self._popen_fn = popen_fn

    def local_version(self) -> str:
        if self._local_version_fn is not None:
            return str(self._local_version_fn() or "")
        return ""

    def install_action(self, manifest: dict) -> int:
        if not isinstance(manifest, dict):
            return 1
        enclosures = manifest.get("enclosures")
        if not isinstance(enclosures, dict):
            return 1
        enc = enclosures.get("pystand")
        if not isinstance(enc, dict) or self._exe_path is None:
            return 1
        validated_args = _validate_pystand_args(enc.get("args"))
        if not validated_args:
            logger.warning("[updater] rejected invalid or unsafe PyStand args in manifest")
            return 1
        exe = Path(self._exe_path)
        cmd = [str(exe), *validated_args]
        try:
            if self._popen_fn is not None:
                self._popen_fn(cmd)
            elif os.name == "nt":
                subprocess.Popen(
                    cmd,
                    cwd=str(exe.parent),
                    creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0),
                )
            else:
                subprocess.Popen(cmd, cwd=str(exe.parent), start_new_session=True)
        except OSError as exc:
            logger.warning(f"[updater] PyStand spawn failed: {exc}")
            return 1
        return 0


class DmgAdapter(BaseAdapter):
    form = "dmg"

    def __init__(
        self,
        local_version_fn=None,
        fetch_asset_fn=None,
        popen_fn=None,
        *,
        app_path: str | Path | None = None,
        wait_pid: int | None = None,
    ):
        self._local_version_fn = local_version_fn
        self._fetch_asset_fn = fetch_asset_fn
        self._popen_fn = popen_fn
        self._app_path = Path(app_path) if app_path is not None else None
        self._wait_pid = wait_pid

    def _target_app_path(self) -> Path:
        if self._app_path is not None:
            return self._app_path
        detected = detect_macos_app_bundle()
        return detected if detected is not None else Path(CGS_APP_PATH)

    def local_version(self) -> str:
        if self._local_version_fn is not None:
            return str(self._local_version_fn() or "")
        app_bundle = self._target_app_path()
        plist_data = _read_plist_dict(app_bundle)
        ver = str(plist_data.get("CFBundleShortVersionString") or "").strip()
        if ver:
            return ver
        plist = app_bundle / "Contents" / "Info.plist"
        if not plist.is_file() or sys.platform != "darwin":
            return ""
        try:
            out = subprocess.run(
                ["/usr/bin/plutil", "-extract", "CFBundleShortVersionString", "raw", str(plist)],
                capture_output=True,
                text=True,
                timeout=5,
            )
            return out.stdout.strip() if out.returncode == 0 else ""
        except (OSError, subprocess.SubprocessError) as exc:
            logger.warning(f"[updater] plutil version read failed: {exc}")
            return ""

    def install_action(self, manifest: dict) -> int:
        if not isinstance(manifest, dict):
            return 1
        enclosures = manifest.get("enclosures")
        if not isinstance(enclosures, dict):
            return 1
        enc = enclosures.get("dmg")
        if not isinstance(enc, dict):
            return 1
        expected_sha256 = _normalize_sha256(enc.get("sha256"))
        try:
            expected_size = int(enc.get("size") or 0)
        except (TypeError, ValueError):
            logger.warning("[updater] invalid dmg enclosure size")
            return 1
        if expected_size < 0 or not expected_sha256 or self._fetch_asset_fn is None:
            return 1
        try:
            asset_path = Path(self._fetch_asset_fn(enc))
        except Exception as exc:
            logger.warning(f"[updater] dmg asset fetch failed: {exc}")
            return 1
        if not asset_path.is_file():
            return 1
        try:
            digest = hashlib.sha256()
            size = 0
            with open(asset_path, "rb") as handle:
                for chunk in iter(lambda: handle.read(1 << 20), b""):
                    digest.update(chunk)
                    size += len(chunk)
            if expected_size and size != expected_size:
                logger.warning(f"[updater] dmg asset size mismatch: {size} != {expected_size}")
                return 1
            if digest.hexdigest().lower() != expected_sha256:
                logger.warning("[updater] dmg asset sha256 mismatch")
                return 1
        except OSError as exc:
            logger.warning(f"[updater] dmg asset verification read failed: {exc}")
            return 1

        tmp_dir = asset_path.parent
        wait_pid = os.getpid() if self._wait_pid is None else int(self._wait_pid)
        target_app = self._target_app_path()
        sh_path = tmp_dir / "cgs-dmg-update.sh"
        script = "\n".join(
            [
                "#!/bin/sh",
                "set -eu",
                'ASSET="$1"',
                'WAIT_PID="$2"',
                'TARGET_APP="$3"',
                'WORK_DIR="$(dirname -- "$ASSET")"',
                'MNT=""',
                'STAGE_APP=""',
                'BACKUP_APP=""',
                "cleanup() {",
                '    if [ -n "$BACKUP_APP" ] && [ -e "$BACKUP_APP" ] && [ ! -e "$TARGET_APP" ]; then',
                '        mv -- "$BACKUP_APP" "$TARGET_APP" >/dev/null 2>&1 || true',
                "    fi",
                '    if [ -n "$MNT" ]; then',
                '        hdiutil detach "$MNT" -force >/dev/null 2>&1 || true',
                '        rmdir -- "$MNT" >/dev/null 2>&1 || true',
                "    fi",
                '    if [ -n "$STAGE_APP" ] && [ -e "$STAGE_APP" ]; then',
                '        rm -rf -- "$STAGE_APP" >/dev/null 2>&1 || true',
                "    fi",
                '    rm -f -- "$ASSET" "$0" >/dev/null 2>&1 || true',
                '    rmdir -- "$WORK_DIR" >/dev/null 2>&1 || true',
                "}",
                "trap cleanup EXIT",
                "i=0",
                'while kill -0 "$WAIT_PID" 2>/dev/null; do',
                "    i=$((i + 1))",
                '    if [ "$i" -ge 30 ]; then',
                "        exit 1",
                "    fi",
                "    sleep 1",
                "done",
                'MNT="$(mktemp -d)"',
                'hdiutil attach -nobrowse -readonly -mountpoint "$MNT" "$ASSET"',
                'STAGE_APP="${TARGET_APP}.cgs-new.$$"',
                'BACKUP_APP="${TARGET_APP}.cgs-old.$$"',
                'rm -rf -- "$STAGE_APP" "$BACKUP_APP"',
                'ditto "$MNT/CGS.app" "$STAGE_APP"',
                'if [ -e "$TARGET_APP" ]; then',
                '    mv -- "$TARGET_APP" "$BACKUP_APP"',
                "fi",
                'mv -- "$STAGE_APP" "$TARGET_APP"',
                'STAGE_APP=""',
                'rm -rf -- "$BACKUP_APP" >/dev/null 2>&1 || true',
                'BACKUP_APP=""',
                'hdiutil detach "$MNT"',
                'rmdir -- "$MNT" >/dev/null 2>&1 || true',
                'MNT=""',
                'open "$TARGET_APP"',
                "",
            ]
        )
        try:
            sh_path.write_text(script, encoding="utf-8")
            os.chmod(sh_path, 0o755)
            cmd = ["/bin/sh", str(sh_path), str(asset_path), str(wait_pid), str(target_app)]
            if self._popen_fn is not None:
                self._popen_fn(cmd)
            else:
                subprocess.Popen(cmd, start_new_session=True)
        except OSError as exc:
            logger.warning(f"[updater] failed to launch dmg update helper: {exc}")
            return 1
        return 0


def run_unified_update(manifest: dict, adapter: BaseAdapter, local_version: str = "") -> int:
    """Validate schema/enclosure/version and execute adapter.install_action."""
    if not isinstance(manifest, dict) or manifest.get("schema") != SCHEMA_V2:
        return 1
    enclosures = manifest.get("enclosures")
    if not isinstance(enclosures, dict) or adapter.form not in enclosures:
        return 1
    tag = str(manifest.get("tag") or "").strip()
    if not check_version(local_version or adapter.local_version(), tag):
        return 0
    return int(adapter.install_action(manifest) or 0)


def _is_git_or_editable(module_file: Path) -> bool:
    for candidate in (module_file,):
        with contextlib.suppress(OSError):
            for base in (candidate, candidate.resolve()):
                repo_root = base.parent.parent
                if (repo_root / ".git").exists():
                    return True
    import importlib.metadata

    with contextlib.suppress(Exception):
        raw = importlib.metadata.Distribution.from_name("comicguispider").read_text("direct_url.json")
        if raw:
            info = json.loads(raw)
            if isinstance(info, dict) and isinstance(info.get("dir_info"), dict) and info["dir_info"].get("editable"):
                return True
    return False


def _is_pystand_portable(module_file: Path, executable: Path) -> bool:
    roots: list[Path] = []
    for base in (module_file, executable):
        roots.append(base)
        with contextlib.suppress(OSError):
            resolved = base.resolve()
            if resolved != base:
                roots.append(resolved)
    for base in roots:
        current = base.parent
        for _ in range(5):
            with contextlib.suppress(OSError):
                if (current / "_pystand_static.int").is_file():
                    return True
            if current.parent == current:
                break
            current = current.parent
    return False


def _is_uv_tool_install(module_file: Path, environ: dict | None = None) -> bool:
    env_map = os.environ if environ is None else environ
    site_candidates: list[Path] = [module_file.parent.parent]
    with contextlib.suppress(OSError):
        resolved_site = module_file.resolve().parent.parent
        if resolved_site != site_candidates[0]:
            site_candidates.append(resolved_site)

    site_pkg = next((c for c in site_candidates if c.name.lower() == "site-packages"), None)
    if site_pkg is None:
        return False

    venv_root: Path | None = None
    cur = site_pkg.parent
    for _ in range(3):
        if (cur / "uv-receipt.toml").is_file() or (cur / "pyvenv.cfg").is_file():
            venv_root = cur
            break
        if cur.parent == cur:
            break
        cur = cur.parent

    if venv_root is None:
        return False
    if (venv_root / "uv-receipt.toml").is_file():
        return True
    uv_tool_dir = str(env_map.get("UV_TOOL_DIR") or "").strip()
    if uv_tool_dir:
        with contextlib.suppress(OSError, ValueError):
            if venv_root.resolve().is_relative_to(Path(uv_tool_dir).resolve()):
                return True
    norm_posix = venv_root.as_posix().lower()
    if "/uv/tools/" in norm_posix:
        return True
    return False


def detect_form(
    *,
    platform_name: str | None = None,
    executable: str | Path | None = None,
    module_file: str | Path | None = None,
    environ: dict | None = None,
    app_path: str | Path | None = None,
) -> str:
    """Classify current installation form ('dmg', 'pystand', 'uv', or '' for notify-only/dev)."""
    plat = platform_name or sys.platform
    exe = Path(executable or sys.executable)
    mod = Path(module_file or __file__)
    env_map = os.environ if environ is None else environ
    default_app = Path(app_path) if app_path is not None else Path(CGS_APP_PATH)

    if plat == "darwin":
        if detect_macos_app_bundle(executable=exe, module_file=mod, allow_default_fallback=False) is not None:
            return "dmg"
        if _is_git_or_editable(mod):
            return ""
        cf_bundle_id = str(env_map.get("__CFBundleIdentifier") or "").strip()
        if cf_bundle_id and default_app.is_dir():
            app_bundle_id = str(_read_plist_dict(default_app).get("CFBundleIdentifier") or "").strip()
            if app_bundle_id and cf_bundle_id == app_bundle_id:
                return "dmg"
        if _is_uv_tool_install(mod, env_map):
            return "uv"
        return ""

    if plat.startswith("win"):
        if _is_pystand_portable(mod, exe):
            return "pystand"
        if _is_git_or_editable(mod):
            return ""
        if _is_uv_tool_install(mod, env_map):
            return "uv"
        return ""

    if _is_git_or_editable(mod):
        return ""
    if _is_uv_tool_install(mod, env_map):
        return "uv"
    return ""


def resolve_enclosure_url(enclosure: dict, release_assets: list) -> str:
    """Prefer explicit enclosure.url; otherwise resolve browser_download_url from release_assets."""
    if not isinstance(enclosure, dict):
        raise ValueError("enclosure must be a dict")
    url = str(enclosure.get("url") or "").strip()
    if url:
        if not url.startswith(("https://", "http://")):
            raise ValueError(f"unsupported enclosure url scheme: {url!r}")
        return url
    asset_name = str(enclosure.get("asset") or "").strip()
    if asset_name:
        for item in release_assets or []:
            if isinstance(item, dict) and item.get("name") == asset_name:
                u = str(item.get("browser_download_url") or "").strip()
                if u.startswith(("https://", "http://")):
                    return u
    raise ValueError(f"asset not found in release: {asset_name or enclosure}")


def _validate_safe_asset_dest(dest_dir: Path, raw_name: object) -> Path:
    name = str(raw_name or "asset.bin").strip()
    if (
        not name
        or name in {".", ".."}
        or "/" in name
        or "\\" in name
        or ":" in name
        or "\x00" in name
        or Path(name).name != name
    ):
        raise ValueError(f"unsafe asset filename: {raw_name!r}")
    root = dest_dir.resolve()
    dest = (root / name).resolve()
    if not dest.is_relative_to(root) or dest.parent != root:
        raise ValueError(f"asset path escapes destination directory: {raw_name!r}")
    return dest


def extract_zip_safely(zip_path: str | Path, dest_dir: str | Path) -> Path:
    """Extract a zip archive into dest_dir with strict ZipSlip & symlink rejection and rollback."""
    archive = Path(zip_path)
    target_root = Path(dest_dir).resolve()
    target_root.mkdir(parents=True, exist_ok=True)
    stage_dir = target_root.parent / f".{target_root.name}.extract-{os.getpid()}"
    shutil.rmtree(stage_dir, ignore_errors=True)
    stage_dir.mkdir(parents=True, exist_ok=True)
    stage_resolved = stage_dir.resolve()
    created: list[Path] = []
    try:
        with zipfile.ZipFile(archive, "r") as zf:
            for info in zf.infolist():
                member = info.filename
                if not member or "\x00" in member:
                    raise ValueError(f"unsafe zip member: {member!r}")
                normalized = member.replace("\\", "/")
                if normalized.startswith("/") or ":" in normalized.split("/")[0]:
                    raise ValueError(f"zip member uses absolute/drive path: {member!r}")
                parts = [p for p in normalized.split("/") if p not in ("", ".")]
                if any(p == ".." for p in parts):
                    raise ValueError(f"ZipSlip path traversal rejected: {member!r}")
                mode_type = (info.external_attr >> 16) & 0o170000
                if mode_type == 0o120000:
                    raise ValueError(f"zip symlink member rejected: {member!r}")
                if not parts:
                    continue
                out_path = (stage_resolved.joinpath(*parts)).resolve()
                if not out_path.is_relative_to(stage_resolved):
                    raise ValueError(f"ZipSlip containment check failed: {member!r}")
                if info.is_dir() or normalized.endswith("/"):
                    out_path.mkdir(parents=True, exist_ok=True)
                else:
                    out_path.parent.mkdir(parents=True, exist_ok=True)
                    with zf.open(info, "r") as src, open(out_path, "wb") as dst:
                        shutil.copyfileobj(src, dst)
        for item in stage_resolved.iterdir():
            final_target = target_root / item.name
            if final_target.exists():
                raise FileExistsError(f"refusing to overwrite existing target during extract: {final_target}")
            shutil.move(str(item), str(final_target))
            created.append(final_target)
        return target_root
    except Exception:
        for path in reversed(created):
            if path.is_dir():
                shutil.rmtree(path, ignore_errors=True)
            else:
                with contextlib.suppress(OSError):
                    path.unlink(missing_ok=True)
        raise
    finally:
        shutil.rmtree(stage_dir, ignore_errors=True)


def _resolve_proxy_url(explicit_proxy: str | None = None) -> str | None:
    if explicit_proxy:
        return explicit_proxy if "://" in explicit_proxy else f"http://{explicit_proxy}"
    try:
        from utils import conf

        proxies = [str(p).strip() for p in (getattr(conf, "proxies", None) or []) if str(p).strip()]
    except Exception as exc:
        logger.debug(f"[updater] proxy lookup skipped: {exc}")
        proxies = []
    if not proxies:
        return None
    first = proxies[0]
    return first if "://" in first else f"http://{first}"


def fetch_release_asset(
    asset_info: dict,
    dest_dir,
    request_headers=None,
    *,
    proxy: str | None = None,
) -> Path:
    """Download a verified-manifest asset into dest_dir using atomic .part staging and SHA256/size checks."""
    import httpx

    from utils import get_httpx_verify

    if not isinstance(asset_info, dict):
        raise ValueError("asset_info must be a dict")
    url = str(asset_info.get("url") or "").strip()
    if not url.startswith(("https://", "http://")):
        raise ValueError("enclosure missing valid http(s) url")
    expected_sha256 = _normalize_sha256(asset_info.get("sha256"))
    if not expected_sha256:
        raise ValueError("enclosure missing valid sha256")
    try:
        expected_size = int(asset_info.get("size") or 0)
    except (TypeError, ValueError) as exc:
        raise ValueError("enclosure has invalid size") from exc
    if expected_size < 0:
        raise ValueError("enclosure size cannot be negative")
    max_stream_bytes = expected_size if expected_size > 0 else _MAX_UNBOUNDED_ASSET_BYTES

    dest_dir_path = Path(dest_dir)
    dest_dir_path.mkdir(parents=True, exist_ok=True)
    dest = _validate_safe_asset_dest(dest_dir_path, asset_info.get("asset"))
    part_path = dest.with_name(f".{dest.name}.{os.getpid()}.part")

    client_kwargs: dict = {
        "verify": get_httpx_verify(),
        "follow_redirects": True,
        "timeout": httpx.Timeout(connect=10.0, read=60.0, write=10.0, pool=10.0),
    }
    resolved_proxy = _resolve_proxy_url(proxy)
    if resolved_proxy:
        client_kwargs["proxy"] = resolved_proxy

    hdrs = request_headers or {}
    try:
        with httpx.Client(**client_kwargs) as client:
            with client.stream("GET", url, headers=hdrs) as resp:
                if not (200 <= resp.status_code < 300):
                    raise ValueError(f"asset download HTTP {resp.status_code}")
                h = hashlib.sha256()
                total = 0
                with open(part_path, "wb") as f:
                    for chunk in resp.iter_bytes(65536):
                        total += len(chunk)
                        if total > max_stream_bytes:
                            raise OSError(f"asset stream exceeded expected size: {total} > {max_stream_bytes}")
                        f.write(chunk)
                        h.update(chunk)
        if expected_size and total != expected_size:
            raise OSError(f"asset size mismatch: {total} != {expected_size}")
        if h.hexdigest().lower() != expected_sha256:
            raise OSError("asset sha256 mismatch")
        os.replace(part_path, dest)
    except Exception:
        with contextlib.suppress(OSError):
            part_path.unlink(missing_ok=True)
        raise
    return dest
