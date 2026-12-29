import math
from dataclasses import dataclass
import time
from collections.abc import Callable
from pathlib import Path

REMOVED_PARAMS = (
  "IQAndroidNav",
  "IQAndroidNavApp",
  "IQAndroidNavEmail",
  "IQAndroidNavPassword",
  "IQAndroidNavStatus",
  "IQEdgeGuard",
  "IQGasOverrideBoost",
  "IQLatJerkGain",
  "IQNavAssistDev",
  "IQNavReportCrash",
  "IQNavReportHazard",
  "IQNavReportPolice",
  "IQReasoningGrounded",
  "IQTailscaleSSH",
  "NeuralNetworkFeedForward",
)
REMOVED_PREFERENCES = ("IQSteeringTurnGuards",)


def cleanup_legacy_ui_params(params) -> None:
  param_dir = Path(params.get_param_path())
  for name in REMOVED_PARAMS:
    (param_dir / name).unlink(missing_ok=True)
  preferences = param_dir.parent / "iqpilot_preferences" / param_dir.name
  for name in REMOVED_PREFERENCES:
    (preferences / name).unlink(missing_ok=True)


def interactivity_timeout_default(*, big_ui: bool, ignition: bool, night: bool) -> int:
  if not ignition:
    return 30
  if night:
    return 15
  return 10 if big_ui else 5


DISPLAY_BRIGHTNESS_VALUES = {**{i: (i + 1) * 5 for i in range(20)}, 20: 0}
SLEEP_TIMER_VALUES = {0: 0, 1: 30, 2: 60, 3: 120}
LONGITUDINAL_MODE_VALUES = (0, 3)
NO_NUDGE_WARNING = "IQ.Pilot does not check blind spots. Always check your blind spot before requesting a lane change."


def _monotonic() -> float:
  return time.monotonic()


class DisplayIdleTimer:
  def __init__(self, clock: Callable[[], float] = _monotonic):
    self._clock = clock
    self._delay: float | None = None
    self._deadline: float | None = None
    self._visible = True
    self._alert = False

  def configure(self, delay: float | None) -> None:
    if delay != self._delay:
      self._delay = delay
      self.wake()

  def set_visible(self, visible: bool) -> None:
    self._visible = visible
    if not visible:
      self._alert = False
    self.wake()

  def set_alert(self, active: bool) -> None:
    changed = self._alert != active
    self._alert = active
    if active or changed:
      self.wake()

  def wake(self) -> None:
    self._deadline = self._clock() + self._delay if self._visible and self._delay is not None else None

  @property
  def expired(self) -> bool:
    return self._visible and not self._alert and self._deadline is not None and self._clock() >= self._deadline


@dataclass(frozen=True, slots=True)
class RenderPreferences:
  camera_offset: float = 0.0
  ambient_tracks: bool = False

  @classmethod
  def read(cls, params, *, has_active_model: bool):
    offset = 0.0
    if has_active_model:
      try:
        offset = float(params.get('CameraOffset', return_default=True))
      except (TypeError, ValueError):
        pass
    return cls(camera_offset=offset if math.isfinite(offset) else 0.0,
               ambient_tracks=bool(params.get('AmbientTrackDots', return_default=True)))
