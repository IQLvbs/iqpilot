import math
import numpy as np
from dataclasses import dataclass
from iqdbc.car import structs, rate_limit, DT_CTRL, ACCELERATION_DUE_TO_GRAVITY
from iqdbc.car.vehicle_model import VehicleModel
from iqdbc.car.fastmath import clip as np_clip

FRICTION_THRESHOLD = 0.2

ISO_LATERAL_ACCEL = 3.0
ISO_LATERAL_JERK = 5.0
AVERAGE_ROAD_ROLL = 0.06
MAX_LATERAL_ACCEL = ISO_LATERAL_ACCEL + (ACCELERATION_DUE_TO_GRAVITY * AVERAGE_ROAD_ROLL)
MAX_LATERAL_JERK = 3.0 + (ACCELERATION_DUE_TO_GRAVITY * AVERAGE_ROAD_ROLL)

@dataclass
class AngleSteeringLimits:
  STEER_ANGLE_MAX: float
  ANGLE_RATE_LIMIT_UP: tuple[list[float], list[float]]
  ANGLE_RATE_LIMIT_DOWN: tuple[list[float], list[float]]

  MAX_LATERAL_ACCEL: float = 0
  MAX_LATERAL_JERK: float = 0
  MAX_ANGLE_RATE: float = math.inf


@dataclass
class CurvatureSteeringLimits:
  CURVATURE_MAX: float
  MAX_LATERAL_ACCEL: float = MAX_LATERAL_ACCEL
  MAX_LATERAL_JERK: float = MAX_LATERAL_JERK

  def apply_limits(self, apply_curvature: float, apply_curvature_last: float, v_ego: float, curvature: float,
                   lat_active: bool, steer_step: int) -> float:
    v_ego = max(v_ego, 1)

    max_curvature = self.MAX_LATERAL_ACCEL / (v_ego ** 2)
    new_apply_curvature = float(np_clip(apply_curvature, -max_curvature, max_curvature))

    max_jerk = (self.MAX_LATERAL_JERK / (v_ego ** 2)) * (steer_step * DT_CTRL)
    new_apply_curvature = float(np_clip(new_apply_curvature, apply_curvature_last - max_jerk, apply_curvature_last + max_jerk))

    if not lat_active:
      new_apply_curvature = curvature

    return float(np_clip(new_apply_curvature, -self.CURVATURE_MAX, self.CURVATURE_MAX))


def apply_driver_steer_torque_limits(apply_torque: int, apply_torque_last: int, driver_torque: float, LIMITS, steer_max: int | None = None):
  if steer_max is None:
    steer_max = LIMITS.STEER_MAX

  driver_max_torque = steer_max + (LIMITS.STEER_DRIVER_ALLOWANCE + driver_torque * LIMITS.STEER_DRIVER_FACTOR) * LIMITS.STEER_DRIVER_MULTIPLIER
  driver_min_torque = -steer_max + (-LIMITS.STEER_DRIVER_ALLOWANCE + driver_torque * LIMITS.STEER_DRIVER_FACTOR) * LIMITS.STEER_DRIVER_MULTIPLIER
  max_steer_allowed = max(min(steer_max, driver_max_torque), 0)
  min_steer_allowed = min(max(-steer_max, driver_min_torque), 0)
  apply_torque = np_clip(apply_torque, min_steer_allowed, max_steer_allowed)

  if apply_torque_last > 0:
    apply_torque = np_clip(apply_torque, max(apply_torque_last - LIMITS.STEER_DELTA_DOWN, -LIMITS.STEER_DELTA_UP),
                           apply_torque_last + LIMITS.STEER_DELTA_UP)
  else:
    apply_torque = np_clip(apply_torque, apply_torque_last - LIMITS.STEER_DELTA_UP,
                           min(apply_torque_last + LIMITS.STEER_DELTA_DOWN, LIMITS.STEER_DELTA_UP))

  return int(round(float(apply_torque)))


def apply_dist_to_meas_limits(val, val_last, val_meas,
                              STEER_DELTA_UP, STEER_DELTA_DOWN,
                              STEER_ERROR_MAX, STEER_MAX):
  max_lim = min(max(val_meas + STEER_ERROR_MAX, STEER_ERROR_MAX), STEER_MAX)
  min_lim = max(min(val_meas - STEER_ERROR_MAX, -STEER_ERROR_MAX), -STEER_MAX)

  val = np_clip(val, min_lim, max_lim)

  if val_last > 0:
    val = np_clip(val,
                  max(val_last - STEER_DELTA_DOWN, -STEER_DELTA_UP),
                  val_last + STEER_DELTA_UP)
  else:
    val = np_clip(val,
                  val_last - STEER_DELTA_UP,
                  min(val_last + STEER_DELTA_DOWN, STEER_DELTA_UP))

  return float(val)


def apply_meas_steer_torque_limits(apply_torque, apply_torque_last, motor_torque, LIMITS):
  return int(round(apply_dist_to_meas_limits(apply_torque, apply_torque_last, motor_torque,
                                             LIMITS.STEER_DELTA_UP, LIMITS.STEER_DELTA_DOWN,
                                             LIMITS.STEER_ERROR_MAX, LIMITS.STEER_MAX)))


def apply_std_steer_angle_limits(apply_angle: float, apply_angle_last: float, v_ego: float, steering_angle: float,
                                 lat_active: bool, limits: AngleSteeringLimits) -> float:
  steer_up = apply_angle_last * apply_angle >= 0. and abs(apply_angle) > abs(apply_angle_last)
  rate_limits = limits.ANGLE_RATE_LIMIT_UP if steer_up else limits.ANGLE_RATE_LIMIT_DOWN

  angle_rate_lim = np.interp(v_ego, rate_limits[0], rate_limits[1])
  new_apply_angle = np_clip(apply_angle, apply_angle_last - angle_rate_lim, apply_angle_last + angle_rate_lim)

  if not lat_active:
    new_apply_angle = steering_angle

  return float(np_clip(new_apply_angle, -limits.STEER_ANGLE_MAX, limits.STEER_ANGLE_MAX))


def _get_max_curvature_jerk(v_ego: float, steer_step: int) -> float:
  ts_elapsed = steer_step * DT_CTRL
  curvature_rate_limit = ISO_LATERAL_JERK / (max(v_ego, 1.0) ** 2)
  return curvature_rate_limit * ts_elapsed


def _get_max_curvature(v_ego: float) -> tuple[float, float]:
  max_curvature = MAX_LATERAL_ACCEL / (max(v_ego, 1.0) ** 2)
  return -max_curvature, max_curvature


def apply_std_curvature_limits(apply_curvature: float, apply_curvature_last: float, v_ego: float, curvature: float, override: bool,
                               steer_step: int, lat_active: bool, limits: CurvatureSteeringLimits) -> float:
  min_curvature, max_curvature = _get_max_curvature(v_ego)
  new_apply_curvature = float(np_clip(apply_curvature, min_curvature, max_curvature))

  # rate limit last: panda takes its speed from older samples, so a falling lateral accel cap must not step faster than the jerk limit
  max_jerk = _get_max_curvature_jerk(v_ego, steer_step)
  new_apply_curvature = float(np_clip(new_apply_curvature, apply_curvature_last - max_jerk, apply_curvature_last + max_jerk))

  if not lat_active:
    new_apply_curvature = curvature

  return float(np_clip(new_apply_curvature, -limits.CURVATURE_MAX, limits.CURVATURE_MAX))


def get_max_angle_delta_vm(v_ego_raw: float, VM: VehicleModel, limits):
  max_curvature_rate_sec = limits.ANGLE_LIMITS.MAX_LATERAL_JERK / (v_ego_raw ** 2)
  max_angle_rate_sec = math.degrees(VM.get_steer_from_curvature(max_curvature_rate_sec, v_ego_raw, 0))
  return max_angle_rate_sec * (DT_CTRL * limits.STEER_STEP)


def get_max_angle_vm(v_ego_raw: float, VM: VehicleModel, limits):
  max_curvature = limits.ANGLE_LIMITS.MAX_LATERAL_ACCEL / (v_ego_raw ** 2)
  return math.degrees(VM.get_steer_from_curvature(max_curvature, v_ego_raw, 0))


def apply_steer_angle_limits_vm(apply_angle: float, apply_angle_last: float, v_ego_raw: float, steering_angle: float,
                                lat_active: bool, limits, VM: VehicleModel) -> float:
  v_ego_raw = max(v_ego_raw, 1)

  max_angle_delta = get_max_angle_delta_vm(v_ego_raw, VM, limits)

  max_angle_delta = min(max_angle_delta, limits.ANGLE_LIMITS.MAX_ANGLE_RATE)
  new_apply_angle = rate_limit(apply_angle, apply_angle_last, -max_angle_delta, max_angle_delta)

  max_angle = get_max_angle_vm(v_ego_raw, VM, limits)
  new_apply_angle = np_clip(new_apply_angle, -max_angle, max_angle)

  if not lat_active:
    new_apply_angle = steering_angle

  return float(np_clip(new_apply_angle, -limits.ANGLE_LIMITS.STEER_ANGLE_MAX, limits.ANGLE_LIMITS.STEER_ANGLE_MAX))


def apply_steer_angle_limits_simple(apply_angle: float, apply_angle_last: float, v_ego_raw: float, steering_angle: float,
                                    lat_active: bool, limits, VM: VehicleModel, prog_map_x: list[float] | None = None,
                                    prog_map_y: list[float] | None = None, *, limit_rate: bool = False) -> float:
  angle_limits = limits.ANGLE_LIMITS
  if not lat_active:
    if limit_rate:
      return float(np_clip(steering_angle, -angle_limits.STEER_ANGLE_MAX, angle_limits.STEER_ANGLE_MAX))
    return steering_angle

  v_ego_raw = max(v_ego_raw, 1)

  corrected_angle = apply_angle
  if prog_map_x is not None and prog_map_y is not None:
    apply_angle = np_clip(apply_angle, -angle_limits.STEER_ANGLE_MAX, angle_limits.STEER_ANGLE_MAX)
    new_angle_abs = np.interp(abs(apply_angle), prog_map_x, prog_map_y)
    corrected_angle = -new_angle_abs if apply_angle < 0 else new_angle_abs

  if limit_rate:
    lat_accel_per_degree = abs(VM.calc_curvature(math.radians(1.0), v_ego_raw, 0)) * v_ego_raw ** 2
    max_accel_delta = angle_limits.MAX_LATERAL_JERK * DT_CTRL * limits.STEER_STEP
    max_angle_delta = min(max_accel_delta / lat_accel_per_degree, angle_limits.MAX_ANGLE_RATE)
    corrected_angle = rate_limit(corrected_angle, apply_angle_last, -max_angle_delta, max_angle_delta)

  desired_curvature = VM.calc_curvature(math.radians(corrected_angle), v_ego_raw, 0)
  desired_lat_accel = abs(desired_curvature * v_ego_raw ** 2)

  if desired_lat_accel > angle_limits.MAX_LATERAL_ACCEL:
    scale_factor = angle_limits.MAX_LATERAL_ACCEL / desired_lat_accel
    corrected_angle *= scale_factor

  final_angle = np_clip(corrected_angle, -angle_limits.STEER_ANGLE_MAX, angle_limits.STEER_ANGLE_MAX)

  return float(final_angle)

def common_fault_avoidance(fault_condition: bool, request: bool, above_limit_frames: int,
                           max_above_limit_frames: int, max_mismatching_frames: int = 1):

  if request and fault_condition:
    above_limit_frames += 1
  else:
    above_limit_frames = 0

  # Some brands ignore the workaround without multiple messages on the bus, so count extra frames before setting the request bit high again
  if above_limit_frames > max_above_limit_frames:
    request = False

  if above_limit_frames >= max_above_limit_frames + max_mismatching_frames:
    above_limit_frames = 0

  return above_limit_frames, request


def apply_center_deadzone(error, deadzone):
  if (error > - deadzone) and (error < deadzone):
    error = 0.
  return error


def get_friction(lateral_accel_error: float, lateral_accel_deadzone: float, friction_threshold: float,
                 torque_params: structs.CarParams.LateralTorqueTuning) -> float:
  friction_interp = np.interp(
    apply_center_deadzone(lateral_accel_error, lateral_accel_deadzone),
    [-friction_threshold, friction_threshold],
    [-torque_params.friction * torque_params.latAccelFactor, torque_params.friction * torque_params.latAccelFactor]
  )
  return float(friction_interp)
