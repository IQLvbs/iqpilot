"""
Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms
"""
import math

from iqdbc.can.parser import CANParser
from iqdbc.car import structs
from iqdbc.car.common.conversions import Conversions as CV
from iqdbc.car.tesla.values import CAR

VEHICLE_GPS_CARS = (CAR.TESLA_MODEL_3, CAR.TESLA_MODEL_Y)
SPEED_MESSAGE = "ID373UI_gpsVehicleSpeed"
# Tesla firmware moved position from 0x04F to 0x309 in mid-2026; older firmware sends unrelated zero-accuracy data on 0x309
POSITION_MESSAGES = (("ID04FUI_gpsPosition", "04F"), ("ID309UI_gpsPosition", "309"))
# a NaN frequency keeps a frame out of canValid, so cars that never send it do not fault
OPTIONAL_MESSAGES = [(name, math.nan) for name in (SPEED_MESSAGE, *(message for message, _ in POSITION_MESSAGES))]

MAX_FRAME_AGE_NS = 2_500_000_000
ACCURACY_SNA_M = 25.4
HDOP_SNA = 25.5


def _fresh(cp: CANParser, message: str, now_nanos: int) -> int:
  seen = max(cp.ts_nanos[message].values())
  return seen if seen > 0 and 0 <= now_nanos - seen <= MAX_FRAME_AGE_NS else 0


def read_vehicle_gps(cp: CANParser, now_nanos: int) -> structs.IQCarState.VehicleGps:
  ret = structs.IQCarState.VehicleGps()
  if not _fresh(cp, SPEED_MESSAGE, now_nanos):
    return ret

  motion = cp.vl[SPEED_MESSAGE]
  heading = motion["UI_gpsVehicleHeading373"]
  if motion["UI_gpsNmeaMIA373"] or not 0.0 < motion["UI_gpsHDOP373"] < HDOP_SNA - 0.05 or not 0.0 <= heading <= 360.0:
    return ret

  for message, suffix in POSITION_MESSAGES:
    seen = _fresh(cp, message, now_nanos)
    if not seen:
      continue
    position = cp.vl[message]
    latitude = position[f"UI_gpsLatitude{suffix}"]
    longitude = position[f"UI_gpsLongitude{suffix}"]
    accuracy = position[f"UI_gpsAccuracy{suffix}"]
    if not 0.0 < accuracy < ACCURACY_SNA_M - 0.05 or not (abs(latitude) <= 90.0 and abs(longitude) <= 180.0) or latitude == longitude == 0.0:
      continue

    ret.valid = True
    ret.sampleNanos = seen
    ret.latitude = latitude
    ret.longitude = longitude
    ret.horizontalAccuracy = accuracy
    ret.speed = motion["UI_gpsVehicleSpeed373"] * CV.KPH_TO_MS
    ret.bearingDeg = heading % 360.0
    break

  return ret
