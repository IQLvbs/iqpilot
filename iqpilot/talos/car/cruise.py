import math
import numpy as np

from iqpilot.cereal import car, custom
from iqpilot.common.constants import CV, V_CRUISE_UNSET
from iqdbc.car import structs
from iqpilot.common.params import Params
from iqpilot.common.realtime import DT_CTRL
from iqpilot.common.speed_assist_tiers import stored_tier_actuates
from iqpilot.common.swaglog import cloudlog

ButtonType = car.CarState.ButtonEvent.Type
SpeedLimitAssistState = custom.IQPlan.SpeedLimit.AssistState
SPEED_LIMIT_CONTROL_ACTIVE_STATES = (SpeedLimitAssistState.active, SpeedLimitAssistState.adapting)


CRUISE_BUTTON_TIMER = {ButtonType.decelCruise: 0, ButtonType.accelCruise: 0,
                       ButtonType.setCruise: 0, ButtonType.resumeCruise: 0,
                       ButtonType.cancel: 0, ButtonType.mainCruise: 0}

V_CRUISE_MIN = 8
V_CRUISE_MAX = 200
IQ_SET_SPEED_MODE_OFF = 0
IQ_SET_SPEED_MODE_FIXED = 1
IQ_SET_SPEED_MPH_DEFAULT = 65
IQ_SET_SPEED_MPH_MIN = 20
IQ_SET_SPEED_MPH_MAX = 120

V_CRUISE_INITIAL = 40
V_CRUISE_INITIAL_EXPERIMENTAL_MODE = 105
ENGAGE_AT_CURRENT_SPEED_CARS = {"HYUNDAI_TUCSON_4TH_GEN"}
ENGAGE_FLOOR_KPH = 40.0
IMPERIAL_INCREMENT = round(CV.MPH_TO_KPH, 1)

CRUISE_LONG_PRESS = 50
STOCK_HOLD_MULTIPLIER = 5
SNAP_TO_GRID_THRESHOLD = 5
# Set speeds keep one decimal, so this only absorbs the binary rounding of multiples of 1.6.
GRID_TOLERANCE = 1e-6
CRUISE_NEAREST_FUNC = {
  ButtonType.accelCruise: math.ceil,
  ButtonType.decelCruise: math.floor,
}
CRUISE_INTERVAL_SIGN = {
  ButtonType.accelCruise: +1,
  ButtonType.decelCruise: -1,
}


def _clamp_button_step(value) -> int:
  try:
    return min(max(int(value), 1), 10)
  except (TypeError, ValueError):
    return 1


def update_manual_button_timers(CS: car.CarState, button_timers: dict[car.CarState.ButtonEvent.Type, int]) -> None:
  for btn, held_frames in button_timers.items():
    if held_frames > 0:
      button_timers[btn] = held_frames + 1
  for event in CS.buttonEvents:
    raw = event.type.raw
    if raw in button_timers:
      button_timers[raw] = 1 if event.pressed else 0


class VCruiseHelper:
  def __init__(self, CP: structs.CarParams, CP_IQ: structs.IQCarParams) -> None:
    self.CP = CP
    self.CP_IQ = CP_IQ
    self.v_cruise_kph = V_CRUISE_UNSET
    self.v_cruise_cluster_kph = V_CRUISE_UNSET
    self.params = Params()
    self.v_cruise_min = 0
    self.enabled_prev = False

    self.read_custom_set_speed_params()

    self.enable_button_timers = CRUISE_BUTTON_TIMER
    self.speed_limit_state = SpeedLimitAssistState.disabled
    self.prev_speed_limit_state = SpeedLimitAssistState.disabled
    self.has_speed_limit = False
    self.speed_limit_unreadable = False
    self.speed_limit_final_last_kph = 0.
    self.unusable_limit_reported = False
    self.prev_speed_limit_final_last_kph = 0.
    self.v_cruise_kph_last = 0
    self.button_timers = {ButtonType.decelCruise: 0, ButtonType.accelCruise: 0}
    self.button_change_states = {btn: {"standstill": False, "enabled": False} for btn in self.button_timers}
    self.slc_set_speed_request_id = 0
    self.slc_set_speed_gesture_id = 0
    self.slc_set_speed_request_kph = 0.0
    self._slc_accel_held = False
    self._slc_accel_release_frames = 0
    self._slc_pcm_speed_last = None
    self._is_metric = False
    self._engagement_button_state = None

  def _read_set_speed_to_limit(self) -> bool:
    try:
      return self.params.get_bool("SLCSetSpeedToLimit") and stored_tier_actuates(self.params)
    except Exception:
      return False

  def _read_iq_set_speed_mode(self) -> int:
    try:
      return int(self.params.get("IQE2ESetSpeedMode", return_default=True) or IQ_SET_SPEED_MODE_OFF)
    except Exception:
      return IQ_SET_SPEED_MODE_OFF

  def _read_iq_set_speed_use_current(self) -> bool:
    try:
      return bool(self.params.get_bool("IQE2ESetSpeedUseCurrent"))
    except Exception:
      return False

  def _read_iq_set_speed_mph(self) -> int:
    try:
      value = int(self.params.get("IQE2ESetSpeedMph", return_default=True) or IQ_SET_SPEED_MPH_DEFAULT)
    except Exception:
      value = IQ_SET_SPEED_MPH_DEFAULT
    return int(np.clip(value, IQ_SET_SPEED_MPH_MIN, IQ_SET_SPEED_MPH_MAX))

  def read_custom_set_speed_params(self) -> None:
    custom_steps = self.params.get_bool("LongIncrementsEnabled")
    tap_step = _clamp_button_step(self.params.get("LongIncrementTapStep", return_default=True))
    hold_step = _clamp_button_step(self.params.get("LongIncrementHoldStep", return_default=True))
    self._tap_step = tap_step if custom_steps else 1
    self._hold_step = hold_step if custom_steps else STOCK_HOLD_MULTIPLIER
    self.set_speed_to_limit = self._read_set_speed_to_limit()
    self.iq_set_speed_mode = self._read_iq_set_speed_mode()
    self.iq_set_speed_use_current = self._read_iq_set_speed_use_current()
    self.iq_set_speed_mph = self._read_iq_set_speed_mph()

  def get_iq_mode_initial_set_speed_kph(self, current_speed_kph: float, fallback_kph: float) -> float:
    if self.iq_set_speed_mode != IQ_SET_SPEED_MODE_FIXED:
      return fallback_kph

    if self.iq_set_speed_use_current:
      return float(np.clip(round(current_speed_kph, 1), self.v_cruise_min, V_CRUISE_MAX))

    fixed_kph = float(self.iq_set_speed_mph) * CV.MPH_TO_KPH
    return float(np.clip(round(fixed_kph, 1), self.v_cruise_min, V_CRUISE_MAX))

  def update_v_cruise_delta(self, long_press: bool, v_cruise_delta: float) -> tuple[bool, float]:
    step = self._hold_step if long_press else self._tap_step
    return step >= SNAP_TO_GRID_THRESHOLD, v_cruise_delta * step

  def update_enabled_state(self, CS: car.CarState, enabled: bool) -> bool:
    if self.CP_IQ.pcmCruiseSpeed:
      return enabled

    update_manual_button_timers(CS, self.enable_button_timers)
    button_pressed = any(t > 0 for t in self.enable_button_timers.values())

    if enabled and not self.enabled_prev:
      self.enabled_prev = not button_pressed
      return False
    if not enabled:
      self.enabled_prev = False

    return enabled and self.enabled_prev

  def update_speed_limit_assist(self, is_metric, LP_IQ: custom.IQPlan) -> None:
    resolver = LP_IQ.speedLimit.resolver
    final_last_kph = resolver.speedLimitFinalLast * CV.MS_TO_KPH
    self.speed_limit_state = LP_IQ.speedLimit.assist.state
    self.speed_limit_unreadable = not math.isfinite(final_last_kph)
    if not self.speed_limit_unreadable:
      self.has_speed_limit = resolver.speedLimitValid or resolver.speedLimitLastValid
      self.speed_limit_final_last_kph = final_last_kph
    else:
      self.has_speed_limit = False
      self.speed_limit_final_last_kph = 0.
      if not self.unusable_limit_reported:
        cloudlog.error(f"cruise: speedLimitFinalLast {resolver.speedLimitFinalLast} is not usable, no speed limit")
      self.unusable_limit_reported = True
    if math.isnan(self.v_cruise_cluster_kph):
      raise ValueError("cruise speed is NaN")
    if math.isinf(self.v_cruise_cluster_kph):
      raise OverflowError("cruise speed is infinite")

  @property
  def update_speed_limit_final_last_changed(self) -> bool:
    if not self.has_speed_limit:
      return False
    return self.speed_limit_final_last_kph != self.prev_speed_limit_final_last_kph

  def update_speed_limit_assist_v_cruise_non_pcm(self) -> None:
    if self.set_speed_to_limit and not self.speed_limit_unreadable and \
       self.speed_limit_state in SPEED_LIMIT_CONTROL_ACTIVE_STATES and \
       (self.prev_speed_limit_state not in SPEED_LIMIT_CONTROL_ACTIVE_STATES or self.update_speed_limit_final_last_changed):
      self.v_cruise_kph = np.clip(round(self.speed_limit_final_last_kph, 1), self.v_cruise_min, V_CRUISE_MAX)

    self.prev_speed_limit_state = self.speed_limit_state
    self.prev_speed_limit_final_last_kph = self.speed_limit_final_last_kph

  def update_speed_limit_assist_v_cruise_op_long(self) -> None:
    if not self.CP.openpilotLongitudinalControl or not self.set_speed_to_limit:
      return

    if self.speed_limit_state == SpeedLimitAssistState.disabled or not self.has_speed_limit or self.speed_limit_final_last_kph <= 0:
      self.prev_speed_limit_state = self.speed_limit_state
      self.prev_speed_limit_final_last_kph = self.speed_limit_final_last_kph
      return

    target_kph = float(np.clip(round(self.speed_limit_final_last_kph, 1), self.v_cruise_min, V_CRUISE_MAX))
    if (self.v_cruise_kph == V_CRUISE_UNSET and self.speed_limit_state in SPEED_LIMIT_CONTROL_ACTIVE_STATES) or \
       self.update_speed_limit_final_last_changed:
      self.v_cruise_kph = target_kph
      self.v_cruise_cluster_kph = target_kph

    self.prev_speed_limit_state = self.speed_limit_state
    self.prev_speed_limit_final_last_kph = self.speed_limit_final_last_kph

  def _update_slc_accel_gesture(self, CS):
    self._slc_accel_release_frames = max(0, self._slc_accel_release_frames - 1)
    for button in CS.buttonEvents:
      if button.type in (ButtonType.accelCruise, ButtonType.resumeCruise):
        if button.pressed:
          self.slc_set_speed_gesture_id = (self.slc_set_speed_gesture_id + 1) % (1 << 32)
          self._slc_accel_release_frames = 0
        else:
          self._slc_accel_release_frames = int(0.5 / DT_CTRL)
        self._slc_accel_held = button.pressed
      elif button.pressed:
        self._slc_accel_held = False
        self._slc_accel_release_frames = 0
    if not CS.cruiseState.available:
      self._slc_accel_held = False
      self._slc_accel_release_frames = 0

  def _record_slc_set_speed_increase(self, previous_kph, enabled):
    if enabled and (self._slc_accel_held or self._slc_accel_release_frames > 0) and \
       previous_kph is not None and 0 < previous_kph < self.v_cruise_kph <= V_CRUISE_MAX:
      self.slc_set_speed_request_id = (self.slc_set_speed_request_id + 1) % (1 << 32)
      self.slc_set_speed_request_kph = float(self.v_cruise_kph)

  @property
  def v_cruise_initialized(self):
    return self.v_cruise_kph != V_CRUISE_UNSET

  @property
  def volkswagen_standby_set_speed(self) -> bool:
    return self.CP.brand == "volkswagen" and self.CP.openpilotLongitudinalControl and not self.CP.pcmCruise

  def update_v_cruise(self, CS, enabled, is_metric):
    self._is_metric = is_metric
    self.v_cruise_kph_last = self.v_cruise_kph
    self._update_slc_accel_gesture(CS)

    self.v_cruise_min = V_CRUISE_MIN if self.CP_IQ.pcmCruiseSpeed else float(V_CRUISE_MIN)

    if CS.cruiseState.available:
      if self.CP.openpilotLongitudinalControl and not self.CP.pcmCruise and not enabled:
        if CS.buttonEnable:
          self._engagement_button_state = CS
        elif any(b.type == ButtonType.cancel for b in CS.buttonEvents):
          self._engagement_button_state = None
      _enabled = self.update_enabled_state(CS, enabled)
      if not self.CP.pcmCruise or (not self.CP_IQ.pcmCruiseSpeed and _enabled):
        self._update_v_cruise_non_pcm(CS, _enabled, is_metric, self.volkswagen_standby_set_speed)
        self._record_slc_set_speed_increase(self.v_cruise_kph_last, _enabled)
        if not self.volkswagen_standby_set_speed or (_enabled and self.v_cruise_initialized):
          self.update_speed_limit_assist_v_cruise_non_pcm()
        if self.CP.openpilotLongitudinalControl and _enabled and any(
          b.type == ButtonType.setCruise and not b.pressed for b in CS.buttonEvents
        ):
          self.v_cruise_kph = self._current_set_speed(CS)
        self.v_cruise_cluster_kph = self.v_cruise_kph
        self.update_button_timers(CS, enabled)
      else:
        self.v_cruise_kph = CS.cruiseState.speed * CV.MS_TO_KPH
        self.v_cruise_cluster_kph = CS.cruiseState.speedCluster * CV.MS_TO_KPH
        self._record_slc_set_speed_increase(self._slc_pcm_speed_last, _enabled)
        self._slc_pcm_speed_last = self.v_cruise_kph
        if CS.cruiseState.speed == 0:
          self.v_cruise_kph = V_CRUISE_UNSET
          self.v_cruise_cluster_kph = V_CRUISE_UNSET
        elif CS.cruiseState.speed == -1:
          self.v_cruise_kph = -1
          self.v_cruise_cluster_kph = -1
        else:
          self.update_speed_limit_assist_v_cruise_op_long()
    else:
      self._engagement_button_state = None
      self.v_cruise_kph = V_CRUISE_UNSET
      self.v_cruise_cluster_kph = V_CRUISE_UNSET
      self._slc_pcm_speed_last = None

  def _update_v_cruise_non_pcm(self, CS, enabled, is_metric, allow_standby_adjustment=False):
    if not enabled and not allow_standby_adjustment:
      return

    long_press = False
    button_type = None

    v_cruise_delta = 1. if is_metric else IMPERIAL_INCREMENT

    for b in CS.buttonEvents:
      if b.type.raw in self.button_timers and not b.pressed:
        if self.button_timers[b.type.raw] > CRUISE_LONG_PRESS:
          return
        button_type = b.type.raw
        break
    else:
      for k, timer in self.button_timers.items():
        if timer and timer % CRUISE_LONG_PRESS == 0:
          button_type = k
          long_press = True
          break

    if button_type is None:
      return

    cruise_standstill = self.button_change_states[button_type]["standstill"] or CS.cruiseState.standstill
    if button_type == ButtonType.accelCruise and cruise_standstill:
      return

    if enabled and not self.button_change_states[button_type]["enabled"]:
      return

    if allow_standby_adjustment and not self.v_cruise_initialized:
      self.v_cruise_kph = self._current_set_speed(CS)

    long_press, v_cruise_delta = self.update_v_cruise_delta(long_press, v_cruise_delta)
    if long_press and not abs(math.remainder(self.v_cruise_kph, v_cruise_delta)) <= GRID_TOLERANCE:
      self.v_cruise_kph = CRUISE_NEAREST_FUNC[button_type](self.v_cruise_kph / v_cruise_delta) * v_cruise_delta
    else:
      self.v_cruise_kph += v_cruise_delta * CRUISE_INTERVAL_SIGN[button_type]

    if not self.CP.openpilotLongitudinalControl and enabled and CS.gasPressed and button_type == ButtonType.decelCruise:
      self.v_cruise_kph = max(self.v_cruise_kph, CS.vEgo * CV.MS_TO_KPH)

    self.v_cruise_kph = np.clip(round(self.v_cruise_kph, 1), self.v_cruise_min, V_CRUISE_MAX)

  def update_button_timers(self, CS, enabled):
    for k in self.button_timers:
      if self.button_timers[k] > 0:
        self.button_timers[k] += 1

    for b in CS.buttonEvents:
      if b.type.raw in self.button_timers:
        self.button_timers[b.type.raw] = 1 if b.pressed else 0
        self.button_change_states[b.type.raw] = {"standstill": CS.cruiseState.standstill, "enabled": enabled}

  def _current_set_speed(self, CS) -> float:
    return float(np.clip(round(CS.vEgo * CV.MS_TO_KPH, 1), self.v_cruise_min, V_CRUISE_MAX))

  def initialize_v_cruise(self, CS, experimental_mode: bool) -> None:
    if self.CP.pcmCruise:
      return

    if self._engagement_button_state is not None:
      CS = self._engagement_button_state
      self._engagement_button_state = None

    if self.CP.openpilotLongitudinalControl and self.v_cruise_initialized:
      set_buttons = (ButtonType.setCruise,) if self.volkswagen_standby_set_speed else (ButtonType.setCruise, ButtonType.decelCruise)
      if any(b.type in set_buttons and not b.pressed for b in CS.buttonEvents):
        self.v_cruise_kph = self.v_cruise_cluster_kph = self._current_set_speed(CS)
      return

    if self.CP.carFingerprint in ENGAGE_AT_CURRENT_SPEED_CARS:
      step_kph = 5.0 if self._is_metric else 5.0 * CV.MPH_TO_KPH
      v_kph = max(CS.vEgo * CV.MS_TO_KPH, ENGAGE_FLOOR_KPH)
      v_kph = round(v_kph / step_kph) * step_kph
      self.v_cruise_kph = float(np.clip(round(v_kph, 1), self.v_cruise_min, V_CRUISE_MAX))
      self.v_cruise_cluster_kph = self.v_cruise_kph
      return

    if self.v_cruise_initialized:
      return

    initial = V_CRUISE_INITIAL_EXPERIMENTAL_MODE if experimental_mode else V_CRUISE_INITIAL
    if self.volkswagen_standby_set_speed:
      initial = IQ_SET_SPEED_MPH_DEFAULT * CV.MPH_TO_KPH if experimental_mode else V_CRUISE_MIN
    if experimental_mode:
      initial = self.get_iq_mode_initial_set_speed_kph(CS.vEgo * CV.MS_TO_KPH, initial)

    initial_speed = np.clip(CS.vEgo * CV.MS_TO_KPH, initial, V_CRUISE_MAX)
    self.v_cruise_kph = round(float(initial_speed), 1) if self.volkswagen_standby_set_speed else int(round(initial_speed))

    self.v_cruise_cluster_kph = self.v_cruise_kph


ENHANCED_STOCK_LONGITUDINAL_CONTROL_SET_SPEED_KPH_KEY = "enhancedStockLongitudinalControl.setSpeedKph"


def _float_param(key: str, value: float) -> dict[str, object]:
  return {"key": key, "type": "float", "value": f"{float(value):.3f}".encode("utf-8")}


def _clamp_set_speed_kph(value: float) -> float:
  return max(0.0, min(V_CRUISE_MAX, float(value)))


def build_iq_control_params_from_plan(CP: structs.CarParams, iq_plan, talos_enabled: bool,
                                      current_set_speed_kph: float, previous_sync_limit_kph: float | None,
                                      pending_sync_limit_kph: float | None) -> tuple[list[dict[str, object]], float | None, float | None]:
  if not CP.openpilotLongitudinalControl or not talos_enabled:
    return [], None, None

  resolver = getattr(getattr(iq_plan, "speedLimit", None), "resolver", None)
  assist = getattr(getattr(iq_plan, "speedLimit", None), "assist", None)
  if resolver is None or assist is None:
    return [], None, None

  speed_limit_final_last = float(getattr(resolver, "speedLimitFinalLast", 0.0) or 0.0)
  assist_enabled = bool(getattr(assist, "enabled", False))
  if not assist_enabled or not math.isfinite(speed_limit_final_last) or speed_limit_final_last <= 0.0:
    return [], None, None
  if not math.isfinite(current_set_speed_kph):
    return [], previous_sync_limit_kph, pending_sync_limit_kph

  resolved_limit_kph = _clamp_set_speed_kph(speed_limit_final_last * CV.MS_TO_KPH)
  limit_changed = previous_sync_limit_kph is None or abs(resolved_limit_kph - previous_sync_limit_kph) > 0.05
  if limit_changed:
    pending_sync_limit_kph = resolved_limit_kph

  if pending_sync_limit_kph is not None:
    if abs(current_set_speed_kph - pending_sync_limit_kph) <= 0.25:
      pending_sync_limit_kph = None
      set_speed_kph = _clamp_set_speed_kph(current_set_speed_kph or resolved_limit_kph)
    else:
      set_speed_kph = pending_sync_limit_kph
  else:
    set_speed_kph = _clamp_set_speed_kph(current_set_speed_kph or resolved_limit_kph)

  return [_float_param(ENHANCED_STOCK_LONGITUDINAL_CONTROL_SET_SPEED_KPH_KEY, set_speed_kph)], resolved_limit_kph, pending_sync_limit_kph


def get_set_speed_kph_from_params(params) -> float | None:
  for param in params:
    key = param.key if hasattr(param, "key") else param.get("key")
    if key != ENHANCED_STOCK_LONGITUDINAL_CONTROL_SET_SPEED_KPH_KEY:
      continue
    raw_value = param.value if hasattr(param, "value") else param.get("value")
    try:
      raw = raw_value.decode("utf-8") if isinstance(raw_value, (bytes, bytearray)) else str(raw_value)
      value = float(raw)
    except (AttributeError, TypeError, ValueError):
      return None
    return _clamp_set_speed_kph(value) if math.isfinite(value) else None
  return None
