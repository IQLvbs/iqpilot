"""

Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms

"""
from collections import namedtuple

from iqdbc.car import structs
from iqdbc.car.interfaces import CarStateBase

_MAX_STEERING_ANGLE = 90.0

AolDataIQ = namedtuple("AolDataIQ", ["lka_icon_states", "lat_active"])


class AolCarController:
  def __init__(self):
    self.aol = AolDataIQ(False, False)

  def update(self, CC: structs.CarControl, CC_IQ: structs.IQCarControl, CS: CarStateBase) -> None:
    prev_active = self.aol.lat_active
    if CC_IQ.aol.available:
      lat_active = CC.latActive and abs(CS.out.steeringAngleDeg) < _MAX_STEERING_ANGLE
      lka_icon = prev_active
    else:
      lat_active = CC.latActive
      lka_icon = CC.enabled
    self.aol = AolDataIQ(lka_icon, lat_active)
