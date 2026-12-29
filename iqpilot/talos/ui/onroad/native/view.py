# Copyright (c) 2026 IQ.Lvbs. All rights reserved.
import ctypes
import hashlib
import json
import os
import threading
from pathlib import Path

from iqpilot.talos.ui.onroad.native import inputs_native as nat

HERE = Path(__file__).resolve().parent
ASSETS = HERE.parents[2] / "assets"
INPUTS_LIB = HERE / "libiqinputs.so"
SELFTEST = HERE / "view_selftest.json"
SERVICE_INDEX = {s: i for i, s in enumerate(nat.SERVICES)}
DECODED = frozenset(("carState", "controlsState", "talosState", "iqState", "carControl", "carOutput", "iqPlan", "onroadEvents",
                     "vehicleParameters", "iqLiveData", "egpuDockState", "modelV2", "radarState", "extrinsicsCalibration", "carParams",
                     "longitudinalPlan", "iqDriveModelData", "iqVehicleTracks", "iqEnvironment", "deviceMotion", "iqNavRenderState",
                     "iqNavState", "iqCarState"))
N = len(nat.SERVICES)
OPS_CAPACITY = 1 << 20
ENABLE_ENV = "IQ_NATIVE_ONROAD"
SEGMENTS = ("hud", "torque", "turn", "alert", "border")
MODEL_SEGMENTS = ("lfg", "model", "env")
WIDGET_SEGMENTS = ("mode", "dev", "emac", "road", "soft", "badge")
SOURCE_KINDS = {"MAC": 1, "GPU": 2}
SOFT_EVENTS = 4
OVERLAY_JOB, OVERLAY_HIDE = 1, 2
LFG_LOADER = b"/usr/libexec/iqpilot/libiq_verified_loader.so"
LFG_STORE = b"/data/.iqpilot/bundles"
LFG_REASON = 512
LFG_OPEN = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_char_p, ctypes.c_char_p, ctypes.c_char_p)


class Meta(ctypes.Structure):
  _fields_ = [("updated", ctypes.c_int32 * N), ("seen", ctypes.c_int32 * N), ("recv_frame", ctypes.c_int64 * N),
              ("recv_time", ctypes.c_double * N), ("frame", ctypes.c_int64), ("alive", ctypes.c_int32 * N), ("simulation", ctypes.c_int32),
              ("health_at", ctypes.c_double)]


class Flags(ctypes.Structure):
  _fields_ = [(n, ctypes.c_int32) for n in ("started", "metric", "turn_signals", "torque_bar", "tici", "camera")]


class Ops(ctypes.Structure):
  _fields_ = [("buf", ctypes.c_void_p), ("pos", ctypes.c_int64), ("lim", ctypes.c_int64), ("count", ctypes.c_int64)]


class Widgets(ctypes.Structure):
  _fields_ = [(n, ctypes.c_int32) for n in ("has_long", "exp_pressed", "developer_ui", "road_name", "listening", "talking")] + \
             [("soft_events", ctypes.c_int32 * SOFT_EVENTS)]


class ModelPrefs(ctypes.Structure):
  _fields_ = [("camera_offset", ctypes.c_double), ("ambient", ctypes.c_int32), ("chevron_mode", ctypes.c_int32), ("env_mode", ctypes.c_int32),
              ("pad", ctypes.c_int32)]


Matrix = ctypes.c_float * 9


class LfgApi(ctypes.Structure):
  _fields_ = [(n, ctypes.c_void_p) for n in ("abi", "open", "frame", "hide", "close")]


class Rect(ctypes.Structure):
  _fields_ = [("x", ctypes.c_double), ("y", ctypes.c_double), ("w", ctypes.c_double), ("h", ctypes.c_double)]


def requested() -> bool:
  return os.environ.get(ENABLE_ENV, "0") == "1"


def _bind_inputs():
  path = INPUTS_LIB if INPUTS_LIB.is_file() else None
  if path is None:
    if not nat.available():
      raise RuntimeError("no native inputs decoder: libiqinputs.so is not built and capnp is missing")
    path = nat._build()
  lib = ctypes.CDLL(str(path))
  lib.iq_inputs_decode.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_size_t]
  lib.iq_inputs_decode.restype = ctypes.c_int
  lib.iq_sizeof_inputs.restype = ctypes.c_int
  if lib.iq_sizeof_inputs() != ctypes.sizeof(nat.Inputs):
    raise RuntimeError("libiqinputs.so does not match the Python input layout")
  return lib


def _bind_scene():
  from iqpilot.talos.ui.onroad.native import scene_native as sn
  lib = ctypes.CDLL(str(sn._build()))
  P, R = ctypes.POINTER, Rect
  lib.iq_onroad_new.argtypes = [ctypes.c_char_p, ctypes.c_int, ctypes.c_int, ctypes.c_int]
  lib.iq_onroad_new.restype = ctypes.c_void_p
  lib.iq_onroad_free.argtypes = [ctypes.c_void_p]
  lib.iq_torque_cache_reset.restype = None
  lib.iq_onroad_begin.argtypes = [ctypes.c_void_p, P(nat.Inputs), P(Meta), P(Flags), ctypes.c_double]
  lib.iq_onroad_begin.restype = ctypes.c_int
  for seg in SEGMENTS + WIDGET_SEGMENTS + MODEL_SEGMENTS + ("nav",):
    fn = getattr(lib, f"iq_onroad_emit_{seg}")
    fn.argtypes = [ctypes.c_void_p, R, P(Ops)]
    fn.restype = ctypes.c_int
  lib.iq_onroad_set_maps_visible.argtypes = [ctypes.c_void_p, ctypes.c_int]
  lib.iq_onroad_set_ui.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int64, ctypes.c_double]
  lib.iq_onroad_set_controls_failed.argtypes = [ctypes.c_void_p, ctypes.c_int]
  lib.iq_onroad_set_controls_failed.restype = None
  lib.iq_onroad_has_tile.argtypes = [ctypes.c_void_p]
  lib.iq_onroad_status.argtypes = [ctypes.c_void_p]
  lib.iq_onroad_meta_step.argtypes = [P(Meta)]
  lib.iq_onroad_meta_receive.argtypes = [P(Meta), ctypes.c_int, ctypes.c_double]
  lib.iq_onroad_meta_health.argtypes = [P(Meta), ctypes.c_double]
  lib.iq_onroad_set_emac.argtypes = [ctypes.c_void_p, ctypes.c_int32, ctypes.c_int32, ctypes.c_double]
  lib.iq_onroad_set_overlay_pull.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int]
  lib.iq_onroad_overlay_take.argtypes = [ctypes.c_void_p, P(ctypes.c_void_p), P(ctypes.c_size_t), P(R), P(ctypes.c_void_p)]
  lib.iq_onroad_overlay_take.restype = ctypes.c_int
  lib.iq_road_overlay_draw.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_char_p, ctypes.c_size_t, R,
                                       P(ctypes.c_int * 2)]
  lib.iq_road_overlay_draw.restype = ctypes.c_int
  lib.iq_road_overlay_forget.argtypes = [ctypes.c_void_p]
  lib.iq_onroad_set_language.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_char_p]
  lib.iq_onroad_set_language.restype = ctypes.c_int
  lib.iq_onroad_set_model_prefs.argtypes = [ctypes.c_void_p, P(ModelPrefs)]
  lib.iq_onroad_set_long_control.argtypes = [ctypes.c_void_p, ctypes.c_int]
  lib.iq_onroad_set_transforms.argtypes = [ctypes.c_void_p, P(Matrix), P(Matrix), ctypes.c_int]
  lib.iq_sizeof_onroad_model_prefs.restype = ctypes.c_int
  if lib.iq_sizeof_onroad_model_prefs() != ctypes.sizeof(ModelPrefs):
    raise RuntimeError("libiqonroad.so does not match the Python model preference layout")
  lib.iq_sizeof_onroad_meta.restype = ctypes.c_int
  if lib.iq_sizeof_onroad_meta() != ctypes.sizeof(Meta):
    raise RuntimeError("libiqonroad.so does not match the Python meta layout")
  lib.iq_onroad_set_widgets.argtypes = [ctypes.c_void_p, P(Widgets)]
  lib.iq_sizeof_onroad_widgets.restype = ctypes.c_int
  lib.iq_onroad_set_lfg.argtypes = [ctypes.c_void_p, P(LfgApi)]
  lib.iq_onroad_set_lfg.restype = ctypes.c_int
  lib.iq_onroad_set_lfg_clock.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_double, ctypes.c_int64]
  lib.iq_onroad_hide_lfg.argtypes = [ctypes.c_void_p]
  lib.iq_onroad_lfg_state.argtypes = [ctypes.c_void_p]
  lib.iq_onroad_lfg_state.restype = ctypes.c_int
  lib.iq_lfg_bind.argtypes = [ctypes.c_void_p, P(LfgApi), ctypes.c_char_p, ctypes.c_int]
  lib.iq_lfg_bind.restype = ctypes.c_int
  lib.iq_lfg_attach_verified.argtypes = [ctypes.c_char_p, ctypes.c_uint32, ctypes.c_char_p, ctypes.c_uint32, P(LfgApi), ctypes.c_char_p,
                                         ctypes.c_int]
  lib.iq_lfg_attach_verified.restype = ctypes.c_int
  lib.iq_sizeof_lfg_api.restype = ctypes.c_int
  if lib.iq_sizeof_lfg_api() != ctypes.sizeof(LfgApi):
    raise RuntimeError("libiqonroad.so does not match the Python LFG interface layout")
  if lib.iq_sizeof_onroad_widgets() != ctypes.sizeof(Widgets):
    raise RuntimeError("libiqonroad.so does not match the Python widget layout")
  from iqpilot.talos.ui.onroad.native.nav_host import OnroadNav
  lib.iq_onroad_set_nav.argtypes = [ctypes.c_void_p, P(OnroadNav)]
  lib.iq_onroad_set_nav.restype = ctypes.c_int
  lib.iq_onroad_release_nav.argtypes = [ctypes.c_void_p]
  lib.iq_onroad_maps_visible.argtypes = [ctypes.c_void_p]
  lib.iq_onroad_maps_visible.restype = ctypes.c_int
  lib.iq_sizeof_onroad_nav.restype = ctypes.c_int
  if lib.iq_sizeof_onroad_nav() != ctypes.sizeof(OnroadNav):
    raise RuntimeError("libiqonroad.so does not match the Python nav host layout")
  return lib


def _raw_bytes(msg) -> bytes:
  try:
    return msg.to_bytes()
  except Exception:
    return msg.as_builder().to_bytes()


def _snapshot(sm, s: str) -> bytes | None:
  if not sm.seen.get(s, False):
    return None
  raw = getattr(sm, "_raw", {}).get(s)
  if raw is not None:
    return raw
  from iqpilot.cereal import messaging
  data = sm.data[s]
  try:
    msg = messaging.new_message(s, len(data)) if hasattr(data, "__len__") and not hasattr(data, "to_dict") else messaging.new_message(s)
    setattr(msg, s, data)
    msg.valid = bool(sm.valid[s])
    msg.logMonoTime = int(sm.logMonoTime[s])
    return msg.to_bytes()
  except Exception:
    return None


class Feed:
  def __init__(self, services=DECODED):
    self.inputs = nat.Inputs()
    self.meta = Meta()
    self._lib = None
    self._health = None
    self._ptr = ctypes.byref(self.inputs)
    self._frame = 0
    self.bad = 0
    self.services = frozenset(services)

  def bind(self, lib, sm, scene=None) -> None:
    self._lib = lib
    self._health = scene
    self._frame = sm.frame
    self.meta.frame = sm.frame
    self.meta.simulation = int(bool(getattr(sm, "simulation", False)))
    for s in self.services:
      dat = _snapshot(sm, s)
      if dat is None:
        continue
      i = SERVICE_INDEX[s]
      if lib.iq_inputs_decode(self._ptr, dat, len(dat)) < 0:
        self.bad += 1
        continue
      self.meta.seen[i] = 1
      self.meta.alive[i] = int(bool(getattr(sm, "alive", {}).get(s, False)))
      self.meta.recv_frame[i] = sm.recv_frame[s]
      self.meta.recv_time[i] = sm.recv_time[s]
      self.meta.updated[i] = int(bool(sm.updated.get(s, False)))
    sm.native_feed = self

  def step(self) -> None:
    self._frame += 1
    meta = self.meta
    meta.frame = self._frame
    ctypes.memset(meta.updated, 0, ctypes.sizeof(meta.updated))

  def receive(self, s: str, dat: bytes, t: float) -> None:
    if s not in self.services:
      return
    i = SERVICE_INDEX[s]
    lib = self._lib
    if lib.iq_inputs_decode(self._ptr, dat, len(dat)) < 0:
      self.bad += 1
      return
    meta = self.meta
    meta.alive[i] = 1
    meta.updated[i] = 1
    meta.seen[i] = 1
    meta.recv_frame[i] = self._frame
    meta.recv_time[i] = t

  def health(self, t: float) -> None:
    if self._health is not None:
      self._health.iq_onroad_meta_health(ctypes.byref(self.meta), t)

  def receive_msg(self, msg, t: float) -> None:
    s = msg.which()
    if s in self.services:
      self.receive(s, _raw_bytes(msg), t)


def attach_nav(scene, o, host) -> str:
  if scene.iq_onroad_set_nav(o, ctypes.byref(host.config)) != 0:
    return "the nav panel assets did not load"
  return ""


def attach_lfg(scene, o, params_dir: str, library=None, viz: str | None = None, status: str | None = None) -> str:
  api, reason = LfgApi(), ctypes.create_string_buffer(LFG_REASON)
  if library is None:
    rc = scene.iq_lfg_attach_verified(LFG_LOADER, 0, LFG_STORE, 0, ctypes.byref(api), reason, LFG_REASON)
  else:
    rc = scene.iq_lfg_bind(ctypes.c_void_p(library._handle), ctypes.byref(api), reason, LFG_REASON)
  if rc != 0:
    return reason.value.decode(errors="replace") or "the LFG library did not attach"
  if LFG_OPEN(api.open)(params_dir.encode(), None if viz is None else viz.encode(), None if status is None else status.encode()) != 0:
    return "the LFG relay did not open"
  if scene.iq_onroad_set_lfg(o, ctypes.byref(api)) != 0:
    return "the LFG segment did not allocate"
  return ""


class NativeOnroad:
  def __init__(self, width: int, height: int, rot: int, lfg: dict | None = None, nav=None):
    self.width, self.height, self.rot = width, height, 1 if rot else 0
    self.lfg = lfg
    self.lfg_reason = "not requested"
    self.nav_host = nav
    self.nav_reason = "not requested"
    self.nav_on = False
    self.feed = Feed()
    self.state = "loading"
    self.reason = ""
    self._scene = None
    self._o = None
    self._flags = Flags()
    self._widgets = Widgets()
    self._prefs = ModelPrefs()
    self._overlay = None
    self._buf = (ctypes.c_uint8 * OPS_CAPACITY)()
    self._ops = Ops(ctypes.addressof(self._buf), 0, OPS_CAPACITY - 4096, 0)
    self._ops_ref = ctypes.byref(self._ops)
    self._sm = None
    self._loaded = None

  def start(self, sm, background: bool = True) -> None:
    self._sm = sm
    if background:
      threading.Thread(target=self._load, name="native-onroad-load", daemon=True).start()
    else:
      self._load()
      self.finish()

  def _load(self) -> None:
    try:
      inputs = _bind_inputs()
      scene = _bind_scene()
      o = scene.iq_onroad_new(str(ASSETS).encode(), self.rot, self.width, self.height)
      if not o:
        raise RuntimeError("native onroad assets did not load")
      digest = selftest_digest(scene, inputs, self.width, self.height, self.rot)
      expected = recorded_digest(self.width, self.height, self.rot)
      if expected is None or digest != expected:
        scene.iq_onroad_free(o)
        raise RuntimeError(f"native self-test digest {digest} != recorded {expected}")
      if self.lfg is not None:
        self.lfg_reason = attach_lfg(scene, o, **self.lfg)
      if self.nav_host is not None:
        host = self.nav_host() if callable(self.nav_host) else self.nav_host
        self.nav_reason = attach_nav(scene, o, host)
        self.nav_host, self.nav_on = host, self.nav_reason == ""
    except Exception as e:
      self.reason = f"{type(e).__name__}: {e}"
      self.state = "failed"
      return
    self._loaded = (inputs, scene, o)
    self.state = "loaded"

  def finish(self) -> None:
    if self.state != "loaded":
      return
    inputs, scene, o = self._loaded
    self._loaded = None
    self._scene, self._o = scene, o
    self.feed.bind(inputs, self._sm, scene)
    self.state = "ready"

  @property
  def ready(self) -> bool:
    return self.state == "ready"

  def begin(self, started: bool, metric: bool, turn_signals: bool, torque_bar: bool, tici: bool, now: float,
            ui: tuple[int, int, float] | None = None, controls_failed: bool = False) -> bool:
    if ui is not None:
      self._scene.iq_onroad_set_ui(self._o, *ui)
    self._scene.iq_onroad_set_controls_failed(self._o, int(controls_failed))
    f = self._flags
    f.started, f.metric, f.turn_signals, f.torque_bar, f.tici, f.camera = int(started), int(metric), int(turn_signals), int(torque_bar), int(tici), 0
    return bool(self._scene.iq_onroad_begin(self._o, ctypes.byref(self.feed.inputs), ctypes.byref(self.feed.meta), ctypes.byref(f), now))

  def set_language(self, code: str) -> bool:
    if code != getattr(self, "_language", None):
      from iqpilot.system.ui.lib.multilang import TRANSLATIONS_DIR
      self._language_ok = self._scene.iq_onroad_set_language(self._o, str(TRANSLATIONS_DIR).encode(), code.encode()) == 0
      self._language = code
    return self._language_ok

  def set_widgets(self, has_long: bool, exp_pressed: bool, developer_ui: bool, road_name: bool, listening: bool, talking: bool,
                  soft_events) -> None:
    w = self._widgets
    w.has_long, w.exp_pressed, w.developer_ui = int(has_long), int(exp_pressed), int(developer_ui)
    w.road_name, w.listening, w.talking = int(road_name), int(listening), int(talking)
    codes = sorted(soft_events)[:SOFT_EVENTS]
    for i in range(SOFT_EVENTS):
      w.soft_events[i] = codes[i] if i < len(codes) else -1
    self._scene.iq_onroad_set_widgets(self._o, ctypes.byref(w))

  def set_emac(self, label: str, state: int, time: float) -> None:
    self._scene.iq_onroad_set_emac(self._o, SOURCE_KINDS.get(label, 0), int(state), time)

  def set_model_prefs(self, camera_offset: float, ambient: bool, chevron_mode, env_mode: int) -> None:
    p = self._prefs
    p.camera_offset, p.ambient = float(camera_offset), int(bool(ambient))
    p.chevron_mode = -1 if chevron_mode is None else int(chevron_mode)
    p.env_mode = int(env_mode)
    self._scene.iq_onroad_set_model_prefs(self._o, ctypes.byref(p))

  def set_long_control(self, on: bool) -> None:
    self._scene.iq_onroad_set_long_control(self._o, int(bool(on)))

  def set_transforms(self, overlay, video, wide: bool) -> None:
    o = Matrix(*(float(v) for v in overlay.reshape(-1)))
    v = Matrix(*(float(x) for x in video.reshape(-1)))
    self._scene.iq_onroad_set_transforms(self._o, ctypes.byref(o), ctypes.byref(v), int(bool(wide)))

  def draw_model(self, rl, rect) -> bool:
    plane = rl.road_overlay() if hasattr(rl, "road_overlay") else None
    if plane is None:
      self._scene.iq_onroad_set_overlay_pull(self._o, 0, 0)
      return self.draw(rl, "model", rect)
    if self._overlay is None or self._overlay._plane is not plane:
      from iqpilot.talos.ui.onroad.road_overlay import NativeRoadOverlay
      self._overlay = NativeRoadOverlay(plane, self._scene.iq_road_overlay_draw, self._scene.iq_road_overlay_forget)
    self._scene.iq_onroad_set_overlay_pull(self._o, 1, int(self._overlay.busy()))
    ok = self.draw(rl, "model", rect)
    ptr, n, clip, ov = ctypes.c_void_p(), ctypes.c_size_t(), Rect(), ctypes.c_void_p()
    state = self._scene.iq_onroad_overlay_take(self._o, ctypes.byref(ptr), ctypes.byref(n), ctypes.byref(clip), ctypes.byref(ov))
    if state & OVERLAY_HIDE:
      self._overlay.hide()
    if state & OVERLAY_JOB:
      self._overlay.submit(ov.value, ctypes.string_at(ptr.value, n.value), clip)
    return ok

  def draw_lfg(self, rl, rect, active_bundle: bool, now: float, now_ns: int) -> bool:
    self._scene.iq_onroad_set_lfg_clock(self._o, int(bool(active_bundle)), now, now_ns)
    return self.draw(rl, "lfg", rect)

  def lfg_state(self) -> int:
    return int(self._scene.iq_onroad_lfg_state(self._o)) if self._o else 0

  def hide_lfg(self) -> None:
    self._scene.iq_onroad_hide_lfg(self._o)

  def set_maps_visible(self, visible: bool) -> None:
    self._scene.iq_onroad_set_maps_visible(self._o, int(visible))

  def maps_visible(self) -> bool:
    return bool(self._scene.iq_onroad_maps_visible(self._o))

  def release_nav(self) -> None:
    if self.nav_on and self._o:
      self._scene.iq_onroad_release_nav(self._o)

  def has_tile(self) -> bool:
    return bool(self._scene.iq_onroad_has_tile(self._o))

  def emit(self, segment: str, rect) -> tuple[bytes, int] | None:
    ops = self._ops
    ops.pos = 0
    ops.count = 0
    r = Rect(rect.x, rect.y, rect.width, rect.height)
    if not getattr(self._scene, f"iq_onroad_emit_{segment}")(self._o, r, self._ops_ref):
      return None
    return ctypes.string_at(self._buf, ops.pos), int(ops.count)

  def draw(self, rl, segment: str, rect) -> bool:
    out = self.emit(segment, rect)
    if out is None:
      return False
    if out[1]:
      rl.draw_native_ops(out[0], out[1])
    return True

  def close(self) -> None:
    if self._sm is not None and getattr(self._sm, "native_feed", None) is self.feed:
      self._sm.native_feed = None
    if self._o:
      self._scene.iq_onroad_free(self._o)
    self._o = None
    self.state = "failed"
    self.reason = "closed"


def _selftest_messages():
  from iqpilot.cereal import messaging, log
  msgs = []
  ds = messaging.new_message("deviceState")
  ds.deviceState.started = True
  msgs.append(ds)
  ss = messaging.new_message("talosState")
  ss.talosState.enabled = True
  ss.talosState.state = log.TalosState.OpenpilotState.enabled
  ss.talosState.alertSize = log.TalosState.AlertSize.mid
  ss.talosState.alertStatus = log.TalosState.AlertStatus.userPrompt
  ss.talosState.alertText1 = "Take Control"
  ss.talosState.alertText2 = "Self-test 123 km/h"
  ss.talosState.alertType = "selfTest/warning"
  msgs.append(ss)
  cs = messaging.new_message("carState")
  cs.carState.vEgo = 23.4
  cs.carState.vEgoCluster = 23.4
  cs.carState.vCruiseCluster = 88.0
  cs.carState.leftBlinker = True
  msgs.append(cs)
  cc = messaging.new_message("carControl")
  cc.carControl.latActive = True
  msgs.append(cc)
  ctl = messaging.new_message("controlsState")
  ctl.controlsState.vCruiseDEPRECATED = 88.0
  msgs.append(ctl)
  return [m.to_bytes() for m in msgs]


def selftest_digest(scene, inputs_lib, width: int, height: int, rot: int) -> str:
  from iqpilot.system.ui.soft.canvas import Canvas, _bind
  o = scene.iq_onroad_new(str(ASSETS).encode(), rot, width, height)
  if not o:
    raise RuntimeError("native onroad assets did not load")
  try:
    inp, meta, flags = nat.Inputs(), Meta(), Flags(1, 1, 1, 1, 1, 1)
    pw, ph = (height, width) if rot else (width, height)
    pixels = bytearray(pw * ph * 4)
    canvas = Canvas(pixels, pw, ph, pw * 4, rot=rot)
    raster = _bind()
    buf = (ctypes.c_uint8 * OPS_CAPACITY)()
    ops = Ops(ctypes.addressof(buf), 0, OPS_CAPACITY - 4096, 0)
    h = hashlib.sha256()
    full = Rect(30, 30, width - 60, height - 60)
    screen = Rect(0, 0, width, height)
    for frame in range(8):
      scene.iq_onroad_meta_step(ctypes.byref(meta))
      for dat in _selftest_messages():
        idx = inputs_lib.iq_inputs_decode(ctypes.byref(inp), dat, len(dat))
        if idx >= 0:
          scene.iq_onroad_meta_receive(ctypes.byref(meta), idx, 1000.0 + frame / 60.0)
      scene.iq_onroad_begin(o, ctypes.byref(inp), ctypes.byref(meta), ctypes.byref(flags), 1000.0 + frame / 60.0)
      ctypes.memset(pixels_addr(pixels), 0, len(pixels))
      for seg, rect in (("hud", full), ("torque", full), ("turn", full), ("alert", full), ("border", screen)):
        ops.pos = ops.count = 0
        if not getattr(scene, f"iq_onroad_emit_{seg}")(o, rect, ctypes.byref(ops)):
          raise RuntimeError(f"self-test segment {seg} failed to emit")
        if ops.count and raster.iq_ops_exec(ctypes.byref(canvas._s), rot, pw, ph, buf, ops.pos, ops.count) != 0:
          raise RuntimeError(f"self-test segment {seg} did not replay")
      h.update(bytes(pixels))
    return h.hexdigest()
  finally:
    scene.iq_onroad_free(o)
    scene.iq_torque_cache_reset()


def pixels_addr(pixels: bytearray) -> int:
  return ctypes.addressof(ctypes.c_char.from_buffer(pixels))


def recorded_digest(width: int, height: int, rot: int) -> str | None:
  try:
    table = json.loads(SELFTEST.read_text())
  except (OSError, ValueError):
    return None
  return table.get(f"{width}x{height}r{rot}")

