# Copyright (c) 2026 IQ.Lvbs. All rights reserved. https://iqlvbs.com/terms
from __future__ import annotations

import hashlib
import queue
import struct
import threading
import time
import traceback
from collections.abc import Callable

from iqpilot.system.bluetooth import hci as H
from iqpilot.system.bluetooth.gatt import GattServer, Service
from iqpilot.system.bluetooth.smp import BondStore, SecurityManager

SMP_PAIRING_FAILED = 0x05
SMP_PAIRING_NOT_SUPPORTED = 0x05
ATT_QUEUE_LIMIT = 256
L2CAP_COMMAND_REJECT = 0x01
L2CAP_CONN_PARAM_UPDATE_REQ = 0x12
L2CAP_CONN_PARAM_UPDATE_RSP = 0x13


def static_random_address(seed: str) -> str:
  raw = bytearray(hashlib.sha256(seed.encode()).digest()[:6])
  raw[0] |= 0xC0
  return ":".join(f"{b:02X}" for b in raw)


class Peripheral:
  def __init__(self, hci: H.Hci, local_name: str, services: list[Service], address: str | None = None, bond_store: BondStore | None = None,
               pairing: bool = True):
    self.hci = hci
    self.local_name = local_name
    self.pairing = pairing
    self.gatt = GattServer(hci, local_name, services)
    self.address = address
    own_le = H.parse_addr(address) if address else H.parse_addr(hci.bd_addr)
    self.smp = SecurityManager(own_le, 1 if address else 0, bond_store, send=self._send_smp, log=lambda m: None)
    self.on_bonded: Callable[[H.Connection, str], None] | None = None
    self.request_bonding = False
    self.smp.on_bonded = self._bonded
    hci.on_ltk_request = self.smp.ltk_for_connection if pairing else lambda conn: None
    hci.on_encryption_change = lambda c, on: self.smp.encryption_changed(c.handle, on)
    self.adv_data = b""
    self.scan_rsp = b""
    self.advertising = False
    self.on_connected: Callable[[H.Connection], None] | None = None
    self.on_disconnected: Callable[[H.Connection, int], None] | None = None
    self._lock = threading.Lock()
    self._want_advertising = False
    hci.on_connected = self._connected
    hci.on_disconnected = self._disconnected
    hci.on_acl = self._acl
    self._att_queue: queue.Queue[tuple[H.Connection, bytes] | None] = queue.Queue(ATT_QUEUE_LIMIT)
    threading.Thread(target=self._att_loop, name="iq-bluetooth-att", daemon=True).start()

  def set_advertisement(self, service_uuids: list[str] | None = None, service_data: tuple[int, bytes] | None = None,
                        manufacturer: tuple[int, bytes] | None = None, name_in_scan_rsp: bool = True) -> None:
    adv = H.adv_flags(0x06)
    if service_uuids:
      adv += H.adv_service_uuids128(service_uuids)
    if service_data is not None:
      adv += H.adv_service_data16(*service_data)
    if manufacturer is not None:
      adv += H.adv_manufacturer(*manufacturer)
    name = H.adv_local_name(self.local_name)
    if not name_in_scan_rsp and len(adv) + len(name) <= 31:
      adv += name
      self.scan_rsp = b""
    else:
      self.scan_rsp = name
    if len(adv) > 31:
      raise ValueError(f"advertising data {len(adv)} bytes > 31")
    self.adv_data = adv

  def start(self) -> None:
    if self.address:
      self.hci.command(H.OP_LE_SET_RANDOM_ADDRESS, H.parse_addr(self.address))
    try:
      self.hci.command(H.OP_LE_WRITE_SUGGESTED_DEFAULT_DATA_LENGTH, struct.pack("<HH", 251, 2120))
    except H.HciError:
      pass
    self._want_advertising = True
    self._advertise(True)

  def stop(self) -> None:
    self._want_advertising = False
    try:
      self._att_queue.put(None, timeout=1.0)
    except queue.Full:
      pass
    self._advertise(False)
    for conn in list(self.hci.connections.values()):
      self.hci.disconnect(conn)

  def _advertise(self, enable: bool) -> None:
    with self._lock:
      if enable == self.advertising:
        return
      own_type = 1 if self.address else 0
      if self.hci.ext_adv:
        if enable:
          params = struct.pack("<BH3s3sBBB6sBbBBBBB", 0x00, 0x0013, (0xA0).to_bytes(3, "little"), (0xF0).to_bytes(3, "little"),
                               0x07, own_type, 0x00, b"\0" * 6, 0x00, 0x7F, 0x01, 0x00, 0x01, 0x00, 0x00)
          self.hci.command(H.OP_LE_SET_EXT_ADV_PARAMS, params)
          if self.address:
            self.hci.command(H.OP_LE_SET_ADV_SET_RANDOM_ADDRESS, bytes([0x00]) + H.parse_addr(self.address))
          self.hci.command(H.OP_LE_SET_EXT_ADV_DATA, bytes([0x00, 0x03, 0x01, len(self.adv_data)]) + self.adv_data)
          self.hci.command(H.OP_LE_SET_EXT_SCAN_RSP_DATA, bytes([0x00, 0x03, 0x01, len(self.scan_rsp)]) + self.scan_rsp)
        try:
          self.hci.command(H.OP_LE_SET_EXT_ADV_ENABLE, bytes([1 if enable else 0, 0x01, 0x00, 0x00, 0x00, 0x00]))
        except H.HciError:
          if enable:
            raise
      else:
        if enable:
          self.hci.command(H.OP_LE_SET_ADV_PARAMS, struct.pack("<HHBBB6sBB", 0xA0, 0xF0, 0x00, own_type, 0, b"\0" * 6, 0x07, 0x00))
          self.hci.command(H.OP_LE_SET_ADV_DATA, bytes([len(self.adv_data)]) + self.adv_data.ljust(31, b"\0"))
          self.hci.command(H.OP_LE_SET_SCAN_RSP_DATA, bytes([len(self.scan_rsp)]) + self.scan_rsp.ljust(31, b"\0"))
        try:
          self.hci.command(H.OP_LE_SET_ADV_ENABLE, bytes([1 if enable else 0]))
        except H.HciError:
          if enable:
            raise
      self.advertising = enable

  def _send_smp(self, handle: int, pdu: bytes) -> None:
    conn = self.hci.connections.get(handle)
    if conn is not None:
      self.hci.send_acl(conn, H.L2CAP_CID_SMP, pdu)

  def _bonded(self, handle: int, identity: str) -> None:
    conn = self.hci.connections.get(handle)
    if conn is not None and self.on_bonded is not None:
      self.on_bonded(conn, identity)

  def identity(self, conn: H.Connection) -> str | None:
    return self.smp.identities.get(conn.handle)

  def _connected(self, conn: H.Connection) -> None:
    self.advertising = False
    if self.hci.phy_2m:
      threading.Thread(target=self._prefer_2m, args=(conn,), daemon=True).start()
    identity = self.smp.connection_opened(conn.handle, conn.addr, conn.addr_type)
    if self.request_bonding and identity is None:
      threading.Thread(target=self._security_request, args=(conn,), daemon=True).start()
    if self.on_connected is not None:
      self.on_connected(conn)
    threading.Thread(target=self._readvertise, daemon=True).start()

  def _prefer_2m(self, conn: H.Connection) -> None:
    time.sleep(0.3)
    if conn.handle in self.hci.connections:
      try:
        self.hci.command(H.OP_LE_SET_PHY, struct.pack("<HBBBH", conn.handle, 0x00, 0x02, 0x02, 0x0000))
      except H.HciError:
        pass

  def _security_request(self, conn: H.Connection) -> None:
    time.sleep(0.5)
    if conn.handle in self.hci.connections and not conn.encrypted:
      try:
        self.hci.send_acl(conn, H.L2CAP_CID_SMP, bytes([0x0B, 0x09]))
      except H.HciError:
        pass

  def _readvertise(self) -> None:
    time.sleep(0.2)
    if self._want_advertising:
      try:
        self._advertise(True)
      except H.HciError:
        pass

  def _disconnected(self, conn: H.Connection, reason: int) -> None:
    self.gatt.forget_connection(conn)
    self.smp.connection_closed(conn.handle)
    if self.on_disconnected is not None:
      self.on_disconnected(conn, reason)
    self._readvertise()

  def _acl(self, conn: H.Connection, cid: int, payload: bytes) -> None:
    if cid == H.L2CAP_CID_ATT:
      try:
        self._att_queue.put_nowait((conn, payload))
      except queue.Full:
        threading.Thread(target=self.hci.disconnect, args=(conn,), daemon=True).start()
    elif cid == H.L2CAP_CID_SMP and payload and not self.pairing:
      if payload[0] != SMP_PAIRING_FAILED:
        self.hci.send_acl(conn, cid, bytes([SMP_PAIRING_FAILED, SMP_PAIRING_NOT_SUPPORTED]))
    elif cid == H.L2CAP_CID_SMP and payload:
      self.smp.handle_pdu(conn.handle, H.parse_addr(conn.addr), conn.addr_type, payload)
    elif cid == H.L2CAP_CID_LE_SIGNALING and len(payload) >= 4:
      code, ident, length = struct.unpack_from("<BBH", payload, 0)
      if code == L2CAP_CONN_PARAM_UPDATE_REQ:
        self.hci.send_acl(conn, cid, struct.pack("<BBHH", L2CAP_CONN_PARAM_UPDATE_RSP, ident, 2, 0))
      else:
        self.hci.send_acl(conn, cid, struct.pack("<BBHH", L2CAP_COMMAND_REJECT, ident, 2, 0))

  def _att_loop(self) -> None:
    while (item := self._att_queue.get()) is not None:
      conn, pdu = item
      if self.hci.connections.get(conn.handle) is not conn:
        continue
      try:
        self.gatt.handle_pdu(conn, pdu)
      except Exception:
        traceback.print_exc()

  def update_connection(self, conn: H.Connection, min_interval: int, max_interval: int, latency: int, timeout: int) -> None:
    self.hci.command(H.OP_LE_CONNECTION_UPDATE, struct.pack("<HHHHHHH", conn.handle, min_interval, max_interval, latency, timeout, 0, 0))
