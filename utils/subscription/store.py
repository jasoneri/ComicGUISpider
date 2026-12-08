# -*- coding: utf-8 -*-
"""Subscription binding persistence.

Architecture:

- ``BindingRepository`` — pure YAML file gateway (paths + raw dict I/O only).
- ``SchemaCodec`` — single decode/encode owner for the **current flat** document.
  No permanent dual-shape→flat migrate: 2.11.x subscribe was trial-level; trial
  dual-shape files are disposable (fail loud / recreate). Future *mass-shipped*
  schema bumps may add ordered ``RawTransform`` steps here only when provenance
  + field adoption justify the debt.
- ``SubscriptionStore`` — document session / aggregate handle for one binding
  profile (load → edit ``SubscriptionConfig`` → validate → save).
- ``BindingProfileCatalog`` — profile name list + active profile (qconfig).
- ``CatchupPresetSetting`` — tray-global catch-up preset (qconfig).

Public names ``SubscriptionStore`` / ``DEFAULT_CUSTOMNAME`` / list-active helpers
stay stable; module-level helpers only forward to the owners above.
"""
from __future__ import annotations

import contextlib
import os
import re
from pathlib import Path
from typing import Any, Callable, Protocol

import yaml

from utils.config import conf_dir
from utils.subscription.schema import SubscriptionConfig, VALID_CATCHUP_PRESETS

DEFAULT_CUSTOMNAME = "default"
SUBSCRIPTION_DIR = conf_dir.joinpath("subscription")

_CUSTOMNAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}\Z")
_YAML_NAME_RE = re.compile(r"^subscription_(?P<name>[A-Za-z0-9_-]{1,64})\.yml\Z")
_WINDOWS_RESERVED_STEM_RE = re.compile(
    r"^(?:CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[1-9\xb9\xb2\xb3])\Z",
    re.IGNORECASE,
)


def require_customname(value: str) -> str:
    if value is not None and not isinstance(value, str):
        raise ValueError(f"invalid subscription customname: {value!r}")
    name = (value or "").strip() or DEFAULT_CUSTOMNAME
    if (
        name in {".", ".."}
        or not _CUSTOMNAME_RE.fullmatch(name)
        or _WINDOWS_RESERVED_STEM_RE.fullmatch(name)
    ):
        raise ValueError(f"invalid subscription customname: {value!r}")
    return name


class RawTransform(Protocol):
    """Optional pre-decode rewrite (only for future mass-shipped schema bumps)."""

    def apply(self, raw: dict[str, Any]) -> dict[str, Any]:
        ...


class SchemaCodec:
    """Typed codec for the current flat binding document only."""

    def __init__(self, transforms: list[RawTransform] | None = None) -> None:
        self._transforms = list(transforms or [])

    def decode(self, raw: Any) -> SubscriptionConfig:
        if not isinstance(raw, dict):
            raise ValueError(f"subscription yaml root must be a mapping, got {type(raw).__name__}")
        document = dict(raw)
        for transform in self._transforms:
            document = transform.apply(document)
            if not isinstance(document, dict):
                raise ValueError("schema transform must return a mapping")
        return SubscriptionConfig.from_mapping(document)

    def encode(self, config: SubscriptionConfig) -> dict[str, Any]:
        config.validate()
        return config.to_mapping()


class BindingRepository:
    """File gateway for ``subscription_{name}.yml`` — no domain rules."""

    def __init__(self, directory: Path | None = None) -> None:
        self._directory = Path(directory) if directory is not None else None
        if self._directory is not None:
            self._directory.mkdir(parents=True, exist_ok=True)

    @property
    def directory(self) -> Path:
        return self._directory if self._directory is not None else SUBSCRIPTION_DIR

    def path_for(self, customname: str) -> Path:
        name = require_customname(customname)
        return self._contained(self.directory / f"subscription_{name}.yml")

    def _contained(self, path: Path) -> Path:
        """Normalize and verify ``path`` is a direct, safe child of ``self.directory``.

        Second path-level gate behind ``require_customname`` (the regex
        allowlist, which remains the primary barrier). Normalizes ``path`` with
        ``os.path.abspath`` and enforces a ``startswith`` prefix barrier plus
        direct-parent equality and Windows filename hygiene (rejecting NTFS
        ADS colons, trailing dots/spaces, drive-relative paths, device/UNC
        namespace prefixes, and reserved DOS device stems).

        It deliberately uses ``abspath`` rather than ``realpath``/``resolve``:
        a user's symlinked ``subscription_<name>.yml`` or symlinked binding
        directory stays readable without traversing parent escapes.
        """
        if not isinstance(path, (str, Path)):
            raise ValueError(f"invalid subscription path type: {type(path).__name__}")
        raw_text = os.fspath(path)
        if not raw_text or "\x00" in raw_text or raw_text.endswith(("/", "\\")):
            raise ValueError(f"invalid subscription filename: {path}")
        base = os.path.abspath(self.directory)
        if raw_text.startswith(("\\\\?\\", "\\\\.\\", "//?/", "//./")) and not base.startswith(
            ("\\\\?\\", "\\\\.\\")
        ):
            raise ValueError(f"subscription path escapes binding directory: {path}")
        raw_drive, raw_tail = os.path.splitdrive(raw_text)
        if raw_drive and not raw_tail.startswith(("/", "\\")):
            raise ValueError(f"subscription path escapes binding directory: {path}")
        raw_leaf = re.split(r"[\\/]", raw_tail)[-1]
        if (
            not raw_leaf
            or raw_leaf in {".", ".."}
            or ":" in raw_leaf
            or (os.name == "nt" and ":" in raw_tail)
            or raw_leaf[-1] in {".", " "}
            or raw_leaf[0] == " "
        ):
            raise ValueError(f"invalid subscription filename: {path}")
        base_prefix = base if base.endswith(os.sep) else base + os.sep
        allowed_prefixes: str | tuple[str, ...] = base_prefix
        if len(base_prefix) >= 2 and base_prefix[1] == ":" and base_prefix[0].isalpha():
            allowed_prefixes = (base_prefix, base_prefix[0].swapcase() + base_prefix[1:])
        normalized = os.path.abspath(path)
        if not normalized.startswith(allowed_prefixes):
            if os.name != "nt" or os.path.normcase(os.path.dirname(normalized)) != os.path.normcase(base):
                raise ValueError(f"subscription path escapes binding directory: {path}")
            normalized = os.path.abspath(os.path.join(base, os.path.basename(normalized)))
            if not normalized.startswith(base_prefix):
                raise ValueError(f"subscription path escapes binding directory: {path}")
        if os.path.normcase(os.path.dirname(normalized)) != os.path.normcase(base):
            raise ValueError(f"subscription path escapes binding directory: {path}")
        leaf = os.path.basename(normalized)
        stem = leaf.split(".", 1)[0]
        if not leaf or ":" in leaf or _WINDOWS_RESERVED_STEM_RE.fullmatch(stem):
            raise ValueError(f"invalid subscription filename: {path}")
        return Path(normalized)

    def exists(self, customname: str) -> bool:
        return self.path_for(customname).exists()

    def list_names(self, *, include_default: bool = True) -> list[str]:
        names: list[str] = []
        if self.directory.is_dir():
            for path in sorted(self.directory.glob("subscription_*.yml")):
                match = _YAML_NAME_RE.fullmatch(path.name)
                if match is None:
                    continue
                name = match.group("name")
                if name not in names:
                    names.append(name)
        if include_default and DEFAULT_CUSTOMNAME not in names:
            names.insert(0, DEFAULT_CUSTOMNAME)
        return names

    def read_mapping(self, customname: str) -> dict[str, Any] | None:
        path = self.path_for(customname)
        if not path.exists():
            return None
        with open(path, "r", encoding="utf-8") as handle:
            raw = yaml.safe_load(handle.read())
        if raw is None:
            return {}
        if not isinstance(raw, dict):
            raise ValueError(
                f"subscription yaml root must be a mapping, got {type(raw).__name__}"
            )
        return raw

    def write_mapping(self, customname: str, payload: dict[str, Any]) -> None:
        if not isinstance(payload, dict):
            raise ValueError("subscription payload must be a mapping")
        path = self.path_for(customname)
        self.directory.mkdir(parents=True, exist_ok=True)
        temporary_path = self._contained(
            path.with_name(f"{path.name}.{os.getpid()}.{os.urandom(6).hex()}.tmp")
        )
        created = False
        try:
            with open(temporary_path, "x", encoding="utf-8") as handle:
                created = True
                yaml.safe_dump(payload, handle, allow_unicode=True, sort_keys=False)
            temporary_path.replace(path)
        except BaseException:
            if created:
                with contextlib.suppress(OSError):
                    temporary_path.unlink(missing_ok=True)
            raise


class SubscriptionStore:
    """Document session for one whole-library binding profile.

    Owns: customname identity, loaded ``SubscriptionConfig`` lifecycle.
    Does not own: profile catalog, catch-up preset, schema migration strategies.
    """

    def __init__(
        self,
        customname: str = DEFAULT_CUSTOMNAME,
        *,
        repository: BindingRepository | None = None,
        codec: SchemaCodec | None = None,
    ) -> None:
        self.customname = require_customname(customname)
        self._repository = repository or BindingRepository()
        self._codec = codec or SchemaCodec()
        self._config: SubscriptionConfig | None = None

    @property
    def path(self) -> Path:
        return self._repository.path_for(self.customname)

    @property
    def config(self) -> SubscriptionConfig:
        if self._config is None:
            return self.load()
        return self._config

    def rebind(self, customname: str) -> SubscriptionStore:
        return SubscriptionStore(
            customname,
            repository=self._repository,
            codec=self._codec,
        )

    def load(self) -> SubscriptionConfig:
        raw = self._repository.read_mapping(self.customname)
        if raw is None:
            config = SubscriptionConfig(customname=self.customname)
            config.validate()
            self._config = config
            self._persist(config)
            return config
        config = self._codec.decode(raw)
        config.customname = self.customname
        config.validate()
        self._config = config
        return config

    def save(self, config: SubscriptionConfig | None = None) -> None:
        document = config if config is not None else self._config
        if document is None:
            raise RuntimeError("SubscriptionStore.save requires a loaded or provided config")
        document.customname = self.customname
        document.validate()
        self._persist(document)
        self._config = document

    def replace(self, config: SubscriptionConfig) -> SubscriptionConfig:
        """In-memory replace without I/O (session edit)."""
        config.customname = self.customname
        config.validate()
        self._config = config
        return config

    def _persist(self, config: SubscriptionConfig) -> None:
        self._repository.write_mapping(self.customname, self._codec.encode(config))


def remove_yaml_book(config: SubscriptionConfig, site: str, url: str) -> bool:
    """Drop the first ``books[]`` row matching site+url.

    Mutates ``config.books`` in place. Returns True when a row was removed.
    Does not persist — caller owns ``SubscriptionStore.save``.
    """
    if config is None:
        raise TypeError("remove_yaml_book requires a SubscriptionConfig")
    site_key = str(site or "").strip()
    url_key = str(url or "").strip()
    if not url_key:
        return False
    match_index = next(
        (
            index
            for index, entry in enumerate(config.books or [])
            if str(getattr(entry, "url", "") or "").strip() == url_key
            and str(getattr(entry, "site", "") or "").strip() == site_key
        ),
        None,
    )
    if match_index is None:
        return False
    del config.books[match_index]
    return True


class BindingProfileCatalog:
    """Profile names under the binding directory + active profile pointer."""

    def __init__(
        self,
        repository: BindingRepository | None = None,
        *,
        active_reader: Callable[[], str] | None = None,
        active_writer: Callable[[str], None] | None = None,
    ) -> None:
        self._repository = repository or BindingRepository()
        self._active_reader = active_reader or self._read_active_from_qconfig
        self._active_writer = active_writer or self._write_active_to_qconfig

    def list_names(self, *, include_default: bool = True) -> list[str]:
        return self._repository.list_names(include_default=include_default)

    def active_name(self) -> str:
        try:
            return require_customname(self._active_reader())
        except ValueError:
            return DEFAULT_CUSTOMNAME

    def set_active_name(self, customname: str) -> str:
        name = require_customname(customname)
        self._active_writer(name)
        return name

    def open_active(self, *, codec: SchemaCodec | None = None) -> SubscriptionStore:
        return SubscriptionStore(
            self.active_name(),
            repository=self._repository,
            codec=codec,
        )

    def open(self, customname: str, *, codec: SchemaCodec | None = None) -> SubscriptionStore:
        return SubscriptionStore(
            customname,
            repository=self._repository,
            codec=codec,
        )

    @staticmethod
    def _read_active_from_qconfig() -> str:
        try:
            from utils.config.qc import cgs_cfg

            return str(getattr(cgs_cfg.activeSubscriptionCustomname, "value", None) or "")
        except Exception:
            return DEFAULT_CUSTOMNAME

    @staticmethod
    def _write_active_to_qconfig(name: str) -> None:
        from utils.config.qc import cgs_cfg

        if cgs_cfg.activeSubscriptionCustomname.value != name:
            cgs_cfg.activeSubscriptionCustomname.value = name
            cgs_cfg.save()


class CatchupPresetSetting:
    """Tray-global 后巡查 preset — not part of per-profile binding yaml."""

    def __init__(
        self,
        *,
        reader: Callable[[], str] | None = None,
        writer: Callable[[str], None] | None = None,
    ) -> None:
        self._reader = reader or self._read_from_qconfig
        self._writer = writer or self._write_to_qconfig

    def get(self) -> str:
        from utils.subscription.schema import CATCHUP_PRESET_LEGACY_ALIASES, VALID_CATCHUP_PRESETS

        raw = str(self._reader() or "off").strip() or "off"
        raw = CATCHUP_PRESET_LEGACY_ALIASES.get(raw, raw)
        if raw not in VALID_CATCHUP_PRESETS:
            return "off"
        return raw

    def set(self, preset: str) -> str:
        from utils.subscription.schema import CATCHUP_PRESET_LEGACY_ALIASES, VALID_CATCHUP_PRESETS

        name = str(preset or "off").strip() or "off"
        name = CATCHUP_PRESET_LEGACY_ALIASES.get(name, name)
        if name not in VALID_CATCHUP_PRESETS:
            raise ValueError(f"invalid catchup preset: {preset!r}")
        self._writer(name)
        return name

    @staticmethod
    def _read_from_qconfig() -> str:
        try:
            from utils.config.qc import cgs_cfg

            return str(getattr(cgs_cfg.subscriptionCatchupPreset, "value", None) or "off")
        except Exception:
            return "off"

    @staticmethod
    def _write_to_qconfig(name: str) -> None:
        from utils.config.qc import cgs_cfg

        if cgs_cfg.subscriptionCatchupPreset.value != name:
            cgs_cfg.subscriptionCatchupPreset.value = name
            cgs_cfg.save()


# --- stable module surface (forward to owners; no business logic here) ---

_default_catalog = BindingProfileCatalog()
_default_catchup = CatchupPresetSetting()


def list_subscription_customnames(*, include_default: bool = True) -> list[str]:
    return _default_catalog.list_names(include_default=include_default)


def get_active_subscription_customname() -> str:
    return _default_catalog.active_name()


def set_active_subscription_customname(customname: str) -> str:
    return _default_catalog.set_active_name(customname)


def open_active_subscription_store() -> SubscriptionStore:
    return _default_catalog.open_active()


def get_subscription_catchup_preset() -> str:
    return _default_catchup.get()


def set_subscription_catchup_preset(preset: str) -> str:
    return _default_catchup.set(preset)
