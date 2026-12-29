# Copyright (c) 2026 IQ.Lvbs. All rights reserved. https://iqlvbs.com/terms
from __future__ import annotations

import atexit
import json
import os
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from enum import IntEnum
from iqpilot.system.daemon_client import exchange, read_state
from iqpilot.system.network.hotspot import configured_hotspot_ssid, default_hotspot_ssid, normalize_hotspot_ssid, param
from iqpilot.common.realtime import config_background_thread, place_worker
from iqpilot.system.modem.line_status import line_active, metered_locked

SOCK_PATH = "/run/iq-network/sock"
STATE_PATH = "/run/iq-network/state.json"


def available() -> bool:
  return os.path.exists(SOCK_PATH)


def state(max_age: float = 10.0) -> dict | None:
  return read_state(STATE_PATH, max_age)


def request(op: str, timeout: float = 10.0, **kwargs) -> dict:
  try:
    buf = exchange(SOCK_PATH, timeout, {"op": op, **kwargs})
    return json.loads(buf.decode() or "{}")
  except (OSError, ValueError) as e:
    return {"ok": False, "error": str(e)}


try:
  from iqpilot.common.params import Params
except Exception:
  Params = None

CONNECT_TIMEOUT = 25.0
FORGET_TIMEOUT = 5.0
IP_ERRORS = {"NO_DHCP": "no_ip", "NO_GATEWAY": "no_internet", "BAD_CONFIG": "bad_password"}


def classify_connect_failure(st: dict, ssid: str) -> str:
  err = st.get("last_error", {}).get(ssid, "")
  if err in IP_ERRORS:
    return IP_ERRORS[err]
  if err:
    return "auth_failed"
  seen = next((n for n in st.get("networks", []) if n.get("ssid") == ssid), None)
  if seen is None or not (seen.get("bssid") or seen.get("in_range")):
    return "not_in_range"
  return "timeout"


def normalize_ssid(ssid: str) -> str:
  return ssid.replace("’", "'")


class SecurityType(IntEnum):
  OPEN = 0
  WPA = 1
  WPA2 = 2
  WPA3 = 3
  UNSUPPORTED = 4


class MeteredType(IntEnum):
  UNKNOWN = 0
  YES = 1
  NO = 2


_SECURITY = {"open": SecurityType.OPEN, "wpa": SecurityType.WPA2, "wpa3": SecurityType.WPA3, "unsupported": SecurityType.UNSUPPORTED}


@dataclass(frozen=True)
class Network:
  ssid: str
  strength: int
  is_connected: bool
  security_type: SecurityType
  is_saved: bool
  ip_address: str = ""
  in_range: bool = True


def wifi_network_sort_key(network: Network, network_missing: bool = False) -> tuple[int, int]:
  if network.is_connected:
    return (0, 0)
  if network_missing or network.strength <= 0:
    return (2, 0)
  return (1, -network.strength)


class NetworkClient:
  def __init__(self):
    self._networks: list[Network] = []
    self._active = True
    self._exit = False
    self._connecting_to_ssid = ""
    self._connect_started = 0.0
    self._connect_errors: dict[str, str] = {}
    self._ipv4_address = ""
    self._current_network_metered = MeteredType.UNKNOWN
    self._tethering_password = ""
    self._scanning = False
    self._tethering_active = False
    self._tethering_ssid = ""
    self._tethering_ssid_setting = configured_hotspot_ssid()
    self._default_tethering_ssid = default_hotspot_ssid(param("DongleId"))
    self._last_connected_ssid = ""
    self._callback_queue: list[Callable] = []
    self._need_auth: list[Callable[[str], None]] = []
    self._connect_failed: list[Callable[[str], None]] = []
    self._activated: list[Callable[[], None]] = []
    self._forgotten: list[Callable[[], None]] = []
    self._networks_updated: list[Callable[[list[Network]], None]] = []
    self._disconnected: list[Callable[[], None]] = []
    self._lock = threading.Lock()
    self._thread = threading.Thread(target=self._poll_loop, daemon=True)
    self._thread.start()
    atexit.register(self.stop)

  def stop(self):
    self._exit = True

  def add_callbacks(self, need_auth: Callable[[str], None] | None = None, activated: Callable[[], None] | None = None,
                    forgotten: Callable[[], None] | None = None, networks_updated: Callable[[list[Network]], None] | None = None,
                    disconnected: Callable[[], None] | None = None, connect_failed: Callable[[str], None] | None = None):
    if need_auth:
      self._need_auth.append(need_auth)
    if connect_failed:
      self._connect_failed.append(connect_failed)
    if activated:
      self._activated.append(activated)
    if forgotten:
      self._forgotten.append(forgotten)
    if networks_updated:
      self._networks_updated.append(networks_updated)
    if disconnected:
      self._disconnected.append(disconnected)

  def get_networks(self) -> list[Network]:
    with self._lock:
      return list(self._networks)

  @property
  def ipv4_address(self) -> str:
    return self._ipv4_address

  @property
  def current_network_metered(self) -> MeteredType:
    return self._current_network_metered

  @property
  def tethering_password(self) -> str:
    return self._tethering_password

  @property
  def tethering_ssid_setting(self) -> str:
    return self._tethering_ssid_setting

  @property
  def default_tethering_ssid(self) -> str:
    return self._default_tethering_ssid

  @property
  def tethering_ssid(self) -> str:
    return self.tethering_ssid_setting or self.default_tethering_ssid

  @property
  def is_scanning(self) -> bool:
    return self._scanning

  def _enqueue_callbacks(self, cbs, *args):
    with self._lock:
      for cb in cbs:
        self._callback_queue.append(lambda cb=cb: cb(*args))

  def process_callbacks(self):
    with self._lock:
      queue, self._callback_queue = self._callback_queue, []
    for cb in queue:
      cb()

  def set_active(self, active: bool):
    self._active = active
    if active:
      request("scan")

  def _poll_loop(self):
    config_background_thread()
    while not self._exit:
      if self._active:
        try:
          self._update()
        except Exception:
          pass
      time.sleep(1.0)

  def _update(self):
    st = state()
    if st is None:
      return
    wifi = st.get("wifi", {})
    hotspot = st.get("hotspot", {})
    self._tethering_active = bool(hotspot.get("active"))
    self._tethering_ssid_setting = configured_hotspot_ssid()
    self._default_tethering_ssid = default_hotspot_ssid(param("DongleId"))
    self._tethering_ssid = hotspot.get("ssid", "") or self.tethering_ssid
    self._scanning = bool(st.get("scanning"))
    self._ipv4_address = wifi.get("ip", "") or ""
    try:
      with open("/data/params/d/IQTetheringPassword") as f:
        self._tethering_password = f.read().strip()
    except OSError:
      pass
    nets: list[Network] = []
    metered_now = MeteredType.UNKNOWN
    for n in st.get("networks", []):
      sec = _SECURITY.get(n.get("security"), SecurityType.WPA2)
      nets.append(Network(ssid=n["ssid"], strength=int(n.get("strength", 0)), is_connected=bool(n.get("connected")),
                          security_type=sec, is_saved=bool(n.get("saved")), ip_address=self._ipv4_address if n.get("connected") else "",
                          in_range=bool(n.get("in_range", n.get("bssid") or n.get("connected")))))
      if n.get("connected"):
        metered_now = {"yes": MeteredType.YES, "no": MeteredType.NO}.get(n.get("metered"), MeteredType.UNKNOWN)
    self._current_network_metered = metered_now
    connected_ssid = wifi.get("ssid", "") if wifi.get("connected") else ""
    if self._connecting_to_ssid:
      ssid = self._connecting_to_ssid
      err = st.get("last_error", {}).get(ssid, "")
      timed_out = time.monotonic() - self._connect_started > CONNECT_TIMEOUT
      if connected_ssid == ssid and (self._ipv4_address or "ip" not in wifi):
        self._connecting_to_ssid = ""
        self._connect_errors.pop(ssid, None)
        self._enqueue_callbacks(self._activated)
      elif err == "WRONG_KEY":
        self._connecting_to_ssid = ""
        request("forget", ssid=ssid)
        self._enqueue_callbacks(self._need_auth, ssid)
      elif err in IP_ERRORS or timed_out:
        self._connecting_to_ssid = ""
        self._connect_errors[ssid] = classify_connect_failure(st, ssid)
        self._enqueue_callbacks(self._connect_failed, ssid)
    elif connected_ssid and connected_ssid != self._last_connected_ssid:
      self._enqueue_callbacks(self._activated)
    if self._last_connected_ssid and not connected_ssid:
      self._enqueue_callbacks(self._disconnected)
    self._last_connected_ssid = connected_ssid
    shown = [(n.ssid, n.strength, n.is_connected, n.is_saved, n.in_range) for n in nets]
    changed = shown != [(n.ssid, n.strength, n.is_connected, n.is_saved, n.in_range) for n in self._networks]
    with self._lock:
      self._networks = nets
    if changed:
      self._enqueue_callbacks(self._networks_updated, nets)

  def _update_networks(self):
    self._update()

  def _request_scan(self):
    request("scan")
    self._scanning = True

  def _get_connections(self) -> dict[str, str]:
    return {n.ssid: n.ssid for n in self.get_networks() if n.is_saved}

  def connect_error(self, ssid: str) -> str:
    return self._connect_errors.get(ssid, "")

  def connect_to_network(self, ssid: str, password: str, hidden: bool = False, security_type: SecurityType | None = None):
    self._connecting_to_ssid = ssid
    self._connect_started = time.monotonic()
    self._connect_errors.pop(ssid, None)
    reply = request("connect", ssid=ssid, psk=password or None, hidden=hidden)
    if not reply.get("ok", True):
      self._connecting_to_ssid = ""
      self._connect_errors[ssid] = "bad_password" if reply.get("error") == "bad_config" else "daemon_unreachable"
      self._enqueue_callbacks(self._connect_failed, ssid)

  def forget_connection(self, ssid: str, block: bool = False):
    if block:
      self._forget(ssid)
    else:
      threading.Thread(target=self._forget, args=(ssid,), daemon=True).start()

  def _forget(self, ssid: str):
    request("forget", ssid=ssid)
    deadline = time.monotonic() + FORGET_TIMEOUT
    while time.monotonic() < deadline:
      st = state()
      if st is not None and not any(n.get("ssid") == ssid and n.get("saved") for n in st.get("networks", [])):
        break
      time.sleep(0.1)
    with self._lock:
      self._networks = [replace(n, is_saved=False) if n.ssid == ssid else n
                        for n in self._networks if n.ssid != ssid or n.strength > 0]
      nets = list(self._networks)
    self._enqueue_callbacks(self._networks_updated, nets)
    self._enqueue_callbacks(self._forgotten)

  def activate_connection(self, ssid: str, block: bool = False):
    self._connecting_to_ssid = ssid
    self._connect_started = time.monotonic()
    self._connect_errors.pop(ssid, None)
    request("activate", ssid=ssid)

  def disconnect_connection(self, ssid: str, block: bool = False):
    request("disconnect")

  def is_tethering_active(self) -> bool:
    return self._tethering_active

  def set_tethering_password(self, password: str):
    request("hotspot_password", password=password)
    self._tethering_password = password

  def set_tethering_ssid(self, ssid: str) -> bool:
    reply = request("hotspot_ssid", ssid=ssid)
    if not reply.get("ok"):
      return False
    self._tethering_ssid_setting = normalize_hotspot_ssid(ssid) or ""
    return True

  def set_tethering_active(self, active: bool):
    request("hotspot", active=active)
    self._tethering_active = active

  def set_current_network_metered(self, metered: MeteredType):
    request("set_metered", metered={MeteredType.YES: "yes", MeteredType.NO: "no"}.get(metered, "unknown"))
    self._current_network_metered = metered

  def update_gsm_settings(self, roaming: bool, apn: str, metered: bool):
    if Params is None:
      return
    p = Params()
    if not line_active():
      p.put_bool("GsmRoaming", roaming)
      p.put("GsmApn", apn)
    p.put_bool("GsmMetered", metered or metered_locked())


_ssid = ""
_lock = threading.Lock()
_thread: threading.Thread | None = None
REFRESH_SECONDS = 10.0


def _read_ssid() -> str:
  try:
    wifi = (state() or {}).get("wifi", {})
    return wifi.get("ssid", "") if wifi.get("connected") else ""
  except Exception:
    return ""


def _refresh_ssid() -> None:
  global _ssid
  place_worker()
  while True:
    name = _read_ssid()
    with _lock:
      _ssid = name
    time.sleep(REFRESH_SECONDS)


def current_ssid(on_wifi: bool) -> str:
  global _thread
  if not on_wifi:
    return ""
  if _thread is None:
    _thread = threading.Thread(target=_refresh_ssid, name="wifi_ssid", daemon=True)
    _thread.start()
  with _lock:
    return _ssid
