# Copyright (c) 2026 IQ.Lvbs. All rights reserved. https://iqlvbs.com/terms
import datetime
import io
import ipaddress
import json
import os
import re
import sys
import tarfile
import time
from dataclasses import dataclass, field

from iqpilot.system import soc_watchdog

BUNDLE_VERSION = 1
FILTER_VERSION = 2
PACKED_MAGIC = (b"\x1f\x8b", b"\x28\xb5\x2f\xfd", b"\xfd7zXZ\x00", b"PK\x03\x04", b"BZh9")
PREVIOUS_BOOT_MARGIN_S = 5.0
KMSG_TAIL = 2 * 1024 * 1024
SWAGLOG_TAIL = 4 * 1024 * 1024
TEXT_TAIL = 256 * 1024
PSTORE_MAX = 4 * 1024 * 1024
BOOT_SNAPSHOTS_KEPT = 6
COLLECTED_KEPT = 64
POLL_S = 5.0
SNAPSHOT_S = 30.0

KMSG_NAME = re.compile(r"^(\d{6})-([0-9a-f]{8})\.log$")
KDUMP_NAME = re.compile(r"^([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\.txt$")
KDUMP_TAIL = 1024 * 1024

IPV4 = re.compile(rb"(?<![\d.])(?:(?:25[0-5]|2[0-4]\d|1?\d?\d)\.){3}(?:25[0-5]|2[0-4]\d|1?\d?\d)(?!\d|\.\d)")
IPV6 = re.compile(rb"(?<![0-9A-Za-z_.])[0-9A-Fa-f]{0,4}(?::[0-9A-Fa-f]{0,4}){2,7}(?![0-9A-Za-z_:])")
MAC = re.compile(rb"(?<![0-9A-Fa-f])[0-9A-Fa-f]{2}([:_-])(?:[0-9A-Fa-f]{2}\1){4}[0-9A-Fa-f]{2}(?![0-9A-Fa-f])")
MAC_PARAM = re.compile(rb"(?i)(?:wifi|bt)macaddr=([0-9a-f]{12})")
SERIAL_VALUES = (
  re.compile(rb"androidboot\.serialno=([^\s\"',]+)"),
  re.compile(rb"SerialNumber:[ \t]*([^\s\"',]+)"),
  re.compile(rb"(?i)(?<![A-Za-z0-9])(?:serial[_ ]?number|serialno|hardware_?serial|panda_?serial|hw_serial|serial)"
             rb"(?:\\*[\"'])?[ \t]*[:=][ \t]*(?:\\*[\"'])?((?=[A-Za-z._-]*\d)[A-Za-z0-9._-]{6,})"),
)
PANDA_SERIAL = re.compile(rb"(?<![0-9A-Fa-f])[0-9A-Fa-f]{24}(?![0-9A-Fa-f])")
DONGLE_VALUE = re.compile(rb"(?i)dongle[_ ]?id(?:\\*[\"'])?[ \t]*[:=]?[ \t]*(?:\\*[\"'])?([0-9a-f]{16})(?![0-9a-f])")
IMEI_NAMED = re.compile(rb"(?i)imei[^0-9\n]{0,16}(\d(?:[ -]?\d){13,15})(?!\d)")
IMEI_BARE = re.compile(rb"(?<![0-9A-Za-z_.])(?:35|86)\d{13}(?![0-9A-Za-z_.])")
ICCID_NAMED = re.compile(rb"(?i)iccid[^0-9\n]{0,16}(\d(?:[ -]?\d){17,21}[Ff]?)")
VALUE_GAP = rb"(?:[ :_-]|\r?\n(?:\[[ \d.]*\] )?)?"
NOT_NEWLINE = re.compile(rb"[^\r\n]")
SWAGLOG = "swaglog/"
ICCID_BARE = re.compile(rb"(?<![0-9A-Za-z_.])89\d{17,18}[Ff]?(?![0-9A-Za-z_.])")
SSID = re.compile(rb"(?i)(?:(?<![A-Za-z0-9_])b?ssids?(?=[\"' \t:=])|(?<=_)ssid(?=[\"']?[ \t]*[:=]))"
                  rb"[\"']?[ \t]*[:=]?[ \t]*(\"(?:\\.|[^\"\\\n])*\"|'[^'\n]*'|[^\r\n\x00]+)")
JWT = re.compile(rb"(?<![A-Za-z0-9_-])eyJ[A-Za-z0-9_-]{10,}(?:\.[A-Za-z0-9_-]*){0,4}")
QUOTE = rb"(?:\\*[\"'])?"
ASSIGN = QUOTE + rb"[ \t]*[:=][ \t]*"
QUOTED = rb"\\*([\"'])((?:(?!\\*\1)[^\r\n]){%d,})"
AUTH_HEADER = re.compile(rb"(?i)(?:authorization|(?<![A-Za-z])(?:set-)?cookie)" + ASSIGN + QUOTE + rb"((?:(?!\\*[\"'])[^\r\n])+)")
BEARER = re.compile(rb"(?i)(?<![A-Za-z])bearer[ \t]+([A-Za-z0-9._~+/=-]{8,})")
NAMED_SECRET = re.compile(rb"(?i)(?:token|secret|passw(?:or)?d|(?<![A-Za-z])psk|api[_-]?key|private[_-]?key|jwt)" + ASSIGN +
                          rb"(?:" + QUOTED % 4 + rb"|([^\s\"'\\,;&}:=][^\s\"',;&}]{3,}))")
PLACE_NAMED = re.compile(rb"(?i)(?:place_?name|destination)" + ASSIGN + rb"(?:" + QUOTED % 1 + rb"|([^\s\"'\\{\[][^\r\n\"']*))")
ADDRESS_NAMED = re.compile(rb"(?i)(?:address|(?<![A-Za-z_])(?:home|work))" + ASSIGN + QUOTED % 1)
KEY_BLOCK = re.compile(rb"(?s)-----BEGIN [A-Z0-9 ]*PRIVATE KEY[A-Z ]*-----((?:(?!-----END)[A-Za-z0-9+/=\\\s:,\-]){0,20000})")
PREFIXED_TOKEN = re.compile(rb"(?<![A-Za-z0-9_])(?:hf_|gh[pousr]_|github_pat_)[A-Za-z0-9_]{8,}")
QUERY_SECRET = re.compile(rb"(?i)[?&](?:sig|signature|x-amz-signature|x-amz-credential|auth|key|code)=([^&\s\"']+)")
URL_CREDENTIALS = re.compile(rb"(?<=://)([^/\s@\"'?#]+)@")
EMAIL = re.compile(rb"(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]+@(?![A-Za-z0-9.-]*\.(?:service|socket|target|timer|mount|slice|scope|device)(?![A-Za-z]))"
                   rb"(?:[A-Za-z0-9-]+\.)+[A-Za-z]{2,}")
VIN_NAMED = re.compile(rb"(?i)(?<![A-Za-z])(?:car)?vin(?:number)?" + QUOTE + rb"[ \t]*[:= ][ \t]*" + QUOTE +
                       rb"([A-HJ-NPR-Z0-9]{17})(?![A-Za-z0-9])")
VIN_BARE = re.compile(rb"(?<![A-Za-z0-9])(?=[0-9]{0,10}[A-HJ-NPR-Z])[A-HJ-NPR-Z0-9]{13}[0-9]{4}(?![A-Za-z0-9])")
COORDINATE_NAMED = re.compile(rb"(?i)(?<![A-Za-z])(?:gps)?(?:latitude|longitude|lat|lon|lng)(?:deg)?" + ASSIGN + QUOTE + rb"(-?\d{1,3}\.\d{2,})")
COORDINATE_PAIR = re.compile(rb"(?<![\d.])(-?\d{1,3}\.\d{4,}(?:[ \t]*,[ \t]*|[ \t]+)-?\d{1,3}\.\d{4,}|"
                             rb"-?\d{1,3}\.\d{2,}(?:[ \t]*,[ \t]*|[ \t]+)-\d{1,3}\.\d{2,})(?![\d.])")
POSITION_PAIR = re.compile(rb"(?i)(?<![A-Za-z])(?:pos|position|loc|location|gps|coords?|coordinates)" + QUOTE + rb"[ \t:=\[\(]*"
                           rb"(-?\d{1,3}\.\d{2,}[ \t,]+-?\d{1,3}\.\d{2,})")
NMEA = re.compile(rb"\$G[A-Z](?:GGA|RMC|GLL|GNS),([^\r\n*]+)")
ROUTE = re.compile(rb"(?<![0-9A-Za-z])(([0-9a-f]{16})(?:\||/|_|%7[Cc])(?:\d{4}-\d{2}-\d{2}--\d{2}-\d{2}-\d{2}|[0-9a-f]{8}--[0-9a-f]{10}))")
ROUTE_BARE = re.compile(rb"(?<![0-9A-Za-z])(?:\d{4}-\d{2}-\d{2}--\d{2}-\d{2}-\d{2}|[0-9a-f]{8}--[0-9a-f]{10})(?![0-9a-f])")


def luhn(digits: bytes) -> bool:
  total = 0
  for i, byte in enumerate(reversed(digits)):
    d = (byte - 48) * (2 if i % 2 else 1)
    total += d - 9 if d > 9 else d
  return total % 10 == 0


def starred(match: re.Match, group: int = 0) -> bytes:
  whole = match.group(0)
  start, end = (i - match.start(0) for i in match.span(group))
  return whole[:start] + b"*" * (end - start) + whole[end:]


def star_ipv6(match: re.Match) -> bytes:
  text = match.group(0)
  if not any(48 <= c <= 57 for c in text):
    return text
  try:
    ipaddress.IPv6Address(text.decode())
  except ValueError:
    return text
  return starred(match)


PROGRAM_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_.\-]{0,39}")
FILE_NAME = re.compile(r"[A-Za-z0-9_\-]{1,56}\.[a-z]{1,3}")
EVENT_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_.]{0,63}")
LONG_NUMBER = re.compile(r"\d{3}")
LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")
TRACE_HEADS = ("Traceback (most recent call last):", "During handling of the above exception, another exception occurred:",
               "The above exception was the direct cause of the following exception:")
TRACE_FRAME = re.compile(r"\s*File \"(?:[^\"]*/)?([^\"/]+)\", line (\d{1,6})(?:, in (<?[A-Za-z_][A-Za-z0-9_]{0,63}>?))?\s*")
TRACE_ERROR = re.compile(r"((?:[a-z_][A-Za-z0-9_]{0,30}\.){0,5}[A-Z][A-Za-z0-9_]{0,60}(?:Error|Exception|Exit|Interrupt|Warning|Iteration|Timeout|Refused))"
                         r"(?::.*)?")


def named(pattern: re.Pattern, value: object) -> str | None:
  if not isinstance(value, str) or pattern.fullmatch(value) is None:
    return None
  return value


def event_name(value: object) -> str | None:
  name = named(EVENT_NAME, value)
  return None if name is None or LONG_NUMBER.search(name) else name


def trace_lines(text: str) -> list[str]:
  out: list[str] = []
  lines = withheld = 0

  def flush() -> None:
    nonlocal lines, withheld
    if lines:
      out.append(f"message withheld ({lines} lines, {withheld} chars)")
    lines = withheld = 0

  for line in text.split("\n"):
    frame = TRACE_FRAME.fullmatch(line)
    error = TRACE_ERROR.fullmatch(line)
    if frame is not None and FILE_NAME.fullmatch(frame.group(1)):
      kept = f'  File "{frame.group(1)}", line {frame.group(2)}' + (f", in {frame.group(3)}" if frame.group(3) else "")
    elif line.strip() in TRACE_HEADS:
      kept = line.strip()
    elif error is not None and LONG_NUMBER.search(error.group(1)) is None:
      kept = error.group(1)
    else:
      if line.strip():
        lines += 1
        withheld += len(line)
      continue
    flush()
    out.append(kept)
  flush()
  return out


def swaglog_record(line: str) -> str:
  try:
    record = json.loads(line)
  except (ValueError, RecursionError):
    record = None
  if not isinstance(record, dict):
    return f"message withheld ({len(line)} chars)"
  kept: dict = {}
  for key in ("created", "levelnum", "lineno"):
    if type(record.get(key)) in (int, float):
      kept[key] = record[key]
  if record.get("level") in LEVELS:
    kept["level"] = record["level"]
  context = record.get("ctx")
  daemon = named(PROGRAM_NAME, context.get("daemon", context.get("daemon$s"))) if isinstance(context, dict) else None
  if daemon is not None:
    kept["program"] = daemon
  filename = named(FILE_NAME, record.get("filename"))
  if filename is not None:
    kept["file"] = filename
  message = record.get("msg", record.get("msg$s"))
  event = event_name(message.get("event", message.get("event$s"))) if isinstance(message, dict) else None
  if event is not None:
    kept["event"] = event
  else:
    text = message if isinstance(message, str) else json.dumps(message)
    kept["msg"] = f"message withheld ({len(text)} chars)"
  trace = record.get("exc_info", record.get("exc_info$s"))
  if isinstance(trace, str):
    kept["exc"] = trace_lines(trace)
  return json.dumps(kept, separators=(",", ":"))


def reduce_swaglog(data: bytes) -> bytes:
  return "".join(f"{swaglog_record(line)}\n" for line in data.decode("utf-8", "replace").split("\n") if line.strip()).encode()


def reduce_output(data: bytes) -> bytes:
  return "".join(f"{line}\n" for line in trace_lines(data.decode("utf-8", "replace"))).encode()


STAMP = r"(\[ *\d{1,7}\.\d{1,9}\]|[A-Z][a-z]{2} +\d{1,2} \d\d:\d\d:\d\d(?:\.\d+)?|\d{4}-\d\d-\d\dT[0-9:.+\-Z]{8,24})"
JOURNAL_LINE = re.compile(STAMP + r" (?:\S+ )?([A-Za-z0-9_./\-]{1,48})(?:\[\d{0,10}\])?: ?(.*)")
KEPT_WHOLE = frozenset({"runit", "runsv", "runsvdir", "runsvchdir", "udevd", "eudev", "dracut", "mdev"})
EXIT_CODE = re.compile(r"(?i)\bexit(?:ed)?(?: with)?(?: status| code)?[ =:]{1,3}(-?\d{1,3})(?![\d.])")


KERNEL_RECORD = re.compile(r"(?:(\d{1,5}),\d+,\d+,[^;]*;|<(\d{1,5})>)(\[ *\d+\.\d+\] ?)?(.*)")
OWN_TAGS = frozenset({"iq-stage1", "iq-services", "iq-bootguard", "iq-factory-reset", "iq-keylabel", "iq-store-label", "iq-nvme-media",
                      "iq-emac-usb", "iq-usb-host", "iq-sv-backoff", "iqdspd", "[hardware]", "[power drop monitor]"})
OWN_LINE = re.compile(r"(\[[a-z ]{1,30}\]|[a-z0-9\-]{1,30}:) ?(.*)")
FIRST_USER_PRIORITY = 8
KERNEL_FILES = ("kmsg/", "pstore/", "kdump/")


def outcome(message: str) -> str:
  code = EXIT_CODE.search(message)
  return f"exit code {code.group(1)}" if code else f"message withheld ({len(message)} chars)"


def program_line(body: str) -> str:
  own = OWN_LINE.fullmatch(body)
  if own is None or own.group(1).rstrip(":") not in OWN_TAGS:
    return outcome(body)
  return f"{own.group(1)} {outcome(own.group(2))}"


def reduce_kernel(data: bytes) -> bytes:
  out: list[str] = []
  unknown = 0
  whole = False
  for line in data.decode("utf-8", "replace").split("\n"):
    record = KERNEL_RECORD.fullmatch(line)
    if record is None:
      if whole and line.startswith(" "):
        out.append(line)
      else:
        whole = False
        unknown += bool(line.strip())
      continue
    whole = int(record.group(1) or record.group(2)) < FIRST_USER_PRIORITY
    body = record.group(4)
    out.append(line if whole else line[:len(line) - len(body)] + program_line(body))
  if unknown:
    out.append(f"{unknown} lines without a facility withheld")
  return "".join(f"{line}\n" for line in out).encode()


def journal_line(line: str) -> str:
  parsed = JOURNAL_LINE.fullmatch(line)
  program = None if parsed is None else parsed.group(2)
  if program is None or LONG_NUMBER.search(program):
    return f"message withheld ({len(line)} chars)"
  stamp, message = parsed.group(1), parsed.group(3)
  if program == "kernel":
    return f"{stamp} {program}: message withheld ({len(message)} chars)"
  if program in KEPT_WHOLE:
    return f"{stamp} {program}: {message}"
  return f"{stamp} {program}: {outcome(message)}"


def reduce_journal(data: bytes) -> bytes:
  return "".join(f"{journal_line(line)}\n" for line in data.decode("utf-8", "replace").split("\n") if line.strip()).encode()


def reducer(name: str):
  if name == "journal":
    return reduce_journal
  if name == "kmsg":
    return reduce_kernel
  if name.startswith(KERNEL_FILES):
    return reduce_kernel
  if name.startswith(SWAGLOG):
    return reduce_swaglog
  return reduce_output if name in ("hephaestusd.out", "output") else None


def private_values(files: list[tuple[str, bytes]], known: list[str]) -> re.Pattern | None:
  values = {v.encode() for v in known if len(v) >= 8}
  for _, data in files:
    learned = [v for pattern in (*SERIAL_VALUES, DONGLE_VALUE, VIN_NAMED) for v in pattern.findall(data)]
    learned.extend(dongle for _, dongle in ROUTE.findall(data))
    values.update(v for v in learned if len(v) >= 8 and any(48 <= c <= 57 for c in v))
  if not values:
    return None
  spelled = (VALUE_GAP.join(re.escape(bytes([c])) for c in v) for v in sorted(values, key=len, reverse=True))
  return re.compile(b"|".join(spelled), re.IGNORECASE)


def scrub(data: bytes, values: re.Pattern | None) -> bytes:
  if values is not None:
    data = values.sub(lambda m: NOT_NEWLINE.sub(b"*", m.group(0)), data)
  data = KEY_BLOCK.sub(lambda m: m.group(0)[:m.start(1) - m.start(0)] + NOT_NEWLINE.sub(b"*", m.group(1)), data)
  data = URL_CREDENTIALS.sub(lambda m: starred(m, 1), data)
  for pattern in (JWT, PREFIXED_TOKEN, EMAIL, VIN_BARE):
    data = pattern.sub(starred, data)
  for pattern in (AUTH_HEADER, BEARER, NAMED_SECRET, QUERY_SECRET, VIN_NAMED, PLACE_NAMED, ADDRESS_NAMED, COORDINATE_NAMED, COORDINATE_PAIR,
                  POSITION_PAIR, NMEA, ROUTE, *SERIAL_VALUES, DONGLE_VALUE, MAC_PARAM, IMEI_NAMED, ICCID_NAMED, SSID):
    data = pattern.sub(lambda m: starred(m, m.lastindex), data)
  data = ROUTE_BARE.sub(starred, data)
  data = IPV4.sub(starred, data)
  data = IPV6.sub(star_ipv6, data)
  data = MAC.sub(starred, data)
  data = PANDA_SERIAL.sub(starred, data)
  data = ICCID_BARE.sub(starred, data)
  return IMEI_BARE.sub(lambda m: starred(m) if luhn(m.group(0)) else m.group(0), data)


def default_report_root() -> str:
  from iqpilot.system.hardware import PC
  from iqpilot.system.hardware.hw import Paths
  return os.path.join(Paths.iq_home(), "crash_reports", "soc_hang") if PC else "/data/crash_reports/soc_hang"


def default_kdump_dir() -> str:
  from iqpilot.system.hardware import PC
  from iqpilot.system.hardware.hw import Paths
  return os.path.join(Paths.iq_home(), "crash_reports", "kdump") if PC else "/data/crash_reports/kdump"


@dataclass
class Sources:
  report_root: str = field(default_factory=default_report_root)
  pstore: str = "/sys/fs/pstore"
  pstore_copy: str = "/data/boot-diag/pstore"
  kmsg_dir: str = "/data/boot-diag/kmsg"
  kdump_dir: str = field(default_factory=default_kdump_dir)
  shutdown_log: str = "/data/boot-diag/shutdown.log"
  bootguard_log: str = "/data/bootguard.log"
  swaglog_dir: str = "/data/log"
  hephaestusd_log: str = "/data/log/hephaestusd.out"
  boot_phases: str = "/run/boot-phases"
  swaglog_boundary: str = soc_watchdog.SWAGLOG_BOUNDARY
  boot_id: str = soc_watchdog.BOOT_ID_PATH

  @property
  def boots_dir(self) -> str:
    return os.path.join(self.report_root, "boots")

  @property
  def collected_dir(self) -> str:
    return os.path.join(self.report_root, ".collected")


def uptime() -> float:
  return soc_watchdog.boottime()


def boot8(boot_id: str) -> str:
  return boot_id.replace("-", "")[:8].lower()


def read_tail(path: str, limit: int) -> bytes | None:
  try:
    with open(path, "rb") as f:
      f.seek(0, os.SEEK_END)
      size = f.tell()
      f.seek(max(0, size - limit))
      return f.read()
  except OSError:
    return None


def atomic_write(path: str, data: bytes) -> None:
  tmp = f"{path}.tmp{os.getpid()}"
  with open(tmp, "wb") as f:
    f.write(data)
    f.flush()
    os.fsync(f.fileno())
  os.replace(tmp, path)


def read_boundary(src: Sources) -> int | None:
  try:
    with open(src.swaglog_boundary) as f:
      return int(f.read().strip())
  except (OSError, ValueError):
    return None


def snapshot_boot_phases(src: Sources, current_boot8: str) -> None:
  data = read_tail(src.boot_phases, TEXT_TAIL)
  if not data or not current_boot8:
    return
  os.makedirs(src.boots_dir, exist_ok=True)
  dest = os.path.join(src.boots_dir, f"{current_boot8}.boot-phases")
  existing = read_tail(dest, TEXT_TAIL)
  if existing != data:
    atomic_write(dest, data)
  snapshots = sorted((os.path.getmtime(os.path.join(src.boots_dir, n)), n) for n in os.listdir(src.boots_dir) if n.endswith(".boot-phases"))
  for _, name in snapshots[:-BOOT_SNAPSHOTS_KEPT]:
    if not name.startswith(current_boot8):
      os.unlink(os.path.join(src.boots_dir, name))


def kmsg_files(src: Sources) -> list[tuple[int, str, str]]:
  try:
    names = os.listdir(src.kmsg_dir)
  except OSError:
    return []
  files = []
  for name in names:
    m = KMSG_NAME.match(name)
    if m:
      files.append((int(m.group(1)), m.group(2), os.path.join(src.kmsg_dir, name)))
  return sorted(files)


def previous_boot8(src: Sources, current_boot8: str) -> str:
  others = [b for _, b, _ in kmsg_files(src) if b != current_boot8]
  if others:
    return others[-1]
  try:
    snapshots = sorted((os.path.getmtime(os.path.join(src.boots_dir, n)), n[:8]) for n in os.listdir(src.boots_dir) if n.endswith(".boot-phases"))
  except OSError:
    snapshots = []
  others = [b for _, b in snapshots if b != current_boot8]
  return others[-1] if others else ""


def hang_in_previous_boot(record: dict) -> bool:
  return float(record.get("age_s", 0)) + PREVIOUS_BOOT_MARGIN_S >= float(record.get("observed_uptime_s", 0))


def record_key(record: dict, hang_boot8: str) -> str:
  return f"panda_{int(record.get('count', 0)):05d}_{hang_boot8 or 'unknown'}"


def list_dir(path: str) -> list[str]:
  try:
    return sorted(os.listdir(path))
  except OSError:
    return []


def pstore_files(src: Sources) -> list[tuple[str, bytes]]:
  for directory in (src.pstore, src.pstore_copy):
    files = []
    for name in list_dir(directory):
      if name.endswith(".enc.z"):
        continue
      data = read_tail(os.path.join(directory, name), PSTORE_MAX)
      if data is not None:
        files.append((f"pstore/{name}", data))
    if files:
      return files
  return []


def swaglog_tail(src: Sources, previous: bool) -> list[tuple[str, bytes]]:
  indexes = soc_watchdog.swaglog_indexes(src.swaglog_dir)
  boundary = read_boundary(src)
  if boundary is not None:
    indexes = [i for i in indexes if (i <= boundary) == previous]
  picked: list[tuple[str, bytes]] = []
  total = 0
  for index in reversed(indexes):
    name = f"swaglog.{index:010d}"
    data = read_tail(os.path.join(src.swaglog_dir, name), SWAGLOG_TAIL)
    if data is None:
      continue
    if picked and total + len(data) > SWAGLOG_TAIL:
      break
    picked.append((name, data))
    total += len(data)
  return list(reversed(picked))


def collect(record: dict, src: Sources, dongle_id: str = "", build: dict | None = None) -> dict | None:
  current_boot = soc_watchdog.boot_id(src.boot_id)
  current_boot8 = boot8(current_boot)
  previous = hang_in_previous_boot(record)
  hang_boot8 = previous_boot8(src, current_boot8) if previous else current_boot8
  key = record_key(record, hang_boot8)
  if os.path.exists(os.path.join(src.collected_dir, key)):
    return None

  files: list[tuple[str, bytes]] = []

  files.extend(pstore_files(src))

  kmsg = [path for _, b, path in kmsg_files(src) if b == hang_boot8]
  if kmsg:
    data = read_tail(kmsg[-1], KMSG_TAIL)
    if data is not None:
      files.append((f"kmsg/{os.path.basename(kmsg[-1])}", data))

  phases = src.boot_phases if not previous else os.path.join(src.boots_dir, f"{hang_boot8}.boot-phases")
  data = read_tail(phases, TEXT_TAIL)
  if data is not None:
    files.append(("boot-phases.txt", data))

  for name, data in swaglog_tail(src, previous):
    files.append((f"swaglog/{name}", data))

  for arc, path in (("shutdown.log", src.shutdown_log), ("bootguard.log", src.bootguard_log), ("hephaestusd.out", src.hephaestusd_log)):
    data = read_tail(path, TEXT_TAIL)
    if data is not None:
      files.append((arc, data))

  created = datetime.datetime.now(datetime.UTC)
  manifest = {
    "version": BUNDLE_VERSION,
    "kind": "soc_hang",
    "name": key,
    "dongle_id": dongle_id,
    "created_at": created.isoformat(),
    "report_boot_id": current_boot,
    "hang_boot": "previous" if previous else "current",
    "hang_boot_id": hang_boot8,
    "uptime_s": round(uptime(), 1),
    "hang_seconds_ago": float(record.get("age_s", 0)) + max(0.0, uptime() - float(record.get("observed_uptime_s", 0))),
    "record": {k: v for k, v in record.items() if k != "panda_serial"},
    "build": build or {},
    "filter": FILTER_VERSION,
  }
  write_bundle(src, key, manifest, files, created, [dongle_id, str(record.get("panda_serial", ""))])
  return manifest


def scrub_files(files: list[tuple[str, bytes]], known: list[str]) -> list[tuple[str, bytes]]:
  values = private_values(files, known)
  out: list[tuple[str, bytes]] = []
  for name, data in files:
    try:
      if data.startswith(PACKED_MAGIC):
        raise ValueError("packed data cannot be cleaned")
      reduce = reducer(name)
      out.append((name, scrub(data if reduce is None else reduce(data), values)))
    except Exception:
      continue
  return out


def clean_stream(source, sink, known: list[str], kind: str = "output") -> int:
  cleaned = scrub_files([(kind if kind in ("journal", "kmsg") else "output", source.read())], known)
  if not cleaned:
    return 1
  sink.write(cleaned[0][1])
  sink.flush()
  return 0


def clean_stdin(kind: str = "output") -> int:
  try:
    from iqpilot.common.params import Params
    dongle_id = Params().get("DongleId")
  except Exception:
    dongle_id = None
  return clean_stream(sys.stdin.buffer, sys.stdout.buffer, [dongle_id] if isinstance(dongle_id, str) else [], kind)


def write_bundle(src: Sources, key: str, manifest: dict, files: list[tuple[str, bytes]], created: datetime.datetime,
                 known: list[str]) -> None:
  files = scrub_files(files, known)
  manifest["files"] = [{"name": name, "size": len(data)} for name, data in files]
  manifest_bytes = json.dumps(manifest, indent=2, sort_keys=True).encode()
  os.makedirs(src.report_root, exist_ok=True)
  buf = io.BytesIO()
  with tarfile.open(fileobj=buf, mode="w:gz") as tar:
    for name, data in [("manifest.json", manifest_bytes), *files]:
      info = tarfile.TarInfo(f"{key}/{name}")
      info.size = len(data)
      info.mtime = int(created.timestamp())
      tar.addfile(info, io.BytesIO(data))
  atomic_write(os.path.join(src.report_root, f"{key}.tar.gz"), buf.getvalue())
  atomic_write(os.path.join(src.report_root, f"{key}.json"), manifest_bytes)

  os.makedirs(src.collected_dir, exist_ok=True)
  atomic_write(os.path.join(src.collected_dir, key), b"")
  markers = sorted((os.path.getmtime(os.path.join(src.collected_dir, n)), n) for n in os.listdir(src.collected_dir))
  for _, name in markers[:-COLLECTED_KEPT]:
    os.unlink(os.path.join(src.collected_dir, name))


def collect_kdumps(src: Sources, dongle_id: str = "", build: dict | None = None) -> list[dict]:
  current_boot = soc_watchdog.boot_id(src.boot_id)
  manifests = []
  for name in list_dir(src.kdump_dir):
    m = KDUMP_NAME.match(name)
    if m is None:
      continue
    path = os.path.join(src.kdump_dir, name)
    crashed_boot = m.group(1)
    crashed_boot8 = boot8(crashed_boot)
    key = f"kdump-{crashed_boot8}"
    if os.path.exists(os.path.join(src.collected_dir, key)):
      os.unlink(path)
      continue
    dmesg = read_tail(path, KDUMP_TAIL)
    try:
      written = os.path.getmtime(path)
    except OSError:
      continue
    if dmesg is None:
      continue

    files: list[tuple[str, bytes]] = [(f"kdump/{name}", dmesg)]
    files.extend(pstore_files(src))
    kmsg = [p for _, b, p in kmsg_files(src) if b == crashed_boot8]
    if kmsg:
      data = read_tail(kmsg[-1], KMSG_TAIL)
      if data is not None:
        files.append((f"kmsg/{os.path.basename(kmsg[-1])}", data))
    data = read_tail(os.path.join(src.boots_dir, f"{crashed_boot8}.boot-phases"), TEXT_TAIL)
    if data is not None:
      files.append(("boot-phases.txt", data))
    for arc, log in (("shutdown.log", src.shutdown_log), ("bootguard.log", src.bootguard_log)):
      data = read_tail(log, TEXT_TAIL)
      if data is not None:
        files.append((arc, data))

    created = datetime.datetime.now(datetime.UTC)
    manifest = {
      "version": BUNDLE_VERSION,
      "kind": "kernel_panic",
      "name": key,
      "dongle_id": dongle_id,
      "created_at": created.isoformat(),
      "report_boot_id": current_boot,
      "hang_boot": "previous",
      "hang_boot_id": crashed_boot8,
      "uptime_s": round(uptime(), 1),
      "hang_seconds_ago": max(0.0, created.timestamp() - written),
      "record": {"reason": "kernel_panic", "boot_id": crashed_boot},
      "build": build or {},
      "filter": FILTER_VERSION,
    }
    write_bundle(src, key, manifest, files, created, [dongle_id])
    os.unlink(path)
    manifests.append(manifest)
  return manifests


def build_info() -> dict:
  try:
    from iqpilot.system.version import get_build_metadata
    meta = get_build_metadata()
    return {"version": meta.openpilot.version, "commit": meta.openpilot.git_commit, "channel": meta.channel}
  except Exception:
    return {}


def step(params, src: Sources, state: dict) -> dict | None:
  now = time.monotonic()
  current_boot8 = boot8(soc_watchdog.boot_id(src.boot_id))
  if now - state.get("snapshot", -SNAPSHOT_S) >= SNAPSHOT_S:
    state["snapshot"] = now
    snapshot_boot_phases(src, current_boot8)
    dongle_id = params.get("DongleId") or ""
    for manifest in collect_kdumps(src, dongle_id=dongle_id if isinstance(dongle_id, str) else "", build=build_info()):
      state.setdefault("kdumps", []).append(manifest["name"])

  record = soc_watchdog.pending_record(params)
  if record is None or record.get("boot_id", "") != soc_watchdog.boot_id(src.boot_id):
    return None
  dongle_id = params.get("DongleId") or ""
  return collect(record, src, dongle_id=dongle_id if isinstance(dongle_id, str) else "", build=build_info())


def collect_pending(src: Sources | None = None) -> bool:
  from iqpilot.common.params import Params
  from iqpilot.common.swaglog import cloudlog

  src = src or Sources()
  try:
    params = Params()
    manifest = step(params, src, {"snapshot": time.monotonic()})
    if manifest is not None:
      cloudlog.event("soc_hang.bundle_collected", name=manifest["name"], hang_boot=manifest["hang_boot"],
                     files=len(manifest["files"]), error=True)
    dongle_id = params.get("DongleId") or ""
    for kdump in collect_kdumps(src, dongle_id=dongle_id if isinstance(dongle_id, str) else "", build=build_info()):
      cloudlog.event("soc_hang.kdump_collected", name=kdump["name"], error=True)
  except Exception:
    cloudlog.exception("soc_hang.collect_failed")
    return False
  return True


if __name__ == "__main__":
  raise SystemExit(clean_stdin(*sys.argv[2:3]) if sys.argv[1:2] == ["--clean"] else 0 if collect_pending() else 1)
