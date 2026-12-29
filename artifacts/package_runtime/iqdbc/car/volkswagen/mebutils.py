import math

import numpy as np

from iqdbc.car.common.filter_simple import FirstOrderFilter
from iqdbc.car.common.numpy_fast import clip
from iqdbc.car.common.conversions import Conversions as CV
from iqdbc.car import DT_CTRL

VW_CURVATURE_STEP = 6.7e-6
STEER_DRIVER_ALLOWANCE = 80
STEERING_POWER_STEP = 3
MEB_POWER_RECOVERY_STEP = 1


def longitudinal_comfort_values(CC, CC_IQ, legacy_band):
  comfort = CC_IQ.longitudinalComfort
  legacy = (4.0, 4.0, legacy_band, legacy_band)
  if not CC.longComfortMode or not comfort.valid:
    return legacy
  values = (comfort.jerkUp, comfort.jerkDown, comfort.accelDeviationAbove, comfort.accelDeviationBelow)
  if not all(np.isfinite(v) for v in values) or min(values) < 0 or min(values[:2]) <= 0:
    return legacy
  if str(CC.hudControl.visualAlert) == 'fcw' or comfort.bypassJerkLimit:
    return 5.0, 5.0, 0.0, 0.0

  up, down = min(comfort.jerkUp, 5.0), min(comfort.jerkDown, 5.0)
  above, below = comfort.accelDeviationAbove, comfort.accelDeviationBelow
  if comfort.bypassJerkDownLimit:
    down = 5.0
  if not comfort.comfortEnabled or comfort.bypassJerkDownLimit:
    above = below = 0.0
  unten = np.floor(min(above, 0.192) / 0.024) * 0.024
  oben = np.floor(min(below, 0.5) / 0.0625) * 0.0625
  return up, down, oben, unten


class LongControlJerk:
  JERK_LIMIT_MIN = 0.5
  JERK_LIMIT_MIN_NO_LEAD = 0.7
  JERK_LIMIT_MAX = 5.0
  FILTER_GAIN_DISTANCE = [10, 50]
  FILTER_GAIN_DISTANCE_CHANGE = [0, 20]
  FILTER_GAIN_MAX = 0.95
  FILTER_GAIN_NO_LEAD = 0.95

  def __init__(self, dt=DT_CTRL):
    self.dy_up = 0.
    self.dy_down = 0.
    self.jerk_up = 0.
    self.jerk_down = 0.
    self.dt = dt
    self.accel_last = 0.
    self.distance_last = 0.
    self.jerk_limit_min = self.JERK_LIMIT_MIN_NO_LEAD

  def update(self, enabled, override, distance, has_lead, accel, critical_state):
    if not enabled:
      self.jerk_up = 0.
      self.jerk_down = 0.
      self.dy_up = 0.
      self.dy_down = 0.
    elif override:
      self.jerk_up = self.JERK_LIMIT_MIN
      self.jerk_down = self.JERK_LIMIT_MIN
      self.dy_up = 0.
      self.dy_down = 0.
    elif critical_state:
      self.jerk_up = self.JERK_LIMIT_MAX
      self.jerk_down = self.JERK_LIMIT_MAX
      self.dy_up = 0.
      self.dy_down = 0.
    else:
      jerk_limit_min_target = self.JERK_LIMIT_MIN if has_lead else self.JERK_LIMIT_MIN_NO_LEAD
      jerk_limit_min_delta = abs(self.JERK_LIMIT_MIN_NO_LEAD - self.JERK_LIMIT_MIN) * self.dt
      if self.jerk_limit_min < jerk_limit_min_target:
        self.jerk_limit_min = min(self.jerk_limit_min + jerk_limit_min_delta, jerk_limit_min_target)
      elif self.jerk_limit_min > jerk_limit_min_target:
        self.jerk_limit_min = max(self.jerk_limit_min - jerk_limit_min_delta, jerk_limit_min_target)

      if has_lead:
        distance_change = (self.distance_last - distance) / self.dt if 0 not in (self.distance_last, distance) else 0
        filter_gain_dist = np.interp(distance, self.FILTER_GAIN_DISTANCE, [self.FILTER_GAIN_MAX, self.jerk_limit_min])
        filter_gain_dist_change = np.interp(abs(distance_change), self.FILTER_GAIN_DISTANCE_CHANGE, [self.jerk_limit_min, self.FILTER_GAIN_MAX])
        filter_gain = max(filter_gain_dist, filter_gain_dist_change)
      else:
        filter_gain = self.FILTER_GAIN_NO_LEAD

      j = (accel - self.accel_last) / self.dt

      tgt_up = abs(j) if j > 0 else 0.
      tgt_down = abs(j) if j < 0 else 0.

      self.dy_up += filter_gain * (tgt_up - self.jerk_up - self.dy_up)
      self.jerk_up += self.dt * self.dy_up
      self.jerk_up = np.clip(self.jerk_up, self.jerk_limit_min, self.JERK_LIMIT_MAX)

      self.dy_down += filter_gain * (tgt_down - self.jerk_down - self.dy_down)
      self.jerk_down += self.dt * self.dy_down
      self.jerk_down = np.clip(self.jerk_down, self.jerk_limit_min, self.JERK_LIMIT_MAX)

    self.accel_last = accel
    self.distance_last = distance


class LongControlLimit:
  LOWER_LIMIT_FACTOR = 0.024
  LOWER_LIMIT_MAX = LOWER_LIMIT_FACTOR * 8
  LOWER_LIMIT_MIN = LOWER_LIMIT_FACTOR * 2
  UPPER_LIMIT_FACTOR = 0.0625
  UPPER_LIMIT_MAX = UPPER_LIMIT_FACTOR * 3
  LIMIT_MIN = 0.
  LIMIT_DISTANCE = [10, 100]
  LIMIT_DISTANCE_CHANGE_DOWN = [0, 20]
  LIMIT_DISTANCE_CHANGE_UP = [0, 5]
  LIMIT_DISTANCE_CHANGE_UP_ACT = [0, 60]
  DISTANCE_FILTER_RC = [0.15, 0.6]
  DISTANCE_TIMEOUT = 1.

  def __init__(self, dt=DT_CTRL):
    self.upper_limit = self.LIMIT_MIN
    self.lower_limit = self.LIMIT_MIN
    self.dt = dt
    self.distance_last = 0.
    self.distance_filter = FirstOrderFilter(0.0, rc=self.DISTANCE_FILTER_RC[0], dt=dt, initialized=False)
    self.distance_valid_timer = 0.

  def update(self, enabled: bool, speed: float, set_speed: float, distance: float, has_lead: bool, critical_state: bool):
    if not enabled or critical_state:
      self.upper_limit = self.LIMIT_MIN
      self.lower_limit = self.LIMIT_MIN
      self.distance_valid_timer = 0.
    elif not has_lead:
      if self.distance_valid_timer < self.DISTANCE_TIMEOUT:
        self.distance_valid_timer += self.dt
      else:
        self.upper_limit = self.LIMIT_MIN
        self.lower_limit = self.LIMIT_MIN
    else:
      distance_change_raw = (self.distance_last - distance) / self.dt if 0 not in (self.distance_last, distance) else 0
      distance_filter_rc = np.interp(distance, self.LIMIT_DISTANCE, self.DISTANCE_FILTER_RC)
      if (self.distance_last == 0 or self.distance_valid_timer != 0) and distance != 0:
        self.distance_filter = FirstOrderFilter(0.0, rc=distance_filter_rc, dt=self.dt, initialized=False)
        distance_change = distance_change_raw
      else:
        self.distance_filter.update_alpha(distance_filter_rc)
        distance_change = self.distance_filter.update(distance_change_raw)
      self.distance_valid_timer = 0.

      upper_limit_dist = np.interp(distance, self.LIMIT_DISTANCE, [self.LIMIT_MIN, self.UPPER_LIMIT_MAX])
      upper_limit_dist_change = np.interp(-min(0, distance_change), self.LIMIT_DISTANCE_CHANGE_UP, [self.UPPER_LIMIT_MAX, self.LIMIT_MIN])
      upper_limit_dist_change = np.interp(distance, self.LIMIT_DISTANCE_CHANGE_UP_ACT, [upper_limit_dist_change, upper_limit_dist])
      self.upper_limit = min(upper_limit_dist, upper_limit_dist_change)

      set_speed_diff_up = max(0, abs(speed) - abs(set_speed))
      set_speed_diff_up_factor = np.interp(set_speed_diff_up, [1, 1.75], [1., 0.])
      lower_limit_dist = np.interp(distance, self.LIMIT_DISTANCE, [self.LOWER_LIMIT_MIN, self.LOWER_LIMIT_MAX])
      lower_limit_dist_speed = lower_limit_dist * set_speed_diff_up_factor
      lower_limit_dist_change = np.interp(max(0, distance_change), self.LIMIT_DISTANCE_CHANGE_DOWN, [self.LOWER_LIMIT_MAX, self.LIMIT_MIN])
      self.lower_limit = min(lower_limit_dist_speed, lower_limit_dist_change)

    self.distance_last = distance


class LongStopHold():
  HOLD_CLEAR_TIME = 0.3
  DRIVE_OFF_CONFIRM_TIME = 0.25
  HOLD_RELEASE_SPEED = 0.3
  HOLD_ACCEL_CEILING = 0.0

  def __init__(self, dt=DT_CTRL):
    self.dt = dt
    self.esp_hold = False
    self.hold_clear_timer = 0.
    self.stopping = False
    self.drive_off_timer = 0.

  def reset(self, stopping, esp_hold):
    self.esp_hold = esp_hold
    self.hold_clear_timer = 0.
    self.stopping = stopping
    self.drive_off_timer = 0.

  def _update_hold(self, esp_hold, v_ego):
    if esp_hold:
      self.esp_hold = True
      self.hold_clear_timer = 0.
    elif self.esp_hold:
      self.hold_clear_timer += self.dt
      if self.hold_clear_timer >= self.HOLD_CLEAR_TIME or v_ego > self.HOLD_RELEASE_SPEED:
        self.esp_hold = False
        self.hold_clear_timer = 0.

  def update(self, long_active, stopping, starting, accel, esp_hold, v_ego, override):
    if not long_active or override:
      self.reset(stopping, esp_hold)
      return stopping, starting, esp_hold, accel

    self._update_hold(esp_hold, v_ego)

    holding = self.stopping and (self.esp_hold or v_ego <= self.HOLD_RELEASE_SPEED)
    if holding and not stopping:
      if starting or accel > self.HOLD_ACCEL_CEILING:
        self.drive_off_timer += self.dt
      else:
        self.drive_off_timer = 0.
      committed = self.drive_off_timer >= self.DRIVE_OFF_CONFIRM_TIME or v_ego > self.HOLD_RELEASE_SPEED
      self.stopping = not committed
    else:
      self.drive_off_timer = 0.
      self.stopping = stopping

    if self.stopping:
      return True, False, self.esp_hold, min(accel, self.HOLD_ACCEL_CEILING)

    return self.stopping, starting, self.esp_hold, accel


def sigmoid_curvature_boost_meb(kappa: float, v_ego: float, kappa_thresh: float = 0.0) -> float:
  v_points = np.array([20.0, 40.0])
  boost_values = np.array([1.5, 2.1])
  boost = float(np.interp(v_ego, v_points, boost_values))
  steepness_values = np.array([5000.0, 3200.0])
  steepness = float(np.interp(v_ego, v_points, steepness_values))

  abs_kappa = abs(kappa)
  boost_factor = 1.0 + (boost - 1.0) / (1 + np.exp(steepness * (abs_kappa - kappa_thresh)))

  return np.sign(kappa) * abs_kappa * boost_factor


def map_speed_to_acc_tempolimit(v_ms):
  acc_tempolimit_kph = {
    1: 5, 2: 7, 3: 10, 4: 15, 5: 20, 6: 25, 7: 30, 8: 35,
    9: 40, 10: 45, 11: 50, 12: 55, 13: 60, 14: 65, 15: 70,
    16: 75, 17: 80, 18: 85, 19: 90, 20: 95, 21: 100, 22: 110,
    23: 120, 24: 130, 25: 140, 26: 150, 27: 160, 28: 200,
    30: 250
  }

  v_kph = int(round(v_ms * CV.MS_TO_KPH))
  acc_value = 0

  for val, limit in sorted(acc_tempolimit_kph.items()):
    if v_kph >= limit:
      acc_value = val
    else:
      break

  return acc_value
  
def get_acc_warning_meb(self, acc_hud):
  if (acc_hud["ACC_Status_ACC"] in (3, 4)
      and acc_hud["ACC_EGO_Fahrzeug"] == 2
      and acc_hud["ACC_Optischer_Fahrerhinweis"] != 0
      and acc_hud["ACC_Akustischer_Fahrerhinweis"] != 0
      and acc_hud["ACC_Display_Prio"] == 0):
    return True
  return False


class EscYawRate:
  HALF_STEP = math.radians(0.005)
  RESPONSE_WINDOW = 0.24

  def __init__(self, dt):
    self.dt = dt
    self.wheel_rates = np.empty(1 + math.ceil(self.RESPONSE_WINDOW / dt))
    self.reset()

  def reset(self):
    self.bias_bounds = None
    self.gyro_agreement = 0.

  def update(self, wheel_rate, esc_rate, pose_rate=None):
    if self.bias_bounds is None:
      self.wheel_rates.fill(wheel_rate)
    self.wheel_rates[1:] = self.wheel_rates[:-1]
    self.wheel_rates[0] = wheel_rate
    if pose_rate is not None and abs(pose_rate - esc_rate) <= self.HALF_STEP:
      self.gyro_agreement = min(self.gyro_agreement + self.dt, self.RESPONSE_WINDOW)
    else:
      self.gyro_agreement = 0.
    wheel_low = np.minimum(self.wheel_rates[1:], self.wheel_rates[:-1])
    wheel_high = np.maximum(self.wheel_rates[1:], self.wheel_rates[:-1])
    esc_low, esc_high = esc_rate - self.HALF_STEP, esc_rate + self.HALF_STEP
    low, high = esc_low - wheel_high, esc_high - wheel_low
    if self.bias_bounds is not None:
      low = np.maximum(low, self.bias_bounds[0])
      high = np.minimum(high, self.bias_bounds[1])
    possible = low <= high
    if not possible.any():
      self.bias_bounds = esc_low - wheel_high, esc_high - wheel_low
      return esc_rate
    self.bias_bounds = low, high
    if esc_rate != 0.:
      return esc_rate
    if self.gyro_agreement >= self.RESPONSE_WINDOW:
      return pose_rate
    lower = max(esc_low, (wheel_low + low)[possible].min())
    upper = min(esc_high, (wheel_high + high)[possible].max())
    return float((lower + upper) * 0.5)


class EscCommandResponse:
  MIN_GAIN, MAX_GAIN = 0.25, 2.

  def __init__(self, dt, rack_response_time, request_rate):
    response_times = np.arange(rack_response_time / 2, 2 * rack_response_time + dt / 2, dt)
    self.alpha = -np.expm1(-dt / response_times)
    count = 1 + math.ceil((rack_response_time + EscYawRate.RESPONSE_WINDOW) / dt)
    self.history = np.full((2 * count - 1, len(response_times)), request_rate)
    self.previous_yaw = None
    self.reset_fit()

  def reset_fit(self):
    self.samples = 0
    self.mean_request = np.zeros_like(self.history)
    self.mean_yaw = self.yaw_ss = 0.
    self.request_ss = np.zeros_like(self.history)
    self.cross_sum = np.zeros_like(self.history)
    self.fit = None
    self.bounds = None

  def fit_response(self, yaw):
    self.samples += 1
    dx, dy = self.history - self.mean_request, yaw - self.mean_yaw
    self.mean_request += dx / self.samples
    self.mean_yaw += dy / self.samples
    self.request_ss += dx * (self.history - self.mean_request)
    self.cross_sum += dx * (yaw - self.mean_yaw)
    self.yaw_ss += dy * (yaw - self.mean_yaw)

    half = EscYawRate.HALF_STEP
    if self.samples < 10 or self.yaw_ss < self.samples * (3 * half) ** 2:
      return None
    gain = np.divide(self.cross_sum, self.request_ss, out=np.zeros_like(self.history), where=self.request_ss > 0.)
    residual = self.yaw_ss - gain * self.cross_sum
    best = np.unravel_index(residual.argmin(), residual.shape)
    if self.MIN_GAIN < gain[best] < self.MAX_GAIN and residual[best] <= self.samples * (2 * half) ** 2:
      return best, np.clip(gain, self.MIN_GAIN, self.MAX_GAIN)
    return None

  def update(self, request_rate, yaw, fallback):
    half = EscYawRate.HALF_STEP
    history = self.history
    code_rate = round(yaw / (2 * half)) * (2 * half)
    if not math.isclose(yaw, code_rate, rel_tol=1e-7):
      if self.previous_yaw is not None:
        self.reset_fit()
      self.previous_yaw = None
      history.fill(request_rate)
      return yaw
    previous = history.copy()
    history[2:] = previous[:-2]
    history[0] += self.alpha * (request_rate - history[0])
    history[1] = 0.5 * (history[0] + history[2])
    change = history - previous
    if self.previous_yaw is not None and abs(yaw - self.previous_yaw) > self.MAX_GAIN * np.max(abs(change)) + 4 * half:
      self.reset_fit()
    self.previous_yaw = yaw

    if yaw != 0.:
      self.fit = self.fit_response(yaw)
    if self.fit is None:
      self.bounds = None
      return fallback
    best, gain = self.fit
    predicted = self.mean_yaw + gain[best] * (history[best] - self.mean_request[best])
    if abs(predicted - yaw) > 4 * half:
      self.reset_fit()
      return fallback

    low, high = yaw - half, yaw + half
    if self.bounds is None:
      self.bounds = np.full_like(history, low), np.full_like(history, high)
    else:
      motion = gain * change
      self.bounds = np.clip(self.bounds[0] + motion, low, high), np.clip(self.bounds[1] + motion, low, high)
    return float((self.bounds[0][best] + self.bounds[1][best]) * 0.5)


class YawSensorCheck:
  MAX_MEASURED_YAW_RATE = math.radians(163.815)
  MIN_TURNING_YAW_RATE = math.radians(2.)
  MAX_ZERO_TIME = 0.2

  def __init__(self, dt):
    self.max_zero_steps = round(self.MAX_ZERO_TIME / dt)
    self.zero_steps = 0

  def update(self, yaw_rate, rack_curvature, rack_valid, speed):
    if yaw_rate != 0.:
      self.zero_steps = 0
    elif rack_valid and abs(rack_curvature * speed) > self.MIN_TURNING_YAW_RATE:
      self.zero_steps = min(self.zero_steps + 1, self.max_zero_steps)
    return math.isfinite(yaw_rate) and abs(yaw_rate) < self.MAX_MEASURED_YAW_RATE and self.zero_steps < self.max_zero_steps


class YawCurvatureCorrection:
  MAX_ACCEL_CORRECTION = 0.5
  YAW_FILTER_TIME = 0.4
  BIAS_FILTER_TIME = 1.0
  YAW_LEAD_TIME = 0.7
  RACK_RESPONSE_TIME = 0.16
  RACK_FILTER_TIME = 2.0
  HEADING_TIME = 5.0
  MAX_HEADING_ACCEL = 0.15

  def __init__(self, dt):
    self.dt = dt
    self.heading_error = 0.
    self.esc_yaw = EscYawRate(dt)
    self.command_response = None
    self.yaw_error = FirstOrderFilter(0., self.YAW_FILTER_TIME, dt)
    self.yaw_bias = FirstOrderFilter(0., self.BIAS_FILTER_TIME, dt)
    self.expected_rack = FirstOrderFilter(0., self.RACK_RESPONSE_TIME, dt, initialized=False)
    self.rack_bias = FirstOrderFilter(0., self.RACK_FILTER_TIME, dt)

  def update(self, wheel_curvature, yaw_rate, speed, last_request, rack_curvature, active, desired, pose_yaw=None):
    valid = all(map(math.isfinite, (wheel_curvature, yaw_rate, speed, last_request, rack_curvature, desired)))
    if not active or not valid or speed <= 5. or abs(yaw_rate * speed) > 15.:
      self.heading_error = 0.
      self.esc_yaw.reset()
      self.command_response = None
      self.yaw_error.x = self.yaw_bias.x = 0.
      self.expected_rack.initialized = False
      self.rack_bias.x = 0.
      return 0.

    target_accel = desired * speed ** 2
    heading_weight = clip(1. - abs(target_accel) / self.MAX_HEADING_ACCEL, 0., 1.)
    if heading_weight > 0.:
      esc_rate = yaw_rate
      yaw_rate = self.esc_yaw.update(wheel_curvature * speed, esc_rate, pose_yaw)
      if pose_yaw is None or not math.isfinite(pose_yaw):
        wire_steps = math.floor(abs(last_request) / VW_CURVATURE_STEP + 0.5)
        request_rate = math.copysign(wire_steps * VW_CURVATURE_STEP, last_request) * speed
        if self.command_response is None:
          self.command_response = EscCommandResponse(self.dt, self.RACK_RESPONSE_TIME, request_rate)
        yaw_rate = self.command_response.update(request_rate, esc_rate, yaw_rate)
      else:
        self.command_response = None
      max_heading = self.MAX_HEADING_ACCEL * self.HEADING_TIME / speed
      if self.expected_rack.initialized:
        self.heading_error = clip(self.heading_error + (desired * speed - yaw_rate) * self.dt, -max_heading, max_heading)
    else:
      self.heading_error = 0.
      self.esc_yaw.reset()
      self.command_response = None

    error = self.yaw_error.update(clip(wheel_curvature * speed ** 2 - yaw_rate * speed, -2., 2.))
    error = clip(error, -self.MAX_ACCEL_CORRECTION, self.MAX_ACCEL_CORRECTION)
    transient = error - self.yaw_bias.update(error)
    rack_error = self.expected_rack.update(last_request) - rack_curvature
    rack_accel_error = clip(rack_error * speed ** 2, -self.MAX_ACCEL_CORRECTION, self.MAX_ACCEL_CORRECTION)
    correction = error + self.YAW_LEAD_TIME / self.BIAS_FILTER_TIME * transient + self.rack_bias.update(rack_accel_error)
    correction += heading_weight * self.heading_error * speed / self.HEADING_TIME
    blend = min((speed ** 2 - 5. ** 2) / (25. ** 2 - 5. ** 2), 1.)
    return blend * clip(correction, -self.MAX_ACCEL_CORRECTION, self.MAX_ACCEL_CORRECTION) / speed ** 2


class OverrideReturn:
  MIN_OVERRIDE_TIME = 0.24
  MAX_REBOUND_TIME = 0.5
  MAX_FOLLOW_TIME = 0.5
  MAX_WHEEL_GAP = 0.1
  MAX_WHEEL_DISTANCE = 0.3
  MAX_WHEEL_MISMATCH = 1.0
  RETURN_JERK = 0.75
  MIN_STEERING_POWER = 20

  def __init__(self, dt):
    self.dt = dt
    self.reset()

  def reset(self):
    self.driver_side = 0
    self.override_steps = 0
    self.rebound_steps = 0
    self.follow_steps = 0
    self.wheel_side = 0.
    self.start_distance = 0.
    self.offset = 0.

  def update(self, request, last_command, rack, rack_valid, wheel_curvature, speed, driver_side, steering_power):
    self.rebound_steps = max(self.rebound_steps - 1, 0)
    if driver_side != 0:
      self.override_steps = self.override_steps + 1 if driver_side == self.driver_side else 1
      self.driver_side = driver_side
      if self.override_steps >= round(self.MIN_OVERRIDE_TIME / self.dt):
        self.rebound_steps = round(self.MAX_REBOUND_TIME / self.dt)
      self.follow_steps = 0
      self.offset = 0.
      return request

    speed_squared = max(speed, 1.) ** 2
    rack_trusted = (rack_valid and math.isfinite(wheel_curvature) and
                    abs(rack - wheel_curvature) * speed_squared <= self.MAX_WHEEL_MISMATCH)
    if self.override_steps > 0:
      self.override_steps = 0
      if self.rebound_steps > 0 and rack_trusted and steering_power >= self.MIN_STEERING_POWER:
        self.follow_steps = round(self.MAX_FOLLOW_TIME / self.dt)
        self.wheel_side = math.copysign(1., rack - request)
        self.start_distance = min(abs(rack - request), self.MAX_WHEEL_DISTANCE / speed_squared)

    if self.follow_steps > 0:
      self.follow_steps -= 1
      wheel = request + self.wheel_side * min(self.wheel_side * (rack - request), self.start_distance)
      behind_wheel = self.wheel_side * (wheel - last_command) * speed_squared > self.MAX_WHEEL_GAP
      if rack_trusted and behind_wheel and self.follow_steps > 0:
        return wheel
      self.follow_steps = 0
      self.offset = self.wheel_side * min(max(self.wheel_side * (last_command - request), 0.), self.start_distance)

    step = self.RETURN_JERK * self.dt / speed_squared
    if abs(self.offset) <= step:
      self.offset = 0.
      return request
    self.offset -= math.copysign(step, self.offset)
    return request + self.offset


class CurvatureSmoother():
  def __init__(self, speed_bp, tau_v, dt):
    self.speed_bp = speed_bp
    self.tau_v = tau_v
    self.dt = dt
    self.stage_1 = 0.
    self.stage_2 = 0.

  def reset(self, curvature):
    self.stage_1 = curvature
    self.stage_2 = curvature

  def update(self, curvature, v_ego, *, single_stage=False):
    tau = float(np.interp(v_ego, self.speed_bp, self.tau_v))
    alpha = 1. - math.exp(-self.dt / tau)
    self.stage_1 += alpha * (curvature - self.stage_1)
    self.stage_2 += alpha * (self.stage_1 - self.stage_2)
    return self.stage_1 if single_stage else self.stage_2
