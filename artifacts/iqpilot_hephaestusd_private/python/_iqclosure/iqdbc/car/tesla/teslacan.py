from iqdbc.car.common.conversions import Conversions as CV
from iqdbc.car.tesla.values import CANBUS, CarControllerParams, TeslaFlags
from iqdbc.car import DT_CTRL

BODY_CONTROLS_ADDR = 0x3E9
TURN_INDICATOR_LEFT = 1
TURN_INDICATOR_RIGHT = 2
TURN_INDICATOR_CANCEL = 3
TURN_REASON_NAV_LANE_CHANGE = 1
TURN_REASON_CANCEL_LANE_CHANGE = 4


class TeslaCAN:
  def __init__(self, CP, packer):
    self.CP = CP
    self.packer = packer
    self.l_jerk = 0.0

  def create_steering_control(self, angle, enabled, control_type):
    control_type = control_type if enabled else 0
    if self.CP.flags & TeslaFlags.LEGACY_DAS_STEERING:
      control_type <<= 1

    values = {
      "DAS_steeringAngleRequest": -angle,
      "DAS_steeringHapticRequest": 0,
      "DAS_steeringControlType": control_type,
    }

    return self.packer.make_can_msg("DAS_steeringControl", CANBUS.party, values)

  def create_longitudinal_command(self, acc_state, accel, counter, v_ego, active, cruise_override, set_speed_kph=None):
    from iqdbc.car.interfaces import V_CRUISE_MAX

    set_speed = max(v_ego * CV.MS_TO_KPH, 0)
    if active:
      self.l_jerk = 0.0 if cruise_override else min(
        self.l_jerk + CarControllerParams.JERK_UP * DT_CTRL * 4,
        CarControllerParams.JERK_LIMIT_MAX,
      )
    else:
      self.l_jerk = 0.0

    accel_min = accel
    accel_max = max(accel, 0)
    jerk_min = CarControllerParams.JERK_LIMIT_MIN
    jerk_max = self.l_jerk

    if active:
      set_speed = 0 if accel < 0 else V_CRUISE_MAX
      if set_speed_kph is not None and accel >= 0:
        set_speed = max(0.0, min(V_CRUISE_MAX, float(set_speed_kph)))

    values = {
      "DAS_setSpeed": set_speed,
      "DAS_accState": acc_state,
      "DAS_aebEvent": 0,
      "DAS_jerkMin": jerk_min,
      "DAS_jerkMax": jerk_max,
      "DAS_accelMin": accel_min,
      "DAS_accelMax": accel_max,
      "DAS_controlCounter": counter,
    }
    return self.packer.make_can_msg("DAS_control", CANBUS.party, values)

  def create_steering_allowed(self):
    values = {
      "APS_eacAllow": 1,
    }

    return self.packer.make_can_msg("APS_eacMonitor", CANBUS.party, values)

  def create_body_controls(self, stock_dat, left_blinker, right_blinker, cancel=False):
    dat = bytearray(stock_dat)
    if len(dat) < 8:
      dat.extend(b"\x00" * (8 - len(dat)))

    if left_blinker or right_blinker:
      turn_req = TURN_INDICATOR_LEFT if left_blinker else TURN_INDICATOR_RIGHT
      dat[1] = (dat[1] & ~0x07) | turn_req
      dat[2] = (dat[2] & ~0x3C) | (TURN_REASON_NAV_LANE_CHANGE << 2)
    elif cancel:
      dat[1] = (dat[1] & ~0x07) | TURN_INDICATOR_CANCEL
      dat[2] = (dat[2] & ~0x3C) | (TURN_REASON_CANCEL_LANE_CHANGE << 2)

    counter = ((dat[6] >> 4) + 1) & 0x0F
    dat[6] = (dat[6] & ~0xF0) | (counter << 4)

    checksum = (BODY_CONTROLS_ADDR & 0xFF) + ((BODY_CONTROLS_ADDR >> 8) & 0xFF)
    for i in range(7):
      checksum += dat[i]
    dat[7] = checksum & 0xFF

    return BODY_CONTROLS_ADDR, bytes(dat[:8]), CANBUS.vehicle


def tesla_checksum(address: int, sig, d: bytearray) -> int:
  checksum = (address & 0xFF) + ((address >> 8) & 0xFF)
  checksum_byte = sig.start_bit // 8
  for i in range(len(d)):
    if i != checksum_byte:
      checksum += d[i]
  return checksum & 0xFF
