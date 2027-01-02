"""
Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms
"""

import atexit
import hashlib
import os
import queue
import time
import signal
import struct
import sys
import tempfile
import raylib_nb as rl
import threading
import platform
import subprocess
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from collections.abc import Callable
from collections import deque
from dataclasses import dataclass
from enum import IntEnum, StrEnum
from pathlib import Path
from typing import NamedTuple
from importlib.resources import as_file, files
from iqpilot.common.boot_phase import mark as _boot_phase
from iqpilot.system.ui.lib.device import EGL_DMA_BUF_SUPPORTED, PC, force_small_ui, get_device_type
from iqpilot.system.ui.lib.multilang import multilang
from iqpilot.common.realtime import place_worker

from iqpilot.system.ui.lib.screen_recorder import ScreenRecorder
from iqpilot.system.ui.lib.screen_recorder import FrameCapture, LiveUiStreamer

_UI_MODE_IQ = os.getenv("IQPILOT_UI", "1") == "1"

_PROBE_FS = 20
_PROBE_MARGIN = 10
_PROBE_COLOR = rl.Color(0x12, 0x97, 0x91, 0xFF)

_DEFAULT_FPS = int(os.getenv("FPS", 60))


class _LazyCloudlog:
  def __getattr__(self, name):
    from iqpilot.common.swaglog import cloudlog as real

    globals()["cloudlog"] = real
    return getattr(real, name)


cloudlog = _LazyCloudlog()
_RAYLIB_BENIGN_WARNINGS = (
  "SetWindowState() not available on target platform",
  "GetCurrentMonitor() not implemented on target platform",
  "GetMonitorRefreshRate() not implemented on target platform",
  "Failed to initialize color correction",
)
FPS_LOG_INTERVAL = 5
FPS_CRITICAL_THRESHOLD = 0.5
MOUSE_THREAD_RATE = 140
INPUT_IDLE_WAKE_S = 0.05
MAX_TOUCH_SLOTS = 2
TOUCH_HISTORY_TIMEOUT = 3.0

BIG_UI = os.getenv("BIG", "0") == "1"
SMALL_UI = os.getenv("SMALL", "0") == "1"
ENABLE_VSYNC = os.getenv("ENABLE_VSYNC", "1") != "0"
SCREEN_OFF_POLL_HZ = 20
VSYNC_REAPPLY_INTERVAL = float(os.getenv("VSYNC_REAPPLY_INTERVAL", "1.0"))
DISPLAY_SYNC_BEFORE_SWAP = os.getenv("UI_DISPLAY_SYNC_BEFORE_SWAP", "1" if not PC else "0") != "0"
SHOW_FPS = os.getenv("SHOW_FPS") == "1"
SHOW_TEMP_FPS = os.getenv("SHOW_TEMP_FPS") == "1"
SHOW_TOUCHES = os.getenv("SHOW_TOUCHES") == "1"
STRICT_MODE = os.getenv("STRICT_MODE") == "1"
SCALE = float(os.getenv("SCALE", "1.0"))
GRID_SIZE = int(os.getenv("GRID", "0"))
PROFILE_RENDER = int(os.getenv("PROFILE_RENDER", "0"))
PROFILE_STATS = int(os.getenv("PROFILE_STATS", "100"))
FRAME_TRACE = int(os.getenv("UI_FRAME_TRACE", "0"))
RECORD = os.getenv("RECORD") == "1"
RECORD_OUTPUT = str(Path(os.getenv("RECORD_OUTPUT", "output")).with_suffix(".mp4"))
RECORD_BITRATE = os.getenv("RECORD_BITRATE", "")
RECORD_SPEED = int(os.getenv("RECORD_SPEED", "1"))
OFFSCREEN = os.getenv("OFFSCREEN") == "1"

GL_VERSION = """
#version 300 es
precision highp float;
"""
if platform.system() == "Darwin":
  GL_VERSION = """
    #version 330 core
  """

BURN_IN_MODE = "BURN_IN" in os.environ
BURN_IN_VERTEX_SHADER = GL_VERSION + """
in vec3 vertexPosition;
in vec2 vertexTexCoord;
uniform mat4 mvp;
out vec2 fragTexCoord;
void main() {
  fragTexCoord = vertexTexCoord;
  gl_Position = mvp * vec4(vertexPosition, 1.0);
}
"""
BURN_IN_FRAGMENT_SHADER = GL_VERSION + """
in vec2 fragTexCoord;
uniform sampler2D texture0;
out vec4 fragColor;
void main() {
  vec4 sampled = texture(texture0, fragTexCoord);
  float intensity = sampled.b;
  // Map blue intensity to green -> yellow -> red to highlight burn-in risk.
  vec3 start = vec3(0.0, 1.0, 0.0);
  vec3 middle = vec3(1.0, 1.0, 0.0);
  vec3 end = vec3(1.0, 0.0, 0.0);
  vec3 gradient = mix(start, middle, clamp(intensity * 2.0, 0.0, 1.0));
  gradient = mix(gradient, end, clamp((intensity - 0.5) * 2.0, 0.0, 1.0));
  fragColor = vec4(gradient, sampled.a);
}
"""

DEFAULT_TEXT_SIZE = 60
DEFAULT_TEXT_COLOR = rl.Color(255, 255, 255, int(255 * 0.9))

FONT_SCALE = 1.242 if BIG_UI else 1.16

ASSETS_DIR = files("iqpilot.talos").joinpath("assets")
FONT_DIR = ASSETS_DIR.joinpath("fonts")
UI_IMAGE_CACHE_DIR = "/data/iq-cache/ui-images"


class FontWeight(StrEnum):
  LIGHT = "Inter-Light.fnt"
  NORMAL = "Inter-Regular.fnt" if BIG_UI else "Inter-Medium.fnt"
  MEDIUM = "Inter-Medium.fnt"
  BOLD = "Oxanium-SemiBold.fnt"
  BODY_BOLD = "Inter-Bold.fnt"
  SEMI_BOLD = "Inter-SemiBold.fnt"
  UNIFONT = "unifont.fnt"
  AUDIOWIDE = "Audiowide-Regular.fnt"
  SYNCOPATE = "Syncopate-Regular.fnt"

  DISPLAY_REGULAR = "Inter-Regular.fnt"
  ROMAN = "Inter-Regular.fnt"
  DISPLAY = "Oxanium-SemiBold.fnt"


class TextAlignment(IntEnum):
  LEFT = 0
  CENTER = 1
  RIGHT = 2


class TextAlignmentVertical(IntEnum):
  TOP = 0
  MIDDLE = 1
  BOTTOM = 2


FONT_SOURCE_FILES = {
  FontWeight.LIGHT: "Inter-Light.ttf",
  FontWeight.NORMAL: "Inter-Regular.ttf" if BIG_UI else "Inter-Medium.ttf",
  FontWeight.MEDIUM: "Inter-Medium.ttf",
  FontWeight.BOLD: "Oxanium-SemiBold.ttf",
  FontWeight.BODY_BOLD: "Inter-Bold.ttf",
  FontWeight.SEMI_BOLD: "Inter-SemiBold.ttf",
  FontWeight.UNIFONT: "unifont.otf",
  FontWeight.AUDIOWIDE: "Audiowide-Regular.ttf",
  FontWeight.SYNCOPATE: "Syncopate-Regular.ttf",
  FontWeight.DISPLAY_REGULAR: "Inter-Regular.ttf",
  FontWeight.ROMAN: "Inter-Regular.ttf",
}


def font_fallback(font: rl.Font, text: str = "") -> rl.Font:
  if multilang.requires_unifont():
    return gui_app.font(FontWeight.UNIFONT)
  display = gui_app._fonts.get(FontWeight.DISPLAY)
  if display is not None and not text.isascii() and font.texture.id == display.texture.id:
    if any(not char.isascii() and rl.get_glyph_info(font, ord(char)).value != ord(char) for char in text):
      return gui_app.font(FontWeight.BODY_BOLD)
  return font


def _font_from_bmfont(fnt_path: Path, texture) -> rl.Font:
  base_size = 0
  chars = []
  for line in fnt_path.read_text(encoding="utf-8").splitlines():
    fields = line.split()
    if not fields:
      continue
    kv = dict(f.split("=", 1) for f in fields[1:] if "=" in f)
    if fields[0] == "info":
      base_size = abs(int(kv.get("size", "0")))
    elif fields[0] == "char":
      chars.append(kv)
  count = len(chars)
  recs = [rl.Rectangle() for _ in range(count)]
  glyphs = [rl.GlyphInfo() for _ in range(count)]
  for i, kv in enumerate(chars):
    recs[i].x = float(kv["x"])
    recs[i].y = float(kv["y"])
    recs[i].width = float(kv["width"])
    recs[i].height = float(kv["height"])
    glyphs[i].value = int(kv["id"])
    glyphs[i].offsetX = int(kv["xoffset"])
    glyphs[i].offsetY = int(kv["yoffset"])
    glyphs[i].advanceX = int(kv["xadvance"])
  return rl.font_from_atlas(texture, base_size, recs, glyphs)


def _input_nodes_readable() -> bool:
  try:
    names = [n for n in os.listdir("/dev/input") if n.startswith("event")]
  except OSError:
    return False
  return bool(names) and all(os.access(f"/dev/input/{n}", os.R_OK) for n in names)


def _load_atlas_with_mipmaps(png_path: Path):
  try:
    os.sched_setaffinity(0, {0, 1, 2, 3})
  except (AttributeError, OSError):
    pass
  image = rl.load_image(png_path.as_posix())
  if hasattr(rl, "image_mipmaps"):
    rl.image_mipmaps(image)
  return image


def _decode_font_coverage(png_path: Path):
  try:
    os.sched_setaffinity(0, {0, 1, 2, 3})
  except (AttributeError, OSError):
    pass
  return rl.decode_font_coverage(png_path.as_posix())


def _submit_atlas_decode(weights):
  import PIL.Image
  decode = _decode_font_coverage if hasattr(rl, "load_atlas_font") else _load_atlas_with_mipmaps
  PIL.Image.preinit()
  fspath = font_dir()
  paths = {str(w): fspath / Path(str(w)).with_suffix(".png").name
           for w in weights if w != FontWeight.UNIFONT and (fspath / w).is_file()}
  pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="atlas")
  return pool, {key: pool.submit(decode, path) for key, path in paths.items()}


_prewarm_pool = None
_prewarm_futures = None
_font_dir_path: tuple[Path, Path] | None = None


def font_dir() -> Path:
  global _font_dir_path
  if _font_dir_path is None or _font_dir_path[0] != FONT_DIR:
    stack = ExitStack()
    atexit.register(stack.close)
    _font_dir_path = (FONT_DIR, stack.enter_context(as_file(FONT_DIR)))
  return _font_dir_path[1]


def _release_font_cpu_images(font: rl.Font) -> None:
  if font.texture.id == rl.get_font_default().texture.id:
    return
  rl.unload_font_glyph_images(font)


@dataclass
class ModalOverlay:
  overlay: object = None
  callback: Callable | None = None


class MousePos(NamedTuple):
  x: float
  y: float


class MousePosWithTime(NamedTuple):
  x: float
  y: float
  t: float


class MouseEvent(NamedTuple):
  pos: MousePos
  slot: int
  left_pressed: bool
  left_released: bool
  left_down: bool
  t: float


class MouseState:
  def __init__(self, scale: float = 1.0):
    self._scale = scale
    self._events: deque[MouseEvent] = deque(maxlen=MOUSE_THREAD_RATE)
    self._prev_mouse_event: list[MouseEvent | None] = [None] * MAX_TOUCH_SLOTS

    self._rk = None
    self._lock = threading.Lock()
    self._exit_event = threading.Event()
    self._thread = None

  def get_events(self) -> list[MouseEvent]:
    with self._lock:
      events = list(self._events)
      self._events.clear()
    return events

  def start(self):
    self._exit_event.clear()
    if self._thread is None or not self._thread.is_alive():
      self._thread = threading.Thread(target=self._run_thread, name="input", daemon=True)
      self._thread.start()

  def stop(self):
    self._exit_event.set()
    if self._thread is not None and self._thread.is_alive():
      self._thread.join()

  def _run_thread(self):
    from iqpilot.common.realtime import Ratekeeper

    place_worker()
    self._rk = Ratekeeper(MOUSE_THREAD_RATE, print_delay_threshold=None)
    while not self._exit_event.is_set():
      rl.poll_input_events()
      self._handle_mouse_event()
      touch = getattr(getattr(rl, "Backend", None), "touch", None)
      wait = getattr(touch, "wait", None)
      if wait is None:
        self._rk.keep_time()
        continue
      started = time.monotonic()
      edge = touch.state.just_pressed or touch.state.just_released
      if edge or wait(INPUT_IDLE_WAKE_S):
        pause = 1.0 / MOUSE_THREAD_RATE - (time.monotonic() - started)
        if pause > 0:
          time.sleep(pause)

  def _handle_mouse_event(self):
    now = time.monotonic()
    t = now
    event_time = getattr(rl, "get_touch_event_time", None)
    if event_time is not None:
      reported = event_time()
      if 0.0 <= now - reported < 0.25:
        t = reported
    for slot in range(MAX_TOUCH_SLOTS):
      mouse_pos = rl.get_touch_position(slot)
      x = mouse_pos.x / self._scale if self._scale != 1.0 else mouse_pos.x
      y = mouse_pos.y / self._scale if self._scale != 1.0 else mouse_pos.y
      ev = MouseEvent(
        MousePos(x, y),
        slot,
        rl.is_mouse_button_pressed(slot),  # noqa: TID251
        rl.is_mouse_button_released(slot),  # noqa: TID251
        rl.is_mouse_button_down(slot),
        t,
      )
      prev = self._prev_mouse_event[slot]
      if prev is None or ev[:-1] != prev[:-1]:
        with self._lock:
          self._events.append(ev)
        self._prev_mouse_event[slot] = ev


class GuiApplication:
  _atlas_pool: ThreadPoolExecutor | None = None
  _atlas_futures: dict | None = None
  _force_small_ui_applied: bool | None = None

  def __init__(self, width: int | None = None, height: int | None = None):
    self._set_log_callback()

    self._fonts: dict[FontWeight, rl.Font] = {}
    self._width = width if width is not None else GuiApplication._default_width()
    self._height = height if height is not None else GuiApplication._default_height()

    if PC and os.getenv("SCALE") is None:
      self._scale = self._calculate_auto_scale()
    else:
      self._scale = SCALE

    self._scaled_width = int(self._width * self._scale)
    self._scaled_height = int(self._height * self._scale)
    self._scaled_width += self._scaled_width % 2
    self._scaled_height += self._scaled_height % 2

    self._render_texture: rl.RenderTexture | None = None
    self._render_jobs: dict[object, Callable[[], None]] = {}
    self._screen_recorder: FrameCapture | None = None
    self._burn_in_shader: rl.Shader | None = None
    self._ffmpeg_proc: subprocess.Popen | None = None
    self._ffmpeg_queue: queue.Queue | None = None
    self._ffmpeg_thread: threading.Thread | None = None
    self._ffmpeg_stop_event: threading.Event | None = None
    self._textures: dict[str, rl.Texture] = {}
    self._target_fps: int = _DEFAULT_FPS
    self._last_frame_pacing_refresh_time: float = 0.0
    self._vsync_interval: int = 0
    self._paced_by_vsync: bool = False
    self._last_fps_log_time: float = time.monotonic()
    self._worst_frame_s: float = 0.0
    self._frame = 0
    self._ftrace: list[float] | None = [] if FRAME_TRACE > 0 else None
    self._atlas_pool: ThreadPoolExecutor | None = None
    self._atlas_futures: dict | None = None
    self._window_close_requested = False
    self._modal_overlay = ModalOverlay()
    self._modal_overlay_shown = False
    self._frame_drawn = False

    self._nav_stack: list[object] = []
    self._nav_stack_ticks: list[Callable[[], None]] = []
    self._nav_stack_widgets_to_render = 1 if self.big_ui() else 2

    self._mouse = MouseState(self._scale)
    self._mouse_events: list[MouseEvent] = []
    self._egl_repin = True
    self._egl_repin_ok = False
    self._last_mouse_event: MouseEvent = MouseEvent(MousePos(0, 0), 0, False, False, False, 0.0)

    self._should_render = True
    self._display_sync_available: bool | None = None

    self._mouse_history: deque[MousePosWithTime] = deque(maxlen=MOUSE_THREAD_RATE)
    self._show_touches = SHOW_TOUCHES
    self._show_fps = SHOW_FPS
    self._grid_size = GRID_SIZE
    self._profile_render_frames = PROFILE_RENDER
    self._render_profiler = None
    self._render_profile_start_time = None

    self._pointer_probe = os.getenv("SHOW_MOUSE_COORDS") == "1"

  @staticmethod
  def iqpilot_ui() -> bool:
    return _UI_MODE_IQ

  def set_show_mouse_coords(self, show: bool):
    self._pointer_probe = show

  @property
  def pointer_probe_enabled(self) -> bool:
    return self._pointer_probe

  def draw_pointer_probe(self, font):
    mouse = rl.get_mouse_position()
    readout = f"X:{int(mouse.x)}, Y:{int(mouse.y)}"
    width = rl.measure_text_ex(font, readout, _PROBE_FS, 0).x
    canvas_w = self._scaled_width if self._scale != 1.0 else self._width
    rl.draw_text_ex(font, readout, rl.Vector2(canvas_w - width - _PROBE_MARGIN, 6), _PROBE_FS, 0, _PROBE_COLOR)

  @property
  def frame(self):
    return self._frame

  def set_show_touches(self, show: bool):
    self._show_touches = show

  def set_show_fps(self, show: bool):
    self._show_fps = show

  @property
  def target_fps(self):
    return self._target_fps

  def _monitor_refresh_rate(self) -> int:
    if not rl.is_window_ready():
      return 60
    try:
      monitor = rl.get_current_monitor()
      if monitor < 0:
        return 60
      refresh = int(rl.get_monitor_refresh_rate(monitor))
    except Exception:
      refresh = 60
    return max(1, refresh or 60)

  def _apply_vsync_interval(self, fps: int) -> bool:
    if OFFSCREEN or not rl.is_window_ready() or not ENABLE_VSYNC:
      if hasattr(rl, "glfw_swap_interval") and rl.is_window_ready() and not OFFSCREEN:
        try:
          rl.glfw_swap_interval(0)
        except Exception:
          pass
      if EGL_DMA_BUF_SUPPORTED and rl.is_window_ready() and not OFFSCREEN:
        try:
          from iqpilot.system.ui.lib.egl import set_swap_interval
          set_swap_interval(0)
        except Exception:
          pass
      return False

    if hasattr(rl, "set_window_state"):
      rl.set_window_state(rl.ConfigFlags.FLAG_VSYNC_HINT)

    refresh = self._monitor_refresh_rate()
    interval = 1 if fps >= refresh else max(1, round(refresh / fps))

    glfw_vsync = False
    if hasattr(rl, "glfw_swap_interval"):
      try:
        rl.glfw_swap_interval(interval)
        glfw_vsync = True
      except Exception:
        glfw_vsync = False

    egl_vsync = False
    if EGL_DMA_BUF_SUPPORTED:
      try:
        from iqpilot.system.ui.lib.egl import set_swap_interval
        egl_vsync = set_swap_interval(interval)
      except Exception:
        egl_vsync = False

    paced = glfw_vsync or egl_vsync
    self._paced_by_vsync = paced
    self._vsync_interval = interval if paced else 0
    return paced

  @staticmethod
  def _flush_raylib_batch() -> None:
    if hasattr(rl, "rl_draw_render_batch_active"):
      rl.rl_draw_render_batch_active()

  def _apply_display_sync_before_swap(self) -> None:
    if not EGL_DMA_BUF_SUPPORTED or OFFSCREEN or not DISPLAY_SYNC_BEFORE_SWAP or self._display_sync_available is False:
      return
    try:
      self._flush_raylib_batch()
      from iqpilot.system.ui.lib.egl import finish_gl
      self._display_sync_available = finish_gl()
    except Exception:
      self._display_sync_available = False

  def _apply_target_fps(self, fps: int):
    fps = max(1, int(fps))
    paced_by_vsync = self._apply_vsync_interval(fps)
    rl.set_target_fps(0 if OFFSCREEN or paced_by_vsync else fps)
    self._target_fps = fps
    self._last_frame_pacing_refresh_time = time.monotonic()

  def set_target_fps(self, fps: int):
    fps = max(1, int(fps))
    if fps != self._target_fps:
      self._apply_target_fps(fps)

  def _refresh_frame_pacing_if_needed(self):
    if not ENABLE_VSYNC or OFFSCREEN:
      return
    if self._paced_by_vsync and self._vsync_interval > 0 and EGL_DMA_BUF_SUPPORTED and rl.is_window_ready():
      try:
        from iqpilot.system.ui.lib.egl import set_swap_interval
        set_swap_interval(self._vsync_interval)
      except Exception:
        pass
    if VSYNC_REAPPLY_INTERVAL > 0 and time.monotonic() - self._last_frame_pacing_refresh_time >= VSYNC_REAPPLY_INTERVAL:
      self._apply_target_fps(self._target_fps)

  def request_close(self):
    self._window_close_requested = True

  def reset_default_layout(self):
    GuiApplication._force_small_ui_applied = force_small_ui(refresh=True)
    self._width = self._default_width()
    self._height = self._default_height()
    self._scaled_width = int(self._width * self._scale)
    self._scaled_height = int(self._height * self._scale)
    self._scaled_width += self._scaled_width % 2
    self._scaled_height += self._scaled_height % 2
    self._nav_stack_widgets_to_render = 1 if self.big_ui() else 2
    return GuiApplication._force_small_ui_applied

  def init_window(self, title: str, fps: int = _DEFAULT_FPS, screen_recordable: bool = False):
    with self._startup_profile_context():
      def _close(sig, frame):
        self.close()
        sys.exit(0)
      signal.signal(signal.SIGINT, _close)
      atexit.register(self.close)

      flags = rl.ConfigFlags.FLAG_MSAA_4X_HINT
      if ENABLE_VSYNC and not OFFSCREEN:
        flags |= rl.ConfigFlags.FLAG_VSYNC_HINT
      rl.set_config_flags(flags)

      t_wait = time.monotonic()
      self._start_atlas_decode()
      if os.path.exists("/usr/iq/zeus"):
        deadline = time.monotonic() + 20.0
        while not os.path.exists("/tmp/drmfd.sock") and time.monotonic() < deadline:
          time.sleep(0.01)
        _boot_phase(f"ui: drm broker ready after {time.monotonic() - t_wait:.2f}s")
        t_input = time.monotonic()
        deadline = time.monotonic() + 5.0
        while not _input_nodes_readable() and time.monotonic() < deadline:
          time.sleep(0.01)
        _boot_phase(f"ui: input nodes readable after {time.monotonic() - t_input:.2f}s")
      t_init = time.monotonic()
      rl.init_window(self._scaled_width, self._scaled_height, title)
      t_window = time.monotonic()
      _boot_phase(f"ui: raylib window in {t_window - t_init:.2f}s")

      needs_render_texture = self._scale != 1.0 or BURN_IN_MODE or RECORD
      if self._scale != 1.0:
        rl.set_mouse_scale(1 / self._scale, 1 / self._scale)
      if needs_render_texture:
        self._render_texture = rl.load_render_texture(self._width, self._height)
        rl.set_texture_filter(self._render_texture.texture, rl.TextureFilter.TEXTURE_FILTER_BILINEAR)

      if RECORD:
        output_fps = fps * RECORD_SPEED
        ffmpeg_args = [
          'ffmpeg',
          '-v', 'warning',
          '-nostats',
          '-f', 'rawvideo',
          '-pix_fmt', 'rgba',
          '-s', f'{self._width}x{self._height}',
          '-r', str(fps),
          '-i', 'pipe:0',
          '-vf', 'vflip,format=yuv420p',
          '-r', str(output_fps),
          '-c:v', 'libx264',
          '-preset', 'ultrafast',
        ]
        if RECORD_BITRATE:
          ffmpeg_args += ['-b:v', RECORD_BITRATE, '-maxrate', RECORD_BITRATE, '-bufsize', RECORD_BITRATE]
        ffmpeg_args += [
          '-y',
          '-f', 'mp4',
          RECORD_OUTPUT,
        ]
        self._ffmpeg_proc = subprocess.Popen(ffmpeg_args, stdin=subprocess.PIPE)
        self._ffmpeg_queue = queue.Queue(maxsize=60)
        self._ffmpeg_stop_event = threading.Event()
        self._ffmpeg_thread = threading.Thread(target=self._ffmpeg_writer_thread, daemon=True)
        self._ffmpeg_thread.start()

      self._apply_target_fps(fps)
      if screen_recordable and not OFFSCREEN and not RECORD:
        self._screen_recorder = FrameCapture(ScreenRecorder(self._width, self._height, fps),
                                             LiveUiStreamer(self._width, self._height, fps))
      t_recorder = time.monotonic()
      self._load_fonts()
      t_fonts = time.monotonic()
      self._patch_text_functions()
      cloudlog.event("ui.init_window", wait_s=round(t_init - t_wait, 2), window_s=round(t_window - t_init, 2),
                     recorder_s=round(t_recorder - t_window, 2), fonts_s=round(t_fonts - t_recorder, 2))
      if BURN_IN_MODE and self._burn_in_shader is None:
        self._burn_in_shader = rl.load_shader_from_memory(BURN_IN_VERTEX_SHADER, BURN_IN_FRAGMENT_SHADER)

      if not PC:
        self._mouse.start()

  @contextmanager
  def _startup_profile_context(self):
    if "PROFILE_STARTUP" not in os.environ:
      yield
      return

    import cProfile
    import io
    import pstats

    profiler = cProfile.Profile()
    start_time = time.monotonic()
    profiler.enable()

    yield

    profiler.disable()
    elapsed_ms = (time.monotonic() - start_time) * 1e3

    stats_stream = io.StringIO()
    pstats.Stats(profiler, stream=stats_stream).sort_stats("cumtime").print_stats(25)
    print("\n=== Startup profile ===")
    print(stats_stream.getvalue().rstrip())

    green = "\033[92m"
    reset = "\033[0m"
    print(f"{green}UI window ready in {elapsed_ms:.1f} ms{reset}")
    sys.exit(0)

  def _ffmpeg_writer_thread(self):
    while True:
      try:
        data = self._ffmpeg_queue.get(timeout=1.0)
        if data is None:
          break
        self._ffmpeg_proc.stdin.write(data)
      except queue.Empty:
        if self._ffmpeg_stop_event.is_set():
          break
        continue
      except Exception:
        break

  @property
  def frame_drawn(self) -> bool:
    return self._frame_drawn

  def modal_overlay_active(self) -> bool:
    return self._modal_overlay.overlay is not None

  def set_modal_overlay(self, overlay, callback: Callable | None = None):
    if self._modal_overlay.overlay is not None:
      if hasattr(self._modal_overlay.overlay, 'hide_event'):
        self._modal_overlay.overlay.hide_event()

      if self._modal_overlay.callback is not None:
        self._modal_overlay.callback(-1)

    self._modal_overlay = ModalOverlay(overlay=overlay, callback=callback)

    if overlay is not None and hasattr(overlay, 'set_exit_callback'):
      def _nav_exit(result, _ov=overlay, _cb=callback):
        if self._modal_overlay.overlay is _ov:
          self._modal_overlay = ModalOverlay()
        if _cb is not None:
          _cb(result)
      overlay.set_exit_callback(_nav_exit)

  def push_widget(self, widget: object):
    if widget in self._nav_stack:
      cloudlog.warning("Widget already in stack, cannot push again!")
      return

    if len(self._nav_stack) > 0:
      prev_widget = self._nav_stack[-1]
      prev_widget.set_enabled(False)
      settle = getattr(prev_widget, "settle_to_top", None)
      if settle is not None:
        settle()

    self._nav_stack.append(widget)
    widget.show_event()
    widget.set_enabled(True)

  def pop_widget(self, idx: int | None = None):
    if len(self._nav_stack) < 2:
      cloudlog.warning("At least one widget should remain on the stack, ignoring pop!")
      return

    idx_to_pop = len(self._nav_stack) - 1 if idx is None else idx
    if idx_to_pop <= 0 or idx_to_pop >= len(self._nav_stack):
      cloudlog.warning(f"Invalid index {idx_to_pop} to pop, ignoring!")
      return

    if idx_to_pop == len(self._nav_stack) - 1:
      prev_widget = self._nav_stack[idx_to_pop - 1]
      prev_widget.set_enabled(True)
      settle = getattr(prev_widget, "settle_to_top", None)
      if settle is not None:
        settle()

    widget = self._nav_stack.pop(idx_to_pop)
    widget.hide_event()

  def pop_widgets_to(self, widget: object, callback: Callable[[], None] | None = None, instant: bool = False):
    if widget not in self._nav_stack:
      cloudlog.warning("Widget not in stack, cannot pop to it!")
      return

    top_widget = self._nav_stack[-1]
    if top_widget == widget:
      if callback:
        callback()
      return

    while len(self._nav_stack) > 1 and self._nav_stack[-2] != widget:
      self.pop_widget(len(self._nav_stack) - 2)

    if not instant:
      top_widget.dismiss(callback)
    else:
      self.pop_widget()

  def get_active_widget(self):
    if len(self._nav_stack) > 0:
      return self._nav_stack[-1]
    return None

  def add_nav_stack_tick(self, tick_function: Callable[[], None]):
    if tick_function not in self._nav_stack_ticks:
      self._nav_stack_ticks.append(tick_function)

  @property
  def screen_recorder_active(self) -> bool:
    return self._screen_recorder is not None and self._screen_recorder.active

  def set_should_render(self, should_render: bool):
    if should_render and not self._should_render:
      self._apply_target_fps(self._target_fps)
    self._should_render = should_render

  def texture(self, asset_path: str, width: int | None = None, height: int | None = None,
              alpha_premultiply=False, keep_aspect_ratio=True):
    cache_key = f"{asset_path}_{width}_{height}_{alpha_premultiply}{keep_aspect_ratio}"
    if cache_key in self._textures:
      return self._textures[cache_key]

    with as_file(ASSETS_DIR.joinpath(asset_path)) as fspath:
      image_obj = self._load_image_cached(fspath.as_posix(), width, height, alpha_premultiply, keep_aspect_ratio)
      texture_obj = self._load_texture_from_image(image_obj)
    self._textures[cache_key] = texture_obj
    return texture_obj

  def _load_image_cached(self, image_path: str, width: int | None, height: int | None,
                         alpha_premultiply: bool, keep_aspect_ratio: bool) -> rl.Image:
    if PC:
      return self._load_image_from_path(image_path, width, height, alpha_premultiply, keep_aspect_ratio)
    try:
      st = os.stat(image_path)
      order = getattr(rl, "PIXEL_ORDER", "rgba")
      key = hashlib.sha1(f"{image_path}|{st.st_size}|{st.st_mtime_ns}|{width}|{height}|{alpha_premultiply}|{keep_aspect_ratio}|{order}".encode()).hexdigest()
    except OSError:
      return self._load_image_from_path(image_path, width, height, alpha_premultiply, keep_aspect_ratio)
    cache_path = os.path.join(UI_IMAGE_CACHE_DIR, key)
    try:
      with open(cache_path, "rb") as f:
        w, h, fmt = struct.unpack("<iii", f.read(12))
        size = rl.get_pixel_data_size(w, h, fmt) if w > 0 and h > 0 else 0
        complete = size > 0 and os.fstat(f.fileno()).st_size == 12 + size
      if complete:
        image = rl.load_image_raw(cache_path, w, h, fmt, 12)
        if image.width == w and image.height == h:
          return image
    except (OSError, struct.error):
      pass
    image = self._load_image_from_path(image_path, width, height, alpha_premultiply, keep_aspect_ratio)
    if image.width > 0 and image.height > 0:
      tmp = None
      try:
        size = rl.get_pixel_data_size(image.width, image.height, image.format)
        os.makedirs(UI_IMAGE_CACHE_DIR, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=UI_IMAGE_CACHE_DIR, prefix=f"{key}.", suffix=".tmp", delete=False) as f:
          tmp = f.name
          f.write(struct.pack("<iii", image.width, image.height, image.format))
          f.write(image.to_bytes(size))
        os.replace(tmp, cache_path)
      except (OSError, ValueError):
        pass
      finally:
        if tmp is not None:
          try:
            os.unlink(tmp)
          except OSError:
            pass
    return image

  def _load_image_from_path(self, image_path: str, width: int | None = None, height: int | None = None,
                            alpha_premultiply: bool = False, keep_aspect_ratio: bool = True) -> rl.Image:
    image = rl.load_image(image_path)

    if alpha_premultiply:
      rl.image_alpha_premultiply(image)

    if width is not None and height is not None:
      same_dimensions = image.width == width and image.height == height

      if not same_dimensions:
        if keep_aspect_ratio:
          orig_width = image.width
          orig_height = image.height

          if orig_width == 0 or orig_height == 0:
            return image

          scale_width = width / orig_width
          scale_height = height / orig_height

          scale = min(scale_width, scale_height)
          new_width = int(orig_width * scale)
          new_height = int(orig_height * scale)

          rl.image_resize(image, new_width, new_height)
        else:
          rl.image_resize(image, width, height)
    else:
      assert keep_aspect_ratio, "Cannot resize without specifying width and height"
    return image

  def _load_texture_from_image(self, image: rl.Image) -> rl.Texture:
    texture = rl.load_texture_from_image(image)
    rl.set_texture_filter(texture, rl.TextureFilter.TEXTURE_FILTER_BILINEAR)
    rl.set_texture_wrap(texture, rl.TextureWrap.TEXTURE_WRAP_CLAMP)

    rl.unload_image(image)
    return texture

  def close_ffmpeg(self):
    if self._ffmpeg_thread is not None:
      self._ffmpeg_stop_event.set()
      self._ffmpeg_queue.put(None)
      self._ffmpeg_thread.join(timeout=30)

    if self._ffmpeg_proc is not None:
      self._ffmpeg_proc.stdin.flush()
      self._ffmpeg_proc.stdin.close()
      try:
        self._ffmpeg_proc.wait(timeout=30)
      except subprocess.TimeoutExpired:
        self._ffmpeg_proc.terminate()
        self._ffmpeg_proc.wait()

  def close(self):
    self._render_jobs.clear()
    if not rl.is_window_ready():
      return

    if self._screen_recorder is not None:
      self._screen_recorder.close()
      self._screen_recorder = None

    from iqpilot.system.ui.lib import emoji, text_measure
    emoji.clear_cache()
    text_measure._cache.clear()
    text_measure._wrap_cache.clear()

    for texture in self._textures.values():
      rl.unload_texture(texture)
    self._textures = {}

    for font in self._fonts.values():
      rl.unload_font(font)
    self._fonts = {}

    if self._render_texture is not None:
      rl.unload_render_texture(self._render_texture)
      self._render_texture = None

    if self._burn_in_shader:
      rl.unload_shader(self._burn_in_shader)
      self._burn_in_shader = None

    if not PC:
      self._mouse.stop()

    self.close_ffmpeg()

    rl.close_window()

  @property
  def mouse_events(self) -> list[MouseEvent]:
    return self._mouse_events

  @property
  def last_mouse_event(self) -> MouseEvent:
    return self._last_mouse_event

  def queue_render_job(self, owner: object, callback: Callable[[], None]) -> None:
    self._render_jobs[owner] = callback

  def cancel_render_job(self, owner: object) -> None:
    self._render_jobs.pop(owner, None)

  def _run_render_jobs(self) -> None:
    jobs = tuple(self._render_jobs.values())
    self._render_jobs.clear()
    for job in jobs:
      job()

  def render(self):
    try:
      if self._profile_render_frames > 0:
        import cProfile
        self._render_profiler = cProfile.Profile()
        self._render_profile_start_time = time.monotonic()
        self._render_profiler.enable()

      while not (self._window_close_requested or rl.window_should_close()):
        multilang.refresh()
        if PC:
          self._mouse._handle_mouse_event()

        self._mouse_events = self._mouse.get_events()
        for mouse_event in self._mouse_events:
          if mouse_event.slot == 0:
            self._last_mouse_event = mouse_event

        if not self._should_render:
          if self._screen_recorder is not None:
            self._screen_recorder.update(self._render_texture)
          if PC:
            rl.poll_input_events()
          time.sleep(1 / min(self._target_fps, SCREEN_OFF_POLL_HZ))
          self._frame_drawn = False
          yield False
          continue

        self._refresh_frame_pacing_if_needed()

        capture_now = False
        if self._screen_recorder is not None:
          self._screen_recorder.update(self._render_texture)
          capture_now = self._screen_recorder.begin_frame()
        frame_rt = self._render_texture
        if frame_rt is None and capture_now:
          frame_rt = self._screen_recorder.render_texture

        self._run_render_jobs()
        if frame_rt:
          rl.begin_texture_mode(frame_rt)
          rl.clear_background(rl.BLACK)
        else:
          rl.begin_drawing()
          rl.clear_background(rl.BLACK)

        self._render_nav_stack()

        self._frame_drawn = True
        if self._handle_modal_overlay():
          yield False
        else:
          yield True

        if frame_rt:
          rl.end_texture_mode()
          rl.begin_drawing()
          rl.clear_background(rl.BLACK)
          src_rect = rl.Rectangle(0, 0, float(self._width), -float(self._height))
          dst_rect = rl.Rectangle(0, 0, float(self._scaled_width), float(self._scaled_height))
          texture = frame_rt.texture
          if texture:
            if BURN_IN_MODE and self._burn_in_shader:
              rl.begin_shader_mode(self._burn_in_shader)
              rl.draw_texture_pro(texture, src_rect, dst_rect, rl.Vector2(0, 0), 0.0, rl.WHITE)
              rl.end_shader_mode()
            else:
              rl.draw_texture_pro(texture, src_rect, dst_rect, rl.Vector2(0, 0), 0.0, rl.WHITE)

        if self._screen_recorder is not None and self._screen_recorder.active:
          self._screen_recorder.draw_indicator(self._scaled_width)

        if self._show_fps:
          rl.draw_fps(10, 10)

        if SHOW_TEMP_FPS:
          self._draw_tiny_fps()

        if self._show_touches:
          self._draw_touch_points()

        if self.pointer_probe_enabled:
          self.draw_pointer_probe(gui_app.font(FontWeight.SEMI_BOLD))

        if self._grid_size > 0:
          self._draw_grid()

        self._apply_display_sync_before_swap()
        if (self._egl_repin and ENABLE_VSYNC and not OFFSCREEN and EGL_DMA_BUF_SUPPORTED
            and self._paced_by_vsync and self._vsync_interval > 0 and rl.is_window_ready()):
          try:
            from iqpilot.system.ui.lib.egl import set_swap_interval
            if set_swap_interval(self._vsync_interval):
              self._egl_repin_ok = True
            elif not self._egl_repin_ok:
              self._egl_repin = False
          except Exception:
            if not self._egl_repin_ok:
              self._egl_repin = False
        rl.end_drawing()

        if RECORD:
          image = rl.load_image_from_texture(self._render_texture.texture)
          data_size = image.width * image.height * 4
          data = image.to_bytes(data_size)
          self._ffmpeg_queue.put(data)
          rl.unload_image(image)

        if self._screen_recorder is not None and self._screen_recorder.active and frame_rt:
          self._screen_recorder.capture(frame_rt)

        self._monitor_fps()
        self._frame += 1

        if self._ftrace is not None:
          self._ftrace.append(rl.get_frame_time())
          if len(self._ftrace) >= FRAME_TRACE:
            self._dump_frame_trace()

        if self._profile_render_frames > 0 and self._frame >= self._profile_render_frames:
          self._output_render_profile()
    except KeyboardInterrupt:
      pass

  def font(self, font_weight: FontWeight = FontWeight.NORMAL) -> rl.Font:
    if font_weight not in self._fonts and self._fonts:
      self._fonts[font_weight] = self._load_font(font_weight)
    return self._fonts[font_weight]

  @property
  def width(self):
    return self._width

  @property
  def height(self):
    return self._height

  def _render_nav_stack(self):
    for tick in self._nav_stack_ticks:
      tick()
    to_render = self._nav_stack[-self._nav_stack_widgets_to_render:]
    if len(to_render) > 1:
      covers = getattr(to_render[-1], 'covers_below', None)
      if covers is not None and covers():
        to_render = to_render[-1:]
    for widget in to_render:
      widget.render(rl.Rectangle(0, 0, self.width, self.height))

  def _handle_modal_overlay(self) -> bool:
    if self._modal_overlay.overlay:
      if hasattr(self._modal_overlay.overlay, 'render'):
        result = self._modal_overlay.overlay.render(rl.Rectangle(0, 0, self.width, self.height))
      elif callable(self._modal_overlay.overlay):
        result = self._modal_overlay.overlay()
      else:
        raise Exception

      if not self._modal_overlay_shown and hasattr(self._modal_overlay.overlay, 'show_event'):
        self._modal_overlay.overlay.show_event()
        self._modal_overlay_shown = True

      if result is not None and result >= 0:
        original_modal = self._modal_overlay
        self._modal_overlay = ModalOverlay()
        if hasattr(original_modal.overlay, 'hide_event'):
          original_modal.overlay.hide_event()
        if original_modal.callback is not None:
          original_modal.callback(result)
      return True
    else:
      self._modal_overlay_shown = False
      return False

  def _load_font(self, font_weight: FontWeight, atlas=None) -> rl.Font:
    fspath = font_dir()
    fnt_path = fspath / font_weight
    if fnt_path.is_file() and font_weight != FontWeight.UNIFONT and hasattr(rl, "load_atlas_font"):
      return rl.load_atlas_font(fnt_path.as_posix(), atlas)
    if fnt_path.is_file() and font_weight != FontWeight.UNIFONT:
      if atlas is None:
        atlas = _load_atlas_with_mipmaps(fnt_path.with_suffix(".png"))
      texture = rl.load_texture_from_image(atlas)
      rl.unload_image(atlas)
      rl.gen_texture_mipmaps(texture)
      rl.set_texture_filter(texture, rl.TextureFilter.TEXTURE_FILTER_TRILINEAR)
      return _font_from_bmfont(fnt_path, texture)
    if fnt_path.is_file():
      font = rl.load_font(fnt_path.as_posix())
    else:
      source_name = FONT_SOURCE_FILES[font_weight]
      source_path = fspath / source_name
      cloudlog.warning(f"font atlas missing for {font_weight}, loading source font {source_name}")
      font = rl.load_font_ex(source_path.as_posix(), 120, None, 0)
    _release_font_cpu_images(font)
    if font_weight != FontWeight.UNIFONT:
      rl.gen_texture_mipmaps(font.texture)
      rl.set_texture_filter(font.texture, rl.TextureFilter.TEXTURE_FILTER_TRILINEAR)
    return font

  def _startup_font_weights(self) -> list:
    deferred = {FontWeight.LIGHT, FontWeight.AUDIOWIDE, FontWeight.BODY_BOLD, FontWeight.SYNCOPATE}
    if not multilang.requires_unifont():
      deferred.add(FontWeight.UNIFONT)
    if self.big_ui():
      deferred |= {FontWeight.SEMI_BOLD, FontWeight.DISPLAY_REGULAR}
    return [w for w in FontWeight if w not in deferred]

  def _start_atlas_decode(self) -> None:
    global _prewarm_pool, _prewarm_futures
    if _prewarm_futures is not None:
      self._atlas_pool, self._atlas_futures = _prewarm_pool, _prewarm_futures
      _prewarm_pool, _prewarm_futures = None, None
      return
    self._atlas_pool, self._atlas_futures = _submit_atlas_decode(self._startup_font_weights())

  def _load_fonts(self):
    weights = self._startup_font_weights()
    if self._atlas_futures is None:
      self._start_atlas_decode()
    atlases = {key: f.result() for key, f in self._atlas_futures.items()}
    self._atlas_pool.shutdown(wait=False)
    self._atlas_pool = None
    self._atlas_futures = None
    t = time.monotonic()
    loaded: dict[str, rl.Font] = {}
    for w in weights:
      if str(w) not in loaded:
        loaded[str(w)] = self._load_font(w, atlases.get(str(w)))
      self._fonts[w] = loaded[str(w)]
    cloudlog.event("ui.fonts", unique=len(loaded), upload_s=round(time.monotonic() - t, 2))


  def _patch_text_functions(self):
    if not hasattr(rl, "_orig_draw_text_ex"):
      rl._orig_draw_text_ex = rl.draw_text_ex

    def _draw_text_ex_scaled(font, text, position, font_size, spacing, tint):
      font = font_fallback(font, text)
      return rl._orig_draw_text_ex(font, text, position, font_size * FONT_SCALE, spacing, tint)

    rl.draw_text_ex = _draw_text_ex_scaled

  def _set_log_callback(self):
    def trace_log_callback(log_level, text_str):
      text_str = text_str.replace("COMMA:", "IQ:")

      if any(s in text_str for s in _RAYLIB_BENIGN_WARNINGS):
        return

      if log_level == rl.TraceLogLevel.LOG_ERROR:
        cloudlog.error(f"raylib: {text_str}")
      elif log_level == rl.TraceLogLevel.LOG_WARNING:
        cloudlog.warning(f"raylib: {text_str}")
      elif log_level == rl.TraceLogLevel.LOG_INFO:
        cloudlog.info(f"raylib: {text_str}")
      elif log_level == rl.TraceLogLevel.LOG_DEBUG:
        cloudlog.debug(f"raylib: {text_str}")
      else:
        cloudlog.error(f"raylib: Unknown level {log_level}: {text_str}")

    rl.set_trace_log_level(rl.TraceLogLevel.LOG_DEBUG if os.getenv("IQ_RAYLIB_DEBUG") else rl.TraceLogLevel.LOG_WARNING)

    self._trace_log_callback = trace_log_callback
    rl.set_trace_log_callback(self._trace_log_callback)

  def _monitor_fps(self):
    fps = rl.get_fps()
    self._worst_frame_s = max(self._worst_frame_s, rl.get_frame_time())

    current_time = time.monotonic()
    if current_time - self._last_fps_log_time >= FPS_LOG_INTERVAL:
      cloudlog.event("ui.fps", fps=fps, target=self._target_fps,
                     worst_frame_ms=round(self._worst_frame_s * 1e3, 2), big_ui=self.big_ui())
      self._last_fps_log_time = current_time
      self._worst_frame_s = 0.0

    if STRICT_MODE and fps < self._target_fps * FPS_CRITICAL_THRESHOLD:
      cloudlog.error(f"FPS dropped critically below {fps}. Shutting down UI.")
      self.close_ffmpeg()
      os._exit(1)

  def _draw_touch_points(self):
    current_time = time.monotonic()

    for mouse_event in self._mouse_events:
      if mouse_event.left_pressed:
        self._mouse_history.clear()
      self._mouse_history.append(MousePosWithTime(mouse_event.pos.x * self._scale, mouse_event.pos.y * self._scale, current_time))

    while self._mouse_history and (current_time - self._mouse_history[0].t) > TOUCH_HISTORY_TIMEOUT:
      self._mouse_history.popleft()

    if self._mouse_history:
      mouse_pos = self._mouse_history[-1]
      rl.draw_circle(int(mouse_pos.x), int(mouse_pos.y), 15, rl.RED)
      for idx, mouse_pos in enumerate(self._mouse_history):
        perc = idx / len(self._mouse_history)
        color = rl.Color(min(int(255 * (1.5 - perc)), 255), int(min(255 * (perc + 0.5), 255)), 50, 255)
        rl.draw_circle(int(mouse_pos.x), int(mouse_pos.y), 5, color)

  def _draw_grid(self):
    grid_color = rl.Color(60, 60, 60, 255)
    x = 0
    while x <= self._scaled_width:
      rl.draw_line(x, 0, x, self._scaled_height, grid_color)
      x += self._grid_size
    y = 0
    while y <= self._scaled_height:
      rl.draw_line(0, y, self._scaled_width, y, grid_color)
      y += self._grid_size

  def _draw_tiny_fps(self):
    text = f"{rl.get_fps()} FPS"
    font_size = 22
    font = self.font(FontWeight.MEDIUM)
    rl.draw_text_ex(font, text, rl.Vector2(12, self._scaled_height - 34), font_size, 0, rl.Color(210, 210, 210, 170))

  def _output_render_profile(self):
    import io
    import pstats

    self._render_profiler.disable()
    elapsed_ms = (time.monotonic() - self._render_profile_start_time) * 1e3
    avg_frame_time = elapsed_ms / self._frame if self._frame > 0 else 0

    stats_stream = io.StringIO()
    pstats.Stats(self._render_profiler, stream=stats_stream).sort_stats("cumtime").print_stats(PROFILE_STATS)
    print("\n=== Render loop profile ===")
    print(stats_stream.getvalue().rstrip())

    green = "\033[92m"
    reset = "\033[0m"
    print(f"\n{green}Rendered {self._frame} frames in {elapsed_ms:.1f} ms{reset}")
    print(f"{green}Average frame time: {avg_frame_time:.2f} ms ({1000/avg_frame_time:.1f} FPS){reset}")
    sys.exit(0)

  def _dump_frame_trace(self):
    if not self._ftrace:
      return
    budget = 1.0 / max(1, self._target_fps)
    ms = sorted(t * 1000.0 for t in self._ftrace)
    n = len(ms)
    drops = sum(1 for t in self._ftrace if t > budget * 1.5)
    total_s = sum(self._ftrace)
    fps = n / total_s if total_s > 0 else 0.0
    line = (f"target={self._target_fps} frames={n} drops={drops} "
            f"p50={ms[n // 2]:.2f} p99={ms[min(n - 1, int(n * 0.99))]:.2f} max={ms[-1]:.2f} fps={fps:.1f}")
    try:
      with open("/tmp/ui_frame_trace", "a") as fh:
        fh.write(line + "\n")
    except OSError:
      pass
    cloudlog.event("ui.frame_trace", target=self._target_fps, frames=n, drops=drops,
                   p50=round(ms[n // 2], 2), p99=round(ms[min(n - 1, int(n * 0.99))], 2),
                   max=round(ms[-1], 2), fps=round(fps, 1))
    self._ftrace = []

  def _calculate_auto_scale(self) -> float:
    rl.init_window(1, 1, "")
    if not rl.is_window_ready():
      return 1.0
    w, h = rl.get_monitor_width(0), rl.get_monitor_height(0)
    rl.close_window()

    if w == 0 or h == 0 or (w >= self._width and h >= self._height):
      return 1.0

    return max(0.3, min(w / self._width, h / self._height) * 0.95)

  @staticmethod
  def _default_width() -> int:
    return 2160 if GuiApplication.big_ui() else 536

  @staticmethod
  def _default_height() -> int:
    return 1080 if GuiApplication.big_ui() else 240

  @staticmethod
  def big_ui() -> bool:
    if SMALL_UI:
      return False
    applied_small_ui = GuiApplication._force_small_ui_applied
    if applied_small_ui is None:
      applied_small_ui = force_small_ui()
    if applied_small_ui:
      return False
    return get_device_type() in ('tici', 'tizi') or BIG_UI


gui_app = GuiApplication()

def _drop_prewarm_in_child() -> None:
  global _prewarm_pool, _prewarm_futures
  _prewarm_pool, _prewarm_futures = None, None


os.register_at_fork(after_in_child=_drop_prewarm_in_child)
