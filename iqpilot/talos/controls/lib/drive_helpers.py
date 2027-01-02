import math
from iqpilot.cereal import log
import numpy as np
from iqpilot.common.constants import ACCELERATION_DUE_TO_GRAVITY
from iqpilot.common.realtime import DT_CTRL, DT_MDL
from iqdbc.car.lateral import ISO_LATERAL_ACCEL

MIN_SPEED = 1.0
CONTROL_N = 17
MAX_CURVATURE = 0.4
MIN_STABLE_DELAY = 0.3

MAX_LATERAL_JERK = 5.0
MAX_LATERAL_ACCEL_NO_ROLL = ISO_LATERAL_ACCEL
MAX_LATERAL_ACCEL_NO_ROLL_OVERRIDE = ISO_LATERAL_ACCEL
DEFAULT_STOPPING_SPEED = 0.25


def should_stop(v_ego: float, a_target: float, stopping_speed: float = DEFAULT_STOPPING_SPEED) -> bool:
  return bool(v_ego < stopping_speed and a_target < 0.1)


def clamp(val, min_val, max_val):
  clamped_val = float(np.clip(val, min_val, max_val))
  return clamped_val, clamped_val != val

def smooth_value(val, prev_val, tau, dt=DT_MDL):
  alpha = 1 - np.exp(-dt/tau) if tau > 0 else 1
  return alpha * val + (1 - alpha) * prev_val

MODEL_SMOOTHING_STD_LOW = 0.15
MODEL_SMOOTHING_STD_HIGH = 0.25
MODEL_SMOOTHING_MAX_TOTAL_SEC = 0.60

def dynamic_lat_smooth_extra_seconds(y_std_1s: float, max_extra_seconds: float) -> float:
  if max_extra_seconds <= 0.0:
    return 0.0
  return float(np.interp(y_std_1s, [MODEL_SMOOTHING_STD_LOW, MODEL_SMOOTHING_STD_HIGH], [0.0, max_extra_seconds]))

def clip_curvature(v_ego, prev_curvature, new_curvature, roll, override=False) -> tuple[float, bool]:
  v_ego = max(v_ego, MIN_SPEED)
  max_curvature_rate = MAX_LATERAL_JERK / (v_ego ** 2)
  new_curvature = np.clip(new_curvature,
                          prev_curvature - max_curvature_rate * DT_CTRL,
                          prev_curvature + max_curvature_rate * DT_CTRL)

  max_lat_accel_no_roll = MAX_LATERAL_ACCEL_NO_ROLL_OVERRIDE if override else MAX_LATERAL_ACCEL_NO_ROLL
  roll_compensation = roll * ACCELERATION_DUE_TO_GRAVITY
  max_lat_accel = max_lat_accel_no_roll + roll_compensation
  min_lat_accel = -max_lat_accel_no_roll + roll_compensation
  new_curvature, limited_accel = clamp(new_curvature, min_lat_accel / v_ego ** 2, max_lat_accel / v_ego ** 2)

  new_curvature, limited_max_curv = clamp(new_curvature, -MAX_CURVATURE, MAX_CURVATURE)
  return float(new_curvature), limited_accel or limited_max_curv


def get_accel_from_plan(speeds, accels, t_idxs, action_t=DT_MDL, stopping_speed=DEFAULT_STOPPING_SPEED):
  if len(speeds) == len(t_idxs):
    v_now = speeds[0]
    a_now = accels[0]
    if action_t < MIN_STABLE_DELAY:
      v_target = v_now + (action_t / MIN_STABLE_DELAY) * (np.interp(MIN_STABLE_DELAY, t_idxs, speeds) - v_now)
    else:
      v_target = np.interp(action_t, t_idxs, speeds)
    a_target = 2 * (v_target - v_now) / (action_t) - a_now
  else:
    v_now = 0.0
    v_target = 0.0
    a_target = 0.0
  return a_target, should_stop(v_now, a_target, stopping_speed)

def curv_from_psis(psi_target, psi_rate, vego, action_t):
  vego = np.clip(vego, MIN_SPEED, np.inf)
  curv_from_psi = psi_target / (vego * action_t)
  return 2*curv_from_psi - psi_rate / vego

def get_curvature_from_plan(yaws, yaw_rates, t_idxs, vego, action_t):
  psi_target = np.interp(action_t, t_idxs, yaws)
  psi_rate = yaw_rates[0]
  return curv_from_psis(psi_target, psi_rate, vego, action_t)


Selection = log.ControlsState.LateralActionSelection
ActionSource = log.ModelDataV2.Action.LateralActionSource
LookaheadContract = log.ModelDataV2.Action.LegacyLookahead.Contract


def select_lateral_curvature(model_v2, active: bool, current_curvature: float, maneuver_curvature: float | None,
                             lookahead_enabled: bool, controller_eligible: bool) -> tuple[float, int]:
  if not active:
    return current_curvature, Selection.inactive
  if maneuver_curvature is not None:
    return maneuver_curvature, Selection.maneuver

  action = model_v2.action
  curvature = action.desiredCurvature
  if not lookahead_enabled:
    return curvature, Selection.lookaheadDisabled
  if not controller_eligible:
    return curvature, Selection.controllerUnsupported
  if action.lateralActionSource.raw != ActionSource.plan:
    return curvature, Selection.modelUnsupported

  candidate = action.legacyLookahead
  if candidate.contract.raw != LookaheadContract.planOrientationV1:
    return curvature, Selection.modelUnsupported
  if not math.isfinite(candidate.desiredCurvature) or not math.isfinite(candidate.horizonSeconds) or candidate.horizonSeconds <= 0.0:
    return curvature, Selection.invalidLookahead
  return candidate.desiredCurvature, Selection.legacyLookahead
