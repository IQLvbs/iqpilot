import math
from collections import deque

import numpy as np

from iqpilot.cereal import log
from iqdbc.car.lateral import FRICTION_THRESHOLD, get_friction
from iqpilot.common.constants import ACCELERATION_DUE_TO_GRAVITY
from iqpilot.common.filter_simple import FirstOrderFilter
from iqpilot.common.params import Params
from iqpilot.common.pid import PIDController
from iqpilot.talos.controls.lib.latcontrol import LatControl

LAT_ACCEL_REQUEST_BUFFER_SECONDS = 1.0


class TorqueController(LatControl):
  def __init__(self, CP, CP_IQ, CI, dt):
    super().__init__(CP, CP_IQ, CI, dt)
    self.torque_params = CP.lateralTuning.torque.as_builder()
    self.torque_from_lateral_accel = CI.torque_from_lateral_accel()
    self.lateral_accel_from_torque = CI.lateral_accel_from_torque()
    self.steering_angle_deadzone_deg = self.torque_params.steeringAngleDeadzoneDeg
    self.lat_accel_request_buffer_len = int(LAT_ACCEL_REQUEST_BUFFER_SECONDS / dt)
    self.lat_accel_request_buffer = deque([0.] * self.lat_accel_request_buffer_len, maxlen=self.lat_accel_request_buffer_len)

  def update_live_torque_params(self, latAccelFactor, latAccelOffset, friction):
    self.torque_params.latAccelFactor = latAccelFactor
    self.torque_params.latAccelOffset = latAccelOffset
    self.torque_params.friction = friction
    self.update_limits()

  def update_limits(self):
    self.pid.set_limits(self.lateral_accel_from_torque(self.steer_max, self.torque_params),
                        self.lateral_accel_from_torque(-self.steer_max, self.torque_params))

  def _log_active(self, pid_log, output_torque, measurement, setpoint, desired_lateral_jerk, CS, steer_limited_by_safety, curvature_limited):
    pid_log.active = True
    pid_log.p = float(self.pid.p)
    pid_log.i = float(self.pid.i)
    pid_log.d = float(self.pid.d)
    pid_log.f = float(self.pid.f)
    pid_log.output = float(-output_torque)
    pid_log.actualLateralAccel = float(measurement)
    pid_log.desiredLateralAccel = float(setpoint)
    pid_log.desiredLateralJerk = float(desired_lateral_jerk)
    pid_log.saturated = bool(self._check_saturation(self.steer_max - abs(output_torque) < 1e-3, CS, steer_limited_by_safety, curvature_limited))


class LookaheadTorqueController(TorqueController):
  supports_legacy_curvature_lookahead = True

  def _accel_request(self, active, desired_curvature, speed, lat_delay):
    future = desired_curvature * speed ** 2
    history = self.lat_accel_request_buffer
    history.append(future)
    delay = int(np.clip(lat_delay / self.dt + 1, 1, len(history)))
    ahead = int(np.clip(-delay + self.lookahead_frames, -len(history) + 1, -2))
    jerk = self.jerk_filter.update((history[ahead + 1] - history[ahead - 1]) / (2 * self.dt))
    return future, history[-delay], jerk


KP = 0.8
KI = 0.15

INTERP_SPEEDS = [1, 1.5, 2.0, 3.0, 5, 7.5, 10, 15, 30]
KP_INTERP = [250, 120, 65, 30, 11.5, 5.5, 3.5, 2.0, KP]

LP_FILTER_CUTOFF_HZ = 1.2
JERK_LOOKAHEAD_SECONDS = 0.19
JERK_GAIN = 0.3
VERSION = 1

TUCSON_FINGERPRINT = "HYUNDAI_TUCSON_4TH_GEN"
TUCSON_LAT_ACCEL_FACTOR = ([8.0, 12.0, 15.0, 25.0], [2.95, 3.45, 4.05, 4.05])
TUCSON_KP_SCALE = ([3.0, 5.0, 7.0, 10.0, 13.0, 17.0], [0.7, 0.45, 0.45, 0.7, 0.7, 0.6])
TUCSON_FRICTION = ([15.0, 20.0, 27.0], [0.12, 0.09, 0.05])
TUCSON_JERK_GAIN = ([15.0, 25.0], [1.0, 0.5])
TUCSON_FF_FACTOR = ([8.0, 12.0, 15.0, 20.0, 25.0, 30.0], [2.95, 3.45, 4.05, 7.0, 9.0, 10.5])
TUCSON_FF_SCALE = ([8.5, 10.0, 11.0, 15.0, 16.0, 18.0, 20.0, 24.0, 27.0, 32.0, 36.0],
                   [1.0, 0.86, 0.80, 0.80, 0.88, 0.94, 1.0, 1.0, 1.08, 1.08, 1.12])


class LatControlTorque(LookaheadTorqueController):
  def __init__(self, CP, CP_IQ, CI, dt):
    super().__init__(CP, CP_IQ, CI, dt)
    params = Params()
    self.hkg_reduced_torque_feedback = (CP.brand == "hyundai" and
                                        params.get_bool("IQHkgReducedTorqueFeedback"))
    p_gains = [gain * 0.8 for gain in KP_INTERP] if self.hkg_reduced_torque_feedback else KP_INTERP
    self.friction_scale = 0.7 if self.hkg_reduced_torque_feedback else 1.0
    self.pid = PIDController([INTERP_SPEEDS, p_gains], KI, rate=1/self.dt)
    self._kp_base = [self.pid._k_p[0], list(self.pid._k_p[1])]
    self.update_limits()
    self.lookahead_frames = int(JERK_LOOKAHEAD_SECONDS / self.dt)
    self.jerk_filter = FirstOrderFilter(0.0, 1 / (2 * np.pi * LP_FILTER_CUTOFF_HZ), self.dt)
    self.tucson_tune = str(CP.carFingerprint) == TUCSON_FINGERPRINT
    if self.tucson_tune:
      self._fb_torque_params = CP.lateralTuning.torque.as_builder()
      self._ff_torque_params = CP.lateralTuning.torque.as_builder()
      self._fric_torque_params = CP.lateralTuning.torque.as_builder()
      self._hb_elapsed = None
      self._sp_sign = 0.0
      self._fric_err_lp = 0.0

  def _friction_lateral_accel(self, CS, error, setpoint, desired_lateral_jerk, lateral_accel_deadzone):
    if not self.tucson_tune:
      return self.friction_scale * get_friction(error + JERK_GAIN * desired_lateral_jerk, lateral_accel_deadzone,
                                                FRICTION_THRESHOLD, self.torque_params)
    fric_gain = 1.0
    if CS.steeringPressed:
      self._fric_err_lp = 0.0
      self._hb_elapsed = 0.0
      fric_gain = 0.0
    elif self._hb_elapsed is not None:
      self._hb_elapsed += self.dt
      fric_gain = min(1.0, self._hb_elapsed / 0.25)
      if fric_gain >= 1.0:
        self._hb_elapsed = None
    if abs(setpoint) > lateral_accel_deadzone:
      sign_now = float(np.sign(setpoint))
      if self._sp_sign != 0.0 and sign_now != self._sp_sign:
        self._fric_err_lp = 0.0
      self._sp_sign = sign_now
    self._fric_err_lp += (error - self._fric_err_lp) * self.dt / 0.3
    jerk_gain = JERK_GAIN * float(np.interp(CS.vEgo, *TUCSON_JERK_GAIN))
    self._fric_torque_params.latAccelFactor = self.torque_params.latAccelFactor
    self._fric_torque_params.latAccelOffset = self.torque_params.latAccelOffset
    self._fric_torque_params.friction = float(np.interp(CS.vEgo, *TUCSON_FRICTION))
    return fric_gain * self.friction_scale * get_friction(self._fric_err_lp + jerk_gain * desired_lateral_jerk, lateral_accel_deadzone,
                                                          0.5, self._fric_torque_params)

  def _standard_output_torque(self, CS, error, ff, ff_core, fric_la, steer_limited_by_safety):
    freeze_integrator = steer_limited_by_safety or CS.steeringPressed or CS.vEgo < 5
    if self.tucson_tune:
      kp_scale = float(np.interp(CS.vEgo, *TUCSON_KP_SCALE))
      self.pid._k_p = [self._kp_base[0], [k * kp_scale for k in self._kp_base[1]]]
    output_lataccel = self.pid.update(error, speed=CS.vEgo, feedforward=ff, freeze_integrator=freeze_integrator)
    if not self.tucson_tune:
      return self.torque_from_lateral_accel(output_lataccel, self.torque_params)
    fb_lataccel = output_lataccel - ff
    self._fb_torque_params.latAccelFactor = self.torque_params.latAccelFactor
    self._ff_torque_params.latAccelFactor = float(np.interp(CS.vEgo, *TUCSON_FF_FACTOR))
    ff_scale = float(np.interp(CS.vEgo, *TUCSON_FF_SCALE))
    return (ff_scale * self.torque_from_lateral_accel(ff_core, self._ff_torque_params)
            + self.torque_from_lateral_accel(fric_la, self._fb_torque_params)
            + self.torque_from_lateral_accel(fb_lataccel, self._fb_torque_params))

  def update(self, active, CS, VM, params, steer_limited_by_safety, desired_curvature, calibrated_pose, curvature_limited, lat_delay):
    pid_log = log.ControlsState.LateralTorqueState.new_message()
    pid_log.version = VERSION
    measured_curvature = -VM.calc_curvature(math.radians(CS.steeringAngleDeg - params.angleOffsetDeg), CS.vEgo, params.roll)
    measurement = measured_curvature * CS.vEgo ** 2
    if self.tucson_tune:
      scheduled_factor = float(np.interp(CS.vEgo, *TUCSON_LAT_ACCEL_FACTOR))
      if scheduled_factor != self.torque_params.latAccelFactor:
        self.torque_params.latAccelFactor = scheduled_factor
        self.update_limits()
    future_desired_lateral_accel, setpoint, desired_lateral_jerk = self._accel_request(active, desired_curvature, CS.vEgo, lat_delay)
    roll_compensation = params.roll * ACCELERATION_DUE_TO_GRAVITY
    curvature_deadzone = abs(VM.calc_curvature(math.radians(self.steering_angle_deadzone_deg), CS.vEgo, 0.0))
    lateral_accel_deadzone = curvature_deadzone * CS.vEgo ** 2
    error = setpoint - measurement

    gravity_adjusted_future_lateral_accel = future_desired_lateral_accel - roll_compensation
    ff = gravity_adjusted_future_lateral_accel
    ff -= self.torque_params.latAccelOffset
    ff_core, fric_la = ff, self._friction_lateral_accel(CS, error, setpoint, desired_lateral_jerk, lateral_accel_deadzone)
    ff = ff_core + fric_la

    if not active:
      if self.tucson_tune:
        self._fric_err_lp = 0.0
      output_torque = 0.0
      pid_log.active = False
    else:
      pid_log.error = float(error)

      output_torque = self._standard_output_torque(CS, pid_log.error, ff, ff_core, fric_la, steer_limited_by_safety)
      self._log_active(pid_log, output_torque, measurement, setpoint, desired_lateral_jerk, CS, steer_limited_by_safety, curvature_limited)

    return -output_torque, 0.0, pid_log


PQ_FRICTION_THRESHOLD = 1.0


PQ_KP = 0.8


PQ_KI = 0.15


PQ_KI_HIGHWAY = 0.3


PQ_KI_SPEEDS = [10.0, 15.0]


PQ_INTERP_SPEEDS = [1, 1.5, 2.0, 3.0, 5, 7.5, 10, 15, 30]


PQ_KP_INTERP = [250, 120, 65, 30, 11.5, 5.5, 3.5, 2.0, PQ_KP]


PQ_LP_FILTER_CUTOFF_HZ = 1.5


PQ_JERK_LOOKAHEAD_SECONDS = 0.34


PQ_JERK_GAIN = 0.3


PQ_VERSION = 1


PQ_DEFAULT_LAT_ACCEL_FACTOR = 2.2


PQ_DEFAULT_LAT_ACCEL_OFFSET = -0.13


PQ_DEFAULT_FRICTION = 0.1


PQ_FREEZE_LIVE_TORQUE_PARAMS = False


PQ_LIVE_LAT_ACCEL_FACTOR_GAIN = 1.1


PQ_LIVE_LAT_ACCEL_FACTOR_BOUNDS = (1.2, 3.5)


PQ_LIVE_LAT_ACCEL_OFFSET_BOUNDS = (-0.3, 0.3)


PQ_LIVE_TORQUE_PARAMS_TAU_S = 5.0


PQ_ASSIST_COMPENSATION = True


PQ_ASSIST_SPEEDS_KPH = [0.0, 50.0, 120.0]


PQ_ASSIST_GAIN = [0.688, 0.883, 1.211]


PQ_ASSIST_REF_KPH = 100.0


def _assist_comp(v_ego_ms):
  import numpy as _np
  ref = _np.interp(PQ_ASSIST_REF_KPH, PQ_ASSIST_SPEEDS_KPH, PQ_ASSIST_GAIN)
  g = _np.interp(v_ego_ms * 3.6, PQ_ASSIST_SPEEDS_KPH, PQ_ASSIST_GAIN)
  return float(_np.clip(ref / g, 0.7, 1.6))


class LatControlTorquePQ(LookaheadTorqueController):
  def __init__(self, CP, CP_IQ, CI, dt):
    super().__init__(CP, CP_IQ, CI, dt)
    self.torque_params.latAccelFactor = PQ_DEFAULT_LAT_ACCEL_FACTOR
    self.torque_params.latAccelOffset = PQ_DEFAULT_LAT_ACCEL_OFFSET
    self.torque_params.friction = PQ_DEFAULT_FRICTION
    self.pid = PIDController([PQ_INTERP_SPEEDS, PQ_KP_INTERP], [PQ_KI_SPEEDS, [PQ_KI, PQ_KI_HIGHWAY]], rate=1/self.dt)
    self.live_torque_valid = False
    self.lat_accel_factor_filter = FirstOrderFilter(PQ_DEFAULT_LAT_ACCEL_FACTOR, PQ_LIVE_TORQUE_PARAMS_TAU_S, self.dt)
    self.lat_accel_offset_filter = FirstOrderFilter(PQ_DEFAULT_LAT_ACCEL_OFFSET, PQ_LIVE_TORQUE_PARAMS_TAU_S, self.dt)
    self.update_limits()
    self.lookahead_frames = int(PQ_JERK_LOOKAHEAD_SECONDS / self.dt)
    self.jerk_filter = FirstOrderFilter(0.0, 1 / (2 * np.pi * PQ_LP_FILTER_CUTOFF_HZ), self.dt)

  def set_live_torque_valid(self, valid):
    self.live_torque_valid = bool(valid)

  def update_live_torque_params(self, latAccelFactor, latAccelOffset, friction):
    if PQ_FREEZE_LIVE_TORQUE_PARAMS:
      return
    if self.live_torque_valid and math.isfinite(latAccelFactor) and math.isfinite(latAccelOffset):
      target_factor = float(np.clip(latAccelFactor * PQ_LIVE_LAT_ACCEL_FACTOR_GAIN, *PQ_LIVE_LAT_ACCEL_FACTOR_BOUNDS))
      target_offset = float(np.clip(latAccelOffset, *PQ_LIVE_LAT_ACCEL_OFFSET_BOUNDS))
    else:
      target_factor = PQ_DEFAULT_LAT_ACCEL_FACTOR
      target_offset = PQ_DEFAULT_LAT_ACCEL_OFFSET
    self.torque_params.latAccelFactor = self.lat_accel_factor_filter.update(target_factor)
    self.torque_params.latAccelOffset = self.lat_accel_offset_filter.update(target_offset)
    self.update_limits()

  def update(self, active, CS, VM, params, steer_limited_by_safety, desired_curvature, calibrated_pose, curvature_limited, lat_delay):
    pid_log = log.ControlsState.LateralTorqueState.new_message()
    pid_log.version = PQ_VERSION
    measured_curvature = -VM.calc_curvature(math.radians(CS.steeringAngleDeg - params.angleOffsetDeg), CS.vEgo, params.roll)
    measurement = measured_curvature * CS.vEgo ** 2
    future_desired_lateral_accel, setpoint, desired_lateral_jerk = self._accel_request(active, desired_curvature, CS.vEgo, lat_delay)
    roll_compensation = params.roll * ACCELERATION_DUE_TO_GRAVITY
    curvature_deadzone = abs(VM.calc_curvature(math.radians(self.steering_angle_deadzone_deg), CS.vEgo, 0.0))
    lateral_accel_deadzone = curvature_deadzone * CS.vEgo ** 2
    error = setpoint - measurement

    gravity_adjusted_future_lateral_accel = future_desired_lateral_accel - roll_compensation
    ff = gravity_adjusted_future_lateral_accel
    ff -= self.torque_params.latAccelOffset
    ff += get_friction(error + PQ_JERK_GAIN * desired_lateral_jerk, lateral_accel_deadzone, PQ_FRICTION_THRESHOLD, self.torque_params)

    if not active:
      output_torque = 0.0
      pid_log.active = False
    else:
      pid_log.error = float(error)
      freeze_integrator = steer_limited_by_safety or CS.steeringPressed or CS.vEgo < 5
      output_lataccel = self.pid.update(pid_log.error, speed=CS.vEgo, feedforward=ff, freeze_integrator=freeze_integrator)
      output_torque = self.torque_from_lateral_accel(output_lataccel, self.torque_params)
      if PQ_ASSIST_COMPENSATION:
        output_torque = float(np.clip(output_torque * _assist_comp(CS.vEgo),
                                      -self.steer_max, self.steer_max))

      self._log_active(pid_log, output_torque, measurement, setpoint, desired_lateral_jerk, CS, steer_limited_by_safety, curvature_limited)

    return -output_torque, 0.0, pid_log


V0_KP = 1.0


V0_KI = 0.3


V0_KD = 0.0


V0_INTERP_SPEEDS = [1, 1.5, 2.0, 3.0, 5, 7.5, 10, 15, 30]


V0_KP_INTERP = [250, 120, 65, 30, 11.5, 5.5, 3.5, 2.0, V0_KP]


V0_LP_FILTER_CUTOFF_HZ = 1.2


V0_VERSION = 0


def is_vw_mqb_torque(CP):
  if CP.brand != 'volkswagen':
    return False
  from iqdbc.car.volkswagen.values import VolkswagenFlags
  excluded_platforms = VolkswagenFlags.PQ | VolkswagenFlags.MLB | VolkswagenFlags.MEB | VolkswagenFlags.MQB_EVO
  return not bool(CP.flags & excluded_platforms)


class LatControlTorqueV0(TorqueController):
  def __init__(self, CP, CP_IQ, CI, dt):
    super().__init__(CP, CP_IQ, CI, dt)
    self.pid = PIDController([V0_INTERP_SPEEDS, V0_KP_INTERP], V0_KI, V0_KD, rate=1 / self.dt)
    self.update_limits()
    self.previous_measurement = 0.0
    self.measurement_rate_filter = FirstOrderFilter(0.0, 1 / (2 * np.pi * V0_LP_FILTER_CUTOFF_HZ), self.dt)

  def update(self, active, CS, VM, params, steer_limited_by_safety, desired_curvature, calibrated_pose, curvature_limited, lat_delay):
    pid_log = log.ControlsState.LateralTorqueState.new_message()
    pid_log.version = V0_VERSION
    if not active:
      output_torque = 0.0
      pid_log.active = False
    else:
      measured_curvature = -VM.calc_curvature(math.radians(CS.steeringAngleDeg - params.angleOffsetDeg), CS.vEgo, params.roll)
      roll_compensation = params.roll * ACCELERATION_DUE_TO_GRAVITY
      curvature_deadzone = abs(VM.calc_curvature(math.radians(self.steering_angle_deadzone_deg), CS.vEgo, 0.0))
      lateral_accel_deadzone = curvature_deadzone * CS.vEgo ** 2

      lat_delay = max(lat_delay, self.dt)
      delay_frames = int(np.clip(lat_delay / self.dt, 1, self.lat_accel_request_buffer_len))
      expected_lateral_accel = self.lat_accel_request_buffer[-delay_frames]
      future_desired_lateral_accel = desired_curvature * CS.vEgo ** 2
      self.lat_accel_request_buffer.append(future_desired_lateral_accel)
      gravity_adjusted_future_lateral_accel = future_desired_lateral_accel - roll_compensation
      desired_lateral_jerk = (future_desired_lateral_accel - expected_lateral_accel) / lat_delay

      measurement = measured_curvature * CS.vEgo ** 2
      measurement_rate = self.measurement_rate_filter.update((measurement - self.previous_measurement) / self.dt)
      self.previous_measurement = measurement

      setpoint = lat_delay * desired_lateral_jerk + expected_lateral_accel
      error = setpoint - measurement

      pid_log.error = float(error)
      feedforward = gravity_adjusted_future_lateral_accel
      feedforward -= self.torque_params.latAccelOffset
      feedforward += get_friction(error, lateral_accel_deadzone, FRICTION_THRESHOLD, self.torque_params)

      freeze_integrator = steer_limited_by_safety or CS.steeringPressed or CS.vEgo < 5
      output_lataccel = self.pid.update(pid_log.error, -measurement_rate, feedforward=feedforward, speed=CS.vEgo,
                                        freeze_integrator=freeze_integrator)
      output_torque = self.torque_from_lateral_accel(output_lataccel, self.torque_params)

      self._log_active(pid_log, output_torque, measurement, setpoint, desired_lateral_jerk, CS, steer_limited_by_safety, curvature_limited)

    return -output_torque, 0.0, pid_log
