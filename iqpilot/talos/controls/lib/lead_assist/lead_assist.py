from dataclasses import dataclass
from types import SimpleNamespace

import numpy as np

from iqdbc.car.limits import ACCEL_MIN
from iqpilot.cereal import log
from iqpilot.cereal.services import SERVICE_LIST
from iqpilot.talos.controls.lib.drive_helpers import CONTROL_N, get_accel_from_plan
from iqpilot.talos.controls.lib.lead_assist.lead_plan import LeadPlan, T_IDXS as T_IDXS_PLAN
from iqpilot.talos.controls.lib.longcontrol import STANDSTILL_SPEED
from iqpilot.talos.iqmodeld.config import ModelConstants

LongitudinalPlanSource = log.LongitudinalPlan.LongitudinalPlanSource
CONTROL_N_T_IDX = np.array(ModelConstants.T_IDXS[:CONTROL_N])
ROLLOUT_T = np.arange(101) * 0.05
ROLLOUT_DT = np.diff(ROLLOUT_T, prepend=0.0)
MINIMUM_GAP = 2.0
CAMERA_LAG = 0.5
BRAKING_STEP = 0.1
SEVERITY_WEIGHT = 0.3
BRAKING_QUADRATIC_COST = 0.1
SEVERITY_MODES = ('integrated', 'peak')
BRAKING_RULES = ('severity', 'point')
LEAD_VARIANTS = ('fade', 'hold', 'hold-then-fade')
FCW_PERSIST_S = 0.15
FCW_MAX_AGE_S = 0.2
STALE_AGE_S = 0.1
DEFAULT_STDS = (0.5, 0.3, 0.5)


def integrate_speed(speed):
  speed = np.asarray(speed)
  return np.concatenate((np.zeros_like(speed[..., :1]),
                         np.cumsum((speed[..., 1:] + speed[..., :-1]) * np.diff(ROLLOUT_T) * 0.5, axis=-1)), axis=-1)


def valid_profile(values):
  return len(values) == ModelConstants.IDX_N and bool(np.all(np.isfinite(values)))


def valid_lead(lead):
  return bool(lead.status and all(np.isfinite(getattr(lead, name)) for name in
                                 ('dRel', 'vLeadK', 'aLeadK', 'aLeadTau')) and lead.aLeadTau >= 0.0)


def ego_prediction(v_ego, a_ego, desired_accel, delay, model):
  t = ROLLOUT_T
  v_delay = max(0.0, v_ego + a_ego * delay)
  ref = delay + 1.0
  v_anchor = max(0.0, v_delay + desired_accel)
  action_v = np.maximum(v_delay + desired_accel * np.maximum(t - delay, 0.0), 0.0)
  if valid_profile(model.velocity.x):
    plan_v = v_anchor + np.interp(t, ModelConstants.T_IDXS, model.velocity.x) - np.interp(ref, ModelConstants.T_IDXS, model.velocity.x)
  elif valid_profile(model.acceleration.x):
    plan_a = np.interp(t, ModelConstants.T_IDXS, model.acceleration.x)
    delta_v = integrate_speed(plan_a)
    plan_v = v_anchor + delta_v - np.interp(ref, t, delta_v)
  else:
    plan_v = action_v
  if not np.all(np.isfinite(plan_v)):
    plan_v = action_v
  blend = np.clip(t - ref, 0.0, 1.0)
  speed = np.maximum(action_v * (1.0 - blend) + plan_v * blend, 0.0)
  return np.where(t <= delay, np.maximum(v_ego + a_ego * t, 0.0), speed)


def full_braking_prediction(v_ego, a_ego, delay):
  v_ego, a_ego = np.asarray(v_ego)[..., None], np.asarray(a_ego)[..., None]
  v_delay = np.maximum(v_ego + a_ego*delay, 0.0)
  return np.where(ROLLOUT_T <= delay, np.maximum(v_ego + a_ego*ROLLOUT_T, 0.0),
                  np.maximum(v_delay + ACCEL_MIN*np.maximum(ROLLOUT_T-delay, 0.0), 0.0))


def lead_prediction(lead, times=ROLLOUT_T, *, variant='hold', window=0.65):
  if variant not in LEAD_VARIANTS:
    raise ValueError(f"unknown lead prediction: {variant}")
  elapsed = np.maximum(times - window, 0.0) if variant == 'hold-then-fade' else times
  decay = np.ones_like(times) if variant == 'hold' else np.exp(-lead.aLeadTau * elapsed ** 2 / 2.0)
  accel = lead.aLeadK * decay
  return np.maximum(lead.vLeadK + np.cumsum(np.diff(times, prepend=0.0) * accel, axis=-1), 0.0)


def candidate_braking(desired_accel):
  desired_accel = np.asarray(desired_accel)
  limit = np.where(np.isfinite(desired_accel), np.maximum(desired_accel - ACCEL_MIN, 0.0), 0.0)
  grid = np.arange(int(np.ceil(np.max(limit) / BRAKING_STEP)) + 1) * BRAKING_STEP
  candidates = np.minimum(grid, limit[..., None])
  return np.where((candidates > 0.0) & np.isclose(candidates, limit[..., None], rtol=0.0, atol=1e-7),
                  limit[..., None], candidates)


def gap_sigma(stds, lead_speed, window, *, stop_distance=3.0, severity_weight=SEVERITY_WEIGHT,
              min_braking_step=BRAKING_STEP, times=ROLLOUT_T):
  stds = np.asarray(stds)
  first_stop = np.minimum.accumulate(np.where(lead_speed <= 0.0, times, np.inf), axis=-1)
  tau = np.minimum(np.minimum(times, np.asarray(window)[..., None]), first_stop)
  x, v, a = (stds[..., i, None] for i in range(3))
  sigma = np.sqrt(x*x + (v*tau)**2 + (0.5*a*tau*tau)**2)
  step = np.maximum(np.asarray(min_braking_step), 1e-6)
  margin = np.maximum(np.asarray(stop_distance) - MINIMUM_GAP, 0.0)
  cost = step + BRAKING_QUADRATIC_COST * step*step
  bound = 2.0 * severity_weight * ROLLOUT_T[-1] * margin / (np.sqrt(2.0*np.pi) * cost)
  z = np.sqrt(2.0 * np.log(np.maximum(np.exp(0.5), bound)))
  cap = margin / z
  return np.where(np.isfinite(first_stop), np.minimum(sigma, cap[..., None]), sigma)


def normal_cdf(z):
  z = np.asarray(z)
  t = 1.0 / (1.0 + 0.2316419 * np.abs(z))
  tail = np.exp(-z*z/2.0) / np.sqrt(2.0*np.pi) * t * (0.319381530 + t * (-0.356563782 + t *
         (1.781477937 + t * (-1.821255978 + t * 1.330274429))))
  return np.where(z == 0.0, 0.5, np.where(z > 0.0, 1.0-tail, tail))


def corrected_gaps(ego_speed, lead_positions, candidates, delay):
  elapsed = np.maximum(ROLLOUT_T - delay, 0.0)
  corrected = np.maximum(ego_speed[..., None, :] - candidates[..., :, None] * elapsed, 0.0)
  gaps = lead_positions[..., None, :, :] - integrate_speed(corrected)[..., :, None, :]
  return np.where(np.all(np.isfinite(gaps), axis=-1, keepdims=True), gaps, np.inf)


def collision_risks(ego_speed, lead_positions, sigmas, candidates, delay):
  gaps = corrected_gaps(ego_speed, lead_positions, candidates, delay)
  numerator = MINIMUM_GAP - gaps
  sigma = sigmas[..., None, :, :]
  exact = np.where(numerator > 0.0, np.inf, np.where(numerator < 0.0, -np.inf, 0.0))
  z = np.divide(numerator, sigma, out=np.zeros_like(numerator), where=sigma > 0.0)
  z = np.where(sigma > 0.0, z, exact)
  return normal_cdf(np.max(z, axis=(-2, -1)))


def expected_intrusion(gaps, sigmas):
  delta = MINIMUM_GAP - gaps
  result = np.maximum(delta, 0.0)
  sigma = np.broadcast_to(sigmas, gaps.shape)
  mask = (sigma > 0.0) & (np.abs(delta) < 8.0*sigma)
  z = np.abs(delta[mask]) / sigma[mask]
  density = np.exp(-0.5*z*z) / np.sqrt(2.0*np.pi)
  correction = sigma[mask] * np.maximum(density - z*normal_cdf(-z), 0.0)
  result[mask] += correction
  return result


def intrusion_costs(ego_speed, lead_positions, sigmas, candidates, delay, mode='integrated'):
  gaps = corrected_gaps(ego_speed, lead_positions, candidates, delay)
  intrusion = expected_intrusion(gaps, sigmas[..., None, :, :])
  if mode == 'integrated':
    per_slot = np.sum(intrusion * ROLLOUT_DT, axis=-1)
  elif mode == 'peak':
    per_slot = np.max(intrusion, axis=-1) * ROLLOUT_T[-1]
  else:
    raise ValueError(f"unknown intrusion measure: {mode}")
  return np.max(per_slot, axis=-1)


def choose_braking(candidates, severities, severity_weight=SEVERITY_WEIGHT):
  costs = candidates + BRAKING_QUADRATIC_COST*candidates*candidates + severity_weight*severities
  costs = np.where(np.isfinite(costs), costs, np.inf)
  index = np.argmin(costs, axis=-1)
  chosen = np.take_along_axis(candidates, index[..., None], axis=-1)[..., 0]
  severity = np.take_along_axis(severities, index[..., None], axis=-1)[..., 0]
  valid = np.any(np.isfinite(costs), axis=-1)
  chosen = np.where(valid & np.isfinite(chosen), chosen, 0.0)
  return chosen, np.where(np.isfinite(severity), severity, 0.0), np.where(np.isfinite(severities[..., -1]), severities[..., -1], 0.0)


def point_estimate_braking(ego_speed, lead_positions, desired_accel, delay):
  desired_accel = np.asarray(desired_accel)
  hi = np.where(np.isfinite(desired_accel), np.maximum(desired_accel - ACCEL_MIN, 0.0), 0.0)
  lo = np.zeros_like(hi)
  raw = np.min(corrected_gaps(ego_speed, lead_positions, lo[..., None], delay), axis=(-3,-2,-1))
  for _ in range(18):
    mid = (lo+hi)*0.5
    gap = np.min(corrected_gaps(ego_speed, lead_positions, mid[..., None], delay), axis=(-3,-2,-1))
    hi = np.where(gap >= MINIMUM_GAP, mid, hi)
    lo = np.where(gap >= MINIMUM_GAP, lo, mid)
  return np.where(raw >= MINIMUM_GAP, 0.0, hi)


def standstill_hold_suffices(ego, full_ego, positions, leads, delay, hold_extra, holding_stop):
  inside = positions[:, 0] < MINIMUM_GAP
  if not np.any(inside):
    return False
  for close, lead in zip(inside, leads, strict=True):
    opening = lead.vRel > 0.0 and lead.vLeadK > 0.0
    if not np.isfinite(lead.vRel) or (close and not (opening or (holding_stop and lead.vRel >= 0.0))):
      return False
  required = np.full_like(positions, MINIMUM_GAP)
  required[inside] = np.minimum(MINIMUM_GAP, positions[inside] - integrate_speed(full_ego))
  hold_gaps = corrected_gaps(ego, positions, np.array([hold_extra]), delay)[0]
  return bool(np.all(np.isfinite(hold_gaps)) and np.all(hold_gaps >= required))


@dataclass
class AssistOutput:
  a_target: float | None
  a_ref: float | None
  stop_ref: bool
  should_stop: bool
  fcw: bool
  active: bool
  source: int
  extra_decel: float = 0.0
  closest_gap: float = 0.0
  minimum_gap: float = 0.0
  slot: int = 0
  collision_risk: float = 0.0
  full_braking_risk: float = 0.0
  severity: float = 0.0
  full_braking_severity: float = 0.0
  applied_extra_decel: float = 0.0
  severity_extra_decel: float = 0.0


class LeadAssist:
  def __init__(self, dt, stopping_speed, actuator_delay=0.15, *,
               severity_weight=SEVERITY_WEIGHT, lead_variant='hold', fcw_probability=None,
               braking_rule='severity', severity_mode='integrated', stop_accel=None):
    if lead_variant not in LEAD_VARIANTS or not np.isfinite(severity_weight) or severity_weight <= 0.0:
      raise ValueError("invalid lead-assist severity policy")
    if braking_rule not in BRAKING_RULES or severity_mode not in SEVERITY_MODES:
      raise ValueError("invalid lead-assist braking rule")
    if fcw_probability is not None and not 0.0 <= fcw_probability <= 1.0:
      raise ValueError("invalid lead-assist FCW probability")
    self.severity_weight = severity_weight
    self.lead_variant = lead_variant
    self.fcw_probability = fcw_probability
    self.braking_rule = braking_rule
    self.severity_mode = severity_mode
    self.dt = dt
    self.stopping_speed = stopping_speed
    self.stop_accel = stop_accel
    self.delay = actuator_delay
    self.lead_plan = LeadPlan(dt=dt)
    self.v_trajectory = np.zeros(CONTROL_N)
    self.a_trajectory = np.zeros(CONTROL_N)
    self.j_trajectory = np.zeros(CONTROL_N)
    self._std_history = {}
    self._radar_time = None
    self._ego_travel = 0.0
    self._previous_speed = 0.0
    self.reset()

  def reset(self):
    self.active = False
    self.holding = False
    self.persist = 0.0
    self.output = AssistOutput(None, None, False, False, False, False, LongitudinalPlanSource.cruise)

  def _stds(self, sm):
    model = sm['modelV2']
    stds = []
    previous = list(self._std_history.values())[-1] if self._std_history else [DEFAULT_STDS] * 2
    for slot in range(2):
      values = previous[slot]
      if slot < len(model.leadsV3):
        lead = model.leadsV3[slot]
        if lead.prob >= float(np.float32(0.45)):
          values = tuple(float(getattr(lead, name)[0]) if len(getattr(lead, name)) and
                         np.isfinite(getattr(lead, name)[0]) and getattr(lead, name)[0] >= 0.0 else default
                         for name, default in zip(('xStd', 'vStd', 'aStd'), DEFAULT_STDS))
      stds.append(values)
    if hasattr(sm, 'logMonoTime'):
      self._std_history[sm.logMonoTime['modelV2']] = stds
      if len(self._std_history) > 20:
        del self._std_history[next(iter(self._std_history))]
      return self._std_history.get(sm['radarState'].mdMonoTime, [DEFAULT_STDS] * 2)
    return stds

  def _finite_command(self, command):
    if not np.isfinite(command):
      command = self.output.a_target
    return float(np.clip(command, ACCEL_MIN, 0.0)) if command is not None and np.isfinite(command) else 0.0

  def _without_rollout(self, command, reference, retain, hold):
    source = self.output.source
    self.reset()
    self.lead_plan.reset()
    if retain:
      self.holding, self.active = bool(hold), True
      self.output = AssistOutput(command, reference[0], reference[1], False, False, True, source)
    return self.output

  def update_follow(self, sm, v_desired, a_desired, personality, action_t, accel_continuity=True):
    raw = sm['radarState']
    leads = [lead if valid_lead(lead) and np.isfinite(lead.vLead) and np.isfinite(lead.vRel)
             else SimpleNamespace(status=False) for lead in (raw.leadOne, raw.leadTwo)]
    radar_state = SimpleNamespace(leadOne=leads[0], leadTwo=leads[1])
    if not (leads[0].status or leads[1].status) or not np.all(np.isfinite([v_desired, a_desired])):
      self.lead_plan.reset()
      return None, False
    self.lead_plan.set_weights(personality=personality, accel_continuity=accel_continuity)
    self.lead_plan.set_cur_state(v_desired, a_desired)
    self.lead_plan.update(sm['modelV2'], radar_state, personality=personality, action_t=action_t, ego_accel=sm['carState'].aEgo)
    if self.lead_plan.solution_status != 0:
      return None, False
    self.v_trajectory = np.interp(CONTROL_N_T_IDX, T_IDXS_PLAN, self.lead_plan.v_solution)
    self.a_trajectory = np.interp(CONTROL_N_T_IDX, T_IDXS_PLAN, self.lead_plan.a_solution)
    self.j_trajectory = np.interp(CONTROL_N_T_IDX, T_IDXS_PLAN[:-1], self.lead_plan.j_solution)
    a_ref, stop_ref = get_accel_from_plan(self.v_trajectory, self.a_trajectory, CONTROL_N_T_IDX,
                                        action_t=action_t, stopping_speed=self.stopping_speed)
    return float(a_ref), bool(stop_ref)

  def braking_candidate(self, a_model, a_ref, action_t):
    plan = self.lead_plan
    model_propulsion = max(a_model, 0.0)
    a_joint = max(a_ref, model_propulsion - plan.braking_limit)
    individual = plan.solver.individual_states
    if individual is not None:
      speeds = np.interp(CONTROL_N_T_IDX, T_IDXS_PLAN, individual[:, 1])
      accels = np.interp(CONTROL_N_T_IDX, T_IDXS_PLAN, individual[:, 2])
      a_individual, _ = get_accel_from_plan(speeds, accels, CONTROL_N_T_IDX, action_t=action_t)
      a_individual = max(a_individual, a_ref, model_propulsion - plan.individual_limit)
      if a_individual < a_joint:
        return a_individual, plan.individual_source
    return a_joint, plan.source

  def update(self, sm, v_desired, a_desired, a_model, personality, action_t, engaged, stop_distance=3.0,
             *, follow_reference=None) -> AssistOutput:
    radar_state, cs = sm['radarState'], sm['carState']
    model_age = radar_age = 0.0
    command = self._finite_command(a_desired)
    invalid_action = not np.isfinite(a_model)
    if invalid_action:
      previous = self.output.a_target
      if previous is not None and np.isfinite(previous):
        command = min(command, previous)
      a_model = command
    invalid_ego = not np.all(np.isfinite([cs.vEgo, cs.aEgo]))
    ego_speed = cs.vEgo if np.isfinite(cs.vEgo) else self._previous_speed
    self._ego_travel += (self._previous_speed + ego_speed) * 0.5 * self.dt
    self._previous_speed = ego_speed
    if hasattr(sm, 'logMonoTime'):
      now = max(sm.logMonoTime[s] for s in ('carState', 'modelV2', 'radarState')) * 1e-9
      model_age = max(0.0, now - sm.logMonoTime['modelV2'] * 1e-9)
      radar_age = max(0.0, now - sm.logMonoTime['radarState'] * 1e-9)
      if self._radar_time != sm.logMonoTime['radarState']:
        self._radar_time = sm.logMonoTime['radarState']
        self._ego_travel = ego_speed * radar_age
    stale = max(model_age, radar_age) > STALE_AGE_S + 1e-6
    before_alert = (model_age < SERVICE_LIST['modelV2'].alive_timeout and
                    radar_age < SERVICE_LIST['radarState'].alive_timeout)
    try:
      force_decel = sm['controlsState'].forceDecel
    except KeyError:
      force_decel = False
    hold = bool(stale and engaged and before_alert and not force_decel)
    self.holding = hold
    stds = self._stds(sm)
    leads = (radar_state.leadOne, radar_state.leadTwo)
    invalid_observation = any(lead.status and not valid_lead(lead) for lead in leads)
    invalid = invalid_action or invalid_observation or invalid_ego
    retain = bool(engaged and (hold or (not stale and invalid and
                  (command < 0.0 or invalid_action or invalid_ego))))
    if not any(valid_lead(lead) for lead in leads) or invalid_ego:
      return self._without_rollout(command, (None, False), retain, hold)

    a_ref, stop_ref = (self.update_follow(sm, v_desired, a_desired, personality, action_t)
                       if follow_reference is None else follow_reference)
    ego = ego_prediction(cs.vEgo, cs.aEgo, a_model, self.delay, sm['modelV2'])
    positions, sigmas, shadow_sigmas, slots = [], [], [], []
    candidates = candidate_braking(a_model)
    min_step = min(BRAKING_STEP, max(a_model - ACCEL_MIN, 1e-6))
    window = self.delay + CAMERA_LAG
    for i, lead in enumerate(leads):
      if not valid_lead(lead):
        continue
      lead_stds = (0.5, 0.3, stds[i][2]) if lead.radar else stds[i]
      times = np.r_[0.0, radar_age, radar_age + ROLLOUT_T[1:]] if radar_age > 0 else ROLLOUT_T
      speed = lead_prediction(lead, times, variant=self.lead_variant, window=window)
      sigma = gap_sigma(lead_stds, speed, window, stop_distance=stop_distance,
                        severity_weight=self.severity_weight, min_braking_step=min_step, times=times)
      shadow_sigma = sigma if self.severity_weight == SEVERITY_WEIGHT else gap_sigma(
        lead_stds, speed, window, stop_distance=stop_distance,
        severity_weight=SEVERITY_WEIGHT, min_braking_step=min_step, times=times)
      if radar_age > 0:
        shadow_sigma = shadow_sigma[1:]
        position = lead.dRel + np.r_[0.0, np.cumsum((speed[1:] + speed[:-1]) * np.diff(times) * 0.5)]
        position = position[1:] - self._ego_travel
        sigma = sigma[1:]
      else:
        position = lead.dRel + integrate_speed(speed)
      if not np.all(np.isfinite(position)) or not np.all(np.isfinite(sigma)):
        invalid = True
        continue
      positions.append(position)
      sigmas.append(sigma)
      shadow_sigmas.append(shadow_sigma)
      slots.append(i + 1)
    if not positions:
      retain = bool(engaged and (hold or (not stale and command < 0.0)))
      return self._without_rollout(command, (a_ref, stop_ref), retain, hold)
    positions, sigmas = np.asarray(positions), np.asarray(sigmas)
    shadow_sigmas = np.asarray(shadow_sigmas)
    shadow_costs = intrusion_costs(ego, positions, shadow_sigmas, candidates, self.delay)
    shadow_extra = float(choose_braking(candidates, shadow_costs, SEVERITY_WEIGHT)[0])
    full_ego = full_braking_prediction(cs.vEgo, cs.aEgo, self.delay)
    valid_services = getattr(sm, 'valid', {})
    if self.braking_rule == 'point':
      extra = float(point_estimate_braking(ego, positions, a_model, self.delay))
      if (engaged and extra > 0.0 and self.stop_accel is not None and ACCEL_MIN < self.stop_accel < 0.0 and cs.standstill
          and abs(cs.vEgo) <= STANDSTILL_SPEED and not (stale or invalid)
          and all(valid_services.get(s, True) and getattr(sm, 'alive', {}).get(s, True)
                  for s in ('carState', 'modelV2', 'radarState'))):
        hold_extra = a_model - self.stop_accel
        holding_stop = sm['modelV2'].action.shouldStop and a_model <= 0.0
        if 0.0 < hold_extra < extra and standstill_hold_suffices(ego, full_ego, positions, (leads[s - 1] for s in slots),
                                                                 self.delay, hold_extra, holding_stop):
          extra = hold_extra
    else:
      severities = shadow_costs if self.severity_weight == SEVERITY_WEIGHT and self.severity_mode == 'integrated' else intrusion_costs(
        ego, positions, sigmas, candidates, self.delay, self.severity_mode)
      extra = float(choose_braking(candidates, severities, self.severity_weight)[0])
    full_extra = max(0.0, a_model - ACCEL_MIN)
    selected = np.array([extra])
    severity = float(intrusion_costs(ego, positions, sigmas, selected, self.delay, self.severity_mode)[0])
    full_severity = float(intrusion_costs(full_ego, positions, sigmas, np.array([0.]), self.delay, self.severity_mode)[0])
    risk = float(collision_risks(ego, positions, sigmas, selected, self.delay)[0])
    full_risk = float(collision_risks(full_ego, positions, sigmas, np.array([0.]), self.delay)[0])
    if self.braking_rule == 'point':
      point_gaps = corrected_gaps(ego, positions, selected, self.delay)[0]
      index = int(np.argmin(np.min(point_gaps, axis=-1)))
    else:
      slot_costs = [intrusion_costs(ego, position[None, :], sigma[None, :], selected, self.delay, self.severity_mode)[0]
                    for position, sigma in zip(positions, sigmas, strict=True)]
      index = int(np.argmax(slot_costs))
    slot = slots[index]
    closest = float(np.min(positions[index] - integrate_speed(ego)))
    infeasible = closing = False
    if 1 in slots:
      first = slots.index(1)
      full_gaps = positions[first] - integrate_speed(full_ego)
      full_mean_gap = float(np.min(full_gaps))
      infeasible = full_mean_gap < MINIMUM_GAP
      if self.fcw_probability is not None:
        first_risk = collision_risks(full_ego, positions[first:first+1], sigmas[first:first+1], np.array([0.]), self.delay)[0]
        infeasible = bool(first_risk >= self.fcw_probability)
      closing = cs.vEgo > leads[0].vLeadK or np.min(full_gaps[1:]) < full_gaps[0] - 1e-6
    fresh_fcw = max(model_age, radar_age) <= FCW_MAX_AGE_S and not stale
    moving = not cs.standstill and cs.vEgo > 1.0
    wants_fcw = engaged and fresh_fcw and moving and closing and infeasible
    self.persist = self.persist + self.dt if wants_fcw else 0.0
    fcw = self.persist + 1e-9 >= FCW_PERSIST_S
    self.active = bool(engaged and (extra > 0.0 or fcw))
    target = (ACCEL_MIN if fcw else max(a_model - extra, ACCEL_MIN)) if self.active else None
    applied_extra = (full_extra if fcw else extra) if self.active else 0.0
    if invalid and engaged:
      target = min(command, target if target is not None else 0.0)
      self.active = bool(self.active or retain)
      target = target if self.active else None
      applied_extra = max(0.0, a_model - target) if self.active else 0.0
    if stale and engaged:
      self.active = hold
      target = command if hold else None
      applied_extra = max(0.0, a_model - target) if hold else 0.0
    source = (LongitudinalPlanSource.lead0, LongitudinalPlanSource.lead1)[max(slot - 1, 0)]
    if stale or invalid or not all(valid_services.get(service, True) for service in ('carState', 'modelV2', 'radarState')):
      a_ref, stop_ref = None, False
    self.output = AssistOutput(float(target) if target is not None else None, float(a_ref) if a_ref is not None else None, bool(stop_ref),
                               False, bool(fcw), self.active, source, extra, closest, MINIMUM_GAP, slot, risk, full_risk,
                               severity, full_severity, float(applied_extra), shadow_extra)
    return self.output
