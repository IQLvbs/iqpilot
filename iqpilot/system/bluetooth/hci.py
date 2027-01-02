# Copyright (c) 2026 IQ.Lvbs. All rights reserved. https://iqlvbs.com/terms
from __future__ import annotations

import ctypes
import ctypes.util
import os
import select
import socket
import struct
import threading
import time
from collections.abc import Callable

HCI_CHANNEL_USER = 1
PKT_COMMAND, PKT_ACL, PKT_EVENT = 0x01, 0x02, 0x04

EVT_DISCONNECTION_COMPLETE = 0x05
EVT_ENCRYPTION_CHANGE = 0x08
EVT_COMMAND_COMPLETE = 0x0E
EVT_COMMAND_STATUS = 0x0F
EVT_NUM_COMPLETED_PACKETS = 0x13
EVT_LE_META = 0x3E
LE_CONNECTION_COMPLETE = 0x01
LE_ADVERTISING_REPORT = 0x02
LE_LONG_TERM_KEY_REQUEST = 0x05
LE_CONNECTION_UPDATE_COMPLETE = 0x03
LE_REMOTE_CONN_PARAM_REQUEST = 0x06
LE_ENHANCED_CONNECTION_COMPLETE = 0x0A
LE_PHY_UPDATE_COMPLETE = 0x0C
LE_EXTENDED_ADVERTISING_REPORT = 0x0D

OGF_LINK_CTL, OGF_HOST_CTL, OGF_INFO, OGF_LE = 0x01, 0x03, 0x04, 0x08


def opcode(ogf: int, ocf: int) -> int:
  return (ogf << 10) | ocf


OP_DISCONNECT = opcode(OGF_LINK_CTL, 0x0006)
OP_RESET = opcode(OGF_HOST_CTL, 0x0003)
OP_SET_EVENT_MASK = opcode(OGF_HOST_CTL, 0x0001)
OP_WRITE_LE_HOST_SUPPORT = opcode(OGF_HOST_CTL, 0x006D)
OP_READ_BD_ADDR = opcode(OGF_INFO, 0x0009)
OP_LE_SET_EVENT_MASK = opcode(OGF_LE, 0x0001)
OP_LE_READ_BUFFER_SIZE = opcode(OGF_LE, 0x0002)
OP_LE_SET_RANDOM_ADDRESS = opcode(OGF_LE, 0x0005)
OP_LE_SET_ADV_PARAMS = opcode(OGF_LE, 0x0006)
OP_LE_SET_ADV_DATA = opcode(OGF_LE, 0x0008)
OP_LE_SET_SCAN_RSP_DATA = opcode(OGF_LE, 0x0009)
OP_LE_SET_ADV_ENABLE = opcode(OGF_LE, 0x000A)
OP_LE_SET_SCAN_PARAMS = opcode(OGF_LE, 0x000B)
OP_LE_SET_SCAN_ENABLE = opcode(OGF_LE, 0x000C)
OP_LE_CONNECTION_UPDATE = opcode(OGF_LE, 0x0013)
OP_LE_LTK_REQUEST_REPLY = opcode(OGF_LE, 0x001A)
OP_LE_LTK_REQUEST_NEG_REPLY = opcode(OGF_LE, 0x001B)
OP_LE_REMOTE_CONN_PARAM_REPLY = opcode(OGF_LE, 0x0020)
OP_LE_SET_DATA_LENGTH = opcode(OGF_LE, 0x0022)
OP_LE_WRITE_SUGGESTED_DEFAULT_DATA_LENGTH = opcode(OGF_LE, 0x0024)
OP_LE_READ_LOCAL_SUPPORTED_FEATURES = opcode(OGF_LE, 0x0003)
OP_LE_SET_DEFAULT_PHY = opcode(OGF_LE, 0x0031)
OP_LE_SET_PHY = opcode(OGF_LE, 0x0032)
OP_LE_SET_ADV_SET_RANDOM_ADDRESS = opcode(OGF_LE, 0x0035)
OP_LE_SET_EXT_ADV_PARAMS = opcode(OGF_LE, 0x0036)
OP_LE_SET_EXT_ADV_DATA = opcode(OGF_LE, 0x0037)
OP_LE_SET_EXT_SCAN_RSP_DATA = opcode(OGF_LE, 0x0038)
OP_LE_SET_EXT_ADV_ENABLE = opcode(OGF_LE, 0x0039)
OP_LE_SET_EXT_SCAN_PARAMS = opcode(OGF_LE, 0x0041)
OP_LE_SET_EXT_SCAN_ENABLE = opcode(OGF_LE, 0x0042)
FEATURE_2M_PHY, FEATURE_EXT_ADV = 1 << 8, 1 << 12

L2CAP_CID_ATT = 0x0004
L2CAP_CID_LE_SIGNALING = 0x0005
L2CAP_CID_SMP = 0x0006


class HciError(RuntimeError):
  pass


AF_BLUETOOTH, BTPROTO_HCI, SOCK_CLOEXEC = 31, 1, 0o2000000
HCIDEVDOWN = 0x400448CA


QCA_SERDEV_DRIVER = "/sys/bus/serial/drivers/hci_uart_qca"
BT_REBIND_HELPER = "/usr/libexec/iqos/iq-bt-rebind"


def reset_controller() -> None:
  try:
    dev = next(d for d in os.listdir(QCA_SERDEV_DRIVER) if d.startswith("serial"))
  except (OSError, StopIteration):
    time.sleep(1.5)
    return
  import subprocess
  if os.geteuid() == 0:
    script = f"echo {dev} > {QCA_SERDEV_DRIVER}/unbind; sleep 2; echo {dev} > {QCA_SERDEV_DRIVER}/bind"
    subprocess.run(["sh", "-c", script], capture_output=True, check=False, timeout=20)
  else:
    subprocess.run(["sudo", "-n", BT_REBIND_HELPER], capture_output=True, check=False, timeout=20)
  time.sleep(4.0)


def open_user_channel(dev_id: int) -> socket.socket:
  if hasattr(socket, "AF_BLUETOOTH"):
    s = socket.socket(socket.AF_BLUETOOTH, socket.SOCK_RAW, socket.BTPROTO_HCI)
    s.bind((dev_id, HCI_CHANNEL_USER))
    return s
  libc = ctypes.CDLL(ctypes.util.find_library("c"), use_errno=True)
  for attempt in range(4):
    fd = libc.socket(AF_BLUETOOTH, socket.SOCK_RAW | SOCK_CLOEXEC, BTPROTO_HCI)
    if fd < 0:
      raise OSError(ctypes.get_errno(), "socket(AF_BLUETOOTH)")
    addr = struct.pack("<HHH", AF_BLUETOOTH, dev_id, HCI_CHANNEL_USER)
    if libc.bind(fd, addr, len(addr)) == 0:
      return socket.socket(fileno=fd)
    err = ctypes.get_errno()
    os.close(fd)
    if err not in (16, 110) or attempt == 3:
      raise OSError(err, "bind(HCI_CHANNEL_USER)")
    if err == 110 or attempt == 2:
      reset_controller()
      continue
    raw = libc.socket(AF_BLUETOOTH, socket.SOCK_RAW | SOCK_CLOEXEC, BTPROTO_HCI)
    libc.ioctl(raw, HCIDEVDOWN, dev_id)
    os.close(raw)
    time.sleep(0.2)
  raise OSError(16, "bind(HCI_CHANNEL_USER)")


def format_addr(raw: bytes) -> str:
  return ":".join(f"{b:02X}" for b in raw[::-1])


def parse_addr(text: str) -> bytes:
  return bytes(int(x, 16) for x in text.split(":"))[::-1]


MAX_L2CAP_PAYLOAD = 1024


class Connection:
  def __init__(self, handle: int, addr: str, addr_type: int, role: int):
    self.handle = handle
    self.addr = addr
    self.addr_type = addr_type
    self.role = role
    self.att_mtu = 23
    self.rx_buf = b""
    self.rx_expected = 0
    self.encrypted = False
    self.tx_phy = 1
    self.rx_phy = 1
    self.interval = 0
    self.latency = 0
    self.timeout = 0
    self.opened = time.monotonic()
    self.in_flight = 0


class Hci:

  def __init__(self, dev_id: int = 0):
    self.dev_id = dev_id
    self.sock: socket.socket | None = None
    self.lock = threading.Lock()
    self._cmd_lock = threading.Lock()
    self._cmd_cv = threading.Condition()
    self._cmd_reply: tuple[int, bytes] | None = None
    self._cmd_opcode = 0
    self.connections: dict[int, Connection] = {}
    self.on_connected: Callable[[Connection], None] | None = None
    self.on_disconnected: Callable[[Connection, int], None] | None = None
    self.on_acl: Callable[[Connection, int, bytes], None] | None = None
    self.on_adv_report: Callable[[dict], None] | None = None
    self.on_le_event: Callable[[int, bytes], None] | None = None
    self.on_ltk_request: Callable[[Connection], bytes | None] | None = None
    self.on_encryption_change: Callable[[Connection, bool], None] | None = None
    self.acl_mtu = 27
    self.acl_credits = 1
    self.acl_total = 1
    self._credit_cv = threading.Condition()
    self._reader: threading.Thread | None = None
    self._stop = threading.Event()
    self.bd_addr = ""
    self.le_features = 0
    self.phy_2m = False
    self.ext_adv = False

  def open(self) -> None:
    s = open_user_channel(self.dev_id)
    s.setblocking(False)
    self.sock = s
    self._stop.clear()
    self._reader = threading.Thread(target=self._read_loop, name="hci-reader", daemon=True)
    self._reader.start()
    self.command(OP_RESET)
    self.command(OP_SET_EVENT_MASK, bytes.fromhex("ff ff fb ff 07 f8 bf 3d".replace(" ", "")))
    self.command(OP_LE_SET_EVENT_MASK, struct.pack("<Q", 0x00FFFFFF))
    self.command(OP_WRITE_LE_HOST_SUPPORT, bytes([1, 0]))
    rsp = self.command(OP_LE_READ_BUFFER_SIZE)
    le_len, le_num = struct.unpack_from("<HB", rsp, 0)
    self.acl_mtu, self.acl_credits = (le_len or 27), (le_num or 1)
    self.acl_total = self.acl_credits
    self.bd_addr = format_addr(self.command(OP_READ_BD_ADDR)[:6])
    self.le_features = int.from_bytes(self.command(OP_LE_READ_LOCAL_SUPPORTED_FEATURES)[:8], "little")
    self.phy_2m = bool(self.le_features & FEATURE_2M_PHY)
    self.ext_adv = bool(self.le_features & FEATURE_EXT_ADV)
    if self.phy_2m:
      self._safe_command(OP_LE_SET_DEFAULT_PHY, bytes([0x00, 0x02, 0x02]))

  def close(self) -> None:
    self._stop.set()
    if self.sock is not None:
      try:
        self.sock.close()
      except OSError:
        pass
      self.sock = None

  def command(self, op: int, params: bytes = b"", timeout: float = 3.0) -> bytes:
    with self._cmd_lock:
      pkt = struct.pack("<BHB", PKT_COMMAND, op, len(params)) + params
      with self._cmd_cv:
        self._cmd_reply = None
        self._cmd_opcode = op
        self._send(pkt)
        deadline = time.monotonic() + timeout
        while self._cmd_reply is None:
          remaining = deadline - time.monotonic()
          if remaining <= 0:
            raise HciError(f"command {op:#06x}: no completion within {timeout}s")
          self._cmd_cv.wait(remaining)
        status, payload = self._cmd_reply
      if status != 0:
        raise HciError(f"command {op:#06x} failed: status {status:#04x}")
      return payload

  def _send(self, pkt: bytes) -> None:
    assert self.sock is not None
    with self.lock:
      view = memoryview(pkt)
      while view:
        _, w, _ = select.select([], [self.sock], [], 2.0)
        if not w:
          raise HciError("hci socket not writable")
        n = self.sock.send(view)
        view = view[n:]

  def send_acl(self, conn: Connection, cid: int, payload: bytes) -> None:
    body = struct.pack("<HH", len(payload), cid) + payload
    first = True
    view = memoryview(body)
    while view:
      chunk = bytes(view[:self.acl_mtu])
      view = view[len(chunk):]
      pb = 0x00 if first else 0x01
      first = False
      hdr = struct.pack("<BHH", PKT_ACL, conn.handle | (pb << 12), len(chunk))
      with self._credit_cv:
        deadline = time.monotonic() + 5.0
        while self.acl_credits <= 0:
          remaining = deadline - time.monotonic()
          if remaining <= 0:
            raise HciError("no ACL credits")
          self._credit_cv.wait(remaining)
        self.acl_credits -= 1
        conn.in_flight += 1
      self._send(hdr + chunk)

  def disconnect(self, conn: Connection, reason: int = 0x13) -> None:
    try:
      self.command(OP_DISCONNECT, struct.pack("<HB", conn.handle, reason))
    except HciError:
      pass

  def _read_loop(self) -> None:
    buf = b""
    while not self._stop.is_set() and self.sock is not None:
      try:
        sock = self.sock
        if sock is None:
          return
        r, _, _ = select.select([sock], [], [], 0.5)
        if not r:
          continue
        data = sock.recv(4096)
      except (OSError, ValueError):
        if self._stop.is_set():
          return
        time.sleep(0.05)
        continue
      if not data:
        continue
      buf += data
      while buf:
        if buf[0] == PKT_EVENT:
          if len(buf) < 3 or len(buf) < 3 + buf[2]:
            break
          n = 3 + buf[2]
          self._safe(self._handle_event, buf[1], buf[3:n])
          buf = buf[n:]
        elif buf[0] == PKT_ACL:
          if len(buf) < 5:
            break
          handle_flags, length = struct.unpack_from("<HH", buf, 1)
          if len(buf) < 5 + length:
            break
          self._safe(self._handle_acl, handle_flags & 0x0FFF, (handle_flags >> 12) & 0x3, buf[5:5 + length])
          buf = buf[5 + length:]
        else:
          buf = buf[1:]

  def _safe(self, fn, *args) -> None:
    try:
      fn(*args)
    except Exception:
      import traceback
      traceback.print_exc()

  def _handle_event(self, code: int, params: bytes) -> None:
    if code == EVT_COMMAND_COMPLETE:
      _, op = struct.unpack_from("<BH", params, 0)
      status = params[3] if len(params) > 3 else 0
      self._complete(op, status, params[4:])
    elif code == EVT_COMMAND_STATUS:
      status, _, op = struct.unpack_from("<BBH", params, 0)
      self._complete(op, status, b"")
    elif code == EVT_NUM_COMPLETED_PACKETS:
      n = params[0]
      with self._credit_cv:
        for i in range(n):
          handle = struct.unpack_from("<H", params, 1 + i * 2)[0]
          count = struct.unpack_from("<H", params, 1 + n * 2 + i * 2)[0]
          conn = self.connections.get(handle)
          if conn is not None:
            count = min(count, conn.in_flight) if conn.in_flight else count
            conn.in_flight = max(0, conn.in_flight - count)
          self.acl_credits = min(self.acl_credits + count, self.acl_total)
        self._credit_cv.notify_all()
    elif code == EVT_DISCONNECTION_COMPLETE:
      _, handle, reason = struct.unpack_from("<BHB", params, 0)
      conn = self.connections.pop(handle, None)
      with self._credit_cv:
        if conn is not None:
          self.acl_credits = min(self.acl_credits + conn.in_flight, self.acl_total)
          conn.in_flight = 0
        if not self.connections:
          self.acl_credits = self.acl_total
        self._credit_cv.notify_all()
      if conn is not None and self.on_disconnected is not None:
        self.on_disconnected(conn, reason)
    elif code == EVT_ENCRYPTION_CHANGE:
      status, handle, enabled = struct.unpack_from("<BHB", params, 0)
      conn = self.connections.get(handle)
      if conn is not None:
        conn.encrypted = status == 0 and enabled != 0
        if self.on_encryption_change is not None:
          self.on_encryption_change(conn, conn.encrypted)
    elif code == EVT_LE_META:
      self._handle_le(params[0], params[1:])

  def _complete(self, op: int, status: int, payload: bytes) -> None:
    with self._cmd_cv:
      if op == self._cmd_opcode:
        self._cmd_reply = (status, payload)
        self._cmd_cv.notify_all()

  def _handle_le(self, sub: int, p: bytes) -> None:
    if sub in (LE_CONNECTION_COMPLETE, LE_ENHANCED_CONNECTION_COMPLETE):
      status, handle, role, addr_type = struct.unpack_from("<BHBB", p, 0)
      if status != 0:
        return
      addr = format_addr(p[5:11])
      off = 23 if sub == LE_ENHANCED_CONNECTION_COMPLETE else 11
      interval, latency, timeout = struct.unpack_from("<HHH", p, off)
      conn = Connection(handle, addr, addr_type, role)
      conn.interval, conn.latency, conn.timeout = interval, latency, timeout
      self.connections[handle] = conn
      if self.on_connected is not None:
        self.on_connected(conn)
    elif sub == LE_CONNECTION_UPDATE_COMPLETE:
      status, handle, interval, latency, timeout = struct.unpack_from("<BHHHH", p, 0)
      conn = self.connections.get(handle)
      if conn is not None and status == 0:
        conn.interval, conn.latency, conn.timeout = interval, latency, timeout
    elif sub == LE_LONG_TERM_KEY_REQUEST:
      handle = struct.unpack_from("<H", p, 0)[0]
      conn = self.connections.get(handle)
      ltk = self.on_ltk_request(conn) if (conn is not None and self.on_ltk_request is not None) else None
      if ltk:
        threading.Thread(target=self._safe_command, args=(OP_LE_LTK_REQUEST_REPLY, struct.pack("<H", handle) + ltk[::-1]), daemon=True).start()
      else:
        threading.Thread(target=self._safe_command, args=(OP_LE_LTK_REQUEST_NEG_REPLY, struct.pack("<H", handle)), daemon=True).start()
    elif sub == LE_REMOTE_CONN_PARAM_REQUEST:
      handle, imin, imax, latency, timeout = struct.unpack_from("<HHHHH", p, 0)
      threading.Thread(target=self._safe_command, args=(OP_LE_REMOTE_CONN_PARAM_REPLY, struct.pack("<HHHHHHH", handle, imin, imax, latency, timeout, 0, 0)), daemon=True).start()
    elif sub == LE_PHY_UPDATE_COMPLETE:
      status, handle, tx_phy, rx_phy = struct.unpack_from("<BHBB", p, 0)
      conn = self.connections.get(handle)
      if conn is not None and status == 0:
        conn.tx_phy, conn.rx_phy = tx_phy, rx_phy
    elif sub == LE_EXTENDED_ADVERTISING_REPORT and self.on_adv_report is not None:
      n = p[0]
      off = 1
      for _ in range(n):
        ev_type, addr_type = struct.unpack_from("<HB", p, off)
        addr = format_addr(p[off + 3:off + 9])
        rssi = struct.unpack_from("<b", p, off + 13)[0]
        dlen = p[off + 23]
        data = p[off + 24:off + 24 + dlen]
        off += 24 + dlen
        self.on_adv_report({"event_type": ev_type, "addr_type": addr_type, "addr": addr, "data": data, "rssi": rssi})
    elif sub == LE_ADVERTISING_REPORT and self.on_adv_report is not None:
      n = p[0]
      off = 1
      for _ in range(n):
        ev_type, addr_type = p[off], p[off + 1]
        addr = format_addr(p[off + 2:off + 8])
        dlen = p[off + 8]
        data = p[off + 9:off + 9 + dlen]
        rssi = struct.unpack_from("<b", p, off + 9 + dlen)[0]
        off += 10 + dlen
        self.on_adv_report({"event_type": ev_type, "addr_type": addr_type, "addr": addr, "data": data, "rssi": rssi})
    if self.on_le_event is not None:
      self.on_le_event(sub, p)

  def _safe_command(self, op: int, params: bytes) -> None:
    try:
      self.command(op, params)
    except HciError:
      pass

  def _handle_acl(self, handle: int, pb: int, data: bytes) -> None:
    conn = self.connections.get(handle)
    if conn is None:
      return
    if pb in (0x00, 0x02):
      if len(data) < 4:
        return
      length, _cid = struct.unpack_from("<HH", data, 0)
      if length > MAX_L2CAP_PAYLOAD:
        conn.rx_buf, conn.rx_expected = b"", 0
        return
      conn.rx_buf = data
      conn.rx_expected = 4 + length
    elif conn.rx_expected:
      conn.rx_buf += data
    if len(conn.rx_buf) > conn.rx_expected:
      conn.rx_buf, conn.rx_expected = b"", 0
    elif len(conn.rx_buf) == conn.rx_expected > 0:
      length, cid = struct.unpack_from("<HH", conn.rx_buf, 0)
      payload = conn.rx_buf[4:4 + length]
      conn.rx_buf, conn.rx_expected = b"", 0
      if self.on_acl is not None:
        self.on_acl(conn, cid, payload)


def adv_flags(flags: int = 0x06) -> bytes:
  return bytes([2, 0x01, flags])


def adv_local_name(name: str, complete: bool = True) -> bytes:
  raw = name.encode()[:29]
  return bytes([len(raw) + 1, 0x09 if complete else 0x08]) + raw


def adv_service_uuids128(uuids: list[str]) -> bytes:
  raw = b"".join(uuid128_bytes(u) for u in uuids)
  return bytes([len(raw) + 1, 0x07]) + raw


def adv_service_data16(uuid16: int, data: bytes) -> bytes:
  raw = struct.pack("<H", uuid16) + data
  return bytes([len(raw) + 1, 0x16]) + raw


def adv_manufacturer(company: int, data: bytes) -> bytes:
  raw = struct.pack("<H", company) + data
  return bytes([len(raw) + 1, 0xFF]) + raw


def uuid128_bytes(uuid: str) -> bytes:
  return bytes.fromhex(uuid.replace("-", ""))[::-1]


def parse_adv_data(data: bytes) -> dict:
  out: dict = {"name": None, "manufacturer": {}, "service_data": {}, "uuids": []}
  off = 0
  while off + 1 < len(data):
    length = data[off]
    if length == 0:
      break
    ad_type = data[off + 1]
    value = data[off + 2:off + 1 + length]
    if ad_type in (0x08, 0x09):
      out["name"] = value.decode(errors="replace")
    elif ad_type == 0xFF and len(value) >= 2:
      out["manufacturer"][struct.unpack_from("<H", value, 0)[0]] = value[2:]
    elif ad_type == 0x16 and len(value) >= 2:
      out["service_data"][struct.unpack_from("<H", value, 0)[0]] = value[2:]
    elif ad_type in (0x06, 0x07):
      for i in range(0, len(value) - 15, 16):
        out["uuids"].append(str_uuid(value[i:i + 16][::-1]))
    elif ad_type in (0x02, 0x03):
      for i in range(0, len(value) - 1, 2):
        out["uuids"].append(f"{struct.unpack_from('<H', value, i)[0]:08x}-0000-1000-8000-00805f9b34fb")
    off += 1 + length
  return out


def str_uuid(be: bytes) -> str:
  h = be.hex()
  return f"{h[:8]}-{h[8:12]}-{h[12:16]}-{h[16:20]}-{h[20:]}"
