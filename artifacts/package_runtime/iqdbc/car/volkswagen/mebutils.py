import math

import numpy as np

from iqdbc.car.common.filter_simple import FirstOrderFilter
from iqdbc.car.common.numpy_fast import clip
from iqdbc.car.common.conversions import Conversions as CV
from iqdbc.car import DT_CTRL

VW_CURVATURE_STEP = 6.7e-6


def longitudinal_comfort_values(CC, CC_IQ, legacy_band):
  """Return positive/negative jerk and VW oben/unten deviation fields."""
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
  # Physical above -> unten, below -> oben. Stock Golf ACC (cae14e88932eb364 /
  # 2021-03-26--14-43-28, segments 2-3) tightens unten to zero while braking,
  # and commonly sends unten/oben = 0.192/0.125 while accelerating. Sustained
  # cruise reaches oben = 0.375; segments 0-5 never exceed unten/oben =
  # 0.192/0.5 while active. Cap the shared policy to that stock envelope.
  # This supports the original port's comments; ECU semantics are inferred.
  # Round down to DBC steps: encoding must never widen the requested band.
  unten = np.floor(min(above, 0.192) / 0.024) * 0.024
  oben = np.floor(min(below, 0.5) / 0.0625) * 0.0625
  return up, down, oben, unten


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
  # compensate non linear behaviour: boost low curvatures
  # this is either a model issue (nerfing low curvatures) or a specific steering rack behaviour
  v_points = np.array([20.0, 40.0])
  boost_values = np.array([1.5, 2.1]) # increase boost amplitude with speed
  boost = float(np.interp(v_ego, v_points, boost_values))
  steepness_values = np.array([5000.0, 3200.0]) # increase boost area with speed
  steepness = float(np.interp(v_ego, v_points, steepness_values))

  abs_kappa = abs(kappa)
  boost_factor = 1.0 + (boost - 1.0) / (1 + np.exp(steepness * (abs_kappa - kappa_thresh)))

  return np.sign(kappa) * abs_kappa * boost_factor


def map_speed_to_acc_tempolimit(v_ms):
  acc_tempolimit_kph = { # DBC Mapping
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
  # this works as long our radar does not fault while using OP
  if (acc_hud["ACC_Status_ACC"] in (3, 4) # ACC active or in override mode
      and acc_hud["ACC_EGO_Fahrzeug"] == 2 # a warning for the lead car is active
      and acc_hud["ACC_Optischer_Fahrerhinweis"] != 0 # there is an optical warning
      and acc_hud["ACC_Akustischer_Fahrerhinweis"] != 0 # there is a sound warning
      and acc_hud["ACC_Display_Prio"] == 0): # this warning has highest priority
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
