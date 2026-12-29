"""

Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms

"""
from __future__ import annotations

import ctypes
import functools
import os
import struct
import subprocess
import tempfile
import threading
from pathlib import Path

HERE = Path(__file__).resolve().parent
_LIB_NAME = "libiqraster.so"
RASTER_SOURCES = ("raster.c", "raster.h", "displaylist.c", "displaylist.h", "hud_ops.c", "hud_ops.h")
RASTER_INPUTS = ("raster.c", "displaylist.c", "hud_ops.c")
PRESENT_LIB = "libiqpresent.so"
PRESENT_SOURCES = ("present.c", "present.h", "presenter.c", "presenter.h", "raster.c", "raster.h", "bootanim.c", "bootanim.h")
PRESENT_INPUTS = ("present.c", "presenter.c", "raster.c", "bootanim.c")
BUILD_LOCK = threading.RLock()
DEVICE_MARKER = Path("/TICI")
IMAGE_LIBS = Path("/usr/iq/lib")


def on_device() -> bool:
  return DEVICE_MARKER.is_file()


def library_override(env: str, name: str) -> Path | None:
  value = os.environ.get(env)
  if not value or (on_device() and Path(value) != IMAGE_LIBS / name):
    return None
  return Path(value)


def build_target(out: Path) -> Path:
  if os.access(out.parent, os.W_OK):
    return out
  if on_device():
    raise RuntimeError(f"{out} is missing or out of date and its folder cannot be written")
  return Path(tempfile.gettempdir()) / out.name


class Color(ctypes.Structure):
  _fields_ = [("b", ctypes.c_uint8), ("g", ctypes.c_uint8), ("r", ctypes.c_uint8), ("a", ctypes.c_uint8)]


class _Surface(ctypes.Structure):
  _fields_ = [("pixels", ctypes.POINTER(ctypes.c_uint8)), ("width", ctypes.c_int), ("height", ctypes.c_int),
              ("stride", ctypes.c_int), ("clip_x0", ctypes.c_int), ("clip_y0", ctypes.c_int),
              ("clip_x1", ctypes.c_int), ("clip_y1", ctypes.c_int),
              ("dmg_x0", ctypes.c_int), ("dmg_y0", ctypes.c_int),
              ("dmg_x1", ctypes.c_int), ("dmg_y1", ctypes.c_int)]


class _Glyph(ctypes.Structure):
  _fields_ = [("codepoint", ctypes.c_int32), ("x", ctypes.c_int32), ("y", ctypes.c_int32),
              ("w", ctypes.c_int32), ("h", ctypes.c_int32), ("xoff", ctypes.c_int32),
              ("yoff", ctypes.c_int32), ("xadv", ctypes.c_int32)]


class _Bitmap(ctypes.Structure):
  _fields_ = [("pixels", ctypes.POINTER(ctypes.c_uint8)), ("width", ctypes.c_int),
              ("height", ctypes.c_int), ("stride", ctypes.c_int),
              ("row_any", ctypes.POINTER(ctypes.c_uint8)), ("all_opaque", ctypes.c_int)]


class DlIn(ctypes.Structure):
  _fields_ = [("rot", ctypes.c_int), ("pw", ctypes.c_int), ("ph", ctypes.c_int), ("blind", ctypes.c_int),
              ("epoch_same", ctypes.c_int), ("allow_plan", ctypes.c_int), ("hole_live", ctypes.c_int),
              ("hole", ctypes.c_int * 4), ("limit_valid", ctypes.c_int), ("limit", ctypes.c_int * 4),
              ("bg_valid", ctypes.c_int), ("last_valid", ctypes.c_int), ("bg", ctypes.c_double * 4),
              ("last", ctypes.c_double * 4), ("dirty", ctypes.c_void_p), ("ndirty", ctypes.c_int)]


class DlOut(ctypes.Structure):
  _fields_ = [("status", ctypes.c_int), ("why", ctypes.c_int), ("row0", ctypes.c_int), ("row1", ctypes.c_int),
              ("area_frac", ctypes.c_double), ("bg_valid", ctypes.c_int), ("last_valid", ctypes.c_int),
              ("bg", ctypes.c_double * 4), ("last", ctypes.c_double * 4), ("regions", ctypes.c_int),
              ("nrect", ctypes.c_int), ("rect", (ctypes.c_int * 4) * 8)]


def _fresh(lib: Path, sources: list[Path]) -> bool:
  if not lib.is_file() or lib.stat().st_size == 0:
    return False
  try:
    recorded = _digest_path(lib).read_text().split()
  except OSError:
    return False
  return recorded == [_sources_digest(sources), _file_digest(lib)]


def _invalidate(lib: Path) -> None:
  try:
    _digest_path(lib).unlink()
  except OSError:
    pass


def _digest_path(lib: Path) -> Path:
  return lib.with_name(lib.name + ".src")


def _file_digest(path: Path) -> str:
  import hashlib
  return hashlib.sha256(path.read_bytes()).hexdigest()


def _sources_digest(sources: list[Path]) -> str:
  import hashlib
  h = hashlib.sha256()
  for s in sources:
    h.update(s.name.encode())
    h.update(s.read_bytes() if s.is_file() else b"")
  return h.hexdigest()


def _private_tmp(target: Path) -> Path:
  return target.with_name(f".{target.name}.{os.getpid()}.{threading.get_ident()}.tmp")


def _compile(target: Path, sources: list[Path], inputs: list[Path]) -> Path:
  with BUILD_LOCK:
    digest = _sources_digest(sources)
    _invalidate(target)
    tmp = _private_tmp(target)
    try:
      subprocess.run(["cc", "-O2", "-shared", "-fPIC", "-o", str(tmp), *map(str, inputs), "-lm", "-lpthread"], check=True)
      os.replace(tmp, target)
    finally:
      tmp.unlink(missing_ok=True)
    side = _private_tmp(_digest_path(target))
    try:
      side.write_text(f"{digest} {_file_digest(target)}\n")
      os.replace(side, _digest_path(target))
    except OSError:
      side.unlink(missing_ok=True)
    return target


def _build() -> Path:
  out = library_override("IQ_RASTER_LIB", _LIB_NAME) or HERE / _LIB_NAME
  sources = [HERE / s for s in RASTER_SOURCES]
  with BUILD_LOCK:
    if _fresh(out, sources):
      return out
    target = build_target(out)
    return _compile(target, sources, [HERE / s for s in RASTER_INPUTS])


class Layer(ctypes.Structure):
  _fields_ = [("pixels", ctypes.c_void_p), ("stride", ctypes.c_int), ("width", ctypes.c_int),
              ("height", ctypes.c_int), ("x", ctypes.c_int), ("y", ctypes.c_int), ("alpha", ctypes.c_int)]


def compose_layers(dst_addr: int, dst_stride: int, width: int, height: int, layers: list[Layer],
                   rows: tuple[int, int] | None = None) -> None:
  arr = (Layer * len(layers))(*layers)
  y0, y1 = rows if rows is not None else (0, height)
  _bind().iq_compose(dst_addr, dst_stride, width, height, ctypes.addressof(arr), len(layers), y0, y1)


def record_shipped_libraries(directory: Path = HERE) -> None:
  for lib, sources in ((_LIB_NAME, RASTER_SOURCES), (PRESENT_LIB, PRESENT_SOURCES)):
    path = directory / lib
    if not path.is_file() or path.stat().st_size == 0:
      raise FileNotFoundError(f"{path} was not built")
    _digest_path(path).write_text(f"{_sources_digest([directory / s for s in sources])} {_file_digest(path)}\n")


@functools.cache
def _bind() -> ctypes.CDLL:
  lib = ctypes.CDLL(str(_build()))
  S = ctypes.POINTER(_Surface)
  F = ctypes.c_float
  lib.iq_surface_init.argtypes = [S, ctypes.POINTER(ctypes.c_uint8), ctypes.c_int, ctypes.c_int, ctypes.c_int]
  lib.iq_clip_set.argtypes = [S, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int]
  lib.iq_clip_reset.argtypes = [S]
  lib.iq_compose.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                             ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int]
  lib.iq_set_measure.argtypes = [ctypes.c_int]
  lib.iq_fill.argtypes = [S, Color]
  lib.iq_fill_rect.argtypes = [S, F, F, F, F, Color]
  lib.iq_clear_rect.argtypes = [S, F, F, F, F]
  lib.iq_row_coverage.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int,
                                  ctypes.c_int, ctypes.c_void_p]
  lib.iq_row_coverage.restype = ctypes.c_int
  lib.iq_fill_round_rect.argtypes = [S, F, F, F, F, F, Color]
  lib.iq_stroke_round_rect.argtypes = [S, F, F, F, F, F, F, Color]
  lib.iq_fill_circle.argtypes = [S, F, F, F, Color]
  lib.iq_fill_ellipse.argtypes = [S, F, F, F, F, Color]
  lib.iq_stroke_ring.argtypes = [S, F, F, F, F, Color]
  lib.iq_fill_rect_gradient_v.argtypes = [S, F, F, F, F, Color, Color]
  lib.iq_fill_rect_gradient_h.argtypes = [S, F, F, F, F, Color, Color]
  lib.iq_multiply_rect_gradient.argtypes = [S, F, F, F, F, Color, Color, ctypes.c_int]
  lib.iq_draw_line.argtypes = [S, F, F, F, F, F, Color]
  lib.iq_blit_glyph.argtypes = [S, ctypes.POINTER(_Bitmap), ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                ctypes.c_int, F, F, F, Color]
  lib.iq_blit_bitmap.argtypes = [S, ctypes.POINTER(_Bitmap), F, F, F, F, ctypes.c_uint8]
  lib.iq_fill_triangle_strip.argtypes = [S, ctypes.POINTER(F), ctypes.c_int, ctypes.POINTER(F),
                                         ctypes.POINTER(Color), ctypes.c_int, F, F, F, F]
  lib.iq_fill_triangle_fan.argtypes = [S, ctypes.POINTER(F), ctypes.c_int, ctypes.POINTER(F),
                                       ctypes.POINTER(Color), ctypes.c_int, F, F, F, F]
  lib.iq_draw_text.argtypes = [S, ctypes.POINTER(_Bitmap), ctypes.POINTER(_Glyph), ctypes.c_int,
                               ctypes.POINTER(ctypes.c_int32), ctypes.c_int, F, F, F, F, Color, ctypes.c_int]
  lib.iq_blit_bitmap_rot.argtypes = [S, ctypes.POINTER(_Bitmap), F, F, F, F, ctypes.c_uint8, ctypes.c_int]
  lib.iq_blit_glyph_rot.argtypes = [S, ctypes.POINTER(_Bitmap), ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                    ctypes.c_int, F, F, F, Color, ctypes.c_int]
  lib.iq_draw_text_rot.argtypes = [S, ctypes.POINTER(_Bitmap), ctypes.POINTER(_Glyph), ctypes.c_int,
                                   ctypes.POINTER(ctypes.c_int32), ctypes.c_int, F, F, F, F, Color,
                                   ctypes.c_int, ctypes.c_int]
  lib.iq_rotate90_into.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_int,
                                   ctypes.c_int, ctypes.c_int, ctypes.c_int]
  if hasattr(lib, "iq_turn_into"):
    lib.iq_turn_into.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_void_p, ctypes.c_int,
                                 ctypes.c_int, ctypes.c_int, F, F, F, F]
  lib.iq_transpose8.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_int,
                                ctypes.c_int, ctypes.c_int]
  lib.iq_fill_except.argtypes = [S, Color, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int]
  lib.iq_fill_except_in.argtypes = [S, Color] + [ctypes.c_int] * 8
  lib.iq_damage_reset.argtypes = [S]
  lib.iq_damage_get.argtypes = [S, ctypes.POINTER(ctypes.c_int)]
  lib.iq_draw_text_rot.restype = F
  lib.iq_draw_text.restype = F
  if hasattr(lib, "iq_dl_new"):
    lib.iq_dl_new.argtypes = [ctypes.c_size_t]
    lib.iq_dl_new.restype = ctypes.c_void_p
    lib.iq_dl_free.argtypes = [ctypes.c_void_p]
    lib.iq_dl_buffer.argtypes = [ctypes.c_void_p]
    lib.iq_dl_buffer.restype = ctypes.c_void_p
    lib.iq_dl_capacity.argtypes = [ctypes.c_void_p]
    lib.iq_dl_capacity.restype = ctypes.c_size_t
    lib.iq_dl_reserve.argtypes = [ctypes.c_void_p, ctypes.c_size_t]
    lib.iq_dl_invalidate.argtypes = [ctypes.c_void_p]
    lib.iq_dl_end.argtypes = [ctypes.c_void_p, S, ctypes.c_size_t, ctypes.c_int,
                              ctypes.POINTER(DlIn), ctypes.POINTER(DlOut)]
    lib.iq_dl_end.restype = ctypes.c_int
    lib.iq_dl_rects.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int]
    lib.iq_dl_rects.restype = ctypes.c_int
    lib.iq_ops_exec.argtypes = [S, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_int]
    lib.iq_ops_exec.restype = ctypes.c_int
  return lib


_FLOAT_P = ctypes.POINTER(ctypes.c_float)
_U8_P = ctypes.POINTER(ctypes.c_uint8)


def float_ptr(arr):
  return ctypes.cast(arr.ctypes.data, _FLOAT_P)


def u8_ptr(buf):
  return ctypes.cast(ctypes.addressof(buf), _U8_P)


def _row_coverage(buf, width: int, height: int, stride: int):
  try:
    rows = (ctypes.c_uint8 * height)()
    opaque = _bind().iq_row_coverage(ctypes.byref(buf) if not isinstance(buf, int) else buf,
                                     width, height, stride, rows)
    return rows, int(opaque)
  except Exception:
    return None, 0


def _rotate_rgba(pixels: bytes, width: int, height: int, stride: int):
  try:
    lib = _bind()
    out = (ctypes.c_uint8 * (height * 4 * width))()
    src = (ctypes.c_uint8 * (stride * height)).from_buffer_copy(pixels[:stride * height])
    lib.iq_rotate90_into(ctypes.addressof(out), height * 4, ctypes.addressof(src), stride,
                         width, height, 1)
    return bytes(out), height, width
  except Exception:
    out = bytearray(width * height * 4)
    mv = memoryview(pixels)
    for y in range(height):
      row = mv[y * stride:y * stride + width * 4]
      base = (height - 1 - y) * 4
      for x in range(width):
        o = (x * height) * 4 + base
        out[o:o + 4] = row[x * 4:x * 4 + 4]
    return bytes(out), height, width


class Texture:

  def __init__(self, pixels: bytes, width: int, height: int, stride: int | None = None, rot: int = 0):
    self.rot = 1 if rot else 0
    self.width = width
    self.height = height
    src_stride = stride or width * 4
    if rot:
      bw, bh = height, width
      stride = bw * 4
      self._buf = (ctypes.c_uint8 * (stride * bh))()
      try:
        src = (ctypes.c_uint8 * (src_stride * height)).from_buffer_copy(pixels[:src_stride * height])
        _bind().iq_rotate90_into(self._buf, stride, src, src_stride, width, height, 1)
      except Exception:
        pixels, bw, bh = _rotate_rgba(pixels, width, height, src_stride)
        stride = bw * 4
        self._buf = (ctypes.c_uint8 * len(pixels)).from_buffer_copy(pixels)
    else:
      bw, bh = width, height
      stride = src_stride
      self._buf = (ctypes.c_uint8 * len(pixels)).from_buffer_copy(pixels)
    self.buf_width, self.buf_height = bw, bh
    self._rows, opaque = _row_coverage(self._buf, bw, bh, stride)
    self.bitmap = _Bitmap(self._buf, bw, bh, stride,
                          u8_ptr(self._rows) if self._rows else None,
                          opaque)
    self.id = id(self)


_ATLAS_LOCK = threading.Lock()


class GlyphAtlas:

  def __init__(self, coverage: bytes, width: int, height: int, glyphs: dict[int, tuple[int, int, int, int, int, int, int]]):
    self._coverage = coverage
    self._width, self._height = width, height
    self._buf = None
    self._buf_t = None
    self._bitmap = None
    self._bitmap_t = None
    self.glyphs = glyphs
    ordered = sorted(glyphs.items())
    self.table = (_Glyph * len(ordered))(*[_Glyph(cp, *g) for cp, g in ordered])
    self.count = len(ordered)

  @property
  def bitmap(self) -> _Bitmap:
    with _ATLAS_LOCK:
      return self._upright()

  @property
  def bitmap_t(self) -> _Bitmap:
    with _ATLAS_LOCK:
      return self._turned()

  def _upright(self) -> _Bitmap:
    if self._bitmap is None:
      if self._buf_t is not None:
        self._buf = (ctypes.c_uint8 * len(self._buf_t))()
        _bind().iq_transpose8(self._buf, self._width, self._buf_t, self._height, self._height, self._width)
      else:
        self._buf = (ctypes.c_uint8 * len(self._coverage)).from_buffer_copy(self._coverage)
      self._bitmap = _Bitmap(self._buf, self._width, self._height, self._width)
      self._release_coverage()
    return self._bitmap

  def _turned(self) -> _Bitmap:
    if self._bitmap_t is None:
      if self._buf is not None:
        self._buf_t = (ctypes.c_uint8 * len(self._buf))()
        _bind().iq_transpose8(self._buf_t, self._height, self._buf, self._width, self._width, self._height)
      else:
        self._buf_t = (ctypes.c_uint8 * len(self._coverage))()
        _bind().iq_transpose8(self._buf_t, self._height, self._coverage, self._width, self._width, self._height)
      self._bitmap_t = _Bitmap(self._buf_t, self._height, self._width, self._height)
      self._release_coverage()
    return self._bitmap_t

  def _release_coverage(self) -> None:
    self._coverage = None


class Canvas:
  def __init__(self, pixels, width: int, height: int, stride: int, rot: int = 0):
    self._lib = _bind()
    self._s = _Surface()
    self._owner = None if isinstance(pixels, int) else pixels
    if isinstance(pixels, int):
      buf = ctypes.cast(pixels, ctypes.POINTER(ctypes.c_uint8))
    else:
      buf = ctypes.cast(ctypes.addressof(ctypes.c_char.from_buffer(pixels)), ctypes.POINTER(ctypes.c_uint8))
    self._lib.iq_surface_init(ctypes.byref(self._s), buf, width, height, stride)
    self.rot = 1 if rot else 0
    self.width = height if self.rot else width
    self.height = width if self.rot else height
    self._pw, self._ph = width, height
    self._clip_stack: list[tuple[int, int, int, int]] = []
    self._base_clip: tuple[int, int, int, int] | None = None

  def rebind(self, pixels: int) -> None:
    self._s.pixels = ctypes.cast(pixels, ctypes.POINTER(ctypes.c_uint8))

  def _pt(self, x, y):
    return (self._pw - y, x) if self.rot else (x, y)

  def _rect(self, x, y, w, h):
    return (self._pw - y - h, x, h, w) if self.rot else (x, y, w, h)

  def reset_clip(self):
    del self._clip_stack[:]
    self._lib.iq_clip_reset(ctypes.byref(self._s))
    if self._base_clip is not None:
      self.intersect_clip(self._base_clip)

  def set_base_clip(self, rect: tuple[int, int, int, int] | None) -> None:
    self._base_clip = rect
    self.reset_clip()

  def begin_scissor_mode(self, x, y, w, h):
    x, y, w, h = self._rect(x, y, w, h)
    self._clip_stack.append((self._s.clip_x0, self._s.clip_y0, self._s.clip_x1, self._s.clip_y1))
    x0, y0 = max(int(x), self._s.clip_x0), max(int(y), self._s.clip_y0)
    x1, y1 = min(int(x) + int(w), self._s.clip_x1), min(int(y) + int(h), self._s.clip_y1)
    self._lib.iq_clip_set(ctypes.byref(self._s), x0, y0, max(0, x1 - x0), max(0, y1 - y0))

  def end_scissor_mode(self):
    if self._clip_stack:
      x0, y0, x1, y1 = self._clip_stack.pop()
      self._lib.iq_clip_set(ctypes.byref(self._s), x0, y0, x1 - x0, y1 - y0)
    else:
      self.reset_clip()

  def clear_background(self, c: Color, hole: tuple[int, int, int, int] | None = None,
                       limit: tuple[int, int, int, int] | None = None):
    if hole is not None:
      lim = (limit[0], limit[1], limit[2] - limit[0], limit[3] - limit[1]) if limit else (0, 0, -1, -1)
      self._lib.iq_fill_except_in(ctypes.byref(self._s), c, *hole, *lim)
      return
    self._lib.iq_fill(ctypes.byref(self._s), c)

  def damage(self) -> tuple[int, int, int, int] | None:
    out = (ctypes.c_int * 4)()
    self._lib.iq_damage_get(ctypes.byref(self._s), out)
    if out[2] <= out[0] or out[3] <= out[1]:
      return None
    return (out[0], out[1], out[2], out[3])

  def reset_damage(self) -> None:
    self._lib.iq_damage_reset(ctypes.byref(self._s))

  def set_damage(self, rect: tuple[int, int, int, int] | None) -> None:
    if rect is None:
      self.reset_damage()
    else:
      self._s.dmg_x0, self._s.dmg_y0, self._s.dmg_x1, self._s.dmg_y1 = rect

  def set_measure(self, on: bool) -> None:
    self._lib.iq_set_measure(1 if on else 0)

  def intersect_clip(self, rect: tuple[int, int, int, int]) -> None:
    s = self._s
    s.clip_x0, s.clip_y0 = max(s.clip_x0, rect[0]), max(s.clip_y0, rect[1])
    s.clip_x1, s.clip_y1 = min(s.clip_x1, rect[2]), min(s.clip_y1, rect[3])

  def clear_rect_px(self, x0: int, y0: int, x1: int, y1: int) -> None:
    self._lib.iq_clear_rect(ctypes.byref(self._s), float(x0), float(y0),
                            float(x1 - x0), float(y1 - y0))

  def clear_rect(self, x, y, w, h):
    x, y, w, h = self._rect(x, y, w, h)
    self._lib.iq_clear_rect(ctypes.byref(self._s), x, y, w, h)

  def draw_rectangle(self, x, y, w, h, c: Color):
    x, y, w, h = self._rect(x, y, w, h)
    self._lib.iq_fill_rect(ctypes.byref(self._s), x, y, w, h, c)

  def draw_rectangle_rounded(self, x, y, w, h, radius, c: Color):
    x, y, w, h = self._rect(x, y, w, h)
    self._lib.iq_fill_round_rect(ctypes.byref(self._s), x, y, w, h, radius, c)

  def draw_rectangle_rounded_lines(self, x, y, w, h, radius, thick, c: Color):
    x, y, w, h = self._rect(x, y, w, h)
    self._lib.iq_stroke_round_rect(ctypes.byref(self._s), x, y, w, h, radius, thick, c)

  def draw_circle(self, cx, cy, radius, c: Color):
    cx, cy = self._pt(cx, cy)
    self._lib.iq_fill_circle(ctypes.byref(self._s), cx, cy, radius, c)

  def draw_ellipse(self, cx, cy, rx, ry, c: Color):
    cx, cy = self._pt(cx, cy)
    if self.rot:
      rx, ry = ry, rx
    self._lib.iq_fill_ellipse(ctypes.byref(self._s), cx, cy, rx, ry, c)

  def draw_ring(self, cx, cy, inner, outer, c: Color):
    cx, cy = self._pt(cx, cy)
    self._lib.iq_stroke_ring(ctypes.byref(self._s), cx, cy, inner, outer, c)

  def draw_rectangle_gradient_v(self, x, y, w, h, top: Color, bottom: Color):
    if self.rot:
      x, y, w, h = self._rect(x, y, w, h)
      return self._lib.iq_fill_rect_gradient_h(ctypes.byref(self._s), x, y, w, h, bottom, top)
    self._lib.iq_fill_rect_gradient_v(ctypes.byref(self._s), x, y, w, h, top, bottom)

  def draw_rectangle_gradient_h(self, x, y, w, h, left: Color, right: Color):
    if self.rot:
      x, y, w, h = self._rect(x, y, w, h)
      return self._lib.iq_fill_rect_gradient_v(ctypes.byref(self._s), x, y, w, h, left, right)
    self._lib.iq_fill_rect_gradient_h(ctypes.byref(self._s), x, y, w, h, left, right)

  def multiply_rectangle_gradient_h(self, x, y, w, h, left: Color, right: Color):
    if self.rot:
      x, y, w, h = self._rect(x, y, w, h)
      return self._lib.iq_multiply_rect_gradient(ctypes.byref(self._s), x, y, w, h, left, right, 1)
    self._lib.iq_multiply_rect_gradient(ctypes.byref(self._s), x, y, w, h, left, right, 0)

  def draw_line(self, x0, y0, x1, y1, thick, c: Color):
    x0, y0 = self._pt(x0, y0)
    x1, y1 = self._pt(x1, y1)
    self._lib.iq_draw_line(ctypes.byref(self._s), x0, y0, x1, y1, thick, c)

  def draw_texture(self, tex: Texture, x, y, w=None, h=None, alpha=255):
    w = tex.width if w is None else w
    h = tex.height if h is None else h
    x, y, w, h = self._rect(x, y, w, h)
    bw = getattr(tex, "buf_width", tex.width)
    bh = getattr(tex, "buf_height", tex.height)
    if int(round(w)) == bw and int(round(h)) == bh:
      x, y, w, h = float(round(x)), float(round(y)), float(bw), float(bh)
    self._lib.iq_blit_bitmap(ctypes.byref(self._s), ctypes.byref(tex.bitmap), x, y, w, h, alpha)

  def draw_triangle_strip_xy(self, xy, n: int, stops: list[float], colors: list[Color],
                             gradient: tuple[float, float, float, float]):
    if n < 3:
      return
    ns = len(stops)
    st = (ctypes.c_float * ns)(*stops)
    cols = (Color * ns)(*colors)
    self._lib.iq_fill_triangle_strip(ctypes.byref(self._s), xy, n, st, cols, ns, *gradient)

  def draw_triangle_fan_xy(self, xy, n: int, stops: list[float], colors: list[Color],
                           gradient: tuple[float, float, float, float]):
    if n < 3:
      return
    ns = len(stops)
    st = (ctypes.c_float * ns)(*stops)
    cols = (Color * ns)(*colors)
    self._lib.iq_fill_triangle_fan(ctypes.byref(self._s), xy, n, st, cols, ns, *gradient)

  def draw_triangle_strip(self, points: list[tuple[float, float]], stops: list[float],
                          colors: list[Color], gradient: tuple[float, float, float, float]):
    n = len(points)
    if self.rot:
      points = [self._pt(px, py) for px, py in points]
      gradient = (*self._pt(gradient[0], gradient[1]), *self._pt(gradient[2], gradient[3]))
    xy = (ctypes.c_float * (n * 2))(*[v for p in points for v in p])
    ns = len(stops)
    st = (ctypes.c_float * ns)(*stops)
    cols = (Color * ns)(*colors)
    self._lib.iq_fill_triangle_strip(ctypes.byref(self._s), xy, n, st, cols, ns, *gradient)

  def draw_text(self, atlas: GlyphAtlas, text: str, x: float, y: float, size: float, c: Color,
                base_size: float, spacing: float = 0.0) -> float:
    scale = size / base_size if base_size else 1.0
    cps = (ctypes.c_int32 * len(text))(*[ord(ch) for ch in text])
    if self.rot:
      px, py = self._pt(x, y)
      return self._lib.iq_draw_text_rot(ctypes.byref(self._s), ctypes.byref(atlas.bitmap_t),
                                        atlas.table, atlas.count, cps, len(text), px, py, scale,
                                        spacing, c, 0, 1)
    return self._lib.iq_draw_text(ctypes.byref(self._s), ctypes.byref(atlas.bitmap), atlas.table,
                                  atlas.count, cps, len(text), x, y, scale, spacing, c, 0)

  @staticmethod
  def measure_text(atlas: GlyphAtlas, text: str, size: float, base_size: float, spacing: float = 0.0) -> float:
    scale = size / base_size if base_size else 1.0
    return sum(atlas.glyphs[ord(ch)][6] * scale + spacing for ch in text if ord(ch) in atlas.glyphs)


DL_CAPACITY = 1 << 20
_DL_IN = struct.Struct("<18i8dQi4x")
_ZERO4 = (0, 0, 0, 0)
_ZERO4F = (0.0, 0.0, 0.0, 0.0)
DL_QUIET, DL_FULL, DL_PARTIAL, DL_BAD = 0, 1, 2, -1
DL_WHY = (None, "no previous frame", "transition", "call count", "call order", "background",
          "content epoch", "area", "plan off")


class AtlasRef(ctypes.Structure):
  _fields_ = [("bitmap", ctypes.c_void_p), ("glyphs", ctypes.c_void_p), ("count", ctypes.c_int)]


def atlas_ref(atlas: GlyphAtlas, rot: int) -> int:
  refs = atlas.__dict__.setdefault("_dl_refs", {})
  ref = refs.get(rot)
  if ref is None:
    bitmap = atlas.bitmap_t if rot else atlas.bitmap
    ref = AtlasRef(ctypes.addressof(bitmap), ctypes.addressof(atlas.table), atlas.count)
    refs[rot] = ref = (ref, ctypes.addressof(ref))
  return ref[1]


class DisplayList:

  def __init__(self, canvas: Canvas):
    self._lib = _bind()
    if not hasattr(self._lib, "iq_dl_new"):
      raise RuntimeError("the rasteriser library has no display list")
    self.canvas = canvas
    self._h = self._lib.iq_dl_new(DL_CAPACITY)
    if not self._h:
      raise MemoryError("display list")
    self._in = DlIn()
    self._out = DlOut()
    self._inb = (ctypes.c_uint8 * ctypes.sizeof(DlIn)).from_buffer(self._in)
    self._in_ref = ctypes.byref(self._in)
    self._s_ref = ctypes.byref(canvas._s)
    self._out_ref = ctypes.byref(self._out)
    assert _DL_IN.size == ctypes.sizeof(DlIn)
    self.mv = memoryview(bytearray(0))
    self.refresh()

  def __del__(self):
    h, self._h = getattr(self, "_h", None), None
    if h:
      self._lib.iq_dl_free(h)

  def refresh(self) -> None:
    ptr = self._lib.iq_dl_buffer(self._h)
    cap = self._lib.iq_dl_capacity(self._h)
    self._arr = (ctypes.c_uint8 * cap).from_address(ptr)
    self.mv = memoryview(self._arr).cast("B")
    self.limit = cap - 4096

  def reserve(self, size: int) -> bool:
    if self._lib.iq_dl_reserve(self._h, size) != 0:
      return False
    self.refresh()
    return True

  def invalidate(self) -> None:
    self._lib.iq_dl_invalidate(self._h)

  def rects(self, capacity: int = 4096):
    out = (ctypes.c_int * (capacity * 5))()
    n = self._lib.iq_dl_rects(self._h, out, capacity)
    if n < 0:
      return None
    return [tuple(out[i * 5:i * 5 + 4]) if out[i * 5 + 4] else None for i in range(min(n, capacity))]

  def end(self, size: int, count: int, *, blind: bool, epoch_same: bool, allow_plan: bool, hole, limit,
          bg, last, dirty) -> DlOut:
    c = self.canvas
    ids = None
    addr = 0
    if dirty:
      ids = (ctypes.c_uint64 * len(dirty))(*dirty)
      addr = ctypes.addressof(ids)
    _DL_IN.pack_into(self._inb, 0, c.rot, c._pw, c._ph, blind, epoch_same, allow_plan,
                     hole is not None, *(hole or _ZERO4), limit is not None, *(limit or _ZERO4),
                     bg is not None, last is not None, *(bg or _ZERO4F), *(last or _ZERO4F), addr, len(dirty))
    out = self._out
    status = self._lib.iq_dl_end(self._h, self._s_ref, size, count, self._in_ref, self._out_ref)
    if status != DL_QUIET:
      self.refresh()
    if status == DL_BAD:
      self.invalidate()
    return out
