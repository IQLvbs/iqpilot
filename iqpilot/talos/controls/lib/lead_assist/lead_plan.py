#!/usr/bin/env python3
import math
import ctypes
from enum import IntEnum
from functools import partial
from pathlib import Path
import time
import numpy as np
from iqpilot.cereal import log
from iqdbc.car.limits import ACCEL_MIN, ACCEL_MAX
from iqpilot.common.realtime import DT_MDL
from iqpilot.common.swaglog import cloudlog
from iqpilot.talos.iqmodeld.config import index_function, ModelConstants
from iqpilot.common.params import Params, UnknownKeyName
from iqpilot.common.filter_simple import clip as fast_clip
from iqpilot.talos.controls.lib.longitudinal_personality import get_profile

_LEAD_ACCEL_TAU = 1.5
COMFORT_BRAKE = 2.5
STOP_DISTANCE = 3.0
SOLVE_BUDGET_S = 0.015

LIBRARY_PATH = Path(__file__).with_name('libleadsolver.so')


class SolveStatus(IntEnum):
  OK = 0
  INVALID_INPUT = 1
  NUMERICAL_FAILURE = 2
  ITERATION_LIMIT = 3
  DEADLINE_EXCEEDED = 4
  INVALID_TRAJECTORY = 5


_CLOCK = ctypes.CFUNCTYPE(ctypes.c_double)
_monotonic = _CLOCK(partial(time.clock_gettime, time.CLOCK_MONOTONIC))


def _load_library():
  lib = ctypes.CDLL(str(LIBRARY_PATH))
  lib.lead_solver_size.restype = ctypes.c_size_t
  lib.lead_solver_size.argtypes = []
  lib.lead_solver_init.restype = ctypes.c_void_p
  lib.lead_solver_init.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p, ctypes.c_int, ctypes.c_double, _CLOCK]
  lib.lead_solver_reset.restype = None
  lib.lead_solver_reset.argtypes = [ctypes.c_void_p]
  lib.lead_solver_solve.restype = ctypes.c_int
  lib.lead_solver_solve.argtypes = [
    ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_double, ctypes.c_double, ctypes.c_double, ctypes.c_double,
    ctypes.c_int, ctypes.c_double, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
    ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_int),
  ]
  return lib


_lib = _load_library()


class LeadTrajectorySolver:
  def __init__(self, t_idxs, dt=0.05):
    t_idxs = np.ascontiguousarray(t_idxs, dtype=np.float64)
    if t_idxs.ndim != 1:
      raise ValueError("lead solver horizon must be one-dimensional")
    self.n = len(t_idxs) - 1
    self._memory = (ctypes.c_double * -(-_lib.lead_solver_size() // ctypes.sizeof(ctypes.c_double)))()
    self._handle = _lib.lead_solver_init(self._memory, ctypes.sizeof(self._memory), t_idxs.ctypes.data, self.n, dt, _monotonic)
    if not self._handle:
      raise ValueError("invalid lead solver horizon or timestep")
    self._cost = ctypes.c_double()
    self._individual_status = ctypes.c_int()
    self.reset()

  def reset(self):
    _lib.lead_solver_reset(self._handle)
    self.u = np.zeros(self.n)
    self.individual_states = None
    self.warm = False
    self.status = SolveStatus.OK

  def solve(self, x0, x_obs, t_follow, jerk_weight, a_min, a_max, accel_continuity=True, individual_obstacle=None):
    x0 = np.ascontiguousarray(x0, dtype=np.float64)
    x_obs = np.ascontiguousarray(x_obs, dtype=np.float64)
    self.individual_states = None
    individual_states = None
    if individual_obstacle is not None:
      individual_obstacle = np.ascontiguousarray(individual_obstacle, dtype=np.float64)
      if individual_obstacle.shape != (self.n + 1,):
        raise ValueError("invalid individual obstacle horizon")
      individual_states = np.empty((self.n + 1, 3))
    if x0.shape != (3,) or x_obs.shape != (self.n + 1,):
      self.status = SolveStatus.INVALID_INPUT
      return None, self.u, float('inf')
    u = np.empty(self.n)
    states = np.empty((self.n + 1, 3))
    self.status = SolveStatus(_lib.lead_solver_solve(
      self._handle, x0.ctypes.data, x_obs.ctypes.data, t_follow, jerk_weight, a_min, a_max,
      int(accel_continuity), SOLVE_BUDGET_S, u.ctypes.data, states.ctypes.data, ctypes.byref(self._cost),
      individual_obstacle.ctypes.data if individual_obstacle is not None else None,
      individual_states.ctypes.data if individual_states is not None else None, ctypes.byref(self._individual_status),
    ))
    if self.status != SolveStatus.OK:
      return None, self.u, float('inf')
    if individual_states is not None and self._individual_status.value == SolveStatus.OK:
      self.individual_states = individual_states
    self.u = u
    self.warm = True
    return states, u, self._cost.value


try:
  from numpy._core.umath import clip as _clip
except ImportError:
  _clip = np.clip

LEAD_T_IDXS_MODEL = np.array(ModelConstants.LEAD_T_IDXS)

LongitudinalPlanSource = log.LongitudinalPlan.LongitudinalPlanSource
LEAD_SOURCES = (LongitudinalPlanSource.lead0, LongitudinalPlanSource.lead1)

X_DIM = 3
USE_MODEL_LEAD_REFRESH_S = 0.2

N = 12
MAX_T = 10.0
T_IDXS_LST = [index_function(idx, max_val=MAX_T, max_idx=N) for idx in range(N+1)]

T_IDXS = np.array(T_IDXS_LST)
T_DIFFS = np.diff(T_IDXS, prepend=[0.])
HALF_T_SQUARED = (T_IDXS ** 2) / 2.
MIN_X_LEAD_FACTOR = 0.5
LEAD_PULLAWAY_VREL = 0.5
LEAD_PULLAWAY_ABRAKE = -0.5

def get_jerk_factor(personality=log.LongitudinalPersonality.standard):
  return get_profile(personality).jerk_factor


def get_T_FOLLOW(personality=log.LongitudinalPersonality.standard):
  return get_profile(personality).t_follow


def get_stop_distance(personality=log.LongitudinalPersonality.standard):
  return max(get_profile(personality).stop_distance, STOP_DISTANCE)

def get_stopped_equivalence_factor(v_lead):
  return (v_lead**2) / (2 * COMFORT_BRAKE)

def get_safe_obstacle_distance(v_ego, t_follow, stop_distance=STOP_DISTANCE):
  return (v_ego**2) / (2 * COMFORT_BRAKE) + t_follow * v_ego + stop_distance


def mpc_closing_decel(lead, ego_accel, action_t, t_follow, stop_distance=STOP_DISTANCE):
  if not lead.status or not all(map(math.isfinite, (lead.dRel, lead.vRel, lead.vLead, lead.aLeadK, ego_accel, action_t))):
    return 0.0
  ego_speed = max(max(lead.vLead - lead.vRel, 0.0) + ego_accel * action_t, 0.0)
  lead_speed = max(max(lead.vLead, 0.0) + lead.aLeadK * action_t, 0.0)
  closing_speed = ego_speed - lead_speed
  gap = lead.dRel + 0.5 * action_t * (lead.vRel - closing_speed)
  reserved_distance = max(get_safe_obstacle_distance(ego_speed, t_follow, stop_distance) - gap, 0.0)
  spare_distance = max(get_stopped_equivalence_factor(lead_speed) - reserved_distance, 0.0)
  stopping_time = min(MAX_T, max(t_follow, lead_speed / COMFORT_BRAKE))
  return max(closing_speed - spare_distance / stopping_time, 0.0) / t_follow


class LeadPlan:
  def __init__(self, dt=DT_MDL):
    self.dt = dt
    self._params = Params()
    self.use_model_lead = self._read_use_model_lead()
    self._use_model_lead_read_t = -1e9
    self.solver = LeadTrajectorySolver(T_IDXS, dt=dt)
    self.last_cloudlog_t = -np.inf
    self.reset()

  def _read_use_model_lead(self) -> bool:
    try:
      return self._params.get_bool("LeadModelTrajectory")
    except UnknownKeyName:
      return False

  def reset(self):
    self.solver.reset()
    self.source = LongitudinalPlanSource.cruise
    self.braking_limit = 0.0
    self.individual_source = None
    self.individual_limit = 0.0
    self.x_sol = np.zeros((N+1, X_DIM))
    self.v_solution = self.x_sol[:, 1]
    self.a_solution = self.x_sol[:, 2]
    self.j_solution = self.solver.u
    self.x_obstacle = np.full(N+1, 1e8)
    self.t_follow = get_T_FOLLOW()
    self.stop_distance = get_stop_distance()
    self.jerk_factor = get_jerk_factor()
    self.accel_continuity = True
    self.solution_status = 0
    self.solve_time = 0.0
    self.x0 = np.zeros(X_DIM)
    self.lead_xv_0 = np.zeros((N+1, 2))
    self.lead_xv_1 = np.zeros((N+1, 2))

  def set_weights(self, personality=log.LongitudinalPersonality.standard, accel_continuity=True):
    self.jerk_factor = get_jerk_factor(personality)
    self.accel_continuity = accel_continuity

  def set_cur_state(self, v, a):
    self.x0[1] = v
    self.x0[2] = a

  @staticmethod
  def extrapolate_lead(x_lead, v_lead, a_lead, a_lead_tau):
    a_lead_traj = a_lead * np.exp((-a_lead_tau) * HALF_T_SQUARED)
    v_lead_traj = _clip(v_lead + (T_DIFFS * a_lead_traj).cumsum(), 0.0, 1e8)
    lead_xv = np.empty((len(T_IDXS), 2))
    lead_xv[:, 0] = x_lead + (T_DIFFS * v_lead_traj).cumsum()
    lead_xv[:, 1] = v_lead_traj
    return lead_xv

  def process_lead_legacy(self, lead):
    v_ego = self.x0[1]
    if lead is not None and lead.status:
      x_lead = lead.dRel
      v_lead = lead.vLead
      a_lead = lead.aLeadK
      a_lead_tau = lead.aLeadTau
    else:
      x_lead = 50.0
      v_lead = v_ego + 10.0
      a_lead = 0.0
      a_lead_tau = _LEAD_ACCEL_TAU

    min_x_lead = MIN_X_LEAD_FACTOR * (v_ego + v_lead) * (v_ego - v_lead) / (-ACCEL_MIN * 2)
    x_lead = fast_clip(x_lead, min_x_lead, 1e8)
    v_lead = fast_clip(v_lead, 0.0, 1e8)
    a_lead = fast_clip(a_lead, -10., 5.)
    lead_xv = self.extrapolate_lead(x_lead, v_lead, a_lead, a_lead_tau)
    return lead_xv

  def process_lead(self, model_lead, radar_lead):
    v_ego = self.x0[1]
    try:
      x_model = np.asarray(model_lead.x, dtype=np.float64)
      v_model = np.asarray(model_lead.v, dtype=np.float64)
      valid_model_lead = (float(model_lead.prob) > 0.5 and radar_lead.status and float(radar_lead.modelProb) > 0.5 and
                          x_model.shape == LEAD_T_IDXS_MODEL.shape and v_model.shape == LEAD_T_IDXS_MODEL.shape and
                          np.all(np.isfinite(x_model)) and np.all(np.isfinite(v_model)))
    except (AttributeError, TypeError, ValueError):
      valid_model_lead = False

    if not valid_model_lead:
      return self.process_lead_legacy(radar_lead)

    pulling_away = radar_lead.vRel > LEAD_PULLAWAY_VREL and radar_lead.aLeadK > LEAD_PULLAWAY_ABRAKE
    displacement = x_model - x_model[0]
    v_delta = v_model - v_model[0]
    if not pulling_away:
      displacement = np.minimum(displacement, max(float(radar_lead.vLead), 0.0) * LEAD_T_IDXS_MODEL)
      v_delta = np.minimum(v_delta, 0.0)

    x_lead_traj = float(radar_lead.dRel) + displacement
    v_lead_traj = float(radar_lead.vLead) + v_delta

    v_lead_0 = v_lead_traj[0]
    min_x_lead = MIN_X_LEAD_FACTOR * (v_ego + v_lead_0) * (v_ego - v_lead_0) / (-ACCEL_MIN * 2)
    x_lead_traj[0] = max(x_lead_traj[0], min_x_lead)
    v_lead_traj = np.clip(v_lead_traj, 0.0, 1e8)

    x_lead_plan = np.maximum.accumulate(np.interp(T_IDXS, LEAD_T_IDXS_MODEL, x_lead_traj))
    v_lead_plan = np.interp(T_IDXS, LEAD_T_IDXS_MODEL, v_lead_traj)
    if pulling_away:
      radar_velocity_floor = np.full_like(T_IDXS, float(radar_lead.vLead))
      radar_distance_floor = float(radar_lead.dRel) + float(radar_lead.vLead) * T_IDXS
      v_lead_plan = np.maximum(v_lead_plan, radar_velocity_floor)
      x_lead_plan = np.maximum(x_lead_plan, radar_distance_floor)
    return np.column_stack((x_lead_plan, v_lead_plan))

  def update(self, modelV2, radarstate, personality=log.LongitudinalPersonality.standard, action_t=DT_MDL, ego_accel=0.0):
    now = time.monotonic()
    if now - self._use_model_lead_read_t >= USE_MODEL_LEAD_REFRESH_S:
      self.use_model_lead = self._read_use_model_lead()
      self._use_model_lead_read_t = now
    t_follow = get_T_FOLLOW(personality)
    stop_distance = get_stop_distance(personality)
    model_leads = modelV2.leadsV3

    if self.use_model_lead:
      model_lead_0 = model_leads[0] if len(model_leads) > 0 else None
      model_lead_1 = model_leads[1] if len(model_leads) > 1 else None
      lead_xv_0 = self.process_lead(model_lead_0, radarstate.leadOne)
      lead_xv_1 = self.process_lead(model_lead_1, radarstate.leadTwo)
    else:
      lead_xv_0 = self.process_lead_legacy(radarstate.leadOne)
      lead_xv_1 = self.process_lead_legacy(radarstate.leadTwo)
    self.lead_xv_0 = lead_xv_0
    self.lead_xv_1 = lead_xv_1

    stop_margin = stop_distance - STOP_DISTANCE
    lead_0_obstacle = lead_xv_0[:, 0] + get_stopped_equivalence_factor(lead_xv_0[:, 1]) - stop_margin
    lead_1_obstacle = lead_xv_1[:, 0] + get_stopped_equivalence_factor(lead_xv_1[:, 1]) - stop_margin
    leads = (radarstate.leadOne, radarstate.leadTwo)
    obstacles = (lead_0_obstacle, lead_1_obstacle)
    limits = tuple(mpc_closing_decel(lead, ego_accel, action_t, t_follow, stop_distance) for lead in leads)
    self.individual_source = None
    individual_obstacle = None
    slot = int(leads[1].status and not leads[0].status)
    if leads[0].status and leads[1].status:
      first_limits = (lead_0_obstacle < lead_1_obstacle).any()
      second_limits = (lead_1_obstacle < lead_0_obstacle).any()
      if first_limits == second_limits:
        slot = int((limits[1], lead_1_obstacle[0]) < (limits[0], lead_0_obstacle[0]))
      else:
        slot = int(second_limits)
      if first_limits and second_limits and limits[0] != limits[1]:
        self.individual_source = LEAD_SOURCES[1 - slot]
        self.individual_limit = limits[1 - slot]
        individual_obstacle = obstacles[1 - slot]
      self.x_obstacle = np.minimum(lead_0_obstacle, lead_1_obstacle)
    else:
      self.x_obstacle = obstacles[slot]
    self.source = LEAD_SOURCES[slot]
    self.braking_limit = limits[slot]
    self.t_follow = t_follow
    self.stop_distance = stop_distance
    self.run(individual_obstacle)

  def run(self, individual_obstacle=None):
    started = time.perf_counter()
    states, jerks, _ = self.solver.solve(self.x0, self.x_obstacle, self.t_follow, self.jerk_factor, ACCEL_MIN, ACCEL_MAX,
                                         accel_continuity=self.accel_continuity, individual_obstacle=individual_obstacle)
    elapsed = time.perf_counter() - started
    if states is None:
      status = self.solver.status
      t = time.monotonic()
      if t > self.last_cloudlog_t + 5.0:
        self.last_cloudlog_t = t
        cloudlog.warning(f"Lead trajectory solve failed: {status.name}")
      self.reset()
      self.solve_time = elapsed
      self.solution_status = status
      return

    self.solve_time = elapsed
    self.x_sol = states
    self.v_solution = states[:, 1]
    self.a_solution = states[:, 2]
    self.j_solution = jerks
    self.solution_status = 0
