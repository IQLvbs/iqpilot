import numpy as np
from iqdbc.can import CANPacker
from iqdbc.car import Bus, DT_CTRL, make_tester_present_msg, structs
from iqdbc.car.lateral import apply_driver_steer_torque_limits, common_fault_avoidance
from iqdbc.car.common.conversions import Conversions as CV
from iqdbc.car.hyundai import hyundaicanfd, hyundaican
from iqdbc.car.hyundai.hyundaicanfd import CanBus
from iqdbc.car.hyundai.values import HyundaiFlags, Buttons, CarControllerParams, CAR
from iqdbc.car.interfaces import CarControllerBase

STOP_RELEASE_FRAMES = 10  # 0.1 s

VisualAlert = structs.CarControl.HUDControl.VisualAlert
LongCtrlState = structs.CarControl.Actuators.LongControlState

MAX_ANGLE = 85
MAX_ANGLE_FRAMES = 89
MAX_ANGLE_CONSECUTIVE_FRAMES = 2

CANCEL_BUTTON_DELAY_FRAMES = 10


def process_hud_alert(enabled, fingerprint, hud_control):
  sys_warning = (hud_control.visualAlert in (VisualAlert.steerRequired, VisualAlert.ldw))

  sys_state = 1
  if hud_control.leftLaneVisible and hud_control.rightLaneVisible or sys_warning:
    sys_state = 3 if enabled or sys_warning else 4
  elif hud_control.leftLaneVisible:
    sys_state = 5
  elif hud_control.rightLaneVisible:
    sys_state = 6

  left_lane_warning = 0
  right_lane_warning = 0
  if hud_control.leftLaneDepart:
    left_lane_warning = 1 if fingerprint in (CAR.GENESIS_G90, CAR.GENESIS_G80) else 2
  if hud_control.rightLaneDepart:
    right_lane_warning = 1 if fingerprint in (CAR.GENESIS_G90, CAR.GENESIS_G80) else 2

  return sys_warning, sys_state, left_lane_warning, right_lane_warning


def comfort_limits(CC, CC_IQ, actuators, canfd):
  comfort = CC_IQ.longitudinalComfort
  values = (comfort.jerkUp, comfort.jerkDown, comfort.accelDeviationAbove, comfort.accelDeviationBelow)
  active = (CC.longComfortMode and comfort.valid and all(np.isfinite(v) for v in values)
            and min(values) >= 0 and min(values[:2]) > 0)
  if not active:
    return None

  fcw = str(CC.hudControl.visualAlert) == 'fcw' or comfort.bypassJerkLimit
  if not (fcw or CC.cruiseControl.override) and actuators.longControlState == LongCtrlState.stopping:
    return None

  jerk_upper = 5.0 if fcw else np.floor(min(comfort.jerkUp, 5.0) / 0.1) * 0.1
  jerk_lower = 5.0 if fcw or comfort.bypassJerkDownLimit else np.floor(min(comfort.jerkDown, 5.0) / 0.1) * 0.1
  band_upper = band_lower = 0.0
  if comfort.comfortEnabled and not (canfd or fcw or comfort.bypassJerkDownLimit):
    band_upper = np.floor(min(comfort.accelDeviationAbove, 0.24) / 0.02) * 0.02
    band_lower = np.floor(min(comfort.accelDeviationBelow, 0.24) / 0.02) * 0.02
  return float(jerk_upper), float(jerk_lower), float(band_upper), float(band_lower)


class CarController(CarControllerBase):
  def __init__(self, dbc_names, CP, CP_IQ):
    super().__init__(dbc_names, CP, CP_IQ)
    self.CAN = CanBus(CP)
    self.params = CarControllerParams(CP)
    self.packer = CANPacker(dbc_names[Bus.pt])
    self.angle_limit_counter = 0

    self.accel_last = 0
    self.stop_released = STOP_RELEASE_FRAMES
    self.comfort = None
    self.apply_torque_last = 0
    self.car_fingerprint = CP.carFingerprint
    self.last_button_frame = 0
    self.cancel_counter = 0

  def update(self, CC, CC_IQ, CS, now_nanos):
    actuators = CC.actuators
    hud_control = CC.hudControl

    new_torque = int(round(actuators.torque * self.params.STEER_MAX))
    apply_torque = apply_driver_steer_torque_limits(new_torque, self.apply_torque_last, CS.out.steeringTorque, self.params)

    self.angle_limit_counter, apply_steer_req = common_fault_avoidance(abs(CS.out.steeringAngleDeg) >= MAX_ANGLE, CC.latActive,
                                                                       self.angle_limit_counter, MAX_ANGLE_FRAMES,
                                                                       MAX_ANGLE_CONSECUTIVE_FRAMES)

    if not CC.latActive:
      apply_torque = 0

    self.apply_torque_last = apply_torque

    accel = float(np.clip(actuators.accel, CarControllerParams.ACCEL_MIN, CarControllerParams.ACCEL_MAX))
    stopping = actuators.longControlState == LongCtrlState.stopping
    # the car takes every drop of StopReq as "go": at a standstill it counts only once it has lasted
    self.stop_released = 0 if stopping else min(self.stop_released + 1, STOP_RELEASE_FRAMES)
    stopping |= CC.longActive and CS.out.standstill and self.stop_released < STOP_RELEASE_FRAMES
    set_speed_in_units = hud_control.setSpeed * (CV.MS_TO_KPH if CS.is_metric else CV.MS_TO_MPH)

    can_sends = []

    self.comfort = comfort_limits(CC, CC_IQ, actuators, bool(self.CP.flags & HyundaiFlags.CANFD)) if self.CP.openpilotLongitudinalControl else None

    if self.frame % 100 == 0 and not (self.CP.flags & (HyundaiFlags.CANFD_CAMERA_SCC | HyundaiFlags.CAMERA_SCC)) and self.CP.openpilotLongitudinalControl:
      addr, bus = 0x7d0, self.CAN.ECAN if self.CP.flags & HyundaiFlags.CANFD else 0
      if self.CP.flags & HyundaiFlags.CANFD_LKA_STEER_MSG.value:
        addr, bus = 0x730, self.CAN.ECAN
      can_sends.append(make_tester_present_msg(addr, bus, suppress_response=True))

      if self.CP.flags & HyundaiFlags.CANFD_ENABLE_BLINKERS:
        can_sends.append(make_tester_present_msg(0x7b1, self.CAN.ECAN, suppress_response=True))

    self.cancel_counter = self.cancel_counter + 1 if CC.cruiseControl.cancel else 0

    hybrid = self.CP.flags & HyundaiFlags.CAN_CANFD_HYBRID
    if self.CP.flags & HyundaiFlags.CANFD or (hybrid and self.CP.flags & HyundaiFlags.CANFD_LKA_STEER_MSG):
      can_sends.extend(self.create_canfd_msgs(apply_steer_req, apply_torque, set_speed_in_units, accel,
                                              stopping, hud_control, CS, CC))
    elif hybrid:
      pass
    else:
      torque_fault = CC.latActive and not apply_steer_req

      can_sends.extend(self.create_can_msgs(apply_steer_req, apply_torque, torque_fault, set_speed_in_units, accel,
                                            stopping, hud_control, actuators, CS, CC))

    new_actuators = actuators.as_builder()
    new_actuators.torque = apply_torque / self.params.STEER_MAX
    new_actuators.torqueOutputCan = apply_torque
    new_actuators.accel = accel

    self.frame += 1
    return new_actuators, can_sends

  def create_can_msgs(self, apply_steer_req, apply_torque, torque_fault, set_speed_in_units, accel, stopping, hud_control, actuators, CS, CC):
    can_sends = []

    sys_warning, sys_state, left_lane_warning, right_lane_warning = process_hud_alert(CC.enabled, self.car_fingerprint,
                                                                                      hud_control)

    can_sends.append(hyundaican.create_lkas11(self.packer, self.frame, self.CP, apply_torque, apply_steer_req,
                                              torque_fault, CS.lkas11, sys_warning, sys_state, CC.enabled,
                                              hud_control.leftLaneVisible, hud_control.rightLaneVisible,
                                              left_lane_warning, right_lane_warning))

    if not self.CP.openpilotLongitudinalControl:
      can_sends.extend(self.create_clu11_button_messages(CC, CS))

    if self.frame % 2 == 0 and self.CP.openpilotLongitudinalControl:
      jerk = 3.0 if actuators.longControlState == LongCtrlState.pid else 1.0
      jerk_lower, band_upper, band_lower = 5.0, 0.0, 0.0
      if self.comfort is not None:
        jerk, jerk_lower, band_upper, band_lower = self.comfort
      use_fca = self.CP.flags & HyundaiFlags.USE_FCA.value
      can_sends.extend(hyundaican.create_acc_commands(self.packer, CC.enabled, accel, jerk, int(self.frame / 2),
                                                      hud_control, set_speed_in_units, stopping,
                                                      CC.cruiseControl.override, use_fca, self.CP,
                                                      jerk_lower, band_upper, band_lower))

    if self.frame % 5 == 0 and self.CP.flags & HyundaiFlags.SEND_LFA.value:
      can_sends.append(hyundaican.create_lfahda_mfc(self.packer, CC.enabled))

    if self.frame % 20 == 0 and self.CP.openpilotLongitudinalControl:
      can_sends.extend(hyundaican.create_acc_opt(self.packer, self.CP))

    if self.frame % 50 == 0 and self.CP.openpilotLongitudinalControl:
      can_sends.append(hyundaican.create_frt_radar_opt(self.packer))

    if self.CP.flags & HyundaiFlags.CAMERA_SCC and self.CAN.offset:
      can_sends = [(addr, data, bus + self.CAN.offset) for addr, data, bus in can_sends]
    return can_sends

  def create_clu11_button_messages(self, CC, CS):
    can_sends = []
    if self.cancel_counter > CANCEL_BUTTON_DELAY_FRAMES:
      can_sends.append(hyundaican.create_clu11(self.packer, self.frame, CS.clu11, Buttons.CANCEL, self.CP, self.CAN))
    elif CC.cruiseControl.resume:
      if (self.frame - self.last_button_frame) * DT_CTRL > 0.1:
        can_sends.extend([hyundaican.create_clu11(self.packer, self.frame, CS.clu11, Buttons.RES_ACCEL, self.CP, self.CAN)] * 25)
        if (self.frame - self.last_button_frame) * DT_CTRL >= 0.15:
          self.last_button_frame = self.frame
    return can_sends

  def create_canfd_msgs(self, apply_steer_req, apply_torque, set_speed_in_units, accel, stopping, hud_control, CS, CC):
    can_sends = []

    lka_steering = self.CP.flags & HyundaiFlags.CANFD_LKA_STEER_MSG
    lka_steering_long = lka_steering and self.CP.openpilotLongitudinalControl

    can_sends.extend(hyundaicanfd.create_steering_messages(self.packer, self.CP, self.CAN, CC.enabled, apply_steer_req, apply_torque))

    if self.frame % 5 == 0 and lka_steering:
      can_sends.append(hyundaicanfd.create_suppress_lfa(self.packer, self.CAN, CS.lfa_block_msg,
                                                        self.CP.flags & HyundaiFlags.CANFD_LKA_STEER_MSG_ALT))

    if self.frame % 5 == 0 and (not lka_steering or lka_steering_long):
      can_sends.append(hyundaicanfd.create_lfahda_cluster(self.packer, self.CAN, CC.enabled))

    if lka_steering and self.CP.flags & HyundaiFlags.CANFD_ENABLE_BLINKERS:
      can_sends.extend(hyundaicanfd.create_spas_messages(self.packer, self.CAN, CC.leftBlinker, CC.rightBlinker))

    if self.CP.openpilotLongitudinalControl:
      if lka_steering:
        can_sends.extend(hyundaicanfd.create_adrv_messages(self.packer, self.CAN, self.frame))
      else:
        can_sends.extend(hyundaicanfd.create_fca_warning_light(self.packer, self.CAN, self.frame))
      can_sends.extend(hyundaicanfd.create_camera_keepalive(self.CP, self.packer, self.CAN, self.frame))
      if self.frame % 2 == 0:
        scc_control = hyundaicanfd.create_acc_control(self.packer, self.CAN, CC.enabled, self.accel_last, accel, stopping, CC.cruiseControl.override,
                                                      set_speed_in_units, hud_control, self.comfort)
        can_sends.append(scc_control)
        if not lka_steering and not self.CP.flags & HyundaiFlags.CANFD_CAMERA_SCC:
          can_sends.append((scc_control[0], scc_control[1], self.CAN.CAM))
        self.accel_last = accel
    elif self.CP.flags & HyundaiFlags.CAN_CANFD_HYBRID:
      can_sends.extend(self.create_clu11_button_messages(CC, CS))
    else:
      if (self.frame - self.last_button_frame) * DT_CTRL > 0.25:
        if CC.cruiseControl.cancel:
          # Here we send ACC message to cancel, not buttons. Don't delay
          if self.CP.flags & HyundaiFlags.CANFD_ALT_BUTTONS:
            can_sends.append(hyundaicanfd.create_acc_cancel(self.packer, self.CP, self.CAN, CS.cruise_info))
            self.last_button_frame = self.frame
          elif self.cancel_counter > CANCEL_BUTTON_DELAY_FRAMES:
            for _ in range(20):
              can_sends.append(hyundaicanfd.create_buttons(self.packer, self.CP, self.CAN, CS.buttons_counter + 1, Buttons.CANCEL))
            self.last_button_frame = self.frame

        elif CC.cruiseControl.resume:
          if self.CP.flags & HyundaiFlags.CANFD_ALT_BUTTONS:
            pass
          else:
            for _ in range(20):
              can_sends.append(hyundaicanfd.create_buttons(self.packer, self.CP, self.CAN, CS.buttons_counter + 1, Buttons.RES_ACCEL))
            self.last_button_frame = self.frame

    return can_sends
