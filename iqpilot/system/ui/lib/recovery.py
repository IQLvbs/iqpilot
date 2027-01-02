# Copyright (c) 2026 IQ.Lvbs. All rights reserved.
import base64
from enum import IntEnum
from types import SimpleNamespace
import ctypes
import json
import os
import re
import shutil
import subprocess
import threading
import time
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from iqpilot.common.time_helpers import wall_time

PUBLIC_ORIGIN = "https://git.konn3kt.com/IQ.Lvbs/IQ.Pilot.git"
PREVIEW_ORIGIN = "https://git.konn3kt.com/IQ.Lvbs/IQ.Pilot-Preview.git"
FALLBACK_BRANCH = "release"
BOARD_DEFAULT_BRANCH = {"tici": "release", "tizi": "release", "mici": "release"}
DEFAULT_BRANCH = "release"
REQUIRED_FILES = ("launch_iqpilot.sh",)
LFS_POINTER = b"version https://git-lfs"
MIN_FREE_BYTES = 2 * 1024 ** 3
NETWORK_CHECK_URL = "https://git.konn3kt.com"
TUNNEL_STATUS_PATH = "/dev/shm/iq_k3wg.json"
TUNNEL_STALE_SECONDS = 300
RENAME_EXCHANGE = 2
AT_FDCWD = -100
CLONE_ATTEMPTS = 3
CLONE_TIMEOUT = 1800
PROBE_TIMEOUT = 20

REASONS = {
  "checkout_missing": "IQ.Pilot is missing",
  "checkout_empty": "IQ.Pilot is empty",
  "checkout_not_git": "IQ.Pilot is damaged",
  "git_corrupt": "IQ.Pilot files are damaged",
  "bundle_verify_failed": "IQ.Pilot failed verification",
  "boot_unhealthy": "IQ.Pilot would not start",
  "both_slots_failed": "IQ.Pilot would not start",
}


class RecoveryError(Exception):
  def __init__(self, kind: str, message: str):
    super().__init__(message)
    self.kind = kind
    self.message = message


@dataclass(frozen=True)
class Paths:
  data: str = "/data"
  cmdline: str = "/proc/cmdline"

  @property
  def state(self) -> str:
    return os.path.join(self.data, "iqos")

  @property
  def request(self) -> str:
    return os.path.join(self.state, "recovery_request")

  @property
  def action(self) -> str:
    return os.path.join(self.state, "recovery", "action")

  @property
  def params(self) -> str:
    return os.path.join(self.data, "params", "d")


@dataclass(frozen=True)
class Source:
  url: str
  branch: str
  header: str | None = None
  fallback_branch: str | None = None


def layout_for(device_type: str, small_env: str = "0", big_env: str = "0", force_small: bool = False) -> str:
  if small_env == "1" or force_small:
    return "small"
  return "big" if device_type in ("tici", "tizi") or big_env == "1" else "small"


def slot_suffix(paths: Paths) -> str:
  try:
    with open(paths.cmdline) as f:
      match = re.search(r"androidboot\.slot_suffix=(_[ab])", f.read())
  except OSError:
    match = None
  return match.group(1) if match else "_a"


def active_checkout(paths: Paths) -> str:
  return os.path.join(paths.data, f"iqpilot{slot_suffix(paths)}")


def read_request(paths: Paths) -> dict[str, str] | None:
  try:
    with open(paths.request) as f:
      lines = f.read().splitlines()
  except OSError:
    return None
  return dict(line.split("=", 1) for line in lines if "=" in line)


def reason_text(reason: str | None) -> str:
  key = (reason or "").split(":")[0]
  if key.startswith("other_slot_"):
    key = "both_slots_failed"
  if key.startswith("checkout_incomplete"):
    return "IQ.Pilot is damaged"
  return REASONS.get(key, "IQ.Pilot cannot start")


def read_param(paths: Paths, name: str) -> str | None:
  try:
    with open(os.path.join(paths.params, name)) as f:
      return f.read().strip() or None
  except OSError:
    return None


def resolve_source(paths: Paths, device_type: str, credentials: tuple[str, str] | None = None) -> Source:
  branch = read_param(paths, "UpdaterTargetBranch") or BOARD_DEFAULT_BRANCH.get(device_type, DEFAULT_BRANCH)
  try:
    from iqpilot.system.version import IQ_BRANCH_MIGRATIONS, RETIRED_BRANCHES, DEFAULT_2_0_BRANCH
    branch = DEFAULT_2_0_BRANCH if branch in RETIRED_BRANCHES else IQ_BRANCH_MIGRATIONS.get((device_type, branch), branch)
  except ImportError:
    pass
  if credentials and credentials[0] and credentials[1]:
    token = base64.b64encode(f"{credentials[0]}:{credentials[1]}".encode()).decode()
    return Source(PREVIEW_ORIGIN, branch, f"Authorization: Basic {token}")
  return Source(PUBLIC_ORIGIN, branch, None, FALLBACK_BRANCH if branch != FALLBACK_BRANCH else None)


GIT_CREDS_CLI = os.environ.get("IQ_GIT_CREDS_CLI", "/data/konn3kt/git_creds_cli")


def load_credentials() -> tuple[str, str] | None:
  try:
    done = subprocess.run([GIT_CREDS_CLI, "credentials"], capture_output=True, text=True, timeout=10, check=False)
    value = json.loads(done.stdout) if done.returncode == 0 else None
  except (OSError, ValueError, subprocess.SubprocessError):
    return None
  if isinstance(value, list) and len(value) == 2 and all(isinstance(item, str) for item in value):
    return value[0], value[1]
  return None


def git_env(source: Source | None) -> dict[str, str]:
  env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
  env.update({"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1", "GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C"})
  if source is not None and source.header:
    env.update({"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": f"http.{source.url}.extraHeader",
                "GIT_CONFIG_VALUE_0": source.header})
  return env


def _git(args: list[str], source: Source | None, timeout: float, runner: Callable = subprocess.run, cwd: str | None = None):
  try:
    return runner(["git", *args], env=git_env(source), cwd=cwd, capture_output=True, text=True, timeout=timeout, check=False)
  except subprocess.TimeoutExpired:
    raise RecoveryError("network", "Connection timed out") from None
  except OSError:
    raise RecoveryError("tool", "Git is not available") from None


def remote_tip(source: Source, runner: Callable = subprocess.run) -> tuple[str, str]:
  branches = [source.branch] + ([source.fallback_branch] if source.fallback_branch else [])
  refs = [f"refs/heads/{b}" for b in branches]
  result = _git(["ls-remote", "--heads", source.url, *refs], source, PROBE_TIMEOUT, runner)
  if result.returncode != 0:
    text = (result.stderr or "").lower()
    if any(code in text for code in ("401", "403", "authentication", "not found")):
      raise RecoveryError("access", "Access to IQ.Pilot was refused")
    raise RecoveryError("network", "Cannot reach the IQ.Pilot server")
  found = {}
  for line in result.stdout.splitlines():
    parts = line.split()
    if len(parts) == 2:
      found[parts[1].removeprefix("refs/heads/")] = parts[0]
  for branch in branches:
    if branch in found:
      return branch, found[branch]
  raise RecoveryError("branch", f"Branch {source.branch} was not found")


def clone(source: Source, branch: str, stage: str, runner: Callable = subprocess.run) -> None:
  shutil.rmtree(stage, ignore_errors=True)
  result = _git(["clone", "--depth=1", "--single-branch", "--no-tags", "-b", branch, source.url, stage], source, CLONE_TIMEOUT, runner)
  if result.returncode != 0:
    shutil.rmtree(stage, ignore_errors=True)
    raise RecoveryError("network", "Download did not finish")


def verify(stage: str, tip: str, runner: Callable = subprocess.run) -> None:
  head = _git(["-C", stage, "rev-parse", "HEAD"], None, 30, runner)
  if head.returncode != 0 or head.stdout.strip() != tip:
    raise RecoveryError("verify", "Downloaded files do not match the server")
  for name in REQUIRED_FILES:
    path = os.path.join(stage, name)
    try:
      with open(path, "rb") as f:
        first = f.read(len(LFS_POINTER))
    except OSError:
      raise RecoveryError("verify", "Downloaded files are incomplete") from None
    if not first or first == LFS_POINTER:
      raise RecoveryError("verify", "Downloaded files are incomplete")
  fsck = _git(["-C", stage, "fsck", "--connectivity-only", "--no-dangling"], None, 300, runner)
  if fsck.returncode != 0:
    raise RecoveryError("verify", "Downloaded files are damaged")


def swap(active: str, stage: str) -> None:
  if os.path.islink(active) or not os.path.isdir(active):
    if os.path.lexists(active):
      os.unlink(active) if os.path.islink(active) else shutil.rmtree(active)
    os.rename(stage, active)
    return
  if _exchange(stage, active):
    shutil.rmtree(stage, ignore_errors=True)
    return
  old = active + ".old"
  shutil.rmtree(old, ignore_errors=True)
  os.rename(active, old)
  try:
    os.rename(stage, active)
  except OSError:
    os.rename(old, active)
    raise RecoveryError("swap", "Could not switch installs") from None
  shutil.rmtree(old, ignore_errors=True)


def _exchange(first: str, second: str) -> bool:
  try:
    renameat2 = ctypes.CDLL(None, use_errno=True).renameat2
  except (AttributeError, OSError):
    return False
  return renameat2(AT_FDCWD, os.fsencode(first), AT_FDCWD, os.fsencode(second), RENAME_EXCHANGE) == 0


def write_action(paths: Paths, action: str) -> None:
  os.makedirs(os.path.dirname(paths.action), exist_ok=True)
  tmp = paths.action + ".tmp"
  with open(tmp, "w") as f:
    f.write(action + "\n")
    f.flush()
    os.fsync(f.fileno())
  os.replace(tmp, paths.action)


def reinstall(paths: Paths, source: Source, progress: Callable[[str, int], None] = lambda stage, pct: None,
              runner: Callable = subprocess.run, sleep: Callable[[float], None] = time.sleep,
              free_bytes: Callable[[str], int] | None = None) -> str:
  active = active_checkout(paths)
  stage = active + ".new"
  free = (free_bytes or (lambda p: shutil.disk_usage(p).free))(paths.data)
  if free < MIN_FREE_BYTES:
    raise RecoveryError("space", "Not enough free storage")
  progress("connecting", 5)
  last: RecoveryError | None = None
  for attempt in range(CLONE_ATTEMPTS):
    try:
      branch, tip = remote_tip(source, runner)
      progress("downloading", 15)
      clone(source, branch, stage, runner)
      progress("verifying", 80)
      verify(stage, tip, runner)
      break
    except RecoveryError as err:
      shutil.rmtree(stage, ignore_errors=True)
      if err.kind not in ("network",):
        raise
      last = err
      sleep(2 ** attempt * 2)
  else:
    raise last or RecoveryError("network", "Download did not finish")
  progress("installing", 92)
  os.sync()
  swap(active, stage)
  try:
    from iqpilot.system.ui.lib.setup_install import relabel_code_tree
    relabel_code_tree(active)
  except Exception:
    pass
  write_action(paths, "reinstalled")
  progress("done", 100)
  return tip


class NetworkProbe:
  def __init__(self, interval: float = 2.0, url: str = NETWORK_CHECK_URL):
    self.connected = threading.Event()
    self._interval = interval
    self._url = url
    self._stop = threading.Event()
    self._thread: threading.Thread | None = None

  def start(self) -> None:
    self._stop.clear()
    if self._thread is None or not self._thread.is_alive():
      self._thread = threading.Thread(target=self._run, daemon=True)
      self._thread.start()

  def stop(self) -> None:
    self._stop.set()
    if self._thread is not None:
      self._thread.join()
      self._thread = None

  def _run(self) -> None:
    while not self._stop.is_set():
      try:
        urllib.request.urlopen(urllib.request.Request(self._url, method="HEAD"), timeout=3)
        self.connected.set()
      except Exception:
        self.connected.clear()
      self._stop.wait(self._interval)


def tunnel_status(path: str = TUNNEL_STATUS_PATH, now: Callable[[], float] = wall_time) -> str | None:
  try:
    with open(path) as f:
      data = json.load(f)
  except (OSError, ValueError):
    return None
  if not isinstance(data, dict) or not isinstance(data.get("state"), str):
    return None
  updated = data.get("updated")
  if isinstance(updated, (int, float)) and now() - updated > TUNNEL_STALE_SECONDS:
    return "offline"
  return {"up": "connected", "connecting": "connecting"}.get(data["state"], "offline")


class RecoveryState(IntEnum):
  HOME = 0
  WIFI = 1
  WORKING = 2
  FAILED = 3


STAGE_TEXT = {
  "connecting": "Connecting",
  "downloading": "Downloading",
  "verifying": "Checking files",
  "installing": "Installing",
  "done": "Restarting",
  "restoring": "Restoring",
}


def system_restore() -> tuple[Callable, Callable] | None:
  try:
    from iqpilot.system.hardware.tici import iqos
    from iqpilot.system.updated import slot_revert
  except Exception:
    return None
  logger = SimpleNamespace(info=lambda message: None)

  def facts():
    if not iqos.running_iqos5():
      return slot_revert.RevertFacts(False, 0, False, "", "", False)

    def os_matches(slot: int) -> bool:
      return iqos.manifest_signature_valid(slot_revert.os_manifest_path(slot))

    return slot_revert.gather_facts(1 - iqos.get_target_slot_number(), True, False, os_matches)

  return facts, lambda slot: iqos.switch_slot(slot, logger)


class RecoveryController:
  def __init__(self, paths: Paths, device_type: str, reboot: Callable[[], None],
               credentials: Callable[[], tuple[str, str] | None] = load_credentials,
               installer: Callable = reinstall, probe: NetworkProbe | None = None,
               restore: tuple[Callable, Callable] | None | bool = True):
    self.paths = paths
    self.device_type = device_type
    self._reboot = reboot
    self._credentials = credentials
    self._installer = installer
    self.probe = probe or NetworkProbe()
    self.state = RecoveryState.HOME
    self.stage = ""
    self.progress = 0
    self.error = ""
    request = read_request(paths) or {}
    self.reason = reason_text(request.get("reason"))
    self._thread: threading.Thread | None = None
    self._restore = system_restore() if restore is True else (restore or None)
    self.restore_available = self._restore_ready()

  def _restore_ready(self) -> bool:
    if self._restore is None:
      return False
    from iqpilot.system.updated import slot_revert
    try:
      return slot_revert.storage_blocker(self._restore[0]()) is None
    except Exception:
      return False

  def start(self) -> None:
    self.probe.start()

  def close(self) -> None:
    self.probe.stop()

  @property
  def online(self) -> bool:
    return self.probe.connected.is_set()

  @property
  def network_text(self) -> str:
    return "Online" if self.online else "No network"

  @property
  def tunnel_text(self) -> str | None:
    status = tunnel_status()
    return f"Remote recovery: {status}" if status else None

  @property
  def working_text(self) -> str:
    return STAGE_TEXT.get(self.stage, "Working")

  def open_wifi(self) -> None:
    if self.state == RecoveryState.HOME:
      self.state = RecoveryState.WIFI

  def back(self) -> None:
    if self.state in (RecoveryState.WIFI, RecoveryState.FAILED):
      self.state = RecoveryState.HOME

  def reinstall(self) -> None:
    if self.state not in (RecoveryState.HOME, RecoveryState.FAILED) or (self._thread and self._thread.is_alive()):
      return
    self.state = RecoveryState.WORKING
    self.stage = "connecting"
    self.progress = 0
    self.error = ""
    self._thread = threading.Thread(target=self._run, daemon=True)
    self._thread.start()

  def restore_previous(self) -> None:
    if not self.restore_available or self.state != RecoveryState.HOME or (self._thread and self._thread.is_alive()):
      return
    self.state = RecoveryState.WORKING
    self.stage = "restoring"
    self.progress = 50
    self.error = ""
    self._thread = threading.Thread(target=self._run_restore, daemon=True)
    self._thread.start()

  def _run_restore(self) -> None:
    from iqpilot.system.updated import slot_revert
    facts, switch = self._restore

    def reboot() -> None:
      write_action(self.paths, "retry")
      self._reboot()

    try:
      done = slot_revert.revert_to_previous_slot(
        facts, lambda: read_param(self.paths, "IsOnroad") == "1", lambda: False,
        switch, reboot, lambda: None, lambda message: None)
    except Exception:
      done = False
    if not done:
      self.error = "Could not restore"
      self.state = RecoveryState.FAILED

  def _on_progress(self, stage: str, percent: int) -> None:
    self.stage = stage
    self.progress = percent

  def _run(self) -> None:
    try:
      source = resolve_source(self.paths, self.device_type, self._credentials())
      self._installer(self.paths, source, self._on_progress)
    except RecoveryError as err:
      self.error = err.message
      self.state = RecoveryState.FAILED
      return
    except Exception:
      self.error = "Reinstall failed"
      self.state = RecoveryState.FAILED
      return
    self._reboot()

  def retry_boot(self) -> None:
    if self.state == RecoveryState.WORKING:
      return
    write_action(self.paths, "retry")
    self._reboot()
