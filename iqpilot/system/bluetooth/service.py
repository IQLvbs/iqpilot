# Copyright (c) 2026 IQ.Lvbs. All rights reserved. https://iqlvbs.com/terms
from __future__ import annotations

import json
import math
import re
import os
import socket
import struct
import threading
import time
from collections.abc import Callable
from pathlib import Path

from iqpilot.system.bluetooth import hci as H
from iqpilot.system.bluetooth.central import Central
from iqpilot.system.bluetooth.gatt import Service
from iqpilot.system.bluetooth.peripheral import Peripheral, static_random_address
from iqpilot.system.bluetooth.smp import BondStore

RUN_DIR = Path("/run/iq-bluetooth")
SOCK_PATH = RUN_DIR / "sock"
STATE_PATH = RUN_DIR / "state.json"
MAX_API_CLIENTS = 16
MAX_SCAN_ADDRESSES = 512
SCAN_PRIORITY_SERVICE = "00000211-b2d1-43f0-9b88-960cebf8b91e"
SCAN_PRIORITY_NAME = re.compile(r"S[0-9a-fA-F]{16}C")
SOL_LOCAL = 0
LOCAL_PEERCRED = 0x001


def peer_uid(conn: socket.socket) -> int | None:
  try:
    if hasattr(socket, "SO_PEERCRED"):
      _pid, uid, _gid = struct.unpack("3i", conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i")))
      return uid
    raw = conn.getsockopt(SOL_LOCAL, LOCAL_PEERCRED, 76)
    return struct.unpack_from("I", raw, 4)[0]
  except (OSError, struct.error):
    return None


def scan_priority(name: str, uuids: list) -> bool:
  return bool(SCAN_PRIORITY_NAME.fullmatch(name or "")) or SCAN_PRIORITY_SERVICE in [str(u).lower() for u in uuids]


def api_client_allowed(uid: int | None) -> bool:
  return uid is not None and uid in (0, os.geteuid())


class BleService:
  def __init__(self, local_name: str, services: list[Service], address_seed: str, address: str | None = None, request_bonding: bool = False,
               pairing: bool = True):
    self.request_bonding = request_bonding
    self.pairing = pairing
    self.local_name = local_name
    self.services = services
    self.address = address or static_random_address(address_seed)
    self.hci = H.Hci(0)
    self.store = BondStore()
    self.peripheral: Peripheral | None = None
    self.central: Central | None = None
    self._central_lock = threading.Lock()
    self.on_connected: Callable[[H.Connection], None] | None = None
    self.on_disconnected: Callable[[H.Connection, int], None] | None = None
    self.on_bonded: Callable[[H.Connection, str], None] | None = None
    self._reports: dict[str, dict] = {}
    self._client_address: dict[int, str] = {}
    self._scan_lock = threading.Lock()
    self._api_clients = threading.BoundedSemaphore(MAX_API_CLIENTS)
    self._server: socket.socket | None = None
    self._stop = threading.Event()
    self.started = 0.0

  def start(self) -> None:
    self.hci.open()
    try:
      self.peripheral = Peripheral(self.hci, self.local_name, self.services, address=self.address, bond_store=self.store,
                                   pairing=self.pairing)
      self.peripheral.request_bonding = self.request_bonding
      self.peripheral.on_connected = self._connected
      self.peripheral.on_disconnected = self._disconnected
      self.peripheral.on_bonded = self._bonded
      self.central = Central(self.hci)
      self.central.own_addr = self.address
      self.started = time.monotonic()
      self._start_api()
      self.publish()
      threading.Thread(target=self._heartbeat, name="iq-bluetooth-state", daemon=True).start()
    except Exception:
      if self.central is not None:
        self.central.close()
      self.hci.close()
      raise

  def _heartbeat(self) -> None:
    while not self._stop.wait(10.0):
      self.publish()

  def stop(self) -> None:
    self._stop.set()
    if self.central is not None:
      try:
        self.central.close()
      except H.HciError:
        pass
    if self.peripheral is not None:
      try:
        self.peripheral.stop()
      except H.HciError:
        pass
    if self._server is not None:
      try:
        self._server.close()
      except OSError:
        pass
    self.hci.close()
    self.publish(closed=True)

  def _connected(self, conn: H.Connection) -> None:
    self._client_address[conn.handle] = (self.peripheral.identity(conn) if self.peripheral else None) or conn.addr
    if self.on_connected is not None:
      self.on_connected(conn)
    self.publish()

  def _disconnected(self, conn: H.Connection, reason: int) -> None:
    self._client_address.pop(conn.handle, None)
    if self.on_disconnected is not None:
      self.on_disconnected(conn, reason)
    self.publish()

  def _bonded(self, conn: H.Connection, identity: str) -> None:
    if self.on_bonded is not None:
      self.on_bonded(conn, identity)
    self.publish()

  def connections(self) -> list[dict]:
    out = []
    for c in list(self.hci.connections.values()):
      if c.role == 0:
        continue
      identity = self.peripheral.identity(c) if self.peripheral else None
      out.append({"address": c.addr, "addressType": c.addr_type, "identity": identity, "handle": c.handle, "encrypted": c.encrypted,
                  "mtu": c.att_mtu, "interval_ms": c.interval * 1.25, "phy": {1: "1M", 2: "2M", 3: "Coded"}.get(c.tx_phy, str(c.tx_phy)), "since": c.opened})
    return out

  def device_properties(self, address: str) -> dict:
    conn = next((c for c in self.hci.connections.values() if c.addr == address), None)
    identity = (self.peripheral.identity(conn) if (conn is not None and self.peripheral) else None) or self.store.identity_for(address, 1) or address
    bonded = identity in self.store.bonds
    if conn is not None:
      identity = self._client_address.get(conn.handle, identity)
    rec = self.store.bonds.get(identity, {})
    return {"Address": identity, "ActiveAddress": address, "Paired": bonded, "Bonded": bonded, "Trusted": bonded,
            "Connected": conn is not None, "Name": rec.get("name", ""), "Alias": rec.get("alias", "")}

  def known_devices(self) -> list[dict]:
    live = {d["identity"] or d["address"]: d for d in self.connections()}
    out = []
    for identity, rec in list(self.store.bonds.items()):
      out.append({"address": identity, "name": rec.get("name", ""), "alias": rec.get("alias", ""), "icon": "", "paired": True,
                  "bonded": True, "trusted": True, "connected": identity in live, "blocked": False, "legacyPairing": False})
    for identity, d in live.items():
      if identity not in self.store.bonds:
        out.append({"address": d["address"], "name": "", "alias": "", "icon": "", "paired": False, "bonded": False, "trusted": False,
                    "connected": True, "blocked": False, "legacyPairing": False})
    return out

  def scan(self, seconds: float = 4.0, active: bool = False) -> list[dict]:
    if self.hci.connections:
      seconds = min(seconds, 2.0)
    with self._scan_lock:
      self._reports = {}
      self.hci.on_adv_report = self._report
      if self.hci.ext_adv:
        self.hci.command(H.OP_LE_SET_EXT_SCAN_PARAMS, struct.pack("<BBBBHH", 0, 0, 0x01, 1 if active else 0, 1024, 48))
        self.hci.command(H.OP_LE_SET_EXT_SCAN_ENABLE, struct.pack("<BBHH", 1, 0, 0, 0))
      else:
        self.hci.command(H.OP_LE_SET_SCAN_PARAMS, struct.pack("<BHHBB", 1 if active else 0, 1024, 48, 0, 0))
        self.hci.command(H.OP_LE_SET_SCAN_ENABLE, bytes([1, 0]))
      try:
        time.sleep(seconds)
      finally:
        try:
          if self.hci.ext_adv:
            self.hci.command(H.OP_LE_SET_EXT_SCAN_ENABLE, struct.pack("<BBHH", 0, 0, 0, 0))
          else:
            self.hci.command(H.OP_LE_SET_SCAN_ENABLE, bytes([0, 0]))
        except H.HciError:
          pass
        self.hci.on_adv_report = None
      return sorted(self._reports.values(), key=lambda r: -r["rssi"])

  def _report(self, raw: dict) -> None:
    r = H.parse_adv_data(raw["data"])
    r.update({"addr": raw["addr"], "addr_type": raw["addr_type"], "rssi": raw["rssi"]})
    prev = self._reports.get(r["addr"], {})
    if r["addr"] not in self._reports and len(self._reports) >= MAX_SCAN_ADDRESSES:
      priority = [a for a, d in self._reports.items() if scan_priority(d.get("name", ""), d.get("uuids", []))]
      pool = [a for a in self._reports if a not in priority] or list(self._reports)
      if len(pool) == len(self._reports) and priority and not scan_priority(r["name"] or "", r["uuids"]):
        return
      weakest = min(pool, key=lambda a: self._reports[a]["rssi"])
      del self._reports[weakest]
    self._reports[r["addr"]] = {"address": r["addr"], "addressType": r["addr_type"], "name": r["name"] or prev.get("name", ""),
                                "rssi": r["rssi"], "manufacturer": {str(k): v.hex() for k, v in r["manufacturer"].items()} or prev.get("manufacturer", {}),
                                "serviceData": {f"{k:04x}": v.hex() for k, v in r["service_data"].items()} or prev.get("serviceData", {}),
                                "uuids": r["uuids"] or prev.get("uuids", []), "seen": time.time()}

  def forget(self, address: str) -> bool:
    identity = self.store.identity_for(address, 1) or address
    existed = identity in self.store.bonds
    self.store.forget(identity)
    for c in list(self.hci.connections.values()):
      if c.addr == address or (self.peripheral and self.peripheral.identity(c) == identity):
        self.hci.disconnect(c)
    self.publish()
    return existed

  def disconnect(self, address: str) -> bool:
    for c in list(self.hci.connections.values()):
      if c.addr == address or (self.peripheral and self.peripheral.identity(c) == address):
        self.hci.disconnect(c)
        return True
    return False

  def tune(self, address: str, min_interval: int, max_interval: int, latency: int, timeout: int) -> bool:
    conn = next((c for c in self.hci.connections.values() if c.addr == address), None)
    if conn is None or self.peripheral is None:
      return False
    try:
      self.peripheral.update_connection(conn, min_interval, max_interval, latency, timeout)
      self.hci.command(H.OP_LE_SET_DATA_LENGTH, struct.pack("<HHH", conn.handle, 251, 2120))
      return True
    except H.HciError:
      return False

  def snapshot(self) -> dict:
    return {"available": True, "controller": {"address": self.address, "publicAddress": self.hci.bd_addr, "name": self.local_name, "alias": self.local_name,
                                             "powered": True, "discoverable": bool(self.peripheral and self.peripheral.advertising), "pairable": True,
                                             "discovering": self._scan_lock.locked(), "currentSettings": [], "roles": ["peripheral", "central"], "addressType": "random", "bluetooth": "5.0" if self.hci.ext_adv else "4.2", "phy2m": self.hci.phy_2m},
            "connections": self.connections(), "devices": self.known_devices(), "services": [s.uuid for s in self.services], "updated": time.time()}

  def publish(self, closed: bool = False) -> None:
    try:
      RUN_DIR.mkdir(parents=True, exist_ok=True)
      st = self.snapshot() if not closed else {"available": False, "updated": time.time()}
      tmp = STATE_PATH.with_suffix(".tmp")
      tmp.write_text(json.dumps(st))
      os.chmod(tmp, 0o644)
      tmp.replace(STATE_PATH)
    except OSError:
      pass

  def _start_api(self) -> None:
    RUN_DIR.mkdir(parents=True, exist_ok=True)
    try:
      SOCK_PATH.unlink()
    except FileNotFoundError:
      pass
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.bind(str(SOCK_PATH))
    os.chmod(SOCK_PATH, 0o666)
    s.listen(8)
    s.settimeout(0.5)
    self._server = s
    threading.Thread(target=self._serve, name="iq-bluetooth-api", daemon=True).start()

  def _serve(self) -> None:
    while not self._stop.is_set():
      try:
        conn, _ = self._server.accept()
      except (socket.timeout, OSError):
        continue
      if not api_client_allowed(peer_uid(conn)):
        conn.close()
        continue
      if not self._api_clients.acquire(blocking=False):
        try:
          conn.sendall((json.dumps({"ok": False, "error": "Bluetooth API busy"}) + "\n").encode())
        except OSError:
          pass
        conn.close()
        continue
      threading.Thread(target=self._handle_client, args=(conn,), daemon=True).start()

  def _handle_client(self, conn: socket.socket) -> None:
    try:
      self._handle(conn)
    finally:
      self._api_clients.release()

  @staticmethod
  def _duration(value, maximum: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or not 0 <= value <= maximum:
      raise ValueError(f"duration must be in 0..{maximum}")
    return float(value)

  def _tesla_request(self, req: dict) -> dict:
    if self.central is None:
      raise RuntimeError("Bluetooth service not ready")
    if not self._central_lock.acquire(timeout=1.0):
      raise RuntimeError("Tesla transport busy")
    try:
      op = req["op"]
      if op == "tesla_connect":
        address = req.get("address", "")
        address_type = req.get("addressType", 0)
        timeout = self._duration(req.get("timeout", 10.0), 10.0)
        if not isinstance(address, str) or re.fullmatch(r"(?:[0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}", address) is None:
          raise ValueError("invalid Bluetooth address")
        if type(address_type) is not int or address_type not in (0, 1):
          raise ValueError("invalid Bluetooth address type")
        if timeout == 0:
          raise ValueError("connect timeout must be positive")
        if not self._scan_lock.acquire(timeout=5.0):
          raise RuntimeError("Bluetooth scan busy")
        try:
          conn = self.central.connect(address, address_type, timeout)
          try:
            self.central.configure_tesla()
          except BaseException:
            self.central.disconnect()
            raise
          return {"ok": True, "address": conn.addr, "mtu": conn.att_mtu, "handle": conn.handle}
        finally:
          self._scan_lock.release()
      if op == "tesla_write":
        data = req.get("data", "")
        if not isinstance(data, str) or not 2 <= len(data) <= 8192 or len(data) % 2 or re.fullmatch(r"[0-9a-fA-F]+", data) is None:
          raise ValueError("data must be 1..4096 bytes encoded as hex")
        self.central.write_tesla(bytes.fromhex(data))
        return {"ok": True}
      if op == "tesla_read":
        timeout = self._duration(req.get("wait", req.get("timeout", 0.0)), 5.0)
        return {"ok": True, "notifications": [value.hex() for value in self.central.read_tesla(timeout)]}
      if op == "tesla_disconnect":
        self.central.disconnect()
        return {"ok": True}
      raise ValueError("unsupported Tesla operation")
    finally:
      self._central_lock.release()

  def _handle(self, conn: socket.socket) -> None:
    try:
      conn.settimeout(30.0)
      line = b""
      while not line.endswith(b"\n"):
        chunk = conn.recv(4096)
        if not chunk:
          return
        line += chunk
        if len(line) > 16384:
          raise ValueError("Bluetooth request exceeds 16384 bytes")
      req = json.loads(line)
      if not isinstance(req, dict):
        raise ValueError("Bluetooth request must be an object")
      op = req.get("op")
      if op in ("tesla_connect", "tesla_write", "tesla_read", "tesla_disconnect"):
        resp = self._tesla_request(req)
      elif op == "state":
        resp = {"ok": True, **self.snapshot()}
      elif op == "scan":
        devices = self.scan(self._duration(req.get("seconds", 4.0), 10.0), bool(req.get("active", False)))
        resp = {"ok": True, "devices": devices}
      elif op == "forget":
        resp = {"ok": self.forget(str(req.get("address", "")))}
      elif op == "disconnect":
        resp = {"ok": self.disconnect(str(req.get("address", "")))}
      elif op == "tune":
        resp = {"ok": self.tune(str(req.get("address", "")), int(req.get("min", 24)), int(req.get("max", 40)), int(req.get("latency", 0)), int(req.get("timeout", 500)))}
      elif op == "device":
        resp = {"ok": True, **self.device_properties(str(req.get("address", "")))}
      else:
        resp = {"ok": False, "error": f"unknown op {op}"}
      conn.sendall((json.dumps(resp) + "\n").encode())
    except Exception as e:
      try:
        conn.sendall((json.dumps({"ok": False, "error": str(e)}) + "\n").encode())
      except OSError:
        pass
    finally:
      conn.close()
