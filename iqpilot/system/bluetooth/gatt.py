# Copyright (c) 2026 IQ.Lvbs. All rights reserved. https://iqlvbs.com/terms
from __future__ import annotations

import struct
from collections.abc import Callable
from dataclasses import dataclass, field

from iqpilot.system.bluetooth.hci import Connection, Hci, L2CAP_CID_ATT, uuid128_bytes

ATT_ERROR_RSP = 0x01
ATT_MTU_REQ, ATT_MTU_RSP = 0x02, 0x03
ATT_FIND_INFO_REQ, ATT_FIND_INFO_RSP = 0x04, 0x05
ATT_FIND_BY_TYPE_VALUE_REQ, ATT_FIND_BY_TYPE_VALUE_RSP = 0x06, 0x07
ATT_READ_BY_TYPE_REQ, ATT_READ_BY_TYPE_RSP = 0x08, 0x09
ATT_READ_REQ, ATT_READ_RSP = 0x0A, 0x0B
ATT_READ_BLOB_REQ, ATT_READ_BLOB_RSP = 0x0C, 0x0D
ATT_READ_BY_GROUP_REQ, ATT_READ_BY_GROUP_RSP = 0x10, 0x11
ATT_WRITE_REQ, ATT_WRITE_RSP = 0x12, 0x13
ATT_PREPARE_WRITE_REQ, ATT_PREPARE_WRITE_RSP = 0x16, 0x17
ATT_EXECUTE_WRITE_REQ, ATT_EXECUTE_WRITE_RSP = 0x18, 0x19
ATT_HANDLE_VALUE_NTF = 0x1B
ATT_HANDLE_VALUE_IND = 0x1D
ATT_WRITE_CMD = 0x52

ERR_INVALID_HANDLE = 0x01
ERR_READ_NOT_PERMITTED = 0x02
ERR_WRITE_NOT_PERMITTED = 0x03
ERR_REQUEST_NOT_SUPPORTED = 0x06
ERR_INVALID_OFFSET = 0x07
ERR_ATTRIBUTE_NOT_FOUND = 0x0A
ERR_UNLIKELY = 0x0E
ERR_INSUFFICIENT_ENCRYPTION = 0x0F

UUID_PRIMARY_SERVICE = 0x2800
UUID_CHARACTERISTIC = 0x2803
UUID_CCCD = 0x2902
UUID_GAP = 0x1800
UUID_GATT = 0x1801
UUID_DEVICE_NAME = 0x2A00
UUID_APPEARANCE = 0x2A01

PROP_READ = 0x02
PROP_WRITE_NO_RSP = 0x04
PROP_WRITE = 0x08
PROP_NOTIFY = 0x10
PROP_INDICATE = 0x20

FLAG_PROPS = {"read": PROP_READ, "encrypt-read": PROP_READ, "write-without-response": PROP_WRITE_NO_RSP, "write": PROP_WRITE, "encrypt-write": PROP_WRITE, "notify": PROP_NOTIFY, "encrypt-notify": PROP_NOTIFY, "indicate": PROP_INDICATE}

MAX_ATT_MTU = 517
ERR_PREPARE_QUEUE_FULL = 0x09
ERR_INVALID_LENGTH = 0x0D
MAX_PREPARED = 32
MAX_VALUE = 512


def uuid_bytes(uuid: str | int) -> bytes:
  if isinstance(uuid, int):
    return struct.pack("<H", uuid)
  u = uuid.lower()
  if len(u) == 4:
    return struct.pack("<H", int(u, 16))
  if u.endswith("-0000-1000-8000-00805f9b34fb") and u.startswith("0000"):
    return struct.pack("<H", int(u[4:8], 16))
  return uuid128_bytes(u)


@dataclass
class Attribute:
  handle: int
  type: bytes
  value: bytes = b""
  readable: bool = True
  writable: bool = False
  on_read: Callable[[Connection], bytes] | None = None
  on_write: Callable[[Connection, bytes], None] | None = None
  end_handle: int = 0
  encrypt: bool = False


@dataclass
class Characteristic:
  uuid: str
  flags: tuple[str, ...]
  on_read: Callable[[Connection], bytes] | None = None
  on_write: Callable[[Connection, bytes], None] | None = None
  encrypt: bool = False
  value_handle: int = 0
  cccd_handle: int = 0
  subscribers: dict[int, int] = field(default_factory=dict)

  @property
  def properties(self) -> int:
    return sum(FLAG_PROPS.get(f, 0) for f in self.flags)


@dataclass
class Service:
  uuid: str
  characteristics: list[Characteristic]
  handle: int = 0
  end_handle: int = 0


class GattServer:
  def __init__(self, hci: Hci, device_name: str, services: list[Service], appearance: int = 0):
    self.hci = hci
    self.device_name = device_name
    self.services = services
    self.attrs: dict[int, Attribute] = {}
    self.on_subscription: Callable[[Connection, Characteristic, bool], None] | None = None
    self._prepared: dict[int, list[tuple[int, int, bytes]]] = {}
    self._build(appearance)

  def _build(self, appearance: int) -> None:
    h = 1
    def add(attr: Attribute) -> int:
      nonlocal h
      attr.handle = h
      self.attrs[h] = attr
      h += 1
      return attr.handle
    gap = add(Attribute(0, uuid_bytes(UUID_PRIMARY_SERVICE), uuid_bytes(UUID_GAP)))
    add(Attribute(0, uuid_bytes(UUID_CHARACTERISTIC), struct.pack("<BH", PROP_READ, h + 1) + uuid_bytes(UUID_DEVICE_NAME)))
    add(Attribute(0, uuid_bytes(UUID_DEVICE_NAME), on_read=lambda c: self.device_name.encode()))
    add(Attribute(0, uuid_bytes(UUID_CHARACTERISTIC), struct.pack("<BH", PROP_READ, h + 1) + uuid_bytes(UUID_APPEARANCE)))
    add(Attribute(0, uuid_bytes(UUID_APPEARANCE), struct.pack("<H", appearance)))
    self.attrs[gap].end_handle = h - 1
    gatt = add(Attribute(0, uuid_bytes(UUID_PRIMARY_SERVICE), uuid_bytes(UUID_GATT)))
    self.attrs[gatt].end_handle = h - 1
    for svc in self.services:
      svc.handle = add(Attribute(0, uuid_bytes(UUID_PRIMARY_SERVICE), uuid_bytes(svc.uuid)))
      for ch in svc.characteristics:
        value_handle = h + 1
        add(Attribute(0, uuid_bytes(UUID_CHARACTERISTIC), struct.pack("<BH", ch.properties, value_handle) + uuid_bytes(ch.uuid)))
        ch.value_handle = add(Attribute(0, uuid_bytes(ch.uuid), readable=bool({"read", "encrypt-read"} & set(ch.flags)),
                                        writable=bool({"write", "write-without-response", "encrypt-write"} & set(ch.flags)),
                                        on_read=ch.on_read, on_write=ch.on_write, encrypt=ch.encrypt or any(f.startswith("encrypt") for f in ch.flags)))
        if {"notify", "indicate"} & set(ch.flags):
          ch.cccd_handle = add(Attribute(0, uuid_bytes(UUID_CCCD), b"\x00\x00", writable=True,
                                         on_read=(lambda c, ch=ch: struct.pack("<H", ch.subscribers.get(c.handle, 0))),
                                         on_write=(lambda c, v, ch=ch: self._cccd_write(c, ch, v))))
      svc.end_handle = h - 1
      self.attrs[svc.handle].end_handle = svc.end_handle

  def _cccd_write(self, conn: Connection, ch: Characteristic, value: bytes) -> None:
    flags = struct.unpack_from("<H", value.ljust(2, b"\0"), 0)[0]
    ch.subscribers[conn.handle] = flags
    if self.on_subscription is not None:
      self.on_subscription(conn, ch, bool(flags & 0x03))

  def forget_connection(self, conn: Connection) -> None:
    for svc in self.services:
      for ch in svc.characteristics:
        ch.subscribers.pop(conn.handle, None)
    self._prepared.pop(conn.handle, None)

  def notify(self, ch: Characteristic, payload: bytes, conn: Connection | None = None) -> int:
    sent = 0
    targets = [conn] if conn is not None else [c for c in list(self.hci.connections.values()) if ch.subscribers.get(c.handle, 0) & 0x01]
    for c in targets:
      chunk = payload[:c.att_mtu - 3]
      self.hci.send_acl(c, L2CAP_CID_ATT, struct.pack("<BH", ATT_HANDLE_VALUE_NTF, ch.value_handle) + chunk)
      sent += 1
    return sent

  def handle_pdu(self, conn: Connection, pdu: bytes) -> None:
    if not pdu:
      return
    op = pdu[0]
    try:
      rsp = self._dispatch(conn, op, pdu[1:])
    except AttError as e:
      rsp = struct.pack("<BBHB", ATT_ERROR_RSP, op, e.handle, e.code)
    except Exception:
      rsp = struct.pack("<BBHB", ATT_ERROR_RSP, op, 0, ERR_UNLIKELY) if op not in (ATT_WRITE_CMD,) else b""
    if rsp:
      self.hci.send_acl(conn, L2CAP_CID_ATT, rsp)

  def _dispatch(self, conn: Connection, op: int, p: bytes) -> bytes:
    if op == ATT_MTU_REQ:
      client_mtu = struct.unpack_from("<H", p, 0)[0]
      conn.att_mtu = max(23, min(client_mtu, MAX_ATT_MTU))
      return struct.pack("<BH", ATT_MTU_RSP, MAX_ATT_MTU)
    if op == ATT_FIND_INFO_REQ:
      start, end = struct.unpack_from("<HH", p, 0)
      return self._find_info(conn, start, end)
    if op == ATT_FIND_BY_TYPE_VALUE_REQ:
      start, end, atype = struct.unpack_from("<HHH", p, 0)
      value = p[6:]
      out = b""
      for a in self._range(start, end):
        if a.type == struct.pack("<H", atype) and a.value == value:
          out += struct.pack("<HH", a.handle, a.end_handle or a.handle)
          if len(out) + 1 > conn.att_mtu - 4:
            break
      if not out:
        raise AttError(start, ERR_ATTRIBUTE_NOT_FOUND)
      return bytes([ATT_FIND_BY_TYPE_VALUE_RSP]) + out
    if op == ATT_READ_BY_TYPE_REQ:
      start, end = struct.unpack_from("<HH", p, 0)
      return self._read_by_type(conn, start, end, p[4:])
    if op == ATT_READ_BY_GROUP_REQ:
      start, end = struct.unpack_from("<HH", p, 0)
      return self._read_by_group(conn, start, end, p[4:])
    if op == ATT_READ_REQ:
      handle = struct.unpack_from("<H", p, 0)[0]
      return bytes([ATT_READ_RSP]) + self._read_value(conn, handle)[:conn.att_mtu - 1]
    if op == ATT_READ_BLOB_REQ:
      handle, offset = struct.unpack_from("<HH", p, 0)
      value = self._read_value(conn, handle)
      if offset > len(value):
        raise AttError(handle, ERR_INVALID_OFFSET)
      return bytes([ATT_READ_BLOB_RSP]) + value[offset:offset + conn.att_mtu - 1]
    if op in (ATT_WRITE_REQ, ATT_WRITE_CMD):
      handle = struct.unpack_from("<H", p, 0)[0]
      self._write_value(conn, handle, p[2:])
      return bytes([ATT_WRITE_RSP]) if op == ATT_WRITE_REQ else b""
    if op == ATT_PREPARE_WRITE_REQ:
      handle, offset = struct.unpack_from("<HH", p, 0)
      attr = self.attrs.get(handle)
      if attr is None:
        raise AttError(handle, ERR_INVALID_HANDLE)
      if not attr.writable:
        raise AttError(handle, ERR_WRITE_NOT_PERMITTED)
      if offset + len(p) - 4 > MAX_VALUE:
        raise AttError(handle, ERR_INVALID_LENGTH)
      if len(self._prepared.get(conn.handle, [])) >= MAX_PREPARED:
        raise AttError(handle, ERR_PREPARE_QUEUE_FULL)
      self._prepared.setdefault(conn.handle, []).append((handle, offset, p[4:]))
      return bytes([ATT_PREPARE_WRITE_RSP]) + p
    if op == ATT_EXECUTE_WRITE_REQ:
      queued = self._prepared.pop(conn.handle, [])
      if p and p[0] == 0x01:
        merged: dict[int, bytearray] = {}
        for handle, offset, data in queued:
          buf = merged.setdefault(handle, bytearray())
          if len(buf) < offset:
            buf.extend(b"\0" * (offset - len(buf)))
          buf[offset:offset + len(data)] = data
        for handle, data in merged.items():
          self._write_value(conn, handle, bytes(data))
      return bytes([ATT_EXECUTE_WRITE_RSP])
    if op in (ATT_HANDLE_VALUE_NTF, ATT_HANDLE_VALUE_IND, ATT_ERROR_RSP, ATT_MTU_RSP):
      return b""
    raise AttError(0, ERR_REQUEST_NOT_SUPPORTED)

  def _range(self, start: int, end: int) -> list[Attribute]:
    if start == 0 or start > end:
      raise AttError(start, ERR_INVALID_HANDLE)
    return [self.attrs[h] for h in sorted(self.attrs) if start <= h <= end]

  def _find_info(self, conn: Connection, start: int, end: int) -> bytes:
    attrs = self._range(start, end)
    if not attrs:
      raise AttError(start, ERR_ATTRIBUTE_NOT_FOUND)
    fmt = 1 if len(attrs[0].type) == 2 else 2
    out = b""
    for a in attrs:
      if (1 if len(a.type) == 2 else 2) != fmt:
        break
      entry = struct.pack("<H", a.handle) + a.type
      if len(out) + len(entry) > conn.att_mtu - 2:
        break
      out += entry
    return struct.pack("<BB", ATT_FIND_INFO_RSP, fmt) + out

  def _read_by_type(self, conn: Connection, start: int, end: int, atype: bytes) -> bytes:
    out = b""
    size = 0
    for a in self._range(start, end):
      if a.type != atype:
        continue
      value = self._read_value(conn, a.handle)
      entry = struct.pack("<H", a.handle) + value[:min(len(value), conn.att_mtu - 4, 253)]
      if size and len(entry) != size:
        break
      size = len(entry)
      if len(out) + len(entry) > conn.att_mtu - 2:
        break
      out += entry
    if not out:
      raise AttError(start, ERR_ATTRIBUTE_NOT_FOUND)
    return struct.pack("<BB", ATT_READ_BY_TYPE_RSP, size) + out

  def _read_by_group(self, conn: Connection, start: int, end: int, atype: bytes) -> bytes:
    if atype != uuid_bytes(UUID_PRIMARY_SERVICE):
      raise AttError(start, ERR_REQUEST_NOT_SUPPORTED)
    out = b""
    size = 0
    for a in self._range(start, end):
      if a.type != atype:
        continue
      entry = struct.pack("<HH", a.handle, a.end_handle) + a.value
      if size and len(entry) != size:
        break
      size = len(entry)
      if len(out) + len(entry) > conn.att_mtu - 2:
        break
      out += entry
    if not out:
      raise AttError(start, ERR_ATTRIBUTE_NOT_FOUND)
    return struct.pack("<BB", ATT_READ_BY_GROUP_RSP, size) + out

  def _read_value(self, conn: Connection, handle: int) -> bytes:
    attr = self.attrs.get(handle)
    if attr is None:
      raise AttError(handle, ERR_INVALID_HANDLE)
    if not attr.readable:
      raise AttError(handle, ERR_READ_NOT_PERMITTED)
    if attr.encrypt and not conn.encrypted:
      raise AttError(handle, ERR_INSUFFICIENT_ENCRYPTION)
    if attr.on_read is not None:
      return attr.on_read(conn)
    return attr.value

  def _write_value(self, conn: Connection, handle: int, value: bytes) -> None:
    attr = self.attrs.get(handle)
    if attr is None:
      raise AttError(handle, ERR_INVALID_HANDLE)
    if not attr.writable:
      raise AttError(handle, ERR_WRITE_NOT_PERMITTED)
    if attr.encrypt and not conn.encrypted:
      raise AttError(handle, ERR_INSUFFICIENT_ENCRYPTION)
    if attr.on_write is not None:
      attr.on_write(conn, value)
    else:
      attr.value = value


class AttError(Exception):
  def __init__(self, handle: int, code: int):
    super().__init__(f"att error {code:#04x} at {handle:#06x}")
    self.handle = handle
    self.code = code
