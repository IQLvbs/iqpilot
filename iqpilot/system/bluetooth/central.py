# Copyright (c) 2026 IQ.Lvbs. All rights reserved. https://iqlvbs.com/terms
from __future__ import annotations

import collections
import os
import struct
import threading
import time

from iqpilot.system.bluetooth import hci as H
from iqpilot.system.bluetooth import smp as S
from iqpilot.system.bluetooth import gatt as G
from iqpilot.system.bluetooth.gatt import (ATT_ERROR_RSP, ATT_MTU_REQ, ATT_MTU_RSP, ATT_READ_BY_TYPE_REQ, ATT_READ_BY_TYPE_RSP,
                                          ATT_WRITE_REQ, ATT_WRITE_RSP, UUID_CHARACTERISTIC, uuid_bytes)

OP_LE_CREATE_CONNECTION = H.opcode(H.OGF_LE, 0x000D)
OP_LE_EXT_CREATE_CONNECTION = H.opcode(H.OGF_LE, 0x0043)
OP_LE_CREATE_CONNECTION_CANCEL = H.opcode(H.OGF_LE, 0x000E)
OP_LE_START_ENCRYPTION = H.opcode(H.OGF_LE, 0x0019)
TESLA_SERVICE = "00000211-b2d1-43f0-9b88-960cebf8b91e"
TESLA_WRITE = "00000212-b2d1-43f0-9b88-960cebf8b91e"
TESLA_READ = "00000213-b2d1-43f0-9b88-960cebf8b91e"


class Central:
  def __init__(self, hci: H.Hci, own_random_addr: str | None = None, irk: bytes | None = None):
    self.hci = hci
    self.own_addr = own_random_addr
    self.irk = irk or os.urandom(16)
    self.conn: H.Connection | None = None
    self._connected = threading.Event()
    self._encrypted = threading.Event()
    self._inbox: dict[int, list[bytes]] = {}
    self._cv = threading.Condition()
    self._pending_address: str | None = None
    self._failure: str | None = None
    self._deadline: float | None = None
    self._notifications: collections.deque[bytes] = collections.deque()
    self._notification_bytes = 0
    self._ack_queue: collections.deque[H.Connection] = collections.deque()
    self._closed = False
    self.write_handle = 0
    self.read_handle = 0
    previous_connected = hci.on_connected
    previous_disconnected = hci.on_disconnected
    previous_acl = hci.on_acl
    previous_encryption = hci.on_encryption_change
    previous_ltk = hci.on_ltk_request

    def connected(conn):
      if conn.role == 0:
        self._on_connected(conn)
      elif previous_connected is not None:
        previous_connected(conn)

    def disconnected(conn, reason):
      if conn.role == 0:
        self._on_disconnected(conn, reason)
      elif previous_disconnected is not None:
        previous_disconnected(conn, reason)

    def acl(conn, cid, payload):
      if conn.role == 0:
        self._on_acl(conn, cid, payload)
      elif previous_acl is not None:
        previous_acl(conn, cid, payload)

    def encryption(conn, on):
      if conn.role == 0:
        if self.conn is not None and conn.handle == self.conn.handle:
          self._encrypted.set() if on else self._encrypted.clear()
      elif previous_encryption is not None:
        previous_encryption(conn, on)

    hci.on_ltk_request = lambda conn: previous_ltk(conn) if conn.role != 0 and previous_ltk is not None else None
    hci.on_connected = connected
    hci.on_disconnected = disconnected
    hci.on_acl = acl
    hci.on_encryption_change = encryption
    threading.Thread(target=self._ack_loop, name="iq-bluetooth-central-ack", daemon=True).start()
    if own_random_addr:
      hci.command(H.OP_LE_SET_RANDOM_ADDRESS, H.parse_addr(own_random_addr))

  def _on_connected(self, conn: H.Connection) -> None:
    with self._cv:
      if self._pending_address is None or conn.addr.upper() != self._pending_address:
        threading.Thread(target=self.hci.disconnect, args=(conn,), daemon=True).start()
        return
      self.conn = conn
      self._connected.set()
      self._cv.notify_all()

  def _on_disconnected(self, conn: H.Connection, reason: int) -> None:
    with self._cv:
      if self.conn is None or conn.handle != self.conn.handle:
        return
      self.conn = None
      self._failure = f"disconnected:{reason}"
      self._connected.clear()
      self._encrypted.clear()
      self._inbox.clear()
      self._notifications.clear()
      self._ack_queue.clear()
      self._notification_bytes = 0
      self.write_handle = self.read_handle = 0
      self._cv.notify_all()

  def _on_acl(self, conn: H.Connection, cid: int, payload: bytes) -> None:
    with self._cv:
      if self.conn is None or self.conn.handle != conn.handle or not payload or self._failure:
        return
      if cid == H.L2CAP_CID_ATT and payload[0] in (G.ATT_HANDLE_VALUE_NTF, G.ATT_HANDLE_VALUE_IND):
        if len(payload) < 3 or len(payload) > conn.att_mtu:
          self._failure = "invalid_notification"
        elif struct.unpack_from("<H", payload, 1)[0] == self.read_handle:
          if payload[0] == G.ATT_HANDLE_VALUE_IND:
            if len(self._ack_queue) >= 64:
              self._failure = "indication_overflow"
            else:
              self._ack_queue.append(conn)
          value = payload[3:]
          if len(self._notifications) >= 256 or self._notification_bytes + len(value) > 65536:
            self._failure = "notification_overflow"
          else:
            self._notifications.append(value)
            self._notification_bytes += len(value)
      elif cid in (H.L2CAP_CID_ATT, H.L2CAP_CID_SMP):
        inbox = self._inbox.setdefault(cid, [])
        if len(inbox) >= 64 or len(payload) > 517:
          self._failure = "response_overflow"
        else:
          inbox.append(payload)
      self._cv.notify_all()

  def _ack_loop(self) -> None:
    while True:
      with self._cv:
        self._cv.wait_for(lambda: self._closed or self._ack_queue)
        if self._closed:
          return
        conn = self._ack_queue.popleft()
        current = self.conn
      if current is None or conn.handle != current.handle:
        continue
      try:
        self.hci.send_acl(conn, H.L2CAP_CID_ATT, b"\x1e")
      except Exception:
        with self._cv:
          if self.conn is not None and self.conn.handle == conn.handle:
            self._failure = "indication_ack_failed"
            self._cv.notify_all()

  def close(self) -> None:
    with self._cv:
      self._closed = True
      self._cv.notify_all()
    self.disconnect()

  def _wait(self, cid: int, timeout: float = 5.0) -> bytes:
    with self._cv:
      deadline = time.monotonic() + timeout
      if self._deadline is not None:
        deadline = min(deadline, self._deadline)
      while not self._inbox.get(cid):
        if self._failure or self.conn is None:
          raise ConnectionError(self._failure or "not connected")
        remaining = deadline - time.monotonic()
        if remaining <= 0:
          raise TimeoutError(f"no pdu on cid {cid}")
        self._cv.wait(remaining)
      if self._failure:
        raise ConnectionError(self._failure)
      if time.monotonic() >= deadline:
        raise TimeoutError("GATT transaction deadline")
      return self._inbox[cid].pop(0)

  def connect(self, addr: str, addr_type: int, timeout: float = 10.0) -> H.Connection:
    if self.conn is not None or self._pending_address is not None:
      raise RuntimeError("central connection already active")
    self._connected.clear()
    self._encrypted.clear()
    self._failure = None
    self._inbox.clear()
    self._notifications.clear()
    self._notification_bytes = 0
    self._pending_address = addr.upper()
    own_type = 1 if self.own_addr else 0
    if self.hci.ext_adv:
      op = OP_LE_EXT_CREATE_CONNECTION
      params = struct.pack("<BBB6sBHHHHHHHH", 0, own_type, addr_type, H.parse_addr(addr), 1, 0x60, 0x30, 24, 40, 0, 400, 0, 0)
    else:
      op = OP_LE_CREATE_CONNECTION
      params = struct.pack("<HHBB6sBHHHHHH", 0x60, 0x30, 0, addr_type, H.parse_addr(addr), own_type, 24, 40, 0, 400, 0, 0)
    try:
      self.hci.command(op, params)
      if not self._connected.wait(timeout):
        self.hci.command(OP_LE_CREATE_CONNECTION_CANCEL)
        raise TimeoutError("connect")
      if self.conn is None:
        raise ConnectionError("disconnected during connect")
      return self.conn
    except BaseException:
      self.disconnect()
      raise
    finally:
      self._pending_address = None

  def pair(self, bonding: bool = True) -> bytes:
    conn = self.conn
    assert conn is not None
    own_le = H.parse_addr(self.own_addr) if self.own_addr else H.parse_addr(self.hci.bd_addr)
    a = S.addr7(own_le, 1 if self.own_addr else 0)
    b = S.addr7(H.parse_addr(conn.addr), conn.addr_type)
    auth = S.AUTH_SC | (S.AUTH_BONDING if bonding else 0)
    preq = bytes([S.SMP_PAIRING_REQUEST, S.IO_NO_INPUT_NO_OUTPUT, 0, auth, 16, S.KEYDIST_ID, S.KEYDIST_ID])
    self.hci.send_acl(conn, H.L2CAP_CID_SMP, preq)
    pres = self._wait(H.L2CAP_CID_SMP)
    if pres[0] != S.SMP_PAIRING_RESPONSE:
      raise RuntimeError(f"pairing response expected, got {pres.hex()}")
    priv = S.P256Key()
    pka_x, pka_y = priv.public_bytes()
    self.hci.send_acl(conn, H.L2CAP_CID_SMP, bytes([S.SMP_PAIRING_PUBLIC_KEY]) + S.be(pka_x) + S.be(pka_y))
    pk = self._wait(H.L2CAP_CID_SMP)
    if pk[0] != S.SMP_PAIRING_PUBLIC_KEY:
      raise RuntimeError(f"public key expected, got {pk.hex()}")
    pkb_x, pkb_y = S.be(pk[1:33]), S.be(pk[33:65])
    dhkey = priv.exchange(pkb_x, pkb_y)
    confirm = self._wait(H.L2CAP_CID_SMP)
    if confirm[0] != S.SMP_PAIRING_CONFIRM:
      raise RuntimeError(f"confirm expected, got {confirm.hex()}")
    cb = S.be(confirm[1:17])
    na = os.urandom(16)
    self.hci.send_acl(conn, H.L2CAP_CID_SMP, bytes([S.SMP_PAIRING_RANDOM]) + S.be(na))
    rnd = self._wait(H.L2CAP_CID_SMP)
    nb = S.be(rnd[1:17])
    if S.f4(pkb_x, pka_x, nb, 0) != cb:
      raise RuntimeError("confirm value mismatch")
    mac_key, ltk = S.f5(dhkey, na, nb, a, b)
    io_a = bytes([preq[3], preq[2], preq[1]])
    io_b = bytes([pres[3], pres[2], pres[1]])
    ea = S.f6(mac_key, na, nb, b"\0" * 16, io_a, a, b)
    self.hci.send_acl(conn, H.L2CAP_CID_SMP, bytes([S.SMP_PAIRING_DHKEY_CHECK]) + S.be(ea))
    chk = self._wait(H.L2CAP_CID_SMP)
    if chk[0] != S.SMP_PAIRING_DHKEY_CHECK or S.be(chk[1:17]) != S.f6(mac_key, nb, na, b"\0" * 16, io_b, b, a):
      raise RuntimeError(f"dhkey check failed: {chk.hex()}")
    self.encrypt(ltk)
    if pres[5] & S.KEYDIST_ID:
      self.hci.send_acl(conn, H.L2CAP_CID_SMP, bytes([S.SMP_IDENTITY_INFORMATION]) + S.be(self.irk))
      self.hci.send_acl(conn, H.L2CAP_CID_SMP, bytes([S.SMP_IDENTITY_ADDRESS_INFORMATION, 1 if self.own_addr else 0]) + own_le)
    return ltk

  def encrypt(self, ltk: bytes, timeout: float = 5.0) -> None:
    conn = self.conn
    assert conn is not None
    self._encrypted.clear()
    self.hci.command(OP_LE_START_ENCRYPTION, struct.pack("<H", conn.handle) + b"\0" * 8 + b"\0\0" + ltk[::-1])
    if not self._encrypted.wait(timeout):
      raise TimeoutError("encryption")

  def resolvable_address(self) -> str:
    prand = bytes([0x40 | (os.urandom(1)[0] & 0x3F)]) + os.urandom(2)
    return ":".join(f"{x:02X}" for x in prand + S.ah(self.irk, prand))

  def _request(self, payload: bytes, expected: int) -> bytes:
    if self._deadline is not None and time.monotonic() >= self._deadline:
      raise TimeoutError("Tesla GATT transaction deadline")
    if self.conn is None:
      raise ConnectionError("not connected")
    self.hci.send_acl(self.conn, H.L2CAP_CID_ATT, payload)
    rsp = self._wait(H.L2CAP_CID_ATT)
    if rsp[0] == ATT_ERROR_RSP:
      if len(rsp) != 5 or rsp[1] != payload[0]:
        raise ValueError("invalid ATT error response")
      if rsp[4] == G.ERR_ATTRIBUTE_NOT_FOUND:
        return b""
      raise RuntimeError(f"ATT error:{rsp[4]}")
    if rsp[0] != expected:
      raise ValueError(f"unexpected ATT response:{rsp[0]}")
    return rsp

  def exchange_mtu(self, mtu: int = 247) -> int:
    if self.conn is None:
      raise ConnectionError("not connected")
    rsp = self._request(struct.pack("<BH", ATT_MTU_REQ, mtu), ATT_MTU_RSP)
    if len(rsp) != 3:
      raise ValueError("invalid MTU response")
    server = struct.unpack_from("<H", rsp, 1)[0]
    if not 23 <= server <= 517:
      raise ValueError("invalid peer MTU")
    self.conn.att_mtu = min(mtu, server)
    return self.conn.att_mtu

  def _service_range(self, uuid: str) -> tuple[int, int]:
    start = 1
    target = uuid_bytes(uuid)
    while start <= 0xFFFF:
      rsp = self._request(struct.pack("<BHHH", G.ATT_READ_BY_GROUP_REQ, start, 0xFFFF, G.UUID_PRIMARY_SERVICE), G.ATT_READ_BY_GROUP_RSP)
      if not rsp:
        break
      if len(rsp) <= 2 or rsp[1] not in (6, 20) or (len(rsp) - 2) % rsp[1]:
        raise ValueError("invalid service discovery response")
      last = start - 1
      for off in range(2, len(rsp), rsp[1]):
        handle, end = struct.unpack_from("<HH", rsp, off)
        if handle <= last or end < handle:
          raise ValueError("unordered service discovery response")
        if rsp[off + 4:off + rsp[1]] == target:
          return handle, end
        last = end
      start = last + 1
    raise LookupError(uuid)

  def _characteristics(self, start: int, end: int) -> list[tuple[int, int, int, bytes]]:
    found = []
    while start <= end:
      rsp = self._request(struct.pack("<BHHH", ATT_READ_BY_TYPE_REQ, start, end, UUID_CHARACTERISTIC), ATT_READ_BY_TYPE_RSP)
      if not rsp:
        break
      if len(rsp) <= 2 or rsp[1] not in (7, 21) or (len(rsp) - 2) % rsp[1]:
        raise ValueError("invalid characteristic discovery response")
      last = start - 1
      for off in range(2, len(rsp), rsp[1]):
        handle, props, value_handle = struct.unpack_from("<HBH", rsp, off)
        if handle <= last or not handle < value_handle <= end:
          raise ValueError("unordered characteristic discovery response")
        found.append((handle, props, value_handle, rsp[off + 5:off + rsp[1]]))
        last = handle
      start = last + 1
    return found

  def find_characteristic(self, uuid: str) -> int:
    for _, _, handle, value in self._characteristics(1, 0xFFFF):
      if value == uuid_bytes(uuid):
        return handle
    raise LookupError(uuid)

  def _find_cccd(self, start: int, end: int) -> int:
    while start <= end:
      rsp = self._request(struct.pack("<BHH", G.ATT_FIND_INFO_REQ, start, end), G.ATT_FIND_INFO_RSP)
      if not rsp:
        break
      if len(rsp) <= 2 or rsp[1] not in (1, 2):
        raise ValueError("invalid descriptor discovery response")
      size = 4 if rsp[1] == 1 else 18
      if (len(rsp) - 2) % size:
        raise ValueError("invalid descriptor discovery length")
      last = start - 1
      for off in range(2, len(rsp), size):
        handle = struct.unpack_from("<H", rsp, off)[0]
        if not last < handle <= end:
          raise ValueError("unordered descriptor discovery response")
        if rsp[off + 2:off + size] == uuid_bytes(G.UUID_CCCD):
          return handle
        last = handle
      start = last + 1
    raise LookupError("Tesla notification CCCD")

  def configure_tesla(self, timeout: float = 10.0) -> None:
    self._deadline = time.monotonic() + timeout
    try:
      self.exchange_mtu()
      start, end = self._service_range(TESLA_SERVICE)
      characteristics = self._characteristics(start, end)
      write = next((item for item in characteristics if item[3] == uuid_bytes(TESLA_WRITE)), None)
      read = next((item for item in characteristics if item[3] == uuid_bytes(TESLA_READ)), None)
      if write is None or read is None or not write[1] & G.PROP_WRITE or not read[1] & (G.PROP_NOTIFY | G.PROP_INDICATE):
        raise LookupError("Tesla GATT characteristics")
      descriptor_end = next((item[0] - 1 for item in characteristics if item[0] > read[0]), end)
      cccd = self._find_cccd(read[2] + 1, descriptor_end)
      self.write_handle, self.read_handle = write[2], read[2]
      enabled = 2 if read[1] & G.PROP_INDICATE else 1
      ok, error = self.write(cccd, struct.pack("<H", enabled))
      if not ok:
        raise RuntimeError(f"Tesla CCCD write failed:{error}")
    finally:
      self._deadline = None

  def write(self, handle: int, data: bytes) -> tuple[bool, int]:
    rsp = self._request(struct.pack("<BH", ATT_WRITE_REQ, handle) + data, ATT_WRITE_RSP)
    return (len(rsp) == 1, 0 if len(rsp) == 1 else -1)

  def write_tesla(self, data: bytes) -> None:
    if self.conn is None or not self.write_handle:
      raise ConnectionError("Tesla connection not ready")
    if not 1 <= len(data) <= 4096:
      raise ValueError("Tesla write must contain 1..4096 bytes")
    self._deadline = time.monotonic() + 10.0
    try:
      size = self.conn.att_mtu - 3
      for off in range(0, len(data), size):
        ok, error = self.write(self.write_handle, data[off:off + size])
        if not ok:
          raise RuntimeError(f"Tesla write failed:{error}")
    finally:
      self._deadline = None

  def read_tesla(self, timeout: float = 0.0) -> list[bytes]:
    with self._cv:
      deadline = time.monotonic() + timeout
      while not self._notifications:
        if self._failure or self.conn is None:
          raise ConnectionError(self._failure or "not connected")
        remaining = deadline - time.monotonic()
        if remaining <= 0:
          return []
        self._cv.wait(remaining)
      if self._failure:
        raise ConnectionError(self._failure)
      values = list(self._notifications)
      self._notifications.clear()
      self._notification_bytes = 0
      return values

  def disconnect(self) -> None:
    with self._cv:
      conn = self.conn
      self.conn = None
      self._connected.clear()
      self._encrypted.clear()
      self._failure = "disconnected"
      self._inbox.clear()
      self._notifications.clear()
      self._ack_queue.clear()
      self._notification_bytes = 0
      self.write_handle = self.read_handle = 0
      self._cv.notify_all()
    if conn is not None:
      self.hci.disconnect(conn)
