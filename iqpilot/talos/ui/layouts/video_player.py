from __future__ import annotations

import collections
import fcntl
import os
import shutil
import signal
import select
import subprocess
import tempfile
import threading
import time
import numpy as np
import raylib_nb as rl
from collections.abc import Callable
from dataclasses import dataclass

from iqpilot.talos.ui.lib.local_routes import local_route_audio_paths
from iqpilot.talos.ui.lib import route_video
from iqpilot.talos.ui.lib import cloud_routes_shim as cloud
from iqpilot.talos.ui.ui_state import device

from iqpilot.talos.ui.widgets.screen_header import ScreenHeader, HEADER_HEIGHT
from iqpilot.talos.ui.lib.local_routes import (
  CAMERA_LABELS,
  compute_route_distance_miles,
  get_local_route,
  local_route_camera_paths,
)
from iqpilot.system.ui.lib.application import gui_app, FontWeight, MousePos
from iqpilot.system.ui.lib.multilang import tr
from iqpilot.system.ui.lib.text_measure import draw_dotted_text, measure_text_cached
from iqpilot.system.ui.widgets import Widget

MARGIN = 40
SPACING = 25
PLAY_R = 70
SKIP_R = 56
SKIP_OFFSET = PLAY_R + 64 + SKIP_R
SHARE_R = 40
CAM_TAB_H = 66
CAM_TAB_GAP = 14
AUTOHIDE_S = 3.0
STALE_FRAME_TOL = 120

TEAL = rl.Color(16, 185, 169, 255)
GLYPH_DARK = rl.Color(8, 16, 16, 255)
MUTED = rl.Color(160, 160, 165, 255)
VIDEO_FPS = 20.0
NOMINAL_SEGMENT_FRAMES = int(VIDEO_FPS * 60)


def _find_bin(name: str) -> str | None:
  for p in (f"/usr/bin/{name}", f"/usr/local/bin/{name}"):
    if os.path.exists(p):
      return p
  return shutil.which(name)


def _find_hwdec() -> str | None:
  try:
    from iqpilot.common.basedir import BASEDIR
    path = os.path.join(BASEDIR, "iqpilot", "system", "loggerd", "encoder", "v4l_decode")
    return path if os.path.exists(path) else None
  except Exception:
    return None



def _drop_to_normal_priority() -> None:
  try:
    os.sched_setscheduler(0, os.SCHED_OTHER, os.sched_param(0))
    os.sched_setaffinity(0, set(range(os.cpu_count() or 1)))
  except (AttributeError, OSError, PermissionError, ValueError):
    pass


def _uses_hw_decode(sources: list[str]) -> bool:
  if not sources or sources[0].startswith(("http://", "https://")):
    return False
  return sources[0].split("?")[0].endswith((".hevc", "dashcam.ts"))


def _seeks_from_segment_idr(sources: list[str]) -> bool:
  return bool(sources) and sources[0].split("?")[0].endswith("dashcam.ts")


def _hw_decode_command(ffmpeg: str, hwdec: str, playlist: str, source: str, local_frame: int, nv12: bool = False) -> str:
  import shlex
  ff = [ffmpeg, "-hide_banner", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", playlist]
  dec = [hwdec] + (["--nv12"] if nv12 else [])
  if source.split("?")[0].endswith(".ts"):
    if local_frame > 0:
      dec += ["--skip", str(local_frame)]
  elif local_frame > 0:
    ff += ["-ss", f"{local_frame / VIDEO_FPS:.3f}"]
  ff += ["-an", "-c:v", "copy", "-bsf:v", "dump_extra", "-f", "hevc", "pipe:1"]
  dec += ["pipe:0"]
  return " ".join(shlex.quote(a) for a in ff) + " | " + " ".join(shlex.quote(a) for a in dec)


@dataclass
class _DecodedFrame:
  global_frame: int
  frame: object


PREBUFFER_BYTES = 64_000_000
PIPE_BYTES = 4 << 20
F_SETPIPE_SZ = 1031


def _plane_available() -> bool:
  app = getattr(getattr(rl, "Backend", None), "app", None)
  return app is not None and hasattr(app, "show_camera")


def _grow_pipe(pipe) -> None:
  try:
    fcntl.fcntl(pipe.fileno(), F_SETPIPE_SZ, PIPE_BYTES)
  except (OSError, ValueError, AttributeError):
    pass
SEEK_AHEAD_FRAMES = 150


class _CloudProxy:

  def __init__(self, urls: list[str]):
    import http.server
    import requests

    proxy = self
    self._session = requests.Session()

    class Handler(http.server.BaseHTTPRequestHandler):
      protocol_version = "HTTP/1.1"

      def log_message(self, *a):
        pass

      def do_GET(self):
        try:
          idx = int(self.path.strip("/").split("?")[0])
          url = proxy._urls[idx]
        except Exception:
          self.send_error(404)
          return
        headers = {}
        rng = self.headers.get("Range")
        if rng:
          headers["Range"] = rng
        try:
          up = proxy._session.get(url, headers=headers, stream=True, timeout=20)
        except Exception:
          self.send_error(502)
          return
        try:
          self.send_response(up.status_code)
          for h in ("Content-Length", "Content-Range", "Accept-Ranges", "Content-Type"):
            if h in up.headers:
              self.send_header(h, up.headers[h])
          self.end_headers()
          for chunk in up.iter_content(chunk_size=65536):
            if chunk:
              self.wfile.write(chunk)
        except Exception:
          pass
        finally:
          up.close()

    self._urls = list(urls)
    self._server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    self._server.daemon_threads = True
    self.port = self._server.server_address[1]
    threading.Thread(target=self._serve, daemon=True).start()

  def _serve(self):
    _drop_to_normal_priority()
    self._server.serve_forever()

  def local_urls(self) -> list[str]:
    return [f"http://127.0.0.1:{self.port}/{i}" for i in range(len(self._urls))]

  def stop(self) -> None:
    try:
      self._server.shutdown()
      self._server.server_close()
    except Exception:
      pass


class _StreamFrameWorker:

  def __init__(self, sources: list[str], status: str | None = None, camera: str = "road"):
    self._camera = camera
    self._output_seek = _seeks_from_segment_idr(sources)
    self._proxy: _CloudProxy | None = None
    if sources and sources[0].startswith(("http://", "https://")):
      self._proxy = _CloudProxy(sources)
      sources = self._proxy.local_urls()
    self._sources = list(sources)
    self._ffmpeg = _find_bin("ffmpeg")
    self._ffprobe = _find_bin("ffprobe")
    self._hwdec = _find_hwdec() if _uses_hw_decode(self._sources) else None
    self.total_frames = max(1, len(self._sources) * NOMINAL_SEGMENT_FRAMES)
    self._dims: tuple[int, int] | None = None
    self._prebuffer = 60
    self._playlist = self._write_playlist()
    self._hw_playlist: str | None = None

    self._cv = threading.Condition()
    self._status_lock = threading.Lock()
    self._buf: dict[int, object] = {}
    self._mode = route_video.SW_RGB
    self._base = 0
    self._run_start = 0
    self._target = 0
    self._need_seek = True
    self._seek_to = 0
    self._stop = False
    self._proc_lock = threading.Lock()
    self._proc: subprocess.Popen | None = None
    self._status = status or tr("Loading video")
    self._thread = threading.Thread(target=self._run, daemon=True)
    self._thread.start()

  def _write_playlist(self, start_idx: int = 0) -> str | None:
    srcs = self._sources[start_idx:]
    if not srcs:
      return None
    fd, path = tempfile.mkstemp(suffix=".txt", prefix="iqroute_")
    with os.fdopen(fd, "w") as f:
      for s in srcs:
        f.write("file '%s'\n" % s.replace("'", "'\\''"))
        f.write("duration %.3f\n" % (NOMINAL_SEGMENT_FRAMES / VIDEO_FPS))
    return path

  def stop(self) -> None:
    with self._cv:
      self._stop = True
      self._buf.clear()
      self._cv.notify_all()
    with self._proc_lock:
      if self._proc is not None:
        self._signal_stop(self._proc)
    self._thread.join(timeout=0.2)

  @staticmethod
  def _signal_stop(proc) -> None:
    try:
      os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
      pass

  def _start_process(self, *args, **kwargs):
    with self._proc_lock:
      if self._stop:
        raise InterruptedError("Playback closed")
      self._proc = subprocess.Popen(*args, **kwargs)
      return self._proc

  def request_frame(self, frame_idx: int) -> None:
    frame_idx = max(0, min(self.total_frames - 1, int(frame_idx)))
    with self._cv:
      self._target = frame_idx
      oldest = min(self._buf) if self._buf else self._run_start
      if frame_idx < oldest or frame_idx > self._base + SEEK_AHEAD_FRAMES:
        self._need_seek = True
        self._seek_to = frame_idx
      self._cv.notify_all()

  def pop_result(self) -> _DecodedFrame | None:
    with self._cv:
      if not self._buf:
        return None
      target = self._target
      key = route_video.pick_frame(list(self._buf), target)
      frame = self._buf[key]
    return _DecodedFrame(key, frame)

  def status(self) -> str:
    with self._status_lock:
      return self._status

  def _set_status(self, status: str) -> None:
    with self._status_lock:
      self._status = status

  def _probe_dims(self) -> tuple[int, int] | None:
    if self._dims is not None or self._ffprobe is None or not self._sources:
      return self._dims
    try:
      probe = self._start_process(
        [self._ffprobe, "-v", "quiet", "-select_streams", "v:0", "-show_entries",
         "stream=width,height", "-of", "csv=p=0:s=x", self._sources[0]],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, start_new_session=True)
      try:
        out = probe.communicate(timeout=20)[0].strip()
      finally:
        self._kill(probe)
        with self._proc_lock:
          self._proc = None
      line = next((ln for ln in out.splitlines() if "x" in ln), "")
      w, h = (int(v) for v in line.split("x")[:2])
      self._dims = (w, h)
    except Exception:
      self._dims = None
    return self._dims

  def _spawn(self, start_frame: int) -> subprocess.Popen:
    start_s = max(0.0, start_frame / VIDEO_FPS)
    if self._hwdec:
      seg_idx = min(len(self._sources) - 1, int(start_frame // NOMINAL_SEGMENT_FRAMES))
      local_frame = max(0, start_frame - seg_idx * NOMINAL_SEGMENT_FRAMES)
      if self._hw_playlist:
        try:
          os.unlink(self._hw_playlist)
        except OSError:
          pass
      self._hw_playlist = self._write_playlist(seg_idx)
      cmd = _hw_decode_command(self._ffmpeg, self._hwdec, self._hw_playlist, self._sources[seg_idx], local_frame,
                               nv12=self._mode == route_video.HW_NV12)
      try:
        from iqpilot.common.swaglog import cloudlog
        cloudlog.warning(f"video_player: HW decode path ({self._hwdec})")
      except Exception:
        pass
      proc = self._start_process(cmd, shell=True, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                 bufsize=0, start_new_session=True)
      _grow_pipe(proc.stdout)
      return proc

    cmd = [self._ffmpeg, "-hide_banner", "-loglevel", "error", "-threads", "2"]
    playlist = self._playlist
    if self._proxy is not None:
      cmd += ["-protocol_whitelist", "file,http,tcp"]
    seg_idx = min(len(self._sources) - 1, int(start_frame // NOMINAL_SEGMENT_FRAMES))
    start_s = max(0.0, (start_frame - seg_idx * NOMINAL_SEGMENT_FRAMES) / VIDEO_FPS)
    if seg_idx > 0:
      if self._hw_playlist:
        try:
          os.unlink(self._hw_playlist)
        except OSError:
          pass
      self._hw_playlist = self._write_playlist(seg_idx)
      playlist = self._hw_playlist
    seek = ["-ss", f"{start_s:.3f}"] if start_s > 0.05 else []
    cmd += [] if self._output_seek else seek
    cmd += ["-f", "concat", "-safe", "0", "-i", playlist]
    cmd += seek if self._output_seek else []
    cmd += ["-f", "rawvideo", "-pix_fmt", "rgb24", "-"]
    return self._start_process(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0,
                            start_new_session=True)

  @staticmethod
  def _kill(proc) -> None:
    if proc is None:
      return
    try:
      os.killpg(proc.pid, signal.SIGKILL)
    except Exception:
      try:
        proc.kill()
      except Exception:
        pass
    try:
      proc.wait(timeout=1.0)
    except Exception:
      pass
    if proc.stdout is not None:
      proc.stdout.close()

  def _read_into(self, pipe, arr) -> bool:
    mv = memoryview(arr).cast("B")
    n = arr.nbytes
    got = 0
    deadline = time.monotonic() + 10.0
    while got < n:
      with self._cv:
        if self._stop or self._need_seek:
          return False
      if time.monotonic() >= deadline:
        self._set_status(tr("Video decoder stalled — seek or reopen the route"))
        return False
      if not select.select([pipe], [], [], 0.1)[0]:
        continue
      r = os.readv(pipe.fileno(), [mv[got:]])
      if not r:
        return False
      got += r
    return True

  def _run(self) -> None:
    _drop_to_normal_priority()
    try:
      self._decode_loop()
    except Exception:
      if not self._stop:
        self._set_status(tr("Unable to load video"))
    finally:
      with self._proc_lock:
        proc, self._proc = self._proc, None
      self._kill(proc)
      with self._cv:
        self._buf.clear()
      if self._proxy is not None:
        self._proxy.stop()
      for playlist in (self._playlist, self._hw_playlist):
        if playlist:
          try:
            os.unlink(playlist)
          except OSError:
            pass

  def _decode_loop(self) -> None:
    if self._ffmpeg is None or self._playlist is None:
      self._set_status(tr("Unable to load video"))
      return
    dims = self._probe_dims()
    for _ in range(2):
      if dims is not None or self._stop:
        break
      with self._cv:
        if not self._stop:
          self._cv.wait(2.0)
      dims = self._probe_dims()
    if dims is None:
      self._set_status(tr("Unable to load video"))
      return
    w, h = dims
    self._mode = route_video.decoder_mode(self._sources, self._hwdec, _plane_available(), dims, self._camera)
    self._prebuffer = max(1, min(30, PREBUFFER_BYTES // max(1, route_video.frame_bytes(self._mode, w, h))))
    proc: subprocess.Popen | None = None
    try:
      while not self._stop:
        with self._cv:
          restart = self._need_seek or proc is None
          if restart:
            self._need_seek = False
            seek_to = self._seek_to
        if restart:
          self._kill(proc)
          proc = None
          with self._cv:
            self._buf.clear()
            self._base = seek_to
            self._run_start = seek_to
          proc = self._spawn(seek_to)
          frames_this_run = 0

        with self._cv:
          while (not self._stop and not self._need_seek
                 and self._base - self._target >= self._prebuffer):
            self._cv.wait(0.1)
          if self._stop or self._need_seek:
            continue

        frame = route_video.new_frame(self._mode, w, h)
        if not self._read_into(proc.stdout, route_video.frame_buffer(frame)):
          self._kill(proc)
          with self._proc_lock:
            self._proc = None
          proc = None
          with self._cv:
            hw_failed = bool(self._hwdec) and frames_this_run == 0 and not self._need_seek and not self._stop
            if hw_failed:
              self._hwdec = None
              self._mode = route_video.SW_RGB
              self._prebuffer = max(1, min(30, PREBUFFER_BYTES // max(1, w * h * 3)))
              self._need_seek = True
              self._seek_to = self._run_start
            elif not self._stop and not self._need_seek and self._base > 0:
              self.total_frames = max(1, self._base)
          if hw_failed:
            continue
          with self._cv:
            while not self._stop and not self._need_seek:
              self._cv.wait(0.2)
          continue

        with self._cv:
          if self._need_seek or self._stop:
            continue
          self._buf[self._base] = frame
          over = len(self._buf) - self._prebuffer
          if over > 0:
            for k in sorted(self._buf)[:over]:
              del self._buf[k]
          self._base += 1
          frames_this_run += 1
          self._cv.notify_all()
        self._set_status("")
    finally:
      self._kill(proc)
      with self._proc_lock:
        self._proc = None


class _RouteAudioPlayer:

  SAMPLE_RATE = 48000
  CHANNELS = 2

  def __init__(self, ts_paths: list[str]):
    self._ts_paths = list(ts_paths)
    self._ffmpeg = _find_bin("ffmpeg")
    self._aplay = _find_bin("aplay")
    self._ff: subprocess.Popen | None = None
    self._ap: subprocess.Popen | None = None
    self._lock = threading.Lock()

  @property
  def available(self) -> bool:
    return bool(self._ts_paths and self._ffmpeg and self._aplay)

  def _kill(self) -> None:
    for proc in (self._ap, self._ff):
      if proc is not None:
        try:
          proc.kill()
        except Exception:
          pass
        try:
          proc.wait(timeout=0.2)
        except subprocess.TimeoutExpired:
          pass
    self._ff = self._ap = None

  def stop(self) -> None:
    with self._lock:
      self._kill()

  def play_from(self, start_s: float) -> None:
    if not self.available:
      return
    with self._lock:
      self._kill()
      concat = "concat:" + "|".join(self._ts_paths)
      try:
        self._ff = subprocess.Popen(
          [self._ffmpeg, "-v", "quiet", "-ss", f"{max(0.0, start_s):.3f}", "-i", concat,
           "-vn", "-f", "s16le", "-ar", str(self.SAMPLE_RATE), "-ac", str(self.CHANNELS), "-"],
          stdout=subprocess.PIPE)
        self._ap = subprocess.Popen(
          [self._aplay, "-q", "-f", "S16_LE", "-c", str(self.CHANNELS), "-r", str(self.SAMPLE_RATE)],
          stdin=self._ff.stdout)
        if self._ff.stdout is not None:
          self._ff.stdout.close()
      except Exception:
        self._kill()


class VideoPlayerLayout(Widget):

  def __init__(self):
    super().__init__()
    self._header = self._child(ScreenHeader(lambda: tr("Video Player")))
    self._play_icon = gui_app.texture("icons/iq/play.png", 70, 70, keep_aspect_ratio=True)
    self._skip_back_icon = gui_app.texture("icons/iq/rotate-ccw.png", 78, 78, keep_aspect_ratio=True)
    self._skip_fwd_icon = gui_app.texture("icons/iq/rotate-cw.png", 78, 78, keep_aspect_ratio=True)
    self._route: str | None = None
    self._playing = False
    self._progress = 0.0
    self._duration = 1.0

    self._cameras: tuple[str, ...] = ()
    self._camera: str = "road"
    self._cam_tab_rects: list[tuple[rl.Rectangle, str]] = []

    self._is_cloud: bool = False
    self._cloud_fullname: str = ""
    self._dongle: str | None = None

    self._meta_label: str = ""
    self._distance_miles: float | None = None
    self._miles_route: str | None = None

    self._speed = 1.0
    self._speed_rect = rl.Rectangle(0, 0, 0, 0)
    self._play_rect = rl.Rectangle(0, 0, 0, 0)
    self._skip_back_rect = rl.Rectangle(0, 0, 0, 0)
    self._skip_fwd_rect = rl.Rectangle(0, 0, 0, 0)
    self._share_rect = rl.Rectangle(0, 0, 0, 0)
    self._track_x0 = 0.0
    self._track_w = 1.0
    self._track_rect = rl.Rectangle(0, 0, 0, 0)
    self._dragging = False
    self._was_down = False
    self._audio: _RouteAudioPlayer | None = None
    self._worker: _StreamFrameWorker | None = None
    self._texture: rl.Texture | None = None
    self._texture_size: tuple[int, int] = (0, 0)
    self._status = ""
    self._last_playback_t = 0.0
    self._last_interaction = 0.0
    self._press_revealed = False
    self._last_decoded_idx = -1
    self._last_uploaded_idx = -1
    self._plane_frames: collections.deque = collections.deque(maxlen=4)
    self._plane_active = False
    self._pending_plane = None

  def set_on_back(self, cb: Callable[[], None]) -> None:
    self._header.set_on_back(cb)

  def set_route(self, route: str | None) -> None:
    self._cancel_miles_computation()
    self._stop_worker()
    self._stop_audio()
    self._clear_texture()
    self._route = route
    self._playing = False
    self._progress = 0.0
    self._status = ""
    self._last_playback_t = rl.get_time()
    self._cameras = ()
    self._cam_tab_rects = []
    self._distance_miles = None

    if not route:
      self._header.set_title(tr("Video Player"))
      self._meta_label = ""
      return

    info = get_local_route(route)
    self._is_cloud = info is None
    if info is not None:
      self._cameras = info.cameras
      self._header.set_title(info.label)
      self._meta_label = self._fmt(info.duration_s)
      self._duration = max(1.0, info.duration_s)
      self._audio = _RouteAudioPlayer(local_route_audio_paths(route))
      self._start_miles_computation(route)
    else:
      self._dongle = cloud.get_dongle_id()
      self._cloud_fullname = f"{self._dongle}|{route}" if self._dongle else route
      self._cameras = ("road",)
      self._header.set_title(route)
      self._meta_label = tr("Cloud only")
      self._audio = None

    self._camera = "road" if "road" in self._cameras else (self._cameras[0] if self._cameras else "road")
    self._load_camera(preserve_progress=False)

  def _stop_audio(self) -> None:
    if self._audio is not None:
      self._audio.stop()

  def _sync_audio(self) -> None:
    if self._audio is None:
      return
    if self._playing and not self._dragging:
      self._audio.play_from(self._progress * self._duration)
    else:
      self._audio.stop()

  def _load_camera(self, preserve_progress: bool = True) -> None:
    self._stop_worker()
    self._last_decoded_idx = -1
    self._last_uploaded_idx = -1
    if not preserve_progress:
      self._progress = 0.0
    if not self._route:
      return

    if self._is_cloud:
      urls = cloud.cloud_route_camera_urls(self._dongle, self._cloud_fullname, self._camera) if self._dongle else []
      if not urls:
        self._status = tr("Cloud video unavailable")
        return
      self._status = ""
      self._worker = _StreamFrameWorker(urls, status=tr("Streaming from cloud"))
      self._duration = max(1.0, self._worker.total_frames / VIDEO_FPS)
      self._request_current_frame()
      return

    camera_paths = local_route_camera_paths(self._route, self._camera)
    if not camera_paths:
      self._status = tr("No video for this camera")
      return

    self._status = ""
    self._worker = _StreamFrameWorker(camera_paths, camera=self._camera)
    self._duration = max(1.0, self._worker.total_frames / VIDEO_FPS)
    self._request_current_frame()

  def _select_camera(self, camera: str) -> None:
    if camera == self._camera or camera not in self._cameras:
      return
    self._camera = camera
    self._clear_texture()
    self._load_camera(preserve_progress=True)

  def _start_miles_computation(self, route: str) -> None:
    self._cancel_miles_computation()
    cancel = self._miles_cancel = threading.Event()
    self._miles_route = route

    def _worker():
      _drop_to_normal_priority()
      try:
        miles = compute_route_distance_miles(route, cancel=cancel)
      except Exception:
        from iqpilot.common.swaglog import cloudlog
        cloudlog.exception("video_player: route distance failed")
        miles = None
      if not cancel.is_set() and self._miles_route == route:
        self._distance_miles = -1.0 if miles is None else miles

    threading.Thread(target=_worker, daemon=True).start()

  def _cancel_miles_computation(self):
    if cancel := getattr(self, "_miles_cancel", None):
      cancel.set()

  def show_event(self):
    super().show_event()
    device.set_override_interactive_timeout(24 * 60 * 60)

  def hide_event(self):
    super().hide_event()
    self._stop_worker()
    self._stop_audio()
    self._cancel_miles_computation()
    self._clear_texture()
    self._playing = False
    device.set_override_interactive_timeout(None)

  def _stop_worker(self) -> None:
    if self._worker is not None:
      self._worker.stop()
      self._worker = None

  def _clear_texture(self) -> None:
    if self._texture is not None:
      rl.unload_texture(self._texture)
      self._texture = None
    self._texture_size = (0, 0)
    self._plane_active = False
    self._pending_plane = None

  def _request_current_frame(self) -> None:
    if self._worker is None:
      return
    frame_idx = route_video.frame_index(self._progress, self._worker.total_frames)
    self._worker.request_frame(frame_idx)

  def _consume_decoded_frame(self) -> None:
    if self._worker is None:
      return
    result = self._worker.pop_result()
    if result is None:
      return

    total = max(1, self._worker.total_frames)
    target_frame = self._progress * (total - 1)
    if abs(result.global_frame - target_frame) > STALE_FRAME_TOL:
      return

    if result.global_frame == self._last_uploaded_idx:
      return

    frame = result.frame
    if isinstance(frame, route_video.Nv12Frame):
      self._plane_frames.append(frame)
      self._plane_active = True
      self._pending_plane = frame
      self._last_decoded_idx = result.global_frame
      self._last_uploaded_idx = result.global_frame
      return
    self._plane_active = False
    height, width = frame.shape[:2]
    if self._texture is None or self._texture_size != (width, height):
      if self._texture is not None:
        rl.unload_texture(self._texture)
      image = rl.Image(None, width, height, 1, rl.PixelFormat.PIXELFORMAT_UNCOMPRESSED_R8G8B8)
      self._texture = rl.load_texture_from_image(image)
      rl.set_texture_filter(self._texture, rl.TextureFilter.TEXTURE_FILTER_BILINEAR)
      self._texture_size = (width, height)

    rl.update_texture(self._texture, frame)
    self._last_decoded_idx = result.global_frame
    self._last_uploaded_idx = result.global_frame

  def _advance_playback(self) -> None:
    now = rl.get_time()
    if not self._playing or self._dragging:
      self._last_playback_t = now
      return

    dt = max(0.0, now - self._last_playback_t)
    self._last_playback_t = now
    if self._worker is not None:
      real = max(1.0, self._worker.total_frames / VIDEO_FPS)
      if real < self._duration and not self._is_cloud:
        self._meta_label = self._fmt(real)
      self._duration = real
    total = self._worker.total_frames if self._worker is not None else 1
    last = self._last_decoded_idx if self._worker is not None else -1
    self._progress = route_video.advance_progress(self._progress, dt, self._speed, self._duration, last, total)
    if self._progress >= 1.0:
      self._playing = False
      self._stop_audio()
    self._request_current_frame()

  @staticmethod
  def _fmt(seconds: float) -> str:
    s = max(0, int(seconds))
    return f"{s // 60}:{s % 60:02d}"

  def _controls_visible(self, now: float) -> bool:
    return (not self._playing) or (now - self._last_interaction < AUTOHIDE_S)

  def _note_interaction(self) -> None:
    self._last_interaction = rl.get_time()


  def _meta_parts(self) -> list[str]:
    parts: list[str] = []
    if self._meta_label:
      parts.append(self._meta_label)
    if self._distance_miles is not None and self._distance_miles >= 0.05:
      parts.append(f"{self._distance_miles:.1f} mi")
    elif self._distance_miles is None and self._route and not self._is_cloud:
      parts.append(tr("calculating miles..."))
    return parts

  def _render(self, rect: rl.Rectangle):
    now = rl.get_time()
    device.set_override_interactive_timeout(24 * 60 * 60)
    self._advance_playback()
    self._consume_decoded_frame()

    rl.draw_rectangle_rec(rect, rl.Color(6, 7, 9, 255))
    if self._plane_active:
      self._present_plane(rect)
    else:
      self._draw_video_cover(rect)

    controls = self._controls_visible(now)

    rl.draw_rectangle_gradient_v(int(rect.x), int(rect.y), int(rect.width), 240,
                                 rl.Color(0, 0, 0, 200), rl.Color(0, 0, 0, 0))
    header_rect = rl.Rectangle(rect.x + MARGIN, rect.y + MARGIN, rect.width - 2 * MARGIN, HEADER_HEIGHT)
    self._header.render(header_rect)
    self._render_share(header_rect)
    self._render_speed(header_rect)

    meta_y = header_rect.y + HEADER_HEIGHT + 6
    parts = self._meta_parts()
    if parts:
      draw_dotted_text(gui_app.font(FontWeight.MEDIUM), parts, rect.x + MARGIN + 4, meta_y, 28, MUTED)
    self._render_cam_tabs(rect.x + MARGIN, meta_y + 40)

    if self._texture is None and not self._plane_active:
      self._draw_center_spinner(rect, now)

    cx = rect.x + rect.width / 2
    cy = rect.y + rect.height / 2
    self._skip_back_rect = self._circle_rect(cx - SKIP_OFFSET, cy, SKIP_R)
    self._skip_fwd_rect = self._circle_rect(cx + SKIP_OFFSET, cy, SKIP_R)
    self._play_rect = self._circle_rect(cx, cy, PLAY_R)
    if controls and (self._texture is not None or self._plane_active):
      self._draw_skip(cx - SKIP_OFFSET, cy, SKIP_R, forward=False)
      self._draw_skip(cx + SKIP_OFFSET, cy, SKIP_R, forward=True)
      self._draw_play(cx, cy)

    bar_y = rect.y + rect.height - MARGIN - 20
    if controls:
      rl.draw_rectangle_gradient_v(int(rect.x), int(rect.y + rect.height - 200), int(rect.width), 200,
                                   rl.Color(0, 0, 0, 0), rl.Color(0, 0, 0, 210))
      self._render_scrub(rect.x + MARGIN, rect.width - 2 * MARGIN, bar_y)
    else:
      self._track_rect = rl.Rectangle(0, 0, 0, 0)
    self._update_drag()

  def _circle_rect(self, cx, cy, r):
    return rl.Rectangle(cx - r, cy - r, r * 2, r * 2)

  def _present_plane(self, rect: rl.Rectangle) -> None:
    app = rl.Backend.app
    frame = getattr(self, "_pending_plane", None)
    if frame is None and not self._plane_frames:
      return
    frame = frame or self._plane_frames[-1]
    dst = route_video.cover_dst(rect.x, rect.y, rect.width, rect.height, frame.width, frame.height)
    app.camera_marked_frame = rl.Backend._frames
    if self._pending_plane is not None or app.camera is None or app.camera.latest() is None:
      app.show_camera(frame, dst)
      self._pending_plane = None
    hole = app.camera_hole
    if app.camera is not None and app.camera.latest() is not None and hole is not None:
      rl.clear_camera_hole(hole[0], hole[1], hole[0] + hole[2], hole[1] + hole[3])

  def _draw_video_cover(self, rect: rl.Rectangle) -> None:
    if self._texture is None:
      return
    width, height = self._texture_size
    if width <= 0 or height <= 0:
      return
    scale = max(rect.width / width, rect.height / height)
    crop_w = rect.width / scale
    crop_h = rect.height / scale
    src = rl.Rectangle((width - crop_w) / 2, (height - crop_h) / 2, crop_w, crop_h)
    rl.draw_texture_pro(self._texture, src, rect, rl.Vector2(0, 0), 0.0, rl.WHITE)

  def _draw_center_spinner(self, rect: rl.Rectangle, now: float) -> None:
    cx = rect.x + rect.width / 2
    cy = rect.y + rect.height / 2
    a = (now * 280) % 360
    rl.draw_ring(rl.Vector2(cx, cy), 34, 42, 0, 360, 48, rl.Color(255, 255, 255, 35))
    rl.draw_ring(rl.Vector2(cx, cy), 34, 42, a, a + 90, 24, TEAL)
    label = self._status or (self._worker.status() if self._worker is not None else "") \
      or tr("Loading %s") % CAMERA_LABELS.get(self._camera, "")
    if label:
      f = gui_app.font(FontWeight.MEDIUM)
      ts = measure_text_cached(f, label, 30)
      rl.draw_text_ex(f, label, rl.Vector2(int(cx - ts.x / 2), int(cy + 64)), 30, 0, rl.Color(220, 224, 230, 255))

  def _render_cam_tabs(self, x: float, y: float) -> None:
    self._cam_tab_rects = []
    if len(self._cameras) <= 1:
      return
    font = gui_app.font(FontWeight.MEDIUM)
    fs = 28
    pad = 24
    tx = x
    for cam in self._cameras:
      label = CAMERA_LABELS.get(cam, cam)
      tw = measure_text_cached(font, label, fs).x + pad * 2
      tab = rl.Rectangle(tx, y, tw, CAM_TAB_H)
      selected = cam == self._camera
      rl.draw_rectangle_rounded(tab, 0.5, 16, TEAL if selected else rl.Color(30, 32, 38, 220))
      rl.draw_text_ex(font, label, rl.Vector2(int(tx + pad), int(y + (CAM_TAB_H - fs) / 2)), fs, 0,
                      GLYPH_DARK if selected else rl.Color(226, 230, 236, 255))
      self._cam_tab_rects.append((tab, cam))
      tx += tw + CAM_TAB_GAP

  def _draw_play(self, cx, cy):
    rl.draw_circle(int(cx), int(cy), PLAY_R + 4, rl.Color(0, 0, 0, 70))
    rl.draw_circle(int(cx), int(cy), PLAY_R, TEAL)
    if self._playing:
      bar_w, bar_h, gap = 15, 58, 15
      rl.draw_rectangle_rounded(rl.Rectangle(cx - gap / 2 - bar_w, cy - bar_h / 2, bar_w, bar_h), 0.4, 6, GLYPH_DARK)
      rl.draw_rectangle_rounded(rl.Rectangle(cx + gap / 2, cy - bar_h / 2, bar_w, bar_h), 0.4, 6, GLYPH_DARK)
    else:
      rl.draw_texture(self._play_icon, int(cx - self._play_icon.width / 2 + 5), int(cy - self._play_icon.height / 2),
                      GLYPH_DARK)

  def _draw_skip(self, cx, cy, r, forward: bool):
    rl.draw_circle(int(cx), int(cy), r, rl.Color(20, 22, 27, 190))
    icon = self._skip_fwd_icon if forward else self._skip_back_icon
    rl.draw_texture(icon, int(cx - icon.width / 2), int(cy - icon.height / 2), rl.WHITE)
    f = gui_app.font(FontWeight.BOLD)
    ts = measure_text_cached(f, "10", 26)
    rl.draw_text_ex(f, "10", rl.Vector2(cx - ts.x / 2, cy - ts.y / 2 + 2), 26, 0, rl.WHITE)

  def _render_speed(self, header_rect: rl.Rectangle):
    cy = header_rect.y + HEADER_HEIGHT / 2
    font = gui_app.font(FontWeight.BOLD)
    label = f"{self._speed:g}x"
    fs = 30
    w = measure_text_cached(font, label, fs).x + 44
    x = header_rect.x + header_rect.width - 2 * SHARE_R - 20 - w
    self._speed_rect = rl.Rectangle(x, cy - 34, w, 68)
    active = self._speed > 1.0
    rl.draw_rectangle_rounded(self._speed_rect, 0.5, 12, TEAL if active else rl.Color(32, 34, 40, 210))
    tw = measure_text_cached(font, label, fs).x
    rl.draw_text_ex(font, label, rl.Vector2(int(x + (w - tw) / 2), int(cy - fs / 2)), fs, 0,
                    GLYPH_DARK if active else rl.WHITE)

  def _render_share(self, header_rect: rl.Rectangle):
    sx = header_rect.x + header_rect.width - SHARE_R
    sy = header_rect.y + HEADER_HEIGHT / 2
    self._share_rect = self._circle_rect(sx, sy, SHARE_R)
    is_pressed = rl.is_mouse_button_down(rl.MouseButton.MOUSE_BUTTON_LEFT) and rl.check_collision_point_rec(rl.get_mouse_position(), self._share_rect)
    rl.draw_circle(int(sx), int(sy), SHARE_R, rl.Color(50, 53, 61, 235) if is_pressed else rl.Color(32, 34, 40, 200))
    nr = 6
    left = rl.Vector2(sx - 13, sy)
    top = rl.Vector2(sx + 13, sy - 14)
    bot = rl.Vector2(sx + 13, sy + 14)
    rl.draw_line_ex(left, top, 3, TEAL)
    rl.draw_line_ex(left, bot, 3, TEAL)
    for p in (left, top, bot):
      rl.draw_circle(int(p.x), int(p.y), nr, TEAL)

  def _render_scrub(self, x, w, bar_y):
    font = gui_app.font(FontWeight.MEDIUM)
    fs = 30
    left = self._fmt(self._progress * self._duration)
    right = "-" + self._fmt((1.0 - self._progress) * self._duration)
    lw = measure_text_cached(font, left, fs)
    rw = measure_text_cached(font, right, fs)

    self._track_x0 = x + lw.x + 24
    track_x1 = x + w - rw.x - 24
    self._track_w = max(1.0, track_x1 - self._track_x0)

    rl.draw_text_ex(font, left, rl.Vector2(x, bar_y - fs / 2), fs, 0, rl.WHITE)
    rl.draw_text_ex(font, right, rl.Vector2(x + w - rw.x, bar_y - fs / 2), fs, 0, rl.Color(200, 204, 210, 255))

    rl.draw_rectangle_rounded(rl.Rectangle(self._track_x0, bar_y - 4, self._track_w, 8), 1.0, 8, rl.Color(255, 255, 255, 60))
    fill = self._track_w * self._progress
    if fill > 0:
      rl.draw_rectangle_rounded(rl.Rectangle(self._track_x0, bar_y - 4, fill, 8), 1.0, 8, TEAL)
    hx = int(self._track_x0 + fill)
    if self._dragging:
      rl.draw_circle(hx, int(bar_y), 22, rl.Color(16, 185, 169, 70))
      rl.draw_circle(hx, int(bar_y), 17, rl.WHITE)
    else:
      rl.draw_circle(hx, int(bar_y), 13, rl.WHITE)
    self._track_rect = rl.Rectangle(self._track_x0 - 20, bar_y - 34, self._track_w + 40, 68)

  def _reset_pace_anchor(self) -> None:
    if self._worker is not None:
      self._last_decoded_idx = int(self._progress * max(0, self._worker.total_frames - 1))

  def _seek(self, delta_s: float):
    self._progress = min(1.0, max(0.0, self._progress + delta_s / self._duration))
    self._reset_pace_anchor()
    self._request_current_frame()
    self._sync_audio()

  def _update_drag(self):
    down = rl.is_mouse_button_down(rl.MouseButton.MOUSE_BUTTON_LEFT)
    mp = rl.get_mouse_position()
    if down and not self._was_down and rl.check_collision_point_rec(mp, self._track_rect):
      self._dragging = True
      self._note_interaction()
      self._stop_audio()
    if not down:
      was_dragging = self._dragging
      self._dragging = False
      if was_dragging:
        self._note_interaction()
        self._reset_pace_anchor()
        self._request_current_frame()
        self._sync_audio()
    if self._dragging:
      self._progress = min(1.0, max(0.0, (mp.x - self._track_x0) / self._track_w))
      self._note_interaction()
    self._was_down = down

  def _handle_mouse_press(self, mouse_pos: MousePos):
    self._press_revealed = not self._controls_visible(rl.get_time())
    self._note_interaction()

  def _handle_mouse_release(self, mouse_pos: MousePos):
    if self._dragging:
      return
    self._note_interaction()
    for tab, cam in self._cam_tab_rects:
      if rl.check_collision_point_rec(rl.Vector2(mouse_pos.x, mouse_pos.y), tab):
        self._select_camera(cam)
        return
    if rl.check_collision_point_rec(rl.Vector2(mouse_pos.x, mouse_pos.y), self._share_rect):
      return
    if rl.check_collision_point_rec(rl.Vector2(mouse_pos.x, mouse_pos.y), self._speed_rect):
      speeds = [1.0, 2.0, 4.0, 8.0]
      idx = speeds.index(self._speed) if self._speed in speeds else 0
      self._speed = speeds[(idx + 1) % len(speeds)]
      return
    if self._press_revealed:
      return
    if rl.check_collision_point_rec(rl.Vector2(mouse_pos.x, mouse_pos.y), self._play_rect):
      self._playing = not self._playing
      self._sync_audio()
    elif rl.check_collision_point_rec(rl.Vector2(mouse_pos.x, mouse_pos.y), self._skip_back_rect):
      self._seek(-10)
    elif rl.check_collision_point_rec(rl.Vector2(mouse_pos.x, mouse_pos.y), self._skip_fwd_rect):
      self._seek(10)
