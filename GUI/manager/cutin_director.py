# -*- coding: utf-8 -*-
"""Signal-decoupled business event director bus for L2D Cut-in orchestration.

Zero coupling to ``GUI/mainwindow.py``, ``GUI/gui.py``, ``Conf`` (``conf.yml``),
or live CPU samplers. Master integration wires upstream Qt signals into the
inbound signals declared on :class:`CutinDirector` and connects its outbound
signals to ``CgsCutinOverlay`` / ``CgsL2dStageWidget``.

Inbound business event sources (wired at master integration):
- ``BURST_CRAWL_START``: ``GUI/manager/mid.py:105`` (``CGSMidManagerGUI.state_changed``)
- ``ALL_TASKS_COMPLETE``: ``GUI/manager/task_progress.py:106`` (``record_job_result`` queue-zero point)
- ``SECRET_HEADPAT_COMBO``: ``CgsL2dStageWidget`` / ``sleepWidget`` headpat taps
"""
from __future__ import annotations

from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import Enum
import time

from PySide6.QtCore import QObject, Signal, Slot


DEFAULT_COOLDOWN_SEC = 180.0
DEFAULT_HEADPAT_WINDOW_SEC = 1.8
DEFAULT_HEADPAT_COMBO_THRESHOLD = 5
DEFAULT_BURST_EPISODE_THRESHOLD = 5
DEFAULT_BURST_SITE_THRESHOLD = 2
DEFAULT_CPU_HIGH_THRESHOLD = 80.0
DEFAULT_CPU_SUSTAIN_SEC = 2.0
DEFAULT_CPU_RECOVERY_SEC = 0.0


class CutinEvent(str, Enum):
    """Canonical Cut-in business event identifiers."""

    BURST_CRAWL_START = "BURST_CRAWL_START"
    ALL_TASKS_COMPLETE = "ALL_TASKS_COMPLETE"
    SECRET_HEADPAT_COMBO = "SECRET_HEADPAT_COMBO"


class FallbackState(str, Enum):
    """Fallback state machine modes; only ``ACTIVE`` permits Cut-in emission."""

    ACTIVE = "ACTIVE"
    REDUCED_MOTION = "REDUCED_MOTION"
    STAGE_UNAVAILABLE = "STAGE_UNAVAILABLE"
    DISABLED = "DISABLED"


class FallbackStateViolationError(RuntimeError):
    """Raised if low-level Cut-in emission is attempted while fallback blocks motion."""


@dataclass(frozen=True, slots=True)
class CutinSpec:
    """Immutable specification for a single Cut-in trigger class."""

    event: CutinEvent
    duration_sec: float
    cooldown_sec: float = DEFAULT_COOLDOWN_SEC
    style: str = ""


@dataclass(frozen=True, slots=True)
class DegradationState:
    """Snapshot of the high-load stage degradation state."""

    fps_30_cap: bool = False
    particles_paused: bool = False
    last_cpu_percent: float = 0.0

    @property
    def is_degraded(self) -> bool:
        return self.fps_30_cap or self.particles_paused


CUTIN_SPECS: dict[CutinEvent, CutinSpec] = {
    CutinEvent.BURST_CRAWL_START: CutinSpec(
        event=CutinEvent.BURST_CRAWL_START,
        duration_sec=1.8,
        cooldown_sec=DEFAULT_COOLDOWN_SEC,
        style="sharpened_gaze_banner",
    ),
    CutinEvent.ALL_TASKS_COMPLETE: CutinSpec(
        event=CutinEvent.ALL_TASKS_COMPLETE,
        duration_sec=2.4,
        cooldown_sec=DEFAULT_COOLDOWN_SEC,
        style="victory_manga_panels",
    ),
    CutinEvent.SECRET_HEADPAT_COMBO: CutinSpec(
        event=CutinEvent.SECRET_HEADPAT_COMBO,
        duration_sec=2.6,
        cooldown_sec=DEFAULT_COOLDOWN_SEC,
        style="closeup_smile",
    ),
}


class FallbackStateMachine:
    """Explicit fallback state machine governing Cut-in eligibility.

    Priority order:
    1. ``DISABLED`` when ``stage_enabled`` or ``cutin_enabled`` is False.
    2. ``STAGE_UNAVAILABLE`` when ``stage_available`` is False (e.g., WebEngine init error).
    3. ``REDUCED_MOTION`` when ``reduced_motion`` is True.
    4. ``ACTIVE`` otherwise.
    """

    def __init__(
        self,
        *,
        stage_enabled: bool = True,
        cutin_enabled: bool = True,
        stage_available: bool = True,
        reduced_motion: bool = False,
    ) -> None:
        self._stage_enabled = bool(stage_enabled)
        self._cutin_enabled = bool(cutin_enabled)
        self._stage_available = bool(stage_available)
        self._reduced_motion = bool(reduced_motion)
        self._state = self._compute_state()

    @property
    def state(self) -> FallbackState:
        return self._state

    @property
    def can_emit_cutin(self) -> bool:
        return self._state is FallbackState.ACTIVE

    @property
    def use_static_fallback(self) -> bool:
        return self._state is not FallbackState.ACTIVE

    @property
    def suppression_reason(self) -> str | None:
        match self._state:
            case FallbackState.ACTIVE:
                return None
            case FallbackState.REDUCED_MOTION:
                return "fallback_reduced_motion"
            case FallbackState.STAGE_UNAVAILABLE:
                return "fallback_stage_unavailable"
            case FallbackState.DISABLED:
                return "fallback_disabled"

    @property
    def stage_enabled(self) -> bool:
        return self._stage_enabled

    @property
    def cutin_enabled(self) -> bool:
        return self._cutin_enabled

    @property
    def stage_available(self) -> bool:
        return self._stage_available

    @property
    def reduced_motion(self) -> bool:
        return self._reduced_motion

    def update(
        self,
        *,
        stage_enabled: bool | None = None,
        cutin_enabled: bool | None = None,
        stage_available: bool | None = None,
        reduced_motion: bool | None = None,
    ) -> tuple[FallbackState, bool]:
        if stage_enabled is not None:
            self._stage_enabled = bool(stage_enabled)
        if cutin_enabled is not None:
            self._cutin_enabled = bool(cutin_enabled)
        if stage_available is not None:
            self._stage_available = bool(stage_available)
        if reduced_motion is not None:
            self._reduced_motion = bool(reduced_motion)
        previous = self._state
        self._state = self._compute_state()
        return self._state, (self._state is not previous)

    def _compute_state(self) -> FallbackState:
        if not self._stage_enabled or not self._cutin_enabled:
            return FallbackState.DISABLED
        if not self._stage_available:
            return FallbackState.STAGE_UNAVAILABLE
        if self._reduced_motion:
            return FallbackState.REDUCED_MOTION
        return FallbackState.ACTIVE


class CutinDirector(QObject):
    """Pure signal-decoupled business event director for CGS L2D Cut-ins.

    Inbound business event signals (master connects upstream emitters here):
    - ``burst_crawl_started`` (`Signal(object)`):
      Source: ``GUI/manager/mid.py:105`` ``CGSMidManagerGUI.state_changed``.
      Triggers 1.8s sharpened-gaze banner Cut-in on burst crawl start
      (``episode_count >= 5`` or ``site_count >= 2`` or pre-validated ``None``).
    - ``all_tasks_completed`` (`Signal(object)`):
      Source: ``GUI/manager/task_progress.py:106`` ``record_job_result`` queue-zero point.
      Triggers 2.4s victory Cut-in when the active queue completes with ``job_successful``.
    - ``headpat_tapped`` (`Signal()`):
      Source: ``CgsL2dStageWidget`` / ``sleepWidget`` headpat interaction.
      Triggers 2.6s close-up Cut-in when >=5 taps arrive within 1.8s.

    Outbound Cut-in signals (each carries ``(cutin_type: str, duration_sec: float)``):
    - ``cutin_triggered``: unified signal emitted for every fired Cut-in.
    - ``burst_crawl_cutin``: emitted for ``BURST_CRAWL_START`` (1.8s).
    - ``all_tasks_complete_cutin``: emitted for ``ALL_TASKS_COMPLETE`` (2.4s).
    - ``secret_headpat_cutin``: emitted for ``SECRET_HEADPAT_COMBO`` (2.6s).

    Outbound state/observability signals:
    - ``cutin_suppressed`` (`Signal(str, str)`): ``(cutin_type, reason)``.
    - ``degradation_changed`` (`Signal(bool, bool)`): ``(fps_30_cap, particles_paused)``.
    - ``stage_frozen_changed`` (`Signal(bool)`): ``True`` when minimized/inactive/occluded.
    - ``fallback_state_changed`` (`Signal(str)`): current :class:`FallbackState` value.
    """

    # --- Inbound business event signals (wired at master integration) ---
    # Source: GUI/manager/mid.py:105 CGSMidManagerGUI.state_changed
    burst_crawl_started = Signal(object)
    # Source: GUI/manager/task_progress.py:106 record_job_result queue-zero point
    all_tasks_completed = Signal(object)
    # Source: CgsL2dStageWidget / sleepWidget headpat taps (>=5 taps within 1.8s)
    headpat_tapped = Signal()

    # --- Outbound Cut-in signals carrying (cutin_type: str, duration_sec: float) ---
    cutin_triggered = Signal(str, float)
    burst_crawl_cutin = Signal(str, float)
    all_tasks_complete_cutin = Signal(str, float)
    secret_headpat_cutin = Signal(str, float)

    # --- Outbound state & degradation signals ---
    cutin_suppressed = Signal(str, str)
    degradation_changed = Signal(bool, bool)
    stage_frozen_changed = Signal(bool)
    fallback_state_changed = Signal(str)

    def __init__(
        self,
        parent: QObject | None = None,
        *,
        clock: Callable[[], float] = time.monotonic,
        cpu_probe: Callable[[], float] | None = None,
        cooldown_sec: float = DEFAULT_COOLDOWN_SEC,
        headpat_window_sec: float = DEFAULT_HEADPAT_WINDOW_SEC,
        headpat_combo_threshold: int = DEFAULT_HEADPAT_COMBO_THRESHOLD,
        burst_episode_threshold: int = DEFAULT_BURST_EPISODE_THRESHOLD,
        burst_site_threshold: int = DEFAULT_BURST_SITE_THRESHOLD,
        cpu_high_threshold: float = DEFAULT_CPU_HIGH_THRESHOLD,
        cpu_sustain_sec: float = DEFAULT_CPU_SUSTAIN_SEC,
        cpu_recovery_sec: float = DEFAULT_CPU_RECOVERY_SEC,
        reduced_motion: bool = False,
        stage_enabled: bool = True,
        stage_available: bool = True,
    ) -> None:
        super().__init__(parent)
        self._clock = clock
        self._cpu_probe = cpu_probe
        self.cooldown_sec = float(cooldown_sec)
        self.headpat_window_sec = float(headpat_window_sec)
        self.headpat_combo_threshold = int(headpat_combo_threshold)
        self.burst_episode_threshold = int(burst_episode_threshold)
        self.burst_site_threshold = int(burst_site_threshold)
        self.cpu_high_threshold = float(cpu_high_threshold)
        self.cpu_sustain_sec = float(cpu_sustain_sec)
        self.cpu_recovery_sec = float(cpu_recovery_sec)

        self._specs: dict[CutinEvent, CutinSpec] = {
            event: CutinSpec(
                event=spec.event,
                duration_sec=spec.duration_sec,
                cooldown_sec=self.cooldown_sec,
                style=spec.style,
            )
            for event, spec in CUTIN_SPECS.items()
        }
        self._event_signals: dict[CutinEvent, Signal] = {
            CutinEvent.BURST_CRAWL_START: self.burst_crawl_cutin,
            CutinEvent.ALL_TASKS_COMPLETE: self.all_tasks_complete_cutin,
            CutinEvent.SECRET_HEADPAT_COMBO: self.secret_headpat_cutin,
        }

        # Per-trigger-class cooldown tracking (monotonic timestamp of last emitted cut-in).
        self._last_fired_at: dict[CutinEvent, float] = {}
        self._trigger_count: int = 0
        self._event_trigger_counts: dict[CutinEvent, int] = {e: 0 for e in CutinEvent}

        # Headpat sliding-window buffer.
        self._headpat_timestamps: deque[float] = deque()

        # Window silence / visibility state machine.
        self._window_minimized: bool = False
        self._window_active: bool = True
        self._window_occluded: bool = False

        # Fallback state machine (reducedMotion / stage availability / enabled flags).
        self._fallback_fsm = FallbackStateMachine(
            stage_enabled=stage_enabled,
            cutin_enabled=True,
            stage_available=stage_available,
            reduced_motion=reduced_motion,
        )

        # High-load CPU degradation state machine (driven only via external probe seam).
        self._degradation_state = DegradationState()
        self._high_cpu_since: float | None = None
        self._low_cpu_since: float | None = None

        # Connect inbound signals to internal handler slots.
        self.burst_crawl_started.connect(self._handle_burst_crawl_start)
        self.all_tasks_completed.connect(self._handle_all_tasks_complete)
        self.headpat_tapped.connect(self._handle_headpat_tap)

    # ------------------------------------------------------------------
    # Read-only state properties
    # ------------------------------------------------------------------

    @property
    def fallback_state(self) -> FallbackState:
        return self._fallback_fsm.state

    @property
    def reduced_motion(self) -> bool:
        return self._fallback_fsm.reduced_motion

    @property
    def use_static_fallback(self) -> bool:
        return self._fallback_fsm.use_static_fallback

    @property
    def window_minimized(self) -> bool:
        return self._window_minimized

    @property
    def window_active(self) -> bool:
        return self._window_active

    @property
    def window_occluded(self) -> bool:
        return self._window_occluded

    @property
    def is_silent(self) -> bool:
        return self._window_minimized or (not self._window_active) or self._window_occluded

    @property
    def stage_frozen(self) -> bool:
        return self.is_silent

    @property
    def degradation_state(self) -> DegradationState:
        return self._degradation_state

    @property
    def fps_30_cap(self) -> bool:
        return self._degradation_state.fps_30_cap

    @property
    def particles_paused(self) -> bool:
        return self._degradation_state.particles_paused

    @property
    def is_degraded(self) -> bool:
        return self._degradation_state.is_degraded

    @property
    def target_fps(self) -> int:
        if self.stage_frozen:
            return 0
        if self._degradation_state.fps_30_cap:
            return 30
        return 60

    @property
    def trigger_count(self) -> int:
        return self._trigger_count

    def event_trigger_count(self, event: CutinEvent) -> int:
        return self._event_trigger_counts[event]

    @property
    def headpat_combo_count(self) -> int:
        self._prune_headpats(self._clock())
        return len(self._headpat_timestamps)

    def cooldown_remaining(self, event: CutinEvent) -> float:
        last = self._last_fired_at.get(event)
        if last is None:
            return 0.0
        elapsed = self._clock() - last
        return max(0.0, self._specs[event].cooldown_sec - elapsed)

    # ------------------------------------------------------------------
    # Fallback & qconfig-compatible state setters
    # ------------------------------------------------------------------

    @Slot(bool)
    def set_reduced_motion(self, enabled: bool) -> None:
        self._update_fallback(reduced_motion=enabled)

    @Slot(bool)
    def set_stage_enabled(self, enabled: bool) -> None:
        self._update_fallback(stage_enabled=enabled)

    @Slot(bool)
    def set_stage_available(self, available: bool) -> None:
        self._update_fallback(stage_available=available)

    @Slot(str)
    def set_cutin_trigger_mode(self, mode: str) -> None:
        normalized = str(mode or "").strip().lower()
        if normalized in {"off", "disabled", "none"}:
            self._update_fallback(cutin_enabled=False)
        elif normalized in {"reduced", "reduced_motion", "static"}:
            self._update_fallback(cutin_enabled=True, reduced_motion=True)
        else:
            self._update_fallback(cutin_enabled=True)

    def _update_fallback(
        self,
        *,
        stage_enabled: bool | None = None,
        cutin_enabled: bool | None = None,
        stage_available: bool | None = None,
        reduced_motion: bool | None = None,
    ) -> None:
        state, changed = self._fallback_fsm.update(
            stage_enabled=stage_enabled,
            cutin_enabled=cutin_enabled,
            stage_available=stage_available,
            reduced_motion=reduced_motion,
        )
        if not self._fallback_fsm.can_emit_cutin:
            self._headpat_timestamps.clear()
        if changed:
            self.fallback_state_changed.emit(state.value)

    # ------------------------------------------------------------------
    # Window minimized / active / occluded state machine
    # ------------------------------------------------------------------

    @Slot(bool)
    def set_window_minimized(self, minimized: bool) -> None:
        self.set_window_state(minimized=minimized)

    @Slot(bool)
    def set_window_active(self, active: bool) -> None:
        self.set_window_state(active=active)

    @Slot(bool)
    def set_window_occluded(self, occluded: bool) -> None:
        self.set_window_state(occluded=occluded)

    def set_window_state(
        self,
        *,
        minimized: bool | None = None,
        active: bool | None = None,
        occluded: bool | None = None,
    ) -> None:
        was_frozen = self.stage_frozen
        if minimized is not None:
            self._window_minimized = bool(minimized)
        if active is not None:
            self._window_active = bool(active)
        if occluded is not None:
            self._window_occluded = bool(occluded)
        now_frozen = self.stage_frozen
        if now_frozen:
            self._headpat_timestamps.clear()
        if now_frozen != was_frozen:
            self.stage_frozen_changed.emit(now_frozen)

    def _silence_reason(self) -> str | None:
        if self._window_minimized:
            return "window_minimized"
        if not self._window_active:
            return "window_inactive"
        if self._window_occluded:
            return "window_occluded"
        return None

    # ------------------------------------------------------------------
    # High-load CPU degradation seam (external probe only, no polling)
    # ------------------------------------------------------------------

    def set_cpu_probe(self, cpu_probe: Callable[[], float] | None) -> None:
        self._cpu_probe = cpu_probe

    def sample_cpu(self, cpu_percent: float | None = None) -> DegradationState:
        """Advance high-load degradation state using the injected CPU probe seam.

        Does not perform real OS CPU sampling; callers either supply ``cpu_probe``
        at construction time or pass a sampled ``cpu_percent`` directly.
        """
        if cpu_percent is None:
            if self._cpu_probe is None:
                raise RuntimeError("cpu_probe is not configured and no cpu_percent was supplied")
            cpu_value = float(self._cpu_probe())
        else:
            cpu_value = float(cpu_percent)

        now = self._clock()
        was_fps_30 = self._degradation_state.fps_30_cap
        was_particles_paused = self._degradation_state.particles_paused
        next_fps_30 = was_fps_30
        next_particles_paused = was_particles_paused

        if cpu_value > self.cpu_high_threshold:
            self._low_cpu_since = None
            if self._high_cpu_since is None:
                self._high_cpu_since = now
            elif (now - self._high_cpu_since) >= (self.cpu_sustain_sec - 1e-9):
                next_fps_30 = True
                next_particles_paused = True
        else:
            self._high_cpu_since = None
            if was_fps_30 or was_particles_paused:
                if self.cpu_recovery_sec <= 0.0:
                    next_fps_30 = False
                    next_particles_paused = False
                    self._low_cpu_since = None
                else:
                    if self._low_cpu_since is None:
                        self._low_cpu_since = now
                    elif (now - self._low_cpu_since) >= (self.cpu_recovery_sec - 1e-9):
                        next_fps_30 = False
                        next_particles_paused = False
                        self._low_cpu_since = None
            else:
                self._low_cpu_since = None

        self._degradation_state = DegradationState(
            fps_30_cap=next_fps_30,
            particles_paused=next_particles_paused,
            last_cpu_percent=cpu_value,
        )
        if (next_fps_30, next_particles_paused) != (was_fps_30, was_particles_paused):
            self.degradation_changed.emit(next_fps_30, next_particles_paused)
        return self._degradation_state

    # ------------------------------------------------------------------
    # Convenience entry points for master glue / callers
    # ------------------------------------------------------------------

    def notify_burst_crawl_start(self, payload: object = None) -> None:
        self.burst_crawl_started.emit(payload)

    def notify_all_tasks_complete(self, payload: object = None) -> None:
        self.all_tasks_completed.emit(payload)

    def notify_headpat(self) -> None:
        self.headpat_tapped.emit()

    # ------------------------------------------------------------------
    # Internal event handlers & guarded dispatch
    # ------------------------------------------------------------------

    @Slot(object)
    def _handle_burst_crawl_start(self, payload: object = None) -> bool:
        if not self._matches_burst_crawl_payload(payload):
            self.cutin_suppressed.emit(CutinEvent.BURST_CRAWL_START.value, "threshold_not_met")
            return False
        return self._dispatch(CutinEvent.BURST_CRAWL_START)

    @Slot(object)
    def _handle_all_tasks_complete(self, payload: object = None) -> bool:
        if not self._matches_all_tasks_complete_payload(payload):
            self.cutin_suppressed.emit(CutinEvent.ALL_TASKS_COMPLETE.value, "threshold_not_met")
            return False
        return self._dispatch(CutinEvent.ALL_TASKS_COMPLETE)

    @Slot()
    def _handle_headpat_tap(self) -> bool:
        if fallback_reason := self._fallback_fsm.suppression_reason:
            self._headpat_timestamps.clear()
            self.cutin_suppressed.emit(CutinEvent.SECRET_HEADPAT_COMBO.value, fallback_reason)
            return False
        if silence_reason := self._silence_reason():
            self._headpat_timestamps.clear()
            self.cutin_suppressed.emit(CutinEvent.SECRET_HEADPAT_COMBO.value, silence_reason)
            return False

        now = self._clock()
        self._prune_headpats(now)
        self._headpat_timestamps.append(now)
        if len(self._headpat_timestamps) < self.headpat_combo_threshold:
            return False

        self._headpat_timestamps.clear()
        return self._dispatch(CutinEvent.SECRET_HEADPAT_COMBO)

    def _prune_headpats(self, now: float) -> None:
        while self._headpat_timestamps and (now - self._headpat_timestamps[0]) > (self.headpat_window_sec + 1e-9):
            self._headpat_timestamps.popleft()

    def _matches_burst_crawl_payload(self, payload: object) -> bool:
        if payload is None:
            return True
        if isinstance(payload, bool):
            return payload
        if isinstance(payload, int):
            return payload >= self.burst_episode_threshold
        if isinstance(payload, Enum):
            return str(payload.value).lower() == "running"
        if isinstance(payload, str):
            return payload.strip().lower() in {"running", "burst", "start", "burst_crawl_start"}
        if isinstance(payload, Mapping):
            if "state" in payload:
                state_val = getattr(payload["state"], "value", payload["state"])
                if str(state_val).lower() != "running":
                    return False
            if payload.get("is_burst") is True:
                return True
            has_threshold_keys = ("episode_count" in payload) or ("site_count" in payload)
            if not has_threshold_keys:
                return True
            episode_count = int(payload.get("episode_count", 0) or 0)
            site_count = int(payload.get("site_count", 0) or 0)
            return (
                episode_count >= self.burst_episode_threshold
                or site_count >= self.burst_site_threshold
            )
        return True

    @staticmethod
    def _matches_all_tasks_complete_payload(payload: object) -> bool:
        if payload is None:
            return True
        if isinstance(payload, bool):
            return payload
        if isinstance(payload, Mapping):
            total = payload.get("total", 1)
            if isinstance(total, int) and total <= 0:
                return False
            remaining = payload.get("remaining", 0)
            if isinstance(remaining, int) and remaining != 0:
                return False
            completed = payload.get("completed", True)
            if isinstance(completed, bool):
                if not completed:
                    return False
            elif isinstance(completed, int):
                if completed < int(total):
                    return False
            job_successful = payload.get("job_successful", payload.get("all_successful", True))
            return bool(job_successful)
        if hasattr(payload, "completed") and hasattr(payload, "job_successful"):
            return bool(payload.completed and payload.job_successful)
        return bool(payload)

    def _dispatch(self, event: CutinEvent) -> bool:
        spec = self._specs[event]

        # 1. Fallback state machine guard (reducedMotion / stageUnavailable / disabled => no-op).
        if fallback_reason := self._fallback_fsm.suppression_reason:
            self.cutin_suppressed.emit(spec.event.value, fallback_reason)
            return False

        # 2. Minimized / inactive / occluded silence guard (trigger count remains 0).
        if silence_reason := self._silence_reason():
            self.cutin_suppressed.emit(spec.event.value, silence_reason)
            return False

        # 3. Per-trigger-class 180s cooldown lock.
        now = self._clock()
        last_fired = self._last_fired_at.get(event)
        if last_fired is not None and (now - last_fired) < (spec.cooldown_sec - 1e-9):
            self.cutin_suppressed.emit(spec.event.value, "cooldown_active")
            return False

        self._last_fired_at[event] = now
        self._trigger_count += 1
        self._event_trigger_counts[event] += 1
        self._emit_cutin(spec)
        return True

    def _emit_cutin(self, spec: CutinSpec) -> None:
        if not self._fallback_fsm.can_emit_cutin:
            raise FallbackStateViolationError(
                f"Cut-in emission blocked by fallback state {self._fallback_fsm.state.value}"
            )
        self._event_signals[spec.event].emit(spec.event.value, spec.duration_sec)
        self.cutin_triggered.emit(spec.event.value, spec.duration_sec)
