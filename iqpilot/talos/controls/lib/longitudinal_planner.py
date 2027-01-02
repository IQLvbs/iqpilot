#!/usr/bin/env python3
"""
Copyright © IQ.Lvbs, apart of Project Teal Lvbs, All Rights Reserved, licensed under https://konn3kt.com/tos
"""
import numpy as np

import iqpilot.cereal.messaging as messaging
from iqdbc.car.limits import ACCEL_MIN, ACCEL_MAX
from iqpilot.cereal import log
from iqpilot.common.constants import CV
from iqpilot.common.filter_simple import FirstOrderFilter
from iqpilot.common.params import Params, UnknownKeyName
from iqpilot.common.realtime import DT_MDL
from iqpilot.talos.iqmodeld.config import ModelConstants
from iqpilot.talos.controls.lib.longcontrol import LongCtrlState
from iqpilot.talos.controls.lib.lead_assist.lead_plan import T_IDXS as T_IDXS_PLAN
from iqpilot.talos.controls.lib.drive_helpers import CONTROL_N, DEFAULT_STOPPING_SPEED, should_stop
from iqpilot.talos.controls.lib.drive_helpers import get_accel_from_plan as get_accel_from_plan
from iqpilot.talos.car.cruise import V_CRUISE_MAX, V_CRUISE_UNSET
from iqpilot.common.swaglog import cloudlog
from iqpilot.common.issue_debug import log_issue_limited

from iqpilot.talos.controls.lib.speed_targets import SpeedTargets
from iqpilot.talos.controls.lib.speed_targets import LongitudinalPlanSource as IQPlanSource
from iqpilot.talos.controls.lib.e2e_distance_controller import E2EDistanceController, DistanceControlState
from iqpilot.talos.controls.lib.lead_assist.lead_assist import CAMERA_LAG, LeadAssist
from iqpilot.talos.controls.lib.longitudinal_personality import get_profile, scale_model_accel
from iqpilot.talos.controls.lib.stop_offset import BASE_LEAD_GAP, CONTROLLER_VERSION, VALIDATION_MAX_OFFSET, LeadStopTargets, StopFrame, StopOffset, \
  StopOffsetPlan
from iqpilot.common.filter_simple import clip as fast_clip, make_gradient

LongitudinalPlanSource = log.LongitudinalPlan.LongitudinalPlanSource

CONTROL_N_T_IDX = np.array(ModelConstants.T_IDXS[:CONTROL_N])
gradient_over_control_horizon = make_gradient(CONTROL_N_T_IDX)
A_CRUISE_MIN = -1.2
MODEL_ACCEL_BOUND = 20.0
A_CRUISE_MIN_NAV = -1.5
J_CRUISE_VALS = [1.6, 1.2, 0.8, 0.6]
J_CRUISE_BP = [0., 10.0, 25., 40.]
CRUISE_STOP_SPEED = 1.0
MIN_ALLOW_THROTTLE_SPEED = 2.5
ALLOW_THROTTLE_THRESHOLD = 0.4

BRAKE_HOLD_END_JERK = 5.0
BRAKE_HOLD_END_TAU = 0.25
STOP_BRAKING_GAIN = 2.0
STOP_BRAKING_FLOOR = 0.5
STOP_MIN_REMAINING = 0.5

E2E_CRUISE_MIN_SPEED = 2.0
E2E_CRUISE_CONVERGENCE_TAU = 15.0
E2E_CRUISE_ACCEL_MAX = 0.5
E2E_MODEL_SPEED_HORIZON = 5.0
E2E_ACCEL_INTENT_BP = [-0.05, 0.05]
E2E_MODEL_SPEED_INTENT_BP = [-0.5, 0.0]
E2E_TRAJECTORY_DECAY_TAU = 3.0
TRAJECTORY_DECAY = np.exp(-np.asarray(ModelConstants.T_IDXS) / E2E_TRAJECTORY_DECAY_TAU)
TRAJECTORY_STEPS = np.diff(ModelConstants.T_IDXS)


def get_cruise_accel(max_accel, v_cruise, v_ego, a_cruise_prev, a_target_prev, dt, accel_coast, allow_throttle, min_accel=A_CRUISE_MIN,
                     rise_jerk_scale=1.0):
  if not allow_throttle:
    clipped_accel_coast = max(accel_coast, ACCEL_MIN)
    coast_limit = np.interp(v_ego, [MIN_ALLOW_THROTTLE_SPEED, MIN_ALLOW_THROTTLE_SPEED * 2], [max_accel, clipped_accel_coast])
    max_accel = min(max_accel, coast_limit)

  target_accel = fast_clip(v_cruise - v_ego, min_accel, max_accel)
  j_cruise = np.interp(v_ego, J_CRUISE_BP, J_CRUISE_VALS)
  target_accel = float(fast_clip(target_accel, min(a_cruise_prev, a_target_prev) - j_cruise * dt, a_cruise_prev + j_cruise * rise_jerk_scale * dt))

  cruise_should_stop = v_cruise == 0.0 and v_ego < CRUISE_STOP_SPEED
  return target_accel, cruise_should_stop


def get_lead_distance(radarState):
  if radarState.leadOne.status and (not radarState.leadTwo.status or radarState.leadOne.dRel < radarState.leadTwo.dRel):
    return radarState.leadOne.dRel
  if radarState.leadTwo.status:
    return radarState.leadTwo.dRel
  return 0


def plausible_model_accel(accel):
  return float('nan') if np.isfinite(accel) and abs(accel) > MODEL_ACCEL_BOUND else accel


def get_e2e_accel(v_ego, v_cruise, model_v, a_target, should_stop):
  if should_stop or v_cruise <= v_ego or len(model_v) != len(T_IDXS_PLAN):
    return a_target

  accel = min((v_cruise - v_ego) / E2E_CRUISE_CONVERGENCE_TAU, E2E_CRUISE_ACCEL_MAX)
  if accel <= a_target:
    return a_target
  accel_intent = np.interp(a_target, E2E_ACCEL_INTENT_BP, [0.0, 1.0])
  model_speed = np.interp(E2E_MODEL_SPEED_HORIZON, T_IDXS_PLAN, model_v)
  speed_intent = np.interp(model_speed - v_ego, E2E_MODEL_SPEED_INTENT_BP, [0.0, 1.0])
  correction = (accel - a_target) * min(accel_intent, speed_intent)
  max_correction = max(v_ego - E2E_CRUISE_MIN_SPEED, 0.0) / E2E_CRUISE_CONVERGENCE_TAU
  return float(a_target + min(correction, max_correction))


def personality_stop_offset(custom_distance, personality):
  extra = max(get_profile(personality).stop_distance - BASE_LEAD_GAP, 0.0)
  return min(max(custom_distance, 0.0) + extra, VALIDATION_MAX_OFFSET)


def stop_braking_limit(v_ego, remaining):
  return STOP_BRAKING_GAIN * v_ego ** 2 / (2.0 * max(remaining, STOP_MIN_REMAINING)) + STOP_BRAKING_FLOOR


def rollout_trajectory(v_now, a_now, a_target):
  accels = a_target * TRAJECTORY_DECAY
  accels[0] = a_now
  steps = TRAJECTORY_STEPS * (accels[1:] + accels[:-1]) / 2.0
  speeds = np.maximum(v_now + np.concatenate(([0.0], np.cumsum(steps))), 0.0)
  control_accels = accels[:CONTROL_N]
  return speeds[:CONTROL_N], control_accels, gradient_over_control_horizon(control_accels), float(np.max(speeds))


class LongitudinalPlanner(SpeedTargets):
  def __init__(self, CP, CP_IQ, init_v=0.0, init_a=0.0, dt=DT_MDL, *, stop_offset_m=None):
    self.CP = CP
    self.stopping_speed = CP_IQ.longitudinalStoppingSpeedOverride or DEFAULT_STOPPING_SPEED
    SpeedTargets.__init__(self, self.CP, CP_IQ, stop_offset_m=stop_offset_m)
    self.assist = LeadAssist(dt, self.stopping_speed, CP.longitudinalActuatorDelay, braking_rule='point', lead_variant='hold',
                             stop_accel=CP.stopAccel)
    self.fcw = False
    self.dt = dt
    self.allow_throttle = True

    self.a_desired = init_a
    self.v_desired_filter = FirstOrderFilter(init_v, 2.0, self.dt)
    self.a_cruise = init_a
    self.brake_hold = False
    self.output_a_target = 0.0
    self.output_should_stop = False
    self.plan_source = LongitudinalPlanSource.cruise
    self.launch_speed = 0.0
    self.launch_peak_speed = 0.0
    try:
      distance_control_enabled = Params().get_bool("IQE2EDistanceControl")
    except UnknownKeyName:
      distance_control_enabled = False
    self.distance_control = E2EDistanceController(distance_control_enabled, dt)

    self.active_lead_plan = self.assist.lead_plan
    self.v_desired_trajectory = np.zeros(CONTROL_N)
    self.a_desired_trajectory = np.zeros(CONTROL_N)
    self.j_desired_trajectory = np.zeros(CONTROL_N)
    self.stop_offset = StopOffset(max(self.custom_stop_distance.distance, 0.0), CONTROL_N_T_IDX, delay=CP.longitudinalActuatorDelay, dt=dt)
    self.lead_stops = LeadStopTargets(dt)
    self.stop_plan = StopOffsetPlan()
    self.stop_position = 0.0
    self.stop_time = None
    self.stop_previous_speed = init_v

  def update_stop_offset(self, sm, reset_state):
    cs = sm['carState']
    offset = personality_stop_offset(self.custom_stop_distance.distance, sm['talosState'].personality)
    if not self.custom_stop_distance.valid:
      self.stop_offset.reset()
      self.lead_stops.reset()
      self.stop_plan = StopOffsetPlan(state='invalidConfiguration')
      self.stop_time = None
      self.stop_previous_speed = cs.vEgo
      return
    if offset != self.stop_offset.offset:
      self.stop_offset = StopOffset(offset, CONTROL_N_T_IDX, delay=self.CP.longitudinalActuatorDelay, dt=self.dt)
      self.lead_stops.reset()
    now = (self.stop_time + self.dt) if self.stop_time is not None else 0.0
    radar_fresh = True
    if hasattr(sm, 'logMonoTime'):
      now = max(sm.logMonoTime[s] for s in ('carState', 'modelV2', 'radarState')) * 1e-9
      radar_fresh = (sm.valid['radarState'] and sm.alive['radarState']
                     and 0.0 <= now - sm.logMonoTime['radarState'] * 1e-9 <= 0.2)
    elapsed = self.dt if self.stop_time is None else now - self.stop_time
    if not 0.0 <= elapsed <= 0.2:
      self.stop_offset.reset()
      self.lead_stops.reset()
      elapsed = 0.0
    self.stop_position += (self.stop_previous_speed + cs.vEgo) * 0.5 * elapsed
    self.stop_previous_speed, self.stop_time = cs.vEgo, now
    active = (self.CP.openpilotLongitudinalControl and not reset_state
              and sm['talosState'].enabled and sm['carControl'].longActive)
    override = cs.gasPressed or bool(getattr(sm['iqCarState'], 'accelPressed', False))
    frame = StopFrame(now, self.stop_position, cs.vEgo, cs.aEgo, active, override, self.a_desired, self.v_desired_filter.x)
    if active and not override:
      rs = sm['radarState']
      targets = self.lead_stops.update(frame, (rs.leadOne, rs.leadTwo)) if radar_fresh else ()
    else:
      self.lead_stops.reset()
      targets = ()
    self.stop_plan = self.stop_offset.update(frame, targets)

  @staticmethod
  def parse_model(model_msg):
    if (len(model_msg.position.x) == ModelConstants.IDX_N and
      len(model_msg.velocity.x) == ModelConstants.IDX_N and
      len(model_msg.acceleration.x) == ModelConstants.IDX_N):
      v = np.interp(T_IDXS_PLAN, ModelConstants.T_IDXS, model_msg.velocity.x)
    else:
      v = np.zeros(len(T_IDXS_PLAN))
    if len(model_msg.meta.disengagePredictions.gasPressProbs) > 1:
      throttle_prob = model_msg.meta.disengagePredictions.gasPressProbs[1]
    else:
      throttle_prob = 1.0
    return v, throttle_prob

  def update(self, sm):
    SpeedTargets.update(self, sm)

    v_ego = sm['carState'].vEgo
    v_cruise_kph = min(sm['carState'].vCruise, V_CRUISE_MAX)
    v_cruise = v_cruise_kph * CV.KPH_TO_MS
    if sm['controlsState'].forceDecel:
      v_cruise = 0.0

    long_control_off = sm['controlsState'].longControlState == LongCtrlState.off

    reset_state = long_control_off if self.CP.openpilotLongitudinalControl else not sm['talosState'].enabled
    v_cruise_initialized = sm['carState'].vCruise != V_CRUISE_UNSET
    reset_state = reset_state or not v_cruise_initialized

    if reset_state:
      self.v_desired_filter.x = v_ego
      self.a_desired = fast_clip(sm['carState'].aEgo, ACCEL_MIN, ACCEL_MAX)
      self.a_cruise = self.a_desired
      self.assist.reset()

    self.v_desired_filter.x = max(0.0, self.v_desired_filter.update(v_ego))
    model_v, throttle_prob = self.parse_model(sm['modelV2'])
    self.allow_throttle = throttle_prob > ALLOW_THROTTLE_THRESHOLD or v_ego <= MIN_ALLOW_THROTTLE_SPEED

    v_cruise = SpeedTargets.update_targets(self, sm, self.v_desired_filter.x, v_cruise)

    self.update_stop_offset(sm, reset_state)

    a_prev = self.a_desired
    min_accel = A_CRUISE_MIN_NAV if self.source == IQPlanSource.nav else A_CRUISE_MIN
    action_t = self.CP.longitudinalActuatorDelay + DT_MDL
    output_a_target, output_should_stop = self.plan(sm, v_ego, v_cruise, min_accel, model_v, action_t, reset_state)

    if self.fcw:
      cloudlog.info("FCW triggered")

    self.output_should_stop = bool(output_should_stop)
    self.launch_speed = 0.0
    if not self.output_should_stop:
      self.launch_speed = float(max(min(self.launch_peak_speed, np.max(model_v)), 0.0))
    self.output_a_target = fast_clip(output_a_target, ACCEL_MIN, ACCEL_MAX)

    self.a_desired = float(self.output_a_target)
    self.v_desired_filter.x = self.v_desired_filter.x + self.dt * (self.output_a_target + a_prev) / 2.0

  def plan(self, sm, v_ego, v_cruise, min_accel, model_v, action_t, reset_state):
    orientation = sm['carControl'].orientationNED
    accel_coast = np.sin(orientation[1]) * -5.65 - 0.3 if len(orientation) == 3 else ACCEL_MAX
    steer_angle_without_offset = sm['carState'].steeringAngleDeg - sm['vehicleParameters'].angleOffsetDeg
    personality = sm['talosState'].personality
    radar_state = sm['radarState']
    has_lead = bool(radar_state.leadOne.status or radar_state.leadTwo.status)

    engaged = bool(not reset_state and sm['talosState'].enabled and sm['carControl'].longActive)
    accel_continuity = not (reset_state or sm['carState'].standstill)
    follow_reference = self.assist.update_follow(sm, self.v_desired_filter.x, self.a_desired, personality, action_t, accel_continuity)
    a_ref, stop_ref = follow_reference

    a_model = plausible_model_accel(sm['modelV2'].action.desiredAcceleration)
    stop_model = sm['modelV2'].action.shouldStop
    if not has_lead:
      a_model = get_e2e_accel(v_ego, v_cruise, model_v, a_model, stop_model)
      if not stop_model:
        a_model = scale_model_accel(a_model, personality)

    self.a_cruise, stop_cruise = get_cruise_accel(ACCEL_MAX, v_cruise, v_ego, self.a_cruise, self.a_desired, self.dt, accel_coast,
                                                   self.allow_throttle, min_accel, get_profile(personality).cruise_rise_jerk_scale)

    a_lead = a_ref if a_ref is not None else ACCEL_MAX

    lateral_accel = v_ego ** 2 * steer_angle_without_offset * CV.DEG_TO_RAD / (self.CP.steerRatio * self.CP.wheelbase)
    a_before_distance_control = a_model
    a_model = self.distance_control.update(
      sm, self.assist.lead_plan, a_model=a_model, a_ref=a_lead, a_cruise=self.a_cruise,
      e2e=True, engaged=bool(self.CP.openpilotLongitudinalControl and engaged),
      should_stop=stop_model or stop_ref or stop_cruise or self.stop_plan.active,
      fcw=False, allow_throttle=self.allow_throttle, lateral_accel=lateral_accel,
    )

    assist = self.assist.update(sm, self.v_desired_filter.x, self.a_desired, a_model, personality, action_t, engaged,
                                3.0 + max(self.custom_stop_distance.distance, 0.0), follow_reference=follow_reference)
    self.fcw = assist.fcw
    if self.fcw and (self.distance_control.enabled or self.distance_control.state.active):
      self.distance_control.state = DistanceControlState(enabled=self.distance_control.enabled, originalAcceleration=a_before_distance_control,
                                                          correctedAcceleration=a_before_distance_control)
      inhibited = self.distance_control.inhibit("braking", a_before_distance_control)
      a_model = min(a_model, inhibited) if self.distance_control.enabled else a_before_distance_control

    model_request = a_model
    held, self.brake_hold = self.brake_hold, False
    follows_model = engaged and not (self.distance_control.enabled and self.distance_control.state.active)
    if follows_model and v_ego > E2E_CRUISE_MIN_SPEED:
      if has_lead and min_accel < a_model < 0.0:
        v_start, v_end = np.interp((action_t, 2.0 * action_t), T_IDXS_PLAN, model_v)
        planned_accel = (v_end - v_start) / action_t
        if np.isfinite(planned_accel):
          jerk = np.interp(v_ego, J_CRUISE_BP, J_CRUISE_VALS)
          a_model = min(a_model, max(min_accel, planned_accel, self.a_desired - jerk * self.dt))
      if a_model > self.a_desired:
        response_time = action_t + CAMERA_LAG
        recovery = self.a_desired + self.dt / response_time * (a_model - self.a_desired)
        if has_lead and a_model > 0.0:
          horizon = self.assist.lead_plan.t_follow
          forecast = (np.interp(horizon, T_IDXS_PLAN, model_v) - model_v[0]) / horizon
          response_distance = v_ego * response_time
          if np.isfinite(forecast) and forecast > 0.0 and assist.closest_gap > response_distance:
            free_fraction = min((assist.closest_gap - response_distance) / response_distance, 1.0)
            recovery += free_fraction * max(forecast - recovery, 0.0)
        held, self.brake_hold = False, a_model > recovery
        a_model = min(a_model, recovery)

    if not np.isfinite(a_model):
      a_model = assist.a_target if assist.a_target is not None else 0.0

    holding_stop = (sm['carState'].standstill and stop_model and
                    sm['controlsState'].longControlState == LongCtrlState.stopping and not assist.active)
    candidates = [(self.a_cruise, LongitudinalPlanSource.cruise, stop_cruise), (a_model, LongitudinalPlanSource.e2e, stop_model)]
    if (self.CP.openpilotLongitudinalControl and engaged and not holding_stop and not self.distance_control.enabled
        and assist.a_ref is not None and assist.a_ref < model_request):
      a_mpc, lead_source = self.assist.braking_candidate(model_request, assist.a_ref, action_t)
      if a_mpc < a_model:
        candidates.insert(0, (a_mpc, lead_source, should_stop(v_ego, a_mpc, self.stopping_speed)))
    if held and follows_model and not sm['carState'].standstill:
      hold_end = self.a_desired + self.dt * max(BRAKE_HOLD_END_JERK, (a_model - self.a_desired) / BRAKE_HOLD_END_TAU)
      if hold_end < a_model:
        self.brake_hold = True
        candidates.append((hold_end, LongitudinalPlanSource.e2e, stop_model))
    if assist.active:
      candidates.insert(0, (assist.a_target, assist.source, assist.should_stop))
    stop_trajectory = self.stop_plan.trajectory
    stop_accel = None
    if stop_trajectory is not None and not holding_stop:
      stop_source = LongitudinalPlanSource.lead1 if self.stop_plan.target.source == 'lead1' else LongitudinalPlanSource.lead0
      stop_accel = max(stop_trajectory.acceleration, -stop_braking_limit(v_ego, self.stop_plan.remaining))
      candidates.append((stop_accel, stop_source, stop_trajectory.should_stop))
    output_a_target, self.plan_source, _ = min(candidates, key=lambda c: c[0])
    if self.assist.holding:
      output_a_target = assist.a_target

    if stop_trajectory is not None and output_a_target == stop_accel and stop_accel == stop_trajectory.acceleration:
      self.v_desired_trajectory = np.asarray(stop_trajectory.speeds)
      self.a_desired_trajectory = np.asarray(stop_trajectory.accelerations)
      self.j_desired_trajectory = np.asarray(stop_trajectory.jerks)
      self.launch_peak_speed = float(np.max(self.v_desired_trajectory))
    else:
      self.v_desired_trajectory, self.a_desired_trajectory, self.j_desired_trajectory, self.launch_peak_speed = rollout_trajectory(
        self.v_desired_filter.x, self.a_desired, output_a_target)
      if output_a_target > 0.0:
        self.launch_peak_speed = max(self.launch_peak_speed, float(v_cruise))
    return output_a_target, any(should_stop for _, _, should_stop in candidates)

  def _fill_stop_offset(self, stop):
    stop.version = int(CONTROLLER_VERSION)
    stop.valid = bool(self.stop_plan.trajectory is not None)
    stop.configurationValid = bool(self.custom_stop_distance.valid)
    stop.requestedOffset = float(self.custom_stop_distance.requested_distance)
    stop.supportedSources = ['lead']
    stop.state = str(self.stop_plan.state)
    if self.stop_plan.target is not None:
      stop.eventId = int(self.stop_plan.target.event_id)
      stop.source = str(self.stop_plan.target.source)
      stop.baselineDistance = float(self.stop_plan.target.position - self.stop_position)
      stop.distance = float(self.stop_plan.remaining)
      stop.uncertainty = float(self.stop_plan.target.uncertainty)
      stop.shortfall = float(self.stop_plan.shortfall)

  def publish(self, sm, pm):
    plan_send = messaging.new_message('longitudinalPlan')

    gate_services = ['carState', 'controlsState', 'talosState', 'radarState']
    plan_send.valid = sm.all_checks(service_list=gate_services)
    if not plan_send.valid:
      log_issue_limited(
        "longitudinal_plan_invalid",
        "planner",
        f"longitudinalPlan invalid alive={ {s: sm.alive[s] for s in gate_services} } "
        f"freq_ok={ {s: sm.freq_ok[s] for s in gate_services} } valid={ {s: sm.valid[s] for s in gate_services} } "
        f"subchecks=({sm.all_alive(gate_services)},{sm.all_freq_ok(gate_services)},{sm.all_valid(gate_services)}) "
        f"recheck={sm.all_checks(service_list=gate_services)}",
        interval_sec=5.0,
      )

    longitudinalPlan = plan_send.longitudinalPlan
    longitudinalPlan.modelMonoTime = sm.logMonoTime['modelV2']
    longitudinalPlan.processingDelay = (plan_send.logMonoTime - sm.logMonoTime['modelV2']) / 1e9
    longitudinalPlan.solverExecutionTime = self.active_lead_plan.solve_time

    longitudinalPlan.speeds = self.v_desired_trajectory.tolist()
    longitudinalPlan.accels = self.a_desired_trajectory.tolist()
    longitudinalPlan.jerks = self.j_desired_trajectory.tolist()

    longitudinalPlan.hasLead = sm['radarState'].leadOne.status
    longitudinalPlan.leadDistance = get_lead_distance(sm['radarState'])
    longitudinalPlan.longitudinalPlanSource = self.plan_source
    longitudinalPlan.fcw = self.fcw
    assist = self.assist.output
    longitudinalPlan.leadAssistActive = bool(assist.active)
    longitudinalPlan.leadAssistExtraDecel = float(assist.extra_decel)
    longitudinalPlan.leadAssistClosestGap = float(assist.closest_gap)
    longitudinalPlan.leadAssistMinimumGap = float(assist.minimum_gap)
    longitudinalPlan.leadAssistSlot = int(assist.slot)
    longitudinalPlan.leadAssistCollisionRisk = float(assist.collision_risk)
    longitudinalPlan.leadAssistFullBrakingRisk = float(assist.full_braking_risk)
    longitudinalPlan.leadAssistSeverity = float(assist.severity)
    longitudinalPlan.leadAssistFullBrakingSeverity = float(assist.full_braking_severity)
    longitudinalPlan.leadAssistAppliedExtraDecel = float(assist.applied_extra_decel)
    longitudinalPlan.leadAssistSeverityExtraDecel = float(assist.severity_extra_decel)

    longitudinalPlan.leadTrajectoryX0 = self.active_lead_plan.lead_xv_0[:, 0].tolist()
    longitudinalPlan.leadTrajectoryV0 = self.active_lead_plan.lead_xv_0[:, 1].tolist()
    longitudinalPlan.leadTrajectoryX1 = self.active_lead_plan.lead_xv_1[:, 0].tolist()
    longitudinalPlan.leadTrajectoryV1 = self.active_lead_plan.lead_xv_1[:, 1].tolist()

    longitudinalPlan.aTarget = float(self.output_a_target)
    longitudinalPlan.shouldStop = bool(self.output_should_stop)
    longitudinalPlan.launchSpeed = float(self.launch_speed)
    longitudinalPlan.allowBrake = True
    longitudinalPlan.allowThrottle = bool(self.allow_throttle)

    self._fill_stop_offset(longitudinalPlan.stopOffset)
    pm.send('longitudinalPlan', plan_send)

    self.publish_iq_plan(sm, pm)
