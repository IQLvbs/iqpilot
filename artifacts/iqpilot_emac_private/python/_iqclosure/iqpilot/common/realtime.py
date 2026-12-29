import gc
import os
import sys
import time

from setproctitle import getproctitle

from iqpilot.common.utils import MovingAverage
from iqpilot.system.hardware import PC


DT_CTRL = 0.01
DT_MDL = 0.05
DT_HW = 0.5
DT_DMON = 0.05


CONTROL_SHARED_CORES = [0, 1, 2, 3]


class Priority:
  CTRL_BACKGROUND = 50

  CTRL_LOW = 51

  CTRL_MID = 52

  CTRL_HIGH = 53


def set_core_affinity(cores: list[int]) -> None:
  if sys.platform == 'linux' and not PC:
    os.sched_setaffinity(0, cores)


REALTIME_GIL_SWITCH_S = 0.0005


def config_realtime_process(cores: int | list[int], priority: int) -> None:
  gc.disable()
  sys.setswitchinterval(REALTIME_GIL_SWITCH_S)
  if sys.platform == 'linux' and not PC:
    os.sched_setscheduler(0, os.SCHED_FIFO, os.sched_param(priority))
  c = cores if isinstance(cores, list) else [cores, ]
  set_core_affinity(c)


class CycleCollector:
  def __init__(self, interval_s: float = 30.0, freeze_survivors: bool = False):
    self._interval_s = interval_s
    self._freeze_survivors = freeze_survivors
    gc.collect()
    gc.freeze()
    self._next = time.monotonic() + interval_s

  def tick(self) -> None:
    now = time.monotonic()
    if now >= self._next:
      gc.collect()
      if self._freeze_survivors:
        gc.freeze()
      self._next = now + self._interval_s

  def full(self) -> None:
    gc.unfreeze()
    gc.collect()
    gc.freeze()
    self._next = time.monotonic() + self._interval_s


def background_priority(main_priority: int) -> int:
  return max(1, min(Priority.CTRL_BACKGROUND, main_priority - 1))


def config_background_thread() -> None:
  if sys.platform != 'linux' or PC:
    return
  main = os.getpid()
  if os.sched_getscheduler(main) == os.SCHED_FIFO:
    os.sched_setaffinity(0, os.sched_getaffinity(main))
    os.sched_setscheduler(0, os.SCHED_FIFO, os.sched_param(background_priority(os.sched_getparam(main).sched_priority)))
    return
  os.sched_setscheduler(0, os.SCHED_OTHER, os.sched_param(0))
  set_core_affinity([c for c in range(os.cpu_count() or 1) if c < 6] or [0])


def _swap_active() -> bool:
  try:
    with open("/proc/swaps") as f:
      return len(f.read().splitlines()) > 1
  except Exception:
    return False


def lock_memory() -> None:
  if sys.platform != 'linux' or PC or not _swap_active():
    return
  try:
    import ctypes
    import resource
    resource.setrlimit(resource.RLIMIT_MEMLOCK, (resource.RLIM_INFINITY, resource.RLIM_INFINITY))
    MCL_CURRENT, MCL_FUTURE, MCL_ONFAULT = 0x1, 0x2, 0x4
    libc = ctypes.CDLL("libc.so.6", use_errno=True)
    if libc.mlockall(MCL_CURRENT | MCL_FUTURE | MCL_ONFAULT) != 0:
      raise OSError(ctypes.get_errno(), os.strerror(ctypes.get_errno()))
  except Exception as e:
    try:
      from iqpilot.common.swaglog import cloudlog
      cloudlog.warning(f"lock_memory (mlockall) failed: {e}")
    except Exception:
      pass


class Ratekeeper:
  def __init__(self, rate: float, print_delay_threshold: float | None = 0.0) -> None:
    self._interval = 1. / rate
    self._print_delay_threshold = print_delay_threshold
    self._frame = 0
    self._remaining = 0.0
    self._process_name = getproctitle()
    self._last_monitor_time = -1.
    self._next_frame_time = -1.

    self.avg_dt = MovingAverage(100)
    self.avg_dt.add_value(self._interval)

  def reset(self) -> None:
    self._remaining = 0.0
    self._last_monitor_time = -1.
    self._next_frame_time = -1.
    self.avg_dt = MovingAverage(100)
    self.avg_dt.add_value(self._interval)

  @property
  def frame(self) -> int:
    return self._frame

  @property
  def remaining(self) -> float:
    return self._remaining

  @property
  def lag(self) -> float:
    return max(0., -self._remaining)

  @property
  def lagging(self) -> bool:
    expected_dt = self._interval * (1 / 0.9)
    return self.avg_dt.get_average() > expected_dt

  def keep_time(self) -> bool:
    lagged = self.monitor_time()
    if self._remaining > 0:
      time.sleep(self._remaining)
    return lagged

  def monitor_time(self) -> bool:
    if self._last_monitor_time < 0:
      self._next_frame_time = time.monotonic() + self._interval
      self._last_monitor_time = time.monotonic()

    prev = self._last_monitor_time
    self._last_monitor_time = time.monotonic()
    self.avg_dt.add_value(self._last_monitor_time - prev)

    lagged = False
    now = time.monotonic()
    remaining = self._next_frame_time - now
    if remaining < -self._interval:
      self._next_frame_time = now + self._interval
    else:
      self._next_frame_time += self._interval
    if self._print_delay_threshold is not None and remaining < -self._print_delay_threshold:
      print(f"{self._process_name} lagging by {-remaining * 1000:.2f} ms")
      lagged = True
    self._frame += 1
    self._remaining = remaining
    return lagged


WORKER_CORES = {0, 1, 2, 3}


def place_worker() -> None:
  # a thread inherits the render thread's realtime class and its core, where it only runs while the render thread sleeps
  try:
    os.sched_setscheduler(0, os.SCHED_OTHER, os.sched_param(0))
    os.sched_setaffinity(0, WORKER_CORES)
  except (AttributeError, OSError, ValueError):
    pass
