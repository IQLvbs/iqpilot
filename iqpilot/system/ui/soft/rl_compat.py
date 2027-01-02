"""
Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms

The raylib calls the UI makes, answered by the CPU rasterizer instead of the GPU. Widgets import
this in place of raylib_nb, so moving off the GPU does not mean rewriting every call site.

Three kinds of call arrive here. Drawing and text go to the rasterizer. Input, timing and window
state come from the display and touch node the soft app owns. The rest are GPU concepts with no
meaning on this path -- shaders, render batches, mipmaps -- and are accepted and ignored so the
call sites keep working; the camera never travels through here either way, it goes onto its own
plane from its dmabuf.
"""
from __future__ import annotations

import collections
import ctypes
import math
import os
import struct
import sys
import threading
import time
import weakref

_np = None


def _numpy():
  global _np
  if _np is None:
    import numpy
    _np = numpy
  return _np


from dataclasses import dataclass, field

from iqpilot.system.ui.soft import ui_stats
from iqpilot.system.ui.soft.canvas import Canvas, Color as _Color, GlyphAtlas, Texture, _Bitmap, float_ptr, u8_ptr


def Color(r: int, g: int, b: int, a: int = 255) -> _Color:  # noqa: N802 - raylib's spelling
  return _Color(int(b) & 0xFF, int(g) & 0xFF, int(r) & 0xFF, int(a) & 0xFF)


@dataclass(eq=False)
class Vector2:
  x: float = 0.0
  y: float = 0.0


@dataclass(eq=False)
class Vector3:
  x: float = 0.0
  y: float = 0.0
  z: float = 0.0


@dataclass(eq=False)
class Rectangle:
  x: float = 0.0
  y: float = 0.0
  width: float = 0.0
  height: float = 0.0


class Font:

  def __init__(self, atlas: GlyphAtlas | None = None, base_size: float = 0.0,
               line_height: float = 0.0, texture=None):
    self._atlas = atlas
    self.base_size = base_size
    self.line_height = line_height
    self.texture = texture if texture is not None else Texture(b"\x00\x00\x00\x00", 1, 1)
    self.baseSize = int(base_size)
    self.glyphCount = 0
    self.glyphPadding = 0
    self.recs = None
    self.glyphs = None

  @property
  def atlas(self) -> GlyphAtlas:
    if self._atlas is None:
      self._atlas = self._build_atlas()
    return self._atlas

  def _build_atlas(self) -> GlyphAtlas:
    tex = self.texture
    if tex is None or not self.recs or not self.glyphs:
      raise RuntimeError("font has neither an atlas nor the recs, glyphs and texture to build one")
    aw = getattr(tex, "buf_width", tex.width)
    ah = getattr(tex, "buf_height", tex.height)
    raw = bytes(bytearray(tex._buf)[:aw * ah * 4])
    coverage = raw[3::4]
    if getattr(tex, "rot", 0):
      from PIL import Image as _PILImage
      cov = _PILImage.frombuffer("L", (aw, ah), coverage, "raw", "L", 0, 1).transpose(_PILImage.ROTATE_90)
      aw, ah = cov.size
      coverage = cov.tobytes()
    table = {}
    for rec, g in zip(self.recs, self.glyphs):
      table[int(g.value)] = (int(rec.x), int(rec.y), int(rec.width), int(rec.height),
                             int(g.offsetX), int(g.offsetY), int(g.advanceX))
    if not self.base_size:
      self.base_size = float(self.baseSize)
    if not self.line_height:
      self.line_height = float(self.baseSize)
    return GlyphAtlas(coverage, aw, ah, table)


@dataclass(eq=False, init=False)
class Image:
  pixels: bytes = b""
  width: int = 0
  height: int = 0
  mipmaps: int = 1
  format: int = 7

  def __init__(self, pixels=b"", width=0, height=0, mipmaps=1, format=7, *, data=None):
    payload = pixels if data is None else data
    self.pixels = None if payload is None else bytes(payload)
    self.width, self.height, self.mipmaps, self.format = width, height, mipmaps, format

  def to_bytes(self, size: int) -> bytes:
    if size < 0 or size > len(self.pixels or b""):
      raise ValueError("requested byte count exceeds image size")
    return (self.pixels or b"")[:size]

  @property
  def data(self) -> bytes:
    return self.pixels

  @data.setter
  def data(self, value: bytes):
    self.pixels = value


@dataclass(eq=False)
class Shader:
  id: int = 0
  locs: dict = field(default_factory=dict)


@dataclass(eq=False)
class RenderTexture:
  texture: Texture
  canvas: Canvas
  width: int
  height: int

  @property
  def id(self) -> int:
    return id(self)


@dataclass(eq=False)
class Matrix:
  m: tuple = (1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0)


class _Enum:
  @classmethod
  def _members(cls):
    return {k: v for k, v in vars(cls).items() if k.isupper()}


class MouseButton(_Enum):
  MOUSE_BUTTON_LEFT = 0
  MOUSE_BUTTON_RIGHT = 1
  MOUSE_BUTTON_MIDDLE = 2


class KeyboardKey(_Enum):
  KEY_NULL = 0
  KEY_BACKSPACE = 259
  KEY_DELETE = 261
  KEY_RIGHT = 262
  KEY_LEFT = 263
  KEY_DOWN = 264
  KEY_UP = 265
  KEY_HOME = 268
  KEY_END = 269
  KEY_ENTER = 257
  KEY_TAB = 258
  KEY_ESCAPE = 256
  KEY_SPACE = 32


class ConfigFlags(_Enum):
  FLAG_VSYNC_HINT = 0x00000040
  FLAG_FULLSCREEN_MODE = 0x00000002
  FLAG_WINDOW_RESIZABLE = 0x00000004
  FLAG_WINDOW_UNDECORATED = 0x00000008
  FLAG_WINDOW_HIDDEN = 0x00000080
  FLAG_MSAA_4X_HINT = 0x00000020


class BlendMode(_Enum):
  BLEND_ALPHA = 0
  BLEND_ADDITIVE = 1
  BLEND_MULTIPLIED = 2
  BLEND_ADD_COLORS = 3
  BLEND_SUBTRACT_COLORS = 4
  BLEND_ALPHA_PREMULTIPLY = 5


class TextureFilter(_Enum):
  TEXTURE_FILTER_POINT = 0
  TEXTURE_FILTER_BILINEAR = 1
  TEXTURE_FILTER_TRILINEAR = 2


class TextureWrap(_Enum):
  TEXTURE_WRAP_REPEAT = 0
  TEXTURE_WRAP_CLAMP = 1
  TEXTURE_WRAP_MIRROR_REPEAT = 2


class TraceLogLevel(_Enum):
  LOG_ALL = 0
  LOG_TRACE = 1
  LOG_DEBUG = 2
  LOG_INFO = 3
  LOG_WARNING = 4
  LOG_ERROR = 5
  LOG_FATAL = 6
  LOG_NONE = 7


class ShaderUniformDataType(_Enum):
  SHADER_UNIFORM_FLOAT = 0
  SHADER_UNIFORM_VEC2 = 1
  SHADER_UNIFORM_VEC3 = 2
  SHADER_UNIFORM_VEC4 = 3
  SHADER_UNIFORM_INT = 4
  SHADER_UNIFORM_SAMPLER2D = 8


class PixelFormat(_Enum):
  PIXELFORMAT_UNCOMPRESSED_GRAYSCALE = 1
  PIXELFORMAT_UNCOMPRESSED_R8G8B8 = 4
  PIXELFORMAT_UNCOMPRESSED_R8G8B8A8 = 7


class GuiControl(_Enum):
  DEFAULT = 0
  LABEL = 1
  BUTTON = 2
  TOGGLE = 3
  SLIDER = 4
  TEXTBOX = 7


class GuiControlProperty(_Enum):
  BORDER_COLOR_NORMAL = 0
  BASE_COLOR_NORMAL = 1
  TEXT_COLOR_NORMAL = 2
  BORDER_WIDTH = 12
  TEXT_PADDING = 13
  TEXT_ALIGNMENT = 14


class GuiDefaultProperty(_Enum):
  TEXT_SIZE = 16
  TEXT_SPACING = 17
  LINE_COLOR = 18
  BACKGROUND_COLOR = 19
  TEXT_LINE_SPACING = 20
  TEXT_ALIGNMENT_VERTICAL = 21
  TEXT_WRAP_MODE = 22


class GuiTextAlignment(_Enum):
  TEXT_ALIGN_LEFT = 0
  TEXT_ALIGN_CENTER = 1
  TEXT_ALIGN_RIGHT = 2


class GuiTextAlignmentVertical(_Enum):
  TEXT_ALIGN_TOP = 0
  TEXT_ALIGN_MIDDLE = 1
  TEXT_ALIGN_BOTTOM = 2


class GuiTextWrapMode(_Enum):
  TEXT_WRAP_NONE = 0
  TEXT_WRAP_CHAR = 1
  TEXT_WRAP_WORD = 2


LIGHTGRAY = Color(200, 200, 200)
GRAY = Color(130, 130, 130)
DARKGRAY = Color(80, 80, 80)
YELLOW = Color(253, 249, 0)
GOLD = Color(255, 203, 0)
ORANGE = Color(255, 161, 0)
PINK = Color(255, 109, 194)
RED = Color(230, 41, 55)
MAROON = Color(190, 33, 55)
GREEN = Color(0, 228, 48)
LIME = Color(0, 158, 47)
DARKGREEN = Color(0, 117, 44)
SKYBLUE = Color(102, 191, 255)
BLUE = Color(0, 121, 241)
DARKBLUE = Color(0, 82, 172)
PURPLE = Color(200, 122, 255)
VIOLET = Color(135, 60, 190)
DARKPURPLE = Color(112, 31, 126)
BEIGE = Color(211, 176, 131)
BROWN = Color(127, 106, 79)
DARKBROWN = Color(76, 63, 47)
WHITE = Color(255, 255, 255)
BLACK = Color(0, 0, 0)
BLANK = Color(0, 0, 0, 0)
MAGENTA = Color(255, 0, 255)
RAYWHITE = Color(245, 245, 245)


DRAWN, STILL, PLANE = 0, 1, 2


PIXEL_ORDER = "bgra"
ACCEPTS_POINT_ARRAYS = True
_present_placement: list = [None]
_FRAME_CLOCK = os.environ.get("IQ_SOFT_UI_FRAME_CLOCK", "1") not in ("0", "", "false")
_GC_MANUAL = os.environ.get("IQ_SOFT_UI_GC") not in ("0", "manual-off")
_GC_IDLE_INTERVAL = float(os.environ.get("IQ_SOFT_UI_GC_IDLE", "30.0"))
_GC_ACTIVE_CAP = float(os.environ.get("IQ_SOFT_UI_GC_CAP", "180.0"))
_GC_IDLE_STILL_FRAMES = 20
_GC_ACTIVE_HARD_CAP = float(os.environ.get("IQ_SOFT_UI_GC_HARD_CAP", "900.0"))
_epoch_seen: list = [-1]
_full_why: dict = {}
_partial_n: list = [0, 0.0]


_transient: list = [False]


def set_transient(on: bool) -> None:
  _transient[0] = bool(on)


def set_present_placement(cores, priority: int) -> None:
  _present_placement[0] = (set(cores), int(priority)) if cores else None


def _present(**kw) -> None:
  Backend.app.present(**kw)


def _xy(v):
  x = getattr(v, "x", None)
  if x is not None:
    return float(x), float(v.y)
  return float(v[0]), float(v[1])


_rec: list = [None]
_replay: list = [0.0]
_outside: list = [0.0, 0.0]
_blend = [0]
_content_epoch: list = [0]
_plane_epoch: list = [0]


_dirty_tex: set = set()
_blind_bumps: dict = {}


_bump_log: collections.deque = collections.deque(maxlen=512)


def bump_content(tex=None) -> None:
  _content_epoch[0] += 1
  _bump_log.append((_content_epoch[0], None if tex is None else id(tex)))
  if tex is not None:
    _dirty_tex.add(id(tex))
  else:
    who = sys._getframe(1).f_code.co_name
    _blind_bumps[who] = _blind_bumps.get(who, 0) + 1


def bump_plane() -> None:
  _plane_epoch[0] += 1


class StaticPoints(list):
  pass


_pack_slots: dict = {}
_nat_ok: list = [False]
_nat_dl: list = [None]
_nat_want: list = [0]
_nat_clear: list = [False]
_nat_keep: list = []
_nat_frames: list = [0, 0]
_nat_why: dict = {}


_capturing: list = [0]
_nat_depth: list = [0]
_pblend: list = [0]


def stats_snapshot() -> dict:
  partial, partial_area = _partial_n
  full = max(0, Backend._drawn - partial)
  drawn = partial + full
  return {
    "native_frames": _nat_frames[0],
    "fallback_frames": _nat_frames[1],
    "fallback_why": dict(_nat_why),
    "full_why": dict(_full_why),
    "drawn_frames": Backend._drawn,
    "skipped_frames": Backend._skipped,
    "partial_frames": partial,
    "dirty_fraction_mean": (partial_area + full) / drawn if drawn else 0.0,
  }


def _nat_off(reason: str) -> None:
  if _capturing[0]:
    return
  if _nat_ok[0]:
    _nat_why[reason] = _nat_why.get(reason, 0) + 1
  _nat_ok[0] = False


def native_fallback_frames() -> int:
  return _nat_frames[1]


def native_fallback_reasons() -> dict:
  return dict(_nat_why)
_pos: list = [0]
_cnt: list = [0]
_mv: list = [None]
_lim: list = [0]


def _timed(cat):
  def deco(fn):
    slot = [None]
    _pack_slots[getattr(fn, "__name__", cat)] = slot

    def wrap(*a, **k):
      rec = _rec[0]
      if rec is not None:
        rec.append((fn, a, k, cat))
        if _nat_ok[0]:
          pk = slot[0]
          if pk is not None:
            try:
              if _nat_depth[0] and pk is not _n_block_end and pk is not _n_block_begin:
                return None
              if pk(*a, **k):
                return None
            except Exception:
              pass
          _nat_want[0] = max(_nat_want[0], 1)
          _nat_off("pack:" + getattr(fn, "__name__", cat))
        return None
      return fn(*a, **k)
    wrap.__name__ = getattr(fn, "__name__", cat)
    return wrap
  return deco


_touch_lock = threading.Lock()


@dataclass
class _TouchSnapshot:
  x: float = 0.0
  y: float = 0.0
  pressed: bool = False
  just_pressed: bool = False
  just_released: bool = False
  t: float = 0.0


class Backend:

  canvas: Canvas | None = None
  app = None
  touch = None
  width: int = 0
  height: int = 0
  _start: float = 0.0
  _frame_start: float = 0.0
  _frame_time: float = 1.0 / 60.0
  _fps: float = 0.0
  _target_fps: int = 0
  _swap_interval: int = 0
  _should_close: bool = False
  _ready: bool = False
  _styles: dict = {}
  _gui_font: Font | None = None
  _stack: list = []
  _xform: tuple = (1.0, 1.0, 0.0, 0.0)
  _scissor: list = []
  _default_font: Font | None = None
  _im_mode: int = 0
  _im_verts: list = []
  _im_uvs: list = []
  _im_color = None
  _im_texture: int = 0
  _frames: int = 0
  _window: list = []
  _draw_time: float = 0.0
  _present_time: float = 0.0
  _gc_ms: float = 0.0
  _gc_n: int = 0
  _gc_last: float = 0.0
  _touch_state = None
  _last_frame: list | None = None
  _last_epoch: int = -1
  _last_plane: int = -1
  _still: int = 0
  prev_damage = None
  _repaint = False
  _skipped: int = 0
  _aborted: int = 0
  _deadline: float = 0.0
  _drawn: int = 0
  _planeonly: int = 0
  _display_time: float = 0.0
  _clock_dt: float = 0.0
  _legacy_dt: float = 1.0 / 60.0
  _touch_t: float = 0.0
  _touch_down: int = 0

  @classmethod
  def bind(cls, canvas: Canvas, app=None, touch=None):
    cls.canvas = canvas
    cls.app = app
    cls.touch = touch
    cls.width = getattr(canvas, "width", 0)
    cls.height = getattr(canvas, "height", 0)
    if not cls._start:
      cls._start = time.monotonic()
    cls._ready = True

  @classmethod
  def surface(cls) -> Canvas:
    if cls.canvas is None:
      raise RuntimeError("no canvas bound; call Backend.bind() first")
    return cls.canvas

  @classmethod
  def xf(cls, x, y):
    sx, sy, tx, ty = cls._xform
    return x * sx + tx, y * sy + ty

  @classmethod
  def xs(cls, v):
    return v * cls._xform[0]


def _c(color) -> _Color:
  return color if isinstance(color, _Color) else Color(*color)


def _settle_interpreter():
  try:
    sys.setswitchinterval(0.0005)
  except (AttributeError, ValueError):
    pass


def _settle_gc():
  import gc
  if not _GC_MANUAL:
    return
  gc.collect()
  if hasattr(gc, "freeze"):
    gc.freeze()
  gc.set_threshold(50_000, 100, 2_000_000_000)
  Backend._gc_last = time.monotonic()


def gc_managed() -> bool:
  return _GC_MANUAL


_gc_full_pending: list = [False]


def request_full_gc() -> None:
  _gc_full_pending[0] = True


def _maybe_gc(idle: bool, still: bool = False) -> None:
  if not _GC_MANUAL:
    return
  import gc
  if idle and _gc_full_pending[0]:
    _gc_full_pending[0] = False
    gc.unfreeze()
    gc.collect()
    gc.freeze()
    Backend._gc_last = time.monotonic()
    return
  since = time.monotonic() - Backend._gc_last
  if idle:
    if since > _GC_IDLE_INTERVAL:
      gc.unfreeze()
      gc.collect()
      gc.freeze()
      Backend._gc_last = time.monotonic()
  elif since > _GC_ACTIVE_CAP and (still or since > _GC_ACTIVE_HARD_CAP):
    gc.collect()
    gc.freeze()
    Backend._gc_last = time.monotonic()


def init_window(width: int, height: int, title: str = ""):
  from iqpilot.system.ui.soft.app import SoftUI
  if Backend.app is None:
    app = SoftUI()
    Backend.bind(app.canvas, app=app, touch=app.touch)
    Backend.width, Backend.height = app.width, app.height
    app.prepare_camera()
  Backend._start = Backend._start or time.monotonic()
  Backend._ready = True
  _settle_interpreter()
  _settle_gc()


def close_window():
  Backend._ready = False
  if Backend.app is not None:
    try:
      Backend.app.close()
    except Exception:
      pass


def window_should_close() -> bool:
  return Backend._should_close


def is_window_ready() -> bool:
  return Backend._ready


def get_screen_width() -> int:
  return Backend.width


def get_screen_height() -> int:
  return Backend.height


def get_monitor_width(_monitor: int = 0) -> int:
  return Backend.width


def get_monitor_height(_monitor: int = 0) -> int:
  return Backend.height


def get_current_monitor() -> int:
  return 0


def get_monitor_refresh_rate(_monitor: int = 0) -> int:
  return 60


def set_config_flags(_flags: int):
  return None


def set_window_state(_flags: int):
  return None


def set_target_fps(fps: int):
  Backend._target_fps = int(fps)


def get_fps() -> int:
  return int(Backend._fps)


def get_frame_time() -> float:
  if Backend._clock_dt:
    return Backend._clock_dt
  return Backend._frame_time


def get_time() -> float:
  if Backend._display_time:
    return Backend._display_time - (Backend._start or Backend._display_time)
  return time.monotonic() - (Backend._start or time.monotonic())


def set_mouse_scale(_sx: float, _sy: float):
  return None


def glfw_swap_interval(n: int):
  Backend._swap_interval = max(0, int(n))


def set_trace_log_level(_level: int):
  return None


def set_trace_log_callback(_cb):
  return None


def _refresh_touch(force: bool = False):
  if Backend.touch is None:
    Backend._touch_state = None
    return
  if not force and Backend._touch_state is not None:
    return
  with _touch_lock:
    try:
      st = Backend.touch.poll()
    except Exception:
      return
    Backend._touch_state = _TouchSnapshot(st.x, st.y, st.pressed, st.just_pressed, st.just_released, getattr(st, "t", 0.0))


def poll_input_events():
  _refresh_touch(force=True)


def begin_drawing():
  pending = _rec[0]
  if pending:
    _rec[0] = None
    try:
      for fn, a, k, _ in pending:
        fn(*a, **k)
    except Exception:
      pass
    Backend._last_frame = None
    _nat_invalidate()
    Backend._aborted += 1
    try:
      with open("/tmp/soft_ui_abort", "a") as f:
        f.write(f"frame {Backend._frames} aborted after {len(pending)} calls\n")
    except OSError:
      pass
    if Backend.app is not None:
      try:
        _present()
      except Exception:
        pass
  _rec[0] = []
  if not Backend._frames and Backend.app is not None and hasattr(Backend.app, "bootanim_end"):
    Backend.app.bootanim_end()
  _nat_begin()
  Backend._frame_start = time.monotonic()
  Backend._legacy_dt = Backend._frame_time
  clock = getattr(Backend.app, "clock", None)
  if clock is not None:
    touch = getattr(Backend.touch, "state", None)
    Backend._touch_t = getattr(touch, "t", 0.0)
    Backend._touch_down = 1 if getattr(touch, "pressed", False) else 0
    display = clock.begin(Backend._frame_start)
    if _FRAME_CLOCK:
      Backend._display_time = display
      Backend._clock_dt = clock.frame_dt
  if _outside[0]:
    _outside[1] = Backend._frame_start - _outside[0]
  Backend._stack.clear()
  Backend._xform = (1.0, 1.0, 0.0, 0.0)
  if Backend.canvas is not None:
    Backend.canvas.reset_clip()
    _dmg = Backend.canvas.damage()
    if _dmg is not None:
      Backend.prev_damage = _dmg
    Backend.canvas.reset_damage()
    if Backend._repaint:
      Backend._repaint = False
      Backend.prev_damage = None
      bump_content()


CAMERA_LIVE_FRAMES = 3


def _run_target_blocks(calls):
  flat = []
  blocks = []
  depth = 0
  for item in calls:
    name = getattr(item[0], "__name__", "")
    if name == "begin_texture_mode":
      depth += 1
      blocks.append(item)
    elif depth:
      blocks.append(item)
      if name == "end_texture_mode":
        depth -= 1
    else:
      flat.append(item)
  if not blocks or depth:
    return calls
  for fn, a, k, _ in blocks:
    fn(*a, **k)
  return flat


_DL_MAX_BYTES = 1 << 25


def _repack(calls) -> bool:
  dl = _nat_dl[0]
  for _ in range(6):
    _nat_want[0] = max(_nat_want[0], min((dl.limit + 4096) * 2, _DL_MAX_BYTES))
    _nat_begin()
    if not _nat_ok[0]:
      return False
    ok = True
    for fn, a, k, _ in calls:
      slot = _pack_slots.get(getattr(fn, "__name__", ""))
      pk = slot[0] if slot else None
      if _nat_depth[0] and pk is not _n_block_end and pk is not _n_block_begin:
        continue
      if pk is None or not pk(*a, **k):
        ok = False
        break
    if ok:
      return _nat_depth[0] == 0
    if _nat_depth[0]:
      return False
  return False


def _draw_direct(calls):
  t = time.monotonic()
  _nat_invalidate()
  if _covered[0] and calls and getattr(calls[0][0], "__name__", "") == "clear_background":
    del calls[0]
  for fn, a, k, _ in calls:
    fn(*a, **k)
  Backend._last_frame = None
  Backend._last_epoch = _content_epoch[0]
  Backend._last_plane = _plane_epoch[0]
  Backend._still = 0
  Backend._drawn += 1
  _epoch_seen[0] = _content_epoch[0]
  _dirty_tex.clear()
  _blind_bumps.clear()
  _replay[0] = time.monotonic() - t
  return False, DRAWN, None


def end_drawing():
  t_draw = time.monotonic()
  _replay[0] = 0.0
  app = Backend.app
  if app is not None and getattr(app, "camera", None) is not None:
    live = Backend._frames - app.camera_marked_frame <= CAMERA_LIVE_FRAMES
    if live != app.camera_live:
      app.camera_live = live
      app.camera_retiring = not live
      Backend._repaint = True
    if getattr(app, "camera_retiring", False) and not app.camera_live:
      bump_content()
      _nat_invalidate()
  quiet = False
  kind = DRAWN
  _native_rects = None
  if _rec[0] is not None:
    calls = _rec[0]
    _rec[0] = None
    if _nat_ok[0] and _nat_depth[0]:
      _nat_off("unbalanced target")
    usable = _nat_dl[0] is not None and _nat_dl[0].canvas is Backend.canvas
    packed = usable and _nat_ok[0]
    _nat_ok[0] = False
    if usable and not packed:
      packed = _repack(calls)
      _nat_ok[0] = False
    result = None
    if packed:
      if _covered[0]:
        _drop_leading_clear()
      _run_target_blocks(calls)
      result = _native_end()
      if result is None:
        _nat_why["end"] = _nat_why.get("end", 0) + 1
    if _nat_dl[0] is not None:
      _nat_frames[0 if result is not None else 1] += 1
    if result is None:
      result = _draw_direct(calls)
    quiet, kind, _native_rects = result
  _covered[0] = False
  if Backend.app is not None and not Backend._still:
    clock = getattr(Backend.app, "clock", None)
    _tag = {} if clock is None else {"tag": (Backend._frame_start, clock.display, Backend._legacy_dt, clock.frame_dt,
                                             kind, Backend._touch_t, Backend._touch_down, _replay[0])}
    try:
      if quiet:
        _present(redraw=False, **_tag)
      else:
        _cur = Backend.canvas.damage() if Backend.canvas is not None else None
        _prev = Backend.prev_damage
        if _native_rects is not None:
          _rects = _native_rects
        elif _cur is not None and _prev is not None:
          _rects = [_cur, _prev]
        elif _cur is not None:
          _rects = [_cur]
        elif _prev is not None:
          _rects = [_prev]
        else:
          _rects = None
        _present(dirty_rects=_rects, **_tag)
    except Exception:
      pass
    Backend._deadline = 0.0
    _maybe_gc(idle=False)
  elif Backend._still:
    _maybe_gc(idle=Backend._still >= _GC_IDLE_STILL_FRAMES, still=True)
    period = 1.0 / 60.0
    nowm = time.monotonic()
    if Backend._deadline <= 0.0:
      Backend._deadline = Backend._frame_start or nowm
    Backend._deadline += period
    if Backend._deadline < nowm - period:
      Backend._deadline = nowm + period
    delay = Backend._deadline - time.monotonic()
    if delay > 0:
      time.sleep(delay)
  clock = getattr(Backend.app, "clock", None)
  if clock is not None:
    clock.end(not Backend._still)
  Backend._present_time = time.monotonic() - t_draw
  Backend._draw_time = (t_draw - (Backend._frame_start or t_draw)) + _replay[0]
  now = time.monotonic()
  dt = now - (Backend._frame_start or now)
  budget = 1.0 / Backend._target_fps if Backend._target_fps > 0 else Backend._swap_interval / 60.0
  if Backend._swap_interval > 1 or Backend._target_fps > 0:
    if dt < budget:
      time.sleep(budget - dt)
      dt = time.monotonic() - Backend._frame_start
  Backend._frame_time = dt if dt > 0 else 1.0 / 60.0
  Backend._fps = 1.0 / Backend._frame_time
  Backend._frames += 1
  ui_stats.tick(now, stats_snapshot)
  _outside[0] = time.monotonic()


@_timed("fps")
def draw_fps(x: int, y: int):
  if Backend._default_font is not None:
    draw_text_ex(Backend._default_font, f"{int(Backend._fps)} FPS", Vector2(x, y), 20, 0, GREEN)


@_timed("clear")
def clear_background(color):
  app = Backend.app
  hole = getattr(app, "camera_hole", None) if app is not None else None
  on_screen = not any(entry[0] == "target" for entry in Backend._stack)
  if on_screen and hole is not None and app.camera is not None and app.camera_live and app.camera.latest() is not None:
    Backend.surface().clear_background(_c(color), hole, Backend.prev_damage)
    _bg_hole[0] = (hole[0], hole[1], hole[0] + hole[2], hole[1] + hole[3])
    return
  if on_screen:
    _bg_hole[0] = None
    _last_hole[0] = None
  Backend.surface().clear_background(_c(color))


_last_hole: list = [None]
_bg_hole: list = [None]


@_timed("holeclear")
def clear_camera_hole(x0, y0, x1, y1):
  hole = (x0, y0, x1, y1)
  dmg = Backend.prev_damage
  if dmg is not None and _last_hole[0] == hole and _bg_hole[0] == hole and not any(entry[0] == "target" for entry in Backend._stack):
    x0, y0, x1, y1 = max(x0, dmg[0]), max(y0, dmg[1]), min(x1, dmg[2]), min(y1, dmg[3])
  _last_hole[0] = hole
  if x1 > x0 and y1 > y0:
    Backend.surface().clear_rect_px(x0, y0, x1, y1)


@_timed("rect")
def draw_rectangle(x, y, width, height, color):
  x, y = Backend.xf(x, y)
  Backend.surface().draw_rectangle(x, y, Backend.xs(width), Backend.xs(height), _c(color))


@_timed("rect")
def draw_rectangle_rec(rec: Rectangle, color):
  if not hasattr(rec, "x"): rec = Rectangle(rec[0], rec[1], rec[2], rec[3])
  draw_rectangle(rec.x, rec.y, rec.width, rec.height, color)


@_timed("rect")
def draw_rectangle_v(position: Vector2, size: Vector2, color):
  if not hasattr(position, "x"): position = Vector2(position[0], position[1])
  if not hasattr(size, "x"): size = Vector2(size[0], size[1])
  px, py = _xy(position)
  sw, sh = _xy(size)
  draw_rectangle(px, py, sw, sh, color)


@_timed("roundrect")
def draw_rectangle_rounded(rec: Rectangle, roundness: float, segments: int, color):
  if not hasattr(rec, "x"): rec = Rectangle(rec[0], rec[1], rec[2], rec[3])
  radius = roundness * min(rec.width, rec.height) * 0.5
  x, y = Backend.xf(rec.x, rec.y)
  Backend.surface().draw_rectangle_rounded(x, y, Backend.xs(rec.width), Backend.xs(rec.height),
                                           Backend.xs(radius), _c(color))


@_timed("roundrect_lines")
def draw_rectangle_rounded_lines_ex(rec: Rectangle, roundness: float, segments: int,
                                    thick: float, color):
  if not hasattr(rec, "x"): rec = Rectangle(rec[0], rec[1], rec[2], rec[3])
  thick = max(0.0, float(thick))
  radius = max(0.0, min(roundness, 1.0)) * min(rec.width, rec.height) * 0.5
  x, y = Backend.xf(rec.x - thick, rec.y - thick)
  Backend.surface().draw_rectangle_rounded_lines(x, y, Backend.xs(rec.width + 2 * thick), Backend.xs(rec.height + 2 * thick),
                                                 Backend.xs(radius + thick if radius > 0 else 0.0), Backend.xs(thick), _c(color))


@_timed("rectlines")
def draw_rectangle_lines_ex(rec: Rectangle, thick: float, color):
  if not hasattr(rec, "x"): rec = Rectangle(rec[0], rec[1], rec[2], rec[3])
  s, col = Backend.surface(), _c(color)
  x, y = Backend.xf(rec.x, rec.y)
  w, h, t = Backend.xs(rec.width), Backend.xs(rec.height), Backend.xs(thick)
  s.draw_rectangle(x, y, w, t, col)
  s.draw_rectangle(x, y + h - t, w, t, col)
  s.draw_rectangle(x, y, t, h, col)
  s.draw_rectangle(x + w - t, y, t, h, col)


@_timed("rectlines")
def draw_rectangle_lines(x, y, width, height, color):
  draw_rectangle_lines_ex(Rectangle(x, y, width, height), 1.0, color)


@_timed("gradient")
def draw_rectangle_gradient_v(x, y, width, height, top, bottom):
  x, y = Backend.xf(x, y)
  Backend.surface().draw_rectangle_gradient_v(x, y, Backend.xs(width), Backend.xs(height),
                                              _c(top), _c(bottom))


@_timed("gradient")
def draw_rectangle_gradient_h(x, y, width, height, left, right):
  x, y = Backend.xf(x, y)
  if _blend[0] == BlendMode.BLEND_MULTIPLIED:
    return Backend.surface().multiply_rectangle_gradient_h(x, y, Backend.xs(width), Backend.xs(height),
                                                           _c(left), _c(right))
  Backend.surface().draw_rectangle_gradient_h(x, y, Backend.xs(width), Backend.xs(height),
                                              _c(left), _c(right))


@_timed("gradient")
def draw_rectangle_gradient_ex(rec: Rectangle, top_left, bottom_left, bottom_right, top_right):
  if not hasattr(rec, "x"): rec = Rectangle(rec[0], rec[1], rec[2], rec[3])
  tl, bl, br, tr = _c(top_left), _c(bottom_left), _c(bottom_right), _c(top_right)
  rows = max(1, int(rec.height))
  for i in range(rows):
    t = i / rows
    left = _Color(int(tl.b + (bl.b - tl.b) * t), int(tl.g + (bl.g - tl.g) * t),
                  int(tl.r + (bl.r - tl.r) * t), int(tl.a + (bl.a - tl.a) * t))
    right = _Color(int(tr.b + (br.b - tr.b) * t), int(tr.g + (br.g - tr.g) * t),
                   int(tr.r + (br.r - tr.r) * t), int(tr.a + (br.a - tr.a) * t))
    draw_rectangle_gradient_h(rec.x, rec.y + i, rec.width, 1, left, right)


@_timed("circle")
def draw_circle(center_x, center_y, radius, color):
  cx, cy = Backend.xf(center_x, center_y)
  Backend.surface().draw_circle(cx, cy, Backend.xs(radius), _c(color))


@_timed("circle")
def draw_circle_v(center: Vector2, radius, color):
  if not hasattr(center, "x"): center = Vector2(center[0], center[1])
  cx, cy = _xy(center)
  draw_circle(cx, cy, radius, color)


@_timed("circle")
def draw_circle_lines(center_x, center_y, radius, color):
  cx, cy = Backend.xf(center_x, center_y)
  r = Backend.xs(radius)
  Backend.surface().draw_ring(cx, cy, max(0.0, r - 1.0), r, _c(color))


@_timed("circle")
def draw_circle_gradient(center, radius, inner, outer):
  cx, cy = (center.x, center.y) if isinstance(center, Vector2) else (center[0], center[1])
  cx, cy = Backend.xf(cx, cy)
  r = Backend.xs(radius)
  i_c, o_c = _c(inner), _c(outer)
  steps = max(1, int(r / 2))
  s = Backend.surface()
  for k in range(steps, 0, -1):
    t = k / steps
    col = _Color(int(i_c.b + (o_c.b - i_c.b) * t), int(i_c.g + (o_c.g - i_c.g) * t),
                 int(i_c.r + (o_c.r - i_c.r) * t), int(i_c.a + (o_c.a - i_c.a) * t))
    s.draw_circle(cx, cy, r * t, col)


@_timed("ellipse")
def draw_ellipse(center_x, center_y, radius_h, radius_v, color):
  cx, cy = Backend.xf(center_x, center_y)
  rh, rv = Backend.xs(radius_h), Backend.xs(radius_v)
  Backend.surface().draw_ellipse(cx, cy, rh, rv, _c(color))


@_timed("ring")
def draw_ring(center: Vector2, inner_radius, outer_radius, start_angle, end_angle,
              segments: int, color):
  if not hasattr(center, "x"): center = Vector2(center[0], center[1])
  cx, cy = Backend.xf(center.x, center.y)
  Backend.surface().draw_ring(cx, cy, Backend.xs(inner_radius), Backend.xs(outer_radius), _c(color))


@_timed("line")
def draw_line_ex(start: Vector2, end: Vector2, thick: float, color):
  if not hasattr(start, "x"): start = Vector2(start[0], start[1])
  if not hasattr(end, "x"): end = Vector2(end[0], end[1])
  x0, y0 = Backend.xf(start.x, start.y)
  x1, y1 = Backend.xf(end.x, end.y)
  Backend.surface().draw_line(x0, y0, x1, y1, Backend.xs(thick), _c(color))


@_timed("line")
def draw_line(start_x, start_y, end_x, end_y, color):
  draw_line_ex(Vector2(start_x, start_y), Vector2(end_x, end_y), 1.0, color)


@_timed("triangle")
def draw_triangle(v1: Vector2, v2: Vector2, v3: Vector2, color):
  if not hasattr(v1, "x"): v1 = Vector2(v1[0], v1[1])
  if not hasattr(v2, "x"): v2 = Vector2(v2[0], v2[1])
  if not hasattr(v3, "x"): v3 = Vector2(v3[0], v3[1])
  pts = [Backend.xf(v.x, v.y) for v in (v1, v2, v3)]
  col = _c(color)
  Backend.surface().draw_triangle_strip(pts, [0.0, 1.0], [col, col], (0.0, 0.0, 0.0, 1.0))


def _surface_points(points, count, s):
  _np = _numpy()
  a = points if isinstance(points, _np.ndarray) else None
  if a is None:
    first = points[0] if len(points) else None
    if isinstance(first, Vector2):
      a = _np.fromiter((v for p in points for v in (p.x, p.y)), dtype=_np.float32,
                       count=2 * len(points)).reshape(-1, 2)
    else:
      a = _np.asarray(points, dtype=_np.float32)
  if a.ndim != 2 or a.shape[1] != 2:
    return None, None, 0
  n = min(int(count), a.shape[0])
  if n < 3:
    return None, None, 0
  sx, sy, tx, ty = Backend._xform
  xs = a[:n, 0] * sx + tx
  ys = a[:n, 1] * sy + ty
  out = _np.empty((n, 2), dtype=_np.float32)
  if s.rot:
    out[:, 0] = s._pw - ys
    out[:, 1] = xs
    g = (*s._pt(0.0, 0.0), *s._pt(0.0, 1.0))
  else:
    out[:, 0] = xs
    out[:, 1] = ys
    g = (0.0, 0.0, 0.0, 1.0)
  return out, g, n


@_timed("tristrip")
def draw_triangle_strip_shaded(points, count, origin_rect, color=None, gradient=None):
  args = strip_args(points, count, Backend.surface(), origin_rect, color, gradient)
  if args is not None:
    out, n, stops, fills, g = args
    Backend.surface().draw_triangle_strip_xy(float_ptr(out), n, stops, fills, g)


def road_overlay():
  return getattr(Backend.app, "overlay", None)


def strip_args(points, count, s, origin_rect, color=None, gradient=None):
  out, g, n = _surface_points(points, count, s)
  if out is None:
    return None
  cols = getattr(gradient, "colors", None)
  if cols:
    pairs = sorted(zip([float(v) for v in gradient.stops], [_c(c) for c in cols]),
                   key=lambda kv: kv[0])
    stops = [max(0.0, min(1.0, kv[0])) for kv in pairs]
    fills = [kv[1] for kv in pairs]
    x0 = origin_rect.x + gradient.start[0] * origin_rect.width
    y0 = origin_rect.y + gradient.start[1] * origin_rect.height
    x1 = origin_rect.x + gradient.end[0] * origin_rect.width
    y1 = origin_rect.y + gradient.end[1] * origin_rect.height
    a0 = Backend.xf(x0, y0)
    a1 = Backend.xf(x1, y1)
    if s.rot:
      a0, a1 = s._pt(*a0), s._pt(*a1)
    g = (a0[0], a0[1], a1[0], a1[1])
  else:
    col = _c(color if color is not None else WHITE)
    stops, fills = [0.0, 1.0], [col, col]
  return out, n, stops, fills, g


@_timed("tristrip")
def draw_triangle_strip(points, count, color):
  col = _c(color)
  s = Backend.surface()
  out, g, n = _surface_points(points, count, s)
  if out is not None:
    s.draw_triangle_strip_xy(float_ptr(out),
                             n, [0.0, 1.0], [col, col], g)
    return
  pts = [Backend.xf(p.x, p.y) if isinstance(p, Vector2) else Backend.xf(p[0], p[1])
         for p in list(points)[:count]]
  if len(pts) < 3:
    return
  s.draw_triangle_strip(pts, [0.0, 1.0], [col, col], (0.0, 0.0, 0.0, 1.0))


@_timed("polyline")
def draw_polyline_layers(points, layers):
  surface = Backend.surface()
  pts = [Backend.xf(x, y) for x, y in points.tolist()]
  for thick, color in layers:
    c = _c(color)
    t = Backend.xs(thick)
    for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
      surface.draw_line(x0, y0, x1, y1, t, c)


@_timed("spline")
def draw_spline_linear(points, count, thick: float, color):
  pts = list(points)[:count]
  for a, b in zip(pts, pts[1:]):
    pa = a if isinstance(a, Vector2) else Vector2(a[0], a[1])
    pb = b if isinstance(b, Vector2) else Vector2(b[0], b[1])
    draw_line_ex(pa, pb, thick, color)


@_timed("poly")
def draw_poly(center: Vector2, sides: int, radius: float, rotation: float, color):
  if not hasattr(center, "x"): center = Vector2(center[0], center[1])
  pts = []
  for i in range(max(3, sides)):
    a = math.radians(rotation + i * 360.0 / sides)
    pts.append(Vector2(center.x + math.cos(a) * radius, center.y + math.sin(a) * radius))
  for i in range(1, len(pts) - 1):
    draw_triangle(pts[0], pts[i], pts[i + 1], color)


@_timed("texture")
def draw_texture(texture, x, y, tint=None):
  px, py = Backend.xf(x, y)
  Backend.surface().draw_texture(texture, px, py, alpha=255 if tint is None else _c(tint).a)


@_timed("texture")
def draw_texture_v(texture, position: Vector2, tint=None):
  if not hasattr(position, "x"): position = Vector2(position[0], position[1])
  draw_texture(texture, position.x, position.y, tint)


@_timed("texture")
def draw_texture_ex(texture, position: Vector2, rotation: float, scale: float, tint=None):
  if not hasattr(position, "x"): position = Vector2(position[0], position[1])
  px, py = Backend.xf(position.x, position.y)
  w = texture.width * scale * Backend._xform[0]
  h = texture.height * scale * Backend._xform[1]
  Backend.surface().draw_texture(_scaled(texture, w, h), px, py, w, h,
                                 255 if tint is None else _c(tint).a)


@_timed("texture")
def draw_texture_pro(texture, source: Rectangle, dest: Rectangle, origin: Vector2,
                     rotation: float, tint=None):
  if not hasattr(origin, "x"): origin = Vector2(origin[0], origin[1])
  if not hasattr(source, "x"): source = Rectangle(source[0], source[1], source[2], source[3])
  if not hasattr(dest, "x"): dest = Rectangle(dest[0], dest[1], dest[2], dest[3])
  px, py = Backend.xf(dest.x - origin.x, dest.y - origin.y)
  w, h = Backend.xs(dest.width), Backend.xs(dest.height)
  part = _cropped(texture, source)
  if part is None:
    return
  Backend.surface().draw_texture(_scaled(part, w, h), px, py, w, h,
                                 255 if tint is None else _c(tint).a)


_scaled_cache: collections.OrderedDict = collections.OrderedDict()
_SCALED_CACHE_BYTES = 32 << 20
_scaled_bytes = [0]
_crop_cache: collections.OrderedDict = collections.OrderedDict()
_CROP_CACHE_BYTES = 16 << 20
_crop_bytes = [0]
_scale_churn: collections.OrderedDict = collections.OrderedDict()
_SCALE_CHURN_SIZES = 3
_SCALE_CHURN_TRACKED = 512


def _forget_derived(tex) -> None:
  key = id(tex)
  _scale_churn.pop(key, None)
  for k in [k for k in _scaled_cache if k[0] == key]:
    _, copy = _scaled_cache.pop(k)
    _scaled_bytes[0] -= copy.width * copy.height * 4


def _drop_crop(k) -> None:
  _, out = _crop_cache.pop(k)
  _crop_bytes[0] -= out.width * out.height * 4
  _forget_derived(out)


def _cropped(tex, source):
  sx, sy = int(round(source.x)), int(round(source.y))
  sw, sh = int(round(source.width)), int(round(source.height))
  lw, lh = int(tex.width), int(tex.height)
  if sx <= 0 and sy <= 0 and sw >= lw and sh >= lh:
    return tex
  sx, sy = max(0, sx), max(0, sy)
  sw, sh = min(sw, lw - sx), min(sh, lh - sy)
  if sw <= 0 or sh <= 0:
    return None
  gen = getattr(tex, "_gen", 0)
  key = (id(tex), gen, sx, sy, sw, sh)
  hit = _crop_cache.get(key)
  if hit is not None:
    _crop_cache.move_to_end(key)
    return hit[1]
  try:
    import numpy as np
    bw = getattr(tex, "buf_width", lw)
    bh = getattr(tex, "buf_height", lh)
    src = np.frombuffer(bytes(bytearray(tex._buf)[:bw * bh * 4]), dtype=np.uint8).reshape(bh, bw, 4)
    if getattr(tex, "rot", 0):
      sub = src[sx:sx + sw, lh - sy - sh:lh - sy]
      out = Texture(sub.copy().tobytes(), sh, sw)
      out.width, out.height = sw, sh
    else:
      sub = src[sy:sy + sh, sx:sx + sw]
      out = Texture(sub.copy().tobytes(), sw, sh)
    out.rot = getattr(tex, "rot", 0)
    if gen or getattr(tex, "scale_in_blit", False):
      out.scale_in_blit = True
    bump_content(out)
  except Exception:
    return tex
  if gen:
    for k in [k for k in _crop_cache if k[0] == id(tex) and k[1] != gen]:
      _drop_crop(k)
  size = sw * sh * 4
  while _crop_cache and (len(_crop_cache) >= 256 or _crop_bytes[0] + size > _CROP_CACHE_BYTES):
    _drop_crop(next(iter(_crop_cache)))
  _crop_cache[key] = (tex, out)
  _crop_bytes[0] += size
  return out


def _resample(src, w: int, h: int):
  import numpy as np
  sh, sw = src.shape[0], src.shape[1]
  if (w, h) == (sw, sh):
    return src.copy()
  try:
    from PIL import Image as _PIL
    flt_o = _PIL.BOX if (w < sw or h < sh) else _PIL.BILINEAR
    if src[..., 3].min() == 255:
      return np.asarray(_PIL.fromarray(src, "RGBA").resize((w, h), flt_o))
    return np.asarray(_PIL.fromarray(src, "RGBA").convert("RGBa").resize((w, h), flt_o).convert("RGBA"))
  except Exception:
    yi = (np.arange(h) * sh // h).clip(0, sh - 1)
    xi = (np.arange(w) * sw // w).clip(0, sw - 1)
    return src[yi][:, xi].copy()


def _note_scale_size(tex, w: int, h: int) -> bool:
  # a texture asked for a new size each frame (zooming map tile) never hits a size-keyed cache; the native blit scales instead
  seen = _scale_churn.get(id(tex))
  if seen is None or seen[0]() is not tex:
    seen = _scale_churn[id(tex)] = (weakref.ref(tex), set())
    while len(_scale_churn) > _SCALE_CHURN_TRACKED:
      _scale_churn.popitem(last=False)
  else:
    _scale_churn.move_to_end(id(tex))
  sizes = seen[1]
  sizes.add((w, h))
  if len(sizes) < _SCALE_CHURN_SIZES:
    return False
  tex.scale_in_blit = True
  for sw, sh in sizes:
    gone = _scaled_cache.pop((id(tex), sw, sh), None)
    if gone is not None:
      _scaled_bytes[0] -= gone[1].width * gone[1].height * 4
  del _scale_churn[id(tex)]
  return True


def _scaled(tex, w: int, h: int):
  w, h = max(1, int(round(w))), max(1, int(round(h)))
  if (w, h) == (tex.width, tex.height):
    return tex
  gen = getattr(tex, "_gen", 0)
  if gen or getattr(tex, "scale_in_blit", False):
    gone = _scaled_cache.pop((id(tex), w, h), None)
    if gone is not None:
      _scaled_bytes[0] -= gone[1].width * gone[1].height * 4
    return tex
  key = (id(tex), w, h)
  hit = _scaled_cache.get(key)
  if hit is not None:
    _scaled_cache.move_to_end(key)
    return hit[1]
  if _note_scale_size(tex, w, h):
    return tex
  try:
    import numpy as np
    bw = getattr(tex, "buf_width", tex.width)
    bh = getattr(tex, "buf_height", tex.height)
    src = np.frombuffer(bytes(bytearray(tex._buf)[:bw * bh * 4]), dtype=np.uint8)
    src = src.reshape(bh, bw, 4)
    tw, th = (h, w) if getattr(tex, "rot", 0) else (w, h)
    out = _resample(src, tw, th)
    scaled = Texture(out.tobytes(), tw, th)
    bump_content(scaled)
    scaled.width, scaled.height = w, h
    scaled.rot = getattr(tex, "rot", 0)
  except Exception:
    return tex
  size = w * h * 4
  while _scaled_cache and (len(_scaled_cache) >= 1024 or _scaled_bytes[0] + size > _SCALED_CACHE_BYTES):
    _, (_, old_scaled) = _scaled_cache.popitem(last=False)
    _scaled_bytes[0] -= old_scaled.width * old_scaled.height * 4
  _scaled_cache[key] = (tex, scaled)
  _scaled_bytes[0] += size
  return scaled


def _surface_rot() -> int:
  c = Backend.canvas
  return getattr(c, "rot", 0) if c is not None else 0


_image_texture_cache: collections.OrderedDict = collections.OrderedDict()
_image_texture_keys: dict[int, tuple] = {}
_image_texture_bytes = [0]
_IMAGE_TEXTURE_CACHE_BYTES = 32 << 20
_IMAGE_TEXTURE_CACHE_ENTRIES = 512


def _forget_image_texture(tex) -> None:
  key = _image_texture_keys.pop(id(tex), None)
  if key is not None and _image_texture_cache.get(key) is tex:
    del _image_texture_cache[key]
    _image_texture_bytes[0] -= tex.width * tex.height * 4


def load_texture_from_image(image: Image) -> Texture:
  key = None if not image.pixels else (image.width, image.height, hash(image.pixels))
  hit = _image_texture_cache.get(key) if key is not None else None
  if hit is not None:
    _image_texture_cache.move_to_end(key)
    return hit
  px = image.pixels
  if not px:
    px = bytes(image.width * image.height * 4)
  tex = Texture(px, image.width, image.height, rot=_surface_rot())
  bump_content(tex)
  tex._src_format = getattr(image, "format", PixelFormat.PIXELFORMAT_UNCOMPRESSED_R8G8B8A8)
  tex._src_size = (image.width, image.height)
  _texture_registry[tex.id] = tex
  size = image.width * image.height * 4
  if key is not None and size <= _IMAGE_TEXTURE_CACHE_BYTES:
    while _image_texture_cache and (len(_image_texture_cache) >= _IMAGE_TEXTURE_CACHE_ENTRIES or
                                    _image_texture_bytes[0] + size > _IMAGE_TEXTURE_CACHE_BYTES):
      _, old = _image_texture_cache.popitem(last=False)
      _image_texture_keys.pop(id(old), None)
      _image_texture_bytes[0] -= old.width * old.height * 4
    _image_texture_cache[key] = tex
    _image_texture_keys[id(tex)] = key
    _image_texture_bytes[0] += size
  return tex


def load_texture(path: str) -> Texture:
  from iqpilot.system.ui.soft.textures import load_texture as _lt
  return _lt(path, rot=_surface_rot())


def unload_texture(texture):
  _texture_registry.pop(getattr(texture, "id", None), None)
  _forget_image_texture(texture)
  key = id(texture)
  for k in [k for k in _crop_cache if k[0] == key]:
    _drop_crop(k)
  _forget_derived(texture)


def update_texture(texture, pixels):
  if texture is None or pixels is None:
    return None
  if getattr(pixels, "flags", None) is not None and not pixels.flags["C_CONTIGUOUS"]:
    pixels = pixels.copy(order="C")
  keep_alive = pixels
  pixels = _pixel_address(pixels)
  _forget_image_texture(texture)
  bump_content(texture)
  texture._gen = getattr(texture, "_gen", 0) + 1
  fmt = getattr(texture, "_src_format", PixelFormat.PIXELFORMAT_UNCOMPRESSED_R8G8B8A8)
  rot = getattr(texture, "rot", 0)
  sw, sh = getattr(texture, "_src_size", (texture.width, texture.height))
  try:
    if int(fmt) == int(PixelFormat.PIXELFORMAT_UNCOMPRESSED_R8G8B8A8) and not rot:
      ctypes.memmove(texture.bitmap.pixels, pixels, sw * sh * 4)
      return None
    lib = _raster()
    dest = texture.bitmap.pixels if not rot else _update_scratch(sw * sh * 4)
    dest_stride = sw * 4
    if int(fmt) == int(PixelFormat.PIXELFORMAT_UNCOMPRESSED_R8G8B8):
      lib.iq_rgb_to_bgra(dest, dest_stride, pixels, sw * 3, sw, sh)
    elif int(fmt) == int(PixelFormat.PIXELFORMAT_UNCOMPRESSED_GRAYSCALE):
      lib.iq_gray_to_bgra(dest, dest_stride, pixels, sw, sw, sh)
    else:
      ctypes.memmove(dest, pixels, sw * sh * 4)
    if rot:
      lib.iq_rotate90_into(texture.bitmap.pixels, sh * 4, dest, dest_stride, sw, sh, 1)
  except Exception:
    import traceback
    print("[soft-ui] could not take a texture update:\n" + traceback.format_exc(), file=sys.stderr)
  finally:
    _refresh_coverage(texture)
  return None


def _refresh_coverage(texture) -> None:
  rows, bitmap = getattr(texture, "_rows", None), getattr(texture, "bitmap", None)
  if rows is None or bitmap is None:
    return
  opaque = _raster().iq_row_coverage(bitmap.pixels, bitmap.width, bitmap.height, bitmap.stride, rows)
  bitmap.all_opaque = int(opaque)


def _pixel_address(pixels):
  ctypes_view = getattr(pixels, "ctypes", None)
  if ctypes_view is not None:
    return ctypes_view.data
  if isinstance(pixels, bytearray):
    return ctypes.addressof(ctypes.c_char.from_buffer(pixels))
  return pixels


_scratch: list = [None, 0]


def _update_scratch(n: int):
  if _scratch[1] < n:
    _scratch[0] = (ctypes.c_uint8 * n)()
    _scratch[1] = n
  return ctypes.addressof(_scratch[0])


def _raster():
  lib = _scratch_lib[0]
  if lib is not None:
    return lib
  from iqpilot.system.ui.soft.canvas import _bind
  lib = _bind()
  lib.iq_rotate90_into.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_int,
                                   ctypes.c_int, ctypes.c_int, ctypes.c_int]
  for fn in (lib.iq_rgb_to_bgra, lib.iq_gray_to_bgra):
    fn.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_int,
                   ctypes.c_int, ctypes.c_int]
  _scratch_lib[0] = lib
  return lib


_scratch_lib: list = [None]


def set_texture_filter(_texture, _filter):
  return None


def set_texture_wrap(_texture, _wrap):
  return None


def gen_texture_mipmaps(_texture):
  return None


def load_render_texture(width: int, height: int) -> RenderTexture:
  rot = _surface_rot()
  bw, bh = (height, width) if rot else (width, height)
  buf = (ctypes.c_uint8 * (bw * bh * 4))()
  canvas = Canvas(buf, bw, bh, bw * 4, rot=rot)
  tex = Texture(bytes(4), 1, 1)
  tex.width, tex.height = width, height
  tex.buf_width, tex.buf_height = bw, bh
  tex.rot = rot
  tex._buf = buf
  tex.bitmap = _Bitmap(u8_ptr(buf), bw, bh, bw * 4, None, 0)
  tex._rows = None
  return RenderTexture(texture=tex, canvas=canvas, width=width, height=height)


def unload_render_texture(_rt):
  return None


@_timed("texture")
def begin_texture_mode(rt: RenderTexture):
  Backend._stack.append(("target", Backend.canvas, rt))
  Backend.canvas = rt.canvas
  rt.canvas.reset_clip()


@_timed("texture")
def end_texture_mode():
  for i in range(len(Backend._stack) - 1, -1, -1):
    if Backend._stack[i][0] == "target":
      entry = Backend._stack.pop(i)
      Backend.canvas = entry[1]
      if len(entry) > 2:
        _rescan_target(entry[2].texture)
        bump_content(entry[2].texture)
      return


def _rescan_target(tex) -> None:
  try:
    from iqpilot.system.ui.soft.canvas import _row_coverage
    bw = getattr(tex, "buf_width", tex.width)
    bh = getattr(tex, "buf_height", tex.height)
    rows, opaque = _row_coverage(tex._buf, bw, bh, bw * 4)
    tex._rows = rows
    tex.bitmap.row_any = u8_ptr(rows) if rows else None
    tex.bitmap.all_opaque = 1 if opaque else 0
  except Exception:
    pass


def screen_idle_frames() -> int:
  return Backend._still


def last_frame_work() -> float:
  return Backend._draw_time


def snapshot_screen(rt: RenderTexture) -> bool:
  app = Backend.app
  canvas = Backend.canvas
  tex = getattr(rt, "texture", None)
  shadow = getattr(app, "_shadow", None)
  if tex is None or shadow is None or canvas is not getattr(app, "canvas", None) or Backend._stack:
    return False
  bw, bh = getattr(tex, "buf_width", tex.width), getattr(tex, "buf_height", tex.height)
  if (bw, bh) != (canvas._pw, canvas._ph) or getattr(tex, "rot", 0) != canvas.rot:
    return False
  try:
    pitch = app._pitch
    if pitch == bw * 4:
      ctypes.memmove(tex._buf, shadow, bw * bh * 4)
    else:
      np = _numpy()
      src = np.ctypeslib.as_array(shadow)[:pitch * bh].reshape(bh, pitch)[:, :bw * 4]
      np.copyto(np.ctypeslib.as_array(tex._buf).reshape(bh, bw * 4), src)
  except Exception:
    return False
  if _bg_hole[0] is None:
    tex._rows = None
    tex.bitmap.row_any = None
    tex.bitmap.all_opaque = 1
  else:
    _rescan_target(tex)
  _dirty_tex.add(id(tex))
  return True


@dataclass
class PageCalls:
  calls: list
  key: int | None
  epoch: int


_CAPTURE_BYTES = 1 << 20


def capture_page(draw) -> PageCalls | None:
  pending = _rec[0]
  if pending is None:
    return None
  held = (_nat_ok[0], _pos[0], _cnt[0], _mv[0], _lim[0], _nat_depth[0], _nat_clear[0], _pblend[0])
  scratch = bytearray(_CAPTURE_BYTES)
  _mv[0] = memoryview(scratch)
  _lim[0] = _CAPTURE_BYTES - 4096
  _pos[0] = 0
  _cnt[0] = 0
  _nat_depth[0] = 0
  _nat_ok[0] = True
  _capturing[0] += 1
  epoch = _content_epoch[0]
  _rec[0] = []
  key = None
  try:
    draw()
    calls = _rec[0]
    if _nat_ok[0] and not _nat_depth[0]:
      key = hash(bytes(scratch[:_pos[0]]))
  finally:
    _rec[0] = pending
    _capturing[0] -= 1
    (_nat_ok[0], _pos[0], _cnt[0], _mv[0], _lim[0], _nat_depth[0], _nat_clear[0], _pblend[0]) = held
  return PageCalls(calls, key, epoch)


class _Retained(list):
  nat = None


_nat_marks: dict = {}


def rec_mark() -> int | None:
  pending = _rec[0]
  if pending is None:
    return None
  mark = len(pending)
  if _nat_ok[0]:
    _nat_marks[mark] = (_pos[0], _cnt[0], len(_nat_keep))
  return mark


def rec_since(mark: int) -> list:
  calls = _Retained(_rec[0][mark:])
  if _nat_ok[0]:
    at = _nat_marks.get(mark)
    if at is not None and len(_nat_keep) >= at[2]:
      calls.nat = (bytes(_mv[0][at[0]:_pos[0]]), _cnt[0] - at[1], tuple(_nat_keep[at[2]:]))
  return calls


def rec_splice(calls: list) -> None:
  _rec[0].extend(calls)
  if not _nat_ok[0]:
    return
  nat = getattr(calls, "nat", None)
  p = _pos[0]
  if nat is None or p + len(nat[0]) > _lim[0]:
    _nat_off("splice")
    return
  data, count, keep = nat
  if keep:
    _nat_keep.extend(keep)
  _mv[0][p:p + len(data)] = data
  _pos[0] = p + len(data)
  _cnt[0] += count


def _into_target(rt: RenderTexture, work):
  canvas, stack, xform, scissor = Backend.canvas, list(Backend._stack), Backend._xform, list(Backend._scissor)
  pending, epoch, blind, blend = _rec[0], _content_epoch[0], dict(_blind_bumps), _blend[0]
  _rec[0] = None
  Backend.canvas = rt.canvas
  Backend._xform = (1.0, 1.0, 0.0, 0.0)
  del Backend._scissor[:]
  rt.canvas.reset_clip()
  try:
    return work()
  finally:
    rt.canvas.reset_clip()
    Backend.canvas, Backend._xform = canvas, xform
    Backend._stack[:] = stack
    Backend._scissor[:] = scissor
    _rec[0] = pending
    _content_epoch[0] = epoch
    _blind_bumps.clear()
    _blind_bumps.update(blind)
    _blend[0] = blend


def draw_page_now(rt: RenderTexture, page: PageCalls, band: tuple[int, int] | None = None) -> None:
  def work():
    if band is not None:
      begin_scissor_mode(0, band[0], rt.width, band[1] - band[0])
    for fn, a, k, _ in page.calls:
      fn(*a, **k)
    if band is not None:
      end_scissor_mode()
  _into_target(rt, work)
  _rescan_target(rt.texture)
  _dirty_tex.add(id(rt.texture))


def _enter_page_target(rt: RenderTexture):
  Backend._stack.append(("target", Backend.canvas, rt))
  Backend.canvas = rt.canvas
  rt.canvas.reset_clip()


def _leave_page_target(rt: RenderTexture):
  for i in range(len(Backend._stack) - 1, -1, -1):
    if Backend._stack[i][0] == "target" and Backend._stack[i][2] is rt:
      Backend.canvas = Backend._stack.pop(i)[1]
      break
  _rescan_target(rt.texture)
  _dirty_tex.add(id(rt.texture))


_enter_page_target.__name__ = "begin_texture_mode"
_leave_page_target.__name__ = "end_texture_mode"


def draw_page_in_frame(rt: RenderTexture, page: PageCalls) -> None:
  if _rec[0] is None:
    _enter_page_target(rt)
    try:
      for fn, a, k, _ in page.calls:
        fn(*a, **k)
    finally:
      _leave_page_target(rt)
    return
  _rec[0].append((_enter_page_target, (rt,), {}, ("texture", id(rt))))
  _rec[0].extend(page.calls)
  _rec[0].append((_leave_page_target, (rt,), {}, ("texture", id(rt))))


def cover_frame() -> None:
  _covered[0] = True


def plane_layers():
  layers = getattr(Backend.app, "plane_layers", None)
  if layers is None or Backend._stack or Backend.canvas is not getattr(Backend.app, "canvas", None):
    return None
  return layers if layers.usable() else None


def render_texture_now(rt: RenderTexture, draw) -> None:
  page = capture_page(draw)
  if page is None:
    begin_texture_mode(rt)
    try:
      draw()
    finally:
      end_texture_mode()
    return
  draw_page_now(rt, page)


def request_full_frame() -> None:
  Backend._last_frame = None
  Backend._repaint = True


_covered: list = [False]


def invalidate_screen() -> None:
  _nat_invalidate()


def load_image_from_texture(texture) -> Image:
  n = texture.width * texture.height * 4
  return Image(bytes(bytearray(texture._buf)[:n]), texture.width, texture.height)


def gen_image_color(width: int, height: int, color) -> Image:
  c = _c(color)
  row = bytes((c.b, c.g, c.r, c.a)) * width
  return Image(row * height, width, height)


def load_image(path: str) -> Image:
  from iqpilot.system.ui.soft.textures import load_raw
  raw, width, height = load_raw(path)
  return Image(raw, width, height)


def load_image_from_memory(_ext: str, data, _size: int = 0) -> Image:
  import io

  from PIL import Image as _PILImage
  with _PILImage.open(io.BytesIO(bytes(data))) as im:
    im = im.convert("RGBA")
    b, g, r, a = im.getchannel("B"), im.getchannel("G"), im.getchannel("R"), im.getchannel("A")
    return Image(_PILImage.merge("RGBA", (b, g, r, a)).tobytes(), im.width, im.height)


def load_image_raw(path: str, width: int, height: int, _fmt: int, header_size: int = 0) -> Image:
  with open(path, "rb") as f:
    f.seek(header_size)
    return Image(f.read(width * height * 4), width, height)


def image_resize(image: Image, new_width: int, new_height: int):
  sw, sh = image.width, image.height
  if sw <= 0 or sh <= 0 or (sw, sh) == (new_width, new_height):
    return
  try:
    import numpy as np
    src = np.frombuffer(image.pixels[:sw * sh * 4], dtype=np.uint8).reshape(sh, sw, 4)
    image.pixels = _resample(src, new_width, new_height).tobytes()
    image.width, image.height = new_width, new_height
    return
  except Exception:
    pass
  src, out = image.pixels, bytearray(new_width * new_height * 4)
  for y in range(new_height):
    sy = min(sh - 1, y * sh // new_height)
    for x in range(new_width):
      sx = min(sw - 1, x * sw // new_width)
      si, di = (sy * sw + sx) * 4, (y * new_width + x) * 4
      out[di:di + 4] = src[si:si + 4]
  image.pixels, image.width, image.height = bytes(out), new_width, new_height


def image_alpha_premultiply(image: Image):
  px = bytearray(image.pixels)
  for i in range(0, len(px), 4):
    a = px[i + 3]
    if a != 255:
      px[i] = px[i] * a // 255
      px[i + 1] = px[i + 1] * a // 255
      px[i + 2] = px[i + 2] * a // 255
  image.pixels = bytes(px)


def get_image_alpha_border(image: Image, threshold: float) -> Rectangle:
  limit = threshold * 255.0
  w, h = image.width, image.height
  alpha = image.pixels[3::4]
  x0, y0, x1, y1 = w, h, -1, -1
  for y in range(h):
    cols = [x for x, a in enumerate(alpha[y * w:(y + 1) * w]) if a > limit]
    if cols:
      y0 = min(y0, y)
      y1 = y
      x0 = min(x0, cols[0])
      x1 = max(x1, cols[-1])
  if x1 < 0:
    return Rectangle()
  return Rectangle(float(x0), float(y0), float(x1 - x0 + 1), float(y1 - y0 + 1))


def image_mipmaps(_image):
  return None


def unload_image(_image):
  return None


def get_pixel_data_size(width: int, height: int, _fmt: int = 7) -> int:
  return width * height * 4


def load_font(path: str) -> Font:
  from iqpilot.system.ui.soft.fonts import load_bmfont
  bf = load_bmfont(path)
  return Font(atlas=bf.atlas, base_size=bf.base_size, line_height=bf.line_height)


def decode_font_coverage(path: str):
  from iqpilot.system.ui.soft.fonts import decode_font_coverage as _decode
  return _decode(path)


def load_atlas_font(path: str, coverage=None) -> Font:
  from iqpilot.system.ui.soft.fonts import load_bmfont
  bf = load_bmfont(path, coverage)
  size = float(int(abs(bf.base_size)))
  font = Font(atlas=bf.atlas, base_size=size, line_height=size)
  font.glyphCount = bf.atlas.count
  return font


def load_font_ex(path: str, _size: int = 0, _chars=None, _count: int = 0) -> Font:
  return load_font(path)


_default_font_slot: list = []


def get_font_default() -> Font:
  if not _default_font_slot:
    _default_font_slot.append(Font(texture=Texture(b"\x00\x00\x00\x00", 1, 1)))
  return Backend._default_font or _default_font_slot[0]


def unload_font(_font):
  return None


def gen_image_font_atlas(*_a, **_k):
  return None


@_timed("text")
def draw_text_ex(font: Font, text: str, position: Vector2, font_size: float,
                 spacing: float, tint):
  if not hasattr(position, "x"): position = Vector2(position[0], position[1])
  x, y = Backend.xf(position.x, position.y)
  Backend.surface().draw_text(font.atlas, text, x, y, Backend.xs(font_size), _c(tint),
                              font.base_size, spacing)


@_timed("text")
def draw_text(text: str, x, y, font_size: float, color):
  if Backend._default_font is not None:
    draw_text_ex(Backend._default_font, text, Vector2(x, y), font_size, 0, color)


def measure_text_ex(font: Font, text: str, font_size: float, spacing: float) -> Vector2:
  width = Canvas.measure_text(font.atlas, text, font_size, font.base_size, spacing)
  return Vector2(width, font_size)


def measure_text(text: str, font_size: float) -> int:
  if Backend._default_font is None:
    return 0
  return int(measure_text_ex(Backend._default_font, text, font_size, 0).x)


@_timed("scissor")
def begin_scissor_mode(x, y, width, height):
  px, py = Backend.xf(x, y)
  Backend._scissor.append((px, py, Backend.xs(width), Backend.xs(height)))
  Backend.surface().begin_scissor_mode(px, py, Backend.xs(width), Backend.xs(height))


@_timed("scissor")
def end_scissor_mode():
  if Backend._scissor:
    Backend._scissor.pop()
  surface = Backend.surface()
  nested = bool(surface._clip_stack)
  surface.end_scissor_mode()
  if Backend._scissor and not nested:
    surface.begin_scissor_mode(*Backend._scissor[-1])


def rl_push_matrix():
  Backend._stack.append(("xform", Backend._xform))


def rl_pop_matrix():
  for i in range(len(Backend._stack) - 1, -1, -1):
    if Backend._stack[i][0] == "xform":
      Backend._xform = Backend._stack.pop(i)[1]
      return


def rl_translatef(dx, dy, _dz=0.0):
  sx, sy, tx, ty = Backend._xform
  Backend._xform = (sx, sy, tx + dx * sx, ty + dy * sy)


def rl_scalef(sx, sy, _sz=1.0):
  osx, osy, tx, ty = Backend._xform
  Backend._xform = (osx * sx, osy * sy, tx, ty)


def rl_rotatef(*_a):
  return None


def rl_draw_render_batch_active():
  return None


def matrix_ortho(left, right, bottom, top, near, far) -> Matrix:
  return Matrix()


_shader_id = [0]


def load_shader_from_memory(_vs: str, _fs: str) -> Shader:
  _shader_id[0] += 1
  return Shader(id=_shader_id[0])


def load_shader(_vs_path: str, _fs_path: str) -> Shader:
  return load_shader_from_memory("", "")


def unload_shader(_shader):
  return None


def get_shader_location(_shader, _name: str) -> int:
  return -1


def set_shader_value(*_a, **_k):
  return None


def set_shader_value_v(*_a, **_k):
  return None


def set_shader_value_texture(*_a, **_k):
  return None


def set_shader_value_matrix(*_a, **_k):
  return None


def begin_shader_mode(_shader):
  return None


def end_shader_mode():
  return None


@_timed("blend")
def begin_blend_mode(mode):
  _blend[0] = int(mode)


@_timed("blend")
def end_blend_mode():
  _blend[0] = BlendMode.BLEND_ALPHA


def _touch() -> tuple[float, float, bool]:
  st = Backend._touch_state
  if st is None:
    _refresh_touch()
    st = Backend._touch_state
  if st is None:
    return 0.0, 0.0, False
  return float(st.x), float(st.y), bool(st.pressed)


def _touch_edge(name: str) -> bool:
  st = Backend._touch_state
  if st is None:
    _refresh_touch()
    st = Backend._touch_state
  return bool(getattr(st, name, False)) if st is not None else False


def get_mouse_position() -> Vector2:
  x, y, _ = _touch()
  return Vector2(x, y)


def get_touch_position(slot: int = 0) -> Vector2:
  return get_mouse_position() if slot == 0 else Vector2(0.0, 0.0)


def get_mouse_x() -> int:
  return int(get_mouse_position().x)


def get_mouse_y() -> int:
  return int(get_mouse_position().y)


def get_touch_event_time() -> float:
  st = Backend._touch_state
  return float(getattr(st, "t", 0.0)) if st is not None else 0.0


def get_mouse_wheel_move() -> float:
  return 0.0


def is_mouse_button_down(button: int = 0) -> bool:
  return button == 0 and _touch()[2]


def is_mouse_button_pressed(button: int = 0) -> bool:
  return button == 0 and _touch_edge("just_pressed")


def is_mouse_button_released(button: int = 0) -> bool:
  return button == 0 and _touch_edge("just_released")


def is_key_pressed(_key: int) -> bool:
  return False


def is_key_released(_key: int) -> bool:
  return False


def is_key_down(_key: int) -> bool:
  return False


def get_key_pressed() -> int:
  return 0


def get_char_pressed() -> int:
  return 0


def check_collision_point_rec(point, rec: Rectangle) -> bool:
  if not hasattr(rec, "x"): rec = Rectangle(rec[0], rec[1], rec[2], rec[3])
  px, py = (point.x, point.y) if isinstance(point, Vector2) else (point[0], point[1])
  return rec.x <= px < rec.x + rec.width and rec.y <= py < rec.y + rec.height


def check_collision_recs(a: Rectangle, b: Rectangle) -> bool:
  if not hasattr(a, "x"): a = Rectangle(a[0], a[1], a[2], a[3])
  if not hasattr(b, "x"): b = Rectangle(b[0], b[1], b[2], b[3])
  return not (a.x + a.width <= b.x or b.x + b.width <= a.x or
              a.y + a.height <= b.y or b.y + b.height <= a.y)


def get_collision_rec(a: Rectangle, b: Rectangle) -> Rectangle:
  if not hasattr(a, "x"): a = Rectangle(a[0], a[1], a[2], a[3])
  if not hasattr(b, "x"): b = Rectangle(b[0], b[1], b[2], b[3])
  x0, y0 = max(a.x, b.x), max(a.y, b.y)
  x1, y1 = min(a.x + a.width, b.x + b.width), min(a.y + a.height, b.y + b.height)
  return Rectangle(x0, y0, max(0.0, x1 - x0), max(0.0, y1 - y0))


def color_to_int(color) -> int:
  c = _c(color)
  return (c.r << 24) | (c.g << 16) | (c.b << 8) | c.a


def color_to_hsv(color) -> Vector3:
  c = _c(color)
  r, g, b = c.r / 255.0, c.g / 255.0, c.b / 255.0
  mx, mn = max(r, g, b), min(r, g, b)
  d = mx - mn
  if d == 0:
    h = 0.0
  elif mx == r:
    h = 60.0 * (((g - b) / d) % 6)
  elif mx == g:
    h = 60.0 * (((b - r) / d) + 2)
  else:
    h = 60.0 * (((r - g) / d) + 4)
  return Vector3(h, 0.0 if mx == 0 else d / mx, mx)


def color_from_hsv(hue: float, saturation: float, value: float) -> _Color:
  h = (hue % 360.0) / 60.0
  c = value * saturation
  x = c * (1 - abs(h % 2 - 1))
  m = value - c
  r, g, b = [(c, x, 0), (x, c, 0), (0, c, x), (0, x, c), (x, 0, c), (c, 0, x)][int(h) % 6]
  return Color(int((r + m) * 255), int((g + m) * 255), int((b + m) * 255))


def fade(color, alpha: float) -> _Color:
  c = _c(color)
  return _Color(c.b, c.g, c.r, max(0, min(255, int(255 * alpha))))


def gui_set_style(control: int, prop: int, value):
  Backend._styles[(control, prop)] = value


def gui_get_style(control: int, prop: int):
  return Backend._styles.get((control, prop), 0)


def gui_label(rec: Rectangle, text: str):
  if not hasattr(rec, "x"): rec = Rectangle(rec[0], rec[1], rec[2], rec[3])
  font = Backend._gui_font or Backend._default_font
  if font is None:
    return
  size = Backend._styles.get((GuiControl.DEFAULT, GuiDefaultProperty.TEXT_SIZE), 20)
  wrap = Backend._styles.get((GuiControl.DEFAULT, GuiDefaultProperty.TEXT_WRAP_MODE), GuiTextWrapMode.TEXT_WRAP_NONE)
  if wrap == GuiTextWrapMode.TEXT_WRAP_NONE:
    _orig_draw_text_ex(font, text, Vector2(rec.x, rec.y), size, 0, WHITE)
    return
  packed = Backend._styles.get((GuiControl.DEFAULT, GuiControlProperty.TEXT_COLOR_NORMAL))
  color = WHITE if packed is None else _Color((packed >> 8) & 0xFF, (packed >> 16) & 0xFF, (packed >> 24) & 0xFF, packed & 0xFF)
  line_height = Backend._styles.get((GuiControl.DEFAULT, GuiDefaultProperty.TEXT_LINE_SPACING)) or size
  lines = _wrap_label_lines(font, text, size, rec.width, wrap == GuiTextWrapMode.TEXT_WRAP_CHAR)
  total = line_height * (len(lines) - 1) + size
  valign = Backend._styles.get((GuiControl.DEFAULT, GuiDefaultProperty.TEXT_ALIGNMENT_VERTICAL), GuiTextAlignmentVertical.TEXT_ALIGN_TOP)
  y = rec.y + {GuiTextAlignmentVertical.TEXT_ALIGN_MIDDLE: (rec.height - total) / 2,
               GuiTextAlignmentVertical.TEXT_ALIGN_BOTTOM: rec.height - total}.get(valign, 0)
  halign = Backend._styles.get((GuiControl.DEFAULT, GuiControlProperty.TEXT_ALIGNMENT), GuiTextAlignment.TEXT_ALIGN_LEFT)
  for line in lines:
    width = measure_text_ex(font, line, size, 0).x
    x = rec.x + {GuiTextAlignment.TEXT_ALIGN_CENTER: (rec.width - width) / 2,
                 GuiTextAlignment.TEXT_ALIGN_RIGHT: rec.width - width}.get(halign, 0)
    _orig_draw_text_ex(font, line, Vector2(x, y), size, 0, color)
    y += line_height


def _wrap_label_lines(font: Font, text: str, size: float, width: float, by_char: bool) -> list[str]:
  lines: list[str] = []
  for paragraph in text.split("\n"):
    tokens = list(paragraph) if by_char else paragraph.split(" ")
    joiner = "" if by_char else " "
    line = ""
    for token in tokens:
      candidate = token if not line else line + joiner + token
      if line and measure_text_ex(font, candidate, size, 0).x > width:
        lines.append(line)
        line = token
      else:
        line = candidate
    lines.append(line)
  return lines


KEY_NULL = KeyboardKey.KEY_NULL
KEY_BACKSPACE = KeyboardKey.KEY_BACKSPACE
KEY_DELETE = KeyboardKey.KEY_DELETE
KEY_RIGHT = KeyboardKey.KEY_RIGHT
KEY_LEFT = KeyboardKey.KEY_LEFT
KEY_DOWN = KeyboardKey.KEY_DOWN
KEY_UP = KeyboardKey.KEY_UP
KEY_HOME = KeyboardKey.KEY_HOME
KEY_END = KeyboardKey.KEY_END
KEY_ENTER = KeyboardKey.KEY_ENTER
KEY_TAB = KeyboardKey.KEY_TAB
KEY_ESCAPE = KeyboardKey.KEY_ESCAPE
KEY_SPACE = KeyboardKey.KEY_SPACE

Texture2D = Texture
DrawCircleGradient = draw_circle_gradient
_orig_draw_text_ex = draw_text_ex


RL_QUADS = 7
RL_TRIANGLES = 4
RL_LINES = 2


class FontType(_Enum):
  FONT_DEFAULT = 0
  FONT_BITMAP = 1
  FONT_SDF = 2


@_timed("trifan")
def draw_triangle_fan(points, count, color):
  col = _c(color)
  s = Backend.surface()
  out, g, n = _surface_points(points, count, s)
  if out is not None:
    s.draw_triangle_fan_xy(float_ptr(out),
                           n, [0.0, 1.0], [col, col], g)
    return
  pts = list(points)[:count]
  if len(pts) < 3:
    return
  first = pts[0]
  for a, b in zip(pts[1:], pts[2:]):
    draw_triangle(first if isinstance(first, Vector2) else Vector2(*first[:2]),
                  a if isinstance(a, Vector2) else Vector2(*a[:2]),
                  b if isinstance(b, Vector2) else Vector2(*b[:2]), color)


def rl_set_texture(texture_id: int):
  Backend._im_texture = texture_id or 0


def rl_begin(mode: int):
  Backend._im_mode = mode
  Backend._im_verts = []
  Backend._im_uvs = []


def rl_color4ub(r: int, g: int, b: int, a: int = 255):
  Backend._im_color = Color(r, g, b, a)


def rl_tex_coord2f(u: float, v: float):
  Backend._im_uvs.append((u, v))


def rl_vertex2f(x: float, y: float):
  Backend._im_verts.append((x, y))


def rl_end():
  verts, tex_id = Backend._im_verts, Backend._im_texture
  tint = Backend._im_color if Backend._im_color is not None else WHITE
  per = 4 if Backend._im_mode == RL_QUADS else 3
  tex = _texture_by_id(tex_id) if tex_id else None
  for i in range(0, len(verts) - per + 1, per):
    quad = verts[i:i + per]
    if tex is not None:
      xs = [p[0] for p in quad]
      ys = [p[1] for p in quad]
      draw_texture_pro(tex, Rectangle(0, 0, tex.width, tex.height),
                       Rectangle(min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys)),
                       Vector2(0, 0), 0.0, tint)
    else:
      pts = [Vector2(p[0], p[1]) for p in quad]
      draw_triangle(pts[0], pts[1], pts[2], tint)
      if per == 4:
        draw_triangle(pts[0], pts[2], pts[3], tint)
  Backend._im_verts = []
  Backend._im_uvs = []
  Backend._im_mode = 0


_texture_registry: dict[int, Texture] = {}


def _texture_by_id(tex_id: int):
  return _texture_registry.get(tex_id)


def is_render_texture_valid(rt) -> bool:
  return rt is not None and getattr(rt, "canvas", None) is not None


def image_format(image: Image, _fmt: int):
  image.format = _fmt


def image_flip_vertical(image: Image):
  row = image.width * 4
  px = image.pixels
  image.pixels = b"".join(px[y * row:(y + 1) * row] for y in range(image.height - 1, -1, -1))


def export_image(image: Image, path: str) -> bool:
  from PIL import Image as _PILImage
  im = _PILImage.frombytes("RGBA", (image.width, image.height), image.pixels)
  b, g, r, a = im.split()
  _PILImage.merge("RGBA", (r, g, b, a)).save(path)
  return True


def font_from_atlas(texture, base_size, recs, glyphs):
  if not recs or len(recs) != len(glyphs):
    raise ValueError("font glyphs and rectangles must have the same nonzero size")
  font = Font(texture=texture)
  font.baseSize = base_size
  font.glyphCount = len(glyphs)
  font.recs, font.glyphs = recs, glyphs
  return font


def unload_font_glyph_images(font):
  for glyph in font.glyphs or ():
    unload_image(glyph.image)
    glyph.image = Image()


class GlyphInfo:
  def __init__(self):
    self.value = self.offsetX = self.offsetY = self.advanceX = 0
    self.image = Image()


def _glyph_metrics(font, codepoint):
  metrics = font.atlas.glyphs
  return metrics.get(codepoint, metrics.get(ord("?"), (0, 0, 0, 0, 0, 0, 0)))


def get_glyph_info(font, codepoint):
  glyph = GlyphInfo()
  glyph.value = codepoint if codepoint in font.atlas.glyphs else ord("?")
  _, _, _, _, glyph.offsetX, glyph.offsetY, glyph.advanceX = _glyph_metrics(font, codepoint)
  return glyph


def get_glyph_atlas_rec(font, codepoint):
  x, y, width, height, *_ = _glyph_metrics(font, codepoint)
  return Rectangle(x, y, width, height)


_XF_ID = (1.0, 1.0, 0.0, 0.0)
_nat_canvas: list = [None]


def set_native_dl() -> bool:
  _nat_ok[0] = False
  _nat_want[0] = 0
  cv = Backend.canvas
  _nat_canvas[0] = cv
  if not isinstance(cv, Canvas):
    _nat_dl[0] = None
    return False
  try:
    from iqpilot.system.ui.soft.canvas import DisplayList
    _nat_dl[0] = DisplayList(cv)
  except Exception:
    _nat_dl[0] = None
    return False
  return True


def native_dl_active() -> bool:
  return _nat_dl[0] is not None


def _nat_invalidate() -> None:
  dl = _nat_dl[0]
  if dl is not None:
    dl.invalidate()


def _nat_begin() -> None:
  if _nat_canvas[0] is not Backend.canvas:
    set_native_dl()
  dl = _nat_dl[0]
  if dl is None:
    _nat_ok[0] = False
    return
  if _nat_want[0]:
    dl.reserve(_nat_want[0])
    _nat_want[0] = 0
  _nat_ok[0] = True
  _pos[0] = 0
  _cnt[0] = 0
  _nat_keep.clear()
  _nat_marks.clear()
  _mv[0] = dl.mv
  _lim[0] = dl.limit
  _nat_clear[0] = False
  _nat_depth[0] = 0
  _pblend[0] = BlendMode.BLEND_ALPHA


def _drop_leading_clear() -> None:
  mv = _mv[0]
  if _cnt[0] and mv[0] == _OP_CLEAR:
    end = _pos[0]
    mv[0:end - 12] = bytes(mv[12:end])
    _pos[0] = end - 12
    _cnt[0] -= 1
    _nat_clear[0] = False


def _native_end():
  dl = _nat_dl[0]
  epoch = _content_epoch[0]
  plane_moved = _plane_epoch[0] != Backend._last_plane
  hole = None
  if _nat_clear[0]:
    app = Backend.app
    h = getattr(app, "camera_hole", None) if app is not None else None
    if h is not None and app.camera is not None and app.camera_live and app.camera.latest() is not None:
      hole = tuple(h)
  dirty = _dirty_tex
  blind = bool(_blind_bumps) or (epoch != _epoch_seen[0] and not dirty)
  t = time.monotonic()
  try:
    out = dl.end(_pos[0], _cnt[0], blind=blind, epoch_same=epoch == Backend._last_epoch,
                 allow_plan=not _transient[0], hole=hole, limit=Backend.prev_damage,
                 bg=_bg_hole[0], last=_last_hole[0], dirty=tuple(dirty))
  except Exception:
    return None
  status = out.status
  if status < 0:
    return None
  Backend._last_frame = None
  Backend._last_epoch = epoch
  Backend._last_plane = _plane_epoch[0]
  del Backend._scissor[:]
  _nat_keep.clear()
  if status == 0:
    Backend._still = 0 if plane_moved else Backend._still + 1
    Backend._skipped += 1
    if plane_moved:
      Backend._planeonly += 1
    return True, (PLANE if plane_moved else STILL), None
  Backend._still = 0
  Backend._drawn += 1
  _bg_hole[0] = tuple(out.bg) if out.bg_valid else None
  _last_hole[0] = tuple(out.last) if out.last_valid else None
  rows = None
  if status == 2:
    rows = [tuple(out.rect[i]) for i in range(out.nrect)]
    _partial_n[0] += 1
    _partial_n[1] += out.area_frac
  else:
    from iqpilot.system.ui.soft.canvas import DL_WHY
    why = DL_WHY[out.why]
    if why is not None and why != "plan off":
      _full_why[why] = _full_why.get(why, 0) + 1
  _epoch_seen[0] = epoch
  _dirty_tex.clear()
  if _blind_bumps:
    _blind_bumps.clear()
  _replay[0] = time.monotonic() - t
  return False, DRAWN, rows


def _col(c):
  try:
    return c.b | c.g << 8 | c.r << 16 | c.a << 24
  except AttributeError:
    c = _c(c)
    return c.b | c.g << 8 | c.r << 16 | c.a << 24


_H = "<BBHI"
_P_CLEAR = struct.Struct(_H + "I").pack_into
_P_HOLE = struct.Struct(_H + "4d").pack_into
_P_RECT = struct.Struct(_H + "4dI").pack_into
_P_RRECT = struct.Struct(_H + "5dI").pack_into
_P_RRECT_LINES = struct.Struct(_H + "6dI").pack_into
_P_RECT_LINES = struct.Struct(_H + "5dI").pack_into
_P_GRAD = struct.Struct(_H + "4dII").pack_into
_P_CIRCLE = struct.Struct(_H + "3dI").pack_into
_P_QUAD = struct.Struct(_H + "4dI").pack_into
_P_LINE = struct.Struct(_H + "5dI").pack_into
_P_SC_BEGIN = struct.Struct(_H + "4d").pack_into
_P_SC_END = struct.Struct(_H).pack_into
_P_TEXT = struct.Struct(_H + "4dIIQQ").pack_into
_P_TEXTURE = struct.Struct(_H + "8dIIQQ").pack_into
_P_STRIP_HEAD = struct.Struct(_H + "II4f").pack_into
_P_STOPS2 = struct.Struct("<2f2I").pack_into
_P_TRI = struct.Struct(_H + "II4f6f2f2I").pack_into
_OP_CLEAR, _OP_HOLE, _OP_RECT, _OP_RRECT, _OP_RRECT_LINES, _OP_RECT_LINES, _OP_GRAD_V, _OP_GRAD_H = 1, 2, 3, 4, 5, 6, 7, 8
_OP_CIRCLE, _OP_RING, _OP_ELLIPSE, _OP_LINE, _OP_STRIP, _OP_FAN, _OP_TEXT, _OP_TEXTURE, _OP_SC_BEGIN, _OP_SC_END = 9, 10, 11, 12, 13, 14, 15, 16, 17, 18
_OP_GRAD_H_MUL = 19


def _n_clear(color):
  p = _pos[0]
  if p > _lim[0]:
    return False
  _P_CLEAR(_mv[0], p, _OP_CLEAR, 0, 12, 0, _col(color))
  _pos[0] = p + 12
  _cnt[0] += 1
  _nat_clear[0] = True
  return True


def _n_hole(x0, y0, x1, y1):
  p = _pos[0]
  if p > _lim[0]:
    return False
  _P_HOLE(_mv[0], p, _OP_HOLE, 0, 40, 0, x0, y0, x1, y1)
  _pos[0] = p + 40
  _cnt[0] += 1
  return True


def _rect_of(rec):
  try:
    return rec.x, rec.y, rec.width, rec.height
  except AttributeError:
    return rec[0], rec[1], rec[2], rec[3]


def _pt_of(v):
  try:
    return v.x, v.y
  except AttributeError:
    return v[0], v[1]


def _n_rect(x, y, width, height, color):
  p = _pos[0]
  if p > _lim[0]:
    return False
  _P_RECT(_mv[0], p, _OP_RECT, 0, 44, 0, x, y, width, height, _col(color))
  _pos[0] = p + 44
  _cnt[0] += 1
  return True


def _n_rect_rec(rec, color):
  p = _pos[0]
  if p > _lim[0]:
    return False
  x, y, w, h = _rect_of(rec)
  _P_RECT(_mv[0], p, _OP_RECT, 0, 44, 0, x, y, w, h, _col(color))
  _pos[0] = p + 44
  _cnt[0] += 1
  return True


def _n_rect_v(position, size, color):
  x, y = _pt_of(position)
  w, h = _pt_of(size)
  return _n_rect(x, y, w, h, color)


def _n_rounded(rec, roundness, segments, color):
  p = _pos[0]
  if p > _lim[0]:
    return False
  x, y, w, h = _rect_of(rec)
  radius = roundness * min(w, h) * 0.5
  _P_RRECT(_mv[0], p, _OP_RRECT, 0, 52, 0, x, y, w, h, radius, _col(color))
  _pos[0] = p + 52
  _cnt[0] += 1
  return True


def _n_rounded_lines(rec, roundness, segments, thick, color):
  p = _pos[0]
  if p > _lim[0]:
    return False
  x, y, w, h = _rect_of(rec)
  thick = max(0.0, float(thick))
  radius = max(0.0, min(roundness, 1.0)) * min(w, h) * 0.5
  _P_RRECT_LINES(_mv[0], p, _OP_RRECT_LINES, 0, 60, 0, x - thick, y - thick, w + 2 * thick, h + 2 * thick,
                 radius + thick if radius > 0 else 0.0, thick, _col(color))
  _pos[0] = p + 60
  _cnt[0] += 1
  return True


def _n_rect_lines_ex(rec, thick, color):
  p = _pos[0]
  if p > _lim[0]:
    return False
  x, y, w, h = _rect_of(rec)
  _P_RECT_LINES(_mv[0], p, _OP_RECT_LINES, 0, 52, 0, x, y, w, h, thick, _col(color))
  _pos[0] = p + 52
  _cnt[0] += 1
  return True


def _n_rect_lines(x, y, width, height, color):
  p = _pos[0]
  if p > _lim[0]:
    return False
  _P_RECT_LINES(_mv[0], p, _OP_RECT_LINES, 0, 52, 0, x, y, width, height, 1.0, _col(color))
  _pos[0] = p + 52
  _cnt[0] += 1
  return True


def _n_grad_v(x, y, width, height, top, bottom):
  p = _pos[0]
  if p > _lim[0]:
    return False
  _P_GRAD(_mv[0], p, _OP_GRAD_V, 0, 48, 0, x, y, width, height, _col(top), _col(bottom))
  _pos[0] = p + 48
  _cnt[0] += 1
  return True


def _n_block_begin(rt):
  _nat_depth[0] += 1
  return True


def _n_block_end():
  _nat_depth[0] -= 1
  return _nat_depth[0] >= 0


def _n_blend_begin(mode):
  _pblend[0] = int(mode)
  return True


def _n_blend_end():
  _pblend[0] = BlendMode.BLEND_ALPHA
  return True


def _n_circle_gradient(center, radius, inner, outer):
  cx, cy = (center.x, center.y) if isinstance(center, Vector2) else (center[0], center[1])
  i_c, o_c = _c(inner), _c(outer)
  steps = max(1, int(radius / 2))
  for k in range(steps, 0, -1):
    t = k / steps
    col = _Color(int(i_c.b + (o_c.b - i_c.b) * t), int(i_c.g + (o_c.g - i_c.g) * t),
                 int(i_c.r + (o_c.r - i_c.r) * t), int(i_c.a + (o_c.a - i_c.a) * t))
    if not _n_circle(cx, cy, radius * t, col):
      return False
  return True


def _n_grad_ex(rec, top_left, bottom_left, bottom_right, top_right):
  if not hasattr(rec, "x"):
    rec = Rectangle(rec[0], rec[1], rec[2], rec[3])
  tl, bl, br, tr = _c(top_left), _c(bottom_left), _c(bottom_right), _c(top_right)
  rows = max(1, int(rec.height))
  for i in range(rows):
    t = i / rows
    left = _Color(int(tl.b + (bl.b - tl.b) * t), int(tl.g + (bl.g - tl.g) * t),
                  int(tl.r + (bl.r - tl.r) * t), int(tl.a + (bl.a - tl.a) * t))
    right = _Color(int(tr.b + (br.b - tr.b) * t), int(tr.g + (br.g - tr.g) * t),
                   int(tr.r + (br.r - tr.r) * t), int(tr.a + (br.a - tr.a) * t))
    if not _n_grad_h(rec.x, rec.y + i, rec.width, 1, left, right):
      return False
  return True


def _n_spline(points, count, thick, color):
  pts = list(points)[:count]
  for a, b in zip(pts, pts[1:]):
    pa = a if isinstance(a, Vector2) else Vector2(a[0], a[1])
    pb = b if isinstance(b, Vector2) else Vector2(b[0], b[1])
    if not _n_line_ex(pa, pb, thick, color):
      return False
  return True


def _n_polyline_layers(points, layers):
  pts = points.tolist()
  for thick, color in layers:
    for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
      p = _pos[0]
      if p > _lim[0]:
        return False
      _P_LINE(_mv[0], p, _OP_LINE, 0, 52, 0, x0, y0, x1, y1, thick * 1.0, _col(color))
      _pos[0] = p + 52
      _cnt[0] += 1
  return True


def _n_poly(center, sides, radius, rotation, color):
  if not hasattr(center, "x"):
    center = Vector2(center[0], center[1])
  pts = []
  for i in range(max(3, sides)):
    a = math.radians(rotation + i * 360.0 / sides)
    pts.append(Vector2(center.x + math.cos(a) * radius, center.y + math.sin(a) * radius))
  for i in range(1, len(pts) - 1):
    if not _n_triangle(pts[0], pts[i], pts[i + 1], color):
      return False
  return True


def _n_fps(x, y):
  if Backend._default_font is None:
    return True
  return _n_text_ex(Backend._default_font, f"{int(Backend._fps)} FPS", Vector2(x, y), 20, 0, GREEN)


def _n_grad_h(x, y, width, height, left, right):
  p = _pos[0]
  if p > _lim[0]:
    return False
  if _pblend[0] == BlendMode.BLEND_MULTIPLIED:
    op = _OP_GRAD_H_MUL
  elif _pblend[0] == BlendMode.BLEND_ALPHA:
    op = _OP_GRAD_H
  else:
    return False
  _P_GRAD(_mv[0], p, op, 0, 48, 0, x, y, width, height, _col(left), _col(right))
  _pos[0] = p + 48
  _cnt[0] += 1
  return True


def _n_circle(center_x, center_y, radius, color):
  p = _pos[0]
  if p > _lim[0]:
    return False
  _P_CIRCLE(_mv[0], p, _OP_CIRCLE, 0, 36, 0, center_x, center_y, radius, _col(color))
  _pos[0] = p + 36
  _cnt[0] += 1
  return True


def _n_circle_v(center, radius, color):
  x, y = _pt_of(center)
  return _n_circle(x, y, radius, color)


def _n_circle_lines(center_x, center_y, radius, color):
  p = _pos[0]
  if p > _lim[0]:
    return False
  r = radius * 1.0
  _P_QUAD(_mv[0], p, _OP_RING, 0, 44, 0, center_x, center_y, max(0.0, r - 1.0), r, _col(color))
  _pos[0] = p + 44
  _cnt[0] += 1
  return True


def _n_ellipse(center_x, center_y, radius_h, radius_v, color):
  p = _pos[0]
  if p > _lim[0]:
    return False
  _P_QUAD(_mv[0], p, _OP_ELLIPSE, 0, 44, 0, center_x, center_y, radius_h * 1.0, radius_v * 1.0, _col(color))
  _pos[0] = p + 44
  _cnt[0] += 1
  return True


def _n_ring(center, inner_radius, outer_radius, start_angle, end_angle, segments, color):
  p = _pos[0]
  if p > _lim[0]:
    return False
  x, y = _pt_of(center)
  _P_QUAD(_mv[0], p, _OP_RING, 0, 44, 0, x, y, inner_radius * 1.0, outer_radius * 1.0, _col(color))
  _pos[0] = p + 44
  _cnt[0] += 1
  return True


def _n_line_ex(start, end, thick, color):
  p = _pos[0]
  if p > _lim[0]:
    return False
  x0, y0 = _pt_of(start)
  x1, y1 = _pt_of(end)
  _P_LINE(_mv[0], p, _OP_LINE, 0, 52, 0, x0, y0, x1, y1, thick * 1.0, _col(color))
  _pos[0] = p + 52
  _cnt[0] += 1
  return True


def _n_line(start_x, start_y, end_x, end_y, color):
  p = _pos[0]
  if p > _lim[0]:
    return False
  _P_LINE(_mv[0], p, _OP_LINE, 0, 52, 0, start_x, start_y, end_x, end_y, 1.0, _col(color))
  _pos[0] = p + 52
  _cnt[0] += 1
  return True


def _n_scissor_begin(x, y, width, height):
  p = _pos[0]
  if p > _lim[0]:
    return False
  _P_SC_BEGIN(_mv[0], p, _OP_SC_BEGIN, 0, 40, 0, x, y, width, height)
  _pos[0] = p + 40
  _cnt[0] += 1
  return True


def _n_scissor_end():
  p = _pos[0]
  if p > _lim[0]:
    return False
  _P_SC_END(_mv[0], p, _OP_SC_END, 0, 8, 0)
  _pos[0] = p + 8
  _cnt[0] += 1
  return True


def _n_triangle(v1, v2, v3, color):
  p = _pos[0]
  if p + 128 > _lim[0]:
    return False
  cv = Backend.canvas
  x1, y1 = _pt_of(v1)
  x2, y2 = _pt_of(v2)
  x3, y3 = _pt_of(v3)
  c = _col(color)
  if cv.rot:
    pw = cv._pw
    x1, y1, x2, y2, x3, y3 = pw - y1, x1, pw - y2, x2, pw - y3, x3
    g = (pw - 0.0, 0.0, pw - 1.0, 0.0)
  else:
    g = _PLAIN_GRADIENT
  _P_TRI(_mv[0], p, _OP_STRIP, 1, 32, 40, 3, 2, *g, x1, y1, x2, y2, x3, y3, 0.0, 1.0, c, c)
  _pos[0] = p + 72
  _cnt[0] += 1
  return True


def _raw_points(points, count):
  _np = _numpy()
  a = points if isinstance(points, _np.ndarray) else None
  if a is None:
    first = points[0] if len(points) else None
    if isinstance(first, Vector2):
      a = _np.fromiter((v for p in points for v in (p.x, p.y)), dtype=_np.float32,
                       count=2 * len(points)).reshape(-1, 2)
    else:
      a = _np.asarray(points, dtype=_np.float32)
  if a.ndim != 2 or a.shape[1] != 2:
    return None, 0
  n = min(int(count), a.shape[0])
  if n < 3:
    return None, 0
  if a.dtype != _np.float32 or not a.flags.c_contiguous:
    a = _np.ascontiguousarray(a[:n], dtype=_np.float32)
  return a, n


def _pack_strip(op, a, n, stops, fills, g):
  p = _pos[0]
  ns = len(stops)
  nb = n * 8
  total = 32 + nb + ns * 8
  if p + total + 64 > _lim[0]:
    _nat_want[0] = max(_nat_want[0], (p + total) * 2 + (1 << 16))
    return False
  mv = _mv[0]
  _P_STRIP_HEAD(mv, p, op, 0, 32, nb + ns * 8, n, ns, *g)
  q = p + 32
  mv[q:q + nb] = memoryview(a).cast("B")[:nb]
  q += nb
  if ns == 2:
    _P_STOPS2(mv, q, stops[0], stops[1], _col(fills[0]), _col(fills[1]))
  else:
    struct.pack_into("<%df" % ns, mv, q, *stops)
    q += ns * 4
    struct.pack_into("<%dI" % ns, mv, q, *[_col(c) for c in fills])
  _pos[0] = p + total
  _cnt[0] += 1
  return True


_PLAIN_GRADIENT = (0.0, 0.0, 0.0, 1.0)


def _plain_gradient():
  cv = Backend.canvas
  if cv.rot:
    return (*cv._pt(0.0, 0.0), *cv._pt(0.0, 1.0))
  return _PLAIN_GRADIENT


def _n_strip_shaded(points, count, origin_rect, color=None, gradient=None):
  a, n = _raw_points(points, count)
  if a is None:
    return True
  s = Backend.canvas
  cols = getattr(gradient, "colors", None)
  if cols:
    pairs = sorted(zip([float(v) for v in gradient.stops], [_c(c) for c in cols]), key=lambda kv: kv[0])
    stops = [max(0.0, min(1.0, kv[0])) for kv in pairs]
    fills = [kv[1] for kv in pairs]
    x0 = origin_rect.x + gradient.start[0] * origin_rect.width
    y0 = origin_rect.y + gradient.start[1] * origin_rect.height
    x1 = origin_rect.x + gradient.end[0] * origin_rect.width
    y1 = origin_rect.y + gradient.end[1] * origin_rect.height
    a0 = (x0, y0)
    a1 = (x1, y1)
    if s.rot:
      a0, a1 = s._pt(*a0), s._pt(*a1)
    g = (a0[0], a0[1], a1[0], a1[1])
  else:
    col = _c(color if color is not None else WHITE)
    stops, fills = [0.0, 1.0], [col, col]
    g = _plain_gradient()
  return _pack_strip(_OP_STRIP, a, n, stops, fills, g)


def _n_strip(points, count, color):
  col = _c(color)
  a, n = _raw_points(points, count)
  if a is None:
    return False
  return _pack_strip(_OP_STRIP, a, n, _STOPS, [col, col], _plain_gradient())


def _n_fan(points, count, color):
  col = _c(color)
  a, n = _raw_points(points, count)
  if a is None:
    return False
  return _pack_strip(_OP_FAN, a, n, _STOPS, [col, col], _plain_gradient())


_STOPS = [0.0, 1.0]


def _pack_text(font, text, x, y, size, spacing, tint):
  p = _pos[0]
  atlas = font.atlas
  data = text.encode("utf-32-le")
  nb = len(data)
  if p + 64 + nb > _lim[0]:
    _nat_want[0] = max(_nat_want[0], (p + 64 + nb) * 2 + (1 << 16))
    return False
  rot = Backend.canvas.rot
  try:
    addr = atlas._dl_refs[rot][1]
  except (AttributeError, KeyError):
    from iqpilot.system.ui.soft.canvas import atlas_ref
    addr = atlas_ref(atlas, rot)
  base = font.base_size
  size = size * 1.0
  mv = _mv[0]
  _P_TEXT(mv, p, _OP_TEXT, 0, 64, nb, x, y, size / base if base else 1.0, spacing, _col(tint), nb >> 2, id(atlas), addr)
  mv[p + 64:p + 64 + nb] = data
  _pos[0] = p + 64 + nb
  _cnt[0] += 1
  return True


def _n_text_ex(font, text, position, font_size, spacing, tint):
  x, y = _pt_of(position)
  return _pack_text(font, text, x, y, font_size, spacing, tint)


def _n_text(text, x, y, font_size, color):
  font = Backend._default_font
  if font is None:
    return True
  return _pack_text(font, text, x, y, font_size, 0, color)


def _pack_texture(orig, tex, x, y, w, h, sx, sy, sw, sh, alpha):
  p = _pos[0]
  if p > _lim[0]:
    return False
  try:
    addr = tex._dl_addr
  except AttributeError:
    addr = tex._dl_addr = ctypes.addressof(tex.bitmap)
  if tex is not orig:
    _nat_keep.append(tex)
  _P_TEXTURE(_mv[0], p, _OP_TEXTURE, 0, 96, 0, x, y, w, h, sx, sy, sw, sh, alpha, getattr(orig, "_gen", 0), id(orig), addr)
  _pos[0] = p + 96
  _cnt[0] += 1
  return True


def _alpha(tint):
  return 255 if tint is None else _c(tint).a


def _n_texture(texture, x, y, tint=None):
  return _pack_texture(texture, texture, x, y, texture.width, texture.height, 0, 0, 0, 0, _alpha(tint))


def _n_texture_v(texture, position, tint=None):
  x, y = _pt_of(position)
  return _pack_texture(texture, texture, x, y, texture.width, texture.height, 0, 0, 0, 0, _alpha(tint))


def _n_texture_ex(texture, position, rotation, scale, tint=None):
  x, y = _pt_of(position)
  w = texture.width * scale * 1.0
  h = texture.height * scale * 1.0
  return _pack_texture(texture, _scaled(texture, w, h), x, y, w, h, 0, 0, 0, 0, _alpha(tint))


def _n_texture_pro(texture, source, dest, origin, rotation, tint=None):
  ox, oy = _pt_of(origin)
  sx, sy, sw, sh = _rect_of(source)
  dx, dy, dw, dh = _rect_of(dest)
  part = _cropped(texture, Rectangle(sx, sy, sw, sh))
  if part is None:
    return True
  w, h = dw * 1.0, dh * 1.0
  return _pack_texture(texture, _scaled(part, w, h), dx - ox, dy - oy, w, h, sx, sy, sw, sh, _alpha(tint))


@_timed("native")
def draw_native_ops(blob, count, keep=None):
  s = Backend.surface()
  data = (ctypes.c_uint8 * len(blob)).from_buffer_copy(blob)
  from iqpilot.system.ui.soft.canvas import _bind
  lib = _bind()
  lib.iq_ops_exec(ctypes.byref(s._s), s.rot, s._pw, s._ph, data, len(blob), count)


def _n_native_ops(blob, count, keep=None):
  p = _pos[0]
  end = p + len(blob)
  if end > _lim[0]:
    return False
  _mv[0][p:end] = blob
  _pos[0] = end
  _cnt[0] += count
  if keep is not None:
    _nat_keep.append(keep)
  return True


def _attach_packers() -> None:
  for name, packer in (
      ("begin_texture_mode", _n_block_begin), ("end_texture_mode", _n_block_end),
      ("begin_blend_mode", _n_blend_begin), ("end_blend_mode", _n_blend_end),
      ("draw_circle_gradient", _n_circle_gradient), ("draw_rectangle_gradient_ex", _n_grad_ex),
      ("draw_spline_linear", _n_spline), ("draw_polyline_layers", _n_polyline_layers),
      ("draw_poly", _n_poly), ("draw_fps", _n_fps),
      ("clear_background", _n_clear), ("clear_camera_hole", _n_hole), ("draw_rectangle", _n_rect),
      ("draw_rectangle_rec", _n_rect_rec), ("draw_rectangle_v", _n_rect_v), ("draw_rectangle_rounded", _n_rounded),
      ("draw_rectangle_rounded_lines_ex", _n_rounded_lines), ("draw_rectangle_lines_ex", _n_rect_lines_ex),
      ("draw_rectangle_lines", _n_rect_lines), ("draw_rectangle_gradient_v", _n_grad_v),
      ("draw_rectangle_gradient_h", _n_grad_h), ("draw_circle", _n_circle), ("draw_circle_v", _n_circle_v),
      ("draw_circle_lines", _n_circle_lines), ("draw_ellipse", _n_ellipse), ("draw_ring", _n_ring),
      ("draw_line_ex", _n_line_ex), ("draw_line", _n_line), ("draw_triangle", _n_triangle),
      ("draw_triangle_strip_shaded", _n_strip_shaded), ("draw_triangle_strip", _n_strip),
      ("draw_triangle_fan", _n_fan), ("draw_text_ex", _n_text_ex), ("draw_text", _n_text),
      ("draw_texture", _n_texture), ("draw_texture_v", _n_texture_v), ("draw_texture_ex", _n_texture_ex),
      ("draw_texture_pro", _n_texture_pro), ("draw_native_ops", _n_native_ops)):
    _pack_slots[name][0] = packer
  _pack_slots["begin_scissor_mode"][0] = _n_scissor_begin
  _pack_slots["end_scissor_mode"][0] = _n_scissor_end


_attach_packers()
