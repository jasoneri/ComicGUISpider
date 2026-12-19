"""Stdlib-only 2D rigid-bone FK kinematics, tier resolution, and state machine protocol.

Shared single source of truth between:
- ``slice_and_rig.py`` (produces ``protocol/rig_manifest.json``)
- ``web_tuner.py`` (HTML5 Canvas2D ``ctx.setTransform(a, b, c, d, tx, ty)``)
- ``desktop_pet.py`` (PySide6 ``QTransform(a, b, c, d, tx, ty)``)
- ``validate_manifest.py`` (deterministic CI/local gate)

Affine 2D Transform Convention
------------------------------
Every transform is a 6-tuple ``(a, b, c, d, tx, ty)`` mapping local pixel
coordinates ``(u, v)`` to world coordinates ``(X, Y)``::

    X = a * u + c * v + tx
    Y = b * u + d * v + ty

This matches BOTH:
- HTML5 Canvas2D: ``ctx.setTransform(a, b, c, d, tx, ty)``
- PySide6 Qt:     ``QTransform(a, b, c, d, tx, ty)``

Rigid Bone Chain + Per-Node Sprite Scale + Tier Compensation
------------------------------------------------------------
For each node::

    comp_x = base_w / actual_w,  comp_y = base_h / actual_h
    M_joint(node) = M_joint(parent) * T(x + anim_dx, y + anim_dy) * R(rotation + anim_rot)
    M_draw(node)  = M_joint(node) * S(scale_x * anim_sx * comp_x, scale_y * anim_sy * comp_y)
                    * T(-actual_pivot_x, -actual_pivot_y)
"""

from __future__ import annotations

import copy
import json
import math
import os
import struct
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping

Affine2D = tuple[float, float, float, float, float, float]

AFFINE_IDENTITY: Affine2D = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)

_SINGULAR_EPS = 1e-12
_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"

SCHEMA_VERSION = "1.4.0"

# Shared procedural animation constants (mirrored by web_tuner.py).
ANIMATION_CONSTANTS: dict[str, Any] = {
    "leg_base_hz": 0.65,
    "breath_period_sec": 3.2,
    "torso_bob_px": 2.5,
    "head_breath_deg": 0.8,
    "head_breath_lag": 0.55,
    "forearm_l_breath_deg": 0.7,
    "forearm_l_breath_lag": 0.35,
    "forearm_r_breath_deg": -0.6,
    "forearm_r_breath_lag": 0.45,
    "tail_period_sec": 2.4,
    "tail_primary_deg": 10.5,
    "tail_harmonic_deg": 1.5,
    "tail_harmonic_phase": 0.4,
    "ponytail_sway_deg": 4.5,
    "ponytail_sway_lag": 0.95,
    "side_lock_l_sway_deg": 2.5,
    "side_lock_l_sway_lag": 0.70,
    "side_lock_r_sway_deg": -2.5,
    "side_lock_r_sway_lag": 0.80,
    "back_hair_sway_deg": 1.2,
    "back_hair_sway_lag": 1.15,
    "ear_twitch_period_sec": 5.2,
    "ear_twitch_duration_sec": 0.42,
    "ear_twitch_keyframes_l": [
        [0.00, 0.0],
        [0.08, -8.0],
        [0.18, 2.0],
        [0.29, -6.0],
        [0.42, 0.0],
    ],
    "blink_default_interval_sec": 3.8,
    "blink_close_end_sec": 0.05,
    "blink_closed_end_sec": 0.17,
    "blink_duration_sec": 0.24,
    "blink_slow_mul": 1.8,
    "blink_fast_mul": 0.55,
    "sleep_leg_speed_scale": 0.25,
    "sleep_leg_amp_scale": 0.25,
    "sleep_breath_speed_scale": 0.55,
    "sleep_breath_amp_scale": 0.65,
    "sleep_tail_speed_scale": 0.35,
    "sleep_tail_amp_scale": 0.35,
    "sleep_hair_amp_scale": 0.45,
    "sleep_ear_amp_scale": 0.25,
    "bubble_pulse_amp": 0.12,
    "bubble_pulse_speed_awake": 0.85,
    "bubble_pulse_speed_sleep": 0.55,
}

DEFAULT_MOTION_PROFILE: dict[str, float] = {
    "breath_speed": 1.0,
    "breath_amp": 1.0,
    "ear_twitch_scale": 1.0,
    "tail_speed": 1.0,
    "tail_amp": 1.0,
    "leg_speed_mul": 1.0,
    "leg_amp_mul": 1.0,
    "hair_sway_mul": 1.0,
}

DEFAULT_EXPRESSIONS: dict[str, dict[str, str]] = {
    "sleep_deep": {
        "label": "深度睡眠 (Sleep Deep)",
        "eye_slot": "eye_closed",
        "blush_slot": "blush_normal",
        "mouth_slot": "mouth_cat",
        "fx_slot": "fx_bubble",
    },
    "drowsy_wake": {
        "label": "迷糊苏醒 (Drowsy Wake)",
        "eye_slot": "eye_half",
        "blush_slot": "blush_normal",
        "mouth_slot": "mouth_open_s",
        "fx_slot": "none",
    },
    "idle_calm": {
        "label": "安静待机 (Idle Calm)",
        "eye_slot": "eye_open",
        "blush_slot": "blush_normal",
        "mouth_slot": "mouth_cat",
        "fx_slot": "none",
    },
    "happy_headpat": {
        "label": "摸头开心 (Happy Headpat)",
        "eye_slot": "eye_smile",
        "blush_slot": "blush_shy",
        "mouth_slot": "mouth_fang",
        "fx_slot": "fx_heart",
    },
    "shy_blush": {
        "label": "害羞脸红 (Shy Blush)",
        "eye_slot": "eye_shy",
        "blush_slot": "blush_shy",
        "mouth_slot": "mouth_pout",
        "fx_slot": "fx_sweat",
    },
    "playful_tease": {
        "label": "俏皮吐舌 (Playful Tease)",
        "eye_slot": "eye_smile",
        "blush_slot": "blush_normal",
        "mouth_slot": "mouth_tongue",
        "fx_slot": "fx_heart",
    },
    "working_focus": {
        "label": "专注干活 (Working Focus)",
        "eye_slot": "eye_open",
        "blush_slot": "blush_normal",
        "mouth_slot": "mouth_o",
        "fx_slot": "fx_sweat",
    },
    "error_teary": {
        "label": "委屈哭泣 (Error Teary)",
        "eye_slot": "eye_teary",
        "blush_slot": "blush_shy",
        "mouth_slot": "mouth_pout",
        "fx_slot": "fx_tear",
    },
    "error_gloom": {
        "label": "阴沉低落 (Error Gloom)",
        "eye_slot": "eye_dot",
        "blush_slot": "none",
        "mouth_slot": "mouth_pout",
        "fx_slot": "fx_gloom",
    },
    "annoyed_poke": {
        "label": "被戳生气 (Annoyed Poke)",
        "eye_slot": "eye_half",
        "blush_slot": "blush_shy",
        "mouth_slot": "mouth_fang",
        "fx_slot": "fx_anger",
    },
    "site_pick_r18": {
        "label": "狡黠选站 (Site Pick R18)",
        "eye_slot": "eye_half",
        "blush_slot": "blush_shy",
        "mouth_slot": "mouth_fang",
        "fx_slot": "none",
    },
    "site_pick_normal": {
        "label": "好奇选站 (Site Pick)",
        "eye_slot": "eye_half",
        "blush_slot": "blush_normal",
        "mouth_slot": "mouth_cat",
        "fx_slot": "none",
    },
}

DEFAULT_STATES: dict[str, dict[str, Any]] = {
    "SLEEP": {
        "label": "睡眠 (SLEEP)",
        "default_expression": "sleep_deep",
        "transition_ms": 450,
        "auto_return_to": None,
        "duration_ms": None,
        "blink_mode": "disabled",
        "motion_profile": {
            "breath_speed": 0.55,
            "breath_amp": 0.65,
            "ear_twitch_scale": 0.25,
            "tail_speed": 0.35,
            "tail_amp": 0.35,
            "leg_speed_mul": 0.25,
            "leg_amp_mul": 0.25,
            "hair_sway_mul": 0.45,
        },
        "pose_deltas": {
            "head": {"rot": 3.5, "dy": 2.5},
            "ear_L": {"rot": -7.0},
            "ear_R": {"rot": 7.0},
            "tail": {"rot": -6.0},
            "calf_L": {"rot": -8.0},
        },
    },
    "DROWSY": {
        "label": "迷糊 (DROWSY)",
        "default_expression": "drowsy_wake",
        "transition_ms": 380,
        "auto_return_to": "IDLE",
        "duration_ms": 1800,
        "blink_mode": "slow",
        "motion_profile": {
            "breath_speed": 0.75,
            "breath_amp": 0.85,
            "ear_twitch_scale": 0.6,
            "tail_speed": 0.55,
            "tail_amp": 0.6,
            "leg_speed_mul": 0.45,
            "leg_amp_mul": 0.5,
            "hair_sway_mul": 0.7,
        },
        "pose_deltas": {
            "head": {"rot": -2.5, "dy": 1.0},
            "ear_L": {"rot": -3.0},
            "ear_R": {"rot": 4.5},
            "tail": {"rot": 4.0},
        },
    },
    "IDLE": {
        "label": "待机 (IDLE)",
        "default_expression": "idle_calm",
        "transition_ms": 320,
        "auto_return_to": None,
        "duration_ms": None,
        "blink_mode": "normal",
        "motion_profile": dict(DEFAULT_MOTION_PROFILE),
        "pose_deltas": {},
    },
    "HAPPY": {
        "label": "开心 (HAPPY)",
        "default_expression": "happy_headpat",
        "transition_ms": 240,
        "auto_return_to": "IDLE",
        "duration_ms": 2400,
        "blink_mode": "disabled",
        "motion_profile": {
            "breath_speed": 1.35,
            "breath_amp": 1.25,
            "ear_twitch_scale": 1.6,
            "tail_speed": 1.9,
            "tail_amp": 1.3,
            "leg_speed_mul": 1.85,
            "leg_amp_mul": 1.15,
            "hair_sway_mul": 1.35,
        },
        "pose_deltas": {
            "torso": {"dy": -2.5},
            "head": {"rot": -3.2, "dy": -3.0},
            "ear_L": {"rot": 6.5},
            "ear_R": {"rot": -6.5},
            "tail": {"rot": 10.0},
        },
    },
    "WORKING": {
        "label": "工作 (WORKING)",
        "default_expression": "working_focus",
        "transition_ms": 280,
        "auto_return_to": None,
        "duration_ms": None,
        "blink_mode": "fast",
        "motion_profile": {
            "breath_speed": 1.25,
            "breath_amp": 0.9,
            "ear_twitch_scale": 1.3,
            "tail_speed": 1.4,
            "tail_amp": 0.9,
            "leg_speed_mul": 1.45,
            "leg_amp_mul": 0.85,
            "hair_sway_mul": 1.15,
        },
        "pose_deltas": {
            "head": {"rot": 2.2, "dx": -2.5, "dy": 1.5},
            "ear_L": {"rot": 4.0},
            "ear_R": {"rot": -4.0},
            "tail": {"rot": -3.5},
            "forearm_L": {"rot": -2.0},
            "forearm_R": {"rot": 2.0},
        },
    },
    "ERROR": {
        "label": "异常 (ERROR)",
        "default_expression": "error_teary",
        "transition_ms": 260,
        "auto_return_to": None,
        "duration_ms": None,
        "blink_mode": "slow",
        "motion_profile": {
            "breath_speed": 0.85,
            "breath_amp": 1.15,
            "ear_twitch_scale": 0.35,
            "tail_speed": 0.45,
            "tail_amp": 0.5,
            "leg_speed_mul": 0.35,
            "leg_amp_mul": 0.45,
            "hair_sway_mul": 0.65,
        },
        "pose_deltas": {
            "torso": {"dy": 2.0},
            "head": {"rot": 4.8, "dy": 4.0},
            "ear_L": {"rot": -11.0},
            "ear_R": {"rot": 11.0},
            "tail": {"rot": -12.0},
        },
    },
}

DEFAULT_CGS_EVENT_MAP: dict[str, dict[str, Any]] = {
    "IDLE_TIMEOUT": {
        "state": "SLEEP",
        "expression": "sleep_deep",
        "description": "Idle timeout transitions pet into deep sleep",
    },
    "WAKE_UP": {
        "state": "DROWSY",
        "expression": "drowsy_wake",
        "description": "Wakes pet into drowsy state before returning to idle",
    },
    "HEADPAT": {
        "state": "HAPPY",
        "expression": "happy_headpat",
        "bubble_text": "喵~",
        "description": "Single headpat triggers happy reaction",
    },
    "HEADPAT_COMBO": {
        "state": "HAPPY",
        "expression": "playful_tease",
        "duration_ms": 2600,
        "bubble_text": "喵呜♪",
        "description": "5-tap headpat combo overlays playful tease celebration",
    },
    "BURST_CRAWL_START": {
        "state": "WORKING",
        "expression": "working_focus",
        "description": "Batch crawl started switches pet into working focus",
    },
    "ALL_TASKS_COMPLETE": {
        "state": "HAPPY",
        "expression": "happy_headpat",
        "duration_ms": 2400,
        "bubble_text": "搞定~!",
        "description": "All tasks complete celebrates happily",
    },
    "DOWNLOAD_ERROR": {
        "state": "ERROR",
        "expression": "error_teary",
        "description": "Download error switches pet into teary error state",
    },
    "POKE_ANNOY": {
        "state": "ERROR",
        "expression": "annoyed_poke",
        "duration_ms": 2200,
        "description": "Repeated poke triggers annoyed error expression",
    },
    "SITE_SELECT_R18": {
        "state": "DROWSY",
        "expression": "site_pick_r18",
        "duration_ms": 3400,
        "description": "Selecting an R18 site shows half-lidded shy fang look before returning to idle",
    },
    "SITE_SELECT_NORMAL": {
        "state": "DROWSY",
        "expression": "site_pick_normal",
        "duration_ms": 2400,
        "description": "Selecting a standard site shows curious half-lidded look before returning to idle",
    },
}

DEFAULT_HOT_ZONES: dict[str, list[str]] = {
    "head": [
        "head",
        "bangs",
        "bangs_shadow",
        "ear_L",
        "ear_R",
        "side_lock_L",
        "side_lock_R",
        "back_hair",
        "ponytail",
        "eye_slot",
        "mouth_slot",
        "blush_slot",
    ],
    "legs": [
        "thigh_L",
        "calf_L",
        "thigh_R",
        "calf_R",
        "thigh_L_front",
        "thigh_R_front",
        "knee_crease_L",
        "knee_crease_R",
    ],
    "torso": [
        "torso",
        "collar_front",
        "forearm_L",
        "forearm_R",
        "sleeve_L_front",
        "sleeve_R_front",
        "tail",
    ],
    "skip_hit": ["fx_slot"],
}

DEFAULT_QA_THRESHOLDS: dict[str, Any] = {
    "require_rgba": True,
    "corner_alpha_max": 0,
    "min_opaque_pixels": 1000,
    "max_orphan_sprites": 0,
}


def normalize_slot_value(value: Any, *, default: str = "none") -> str:
    """Normalize empty string / None slot selections to ``'none'``."""
    if value is None:
        return default
    text = str(value).strip()
    if text == "" or text == "none":
        return "none"
    return text


def smoothstep(u: float) -> float:
    """Cubic Hermite smoothstep clamped to ``[0.0, 1.0]``."""
    clamped = max(0.0, min(1.0, float(u)))
    return clamped * clamped * (3.0 - 2.0 * clamped)


_LN2_X4 = 4.0 * math.log(2.0)


def decay_spring_damper_exact(
    offset: float,
    velocity: float,
    halflife_sec: float,
    dt: float,
) -> tuple[float, float]:
    """Exact closed-form critically damped spring decaying ``(offset, velocity)`` to ``(0, 0)``."""
    if dt <= 0.0:
        return float(offset), float(velocity)
    if halflife_sec <= 1e-6:
        return 0.0, 0.0
    y = (_LN2_X4 / float(halflife_sec)) * 0.5
    j0 = float(offset)
    j1 = float(velocity) + j0 * y
    eydt = math.exp(-y * float(dt))
    next_off = eydt * (j0 + j1 * float(dt))
    next_vel = eydt * (float(velocity) - j1 * y * float(dt))
    return next_off, next_vel


def _normalize_tiers(raw_tiers: Any, fallback_sprites_dir: str) -> dict[str, dict[str, Any]]:
    tiers: dict[str, dict[str, Any]] = {}
    if isinstance(raw_tiers, Mapping):
        for tid, cfg in raw_tiers.items():
            if not isinstance(cfg, Mapping):
                continue
            sdir = cfg.get("sprites_dir") or cfg.get("baseDir") or cfg.get("spritesDir")
            if not sdir and isinstance(cfg.get("basePath"), str):
                sdir = cfg["basePath"].lstrip("./")
            if not sdir:
                sdir = fallback_sprites_dir
            ps = cfg.get("pixel_scale", cfg.get("pixelScale", 1.0))
            fb = cfg.get("fallback")
            if fb is None and tid != "local-1k":
                fb = "local-1k" if "local-1k" in raw_tiers else None
            tiers[str(tid)] = {
                "label": str(cfg.get("label") or tid),
                "sprites_dir": str(sdir),
                "pixel_scale": float(ps) if ps is not None else 1.0,
                "fallback": str(fb) if isinstance(fb, str) and fb else None,
            }
    if "local-1k" not in tiers and not tiers:
        tiers["local-1k"] = {
            "label": "Stage 1 · Local 1K (Base Rig)",
            "sprites_dir": fallback_sprites_dir,
            "pixel_scale": 1.0,
            "fallback": None,
        }
        tiers["flow-2k"] = {
            "label": "Stage 2 · Flow 2K (Drop-in)",
            "sprites_dir": "assets/flow-2k",
            "pixel_scale": 2.0,
            "fallback": "local-1k",
        }
        tiers["flow-4k"] = {
            "label": "Stage 3 · Flow 4K (Drop-in)",
            "sprites_dir": "assets/flow-4k",
            "pixel_scale": 4.0,
            "fallback": "flow-2k",
        }
    return tiers


def _normalize_expressions(raw_exprs: Any, slots: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    if not isinstance(raw_exprs, Mapping) or not raw_exprs:
        # Filter defaults safely if a legacy manifest uses a subset of slot options
        out: dict[str, dict[str, Any]] = {}
        for name, preset in DEFAULT_EXPRESSIONS.items():
            entry = copy.deepcopy(preset)
            for skey in ("eye_slot", "blush_slot", "mouth_slot", "fx_slot"):
                opts = slots.get(skey, {}).get("options") if isinstance(slots.get(skey), Mapping) else None
                if isinstance(opts, list) and opts and entry[skey] not in opts:
                    entry[skey] = str(slots[skey].get("default", opts[0]))
            out[name] = entry
        return out

    normalized: dict[str, dict[str, Any]] = {}
    for name, cfg in raw_exprs.items():
        if not isinstance(cfg, Mapping):
            continue
        item = dict(cfg)
        for skey in ("eye_slot", "blush_slot", "mouth_slot", "fx_slot"):
            if skey in item:
                item[skey] = normalize_slot_value(item[skey])
        item.setdefault("label", str(name))
        normalized[str(name)] = item
    return normalized


def _normalize_states(raw_states: Any) -> dict[str, dict[str, Any]]:
    if not isinstance(raw_states, Mapping) or not raw_states:
        return copy.deepcopy(DEFAULT_STATES)

    normalized: dict[str, dict[str, Any]] = {}
    for sname, cfg in raw_states.items():
        if not isinstance(cfg, Mapping):
            continue
        fallback_state = DEFAULT_STATES.get(str(sname), DEFAULT_STATES["IDLE"])
        raw_mp = cfg.get("motion_profile")
        mp = dict(DEFAULT_MOTION_PROFILE)
        if isinstance(raw_mp, Mapping):
            for k, v in raw_mp.items():
                if v is not None:
                    mp[str(k)] = float(v)
        # Keep backward-compatible derived scales if only core 6 keys were specified
        if isinstance(raw_mp, Mapping):
            if "leg_amp_mul" not in raw_mp and "leg_speed_mul" in raw_mp and float(raw_mp["leg_speed_mul"]) <= 0.3:
                mp["leg_amp_mul"] = float(raw_mp["leg_speed_mul"])
            if "tail_amp" not in raw_mp and "tail_speed" in raw_mp and float(raw_mp["tail_speed"]) <= 0.4:
                mp["tail_amp"] = float(raw_mp["tail_speed"])

        pose_deltas: dict[str, dict[str, float]] = {}
        raw_pd = cfg.get("pose_deltas")
        if isinstance(raw_pd, Mapping):
            for nid, dmap in raw_pd.items():
                if isinstance(dmap, Mapping):
                    pose_deltas[str(nid)] = {
                        str(dk): float(dv)
                        for dk, dv in dmap.items()
                        if dv is not None
                    }

        normalized[str(sname)] = {
            "label": str(cfg.get("label") or sname),
            "default_expression": str(
                cfg.get("default_expression") or fallback_state["default_expression"]
            ),
            "transition_ms": float(cfg.get("transition_ms", fallback_state["transition_ms"])),
            "auto_return_to": cfg.get("auto_return_to"),
            "duration_ms": (
                float(cfg["duration_ms"]) if cfg.get("duration_ms") is not None else None
            ),
            "blink_mode": str(cfg.get("blink_mode", "normal")),
            "motion_profile": mp,
            "pose_deltas": pose_deltas,
        }
    return normalized


def _normalize_event_map(raw_map: Any) -> dict[str, dict[str, Any]]:
    if not isinstance(raw_map, Mapping) or not raw_map:
        return copy.deepcopy(DEFAULT_CGS_EVENT_MAP)
    out: dict[str, dict[str, Any]] = {}
    for ev_name, cfg in raw_map.items():
        if isinstance(cfg, str):
            out[str(ev_name)] = {"state": cfg}
        elif isinstance(cfg, Mapping):
            entry = dict(cfg)
            if "state" in entry and entry["state"] is not None:
                entry["state"] = str(entry["state"])
            if "expression" in entry and entry["expression"] is not None:
                entry["expression"] = str(entry["expression"])
            out[str(ev_name)] = entry
    return out


def _normalize_hot_zones(raw_zones: Any) -> dict[str, list[str]]:
    if not isinstance(raw_zones, Mapping) or not raw_zones:
        return copy.deepcopy(DEFAULT_HOT_ZONES)
    out: dict[str, list[str]] = {}
    for zname, zval in raw_zones.items():
        if isinstance(zval, list):
            out[str(zname)] = [str(x) for x in zval]
        elif isinstance(zval, Mapping) and isinstance(zval.get("nodes"), list):
            out[str(zname)] = [str(x) for x in zval["nodes"]]
    for req in ("head", "legs", "torso", "skip_hit"):
        out.setdefault(req, list(DEFAULT_HOT_ZONES[req]))
    return out


def _normalize_qa_thresholds(data: Mapping[str, Any]) -> dict[str, Any]:
    raw = data.get("qa_thresholds")
    if raw is None:
        raw = data.get("qaThresholds")
    if not isinstance(raw, Mapping):
        return copy.deepcopy(DEFAULT_QA_THRESHOLDS)
    out = copy.deepcopy(DEFAULT_QA_THRESHOLDS)
    key_map = {
        "requireRgba": "require_rgba",
        "cornerAlphaMax": "corner_alpha_max",
        "minOpaquePixels": "min_opaque_pixels",
        "maxOrphanSprites": "max_orphan_sprites",
    }
    for k, v in raw.items():
        mapped = key_map.get(str(k), str(k))
        out[mapped] = v
    return out


def normalize_manifest(manifest: Mapping[str, Any]) -> dict[str, Any]:
    """Normalize any v1.2/v1.3/v1.4/camelCase manifest into a complete v1.4-compatible dict.

    Never mutates ``manifest`` in place. Missing fields in legacy manifests are
    populated with sensible defaults so downstream engines operate uniformly.
    """
    if not isinstance(manifest, Mapping) or not isinstance(manifest.get("nodes"), list):
        raise ValueError("Invalid rig manifest: must be a mapping with a 'nodes' list")

    data = copy.deepcopy(dict(manifest))
    if "version" not in data and "schemaVersion" in data:
        data["version"] = str(data["schemaVersion"])
    elif "version" not in data:
        data["version"] = SCHEMA_VERSION

    sprites_dir = str(data.get("sprites_dir") or "assets/sprites")
    data["sprites_dir"] = sprites_dir

    tiers = _normalize_tiers(data.get("tiers"), sprites_dir)
    data["tiers"] = tiers

    active_tier = data.get("active_tier")
    if not active_tier and "activeTier" in data:
        active_tier = data["activeTier"]
    if not isinstance(active_tier, str) or active_tier not in tiers:
        active_tier = "local-1k" if "local-1k" in tiers else next(iter(tiers))
    data["active_tier"] = active_tier

    slots = data.get("slots") if isinstance(data.get("slots"), Mapping) else {}
    data["slots"] = copy.deepcopy(dict(slots))
    data["expressions"] = _normalize_expressions(data.get("expressions"), data["slots"])
    data["states"] = _normalize_states(data.get("states"))
    data["cgs_event_map"] = _normalize_event_map(data.get("cgs_event_map"))
    data["hot_zones"] = _normalize_hot_zones(data.get("hot_zones"))
    data["qa_thresholds"] = _normalize_qa_thresholds(data)
    return data


# ---------------------------------------------------------------------------
# 2D Affine Math Primitives
# ---------------------------------------------------------------------------


def translate_affine(tx: float, ty: float) -> Affine2D:
    """Return translation matrix ``T(tx, ty)``."""
    return (1.0, 0.0, 0.0, 1.0, float(tx), float(ty))


def scale_affine(sx: float, sy: float) -> Affine2D:
    """Return scale matrix ``S(sx, sy)``."""
    return (float(sx), 0.0, 0.0, float(sy), 0.0, 0.0)


def rotate_affine(deg: float) -> Affine2D:
    """Return clockwise rotation matrix ``R(deg)`` in screen-down Y coordinates."""
    rad = math.radians(deg)
    cs = math.cos(rad)
    sn = math.sin(rad)
    return (cs, sn, -sn, cs, 0.0, 0.0)


def mul_affine(m1: Affine2D, m2: Affine2D) -> Affine2D:
    """Return matrix product ``M1 * M2`` (applies ``m2`` then ``m1``)."""
    a1, b1, c1, d1, tx1, ty1 = m1
    a2, b2, c2, d2, tx2, ty2 = m2
    return (
        a1 * a2 + c1 * b2,
        b1 * a2 + d1 * b2,
        a1 * c2 + c1 * d2,
        b1 * c2 + d1 * d2,
        a1 * tx2 + c1 * ty2 + tx1,
        b1 * tx2 + d1 * ty2 + ty1,
    )


def transform_point(m: Affine2D, u: float, v: float) -> tuple[float, float]:
    """Map local point ``(u, v)`` through affine transform ``m``."""
    a, b, c, d, tx, ty = m
    return (a * u + c * v + tx, b * u + d * v + ty)


def invert_affine(m: Affine2D) -> Affine2D | None:
    """Return the inverse of ``m``, or ``None`` if singular (``|det| < 1e-12``)."""
    a, b, c, d, tx, ty = m
    det = a * d - b * c
    if abs(det) < _SINGULAR_EPS:
        return None
    inv_det = 1.0 / det
    ia = d * inv_det
    ib = -b * inv_det
    ic = -c * inv_det
    id_ = a * inv_det
    itx = -(ia * tx + ic * ty)
    ity = -(ib * tx + id_ * ty)
    return (ia, ib, ic, id_, itx, ity)


# ---------------------------------------------------------------------------
# Manifest I/O, Tier Asset Resolution & PNG Header Helpers (stdlib-only)
# ---------------------------------------------------------------------------


def load_manifest(path: str | Path) -> dict[str, Any]:
    """Load and return a rig manifest dict from JSON file ``path``.

    Supports ``schemaVersion`` -> ``version`` and ``activeTier`` -> ``active_tier``
    camelCase aliases while preserving exact roundtrip equality for clean manifests.
    """
    target = Path(path)
    with target.open("r", encoding="utf-8") as fh:
        data = json.load(fh)
    if not isinstance(data, dict) or not isinstance(data.get("nodes"), list):
        raise ValueError(f"Invalid rig manifest format in {target}: missing 'nodes' list")
    if "version" not in data and "schemaVersion" in data:
        data["version"] = str(data["schemaVersion"])
    if "active_tier" not in data and "activeTier" in data:
        data["active_tier"] = str(data["activeTier"])
    return data


def save_manifest(manifest: Mapping[str, Any], path: str | Path) -> Path:
    """Atomically write ``manifest`` as formatted UTF-8 JSON to ``path``."""
    if not isinstance(manifest, Mapping) or not isinstance(manifest.get("nodes"), list):
        raise ValueError("Invalid rig manifest: must be a mapping with a 'nodes' list")
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(manifest, ensure_ascii=False, indent=2) + "\n"

    fd, tmp_name = tempfile.mkstemp(
        dir=str(target.parent),
        prefix=f".{target.name}.",
        suffix=".tmp",
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, target)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise
    return target


def read_png_size(path: str | Path) -> tuple[int, int]:
    """Read ``(width, height)`` from a PNG file header using stdlib only."""
    with Path(path).open("rb") as fh:
        header = fh.read(24)
    if len(header) < 24 or header[:8] != _PNG_SIGNATURE or header[12:16] != b"IHDR":
        raise ValueError(f"Not a valid PNG file: {path}")
    width, height = struct.unpack(">II", header[16:24])
    return (int(width), int(height))


def scan_sprite_sizes(sprites_dir: str | Path) -> dict[str, tuple[int, int]]:
    """Scan all ``*.png`` files in ``sprites_dir`` and map stem -> ``(w, h)``."""
    directory = Path(sprites_dir)
    sizes: dict[str, tuple[int, int]] = {}
    if not directory.is_dir():
        return sizes
    for png_path in sorted(directory.glob("*.png")):
        sizes[png_path.stem] = read_png_size(png_path)
    return sizes


def export_js_constants() -> dict[str, Any]:
    """Return a deep copy of procedural animation constants for JS parity."""
    return copy.deepcopy(ANIMATION_CONSTANTS)


@dataclass(frozen=True)
class TierResolution:
    """Resolved sprite file paths and base/actual pixel sizes for a manifest tier."""

    active_tier: str
    base_tier: str
    fallback_chain: tuple[str, ...]
    tier_dirs: dict[str, Path]
    sprite_paths: dict[str, Path]
    sprite_sizes: dict[str, tuple[int, int]]
    base_sprite_sizes: dict[str, tuple[int, int]]
    sprite_tiers: dict[str, str]
    fallback_count: int


def _resolve_relative_dir(path_str: str | Path, search_roots: list[Path]) -> Path:
    candidate = Path(path_str)
    if candidate.is_absolute():
        return candidate
    for root in search_roots:
        resolved = root / candidate
        if resolved.is_dir():
            return resolved
    return search_roots[0] / candidate if search_roots else candidate


def get_tier_fallback_chain(
    tiers: Mapping[str, Mapping[str, Any]],
    active_tier: str,
) -> list[str]:
    """Return ordered tier lookup chain starting at ``active_tier`` with cycle guard."""
    chain: list[str] = []
    seen: set[str] = set()
    cur: str | None = active_tier if active_tier in tiers else None
    while cur is not None and cur not in seen:
        seen.add(cur)
        chain.append(cur)
        fb = tiers[cur].get("fallback")
        cur = str(fb) if isinstance(fb, str) and fb in tiers else None
    if "local-1k" in tiers and "local-1k" not in seen:
        chain.append("local-1k")
    if not chain and tiers:
        chain.append(next(iter(tiers)))
    return chain


def resolve_manifest_atlas_spec(manifest: Mapping[str, Any]) -> dict[str, Any] | None:
    """Normalize ``manifest['atlas']`` metadata if present and containing non-empty rects."""
    raw = manifest.get("atlas")
    if not isinstance(raw, Mapping):
        return None
    raw_rects = raw.get("rects")
    if not isinstance(raw_rects, Mapping) or not raw_rects:
        return None
    asset_name = str(raw.get("asset_name") or "").strip()
    if not asset_name:
        return None
    rects: dict[str, tuple[int, int, int, int]] = {}
    for sp, rect in raw_rects.items():
        if isinstance(rect, (list, tuple)) and len(rect) >= 4:
            x, y, w, h = int(rect[0]), int(rect[1]), int(rect[2]), int(rect[3])
            if w > 0 and h > 0:
                rects[str(sp)] = (x, y, w, h)
    if not rects:
        return None
    return {
        "asset_name": asset_name,
        "release_tag": str(raw.get("release_tag") or "preset").strip(),
        "sha256": str(raw.get("sha256") or "").strip().lower(),
        "size_bytes": int(raw.get("size_bytes") or 0),
        "width": int(raw.get("width") or 0),
        "height": int(raw.get("height") or 0),
        "rects": rects,
    }


def collect_required_sprite_names(manifest: Mapping[str, Any]) -> list[str]:
    """Collect all unique sprite names referenced by ``nodes`` and ``slots``."""
    names: set[str] = set()
    for node in manifest.get("nodes") or []:
        if isinstance(node, Mapping):
            sp = node.get("sprite")
            if isinstance(sp, str) and sp and sp != "none":
                names.add(sp)
    slots = manifest.get("slots") or {}
    if isinstance(slots, Mapping):
        for cfg in slots.values():
            if not isinstance(cfg, Mapping):
                continue
            default_sp = cfg.get("default")
            if isinstance(default_sp, str) and default_sp and default_sp != "none":
                names.add(default_sp)
            for opt in cfg.get("options") or []:
                if isinstance(opt, str) and opt and opt != "none":
                    names.add(opt)
    return sorted(names)


def resolve_tier_assets(
    manifest: Mapping[str, Any],
    manifest_path: str | Path | None = None,
    *,
    tier: str | None = None,
    base_dir: str | Path | None = None,
) -> TierResolution:
    """Resolve sprite PNGs for ``tier`` (or ``manifest['active_tier']``) with automatic fallback.

    Scans ``local-1k`` (or terminal fallback tier) to build ``base_sprite_sizes``
    so high-resolution ``flow-2k`` / ``flow-4k`` replacements automatically receive
    exact ``base_sprite_size / actual_sprite_size`` draw compensation.
    """
    norm = normalize_manifest(manifest)
    tiers = norm["tiers"]
    chosen_tier = tier if tier is not None else norm["active_tier"]
    if chosen_tier not in tiers:
        raise ValueError(f"Unknown tier {chosen_tier!r}; available: {sorted(tiers)}")

    search_roots: list[Path] = []
    if base_dir is not None:
        search_roots.append(Path(base_dir))
    if manifest_path is not None:
        mp = Path(manifest_path).resolve()
        if mp.parent.parent not in search_roots:
            search_roots.append(mp.parent.parent)
        if mp.parent not in search_roots:
            search_roots.append(mp.parent)
    if not search_roots:
        module_root = Path(__file__).resolve().parent.parent
        search_roots.append(module_root)

    chain = get_tier_fallback_chain(tiers, chosen_tier)
    base_tier = "local-1k" if "local-1k" in tiers else chain[-1]

    tier_dirs: dict[str, Path] = {}
    tier_scans: dict[str, dict[str, tuple[int, int]]] = {}
    for tid in set(chain) | {base_tier}:
        tdir = _resolve_relative_dir(tiers[tid]["sprites_dir"], search_roots)
        tier_dirs[tid] = tdir
        tier_scans[tid] = scan_sprite_sizes(tdir)

    atlas_spec = resolve_manifest_atlas_spec(norm)
    atlas_sizes: dict[str, tuple[int, int]] = (
        {sp: (rect[2], rect[3]) for sp, rect in atlas_spec["rects"].items()}
        if atlas_spec is not None
        else {}
    )

    base_sprite_sizes: dict[str, tuple[int, int]] = dict(tier_scans.get(base_tier, {}))
    if not base_sprite_sizes and atlas_sizes:
        base_sprite_sizes.update(atlas_sizes)
    # Ensure nodes missing from base_tier directory still fall back to node sprite_size
    for node in norm["nodes"]:
        sp = node.get("sprite")
        if isinstance(sp, str) and sp and sp != "none" and sp not in base_sprite_sizes:
            raw_sz = node.get("base_sprite_size") or node.get("sprite_size")
            if isinstance(raw_sz, (list, tuple)) and len(raw_sz) == 2 and raw_sz[0] and raw_sz[1]:
                base_sprite_sizes[sp] = (int(raw_sz[0]), int(raw_sz[1]))

    all_names: set[str] = set(collect_required_sprite_names(norm))
    for scan in tier_scans.values():
        all_names.update(scan.keys())
    all_names.update(atlas_sizes.keys())

    sprite_paths: dict[str, Path] = {}
    sprite_sizes: dict[str, tuple[int, int]] = {}
    sprite_tiers: dict[str, str] = {}
    fallback_count = 0

    for name in sorted(all_names):
        found = False
        for tid in chain:
            if name in tier_scans.get(tid, {}):
                png_path = tier_dirs[tid] / f"{name}.png"
                sprite_paths[name] = png_path
                sprite_sizes[name] = tier_scans[tid][name]
                sprite_tiers[name] = tid
                if tid != chosen_tier:
                    fallback_count += 1
                found = True
                break
        if not found and name in atlas_sizes:
            sprite_sizes[name] = atlas_sizes[name]
            sprite_tiers[name] = chosen_tier

    return TierResolution(
        active_tier=chosen_tier,
        base_tier=base_tier,
        fallback_chain=tuple(chain),
        tier_dirs=tier_dirs,
        sprite_paths=sprite_paths,
        sprite_sizes=sprite_sizes,
        base_sprite_sizes=base_sprite_sizes,
        sprite_tiers=sprite_tiers,
        fallback_count=fallback_count,
    )


# ---------------------------------------------------------------------------
# Procedural Animation Primitives
# ---------------------------------------------------------------------------


def eval_leg_ease(phase_rad: float) -> float:
    """Smooth cosine + cubic smoothstep wave strictly in ``[0.0, 1.0]``.

    Satisfies ``eval_leg_ease(p) + eval_leg_ease(p + pi) == 1.0`` identically.
    """
    u = 0.5 * (1.0 - math.cos(phase_rad))
    if u <= 0.0:
        return 0.0
    if u >= 1.0:
        return 1.0
    return u * u * (3.0 - 2.0 * u)


def compute_ear_twitch_deg(
    t: float,
    *,
    sleep_mode: bool = False,
    ear_twitch_scale: float | None = None,
) -> tuple[float, float]:
    """Return ``(ear_L_deg, ear_R_deg)`` for the intermittent double ear twitch.

    Triggers every ``5.2s`` (for ``t >= 5.2``) over a ``0.42s`` double-flick window
    and is strictly ``(0.0, 0.0)`` outside the window.
    """
    period = ANIMATION_CONSTANTS["ear_twitch_period_sec"]
    duration = ANIMATION_CONSTANTS["ear_twitch_duration_sec"]
    if t < period:
        return (0.0, 0.0)
    tau = math.fmod(t, period)
    if tau < 0.0 or tau >= duration:
        return (0.0, 0.0)

    keyframes: list[list[float]] = ANIMATION_CONSTANTS["ear_twitch_keyframes_l"]
    deg_l = 0.0
    for idx in range(len(keyframes) - 1):
        t0, v0 = keyframes[idx]
        t1, v1 = keyframes[idx + 1]
        if t0 <= tau <= t1:
            span = t1 - t0
            s = (tau - t0) / span if span > 0.0 else 1.0
            smooth = 0.5 * (1.0 - math.cos(math.pi * s))
            deg_l = v0 + (v1 - v0) * smooth
            break

    if ear_twitch_scale is not None:
        amp = float(ear_twitch_scale)
    else:
        amp = ANIMATION_CONSTANTS["sleep_ear_amp_scale"] if sleep_mode else 1.0
    deg_l *= amp
    return (deg_l, -deg_l)


def compute_blink_eye(
    t: float,
    requested_eye: str,
    *,
    blink_interval_sec: float | None = None,
    auto_blink: bool = True,
    sleep_mode: bool = False,
    animate: bool = True,
    blink_mode: str = "normal",
) -> str:
    """Resolve effective eye sprite after sleep-mode, blink_mode, and auto-blink chain."""
    if sleep_mode:
        return "eye_closed"
    if blink_mode == "disabled" or not animate or not auto_blink or requested_eye != "eye_open":
        return requested_eye

    base_interval = (
        float(blink_interval_sec)
        if blink_interval_sec is not None
        else float(ANIMATION_CONSTANTS["blink_default_interval_sec"])
    )
    if blink_mode == "slow":
        interval = base_interval * float(ANIMATION_CONSTANTS["blink_slow_mul"])
    elif blink_mode == "fast":
        interval = base_interval * float(ANIMATION_CONSTANTS["blink_fast_mul"])
    else:
        interval = base_interval

    if interval <= 0.0 or t < interval:
        return requested_eye

    tau = math.fmod(t, interval)
    if tau < 0.0 or tau >= ANIMATION_CONSTANTS["blink_duration_sec"]:
        return "eye_open"
    if tau < ANIMATION_CONSTANTS["blink_close_end_sec"]:
        return "eye_half"
    if tau < ANIMATION_CONSTANTS["blink_closed_end_sec"]:
        return "eye_closed"
    return "eye_half"


# ---------------------------------------------------------------------------
# Evaluated Layer & Rig Animator
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class EvaluatedLayer:
    """Single renderable layer evaluated at a point in time."""

    id: str
    parent: str | None
    sprite: str
    slot: str | None
    z: float
    transform: Affine2D
    joint_transform: Affine2D
    joint_world: tuple[float, float]
    sprite_size: tuple[int, int]
    visible: bool
    opacity: float = 1.0
    split_x: float = 0.0
    split_spacing_x: float = 0.0


def iter_split_sample_u(
    u: float,
    sw: int,
    split_x: float = 0.0,
    split_spacing_x: float = 0.0,
) -> tuple[float, ...]:
    """Map local layer X ``u`` back to source sprite X coords for split-half sprites."""
    if split_x <= 0.0 or split_x >= sw or abs(split_spacing_x) <= 1e-4:
        return (u,) if 0.0 <= u < sw else ()
    half = 0.5 * split_spacing_x
    cands: list[float] = []
    # Right half draws on top if spacing < 0 pulls margins together.
    u_right = u - half
    if split_x <= u_right < sw:
        cands.append(u_right)
    u_left = u + half
    if 0.0 <= u_left < split_x:
        cands.append(u_left)
    return tuple(cands)


def hit_test_layers(
    layers: list[EvaluatedLayer],
    world_x: float,
    world_y: float,
    alpha_check: Callable[[str, int, int], bool] | None = None,
) -> EvaluatedLayer | None:
    """Return topmost layer containing ``(world_x, world_y)``, or ``None``.

    Iterates ``layers`` in reverse draw order (highest ``z`` first), maps the
    world point into each layer's local sprite pixel coordinates via
    :func:`invert_affine`, checks bounds (respecting optional bilateral
    ``split_x`` / ``split_spacing_x`` offsets), and optionally verifies opacity
    via ``alpha_check(sprite_name, u_int, v_int)``.
    """
    for layer in reversed(layers):
        if not layer.visible or layer.opacity <= 0.0:
            continue
        sw, sh = layer.sprite_size
        if sw <= 0 or sh <= 0:
            continue
        inv = invert_affine(layer.transform)
        if inv is None:
            continue
        u, v = transform_point(inv, world_x, world_y)
        if not (0.0 <= v < sh):
            continue
        for u_src in iter_split_sample_u(u, sw, layer.split_x, layer.split_spacing_x):
            if alpha_check is None or alpha_check(layer.sprite, int(u_src), int(v)):
                return layer
    return None


class RigAnimator:
    """Evaluates a 2D rig manifest with rigid-bone FK, tier compensation, and state transitions."""

    def __init__(
        self,
        manifest: Mapping[str, Any],
        sprite_sizes: Mapping[str, tuple[int, int]] | None = None,
        *,
        base_sprite_sizes: Mapping[str, tuple[int, int]] | None = None,
    ) -> None:
        self._manifest: dict[str, Any] = {}
        self._nodes: list[dict[str, Any]] = []
        self._node_map: dict[str, dict[str, Any]] = {}
        self._node_index: dict[str, int] = {}
        self.sprite_sizes: dict[str, tuple[int, int]] = (
            {k: (int(v[0]), int(v[1])) for k, v in sprite_sizes.items()}
            if sprite_sizes is not None
            else {}
        )
        self.base_sprite_sizes: dict[str, tuple[int, int]] = (
            {k: (int(v[0]), int(v[1])) for k, v in base_sprite_sizes.items()}
            if base_sprite_sizes is not None
            else {}
        )

        # Continuous animation state for smooth variable-speed stepping
        self.time: float = 0.0
        self.leg_phase: float = 0.0
        self.breath_phase: float = 0.0
        self.tail_phase: float = 0.0
        self.bubble_phase: float = 0.0
        self._has_stepped: bool = False

        # Declarative state machine & critically damped spring inertialization state
        self._current_state: str = "IDLE"
        self._active_expression: str | None = None
        self._transition_elapsed_ms: float = 0.0
        self._transition_duration_ms: float = 0.0
        self._transition_halflife_sec: float = 0.0
        self._state_elapsed_ms: float = 0.0
        self._state_duration_override_ms: float | None = None
        self._pose_spring_off: dict[str, dict[str, float]] = {}
        self._pose_spring_vel: dict[str, dict[str, float]] = {}
        self._mp_spring_off: dict[str, float] = {}
        self._mp_spring_vel: dict[str, float] = {}

        self.update_manifest(manifest)

    @property
    def manifest(self) -> dict[str, Any]:
        """Current normalized rig manifest dictionary."""
        return self._manifest

    @property
    def current_state(self) -> str:
        """Name of the active state machine state."""
        return self._current_state

    @property
    def active_expression(self) -> str | None:
        """Name of the active expression preset, if any."""
        return self._active_expression

    @property
    def active_tier(self) -> str:
        """Active asset tier name from manifest."""
        return str(self._manifest.get("active_tier", "local-1k"))

    @property
    def hot_zones(self) -> dict[str, list[str]]:
        """Interactive hot zone node mapping from manifest."""
        return copy.deepcopy(self._manifest.get("hot_zones") or DEFAULT_HOT_ZONES)

    @property
    def is_transitioning(self) -> bool:
        """Whether a state pose transition is currently in progress."""
        return (
            self._transition_duration_ms > 0.0
            and self._transition_elapsed_ms < self._transition_duration_ms
        )

    @property
    def transition_progress(self) -> float:
        """Smoothstep transition blend factor in ``[0.0, 1.0]``."""
        if self._transition_duration_ms <= 0.0:
            return 1.0
        return smoothstep(self._transition_elapsed_ms / self._transition_duration_ms)

    def update_manifest(self, manifest: Mapping[str, Any]) -> None:
        """Replace the active manifest and rebuild node lookup tables."""
        normalized = normalize_manifest(manifest)
        nodes: list[dict[str, Any]] = normalized["nodes"]
        node_map: dict[str, dict[str, Any]] = {}
        node_index: dict[str, int] = {}
        for idx, node in enumerate(nodes):
            node_id = node.get("id")
            if not isinstance(node_id, str) or not node_id:
                raise ValueError(f"Node at index {idx} is missing a valid string 'id'")
            if node_id in node_map:
                raise ValueError(f"Duplicate node id in manifest: {node_id!r}")
            node_map[node_id] = node
            node_index[node_id] = idx
        self._manifest = normalized
        self._nodes = nodes
        self._node_map = node_map
        self._node_index = node_index

        states = normalized.get("states") or {}
        if self._current_state not in states:
            self._current_state = "IDLE" if "IDLE" in states else next(iter(states), "IDLE")
            self._active_expression = (
                states[self._current_state].get("default_expression")
                if self._current_state in states
                else None
            )
            self._transition_duration_ms = 0.0
            self._transition_elapsed_ms = 0.0
            self._transition_halflife_sec = 0.0
            self._state_elapsed_ms = 0.0
            self._pose_spring_off = {}
            self._pose_spring_vel = {}
            self._mp_spring_off = {}
            self._mp_spring_vel = {}
        elif self._active_expression is None and self._current_state in states:
            self._active_expression = states[self._current_state].get("default_expression")

    def reset_phase(
        self,
        t: float = 0.0,
        leg_phase: float = 0.0,
        *,
        breath_phase: float | None = None,
        tail_phase: float | None = None,
        bubble_phase: float | None = None,
    ) -> None:
        """Reset continuous animation accumulators."""
        self.time = float(t)
        self.leg_phase = float(leg_phase)
        self.breath_phase = 0.0 if breath_phase is None else float(breath_phase)
        self.tail_phase = 0.0 if tail_phase is None else float(tail_phase)
        self.bubble_phase = 0.0 if bubble_phase is None else float(bubble_phase)
        self._has_stepped = any(p is not None for p in (breath_phase, tail_phase, bubble_phase))

    def _target_motion_profile(self, state_name: str | None = None) -> dict[str, float]:
        sname = state_name or self._current_state
        states = self._manifest.get("states") or {}
        st_cfg = states.get(sname) or {}
        mp = dict(DEFAULT_MOTION_PROFILE)
        raw = st_cfg.get("motion_profile")
        if isinstance(raw, Mapping):
            for k, v in raw.items():
                if v is not None:
                    mp[str(k)] = float(v)
        return mp

    def current_motion_profile(self) -> dict[str, float]:
        """Return inertialized ``motion_profile`` for the current state."""
        target = self._target_motion_profile()
        if not self._mp_spring_off:
            return target
        out: dict[str, float] = {}
        for k in set(target) | set(self._mp_spring_off):
            v_tgt = float(target.get(k, DEFAULT_MOTION_PROFILE.get(k, 1.0)))
            off = float(self._mp_spring_off.get(k, 0.0))
            out[k] = max(0.0, v_tgt + off)
        return out

    def _current_state_pose_deltas(self) -> dict[str, dict[str, float]]:
        """Return inertialized per-node ``pose_deltas`` for the active state."""
        states = self._manifest.get("states") or {}
        target_raw = (states.get(self._current_state) or {}).get("pose_deltas") or {}
        if not self._pose_spring_off:
            return {
                str(nid): {str(k): float(v) for k, v in d.items()}
                for nid, d in target_raw.items()
                if isinstance(d, Mapping)
            }

        blended: dict[str, dict[str, float]] = {}
        all_nids = set(target_raw) | set(self._pose_spring_off)
        for nid in all_nids:
            d_tgt = target_raw.get(nid) or {}
            d_off = self._pose_spring_off.get(nid) or {}
            node_delta: dict[str, float] = {}
            for key in set(d_tgt) | set(d_off):
                default_val = 1.0 if key == "opacity" else 0.0
                v_tgt = float(d_tgt.get(key, default_val))
                val = v_tgt + float(d_off.get(key, 0.0))
                if key == "opacity":
                    val = max(0.0, min(1.0, val))
                node_delta[str(key)] = val
            blended[str(nid)] = node_delta
        return blended

    def set_state(
        self,
        state_name: str,
        force: bool = False,
        *,
        expression: str | None = None,
        duration_ms: float | None = None,
    ) -> str:
        """Transition state machine to ``state_name`` with inertialized C1 continuity."""
        states = self._manifest.get("states") or {}
        if state_name not in states:
            raise ValueError(f"Unknown rig state {state_name!r}; available: {sorted(states)}")

        st_cfg = states[state_name]
        target_expr = (
            expression if expression is not None else st_cfg.get("default_expression")
        )
        if target_expr is not None:
            expressions = self._manifest.get("expressions") or {}
            if target_expr not in expressions:
                raise ValueError(
                    f"State {state_name!r} references unknown expression {target_expr!r}"
                )

        if (
            not force
            and state_name == self._current_state
            and target_expr == self._active_expression
        ):
            self._state_elapsed_ms = 0.0
            if duration_ms is not None:
                self._state_duration_override_ms = float(duration_ms)
            return self._current_state

        if force:
            self._pose_spring_off = {}
            self._pose_spring_vel = {}
            self._mp_spring_off = {}
            self._mp_spring_vel = {}
            self._transition_duration_ms = 0.0
            self._transition_elapsed_ms = 0.0
            self._transition_halflife_sec = 0.0
        else:
            prev_pose = self._current_state_pose_deltas()
            prev_mp = self.current_motion_profile()
            next_pose_raw = st_cfg.get("pose_deltas") or {}
            next_mp = self._target_motion_profile(state_name)
            dur_ms = max(0.0, float(st_cfg.get("transition_ms", 300.0)))
            self._transition_duration_ms = dur_ms
            self._transition_elapsed_ms = 0.0
            self._transition_halflife_sec = (dur_ms / 1000.0) * 0.26 if dur_ms > 0.0 else 0.0

            if self._transition_halflife_sec <= 0.0:
                self._pose_spring_off = {}
                self._pose_spring_vel = {}
                self._mp_spring_off = {}
                self._mp_spring_vel = {}
            else:
                new_pose_off: dict[str, dict[str, float]] = {}
                new_pose_vel: dict[str, dict[str, float]] = {}
                for nid in set(prev_pose) | set(next_pose_raw) | set(self._pose_spring_vel):
                    d_prev = prev_pose.get(nid) or {}
                    d_next = next_pose_raw.get(nid) or {}
                    v_prev_map = self._pose_spring_vel.get(nid) or {}
                    ch_off: dict[str, float] = {}
                    ch_vel: dict[str, float] = {}
                    for k in set(d_prev) | set(d_next) | set(v_prev_map):
                        default_val = 1.0 if k == "opacity" else 0.0
                        cur_val = float(d_prev.get(k, default_val))
                        tgt_val = float(d_next.get(k, default_val))
                        off_val = cur_val - tgt_val
                        vel_val = float(v_prev_map.get(k, 0.0))
                        if abs(off_val) > 1e-6 or abs(vel_val) > 1e-6:
                            ch_off[str(k)] = off_val
                            ch_vel[str(k)] = vel_val
                    if ch_off:
                        new_pose_off[str(nid)] = ch_off
                        new_pose_vel[str(nid)] = ch_vel
                self._pose_spring_off = new_pose_off
                self._pose_spring_vel = new_pose_vel

                new_mp_off: dict[str, float] = {}
                new_mp_vel: dict[str, float] = {}
                for k in set(prev_mp) | set(next_mp) | set(self._mp_spring_vel):
                    default_mp = DEFAULT_MOTION_PROFILE.get(k, 1.0)
                    cur_val = float(prev_mp.get(k, default_mp))
                    tgt_val = float(next_mp.get(k, default_mp))
                    off_val = cur_val - tgt_val
                    vel_val = float(self._mp_spring_vel.get(k, 0.0))
                    if abs(off_val) > 1e-6 or abs(vel_val) > 1e-6:
                        new_mp_off[str(k)] = off_val
                        new_mp_vel[str(k)] = vel_val
                self._mp_spring_off = new_mp_off
                self._mp_spring_vel = new_mp_vel

        self._current_state = state_name
        self._active_expression = target_expr
        self._state_elapsed_ms = 0.0
        self._state_duration_override_ms = (
            float(duration_ms) if duration_ms is not None else None
        )
        return self._current_state

    def set_expression(self, expr_name: str) -> dict[str, str]:
        """Activate a named expression preset from ``manifest['expressions']``."""
        expressions = self._manifest.get("expressions") or {}
        if expr_name not in expressions:
            raise ValueError(
                f"Unknown expression {expr_name!r}; available: {sorted(expressions)}"
            )
        self._active_expression = expr_name
        return self.resolve_expression_slots(expr_name)

    def resolve_expression_slots(self, expr_name: str | None = None) -> dict[str, str]:
        """Return normalized ``{eye_slot, blush_slot, mouth_slot, fx_slot}`` for preset."""
        name = expr_name if expr_name is not None else self._active_expression
        expressions = self._manifest.get("expressions") or {}
        preset = expressions.get(name) if isinstance(name, str) else None
        resolved = {
            "eye_slot": str(self._slot_default("eye_slot", "eye_open") or "eye_open"),
            "blush_slot": str(self._slot_default("blush_slot", "blush_normal") or "blush_normal"),
            "mouth_slot": str(self._slot_default("mouth_slot", "mouth_cat") or "mouth_cat"),
            "fx_slot": str(self._slot_default("fx_slot", "none") or "none"),
        }
        if isinstance(preset, Mapping):
            for skey in ("eye_slot", "blush_slot", "mouth_slot", "fx_slot"):
                if skey in preset:
                    resolved[skey] = normalize_slot_value(preset[skey])
        return resolved

    def dispatch_event(self, event_name: str) -> dict[str, Any]:
        """Trigger a state/expression transition defined in ``cgs_event_map``."""
        event_map = self._manifest.get("cgs_event_map") or {}
        if event_name not in event_map:
            raise ValueError(
                f"Unknown CGS event {event_name!r}; available: {sorted(event_map)}"
            )
        entry = event_map[event_name]
        if isinstance(entry, str):
            target_state = entry
            expr = None
            duration_ms = None
        else:
            target_state = str(entry["state"])
            expr = entry.get("expression")
            duration_ms = entry.get("duration_ms")

        self.set_state(
            target_state,
            force=False,
            expression=expr,
            duration_ms=float(duration_ms) if duration_ms is not None else None,
        )
        return {
            "event": event_name,
            "state": self._current_state,
            "expression": self._active_expression,
            "bubble_text": entry.get("bubble_text") if isinstance(entry, Mapping) else None,
            "duration_ms": (
                float(duration_ms)
                if duration_ms is not None
                else (self._manifest["states"][self._current_state].get("duration_ms"))
            ),
        }

    def _step_springs(self, dt: float) -> None:
        if dt <= 0.0:
            return
        hl = self._transition_halflife_sec
        settled_eps = 1e-4
        vel_eps = 1e-3

        if self._pose_spring_off:
            next_pose_off: dict[str, dict[str, float]] = {}
            next_pose_vel: dict[str, dict[str, float]] = {}
            for nid, ch_map in self._pose_spring_off.items():
                v_map = self._pose_spring_vel.get(nid) or {}
                out_off: dict[str, float] = {}
                out_vel: dict[str, float] = {}
                for k, off_val in ch_map.items():
                    vel_val = float(v_map.get(k, 0.0))
                    no, nv = decay_spring_damper_exact(off_val, vel_val, hl, dt)
                    if abs(no) >= settled_eps or abs(nv) >= vel_eps:
                        out_off[k] = no
                        out_vel[k] = nv
                if out_off:
                    next_pose_off[nid] = out_off
                    next_pose_vel[nid] = out_vel
            self._pose_spring_off = next_pose_off
            self._pose_spring_vel = next_pose_vel

        if self._mp_spring_off:
            next_mp_off: dict[str, float] = {}
            next_mp_vel: dict[str, float] = {}
            for k, off_val in self._mp_spring_off.items():
                vel_val = float(self._mp_spring_vel.get(k, 0.0))
                no, nv = decay_spring_damper_exact(off_val, vel_val, hl, dt)
                if abs(no) >= settled_eps or abs(nv) >= vel_eps:
                    next_mp_off[k] = no
                    next_mp_vel[k] = nv
            self._mp_spring_off = next_mp_off
            self._mp_spring_vel = next_mp_vel

    def step(
        self,
        dt: float,
        speed_scale: float = 1.0,
        *,
        sleep_mode: bool = False,
    ) -> tuple[float, float]:
        """Advance continuous ``time``, inertial springs, state timers, and phase accumulators."""
        dt_clamped = max(0.0, float(dt))
        self.time += dt_clamped

        # Advance transition duration clock and decay critically damped springs
        dt_ms = dt_clamped * 1000.0
        if self._transition_duration_ms > 0.0 and self._transition_elapsed_ms < self._transition_duration_ms:
            self._transition_elapsed_ms = min(
                self._transition_duration_ms, self._transition_elapsed_ms + dt_ms
            )
        self._step_springs(dt_clamped)

        self._state_elapsed_ms += dt_ms
        states = self._manifest.get("states") or {}
        st_cfg = states.get(self._current_state) or {}
        auto_target = st_cfg.get("auto_return_to")
        eff_duration = (
            self._state_duration_override_ms
            if self._state_duration_override_ms is not None
            else st_cfg.get("duration_ms")
        )
        if (
            isinstance(auto_target, str)
            and auto_target in states
            and eff_duration is not None
            and float(eff_duration) > 0.0
            and self._state_elapsed_ms >= float(eff_duration)
        ):
            self.set_state(auto_target, force=False)

        anim_cfg = self._manifest.get("animation") or {}
        base_leg_speed = float(anim_cfg.get("leg_speed", 1.0))
        mp = self.current_motion_profile()
        legacy_sleep = sleep_mode and self._current_state != "SLEEP"

        state_leg_mul = float(mp.get("leg_speed_mul", 1.0))
        if legacy_sleep:
            state_leg_mul *= float(ANIMATION_CONSTANTS["sleep_leg_speed_scale"])
        eff_leg_speed = max(0.0, base_leg_speed * float(speed_scale) * state_leg_mul)
        self.leg_phase += 2.0 * math.pi * float(ANIMATION_CONSTANTS["leg_base_hz"]) * eff_leg_speed * dt_clamped

        breath_speed = float(mp.get("breath_speed", 1.0)) * (
            float(ANIMATION_CONSTANTS["sleep_breath_speed_scale"]) if legacy_sleep else 1.0
        )
        self.breath_phase += (
            2.0 * math.pi * max(0.0, breath_speed) / float(ANIMATION_CONSTANTS["breath_period_sec"])
        ) * dt_clamped

        tail_speed = float(mp.get("tail_speed", 1.0)) * (
            float(ANIMATION_CONSTANTS["sleep_tail_speed_scale"]) if legacy_sleep else 1.0
        )
        self.tail_phase += (
            2.0 * math.pi * max(0.0, tail_speed) / float(ANIMATION_CONSTANTS["tail_period_sec"])
        ) * dt_clamped

        eff_sleep = bool(sleep_mode or self._current_state == "SLEEP")
        bubble_speed = (
            float(ANIMATION_CONSTANTS["bubble_pulse_speed_sleep"])
            if eff_sleep
            else float(ANIMATION_CONSTANTS["bubble_pulse_speed_awake"])
        )
        self.bubble_phase += (
            2.0 * math.pi * bubble_speed / float(ANIMATION_CONSTANTS["breath_period_sec"])
        ) * dt_clamped
        self._has_stepped = True
        return (self.time, self.leg_phase)

    def _slot_default(self, slot_name: str, fallback: str | None) -> str | None:
        slots = self._manifest.get("slots") or {}
        slot_cfg = slots.get(slot_name)
        if isinstance(slot_cfg, Mapping) and "default" in slot_cfg:
            return slot_cfg["default"]
        return fallback

    def _resolve_sprite_size(
        self,
        node: Mapping[str, Any],
        active_sprite: str,
    ) -> tuple[int, int]:
        if active_sprite in self.sprite_sizes:
            return self.sprite_sizes[active_sprite]
        raw = node.get("sprite_size")
        if (
            isinstance(raw, (list, tuple))
            and len(raw) == 2
            and raw[0] is not None
            and raw[1] is not None
        ):
            return (int(raw[0]), int(raw[1]))
        return (0, 0)

    def _resolve_base_sprite_size(
        self,
        node: Mapping[str, Any],
        active_sprite: str,
        actual_size: tuple[int, int],
    ) -> tuple[int, int]:
        if active_sprite in self.base_sprite_sizes:
            return self.base_sprite_sizes[active_sprite]
        manifest_base = self._manifest.get("base_sprite_sizes")
        if isinstance(manifest_base, Mapping) and active_sprite in manifest_base:
            raw = manifest_base[active_sprite]
            if isinstance(raw, (list, tuple)) and len(raw) == 2 and raw[0] and raw[1]:
                return (int(raw[0]), int(raw[1]))
        manifest_canon = self._manifest.get("canonical_sprite_sizes")
        if isinstance(manifest_canon, Mapping) and active_sprite in manifest_canon:
            raw = manifest_canon[active_sprite]
            if isinstance(raw, (list, tuple)) and len(raw) == 2 and raw[0] and raw[1]:
                return (int(raw[0]), int(raw[1]))
        if active_sprite == node.get("sprite") or node.get("slot") is None:
            raw = node.get("base_sprite_size") or node.get("sprite_size")
            if isinstance(raw, (list, tuple)) and len(raw) == 2 and raw[0] and raw[1]:
                return (int(raw[0]), int(raw[1]))
        return actual_size

    def _compute_procedural_deltas(
        self,
        t: float,
        *,
        leg_speed: float | None,
        leg_phase: float | None,
        breath_phase: float | None = None,
        tail_phase: float | None = None,
        sleep_mode: bool,
    ) -> dict[str, dict[str, float]]:
        anim_cfg = self._manifest.get("animation") or {}
        cfg_leg_speed = float(anim_cfg.get("leg_speed", 1.0))
        leg_min = float(anim_cfg.get("leg_min_deg", 0.0))
        leg_max = float(anim_cfg.get("leg_max_deg", -70.0))
        thigh_follow = float(anim_cfg.get("thigh_follow_ratio", 0.06))

        mp = self.current_motion_profile()
        legacy_sleep = sleep_mode and self._current_state != "SLEEP"

        breath_speed = float(mp.get("breath_speed", 1.0)) * (
            float(ANIMATION_CONSTANTS["sleep_breath_speed_scale"]) if legacy_sleep else 1.0
        )
        breath_amp = float(mp.get("breath_amp", 1.0)) * (
            float(ANIMATION_CONSTANTS["sleep_breath_amp_scale"]) if legacy_sleep else 1.0
        )
        tail_speed = float(mp.get("tail_speed", 1.0)) * (
            float(ANIMATION_CONSTANTS["sleep_tail_speed_scale"]) if legacy_sleep else 1.0
        )
        tail_amp = float(mp.get("tail_amp", 1.0)) * (
            float(ANIMATION_CONSTANTS["sleep_tail_amp_scale"]) if legacy_sleep else 1.0
        )
        hair_amp = float(mp.get("hair_sway_mul", 1.0)) * (
            float(ANIMATION_CONSTANTS["sleep_hair_amp_scale"]) if legacy_sleep else 1.0
        )
        ear_scale = float(mp.get("ear_twitch_scale", 1.0)) * (
            float(ANIMATION_CONSTANTS["sleep_ear_amp_scale"]) if legacy_sleep else 1.0
        )
        leg_speed_mul = float(mp.get("leg_speed_mul", 1.0)) * (
            float(ANIMATION_CONSTANTS["sleep_leg_speed_scale"]) if legacy_sleep else 1.0
        )
        leg_amp = float(mp.get("leg_amp_mul", 1.0)) * (
            float(ANIMATION_CONSTANTS["sleep_leg_amp_scale"]) if legacy_sleep else 1.0
        )

        if leg_phase is not None:
            phase = float(leg_phase)
        else:
            raw_speed = cfg_leg_speed if leg_speed is None else float(leg_speed)
            eff_speed = raw_speed * leg_speed_mul
            phase = (
                2.0
                * math.pi
                * float(ANIMATION_CONSTANTS["leg_base_hz"])
                * eff_speed
                * t
            )

        eased_l = eval_leg_ease(phase)
        eased_r = eval_leg_ease(phase + math.pi)
        calf_l_deg = leg_min + (leg_max - leg_min) * eased_l * leg_amp
        calf_r_deg = leg_min + (leg_max - leg_min) * eased_r * leg_amp

        breath_rad = (
            float(breath_phase)
            if breath_phase is not None
            else (
                2.0
                * math.pi
                * t
                * breath_speed
                / float(ANIMATION_CONSTANTS["breath_period_sec"])
            )
        )

        tail_rad = (
            float(tail_phase)
            if tail_phase is not None
            else (
                2.0
                * math.pi
                * t
                * tail_speed
                / float(ANIMATION_CONSTANTS["tail_period_sec"])
            )
        )
        tail_rot = (
            float(ANIMATION_CONSTANTS["tail_primary_deg"]) * math.sin(tail_rad)
            + float(ANIMATION_CONSTANTS["tail_harmonic_deg"])
            * math.sin(2.0 * tail_rad + float(ANIMATION_CONSTANTS["tail_harmonic_phase"]))
        ) * tail_amp

        ear_l_rot, ear_r_rot = compute_ear_twitch_deg(
            t, sleep_mode=sleep_mode, ear_twitch_scale=ear_scale
        )

        u_l = max(0.0, min(1.0, (-calf_l_deg - 14.0) / 50.0))
        op_l = u_l * u_l * (3.0 - 2.0 * u_l)
        u_r = max(0.0, min(1.0, (-calf_r_deg - 14.0) / 50.0))
        op_r = u_r * u_r * (3.0 - 2.0 * u_r)

        return {
            "torso": {
                "dy": float(ANIMATION_CONSTANTS["torso_bob_px"])
                * breath_amp
                * math.sin(breath_rad),
            },
            "head": {
                "rot": float(ANIMATION_CONSTANTS["head_breath_deg"])
                * breath_amp
                * math.sin(breath_rad - float(ANIMATION_CONSTANTS["head_breath_lag"])),
            },
            "forearm_L": {
                "rot": float(ANIMATION_CONSTANTS["forearm_l_breath_deg"])
                * breath_amp
                * math.sin(
                    breath_rad - float(ANIMATION_CONSTANTS["forearm_l_breath_lag"])
                ),
            },
            "forearm_R": {
                "rot": float(ANIMATION_CONSTANTS["forearm_r_breath_deg"])
                * breath_amp
                * math.sin(
                    breath_rad - float(ANIMATION_CONSTANTS["forearm_r_breath_lag"])
                ),
            },
            "tail": {"rot": tail_rot},
            "ponytail": {
                "rot": float(ANIMATION_CONSTANTS["ponytail_sway_deg"])
                * hair_amp
                * math.sin(
                    breath_rad - float(ANIMATION_CONSTANTS["ponytail_sway_lag"])
                ),
            },
            "side_lock_L": {
                "rot": float(ANIMATION_CONSTANTS["side_lock_l_sway_deg"])
                * hair_amp
                * math.sin(
                    breath_rad - float(ANIMATION_CONSTANTS["side_lock_l_sway_lag"])
                ),
            },
            "side_lock_R": {
                "rot": float(ANIMATION_CONSTANTS["side_lock_r_sway_deg"])
                * hair_amp
                * math.sin(
                    breath_rad - float(ANIMATION_CONSTANTS["side_lock_r_sway_lag"])
                ),
            },
            "back_hair": {
                "rot": float(ANIMATION_CONSTANTS["back_hair_sway_deg"])
                * hair_amp
                * math.sin(
                    breath_rad - float(ANIMATION_CONSTANTS["back_hair_sway_lag"])
                ),
            },
            "ear_L": {"rot": ear_l_rot},
            "ear_R": {"rot": ear_r_rot},
            "calf_L": {"rot": calf_l_deg},
            "calf_R": {"rot": calf_r_deg},
            "thigh_L": {"rot": calf_l_deg * thigh_follow},
            "thigh_R": {"rot": calf_r_deg * thigh_follow},
            "knee_crease_L": {"rot": 0.25 * calf_l_deg, "opacity": op_l},
            "knee_crease_R": {"rot": 0.25 * calf_r_deg, "opacity": op_r},
        }

    def _resolve_node_params(
        self,
        node: Mapping[str, Any],
        active_sprite: str | None,
        *,
        t_val: float,
        eff_sleep: bool,
        animate: bool,
        ov: Mapping[str, Any],
        sdelta: Mapping[str, Any],
        delta: Mapping[str, Any],
        bubble_phase: float | None = None,
    ) -> dict[str, Any]:
        slot_name = node.get("slot")
        visible = bool(ov.get("visible", node.get("visible", True)))
        z_val = float(ov.get("z", node.get("z", 0.0)))
        opacity = float(ov.get("opacity", node.get("opacity", 1.0)))

        x = float(ov.get("x", node.get("x", 0.0)))
        y = float(ov.get("y", node.get("y", 0.0)))
        rotation = float(ov.get("rotation", node.get("rotation", 0.0)))
        scale_x = float(ov.get("scale_x", node.get("scale_x", 1.0)))
        scale_y = float(ov.get("scale_y", node.get("scale_y", 1.0)))

        sprite_size = (
            self._resolve_sprite_size(node, active_sprite)
            if active_sprite not in (None, "", "none")
            else (0, 0)
        )
        sw, sh = sprite_size
        base_size = (
            self._resolve_base_sprite_size(node, active_sprite, sprite_size)
            if active_sprite not in (None, "", "none")
            else (0, 0)
        )
        bw, bh = base_size
        comp_x = (bw / sw) if (sw > 0 and bw > 0) else 1.0
        comp_y = (bh / sh) if (sh > 0 and bh > 0) else 1.0

        # Pivot resolution in base-sprite coords, then converted to active-sprite pixels
        if node.get("pivot_mode") == "center" and sw > 0 and sh > 0:
            pivot_x = sw / 2.0
            pivot_y = sh / 2.0
            px_is_actual = True
            py_is_actual = True
        else:
            pivot_x = float(node.get("pivot_x", 0.0))
            pivot_y = float(node.get("pivot_y", 0.0))
            px_is_actual = False
            py_is_actual = False

        sprite_overrides = node.get("sprite_overrides") or {}
        if active_sprite and active_sprite in sprite_overrides:
            sov = sprite_overrides[active_sprite] or {}
            x += float(sov.get("dx", 0.0))
            y += float(sov.get("dy", 0.0))
            if "rotation" in sov:
                rotation = float(sov["rotation"])
            if "drot" in sov:
                rotation += float(sov["drot"])
            if "scale_x" in sov:
                scale_x = float(sov["scale_x"])
            if "scale_y" in sov:
                scale_y = float(sov["scale_y"])
            if "scale_mul_x" in sov:
                scale_x *= float(sov["scale_mul_x"])
            if "scale_mul_y" in sov:
                scale_y *= float(sov["scale_mul_y"])
            if "pivot_x" in sov:
                pivot_x = float(sov["pivot_x"])
                px_is_actual = False
            if "pivot_y" in sov:
                pivot_y = float(sov["pivot_y"])
                py_is_actual = False
            if "opacity" in sov:
                opacity = float(sov["opacity"])

        if "pivot_x" in ov:
            pivot_x = float(ov["pivot_x"])
            px_is_actual = False
        if "pivot_y" in ov:
            pivot_y = float(ov["pivot_y"])
            py_is_actual = False
        x += float(ov.get("dx", 0.0))
        y += float(ov.get("dy", 0.0))
        rotation += float(ov.get("drot", 0.0))

        if not px_is_actual:
            pivot_x = pivot_x / comp_x
        if not py_is_actual:
            pivot_y = pivot_y / comp_y

        state_dx = float(sdelta.get("dx", 0.0))
        state_dy = float(sdelta.get("dy", 0.0))
        state_rot = float(sdelta.get("rot", 0.0))

        anim_dx = float(delta.get("dx", 0.0))
        anim_dy = float(delta.get("dy", 0.0))
        anim_rot = float(delta.get("rot", 0.0))
        if "opacity" in delta and "opacity" not in ov:
            opacity = float(delta["opacity"])
        if "opacity" in sdelta and "opacity" not in ov and "opacity" not in delta:
            opacity *= float(sdelta["opacity"])

        anim_sx = 1.0
        anim_sy = 1.0
        default_split_x = 268.0 if (node.get("id") == "eye_slot" and (bw, bh) == (600, 300)) else 0.0
        raw_split_x = float(ov.get("split_x", node.get("split_x", default_split_x)) or 0.0)
        sov_eye_spacing = 0.0
        if active_sprite and active_sprite in sprite_overrides:
            sov_sp = sprite_overrides[active_sprite] or {}
            if "split_x" in sov_sp:
                raw_split_x = float(sov_sp["split_x"])
            if "eye_spacing" in sov_sp:
                sov_eye_spacing = float(sov_sp["eye_spacing"] or 0.0)
        raw_spacing = (
            float(ov.get("eye_spacing", node.get("eye_spacing", 0.0)) or 0.0)
            + sov_eye_spacing
            + float(sdelta.get("eye_spacing", 0.0) or 0.0)
            + float(delta.get("eye_spacing", 0.0) or 0.0)
        )
        eff_split_x = (raw_split_x / comp_x) if (raw_split_x > 0.0 and comp_x > 0.0) else 0.0
        if sw > 0 and eff_split_x >= sw:
            eff_split_x = 0.0
        eff_spacing_x = (raw_spacing / comp_x) if (eff_split_x > 0.0 and comp_x > 0.0) else 0.0

        if animate and active_sprite == "fx_bubble":
            if bubble_phase is not None:
                pulse_rad = float(bubble_phase)
            else:
                pulse_speed = (
                    float(ANIMATION_CONSTANTS["bubble_pulse_speed_sleep"])
                    if eff_sleep
                    else float(ANIMATION_CONSTANTS["bubble_pulse_speed_awake"])
                )
                pulse_rad = (
                    2.0
                    * math.pi
                    * t_val
                    * pulse_speed
                    / float(ANIMATION_CONSTANTS["breath_period_sec"])
                )
            pulse = 1.0 + float(ANIMATION_CONSTANTS["bubble_pulse_amp"]) * math.sin(
                pulse_rad
            )
            anim_sx = pulse
            anim_sy = pulse

        return {
            "parent": node.get("parent"),
            "sprite": active_sprite,
            "slot": slot_name,
            "z": z_val,
            "visible": visible,
            "opacity": opacity,
            "x": x + state_dx + anim_dx,
            "y": y + state_dy + anim_dy,
            "rotation": rotation + state_rot + anim_rot,
            "scale_x": scale_x * anim_sx * comp_x,
            "scale_y": scale_y * anim_sy * comp_y,
            "pivot_x": pivot_x,
            "pivot_y": pivot_y,
            "sprite_size": sprite_size,
            "split_x": eff_split_x,
            "split_spacing_x": eff_spacing_x,
        }

    def evaluate_sprite_layer(
        self,
        node_id: str,
        sprite_name: str,
        parent_joint_transform: Affine2D = AFFINE_IDENTITY,
        *,
        t: float | None = None,
        sleep_mode: bool = False,
        pose_overrides: Mapping[str, Mapping[str, Any]] | None = None,
        animate: bool = True,
        opacity_mul: float = 1.0,
        scale_mul: float = 1.0,
    ) -> EvaluatedLayer | None:
        """Evaluate an arbitrary sprite attachment on ``node_id`` over ``parent_joint_transform``."""
        if sprite_name in (None, "", "none"):
            return None
        node = self._node_map.get(node_id)
        if node is None:
            return None
        t_val = self.time if t is None else float(t)
        eff_sleep = bool(sleep_mode or self._current_state == "SLEEP")
        use_accum = self._has_stepped and abs(t_val - self.time) <= 1e-5
        eff_bubble_phase = self.bubble_phase if use_accum else None

        ov = (pose_overrides or {}).get(node_id) or {}
        sdelta = self._current_state_pose_deltas().get(node_id) or {}
        params = self._resolve_node_params(
            node,
            sprite_name,
            t_val=t_val,
            eff_sleep=eff_sleep,
            animate=animate,
            ov=ov,
            sdelta=sdelta,
            delta={},
            bubble_phase=eff_bubble_phase,
        )
        if not params["visible"]:
            return None
        m_local = mul_affine(
            translate_affine(params["x"], params["y"]),
            rotate_affine(params["rotation"]),
        )
        m_joint = mul_affine(parent_joint_transform, m_local)
        sm = float(scale_mul)
        m_draw = mul_affine(
            mul_affine(
                m_joint,
                scale_affine(params["scale_x"] * sm, params["scale_y"] * sm),
            ),
            translate_affine(-params["pivot_x"], -params["pivot_y"]),
        )
        return EvaluatedLayer(
            id=node_id,
            parent=params["parent"],
            sprite=str(sprite_name),
            slot=params["slot"],
            z=params["z"],
            transform=m_draw,
            joint_transform=m_joint,
            joint_world=(m_joint[4], m_joint[5]),
            sprite_size=params["sprite_size"],
            visible=True,
            opacity=max(0.0, min(1.0, params["opacity"] * float(opacity_mul))),
            split_x=params["split_x"],
            split_spacing_x=params["split_spacing_x"],
        )

    def evaluate(
        self,
        t: float,
        eye: str | None = None,
        mouth: str | None = None,
        blush: str | None = None,
        fx: str | None = None,
        *,
        leg_speed: float | None = None,
        leg_phase: float | None = None,
        breath_phase: float | None = None,
        tail_phase: float | None = None,
        bubble_phase: float | None = None,
        auto_blink: bool = True,
        sleep_mode: bool = False,
        pose_overrides: Mapping[str, Mapping[str, Any]] | None = None,
        animate: bool = True,
    ) -> list[EvaluatedLayer]:
        """Evaluate all visible layers at time ``t`` sorted stably by ``(z, node_index)``."""
        t_val = float(t)
        anim_cfg = self._manifest.get("animation") or {}
        blink_interval = float(
            anim_cfg.get(
                "blink_interval_sec",
                ANIMATION_CONSTANTS["blink_default_interval_sec"],
            )
        )
        states = self._manifest.get("states") or {}
        st_cfg = states.get(self._current_state) or {}
        blink_mode = str(st_cfg.get("blink_mode", "normal"))
        eff_sleep = bool(sleep_mode or self._current_state == "SLEEP")

        expr_slots = self.resolve_expression_slots(self._active_expression)

        requested_eye = (
            normalize_slot_value(eye)
            if eye is not None
            else expr_slots["eye_slot"]
        )
        effective_eye = (
            compute_blink_eye(
                t_val,
                requested_eye,
                blink_interval_sec=blink_interval,
                auto_blink=auto_blink,
                sleep_mode=sleep_mode,
                animate=animate,
                blink_mode=blink_mode,
            )
            if requested_eye is not None
            else None
        )
        effective_mouth = (
            normalize_slot_value(mouth)
            if mouth is not None
            else expr_slots["mouth_slot"]
        )
        effective_blush = (
            normalize_slot_value(blush)
            if blush is not None
            else expr_slots["blush_slot"]
        )
        effective_fx = (
            normalize_slot_value(fx)
            if fx is not None
            else expr_slots["fx_slot"]
        )
        if eff_sleep and effective_fx in (None, "", "none"):
            effective_fx = "fx_bubble"

        slot_values: dict[str, str | None] = {
            "eye_slot": effective_eye,
            "mouth_slot": effective_mouth,
            "blush_slot": effective_blush,
            "fx_slot": effective_fx,
        }

        use_accum = self._has_stepped and abs(t_val - self.time) <= 1e-5
        eff_leg_phase = leg_phase if leg_phase is not None else (self.leg_phase if (use_accum and leg_speed is None) else None)
        eff_breath_phase = breath_phase if breath_phase is not None else (self.breath_phase if use_accum else None)
        eff_tail_phase = tail_phase if tail_phase is not None else (self.tail_phase if use_accum else None)
        eff_bubble_phase = bubble_phase if bubble_phase is not None else (self.bubble_phase if use_accum else None)

        proc_deltas = (
            self._compute_procedural_deltas(
                t_val,
                leg_speed=leg_speed,
                leg_phase=eff_leg_phase,
                breath_phase=eff_breath_phase,
                tail_phase=eff_tail_phase,
                sleep_mode=eff_sleep,
            )
            if animate
            else {}
        )
        state_deltas = self._current_state_pose_deltas()
        overrides = pose_overrides or {}

        resolved_params: dict[str, dict[str, Any]] = {}
        for node in self._nodes:
            node_id = node["id"]
            slot_name = node.get("slot")
            ov = overrides.get(node_id) or {}

            if "sprite" in ov:
                active_sprite = ov["sprite"]
            elif slot_name and slot_name in slot_values:
                active_sprite = slot_values[slot_name]
            else:
                active_sprite = node.get("sprite")

            resolved_params[node_id] = self._resolve_node_params(
                node,
                active_sprite,
                t_val=t_val,
                eff_sleep=eff_sleep,
                animate=animate,
                ov=ov,
                sdelta=state_deltas.get(node_id) or {},
                delta=proc_deltas.get(node_id) or {},
                bubble_phase=eff_bubble_phase,
            )

        joint_cache: dict[str, Affine2D] = {}
        visiting: set[str] = set()

        def compute_joint(nid: str) -> Affine2D:
            if nid in joint_cache:
                return joint_cache[nid]
            if nid in visiting:
                raise ValueError(f"Cycle detected in rig parent hierarchy at {nid!r}")
            visiting.add(nid)
            params = resolved_params[nid]
            parent_id = params["parent"]
            if parent_id is None:
                m_parent = AFFINE_IDENTITY
            else:
                if parent_id not in resolved_params:
                    raise ValueError(
                        f"Node {nid!r} references unknown parent {parent_id!r}"
                    )
                m_parent = compute_joint(parent_id)
            m_local = mul_affine(
                translate_affine(params["x"], params["y"]),
                rotate_affine(params["rotation"]),
            )
            m_joint = mul_affine(m_parent, m_local)
            visiting.remove(nid)
            joint_cache[nid] = m_joint
            return m_joint

        layers_with_order: list[tuple[float, int, EvaluatedLayer]] = []
        for idx, node in enumerate(self._nodes):
            node_id = node["id"]
            params = resolved_params[node_id]
            m_joint = compute_joint(node_id)

            active_sprite = params["sprite"]
            if not params["visible"] or active_sprite in (None, "", "none"):
                continue

            m_draw = mul_affine(
                mul_affine(
                    m_joint,
                    scale_affine(params["scale_x"], params["scale_y"]),
                ),
                translate_affine(-params["pivot_x"], -params["pivot_y"]),
            )
            layer = EvaluatedLayer(
                id=node_id,
                parent=params["parent"],
                sprite=str(active_sprite),
                slot=params["slot"],
                z=params["z"],
                transform=m_draw,
                joint_transform=m_joint,
                joint_world=(m_joint[4], m_joint[5]),
                sprite_size=params["sprite_size"],
                visible=True,
                opacity=params["opacity"],
                split_x=params["split_x"],
                split_spacing_x=params["split_spacing_x"],
            )
            layers_with_order.append((params["z"], idx, layer))

        layers_with_order.sort(key=lambda item: (item[0], item[1]))
        return [item[2] for item in layers_with_order]
