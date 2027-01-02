import contextlib
import fcntl
import gc
import importlib
import multiprocessing
import os
import signal
import threading
import time
from collections import deque
from pathlib import Path
from collections.abc import Callable, ValuesView
from abc import ABC, abstractmethod
from multiprocessing import Pipe, Process

from setproctitle import setproctitle

from iqpilot.cereal import car, log
import iqpilot.cereal.messaging as messaging
from iqpilot.system import crashcap
from iqpilot.system.manager import memtrace
from iqpilot.common.basedir import BASEDIR
from iqpilot.common.params import Params
from iqpilot.common.swaglog import cloudlog
from iqpilot.system.manager.localizer import LOCALIZER_PROCESS

MAX_CRASH_BACKOFF = 300.0
UI_MAX_CRASH_BACKOFF = 4.0
CRASH_RESET_TIME = 60.0
CRASH_LOOP_THRESHOLD = 6
CLEAN_EXIT_MIN_UPTIME = 5.0
STDERR_TAIL_LINES = 40
STDERR_LINE_MAX = 500

try:
  from iqpilot.system.proprietary_runtime.runtime_paths import preferred_runner_path
except ModuleNotFoundError:
  _VERIFIED_RUNNER_PATH = Path("/usr/libexec/iqpilot/iqpilot_bundle_runner")
  _FALLBACK_RUNNER_PATH = Path("/data/openpilot/iqpilot/system/proprietary_runtime/iqpilot_bundle_runner")

  def preferred_runner_path() -> Path:
    if _VERIFIED_RUNNER_PATH.is_file() and os.access(_VERIFIED_RUNNER_PATH, os.X_OK):
      return _VERIFIED_RUNNER_PATH
    if os.getenv("IQPILOT_ALLOW_DEV_FALLBACKS") == "1" and _FALLBACK_RUNNER_PATH.is_file():
      return _FALLBACK_RUNNER_PATH
    return _VERIFIED_RUNNER_PATH


def launcher(proc: str, name: str, env: dict[str, str] | None = None) -> None:
  try:
    if env:
      os.environ.update(env)

    crashcap.reinstall_after_fork(name)

    mod = importlib.import_module(proc)
    gc.freeze()

    setproctitle(proc)

    messaging.reset_context()

    cloudlog.bind(daemon=name)

    memtrace.start_if_enabled(name)

    mod.main()
  except KeyboardInterrupt:
    cloudlog.warning(f"child {proc} got SIGINT")
  except Exception:
    crashcap.capture_exception(origin=name)
    raise


PREWARM_NICE = 10
COMMON_PREIMPORTS = ("iqpilot.common.realtime", "iqdbc.car.honda.values", "iqdbc.car.hyundai.values")


def preimport_common() -> None:
  for name in COMMON_PREIMPORTS:
    importlib.import_module(name)
  gc.collect()
  gc.freeze()


@contextlib.contextmanager
def frozen_for_fork():
  was_enabled = gc.isenabled()
  gc.disable()
  gc.freeze()
  try:
    yield
  finally:
    if was_enabled:
      gc.enable()


def _set_nice(value: int) -> None:
  try:
    os.setpriority(os.PRIO_PROCESS, 0, value)
  except OSError:
    pass


def prewarmed_launcher(proc: str, name: str, env: dict[str, str] | None, conn, nice: int = PREWARM_NICE) -> None:
  base_nice = os.getpriority(os.PRIO_PROCESS, 0)
  _set_nice(base_nice + nice)
  importlib.import_module(proc)
  try:
    handoff = conn.recv()
  except (EOFError, OSError):
    return
  conn.close()
  _set_nice(base_nice)
  os.environ.clear()
  os.environ.update(handoff["environ"])
  cloudlog.bind_global(**handoff["log_ctx"])
  launcher(proc, name, env)


def nativelauncher(pargs: list[str], cwd: str, name: str, env: dict[str, str] | None = None, stderr_fd: int | None = None) -> None:
  if stderr_fd is not None:
    os.dup2(stderr_fd, 2)
    os.close(stderr_fd)
    # A blocked stderr write must never stall a realtime daemon; when the manager falls behind, lines are dropped instead.
    fcntl.fcntl(2, fcntl.F_SETFL, fcntl.fcntl(2, fcntl.F_GETFL) | os.O_NONBLOCK)
  if env:
    os.environ.update(env)
  os.environ['MANAGER_DAEMON'] = name

  os.chdir(cwd)
  os.environ['PWD'] = cwd
  os.execvp(pargs[0], pargs)


def relay_stderr(read_fd: int, tail: deque[str], passthrough: int = 2) -> None:
  pending = b""
  with os.fdopen(read_fd, "rb", buffering=0) as stream:
    while chunk := stream.read(4096):
      with contextlib.suppress(OSError):
        os.write(passthrough, chunk)
      pending += chunk
      *lines, pending = pending.split(b"\n")
      if len(pending) > STDERR_LINE_MAX:
        lines.append(pending)
        pending = b""
      tail.extend(line.decode(errors="replace")[:STDERR_LINE_MAX] for line in lines)
  if pending:
    tail.append(pending.decode(errors="replace")[:STDERR_LINE_MAX])


def join_process(process: Process, timeout: float) -> None:
  t = time.monotonic()
  while time.monotonic() - t < timeout and process.exitcode is None:
    time.sleep(0.001)


class ManagerProcess(ABC):
  daemon = False
  sigkill = False
  should_run: Callable[[bool, Params, car.CarParams], bool]
  proc: Process | None = None
  enabled = True
  name = ""
  shutting_down = False
  restart_if_crash = False
  max_crash_backoff = MAX_CRASH_BACKOFF
  crash_count = 0
  last_restart_time = 0.0
  last_alive_time = 0.0
  crash_loop_logged = False

  @abstractmethod
  def prepare(self) -> None:
    pass

  @abstractmethod
  def start(self) -> None:
    pass

  exit_reported_pid = 0
  exit_seen_pid = 0
  quick_exits = 0
  started_at = 0.0
  stderr_tail: deque[str] | None = None

  def exit_context(self) -> list[str]:
    return list(self.stderr_tail) if self.stderr_tail else []

  def report_exit_once(self) -> None:
    proc = self.proc
    pid = getattr(proc, "pid", None)
    code = getattr(proc, "exitcode", None)
    if proc is None or self.shutting_down or not isinstance(pid, int) or pid == self.exit_reported_pid:
      return
    if not isinstance(code, int) or code == 0:
      return
    self.exit_reported_pid = pid
    context = self.exit_context()
    uptime = max(0.0, time.monotonic() - self.started_at) if self.started_at else 0.0
    if context:
      cloudlog.error(f"{self.name} exited {code} after {uptime:.1f}s; stderr tail:\n" + "\n".join(context))
    crashcap.report_process_exit(self.name, code, pid, uptime, context)

  def restart(self) -> None:
    self.report_exit_once()
    self.stop(sig=signal.SIGKILL)
    self.start()

  def stop(self, retry: bool = True, block: bool = True, sig: signal.Signals | None = None, timeout: float = 5) -> int | None:
    if self.proc is None:
      return None

    if self.proc.exitcode is None:
      if not self.shutting_down:
        cloudlog.info(f"killing {self.name}")
        if sig is None:
          sig = signal.SIGKILL if self.sigkill else signal.SIGINT
        self.signal(sig)
        self.shutting_down = True

        if not block:
          return None

      join_process(self.proc, timeout)

      if self.proc.exitcode is None and retry:
        cloudlog.info(f"killing {self.name} with SIGKILL")
        self.signal(signal.SIGKILL)
        self.proc.join()

    ret = self.proc.exitcode
    cloudlog.info(f"{self.name} is dead with {ret}")

    if self.proc.exitcode is not None:
      self.shutting_down = False
      self.proc = None

    return ret

  def signal(self, sig: int) -> None:
    if self.proc is None:
      return

    if self.proc.exitcode is not None and self.proc.pid is not None:
      return

    if self.proc.pid is None:
      return

    cloudlog.info(f"sending signal {sig} to {self.name}")
    os.kill(self.proc.pid, sig)

  def get_process_state_msg(self):
    state = log.ManagerState.ProcessState.new_message()
    state.name = self.name
    if self.proc:
      state.running = self.proc.is_alive()
      state.shouldBeRunning = self.proc is not None and not self.shutting_down
      state.pid = self.proc.pid or 0
      state.exitCode = self.proc.exitcode or 0
    return state


class NativeProcess(ManagerProcess):
  def __init__(self, name, cwd, cmdline, should_run, enabled=True, sigkill=False, restart_if_crash=False, env=None,
               max_crash_backoff=MAX_CRASH_BACKOFF):
    self.name = name
    self.cwd = cwd
    self.cmdline = cmdline
    self.max_crash_backoff = max_crash_backoff
    self.should_run = should_run
    self.enabled = enabled
    self.sigkill = sigkill
    self.launcher = nativelauncher
    self.restart_if_crash = restart_if_crash
    self.env = env

  def prepare(self) -> None:
    pass

  def start(self) -> None:
    if self.shutting_down:
      self.stop()

    if self.proc is not None:
      return

    cwd = os.path.join(BASEDIR, self.cwd)
    cloudlog.info(f"starting process {self.name}")
    read_fd, write_fd = os.pipe() if multiprocessing.get_start_method() == "fork" else (None, None)
    self.stderr_tail = deque(maxlen=STDERR_TAIL_LINES)
    self.proc = Process(name=self.name, target=self.launcher, args=(self.cmdline, cwd, self.name, self.env, write_fd))
    try:
      self.proc.start()
    finally:
      if write_fd is not None:
        os.close(write_fd)
    if read_fd is not None:
      threading.Thread(target=relay_stderr, args=(read_fd, self.stderr_tail), name=f"{self.name}_stderr", daemon=True).start()
    self.started_at = time.monotonic()
    self.shutting_down = False


def _normalize_bundle_modes(bundle: str) -> None:
  from iqpilot.system.proprietary_runtime.bundle_modes import normalize_bundle
  try:
    normalize_bundle(bundle, BASEDIR)
  except Exception:
    cloudlog.exception(f"failed to normalize bundle modes for {bundle}")


BUNDLE_MODES = ("python-module", "native-exec")


class BundleProcess(NativeProcess):
  def __init__(self, name, bundle, entry, should_run, enabled=True, sigkill=False, restart_if_crash=False, env=None,
               mode="python-module", env_at_start=None):
    self.env_at_start = env_at_start
    if mode not in BUNDLE_MODES:
      raise ValueError(f"unsupported bundle mode for {name}: {mode}")
    self.bundle = bundle
    self.entry = entry
    self.mode = mode
    self.native_entry = entry if mode == "native-exec" else None
    runner_path = preferred_runner_path()
    runner_cmd = str(runner_path) if runner_path.is_absolute() else "./iqpilot_bundle_runner"
    runner_cwd = ".iqpilot-runtime-root" if runner_path.is_absolute() else "system/proprietary_runtime"
    super().__init__(
      name=name,
      cwd=runner_cwd,
      cmdline=[
        runner_cmd,
        "--bundle", bundle,
        "--mode", mode,
        "--entry", entry,
        "--daemon-name", name,
      ],
      should_run=should_run,
      enabled=enabled,
      sigkill=sigkill,
      restart_if_crash=restart_if_crash,
      env=env,
    )

  def start(self) -> None:
    if self.proc is None and self.env_at_start is not None:
      self.env = self.env_at_start()
    if self.proc is None:
      _normalize_bundle_modes(self.bundle)
    super().start()

  def stop(self, retry: bool = True, block: bool = True, sig: signal.Signals | None = None, timeout: float = 5) -> int | None:
    return super().stop(retry=retry, block=block, sig=signal.SIGTERM if sig is None else sig, timeout=timeout)


class PythonProcess(ManagerProcess):
  def __init__(self, name, module, should_run, enabled=True, sigkill=False, restart_if_crash=False, env=None,
               max_crash_backoff=MAX_CRASH_BACKOFF):
    self.name = name
    self.module = module
    self.max_crash_backoff = max_crash_backoff
    self.should_run = should_run
    self.enabled = enabled
    self.sigkill = sigkill
    self.launcher = launcher
    self.restart_if_crash = restart_if_crash
    self.env = env
    self._prewarmed = None

  def prepare(self) -> None:
    if self.enabled:
      cloudlog.info(f"preimporting {self.module}")
      importlib.import_module(self.module)

  def prewarm(self, nice: int = PREWARM_NICE) -> None:
    if not self.enabled or self.proc is not None or self._prewarmed is not None:
      return
    parent, child = Pipe()
    proc = Process(name=self.name, target=prewarmed_launcher, args=(self.module, self.name, self.env, child, nice))
    with frozen_for_fork():
      proc.start()
    child.close()
    self._prewarmed = (proc, parent)

  def adopt_prewarm(self, prewarmed) -> bool:
    if not self.enabled or self.proc is not None or self._prewarmed is not None:
      return False
    self._prewarmed = prewarmed
    return True

  def drop_prewarm(self) -> None:
    if self._prewarmed is None:
      return
    proc, conn = self._prewarmed
    self._prewarmed = None
    conn.close()
    if proc.is_alive():
      os.kill(proc.pid, signal.SIGKILL)
    proc.join(1)

  def _release_prewarmed(self) -> bool:
    proc, conn = self._prewarmed
    self._prewarmed = None
    try:
      if not proc.is_alive():
        raise OSError("prewarmed process exited")
      conn.send({"environ": dict(os.environ), "log_ctx": dict(cloudlog.global_ctx)})
    except (OSError, ValueError):
      conn.close()
      if proc.is_alive():
        os.kill(proc.pid, signal.SIGKILL)
      proc.join(1)
      return False
    conn.close()
    try:
      os.setpriority(os.PRIO_PROCESS, proc.pid, os.getpriority(os.PRIO_PROCESS, 0))
    except OSError:
      pass
    self.proc = proc
    self.started_at = time.monotonic()
    return True

  def start(self) -> None:
    if self.shutting_down:
      self.stop()

    if self.proc is not None:
      return

    if self._prewarmed is not None and self._release_prewarmed():
      cloudlog.info(f"starting prewarmed python {self.module}")
      self.shutting_down = False
      return

    cloudlog.info(f"starting python {self.module}")
    self.proc = Process(name=self.name, target=self.launcher, args=(self.module, self.name, self.env))
    with frozen_for_fork():
      self.proc.start()
    self.started_at = time.monotonic()
    self.shutting_down = False


START_FIRST = ("camerad", "pandad", "hardwared", "iqmodeld", "dmonitoringmodeld", "iqhecated", "plannerd",
               "radard", LOCALIZER_PROCESS, "paramsd", "uihome")


def ensure_running(procs: ValuesView[ManagerProcess], started: bool, params=None, CP: car.CarParams=None,
                   not_run: list[str] | None=None, max_starts: int | None = None) -> list[ManagerProcess]:
  if not_run is None:
    not_run = []

  running = []
  now = time.monotonic()
  for p in procs:
    p.report_exit_once()
    if p.enabled and p.name not in not_run and p.should_run(started, params, CP):
      if p.restart_if_crash and p.proc is not None and p.proc.is_alive():
        p.last_alive_time = now
      elif p.restart_if_crash and p.proc is not None:
        uptime = p.last_alive_time - p.last_restart_time
        if uptime > CRASH_RESET_TIME:
          p.crash_count = 0
          p.crash_loop_logged = False
        if p.proc.exitcode == 0 and uptime >= CLEAN_EXIT_MIN_UPTIME:
          cloudlog.info(f'Restarting {p.name} after a clean exit')
          p.last_restart_time = now
          p.restart()
          running.append(p)
          continue

        backoff = 0.0 if not p.crash_count else min(p.max_crash_backoff, 2.0 ** (p.crash_count - 1))
        if now - p.last_restart_time >= backoff:
          p.crash_count += 1
          p.last_restart_time = now
          cloudlog.error(f'Restarting {p.name} (exitcode {p.proc.exitcode}) [crash {p.crash_count}]')
          if p.crash_count >= CRASH_LOOP_THRESHOLD and not p.crash_loop_logged:
            cloudlog.error(f'{p.name} is in a crash loop, backing off to {p.max_crash_backoff}s between restarts')
            p.crash_loop_logged = True
          p.restart()
      running.append(p)
    else:
      p.crash_count = 0
      p.crash_loop_logged = False
      p.last_alive_time = 0.0
      p.stop(block=False)

  starts = 0
  for p in sorted(running, key=lambda p: START_FIRST.index(p.name) if p.name in START_FIRST else len(START_FIRST)):
    if p.proc is None:
      if max_starts is not None and starts >= max_starts:
        continue
      starts += 1
    p.start()

  return running
