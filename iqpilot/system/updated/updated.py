#!/usr/bin/env python3
import os
import json
import re
import shutil
import stat
import datetime
import subprocess
import psutil
import signal
import fcntl
import tempfile
import threading
import time
import queue
from collections import defaultdict
from contextlib import contextmanager
from pathlib import Path

from iqpilot.common import data_usage
from iqpilot.common.basedir import BASEDIR
from iqpilot.common.git_creds import (
  PreviewAccessError, fetch_remote, remove_legacy_source_remotes, retarget_missing_public_branch, run_command as run, run_remote,
)
from iqpilot.common.params import Params
from iqpilot.common.time_helpers import system_time_valid
from iqpilot.common.swaglog import cloudlog
from iqpilot.talos.talosd.alertmanager import set_offroad_alert
from iqpilot.system.hardware import AGNOS, HARDWARE
from iqpilot.system.updated import slot_guard, slot_revert


from iqpilot.system.hardware.tici import update_busy
from iqpilot.system.soc_watchdog import OS_UPDATE_HOLD_S, maintenance_hold
from iqpilot.system.updated.compact_git import compact_checkout
from iqpilot.system.updated import release_record
from iqpilot.system.updated.release_client import TryAgainLater, clear_release_marker, read_release_identity, fsync_folder
from iqpilot.common.file_helpers import UPDATER_MIN_FREE, available_bytes
from iqpilot.system.version import get_build_metadata, installed_release, IQ_BRANCH_MIGRATIONS, RETIRED_BRANCHES, DEFAULT_2_0_BRANCH, \
  RELEASE_IQ_BRANCHES


HTML_REPLACEMENTS = [
  (r'&', r'&amp;'),
  (r'"', r'&quot;'),
]

def parse_markdown(text: str, tab_length: int = 2) -> str:
  lines = text.split("\n")
  output: list[str] = []
  list_level = 0

  def end_outstanding_lists(level: int, end_level: int) -> int:
    while level > end_level:
      level -= 1
      output.append("</ul>")
      if level > 0:
        output.append("</li>")
    return end_level

  for i, line in enumerate(lines):
    if i + 1 < len(lines) and lines[i + 1].startswith("==="):
      output.append(f"<h1>{line}</h1>")
    elif line.startswith("==="):
      pass
    elif line.lstrip().startswith("* "):
      line_level = 1 + line.count(" " * tab_length, 0, line.index("*"))
      if list_level >= line_level:
        list_level = end_outstanding_lists(list_level, line_level)
      else:
        list_level += 1
        if list_level > 1:
          output[-1] = output[-1].replace("</li>", "")
        output.append("<ul>")
      output.append(f"<li>{line.replace('*', '', 1).lstrip()}</li>")
    else:
      list_level = end_outstanding_lists(list_level, 0)
      if len(line) > 0:
        output.append(line)

  end_outstanding_lists(list_level, 0)
  output_str = "\n".join(output) + "\n"

  for (fr, to) in HTML_REPLACEMENTS:
    output_str = output_str.replace(fr, to)

  return output_str


LOCK_FILE = os.getenv("UPDATER_LOCK_FILE", "/tmp/safe_staging_overlay.lock")
FAILED_COMMIT_FILE = os.getenv("UPDATER_FAILED_COMMIT_FILE", "/data/iqos/failed_commit")
FAILURE_OVERRULED_PARAM = "UpdaterOverruledFailure"
SLOT_STEPS_MIN_FREE = 2 * 1024 ** 3
REFUSED_RELEASE_FILE = os.getenv("UPDATER_REFUSED_RELEASE_FILE", "/data/update_refused_release")
BUNDLE_KEY_STATE_FILE = "/run/iqkeeper/bundle_key.state"
BUNDLE_KEY_WAIT_FILE = os.getenv("UPDATER_BUNDLE_KEY_WAIT_FILE", "/data/update_bundle_key_wait")
BUNDLE_KEY_WAIT_LIMIT_S = 24 * 60 * 60
SUPERUSER_MARK = "/run/iqpilot/superuser"
BOOT_ID_FILE = "/proc/sys/kernel/random/boot_id"
FACTORY_KEY_DIR = "/persist/comma"
DATA_KEY_DIR = "/data/persist/comma"
IDENTITY_KEY_NAMES = ("id_rsa", "id_ecdsa")
KEY_STATUS_PATH = "/run/iq-keylabel.status"
DATA_ONLY_KEY_CAPABILITY = "data_only_key"
IDENTITY_KEY_HELD = ("This device's identity key is missing from its factory storage. Connecting to your account isn't possible. "
                     "Please contact support. The update is on hold.")
IDENTITY_KEY_AWAITS_SUPPORT = ("This device's identity key is kept only in its user storage, and this version doesn't state that it "
                              "supports that. The update is on hold. A later version that does will install by itself.")
MODEL_KEY_WAITING = ("Update downloaded and waiting. The key for the new driving model isn't available yet. "
                     "The current version keeps driving.")
MODEL_KEY_REFUSED = ("Update downloaded and waiting. The server does not give this device the key for the new driving model. "
                     "The current version keeps driving.")
MODEL_KEY_UNKNOWN = ("Update downloaded and waiting. This device can't check the key for the new driving model right now "
                     "and will try again. The current version keeps driving.")
MODEL_KEY_TEXTS = {"refused": MODEL_KEY_REFUSED, "unknown": MODEL_KEY_UNKNOWN, "absent": MODEL_KEY_WAITING}
VERSION_UNUSABLE = ("The downloaded update is incomplete and would not drive, so it is not installed. "
                    "The current version keeps driving.")
BUNDLE_KEY_WAITING = "Update downloaded and waiting up to 24 hours for this device to get the key for the new version."
DOWNLOAD_FAILED = "The update could not be downloaded. The device will try again."
REFUSED_ATTEMPTS = 2
REFUSED_RETRY_S = 6 * 60 * 60
NORMAL_CHANNEL_BRANCHES = frozenset(RELEASE_IQ_BRANCHES) | {channel + board for channel in (DEFAULT_2_0_BRANCH, "alpha", "beta", "release")
                                                            for board in ("", "-tici", "-tizi", "-mici")}
refusal_clock = time.time
BOOTGUARD_ATTEMPTS = 3
DEFAULT_STAGING_ROOT = "/data/safe_staging"
STAGING_ROOT = os.getenv("UPDATER_STAGING_ROOT", DEFAULT_STAGING_ROOT)
REINSTALL_CLEANUP_HELPER = "/usr/libexec/iqos/iq-reinstall-cleanup"
WIFI_EXPORT_HELPER = "/usr/libexec/iqos/iq-wifi-export"
OVERLAY_INIT = Path(os.path.join(BASEDIR, ".overlay_init"))



class UserRequest:
  NONE = 0
  CHECK = 1
  FETCH = 2


OWNER_PAIR_REQUESTS = ("check", "fetch", "install")


class UpdateInstallMode:
  DOWNLOAD_ONLY = "download_only"
  DOWNLOAD_AND_INSTALL = "download_and_install"


IQOS_UPDATE = Path("/run/iqos-update")


class SlotUpdateBlocked(RuntimeError):
  pass


class OlderSystemTarget(SlotUpdateBlocked):
  pass


IQOS5_MANIFEST = "iqpilot/system/hardware/tici/iqos.json"
FACTORY_KEY_PRESENT = "factory-key-present"
FACTORY_KEY_LOCKED = "original-locked"


def going_back_text() -> str:
  text = ("Going back to 1.0 erases the recordings and settings on this device. Save what you need, then use " +
          "iqos.iqlvbs.com on a computer.")
  try:
    status = Path(KEY_STATUS_PATH).read_text().splitlines()
    kept = FACTORY_KEY_PRESENT in status and FACTORY_KEY_LOCKED not in status and not any(line.startswith("identity ") for line in status)
  except (OSError, UnicodeError):
    kept = False
  return f"{text} Your device ID and pairing stay." if kept else text


def commit_brings_iqos5(commit: str) -> bool:
  return run(["git", "ls-tree", "--name-only", commit, "--", IQOS5_MANIFEST], BASEDIR).strip() == IQOS5_MANIFEST


def way_out_text(target: str, running: str) -> str:
  install = f"To get {target}, uninstall the software and install {target} from the setup screen."
  if running and running != target:
    return f"This device cannot update to {target}. To keep getting updates, choose {running} again in Settings, Software. {install}"
  return f"This device cannot update to the newest {target}. {install}"


def require_slot_idle(params) -> None:
  from iqpilot.system.hardware.tici import iqos

  if params.get("IsOnroad") is not False:
    raise SlotUpdateBlocked("slot updates require confirmed offroad state")
  if IQOS_UPDATE.exists() and not update_busy.held_here():
    raise SlotUpdateBlocked("another IQ.OS update is in progress")
  if slot_guard.bootguard_parked(iqos.BOOTGUARD_STATE):
    raise SlotUpdateBlocked("the boot guard is parked until the next reboot; nothing more is written")
  if slot_guard.failed_start_counted(iqos.running_root(), iqos.BOOTGUARD_STATE):
    raise SlotUpdateBlocked("a failed start of the running build is counted; nothing more is written until it starts cleanly")


def staging_slot(params) -> int:
  from iqpilot.system.hardware.tici import iqos
  from iqpilot.system.updated.slot_revert import checkout_dir

  require_slot_idle(params)
  inactive = iqos.get_target_slot_number()
  active = Path(checkout_dir(1 - inactive))
  target = Path(checkout_dir(inactive))
  if active.resolve() != Path(BASEDIR).resolve() or active.is_symlink() or target.is_symlink():
    raise SlotUpdateBlocked(f"running checkout {BASEDIR} does not match the slot layout ({active}, {target})")
  manifest = active / "iqpilot/system/hardware/tici/iqos.json"
  problem = iqos.unproven_flash_problem(str(manifest), inactive)
  if problem and not slot_guard.wait_is_over(iqos.running_root(), iqos.BOOTGUARD_STATE, True, flasher=False):
    raise SlotUpdateBlocked(problem)
  return inactive


class UpdatesDisabled(Exception):
  pass


DOWNLOAD_ONLY_BUNDLES = ("iqpilot_alc_private",)


def carry_download_only_bundles(active_tree: Path, staged_tree: Path) -> list[str]:
  carried = []
  for name in DOWNLOAD_ONLY_BUNDLES:
    source = active_tree / ".iqpilot" / "bundles" / name
    target = staged_tree / ".iqpilot" / "bundles" / name
    if target.exists() or not (source / "manifest.json").is_file():
      continue
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(source, target, symlinks=True)
    carried.append(name)
  return carried


BUSY_CYCLES_BEFORE_FAILURE = 12


class UpdateRefused(Exception):
  pass


class OSUpdateRefused(UpdateRefused):
  def __init__(self, message: str, error: BaseException) -> None:
    super().__init__(message)
    self.reason = "partition_unreadable" if isinstance(error, PermissionError) else "helper_failed"


def os_step_refusals() -> tuple[type[BaseException], ...]:
  from iqpilot.system.hardware.tici import iqos
  helper_failed = getattr(iqos, "HelperFailed", None)
  return (PermissionError, helper_failed) if isinstance(helper_failed, type) else (PermissionError,)


def space_shortages() -> tuple[type[BaseException], ...]:
  from iqpilot.system.hardware.tici import iqos
  shortage = getattr(iqos, "NotEnoughSpace", None)
  return (shortage,) if isinstance(shortage, type) else ()


def require_room_to_copy(iqos, source: str) -> None:
  require = getattr(iqos, "require_free_space", None)
  if require is not None:
    require(iqos.tree_bytes(source), "copying the installed version")


def updates_disabled(params) -> bool:
  return bool(params.get("DisableUpdates"))


def require_updates_enabled(params, step: str) -> None:
  if updates_disabled(params):
    raise UpdatesDisabled(f"DisableUpdates is set; stopping before {step}")


TRIAL_TICK_S = 5.0
trial_watch = slot_guard.TrialWatch()
updater_tree_intact = slot_guard.remembered_failures(slot_revert.release_tree_intact)


def allow_another_pair_attempt() -> None:
  from iqpilot.system.hardware.tici import iqos
  iqos.forget_pair_attempt(cloudlog)


class WaitTimeHelper:
  def __init__(self, params=None):
    self._user_requests = queue.SimpleQueue()
    self._pending_request = UserRequest.NONE
    self._revert_requested = threading.Event()
    self._install_requested = threading.Event()
    signal.signal(signal.SIGHUP, self.update_now)
    signal.signal(signal.SIGUSR1, self.check_now)
    self._params = params
    if params is not None:
      params.remove("UpdaterManualRequest")
      threading.Thread(target=self._poll_request_param, daemon=True).start()

  def _read_request_param(self) -> None:
    try:
      req = self._params.get("UpdaterManualRequest", encoding="utf-8")
      if req:
        self._params.remove("UpdaterManualRequest")
    except Exception:
      cloudlog.exception("updater: manual request unavailable")
      return
    if req in OWNER_PAIR_REQUESTS:
      allow_another_pair_attempt()
    if req == "fetch":
      self.update_now(0, None)
    elif req == "check":
      self.check_now(0, None)
    elif req == "revert":
      self.revert_now()
    elif req == "install":
      self.install_now()

  def _poll_request_param(self) -> None:
    ticked = 0.0
    while True:
      self._read_request_param()
      if time.monotonic() - ticked >= TRIAL_TICK_S:
        ticked = time.monotonic()
        self._tick_trial_clock()
      time.sleep(1)

  def _tick_trial_clock(self) -> None:
    try:
      from iqpilot.system.hardware.tici import iqos
      if iqos.running_iqos5():
        trial_watch.tick(lambda: self._params.get("IsOnroad") is False, iqos.BOOTGUARD_STATE)
    except Exception:
      cloudlog.exception("updater: trial clock unavailable")

  def update_now(self, signum: int, frame) -> None:
    self._user_requests.put(UserRequest.FETCH)

  def check_now(self, signum: int, frame) -> None:
    self._user_requests.put(UserRequest.CHECK)

  def revert_now(self) -> None:
    self._revert_requested.set()
    self._user_requests.put(UserRequest.NONE)

  def take_revert_request(self) -> bool:
    requested = self._revert_requested.is_set()
    self._revert_requested.clear()
    return requested

  def install_now(self) -> None:
    self._install_requested.set()
    self._user_requests.put(UserRequest.NONE)

  def take_install_request(self) -> bool:
    requested = self._install_requested.is_set()
    self._install_requested.clear()
    return requested

  def take_user_request(self) -> int:
    request = self._pending_request
    self._pending_request = UserRequest.NONE
    while True:
      try:
        request = max(request, self._user_requests.get_nowait())
      except queue.Empty:
        break
    if request == UserRequest.FETCH:
      cloudlog.info("update request received, attempting to download update")
    elif request == UserRequest.CHECK:
      cloudlog.info("check request received, checking for updates")
    return request

  def sleep(self, t: float) -> None:
    try:
      self._pending_request = max(self._pending_request, self._user_requests.get(timeout=t))
    except queue.Empty:
      pass

OS_WRITER = "iq-ota"
OS_WRITE_POLL_S = 60.0


def os_write_running(proc_root: str = "/proc", self_pid: int | None = None) -> bool:
  me = os.getpid() if self_pid is None else self_pid
  try:
    entries = os.listdir(proc_root)
  except OSError:
    return False
  for entry in entries:
    if not entry.isdigit() or int(entry) == me:
      continue
    try:
      with open(os.path.join(proc_root, entry, "cmdline"), "rb") as f:
        argv = f.read().split(b"\0")
    except OSError:
      continue
    if any(os.path.basename(arg.decode(errors="replace")) == OS_WRITER for arg in argv if arg):
      return True
  return False


def hold_for_os_write(params, running=os_write_running) -> bool:
  if not running():
    return False
  cloudlog.info("updater: an OS image write is still running; reporting flashing and not staging")
  params.put("UpdaterState", OS_INSTALL_STATE)
  params.put_bool("UpdateAvailable", False)
  return True


def write_time_to_param(params, param) -> None:
  t = datetime.datetime.now(datetime.UTC).replace(tzinfo=None)
  params.put(param, t)

GIT_PROBE_TIMEOUT = 90.0
# an 80 MB build at 30 KB/s cellular takes ~45 min and a killed fetch restarts from zero; http.lowSpeed* already aborts stalls
GIT_FETCH_TIMEOUT = 6 * 3600.0


def has_git_repo(path: str) -> bool:
  return os.path.isdir(os.path.join(path, ".git"))


def display_commit_date(value: str) -> str:
  value = value.strip()
  match = re.fullmatch(r"'?\d+ (\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}) [+-]\d{4}'?", value)
  return match.group(1) if match else value.strip("'")


def cleanup_stale_overlay() -> None:
  try:
    merged = os.path.join(STAGING_ROOT, "merged")
    if STAGING_ROOT == DEFAULT_STAGING_ROOT:
      if os.path.ismount(merged) or os.path.lexists(STAGING_ROOT):
        run(["sudo", "-n", REINSTALL_CLEANUP_HELPER, "staging"])
    elif os.path.isdir(STAGING_ROOT):
      shutil.rmtree(STAGING_ROOT)
    OVERLAY_INIT.unlink(missing_ok=True)
  except Exception:
    cloudlog.exception("updater: failed to clean up stale overlay")


def clean_install_leftovers(params) -> list[str]:
  from iqpilot.system.hardware.tici import iqos
  removed: list[str] = []
  if params.get("IsOnroad") is not False or not iqos.running_iqos5():
    return removed
  try:
    with slot_guard.slot_lock(wait=False) as lock:
      if not lock.held:
        return removed
      slot_dir = Path(slot_revert.checkout_dir(iqos.get_target_slot_number()))
      # a missing slot folder means the cut fell between the two renames, so the old folder is its only copy
      if slot_dir.is_symlink() or not slot_dir.is_dir() or slot_dir.resolve() == Path(BASEDIR).resolve():
        return removed
      leftover = re.compile(re.escape(slot_dir.name) + r"\.old-[0-9]+-[0-9]+")
      with os.scandir(slot_dir.parent) as entries:
        found = sorted(entry.path for entry in entries if leftover.fullmatch(entry.name) and entry.is_dir(follow_symlinks=False))
      for path in found:
        if params.get("IsOnroad") is not False:
          break
        shutil.rmtree(path)
        removed.append(path)
        cloudlog.warning(f"updater: removed {path}, left over from an interrupted install")
  except slot_guard.SlotBusy as err:
    cloudlog.info(f"updater: install leftovers stay for now: {err}")
  except Exception:
    cloudlog.exception("updater: failed to remove install leftovers")
  return removed


def parse_release_notes(basedir: str) -> bytes:
  try:
    with open(os.path.join(basedir, "iqpilot", "docs", "CHANGELOG.md"), "rb") as f:
      r = f.read().split(b'\n\n', 1)[0]
    try:
      return bytes(parse_markdown(r.decode("utf-8")), encoding="utf-8")
    except Exception:
      return r + b"\n"
  except FileNotFoundError:
    pass
  except Exception:
    cloudlog.exception("failed to parse release notes")
  return b""


def launch_env_name(tree: str) -> str:
  if os.path.isfile(os.path.join(tree, "launch_env.sh")) or os.path.exists(os.path.join(tree, "launch_chffrplus.sh")):
    return "launch_env.sh"
  return "launch_iqpilot.sh"


def get_agnos_target_versions(launch_env_dir: str) -> tuple[str, list[str]]:
  out = run([
    "bash", "-c",
    r'unset AGNOS_VERSION AGNOS_COMPAT_VERSIONS && source "./$0" && printf "%s\n%s\n" "${AGNOS_VERSION}" "${AGNOS_COMPAT_VERSIONS}"',
    launch_env_name(launch_env_dir),
  ], launch_env_dir)
  lines = out.splitlines()
  expected_version = lines[0].strip() if len(lines) > 0 else ""
  compat_versions = [v.strip() for v in (lines[1] if len(lines) > 1 else "").split(",") if v.strip()]
  return expected_version, compat_versions


def agnos_version_allowed(current_version: str, expected_version: str, compat_versions: list[str]) -> bool:
  if current_version == expected_version or current_version.startswith(f"{expected_version}-"):
    return True

  return current_version in compat_versions

def configure_git_auth(cwd: str) -> None:
  from iqpilot.common.device_update import configure_release_git
  if configure_release_git(cwd) or _configure_broker_git_proxy(cwd):
    return
  try:
    from iqpilot.common.git_creds import configure as configure_user_creds
    configure_user_creds(cwd)
  except Exception:
    cloudlog.exception("updater: user git credentials unavailable")



def _provision_model_key_natively(key_id: str) -> bool:
  from iqpilot.system.proprietary_runtime.runtime_paths import preferred_runner_path
  env = {key: value for key, value in os.environ.items() if not key.startswith("IQ_MODEL_KEY_")}
  env["IQ_MODEL_KEY_ERROR"] = f"key_missing:{key_id}"
  command = [str(preferred_runner_path()), "--bundle", "iqpilot_hephaestusd_private", "--mode", "native-exec",
             "--entry", "iqpilot_private.konn3kt.models.iqmodelkey_native", "--daemon-name", "iqmodelkey"]
  return subprocess.run(command, cwd=os.path.join(BASEDIR, ".iqpilot-runtime-root"), env=env, check=False,
                        timeout=MODEL_KEY_TIMEOUT_S).returncode == 0


def _model_key_provisioning() -> dict:
  from iqpilot.common.device_update import forwarder_installed
  return {"provision": _provision_model_key_natively} if forwarder_installed() else {}


def _configure_broker_git_proxy(cwd: str) -> bool:
  from iqpilot.common.device_update import configure_git_proxy, forwarder_installed
  if forwarder_installed():
    return configure_git_proxy(cwd)
  try:
    from iqpilot.system.proprietary_runtime._verified_import import import_verified_module
    git_remote = import_verified_module("iqpilot_updater_private", "iqpilot_private.updater.git_remote")
  except ModuleNotFoundError:
    pass
  except ImportError as exc:
    cloudlog.warning(f"updater: sealed git_remote import failed; using the credential helper instead: {exc}")
  except RuntimeError as exc:
    message = str(exc)
    if message not in ("bundle not found: iqpilot_updater_private", "this runtime has no IQOS binding") and not message.startswith("iqkeeper "):
      raise
    cloudlog.warning(f"updater: sealed git_remote unavailable; using the credential helper instead: {message}")
  else:
    return bool(git_remote.configure(cwd))

  return configure_git_proxy(cwd)


def setup_git_options(cwd: str) -> None:


  git_cfg = [
    ("core.trustctime", "false"),
    ("core.checkStat", "minimal"),
    ("protocol.version", "2"),
    ("gc.auto", "0"),
    ("gc.autoDetach", "false"),
    ("http.lowSpeedLimit", "1000"),
    ("http.lowSpeedTime", "60"),
  ]
  for option, value in git_cfg:
    run(["git", "config", option, value], cwd)

  try:
    run(["git", "lfs", "install", "--local", "--force"], cwd)
  except subprocess.CalledProcessError:
    cloudlog.exception("updater: git lfs install failed")


def failed_start() -> tuple[str, str]:
  try:
    with open(FAILED_COMMIT_FILE) as f:
      commit = f.read().strip()
      return commit, f"{commit} {os.fstat(f.fileno()).st_mtime_ns}"
  except OSError:
    return "", ""


def rejected_commit() -> str:
  commit, failure = failed_start()
  if not commit:
    return ""
  try:
    overruled = Params().get(FAILURE_OVERRULED_PARAM) == failure
  except Exception:
    cloudlog.exception("updater: could not read the overruled failure")
    return commit
  return "" if overruled else commit


def clear_rejected_commit() -> None:
  commit, failure = failed_start()
  try:
    os.remove(FAILED_COMMIT_FILE)
  except OSError:
    if not commit:
      return
    # the folder is root's on the device, so the file stays and only this one failure is overruled
    try:
      Params().put(FAILURE_OVERRULED_PARAM, failure)
    except Exception:
      cloudlog.exception("updater: could not remember the overruled failure")


def refused_release() -> dict | None:
  try:
    with open(REFUSED_RELEASE_FILE) as f:
      record = json.load(f)
  except (OSError, ValueError):
    return None
  fields = {"commit": str, "branch": str, "head": str, "reason": str, "failures": int, "time": (int, float)}
  if not isinstance(record, dict) or not all(isinstance(record.get(key), kind) for key, kind in fields.items()):
    return None
  return record


def write_refused_release(record: dict) -> None:
  try:
    tmp = REFUSED_RELEASE_FILE + ".tmp"
    with open(tmp, "w") as f:
      json.dump(record, f)
      f.flush()
      os.fsync(f.fileno())
    os.replace(tmp, REFUSED_RELEASE_FILE)
    fsync_folder(os.path.dirname(REFUSED_RELEASE_FILE))
  except OSError:
    cloudlog.exception("updater: could not remember the refused release")


def remember_refused_release(commit: str, reason: str, branch: str, head: str | None) -> None:
  previous = refused_release()
  failures = previous["failures"] + 1 if previous and previous["commit"] == commit else 1
  write_refused_release({"commit": commit, "branch": branch, "head": head or commit, "reason": reason, "failures": failures,
                         "time": refusal_clock() if system_time_valid() else 0})


def forget_refused_release() -> None:
  try:
    os.remove(REFUSED_RELEASE_FILE)
  except OSError:
    pass


def refused_release_is_held(record: dict) -> bool:
  if record["failures"] >= REFUSED_ATTEMPTS or not system_time_valid():
    return True
  now = refusal_clock()
  if not 0 < record["time"] <= now:
    write_refused_release({**record, "time": now})
    return True
  return now - record["time"] < REFUSED_RETRY_S


def is_refused_release(commit: str) -> bool:
  record = refused_release()
  if record is None or record["commit"] != commit or not refused_release_is_held(record):
    return False
  cloudlog.warning(f"updater: {commit[:7]} failed its final check {record['failures']} time(s); not downloading it now")
  return True


def checkpoint(cwd: str) -> None:
  head = run(["git", "rev-parse", "HEAD"], cwd).strip()
  run(["git", "update-ref", "refs/iqos/checkpoint", head], cwd)
  stamp = datetime.datetime.now(datetime.UTC).strftime("%Y%m%dT%H%M%S.%fZ")
  dirty = run(["git", "stash", "create"], cwd).strip()
  if dirty:
    run(["git", "update-ref", f"refs/iqos/dirty/{stamp}", dirty, "0" * len(head)], cwd)
  cloudlog.info(f"updater: checkpoint {head[:7]}" + (f" + dirty tree {dirty[:7]}" if dirty else ""))


def cleanup_stale_prebuilt_marker(cwd: str, branch: str) -> None:
  prebuilt_path = os.path.join(cwd, "prebuilt")
  if not os.path.exists(prebuilt_path):
    return

  tracked = True
  try:
    run(["git", "ls-files", "--error-unmatch", "prebuilt"], cwd)
  except subprocess.CalledProcessError:
    tracked = False

  if not tracked and not branch.endswith("-prebuilt"):
    os.remove(prebuilt_path)
    cloudlog.info("removed stale untracked prebuilt marker on non-prebuilt branch %s", branch)


def handle_agnos_update() -> bool:
  from iqpilot.system.hardware.tici.iqos import flash_agnos_update, get_target_slot_number

  cur_version = HARDWARE.get_os_version()
  device_type = HARDWARE.get_device_type()
  is_tici_c3 = device_type in ("tici", "three")
  updated_version, compat_versions = get_agnos_target_versions(BASEDIR)

  cloudlog.info(f"AGNOS version check: current={cur_version}, target={updated_version}, compat={compat_versions}")
  if agnos_version_allowed(cur_version, updated_version, compat_versions):
    return False

  cloudlog.info(f"Beginning background installation for AGNOS {updated_version}")
  set_offroad_alert("Offroad_NeosUpdate", True)

  from iqpilot.system.hardware.tici.iqos import manifest_basename
  hardware_dir = os.path.join(BASEDIR, "iqpilot/system/hardware/tici")
  manifest_name = manifest_basename("tici" if is_tici_c3 else device_type, hardware_dir)
  manifest_path = os.path.join(hardware_dir, manifest_name)
  cloudlog.info(f"AGNOS manifest selected: device_type={device_type}, manifest={manifest_name}")
  target_slot_number = get_target_slot_number()
  flash_agnos_update(manifest_path, target_slot_number, cloudlog)
  set_offroad_alert("Offroad_NeosUpdate", False)
  return True


def flash_os4_for(commit: str) -> int | None:
  cur_version = HARDWARE.get_os_version()
  if not cur_version.startswith("IQ.OS 5"):
    return None

  def show(path: str) -> bytes:
    return subprocess.check_output(["git", "show", f"{commit}:{path}"], cwd=BASEDIR)

  with tempfile.TemporaryDirectory() as scratch:
    try:
      Path(scratch, "launch_env.sh").write_bytes(show("launch_env.sh"))
    except subprocess.CalledProcessError:
      Path(scratch, "launch_iqpilot.sh").write_bytes(show("launch_iqpilot.sh"))
    target_version, compat_versions = get_agnos_target_versions(scratch)
    if target_version.startswith("IQ.OS 5") or agnos_version_allowed(cur_version, target_version, compat_versions):
      return None

    from iqpilot.system.hardware.tici import iqos
    hardware_dir = "iqpilot/system/hardware/tici"
    manifest_name = iqos.agnos_manifest_basename(HARDWARE.get_device_type())
    for name in (manifest_name, f"{manifest_name}.sig"):
      Path(scratch, name).write_bytes(show(f"{hardware_dir}/{name}"))
    loader = iqos.our_loader(os.path.join(BASEDIR, hardware_dir, iqos.manifest_basename()))

    cloudlog.info(f"moving back to {target_version} from {cur_version}: flashing {manifest_name} before the checkout changes")
    set_offroad_alert("Offroad_NeosUpdate", True)
    target_slot_number = iqos.get_target_slot_number()
    iqos.flash_os4_update(os.path.join(scratch, manifest_name), loader, target_slot_number, cloudlog)
    export_wifi_to_agnos()
    set_offroad_alert("Offroad_NeosUpdate", False)
    return target_slot_number


def export_wifi_to_agnos() -> None:
  try:
    out = run(["sudo", "-n", WIFI_EXPORT_HELPER], timeout=60)
    cloudlog.info(f"updater: {out.strip()}")
  except (OSError, subprocess.SubprocessError):
    cloudlog.exception("updater: networks added on IQ.OS 5 were not exported for IQ.OS 4")


OS_INSTALL_STATE = "installing OS..."


@contextmanager
def os_install_hold(params):
  params.put("UpdaterState", OS_INSTALL_STATE)
  params.put_bool("UpdateAvailable", False)
  with update_busy.held():
    yield


def clean_untracked_artifacts(directory: str) -> None:
  run(["git", "clean", "-ffdq", "--", "artifacts"], directory)


def staged_bundle_problems(directory: str) -> list[str]:
  from iqpilot._proprietary_loader import bundle_integrity_flags
  from iqpilot.system.proprietary_runtime.prune_bundles import bundle_dirs
  return [f"{bundle.name}: {flag}" for bundle in bundle_dirs(Path(directory)) for flag in bundle_integrity_flags(bundle)]


INSTALL_CHECK = "/usr/libexec/iqos/iq-install-check"
SIGNED_RECORD = "signed-record"
INSTALL_UNDECIDED = 75
STAGED_VERIFY_TIMEOUT_S = 60
MODEL_KEY_TIMEOUT_S = 120
UNCHECKED_DIRS = ("artifacts", ".iqpilot/bundles")


def loadable(path: Path) -> bool:
  return path.suffix in (".py", ".so", ".sh") or (not path.is_symlink() and os.access(path, os.X_OK))


def staged_record_problems(directory: str) -> list[str]:
  if installed_release(directory) is None:
    return []
  from iqpilot.system.updated import release_artifact as ra
  from iqpilot.system.updated import release_client as rc
  root = Path(directory)
  try:
    release = ra.read_installed_release(root, rc.load_verify_keys())
  except Exception as err:
    return [f"its release record cannot be verified: {err}"]
  extra = [name for name in ra.find_extra_files(root, release)
           if loadable(root / name) and "__pycache__" not in name and not name.startswith(tuple(f"{d}/" for d in UNCHECKED_DIRS))]
  return ra.verify_tree(root, release) + [f"not in the signed record: {name}" for name in extra]


def running_image_accepts_signed_record() -> bool:
  try:
    return run([INSTALL_CHECK, "--supports", SIGNED_RECORD]).strip() == SIGNED_RECORD
  except (OSError, subprocess.CalledProcessError):
    return False


def target_os_accepts_signed_record(manifest: str) -> bool:
  from iqpilot.system.hardware.tici import iqos
  iqos.verify_manifest_signature(manifest)
  with open(manifest) as f:
    entries = iqos.select_for_board(json.load(f))
  abilities = [entry.get("abilities") for entry in entries if entry.get("name") == "system"]
  return bool(abilities) and all(isinstance(given, list) and SIGNED_RECORD in given for given in abilities)


def take_over_slot(folder: Path, slot: int) -> None:
  from iqpilot.system.hardware.tici import iqos
  from iqpilot.system.updated import release_artifact as ra
  if not ra.writing_mark(folder).exists():
    return
  cloudlog.warning(f"void update: {folder} was left half written; emptying it and writing it completely new")
  iqos.set_unbootable(slot)
  if folder.is_dir():
    for entry in folder.iterdir():
      if entry.is_dir() and not entry.is_symlink():
        shutil.rmtree(entry)
      else:
        entry.unlink()
    fsync_folder(str(folder))


def finish_slot_write(folder: Path) -> None:
  from iqpilot.system.updated import release_artifact as ra
  os.sync()
  ra.clear_writing(folder)


def require_slot_accepted(directory: str) -> None:
  problems = staged_record_problems(directory)
  if problems:
    raise RuntimeError(f"staged checkout {directory} differs from its signed release: {'; '.join(problems[:8])}")
  if not has_git_repo(directory) and os.path.isdir(directory) and not running_image_accepts_signed_record():
    raise RuntimeError(f"this IQ.OS does not start a version without git; {directory} stays unused")
  if not os.path.exists(INSTALL_CHECK) or not os.path.isdir(directory):
    return
  try:
    run(["env", f"IQ_VERIFY_TIMEOUT={STAGED_VERIFY_TIMEOUT_S}", INSTALL_CHECK, directory])
  except subprocess.CalledProcessError as err:
    if err.returncode < 0:
      raise
    if err.returncode == INSTALL_UNDECIDED:
      raise UpdateRefused(f"staged checkout {directory} could not be checked ({(err.output or '').strip()}); not switching to it, it is tried again later") from err
    raise RuntimeError(f"staged checkout {directory} would not be started: {(err.output or '').strip()}") from err


def automatic_update_held() -> str | None:
  from iqpilot.system.hardware.tici import iqos
  if not iqos.running_iqos5():
    return None
  root = iqos.running_root()
  state = iqos.BOOTGUARD_STATE
  suffix = iqos.slot_number_to_suffix(iqos.get_target_slot_number())
  reason = slot_guard.unproven_reason(root, suffix, state, updater_tree_intact)
  trial_watch.held = reason is not None and not slot_guard.wait_is_over(root, state, True, flasher=False)
  return reason if trial_watch.held else None


def _key_file(path: str) -> bool | None:
  try:
    return stat.S_ISREG(os.lstat(path).st_mode)
  except FileNotFoundError:
    return False
  except OSError:
    return None


def identity_key_only_in_data() -> bool:
  if any(_key_file(os.path.join(FACTORY_KEY_DIR, name)) is not False for name in IDENTITY_KEY_NAMES):
    return False
  return any(_key_file(os.path.join(DATA_KEY_DIR, name)) for name in IDENTITY_KEY_NAMES)


def data_only_key_accepted() -> bool:
  try:
    with open(KEY_STATUS_PATH) as status:
      return status.readline().strip() == "data-only"
  except (OSError, UnicodeError):
    return False


def target_supports_data_only_key(checkout: str) -> bool:
  from iqpilot.system.hardware.tici import iqos
  return DATA_ONLY_KEY_CAPABILITY in iqos.signed_system_capabilities(str(iqos.pair_manifest(Path(checkout))))


def running_system_drives() -> bool:
  from iqpilot.system.hardware.tici import iqos
  from iqpilot.talos.iqmodeld import shipped_models
  try:
    if iqos.pair_repair_wanted(Path(BASEDIR)):
      return False
    return not shipped_models.lacks_a_driving_key(BASEDIR)
  except shipped_models.VersionUnusable as err:
    cloudlog.error(f"updater: the running version cannot drive: {err}")
    return False
  except Exception:
    cloudlog.exception("updater: could not check the running model keys")
    return True


def bundle_key_ready() -> bool:
  try:
    return Path(BUNDLE_KEY_STATE_FILE).read_text().strip() == "ready"
  except FileNotFoundError:
    return True
  except (OSError, ValueError):
    return False


def definitely_unpaired(params) -> bool:
  try:
    dongle_id = (params.get("DongleId") or "").strip()
    return bool(dongle_id) and params.get("Konn3ktPairState") == f"-1 {dongle_id}"
  except Exception:
    cloudlog.exception("updater: could not read the pairing state")
    return False


def _clock_since_boot() -> tuple[str, float]:
  try:
    boot = Path(BOOT_ID_FILE).read_text().strip()
  except OSError:
    boot = ""
  return boot, time.clock_gettime(getattr(time, "CLOCK_BOOTTIME", time.CLOCK_MONOTONIC))


def bundle_key_wait_expired(commit: str) -> bool:
  stamp = Path(BUNDLE_KEY_WAIT_FILE)
  boot, now = _clock_since_boot()
  try:
    waiting = json.loads(stamp.read_text())
    if waiting["commit"] != commit:
      raise ValueError("another update")
    waited = float(waiting["waited"]) + max(0.0, now - float(waiting["at"]) if waiting["boot"] == boot else now)
  except (OSError, ValueError, KeyError, TypeError):
    waited = 0.0
  stamp.write_text(json.dumps({"commit": commit, "waited": waited, "boot": boot, "at": now}))
  return waited >= BUNDLE_KEY_WAIT_LIMIT_S


def release_discarded_slot(updater) -> None:
  if not getattr(updater, "void_slot_staged", False) or getattr(updater, "void_slot_armed", False):
    slot_guard.release_update()


def loaded_commit(updater, branch: str) -> str | None:
  head = updater.branches.get(branch)
  release = getattr(updater, "release_head", None)
  return release[1] if head is not None and release is not None and release[0] == branch else head


def failed_start_offered(updater) -> bool:
  commit = loaded_commit(updater, updater.target_branch)
  return bool(commit) and commit == rejected_commit() and commit != getattr(updater, "running_commit", "") and not armed_with(updater, commit)


def armed_with(updater, commit: str) -> bool:
  return getattr(updater, "void_slot_armed", False) and commit == getattr(updater, "void_slot_commit", "")


class Updater:
  key_wait: str | None = None
  space_wait: str | None = None
  revert_refusal: str = ""
  logged_went_back = ""
  busy_cycles = 0
  release_head: tuple[str, str] | None = None
  index_missing = False

  def __init__(self):
    self.params = Params()
    self.branches = defaultdict(lambda: None)
    self._has_internet: bool = False
    self.download_complete = False
    self.server_unreachable = False
    self.os_flashed: bool = False
    self.void_slot_staged: bool = False
    self.void_slot_armed: bool = False
    self.void_slot_commit: str = ""

    runtime = self.params.get("UpdaterRuntimeState") or {}
    if isinstance(runtime, dict) and runtime.get("commit"):
      self.void_slot_staged = runtime.get("void_slot_staged", False)
      self.void_slot_armed = runtime.get("void_slot_armed", self.void_slot_staged)
      self.void_slot_commit = runtime.get("void_slot_commit", "")
      self.running_commit = runtime["commit"]
      self.running_branch = runtime["branch"]
      self.running_description = runtime["description"]
      return

    try:
      self.running_commit = self.get_commit_hash(BASEDIR)
      self.running_branch = self.get_branch(BASEDIR)
      self.running_description = self.get_description(BASEDIR)
    except Exception:
      cloudlog.exception("updater: failed to capture running version")
      self.running_commit = ""
      self.running_branch = ""
      self.running_description = ""

  @property
  def git_mode(self) -> bool:
    return has_git_repo(BASEDIR)

  @property
  def has_internet(self) -> bool:
    return self._has_internet

  @property
  def install_mode(self) -> str:
    mode = self.params.get("UpdaterInstallMode")
    if mode not in (UpdateInstallMode.DOWNLOAD_ONLY, UpdateInstallMode.DOWNLOAD_AND_INSTALL):
      return UpdateInstallMode.DOWNLOAD_AND_INSTALL
    return mode

  @property
  def target_branch(self) -> str:
    return self._resolve_target_branch(self.params.get("UpdaterTargetBranch"))

  def _resolve_target_branch(self, b: str | None) -> str:
    if b is None:
      b = self.get_branch(BASEDIR)
    if b in RETIRED_BRANCHES:
      return DEFAULT_2_0_BRANCH
    b = IQ_BRANCH_MIGRATIONS.get((HARDWARE.get_device_type(), b), b)
    return b

  def ensure_target_branch(self) -> None:
    stored = self.params.get("UpdaterTargetBranch")
    resolved = self._resolve_target_branch(stored)
    if stored != resolved:
      self.params.put("UpdaterTargetBranch", resolved)

  @property
  def update_ready(self) -> bool:
    from iqpilot.system.hardware.tici.iqos import running_iqos5
    if running_iqos5():
      return self.void_slot_staged
    if not self.git_mode:
      return False
    on_disk_commit = self.get_commit_hash(BASEDIR)
    on_disk_branch = self.get_branch(BASEDIR)
    return (on_disk_commit != self.running_commit) or (on_disk_branch != self.running_branch)

  @property
  def update_available(self) -> bool:
    if not self.branches or not (self.git_mode or self.gitless_release):
      return False
    target = self.target_branch
    target_commit = loaded_commit(self, target)
    if target_commit is None or self.target_rejected:
      return False
    from iqpilot.system.hardware.tici import iqos
    if self.void_slot_staged and self.void_slot_commit == target_commit:
      from iqpilot.system.updated.slot_revert import checkout_dir
      if iqos.running_iqos5() and self.get_branch(checkout_dir(iqos.get_target_slot_number())) == target:
        return False
    if self.get_commit_hash(BASEDIR) != target_commit or self.get_branch(BASEDIR) != target:
      return True
    # An older in-place branch switch can leave the right checkout on the wrong OS.
    if not iqos.running_iqos5() or IQOS_UPDATE.exists():
      return False
    return self.running_os_needs_repair()

  def running_os_needs_repair(self) -> bool:
    from iqpilot.system.hardware.tici import iqos
    if iqos.pair_repair_wanted(Path(BASEDIR)):
      return True
    pin = iqos.checkout_agnos(Path(BASEDIR))
    return bool(pin and pin[0] and not iqos.agnos_version_allowed(HARDWARE.get_os_version(), *pin))

  @property
  def target_rejected(self) -> bool:
    target_commit = loaded_commit(self, self.target_branch)
    rejected = rejected_commit()
    if bool(rejected) and target_commit == rejected and not armed_with(self, rejected):
      return True
    reverted_from = self.params.get("UpdaterRevertedFrom")
    return bool(reverted_from) and target_commit == reverted_from

  def slot_facts(self):
    from iqpilot.system.hardware.tici import iqos
    from iqpilot.system.updated import slot_revert
    iqos5 = iqos.running_iqos5()
    if not iqos5:
      return slot_revert.RevertFacts(False, 0, False, "", "", False)
    active = 1 - iqos.get_target_slot_number()

    def os_matches(slot: int) -> bool:
      return iqos.manifest_signature_valid(slot_revert.os_manifest_path(slot))

    return slot_revert.gather_facts(active, iqos5, self.void_slot_staged, os_matches)

  def forget_revert_refusal(self) -> None:
    if self.revert_refusal:
      self.revert_refusal = ""
      self.publish_slot_info()

  def publish_slot_info(self) -> None:
    from iqpilot.system.updated import slot_revert
    try:
      slot_revert.publish_slot_info(self.params, self.slot_facts(), refusal=self.revert_refusal)
    except Exception:
      cloudlog.exception("updater: slot info unavailable")

  def revert_to_previous_slot(self) -> bool:
    from iqpilot.system.hardware.tici import iqos
    from iqpilot.system.updated import slot_revert

    reverted_before = []

    def note_reverted_from() -> None:
      reverted_before.append(self.params.get("UpdaterRevertedFrom"))
      self.params.put("UpdaterRevertedFrom", self.running_commit)

    def switch(slot: int) -> None:
      try:
        iqos.switch_slot(slot, cloudlog)
      except BaseException:
        if reverted_before[-1] is None:
          self.params.remove("UpdaterRevertedFrom")
        else:
          self.params.put("UpdaterRevertedFrom", reverted_before[-1])
        raise

    def refused(reason: str) -> None:
      self.revert_refusal = reason

    self.revert_refusal = ""

    return slot_revert.revert_to_previous_slot(
      self.slot_facts,
      lambda: self.params.get("IsOnroad") is not False,
      lambda: (self.params.get("UpdaterState") or "idle") != "idle",
      switch,
      lambda: self.params.put_bool("DoReboot", True),
      note_reverted_from,
      cloudlog.info,
      tree_intact=lambda slot, commit: slot_revert.target_tree_intact(slot, commit),
      refused=refused,
      checking=lambda facts: slot_revert.publish_slot_info(self.params, facts, checking=True),
    )

  def get_branch(self, path: str) -> str:
    identity = read_release_identity(path)
    if identity is not None:
      return identity.get("branch", "")
    if not has_git_repo(path):
      try:
        metadata = get_build_metadata(path)
        return "" if metadata.unverified else metadata.channel
      except Exception:
        return ""
    return run(["git", "rev-parse", "--abbrev-ref", "HEAD"], path).rstrip()

  def get_commit_hash(self, path: str = BASEDIR) -> str:
    identity = read_release_identity(path)
    if identity is not None:
      return identity["commit"]
    if not has_git_repo(path):
      try:
        return get_build_metadata(path).openpilot.git_commit
      except Exception:
        return ""
    return run(["git", "rev-parse", "HEAD"], path).rstrip()

  def get_description(self, basedir: str) -> str:
    if not os.path.exists(basedir):
      return ""

    try:
      if has_git_repo(basedir) and installed_release(basedir) is None:
        with open(os.path.join(basedir, "iqpilot", "common", "version.h")) as version_file:
          version = version_file.read().split('"')[1]
        branch = run(["git", "rev-parse", "--abbrev-ref", "HEAD"], basedir).rstrip()
        commit = run(["git", "rev-parse", "HEAD"], basedir).rstrip()[:7]
        commit_date = display_commit_date(run(["git", "show", "--no-patch", "--format='%ct %ci'", "HEAD"], basedir))
      else:
        metadata = get_build_metadata(basedir)
        branch = metadata.channel
        marker = "source-" if metadata.openpilot.git_commit.startswith("source-") else ""
        commit = marker + metadata.openpilot.git_commit.removeprefix(marker)[:7]
        version = metadata.openpilot.version
        commit_date = display_commit_date(metadata.openpilot.git_commit_date)
      return f"{version} / {branch} / {commit} / {commit_date}"
    except Exception:
      cloudlog.exception("updater.get_description")
      return ""

  def current_refusal(self) -> str | None:
    record = refused_release()
    if record is None:
      return None
    head = self.branches.get(self.target_branch)
    if self.target_branch != record["branch"] or (head and head != record["head"]):
      forget_refused_release()
      return None
    again = ("is tried once more after 6 hours" if record["failures"] < REFUSED_ATTEMPTS
             else "is not downloaded again until a newer one is published")
    return f"update {record['commit'][:7]} failed its final check and {again}, or when you download it: {record['reason']}"

  def skipped_update_error(self) -> str | None:
    target_commit = loaded_commit(self, self.target_branch)
    if target_commit == rejected_commit():
      if target_commit == getattr(self, "running_commit", ""):
        return None
      return (f"update {target_commit[:7]} did not boot after {BOOTGUARD_ATTEMPTS} attempts and was rolled back; " +
              "it stays skipped until a newer commit is published (download again to retry it)")
    if target_commit != self.logged_went_back:
      cloudlog.info(f"updater: went back from update {target_commit[:7]}; it stays skipped until a newer version is published or it is requested again")
      self.logged_went_back = target_commit
    return None

  def set_params(self, update_success: bool, failed_count: int, exception: str | None) -> None:
    release_discarded_slot(self)
    self.params.put("UpdateFailedCount", failed_count)
    self.ensure_target_branch()

    self.params.put_bool("UpdaterFetchAvailable", self.update_available or failed_start_offered(self))
    if len(self.branches):
      offered = list(self.branches.keys())
      if self.gitless_release and self.running_branch and self.running_branch not in offered:
        offered.append(self.running_branch)
      if not os.path.isfile(SUPERUSER_MARK):
        offered = [b for b in offered if b in NORMAL_CHANNEL_BRANCHES or b == self.target_branch]
      self.params.put("UpdaterAvailableBranches", ','.join(offered))

    last_uptime_onroad = self.params.get("UptimeOnroad", return_default=True)
    last_route_count = self.params.get("RouteCount", return_default=True)
    if update_success:
      self.params.put("LastUpdateTime", datetime.datetime.now(datetime.UTC).replace(tzinfo=None))
      self.params.put("LastUpdateUptimeOnroad", last_uptime_onroad)
      self.params.put("LastUpdateRouteCount", last_route_count)

    if exception is None and self.target_rejected:
      exception = self.skipped_update_error()
    refusal = self.current_refusal()
    if exception is None:
      exception = refusal
    space_wait = vars(self).get("space_wait")
    if exception is None:
      exception = self.key_wait or space_wait
    if exception is None:
      self.params.remove("LastUpdateException")
    else:
      self.params.put("LastUpdateException", exception)

    self.params.put("UpdaterCurrentDescription", self.running_description)
    self.params.put("UpdaterCurrentReleaseNotes", parse_release_notes(BASEDIR))
    self.params.put("UpdaterNewDescription", self.get_description(BASEDIR))
    self.params.put("UpdaterNewReleaseNotes", parse_release_notes(BASEDIR))
    self.params.put_bool("UpdateAvailable", self.update_ready)

    told_going_back = vars(self).get("told_going_back")
    for alert in ("Offroad_UpdateFailed", "Offroad_ConnectivityNeeded", "Offroad_ConnectivityNeededPrompt"):
      if alert != "Offroad_UpdateFailed" or not told_going_back:
        set_offroad_alert(alert, False)

    build_metadata = get_build_metadata()
    if self.way_out is not None and self.way_out[0] == self.target_branch:
      set_offroad_alert("Offroad_UpdateFailed", True, extra_text=self.way_out[1])
    elif failed_count > 15 and exception is not None and self.has_internet:
      if build_metadata.tested_channel:
        extra_text = "Ensure the software is correctly installed. Uninstall and re-install if this error persists."
      else:
        extra_text = exception
      set_offroad_alert("Offroad_UpdateFailed", True, extra_text=extra_text)
    elif (waiting := self.key_wait or space_wait) is not None:
      set_offroad_alert("Offroad_UpdateFailed", True, extra_text=waiting)
    elif AGNOS:
      from iqpilot.system.hardware.tici.iqos import deferred_switch_alert
      if (deferred := deferred_switch_alert()) is not None:
        set_offroad_alert("Offroad_UpdateFailed", True, extra_text=deferred)

  def release_index_commit(self, branch: str) -> str:
    from iqpilot.system.updated import release_client as rc
    index = rc.fetch_index(rc.http_fetch, rc.release_base_url(), rc.release_channel(branch), rc.load_verify_keys())
    if index.get("branch") not in (None, branch):
      raise rc.ArtifactUnavailable("release index does not match the target branch")
    return index["commit"]

  def find_release_head(self, branch: str) -> tuple[str, str] | None:
    from iqpilot.system.hardware.tici import iqos
    if not (self.release_artifact_enabled and iqos.running_iqos5()):
      return None
    try:
      return branch, self.release_index_commit(branch)
    except Exception as err:
      cloudlog.warning(f"updater: release index unavailable ({err}); comparing with the branch tip")
      return None

  def check_for_update(self) -> None:
    cloudlog.info("checking for updates")
    self.release_head = None

    if not self.git_mode:
      self._has_internet = False
      self.branches = defaultdict(lambda: None)
      if self.gitless_release:
        branch = self.target_branch
        self.branches[branch] = self.release_index_commit(branch)
        self._has_internet = True
      return

    excluded_branches = ('release2', 'release2-staging', 'versions')

    setup_git_options(BASEDIR)
    remove_legacy_source_remotes(BASEDIR)

    try:
      run_remote(["git", "ls-remote", "origin", "HEAD"], BASEDIR, self.target_branch, configure_git_auth, timeout=GIT_PROBE_TIMEOUT)
      self._has_internet = True
    except PreviewAccessError as e:
      cloudlog.error(f"updater: {e}")
      self.params.put("LastUpdateException", str(e))
      self._has_internet = False
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
      self._has_internet = False
      self.server_unreachable = True

    if not self._has_internet:
      cloudlog.info("updater: remote unreachable; skipping branch check")
      self.branches = defaultdict(lambda: None)
      return

    try:
      output = run_remote(["git", "ls-remote", "--heads"], BASEDIR, self.target_branch, configure_git_auth, timeout=GIT_PROBE_TIMEOUT)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as e:
      cloudlog.exception("updater: ls-remote --heads failed")
      self._has_internet = False
      self.server_unreachable = not isinstance(e, PreviewAccessError)
      self.branches = defaultdict(lambda: None)
      return

    self.branches = defaultdict(lambda: None)
    for line in output.split('\n'):
      ls_remotes_re = r'(?P<commit_sha>\b[0-9a-f]{5,40}\b)(\s+)(refs\/heads\/)(?P<branch_name>.*$)'
      x = re.fullmatch(ls_remotes_re, line.strip())
      if x is not None and x.group('branch_name') not in excluded_branches:
        self.branches[x.group('branch_name')] = x.group('commit_sha')
    if self.branches:
      retarget_missing_public_branch(BASEDIR, self.target_branch, self.branches)

    cur_branch = self.get_branch(BASEDIR)
    cur_commit = self.get_commit_hash(BASEDIR)
    new_branch = self.target_branch
    new_commit = self.branches.get(new_branch)
    if new_commit is not None and (cur_branch, cur_commit) != (new_branch, new_commit):
      self.release_head = self.find_release_head(new_branch)
      new_commit = loaded_commit(self, new_branch)
    if (cur_branch, cur_commit) != (new_branch, new_commit):
      cloudlog.info(f"update available, {cur_branch} ({str(cur_commit)[:7]}) -> {new_branch} ({str(new_commit)[:7]})")
    else:
      cloudlog.info(f"checkout at branch tip on {cur_branch} ({str(cur_commit)[:7]})")

  def hold_inactive_slot(self, inactive: int) -> None:
    from iqpilot.system.hardware.tici import iqos
    if slot_guard.hold_update():
      iqos.refuse_activated_slot(inactive)

  def _apply_void_slot_update(self, branch: str, fetched_commit: str, target: str | None = None, *, inactive: int | None = None) -> None:
    from iqpilot.system.hardware.tici import iqos
    from iqpilot.system.updated.slot_revert import checkout_dir

    if inactive is None:
      inactive = staging_slot(self.params)
    active = 1 - inactive
    active_dir = checkout_dir(active)
    inactive_dir = checkout_dir(inactive)
    cloudlog.info(f"void update: active slot {active} ({active_dir}), staging slot {inactive} ({inactive_dir})")
    self.hold_inactive_slot(inactive)
    from iqpilot.system.updated import release_artifact as ra
    require_slot_idle(self.params)
    take_over_slot(Path(inactive_dir), inactive)

    if not has_git_repo(inactive_dir):
      require_slot_idle(self.params)
      iqos.set_unbootable(inactive)
      ra.mark_writing(Path(inactive_dir))
      cloudlog.info(f"void update: creating {inactive_dir} from {active_dir}")
      try:
        os.makedirs(inactive_dir, exist_ok=True)
        fsync_folder(inactive_dir)
        fsync_folder(os.path.dirname(inactive_dir))
      except OSError as err:
        cloudlog.error(f"void update: cannot create staging slot dir {inactive_dir} ({err.strerror}); IQ.OS creates it at boot")
        raise
      active_branch = self.get_branch(active_dir)
      if active_branch:
        compact_checkout(active_dir, active_branch, keep_branches=(self.target_branch,))
      require_room_to_copy(iqos, active_dir)
      run(["find", active_dir + "/", "-mindepth", "1", "-maxdepth", "1", "!", "-name", ".iqpilot-release.*",
           "-exec", "cp", "-a", "{}", inactive_dir + "/", ";"])
    require_slot_idle(self.params)
    setup_git_options(inactive_dir)
    run(["git", "config", "--replace-all", "remote.origin.fetch", "+refs/heads/*:refs/remotes/origin/*"], inactive_dir)
    staged_branch = branch
    try:
      run(["git", "fetch", "--no-tags", active_dir, fetched_commit], inactive_dir)
      run(["git", "update-ref", f"refs/remotes/origin/{branch}", fetched_commit], inactive_dir)
    except subprocess.CalledProcessError:
      cloudlog.exception("void update: could not copy the update from the active slot; downloading it again")
      with data_usage.track_git_download("iqpilot_update", inactive_dir):
        staged_branch = fetch_remote(inactive_dir, self.target_branch, configure_git_auth, timeout=GIT_FETCH_TIMEOUT)
    staged_commit = run(["git", "rev-parse", "FETCH_HEAD"], inactive_dir).strip()
    if target is not None and self.target_branch != target:
      staged_branch = self.target_branch
    if (staged_branch, staged_commit) != (branch, fetched_commit):
      raise RuntimeError(f"update target changed while staging: {branch}@{fetched_commit[:10]} -> {staged_branch}@{staged_commit[:10]}")
    require_slot_idle(self.params)
    require_updates_enabled(self.params, "writing the inactive slot's checkout")
    iqos.set_unbootable(inactive)
    ra.mark_writing(Path(inactive_dir))
    clear_release_marker(inactive_dir)
    for cmd in (["git", "checkout", "--force", "-B", branch, fetched_commit],
                ["git", "branch", "--set-upstream-to", f"origin/{branch}"],
                ["git", "reset", "--hard", fetched_commit]):
      run(cmd, inactive_dir)
    require_slot_idle(self.params)
    clean_untracked_artifacts(inactive_dir)
    try:
      with data_usage.track_git_download("iqpilot_update", inactive_dir):
        run(["git", "lfs", "pull"], inactive_dir)
    except subprocess.CalledProcessError:
      cloudlog.exception("void update: git lfs pull failed")
    require_slot_idle(self.params)
    cleanup_stale_prebuilt_marker(inactive_dir, branch)
    compact_checkout(inactive_dir, branch)
    require_updates_enabled(self.params, "staging the OS for the inactive slot")
    self._switch_void_slot(inactive, active, inactive_dir, active_dir, staged_commit)

  def _switch_void_slot(self, inactive: int, active: int, inactive_dir: str, active_dir: str, staged_commit: str) -> None:
    self.void_slot_armed = False
    self.void_slot_commit = ""
    try:
      problems = staged_bundle_problems(inactive_dir)
      if problems:
        raise RuntimeError(f"staged checkout {inactive_dir} fails its private bundle check: {'; '.join(problems[:8])}")
      require_slot_accepted(inactive_dir)
    except RuntimeError as err:
      remember_refused_release(staged_commit, str(err), self.target_branch, self.branches.get(self.target_branch))
      raise
    forget_refused_release()

    if available_bytes(inactive_dir) < SLOT_STEPS_MIN_FREE:
      shutil.rmtree(inactive_dir + ".release", ignore_errors=True)

    from iqpilot.talos.iqmodeld import shipped_models
    require_slot_idle(self.params)
    shipped_models.stage_for_checkout(inactive_dir)
    shipped_models.collect_garbage([active_dir, inactive_dir])
    missing_keys = shipped_models.provision_keys_for_checkout(inactive_dir, **_model_key_provisioning())
    if missing_keys:
      cloudlog.error(f"void update: model keys for the staged slot are not installed; the first boot fetches them online: {'; '.join(missing_keys)}")

    manifest = os.path.join(inactive_dir, "iqpilot", "system", "hardware", "tici", "iqos.json")
    from iqpilot.system.hardware.tici import iqos
    if (half := iqos.manifest_pair_problem(manifest, Path(inactive_dir))) is not None:
      remember_refused_release(staged_commit, half, self.target_branch, self.branches.get(self.target_branch))
      raise UpdateRefused(f"{half}; the running slot is unchanged")
    try:
      self._stage_void_os(manifest, inactive, active, inactive_dir)
    except os_step_refusals() as err:
      raise OSUpdateRefused(f"the IQ.OS for slot {inactive} could not be installed: {err}; the running slot is unchanged", err) from err

    finish_slot_write(Path(inactive_dir))
    shutil.rmtree(inactive_dir + ".release", ignore_errors=True)
    self.void_slot_commit = staged_commit
    if self.install_mode == UpdateInstallMode.DOWNLOAD_ONLY:
      cloudlog.info(f"void update: slot {inactive} staged; download only keeps slot {active} as the boot slot until install")
      return
    if self._waits_for_keys(inactive_dir, staged_commit):
      return
    with os_install_hold(self.params):
      self._arm_void_slot(manifest, inactive)

  def _waits_for_keys(self, inactive_dir: str, commit: str) -> bool:
    from iqpilot.talos.iqmodeld import shipped_models
    self.key_wait = None
    if identity_key_only_in_data() and running_system_drives():
      if not data_only_key_accepted():
        return self._hold("identity_key_not_in_factory", IDENTITY_KEY_HELD, commit, "")
      if not target_supports_data_only_key(inactive_dir):
        return self._hold("identity_key_target_unsupported", IDENTITY_KEY_AWAITS_SUPPORT, commit, "")
    try:
      missing = shipped_models.missing_driving_keys(inactive_dir)
    except shipped_models.VersionUnusable as err:
      return self._hold("version_unusable", VERSION_UNUSABLE, commit, str(err))
    except Exception as err:
      cloudlog.exception("updater: could not check the new version's model keys")
      missing = [(str(err), "unknown")]
    if (not missing and bundle_key_ready()) or not running_system_drives():
      return False
    if missing:
      states = {state for _, state in missing}
      state = next(name for name in MODEL_KEY_TEXTS if name in states)
      return self._hold(f"model_key_{state}", MODEL_KEY_TEXTS[state], commit, "; ".join(detail for detail, _ in missing))
    if definitely_unpaired(self.params):
      cloudlog.warning("updater: this device is not paired, so it cannot get the bundle key; switching without it")
      return False
    if bundle_key_wait_expired(commit):
      cloudlog.error("updater: the bundle key did not arrive within 24 hours; switching without it")
      return False
    return self._hold("bundle_key", BUNDLE_KEY_WAITING, commit, "")

  def _hold(self, reason: str, text: str, commit: str, detail: str) -> bool:
    self.key_wait = text
    cloudlog.event("update_waiting", reason=reason, commit=commit, detail=detail, error=True)
    return True

  def _stage_void_os(self, manifest: str, inactive: int, active: int, inactive_dir: str) -> None:
    from iqpilot.system.hardware.tici import iqos

    target_version, compat = get_agnos_target_versions(inactive_dir)
    running_version = HARDWARE.get_os_version()
    inactive_matches = iqos.verify_agnos_update(manifest, inactive)
    os_image_available = not agnos_version_allowed(running_version, target_version, compat)
    if not os_image_available and not inactive_matches and not iqos.verify_agnos_update(manifest, active):
      cloudlog.info(f"void update: the running OS is {running_version} but its partitions differ from the target image; flashing it")
      os_image_available = True
    os_changes = not inactive_matches and (os_image_available or target_version != running_version)
    if os_changes and os.path.isdir(inactive_dir) and not has_git_repo(inactive_dir) and not target_os_accepts_signed_record(manifest):
      raise RuntimeError(f"IQ.OS {target_version} does not say it starts a version without git; {inactive_dir} stays unused")
    require_slot_idle(self.params)
    require_updates_enabled(self.params, "writing the inactive slot's OS")
    with os_install_hold(self.params):
      if os_changes:
        cloudlog.info(f"void update: flashing OS {target_version} to slot {inactive}")
        iqos.flash_agnos_update(manifest, inactive, cloudlog, standalone=True)
      elif not inactive_matches:
        cloudlog.info(f"void update: cloning the running OS to slot {inactive}")
        with open(manifest) as f:
          update = json.load(f)
        partitions = iqos.writable_update(iqos.select_for_board(update), inactive, cloudlog)
        iqos.refuse_live_firmware_writes(partitions, inactive)
        from iqpilot.system.updated import slot_guard
        with slot_guard.slot_lock() as lock, maintenance_hold(OS_UPDATE_HOLD_S):
          if lock.contended:
            iqos.refuse_activated_slot(inactive)
          iqos.set_unbootable(inactive)
          for partition in partitions:
            if iqos.verify_partition(inactive, partition, force_full_check=True):
              continue
            require_slot_idle(self.params)
            if not iqos.copy_partition_between_slots(partition, active, inactive):
              raise RuntimeError(f"void update: could not clone {partition['name']} to slot {inactive}")

  def _arm_void_slot(self, manifest: str, inactive: int) -> None:
    from iqpilot.system.hardware.tici import iqos

    require_updates_enabled(self.params, "arming the inactive slot")
    require_slot_idle(self.params)
    cloudlog.info(f"void update: switching to slot {inactive}")
    # removed before the switch, so a power cut in between leaves the failed version rejected
    if failed_start()[0]:
      self.params.remove(FAILURE_OVERRULED_PARAM)
    try:
      iqos.swap(manifest, inactive, cloudlog)
    except getattr(iqos, "SwitchUnconfirmed", ()) as err:
      raise UpdateRefused(f"switch to slot {inactive} not confirmed: {err}; the next reboot may start either slot") from err
    except os_step_refusals() as err:
      raise OSUpdateRefused(f"slot {inactive} could not be armed: {err}; the device keeps booting the running slot", err) from err
    iqos.note_pair_attempt(manifest, cloudlog)
    self.os_flashed = True
    self.void_slot_armed = True
    slot_guard.release_update()

  @property
  def staged_slot_note(self) -> str:
    if self.void_slot_armed:
      return "update armed in the inactive slot; reboot to finish"
    return "update staged in the inactive slot; download only, install to finish"

  @update_busy.staging()
  def arm_staged_slot(self) -> None:
    if not self.void_slot_staged or self.void_slot_armed:
      return
    self.space_wait = None
    from iqpilot.system.updated.slot_revert import checkout_dir

    require_updates_enabled(self.params, "arming the inactive slot")
    inactive = staging_slot(self.params)
    self.hold_inactive_slot(inactive)
    inactive_dir = checkout_dir(inactive)
    on_slot = self.get_commit_hash(inactive_dir)
    if not self.void_slot_commit or on_slot != self.void_slot_commit:
      self.void_slot_staged = False
      publish_runtime(self.params, self, False)
      raise RuntimeError(f"slot {inactive} holds {on_slot[:10] or 'nothing'}, not the staged {self.void_slot_commit[:10] or 'update'}; download it again")
    problems = staged_bundle_problems(inactive_dir)
    if problems:
      raise RuntimeError(f"staged checkout {inactive_dir} fails its private bundle check: {'; '.join(problems[:8])}")
    if self._waits_for_keys(inactive_dir, self.void_slot_commit):
      return
    with os_install_hold(self.params):
      try:
        self._arm_void_slot(os.path.join(inactive_dir, "iqpilot", "system", "hardware", "tici", "iqos.json"), inactive)
      except RuntimeError:
        self.void_slot_staged = False
        publish_runtime(self.params, self, False)
        raise
    publish_runtime(self.params, self, False)

  def install_staged_update(self) -> None:
    if self.params.get("IsOnroad") is not False:
      cloudlog.info("updater: install request ignored, the device is onroad")
      return
    if not self.update_ready:
      cloudlog.info("updater: install request ignored, no update is staged")
      return
    self.arm_staged_slot()
    if self.key_wait is not None:
      self.params.put("LastUpdateException", self.key_wait)
      set_offroad_alert("Offroad_UpdateFailed", True, extra_text=self.key_wait)
      return
    cloudlog.info("updater: installing the staged update, rebooting")
    self.params.put_bool("DoReboot", True)

  def already_staged(self, commit: str) -> bool:
    if not self.void_slot_staged or not commit:
      return False
    from iqpilot.system.hardware.tici import iqos
    from iqpilot.system.updated.slot_revert import checkout_dir
    return self.get_commit_hash(checkout_dir(iqos.get_target_slot_number())) == commit

  def keep_staged(self, commit: str) -> None:
    cloudlog.info(f"updater: {commit[:10]} is already staged in the inactive slot; not staging it again")
    self.params.put("UpdaterState", "idle")

  @property
  def release_artifact_enabled(self) -> bool:
    try:
      return bool(self.params.get_bool("UpdaterGitless"))
    except Exception:
      return False

  @property
  def gitless_release(self) -> bool:
    from iqpilot.system.hardware.tici import iqos
    return self.release_artifact_enabled and iqos.running_iqos5() and read_release_identity(BASEDIR) is not None

  way_out: tuple[str, str] | None = None

  def refuse_older_system(self, branch: str, commit: str) -> None:
    text = going_back_text()
    cloudlog.warning(f"updater: {branch}@{commit[:7]} needs an older system than IQ.OS 5; staying on {self.running_branch}")
    if self.running_branch and self.running_branch != branch:
      self.params.put("UpdaterTargetBranch", self.running_branch)
    else:
      remember_refused_release(commit, text, branch, commit)
    set_offroad_alert("Offroad_UpdateFailed", True, extra_text=text)
    self.told_going_back = True
    raise OlderSystemTarget(text)

  def _fetch_release_artifact(self, inactive: int) -> bool:
    from iqpilot.system.hardware.tici import iqos
    from iqpilot.system.updated import release_artifact as ra
    from iqpilot.system.updated import release_client as rc
    from iqpilot.system.updated.slot_revert import checkout_dir

    self.index_missing = False
    try:
      branch = self.target_branch
      dongle_id = self.params.get("DongleId") or ""
      keys = rc.load_verify_keys()
      base = rc.release_base_url()
      index = rc.fetch_index(rc.http_fetch, base, rc.release_channel(branch), keys)
      if index.get("branch") not in (None, branch):
        raise rc.ArtifactUnavailable(f"index is for {index.get('branch')}, not {branch}")
      release = rc.fetch_release(rc.http_fetch, base, index["commit"], keys, index.get("manifest_sha256", ""))
      if release.manifest.get("branch") not in (None, branch):
        raise rc.ArtifactUnavailable("manifest branch does not match the target branch")
      if release.commit == rejected_commit() or release.commit == self.params.get("UpdaterRevertedFrom"):
        cloudlog.warning(f"updater: {branch} is at rolled-back {release.commit[:7]}; not applying it")
        self.params.put("UpdaterState", "idle")
        return True
      if is_refused_release(release.commit):
        self.params.put("UpdaterState", "idle")
        return True
      if not any(entry["p"] == IQOS5_MANIFEST for entry in release.manifest["files"]):
        self.refuse_older_system(branch, release.commit)
      if (release.commit, branch) == (self.running_commit, self.running_branch) and not self.running_os_needs_repair():
        cloudlog.info(f"release artifact: {branch}@{release.commit[:7]} is the running version; not staging it")
        self.params.put("UpdaterState", "idle")
        return True
      if self.already_staged(release.commit):
        self.keep_staged(release.commit)
        return True
      content = self.release_key_fetcher(dongle_id, release.commit)
      running_release = None
      if self.running_commit and self.running_commit != release.commit:
        try:
          running_release = ra.read_installed_release(Path(BASEDIR), keys)
        except Exception:
          running_release = None
        if running_release is None or running_release.commit != self.running_commit:
          running_release = None
          try:
            running_release = rc.fetch_release(rc.http_fetch, base, self.running_commit, keys)
          except Exception:
            cloudlog.info("release artifact: running release manifest unavailable; reusing unchanged files only")

      active = 1 - inactive
      active_dir = checkout_dir(active)
      inactive_dir = checkout_dir(inactive)
      stage_root = Path(inactive_dir + ".release")
      self.hold_inactive_slot(inactive)
      require_slot_idle(self.params)
      take_over_slot(Path(inactive_dir), inactive)
      cloudlog.info(f"release artifact: staging {release.commit[:7]} into slot {inactive} ({inactive_dir})")
      self.params.put("UpdaterState", "downloading...")
      self.params.put_bool("UpdateAvailable", False)
      downloaded = [0]
      self.void_slot_staged = False
      publish_runtime(self.params, self, False)
      require_updates_enabled(self.params, "staging the release artifact")

      moved_git = [False]

      def carry_git(tree: Path) -> None:
        require_slot_idle(self.params)
        require_updates_enabled(self.params, "installing the release artifact")
        if self.target_branch != branch:
          raise SlotUpdateBlocked("update target changed while staging the release")
        if not has_git_repo(inactive_dir) and has_git_repo(active_dir):
          require_room_to_copy(iqos, os.path.join(active_dir, ".git"))
        iqos.set_unbootable(inactive)
        ra.mark_writing(Path(inactive_dir))
        if has_git_repo(inactive_dir):
          os.rename(os.path.join(inactive_dir, ".git"), tree / ".git")
          moved_git[0] = True
        elif has_git_repo(active_dir):
          run(["cp", "-a", os.path.join(active_dir, ".git"), str(tree / ".git")])
        for name in carry_download_only_bundles(Path(active_dir), tree):
          cloudlog.info(f"release artifact: carried download-only bundle {name} from slot {active}")

      def count(n: int) -> None:
        downloaded[0] += n
        update_busy.refresh()

      try:
        rc.stage_release(release=release, content=content, fetch=rc.http_fetch, base=base, running_root=Path(BASEDIR), running_release=running_release,
                         stage_root=stage_root, target=Path(inactive_dir), on_bytes=count,
                         free_bytes=lambda path: available_bytes(path) - getattr(iqos, "DELETER_HOLD_FLOOR", 0),
                         before_install=carry_git, keep_chunks=True)
        self.download_complete = True
      except Exception:
        staged_git = stage_root / "tree" / ".git"
        if moved_git[0] and staged_git.is_dir() and not has_git_repo(inactive_dir):
          os.makedirs(inactive_dir, exist_ok=True)
          os.rename(staged_git, os.path.join(inactive_dir, ".git"))
        raise
      finally:
        try:
          data_usage.record("iqpilot_update", rx=downloaded[0])
        except Exception:
          cloudlog.exception("release artifact: data usage not recorded")
    except (UpdatesDisabled, SlotUpdateBlocked, *space_shortages()):
      raise
    except rc.OutOfSpace as err:
      raise iqos.space_shortage("downloading the new version", err.needed + iqos.DELETER_HOLD_FLOOR,
                                available_bytes(os.path.dirname(checkout_dir(inactive)))) from err
    except rc.TryAgainLater as err:
      self.busy_cycles += 1
      if self.busy_cycles <= BUSY_CYCLES_BEFORE_FAILURE:
        raise
      cloudlog.warning(f"release artifact: the update service stayed busy ({err}); falling back to git")
      return False
    except rc.ArtifactUnavailable as err:
      self.index_missing = isinstance(err, rc.IndexMissing)
      cloudlog.warning(f"release artifact: unavailable ({err}); falling back to git")
      if isinstance(err, rc.NeedsUpdateService) and not self.git_mode:
        self.way_out = (branch, way_out_text(branch, self.running_branch))
        raise SlotUpdateBlocked(self.way_out[1]) from err
      return False
    except Exception:
      if not self.git_mode:
        raise
      cloudlog.exception("release artifact: staging failed; falling back to git")
      return False

    self._switch_void_slot(inactive, active, inactive_dir, active_dir, release.commit)
    self.void_slot_staged = True
    self.busy_cycles = 0
    publish_runtime(self.params, self, False)
    cloudlog.info(f"release artifact: {self.staged_slot_note}")
    return True

  def refuse_preview_twin(self) -> None:
    from iqpilot.common.git_creds import is_preview_origin
    if read_release_identity(BASEDIR) is not None and self.target_branch == self.running_branch and is_preview_origin(BASEDIR):
      raise SlotUpdateBlocked(DOWNLOAD_FAILED)

  def release_key_fetcher(self, dongle_id: str, commit: str):
    from iqpilot.system.updated import release_client as rc
    return rc.fetch_content_key(dongle_id, commit)

  @update_busy.staging()
  def fetch_update(self) -> None:
    self.space_wait = None
    if not self.git_mode and not self.gitless_release:
      self.params.put("UpdaterState", "idle")
      raise SlotUpdateBlocked("this installation has no Git checkout and no signed release, so it cannot be updated or switched to another branch")

    free = available_bytes(BASEDIR)
    if free < UPDATER_MIN_FREE:
      cloudlog.error(f"updater: {free >> 20} MiB free under {BASEDIR}, below the {UPDATER_MIN_FREE >> 20} MiB the fetch needs; waiting")
      self.params.put("UpdaterState", "waiting for free space")
      return

    from iqpilot.system.hardware.tici.iqos import running_iqos5
    require_updates_enabled(self.params, "downloading the update")
    self.way_out = None
    self.told_going_back = False
    inactive = staging_slot(self.params) if running_iqos5() else None
    if inactive is not None and self.release_artifact_enabled:
      if self._fetch_release_artifact(inactive):
        return
      if not self.index_missing:
        self.refuse_preview_twin()

    if not self.git_mode:
      raise SlotUpdateBlocked(DOWNLOAD_FAILED)
    cloudlog.info("attempting git fetch")

    self.params.put("UpdaterState", "downloading...")
    self.params.put_bool("UpdateAvailable", False)

    setup_git_options(BASEDIR)

    run(["git", "config", "--replace-all", "remote.origin.fetch", "+refs/heads/*:refs/remotes/origin/*"], BASEDIR)

    target = self.target_branch
    with data_usage.track_git_download("iqpilot_update", BASEDIR):
      branch = fetch_remote(BASEDIR, target, configure_git_auth, timeout=GIT_FETCH_TIMEOUT)
    fetched_commit = run(["git", "rev-parse", "FETCH_HEAD"], BASEDIR).strip()
    self.download_complete = True
    cloudlog.info("git fetch success: %s (%s)", branch, fetched_commit)
    if fetched_commit == rejected_commit() or fetched_commit == self.params.get("UpdaterRevertedFrom"):
      cloudlog.warning(f"updater: {branch} is at rolled-back {fetched_commit[:7]}; not applying it")
      self.params.put("UpdaterState", "idle")
      return
    if is_refused_release(fetched_commit):
      self.params.put("UpdaterState", "idle")
      return

    require_updates_enabled(self.params, "staging the update")
    if inactive is not None:
      if not commit_brings_iqos5(fetched_commit):
        self.refuse_older_system(branch, fetched_commit)
      if self.already_staged(fetched_commit):
        self.keep_staged(fetched_commit)
        return
      require_slot_idle(self.params)
      self.void_slot_staged = False
      publish_runtime(self.params, self, False)
      self._apply_void_slot_update(branch, fetched_commit, target, inactive=inactive)
      self.void_slot_staged = True
      publish_runtime(self.params, self, False)
      cloudlog.info(self.staged_slot_note)
      return

    os4_slot = flash_os4_for(run(["git", "rev-parse", "FETCH_HEAD"], BASEDIR).strip()) if AGNOS else None
    previous_branch = self.get_branch(BASEDIR) if os4_slot is not None else None
    checkpoint(BASEDIR)
    cloudlog.info("git reset in progress")
    cmds = [
      ["git", "checkout", "--force", "-B", branch, fetched_commit],
      ["git", "branch", "--set-upstream-to", f"origin/{branch}"],
      ["git", "reset", "--hard", fetched_commit],
    ]
    with release_record.TREE_LOCK:
      clear_release_marker(BASEDIR)
      r = [run(cmd, BASEDIR) for cmd in cmds]
    clean_untracked_artifacts(BASEDIR)
    cloudlog.info("git reset success: %s", '\n'.join(r))
    try:
      with data_usage.track_git_download("iqpilot_update", BASEDIR):
        run(["git", "lfs", "pull"], BASEDIR)
    except subprocess.CalledProcessError:
      cloudlog.exception("updater: git lfs pull failed")
    cleanup_stale_prebuilt_marker(BASEDIR, branch)

    if os4_slot is not None:
      from iqpilot.system.hardware.tici.iqos import switch_slot
      try:
        switch_slot(os4_slot, cloudlog)
      except Exception:
        cloudlog.exception("updater: switch to IQ.OS 4 failed; restoring the checkout")
        run(["git", "checkout", "--force", "-B", previous_branch, "refs/iqos/checkpoint"], BASEDIR)
        raise
      self.os_flashed = True
    elif AGNOS and handle_agnos_update():
      self.os_flashed = True

    compact_checkout(BASEDIR, branch)
    cloudlog.info("update applied to disk; reboot to finish")


MAX_SSH_DEFER_S = 2 * 60 * 60


def has_active_ssh_session() -> bool:
  try:
    out = subprocess.check_output(["who"], encoding="utf8", timeout=5)
  except Exception:
    return False
  for line in out.splitlines():
    fields = line.split()
    if len(fields) >= 2 and fields[1].startswith("pts/") and "tmux(" not in line:
      return True
  return False


def prepare_environment() -> bool:
  env = os.environ.copy()
  env["PYTHONPATH"] = BASEDIR + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
  env["PATH"] = os.pathsep.join([os.path.join(BASEDIR, ".venv", "bin"), "/usr/local/venv/bin", env.get("PATH", "")])

  def _run(cmd: list[str], cwd: str) -> None:
    subprocess.check_output(cmd, cwd=cwd, stderr=subprocess.STDOUT, encoding="utf8", env=env)

  try:
    env_sync = os.path.join(BASEDIR, "artifacts", "runtime", "env_sync.sh")
    if os.path.exists(env_sync):
      cloudlog.info("update prep: syncing python env")
      _run(["bash", env_sync], BASEDIR)
    venv_python = os.path.join(BASEDIR, ".venv", "bin", "python3")
    build_py = os.path.join(BASEDIR, "iqpilot", "system", "manager", "build.py")
    if not os.path.exists(os.path.join(BASEDIR, "prebuilt")) and os.path.exists(venv_python) and os.path.exists(build_py):
      cloudlog.info("update prep: building")
      _run([venv_python, build_py, "--headless"], os.path.dirname(build_py))
    cloudlog.info("update prep: done, next boot starts on a warm cache")
    return True
  except subprocess.CalledProcessError as e:
    output = e.output[-4096:] if e.output else ""
    cloudlog.event("update prep failed", cmd=e.cmd, output=output, returncode=e.returncode, error=True)
    return False


def publish_runtime(params: Params, updater: Updater, disabled: bool) -> None:
  params.put("UpdaterRuntimeState", {
    "disabled": disabled, "commit": updater.running_commit,
    "branch": updater.running_branch, "description": updater.running_description,
    "void_slot_staged": updater.void_slot_staged,
    "void_slot_armed": updater.void_slot_armed,
    "void_slot_commit": updater.void_slot_commit,
  })


def publish_running_version(params: Params) -> None:
  try:
    updater = Updater()
    publish_runtime(params, updater, True)
    release_notes = parse_release_notes(BASEDIR)
    params.put("UpdaterState", "idle")
    updater.ensure_target_branch()
    params.put("UpdaterCurrentDescription", updater.running_description)
    params.put("UpdaterCurrentReleaseNotes", release_notes)
    params.put("UpdaterNewDescription", updater.running_description)
    params.put("UpdaterNewReleaseNotes", release_notes)
    params.put_bool("UpdaterFetchAvailable", False)
    params.put_bool("UpdateAvailable", False)
  except Exception:
    cloudlog.exception("updater: failed to publish running version")


NATIVE_FLAG_FILE = "/data/native_updated"
NATIVE_FLAG_ENV = "IQPILOT_NATIVE_UPDATED"
NATIVE_BINARY = os.path.join(BASEDIR, "iqpilot", "system", "updated", "native", "updated")


def native_updated_requested() -> bool:
  return os.environ.get(NATIVE_FLAG_ENV) == "1" or os.path.exists(NATIVE_FLAG_FILE)


def exec_native_updated() -> None:
  if not native_updated_requested() or not os.access(NATIVE_BINARY, os.X_OK):
    return
  try:
    if subprocess.run([NATIVE_BINARY, "--selftest"], capture_output=True, timeout=20).returncode != 0:
      return
    os.chdir(os.path.dirname(NATIVE_BINARY))
    os.execv(NATIVE_BINARY, [NATIVE_BINARY])
  except (OSError, subprocess.SubprocessError):
    cloudlog.exception("updater: native updated unavailable, staying on Python")


def report_legacy_start() -> None:
  from iqpilot.system.hardware.tici import iqos
  try:
    note = Path(iqos.BOOTGUARD_STATE, "legacy_start").read_text().strip()
  except OSError:
    return
  cloudlog.error(f"bootguard: {note}")


def report_key_cover_status() -> None:
  try:
    from iqpilot._proprietary_loader import start_key_cover_report
    start_key_cover_report()
  except ImportError:
    cloudlog.exception("updater: the key cover report did not start")


FAILURE_BACKOFF_BASE_S = 5 * 60
FAILURE_BACKOFF_CAP_S = int(1.5 * 60 * 60)
UPDATE_IDLE_PERIOD_S = int(1.5 * 60 * 60)
FAILURE_BACKOFF_MAX_SHIFT = 8


def _cycle_delay(update_failed_count: int, install_pending: bool, identical_failures: int) -> float:
  if install_pending:
    return float(FAILURE_BACKOFF_BASE_S)
  if update_failed_count > 0:
    shift = min(max(0, identical_failures - 1), FAILURE_BACKOFF_MAX_SHIFT)
    return float(min(FAILURE_BACKOFF_CAP_S, FAILURE_BACKOFF_BASE_S * (2 ** shift)))
  return float(UPDATE_IDLE_PERIOD_S)


_FAILURE_NOISE = re.compile(r"0x[0-9a-fA-F]+|[0-9a-fA-F]{8,}|\d+")


def _failure_signature(exception: str | None) -> str | None:
  if not exception:
    return None
  return _FAILURE_NOISE.sub("#", exception)


class FailureBackoff:
  def __init__(self) -> None:
    self.signature: str | None = None
    self.count = 0

  def next_delay(self, update_failed_count: int, install_pending: bool, exception: str | None, costly: bool,
                 unreachable: bool = False) -> float:
    if unreachable and update_failed_count == 0:
      return float(FAILURE_BACKOFF_BASE_S)
    signature = _failure_signature(exception) if update_failed_count > 0 else None
    if signature is None:
      self.signature, self.count = None, 0
    if signature is None or not costly:
      return _cycle_delay(update_failed_count, install_pending, 0)
    self.count = self.count + 1 if signature == self.signature else 1
    self.signature = signature
    return _cycle_delay(update_failed_count, install_pending, self.count)


def heal_release_record(params: Params) -> None:
  release_record.heal(BASEDIR, lambda: params.get("IsOnroad") is False, system_time_valid)


def main() -> None:
  report_key_cover_status()
  exec_native_updated()
  params = Params()

  if params.get_bool("DisableUpdates"):
    cloudlog.warning("updates are disabled by the DisableUpdates param")
    publish_running_version(params)
    heal_release_record(params)
    return

  with open(LOCK_FILE, 'w') as ov_lock_fd:
    try:
      fcntl.flock(ov_lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as e:
      raise RuntimeError("couldn't get overlay lock; is another instance running?") from e

    proc = psutil.Process()
    if psutil.LINUX:
      proc.ionice(psutil.IOPRIO_CLASS_BE, value=7)

    cleanup_stale_overlay()
    clean_install_leftovers(params)
    report_legacy_start()

    if not params.get("InstallDate"):
      t = datetime.datetime.now(datetime.UTC).replace(tzinfo=None)
      params.put("InstallDate", t)

    updater = Updater()
    update_failed_count = 0
    wait_helper = WaitTimeHelper(params)

    params.put("UpdaterState", "idle")
    params.put_bool("UpdateAvailable", False)
    publish_runtime(params, updater, False)
    threading.Thread(target=heal_release_record, args=(params,), daemon=True).start()

    first_run = True
    prepared_commit = updater.running_commit
    install_eligible_since = None
    backoff = FailureBackoff()
    while True:
      exception = None
      install_pending = False
      fetched = False
      step_refused = False
      try_again = False
      updater.download_complete = False
      updater.server_unreachable = False
      try:
        require_updates_enabled(params, "the update cycle")
        updater.set_params(False, update_failed_count, exception)

        if hold_for_os_write(params):
          wait_helper.sleep(OS_WRITE_POLL_S)
          continue

        if wait_helper.take_revert_request():
          updater.revert_to_previous_slot()
        if wait_helper.take_install_request():
          updater.install_staged_update()
        updater.publish_slot_info()

        if not system_time_valid() or first_run:
          first_run = False
          wait_helper.sleep(60)
          continue

        user_request = wait_helper.take_user_request()
        if user_request != UserRequest.NONE:
          updater.forget_revert_refusal()
        update_failed_count += 1

        require_updates_enabled(params, "checking for updates")
        params.put("UpdaterState", "checking...")
        updater.check_for_update()

        last_fetch = params.get("UpdaterLastFetchTime")
        timed_out = last_fetch is None or (datetime.datetime.now(datetime.UTC).replace(tzinfo=None) - last_fetch > datetime.timedelta(days=3))
        user_requested_fetch = user_request == UserRequest.FETCH
        if params.get("IsOnroad") is not False:
          cloudlog.info("skipping fetch, device is onroad")
        elif params.get_bool("NetworkMetered") and not timed_out and not user_requested_fetch:
          cloudlog.info("skipping fetch, connection metered")
        elif user_request == UserRequest.CHECK:
          cloudlog.info("skipping fetch, only checking")
        elif updater.update_available or user_requested_fetch:
          held = None if user_requested_fetch else automatic_update_held()
          if held is not None:
            cloudlog.info(f"updater: automatic download waits: {held}")
            install_pending = True
          else:
            if user_requested_fetch and updater.target_rejected:
              cloudlog.info("updater: user asked for the rolled-back commit again, retrying it")
              clear_rejected_commit()
            if user_requested_fetch:
              params.remove("UpdaterRevertedFrom")
              forget_refused_release()
            require_updates_enabled(params, "downloading the update")
            updater.fetch_update()
            fetched = True
            write_time_to_param(params, "UpdaterLastFetchTime")
        else:
          cloudlog.info("already up to date, skipping fetch")

        if updater.update_ready and params.get("IsOnroad") is False:
          on_disk_commit = updater.get_commit_hash(BASEDIR)
          if updater.os_flashed and prepared_commit != on_disk_commit:
            cloudlog.info("update prep: skipped, the OS update swaps slots on reboot")
            prepared_commit = on_disk_commit
          if prepared_commit != on_disk_commit:
            params.put("UpdaterState", "preparing...")
            if prepare_environment():
              prepared_commit = on_disk_commit
          if prepared_commit != on_disk_commit:
            install_pending = True
          elif params.get("IsOnroad") is not False:
            install_eligible_since = None
          elif updater.install_mode == UpdateInstallMode.DOWNLOAD_AND_INSTALL:
            if install_eligible_since is None:
              install_eligible_since = time.monotonic()
            if has_active_ssh_session() and time.monotonic() - install_eligible_since < MAX_SSH_DEFER_S:
              cloudlog.info("update ready; deferring reboot, active SSH session")
              install_pending = True
            else:
              cloudlog.info("update ready; auto-install mode enabled, triggering reboot")
              updater.arm_staged_slot()
              if getattr(updater, "key_wait", None) is None:
                params.put_bool("DoReboot", True)
              else:
                install_pending = True
        else:
          install_eligible_since = None
        update_failed_count = 0
        # A cycle that only skipped the download says nothing about the refused OS, so it must keep the flag.
        if params.get_bool("OSUpdateBlocked") and (fetched or (updater.has_internet and not (updater.update_available or updater.update_ready))):
          params.put_bool("OSUpdateBlocked", False)
      except OlderSystemTarget as e:
        cloudlog.warning(f"updater: {e}")
        update_failed_count = 0
        exception = str(e)
      except UpdatesDisabled as e:
        cloudlog.warning(f"updates were disabled while the updater ran: {e}")
        publish_running_version(params)
        return
      except TryAgainLater as e:
        cloudlog.warning(f"updater: {e}")
        update_failed_count -= 1
        try_again = True
        exception = str(e)
      except space_shortages() as e:
        cloudlog.warning(f"updater: {e}")
        exception = updater.space_wait = str(e)
        step_refused = True
      except UpdateRefused as e:
        cloudlog.error(f"updater: {e}")
        exception = str(e)
        step_refused = True
        if isinstance(e, OSUpdateRefused):
          params.put_bool("OSUpdateBlocked", True)
          exception = f"os_step_refused:{e.reason}"
      except subprocess.CalledProcessError as e:
        cloudlog.event(
          "update process failed",
          cmd=e.cmd,
          output=e.output,
          returncode=e.returncode
        )
        exception = f"command failed: {e.cmd}\n{e.output}"
      except Exception as e:
        cloudlog.exception("uncaught updated exception, shouldn't happen")
        exception = str(e)

      try:
        params.put("UpdaterState", "idle")
        update_successful = update_failed_count == 0 and not try_again
        updater.set_params(update_successful, update_failed_count, exception)
      except Exception:
        cloudlog.exception("uncaught updated exception while setting params, shouldn't happen")

      wait_helper.sleep(FAILURE_BACKOFF_BASE_S if try_again else
                        backoff.next_delay(update_failed_count, install_pending, exception, step_refused or updater.download_complete,
                                           updater.server_unreachable))


if __name__ == "__main__":
  main()
