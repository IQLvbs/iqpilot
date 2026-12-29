# Copyright (c) 2026 IQ.Lvbs. All rights reserved.
import http.client
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.request
from urllib.parse import urlparse

IQ_RELABEL = "/usr/libexec/iqos/iq-relabel-code"
CLAIM_PATH = "/data/setup_claim_id"


def relabel_code_tree(install_path: str) -> None:
  if not install_path or not os.path.isdir(install_path):
    return
  if not os.path.isfile(IQ_RELABEL):
    return
  try:
    subprocess.run(["sudo", "-n", IQ_RELABEL], check=False, timeout=120)
  except Exception:
    pass


def install_models(install_path: str, ble, download_failed, label: str) -> bool:
  from iqpilot.system.ui.lib.os_update import updater_env, updater_interpreter
  if not os.path.isfile(os.path.join(install_path, "iqpilot", "talos", "iqmodeld", "shipped_models.json")):
    return True
  errors = []
  with subprocess.Popen([updater_interpreter(install_path), "-m", "iqpilot.talos.iqmodeld.shipped_models"],
                        cwd=install_path, env=updater_env(install_path), stdout=subprocess.PIPE,
                        stderr=subprocess.STDOUT, text=True) as proc:
    for line in proc.stdout:
      if line.startswith("ERROR "):
        errors.append(line[6:].strip())
      elif line.startswith("PROGRESS ") and ble is not None:
        ble.set_install_progress("installing", 90)
    returncode = proc.wait()
  if returncode == 0:
    return True
  if ble is not None:
    ble.set_install_progress("failed", error="model_download_failed")
  download_failed(label, "The driving models could not be downloaded and verified: " + ("; ".join(errors) or "no network") +
                  ". Check the internet connection and try again.")
  return False


def write_setup_claim(ble):
  claim_id = getattr(ble, "claim_id", "")
  if not claim_id:
    return
  try:
    fd = os.open(CLAIM_PATH, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as f:
      os.fchmod(f.fileno(), 0o600)
      f.write(claim_id)
  except OSError:
    pass


def _confirm(ble, current: str, required: str, prompt_os_update, moving_back: bool = False) -> bool:
  from iqpilot.system.ui.lib.os_update import OsUpdateCoordinator
  coordinator = ble.os_update if ble is not None else OsUpdateCoordinator()
  coordinator.request(current, required, moving_back)
  if ble is not None:
    ble.set_install_progress("os_update_required", 0, os_from=current, os_to=required)
  prompt_os_update(coordinator)
  if not coordinator.wait_for_confirm():
    if ble is not None:
      ble.set_install_progress("failed", error="os_update_not_confirmed")
    return False
  prompt_os_update(None)
  return True


def _progress(ble, current: str, required: str, screen=None):
  def _cb(pct: int, note: str):
    if ble is not None:
      ble.set_install_progress("os_updating", pct, error=note, os_from=current, os_to=required)
    if screen is not None:
      screen(pct, note)
  return _cb


def _fail(ble, download_failed, label: str, error: str, reason: str) -> bool:
  if ble is not None:
    ble.set_install_progress("failed", error=error)
  download_failed(label, reason)
  return False


def leave_iqos5(move, ble, download_failed, label: str, prompt_os_update, screen_progress=None) -> bool:
  from iqpilot.system.ui.lib import os_move
  required = os_move.display_version(move.required)
  refusal = os_move.refusal(move)
  if refusal:
    return _fail(ble, download_failed, label, "os_update_unavailable", refusal)
  if not _confirm(ble, move.current, required, prompt_os_update, moving_back=True):
    download_failed(label, f"Moving to {required} was declined. This software cannot run on {move.current}.")
    return False
  os_move.hold_bootguard()
  try:
    os_move.run_move(move, _progress(ble, move.current, required, screen_progress))
  except Exception as e:
    os_move.release_bootguard()
    return _fail(ble, download_failed, label, "os_update_failed", f"Moving to {required} failed: {e}")
  return True


def maybe_update_os(install_path: str, hardware, ble, download_failed, label: str, prompt_os_update) -> bool:
  from iqpilot.common.utils import on_mainline_kernel
  if on_mainline_kernel():
    from iqpilot.system.ui.lib import os_move
    move = os_move.plan_move(install_path, hardware.get_device_type() if hardware is not None else "")
    return True if move is None else leave_iqos5(move, ble, download_failed, label, prompt_os_update)
  from iqpilot.system.proprietary_runtime.bundle_modes import normalize_tree
  from iqpilot.system.ui.lib.os_update import os_update_needed, preflight_os_auth, run_agnos_update
  relabel_code_tree(install_path)
  normalize_tree(install_path)
  try:
    needed, current, required = os_update_needed(install_path)
  except Exception:
    return True
  if not needed:
    return True

  device_type = hardware.get_device_type() if hardware is not None else ""
  auth_ok, auth_detail = preflight_os_auth(install_path, device_type)
  if not auth_ok:
    return _fail(ble, download_failed, label, "os_update_auth_failed",
                 auth_detail or f"IQ.OS update to {required} failed: device could not authenticate to konn3kt.")

  if not _confirm(ble, current, required, prompt_os_update):
    download_failed(label, f"IQ.OS update to {required} was declined. This software cannot install without it.")
    return False

  if not run_agnos_update(install_path, hardware.get_device_type(), _progress(ble, current, required)):
    return _fail(ble, download_failed, label, "os_update_failed", f"IQ.OS update to {required} failed. Please try again.")
  return True


CONTINUE_PATH = "/data/continue.sh"
TMP_CONTINUE_PATH = "/data/continue.sh.new"
INSTALL_PATH = "/data/openpilot"
REINSTALL_CLEANUP = "/usr/libexec/iqos/iq-reinstall-cleanup"
TMP_INSTALL_PATH = "/data/tmppilot"
VALID_CACHE_PATH = "/data/.openpilot_cache"
INSTALLER_DESTINATION_PATH = "/tmp/installer"
INSTALLER_URL_PATH = "/tmp/installer_url"

GITHUB_FORK_URL = "https://github.com/{user}/openpilot.git"
GIT_URL_OVERRIDES = {"IQLvbs": "https://git.konn3kt.com/IQ.Lvbs/IQ.Pilot.git"}

CONTINUE = """#!/usr/bin/env bash

for d in /data/iqpilot /data/openpilot; do
  if [ -f "$d/launch_iqpilot.sh" ]; then
    cd "$d"
    exec ./launch_iqpilot.sh
  fi
done
cd /data/openpilot
exec ./launch_iqpilot.sh
"""


class SetupDownload:
  def _os_update_confirm(self):
    if self._os_update_coordinator is not None:
      self._os_update_coordinator.confirm()

  def _os_update_decline(self):
    if self._os_update_coordinator is not None:
      self._os_update_coordinator.decline()

  def _init_ble_setup(self, hardware, wifi_manager):
    try:
      from iqpilot.system.ui.lib.setup_controller import SetupController
      version = ""
      try:
        with open("/VERSION") as f:
          version = f.read().strip()
      except Exception:
        pass
      controller = SetupController(
        serial=hardware.get_serial(),
        hardware=hardware,
        wifi_manager=wifi_manager,
        on_start_install=self._ble_request_install,
        version=version,
      )
      self.ble_setup = controller

      def _start_ble():
        try:
          if not controller.start():
            self.ble_setup = None
        except Exception:
          self.ble_setup = None

      threading.Thread(target=_start_ble, name="ble_setup_start", daemon=True).start()
    except Exception:
      self.ble_setup = None

  def _ble_request_install(self, url: str):
    self._ble_pending_install_url = url

  def start_download(self, url: str):
    match = re.match(r"^([^/.]+)/([^/]+)$", url)
    if match:
      user, branch = match.group(1), match.group(2)
      self.download_url = f"{user}/{branch}"
      self.download_thread = threading.Thread(target=self._fork_install_thread, args=(user, branch), daemon=True)
      self.download_thread.start()
      return

    parsed = urlparse(url, scheme='https')
    self.download_url = (urlparse(f"https://{url}") if not parsed.netloc else parsed).geturl()

    self.download_thread = threading.Thread(target=self._download_thread, daemon=True)
    self.download_thread.start()

  def _ble_progress(self, state: str, percent: int = 0):
    if self.ble_setup is not None:
      try:
        self.ble_setup.set_install_progress(state, percent)
      except Exception:
        pass

  def _fork_install_thread(self, user: str, branch: str):
    git_url = GIT_URL_OVERRIDES.get(user) or GITHUB_FORK_URL.format(user=user)
    label = f"{user}/{branch}"
    from iqpilot.common.utils import run_cmd
    from iqpilot.system.ui.lib.application import gui_app
    try:
      subprocess.run(["rm", "-rf", TMP_INSTALL_PATH], check=False)

      self._ble_progress("downloading", 10)
      clone = subprocess.run(["git", "clone", "--depth=1",
                              "-b", branch, git_url, TMP_INSTALL_PATH])
      if clone.returncode != 0:
        self._ble_progress("failed")
        self.download_failed(label, "No custom software found at this URL.")
        return

      self._ble_progress("downloading", 70)
      subprocess.run(["git", "-C", TMP_INSTALL_PATH, "reset", "--hard", f"origin/{branch}"], check=True)

      run_cmd(["rm", "-f", VALID_CACHE_PATH])
      run_cmd(["sudo", "-n", REINSTALL_CLEANUP, "install"])
      run_cmd(["mv", TMP_INSTALL_PATH, INSTALL_PATH])

      self._ble_progress("installing", 90)

      from iqpilot.system.hardware import HARDWARE
      if not maybe_update_os(INSTALL_PATH, HARDWARE, self.ble_setup, self.download_failed, label, self._prompt_os_update):
        return

      if not install_models(INSTALL_PATH, self.ble_setup, self.download_failed, label):
        return

      write_setup_claim(self.ble_setup)

      with open(TMP_CONTINUE_PATH, "w") as f:
        f.write(CONTINUE)
      run_cmd(["chmod", "+x", TMP_CONTINUE_PATH])
      os.sync()
      shutil.move(TMP_CONTINUE_PATH, CONTINUE_PATH)

      with open(INSTALLER_URL_PATH, "w") as f:
        f.write(label)

      with open(INSTALLER_DESTINATION_PATH, "w") as f:
        f.write("#!/bin/sh\nexit 0\n")
      run_cmd(["chmod", "+x", INSTALLER_DESTINATION_PATH])

      self._ble_progress("rebooting", 100)
      time.sleep(0.4)
      gui_app.request_close()
    except Exception:
      self._ble_progress("failed")
      self.download_failed(label, self.install_error_message)

  def _download_thread(self):
    from iqpilot.system.hardware import HARDWARE
    from iqpilot.system.ui.lib.application import gui_app

    try:
      headers = {"User-Agent": self.installer_user_agent, "X-openpilot-serial": HARDWARE.get_serial(),
                 "X-openpilot-device-type": HARDWARE.get_device_type()}
      request = urllib.request.Request(self.download_url, headers=headers)
      with tempfile.TemporaryDirectory(prefix="installer_") as directory:
        with tempfile.NamedTemporaryFile(dir=directory, delete=False) as target, urllib.request.urlopen(request, timeout=30) as response:
          total_size = int(response.headers.get("content-length", 0))
          downloaded = 0
          while block := response.read(8192):
            target.write(block)
            downloaded += len(block)
            if total_size:
              self._set_download_progress(int(downloaded * 100 / total_size))
          target.seek(0)
          if target.read(4) != b"\x7fELF":
            self.download_failed(self.download_url, "No custom software found at this URL.")
            return
        subprocess.run(["sudo", "-n", REINSTALL_CLEANUP, "install"], check=False)
        os.rename(target.name, INSTALLER_DESTINATION_PATH)
      with open(INSTALLER_URL_PATH, "w") as f:
        f.write(self.download_url)
      time.sleep(0.1)
      gui_app.request_close()
    except urllib.error.HTTPError as error:
      reason = f"Installer returned HTTP {error.code}."
      with error:
        if error.code == 409:
          try:
            reason = self._incompatible_version_message(error) or reason
          except (OSError, UnicodeError, http.client.HTTPException):
            pass
      self.download_failed(self.download_url, reason)
    except Exception:
      self.download_failed(self.download_url, self.install_error_message)

  def _os_move_label(self) -> str:
    try:
      with open(INSTALLER_URL_PATH) as f:
        return f.read().strip() or INSTALL_PATH
    except OSError:
      return INSTALL_PATH
