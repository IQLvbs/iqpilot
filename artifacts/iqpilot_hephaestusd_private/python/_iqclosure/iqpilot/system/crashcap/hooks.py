# Copyright (c) 2026 IQ.Lvbs. All rights reserved. https://iqlvbs.com/terms
from __future__ import annotations

import atexit
import faulthandler
import logging
import os
import queue
import re
import sys
import threading
import time
import traceback
from collections import deque
from types import TracebackType

from iqpilot.system.crashcap import fingerprint
from iqpilot.system.crashcap.store import CrashConfig, CrashEvent, CrashStore, default_config

QUEUE_SIZE = 64
RING_SIZE = 40
PER_FP_MIN_INTERVAL_S = 1.0
IGNORED_EXCEPTIONS = (KeyboardInterrupt, SystemExit, BrokenPipeError)
REPORTED_ATTR = "_iq_crash_reported"
SKIP_LOGGERS = ("iqpilot.system.crashcap",)


class _State:
  def __init__(self):
    self.store: CrashStore | None = None
    self.process = ""
    self.ring: deque[str] = deque(maxlen=RING_SIZE)
    self.queue: queue.Queue[CrashEvent] = queue.Queue(QUEUE_SIZE)
    self.worker: threading.Thread | None = None
    self.last_seen: dict[str, float] = {}
    self.installed = False
    self.fault_file = None
    self.fault_path = ""
    self.guard = threading.local()
    self.lock = threading.Lock()


STATE = _State()


def _store() -> CrashStore:
  if STATE.store is None:
    STATE.store = CrashStore(default_config())
  return STATE.store


def configure(config: CrashConfig | None = None, store: CrashStore | None = None) -> None:
  STATE.store = store or (CrashStore(config) if config is not None else None)


def process_name() -> str:
  return STATE.process or os.environ.get("MANAGER_DAEMON") or os.path.basename(sys.argv[0] or "python") or "python"


def context_lines() -> list[str]:
  return list(STATE.ring)


def _already_reported(exc: BaseException | None) -> bool:
  return exc is not None and getattr(exc, REPORTED_ATTR, False)


def _mark_reported(exc: BaseException | None) -> None:
  if exc is not None:
    try:
      setattr(exc, REPORTED_ATTR, True)
    except Exception:
      pass


def event_from_exception(exc_type, exc, tb: TracebackType | None, kind: str = "python", origin: str = "") -> CrashEvent:
  body = "".join(traceback.format_exception(exc_type, exc, tb))
  summary = f"{exc_type.__name__}: {exc}" if exc_type is not None else "unknown"
  extra = {"origin": origin} if origin else {}
  return CrashEvent(fingerprint.python_fingerprint(exc_type, tb), kind, process_name(), summary[:300], body,
                    context_lines(), extra, os.getpid())


def report_exception(exc_info=None, kind: str = "python", origin: str = "") -> str | None:
  exc_type, exc, tb = exc_info if exc_info and exc_info[0] is not None else sys.exc_info()
  if exc_type is None or issubclass(exc_type, IGNORED_EXCEPTIONS) or _already_reported(exc):
    return None
  _mark_reported(exc)
  return _record_sync(event_from_exception(exc_type, exc, tb, kind, origin))


def record_event(event: CrashEvent) -> str | None:
  return _record_sync(event)


def _record_sync(event: CrashEvent) -> str | None:
  if getattr(STATE.guard, "active", False):
    return None
  STATE.guard.active = True
  try:
    return _store().record(event)
  except Exception:
    return None
  finally:
    STATE.guard.active = False


def _enqueue(event: CrashEvent) -> bool:
  now = time.monotonic()
  last = STATE.last_seen.get(event.fingerprint, 0.0)
  if now - last < PER_FP_MIN_INTERVAL_S:
    return False
  if len(STATE.last_seen) > 512:
    STATE.last_seen.clear()
  STATE.last_seen[event.fingerprint] = now
  try:
    STATE.queue.put_nowait(event)
  except queue.Full:
    return False
  _ensure_worker()
  return True


def _ensure_worker() -> None:
  with STATE.lock:
    if STATE.worker is not None and STATE.worker.is_alive():
      return
    STATE.worker = threading.Thread(target=_worker, name="iq_crashcap", daemon=True)
    STATE.worker.start()


def _worker() -> None:
  while True:
    event = STATE.queue.get()
    _record_sync(event)
    STATE.queue.task_done()


def drain(timeout: float = 2.0) -> None:
  deadline = time.monotonic() + timeout
  while STATE.queue.unfinished_tasks and time.monotonic() < deadline:
    time.sleep(0.01)


class RingHandler(logging.Handler):
  def __init__(self):
    super().__init__(logging.INFO)

  def emit(self, record: logging.LogRecord) -> None:
    try:
      STATE.ring.append(f"{record.levelname[:4]} {record.filename}: {str(record.msg)[:240]}")
    except Exception:
      pass


class ErrorHandler(logging.Handler):
  def __init__(self):
    super().__init__(logging.ERROR)

  def emit(self, record: logging.LogRecord) -> None:
    try:
      if record.name.startswith(SKIP_LOGGERS) or getattr(STATE.guard, "active", False):
        return
      if record.exc_info and record.exc_info[0] is not None:
        exc_type, exc, tb = record.exc_info
        if _already_reported(exc) or issubclass(exc_type, IGNORED_EXCEPTIONS):
          return
        _mark_reported(exc)
        event = event_from_exception(exc_type, exc, tb, "logged_exception", f"{record.filename}:{record.funcName}")
      else:
        message = str(record.msg)
        origin = f"{record.filename}:{record.funcName}"
        event = CrashEvent(fingerprint.message_fingerprint(origin, message), "logged_error", process_name(), message[:300],
                           message, context_lines(), {"origin": origin}, os.getpid())
      _enqueue(event)
    except Exception:
      pass


def _excepthook(exc_type, exc, tb) -> None:
  report_exception((exc_type, exc, tb), origin="sys.excepthook")
  sys.__excepthook__(exc_type, exc, tb)


def _thread_hook(args) -> None:
  name = args.thread.name if args.thread is not None else "unknown"
  report_exception((args.exc_type, args.exc_value, args.exc_traceback), origin=f"thread:{name}")
  threading.__excepthook__(args)


def _unraisable_hook(unraisable) -> None:
  if unraisable.exc_type is not None:
    report_exception((unraisable.exc_type, unraisable.exc_value, unraisable.exc_traceback), origin="unraisable")
  sys.__unraisablehook__(unraisable)


def asyncio_handler(loop, context: dict) -> None:
  exc = context.get("exception")
  if exc is not None:
    report_exception((type(exc), exc, exc.__traceback__), origin="asyncio")
  else:
    message = str(context.get("message", "asyncio error"))
    _enqueue(CrashEvent(fingerprint.message_fingerprint("asyncio", message), "logged_error", process_name(), message[:300],
                        message, context_lines(), {"origin": "asyncio"}, os.getpid()))
  loop.default_exception_handler(context)


def install_asyncio(loop) -> None:
  loop.set_exception_handler(asyncio_handler)


def _enable_faulthandler(config: CrashConfig) -> None:
  try:
    os.makedirs(config.native_dir, exist_ok=True)
    STATE.fault_path = os.path.join(config.native_dir, f"{process_name()}.{os.getpid()}.fault")
    STATE.fault_file = open(STATE.fault_path, "w")
    faulthandler.enable(file=STATE.fault_file, all_threads=True)
    atexit.register(_clean_fault_file)
  except Exception:
    STATE.fault_file = None


def _clean_fault_file() -> None:
  try:
    if STATE.fault_path and os.path.getsize(STATE.fault_path) == 0:
      os.unlink(STATE.fault_path)
  except OSError:
    pass


def install(process: str | None = None, *, handlers: bool = True, with_faulthandler: bool = True) -> None:
  if process:
    STATE.process = process
  if STATE.installed:
    return
  STATE.installed = True
  sys.excepthook = _excepthook
  threading.excepthook = _thread_hook
  sys.unraisablehook = _unraisable_hook
  atexit.register(drain)
  if handlers:
    from iqpilot.common.swaglog import cloudlog
    if not any(isinstance(h, RingHandler) for h in cloudlog.handlers):
      cloudlog.addHandler(RingHandler())
    if not any(isinstance(h, ErrorHandler) for h in cloudlog.handlers):
      cloudlog.addHandler(ErrorHandler())
  if with_faulthandler:
    _enable_faulthandler(_store().config)


def reinstall_after_fork(process: str) -> None:
  STATE.installed = False
  STATE.process = process
  STATE.queue = queue.Queue(QUEUE_SIZE)
  STATE.worker = None
  STATE.last_seen = {}
  STATE.ring = deque(maxlen=RING_SIZE)
  STATE.guard = threading.local()
  STATE.lock = threading.Lock()
  if STATE.fault_file is not None:
    try:
      faulthandler.disable()
    except Exception:
      pass
  install(process)


def report_process_exit(name: str, exitcode: int, pid: int = 0, uptime_s: float = 0.0, context: list[str] | None = None) -> str | None:
  from iqpilot.system.crashcap import collector
  try:
    return collector.report_exit(_store(), name, exitcode, pid, uptime_s, context)
  except Exception:
    return None


def start_collector():
  from iqpilot.system.crashcap import collector
  return collector.Collector(_store()).start()


ERROR_LOG_LINES = 3


def save_exception(content: str) -> None:
  from iqpilot.common.swaglog import cloudlog
  from iqpilot.system.hardware.hw import Paths
  try:
    root = Paths.crash_log_root()
    os.makedirs(root, exist_ok=True)
    with open(os.path.join(root, "error.log"), "w") as f:
      f.write("\n".join(content.splitlines()[-ERROR_LOG_LINES:]))
  except Exception:
    cloudlog.exception("error when attempting to save exception")


def capture_exception(exc_info=1, origin: str = "capture_exception") -> None:
  from iqpilot.common.swaglog import cloudlog
  info = sys.exc_info() if exc_info in (1, True) else exc_info
  try:
    report_exception(info, origin=origin)
  except Exception:
    cloudlog.exception("crash capture failed")
  cloudlog.error("crash", exc_info=exc_info)
  save_exception("".join(traceback.format_exception(*info)) if info and info[0] is not None else traceback.format_exc())


TRACEBACK_START = "Traceback (most recent call last):"

FRAME_LINE = re.compile(r'^\s+File "([^"]+)", line (\d+), in (.+)$')

EXCEPTION_LINE = re.compile(r"^([A-Za-z_][\w.]*)(?::.*)?$")

MAX_BLOCK_LINES = 200

MAX_LINE_CHARS = 400

def guess_process(frames: list[tuple[str, str]]) -> str:
  for path, _ in reversed(frames):
    parts = fingerprint.short_path(path).split("/")
    if "iqpilot_private" in path and len(parts) >= 2:
      return os.path.splitext(parts[-1])[0]
  return os.path.splitext(os.path.basename(frames[-1][0]))[0] if frames else "unknown"

class TracebackScanner:
  def __init__(self, emit, context_size: int = 20):
    self._emit = emit
    self._buffer = ""
    self._block: list[str] | None = None
    self._recent: list[str] = []
    self._context_size = context_size

  def feed(self, text: str) -> None:
    self._buffer += text
    *lines, self._buffer = self._buffer.split("\n")
    self._buffer = self._buffer[-4096:]
    for line in lines:
      self._line(line.rstrip("\r")[:MAX_LINE_CHARS])

  def _line(self, line: str) -> None:
    if self._block is not None:
      if line.startswith((" ", "\t")) or line.startswith("During handling") or line.startswith("The above exception"):
        self._block.append(line)
        if len(self._block) > MAX_BLOCK_LINES:
          self._block = None
        return
      block, self._block = self._block, None
      if EXCEPTION_LINE.match(line):
        self._finish(block, line)
        return
    if line.strip() == TRACEBACK_START:
      self._block = [line]
      return
    if line.strip():
      self._recent.append(line)
      del self._recent[:-self._context_size]

  def _finish(self, block: list[str], exception_line: str) -> None:
    frames = [(m.group(1), m.group(3)) for m in map(FRAME_LINE.match, block) if m]
    if not frames:
      return
    name = EXCEPTION_LINE.match(exception_line).group(1)
    body = "\n".join(block + [exception_line]) + "\n"
    process = guess_process(frames)
    self._emit(CrashEvent(fingerprint.traceback_fingerprint(name, frames), "python_stderr", process, exception_line[:300],
                          body, list(self._recent), {"origin": "stdout_relay"}, 0))
