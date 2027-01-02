#!/usr/bin/env python3
import collections
import json
import os
import re
import subprocess
import threading
from typing import Callable

VERSION_PATH = "/VERSION"


def current_os_version() -> str:
  try:
    with open(VERSION_PATH) as f:
      return f.read().strip()
  except Exception:
    return ""


def required_agnos_version(install_path: str) -> str:
  path = os.path.join(install_path, "launch_env.sh")
  if not os.path.isfile(path):
    path = os.path.join(install_path, "launch_iqpilot.sh")
  try:
    with open(path) as f:
      for line in f:
        m = re.search(r'AGNOS_VERSION\s*=\s*"([^"]+)"', line)
        if m:
          return m.group(1).strip()
  except Exception:
    pass
  return ""


def _hardware_dir(install_path: str) -> str:
  nested = os.path.join(install_path, "iqpilot", "system", "hardware", "tici")
  if os.path.isdir(nested):
    return nested
  return os.path.join(install_path, "system", "hardware", "tici")


def agnos_manifest_path(install_path: str, device_type: str) -> str:
  from iqpilot.system.hardware.tici.iqos import manifest_basename
  hardware_dir = _hardware_dir(install_path)
  return os.path.join(hardware_dir, manifest_basename(device_type, hardware_dir))


def os_version_number(version: str) -> str:
  return version.strip().removeprefix("IQ.OS").strip()


def os_update_needed(install_path: str) -> tuple[bool, str, str]:
  current = current_os_version()
  required = required_agnos_version(install_path)
  needed = bool(required and current and os_version_number(required) != os_version_number(current))
  return needed, current, required


ProgressCb = Callable[[int, str], None]


def _flasher_path(install_path: str) -> str:
  return os.path.join(_hardware_dir(install_path), "iqos.py")


def _supports_check_auth(agnos_py: str) -> bool:
  try:
    with open(agnos_py) as f:
      return "--check-auth" in f.read()
  except OSError:
    return False


def preflight_os_auth(install_path: str, device_type: str) -> tuple[bool, str]:
  manifest = agnos_manifest_path(install_path, device_type)
  agnos_py = _flasher_path(install_path)
  if not os.path.isfile(manifest) or not _supports_check_auth(agnos_py):
    return True, ""
  try:
    proc = subprocess.run(
      [updater_interpreter(install_path), agnos_py, "--check-auth", manifest],
      cwd=install_path, env=updater_env(install_path),
      stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=180)
  except Exception:
    return True, ""
  if proc.returncode == 0:
    return True, ""
  detail = ""
  for line in (proc.stdout or "").splitlines():
    if line.startswith("Error:"):
      detail = line[len("Error:"):].strip()
  return False, detail


def run_agnos_update(install_path: str, device_type: str, progress_cb: ProgressCb) -> bool:
  manifest = agnos_manifest_path(install_path, device_type)
  agnos_py = _flasher_path(install_path)
  if not os.path.isfile(manifest) or not os.path.isfile(agnos_py):
    progress_cb(0, "manifest_missing")
    return False

  try:
    with open(manifest) as f:
      total_partitions = max(1, len(json.load(f)))
  except Exception:
    total_partitions = 1

  progress_cb(1, "starting")
  try:
    proc = subprocess.Popen(
      [updater_interpreter(install_path), agnos_py, "--swap", manifest],
      cwd=install_path,
      stdout=subprocess.PIPE,
      stderr=subprocess.STDOUT,
      text=True,
      env=updater_env(install_path),
    )
  except Exception:
    progress_cb(0, "launch_failed")
    return False

  completed = 0
  swapping = False
  last_error = ""
  assert proc.stdout is not None
  with proc:
    for line in proc.stdout:
      line = line.strip()
      if "Downloading and writing" in line or "Already flashed" in line:
        completed += 1
        pct = min(94, int((completed / total_partitions) * 90) + 2)
        progress_cb(pct, "flashing")
      elif "Swapping to slot" in line or "AGNOS ready" in line:
        swapping = True
        progress_cb(96, "swapping")
      elif "Error" in line or "Exception" in line:
        last_error = line[:160]
  if proc.returncode == 0:
    progress_cb(100, "done")
    return True
  reason = "failed" if not swapping else "swap_failed"
  progress_cb(0, f"{reason}: {last_error}" if last_error else reason)
  return False


def updater_interpreter(install_path: str) -> str:
  venv_python = os.path.join(install_path, ".venv", "bin", "python3")
  return venv_python if os.access(venv_python, os.X_OK) else "python3"


def updater_env(install_path: str) -> dict[str, str]:
  env = dict(os.environ)
  inherited = env.get("PYTHONPATH", "")
  env["PYTHONPATH"] = install_path if not inherited else f"{install_path}{os.pathsep}{inherited}"
  return env


class OsUpdateCoordinator:

  def __init__(self):
    self.decided = threading.Event()
    self.accepted = False
    self.needed = False
    self.current = ""
    self.required = ""
    self.moving_back = False

  def request(self, current: str, required: str, moving_back: bool = False) -> None:
    self.needed = True
    self.current = current
    self.required = required
    self.moving_back = moving_back
    self.accepted = False
    self.decided.clear()

  def confirm(self) -> None:
    self.accepted = True
    self.decided.set()

  def decline(self) -> None:
    self.accepted = False
    self.decided.set()

  def wait_for_confirm(self, timeout: float | None = None) -> bool:
    return self.decided.wait(timeout=timeout) and self.accepted


def run_updater(cmd, on_progress) -> str | None:
  with subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, bufsize=1) as process:
    tail = collections.deque(maxlen=20)

    def drain():
      if process.stderr is None:
        return
      with process.stderr:
        for line in process.stderr:
          if line.strip():
            tail.append(line.strip())

    thread = threading.Thread(target=drain, daemon=True)
    thread.start()
    error = ""
    for line in process.stdout:
      if line.startswith("Error:"):
        error = line[len("Error:"):].strip()
        continue
      parts = line.strip().split(":")
      if len(parts) == 2:
        try:
          percent = int(float(parts[1]))
        except ValueError:
          percent = None
        on_progress(parts[0], percent)
    code = process.wait()
    thread.join(timeout=1)
    if code:
      return error or (tail[-1] if tail else "the updater exited without reporting a reason")
    return None
