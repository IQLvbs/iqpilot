# Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms
import fcntl
import os
import signal
import stat
import time
from dataclasses import dataclass

DIR = "/run/iqpilot"
RECORD = "onroad_cycle"
LOCK = "onroad_cycle.lock"
MANAGER_STARTED = "manager.started"
HECATED_PID = "/tmp/iqpilot_iqhecated_early.pid"
STATE_AGENT = "agent"
STATE_MANAGER = "manager"
GRACE_S = 2.0
ADOPT_WAIT_S = 20.0
RESET_HOLD_S = 0.5
BOOT_ID = "/proc/sys/kernel/random/boot_id"


@dataclass
class Record:
  boot_id: str
  cycle: str
  state: str
  agent_pid: int


def private_dir(path: str = DIR) -> bool:
  try:
    st = os.lstat(path)
  except OSError:
    return False
  return stat.S_ISDIR(st.st_mode) and st.st_uid == os.geteuid() and not st.st_mode & 0o077


class Lock:
  def __init__(self, directory: str = DIR, block: bool = True) -> None:
    self.fd: int | None = None
    if not private_dir(directory):
      return
    try:
      fd = os.open(os.path.join(directory, LOCK), os.O_RDWR | os.O_CREAT | os.O_CLOEXEC | os.O_NOFOLLOW, 0o600)
    except OSError:
      return
    st = os.fstat(fd)
    if not stat.S_ISREG(st.st_mode) or st.st_uid != os.geteuid():
      os.close(fd)
      return
    try:
      fcntl.flock(fd, fcntl.LOCK_EX | (0 if block else fcntl.LOCK_NB))
    except OSError:
      os.close(fd)
      return
    self.fd = fd

  def __enter__(self) -> "Lock":
    return self

  def __exit__(self, *exc) -> None:
    if self.fd is not None:
      os.close(self.fd)
      self.fd = None


def read(directory: str = DIR) -> Record | None:
  path = os.path.join(directory, RECORD)
  try:
    st = os.lstat(path)
    if not private_dir(directory) or not stat.S_ISREG(st.st_mode) or st.st_uid != os.geteuid() or st.st_mode & 0o022:
      return None
    with open(path) as f:
      lines = f.read().split("\n")
    boot_id, cycle, state, pid = (line.strip() for line in lines[:4])
    agent_pid = int(pid)
  except (OSError, ValueError):
    return None
  if agent_pid <= 0 or not cycle or state not in (STATE_AGENT, STATE_MANAGER):
    return None
  return Record(boot_id, cycle, state, agent_pid)


def write(record: Record, directory: str = DIR) -> bool:
  if not private_dir(directory):
    return False
  path = os.path.join(directory, RECORD)
  tmp = path + ".tmp"
  try:
    os.unlink(tmp)
  except FileNotFoundError:
    pass
  try:
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as f:
      f.write(f"{record.boot_id}\n{record.cycle}\n{record.state}\n{record.agent_pid}\n")
      f.flush()
      os.fsync(f.fileno())
    os.replace(tmp, path)
  except OSError:
    return False
  return True


def remove(directory: str = DIR) -> None:
  try:
    os.unlink(os.path.join(directory, RECORD))
  except FileNotFoundError:
    pass


def boot_id(path: str = BOOT_ID) -> str | None:
  try:
    with open(path) as f:
      value = f.read().strip()
  except OSError:
    return None
  return value or None


def live(directory: str = DIR, boot_id_path: str = BOOT_ID) -> Record | None:
  record = read(directory)
  current = boot_id(boot_id_path)
  return record if record is not None and current is not None and record.boot_id == current else None


def agent_alive(pid: int) -> bool:
  if pid <= 0:
    return False
  try:
    os.kill(pid, 0)
  except PermissionError:
    return True
  except OSError:
    return False
  return True


def claim_manager_start(directory: str = DIR, boot_id_path: str = BOOT_ID, alive=None, stop=None,
                        pid_path: str = HECATED_PID) -> tuple[bool, bool]:
  from iqpilot.system.manager.early_ui import lock_held, lock_path
  alive = alive or agent_alive
  stop = stop or stop_early_hecated
  with Lock(directory):
    if private_dir(directory):
      try:
        os.close(os.open(os.path.join(directory, MANAGER_STARTED), os.O_WRONLY | os.O_CREAT | os.O_CLOEXEC | os.O_NOFOLLOW, 0o600))
      except OSError:
        pass
    record = live(directory, boot_id_path)
    if record is not None and record.state == STATE_AGENT and alive(record.agent_pid):
      return True, False
    if record is not None or read(directory) is not None or lock_held(lock_path(pid_path)):
      stop()
      remove(directory)
      return False, True
    return False, False


def adopt(adopt_pid, directory: str = DIR, boot_id_path: str = BOOT_ID):
  with Lock(directory) as lock:
    if lock.fd is None:
      return None
    record = live(directory, boot_id_path)
    if record is None or record.state != STATE_AGENT:
      return None
    proc = adopt_pid()
    if proc is None:
      return None
    record.state = STATE_MANAGER
    return proc if write(record, directory) else None


def stop_early_hecated(pid_path: str = HECATED_PID, lock_held=None, sleep=time.sleep, monotonic=lambda: time.monotonic()) -> None:
  from iqpilot.system.manager.early_ui import lock_held as held, lock_path
  lock_held = lock_held or held
  try:
    with open(pid_path) as f:
      pid = int(f.read().split()[0])
  except (OSError, ValueError, IndexError):
    return
  lock = lock_path(pid_path)
  for sig, wait_s in ((signal.SIGINT, 2.0), (signal.SIGKILL, 1.0)):
    if not lock_held(lock):
      return
    try:
      os.kill(pid, sig)
    except OSError:
      return
    deadline = monotonic() + wait_s
    while lock_held(lock) and monotonic() < deadline:
      sleep(0.02)


def teardown(directory: str = DIR) -> None:
  with Lock(directory):
    stop_early_hecated()
    remove(directory)


def end(directory: str = DIR) -> None:
  with Lock(directory):
    remove(directory)
