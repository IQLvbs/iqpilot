"""
Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms
"""
import math
from enum import StrEnum

from iqdbc.car import Bus, create_button_events, structs
from iqdbc.can.parser import CANParser
from iqdbc.car.common.conversions import Conversions as CV
from iqdbc.car.tesla.values import DBC, CANBUS, TeslaFlags
from iqdbc.lvbs.car.tesla.values import TeslaFlagsIQ
from iqdbc.lvbs.car.tesla.vehicle_gps import OPTIONAL_MESSAGES, VEHICLE_GPS_CARS, read_vehicle_gps

BMS_SOC_MESSAGE = "ID292BMS_SOC"
RANGE_MESSAGE = "ID33AUI_rangeSOC"
HV_BATTERY_MESSAGE = "ID132HVBattAmpVolt"
# a NaN frequency keeps a frame out of canValid, so cars that never send it do not fault
BATTERY_MESSAGES = [(name, math.nan) for name in (BMS_SOC_MESSAGE, RANGE_MESSAGE, HV_BATTERY_MESSAGE)]
MILES_TO_KM = 1.609344

ButtonType = structs.CarState.ButtonEvent.Type


class IQCarState:
  def __init__(self, CP: structs.CarParams, CP_IQ: structs.IQCarParams):
    self.CP = CP
    self.CP_IQ = CP_IQ

    self.infotainment_3_finger_press = 0
    self.vehicle_bus_available = bool(CP_IQ.flags & TeslaFlagsIQ.HAS_VEHICLE_BUS)

  def update(self, ret: structs.CarState, ret_iq: structs.IQCarState, can_parsers: dict[StrEnum, CANParser]) -> None:
    if self.CP_IQ.flags & TeslaFlagsIQ.HAS_VEHICLE_BUS and Bus.adas in can_parsers:
      cp_adas = can_parsers[Bus.adas]

      odometer_km = float(cp_adas.vl["ID3B6UI_odometer"].get("UI_odometer", 0.0))
      if 0.0 < odometer_km < 4294967.296:
        self.vehicle_bus_available = True
        ret.odometer = odometer_km

      if self.CP.carFingerprint in VEHICLE_GPS_CARS:
        ret_iq.vehicleGps = read_vehicle_gps(cp_adas, cp_adas.last_nonempty_nanos)

    if self.vehicle_bus_available and Bus.adas in can_parsers:
      cp_adas = can_parsers[Bus.adas]

      prev_infotainment_3_finger_press = self.infotainment_3_finger_press
      self.infotainment_3_finger_press = int(cp_adas.vl["UI_status2"]["UI_activeTouchPoints"])

      ret.buttonEvents = [*ret.buttonEvents,
                          *create_button_events(self.infotainment_3_finger_press, prev_infotainment_3_finger_press,
                                                {3: ButtonType.lkas})]

      self._update_battery(ret, cp_adas)

    cp_party = can_parsers[Bus.party]
    cp_ap_party = can_parsers[Bus.ap_party]

    if not (self.CP.flags & TeslaFlags.HW4_GEN2):
      speed_units = self.can_define.dv["DI_state"]["DI_speedUnits"].get(int(cp_party.vl["DI_state"]["DI_speedUnits"]), None)
      speed_limit = cp_ap_party.vl["DAS_status"]["DAS_fusedSpeedLimit"]
      if self.can_define.dv["DAS_status"]["DAS_fusedSpeedLimit"].get(int(speed_limit), None) in ["NONE", "UNKNOWN_SNA"]:
        ret_iq.speedLimit = 0
      else:
        if speed_units == "KPH":
          ret_iq.speedLimit = speed_limit * CV.KPH_TO_MS
        elif speed_units == "MPH":
          ret_iq.speedLimit = speed_limit * CV.MPH_TO_MS

  @staticmethod
  def _seen(cp_adas: CANParser, message: str) -> bool:
    return max(cp_adas.ts_nanos[message].values()) > 0

  def _update_battery(self, ret: structs.CarState, cp_adas: CANParser) -> None:
    battery = ret.batteryDetails

    if self._seen(cp_adas, BMS_SOC_MESSAGE):
      soc = float(cp_adas.vl[BMS_SOC_MESSAGE]["SOCUI292"])
      if 0.0 <= soc <= 100.0:
        ret.fuelGauge = soc / 100.0
        battery.soc = soc

    if self._seen(cp_adas, RANGE_MESSAGE):
      range_mi = float(cp_adas.vl[RANGE_MESSAGE]["UI_Range"])
      if 1.0 <= range_mi <= 1000.0:
        battery.rangeKm = range_mi * MILES_TO_KM

    if self._seen(cp_adas, HV_BATTERY_MESSAGE):
      voltage = float(cp_adas.vl[HV_BATTERY_MESSAGE]["BattVoltage132"])
      if 200.0 <= voltage <= 500.0:
        current = float(cp_adas.vl[HV_BATTERY_MESSAGE]["BattCurrent132"])
        battery.voltage = voltage
        battery.current = current
        battery.power = voltage * current / 1000.0

  @staticmethod
  def get_parser(CP: structs.CarParams, CP_IQ: structs.IQCarParams) -> dict[StrEnum, CANParser]:
    messages = {}

    if CP_IQ.flags & TeslaFlagsIQ.HAS_VEHICLE_BUS and Bus.adas in DBC[CP.carFingerprint]:
      optional = [*BATTERY_MESSAGES, *(OPTIONAL_MESSAGES if CP.carFingerprint in VEHICLE_GPS_CARS else [])]
      messages[Bus.adas] = CANParser(DBC[CP.carFingerprint][Bus.adas], optional, CANBUS.vehicle)

    return messages
