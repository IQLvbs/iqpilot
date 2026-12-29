"""
Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms
"""
import math
import numpy as np
from collections import namedtuple

from iqdbc.car import structs, rate_limit, DT_CTRL
from iqdbc.car.vehicle_model import VehicleModel
from iqdbc.car.lateral import apply_steer_angle_limits_simple
from iqdbc.car.tesla.values import CarControllerParams
from iqdbc.lvbs.car.tesla.values import TeslaFlagsIQ


DT_LAT_CTRL = DT_CTRL * CarControllerParams.STEER_STEP

STEERING_DEG_PHASE_LEAD_COEFF = 8.0

STEER_OVERRIDE_MIN_TORQUE = 0.35
STEER_OVERRIDE_MAX_TORQUE = 2.5
STEER_OVERRIDE_MAX_LAT_ACCEL = 1.5
STEER_OVERRIDE_LAT_ACCEL_GAIN_LIMIT = 10

STEER_OVERRIDE_MAX_LAT_JERK = 2.0
STEER_OVERRIDE_MAX_LAT_JERK_CENTERING = CarControllerParams.ANGLE_LIMITS.MAX_LATERAL_JERK
STEER_OVERRIDE_LAT_JERK_GAIN_LIMIT = 100
STEER_OVERRIDE_TORQUE_RANGE = STEER_OVERRIDE_MAX_TORQUE - STEER_OVERRIDE_MIN_TORQUE

STEER_OVERRIDE_TORQUE_ZERO_TAU = 60.0
STEER_OVERRIDE_TORQUE_ZERO_MAX = 0.5

STEER_DESIRED_LIMITER_ALLOW_SPEED = 6.0
STEER_DESIRED_LIMITER_ACCEL = 100
STEER_DESIRED_LIMITER_OVERRIDE_ACTIVE_COUNTER = 0.7

STEER_RESUME_RATE_LIMIT_RAMP_RATE = 500

STEER_OVERRIDE_OFF_SPEED = 23.0 / 3.6
STEER_OVERRIDE_ON_SPEED = 25.0 / 3.6
STEER_OVERRIDE_FADE_TIME = 0.5


TorqueBlendDataIQ = namedtuple("TorqueBlendDataIQ",
                                ["steeringAngleDeg", "lat_active", "control_type"])

def get_steer_from_lat_accel(lat_accel, v_ego: float, VM: VehicleModel):
  curvature = lat_accel / (max(1, v_ego) ** 2)
  return math.degrees(VM.get_steer_from_curvature(curvature, v_ego, 0))


def apply_bounds(signal: float, limit: float) -> float:
  return float(np.clip(signal, -limit, limit))


def apply_deadzone(signal: float, deadzone: float) -> float:
  return signal - apply_bounds(signal, deadzone)


def calc_override_angle_limited(torque: float, vEgo: float, VM: VehicleModel, lat_accel) -> float:

  torque_to_angle = get_steer_from_lat_accel(lat_accel, vEgo, VM) / STEER_OVERRIDE_TORQUE_RANGE

  gain_limit = STEER_OVERRIDE_LAT_ACCEL_GAIN_LIMIT
  override_angle_target = torque * min(torque_to_angle, gain_limit)

  return override_angle_target


def calc_override_angle_delta_limited(torque: float, vEgo: float, VM: VehicleModel, lat_jerk) -> float:

  lat_jerk = min(lat_jerk, CarControllerParams.ANGLE_LIMITS.MAX_LATERAL_JERK)

  torque_to_angle = get_steer_from_lat_accel(lat_jerk, vEgo, VM) / STEER_OVERRIDE_TORQUE_RANGE
  gain_limit = min(STEER_OVERRIDE_LAT_JERK_GAIN_LIMIT, CarControllerParams.ANGLE_LIMITS.MAX_ANGLE_RATE / DT_CTRL / STEER_OVERRIDE_TORQUE_RANGE)
  override_angle_rate = torque * min(torque_to_angle, gain_limit)

  return apply_bounds(override_angle_rate * DT_LAT_CTRL, CarControllerParams.ANGLE_LIMITS.MAX_ANGLE_RATE)


class SteeringTorqueZero:
  def __init__(self):
    self._zero = 0.0

  def reset(self) -> None:
    self._zero = 0.0

  def update(self, torque: float, learning: bool) -> float:
    if learning:
      self._zero += (torque - self._zero) * (DT_LAT_CTRL / STEER_OVERRIDE_TORQUE_ZERO_TAU)
      self._zero = apply_bounds(self._zero, STEER_OVERRIDE_TORQUE_ZERO_MAX)
    return torque - self._zero


class SteerRateLimiter:
  def __init__(self):
    self._last = 0.0

  def reset(self, angle: float) -> None:
    self._last = angle

  def update(self, angle: float, angle_delta_lim: float) -> float:
    angle_lim = rate_limit(angle, self._last, -angle_delta_lim, angle_delta_lim)
    self._last = angle_lim
    return angle_lim


class SteerAccelLimiter:
  def __init__(self):
    self.delta_rl = SteerRateLimiter()
    self.angle_cmd = 0.0

  def reset(self, angle: float) -> None:
    self.delta_rl.reset(0)
    self.angle_cmd = angle

  def update(self, angle_target: float, max_rate: float, accel: float, decel: float, dt: float) -> float:
    if dt <= 0.0:
      return self.angle_cmd

    accel_delta = max(0.0, accel) * (dt * dt)
    decel_delta = max(0.0, decel) * (dt * dt)

    err = angle_target - self.angle_cmd
    err = apply_bounds(err, max(0.0, max_rate) * dt)

    if err * self.delta_rl._last < 0:
      delta = decel_delta
    else:
      delta = accel_delta

    if decel == np.inf and err * self.delta_rl._last < 0:
      self.delta_rl._last = 0
      angle_out = self.angle_cmd
    else:
      self.delta_rl._last = self.delta_rl.update(err, delta)
      if decel == np.inf:
        self.delta_rl._last = apply_bounds(self.delta_rl._last, abs(err))
      angle_out = self.angle_cmd + self.delta_rl._last

    self.angle_cmd = angle_out

    return angle_out


class TorqueBlendController:
  def __init__(self):
    self.coop_apply_angle_last = 0
    self.blend_apply_angle_last_sat = 0
    self.override_angle_accu = 0
    self.override_active_counter = 0
    self.resume_rate_limiter_delta = SteerRateLimiter()
    self.resume_rate_limiter = SteerRateLimiter()
    self.override_accel_rate_limiter = SteerAccelLimiter()
    self.torque_zero = SteeringTorqueZero()
    self.debug_angle_desired_limited = 0
    self.speed_allows_override = False
    self.override_weight = 0.0

  def apply_override_angle_above_min_speed(self, lat_active: bool, steering_torque: float, vEgo: float, VM: VehicleModel) -> float:
    self.speed_allows_override = vEgo >= (STEER_OVERRIDE_OFF_SPEED if self.speed_allows_override else STEER_OVERRIDE_ON_SPEED)
    target = 1.0 if self.speed_allows_override else 0.0
    if lat_active:
      self.override_weight += apply_bounds(target - self.override_weight, DT_LAT_CTRL / STEER_OVERRIDE_FADE_TIME)
    else:
      self.override_weight = target

    driver_torque = self.torque_zero.update(steering_torque, lat_active and self.speed_allows_override)
    if self.override_weight <= 0.0:
      self.override_angle_accu = 0
      return 0.0

    fading_speed = max(vEgo, STEER_OVERRIDE_OFF_SPEED)
    return self.override_weight * self.apply_override_angle_combined(lat_active, driver_torque, fading_speed, VM)

  def apply_override_angle_direct(self, lat_active: bool, driverTorque: float, vEgo: float, VM: VehicleModel) -> float:
    if not lat_active:
      return 0.0

    steering_torque_with_deadzone = apply_deadzone(driverTorque, STEER_OVERRIDE_MIN_TORQUE)
    angle_override = calc_override_angle_limited(steering_torque_with_deadzone, vEgo, VM, STEER_OVERRIDE_MAX_LAT_ACCEL)
    return angle_override

  def apply_override_angle_relative(self, lat_active: bool, driverTorque: float, vEgo: float,
                                    VM: VehicleModel, unwind_weight: float = 1.0) -> float:
    if not lat_active:
      self.override_angle_accu = 0
      return 0

    unwind = (self.coop_apply_angle_last - self.blend_apply_angle_last_sat) * unwind_weight
    if self.override_angle_accu * unwind > 0:
      unwind = apply_bounds(unwind, abs(self.override_angle_accu))
      self.override_angle_accu -= unwind

    if self.override_angle_accu > 0 and abs(vEgo) > 0.1:
      torque_biased = driverTorque - STEER_OVERRIDE_MIN_TORQUE
    elif self.override_angle_accu < 0 and abs(vEgo) > 0.1:
      torque_biased = driverTorque + STEER_OVERRIDE_MIN_TORQUE
    else:
      torque_biased = apply_deadzone(driverTorque, STEER_OVERRIDE_MIN_TORQUE)

    angle_override_delta = calc_override_angle_delta_limited(torque_biased, vEgo, VM,
                          STEER_OVERRIDE_MAX_LAT_JERK if (torque_biased * self.override_angle_accu) > 0
                          else STEER_OVERRIDE_MAX_LAT_JERK_CENTERING)

    new_override_angle_accu = self.override_angle_accu + angle_override_delta
    if (new_override_angle_accu * self.override_angle_accu) < 0 and abs(driverTorque) < STEER_OVERRIDE_MIN_TORQUE:
      new_override_angle_accu = 0

    self.override_angle_accu = new_override_angle_accu

    return self.override_angle_accu

  def apply_override_angle_combined(self, lat_active: bool, driverTorque: float, vEgo: float, VM: VehicleModel) -> float:
    if not lat_active:
      return 0

    override_envelope = get_steer_from_lat_accel(STEER_OVERRIDE_MAX_LAT_ACCEL, vEgo, VM)
    direct_override_capability = calc_override_angle_limited(STEER_OVERRIDE_TORQUE_RANGE, vEgo, VM,
                                                            STEER_OVERRIDE_MAX_LAT_ACCEL) / override_envelope

    angle_override_direct = self.apply_override_angle_direct(lat_active, driverTorque, vEgo, VM)
    relative_weight = 1.0 - direct_override_capability
    if relative_weight > 0.0:
      self.apply_override_angle_relative(lat_active, driverTorque, vEgo, VM, unwind_weight=relative_weight)
      self.override_angle_accu = apply_bounds(self.override_angle_accu, override_envelope / relative_weight)
    else:
      self.center_override_angle_accu(vEgo, VM)

    return angle_override_direct * direct_override_capability + self.override_angle_accu * relative_weight

  def center_override_angle_accu(self, vEgo: float, VM: VehicleModel) -> None:
    centering_delta = calc_override_angle_delta_limited(STEER_OVERRIDE_TORQUE_RANGE, vEgo, VM,
                                                       STEER_OVERRIDE_MAX_LAT_JERK_CENTERING)
    self.override_angle_accu -= apply_bounds(self.override_angle_accu, centering_delta)

  def overriding_steer_desired_accel_limit(self, lat_active: bool, apply_angle: float, vEgo: float, steeringTorque: float) -> float:
    if not lat_active:
      self.override_accel_rate_limiter.reset(apply_angle)
      return apply_angle

    if abs(steeringTorque) >= STEER_OVERRIDE_MIN_TORQUE:
      self.override_active_counter = 0
    else:
      self.override_active_counter += DT_LAT_CTRL
      self.override_active_counter = min(self.override_active_counter, STEER_DESIRED_LIMITER_OVERRIDE_ACTIVE_COUNTER)

    max_angle_rate = CarControllerParams.ANGLE_LIMITS.MAX_ANGLE_RATE / DT_LAT_CTRL
    max_angle_accel = max_angle_rate / DT_LAT_CTRL
    if vEgo < STEER_DESIRED_LIMITER_ALLOW_SPEED:
      max_angle_accel = np.interp(
        self.override_active_counter,
        [0, STEER_DESIRED_LIMITER_OVERRIDE_ACTIVE_COUNTER],
        [STEER_DESIRED_LIMITER_ACCEL, max_angle_accel]
      )
    return self.override_accel_rate_limiter.update(apply_angle, max_angle_rate, max_angle_accel, np.inf, DT_LAT_CTRL)

  def resume_steer_desired_rate_limit(self, lat_active: bool, apply_angle: float, steering_angle: float) -> float:
    if not lat_active:
      self.resume_rate_limiter_delta.reset(0)
      self.resume_rate_limiter.reset(steering_angle)
      return steering_angle

    angle_rate_delta_lim = self.resume_rate_limiter_delta.update(CarControllerParams.ANGLE_LIMITS.MAX_ANGLE_RATE,
                                                         STEER_RESUME_RATE_LIMIT_RAMP_RATE * DT_LAT_CTRL**2)
    apply_angle_lim = self.resume_rate_limiter.update(apply_angle, angle_rate_delta_lim)
    return apply_angle_lim

  def update(self, apply_angle, lat_active, CP_IQ: structs.IQCarParams, CS: structs.CarState, VM: VehicleModel) -> TorqueBlendDataIQ:
    steeringAngleDegPhaseLead = CS.out.steeringAngleDeg + CS.out.steeringRateDeg / STEERING_DEG_PHASE_LEAD_COEFF

    angle_coop_enabled = CP_IQ.flags & TeslaFlagsIQ.COOP_STEERING.value

    apply_angle = self.resume_steer_desired_rate_limit(lat_active, apply_angle, steeringAngleDegPhaseLead)

    if angle_coop_enabled:
      self.debug_angle_desired_limited = apply_angle #! debug

      apply_angle += self.apply_override_angle_above_min_speed(lat_active, CS.out.steeringTorque, CS.out.vEgo, VM)

    self.coop_apply_angle_last = apply_angle
    self.blend_apply_angle_last_sat = apply_steer_angle_limits_simple(
      apply_angle, self.blend_apply_angle_last_sat, CS.out.vEgoRaw, CS.out.steeringAngleDeg,
      lat_active, CarControllerParams, VM, limit_rate=True,
    )

    return TorqueBlendDataIQ(self.blend_apply_angle_last_sat, lat_active, 1)
