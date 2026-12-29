import numpy as np
from iqdbc.can import CANPacker
from iqdbc.car import Bus, DT_CTRL
from iqdbc.car.lateral import apply_steer_angle_limits_simple
from iqdbc.car.interfaces import CarControllerBase
from iqdbc.car.tesla.teslacan import TeslaCAN
from iqdbc.car.tesla.teslacan_legacy import TeslaCANLegacy
from iqdbc.car.tesla.values import CAR, CarControllerParams, LEGACY_CARS, LEGACY_HW1_CARS, STEER_THRESHOLD, get_legacy_canbus
from iqdbc.car.vehicle_model import VehicleModel
from iqpilot.talos.car.cruise import get_set_speed_kph_from_params
from iqdbc.lvbs.car.tesla.torque_blend import TorqueBlendController
from iqdbc.lvbs.car.tesla.values import TeslaFlagsIQ


TORQUE_ANGLE_DRIVER_RECOVERY_SEC = 0.8
TORQUE_ANGLE_DRIVER_HOLD_SEC = 0.3


def get_safety_CP():
  from iqdbc.car.tesla.interface import CarInterface
  return CarInterface.get_non_essential_params("TESLA_MODEL_Y")


BLINKER_CANCEL_FRAMES = int(1.5 / DT_CTRL)
BLINKER_FAULT_WINDOW_FRAMES = int(3.0 / DT_CTRL)
BLINKER_DISABLED_ALERT_FRAMES = int(5.0 / DT_CTRL)


class CarController(CarControllerBase):
  CCP = CarControllerParams

  def __init__(self, dbc_names, CP, CP_IQ):
    CarControllerBase.__init__(self, dbc_names, CP, CP_IQ)
    try:
      from iqpilot.system.proprietary_runtime._verified_import import import_verified_module
      alc = import_verified_module("iqpilot_alc_private", "iqpilot_private.konn3kt.iqlvbs.alc")
      self._shape_steering_angle = getattr(alc, "shape_tesla_steering_angle", None)
    except Exception:
      self._shape_steering_angle = None
    self.coop_steer = TorqueBlendController()
    self.apply_angle_last = 0
    self.desired_angle_last = 0.0
    self.torque_angle_driver_time = 0.0
    self.packer = CANPacker(dbc_names[Bus.party])
    self.tesla_can = TeslaCAN(CP, self.packer)
    self.apply_accel_last = 0.0

    self.VM = VehicleModel(get_safety_CP())

    self.nav_blinkers = bool(CP_IQ.flags & TeslaFlagsIQ.NAV_BLINKERS)
    self.body_controls_counter_last = -1
    self.blinker_request_prev = False
    self.blinker_cancel_frame = 0
    self.blinker_owned_left = False
    self.blinker_owned_right = False
    self.blinker_last_tx_frame = None
    self.blinker_fault_prev = True
    self.nav_blinkers_disabled = False
    self.nav_blinkers_disabled_frame = 0

    self.legacy = CP.carFingerprint in LEGACY_CARS
    if self.legacy:
      from iqdbc.car.tesla.interface import CarInterface
      canbus = get_legacy_canbus(CP.carFingerprint)
      packers = {canbus.party: CANPacker(dbc_names[Bus.party]), canbus.powertrain: CANPacker(dbc_names[Bus.pt])}
      self.tesla_can_legacy = TeslaCANLegacy(packers, canbus)
      self.VM = VehicleModel(CarInterface.get_non_essential_params(CAR.TESLA_MODEL_S_HW3))

  def steering_target(self, desired_angle, CS, lat_active):
    self.desired_angle_last = apply_steer_angle_limits_simple(
      desired_angle, self.desired_angle_last, CS.out.vEgoRaw, CS.out.steeringAngleDeg,
      lat_active, CarControllerParams, self.VM, limit_rate=True,
    )
    if self._shape_steering_angle is not None:
      if CS.out.steeringPressed or abs(CS.out.steeringTorque) > STEER_THRESHOLD:
        self.torque_angle_driver_time = TORQUE_ANGLE_DRIVER_RECOVERY_SEC + TORQUE_ANGLE_DRIVER_HOLD_SEC
      else:
        self.torque_angle_driver_time = max(0.0, self.torque_angle_driver_time - DT_CTRL * CarControllerParams.STEER_STEP)
      weight = 1.0 - min(1.0, self.torque_angle_driver_time / TORQUE_ANGLE_DRIVER_RECOVERY_SEC)
      feedback_active = lat_active and weight > 0.0
      shaped_angle = self._shape_steering_angle(self, CS, self.desired_angle_last, feedback_active)
      if feedback_active:
        return self.desired_angle_last + weight * (shaped_angle - self.desired_angle_last)
    return self.desired_angle_last

  def update_legacy(self, CC, CS):
    actuators = CC.actuators
    can_sends = []

    lat_active = CC.latActive and CS.hands_on_level < 3

    if self.frame % CarControllerParams.STEER_STEP == 0:
      desired_angle = self.steering_target(actuators.steeringAngleDeg, CS, lat_active)
      self.apply_angle_last = apply_steer_angle_limits_simple(
        desired_angle, self.apply_angle_last, CS.out.vEgoRaw, CS.out.steeringAngleDeg,
        lat_active, CarControllerParams, self.VM, limit_rate=True,
      )
      counter = (self.frame // CarControllerParams.STEER_STEP) % 16
      can_sends.append(self.tesla_can_legacy.create_steering_control(counter, self.apply_angle_last, lat_active))

    if self.frame % 10 == 0 and self.CP.carFingerprint not in LEGACY_HW1_CARS:
      counter = (self.frame // 10) % 16
      can_sends.append(self.tesla_can_legacy.create_steering_allowed(counter))

    if self.frame % 4 == 0:
      state = 13 if CC.cruiseControl.cancel else 4
      accel = float(np.clip(actuators.accel, CarControllerParams.ACCEL_MIN, CarControllerParams.ACCEL_MAX))
      counter = (self.frame // 4) % 8
      can_sends.append(self.tesla_can_legacy.create_longitudinal_command(state, accel, counter, CS.out.vEgo, CC.longActive, CS.out.gasPressed))

    new_actuators = actuators.as_builder()
    new_actuators.steeringAngleDeg = self.apply_angle_last

    self.frame += 1
    return new_actuators, can_sends

  def update(self, CC, CC_IQ, CS, now_nanos):
    if self.legacy:
      return self.update_legacy(CC, CS)

    actuators = CC.actuators
    can_sends = []

    lat_active = CC.latActive and CS.hands_on_level < 3

    if self.frame % CarControllerParams.STEER_STEP == 0:
      desired_angle = self.steering_target(actuators.steeringAngleDeg, CS, lat_active)
      self.apply_angle_last = self.desired_angle_last
      can_sends.append(self.tesla_can.create_steering_control(*self.coop_steer.update(desired_angle, lat_active, self.CP_IQ, CS, self.VM)))

    if self.frame % 10 == 0:
      can_sends.append(self.tesla_can.create_steering_allowed())

    if self.CP.openpilotLongitudinalControl:
      if self.frame % 4 == 0:
        state = 13 if CC.cruiseControl.cancel else 4
        accel = float(np.clip(actuators.accel, CarControllerParams.ACCEL_MIN, CarControllerParams.ACCEL_MAX))
        if not CC.longActive:
          accel = 0.
        self.apply_accel_last = accel
        cntr = (self.frame // 4) % 8
        set_speed_kph = get_set_speed_kph_from_params(CC_IQ.params)
        can_sends.append(self.tesla_can.create_longitudinal_command(state, accel, cntr, CS.out.vEgo, CC.longActive,
                                                                    CS.cruise_override, set_speed_kph=set_speed_kph))

    else:
      if CC.cruiseControl.cancel:
        cntr = (CS.das_control["DAS_controlCounter"] + 1) % 8
        can_sends.append(self.tesla_can.create_longitudinal_command(13, 0, cntr, CS.out.vEgo, False, True))

    if self.nav_blinkers:
      can_sends.extend(self.update_nav_blinkers(CC, CS))

    new_actuators = actuators.as_builder()
    new_actuators.steeringAngleDeg = self.apply_angle_last
    new_actuators.accel = self.apply_accel_last
    new_actuators.curvature = float(self.coop_steer.debug_angle_desired_limited)
    new_actuators.torque = float(self.coop_steer.override_angle_accu)

    self.frame += 1
    return new_actuators, can_sends

  @property
  def nav_blinkers_disabled_alert(self) -> bool:
    return self.nav_blinkers_disabled and self.frame - self.nav_blinkers_disabled_frame < BLINKER_DISABLED_ALERT_FRAMES

  def update_nav_blinkers_fault(self, CS) -> None:
    fault = CS.out.accFaulted or not CS.out.cruiseState.available or CS.das_autopilot_faulted
    recently_sent = self.blinker_last_tx_frame is not None and self.frame - self.blinker_last_tx_frame <= BLINKER_FAULT_WINDOW_FRAMES
    if recently_sent and fault and not self.blinker_fault_prev and not self.nav_blinkers_disabled:
      self.nav_blinkers_disabled = True
      self.nav_blinkers_disabled_frame = self.frame
    self.blinker_fault_prev = fault

  def update_nav_blinkers(self, CC, CS):
    self.update_nav_blinkers_fault(CS)
    stock_dat = CS.das_body_controls_dat
    if self.nav_blinkers_disabled or len(stock_dat) < 8:
      return []

    left_blinker = CC.leftBlinker
    right_blinker = CC.rightBlinker

    driver_left = CS.out.leftBlinker and not self.blinker_owned_left
    driver_right = CS.out.rightBlinker and not self.blinker_owned_right
    driver_signalling = driver_left or driver_right
    if (left_blinker and driver_right) or (right_blinker and driver_left):
      left_blinker = right_blinker = False

    nav_requesting = left_blinker or right_blinker

    if self.blinker_request_prev and not nav_requesting and not driver_signalling:
      self.blinker_cancel_frame = self.frame + BLINKER_CANCEL_FRAMES
    if nav_requesting or driver_signalling:
      self.blinker_cancel_frame = 0
    self.blinker_request_prev = nav_requesting
    cancel = not nav_requesting and self.frame < self.blinker_cancel_frame

    if nav_requesting or cancel:
      self.blinker_owned_left = self.blinker_owned_left or left_blinker
      self.blinker_owned_right = self.blinker_owned_right or right_blinker
    else:
      self.blinker_owned_left = self.blinker_owned_right = False

    body_counter = stock_dat[6] >> 4
    stock_updated = body_counter != self.body_controls_counter_last
    self.body_controls_counter_last = body_counter
    if not stock_updated or not (nav_requesting or cancel):
      return []

    self.blinker_last_tx_frame = self.frame
    return [self.tesla_can.create_body_controls(stock_dat, left_blinker, right_blinker, cancel)]
