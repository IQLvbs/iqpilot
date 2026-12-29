# Copyright (c) 2026 IQ.Lvbs. All rights reserved. https://iqlvbs.com/terms
import json
import logging
import os
import shutil
import subprocess
import tempfile
from collections.abc import Callable
from dataclasses import dataclass

from iqpilot.system.ui.lib.os_update import _hardware_dir, current_os_version

STATE_PATH = "/data/iqos_move.json"
BOOT_ID_PATH = "/proc/sys/kernel/random/boot_id"
CONTINUE_PATH = "/data/continue.sh"
WIFI_EXPORT = "/usr/libexec/iqos/iq-wifi-export"
REINSTALL_CLEANUP = "/usr/libexec/iqos/iq-reinstall-cleanup"
MOVE_LOCK_PATH = "/data/iqos_move.lock"
BOOTGUARD_PATH = "/run/iqos-update"
FLASH_PROCESS_PATTERNS = ("/usr/libexec/iqos/iq-ota", "dd of=/dev/")

CONFIRM = "confirm"
REBOOT = "reboot"
RETURNED = "returned"
BOOTGUARD = "bootguard"

log = logging.getLogger("os_move")

ProgressCb = Callable[[int, str], None]


@dataclass
class OsMove:
  install_path: str
  current: str
  required: str
  manifest: str
  commit: str


def display_version(version: str) -> str:
  if version.startswith(("IQ.OS", "AGNOS")):
    return version
  return f"IQ.OS {version}" if version.split(".")[0] == "4" else f"AGNOS {version}"


def os_family(version: str) -> str:
  name, _, number = display_version(version).rpartition(" ")
  return f"{name} {number.split('.')[0]}"


def leaves_iqos5(current: str, required: str) -> bool:
  return current.startswith("IQ.OS 5") and bool(required) and not display_version(required).startswith("IQ.OS 5")


def launch_env_name(install_path: str) -> str | None:
  if os.path.isfile(os.path.join(install_path, "launch_env.sh")):
    return "launch_env.sh"
  if os.path.isfile(os.path.join(install_path, "launch_iqpilot.sh")) and not os.path.exists(os.path.join(install_path, "launch_chffrplus.sh")):
    return "launch_iqpilot.sh"
  return None


def required_version(install_path: str) -> str:
  name = launch_env_name(install_path)
  if name is None:
    return ""
  try:
    proc = subprocess.run(["bash", "-c", 'unset AGNOS_VERSION AGNOS_COMPAT_VERSIONS; source "./$0" >/dev/null 2>&1; printf %s "$AGNOS_VERSION"', name],
                          cwd=install_path, capture_output=True, text=True, timeout=30)
  except (OSError, subprocess.SubprocessError):
    return ""
  return proc.stdout.strip()


def _git(install_path: str, *args: str) -> str:
  try:
    return subprocess.run(["git", "-C", install_path, *args], capture_output=True, text=True, timeout=30).stdout.strip()
  except (OSError, subprocess.SubprocessError):
    return ""


def plan_move(install_path: str, device_type: str) -> OsMove | None:
  if launch_env_name(install_path) is None:
    return None
  current, required = current_os_version(), required_version(install_path)
  if not leaves_iqos5(current, required):
    return None
  from iqpilot.system.hardware.tici import iqos
  manifest = os.path.join(_hardware_dir(install_path), iqos.agnos_manifest_basename(device_type))
  return OsMove(install_path, current, required, manifest, _git(install_path, "rev-parse", "HEAD"))


def refusal(move: OsMove) -> str:
  from iqpilot.system.hardware.tici import iqos
  needs = f"This software needs {display_version(move.required)}"
  if not os.path.isfile(move.manifest) or not os.path.isfile(f"{move.manifest}.sig"):
    return f"{needs}, but it ships no OS image list that IQ.OS can install."
  try:
    iqos.verify_manifest_signature(move.manifest)
  except Exception:
    return f"{needs}, but its OS image list is not signed by IQ.Lvbs, so it cannot be installed."
  try:
    iqos.running_loader()
  except Exception as e:
    log.warning("os move refused: %s", e)
    return f"{needs}, but this device's bootloader cannot switch to it safely."
  try:
    iqos.preflight_image_auth(move.manifest)
  except Exception as e:
    log.warning("os move auth preflight failed: %s", e)
    return f"{needs}, but this device could not sign in to konn3kt to download it. Check the internet connection and try again."
  return ""


def _read_state() -> dict:
  try:
    with open(STATE_PATH) as f:
      state = json.load(f)
    return state if isinstance(state, dict) else {}
  except (OSError, ValueError):
    return {}


def _write_state(state: dict) -> None:
  tmp = f"{STATE_PATH}.tmp"
  with open(tmp, "w") as f:
    json.dump(state, f)
    f.flush()
    os.fsync(f.fileno())
  os.replace(tmp, STATE_PATH)


def boot_id() -> str:
  try:
    with open(BOOT_ID_PATH) as f:
      return f.read().strip()
  except OSError:
    return ""


def stage(move: OsMove) -> str:
  state = _read_state()
  if state.get("commit") == move.commit and state.get("switched"):
    return REBOOT if state.get("boot_id") == boot_id() else RETURNED
  if _git(move.install_path, "rev-parse", "-q", "--verify", "refs/iqos/checkpoint^{commit}"):
    return BOOTGUARD
  return CONFIRM


class FlashProbeError(Exception):
  pass


def flash_child_alive() -> bool:
  for pattern in FLASH_PROCESS_PATTERNS:
    try:
      code = subprocess.run(["pgrep", "-f", pattern], capture_output=True, timeout=10).returncode
    except (OSError, subprocess.SubprocessError) as e:
      raise FlashProbeError(str(e)) from e
    if code == 0:
      return True
    if code != 1:
      raise FlashProbeError(f"pgrep exited {code}")
  return False


def acquire_move_lock() -> int | None:
  import fcntl
  try:
    fd = os.open(MOVE_LOCK_PATH, os.O_CREAT | os.O_RDWR, 0o600)
  except OSError:
    return None
  try:
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
  except OSError:
    os.close(fd)
    return None
  return fd


def hold_bootguard() -> None:
  from iqpilot.system.hardware.tici import update_busy
  update_busy.acquire()


def release_bootguard() -> None:
  from iqpilot.system.hardware.tici import update_busy
  update_busy.release()


def export_wifi() -> None:
  proc = subprocess.run(["sudo", "-n", WIFI_EXPORT], check=False, capture_output=True, text=True, timeout=60)
  if proc.returncode != 0:
    log.warning("wifi export failed (%d): %s", proc.returncode, (proc.stderr or proc.stdout).strip())
  else:
    log.info("wifi export: %s", proc.stdout.strip())


class _ProgressLog:
  def __init__(self, progress: ProgressCb, total: int):
    self.progress, self.total, self.done = progress, max(1, total), 0

  def info(self, msg, *args, **kwargs):
    log.info(msg, *args, **kwargs)
    if str(msg).startswith("Downloading and writing"):
      self.done += 1
      self.progress(min(94, 2 + self.done * 90 // self.total), "flashing")

  def warning(self, msg, *args, **kwargs):
    log.warning(msg, *args, **kwargs)

  def error(self, msg, *args, **kwargs):
    log.error(msg, *args, **kwargs)

  def exception(self, msg, *args, **kwargs):
    log.exception(msg, *args, **kwargs)


def run_move(move: OsMove, progress: ProgressCb) -> None:
  from iqpilot.system.hardware.tici import iqos
  from iqpilot.system.updated import slot_guard
  progress(1, "starting")
  with tempfile.TemporaryDirectory() as scratch:
    manifest = os.path.join(scratch, os.path.basename(move.manifest))
    shutil.copyfile(move.manifest, manifest)
    shutil.copyfile(f"{move.manifest}.sig", f"{manifest}.sig")
    iqos.verify_manifest_signature(manifest)
    with open(manifest) as f:
      total = len(iqos.select_for_board(json.load(f)))
    loader = iqos.running_loader()
    target = iqos.get_target_slot_number()
    export_wifi()
    out = _ProgressLog(progress, total)
    with slot_guard.update_held():
      iqos.flash_os4_update(manifest, loader, target, out)
      state = {"commit": move.commit, "required": move.required, "slot": target, "switched": False}
      _write_state(state)
      progress(96, "switching")
      iqos.switch_slot(target, out)
    _write_state({**state, "switched": True, "boot_id": boot_id()})
  progress(100, "done")


def abandon() -> None:
  for path in (STATE_PATH, CONTINUE_PATH):
    try:
      os.remove(path)
    except FileNotFoundError:
      pass
  subprocess.run(["sudo", "-n", REINSTALL_CLEANUP, "install"], check=False)
