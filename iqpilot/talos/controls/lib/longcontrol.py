from iqdbc.car.limits import ACCEL_MIN
from iqpilot.common.params import Params
import math
from iqdbc.car import structs
from iqpilot.talos.car.cruise import V_CRUISE_UNSET
from iqpilot.cereal import car
from iqpilot.common.realtime import DT_CTRL
from iqpilot.talos.controls.lib.drive_helpers import CONTROL_N
from iqpilot.common.filter_simple import FirstOrderFilter
from iqpilot.common.pid import PIDController
from iqpilot.talos.iqmodeld.config import ModelConstants
from iqpilot.common.filter_simple import clip as fast_clip

CONTROL_N_T_IDX = ModelConstants.T_IDXS[:CONTROL_N]

LongCtrlState = car.CarControl.Actuators.LongControlState

SPEED_ERROR_PID_CARS = {"KIA_EV6", "HYUNDAI_TUCSON_4TH_GEN"}
FILTERED_A_EGO_CARS = {"HYUNDAI_ELANTRA_2021"}
A_EGO_FILTER_TS = 0.3
ACCEL_ERROR_KP = {"HYUNDAI_ELANTRA_2021": 0.4}
START_CONFIRM_FRAMES = round(0.25 / DT_CTRL)


class LongControl:
  def __init__(self, CP, CP_IQ):
    self.CP = CP
    self.CP_IQ = CP_IQ
    self.long_control_state = LongCtrlState.off
    self.start_confirm_frames = 0
    self.pid = PIDController((CP.longitudinalTuning.kpBP, CP.longitudinalTuning.kpV),
                             (CP.longitudinalTuning.kiBP, CP.longitudinalTuning.kiV),
                             rate=1 / DT_CTRL)
    self.last_output_accel = 0.0
    self.stop_event_id = 0
    self.stopping_decel_rate = CP_IQ.stoppingDecelRateOverride or 1.0
    self.smooth = SmoothStopController()
    self.speed_error_pid = CP.carFingerprint in SPEED_ERROR_PID_CARS
    self.filter_a_ego = CP.carFingerprint in FILTERED_A_EGO_CARS
    self.a_ego_filter = FirstOrderFilter(0.0, A_EGO_FILTER_TS, DT_CTRL, initialized=False)
    if CP.carFingerprint in ACCEL_ERROR_KP:
      self.pid._k_p = ([0.0], [ACCEL_ERROR_KP[CP.carFingerprint]])

  def reset(self):
    self.pid.reset()

  def _update_state(self, active, car_state, stop_requested):
    if not active:
      self.long_control_state = LongCtrlState.off
      self.start_confirm_frames = 0
      return

    holding = self.long_control_state == LongCtrlState.stopping
    hold_requested = stop_requested
    if self.smooth.enabled and not holding and not self.CP.startingState:
      hold_requested = self.smooth.want_hold(stop_requested, car_state.vEgo, car_state.standstill)

    if hold_requested:
      self.long_control_state = LongCtrlState.stopping
      self.start_confirm_frames = 0
      return

    if self.long_control_state == LongCtrlState.pid:
      return

    release_blocked = car_state.brakePressed or (
      car_state.cruiseState.standstill and not self.CP_IQ.enableGasInterceptor
    )
    if release_blocked:
      self.long_control_state = LongCtrlState.stopping
      self.start_confirm_frames = 0
    elif self.CP.startingState and car_state.vEgo <= self.CP.vEgoStarting:
      if holding:
        self.start_confirm_frames += 1
        if self.start_confirm_frames < START_CONFIRM_FRAMES:
          return
      self.long_control_state = LongCtrlState.starting
    else:
      self.long_control_state = LongCtrlState.pid

  def update(self, active, CS, a_target, should_stop, accel_limits, lead_distance=0.0, has_lead=False, gas_override=False, *, v_target_now,
             comfort=None, comfort_enabled=False, fcw=False, plan_source='cruise', lead_assist_active=False, stop_distance=None, stop_event_id=0):
    self.smooth.update()
    if stop_event_id != self.stop_event_id:
      self.smooth.reset()
      self.stop_event_id = stop_event_id
    a_ego = self.a_ego_filter.update(CS.aEgo) if self.filter_a_ego else CS.aEgo

    self._update_state(active, CS, should_stop)
    pid_limits = accel_limits
    if comfort is not None:
      pid_limits = comfort.update(enabled=comfort_enabled, active=active, car_state=CS, a_target=a_target,
                                  should_stop=should_stop, stopping=self.long_control_state == LongCtrlState.stopping,
                                  previous_command=self.last_output_accel, physical_limits=accel_limits,
                                  driver_override=gas_override, fcw=fcw, plan_source=plan_source, lead_assist_active=lead_assist_active)
    self.pid.neg_limit, self.pid.pos_limit = pid_limits
    if self.long_control_state == LongCtrlState.off:
      self.reset()
      self.smooth.reset()
      output_accel = 0.

    elif self.long_control_state == LongCtrlState.stopping:
      output_accel = self.last_output_accel
      if output_accel > self.CP.stopAccel:
        output_accel = min(output_accel, 0.0)
        output_accel -= self.stopping_decel_rate * DT_CTRL
      self.reset()
      self.smooth.reset()

    elif self.long_control_state == LongCtrlState.starting:
      output_accel = fast_clip(self.CP.startAccel, *pid_limits)
      self.reset()
      self.smooth.reset()

    else:
      if self.smooth.enabled and active and should_stop and CS.vEgo <= SMOOTH_STOP_MAX_SPEED:
        output_accel = self.smooth.settle(a_target, CS.vEgo, lead_distance, has_lead, self.last_output_accel, stop_distance=stop_distance)
        self.reset()
      else:
        error = v_target_now - CS.vEgo if self.speed_error_pid else a_target - a_ego
        if gas_override:
          self.pid.i = 0.0
        ramp_limited = pid_limits[0] > accel_limits[0] or pid_limits[1] < accel_limits[1]
        output_accel = self.pid.update(error, speed=CS.vEgo,
                                       feedforward=a_target,
                                       freeze_integrator=gas_override or ramp_limited)
        self.smooth.reset()

    if active and lead_assist_active and a_target < output_accel:
      output_accel = a_target
      self.reset()
      self.smooth.reset()

    self.last_output_accel = fast_clip(output_accel, accel_limits[0], accel_limits[1])
    if comfort is not None:
      comfort.finish(a_target, self.last_output_accel, CS.aEgo)
    return self.last_output_accel


RAMP_START = 0.8
RAMP_RATE = 1.05
RAMP_END = 5.0
RAMP_DURATION = (RAMP_END - RAMP_START) / RAMP_RATE
SPEED_CHANGE_KPH = 0.5
SETTLE_TIME = 0.5
STEADY_BAND = 0.375
BAND_WIDEN_RATE = 0.24
OVERRIDE_JERK = 0.5
LEAD_DROP = 0.05
CATCH_UP_MARGIN = 0.1


def clip(value, lower, upper):
  return min(max(value, lower), upper)


class LongitudinalComfort:
  def __init__(self, actuation: structs.IQCarParams.LongitudinalActuation, dt=DT_CTRL):
    self.native_jerk = actuation.jerkControl == 'nativeAsymmetric'
    self.native_band = actuation.comfortBand == 'asymmetric'
    self.max_up = actuation.maxJerkUp or RAMP_END
    self.max_down = actuation.maxJerkDown or RAMP_END
    self.dt = dt
    self.reset()

  def reset(self):
    self.control = structs.IQCarControl.LongitudinalComfort()
    self._active = False
    self._lead_assist_active = False
    self._ramp_time = RAMP_DURATION
    self._speed_baseline = None
    self._episode_speed = None
    self._edit_episode = False
    self._edit_quiet_time = 0.0
    self._suppressed = False
    self._resume_time = 0.0
    self._last_target = None
    self._brake_hold = 0.0
    self._steady_time = 0.0
    self._above = self._below = STEADY_BAND

  def _speed_change(self, v_cruise):
    valid_speed = math.isfinite(v_cruise) and 0 < v_cruise < V_CRUISE_UNSET
    changed = False
    if valid_speed:
      if self._speed_baseline is None:
        self._speed_baseline = self._episode_speed = v_cruise
      elif abs(v_cruise - self._episode_speed) >= SPEED_CHANGE_KPH:
        changed = not self._edit_episode and abs(v_cruise - self._speed_baseline) >= SPEED_CHANGE_KPH
        self._edit_episode = True
        self._episode_speed = v_cruise
        self._edit_quiet_time = 0.0
        return changed
    if self._edit_episode:
      self._edit_quiet_time += self.dt
      if self._edit_quiet_time + 1e-9 >= SETTLE_TIME:
        self._edit_episode = False
        self._speed_baseline = self._episode_speed
    return changed

  def update(self, *, enabled, active, car_state, a_target, should_stop, stopping, previous_command,
             physical_limits, driver_override=False, fcw=False, plan_source='cruise', lead_assist_active=False):
    if not enabled:
      self.reset()
      return physical_limits

    if not active or driver_override or car_state.gasPressed or car_state.brakePressed:
      self.reset()
      self.control.valid = True
      gas = driver_override or car_state.gasPressed
      jerk_up, jerk_down = (OVERRIDE_JERK, OVERRIDE_JERK) if gas and self.native_jerk else (self.max_up, self.max_down)
      self.control.jerkUp, self.control.jerkDown = jerk_up, jerk_down
      return physical_limits

    was_lead_assist_active = self._lead_assist_active
    safety_bypass = fcw or lead_assist_active or was_lead_assist_active
    self._lead_assist_active = lead_assist_active
    engaged = not self._active
    self._active = True
    if engaged or self._speed_change(car_state.vCruise):
      self._ramp_time = 0.0
    if engaged:
      self._speed_change(car_state.vCruise)
      self._above = self._below = STEADY_BAND
      previous_command = clip(car_state.aEgo if math.isfinite(car_state.aEgo) else 0.0, *physical_limits)

    lead = str(plan_source) in ('lead0', 'lead1', 'lead2')
    decreasing = self._last_target is not None and a_target <= self._last_target - LEAD_DROP
    self._brake_hold = max(0.0, self._brake_hold - self.dt)
    if (lead and decreasing) or a_target <= -1.5:
      self._brake_hold = SETTLE_TIME
    down_bypass = self._brake_hold > 1e-9 or (lead and a_target < previous_command - CATCH_UP_MARGIN)
    self._last_target = a_target

    if should_stop or stopping or car_state.vEgo < 2.0:
      self._suppressed = True
      self._resume_time = 0.0
    elif self._suppressed:
      self._resume_time = self._resume_time + self.dt if car_state.vEgo > 2.5 else 0.0
      if self._resume_time + 1e-9 >= SETTLE_TIME:
        self._suppressed = False
    if self._suppressed:
      self._ramp_time = RAMP_DURATION

    if lead_assist_active or was_lead_assist_active:
      self._ramp_time = RAMP_DURATION
    ramping = self._ramp_time + 1e-9 < RAMP_DURATION
    jerk = min(RAMP_END, RAMP_START + RAMP_RATE * self._ramp_time)
    self._ramp_time += self.dt
    self.control = structs.IQCarControl.LongitudinalComfort(
      valid=True,
      jerkUp=self.max_up if safety_bypass or not ramping else min(jerk, self.max_up),
      jerkDown=self.max_down if safety_bypass or down_bypass or not ramping else min(jerk, self.max_down),
      comfortEnabled=self.native_band and not (safety_bypass or down_bypass or self._suppressed),
      bypassJerkLimit=bool(safety_bypass),
      bypassJerkDownLimit=bool(down_bypass),
    )

    if self.native_jerk or not ramping or safety_bypass:
      return physical_limits
    lower, upper = physical_limits
    if not down_bypass:
      lower = max(lower, previous_command - self.control.jerkDown * self.dt)
    upper = min(upper, previous_command + self.control.jerkUp * self.dt)
    return (lower, upper) if lower <= upper else physical_limits

  def finish(self, a_target, a_command, a_ego):
    if not self.control.comfortEnabled:
      self._above = self._below = self._steady_time = 0.0
    else:
      self._steady_time = self._steady_time + self.dt if math.isfinite(a_ego) and abs(a_ego) < 0.15 else 0.0
      demand = clip((max(abs(a_target), abs(a_command)) - 0.10) / 0.70, 0.0, 1.0)
      above = STEADY_BAND + (0.10 - STEADY_BAND) * demand
      below = STEADY_BAND + (0.02 - STEADY_BAND) * demand
      sign = a_target if abs(a_target) > 0.10 else a_command
      if sign < 0:
        above, below = below, above
      widening = BAND_WIDEN_RATE * self.dt if self._steady_time + 1e-9 >= SETTLE_TIME else 0.0
      self._above = min(above, self._above + widening)
      self._below = min(below, self._below + widening)
    self._above, self._below = float(self._above), float(self._below)
    self.control.accelDeviationAbove = self._above
    self.control.accelDeviationBelow = self._below


STANDSTILL_SPEED = 0.05
STANDSTILL_HOLD_SPEED = 0.15
SETTLE_DECEL = 0.80
TAPER_SPEED = 1.0
STOP_KISS_DECEL = 0.25
STOP_GAP_MARGIN = 3.0
MIN_GAP_BUDGET = 0.5
PROGRESS_EPS = 0.02
ANTI_CREEP_RATE = 0.50
SETTLE_JERK = 2.5
EMERGENCY_DECEL = 3.0
SMOOTH_STOP_MAX_SPEED = 3.0


def read_smooth_stops_enabled(params: Params) -> bool:
  return params.get_bool("IQSmoothStops")


class SmoothStopController:
  def __init__(self):
    self.params = Params()
    self.frame = 0
    self.enabled = False
    self._v_min = float("inf")
    self._stall_s = 0.0
    self.read_params()

  def read_params(self) -> None:
    self.enabled = read_smooth_stops_enabled(self.params)

  def update(self) -> None:
    if self.frame % int(3 / DT_CTRL) == 0:
      self.read_params()
    self.frame += 1

  def reset(self) -> None:
    self._v_min = float("inf")
    self._stall_s = 0.0

  def want_hold(self, should_stop: bool, v_ego: float, standstill: bool) -> bool:
    return bool(should_stop and (v_ego <= STANDSTILL_SPEED or (standstill and v_ego <= STANDSTILL_HOLD_SPEED)))

  def settle(self, a_target: float, v_ego: float, lead_distance: float, has_lead: bool, last_output: float,
             *, stop_distance: float | None = None) -> float:
    landing = STOP_KISS_DECEL + (SETTLE_DECEL - STOP_KISS_DECEL) * min(v_ego / TAPER_SPEED, 1.0)
    a_settle = -landing

    if stop_distance is not None or (has_lead and lead_distance > 0.0):
      gap = max(stop_distance if stop_distance is not None else lead_distance - STOP_GAP_MARGIN, MIN_GAP_BUDGET)
      a_settle = min(a_settle, -(v_ego * v_ego) / (2.0 * gap))

    if v_ego < self._v_min - PROGRESS_EPS:
      self._v_min = v_ego
      self._stall_s = 0.0
    else:
      self._stall_s += DT_CTRL
    a_settle -= ANTI_CREEP_RATE * self._stall_s

    a_settle = max(a_settle, ACCEL_MIN)
    target = min(a_settle, a_target)

    if target <= -EMERGENCY_DECEL:
      return target

    step = SETTLE_JERK * DT_CTRL
    return min(max(target, last_output - step), last_output + step)
