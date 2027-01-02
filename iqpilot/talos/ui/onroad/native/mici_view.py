# Copyright (c) 2026 IQ.Lvbs. All rights reserved.
import ctypes
import hashlib
import json
import threading

from iqpilot.talos.ui.onroad.native import inputs_native as nat
from iqpilot.talos.ui.onroad.native import view

SEGMENTS = ("model", "long", "nav", "badge", "alert", "torque", "lead", "set_speed", "emac", "limit", "border", "bookmark", "offroad")
NAV_ICONS = tuple(f"direction_{k}_{d}.png" for k in ("turn", "off_ramp", "merge", "fork") for d in ("left", "right")) + ("direction_arrive.png",)
SERVICES = view.DECODED | {"carParams", "radarState", "modelV2", "extrinsicsCalibration", "iqDriveModelData", "longitudinalPlan",
                            "roadCameraState", "deviceState"}
SELFTEST_KEY = "mici{w}x{h}r{rot}"
PROCESS_KEY = "procmici{w}x{h}r{rot}"
PROCESS_FALLBACK = 3


class Flags(ctypes.Structure):
  _fields_ = [(n, ctypes.c_int32) for n in ("started", "metric", "listening", "talking", "top_icons", "bottom", "tici", "limit_mode", "booting", "pad")]


def _bind_scene():
  from iqpilot.talos.ui.onroad.native import scene_native as sn
  lib = ctypes.CDLL(str(sn._build()))
  P, R = ctypes.POINTER, view.Rect
  lib.iq_mici_new.argtypes = [ctypes.c_char_p, ctypes.c_int, ctypes.c_int, ctypes.c_int]
  lib.iq_mici_new.restype = ctypes.c_void_p
  lib.iq_mici_free.argtypes = [ctypes.c_void_p]
  lib.iq_torque_cache_reset.restype = None
  lib.iq_mici_set_ui.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int64, ctypes.c_double]
  lib.iq_mici_set_controls_failed.argtypes = [ctypes.c_void_p, ctypes.c_int]
  lib.iq_mici_set_controls_failed.restype = None
  lib.iq_mici_begin.argtypes = [ctypes.c_void_p, P(nat.Inputs), P(view.Meta), P(Flags), ctypes.c_double]
  lib.iq_mici_begin.restype = ctypes.c_int
  for seg in SEGMENTS:
    fn = getattr(lib, f"iq_mici_emit_{seg}")
    fn.argtypes = [ctypes.c_void_p, R, P(view.Ops)]
    fn.restype = ctypes.c_int
  lib.iq_mici_set_nav.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_int, ctypes.c_double]
  lib.iq_mici_set_nav.restype = ctypes.c_int
  lib.iq_mici_set_emac.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int, ctypes.c_int]
  lib.iq_mici_set_emac.restype = ctypes.c_int
  lib.iq_mici_set_bookmark.argtypes = [ctypes.c_void_p, ctypes.c_double, ctypes.c_int]
  lib.iq_mici_set_bookmark.restype = None
  lib.iq_mici_emoji_blank.argtypes = [ctypes.c_void_p]
  lib.iq_mici_emoji_stats.argtypes = [ctypes.c_void_p, P(sn.EmojiStats)]
  lib.iq_mici_emoji_stats.restype = None
  lib.iq_py_lower.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_int]
  lib.iq_py_upper.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_int]
  lib.iq_py_upper.restype = ctypes.c_int
  lib.iq_unicase_version.restype = ctypes.c_char_p
  lib.iq_mici_set_model.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_uint32, ctypes.c_int, ctypes.c_double, ctypes.c_int]
  lib.iq_mici_set_model.restype = None
  lib.iq_mici_set_full_view.argtypes = [ctypes.c_void_p, ctypes.c_int]
  lib.iq_mici_set_full_view.restype = None
  lib.iq_mici_seed_model.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_double, ctypes.c_int]
  lib.iq_mici_seed_model.restype = None
  lib.iq_mici_lane_colour.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_uint32, ctypes.c_double, ctypes.c_double, ctypes.c_int, ctypes.c_int]
  lib.iq_mici_lane_colour.restype = ctypes.c_uint32
  lib.iq_mici_np_interp.argtypes = [ctypes.c_double] * 5
  lib.iq_mici_np_interp.restype = ctypes.c_double
  lib.iq_mici_round1.argtypes = [ctypes.c_double]
  lib.iq_mici_round1.restype = ctypes.c_double
  lib.iq_mici_vignette_alpha.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_char_p]
  lib.iq_onroad_meta_step.argtypes = [P(view.Meta)]
  lib.iq_onroad_meta_receive.argtypes = [P(view.Meta), ctypes.c_int, ctypes.c_double]
  lib.iq_sizeof_mici_flags.restype = ctypes.c_int
  if lib.iq_sizeof_mici_flags() != ctypes.sizeof(Flags):
    raise RuntimeError("libiqonroad.so does not match the Python mici flag layout")
  lib.iq_sizeof_onroad_meta.restype = ctypes.c_int
  if lib.iq_sizeof_onroad_meta() != ctypes.sizeof(view.Meta):
    raise RuntimeError("libiqonroad.so does not match the Python meta layout")
  return lib


class MiciView:
  def __init__(self, width: int, height: int, rot: int):
    self.width, self.height, self.rot = width, height, 1 if rot else 0
    self.feed = view.Feed(SERVICES)
    self.state = "loading"
    self.reason = ""
    self._scene = None
    self._m = None
    self._flags = Flags()
    self._buf = (ctypes.c_uint8 * view.OPS_CAPACITY)()
    self._ops = view.Ops(ctypes.addressof(self._buf), 0, view.OPS_CAPACITY - 4096, 0)
    self._ops_ref = ctypes.byref(self._ops)
    self._sm = None
    self._loaded = None

  def start(self, sm, background: bool = True) -> None:
    self._sm = sm
    if background:
      threading.Thread(target=self._load, name="native-mici-load", daemon=True).start()
    else:
      self._load()
      self.finish()

  def _load(self) -> None:
    try:
      inputs = view._bind_inputs()
      scene = _bind_scene()
      m = scene.iq_mici_new(str(view.ASSETS).encode(), self.rot, self.width, self.height)
      if not m:
        raise RuntimeError("native mici assets did not load")
      digest = selftest_digest(scene, inputs, self.width, self.height, self.rot)
      expected = recorded_digest(self.width, self.height, self.rot)
      if expected is None or digest != expected:
        scene.iq_mici_free(m)
        raise RuntimeError(f"native mici self-test digest {digest} != recorded {expected}")
    except Exception as e:
      self.reason = f"{type(e).__name__}: {e}"
      self.state = "failed"
      return
    self._loaded = (inputs, scene, m)
    self.state = "loaded"

  def finish(self) -> None:
    if self.state != "loaded":
      return
    inputs, scene, m = self._loaded
    self._loaded = None
    self._scene, self._m = scene, m
    self.feed.bind(inputs, self._sm)
    self.state = "ready"

  @property
  def ready(self) -> bool:
    return self.state == "ready"

  def begin(self, ui: tuple[int, int, float], started: bool, metric: bool, listening: bool, talking: bool, top_icons: bool, bottom: int,
            now: float, tici: bool = False, limit_mode: int = 0, booting: bool = False, controls_failed: bool = False) -> bool:
    self._scene.iq_mici_set_ui(self._m, *ui)
    self._scene.iq_mici_set_controls_failed(self._m, int(controls_failed))
    f = self._flags
    f.started, f.metric, f.listening, f.talking, f.top_icons, f.bottom, f.tici, f.limit_mode = (int(started), int(metric), int(listening),
                                                                                                int(talking), int(top_icons), int(bottom),
                                                                                                int(tici), int(limit_mode))
    f.booting = int(booting)
    return bool(self._scene.iq_mici_begin(self._m, ctypes.byref(self.feed.inputs), ctypes.byref(self.feed.meta), ctypes.byref(f), now))

  def set_nav(self, value: str, unit: str, icon: str | None, alpha: float) -> bool:
    v, u = value.encode(), unit.encode()
    index = NAV_ICONS.index(icon) if icon in NAV_ICONS else -1
    if icon is not None and index < 0:
      return False
    return bool(self._scene.iq_mici_set_nav(self._m, v, len(v), u, len(u), index, alpha))

  def set_emac(self, label: str, state: int) -> bool:
    b = label.encode()
    return bool(self._scene.iq_mici_set_emac(self._m, b, len(b), int(state)))

  def set_full_view(self, on: bool) -> None:
    self._scene.iq_mici_set_full_view(self._m, int(on))

  def set_model(self, has_frame: bool, wide: bool, accent: int, themed: bool, camera_offset: float, ambient: bool) -> None:
    self._scene.iq_mici_set_model(self._m, int(has_frame), int(wide), accent, int(themed), camera_offset, int(ambient))

  def seed_model(self, long_control: bool, camera_offset: float, ambient: bool) -> None:
    self._scene.iq_mici_seed_model(self._m, int(long_control), camera_offset, int(ambient))

  def set_bookmark(self, offset: float, fill: bool) -> None:
    self._scene.iq_mici_set_bookmark(self._m, offset, int(fill))

  def emoji_stats(self) -> dict:
    from iqpilot.talos.ui.onroad.native import scene_native as sn
    st = sn.EmojiStats()
    self._scene.iq_mici_emoji_stats(self._m, ctypes.byref(st))
    return {name: getattr(st, name) for name, _ in st._fields_}

  def emit(self, segment: str, rect) -> tuple[bytes, int] | None:
    ops = self._ops
    ops.pos = 0
    ops.count = 0
    r = view.Rect(rect.x, rect.y, rect.width, rect.height)
    if not getattr(self._scene, f"iq_mici_emit_{segment}")(self._m, r, self._ops_ref):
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
    if self._m:
      self._scene.iq_mici_free(self._m)
    self._m = None
    self.state = "failed"
    self.reason = "closed"


def _selftest_messages():
  from iqpilot.cereal import messaging
  out = view._selftest_messages()
  cp = messaging.new_message("carParams")
  cp.carParams.openpilotLongitudinalControl = True
  co = messaging.new_message("carOutput")
  co.carOutput.actuatorsOutput.torque = 0.8
  ss = messaging.new_message("talosState")
  ss.talosState.enabled = True
  ss.talosState.alertSize = 2
  ss.talosState.alertStatus = 1
  ss.talosState.alertText1 = "Calibrating: 40%"
  ss.talosState.alertText2 = "Drive Above 15 mph"
  ss.talosState.alertType = "preLaneChangeLeft/warning"
  cal = messaging.new_message("extrinsicsCalibration")
  cal.extrinsicsCalibration.calStatus = "calibrated"
  cal.extrinsicsCalibration.rpyCalib = [0.0, 0.01, -0.02]
  cal.extrinsicsCalibration.height = [1.3]
  mv = messaging.new_message("modelV2")
  xs = [float(i * 3) for i in range(33)]
  for line, lateral in [(mv.modelV2.position, 0.0)] + list(zip(mv.modelV2.init("laneLines", 4), (-5.4, -1.8, 1.8, 5.4), strict=True)) + \
                       list(zip(mv.modelV2.init("roadEdges", 2), (-4.5, 4.5), strict=True)):
    line.x, line.y, line.z = xs, [lateral + 0.002 * x * x for x in xs], [1.2] * 33
  mv.modelV2.laneLineProbs = [0.9, 0.5, 0.8, 0.1]
  mv.modelV2.roadEdgeStds = [0.1, 0.6]
  mv.modelV2.acceleration.x = [0.5 - 0.05 * i for i in range(33)]
  rs = messaging.new_message("radarState")
  rs.radarState.leadOne.status = rs.radarState.leadTwo.status = True
  rs.radarState.leadOne.dRel, rs.radarState.leadTwo.dRel = 25.0, 60.0
  rs.radarState.leadTwo.yRel = 1.5
  return out + [cp.to_bytes(), co.to_bytes(), ss.to_bytes(), cal.to_bytes(), mv.to_bytes(), rs.to_bytes()]


def selftest_digest(scene, inputs_lib, width: int, height: int, rot: int) -> str:
  from iqpilot.system.ui.soft.canvas import Canvas, _bind
  m = scene.iq_mici_new(str(view.ASSETS).encode(), rot, width, height)
  if not m:
    raise RuntimeError("native mici assets did not load")
  try:
    inp, meta = nat.Inputs(), view.Meta()
    pw, ph = (height, width) if rot else (width, height)
    pixels = bytearray(pw * ph * 4)
    canvas = Canvas(pixels, pw, ph, pw * 4, rot=rot)
    raster = _bind()
    buf = (ctypes.c_uint8 * view.OPS_CAPACITY)()
    ops = view.Ops(ctypes.addressof(buf), 0, view.OPS_CAPACITY - 4096, 0)
    h = hashlib.sha256()
    content = view.Rect(0, 0, width, height)
    flags = Flags(1, 1, 1, 0, 1, 1, 0, 2, 0, 0)
    for frame in range(8):
      now = 1000.0 + frame / 60.0
      scene.iq_onroad_meta_step(ctypes.byref(meta))
      for dat in _selftest_messages():
        idx = inputs_lib.iq_inputs_decode(ctypes.byref(inp), dat, len(dat))
        if idx >= 0:
          scene.iq_onroad_meta_receive(ctypes.byref(meta), idx, now)
      scene.iq_mici_set_ui(m, 2, 0, 1000.0)
      scene.iq_mici_set_model(m, 1, frame % 2, 0x00FFF5, 1, 0.0, 0)
      scene.iq_mici_begin(m, ctypes.byref(inp), ctypes.byref(meta), ctypes.byref(flags), now)
      ctypes.memset(view.pixels_addr(pixels), 0, len(pixels))
      for seg in SEGMENTS:
        ops.pos = ops.count = 0
        if not getattr(scene, f"iq_mici_emit_{seg}")(m, content, ctypes.byref(ops)):
          raise RuntimeError(f"mici self-test segment {seg} failed to emit")
        if ops.count and raster.iq_ops_exec(ctypes.byref(canvas._s), rot, pw, ph, buf, ops.pos, ops.count) != 0:
          raise RuntimeError(f"mici self-test segment {seg} did not replay")
      h.update(bytes(pixels))
    return h.hexdigest()
  finally:
    scene.iq_mici_free(m)
    scene.iq_torque_cache_reset()


def recorded_digest(width: int, height: int, rot: int) -> str | None:
  try:
    table = json.loads(view.SELFTEST.read_text())
  except (OSError, ValueError):
    return None
  return table.get(SELFTEST_KEY.format(w=width, h=height, rot=rot))


def process_selftest(binary, assets, width: int, height: int, rot: int) -> str:
  import subprocess
  out = subprocess.run([str(binary), "--assets", str(assets), "--size", f"{width}x{height}", "--rot", str(rot), "--selftest", "1"],
                       check=True, capture_output=True, text=True, timeout=60).stdout
  return json.loads(out)["selftest"]


def process_args(binary, assets, width: int, height: int, rot: int) -> list[str] | None:
  try:
    expected = json.loads(view.SELFTEST.read_text()).get(PROCESS_KEY.format(w=width, h=height, rot=rot))
  except (OSError, ValueError):
    return None
  if expected is None:
    return None
  return [str(binary), "--assets", str(assets), "--size", f"{width}x{height}", "--rot", str(rot), "--expect", expected]
