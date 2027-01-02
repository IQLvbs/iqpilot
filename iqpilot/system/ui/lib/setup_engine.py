# Copyright (c) 2026 IQ.Lvbs. All rights reserved.
import json
import os
import queue
import shutil
import signal
import sys
import threading
import time
import types
from urllib.error import HTTPError

PACKAGE = __name__.split(".")[0]
POLL_PERIOD = 0.05
BLE_PERIOD = 0.5
IDLE, DOWNLOADING, FAILED, OS_UPDATE = range(4)
NETWORK_CHECK_URL = "https://zeus.iqlvbs.com"
INSTALLER_SOURCE_PATH = "/usr/iq/installer" if os.path.isdir("/usr/iq") else "/usr/comma/installer"
TICI_ERROR_MESSAGE = "Ensure the entered URL is valid, and the device's internet connection is good."
MICI_ERROR_MESSAGE = "Invalid URL"
MICI_INCOMPATIBLE = "Incompatible IQ.Pilot version"
MOVE_BUSY = "An OS move is already running on this device. Wait for it to finish, then start over."
MOVE_UNKNOWN = "Cannot tell whether an OS move is already running, so nothing was changed. Reboot to try again."


def install_close_hook(on_close) -> None:
  module = types.ModuleType(f"{PACKAGE}.system.ui.lib.application")
  module.gui_app = types.SimpleNamespace(request_close=on_close)
  sys.modules[module.__name__] = module


def make_engine(variant: str, emit, hardware, network_client, os_move_only: bool = False):
  from iqpilot.system.ui.lib import os_move
  from iqpilot.system.ui.lib import setup_install
  from iqpilot.system.ui.lib.setup_install import SetupDownload

  mici = variant == "mici"

  class Engine(SetupDownload):
    installer_user_agent = f"AGNOSSetup-{hardware.get_os_version()}"
    install_error_message = MICI_ERROR_MESSAGE if mici else TICI_ERROR_MESSAGE

    def __init__(self):
      self.state = IDLE
      self.failed_reason = ""
      self.download_url = ""
      self.download_progress = 0
      self.download_thread = None
      self.ble_setup = None
      self._ble_pending_install_url = None
      self._os_update_coordinator = None
      self.move_active = threading.Event()
      self.move_thread = None
      self.move_lock = None
      self.wifi = network_client
      self.net_thread = None
      self.net_stop = threading.Event()
      self.net_active = False
      if not os_move_only:
        self._init_ble_setup(hardware, network_client)

    @staticmethod
    def _incompatible_version_message(error):
      return MICI_INCOMPATIBLE if mici else error.read().decode("utf-8")

    def download(self, url: str):
      self.state = DOWNLOADING
      self.start_download(url)

    def _set_download_progress(self, percent, _note=None):
      self.download_progress = percent
      emit({"e": "progress", "n": int(percent)})

    def download_failed(self, url: str, reason: str):
      self.failed_reason = reason
      self.state = FAILED
      emit({"e": "failed", "a": url, "b": reason})

    def _prompt_os_update(self, coordinator):
      if coordinator is None:
        previous = self._os_update_coordinator
        text = ""
        if previous is not None and previous.moving_back:
          family = os_move.os_family(previous.required)
          text = f"installing {family}" if mici else f"Installing {family}..."
        self._os_update_coordinator = None
        self.state = DOWNLOADING
        emit({"e": "downloading", "a": text})
        return
      self._os_update_coordinator = coordinator
      self.state = OS_UPDATE
      emit({"e": "os_update", "a": coordinator.current, "b": coordinator.required, "c": os_move.os_family(coordinator.required),
            "n": 1 if coordinator.moving_back else 0})

    def sync_phone(self):
      if self.ble_setup is None:
        return
      if self._ble_pending_install_url is not None:
        url, self._ble_pending_install_url = self._ble_pending_install_url, None
        if self.state not in (DOWNLOADING, FAILED, OS_UPDATE):
          emit({"e": "phone_install", "a": url})
          self.download(url)
      if self.state == FAILED:
        self.ble_setup.set_install_progress("failed", 0, self.failed_reason)

    def start_network_check(self):
      if self.net_thread is not None and self.net_thread.is_alive():
        return
      self.net_stop.clear()
      self.net_thread = threading.Thread(target=self.check_network, daemon=True)
      self.net_thread.start()

    def check_network(self):
      import urllib.request
      connected = wifi = False
      self.net_stop.wait(2.0)
      while not self.net_stop.is_set():
        if self.net_active:
          try:
            urllib.request.urlopen(NETWORK_CHECK_URL, timeout=2)
            connected = True
            wifi = self.on_wifi()
          except Exception:
            connected = False
          emit({"e": "net", "n": (1 if connected else 0) | (2 if wifi else 0)})
        self.net_stop.wait(1)

    def check_network_mici(self):
      import urllib.request
      connected = wifi = False
      if self.net_stop.wait(2.0):
        return
      while True:
        try:
          urllib.request.urlopen(urllib.request.Request(NETWORK_CHECK_URL, method="HEAD"), timeout=1.0)
          connected = True
          if self.on_wifi():
            wifi = True
        except Exception:
          connected = wifi = False
        emit({"e": "net", "n": (1 if connected else 0) | (2 if wifi else 0)})
        if self.net_stop.wait(1.0):
          break

    def start_monitor(self):
      self.net_thread = threading.Thread(target=self.check_network_mici, daemon=True)
      self.net_thread.start()

    def on_wifi(self) -> bool:
      try:
        from iqpilot.cereal import log
        return hardware.get_network_type() == log.DeviceState.NetworkType.wifi
      except Exception:
        return False

    def use_openpilot(self):
      from iqpilot.common.utils import run_cmd
      if os.path.isdir(setup_install.INSTALL_PATH) and os.path.isfile(setup_install.VALID_CACHE_PATH):
        os.remove(setup_install.VALID_CACHE_PATH)
        with open(setup_install.TMP_CONTINUE_PATH, "w") as f:
          f.write(setup_install.CONTINUE)
        run_cmd(["chmod", "+x", setup_install.TMP_CONTINUE_PATH])
        os.sync()
        shutil.move(setup_install.TMP_CONTINUE_PATH, setup_install.CONTINUE_PATH)
        self.use_baked_installer()
      else:
        self.net_active = True
        self.start_network_check()
        emit({"e": "network"})

    def use_baked_installer(self):
      try:
        shutil.copyfile(INSTALLER_SOURCE_PATH, setup_install.INSTALLER_DESTINATION_PATH)
      except OSError as error:
        self.download_failed("", str(error))
        return
      time.sleep(0.1)
      emit({"e": "close"})

    def command(self, message: dict):
      name = message.get("c")
      if name == "net_check":
        self.net_active = True
        self.start_network_check()
      elif name == "net_pause":
        self.net_active = False
      elif name == "net_stop":
        self.net_stop.set()
      elif name == "use_openpilot":
        self.use_openpilot()
      elif name == "baked_installer":
        self.use_baked_installer()
      elif name == "download" and message.get("url"):
        self.download(str(message["url"]))
      elif name == "code_shown" and self.ble_setup is not None:
        self.ble_setup.code_is_shown()
      elif name == "os_confirm":
        self._os_update_confirm()
      elif name == "os_decline":
        self._os_update_decline()
      elif name == "os_abandon" and self.state == FAILED and os_move_only:
        if not self.refuse_when_busy():
          os_move.abandon()
          emit({"e": "close"})
      elif name == "os_reboot" and self.state == FAILED and os_move_only:
        refusal = self.move_refusal() if not self.move_active.is_set() else MOVE_BUSY
        if refusal and refusal != MOVE_UNKNOWN:
          self.download_failed(self.failed_url_label(), refusal)
        else:
          hardware.reboot()

    def move_refusal(self) -> str:
      if self.move_lock is None:
        self.move_lock = os_move.acquire_move_lock()
        if self.move_lock is None:
          return MOVE_BUSY
      try:
        if os_move.flash_child_alive():
          return MOVE_BUSY
      except os_move.FlashProbeError:
        return MOVE_UNKNOWN
      return ""

    def refuse_when_busy(self) -> bool:
      refusal = self.move_refusal() if not self.move_active.is_set() else MOVE_BUSY
      if refusal:
        self.download_failed(self.failed_url_label(), refusal)
      return bool(refusal)

    def failed_url_label(self) -> str:
      return self._os_move_label()

    def run_os_move(self):
      from iqpilot.system.ui.lib.setup_install import INSTALL_PATH, leave_iqos5
      label = self._os_move_label()
      move = os_move.plan_move(INSTALL_PATH, hardware.get_device_type())
      if move is None:
        emit({"e": "close"})
        return
      family = os_move.os_family(move.required)
      step = os_move.stage(move)
      if step == os_move.BOOTGUARD:
        emit({"e": "downloading", "a": f"restoring {os_move.os_family(move.current)}" if mici else f"{family} did not start. Restoring the previous software..."})
        return
      if step == os_move.RETURNED:
        reason = (f"{family} did not start, so the device came back to {move.current}." if mici
                  else f"{family} did not start on this device, so it came back to {move.current}. Start over to choose other software.")
        self.download_failed(label, reason)
        return
      if step == os_move.CONFIRM:
        refusal = self.move_refusal()
        if refusal:
          self.download_failed(label, refusal)
          return
        self.move_active.set()
        os_move.hold_bootguard()

        def progress(percent, note=None):
          self._set_download_progress(percent, note)
          if not mici:
            emit({"e": "downloading", "a": f"Installing {family}... {percent}%"})

        moved = leave_iqos5(move, None, self.download_failed, label, self._prompt_os_update, progress)
        self.move_active.clear()
        if not moved:
          return
      emit({"e": "downloading", "a": f"rebooting into {family}" if mici else f"Rebooting into {family}..."})
      try:
        hardware.reboot()
      except Exception:
        self.download_failed(label, f"{family} is installed. Reboot to continue.")

  return Engine()


def read_commands(stream, commands: queue.Queue, stop: threading.Event) -> None:
  for line in stream:
    try:
      message = json.loads(line)
    except ValueError:
      continue
    if isinstance(message, dict):
      commands.put(message)
  stop.set()


def run(variant: str, stream_in, stream_out, handle_signals: bool = False, os_move_only: bool = False) -> int:
  from iqpilot.system.hardware import HARDWARE
  from iqpilot.system.network.client import NetworkClient

  write_lock = threading.Lock()

  def emit(message: dict) -> None:
    line = json.dumps(message, separators=(",", ":")) + "\n"
    with write_lock:
      try:
        stream_out.write(line)
        stream_out.flush()
      except (BrokenPipeError, OSError, ValueError):
        pass

  install_close_hook(lambda: emit({"e": "close"}))
  wifi = NetworkClient()
  wifi.set_active(True)
  engine = make_engine(variant, emit, HARDWARE, wifi, os_move_only)
  if os_move_only:
    engine.move_thread = threading.Thread(target=engine.run_os_move)
    engine.move_thread.start()
  elif variant == "mici":
    engine.start_monitor()
  commands: queue.Queue = queue.Queue()
  stop = threading.Event()
  if handle_signals:
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    if os_move_only:
      signal.signal(signal.SIGHUP, signal.SIG_IGN)
  threading.Thread(target=read_commands, args=(stream_in, commands, stop), daemon=True).start()
  next_ble = 0.0
  try:
    while not stop.wait(POLL_PERIOD):
      wifi.process_callbacks()
      while not commands.empty():
        engine.command(commands.get())
      engine.sync_phone()
      now = time.monotonic()
      if engine.ble_setup is not None and now >= next_ble:
        next_ble = now + BLE_PERIOD
        shown = engine.ble_setup.card if variant == "mici" else engine.ble_setup.code
        emit({"e": "ble", "a": shown, "n": 1 if engine.ble_setup.snapshot().get("phone_active") else 0})
  finally:
    if os_move_only:
      while engine.move_thread.is_alive():
        engine._os_update_decline()
        time.sleep(POLL_PERIOD)
    if engine.ble_setup is not None:
      engine.ble_setup.stop()
  return 0


def main(argv=None) -> int:
  args = list(sys.argv[1:] if argv is None else argv)
  variant = args[0] if args else "tici"
  return run(variant, sys.stdin, sys.stdout, True, "--os-move" in args[1:])


if __name__ == "__main__":
  raise SystemExit(main())
