# Copyright (c) 2026 IQ.Lvbs. All rights reserved.
import ctypes
import os

from iqpilot.talos.ui.onroad.native import scene_native as sn

ENABLE_ENV = "IQ_NATIVE_SIDEBAR"
SSID_CAP = 64
OPS_CAPACITY = 1 << 16
NONE, SETTINGS, BOOKMARK, MIC = 0, 1, 2, 3
FRAMES = [0, 0]


class SidebarIn(ctypes.Structure):
  _fields_ = [("has_device_state", ctypes.c_int32), ("network_type", ctypes.c_int32), ("network_strength", ctypes.c_int32),
              ("thermal_status", ctypes.c_int32), ("last_ping_ns", ctypes.c_int64), ("now_ns", ctypes.c_int64),
              ("panda_known", ctypes.c_int32), ("started", ctypes.c_int32), ("recording_audio", ctypes.c_int32), ("remote_audio", ctypes.c_int32),
              ("live_streaming", ctypes.c_int32), ("ssid_n", ctypes.c_int32), ("ssid", ctypes.c_uint32 * SSID_CAP)]


class SidebarProc(ctypes.Structure):
  _fields_ = [("panda_known", ctypes.c_int32), ("record_audio", ctypes.c_int32), ("live_streaming", ctypes.c_int32), ("pad", ctypes.c_int32),
              ("live_audio", ctypes.c_int64)]


class Pointer(ctypes.Structure):
  _fields_ = [("pressed", ctypes.c_int32), ("pad", ctypes.c_int32), ("x", ctypes.c_double), ("y", ctypes.c_double)]


def requested() -> bool:
  return os.environ.get(ENABLE_ENV, "0") == "1"


def lib() -> ctypes.CDLL:
  scene = sn.lib()
  if getattr(scene, "_sidebar_bound", False):
    return scene
  P = ctypes.POINTER
  scene.iq_sidebar_new.argtypes = [ctypes.c_char_p, ctypes.c_int, P(sn.Font), P(sn.Font)]
  scene.iq_sidebar_new.restype = ctypes.c_void_p
  scene.iq_sidebar_free.argtypes = [ctypes.c_void_p]
  scene.iq_sidebar_free.restype = None
  scene.iq_sidebar_update.argtypes = [ctypes.c_void_p, P(SidebarIn)]
  scene.iq_sidebar_update.restype = None
  scene.iq_sidebar_set_language.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_char_p]
  scene.iq_sidebar_set_language.restype = ctypes.c_int
  scene.iq_sidebar_draw.argtypes = [ctypes.c_void_p, P(sn.Ops), P(sn.View), sn.Rect, P(Pointer)]
  scene.iq_sidebar_draw.restype = ctypes.c_int
  scene.iq_sidebar_click.argtypes = [ctypes.c_void_p, ctypes.c_double, ctypes.c_double]
  scene.iq_sidebar_click.restype = ctypes.c_int
  scene.iq_sidebar_mic_rect.argtypes = [ctypes.c_void_p, P(ctypes.c_double * 4)]
  scene.iq_sidebar_mic_rect.restype = None
  scene.iq_sidebar_net_text.argtypes = [ctypes.c_void_p, P(ctypes.c_uint32 * SSID_CAP), ctypes.c_int]
  scene.iq_sidebar_net_text.restype = ctypes.c_int
  scene.iq_sidebar_metric.argtypes = [ctypes.c_void_p, ctypes.c_int, P(ctypes.c_int), P(ctypes.c_uint32)]
  scene.iq_sidebar_metric.restype = ctypes.c_int
  scene.iq_sidebar_ssid_parse.argtypes = [ctypes.c_char_p, ctypes.c_long, ctypes.c_double, ctypes.c_double, P(ctypes.c_uint32 * SSID_CAP),
                                          ctypes.c_int]
  scene.iq_sidebar_ssid_parse.restype = ctypes.c_int
  scene.iq_sizeof_sidebar_in.restype = ctypes.c_int
  if scene.iq_sizeof_sidebar_in() != ctypes.sizeof(SidebarIn):
    raise RuntimeError("sidebar input layout differs between C and Python")
  scene._sidebar_bound = True
  return scene


def ssid_parse(data: bytes, now: float, max_age: float):
  out = (ctypes.c_uint32 * SSID_CAP)()
  n = lib().iq_sidebar_ssid_parse(data, len(data), now, max_age, ctypes.byref(out), SSID_CAP)
  if n < 0:
    return n
  return "".join(chr(c) for c in out[:n])


class NativeSidebar:
  def __init__(self, assets: str, rot: int):
    self._lib = lib()
    self._s = self._lib.iq_sidebar_new(assets.encode(), rot, None, None)
    if not self._s:
      raise RuntimeError("native sidebar assets missing")
    self._view = sn.View(rot, 0.0)
    self._buf = ctypes.create_string_buffer(OPS_CAPACITY)
    self._ops = sn.Ops(ctypes.cast(self._buf, ctypes.c_void_p), 0, OPS_CAPACITY, 0)
    self._in = SidebarIn()
    self._language = None

  def set_language(self, code: str) -> None:
    if code != self._language:
      from iqpilot.system.ui.lib.multilang import TRANSLATIONS_DIR
      self._language = code
      if self._lib.iq_sidebar_set_language(self._s, str(TRANSLATIONS_DIR).encode(), code.encode()) != 0:
        raise RuntimeError("the unifont atlas did not load")

  def update(self, device_state, now_ns: int, panda_known: bool, started: bool, recording_audio: bool, remote_audio: bool, live_streaming: bool,
             ssid: str) -> None:
    i = self._in
    i.has_device_state = 1
    i.network_type = device_state.networkType.raw
    i.network_strength = device_state.networkStrength.raw
    i.thermal_status = device_state.thermalStatus.raw
    i.last_ping_ns = device_state.lastAthenaPingTime
    i.now_ns = now_ns
    i.panda_known, i.started = int(panda_known), int(started)
    i.recording_audio, i.remote_audio, i.live_streaming = int(recording_audio), int(remote_audio), int(live_streaming)
    cps = [ord(c) for c in ssid][:SSID_CAP]
    i.ssid_n = len(cps)
    for k, c in enumerate(cps):
      i.ssid[k] = c
    self._lib.iq_sidebar_update(self._s, ctypes.byref(i))

  def emit(self, rect, pw: float, pressed: bool, x: float, y: float) -> tuple[bytes, int] | None:
    self._ops.pos = 0
    self._ops.count = 0
    self._view.pw = pw
    r = sn.Rect(rect.x, rect.y, rect.width, rect.height)
    if not self._lib.iq_sidebar_draw(self._s, ctypes.byref(self._ops), ctypes.byref(self._view), r, ctypes.byref(Pointer(int(pressed), 0, x, y))):
      return None
    return ctypes.string_at(self._buf, self._ops.pos), int(self._ops.count)

  def click(self, x: float, y: float) -> int:
    return self._lib.iq_sidebar_click(self._s, x, y)

  def mic_rect(self) -> tuple[float, float, float, float]:
    out = (ctypes.c_double * 4)()
    self._lib.iq_sidebar_mic_rect(self._s, ctypes.byref(out))
    return tuple(out)

  def net_text(self) -> str:
    out = (ctypes.c_uint32 * SSID_CAP)()
    n = self._lib.iq_sidebar_net_text(self._s, ctypes.byref(out), SSID_CAP)
    return "".join(chr(c) for c in out[:n])

  def metric(self, i: int) -> tuple[int, int, int]:
    value, colour = ctypes.c_int(), ctypes.c_uint32()
    label = self._lib.iq_sidebar_metric(self._s, i, ctypes.byref(value), ctypes.byref(colour))
    return label, value.value, colour.value

  def close(self) -> None:
    if self._s:
      self._lib.iq_sidebar_free(self._s)
    self._s = None
