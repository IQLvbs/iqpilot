# Copyright (c) 2026 IQ.Lvbs. All rights reserved. https://iqlvbs.com/terms
import fcntl
import os
import sys
import time

EARLY_UI_PID = "/tmp/iqpilot_ui_early.pid"
EARLY_MODEL_PID = "/tmp/iqpilot_iqmodeld_early.pid"
EARLY_CAMERAD_PID = "/tmp/iqpilot_camerad_early.pid"
EARLY_PANDAD_PID = "/tmp/iqpilot_pandad_early.pid"
EARLY_CAMERAD_GRACE_S = 20.0
NATIVE_HOME = ("talos", "ui", "onroad", "native", "iqonroad")
NATIVE_HOME_LOCK = "/tmp/iqpilot_native_home.lock"
NATIVE_HOME_DRAWN = "/tmp/iqpilot_native_home.drawn"
NATIVE_HOME_WAIT_S = 3.0


def lock_path(pid_path: str) -> str:
  return pid_path.removesuffix(".pid") + ".lock"


def lock_held(lock: str) -> bool:
  try:
    fd = os.open(lock, os.O_RDONLY | os.O_CLOEXEC)
  except OSError:
    return False
  try:
    fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
  except BlockingIOError:
    return True
  except OSError:
    return False
  finally:
    os.close(fd)
  return False


def hold_lock(pid_path: str) -> int | None:
  fd = os.open(lock_path(pid_path), os.O_WRONLY | os.O_CREAT | os.O_CLOEXEC, 0o664)
  try:
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
  except BlockingIOError:
    os.close(fd)
    return None
  return fd


def exit_path(pid_path: str) -> str:
  return pid_path.removesuffix(".pid") + ".exit"


def exit_status(error: BaseException) -> int:
  if isinstance(error, SystemExit):
    code = error.code
    return 0 if code is None else code if isinstance(code, int) else 1
  return 130 if isinstance(error, KeyboardInterrupt) else 1


def record_exit(pid_path: str, code: int) -> None:
  try:
    with open(pid_path) as f:
      owner = int(f.read().split()[0])
    if owner != os.getpid():
      return
    tmp = exit_path(pid_path) + ".tmp"
    with open(tmp, "w") as f:
      f.write(f"{owner} {code}\n")
    os.replace(tmp, exit_path(pid_path))
  except (OSError, ValueError, IndexError):
    pass


def recorded_exit(path: str, pid: int) -> int:
  try:
    with open(path) as f:
      owner, code = f.read().split()[:2]
    return int(code) if int(owner) == pid else -1
  except (OSError, ValueError):
    return -1


def _signalable(pid: int) -> bool:
  try:
    os.kill(pid, 0)
  except OSError:
    return False
  return True


class AdoptedProcess:
  def __init__(self, pid: int, lock: str, name: str, exit_file: str | None = None):
    self.pid = pid
    self.name = name
    self._lock = lock
    self._exit_file = exit_file

  def is_alive(self) -> bool:
    return lock_held(self._lock) and _signalable(self.pid)

  @property
  def exitcode(self) -> int | None:
    if self.is_alive():
      return None
    return -1 if self._exit_file is None else recorded_exit(self._exit_file, self.pid)

  def join(self, timeout: float | None = None) -> None:
    deadline = None if timeout is None else time.monotonic() + timeout
    while self.is_alive():
      if deadline is not None and time.monotonic() > deadline:
        return
      time.sleep(0.01)


def adopt(name: str = "ui", pid_path: str = EARLY_UI_PID) -> AdoptedProcess | None:
  try:
    with open(pid_path) as f:
      pid = int(f.read().split()[0])
  except (OSError, ValueError, IndexError):
    return None
  process = AdoptedProcess(pid, lock_path(pid_path), name, exit_path(pid_path))
  return process if process.is_alive() else None


def early_camerad_pending(pid_path: str = EARLY_CAMERAD_PID, grace_s: float = EARLY_CAMERAD_GRACE_S) -> bool:
  if not lock_held(lock_path(pid_path)):
    return False
  try:
    with open("/proc/uptime") as f:
      return float(f.read().split()[0]) < grace_s
  except (OSError, ValueError):
    return False


def native_home_argv(source_root: str, big: bool | None = None) -> list[str] | None:
  binary = os.path.join(source_root, *NATIVE_HOME)
  if not os.access(binary, os.X_OK):
    return None
  from iqpilot.system.manager.ui_home import mici_panel
  big_panel = (not mici_panel()) if big is None else big
  return [binary, "--home", "1", "--display", "1", *(["--big", "1"] if big_panel else []), "--assets", os.path.join(source_root, "talos", "assets")]


def native_home_drawing(lock: str = NATIVE_HOME_LOCK) -> bool:
  return lock_held(lock)


def start_native_home(argv: list[str], drawn: str = NATIVE_HOME_DRAWN, wait_s: float = NATIVE_HOME_WAIT_S) -> bool:
  try:
    os.unlink(drawn)
  except FileNotFoundError:
    pass
  except OSError:
    return False
  try:
    pid = os.posix_spawn(argv[0], argv, os.environ)
  except OSError:
    return False
  deadline = time.perf_counter() + wait_s
  while time.perf_counter() < deadline:
    if os.path.exists(drawn):
      return True
    done, _ = os.waitpid(pid, os.WNOHANG)
    if done:
      return os.path.exists(drawn)
    time.sleep(0.005)
  return os.path.exists(drawn)


def native_home_takes_the_screen(source_root: str | None) -> bool:
  if native_home_drawing():
    return True
  if not source_root or os.environ.get("IQ_NATIVE_HOME_TRIED") == "1":
    return False
  argv = native_home_argv(source_root)
  return argv is not None and start_native_home(argv)


def main() -> None:
  native_home_takes_the_screen(os.environ.get("IQPILOT_SOURCE_ROOT"))
  sys.exit(0)


if __name__ == "__main__":
  main()
