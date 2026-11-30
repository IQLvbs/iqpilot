# Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms
import math

import numpy as np
import pytest

from iqdbc.car.lateral import CurvatureSteeringLimits, apply_std_curvature_limits
from iqdbc.car.volkswagen.interface import CarInterface
from iqdbc.car.volkswagen.mebutils import CurvatureSmoother, EscCommandResponse, EscYawRate, YawCurvatureCorrection
from iqdbc.car.volkswagen.values import CAR, CarControllerParams

DT = 0.01
STEER_STEP = 2
EPS_TAU = 0.25
EPS_DELAY = 0.01
YAW_DELAY = 0.06
POSE_DELAY = 0.03
POSE_PERIOD_STEPS = 5
HIGHWAY_SPEED = 29.0
HIGHWAY_EPS_SCALE = 1.37
TEST_FREQUENCIES = np.arange(0.3, 1.55, 0.1)
PLAN_AMPLITUDE = 2e-5
PEAK_POWER_LIMIT = 1.7
CROSSWIND_CURVATURE = 0.3e-3
CROSSWIND_OFFSET_LIMIT = 1.25


def platform_params(platform):
  fingerprint = {bus: {} for bus in range(7)}
  cp = CarInterface.get_params(platform, fingerprint, [], alpha_long=False, is_release=False, docs=False)
  return CarControllerParams(cp)


def eps_scale(speed):
  return float(np.interp(speed, [10.5, 15.5, 21.5, 29.0], [0.96, 1.04, 1.15, HIGHWAY_EPS_SCALE]))


def run_loop(ccp, plan, speed, single_stage, disturbance=None):
  smoother = CurvatureSmoother(ccp.CURVATURE_SMOOTH_SPEED_BP, ccp.CURVATURE_SMOOTH_TAU_V, DT * STEER_STEP)
  yaw_correction = YawCurvatureCorrection(DT * STEER_STEP)
  limits = CurvatureSteeringLimits(ccp.CURVATURE_LIMITS.CURVATURE_MAX)
  eps_queue = [0.0] * (int(round(EPS_DELAY / DT)) + 1)
  yaw_queue = [0.0] * (int(round(YAW_DELAY / DT)) + 1)
  pose_queue = [0.0] * (int(round(POSE_DELAY / DT)) + 1)
  eps_curvature = 0.0
  applied = 0.0
  measured = 0.0
  vehicle = np.zeros(len(plan))
  for i, desired in enumerate(plan):
    if i % STEER_STEP == 0:
      if i % POSE_PERIOD_STEPS == 0:
        measured = pose_queue[0]
      wheel_curvature = eps_curvature / eps_scale(speed)
      correction = yaw_correction.update(wheel_curvature, measured * speed, speed, applied, eps_curvature, True, desired)
      command = smoother.update(desired + eps_curvature - wheel_curvature + correction, speed, single_stage=single_stage)
      applied = apply_std_curvature_limits(command, applied, speed, eps_curvature, False, STEER_STEP, True, limits)
    eps_queue.append(applied)
    eps_curvature += DT * (eps_queue.pop(0) - eps_curvature) / EPS_TAU
    yaw_queue.append(eps_curvature)
    true_curvature = yaw_queue.pop(0) / eps_scale(speed)
    if disturbance is not None:
      true_curvature += disturbance[i]
    pose_queue.append(true_curvature)
    pose_queue.pop(0)
    vehicle[i] = true_curvature
  return vehicle


def closed_loop_peak_power(ccp, single_stage):
  seconds = 60.0
  t = np.arange(0, seconds, DT)
  phases = np.random.default_rng(7).uniform(0, 2 * math.pi, len(TEST_FREQUENCIES))
  plan = sum(PLAN_AMPLITUDE * np.sin(2 * math.pi * f * t + p) for f, p in zip(TEST_FREQUENCIES, phases))
  vehicle = run_loop(ccp, plan, HIGHWAY_SPEED, single_stage)
  settled = slice(int(10 / DT), None)
  window = t[settled] - t[settled][0]
  powers = []
  for f in TEST_FREQUENCIES:
    basis = np.exp(-2j * math.pi * f * window)
    ratio = abs(np.sum(vehicle[settled] * basis)) / abs(np.sum(plan[settled] * basis))
    powers.append(ratio ** 2)
  return max(powers)


def crosswind_peak_offset(ccp, single_stage):
  steps = int(30 / DT)
  t = np.arange(steps) * DT
  disturbance = np.where(t > 5, CROSSWIND_CURVATURE, 0.0)
  vehicle = run_loop(ccp, np.zeros(steps), HIGHWAY_SPEED, single_stage, disturbance)
  offset = np.cumsum(np.cumsum(vehicle * HIGHWAY_SPEED ** 2)) * DT * DT
  return float(np.abs(offset).max())


@pytest.mark.parametrize("platform", [CAR.VOLKSWAGEN_ID4_MK1, CAR.VOLKSWAGEN_ID4_MK2, CAR.VOLKSWAGEN_GOLF_MK8])
def test_highway_loop_does_not_amplify_plan_wiggle(platform):
  assert closed_loop_peak_power(platform_params(platform), platform != CAR.VOLKSWAGEN_GOLF_MK8) <= PEAK_POWER_LIMIT


@pytest.mark.parametrize("platform", [CAR.VOLKSWAGEN_ID4_MK1, CAR.VOLKSWAGEN_ID4_MK2, CAR.VOLKSWAGEN_GOLF_MK8])
def test_highway_loop_still_rejects_a_crosswind_step(platform):
  assert crosswind_peak_offset(platform_params(platform), platform != CAR.VOLKSWAGEN_GOLF_MK8) <= CROSSWIND_OFFSET_LIMIT


@pytest.mark.parametrize("platform", [CAR.VOLKSWAGEN_ID4_MK2, CAR.VOLKSWAGEN_GOLF_MK8])
def test_highway_crosswind_reverses_then_stops(platform):
  t = np.arange(0., 120., DT)
  disturbance = np.select([t <= 5., t <= 35., t <= 65.], [0., CROSSWIND_CURVATURE, -CROSSWIND_CURVATURE])
  vehicle = run_loop(platform_params(platform), np.zeros_like(t), HIGHWAY_SPEED, platform != CAR.VOLKSWAGEN_GOLF_MK8, disturbance)
  offset = np.cumsum(np.cumsum(vehicle * HIGHWAY_SPEED ** 2)) * DT ** 2
  assert np.max(np.abs(offset)) <= CROSSWIND_OFFSET_LIMIT


def test_yaw_correction_is_bounded_and_drops_on_override_or_invalid_feedback():
  controller = YawCurvatureCorrection(DT * STEER_STEP)
  for _ in range(300):
    correction = controller.update(0.003, -0.05, HIGHWAY_SPEED, 0.003, 0., True, 0.)
    assert abs(correction) * HIGHWAY_SPEED ** 2 <= controller.MAX_ACCEL_CORRECTION
  assert correction > 0.
  assert controller.update(0.003, -0.05, HIGHWAY_SPEED, 0.003, 0., False, 0.) == 0.
  assert controller.update(0., 0., HIGHWAY_SPEED, 0., 0., True, 0.) == 0.
  assert controller.update(0., math.nan, HIGHWAY_SPEED, 0., 0., True, 0.) == 0.
  assert controller.update(0., -0.05, 0., 0., 0., True, 0.) == 0.


def test_yaw_estimate_stays_in_reported_can_code_after_disagreement_and_reset():
  observer = EscYawRate(0.02)
  rng = np.random.default_rng(8)
  for wheel, yaw in rng.normal(0., 0.05, (500, 2)):
    esc = round(yaw / (2 * observer.HALF_STEP)) * 2 * observer.HALF_STEP
    assert abs(observer.update(wheel, esc, 1.) - esc) <= observer.HALF_STEP + 1e-12
  observer.reset()
  for _ in range(20):
    assert observer.update(0., 0., math.nan) == 0.


def test_command_response_needs_observable_motion_and_stays_inside_native_yaw_code():
  dt = DT * STEER_STEP
  tau = YawCurvatureCorrection.RACK_RESPONSE_TIME
  observer = EscCommandResponse(dt, tau, 0.)
  half = EscYawRate.HALF_STEP
  for _ in range(50):
    assert observer.update(0., 0., half / 4) == half / 4

  rate = 0.
  refined = False
  for i in range(400):
    request = 0.01 * math.sin(i * dt)
    rate += -math.expm1(-dt / tau) * (0.8 * request - rate)
    code = round(rate / (2 * half)) * 2 * half
    estimate = observer.update(request, code, code)
    assert abs(code - estimate) <= half + 1e-12
    refined |= abs(code - estimate) > half / 10
  assert refined
  changed = 500 * (2 * half)
  assert observer.update(request, changed, changed) == changed
  assert observer.update(request, 1.5 * half, 0.) == 1.5 * half
