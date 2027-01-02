# Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms

from dataclasses import dataclass, asdict, fields
import math

import numpy as np

from iqpilot.talos.controls.lib.lead_assist.lead_plan import T_IDXS
from iqpilot.talos.controls.lib.longitudinal_personality import gap_trim_target, get_profile, personality_value
from iqpilot.talos.iqmodeld.config import ModelConstants

MIN_LEAD_PROBABILITY = float(np.float32(0.8))

TARGET_TIME_GAPS = ((1.25, 0.90), (1.45, 1.15), (1.75, 1.45))
GAP_SPEEDS = (20.0, 31.3)
GAP_TAU = 12.0
SPEED_KP = 0.50
SPEED_KI = 0.05
LEAD_SPEED_TAU = 8.0
PUSH_CAPS = (0.30, 0.25, 0.20)
BACKOFF_CAP = 0.30
GROW_RATE = 0.12
SHRINK_RATE = 0.25
BRAKING_GROW_RATE = 0.30


def desired_relative_speed(gap_error, v_ego, v_rel):
  close_max = 1.0 + float(np.clip(max(gap_error / max(v_ego, 1.0), v_rel), 0.0, 1.0))
  return float(np.clip(-gap_error / GAP_TAU, -close_max, 1.0))


def backoff_cap(gap_error, v_ego, lead_decel):
  severity = np.clip(-gap_error / max(0.5 * v_ego, 1.0), 0.0, 1.0)
  braking = np.clip((lead_decel - 0.5) / 1.5, 0.0, 1.0)
  return BACKOFF_CAP + 0.70 * float(severity * braking)


def target_time_gap(v_ego, personality):
  return float(np.interp(v_ego, GAP_SPEEDS, TARGET_TIME_GAPS[personality]))


def gap_trim_profile(personality):
  try:
    profile = get_profile(personality)
  except (NotImplementedError, TypeError, ValueError):
    return None
  return profile if profile.gap_push_cap > 0.0 or profile.gap_backoff_cap > 0.0 else None


@dataclass
class DistanceControlState:
  enabled: bool = False
  active: bool = False
  inhibitionReason: str = "disabled"
  targetTimeGap: float = 0.0
  excessDistance: float = 0.0
  requestedCorrection: float = 0.0
  appliedCorrection: float = 0.0
  originalAcceleration: float = 0.0
  correctedAcceleration: float = 0.0
  rampWeight: float = 0.0
  desiredRelativeSpeed: float = 0.0
  integralCorrection: float = 0.0

  def to_dict(self):
    return {key: value if isinstance(value, str) else bool(value) if isinstance(value, (bool, np.bool_)) else float(value)
            for key, value in asdict(self).items()}

  def fill(self, builder):
    for key in DISTANCE_CONTROL_FIELDS:
      value = getattr(self, key)
      setattr(builder, key, value if isinstance(value, str) else bool(value) if isinstance(value, (bool, np.bool_)) else float(value))


DISTANCE_CONTROL_FIELDS = tuple(field.name for field in fields(DistanceControlState))


class E2EDistanceController:
  def __init__(self, enabled=False, dt=0.05):
    self.enabled = enabled
    self.dt = dt
    self.correction = 0.0
    self.qualified_time = 0.0
    self.previous_lead = None
    self.filtered_lead_speed = None
    self.ramp = 0.0
    self.gap_request = 0.0
    self.headroom = 0.0
    self.integral = 0.0
    self.backoff_limit = BACKOFF_CAP
    self.state = DistanceControlState(enabled=enabled)

  def apply(self, requested, acceleration, reason, grow_rate=GROW_RATE):
    target = requested if requested * self.correction >= 0.0 else 0.0
    rate = grow_rate if abs(target) > abs(self.correction) else SHRINK_RATE
    self.correction += float(np.clip(target - self.correction, -rate * self.dt, rate * self.dt))
    self.correction = min(self.correction, self.headroom)
    self.state.requestedCorrection = requested
    self.state.appliedCorrection = self.correction
    self.state.rampWeight = self.ramp
    self.state.integralCorrection = self.integral
    self.state.correctedAcceleration = acceleration + self.correction
    self.state.active = self.correction != 0.0
    self.state.inhibitionReason = reason
    return self.state.correctedAcceleration

  def drop_pull(self):
    if self.correction > 0.0:
      self.correction = 0.0
    self.gap_request = min(self.gap_request, 0.0)
    self.integral = min(self.integral, 0.0)

  def inhibit(self, reason, acceleration, immediate=True, drop_pull=False):
    self.qualified_time = 0.0
    self.previous_lead = None
    self.filtered_lead_speed = None
    if immediate:
      self.correction = self.ramp = self.gap_request = self.integral = 0.0
      self.backoff_limit = BACKOFF_CAP
    else:
      if drop_pull:
        self.drop_pull()
      self.ramp = max(0.0, self.ramp - self.dt / 0.5)
    return self.apply(self.ramp * self.gap_request, acceleration, reason)

  def update(self, sm, lead_plan, *, a_model, a_ref, a_cruise, e2e, engaged, should_stop, fcw, allow_throttle, lateral_accel):
    self.state = DistanceControlState(enabled=self.enabled, originalAcceleration=a_model, correctedAcceleration=a_model)
    self.headroom = max(0.0, a_cruise - a_model)
    try:
      trim = None if self.enabled else gap_trim_profile(sm['talosState'].personality)
    except (AttributeError, KeyError, TypeError):
      trim = None
    if not self.enabled and trim is None:
      return self.inhibit("disabled", a_model)
    if not e2e or not engaged:
      return self.inhibit("inactive", a_model)
    try:
      cs, md, rs = sm['carState'], sm['modelV2'], sm['radarState']
      v_ego = float(cs.vEgo)
      personality = sm['talosState'].personality
      personality = personality_value(personality)
      if trim is None:
        self.state.targetTimeGap = t_follow = target_time_gap(v_ego, personality)
        push_cap, backoff_floor = PUSH_CAPS[personality], 0.0 if personality == 0 else -math.inf
        if personality == 0:
          self.correction = max(0.0, self.correction)
          self.gap_request = max(0.0, self.gap_request)
          self.integral = max(0.0, self.integral)
      else:
        self.state.targetTimeGap = t_follow = trim.t_follow
        push_cap, backoff_floor = trim.gap_push_cap, -trim.gap_backoff_cap
        self.correction = min(max(self.correction, backoff_floor), push_cap)
        self.gap_request = min(max(self.gap_request, backoff_floor), push_cap)
        self.integral = min(max(self.integral, backoff_floor), push_cap)
      if should_stop or sm['controlsState'].forceDecel or md.action.shouldStop:
        return self.inhibit("stop", a_model)
      if cs.gasPressed or cs.brakePressed or getattr(sm['iqCarState'], 'accelPressed', False):
        return self.inhibit("driverOverride", a_model)
      if fcw or md.meta.hardBrakePredicted or any(lead.status and lead.fcw for lead in (rs.leadOne, rs.leadTwo)):
        return self.inhibit("braking", a_model)
      services = ['carState', 'carControl', 'controlsState', 'talosState', 'modelV2', 'radarState']
      if not sm.all_checks(service_list=services):
        return self.inhibit("invalidInputs", a_model, immediate=False)
      now = max(sm.logMonoTime[s] for s in services) * 1e-9
      if not math.isfinite(now) or now <= 0 or any(
        not 0 <= now - sm.logMonoTime[s] * 1e-9 <= 0.2 for s in services
      ):
        return self.inhibit("staleInputs", a_model, immediate=False)
      model_v = np.asarray(md.velocity.x, dtype=float)
      if model_v.shape != (ModelConstants.IDX_N,) or not np.all(np.isfinite(model_v)) or not all(
        math.isfinite(x) for x in [v_ego, a_model, a_cruise, lateral_accel, md.action.desiredCurvature]
      ):
        return self.inhibit("invalidInputs", a_model, immediate=False)
      short_v = np.append(model_v[np.asarray(ModelConstants.T_IDXS) <= 5.0], np.interp(5.0, ModelConstants.T_IDXS, model_v))
      model_braking = a_model <= -0.5 or min(short_v) < v_ego - 1.0 or min(model_v) <= 2.0
      lead_braking = False
      leads = []
      for i, lead in enumerate([rs.leadOne, rs.leadTwo]):
        if not lead.status:
          continue
        values = [lead.dRel, lead.vRel, lead.vLead, lead.aLeadK, lead.modelProb]
        trajectory = np.asarray([lead_plan.lead_xv_0, lead_plan.lead_xv_1][i], dtype=float)
        if not all(math.isfinite(x) for x in values) or lead.dRel <= 0 or trajectory.shape != (len(T_IDXS), 2) or not np.all(np.isfinite(trajectory)):
          return self.inhibit("invalidLead", a_model, immediate=False, drop_pull=True)
        short_lead_v = np.append(trajectory[T_IDXS <= 3.0, 1], np.interp(3.0, T_IDXS, trajectory[:, 1]))
        decel = max(-lead.aLeadK, (lead.vLead - min(short_lead_v)) / 3.0)
        braking = lead.aLeadK < -0.5 or min(short_lead_v) < lead.vLead - 1.0
        lead_braking |= braking
        leads.append((lead, decel if braking else 0.0))
      if not leads:
        return self.inhibit("noLead", a_model, immediate=False, drop_pull=True)
      lead, lead_decel = min(leads, key=lambda item: item[0].dRel)
      error = float(lead.dRel - (t_follow * v_ego if trim is None else gap_trim_target(v_ego, personality)))
      self.state.excessDistance = error
      self.state.desiredRelativeSpeed = vrel_des = desired_relative_speed(error, v_ego, lead.vRel)
      if lead.modelProb <= MIN_LEAD_PROBABILITY or lead.vLead <= 5.0:
        return self.inhibit("unqualifiedLead", a_model, immediate=False, drop_pull=True)
      current = (int(lead.radarTrackId), float(lead.dRel), float(lead.vRel), now)
      continuous = False
      if self.previous_lead is not None:
        track, distance, vrel, timestamp = self.previous_lead
        elapsed = now - timestamp
        continuous = current[0] == track and 0 < elapsed <= 0.2 and abs(lead.dRel - distance - vrel * elapsed) <= 5.0
      had_previous = self.previous_lead is not None
      self.previous_lead = current
      if not continuous:
        self.filtered_lead_speed = None
        self.qualified_time = 0.0
        if had_previous:
          self.drop_pull()
      else:
        self.qualified_time += self.dt
      lane_changing = str(md.meta.laneChangeState) != 'off'
      pull_block = ("modelBraking" if model_braking else "leadBraking" if lead_braking else
                    "laneChange" if lane_changing else "throttle" if not allow_throttle else None)
      if model_braking or lead_braking or lane_changing:
        self.drop_pull()
      if lead_plan.solution_status != 0:
        return self.inhibit("solverFailure", a_model, immediate=False)
      if max(abs(lateral_accel), abs(md.action.desiredCurvature) * v_ego ** 2) > 1.5:
        return self.inhibit("curve", a_model, immediate=False)
      if v_ego <= 5.0:
        return self.inhibit("lowSpeed", a_model, immediate=False)
      if self.qualified_time < 1.0:
        self.ramp = max(0.0, self.ramp - self.dt / 0.5)
        return self.apply(self.ramp * self.gap_request, a_model, "qualifyingLead")
      self.ramp = min(1.0, self.ramp + self.dt / 1.0)
      cap = backoff_cap(error, v_ego, lead_decel) if trim is None else trim.gap_backoff_cap
      self.backoff_limit = max(cap, self.backoff_limit - SHRINK_RATE * self.dt) if trim is None else cap
      lower = max(-self.backoff_limit, backoff_floor)
      upper = min(push_cap, self.headroom, 0.0 if pull_block else math.inf)
      lead_speed = v_ego + lead.vRel
      if self.filtered_lead_speed is None or lead_braking:
        self.filtered_lead_speed = lead_speed
      else:
        tau = LEAD_SPEED_TAU * float(np.interp(abs(error) / max(v_ego, 1.0), (0.1, 0.3), (1.0, 0.0)))
        self.filtered_lead_speed += self.dt / (tau + self.dt) * (lead_speed - self.filtered_lead_speed)
      speed_error = self.filtered_lead_speed - v_ego - vrel_des
      raw = SPEED_KP * speed_error + self.integral
      requested = float(np.clip(self.ramp * raw, lower, upper))
      reason = pull_block if pull_block and raw > 0.0 else "bounded" if requested != self.ramp * raw else "none" if requested else "atTarget"
      grow_rate = BRAKING_GROW_RATE if cap > BACKOFF_CAP and requested < 0.0 else GROW_RATE
      self.gap_request = requested / self.ramp
      result = self.apply(requested, a_model, reason, grow_rate)
      if self.ramp == 1.0 and abs(requested - raw) < 1e-9 and abs(self.correction - requested) < 1e-9 and lower < raw < upper:
        self.integral = float(np.clip(self.integral + SPEED_KI * speed_error * self.dt, lower, upper))
      self.state.integralCorrection = self.integral
      return result
    except (AttributeError, KeyError, TypeError, ValueError, IndexError, NotImplementedError):
      return self.inhibit("invalidInputs", a_model, immediate=False)
