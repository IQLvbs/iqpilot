#!/usr/bin/env python3
import secrets
import threading
import time
import urllib.request
from collections.abc import Callable
from typing import Any

from iqpilot.system.ui.lib.setup_ble import SetupBleServer
from iqpilot.system.ui.lib.setup_session import SetupProtocol, TryKeeper, setup_id_for_serial
from iqpilot.system.ui.lib.os_update import OsUpdateCoordinator

NETWORK_CHECK_URL = "https://zeus.iqlvbs.com"
IQPILOT_CHANNELS = {"release": "IQLvbs/release", "beta": "IQLvbs/beta"}

TRIES_PATH = "/run/iq-bluetooth/setup-tries"
CODE_STATES = ("idle", "failed", "os_update_required")
LOCKED_CODE = "locked"
MAX_SCAN_RESULTS = 60
CODE_SHOWN_S = 2.0

SETUP_METHODS = {
  "getSetupInfo",
  "scanWifi",
  "connectWifi",
  "forgetWifi",
  "getNetworkStatus",
  "startInstall",
  "getInstallProgress",
  "confirmOsUpdate",
  "declineOsUpdate",
  "ping",
}


def strongest(networks: list[dict[str, Any]]) -> list[dict[str, Any]]:
  kept = sorted(range(len(networks)), key=lambda i: -networks[i]["strength"])[:MAX_SCAN_RESULTS]
  return [networks[i] for i in sorted(kept)]


def new_code() -> str:
  return f"{secrets.randbelow(1_000_000):06d}"


def _later(delay: float, action: Callable[[], None]) -> None:
  timer = threading.Timer(delay, action)
  timer.daemon = True
  timer.start()


def _spawn(job: Callable[[], None]) -> None:
  threading.Thread(target=job, name="setup_request", daemon=True).start()


class SetupController:
  def __init__(self, *, serial: str, hardware: Any, wifi_manager: Any,
               on_start_install: Callable[[str], None], version: str = ""):
    self.serial = serial
    self.hardware = hardware
    self.wifi = wifi_manager
    self.on_start_install = on_start_install
    self.version = version

    self.keeper = TryKeeper(TRIES_PATH, clock=time.monotonic, new_code=new_code)
    self.server: SetupBleServer | None = None

    self._lock = threading.Lock()
    self.install_state = "idle"
    self.install_percent = 0
    self.install_error = ""
    self.os_from = ""
    self.os_to = ""
    self.os_update = OsUpdateCoordinator()
    self._enabled = False
    self._code_shown_until = 0.0

  def code_is_shown(self) -> None:
    self._code_shown_until = time.monotonic() + CODE_SHOWN_S

  @property
  def card(self) -> str:
    if self.server is None:
      return ""
    notice = "" if self.keeper.locked else self.keeper.notice
    return f"{self.code} {notice}" if notice else self.code

  @property
  def code(self) -> str:
    return LOCKED_CODE if self.keeper.locked else self.keeper.code

  @property
  def phone_active(self) -> bool:
    return self.server is not None and self.server.protocol.phone_active

  @property
  def claim_id(self) -> str:
    return self.server.protocol.claim_id if self.server is not None else ""

  def start(self) -> bool:
    if self._enabled:
      return True
    self._enabled = True
    threading.Thread(target=self._start_blocking, name="setup_ble_start", daemon=True).start()
    return True

  def _start_blocking(self) -> None:
    server = SetupBleServer(serial=self.serial, protocol_factory=self._protocol)
    try:
      server.start()
    except Exception as e:
      print(f"[setup_ble] start failed: {e}")
      return
    self.server = server
    if self.wifi is not None:
      try:
        self.wifi.set_active(True)
      except Exception:
        pass
    print(f"[setup_ble] advertising setupId={self._setup_id()} name=IQSetup-{self.serial[-6:]}")

  def stop(self) -> None:
    self._enabled = False
    if self.server is not None:
      try:
        self.server.stop()
      except Exception:
        pass
      self.server = None

  def _setup_id(self) -> str:
    return setup_id_for_serial(self.serial)

  def _protocol(self, *, send: Callable[[int, bytes], None], disconnect: Callable[[int], None]) -> SetupProtocol:
    return SetupProtocol(
      serial=self.serial, hardware="mici" if self._is_mici() else "tici", keeper=self.keeper,
      send=send, disconnect=disconnect, dispatch=self._request, accepts_code=self._accepts_code,
      clock=time.monotonic, later=_later, spawn=_spawn, random_bytes=secrets.token_bytes)

  def _accepts_code(self) -> bool:
    return time.monotonic() < self._code_shown_until and self.snapshot()["install_state"] in CODE_STATES

  def _request(self, method: str, params: dict) -> Any:
    if method not in SETUP_METHODS:
      raise ValueError(f"method_not_allowed:{method}")
    return self._dispatch(method, params)

  def snapshot(self) -> dict[str, Any]:
    phone_active = self.phone_active
    with self._lock:
      return {
        "phone_active": phone_active,
        "install_state": self.install_state,
        "install_percent": self.install_percent,
        "install_error": self.install_error,
        "osFrom": self.os_from,
        "osTo": self.os_to,
      }

  def set_install_progress(self, state: str, percent: int = 0, error: str = "",
                           os_from: str | None = None, os_to: str | None = None) -> None:
    with self._lock:
      self.install_state = state
      self.install_percent = int(percent)
      self.install_error = error
      if os_from is not None:
        self.os_from = os_from
      if os_to is not None:
        self.os_to = os_to
      cur_from, cur_to = self.os_from, self.os_to
    if self.server is not None:
      self.server.set_install_in_progress(state in ("downloading", "os_updating", "installing", "rebooting"))
      self.server.refresh_advertisement()
      self.server.protocol.notify_event({
        "event": "installProgress", "state": state, "percent": int(percent), "error": error,
        "osFrom": cur_from, "osTo": cur_to,
      })

  def _dispatch(self, method: str, params: dict) -> Any:
    if method == "ping":
      return {"ok": True}
    if method == "getSetupInfo":
      return self._setup_info()
    if method == "scanWifi":
      return {"networks": self._scan_wifi()}
    if method == "connectWifi":
      return self._connect_wifi(str(params.get("ssid") or ""), str(params.get("password") or ""))
    if method == "forgetWifi":
      return self._forget_wifi(str(params.get("ssid") or ""))
    if method == "getNetworkStatus":
      return self._network_status()
    if method == "startInstall":
      return self._start_install(str(params.get("channel") or "release"))
    if method == "getInstallProgress":
      s = self.snapshot()
      return {"state": s["install_state"], "percent": s["install_percent"], "error": s["install_error"],
              "osFrom": s["osFrom"], "osTo": s["osTo"]}
    if method == "confirmOsUpdate":
      self.os_update.confirm()
      return {"confirmed": True}
    if method == "declineOsUpdate":
      self.os_update.decline()
      return {"declined": True}
    raise ValueError(f"method_not_allowed:{method}")

  def _setup_info(self) -> dict[str, Any]:
    cellular = self._cellular_status()
    net = self._network_status()
    voltage_ok = True
    try:
      v = self.hardware.get_voltage() if self.hardware else None
      if v is not None:
        voltage_ok = v > 8_000
    except Exception:
      pass
    hw = "mici" if self._is_mici() else "tici"
    return {
      "serial": self.serial,
      "setupId": self._setup_id(),
      "hardware": hw,
      "version": self.version,
      "voltageOk": voltage_ok,
      "cellular": cellular,
      "wifiConnected": net["wifiConnected"],
      "internetReachable": net["internetReachable"],
    }

  def _is_mici(self) -> bool:
    try:
      return getattr(self.hardware, "get_device_type", lambda: "")() == "mici"
    except Exception:
      return False

  def _scan_wifi(self) -> list[dict[str, Any]]:
    if self.wifi is None:
      return []
    try:
      self.wifi.set_active(True)
    except Exception:
      pass
    nets = []
    try:
      for n in self.wifi.get_networks():
        nets.append({
          "ssid": n.ssid,
          "strength": int(n.strength),
          "security": int(n.security_type),
          "connected": bool(n.is_connected),
          "saved": bool(n.is_saved),
        })
    except Exception:
      pass
    return strongest(nets)

  def _connect_wifi(self, ssid: str, password: str) -> dict[str, Any]:
    if not ssid:
      return {"success": False, "error": "missing_ssid"}
    if self.wifi is None:
      return {"success": False, "error": "wifi_unavailable"}
    try:
      self.wifi.connect_to_network(ssid, password)
      return {"success": True}
    except Exception as e:
      return {"success": False, "error": str(e)}

  def _forget_wifi(self, ssid: str) -> dict[str, Any]:
    if self.wifi is None:
      return {"success": False, "error": "wifi_unavailable"}
    try:
      self.wifi.forget_connection(ssid)
      return {"success": True}
    except Exception as e:
      return {"success": False, "error": str(e)}

  def _cellular_status(self) -> dict[str, Any]:
    present = False
    active = False
    operator = None
    try:
      if self.hardware is not None and hasattr(self.hardware, "get_network_type"):
        from iqpilot.system.hardware.tici.hardware import NetworkType
        nt = self.hardware.get_network_type()
        active = nt in (NetworkType.cell2G, NetworkType.cell3G, NetworkType.cell4G, NetworkType.cell5G)
        present = active
      if self.hardware is not None and hasattr(self.hardware, "get_sim_info"):
        sim = self.hardware.get_sim_info()
        present = present or bool(sim and sim.get("sim_id"))
        operator = (sim or {}).get("network_type")
    except Exception:
      pass
    return {"present": present, "active": active, "operator": operator}

  def _network_status(self) -> dict[str, Any]:
    wifi_connected = False
    ssid = None
    try:
      if self.wifi is not None:
        for n in self.wifi.get_networks():
          if n.is_connected:
            wifi_connected = True
            ssid = n.ssid
            break
    except Exception:
      pass
    cellular = self._cellular_status()
    internet = False
    try:
      urllib.request.urlopen(NETWORK_CHECK_URL, timeout=3)
      internet = True
    except Exception:
      internet = False
    return {
      "wifiConnected": wifi_connected,
      "ssid": ssid,
      "cellularActive": cellular["active"],
      "internetReachable": internet,
    }

  def _start_install(self, channel: str) -> dict[str, Any]:
    if channel not in IQPILOT_CHANNELS:
      return {"started": False, "error": "invalid_channel"}
    net = self._network_status()
    if not net["internetReachable"]:
      return {"started": False, "error": "no_internet"}
    try:
      self.set_install_progress("downloading", 0)
      self.on_start_install(IQPILOT_CHANNELS[channel])
      return {"started": True, "channel": channel}
    except Exception as e:
      self.set_install_progress("failed", 0, str(e))
      return {"started": False, "error": str(e)}
