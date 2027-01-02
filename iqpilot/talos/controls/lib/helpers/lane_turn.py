"""
Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms
"""

from __future__ import annotations

from iqpilot.cereal import custom
from iqpilot.common.constants import CV
from iqpilot.common.params import Params

TurnDirection = custom.IQTurnSignalDirection

TURN_TRIGGER_MPS = 20 * CV.MPH_TO_MS
TURN_SPEED_GATE_MPS = TURN_TRIGGER_MPS
LANE_CHANGE_SPEED_MIN = TURN_SPEED_GATE_MPS


class TurnSignalPlanner:
  _REFRESH_STRIDE = 50

  def __init__(self, desire_hub):
    self._params = Params()
    self._refresh_tick = 0
    self._lane_change_left = False
    self._lane_change_right = False
    self._turn_direction = TurnDirection.none
    self.reload_setup()

  def reload_setup(self):
    self._enabled = self._params.get_bool("IQLaneTurnDesire")
    self._speed_gate = TURN_TRIGGER_MPS

  def heartbeat(self) -> None:
    if self._refresh_tick % self._REFRESH_STRIDE == 0:
      self.reload_setup()
    self._refresh_tick += 1

  def sample(self, blocked_l: bool = False, blocked_r: bool = False, blink_l: bool = False, blink_r: bool = False,
             speed_mps: float = 0.0) -> None:
    suppress_until_release = (blink_l and blink_r) or speed_mps >= self._speed_gate
    self._lane_change_left = blink_l and (self._lane_change_left or suppress_until_release)
    self._lane_change_right = blink_r and (self._lane_change_right or suppress_until_release)
    if blink_l and not self._lane_change_left and not blocked_l:
      self._turn_direction = TurnDirection.turnLeft
    elif blink_r and not self._lane_change_right and not blocked_r:
      self._turn_direction = TurnDirection.turnRight
    else:
      self._turn_direction = TurnDirection.none

  def output(self):
    return self._turn_direction if self._enabled else TurnDirection.none

  @property
  def enabled(self):
    return self._enabled

  @enabled.setter
  def enabled(self, value):
    self._enabled = bool(value)

  @property
  def speed_gate(self):
    return self._speed_gate

  @speed_gate.setter
  def speed_gate(self, value):
    self._speed_gate = float(value)

  @property
  def turn_direction(self):
    return self._turn_direction

  @turn_direction.setter
  def turn_direction(self, value):
    self._turn_direction = value


class IQNavTurnController(TurnSignalPlanner):
  def __init__(self, desire_helper):
    super().__init__(desire_helper)

  def read_params(self):
    self.reload_setup()

  def update_params(self) -> None:
    self.heartbeat()

  def update_lane_turn(self, blindspot_left: bool, blindspot_right: bool, left_blinker: bool, right_blinker: bool,
                       v_ego: float) -> None:
    self.sample(blocked_l=blindspot_left, blocked_r=blindspot_right, blink_l=left_blinker, blink_r=right_blinker, speed_mps=v_ego)

  def get_turn_direction(self):
    return self.output()

  @property
  def lane_turn_value(self):
    return self.speed_gate

  @lane_turn_value.setter
  def lane_turn_value(self, value):
    self.speed_gate = value
