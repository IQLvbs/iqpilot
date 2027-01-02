import time
import threading
from collections.abc import Callable
from enum import Enum
from iqpilot.cereal import messaging, car, log, custom
from iqpilot.cereal.services import SERVICE_LIST
from iqpilot.common.filter_simple import FirstOrderFilter
from iqpilot.common.params import Params
from iqpilot.common.swaglog import cloudlog
from iqpilot.common.auto_units import AutoUnits
from iqpilot.ui.engagement import EPS_STEERING, EpsDisplay, resolve_engagement_display
from iqpilot.common.ui_defaults import DisplayIdleTimer
from iqpilot.common.ui_defaults import RenderPreferences
from iqpilot.talos.ui.lib.bench_drive import BenchDrive
from iqpilot.talos.ui.lib.pairing_state import PairingState
from iqpilot.system.ui.lib.application import gui_app
from iqpilot.system.hardware import HARDWARE, PC, dev_bench

BRIGHTNESS_RETRY_S = 0.5
FLAG_POLL_S = 0.5
LIVE_AUDIO_LISTENING = 1
LIVE_AUDIO_TALKING = 2
EPS_STATUS_STALE_S = 0.5
BACKLIGHT_OFFROAD = 65 if HARDWARE.get_device_type() == "mici" else 50


def log_param_from_bytes(params: Params, key: str, schema):
  dat = params.get(key)
  if not dat:
    return None
  try:
    return messaging.log_from_bytes(dat, schema)
  except Exception:
    cloudlog.exception(f"ui: ignoring malformed {key}")
    return None


class OnroadTimerStatus(Enum):
  NONE = 0
  PAUSE = 1
  RESUME = 2


SM_HEALTH_INTERVAL_S = 0.1


class _LazyField(dict):
  def __init__(self, base: dict, owner: "UISubMaster"):
    super().__init__(base)
    self._owner = owner

  def __getitem__(self, s):
    if s in self._owner._raw:
      self._owner._decode(s)
    return dict.__getitem__(self, s)


class UISubMaster(messaging.SubMaster):

  def __init__(self, services: list[str]):
    super().__init__(services)
    self._fresh: list[str] = []
    self._health_at = 0.0
    self.replaced: frozenset[str] = frozenset()
    self._raw: dict[str, bytes] = {}
    self.native_feed = None
    self._socks = tuple(self.sock.items())
    self.valid = _LazyField(self.valid, self)
    self.logMonoTime = _LazyField(self.logMonoTime, self)

  def __getitem__(self, s: str):
    if s in self._raw:
      self._decode(s)
    return self.data[s]

  def _decode(self, s: str) -> None:
    msg = messaging.log_from_bytes(self._raw.pop(s))
    self.data[s] = getattr(msg, s)
    dict.__setitem__(self.logMonoTime, s, msg.logMonoTime)
    dict.__setitem__(self.valid, s, msg.valid)

  def update(self, timeout: int = 100) -> None:
    if timeout or self.non_polled_services or self.replaced:
      ready = self.poller.poll(timeout)
      msgs = [messaging.recv_one_or_none(sock) for sock in ready]
      msgs.extend(messaging.recv_one_or_none(self.sock[s]) for s in self.non_polled_services)
      self.update_msgs(time.monotonic(), msgs)
      return
    self._advance(time.monotonic())

  def _advance(self, cur_time: float) -> None:
    self.frame += 1
    feed = self.native_feed
    if feed is not None:
      feed.step()
    updated = self.updated
    for s in self._fresh:
      updated[s] = False
    fresh = self._fresh = []
    frame = self.frame
    raw = self._raw
    static = self.static_freq_services
    for s, sock in self._socks:
      dat = sock.receive(non_blocking=True)
      if dat is None:
        continue
      raw[s] = dat
      if feed is not None and s in feed.services:
        feed.receive(s, dat, cur_time)
      self.seen[s] = True
      updated[s] = True
      fresh.append(s)
      self.recv_time[s] = cur_time
      self.recv_frame[s] = frame
      if s in static:
        self.alive[s] = True
    self._check_health(cur_time)

  def _check_health(self, cur_time: float) -> None:
    if cur_time >= self._health_at:
      self._health_at = cur_time + SM_HEALTH_INTERVAL_S
      simulation = self.simulation
      for s in self.static_freq_services:
        alive = (cur_time - self.recv_time[s]) < (10. / SERVICE_LIST[s].frequency) or (self.seen[s] and simulation)
        self.alive[s] = self.freq_ok[s] = alive
      if self.native_feed is not None:
        self.native_feed.health(cur_time)

  def update_msgs(self, cur_time: float, msgs) -> None:
    self.frame += 1
    if self.native_feed is not None:
      self.native_feed.step()
    updated = self.updated
    for s in self._fresh:
      updated[s] = False
    self._fresh = []
    replaced = self.replaced
    self._take(cur_time, [msg for msg in msgs if msg is not None and msg.which() not in replaced] if replaced else msgs)
    self._check_health(cur_time)

  def update_raw(self, cur_time: float, items) -> None:
    self.frame += 1
    if self.native_feed is not None:
      self.native_feed.step()
    updated = self.updated
    for s in self._fresh:
      updated[s] = False
    self._fresh = []
    self.inject_raw(cur_time, items)
    self._check_health(cur_time)

  def inject(self, cur_time: float, msgs) -> None:
    self._take(cur_time, msgs)

  def inject_raw(self, cur_time: float, items) -> None:
    updated = self.updated
    feed = self.native_feed
    for s, dat in items:
      self._raw[s] = dat
      if feed is not None and s in feed.services:
        feed.receive(s, dat, cur_time)
      self.seen[s] = True
      updated[s] = True
      self._fresh.append(s)
      self.recv_time[s] = cur_time
      self.recv_frame[s] = self.frame
      if s in self.static_freq_services:
        self.alive[s] = True

  def _take(self, cur_time: float, msgs) -> None:
    updated = self.updated
    fresh = self._fresh
    frame = self.frame
    feed = self.native_feed
    for msg in msgs:
      if msg is None:
        continue
      s = msg.which()
      if feed is not None:
        feed.receive_msg(msg, cur_time)
      self._raw.pop(s, None)
      self.seen[s] = True
      updated[s] = True
      fresh.append(s)
      self.recv_time[s] = cur_time
      self.recv_frame[s] = frame
      self.data[s] = getattr(msg, s)
      dict.__setitem__(self.logMonoTime, s, msg.logMonoTime)
      dict.__setitem__(self.valid, s, msg.valid)
      if s in self.static_freq_services:
        self.alive[s] = True


class IQUIState:
  def __init__(self):
    self.params = Params()
    self.sm_services_ext = [
      "iqModelManager", "iqState", "iqPlan", "iqNavState",
      "gpsLocation", "lateralTorqueParameters",
      "iqLiveData", "iqNavRenderState", "lateralDelay", "iqDriveModelData", "iqReasoning"
    ]

    self._onroad_idle = DisplayIdleTimer()
    self.update_params()

    self.auto_units = AutoUnits(self.params)
    self.reset_onroad_sleep_timer()

  def update(self) -> None:
    self.auto_units.update()

  def onroad_brightness_handle_alerts(self, started: bool, alert):
    self._onroad_idle.set_alert(bool(started and alert is not None))

  def reset_onroad_sleep_timer(self, timer_status: OnroadTimerStatus = OnroadTimerStatus.NONE) -> None:
    if timer_status == OnroadTimerStatus.NONE:
      self._onroad_idle.wake()
    else:
      self._onroad_idle.set_visible(timer_status == OnroadTimerStatus.RESUME)

  @property
  def onroad_brightness_timer_expired(self) -> bool:
    return self._onroad_idle.expired

  @property
  def auto_onroad_brightness(self) -> bool:
    return self.onroad_brightness in (0, 1)

  @staticmethod
  def guidance_phase(ss, ss_iq, onroad_evt) -> str:
    return resolve_engagement_display(ss, ss_iq, onroad_evt).phase

  @staticmethod
  def update_status(ss, ss_iq, onroad_evt, lateral_off: bool = False) -> str:
    return resolve_engagement_display(ss, ss_iq, onroad_evt, lateral_off).status

  _PARAM_MIRROR = {
    "active_bundle": ("ModelManager_ActiveBundle", "raw"),
    "chevron_metrics": ("IQLeadReadouts", "raw"),
    "developer_ui": ("IQDevUIInfo", "raw"),
    "night_mode": ("NightMode", "bool"),
    "native_fallback": ("NativeFallback", "raw"),
    "road_name_toggle": ("IQRoadNameOverlay", "bool"),
    "torque_bar": ("IQSteerEffortArc", "bool"),
    "turn_signals": ("IQBlinkerIndicators", "bool"),
    "custom_interactive_timeout": ("InteractivityTimeout", "default"),
    "onroad_brightness_timer_param": ("OnroadScreenOffTimer", "default"),
    "speed_limit_mode": ("IQSpeedAssistMode", "default"),
  }

  def update_params(self) -> None:
    CP_IQ = log_param_from_bytes(self.params, "IQCarParamsPersistentV2", custom.IQCarParams)
    if CP_IQ is not None:
      self.CP_IQ = CP_IQ

    for attr, (key, kind) in self._PARAM_MIRROR.items():
      if kind == "bool":
        value = self.params.get_bool(key)
      elif kind == "default":
        value = self.params.get(key, return_default=True)
      else:
        value = self.params.get(key)
      setattr(self, attr, value)

    try:
      self.onroad_brightness_timer_param = int(float(self.onroad_brightness_timer_param))
    except (TypeError, ValueError):
      self.onroad_brightness_timer_param = 15

    try:
      self.custom_interactive_timeout = int(float(self.custom_interactive_timeout))
    except (TypeError, ValueError):
      self.custom_interactive_timeout = 0

    self.render_preferences = RenderPreferences.read(self.params, has_active_model=bool(self.active_bundle))
    self.is_night = self._compute_is_night() if self.night_mode else False
    self.onroad_brightness = int(float(self.params.get("OnroadScreenOffBrightness", return_default=True)))
    if self.auto_onroad_brightness:
      delay = 15
    else:
      delay = max(0, self.onroad_brightness_timer_param)
    self._onroad_idle.configure(delay)

  def _compute_is_night(self) -> bool:
    try:
      from iqpilot.talos.ui.lib.nav_helpers import current_or_last_gps_position
      from iqpilot.common.time_helpers import is_after_sunset
      lat, lon, _, valid = current_or_last_gps_position(self.params)
      return valid and is_after_sunset(lat, lon)
    except Exception:
      return False


class IQDevice:
  def __init__(self):
    self._params = Params()

  def _set_awake(self, on: bool):
    if on and self._params.get("DeviceBootMode", return_default=True) == 1:
      self._params.put_bool("IQAlwaysOffroad", True)

  @staticmethod
  def set_onroad_brightness(_ui_state, awake: bool, cur_brightness: float) -> float:
    if not awake or not _ui_state.started:
      return cur_brightness

    if not _ui_state.onroad_brightness_timer_expired:
      if _ui_state.auto_onroad_brightness:
        return max(30.0, cur_brightness)
      return cur_brightness

    if _ui_state.auto_onroad_brightness:
      return cur_brightness

    return float((_ui_state.onroad_brightness - 1) * 5)

  @staticmethod
  def set_min_onroad_brightness(_ui_state, min_brightness: int) -> int:
    return 10 if _ui_state.auto_onroad_brightness else min_brightness

  @staticmethod
  def wake_from_dimmed_onroad_brightness(_ui_state, evs) -> None:
    expired = _ui_state.onroad_brightness_timer_expired
    dimmed = expired or _ui_state.auto_onroad_brightness
    if not (_ui_state.started and dimmed):
      return
    if not any(ev.left_down for ev in evs):
      return
    if expired:
      gui_app.mouse_events.clear()
    _ui_state.reset_onroad_sleep_timer()


class UIStatus(Enum):
  DISENGAGED = "disengaged"
  ENGAGED = "engaged"
  OVERRIDE = "override"
  LAT_ONLY = "lat_only"
  LONG_ONLY = "long_only"


class UIState(IQUIState):
  _instance: 'UIState | None' = None

  def __new__(cls):
    if cls._instance is None:
      cls._instance = super().__new__(cls)
      cls._instance._initialize()
    return cls._instance

  def _initialize(self):
    IQUIState.__init__(self)
    self.params = Params()
    self.sm = UISubMaster(
      [
        "modelV2",
        "controlsState",
        "onroadEvents",
        "extrinsicsCalibration",
        "deviceMotion",
        "radarState",
        "iqVehicleTracks",
        "iqEnvironment",
        "deviceState",
        "pandaStates",
        "carParams",
        "driverMonitoringState",
        "carState",
        "iqCarState",
        "driverStateV2",
        "roadCameraState",
        "wideRoadCameraState",
        "managerState",
        "talosState",
        "longitudinalPlan",
        "gpsLocationExternal",
        "carOutput",
        "carControl",
        "vehicleParameters",
        "egpuDockState",
      ] + self.sm_services_ext
    )

    self.pairing_state = PairingState()
    self.bench_drive = BenchDrive(self.sm)
    self._bench_drive_requested: bool = False

    self.status: UIStatus = UIStatus.DISENGAGED
    self.started_frame: int = 0
    self.started_time: float = 0.0
    self._engaged_prev: bool = False
    self._started_prev: bool = False
    self._last_non_disengaged_status: UIStatus = UIStatus.DISENGAGED
    self._eps_display = EpsDisplay()

    self.is_metric: bool = self.params.get_bool("IsMetric")
    self.is_release = self.params.get_bool("IsReleaseBranch")
    self.always_on_dm: bool = self.params.get_bool("AlwaysOnDM")
    self.started: bool = False
    self.ignition: bool = False
    self.bench_ignition: bool = False
    self.recording_audio: bool = False
    self.remote_listening: bool = False
    self.remote_talking: bool = False
    self.panda_type: log.PandaState.PandaType = log.PandaState.PandaType.unknown
    self.personality: log.LongitudinalPersonality = log.LongitudinalPersonality.standard
    self.has_longitudinal_control: bool = False
    self.CP: car.CarParams | None = None
    self.light_sensor: float = -1.0
    self._param_update_time: float = 0.0
    self._flag_poll_at: float = 0.0
    self._record_audio_flag: bool = False

    self._offroad_transition_callbacks: list[Callable[[], None]] = []
    self._engaged_transition_callbacks: list[Callable[[], None]] = []

    self.update_params()

  def add_offroad_transition_callback(self, callback: Callable[[], None]):
    self._offroad_transition_callbacks.append(callback)

  def remove_offroad_transition_callback(self, callback: Callable[[], None]):
    if callback in self._offroad_transition_callbacks:
      self._offroad_transition_callbacks.remove(callback)

  def add_engaged_transition_callback(self, callback: Callable[[], None]):
    self._engaged_transition_callbacks.append(callback)

  @property
  def engaged(self) -> bool:
    ss_ext = self.sm["iqState"]
    return self.started and (self.sm["talosState"].enabled or ss_ext.aol.enabled)

  def is_onroad(self) -> bool:
    return self.started

  def is_offroad(self) -> bool:
    return not self.started

  def update(self) -> None:
    self.pairing_state.start()
    self.sm.update(0)
    self._update_state()
    self.bench_drive.update(self._bench_drive_requested, self.bench_ignition, self.started, time.monotonic())
    self._update_status()
    if time.monotonic() - self._param_update_time > 5.0:
      self.update_params()
    device.update()
    IQUIState.update(self)

  def _update_state(self) -> None:
    if self.sm.updated["pandaStates"]:
      panda_states = self.sm["pandaStates"]

      if len(panda_states) > 0:
        self.panda_type = panda_states[0].pandaType
        if self.panda_type != log.PandaState.PandaType.unknown:
          self.ignition = any(state.ignitionLine or state.ignitionCan for state in panda_states)
    elif not self.sm.alive["pandaStates"]:
      self.panda_type = log.PandaState.PandaType.unknown

    if self.sm.updated["wideRoadCameraState"]:
      cam_state = self.sm["wideRoadCameraState"]
      self.light_sensor = max(100.0 - cam_state.exposureValPercent, 0.0)
    elif not self.sm.alive["wideRoadCameraState"] or not self.sm.valid["wideRoadCameraState"]:
      self.light_sensor = -1

    self.started = self.sm["deviceState"].started and (self.ignition or self.bench_ignition)

    now = time.monotonic()
    if now >= self._flag_poll_at:
      self._flag_poll_at = now + FLAG_POLL_S
      self._record_audio_flag = self.params.get_bool("RecordAudio")
      self.is_metric = self.params.get_bool("IsMetric")
      self.always_on_dm = self.params.get_bool("AlwaysOnDM")
      live_audio = (self.params.get("LiveViewAudio") or 0) if self.params.get_bool("IsLiveStreaming") else 0
      self.remote_listening = bool(live_audio & LIVE_AUDIO_LISTENING)
      self.remote_talking = bool(live_audio & LIVE_AUDIO_TALKING)
    self.recording_audio = self._record_audio_flag and self.started

  def _update_status(self) -> None:
    if self.started and self.sm.updated["talosState"]:
      ss = self.sm["talosState"]
      iq_state = self.sm["iqState"]

      now = time.monotonic()
      eps, requested = "unknown", False
      if all(self.sm.seen[s] and now - self.sm.recv_time[s] < EPS_STATUS_STALE_S for s in ("iqCarState", "carControl")):
        value, requested = self.sm["iqCarState"].epsSteering, self.sm["carControl"].latActive
        eps = EPS_STEERING[value] if value < len(EPS_STEERING) else "unknown"
      lateral_engaged = iq_state.aol.enabled if iq_state.aol.available else ss.enabled
      lateral_off = self._eps_display.lateral_off(eps, requested, bool(lateral_engaged), now)

      computed_status = UIStatus(IQUIState.update_status(ss, iq_state, self.sm["onroadEvents"], lateral_off))
      engaged_like_now = not lateral_off and bool(ss.enabled or iq_state.aol.enabled)
      if computed_status != UIStatus.DISENGAGED:
        self._last_non_disengaged_status = computed_status
        self.status = computed_status
      elif engaged_like_now:
        if self._last_non_disengaged_status != UIStatus.DISENGAGED:
          self.status = self._last_non_disengaged_status
        else:
          self.status = UIStatus.ENGAGED if ss.enabled else UIStatus.DISENGAGED
      else:
        self.status = UIStatus.DISENGAGED

    if self.engaged != self._engaged_prev:
      for callback in self._engaged_transition_callbacks:
        callback()
      self._engaged_prev = self.engaged

    if self.started != self._started_prev or self.sm.frame == 1:
      if self.started:
        self.status = UIStatus.DISENGAGED
        self.started_frame = self.sm.frame
        self.started_time = time.monotonic()
        self._last_non_disengaged_status = UIStatus.DISENGAGED
        self._eps_display.reset()

      for callback in tuple(self._offroad_transition_callbacks):
        callback()

      self._started_prev = self.started

  def measured_steer_delay(self) -> float | None:
    if self.sm.alive['lateralDelay']:
      return float(self.sm['lateralDelay'].lateralDelay)
    lag = log_param_from_bytes(self.params, "LiveDelay", log.Event)
    return float(lag.lateralDelay.lateralDelay) if lag is not None else None

  def update_params(self) -> None:
    CP = log_param_from_bytes(self.params, "CarParamsPersistent", car.CarParams)
    if CP is not None:
      self.CP = CP
      if self.CP.alphaLongitudinalAvailable:
        self.has_longitudinal_control = self.params.get_bool("AlphaLongitudinalEnabled")
      else:
        self.has_longitudinal_control = self.CP.openpilotLongitudinalControl
    self.bench_ignition = self.params.get_bool("DevBenchIgnitionActive")
    self._bench_drive_requested = self.bench_ignition and dev_bench.bench_drive_requested(self.params)
    IQUIState.update_params(self)
    self._param_update_time = time.monotonic()



class Device(IQDevice):
  def __init__(self):
    IQDevice.__init__(self)
    self._ignition = False
    self._interaction_time: float = -1
    self._override_interactive_timeout: int | None = None
    self._interactive_timeout_callbacks: list[Callable] = []
    self._prev_timed_out = False
    self._awake: bool = True
    self._display_power_applied: bool = False
    self._display_power_logged: bool = False

    self._offroad_brightness: int = BACKLIGHT_OFFROAD
    self._display_brightness_param: int = 0
    self._last_brightness_param_update: float = 0.0
    self._last_brightness: int | None = None
    self._brightness_retry_at: float = 0.0
    self._brightness_filter = FirstOrderFilter(BACKLIGHT_OFFROAD, 10.00, 1 / gui_app.target_fps)
    self._brightness_thread: threading.Thread | None = None

  @property
  def awake(self) -> bool:
    return self._awake

  def set_override_interactive_timeout(self, timeout: int | None) -> None:
    self._override_interactive_timeout = timeout
    self._reset_interactive_timeout()

  @property
  def interactive_timeout(self) -> int:
    if self._override_interactive_timeout is not None:
      return self._override_interactive_timeout

    if gui_app.iqpilot_ui() and ui_state.custom_interactive_timeout != 0:
      return ui_state.custom_interactive_timeout

    from iqpilot.common.ui_defaults import interactivity_timeout_default
    return interactivity_timeout_default(
      big_ui=gui_app.big_ui(), ignition=ui_state.ignition,
      night=ui_state.night_mode and ui_state.is_night,
    )

  def _reset_interactive_timeout(self) -> None:
    self._interaction_time = time.monotonic() + self.interactive_timeout

  def add_interactive_timeout_callback(self, callback: Callable):
    if callback not in self._interactive_timeout_callbacks:
      self._interactive_timeout_callbacks.append(callback)

  def remove_interactive_timeout_callback(self, callback: Callable):
    if callback in self._interactive_timeout_callbacks:
      self._interactive_timeout_callbacks.remove(callback)

  def update(self):
    if self._interaction_time <= 0:
      self._reset_interactive_timeout()

    self._update_brightness()
    self._update_wakefulness()

  def set_offroad_brightness(self, brightness: int | None):
    if brightness is None:
      brightness = BACKLIGHT_OFFROAD
    self._offroad_brightness = min(max(brightness, 0), 100)

  def _update_display_brightness_param(self):
    now = time.monotonic()
    if now - self._last_brightness_param_update < 1.0:
      return

    try:
      brightness = int(self._params.get("Brightness", return_default=True))
    except (TypeError, ValueError):
      brightness = 0

    self._display_brightness_param = min(max(brightness, 0), 100)
    self._last_brightness_param_update = now

  def _update_brightness(self):
    self._update_display_brightness_param()
    manual_display_brightness = self._display_brightness_param

    clipped_brightness = manual_display_brightness if manual_display_brightness > 0 else self._offroad_brightness

    if ui_state.started and ui_state.light_sensor >= 0:
      clipped_brightness = ui_state.light_sensor

      if clipped_brightness <= 8:
        clipped_brightness = clipped_brightness / 903.3
      else:
        clipped_brightness = ((clipped_brightness + 16.0) / 116.0) ** 3.0

      min_brightness = 30
      if gui_app.iqpilot_ui():
        min_brightness = IQDevice.set_min_onroad_brightness(ui_state, min_brightness)

      clipped_brightness = min_brightness + (100 - min_brightness) * min(max(clipped_brightness, 0.0), 1.0)

    brightness = round(self._brightness_filter.update(clipped_brightness))

    if gui_app.iqpilot_ui():
      brightness = IQDevice.set_onroad_brightness(ui_state, self._awake, brightness)

    if manual_display_brightness > 0:
      brightness = min(brightness, manual_display_brightness)

    if not self._awake:
      brightness = 0

    now = time.monotonic()
    if brightness != self._last_brightness and now >= self._brightness_retry_at:
      if self._brightness_thread is None or not self._brightness_thread.is_alive():
        self._brightness_thread = threading.Thread(target=self._apply_brightness, args=(brightness,), name="brightness")
        self._brightness_thread.start()

  def _apply_brightness(self, brightness: int) -> None:
    if HARDWARE.set_screen_brightness(brightness) is not False:
      self._last_brightness = brightness
    else:
      self._brightness_retry_at = time.monotonic() + BRIGHTNESS_RETRY_S

  def _update_wakefulness(self):
    ignition = ui_state.ignition or ui_state.bench_ignition
    ignition_just_turned_off = not ignition and self._ignition
    self._ignition = ignition

    if ignition_just_turned_off or any(ev.left_down for ev in gui_app.mouse_events):
      if gui_app.iqpilot_ui():
        IQDevice.wake_from_dimmed_onroad_brightness(ui_state, gui_app.mouse_events)

      self._reset_interactive_timeout()

    interaction_timeout = time.monotonic() > self._interaction_time
    if interaction_timeout and not self._prev_timed_out:
      for callback in tuple(self._interactive_timeout_callbacks):
        callback()
    self._prev_timed_out = interaction_timeout

    night_active = ui_state.night_mode and ui_state.is_night
    self._set_awake(((ui_state.ignition or ui_state.bench_ignition) and not night_active) or not interaction_timeout or PC
                    or gui_app.screen_recorder_active)

  def _set_awake(self, on: bool):
    changed = on != self._awake
    if changed or not self._display_power_applied:
      IQDevice._set_awake(self, on)
      self._awake = on
      if changed or not self._display_power_logged:
        self._display_power_logged = True
        cloudlog.event("ui.display_power", on=on, ignition=ui_state.ignition,
                       bench=ui_state.bench_ignition, started=ui_state.started,
                       night=bool(ui_state.night_mode and ui_state.is_night),
                       timeout_left=round(self._interaction_time - time.monotonic(), 2))
      self._display_power_applied = HARDWARE.set_display_power(on) is not False
      gui_app.set_should_render(on)


ui_state = UIState()
device = Device()


def restart_needed_callback(_=None):
  ui_state.params.put_bool("OnroadCycleRequested", True)


def publish_bookmark(publisher) -> None:
  if not ui_state.started or ui_state.params.get_bool("LateralManeuverMode"):
    return
  cloudlog.info("Bookmark button pressed!")
  publisher.send("userBookmark", messaging.new_message("userBookmark", valid=True))
