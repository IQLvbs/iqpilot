"""

Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms

"""
from __future__ import annotations

import ctypes
import threading

from iqpilot.common.swaglog import cloudlog
from iqpilot.common.realtime import place_worker
from iqpilot.system.ui.soft import ui_stats

HELD_COMMITS = 2
CAMERA_BUFFERS = HELD_COMMITS + 2
STARVED_LOG_AFTER_S = 1.0
STARVED_LOG_EVERY_S = 10.0
IMPORT_CACHE_LIMIT = 48
DRM_IOCTL_MODE_RMFB = 0xC00464AF
TURN_GUARD = 16


class SoftCamera:
  can_import = False

  def __init__(self, ui):
    self._ui = ui
    self._lib = ui._lib
    self._bufs: list = []
    self._src = (0, 0)
    self._writing = 0
    self._held: list[int] = []
    self._reading = threading.Lock()
    self._generation = 0
    self._imported: dict[tuple, int] = {}
    self._import_generation = 0
    self._stale_imports: set[int] = set()
    self._import_failed = False
    self._lock = threading.Lock()
    self._failed = False
    self._wake = threading.Event()
    self._pending: tuple | None = None
    self._prepare: tuple | None = None
    self._published: tuple | None = None
    self._thread: threading.Thread | None = None
    self._stop = False
    self.turn_time = 0.0
    self._starved_since: float | None = None
    self._starved_logged = float("-inf")

  def _ensure(self, width: int, height: int) -> bool:
    if self._src == (width, height) and self._bufs:
      return True
    if self._failed:
      return False
    self._release()
    from iqpilot.system.ui.soft.app import _DumbBuffer
    bw, bh = (height, width) if self._ui.rot else (width, height)
    for _ in range(CAMERA_BUFFERS):
      b = _DumbBuffer()
      if self._lib.iq_dumb_nv12(self._ui.d.fd, ctypes.byref(b), bw, bh) != 0:
        cloudlog.error("soft camera: no nv12 scanout buffer")
        self._release()
        self._failed = True
        return False
      self._bufs.append(b)
    self._src = (width, height)
    return True

  def _release(self):
    for b in self._bufs:
      self._lib.iq_dumb_destroy(self._ui.d.fd, ctypes.byref(b))
    self._bufs = []
    self._src = (0, 0)
    self._published = None
    self._held = []

  def _remove_fb(self, fb_id: int) -> None:
    import fcntl
    import struct
    try:
      fcntl.ioctl(self._ui.d.fd, DRM_IOCTL_MODE_RMFB, struct.pack("I", fb_id))
    except OSError:
      pass

  def _drop_imported(self, keep: frozenset = frozenset()) -> None:
    for key, fb_id in list(self._imported.items()):
      if fb_id in keep:
        continue
      del self._imported[key]
      self._remove_fb(fb_id)
    self._drop_stale(keep)

  def _drop_stale(self, keep: frozenset) -> None:
    for fb_id in self._stale_imports - keep:
      self._stale_imports.discard(fb_id)
      self._remove_fb(fb_id)

  def _busy_fbs(self) -> frozenset:
    with self._lock:
      busy = set(self._held)
      busy.update(getattr(self._ui, "camera_busy", frozenset)())
      if self._published is not None:
        busy.add(self._published[0])
    return frozenset(busy)

  def _import(self, frame, generation: int = 0) -> int | None:
    if not self.can_import or self._import_failed or self._ui.rot or not hasattr(frame, "fd") or not hasattr(self._lib, "iq_import_nv12"):
      return None
    if generation != self._import_generation:
      self._stale_imports.update(self._imported.values())
      self._imported = {}
      self._import_generation = generation
    if self._stale_imports:
      self._drop_stale(self._busy_fbs())
    # dma-buf fds share one anon inode before Linux 5.3 (AGNOS 4.9), so st_ino cannot tell camera buffers apart
    key = (frame.fd, frame.idx, frame.width, frame.height, frame.stride, frame.uv_offset)
    fb_id = self._imported.get(key)
    if fb_id is not None:
      return fb_id
    if len(self._imported) >= IMPORT_CACHE_LIMIT:
      self._drop_imported(self._busy_fbs())
    out = ctypes.c_uint32(0)
    if self._lib.iq_import_nv12(self._ui.d.fd, frame.fd, frame.width, frame.height, frame.stride,
                                frame.uv_offset, ctypes.byref(out)) != 0:
      cloudlog.error("soft camera: nv12 import failed, copying frames")
      self._import_failed = True
      return None
    self._imported[key] = out.value
    return out.value

  def committed(self, fb_id: int) -> None:
    with self._lock:
      if not self._held or self._held[-1] != fb_id:
        self._held = (self._held + [fb_id])[-HELD_COMMITS:]

  def _free_index(self) -> int | None:
    busy = set(self._held)
    busy.update(getattr(self._ui, "camera_busy", frozenset)())
    if self._published is not None:
      busy.add(self._published[0])
    n = len(self._bufs)
    for step in range(n):
      i = (self._writing + step) % n
      if self._bufs[i].fb_id not in busy:
        return i
    return None

  def prepare(self, width: int, height: int) -> None:
    self._start()
    with self._lock:
      self._prepare = (width, height)
    self._wake.set()

  def _start(self) -> None:
    if self._thread is None:
      self._thread = threading.Thread(target=self._run, name="soft_camera", daemon=True)
      self._thread.start()

  def submit(self, frame, dst: tuple[int, int, int, int]) -> bool:
    self._start()
    with self._lock:
      self._pending = (frame, dst, self._generation)
    self._wake.set()
    return True

  def quiesce(self) -> None:
    with self._lock:
      self._pending = None
      self._generation += 1
    with self._reading:
      pass

  def _run(self):
    import time
    place_worker()
    while not self._stop:
      self._wake.wait(0.5)
      self._wake.clear()
      with self._lock:
        job, prep = self._pending, self._prepare
        self._pending = self._prepare = None
      if prep is not None and self._ui.rot:
        self._ensure(*prep)
      if job is None:
        continue
      frame, dst, generation = job
      w, h = frame.width, frame.height
      with self._reading:
        if generation == self._generation:
          fb_id = self._import(frame, generation)
          if fb_id is not None:
            with self._lock:
              self._published = (fb_id, w, h, dst)
            ui_stats.add("camera_import_frames")
            self._notify()
            continue
      if not self._ensure(w, h):
        continue
      with self._lock:
        idx = self._free_index()
      if not self._note_starved(idx is None, time.monotonic()):
        continue
      buf = self._bufs[idx]
      with self._reading:
        if generation != self._generation:
          continue
        base = frame.data.ctypes.data
        t0 = time.monotonic()
        window = self._turn_window(buf, dst)
        self._lib.iq_camera_nv12(buf.pixels, buf.pitch, buf.height, base, base + frame.uv_offset, frame.stride, w, h,
                                 1 if self._ui.rot else 0, window is not None, *(window or (0, 0, 0, 0)))
        self.turn_time = time.monotonic() - t0
        ui_stats.add("camera_rotate_frames")
        ui_stats.add("camera_rotate_seconds", self.turn_time)
      with self._lock:
        self._published = (buf.fb_id, buf.width, buf.height, dst)
        self._writing = (idx + 1) % len(self._bufs)
      self._notify()

  def _turn_window(self, buf, dst) -> tuple[int, int, int, int] | None:
    pw, ph = getattr(self._ui.d, "width", 0), getattr(self._ui.d, "height", 0)
    from iqpilot.system.ui.soft.app import clip_plane
    clipped = clip_plane(buf.width, buf.height, *dst, pw, ph) if pw and ph else None
    if clipped is None:
      return None
    sx, sy, sw, sh = clipped[:4]
    return sx - TURN_GUARD, sy - TURN_GUARD, sx + sw + TURN_GUARD, sy + sh + TURN_GUARD

  def _note_starved(self, starved: bool, now: float) -> bool:
    if not starved:
      self._starved_since = None
      return True
    if self._starved_since is None:
      self._starved_since = now
    if now - self._starved_since > STARVED_LOG_AFTER_S and now - self._starved_logged > STARVED_LOG_EVERY_S:
      self._starved_logged = now
      with self._lock:
        busy = sorted(set(self._held) | set(getattr(self._ui, "camera_busy", frozenset)()))
      cloudlog.error("soft camera: no free buffer for %.1f s, busy=%s of %s", now - self._starved_since, busy,
                     [b.fb_id for b in self._bufs])
    return False

  def _notify(self) -> None:
    hook = getattr(self._ui, "camera_published", None)
    if hook is not None:
      hook()

  def forget(self) -> None:
    self.quiesce()
    with self._lock:
      self._published = None

  def latest(self):
    with self._lock:
      return self._published

  def close(self):
    self._stop = True
    self.quiesce()
    self._wake.set()
    if self._thread is not None:
      self._thread.join(timeout=1.0)
      self._thread = None
    self._drop_imported()
    self._release()
