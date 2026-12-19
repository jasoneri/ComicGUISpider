"""qfluentwidgets.qconfig-only persistence for L2D stage and Cut-in settings.

Architecture red line (Digital Mirror L2 / spec §1.1):
- The four visual/stage settings (``stageEnabled``, ``cutinTriggerMode``,
  ``stageFpsCap``, ``reducedMotion``) MUST live exclusively in ``qconfig``
  (``qfluentwidgets.QConfig`` JSON storage under ``qconfig_dir``).
- ZERO fields may be added to ``utils.config.Conf`` or ``conf.yml``.
- Loading ``StageConfig`` uses ``StageConfig.load(path)`` directly rather than
  mutating the global ``qconfig._cfg`` singleton so ``cgs_cfg`` and
  ``GUI.core.theme.theme_mgr`` keep their existing binding intact.
"""

from __future__ import annotations

import json
from pathlib import Path

from loguru import logger
from qfluentwidgets import (
    BoolValidator,
    ConfigItem,
    OptionsConfigItem,
    OptionsValidator,
    QConfig,
    RangeConfigItem,
    RangeValidator,
    qconfig,
)

from utils.config import qconfig_dir

STAGE_CONFIG_GROUP = "L2dStage"
STAGE_CONFIG_FILENAME = "l2d_stage.json"

STAGE_SETTING_KEYS: tuple[str, ...] = (
    "stageEnabled",
    "cutinTriggerMode",
    "stageFpsCap",
    "reducedMotion",
)

VALID_CUTIN_TRIGGER_MODES: tuple[str, ...] = (
    "all",
    "victory_only",
    "manual",
    "off",
)

DEFAULT_STAGE_ENABLED = True
DEFAULT_CUTIN_TRIGGER_MODE = "all"
DEFAULT_STAGE_FPS_CAP = 60
MIN_STAGE_FPS_CAP = 15
MAX_STAGE_FPS_CAP = 120
DEFAULT_REDUCED_MOTION = False


def default_stage_qconfig_path() -> Path:
    """Return the default qconfig JSON path for L2D stage settings."""
    return qconfig_dir.joinpath(STAGE_CONFIG_FILENAME)


def _build_stage_config_items() -> dict[str, ConfigItem]:
    return {
        "stageEnabled": ConfigItem(
            STAGE_CONFIG_GROUP,
            "StageEnabled",
            DEFAULT_STAGE_ENABLED,
            BoolValidator(),
            restart=False,
        ),
        "cutinTriggerMode": OptionsConfigItem(
            STAGE_CONFIG_GROUP,
            "CutinTriggerMode",
            DEFAULT_CUTIN_TRIGGER_MODE,
            OptionsValidator(list(VALID_CUTIN_TRIGGER_MODES)),
            restart=False,
        ),
        "stageFpsCap": RangeConfigItem(
            STAGE_CONFIG_GROUP,
            "StageFpsCap",
            DEFAULT_STAGE_FPS_CAP,
            RangeValidator(MIN_STAGE_FPS_CAP, MAX_STAGE_FPS_CAP),
            restart=False,
        ),
        "reducedMotion": ConfigItem(
            STAGE_CONFIG_GROUP,
            "ReducedMotion",
            DEFAULT_REDUCED_MOTION,
            BoolValidator(),
            restart=False,
        ),
    }


class StageConfig(QConfig):
    """QFluentWidgets ``QConfig`` container for the four L2D/Cut-in settings."""

    stageEnabled = ConfigItem(
        STAGE_CONFIG_GROUP,
        "StageEnabled",
        DEFAULT_STAGE_ENABLED,
        BoolValidator(),
        restart=False,
    )
    cutinTriggerMode = OptionsConfigItem(
        STAGE_CONFIG_GROUP,
        "CutinTriggerMode",
        DEFAULT_CUTIN_TRIGGER_MODE,
        OptionsValidator(list(VALID_CUTIN_TRIGGER_MODES)),
        restart=False,
    )
    stageFpsCap = RangeConfigItem(
        STAGE_CONFIG_GROUP,
        "StageFpsCap",
        DEFAULT_STAGE_FPS_CAP,
        RangeValidator(MIN_STAGE_FPS_CAP, MAX_STAGE_FPS_CAP),
        restart=False,
    )
    reducedMotion = ConfigItem(
        STAGE_CONFIG_GROUP,
        "ReducedMotion",
        DEFAULT_REDUCED_MOTION,
        BoolValidator(),
        restart=False,
    )

    def _stage_items(self) -> list[ConfigItem]:
        return [
            item
            for name in STAGE_SETTING_KEYS
            if isinstance((item := getattr(self._cfg.__class__, name, None)), ConfigItem)
        ]

    def toDict(self, serialize: bool = True):
        """Serialize ONLY L2dStage items so QFluentWidgets theme/font globals are never written."""
        items: dict[str, dict[str, object]] = {}
        for item in self._stage_items():
            value = item.serialize() if serialize else item.value
            if not items.get(item.group):
                items[item.group] = {} if item.name else value
            if item.name:
                items[item.group][item.name] = value
        return items

    def load(self, file=None, config=None):
        """Load ONLY L2dStage items without touching shared QConfig.themeMode/themeColor globals."""
        if isinstance(config, QConfig):
            self._cfg = config
        if isinstance(file, (str, Path)):
            self._cfg.file = Path(file)

        cfg: dict = {}
        target = Path(self._cfg.file)
        if target.is_file():
            try:
                raw = json.loads(target.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    cfg = raw
            except (OSError, ValueError) as exc:
                logger.warning(f"[stage_settings] failed to read {target}: {exc}")

        items = {item.key: item for item in self._stage_items()}
        for k, v in cfg.items():
            if not isinstance(v, dict) and k in items:
                items[k].deserializeFrom(v)
            elif isinstance(v, dict):
                for sub_k, sub_v in v.items():
                    full_key = f"{k}.{sub_k}"
                    if full_key in items:
                        items[full_key].deserializeFrom(sub_v)


def create_stage_config(
    config_path: Path | str | None = None,
    *,
    isolated: bool = False,
) -> StageConfig:
    """Create and load a ``StageConfig`` backed by ``qfluentwidgets.QConfig``.

    Setting ``isolated=True`` allocates fresh ``ConfigItem`` descriptors on a
    dedicated ``StageConfig`` subclass so independent callers/tests never share
    class-level ``ConfigItem`` state.
    """
    cfg_cls = (
        type("_IsolatedStageConfig", (StageConfig,), _build_stage_config_items())
        if isolated
        else StageConfig
    )
    cfg = cfg_cls()
    target = Path(config_path) if config_path is not None else default_stage_qconfig_path()
    cfg.load(target)
    return cfg


class StageSettings:
    """High-level facade over ``StageConfig`` using ``qconfig`` persistence only."""

    def __init__(
        self,
        config: StageConfig | None = None,
        *,
        config_path: Path | str | None = None,
        isolated: bool = False,
    ):
        if config is not None:
            self._cfg = config
        else:
            self._cfg = create_stage_config(
                config_path=config_path,
                isolated=isolated or (config_path is not None),
            )

    @property
    def config(self) -> StageConfig:
        return self._cfg

    @property
    def file(self) -> Path:
        return Path(self._cfg.file)

    @property
    def stage_enabled(self) -> bool:
        return bool(qconfig.get(self._cfg.stageEnabled))

    @property
    def stageEnabled(self) -> bool:
        return self.stage_enabled

    def set_stage_enabled(self, enabled: bool, *, save: bool = True) -> bool:
        value = bool(enabled)
        self._cfg.set(self._cfg.stageEnabled, value, save=save)
        return self.stage_enabled

    @property
    def cutin_trigger_mode(self) -> str:
        return str(qconfig.get(self._cfg.cutinTriggerMode))

    @property
    def cutinTriggerMode(self) -> str:
        return self.cutin_trigger_mode

    def set_cutin_trigger_mode(self, mode: str, *, save: bool = True) -> str:
        normalized = str(mode or "").strip().casefold()
        if normalized not in VALID_CUTIN_TRIGGER_MODES:
            raise ValueError(
                f"Unsupported cutinTriggerMode {mode!r}; expected one of {VALID_CUTIN_TRIGGER_MODES}"
            )
        self._cfg.set(self._cfg.cutinTriggerMode, normalized, save=save)
        return self.cutin_trigger_mode

    @property
    def stage_fps_cap(self) -> int:
        return int(qconfig.get(self._cfg.stageFpsCap))

    @property
    def stageFpsCap(self) -> int:
        return self.stage_fps_cap

    def set_stage_fps_cap(self, fps_cap: int, *, save: bool = True) -> int:
        self._cfg.set(self._cfg.stageFpsCap, int(fps_cap), save=save)
        return self.stage_fps_cap

    @property
    def reduced_motion(self) -> bool:
        return bool(qconfig.get(self._cfg.reducedMotion))

    @property
    def reducedMotion(self) -> bool:
        return self.reduced_motion

    def set_reduced_motion(self, reduced: bool, *, save: bool = True) -> bool:
        value = bool(reduced)
        self._cfg.set(self._cfg.reducedMotion, value, save=save)
        return self.reduced_motion

    def should_enable_live_stage(self) -> bool:
        """Return True only when live WebGL stage is enabled and reducedMotion is off."""
        return self.stage_enabled and not self.reduced_motion

    def should_enable_cutin(self) -> bool:
        """Return True when Cut-in overlay playback is permitted."""
        return (
            self.stage_enabled
            and not self.reduced_motion
            and self.cutin_trigger_mode != "off"
        )

    def snapshot(self) -> dict[str, bool | int | str]:
        return {
            "stageEnabled": self.stage_enabled,
            "cutinTriggerMode": self.cutin_trigger_mode,
            "stageFpsCap": self.stage_fps_cap,
            "reducedMotion": self.reduced_motion,
        }

    def save(self) -> None:
        self._cfg.save()

    def reload(self, config_path: Path | str | None = None) -> None:
        target = Path(config_path) if config_path is not None else self._cfg.file
        self._cfg.load(target)


def load_stage_settings(
    config_path: Path | str | None = None,
    *,
    isolated: bool = True,
) -> StageSettings:
    """Load a ``StageSettings`` instance from *config_path* (or default qconfig path)."""
    return StageSettings(config_path=config_path, isolated=isolated)


stage_cfg = create_stage_config()
stage_settings = StageSettings(stage_cfg)
