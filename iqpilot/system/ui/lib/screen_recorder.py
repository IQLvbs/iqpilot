"""
Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms
"""
from __future__ import annotations

import collections
import math
import os
import queue
import shutil
import socket
import struct
import subprocess
import threading
import time

import raylib_nb as rl


PARAM_KEY = "ScreenRecording"
PARAM_POLL_INTERVAL = 0.5
CAPTURE_FPS = int(os.getenv("SCREEN_RECORD_FPS", "15"))
MAX_DURATION_S = int(os.getenv("SCREEN_RECORD_MAX_S", str(10 * 60)))
MIN_FREE_DISK_BYTES = 2 * 1024**3
QUEUE_MAX_FRAMES = 30
MIN_VALID_OUTPUT_BYTES = 8 * 1024
CRF = os.getenv("SCREEN_RECORD_CRF", "28")
MAX_BITRATE = os.getenv("SCREEN_RECORD_MAXRATE", "2M")
DOWNSCALE_THRESHOLD = 1200
STDERR_TAIL_LINES = 12
BACKOFF_FRAME_TIME_RATIO = float(os.getenv("SCREEN_RECORD_BACKOFF", "1.35"))


class _LazyCloudlog:
  def __getattr__(self, name):
    from iqpilot.common.swaglog import cloudlog as real

    globals()["cloudlog"] = real
    return getattr(real, name)


cloudlog = _LazyCloudlog()


class ScreenRecorder:
  def __init__(self, width: int, height: int, target_fps: int):
    self._width = width
    self._height = height
    scale = 2 if width > DOWNSCALE_THRESHOLD else 1
    self._rec_width = (width // scale) & ~1
    self._rec_height = (height // scale) & ~1
    self._target_fps = max(1, target_fps)
    self._capture_fps = max(1, min(CAPTURE_FPS, target_fps))
    self._frame_interval = max(1, round(target_fps / self._capture_fps))
    self._target_frame_time = 1.0 / self._target_fps

    from iqpilot.common.params import Params

    self._params = Params()
    self._active = False
    self._owns_rt = False
    self._rt: rl.RenderTexture | None = None
    self._small_rt: rl.RenderTexture | None = None

    self._proc: subprocess.Popen | None = None
    self._queue: queue.Queue[bytes | None] | None = None
    self._writer: threading.Thread | None = None
    self._finalizers: list[threading.Thread] = []

    self._frame_idx = 0
    self._dropped = 0
    self._backoff_skips = 0
    self._start_time = 0.0
    self._last_poll = 0.0
    self._out_path = ""
    self._await_param_clear = False
    self._last_frame_t = 0.0
    self._frame_time_ema = 0.0
    self._capture_this_frame = False
    self._bad_frames = 0
    self._stderr_tail: collections.deque[str] = collections.deque(maxlen=STDERR_TAIL_LINES)
    self._param_key = PARAM_KEY
    self._max_duration = MAX_DURATION_S

  @property
  def active(self) -> bool:
    return self._active

  @property
  def render_texture(self) -> rl.RenderTexture | None:
    return self._rt

  def begin_frame(self) -> bool:
    self._capture_this_frame = False
    if not self._active:
      return False

    now = time.monotonic()
    if self._last_frame_t:
      dt = now - self._last_frame_t
      self._frame_time_ema = dt if self._frame_time_ema == 0.0 else 0.85 * self._frame_time_ema + 0.15 * dt
    self._last_frame_t = now

    self._frame_idx += 1
    if self._frame_idx % self._frame_interval != 0:
      return False
    if self._frame_time_ema > self._target_frame_time * BACKOFF_FRAME_TIME_RATIO:
      self._backoff_skips += 1
      if self._backoff_skips % 200 == 1:
        cloudlog.warning(f"screen_recorder: UI busy, backing off capture ({self._backoff_skips} skips)")
      return False

    self._capture_this_frame = True
    return True

  def update(self, app_render_texture: rl.RenderTexture | None) -> None:
    now = time.monotonic()
    if self._active:
      if self._proc is not None and self._proc.poll() is not None:
        cloudlog.error(f"screen_recorder: encoder exited unexpectedly rc={self._proc.returncode} "
                       f"stderr={' | '.join(self._stderr_tail)}")
        self._stop(clear_param=True)
      elif now - self._start_time > self._max_duration:
        cloudlog.warning("screen_recorder: max duration reached, auto-stopping")
        self._stop(clear_param=True)

    if now - self._last_poll < PARAM_POLL_INTERVAL:
      return
    self._last_poll = now

    want = self._params.get_bool(self._param_key)
    if self._await_param_clear:
      if want:
        return
      self._await_param_clear = False
    if want and not self._active:
      self._start(app_render_texture)
    elif not want and self._active:
      self._stop(clear_param=False)

  def _start_writer(self) -> None:
    self._writer = threading.Thread(target=self._writer_thread, args=(self._proc, self._queue), daemon=True)
    self._writer.start()

  def _prepare_textures(self, app_render_texture) -> None:
    if app_render_texture is not None:
      self._rt = app_render_texture
      self._owns_rt = False
    else:
      self._rt = rl.load_render_texture(self._width, self._height)
      rl.set_texture_filter(self._rt.texture, rl.TextureFilter.TEXTURE_FILTER_BILINEAR)
      self._owns_rt = True
    self._small_rt = rl.load_render_texture(self._rec_width, self._rec_height)

  def _start(self, app_render_texture: rl.RenderTexture | None) -> None:
    from iqpilot.system.hardware.hw import Paths

    root = Paths.screen_recordings_root()
    try:
      os.makedirs(root, exist_ok=True)
      if shutil.disk_usage(root).free < MIN_FREE_DISK_BYTES:
        cloudlog.warning("screen_recorder: not enough free disk space, refusing to record")
        self._params.put_bool_nonblocking(self._param_key, False)
        return
    except OSError as e:
      cloudlog.exception(f"screen_recorder: cannot prepare output dir: {e}")
      self._params.put_bool_nonblocking(self._param_key, False)
      return

    self._prepare_textures(app_render_texture)

    self._out_path = os.path.join(root, time.strftime("screen_recording_%Y-%m-%d_%H-%M-%S.mp4"))
    args = [
      'ffmpeg', '-v', 'error', '-nostats',
      '-f', 'rawvideo', '-pix_fmt', 'rgba',
      '-s', f'{self._rec_width}x{self._rec_height}',
      '-r', str(self._capture_fps), '-i', 'pipe:0',
      '-vf', 'vflip,format=yuv420p',
      '-c:v', 'libx264', '-preset', 'ultrafast', '-tune', 'zerolatency',
      '-crf', CRF, '-maxrate', MAX_BITRATE, '-bufsize', '4M',
      '-g', str(self._capture_fps * 2),
      '-threads', '2',
      '-movflags', '+frag_keyframe+empty_moov+default_base_moof',
      '-y', '-f', 'mp4', self._out_path,
    ]
    try:
      self._proc = subprocess.Popen(args, stdin=subprocess.PIPE,
                                    stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                                    preexec_fn=lambda: os.nice(15))
    except OSError as e:
      cloudlog.exception(f"screen_recorder: failed to start ffmpeg: {e}")
      self._release_textures()
      self._params.put_bool_nonblocking(self._param_key, False)
      return

    self._drain_stderr(self._proc)
    self._queue = queue.Queue(maxsize=QUEUE_MAX_FRAMES)
    self._start_writer()

    self._frame_idx = 0
    self._dropped = 0
    self._backoff_skips = 0
    self._last_frame_t = 0.0
    self._frame_time_ema = 0.0
    self._start_time = time.monotonic()
    self._active = True
    cloudlog.event("screen_recorder: started", path=self._out_path,
                   size=f"{self._rec_width}x{self._rec_height}", fps=self._capture_fps)

  def _stop(self, clear_param: bool) -> None:
    self._active = False
    proc, q, writer = self._proc, self._queue, self._writer
    self._proc, self._queue, self._writer = None, None, None
    self._release_textures()

    if clear_param:
      self._params.put_bool_nonblocking(self._param_key, False)
      self._await_param_clear = True

    out_path = self._out_path
    def _finalize():
      try:
        if q is not None:
          q.put(None)
        if writer is not None:
          writer.join(timeout=10)
        if proc is not None:
          if proc.stdin is not None:
            try:
              proc.stdin.close()
            except OSError:
              pass
          try:
            proc.wait(timeout=15)
          except subprocess.TimeoutExpired:
            proc.terminate()
            proc.wait(timeout=5)
        try:
          if out_path and os.path.getsize(out_path) < MIN_VALID_OUTPUT_BYTES:
            os.remove(out_path)
            cloudlog.warning(f"screen_recorder: discarded truncated output {out_path}")
        except OSError:
          pass
      except Exception:
        cloudlog.exception("screen_recorder: finalize failed")

    t = threading.Thread(target=_finalize, daemon=True)
    t.start()
    self._finalizers = [f for f in self._finalizers if f.is_alive()] + [t]
    cloudlog.event("screen_recorder: stopped", path=self._out_path, dropped=self._dropped)

  def _release_textures(self) -> None:
    if self._small_rt is not None:
      rl.unload_render_texture(self._small_rt)
      self._small_rt = None
    if self._rt is not None and self._owns_rt:
      rl.unload_render_texture(self._rt)
    self._rt = None
    self._owns_rt = False

  def capture(self, frame_rt: rl.RenderTexture) -> None:
    if not self._capture_this_frame or self._small_rt is None or self._queue is None:
      return
    if self._queue.full():
      self._dropped += 1
      if self._dropped % 100 == 1:
        cloudlog.warning(f"screen_recorder: encoder falling behind, dropped {self._dropped} frames")
      return

    src = rl.Rectangle(0, 0, float(frame_rt.texture.width), -float(frame_rt.texture.height))
    dst = rl.Rectangle(0, 0, float(self._rec_width), float(self._rec_height))
    rl.begin_texture_mode(self._small_rt)
    rl.draw_texture_pro(frame_rt.texture, src, dst, rl.Vector2(0, 0), 0.0, rl.WHITE)
    rl.end_texture_mode()

    image = rl.load_image_from_texture(self._small_rt.texture)
    try:
      image_size = (image.width, image.height)
      data = image.to_bytes(self._rec_width * self._rec_height * 4)
    finally:
      rl.unload_image(image)
    if image_size != (self._rec_width, self._rec_height) or len(data) != self._rec_width * self._rec_height * 4:
      self._bad_frames += 1
      if self._bad_frames % 100 == 1:
        cloudlog.error(f"screen_recorder: frame is {image_size} with {len(data)} bytes, "
                       f"expected {self._rec_width}x{self._rec_height} ({self._bad_frames} skipped)")
      return
    try:
      self._queue.put_nowait(data)
    except queue.Full:
      self._dropped += 1

  def draw_indicator(self, width: int) -> None:
    big = width > DOWNSCALE_THRESHOLD
    radius = 14 if big else 7
    margin = (28 if big else 14) + radius
    alpha = int(155 + 100 * math.sin(time.monotonic() * 4.0))
    rl.draw_circle(width - margin, margin, float(radius), rl.Color(255, 60, 60, alpha))

  def _drain_stderr(self, proc: subprocess.Popen) -> None:
    self._stderr_tail.clear()
    threading.Thread(target=self._stderr_loop, args=(proc, self._stderr_tail), daemon=True).start()

  @staticmethod
  def _stderr_loop(proc: subprocess.Popen, tail: collections.deque) -> None:
    try:
      for line in proc.stderr:
        tail.append(line.decode(errors="replace").strip())
    except (OSError, ValueError):
      pass

  @staticmethod
  def _writer_thread(proc: subprocess.Popen, q: queue.Queue[bytes | None]) -> None:
    while True:
      data = q.get()
      if data is None:
        break
      try:
        proc.stdin.write(data)
      except (BrokenPipeError, OSError):
        break

  def close(self) -> None:
    if self._active:
      self._stop(clear_param=False)
    for t in self._finalizers:
      t.join(timeout=15)


LIVE_PARAM_KEY = "LiveUiStream"
LIVE_SOCKET_PATH = "/tmp/iqrtcd_ui_video.sock"
LIVE_FPS = int(os.getenv("LIVE_UI_FPS", "15"))
LIVE_BITRATE = os.getenv("LIVE_UI_BITRATE", "1800k")
LIVE_MAX_ACCESS_UNIT_BYTES = 2 * 1024 * 1024
SEND_TIMEOUT_S = 0.5
RECONNECT_INTERVAL_S = 1.0
AUD_NAL_TYPE = 9


def _start_codes(buf: bytes) -> list[int]:
  positions = []
  i = buf.find(b"\x00\x00\x01")
  while i != -1:
    positions.append(i)
    i = buf.find(b"\x00\x00\x01", i + 3)
  return positions


def split_access_units(buf: bytes) -> tuple[list[bytes], bytes]:
  starts = []
  for pos in _start_codes(buf):
    if pos + 3 >= len(buf):
      break
    if buf[pos + 3] & 0x1F == AUD_NAL_TYPE:
      starts.append(pos - 1 if pos > 0 and buf[pos - 1] == 0 else pos)
  if len(starts) < 2:
    return [], buf
  units = [buf[a:b] for a, b in zip(starts, starts[1:])]
  return units, buf[starts[-1]:]


def normalize_start_codes(unit: bytes) -> bytes:
  out = bytearray()
  last = 0
  for pos in _start_codes(unit):
    if pos > 0 and unit[pos - 1] == 0:
      continue
    out += unit[last:pos]
    out += b"\x00"
    last = pos
  out += unit[last:]
  return bytes(out)


class LiveUiStreamer(ScreenRecorder):
  def __init__(self, width: int, height: int, target_fps: int):
    super().__init__(width, height, target_fps)
    self._param_key = LIVE_PARAM_KEY
    self._max_duration = float("inf")
    self._capture_fps = max(1, min(LIVE_FPS, target_fps))
    self._frame_interval = max(1, round(target_fps / self._capture_fps))
    self._reader: threading.Thread | None = None
    self._sock: socket.socket | None = None
    self._reader_stop = threading.Event()

  def _start(self, app_render_texture) -> None:
    self._prepare_textures(app_render_texture)

    gop = str(self._capture_fps)
    args = [
      "ffmpeg", "-v", "error", "-nostats",
      "-f", "rawvideo", "-pix_fmt", "rgba",
      "-s", f"{self._rec_width}x{self._rec_height}",
      "-r", str(self._capture_fps), "-i", "pipe:0",
      "-vf", "vflip,format=yuv420p",
      "-c:v", "libx264", "-preset", "ultrafast", "-tune", "zerolatency",
      "-profile:v", "baseline", "-b:v", LIVE_BITRATE, "-maxrate", LIVE_BITRATE, "-bufsize", LIVE_BITRATE,
      "-x264-params", f"repeat-headers=1:aud=1:keyint={gop}:min-keyint={gop}:scenecut=0:bframes=0:threads=1",
      "-threads", "1",
      "-f", "h264", "pipe:1",
    ]
    try:
      self._proc = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE, preexec_fn=lambda: os.nice(10))
    except OSError as e:
      cloudlog.exception(f"live_ui_stream: failed to start ffmpeg: {e}")
      self._release_textures()
      self._params.put_bool_nonblocking(self._param_key, False)
      return

    self._drain_stderr(self._proc)
    self._queue = queue.Queue(maxsize=8)
    self._start_writer()
    self._reader_stop.clear()
    self._reader = threading.Thread(target=self._read_loop, args=(self._proc,), daemon=True)
    self._reader.start()

    self._frame_idx = 0
    self._dropped = 0
    self._backoff_skips = 0
    self._last_frame_t = 0.0
    self._frame_time_ema = 0.0
    self._start_time = time.monotonic()
    self._active = True
    cloudlog.event("live_ui_stream: started", size=f"{self._rec_width}x{self._rec_height}", fps=self._capture_fps)

  def _connect(self) -> socket.socket | None:
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.settimeout(SEND_TIMEOUT_S)
    try:
      sock.connect(LIVE_SOCKET_PATH)
    except OSError:
      sock.close()
      return None
    return sock

  def _read_loop(self, proc: subprocess.Popen) -> None:
    buf = b""
    last_attempt = 0.0
    sock: socket.socket | None = None
    while not self._reader_stop.is_set():
      chunk = proc.stdout.read1(65536)
      if not chunk:
        break
      buf += chunk
      units, buf = split_access_units(buf)
      if len(buf) > LIVE_MAX_ACCESS_UNIT_BYTES:
        buf = b""
      for unit in units:
        if sock is None and time.monotonic() - last_attempt >= RECONNECT_INTERVAL_S:
          last_attempt = time.monotonic()
          sock = self._connect()
        if sock is None:
          continue
        payload = normalize_start_codes(unit)
        try:
          sock.sendall(struct.pack(">I", len(payload)) + payload)
        except OSError:
          sock.close()
          sock = None
    if sock is not None:
      sock.close()

  def _stop(self, clear_param: bool) -> None:
    self._active = False
    proc, q, writer, reader = self._proc, self._queue, self._writer, self._reader
    self._proc, self._queue, self._writer, self._reader = None, None, None, None
    self._release_textures()
    if clear_param:
      self._params.put_bool_nonblocking(self._param_key, False)
      self._await_param_clear = True

    def _finalize():
      self._reader_stop.set()
      try:
        if q is not None:
          q.put(None)
        if writer is not None:
          writer.join(timeout=5)
        if proc is not None:
          if proc.stdin is not None:
            try:
              proc.stdin.close()
            except OSError:
              pass
          try:
            proc.wait(timeout=5)
          except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)
        if reader is not None:
          reader.join(timeout=5)
      except Exception:
        cloudlog.exception("live_ui_stream: finalize failed")

    t = threading.Thread(target=_finalize, daemon=True)
    t.start()
    self._finalizers = [f for f in self._finalizers if f.is_alive()] + [t]
    cloudlog.event("live_ui_stream: stopped", dropped=self._dropped)

  def draw_indicator(self, width: int) -> None:
    return


class FrameCapture:
  def __init__(self, *members: ScreenRecorder):
    self._members = members

  @property
  def active(self) -> bool:
    return any(m.active for m in self._members)

  @property
  def render_texture(self):
    for m in self._members:
      if m.render_texture is not None:
        return m.render_texture
    return None

  def update(self, app_render_texture) -> None:
    for m in self._members:
      m.update(app_render_texture)

  def begin_frame(self) -> bool:
    return any([m.begin_frame() for m in self._members])

  def capture(self, frame_rt) -> None:
    for m in self._members:
      m.capture(frame_rt)

  def draw_indicator(self, width: int) -> None:
    for m in self._members:
      m.draw_indicator(width)

  def close(self) -> None:
    for m in self._members:
      m.close()
