#!/usr/bin/env python3
import hashlib
import itertools
import json
import queue
import struct
import threading
from collections import deque
from collections.abc import Callable

from iqpilot.system.bluetooth.gatt import Characteristic, Service
from iqpilot.system.bluetooth.service import BleService
from iqpilot.system.ui.lib import setup_session
from iqpilot.system.ui.lib.setup_session import setup_id_for_serial


SETUP_SERVICE_UUID = "73f2c700-5e40-4d0d-8b7f-fde61f729100"
OLD_CONTROL_UUID = "73f2c701-5e40-4d0d-8b7f-fde61f729100"
OLD_REQUEST_UUID = "73f2c702-5e40-4d0d-8b7f-fde61f729100"
OLD_RESPONSE_UUID = "73f2c703-5e40-4d0d-8b7f-fde61f729100"
IN_UUID = "73f2c704-5e40-4d0d-8b7f-fde61f729100"
OUT_UUID = "73f2c705-5e40-4d0d-8b7f-fde61f729100"

OLD_REFUSAL = "Please update the app, or finish setup on the device's screen."
OLD_MESSAGE_LIMIT = 1024
EVENT_QUEUE_LIMIT = 512
TICK_S = 0.2


def setup_address(serial: str) -> str:
  raw = bytearray(hashlib.sha256(f"konn3kt-bdaddr-setup-v2:{serial}".encode()).digest()[:6])
  raw[0] |= 0xC0
  return ":".join(f"{x:02X}" for x in raw)


class SetupBleServer:
  def __init__(self, *, serial: str, protocol_factory: Callable[..., setup_session.SetupProtocol]):
    self.serial = serial
    self.setup_id = setup_id_for_serial(serial)
    self.local_name = f"IQSetup-{serial[-6:]}"
    self.protocol = protocol_factory(send=self._send, disconnect=self._disconnect)
    self.running = False
    self._install_in_progress = False
    self._service = None
    self._conns: dict[int, object] = {}
    self._links: dict[int, int] = {}
    self._link_ids = itertools.count(1)
    self._gone: deque[int] = deque()
    self._old: dict[int, bytes] = {}
    self._events: queue.Queue = queue.Queue(EVENT_QUEUE_LIMIT)
    self._stopped = threading.Event()
    self._out = Characteristic(OUT_UUID, ("notify",))
    self._old_control = Characteristic(OLD_CONTROL_UUID, ("write", "notify"), on_write=self._on_old)
    self._characteristics = [
      self._old_control,
      Characteristic(OLD_REQUEST_UUID, ("write", "write-without-response"), on_write=lambda c, v: None),
      Characteristic(OLD_RESPONSE_UUID, ("notify",)),
      Characteristic(IN_UUID, ("write",), on_write=self._on_in),
      self._out,
    ]

  def start(self) -> None:
    if self.running:
      return
    service = BleService(self.local_name, [Service(SETUP_SERVICE_UUID, self._characteristics)],
                         address_seed=self.serial, address=setup_address(self.serial), request_bonding=False, pairing=False)
    service.on_connected = self._connected
    service.on_disconnected = self._disconnected
    service.start()
    self._service = service
    self.running = True
    self._stopped.clear()
    threading.Thread(target=self._loop, name="setup_session", daemon=True).start()
    self.refresh_advertisement()
    service.peripheral.start()

  def stop(self) -> None:
    service, self._service = self._service, None
    self.running = False
    self._stopped.set()
    if service is not None:
      try:
        service.stop()
      except Exception:
        pass

  def flush(self) -> None:
    self._events.join()
    self._reap()

  def _reap(self) -> None:
    while self._gone:
      try:
        link = self._gone.popleft()
      except IndexError:
        return
      self.protocol.disconnected(link)

  def _loop(self) -> None:
    while not self._stopped.is_set():
      try:
        action, args = self._events.get(timeout=TICK_S)
      except queue.Empty:
        self._reap()
        self.protocol.tick()
        continue
      try:
        self._reap()
        action(*args)
        self.protocol.tick()
      except Exception as e:
        print(f"[setup_ble] session error: {type(e).__name__}")
      finally:
        self._events.task_done()

  def _enqueue(self, conn, action: Callable, *args) -> None:
    try:
      self._events.put_nowait((action, args))
    except queue.Full:
      threading.Thread(target=self._drop, args=(conn,), daemon=True).start()

  def _connected(self, conn) -> None:
    link = next(self._link_ids)
    self._conns[link] = conn
    self._links[conn.handle] = link
    self._enqueue(conn, self._opened, link, conn)

  def _opened(self, link: int, conn) -> None:
    if link in self._conns:
      self.protocol.connected(link, lambda: conn.att_mtu)

  def _on_in(self, conn, fragment: bytes) -> None:
    link = self._links.get(conn.handle)
    if link is not None:
      self._enqueue(conn, self.protocol.received, link, fragment)

  def _disconnected(self, conn, reason: int) -> None:
    link = self._links.pop(conn.handle, None)
    self._old.pop(conn.handle, None)
    if link is not None:
      self._conns.pop(link, None)
      self._gone.append(link)

  def _drop(self, conn) -> None:
    service = self._service
    if service is not None:
      service.hci.disconnect(conn)

  def _disconnect(self, link: int) -> None:
    conn = self._conns.get(link)
    if conn is not None:
      self._drop(conn)

  def _notify(self, characteristic: Characteristic, conn, fragment: bytes) -> None:
    service = self._service
    if service is None or service.peripheral is None:
      return
    try:
      service.peripheral.gatt.notify(characteristic, fragment, conn)
    except Exception:
      pass

  def _send(self, link_id: int, fragment: bytes) -> None:
    conn = self._conns.get(link_id)
    if conn is not None:
      self._notify(self._out, conn, fragment)

  def _on_old(self, conn, fragment: bytes) -> None:
    header = setup_session.FRAGMENT_HEADER
    if len(fragment) < header.size:
      return
    total, index, count = header.unpack_from(fragment)
    collected = (self._old.pop(conn.handle, b"") if index else b"") + fragment[header.size:]
    if total > OLD_MESSAGE_LIMIT or len(collected) > OLD_MESSAGE_LIMIT:
      return
    if index + 1 < count:
      self._old[conn.handle] = collected
      return
    try:
      kind = json.loads(collected[:total])["type"]
    except (ValueError, KeyError, TypeError, RecursionError):
      return
    if kind == "hello":
      reply = json.dumps({"type": "error", "error": OLD_REFUSAL}, separators=(",", ":")).encode()
      self._notify(self._old_control, conn, struct.pack(">IHH", len(reply), 0, 1) + reply)

  def set_install_in_progress(self, active: bool) -> None:
    self._install_in_progress = bool(active)

  def _service_data(self) -> bytes:
    flags = 0x01 | (0x02 if self._install_in_progress else 0x00)
    return bytes([setup_session.VERSION, flags]) + bytes.fromhex(self.setup_id)

  def refresh_advertisement(self):
    service = self._service
    if service is None or service.peripheral is None:
      return
    peripheral = service.peripheral
    peripheral.set_advertisement(service_data=(0xFE01, self._service_data()), name_in_scan_rsp=True)
    if peripheral.advertising:
      try:
        peripheral._advertise(False)
        peripheral._advertise(True)
      except Exception:
        pass
