import atexit
import datetime
import fcntl
import ipaddress
import json
import os
import socket
import struct
import subprocess
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager

from iqpilot.system.daemon_client import open_regular

CATEGORIES = ("logs", "video", "konn3kt", "ssh", "models", "maps", "os_update", "iqpilot_update", "updates")
OTHER = "other"
HOTSPOT = "hotspot"
DRIVE_PREFIX = "drive:"
RETENTION_DAYS = 100
REPORT_DAYS = 40
MAX_ROWS_PER_REPORT = 256
MAX_DRIVES_PER_DAY = 24
UPLINK_CACHE_SECONDS = 5.0
HOTSPOT_ROUTE_DESTINATION = "002BA8C0"
_VIDEO_MARKERS = ("camera", "dashcam", ".hevc", ".ts", ".mp4")
FLUSH_BYTES = 8 << 20
FLUSH_SECONDS = 30.0
SSH = "ssh"
SSH_PORTS = frozenset((22, 8022))

_WIFI_PREFIXES = ("wlan", "wlp", "wlx")
_CELLULAR_PREFIXES = ("wwan", "rmnet", "ppp", "ccmni")
_ETHERNET_PREFIXES = ("eth", "enp", "enx", "usb")
_IGNORED_PREFIXES = ("lo", "ifb", "dummy", "docker", "br-", "veth", "virbr", "sit", "ip6tnl", "bond", "p2p")
_TUNNEL_PREFIXES = ("wg", "tun", "tap", "tailscale", "k3wg", "ipsec")

_lock = threading.Lock()


def ledger_dir() -> str:
  override = os.environ.get("IQ_DATA_USAGE_DIR")
  if override:
    return override
  from iqpilot.system.hardware import PC
  if PC:
    from iqpilot.system.hardware.hw import Paths
    return os.path.join(Paths.iq_home(), "data_usage")
  return "/data/data_usage"


def _today() -> str:
  return datetime.datetime.now(datetime.UTC).date().isoformat()


def classify_interface(name: str) -> str | None:
  if name.startswith(_IGNORED_PREFIXES) or name.startswith(_TUNNEL_PREFIXES):
    return None
  if name.startswith(_WIFI_PREFIXES):
    return "wifi"
  if name.startswith(_CELLULAR_PREFIXES):
    return "cellular"
  if name.startswith(_ETHERNET_PREFIXES):
    return "ethernet"
  return "other"


def read_proc_net_dev(path: str = "/proc/net/dev") -> dict[str, tuple[int, int]]:
  counters: dict[str, tuple[int, int]] = {}
  try:
    with open(path) as f:
      lines = f.readlines()[2:]
  except OSError:
    return counters
  for line in lines:
    if ":" not in line:
      continue
    name, data = line.split(":", 1)
    fields = data.split()
    if len(fields) < 9:
      continue
    try:
      counters[name.strip()] = (int(fields[0]), int(fields[8]))
    except ValueError:
      continue
  return counters


def read_routes(path: str = "/proc/net/route") -> list[tuple[str, str, str, int]]:
  routes: list[tuple[str, str, str, int]] = []
  try:
    with open(path) as f:
      lines = f.readlines()[1:]
  except OSError:
    return routes
  for line in lines:
    fields = line.split()
    if len(fields) < 8:
      continue
    try:
      routes.append((fields[0], fields[1].upper(), fields[7].upper(), int(fields[6])))
    except ValueError:
      continue
  return routes


def hotspot_interface(routes: list[tuple[str, str, str, int]] | None = None) -> str | None:
  routes = read_routes() if routes is None else routes
  return next((name for name, dest, _, _ in routes if dest == HOTSPOT_ROUTE_DESTINATION), None)


def uplink_kind(routes: list[tuple[str, str, str, int]] | None = None) -> str:
  routes = read_routes() if routes is None else routes
  defaults = sorted((metric, name) for name, dest, mask, metric in routes if dest == "00000000" and mask == "00000000")
  for _, name in defaults:
    kind = classify_interface(name)
    if kind is not None:
      return kind
  return OTHER


_uplink_cache: tuple[float, str] = (float("-inf"), OTHER)


def current_uplink() -> str:
  global _uplink_cache
  now = time.monotonic()
  if now - _uplink_cache[0] >= UPLINK_CACHE_SECONDS:
    _uplink_cache = (now, uplink_kind())
  return _uplink_cache[1]


def upload_category(path: str) -> str:
  name = os.path.basename(path or "").lower()
  return "video" if any(marker in name for marker in _VIDEO_MARKERS) else "logs"


def _boot_id() -> str:
  try:
    with open("/proc/sys/kernel/random/boot_id") as f:
      return f.read().strip()
  except OSError:
    return ""


@contextmanager
def _ledger() -> Iterator[dict]:
  directory = ledger_dir()
  os.makedirs(directory, exist_ok=True)
  path = os.path.join(directory, "ledger.json")
  with _lock, open(os.path.join(directory, ".lock"), "a+") as lock_file:
    fcntl.flock(lock_file, fcntl.LOCK_EX)
    try:
      with open_regular(path) as f:
        data = json.load(f)
      if not isinstance(data, dict):
        data = {}
    except (OSError, ValueError):
      data = {}
    data.setdefault("days", {})
    data.setdefault("raw", {})
    yield data
    cutoff = (datetime.datetime.now(datetime.UTC).date() - datetime.timedelta(days=RETENTION_DAYS)).isoformat()
    data["days"] = {day: bucket for day, bucket in data["days"].items() if day >= cutoff}
    tmp = f"{path}.tmp"
    with open(tmp, "w") as f:
      json.dump(data, f, separators=(",", ":"))
      f.flush()
      os.fsync(f.fileno())
    os.replace(tmp, path)


def _bucket(data: dict, section: str, name: str, day: str | None = None) -> list[int]:
  day_bucket = data["days"].setdefault(day or _today(), {})
  return day_bucket.setdefault(section, {}).setdefault(name, [0, 0])


def _category_bucket(data: dict, kind: str, category: str) -> list[int]:
  day_bucket = data["days"].setdefault(_today(), {})
  return day_bucket.setdefault("cat", {}).setdefault(kind, {}).setdefault(category, [0, 0])


def record(category: str, rx: int = 0, tx: int = 0, kind: str | None = None) -> None:
  if category not in CATEGORIES or (rx <= 0 and tx <= 0):
    return
  try:
    kind = kind or current_uplink()
    with _ledger() as data:
      entry = _category_bucket(data, kind, category)
      entry[0] += max(0, int(rx))
      entry[1] += max(0, int(tx))
  except Exception:
    pass


class Meter:
  def __init__(self, category: str):
    self.category = category
    self._rx = 0
    self._tx = 0
    self._last_flush = time.monotonic()
    self._meter_lock = threading.Lock()

  def add(self, rx: int = 0, tx: int = 0) -> None:
    with self._meter_lock:
      self._rx += rx
      self._tx += tx
      due = self._rx + self._tx >= FLUSH_BYTES or time.monotonic() - self._last_flush >= FLUSH_SECONDS
    if due:
      self.flush()

  def flush(self) -> None:
    with self._meter_lock:
      rx, tx = self._rx, self._tx
      self._rx = self._tx = 0
      self._last_flush = time.monotonic()
    record(self.category, rx, tx)

  def __enter__(self) -> "Meter":
    return self

  def __exit__(self, *exc) -> None:
    self.flush()


_shared_meters: dict[str, Meter] = {}


def record_buffered(category: str, rx: int = 0, tx: int = 0) -> None:
  meter = _shared_meters.get(category)
  if meter is None:
    meter = _shared_meters.setdefault(category, Meter(category))
  meter.add(rx, tx)


def flush_buffered() -> None:
  for meter in list(_shared_meters.values()):
    meter.flush()


atexit.register(flush_buffered)


def git_object_bytes(repo: str) -> int:
  try:
    out = subprocess.run(["git", "count-objects", "-v"], cwd=repo, capture_output=True, text=True, timeout=30).stdout
  except Exception:
    return 0
  fields = dict(line.split(": ", 1) for line in out.splitlines() if ": " in line)
  try:
    return (int(fields.get("size", 0)) + int(fields.get("size-pack", 0))) * 1024
  except ValueError:
    return 0


def lfs_object_bytes(repo: str) -> int:
  total = 0
  for root, _, files in os.walk(os.path.join(repo, ".git", "lfs", "objects")):
    for name in files:
      try:
        total += os.path.getsize(os.path.join(root, name))
      except OSError:
        pass
  return total


def received_bytes(kind: str, counters: dict[str, tuple[int, int]] | None = None) -> int:
  counters = read_proc_net_dev() if counters is None else counters
  return sum(rx for name, (rx, _) in counters.items() if classify_interface(name) == kind)


@contextmanager
def track_git_download(category: str, repo: str) -> Iterator[None]:
  before = git_object_bytes(repo) + lfs_object_bytes(repo)
  kind = current_uplink()
  received_before = received_bytes(kind)
  try:
    yield
  finally:
    stored = git_object_bytes(repo) + lfs_object_bytes(repo) - before
    sample_interfaces()
    record(category, rx=min(stored, received_bytes(kind) - received_before), kind=kind)


def sample_interfaces(counters: dict[str, tuple[int, int]] | None = None, boot_id: str | None = None,
                      routes: list[tuple[str, str, str, int]] | None = None, drive: str | None = None) -> None:
  try:
    with _ledger() as data:
      counters = read_proc_net_dev() if counters is None else counters
      boot_id = _boot_id() if boot_id is None else boot_id
      routes = read_routes() if routes is None else routes
      ap = hotspot_interface(routes)
      uplink = uplink_kind(routes)
      raw = data["raw"]
      same_boot = raw.get("boot") == boot_id
      previous = raw.get("ifaces", {}) if same_boot else {}
      drive_rx = drive_tx = 0
      for name, (rx, tx) in counters.items():
        kind = classify_interface(name)
        if kind is None:
          continue
        prev_rx, prev_tx = previous.get(name, (0, 0))
        delta_rx = rx - prev_rx if rx >= prev_rx else rx
        delta_tx = tx - prev_tx if tx >= prev_tx else tx
        if not (delta_rx or delta_tx):
          continue
        if name == ap:
          entry = _bucket(data, "hot", uplink)
          entry[0] += delta_tx
          entry[1] += delta_rx
          continue
        entry = _bucket(data, "if", kind)
        entry[0] += delta_rx
        entry[1] += delta_tx
        if kind == "cellular":
          drive_rx += delta_rx
          drive_tx += delta_tx
      if drive and (drive_rx or drive_tx):
        drives = data["days"].setdefault(_today(), {}).setdefault("drv", {})
        if drive in drives or len(drives) < MAX_DRIVES_PER_DAY:
          entry = drives.setdefault(drive, [0, 0])
          entry[0] += drive_rx
          entry[1] += drive_tx
      data["raw"] = {**raw, "boot": boot_id, "ifaces": {name: list(v) for name, v in counters.items()}}
  except Exception:
    pass


_NETLINK_SOCK_DIAG = 4
_SOCK_DIAG_BY_FAMILY = 20
_NLMSG_DONE = 3
_NLMSG_ERROR = 2
_NLM_F_DUMP_REQUEST = 0x301
_INET_DIAG_INFO = 2
_TCP_LIVE_STATES = (1 << 1) | (1 << 4) | (1 << 5) | (1 << 8) | (1 << 9) | (1 << 11)
_DIAG_MSG = struct.Struct("=BBBB HH 16s16s I II IIIII")
_TCPI_BYTES = struct.Struct("=QQ")
# offsetof(struct tcp_info, tcpi_bytes_acked) in the kernel uapi; tcpi_bytes_received follows it (Linux >= 4.1)
_TCPI_BYTES_OFFSET = 120


def parse_diag_message(body: bytes, family: int) -> tuple[str, str, int, int] | None:
  if len(body) < _DIAG_MSG.size:
    return None
  _, _, _, _, sport_be, _, _, dst, _, cookie_lo, cookie_hi, *_ = _DIAG_MSG.unpack_from(body)
  if socket.ntohs(sport_be) not in SSH_PORTS:
    return None
  peer = socket.inet_ntop(family, dst[:4] if family == socket.AF_INET else dst)
  offset = _DIAG_MSG.size
  while offset + 4 <= len(body):
    length, kind = struct.unpack_from("=HH", body, offset)
    if length < 4:
      return None
    if kind == _INET_DIAG_INFO and length - 4 >= _TCPI_BYTES_OFFSET + _TCPI_BYTES.size:
      tx, rx = _TCPI_BYTES.unpack_from(body, offset + 4 + _TCPI_BYTES_OFFSET)
      return f"{cookie_hi:08x}{cookie_lo:08x}", peer, rx, tx
    offset += (length + 3) & ~3
  return None


def _diag_dump(family: int) -> list[tuple[str, str, int, int]]:
  request = struct.pack("=BBBBI", family, socket.IPPROTO_TCP, 1 << (_INET_DIAG_INFO - 1), 0, _TCP_LIVE_STATES) + bytes(48)
  header = struct.pack("=IHHII", 16 + len(request), _SOCK_DIAG_BY_FAMILY, _NLM_F_DUMP_REQUEST, 1, 0)
  found: list[tuple[str, str, int, int]] = []
  with socket.socket(socket.AF_NETLINK, socket.SOCK_RAW, _NETLINK_SOCK_DIAG) as sock:
    sock.settimeout(2.0)
    sock.send(header + request)
    while True:
      data = sock.recv(1 << 16)
      offset = 0
      while offset + 16 <= len(data):
        length, kind = struct.unpack_from("=IH", data, offset)
        if kind in (_NLMSG_DONE, _NLMSG_ERROR) or length < 16:
          return found
        conn = parse_diag_message(data[offset + 16:offset + length], family)
        if conn is not None:
          found.append(conn)
        offset += (length + 3) & ~3
      if not data:
        return found


def ssh_connections() -> list[tuple[str, str, int, int]]:
  found: list[tuple[str, str, int, int]] = []
  for family in (socket.AF_INET, socket.AF_INET6):
    try:
      found += _diag_dump(family)
    except (OSError, AttributeError, struct.error):
      continue
  return found


def peer_kind(peer: str, routes: list[tuple[str, str, str, int]]) -> str | None:
  try:
    address = ipaddress.ip_address(peer)
  except ValueError:
    return None
  if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
    address = address.ipv4_mapped
  if address.is_loopback:
    return None
  if isinstance(address, ipaddress.IPv4Address):
    value = struct.unpack("<I", address.packed)[0]
    matches = []
    for name, dest, mask, metric in routes:
      try:
        dest_value, mask_value = int(dest, 16), int(mask, 16)
      except ValueError:
        continue
      if value & mask_value == dest_value:
        matches.append((-bin(mask_value).count("1"), metric, name))
    if matches:
      name = min(matches)[2]
      if not name.startswith(_TUNNEL_PREFIXES):
        return classify_interface(name)
  return uplink_kind(routes)


_ssh_idle = False


def sample_ssh(connections: list[tuple[str, str, int, int]] | None = None, boot_id: str | None = None,
               routes: list[tuple[str, str, str, int]] | None = None) -> None:
  global _ssh_idle
  try:
    connections = ssh_connections() if connections is None else connections
    routes = read_routes() if routes is None else routes
    remote = [(key, kind, rx, tx) for key, peer, rx, tx in connections if (kind := peer_kind(peer, routes)) is not None]
    if not remote and _ssh_idle:
      return
    boot_id = _boot_id() if boot_id is None else boot_id
    with _ledger() as data:
      state = data["raw"].get(SSH) or {}
      previous = state.get("conns", {}) if state.get("boot") == boot_id else {}
      for key, kind, rx, tx in remote:
        prev_rx, prev_tx = previous.get(key, (0, 0))
        delta_rx = rx - prev_rx if rx >= prev_rx else rx
        delta_tx = tx - prev_tx if tx >= prev_tx else tx
        if delta_rx or delta_tx:
          entry = _category_bucket(data, kind, SSH)
          entry[0] += delta_rx
          entry[1] += delta_tx
      data["raw"][SSH] = {"boot": boot_id, "conns": {key: [rx, tx] for key, _, rx, tx in remote}}
    _ssh_idle = not remote
  except Exception:
    pass


def _capped(value: list | tuple, limit_rx: int, limit_tx: int) -> tuple[int, int]:
  return min(max(0, int(value[0])), max(0, limit_rx)), min(max(0, int(value[1])), max(0, limit_tx))


def _day_rows(day: str, bucket: dict) -> list[list]:
  rows: list[list] = []
  categories = bucket.get("cat", {})
  hotspot = bucket.get("hot", {})
  for kind, (total_rx, total_tx) in sorted(bucket.get("if", {}).items()):
    total_rx, total_tx = int(total_rx), int(total_tx)
    rows.append([day, kind, "total", total_rx, total_tx])
    left_rx, left_tx = total_rx, total_tx
    hot_rx, hot_tx = _capped(hotspot.get(kind, (0, 0)), left_rx, left_tx)
    if hot_rx or hot_tx:
      rows.append([day, kind, HOTSPOT, hot_rx, hot_tx])
      left_rx, left_tx = left_rx - hot_rx, left_tx - hot_tx
    by_kind = categories.get(kind, {}) if isinstance(categories.get(kind), dict) else {}
    for name in CATEGORIES:
      rx, tx = _capped(by_kind.get(name, (0, 0)), left_rx, left_tx)
      if rx or tx:
        rows.append([day, kind, name, rx, tx])
        left_rx, left_tx = left_rx - rx, left_tx - tx
    if left_rx or left_tx:
      rows.append([day, kind, OTHER, left_rx, left_tx])
  cell_rx, cell_tx = (int(v) for v in bucket.get("if", {}).get("cellular", (0, 0)))
  for route, value in sorted(bucket.get("drv", {}).items()):
    rx, tx = _capped(value, cell_rx, cell_tx)
    if rx or tx:
      rows.append([day, "cellular", DRIVE_PREFIX + route, rx, tx])
  return rows


def report_rows(days: int = REPORT_DAYS, ledger: dict | None = None) -> list[list]:
  if ledger is None:
    try:
      with open(os.path.join(ledger_dir(), "ledger.json")) as f:
        ledger = json.load(f)
    except (OSError, ValueError):
      return []
  today = datetime.datetime.now(datetime.UTC).date()
  rows: list[list] = []
  for offset in range(days):
    day = (today - datetime.timedelta(days=offset)).isoformat()
    bucket = ledger.get("days", {}).get(day)
    if bucket:
      rows += _day_rows(day, bucket)
  return rows


_sent_rows: dict[tuple[str, str, str], tuple[int, int]] = {}


def report_payload(days: int = REPORT_DAYS) -> dict | None:
  rows = [row for row in report_rows(days) if _sent_rows.get((row[0], row[1], row[2])) != (row[3], row[4])]
  return {"v": 2, "rows": rows[:MAX_ROWS_PER_REPORT]} if rows else None


def mark_sent(payload: dict | None) -> None:
  for row in (payload or {}).get("rows", []):
    _sent_rows[(row[0], row[1], row[2])] = (row[3], row[4])
  oldest = (datetime.datetime.now(datetime.UTC).date() - datetime.timedelta(days=REPORT_DAYS)).isoformat()
  for key in [key for key in _sent_rows if key[0] < oldest]:
    del _sent_rows[key]


def forget_sent() -> None:
  _sent_rows.clear()
