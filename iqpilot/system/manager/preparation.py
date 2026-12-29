# Copyright (c) 2026 IQ.Lvbs. All rights reserved. https://iqlvbs.com/terms
import os
import threading
import time
from collections.abc import Callable, Collection

from iqpilot.common import boot_phase
from iqpilot.common.swaglog import cloudlog

PREP_NICE = 10
PREP_UI_WAIT_MAX_S = 3.0
SLOW_PREPARE_S = 0.3
UI_FIRST_FRAME = "ui: first frame"
MODELS_LOADED = "iqmodeld: models loaded"
MODEL_READY = "iqmodeld: model ready"
READY_POLL_MS = 100
READY_FAST_MAX_S = 10.0

FORK_LOCK = threading.RLock()
FORK_WAITING = threading.Event()
_fork_guard_installed = False


def _before_fork() -> None:
  FORK_WAITING.set()
  FORK_LOCK.acquire()


def _after_fork() -> None:
  FORK_WAITING.clear()
  FORK_LOCK.release()


def install_fork_guard() -> None:
  global _fork_guard_installed
  if _fork_guard_installed:
    return
  # a fork while the prep thread holds a module import lock leaves that lock held forever in the child
  os.register_at_fork(before=_before_fork, after_in_parent=_after_fork, after_in_child=_after_fork)
  _fork_guard_installed = True


def _lower_thread_priority(nice: int) -> None:
  try:
    tid = threading.get_native_id()
    os.setpriority(os.PRIO_PROCESS, tid, os.getpriority(os.PRIO_PROCESS, tid) + nice)
  except (OSError, AttributeError):
    pass


class Preparation:
  def __init__(self, pending: list, started_at: float, mark: Callable[[str], None],
               ui_frame_seen: Callable[[], bool] = lambda: boot_phase.seen(UI_FIRST_FRAME), drive: Collection[str] = (),
               synchronous: bool = False) -> None:
    self.synchronous = synchronous
    pending.sort(key=lambda p: p.name not in drive)
    self.pending = pending
    self.drive = frozenset(drive)
    self.drive_left = {p.name for p in pending if p.name in self.drive}
    self.drive_prepared = threading.Event()
    if not self.drive_left:
      self.drive_prepared.set()
    self.started_at = started_at
    self.mark = mark
    self.ui_frame_seen = ui_frame_seen
    self.offroad = threading.Event()
    self.finished = threading.Event()
    self.failed: list[str] = []
    self.thread: threading.Thread | None = None

  def due(self, now: float) -> bool:
    return now - self.started_at >= PREP_UI_WAIT_MAX_S or self.ui_frame_seen()

  def poll(self, offroad: bool, now: float) -> None:
    if offroad:
      self.offroad.set()
    else:
      self.offroad.clear()
    if self.thread is None and offroad and self.due(now):
      if self.synchronous:
        self.thread = threading.current_thread()
        self.prepare_all()
        return
      install_fork_guard()
      self.thread = threading.Thread(target=self.run, name="preparation", daemon=True)
      self.thread.start()

  @property
  def done(self) -> bool:
    return self.finished.is_set()

  @property
  def drive_done(self) -> bool:
    return self.drive_prepared.is_set()

  @property
  def drive_failed(self) -> list[str]:
    return [name for name in self.failed if name in self.drive]

  def run(self) -> None:
    _lower_thread_priority(PREP_NICE)
    self.prepare_all()

  def prepare_all(self) -> None:
    while self.pending:
      self.offroad.wait()
      with FORK_LOCK:
        p = self.pending.pop(0)
        t = time.monotonic()
        try:
          p.prepare()
        except Exception:
          cloudlog.exception(f"preparing {p.name} failed")
          self.failed.append(p.name)
      self.drive_left.discard(p.name)
      if not self.drive_left and not self.drive_prepared.is_set():
        self.mark("drive processes prepared")
        self.drive_prepared.set()
      if time.monotonic() - t > SLOW_PREPARE_S:
        self.mark(f"slow preimport {p.name} {time.monotonic() - t:.2f}s")
      while FORK_WAITING.is_set():
        time.sleep(0.001)
    self.mark("preimport done")
    self.finished.set()


class Readiness:
  def __init__(self, mark_phase: Callable[[str], None] = lambda tag: boot_phase.mark(f"manager: {tag}"),
               models_loaded: Callable[[], bool] = lambda: boot_phase.seen(MODELS_LOADED) or boot_phase.seen(MODEL_READY)) -> None:
    self.mark_phase = mark_phase
    self.models_loaded = models_loaded
    self.engageable = False
    self.fast_since: float | None = None

  def blockers(self, prep: Preparation, device_seen: bool, panda_seen: bool, needs_panda: bool, needs_model: bool) -> list[str]:
    out = []
    if not prep.drive_done:
      out.append("preparation")
    if prep.drive_failed:
      out.append("failed " + ",".join(prep.drive_failed))
    if not device_seen:
      out.append("deviceState")
    if needs_panda and not panda_seen:
      out.append("pandaStates")
    if needs_model and not self.models_loaded():
      out.append("models")
    return out

  def poll_ms(self, prep: Preparation, started: bool, now: float | None = None) -> int:
    if self.engageable or started or not prep.drive_done:
      return 1000
    now = time.monotonic() if now is None else now
    self.fast_since = self.fast_since if self.fast_since is not None else now
    return READY_POLL_MS if now - self.fast_since < READY_FAST_MAX_S else 1000

  def poll(self, prep: Preparation, device_seen: bool, panda_seen: bool, needs_panda: bool, needs_model: bool) -> bool:
    if self.engageable or not prep.drive_done or prep.drive_failed or not device_seen or (needs_panda and not panda_seen):
      return False
    if needs_model and not self.models_loaded():
      return False
    self.engageable = True
    self.mark_phase("offroad ready")
    return True
