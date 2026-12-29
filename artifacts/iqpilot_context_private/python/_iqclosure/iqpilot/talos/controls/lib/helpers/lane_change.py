"""
Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms
"""
from iqpilot.cereal import custom, log

from iqpilot.common.params import Params
from iqpilot.common.realtime import DT_MDL

_ManeuverType = custom.IQNavState.ManeuverType
_NavDirection = custom.NavDirection


class AutoLaneChangeMode:
  OFF = -1
  NUDGE = 0
  NUDGELESS = 1
  HALF_SECOND = 2
  ONE_SECOND = 3
  TWO_SECONDS = 4
  THREE_SECONDS = 5


LANE_CHANGE_DELAYS = {
  AutoLaneChangeMode.NUDGELESS: 0.05,
  AutoLaneChangeMode.HALF_SECOND: 0.5,
  AutoLaneChangeMode.ONE_SECOND: 1.0,
  AutoLaneChangeMode.TWO_SECONDS: 2.0,
  AutoLaneChangeMode.THREE_SECONDS: 3.0,
}


class IQLaneSwapController:
  def __init__(self, desire_helper):
    self._hub = desire_helper
    self._params = Params()
    self._tick = 0
    self.lane_change_wait_timer = 0.0
    self.lane_change_delay = 0.0
    self.prev_brake_pressed = False
    self.prev_lane_change = False
    self.auto_lane_change_allowed = False
    self._read_params()

  def _read_params(self) -> None:
    self.lane_change_bsm_delay = self._params.get_bool("IQLaneChangeBsmDelay")
    self.lane_change_set_timer = self._params.get("IQLaneChangeTimer", return_default=True)

  def update_params(self) -> None:
    if self._tick % 50 == 0:
      self._read_params()
    self._tick += 1

  def update_lane_change(self, blindspot_detected: bool, brake_pressed: bool) -> None:
    self.prev_brake_pressed |= bool(brake_pressed)
    preset = self.lane_change_set_timer
    self.lane_change_delay = LANE_CHANGE_DELAYS.get(preset, 0.0)
    self.lane_change_wait_timer += DT_MDL
    if self.lane_change_bsm_delay and blindspot_detected and self.lane_change_delay > 0.0:
      self.lane_change_wait_timer = -1.0 if preset == AutoLaneChangeMode.NUDGELESS else self.lane_change_delay - 1.0
    self.auto_lane_change_allowed = (preset not in (AutoLaneChangeMode.OFF, AutoLaneChangeMode.NUDGE)
                                     and not self.prev_brake_pressed and not self.prev_lane_change
                                     and self.lane_change_wait_timer > self.lane_change_delay)

  def update_state(self) -> None:
    if self._hub.lane_change_state == log.LaneChangeState.laneChangeStarting:
      self.prev_lane_change = True
    if self._hub.lane_change_state == log.LaneChangeState.off and self._hub.lane_change_direction == log.LaneChangeDirection.none:
      self.lane_change_wait_timer = 0.0
      self.prev_brake_pressed = False
      self.prev_lane_change = False


class NavExitLaneChangeController:
  def __init__(self, enable_bsm: bool):
    self._params = Params()
    self._enable_bsm = bool(enable_bsm)
    self.enabled = self._read_enabled()
    self._tick = 0
    self.active = False
    self.direction = log.LaneChangeDirection.none
    self.auto_allowed = False

  def _read_enabled(self) -> bool:
    try:
      return self._params.get_bool("NavExitLaneChange")
    except Exception:
      return False

  def update_params(self) -> None:
    if self._tick % 50 == 0:
      self.enabled = self._read_enabled()
    self._tick += 1

  @staticmethod
  def _raw(value):
    return getattr(value, "raw", value)

  def update(self, nav_state, carstate) -> None:
    self.active = False
    self.direction = log.LaneChangeDirection.none
    self.auto_allowed = False

    if not self.enabled or nav_state is None or not getattr(nav_state, "active", False):
      return

    requested = self._requested_direction(nav_state)
    if requested != log.LaneChangeDirection.none:
      self.direction = requested
      self.active = True
      return

    if not getattr(nav_state, "nextManeuverValid", False):
      return
    if self._raw(getattr(nav_state, "nextManeuverType", _ManeuverType.none)) != int(_ManeuverType.exit):
      return
    distance = float(getattr(nav_state, "nextManeuverDistance", 0.0))
    if not 0.0 < distance <= float(getattr(nav_state, "exitCommitDistance", 0.0)):
      return

    direction = self._raw(getattr(nav_state, "nextManeuverDirection", _NavDirection.none))
    if direction == int(_NavDirection.left):
      self.direction = log.LaneChangeDirection.left
    elif direction == int(_NavDirection.right):
      self.direction = log.LaneChangeDirection.right
    else:
      return

    self.active = True
    blindspot = carstate.leftBlindspot if self.direction == log.LaneChangeDirection.left else carstate.rightBlindspot
    self.auto_allowed = (not blindspot) if self._enable_bsm else False

  def _requested_direction(self, nav_state):
    if not getattr(nav_state, "shouldSendLaneChangeDesire", False):
      return log.LaneChangeDirection.none
    direction = self._raw(getattr(nav_state, "navLaneChangeDesireDirection", _NavDirection.none))
    if direction == int(_NavDirection.left):
      return log.LaneChangeDirection.left
    if direction == int(_NavDirection.right):
      return log.LaneChangeDirection.right
    return log.LaneChangeDirection.none
