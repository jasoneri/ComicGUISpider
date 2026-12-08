#!/usr/bin/python
# -*- coding: utf-8 -*-
"""code update"""
import contextlib
import hashlib
import json
import os
import pathlib
import platform
import shutil
import subprocess
from datetime import date

from tqdm import tqdm
from colorama import init, Fore
from packaging.version import parse

from assets import res as ori_res
from variables import VER
from utils import conf, get_httpx_verify
from utils.config import conf_dir
from utils.core import ManagedAsset
from packaging.version import InvalidVersion


curr_os = platform.system()
if curr_os.startswith("Darwin"):
    curr_os = "macOS"
path = pathlib.Path(__file__).parent.parent.parent
existed_proj_p = path.joinpath("scripts")
if not existed_proj_p.exists():
    existed_proj_p = path.joinpath("ComicGUISpider")
temp_p = conf_dir.joinpath("__temp")
headers = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:128.0) Gecko/20100101 Firefox/128.0",
}
MANIFEST_ASSET_NAME = "manifest.json"
MANIFEST_SIG_ASSET_NAME = "manifest.json.sig"
INSTALLER_ASSET_NAME = "installer.exe"
INSTALLER_ASSET_URL = os.environ.get("CGS_INSTALLER_ASSET_URL") or ManagedAsset(INSTALLER_ASSET_NAME).github_url
_MAX_MANIFEST_BYTES = 1 << 20
_MAX_UNBOUNDED_INSTALLER_BYTES = 128 << 20


class _LazyUpdaterLogger:
    """Defer conf.cLog('GUI') file-sink creation until an actual updater log call occurs."""

    def __init__(self):
        self._logger = None

    def _get(self):
        if self._logger is None:
            self._logger = conf.cLog(name="GUI")
        return self._logger

    def __getattr__(self, item: str):
        return getattr(self._get(), item)


updater_logger = _LazyUpdaterLogger()
res = ori_res.Updater


class ManifestNotFoundError(FileNotFoundError):
    """Raised when a release has neither manifest.json nor manifest.json.sig."""


class ManifestVerificationError(ValueError):
    """Raised when a release manifest fails JSON/schema/signature/tag verification."""


def _httpx():
    mod = globals().get("httpx")
    if mod is None:
        import httpx as mod

        globals()["httpx"] = mod
    return mod


def __getattr__(name: str):
    if name == "httpx":
        return _httpx()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def _parse_pep440(raw_version: object):
    if not isinstance(raw_version, str):
        return None
    cleaned = raw_version.strip().lstrip("vV")
    if not cleaned:
        return None
    try:
        return parse(cleaned)
    except InvalidVersion:
        return None


def _resolve_proxy_url() -> str | None:
    proxies = [str(item).strip() for item in (getattr(conf, "proxies", None) or []) if str(item).strip()]
    if not proxies:
        return None
    first = proxies[0]
    return first if "://" in first else f"http://{first}"


def _build_client_kwargs(*, verify=None, timeout: float | None = None) -> dict:
    kwargs: dict = {"verify": get_httpx_verify() if verify is None else verify}
    if timeout is not None:
        kwargs["timeout"] = timeout
    proxy = _resolve_proxy_url()
    if proxy:
        kwargs["proxy"] = proxy
    return kwargs


def _safe_unlink(target: pathlib.Path) -> None:
    with contextlib.suppress(OSError):
        target.unlink(missing_ok=True)


class TokenHandler:
    token_file = existed_proj_p.joinpath("deploy/token.json")

    def __init__(self):
        self.token = self.check_token()

    @property
    def headers(self):
        return {**headers, "Authorization": self.token} if self.token else dict(headers)

    def check_token(self):
        if not self.token_file.exists():
            return None
        try:
            with open(self.token_file, "r", encoding="utf-8") as f:
                token = f.read().strip()
        except OSError:
            return None
        return f"Bearer {token}" if token else None


class GitHandler:
    speedup_prefix = "https://gh.llkk.cc/"
    api_prefix = "https://api.github.com"

    def __init__(self, owner, proj_name, branch):
        # 局部 import：deploy.update 被 GUI.manager 顶层拉入，模块级 httpx 会把
        # rich/click/pygments/attr/brotli 等 118 个顶层包压在启动路径上。
        import httpx

        self.sess = httpx.Client(verify=get_httpx_verify())
        self.tags_api = f"{self.api_prefix}/repos/{owner}/{proj_name}/tags"
        self.releases_api = f"{self.api_prefix}/repos/{owner}/{proj_name}/releases"
        self.branch_commit_api = f" {owner}/{proj_name}/commits?sha={branch}"
        self.commit_api = f"{self.api_prefix}/repos/{owner}/{proj_name}/commits"
        self.zipball_url = f"{self.api_prefix}/repos/{owner}/{proj_name}/zipball"
        self.src_url = f"{self.zipball_url}/{branch}"
        self.release_notes_url = lambda cs: f"https://raw.githubusercontent.com/{owner}/{proj_name}/{cs}/docs/_github/release_notes.md"
        t_handler = TokenHandler()
        self.headers = t_handler.headers
        self._apply_runtime_overrides(owner, proj_name, branch)

    def _apply_runtime_overrides(self, owner, proj_name, branch):
        api_base = (os.environ.get("CGS_API_PREFIX") or self.api_prefix).rstrip("/")
        self.tags_api = f"{api_base}/repos/{owner}/{proj_name}/tags"
        self.releases_api = f"{api_base}/repos/{owner}/{proj_name}/releases"
        self.branch_commit_api = f"{api_base}/repos/{owner}/{proj_name}/commits?sha={branch}"
        self.commit_api = f"{api_base}/repos/{owner}/{proj_name}/commits"
        self.zipball_url = f"{api_base}/repos/{owner}/{proj_name}/zipball"
        self.src_url = f"{self.zipball_url}/{branch}"
        httpx_mod = _httpx()
        proxy = _resolve_proxy_url()
        if proxy or self.sess.__class__ is not httpx_mod.Client:
            self.close()
            self.sess = httpx_mod.Client(**_build_client_kwargs(timeout=15.0))
        else:
            self.sess.timeout = httpx_mod.Timeout(15.0)

    def close(self):
        close_fn = getattr(self.sess, "close", None)
        if callable(close_fn):
            with contextlib.suppress(Exception):
                close_fn()

    def normal_req(self, *args, **kwargs):
        kwargs.setdefault("timeout", 15.0)
        kwargs.setdefault("follow_redirects", True)
        resp = self.sess.get(*args, headers=self.headers, **kwargs)
        if resp.status_code in (403, 429):
            body_lower = (resp.text or "").lower()
            remaining = getattr(resp, "headers", {}).get("X-RateLimit-Remaining")
            if "rate limit" in body_lower or remaining == "0":
                raise RuntimeError(
                    f"GitHub API rate limit exceeded (HTTP {resp.status_code}); configure proxy or retry later"
                )
        if not str(resp.status_code).startswith("2"):
            raise ValueError(f"HTTP {resp.status_code}: {(resp.text or '')[:300]}")
        return resp.json()

    def get_commit_info(self, commit):
        return self.normal_req(f"{self.commit_api}/{commit}")

    def get_releases_info(self) -> tuple[dict | None, dict | None]:
        releases_resp_json = self.normal_req(self.releases_api)
        if not isinstance(releases_resp_json, list) or not releases_resp_json:
            raise ValueError("No releases returned from GitHub API")
        valid_releases = [
            rel
            for rel in releases_resp_json
            if isinstance(rel, dict)
            and not rel.get("draft")
            and _parse_pep440(rel.get("tag_name")) is not None
        ]
        if not valid_releases:
            raise ValueError("No valid PEP 440 releases found")
        dev_release = next((rel for rel in valid_releases if rel.get("prerelease")), None)
        stable_release = next((rel for rel in valid_releases if not rel.get("prerelease")), None)
        return dev_release, stable_release

    def get_tags_info(self) -> dict:
        tags_resp_json = self.normal_req(self.tags_api)
        if not isinstance(tags_resp_json, list) or not tags_resp_json:
            raise ValueError("No tags found")
        latest_tag = tags_resp_json[0]
        return {
            "tag_name": latest_tag["name"],
            "commit": latest_tag["commit"],
            "zipball_url": latest_tag["zipball_url"],
        }

    def get_release_notes(self, commit_sha: str) -> str:
        try:
            resp = self.sess.get(
                self.release_notes_url(commit_sha),
                timeout=10.0,
                follow_redirects=True,
                headers=self.headers,
            )
            if resp.status_code == 200:
                return resp.text
            return f"Failed to fetch release notes: {resp.status_code}"
        except Exception as exc:
            updater_logger.warning(f"release notes fetch failed: {exc}")
            return f"Error fetching release notes: {exc}"

    def get_release_manifest(self, release_info: dict) -> dict:
        if not isinstance(release_info, dict):
            raise ManifestNotFoundError("release_info is empty")
        assets = [a for a in (release_info.get("assets") or []) if isinstance(a, dict)]
        manifest_asset = next((a for a in assets if a.get("name") == MANIFEST_ASSET_NAME), None)
        sig_asset = next((a for a in assets if a.get("name") == MANIFEST_SIG_ASSET_NAME), None)
        if manifest_asset is None:
            if sig_asset is not None:
                raise ManifestVerificationError("signed release missing manifest.json")
            raise ManifestNotFoundError(f"release missing {MANIFEST_ASSET_NAME}")
        manifest_url = str(manifest_asset.get("browser_download_url") or "").strip()
        if not manifest_url:
            raise ManifestVerificationError("manifest.json asset missing browser_download_url")
        resp = self.sess.get(manifest_url, timeout=10.0, follow_redirects=True, headers=self.headers)
        if not str(resp.status_code).startswith("2"):
            if sig_asset is not None:
                raise ManifestVerificationError(f"failed to fetch signed manifest.json: HTTP {resp.status_code}")
            raise ValueError(f"HTTP {resp.status_code}: {(resp.text or '')[:200]}")

        from deploy.update_unified import SCHEMA_V2, load_signed_manifest

        raw = resp.content
        if len(raw) > _MAX_MANIFEST_BYTES:
            raise ManifestVerificationError(f"manifest.json exceeds {_MAX_MANIFEST_BYTES} bytes")
        try:
            body = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ManifestVerificationError(f"manifest.json is not valid UTF-8 JSON: {exc}") from exc
        if not isinstance(body, dict):
            raise ManifestVerificationError("manifest.json root must be a JSON object")

        is_v2_or_signed = body.get("schema") == SCHEMA_V2 or sig_asset is not None
        if not is_v2_or_signed:
            return body
        if body.get("schema") != SCHEMA_V2:
            raise ManifestVerificationError("signed release manifest schema downgraded")
        if sig_asset is None:
            raise ManifestVerificationError(f"release missing {MANIFEST_SIG_ASSET_NAME}")
        sig_url = str(sig_asset.get("browser_download_url") or "").strip()
        if not sig_url:
            raise ManifestVerificationError("manifest.json.sig missing browser_download_url")
        try:
            sig_resp = self.sess.get(sig_url, timeout=10.0, follow_redirects=True, headers=self.headers)
        except Exception as exc:
            raise ManifestVerificationError(f"failed to fetch {MANIFEST_SIG_ASSET_NAME}: {exc}") from exc
        if not str(sig_resp.status_code).startswith("2"):
            raise ManifestVerificationError(
                f"failed to fetch {MANIFEST_SIG_ASSET_NAME}: HTTP {sig_resp.status_code}"
            )
        if len(sig_resp.content) > _MAX_MANIFEST_BYTES:
            raise ManifestVerificationError(f"{MANIFEST_SIG_ASSET_NAME} exceeds {_MAX_MANIFEST_BYTES} bytes")
        expected_tag = str(release_info.get("tag_name") or "").strip()
        verified = load_signed_manifest(raw, sig_resp.content, expected_tag=expected_tag)
        if verified is None:
            raise ManifestVerificationError("manifest signature invalid, tag mismatch, or unknown key_id")
        return verified.body

    def download_src_code(self, _url=None, zip_name="src.zip"):
        init(autoreset=True)
        safe_zip_name = pathlib.Path(str(zip_name or "src.zip")).name or "src.zip"
        temp_p.mkdir(parents=True, exist_ok=True)
        zip_file = temp_p.joinpath(safe_zip_name)
        with self.sess.stream("GET", _url or self.src_url, follow_redirects=True, timeout=30.0) as resp:
            if not str(resp.status_code).startswith("2"):
                raise ValueError(f"HTTP {resp.status_code}: {(resp.text or '')[:200]}")
            with open(zip_file, "wb") as f:
                size = 50 * 1024
                for chunk in tqdm(
                    resp.iter_bytes(size),
                    ncols=80,
                    ascii=True,
                    desc=f"{Fore.BLUE}[ {res.code_downloading}.. ]",
                ):
                    f.write(chunk)
        return zip_file


class UpdateState:
    _file = conf_dir / "update_state.json"

    def __init__(self):
        self.last_check_date = ""
        self.update_flag = "local"
        self.update_info = {}
        self.load()

    def load(self):
        if not self._file.exists():
            return
        try:
            with open(self._file, "r", encoding="utf-8") as f:
                data = json.load(f)
        except (json.JSONDecodeError, OSError) as exc:
            updater_logger.warning(f"update_state.json load failed: {exc}")
            return
        if not isinstance(data, dict):
            return
        last_date = data.get("last_check_date", "")
        flag = data.get("update_flag", "local")
        info = data.get("update_info", {})
        self.last_check_date = last_date if isinstance(last_date, str) else ""
        self.update_flag = flag if flag in ("local", "stable", "dev") else "local"
        self.update_info = info if isinstance(info, dict) else {}

    def save(self):
        payload = {
            "last_check_date": self.last_check_date,
            "update_flag": self.update_flag,
            "update_info": self.update_info,
        }
        self._file.parent.mkdir(parents=True, exist_ok=True)
        tmp_file = self._file.with_suffix(self._file.suffix + ".tmp")
        try:
            with open(tmp_file, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False, indent=2)
            os.replace(tmp_file, self._file)
        finally:
            _safe_unlink(tmp_file)

    def needs_check_today(self) -> bool:
        return self.last_check_date != date.today().isoformat()

    def clear(self):
        self.last_check_date = ""
        self.update_flag = "local"
        self.update_info = {}
        self.save()


class Proj:
    proj = "CGS"
    github_author = "jasoneri"
    name = "ComicGUISpider"
    branch = "GUI"
    url = f"https://github.com/{github_author}/{name}"

    ver = ""
    first_flag = False
    local_ver = None
    changed_files = []
    update_flag = "local"
    update_info = {}
    installer_manifest = {}
    manifest_status = "none"
    updated_success_flag = True

    def __init__(self, debug_signal=None):
        self.git_handler = GitHandler(self.github_author, self.name, self.branch)
        self.debug_signal = debug_signal
        self.local_ver = None
        self.update_flag = "local"
        self.update_info = {}
        self.installer_manifest = {}
        self.manifest_status = "none"

    def print(self, *args, **kwargs):
        if self.debug_signal:
            self.debug_signal.emit(*args, **kwargs)
        print(*args, **kwargs)

    def check_existed_version(self):
        return VER

    def check(self):
        try:
            self.local_ver = self.check_existed_version()
            ver_local = _parse_pep440(self.local_ver)
            if ver_local is None:
                raise ValueError(f"Invalid local version: {self.local_ver!r}")
            latest_dev_info, latest_stable_info = self.git_handler.get_releases_info()
            ver_stable = _parse_pep440(latest_stable_info.get("tag_name")) if latest_stable_info else None
            ver_dev = _parse_pep440(latest_dev_info.get("tag_name")) if latest_dev_info else None

            if ver_stable is not None and ver_local < ver_stable:
                self.update_flag = "stable"
                self.update_info = latest_stable_info
            elif ver_dev is not None and ver_local < ver_dev:
                self.update_flag = "dev"
                self.update_info = latest_dev_info
            else:
                self.update_flag = "local"
                self.update_info = {}

            if curr_os in ("Windows", "macOS") and self.update_flag != "local":
                from deploy.update_unified import SCHEMA_V2

                try:
                    self.installer_manifest = self.git_handler.get_release_manifest(self.update_info)
                    self.manifest_status = (
                        "verified_v2" if self.installer_manifest.get("schema") == SCHEMA_V2 else "v1"
                    )
                except ManifestNotFoundError:
                    self.installer_manifest = {}
                    self.manifest_status = "none"
                except ManifestVerificationError as err:
                    updater_logger.error(f"release manifest verification failed: {err}")
                    self.installer_manifest = {}
                    self.manifest_status = "invalid"
                except Exception as err:
                    has_sig = any(
                        isinstance(a, dict) and a.get("name") == MANIFEST_SIG_ASSET_NAME
                        for a in (self.update_info.get("assets") or [])
                    )
                    self.installer_manifest = {}
                    if has_sig:
                        updater_logger.error(f"signed release manifest unavailable: {err}")
                        self.manifest_status = "invalid"
                    else:
                        updater_logger.warning(f"release manifest unavailable: {err}")
                        self.manifest_status = "none"
            updater_logger.info(f"local_ver: {self.local_ver}, flag: {self.update_flag}, manifest: {self.manifest_status}")
        finally:
            self.git_handler.close()


class InstallerAssetUpdater:
    def __init__(self, manifest: dict, installer_path, *, verify=None, request_headers=None):
        self.manifest = manifest if isinstance(manifest, dict) else {}
        self.installer_path = pathlib.Path(installer_path)
        self.verify = get_httpx_verify() if verify is None else verify
        self.request_headers = request_headers or headers

    def read_local_version(self) -> str | None:
        def _parse_version_output(raw: str) -> str | None:
            tokens = str(raw).strip().split()
            return tokens[-1] if tokens else None

        if not self.installer_path.exists():
            return None
        run_kwargs: dict = {"check": True, "capture_output": True, "text": True, "timeout": 5}
        if os.name == "nt" and hasattr(subprocess, "CREATE_NO_WINDOW"):
            run_kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
        try:
            result = subprocess.run((str(self.installer_path), "-V"), **run_kwargs)
        except (OSError, subprocess.SubprocessError) as exc:
            updater_logger.warning(f"installer -V probe failed: {exc}")
            return None
        return _parse_version_output(result.stdout)

    def _atomic_replace_with_backup(self, downloaded_path: pathlib.Path) -> None:
        downloaded = pathlib.Path(downloaded_path)
        self.installer_path.parent.mkdir(parents=True, exist_ok=True)
        backup = self.installer_path.with_suffix(self.installer_path.suffix + ".bak")
        if self.installer_path.exists():
            shutil.copy2(self.installer_path, backup)
        restore_failed = False
        try:
            os.replace(downloaded, self.installer_path)
        except Exception:
            if backup.exists():
                try:
                    shutil.copy2(backup, self.installer_path)
                except OSError:
                    restore_failed = True
            raise
        finally:
            _safe_unlink(downloaded)
            if not restore_failed and self.installer_path.exists():
                _safe_unlink(backup)

    def update_if_needed(self):
        from deploy.update_unified import SCHEMA_V2

        if self.manifest.get("schema") == SCHEMA_V2:
            self._update_if_needed_v2()
            return

        def _download() -> pathlib.Path:
            import httpx

            temp_destination = self.installer_path.with_suffix(self.installer_path.suffix + ".tmp")
            asset_url = os.environ.get("CGS_INSTALLER_ASSET_URL") or INSTALLER_ASSET_URL
            self.installer_path.parent.mkdir(parents=True, exist_ok=True)
            client_cls = _httpx().Client if globals().get("httpx") is not None else httpx.Client
            with client_cls(**_build_client_kwargs(verify=self.verify, timeout=30.0)) as client:
                with client.stream(
                    "GET", asset_url, follow_redirects=True, headers=self.request_headers
                ) as resp:
                    if not str(resp.status_code).startswith("2"):
                        raise ValueError(resp.text)
                    with open(temp_destination, "wb") as handle:
                        for chunk in resp.iter_bytes(8192):
                            handle.write(chunk)
            return temp_destination

        installer_entry = self.manifest.get(INSTALLER_ASSET_NAME)
        if not isinstance(installer_entry, dict):
            return
        target_ver = _parse_pep440(installer_entry.get("version"))
        if target_ver is None:
            return
        current_raw = self.read_local_version()
        current_ver = _parse_pep440(current_raw) if current_raw else None
        if current_ver is None or current_ver < target_ver:
            downloaded = _download()
            self._atomic_replace_with_backup(downloaded)

    def _update_if_needed_v2(self):
        """Refresh installer.exe under verified v2 manifest; propagates download/verify/replace failures."""
        from deploy.update_unified import _normalize_sha256

        enclosures = self.manifest.get("enclosures")
        if not isinstance(enclosures, dict):
            return
        enc = enclosures.get("installer")
        if not isinstance(enc, dict):
            return
        raw_version = enc.get("version")
        if not raw_version:
            return
        target_ver = _parse_pep440(raw_version)
        if target_ver is None:
            raise ManifestVerificationError(f"v2 installer enclosure has invalid PEP 440 version: {raw_version!r}")
        expected_sha256 = _normalize_sha256(enc.get("sha256"))
        if not expected_sha256:
            raise ManifestVerificationError("v2 installer enclosure missing valid sha256")
        raw_size = enc.get("size")
        if raw_size is None or raw_size == "":
            expected_size = 0
        else:
            try:
                expected_size = int(raw_size)
            except (TypeError, ValueError) as exc:
                raise ManifestVerificationError(f"v2 installer enclosure has invalid size: {raw_size!r}") from exc
            if expected_size < 0:
                raise ManifestVerificationError("v2 installer enclosure size cannot be negative")

        current_raw = self.read_local_version()
        if current_raw:
            current_ver = _parse_pep440(current_raw)
            if current_ver is not None and not (current_ver < target_ver):
                return

        asset_name = pathlib.Path(str(enc.get("asset") or INSTALLER_ASSET_NAME)).name or INSTALLER_ASSET_NAME
        urls: list[tuple[str, str]] = []
        src = str(enc.get("src") or "").strip()
        if src.startswith(("https://", "http://")):
            urls.append(("manifest-src", src))
        env_url = (os.environ.get("CGS_INSTALLER_ASSET_URL") or "").strip()
        if env_url.startswith(("https://", "http://")):
            urls.append(("env", env_url))
        try:
            urls.extend(
                (str(s.get("id") or "preset"), str(s.get("url")))
                for s in ManagedAsset(asset_name).sources
                if isinstance(s, dict) and str(s.get("url") or "").startswith(("https://", "http://"))
            )
        except Exception as err:
            updater_logger.warning(f"ManagedAsset sources unavailable: {err}")
        if not urls:
            raise RuntimeError("v2 installer update has no valid download sources")

        self.installer_path.parent.mkdir(parents=True, exist_ok=True)
        temp_destination = self.installer_path.with_suffix(self.installer_path.suffix + ".tmp")
        last_err: Exception | None = None
        for src_id, url in urls:
            try:
                self._download_to(temp_destination, url, expected_sha256, expected_size)
            except Exception as err:
                last_err = err
                updater_logger.warning(f"installer source {src_id} failed: {err}")
                _safe_unlink(temp_destination)
                continue
            self._atomic_replace_with_backup(temp_destination)
            return
        _safe_unlink(temp_destination)
        raise RuntimeError(f"all installer sources failed sha256/size verification: {last_err}") from last_err

    def _download_to(self, dest, url, expected_sha256, expected_size=0):
        dest = pathlib.Path(dest)
        expected_norm = expected_sha256.strip().lower()
        max_bytes = expected_size if expected_size > 0 else _MAX_UNBOUNDED_INSTALLER_BYTES
        digest = hashlib.sha256()
        total = 0
        with _httpx().Client(**_build_client_kwargs(verify=self.verify, timeout=30.0)) as client:
            with client.stream("GET", url, follow_redirects=True, headers=self.request_headers) as resp:
                if not str(resp.status_code).startswith("2"):
                    raise ValueError(f"HTTP {resp.status_code}: {(resp.text or '')[:200]}")
                with open(dest, "wb") as handle:
                    for chunk in resp.iter_bytes(65536):
                        total += len(chunk)
                        if total > max_bytes:
                            raise ValueError(f"installer stream exceeded expected size: {total} > {max_bytes}")
                        handle.write(chunk)
                        digest.update(chunk)
        if expected_size and total != expected_size:
            raise ValueError(f"installer size mismatch: {total} != {expected_size}")
        if digest.hexdigest().lower() != expected_norm:
            raise ValueError("installer sha256 mismatch")
