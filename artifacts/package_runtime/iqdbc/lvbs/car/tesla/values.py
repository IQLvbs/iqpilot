"""
Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms
"""
from enum import IntFlag


class TeslaFlagsIQ(IntFlag):
  HAS_VEHICLE_BUS = 1
  COOP_STEERING = 2
  FSD_VISUALIZATION = 4
  NAV_BLINKERS = 8


class TeslaSafetyFlagsIQ:
  HAS_VEHICLE_BUS = 1
  FSD_VISUALIZATION = 2
  NAV_BLINKERS = 4
