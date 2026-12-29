"""

Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms

"""
from __future__ import annotations

import ctypes
import os
import time
from pathlib import Path

import numpy as np

from iqpilot.system.ui.soft import ui_stats
from iqpilot.system.ui.soft.canvas import Canvas, Color
from iqpilot.system.ui.soft.color_cal import color_pipeline, read_color_cal
from iqpilot.system.ui.soft.frame_clock import FrameClock
from iqpilot.system.ui.soft.touch import TouchReader

DRM_MODE_ROTATE_180 = 1 << 2
INVERTED_PANEL_DEVICES = ("mici",)


def panel_mounted_inverted(model_path: str = "/sys/firmware/devicetree/base/model") -> bool:
  if "IQ_UI_HALF_TURN" in os.environ:
    return os.environ["IQ_UI_HALF_TURN"] not in ("0", "", "false")
  try:
    with open(model_path) as f:
      model = f.read().strip("\x00")
  except OSError:
    return False
  return model.split("comma ")[-1] in INVERTED_PANEL_DEVICES

HERE = Path(__file__).resolve().parent


def clip_plane(cw: int, ch: int, dx: int, dy: int, dw: int, dh: int, pw: int, ph: int):
  if cw <= 0 or ch <= 0 or dw <= 0 or dh <= 0:
    return None
  x0, y0, x1, y1 = max(dx, 0), max(dy, 0), min(dx + dw, pw), min(dy + dh, ph)
  if x1 <= x0 or y1 <= y0:
    return None
  sx0, sy0 = (x0 - dx) * cw // dw & ~1, (y0 - dy) * ch // dh & ~1
  sx1, sy1 = min(cw, -(-(x1 - dx) * cw // dw)) & ~1, min(ch, -(-(y1 - dy) * ch // dh)) & ~1
  if sx1 <= sx0 or sy1 <= sy0:
    return None
  return sx0, sy0, sx1 - sx0, sy1 - sy0, x0, y0, x1 - x0, y1 - y0


class _Display(ctypes.Structure):
  _fields_ = [("fd", ctypes.c_int), ("crtc_id", ctypes.c_uint32), ("connector_id", ctypes.c_uint32),
              ("widget_plane", ctypes.c_uint32), ("camera_plane", ctypes.c_uint32),
              ("mode", ctypes.c_uint8 * 68), ("width", ctypes.c_int), ("height", ctypes.c_int),
              ("refresh", ctypes.c_int), ("modeset_done", ctypes.c_int), ("flip_pending", ctypes.c_int),
              ("p_crtc_mode", ctypes.c_uint32), ("p_crtc_active", ctypes.c_uint32),
              ("p_conn_crtc", ctypes.c_uint32), ("p_wplane", ctypes.c_uint32 * 10),
              ("p_cplane", ctypes.c_uint32 * 10), ("p_wrotation", ctypes.c_uint32),
              ("rotate", ctypes.c_int), ("buf_w", ctypes.c_int), ("buf_h", ctypes.c_int),
              ("p_wzpos", ctypes.c_uint32), ("p_czpos", ctypes.c_uint32), ("p_wblend", ctypes.c_uint32),
              ("zpos_widget", ctypes.c_uint32), ("zpos_camera", ctypes.c_uint32),
              ("blend_premulti", ctypes.c_uint32), ("flip_seq", ctypes.c_uint32), ("flips", ctypes.c_uint32),
              ("flip_ns", ctypes.c_int64), ("commit_ns", ctypes.c_int64), ("flip_event_ns", ctypes.c_int64),
              ("flip_fresh", ctypes.c_int32), ("pad0", ctypes.c_int32)]


SCANOUT_BUFFERS = 3


class _Scanout(ctypes.Structure):
  _fields_ = [("pixels", ctypes.c_void_p), ("fb_id", ctypes.c_uint32)]


class _FlipRecord(ctypes.Structure):
  _fields_ = [("tag", ctypes.c_uint64), ("commit_ns", ctypes.c_int64), ("flip_ns", ctypes.c_int64),
              ("event_ns", ctypes.c_int64), ("fresh", ctypes.c_int32), ("pad", ctypes.c_int32)]


class _PresentStats(ctypes.Structure):
  _fields_ = [("commits", ctypes.c_uint64), ("failed_commits", ctypes.c_uint64),
              ("frames_copied", ctypes.c_uint64), ("frames_superseded", ctypes.c_uint64),
              ("camera_commits", ctypes.c_uint64), ("overlay_blank", ctypes.c_uint64),
              ("rows_copied", ctypes.c_uint64), ("bytes_copied", ctypes.c_uint64), ("last_errno", ctypes.c_int32),
              ("lease_failures", ctypes.c_int32), ("latest", ctypes.c_int32), ("displayed", ctypes.c_int32)]


class _RectF(ctypes.Structure):
  _fields_ = [("x", ctypes.c_double), ("y", ctypes.c_double), ("w", ctypes.c_double), ("h", ctypes.c_double)]


class _Transition(ctypes.Structure):
  _fields_ = [("from_rect", _RectF), ("to_rect", _RectF), ("alpha_from", ctypes.c_double),
              ("alpha_to", ctypes.c_double), ("alpha_p0", ctypes.c_double), ("alpha_p1", ctypes.c_double),
              ("start_ns", ctypes.c_int64), ("duration_ns", ctypes.c_int64), ("easing", ctypes.c_int32),
              ("dim_floor8", ctypes.c_int32)]


class _LayerState(ctypes.Structure):
  _fields_ = [("rect", _RectF), ("alpha", ctypes.c_double), ("progress", ctypes.c_double),
              ("visible", ctypes.c_int32), ("animating", ctypes.c_int32), ("done", ctypes.c_int32),
              ("ready_pending", ctypes.c_int32), ("shown", ctypes.c_int32), ("inflight", ctypes.c_int32),
              ("committed_visible", ctypes.c_int32), ("pad", ctypes.c_int32)]


EASE_LINEAR = 0
EASE_IN_OUT_CUBIC = 1
EASE_OUT_CUBIC = 2
PLANE_LAYERS_FLAG = "soft_ui_plane_layers"
FLIPLOG_FLAG = "soft_ui_fliplog"
FLIPLOG_FLAG_BATCH = 120


def fliplog_flag_batch() -> int:
  from iqpilot.system.hardware.dev_bench import dev_flag_allowed, read_dev_flag
  return FLIPLOG_FLAG_BATCH if dev_flag_allowed() and read_dev_flag(FLIPLOG_FLAG) is not None else 0
FLIP_BATCH = 16
TAG_HISTORY = 256


def plane_layers_requested() -> bool:
  if os.environ.get("IQ_SOFT_UI_PLANE_LAYERS", "0") not in ("0", "", "false"):
    return True
  from iqpilot.system.hardware.dev_bench import dev_flag_allowed, read_dev_flag
  return dev_flag_allowed() and read_dev_flag(PLANE_LAYERS_FLAG) is not None


def bind_layers(lib) -> bool:
  if not hasattr(lib, "iq_presenter_layers_bind"):
    return False
  P = ctypes.c_void_p
  lib.iq_presenter_layers_bind.argtypes = [P, ctypes.c_int, ctypes.POINTER(ctypes.c_uint32), ctypes.c_int,
                                           ctypes.c_int, ctypes.c_int, ctypes.c_int]
  lib.iq_presenter_layers_bind.restype = ctypes.c_int
  lib.iq_presenter_layers_ok.argtypes = [P]
  lib.iq_presenter_layers_ok.restype = ctypes.c_int
  lib.iq_presenter_set_period.argtypes = [P, ctypes.c_int64]
  lib.iq_presenter_now_ns.argtypes = [P]
  lib.iq_presenter_now_ns.restype = ctypes.c_int64
  lib.iq_presenter_layer_claim.argtypes = [P, ctypes.c_int]
  lib.iq_presenter_layer_claim.restype = ctypes.c_int
  lib.iq_presenter_layer_ready.argtypes = [P, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int]
  lib.iq_presenter_layer_set.argtypes = [P, ctypes.c_int, ctypes.POINTER(_RectF), ctypes.c_double, ctypes.c_int]
  lib.iq_presenter_layer_visible.argtypes = [P, ctypes.c_int, ctypes.c_int]
  lib.iq_presenter_layers_flush.argtypes = [P]
  lib.iq_presenter_layer_animate.argtypes = [P, ctypes.c_int, ctypes.POINTER(_Transition)]
  lib.iq_presenter_layer_state.argtypes = [P, ctypes.c_int, ctypes.POINTER(_LayerState)]
  lib.iq_ease.argtypes = [ctypes.c_int, ctypes.c_double]
  lib.iq_ease.restype = ctypes.c_double
  lib.iq_sizeof_transition.restype = ctypes.c_int
  lib.iq_sizeof_layer_state.restype = ctypes.c_int
  return (lib.iq_sizeof_transition() == ctypes.sizeof(_Transition)
          and lib.iq_sizeof_layer_state() == ctypes.sizeof(_LayerState))


def bind_presenter(lib) -> bool:
  P = ctypes.c_void_p
  if hasattr(lib, "iq_presenter_create_display"):
    lib.iq_presenter_create_display.argtypes = [ctypes.POINTER(_Display), ctypes.POINTER(_Scanout),
                                                ctypes.POINTER(ctypes.c_void_p), ctypes.c_int, ctypes.c_int,
                                                ctypes.c_int]
    lib.iq_presenter_create_display.restype = P
  lib.iq_presenter_destroy.argtypes = [P]
  lib.iq_presenter_start.argtypes = [P, ctypes.c_int, ctypes.c_uint64]
  lib.iq_presenter_stop.argtypes = [P]
  lib.iq_presenter_bootanim_begin.argtypes = [P, P, ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint64]
  lib.iq_presenter_bootanim_begin.restype = ctypes.c_int
  lib.iq_presenter_bootanim_end.argtypes = [P]
  lib.iq_presenter_bootanim_frame.argtypes = [P]
  lib.iq_presenter_bootanim_frame.restype = ctypes.c_int
  lib.iq_presenter_back.argtypes = [P]
  lib.iq_presenter_back.restype = P
  lib.iq_presenter_publish.argtypes = [P, ctypes.c_int, ctypes.c_int, ctypes.c_uint64]
  lib.iq_presenter_publish.restype = P
  lib.iq_presenter_publish_rects.argtypes = [P, ctypes.POINTER(ctypes.c_int32), ctypes.c_int, ctypes.c_uint64]
  lib.iq_presenter_publish_rects.restype = P
  lib.iq_presenter_set_camera.argtypes = [P, ctypes.c_uint32] + [ctypes.c_int] * 8
  lib.iq_presenter_camera_busy.argtypes = [P, ctypes.POINTER(ctypes.c_uint32), ctypes.c_int]
  lib.iq_presenter_camera_busy.restype = ctypes.c_int
  lib.iq_presenter_overlay_bind.argtypes = [P, ctypes.c_uint32, P, ctypes.c_uint32, P]
  lib.iq_presenter_overlay_publish.argtypes = [P, P, ctypes.c_int, ctypes.c_int]
  lib.iq_presenter_overlay_publish.restype = ctypes.c_int
  lib.iq_presenter_overlay_hide.argtypes = [P]
  lib.iq_presenter_take_flips.argtypes = [P, ctypes.POINTER(_FlipRecord), ctypes.c_int]
  lib.iq_presenter_take_flips.restype = ctypes.c_int
  lib.iq_presenter_stats.argtypes = [P, ctypes.POINTER(_PresentStats)]
  lib.iq_sizeof_present_stats.restype = ctypes.c_int
  return lib.iq_sizeof_present_stats() == ctypes.sizeof(_PresentStats)


BOOTANIM_ASSET = "/usr/iq/bootanim.bin"
BOOTANIM_T0 = "/run/bootanim.t0"
BOOTANIM_CORES = 0x0F


class NativePresenter:

  def __init__(self, lib, display, bufs, pitch: int, rows: int, shadows, synced: bool = False):
    self._lib = lib
    self._shadows = shadows
    self._by_addr = {ctypes.addressof(s): s for s in shadows}
    scan = (_Scanout * len(bufs))(*[_Scanout(b.pixels, b.fb_id) for b in bufs])
    ptrs = (ctypes.c_void_p * len(shadows))(*[ctypes.addressof(s) for s in shadows])
    self._h = lib.iq_presenter_create_display(ctypes.byref(display), scan, ptrs, pitch, rows, 1 if synced else 0)
    if not self._h:
      raise RuntimeError("native presenter failed")
    self._started = False
    self._records = (_FlipRecord * FLIP_BATCH)()
    self._busy = (ctypes.c_uint32 * 8)()

  @property
  def back(self):
    return self._by_addr[self._lib.iq_presenter_back(self._h)]

  def start(self, priority: int = 0, cpu_mask: int = 0) -> None:
    if not self._started:
      self._lib.iq_presenter_start(self._h, priority, cpu_mask)
      self._started = True

  def bootanim_begin(self, display, asset: str = BOOTANIM_ASSET, t0_path: str = BOOTANIM_T0,
                     cpu_mask: int = BOOTANIM_CORES) -> bool:
    return bool(self._lib.iq_presenter_bootanim_begin(self._h, ctypes.addressof(display), asset.encode(),
                                                      t0_path.encode(), cpu_mask))

  def bootanim_end(self) -> None:
    self._lib.iq_presenter_bootanim_end(self._h)

  def publish(self, rects, tag: int):
    flat = (ctypes.c_int32 * (4 * len(rects)))(*[int(v) for r in rects for v in r])
    return self._by_addr[self._lib.iq_presenter_publish_rects(self._h, flat, len(rects), tag)]

  def set_camera(self, fb: int, sx: int = 0, sy: int = 0, cw: int = 0, ch: int = 0,
                 dx: int = 0, dy: int = 0, dw: int = 0, dh: int = 0) -> None:
    self._lib.iq_presenter_set_camera(self._h, fb, sx, sy, cw, ch, dx, dy, dw, dh)

  def camera_busy(self) -> frozenset:
    n = self._lib.iq_presenter_camera_busy(self._h, self._busy, len(self._busy))
    return frozenset(self._busy[:n])

  def overlay_bind(self, fb0: int, px0: int, fb1: int, px1: int) -> None:
    self._lib.iq_presenter_overlay_bind(self._h, fb0, px0, fb1, px1)

  def overlay_publish(self, shadow: int, y0: int, y1: int) -> bool:
    return bool(self._lib.iq_presenter_overlay_publish(self._h, shadow, y0, y1))

  def overlay_hide(self) -> None:
    self._lib.iq_presenter_overlay_hide(self._h)

  def take_flips(self) -> list:
    n = self._lib.iq_presenter_take_flips(self._h, self._records, FLIP_BATCH)
    return [(r.tag, r.commit_ns * 1e-9, r.flip_ns * 1e-9, r.event_ns * 1e-9, r.fresh) for r in self._records[:n]]

  def stats(self) -> _PresentStats:
    out = _PresentStats()
    self._lib.iq_presenter_stats(self._h, ctypes.byref(out))
    return out

  def layers_bind(self, fbs, panel_w: int, panel_h: int, rot: bool, has_alpha: bool) -> bool:
    arr = (ctypes.c_uint32 * len(fbs))(*fbs)
    return self._lib.iq_presenter_layers_bind(self._h, len(fbs) // 2, arr, panel_w, panel_h,
                                              1 if rot else 0, 1 if has_alpha else 0) == 0

  def layers_ok(self) -> bool:
    return bool(self._lib.iq_presenter_layers_ok(self._h))

  def set_period(self, period_ns: int) -> None:
    self._lib.iq_presenter_set_period(self._h, int(period_ns))

  def now_ns(self) -> int:
    return self._lib.iq_presenter_now_ns(self._h)

  def layer_claim(self, layer: int) -> int:
    return self._lib.iq_presenter_layer_claim(self._h, layer)

  def layer_ready(self, layer: int, idx: int, content_w: int, content_h: int) -> None:
    self._lib.iq_presenter_layer_ready(self._h, layer, idx, content_w, content_h)

  def layer_set(self, layer: int, rect: tuple, alpha: float = 1.0, zpos: int | None = None) -> None:
    self._lib.iq_presenter_layer_set(self._h, layer, ctypes.byref(_RectF(*rect)), alpha,
                                     layer if zpos is None else zpos)

  def layer_visible(self, layer: int, visible: bool) -> None:
    self._lib.iq_presenter_layer_visible(self._h, layer, 1 if visible else 0)

  def layers_flush(self) -> None:
    self._lib.iq_presenter_layers_flush(self._h)

  def layer_animate(self, layer: int, from_rect: tuple, to_rect: tuple, duration_ns: int,
                    easing: int = EASE_IN_OUT_CUBIC, alpha: tuple = (1.0, 1.0, 0.0, 1.0),
                    dim_floor8: int = 0, start_ns: int = 0) -> None:
    t = _Transition(_RectF(*from_rect), _RectF(*to_rect), alpha[0], alpha[1], alpha[2], alpha[3],
                    int(start_ns), int(duration_ns), easing, dim_floor8)
    self._lib.iq_presenter_layer_animate(self._h, layer, ctypes.byref(t))

  def layer_state(self, layer: int) -> _LayerState:
    out = _LayerState()
    self._lib.iq_presenter_layer_state(self._h, layer, ctypes.byref(out))
    return out

  def close(self) -> None:
    if self._h:
      self._lib.iq_presenter_stop(self._h)
      self._lib.iq_presenter_destroy(self._h)
      self._h = None


class _DumbBuffer(ctypes.Structure):
  _fields_ = [("handle", ctypes.c_uint32), ("fb_id", ctypes.c_uint32), ("pitch", ctypes.c_uint32),
              ("size", ctypes.c_uint64), ("pixels", ctypes.c_void_p),
              ("width", ctypes.c_int), ("height", ctypes.c_int)]


def _build_present() -> Path:
  from iqpilot.system.ui.soft.canvas import BUILD_LOCK, PRESENT_INPUTS, PRESENT_LIB, PRESENT_SOURCES, _compile, _fresh, build_target, library_override
  out = library_override("IQ_PRESENT_LIB", PRESENT_LIB) or HERE / PRESENT_LIB
  sources = [HERE / s for s in PRESENT_SOURCES]
  with BUILD_LOCK:
    if _fresh(out, sources):
      return out
    target = build_target(out)
    return _compile(target, sources, [HERE / s for s in PRESENT_INPUTS])


def _verify_layout(lib, path: Path) -> None:
  if ctypes.sizeof(_Display) == lib.iq_sizeof_display():
    return
  from iqpilot.system.ui.soft.canvas import _invalidate
  _invalidate(path)
  sizes = f"IqDisplay is {lib.iq_sizeof_display()} bytes, the mirror here is {ctypes.sizeof(_Display)}"
  raise RuntimeError(f"{sizes}; {path.name} will be rebuilt on the next start")


class _OverlayPlane:
  stats = {"published": 0, "busy": 0, "hidden": 0}

  def __init__(self, ui: SoftUI):
    self._ui = ui
    self.rebind()
    self._shadow = (ctypes.c_uint8 * (self._pitch * ui.d.height))()
    self.canvas = Canvas(ctypes.addressof(self._shadow), ui.d.width, ui.d.height, self._pitch, rot=ui.rot)
    self._visible = False

  def rebind(self) -> None:
    ui = self._ui
    bufs = []
    for _ in range(2):
      b = _DumbBuffer()
      if ui._lib.iq_dumb_create(ui.d.fd, ctypes.byref(b), ui.d.width, ui.d.height) != 0:
        raise RuntimeError("overlay dumb buffer failed")
      bufs.append(b)
    if bufs[0].pitch != ui._pitch:
      raise RuntimeError("overlay pitch differs from the scanout pitch")
    self._bufs = bufs
    self._pitch = bufs[0].pitch
    ui._native.overlay_bind(bufs[0].fb_id, bufs[0].pixels, bufs[1].fb_id, bufs[1].pixels)

  def publish(self, rows: tuple[int, int] | None) -> bool:
    y0, y1 = rows if rows is not None else (0, self._ui._ph)
    if not self._ui._native.overlay_publish(ctypes.addressof(self._shadow), int(y0), int(y1)):
      _OverlayPlane.stats["busy"] += 1
      return False
    self._visible = True
    _OverlayPlane.stats["published"] += 1
    return True

  def hide(self) -> None:
    if self._visible:
      _OverlayPlane.stats["hidden"] += 1
    self._visible = False
    self._ui._native.overlay_hide()


BOOT_MARK_WINDOW_S = 120.0


def _boot_mark(tag: str) -> None:
  if time.monotonic() < BOOT_MARK_WINDOW_S:
    from iqpilot.common.boot_phase import mark
    mark(tag)


class SoftUI:
  _native = None
  plane_layers = None

  def __init__(self, drm_socket: str = "/tmp/drmfd.sock", node: str = "/dev/dri/card0"):
    self._lib_path = _build_present()
    self._lib = ctypes.CDLL(str(self._lib_path), use_errno=True)
    self._lib.iq_import_nv12.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                         ctypes.c_int, ctypes.c_int, ctypes.POINTER(ctypes.c_uint32)]
    self._lib.iq_display_lease_fd.argtypes = [ctypes.c_char_p]
    self._lib.iq_display_open.argtypes = [ctypes.POINTER(_Display), ctypes.c_int]
    self._lib.iq_dumb_create.argtypes = [ctypes.c_int, ctypes.POINTER(_DumbBuffer), ctypes.c_int, ctypes.c_int]
    self._lib.iq_display_commit.argtypes = [ctypes.POINTER(_Display)] + [ctypes.c_uint32] * 2 + [ctypes.c_int] * 8
    self._lib.iq_display_wait_flip.argtypes = [ctypes.POINTER(_Display)]
    self._lib.iq_dumb_nv12.argtypes = [ctypes.c_int, ctypes.POINTER(_DumbBuffer), ctypes.c_int, ctypes.c_int]
    self._lib.iq_camera_nv12.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p] + [ctypes.c_int] * 9
    self._lib.iq_rotate_nv12.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_void_p,
                                         ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                         ctypes.c_int]
    if hasattr(self._lib, "iq_rotate_nv12_window"):
      self._lib.iq_rotate_nv12_window.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_void_p,
                                                  ctypes.c_void_p] + [ctypes.c_int] * 8
    self._lib.iq_sizeof_display.restype = ctypes.c_int
    if hasattr(self._lib, "iq_display_set_color"):
      self._lib.iq_display_set_color.argtypes = [ctypes.POINTER(_Display), ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32]
      self._lib.iq_display_gamma_size.argtypes = [ctypes.POINTER(_Display)]
      self._lib.iq_display_gamma_size.restype = ctypes.c_uint32
    if hasattr(self._lib, "iq_overlay_setup"):
      self._lib.iq_overlay_setup.argtypes = [ctypes.POINTER(_Display)]
      self._lib.iq_overlay_setup.restype = ctypes.c_uint32
      self._lib.iq_overlay_show.argtypes = [ctypes.c_uint32]
    if hasattr(self._lib, "iq_layers_setup"):
      self._lib.iq_layers_setup.argtypes = [ctypes.POINTER(_Display), ctypes.c_int]
      self._lib.iq_layers_setup.restype = ctypes.c_int
      self._lib.iq_layers_has_alpha.restype = ctypes.c_int
    _verify_layout(self._lib, self._lib_path)

    self._drm_socket = drm_socket
    self._lease_failures = 0
    self._last_release = 0.0
    fd = self._lib.iq_display_lease_fd(drm_socket.encode())
    if fd < 0:
      fd = os.open(node, os.O_RDWR)
    _boot_mark("ui: display leased")
    self.d = _Display()
    if self._lib.iq_display_open(ctypes.byref(self.d), fd) != 0:
      raise RuntimeError("no display")
    self._color_cal = read_color_cal()
    self._apply_color_cal(self.d)
    _boot_mark("ui: display open")
    self.clock = FrameClock(1.0 / self.d.refresh if 30 <= self.d.refresh <= 240 else 1.0 / 60.0)
    self._fliplog_n = int(os.environ.get("IQ_SOFT_UI_FLIPLOG", "0") or 0) or fliplog_flag_batch()
    self._fliplog: list = []
    self.width, self.height = self.d.width, self.d.height

    self.rot = 1 if int(os.environ.get("IQ_UI_ROTATE", "1")) and self.height > self.width else 0
    self.half_turn = bool(self.rot) and panel_mounted_inverted()
    if self.half_turn:
      self.d.rotate = DRM_MODE_ROTATE_180

    self._bufs = []
    for _ in range(SCANOUT_BUFFERS):
      b = _DumbBuffer()
      if self._lib.iq_dumb_create(self.d.fd, ctypes.byref(b), self.width, self.height) != 0:
        raise RuntimeError("dumb buffer failed")
      self._bufs.append(b)
    self._pitch = self._bufs[0].pitch

    self._ph = self.height
    self._shadow = (ctypes.c_uint8 * (self._pitch * self.height))()
    self.canvas = Canvas(ctypes.addressof(self._shadow), self.width, self.height, self._pitch,
                         rot=self.rot)
    self.width, self.height = self.canvas.width, self.canvas.height
    if not (hasattr(self._lib, "iq_presenter_create_display") and bind_presenter(self._lib)):
      raise RuntimeError("the native presenter is missing from the present library")
    self._shadows = [self._shadow, (ctypes.c_uint8 * (self._pitch * self._ph))(),
                     (ctypes.c_uint8 * (self._pitch * self._ph))()]
    self._start_native(synced=False)
    _boot_mark("ui: scanout buffers")
    if self._native.bootanim_begin(self.d):
      _boot_mark("ui: boot animation continues")
    self.camera = None
    self.overlay = None
    if (os.environ.get("IQ_SOFT_UI_OVERLAY", "1") not in ("0", "", "false") and hasattr(self._lib, "iq_overlay_setup")
        and self._lib.iq_overlay_setup(ctypes.byref(self.d))):
      self.overlay = _OverlayPlane(self)
    if plane_layers_requested():
      from iqpilot.system.ui.soft.layers import PlaneLayers
      self.plane_layers = PlaneLayers.create(self)
    self.touch = TouchReader(width=self.width, height=self.height, swap_xy=bool(self.rot),
                             flip_x=self.half_turn, flip_y=bool(self.rot) and not self.half_turn)
    import signal
    signal.signal(signal.SIGWINCH, self._dump_shot)
    _boot_mark("ui: soft display ready")

  def prepare_camera(self, width: int = 1928, height: int = 1208) -> None:
    if self.camera is None:
      from iqpilot.system.ui.soft.camera import SoftCamera
      self.camera = SoftCamera(self)
    self.camera.prepare(width, height)

  def show_camera(self, frame, dst_logical: tuple[float, float, float, float]) -> bool:
    if self.camera is None:
      from iqpilot.system.ui.soft.camera import SoftCamera
      self.camera = SoftCamera(self)
    from iqpilot.system.ui.soft.rl_compat import bump_plane
    bump_plane()
    x, y, w, h = self.canvas._rect(*dst_logical)
    self.camera_hole = (int(x), int(y), int(w), int(h))
    return self.camera.submit(frame, (int(x), int(y), int(w), int(h)))

  copy_time = 0.0
  wait_time = 0.0
  camera_hole = None
  camera_live = False
  camera_retiring = False
  camera_marked_frame = -1000
  commits = 0
  failed_commits = 0
  last_errno = 0
  last_camera_fb = 0

  def _dump_shot(self, *_):
    try:
      with open("/tmp/soft_ui_shot.bin", "wb") as f:
        f.write(bytes(self._shadow))
      with open("/tmp/soft_ui_shot.meta", "w") as f:
        f.write(f"{self._pitch} {self._ph} {self.rot}\n")
      if self.overlay is not None:
        with open("/tmp/soft_ui_overlay.bin", "wb") as f:
          f.write(bytes(self.overlay._shadow))
      cam = self.camera
      with open("/tmp/soft_ui_camera", "w") as f:
        f.write(f"live={self.camera_live} marked_frame={self.camera_marked_frame} commits={SoftUI.commits} "
                f"failed={SoftUI.failed_commits} errno={SoftUI.last_errno} last_camera_fb={SoftUI.last_camera_fb} latest={cam.latest() if cam else None} "
                f"turn_ms={cam.turn_time * 1e3 if cam else 0:.1f} overlay={_OverlayPlane.stats}\n")
    except OSError:
      pass

  def _start_native(self, synced: bool) -> None:
    self._native = NativePresenter(self._lib, self.d, self._bufs, self._pitch, self._ph, self._shadows, synced)
    self._tags: dict = {}
    self._tag_seq = 0
    self._native_started = False

  def bootanim_end(self) -> None:
    self._native.bootanim_end()

  def _stop_native(self) -> None:
    self._native.close()

  def camera_busy(self) -> frozenset:
    return self._native.camera_busy()

  def _camera_args(self, retiring: bool, redraw: bool):
    holds_camera = self.camera_live or (retiring and not redraw)
    latest = self.camera.latest() if self.camera is not None and holds_camera else None
    camera_fb, cw, ch, (dx, dy, dw, dh) = latest if latest else (0, 0, 0, (0, 0, 0, 0))
    clipped = clip_plane(cw, ch, dx, dy, dw, dh, self.d.width, self.d.height) if camera_fb else None
    if clipped is None:
      return (0,) * 9
    return (camera_fb,) + clipped

  def camera_published(self) -> None:
    nat = self._native
    if nat is not None and self.camera_live and self.camera is not None:
      nat.set_camera(*self._camera_args(False, True))

  _first_flip_marked = False
  _boot_frame_done = False

  def _capture_boot_frame(self) -> None:
    self._boot_frame_done = True
    from iqpilot.system.ui.boot_frame import recorder
    rec = recorder()
    if rec is None:
      return
    from iqpilot.system.ui.lib.application import gui_app
    if not gui_app.big_ui():
      rec.active = False
      return
    rec.capture(bytes(self._shadow), (self.d.width, self._ph, self._pitch, self.rot, int(self.half_turn)))

  def _drain_native(self) -> None:
    nat = self._native
    for tag_id, commit_t, flip_t, event_t, fresh in nat.take_flips():
      if not self._first_flip_marked:
        self._first_flip_marked = True
        from iqpilot.common.boot_phase import mark_monotonic
        mark_monotonic("ui: first frame on screen", event_t)
      tag = self._tags.pop(tag_id, None) if tag_id else None
      self.clock.flipped(flip_t, bool(fresh), tag[0] if tag else None)
      if self._fliplog_n and tag is not None:
        self._fliplog.append((flip_t, fresh, commit_t) + tag + (event_t,))
        if len(self._fliplog) >= self._fliplog_n:
          self._dump_fliplog()
    st = nat.stats()
    SoftUI.commits, SoftUI.failed_commits, SoftUI.last_errno = st.commits, st.failed_commits, st.last_errno
    self._lease_failures = st.lease_failures

  def present(self, redraw: bool = True, dirty_rects=None, tag: tuple | None = None) -> None:
    import time as _time
    self._drain_native()
    if self._lease_failures >= 30 and _time.monotonic() - self._last_release > 2.0:
      self._release_display()
    nat = self._native
    if not self._native_started:
      from iqpilot.system.ui.soft.rl_compat import _present_placement
      cores, priority = _present_placement[0] or (set(), 0)
      nat.start(priority, sum(1 << c for c in cores))
      self._native_started = True
    retiring = self.camera_retiring and not self.camera_live
    camera = self._camera_args(retiring, redraw)
    nat.set_camera(*camera)
    SoftUI.copy_time = 0.0
    SoftUI.wait_time = 0.0
    if redraw:
      dirty = dirty_rects if dirty_rects is not None and not retiring else [(0, 0, self._pitch // 4, self._ph)]
      self._tag_seq += 1
      self._tags[self._tag_seq] = tag
      self._tags.pop(self._tag_seq - TAG_HISTORY, None)
      if not self._boot_frame_done:
        self._capture_boot_frame()
      back = nat.publish(dirty, self._tag_seq)
      ui_stats.add("present_frames")
      ui_stats.add("present_rect_bytes", sum((x1 - x0) * (y1 - y0) for x0, y0, x1, y1 in dirty) * 4)
      if back is not self._shadow:
        self._shadow = back
        self.canvas.rebind(ctypes.addressof(back))
      if retiring and self.camera is not None:
        self.camera.forget()
        self.camera_retiring = False
    SoftUI.last_camera_fb = camera[0]

  def _dump_fliplog(self) -> None:
    try:
      with open("/tmp/soft_ui_flips", "a") as f:
        for r in self._fliplog:
          f.write(" ".join("%.6f" % v if isinstance(v, float) else str(v) for v in r) + "\n")
    except OSError:
      pass
    del self._fliplog[:]

  def _apply_color_cal(self, d: _Display) -> None:
    if self._color_cal is None or not hasattr(self._lib, "iq_display_set_color"):
      return
    size = self._lib.iq_display_gamma_size(ctypes.byref(d))
    if size < 2:
      return
    ctm, lut = color_pipeline(*self._color_cal, lut_size=size)
    ctm_arr = (ctypes.c_uint64 * 9)(*ctm)
    lut = np.ascontiguousarray(lut)
    if self._lib.iq_display_set_color(ctypes.byref(d), ctypes.addressof(ctm_arr), lut.ctypes.data, len(lut)) != 0:
      print("soft ui: display takes no colour calibration here, left uncalibrated")

  def _release_display(self) -> None:
    self._last_release = time.monotonic()
    fd = self._lib.iq_display_lease_fd(self._drm_socket.encode())
    if fd < 0:
      return
    d = _Display()
    if self._lib.iq_display_open(ctypes.byref(d), fd) != 0:
      os.close(fd)
      return
    d.rotate = self.d.rotate
    self._apply_color_cal(d)
    bufs = []
    for _ in range(SCANOUT_BUFFERS):
      b = _DumbBuffer()
      if self._lib.iq_dumb_create(fd, ctypes.byref(b), d.width, d.height) != 0:
        os.close(fd)
        return
      bufs.append(b)
    if self.camera is not None:
      self.camera.close()
      self.camera = None
    old = self.d.fd
    self._stop_native()
    self.d, self._bufs = d, bufs
    pitch, ph = self._pitch, self._ph
    synced = all(b.pitch == pitch for b in bufs)
    if synced:
      for b in bufs:
        ctypes.memmove(b.pixels, ctypes.addressof(self._shadow), pitch * ph)
    for s in self._shadows:
      if s is not self._shadow:
        ctypes.memmove(s, self._shadow, ctypes.sizeof(s))
    self._shadows.remove(self._shadow)
    self._shadows.insert(0, self._shadow)
    self._start_native(synced)
    if self.overlay is not None:
      if hasattr(self._lib, "iq_overlay_setup") and self._lib.iq_overlay_setup(ctypes.byref(d)):
        self.overlay.rebind()
      else:
        self.overlay = None
    if self.plane_layers is not None and not self.plane_layers.rebind():
      self.plane_layers = None
    self._lease_failures = 0
    try:
      os.close(old)
    except OSError:
      pass

  def poll_touch(self):
    return self.touch.poll()

  def close(self):
    self._stop_native()
    if self.camera is not None:
      self.camera.close()
      self.camera = None
    self.touch.close()


def _demo(seconds: float = 10.0):
  from iqpilot.system.ui.soft.fonts import load_bmfont

  ui = SoftUI()
  font = load_bmfont(Path(__file__).resolve().parents[3] / "talos/assets/fonts/Inter-Medium.fnt")
  bg, card, accent, white = Color(24, 22, 20, 255), Color(64, 60, 56, 255), Color(60, 190, 240, 255), Color(245, 245, 245, 255)
  c = ui.canvas
  taps: list[tuple[int, int]] = []
  frames = 0
  start = time.perf_counter()
  while time.perf_counter() - start < seconds:
    t = ui.poll_touch()
    if t.just_pressed:
      taps.append((t.x, t.y))
    c.clear_background(bg)
    c.draw_rectangle_rounded(40, 60, ui.width - 80, 220, 28, card)
    c.draw_text(font.atlas, "IQ.Pilot", 80, 110, 96.0, white, font.base_size)
    c.draw_text(font.atlas, f"{frames} frames  {len(taps)} taps", 80, 210, 44.0, accent, font.base_size)
    for i, (tx, ty) in enumerate(taps[-12:]):
      c.draw_circle(tx, ty, 26.0 + i, accent)
    if t.pressed:
      c.draw_ring(t.x, t.y, 40.0, 54.0, white)
    ui.present()
    frames += 1
  elapsed = time.perf_counter() - start
  print(f"{frames} frames in {elapsed:.2f}s -> {frames/elapsed:.1f} fps, {len(taps)} taps")
  ui.close()


if __name__ == "__main__":
  import sys
  _demo(float(sys.argv[1]) if len(sys.argv) > 1 else 10.0)
