# Copyright (c) 2026 IQ.Lvbs. All rights reserved.
from dataclasses import dataclass

from iqpilot.cereal import custom, log

_CONTROL_STATES = log.TalosState.OpenpilotState
_LATERAL_STATES = custom.AlwaysOnLateral.AlwaysOnLateralState
_AXIS_STATUS = {
  (False, False): "disengaged",
  (True, False): "lat_only",
  (False, True): "long_only",
  (True, True): "engaged",
}


@dataclass(frozen=True, slots=True)
class EngagementDisplay:
  status: str
  phase: str


EPS_DROP_S = 0.5
EPS_RECENT_REQUEST_S = 0.5
# controlsd withholds latActive for 1 s after a steering fault clears
EPS_REFUSAL_HOLD_S = 1.5


EPS_STEERING = ("unknown", "steering", "notSteering", "refused")


class EpsDisplay:
  def __init__(self):
    self.reset()

  def reset(self) -> None:
    self.confirmed = False
    self.missing_since: float | None = None
    self.requested_at: float | None = None
    self.hold_until: float | None = None

  def lateral_off(self, eps: str, requested: bool, engaged: bool, now: float) -> bool:
    if not engaged:
      self.reset()
      return False
    if eps == "unknown":
      requested_at = now if requested else self.requested_at
      self.reset()
      self.requested_at = requested_at
      return False
    if eps == "steering":
      self.reset()
      self.confirmed = True
    if requested:
      self.requested_at = now
    if eps == "steering":
      return False
    recent = self.requested_at is not None and now - self.requested_at <= EPS_RECENT_REQUEST_S
    if eps == "refused" and (self.hold_until is not None or recent):
      self.hold_until = now + EPS_REFUSAL_HOLD_S
      self.confirmed = False
    if self.hold_until is not None and now < self.hold_until:
      return True
    self.hold_until = None
    if not requested:
      self.missing_since = None
      return False
    if not self.confirmed:
      return True
    if self.missing_since is None:
      self.missing_since = now
    if now - self.missing_since < EPS_DROP_S:
      return False
    self.confirmed = False
    return True


def resolve_engagement_display(controls, iq_state, events, lateral_off: bool = False) -> EngagementDisplay:
  guidance = iq_state.aol
  driver_intervention = controls.state == _CONTROL_STATES.overriding and (
    not guidance.available or any(event.overrideLongitudinal for event in events)
  )
  suspended = (
    controls.state == _CONTROL_STATES.preEnabled,
    driver_intervention,
    guidance.state in (_LATERAL_STATES.paused, _LATERAL_STATES.overriding),
  )
  if any(suspended):
    return EngagementDisplay("override", "standby")

  longitudinal = bool(controls.enabled)
  lateral = (bool(guidance.enabled) if guidance.available else longitudinal) and not lateral_off
  phase = "active" if longitudinal or guidance.enabled else "standby"
  return EngagementDisplay(_AXIS_STATUS[lateral, longitudinal], phase)
