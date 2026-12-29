# Copyright (c) 2026 IQ.Lvbs. All rights reserved. https://iqlvbs.com/terms
import json
import os
import signal
import socket
import sys

from iqpilot.system.manager.early_ui import AdoptedProcess, adopt, hold_lock

EARLY_PREWARM: dict[str, str] = {}
HANDOFF_LIMIT = 1 << 20
IMPORT_NICE = -10
RUN_DIR = "/tmp"


def pid_path(name: str) -> str:
  return os.path.join(RUN_DIR, f"iqpilot_{name}_early.pid")


def socket_path(name: str) -> str:
  return os.path.join(RUN_DIR, f"iqpilot_{name}_early.sock")


class HandoffSocket:
  def __init__(self, name: str):
    self.path = socket_path(name)
    self.closed = False

  def send(self, handoff: dict) -> None:
    payload = json.dumps(handoff).encode()
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
      conn.settimeout(1.0)
      conn.connect(self.path)
      conn.sendall(payload)

  def close(self) -> None:
    self.closed = True


def adopt_prewarmed(name: str) -> tuple[AdoptedProcess, HandoffSocket] | None:
  proc = adopt(name, pid_path(name))
  if proc is None or not os.path.exists(socket_path(name)):
    return None
  return proc, HandoffSocket(name)


def discard(name: str) -> None:
  proc = adopt(name, pid_path(name))
  if proc is not None:
    try:
      os.kill(proc.pid, signal.SIGKILL)
    except OSError:
      pass
    proc.join(1)


def fastest_cpus(allowed: set[int], sysfs: str = "/sys/devices/system/cpu") -> set[int]:
  capacity = {}
  for cpu in allowed:
    try:
      with open(os.path.join(sysfs, f"cpu{cpu}", "cpu_capacity")) as f:
        capacity[cpu] = int(f.read())
    except (OSError, ValueError):
      continue
  if not capacity:
    return allowed
  best = max(capacity.values())
  return {cpu for cpu, cap in capacity.items() if cap == best}


def _set_affinity(cpus: set[int] | None) -> None:
  if cpus is None or not hasattr(os, "sched_setaffinity"):
    return
  try:
    os.sched_setaffinity(0, cpus)
  except OSError:
    pass


def _set_nice(value: int) -> None:
  try:
    os.setpriority(os.PRIO_PROCESS, 0, value)
  except OSError:
    pass


def _listen(name: str) -> socket.socket:
  path = socket_path(name)
  try:
    os.unlink(path)
  except FileNotFoundError:
    pass
  server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
  server.bind(path)
  os.chmod(path, 0o600)
  server.listen(1)
  return server


def _receive(server: socket.socket) -> dict | None:
  conn, _ = server.accept()
  with conn:
    data = b""
    while len(data) < HANDOFF_LIMIT:
      chunk = conn.recv(65536)
      if not chunk:
        break
      data += chunk
  try:
    handoff = json.loads(data)
  except ValueError:
    return None
  return handoff if isinstance(handoff, dict) else None


def main(name: str) -> int:
  from iqpilot.common.boot_phase import mark as boot_phase
  module = EARLY_PREWARM.get(name)
  if module is None:
    return 2
  lock = hold_lock(pid_path(name))
  if lock is None:
    return 0
  server = _listen(name)
  with open(pid_path(name) + ".tmp", "w") as f:
    f.write(f"{os.getpid()}\n")
  os.replace(pid_path(name) + ".tmp", pid_path(name))

  import importlib
  base_nice = os.getpriority(os.PRIO_PROCESS, 0)
  base_cpus = os.sched_getaffinity(0) if hasattr(os, "sched_getaffinity") else None
  _set_nice(IMPORT_NICE)
  _set_affinity(fastest_cpus(base_cpus) if base_cpus else None)
  importlib.import_module(module)
  _set_affinity(base_cpus)
  _set_nice(base_nice)
  boot_phase(f"early prewarm: {name} imported")
  handoff = _receive(server)
  server.close()
  os.unlink(socket_path(name))
  if handoff is None:
    return 1
  boot_phase(f"early prewarm: {name} released")

  from iqpilot.common.swaglog import cloudlog
  from iqpilot.system.manager.process import launcher
  os.environ.clear()
  os.environ.update(handoff.get("environ", {}))
  cloudlog.bind_global(**handoff.get("log_ctx", {}))
  launcher(module, name)
  return 0


if __name__ == "__main__":
  sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else ""))
