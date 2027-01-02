"""

Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms

"""
from enum import StrEnum

from iqdbc.car import Bus, structs
from iqdbc.car.subaru.values import SubaruFlags
from iqdbc.lvbs.aol_base import AolCarStateBase
from iqdbc.can.parser import CANParser

_LKAS = structs.CarState.ButtonEvent.Type.lkas

_DASH_ON = 1
_DASH_OFF = 2


class AolCarState(AolCarStateBase):
  def update_aol(self, ret: structs.CarState, can_parsers: dict[StrEnum, CANParser]) -> None:
    if self.CP.flags & SubaruFlags.PREGLOBAL:
      return

    self.prev_lkas_button = self.lkas_button
    self.lkas_button = can_parsers[Bus.cam].vl["ES_LKAS_State"]["LKAS_Dash_State"]

    if self._is_toggle_edge():
      ret.buttonEvents = [*ret.buttonEvents, structs.CarState.ButtonEvent(type=_LKAS, pressed=True)]

  def _is_toggle_edge(self) -> bool:
    if self.lkas_button == self.prev_lkas_button:
      return False
    return not (self.prev_lkas_button == _DASH_OFF and self.lkas_button == _DASH_ON)
