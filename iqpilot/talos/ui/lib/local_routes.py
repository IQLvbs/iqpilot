from __future__ import annotations

import re
from struct import error as struct_error
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from iqpilot.system.hardware.hw import Paths

_utc_offset_cache: int | None = None


def utc_offset_hours() -> int:
  global _utc_offset_cache
  if _utc_offset_cache is not None:
    return _utc_offset_cache
  offset = 0
  try:
    from iqpilot.talos.ui.lib.nav_helpers import current_or_last_gps_position
    lat, lon, _, have_fix = current_or_last_gps_position()
    if have_fix:
      offset = int(round(lon / 15.0))
      month = datetime.now(timezone.utc).month
      northern_dst = 3 <= month <= 10
      if (lat >= 0 and northern_dst) or (lat < 0 and not northern_dst):
        offset += 1
      offset = max(-12, min(14, offset))
  except Exception:
    offset = 0
  _utc_offset_cache = offset
  return offset


def format_local_time(epoch_seconds: float) -> str:
  if epoch_seconds <= 0:
    return "Recorded route"
  dt = datetime.fromtimestamp(epoch_seconds, timezone(timedelta(hours=utc_offset_hours())))
  return f"{dt.strftime('%b')} {dt.day} {dt.strftime('%I:%M %p').lstrip('0').lower()}"

SEGMENT_DIR_RE = re.compile(r"^(?P<route>[0-9a-f]{8}--[0-9a-z]{10})--(?P<seg>\d+)$")

CAMERA_FILES: dict[str, tuple[str, ...]] = {
  "road": ("dashcam.ts", "qcamera.ts"),
  "wide": ("ecamera.hevc",),
  "driver": ("dcamera.hevc",),
}
CAMERA_LABELS: dict[str, str] = {
  "road": "Road Cam",
  "wide": "Wide Cam",
  "driver": "Driver Cam",
}
NOMINAL_SEGMENT_SECONDS = 60.0


@dataclass(frozen=True)
class LocalRouteInfo:
  name: str
  label: str
  subtitle: str
  segment_count: int
  cameras: tuple[str, ...]
  modified_at: float
  duration_s: float
  distance_miles: float | None = None


def _scan_segments(root: Path) -> dict[str, dict[int, Path]]:
  routes: dict[str, dict[int, Path]] = {}
  if not root.exists():
    return routes
  for child in root.iterdir():
    try:
      if not child.is_dir():
        continue
    except OSError:
      continue
    m = SEGMENT_DIR_RE.match(child.name)
    if m is None:
      continue
    routes.setdefault(m.group("route"), {})[int(m.group("seg"))] = child
  return routes


def _format_duration(seconds: float) -> str:
  s = max(0, int(round(seconds)))
  h, rem = divmod(s, 3600)
  m, sec = divmod(rem, 60)
  if h:
    return f"{h}h {m:02d}m"
  return f"{m}:{sec:02d}"


def _segment_file(segment_dir: Path, filenames: tuple[str, ...]) -> Path | None:
  for filename in filenames:
    path = segment_dir / filename
    try:
      if path.exists():
        return path
    except OSError:
      continue
  return None


def local_route_camera_paths(route_name: str, camera: str = "road", log_root: str | Path | None = None) -> list[str]:
  root = Path(log_root or Paths.log_root())
  segments = _scan_segments(root).get(route_name, {})
  filenames = CAMERA_FILES.get(camera, CAMERA_FILES["road"])
  return [path.as_posix() for seg_num in sorted(segments) if (path := _segment_file(segments[seg_num], filenames)) is not None]


def local_route_audio_paths(route_name: str, log_root: str | Path | None = None) -> list[str]:
  return local_route_camera_paths(route_name, log_root=log_root)


def local_route_qlog_paths(route_name: str, log_root: str | Path | None = None) -> list[str]:
  root = Path(log_root or Paths.log_root())
  segments = _scan_segments(root).get(route_name, {})
  paths: list[str] = []
  for seg_num in sorted(segments):
    for name in ("qlog.zst", "qlog", "slog.zst"):
      path = segments[seg_num] / name
      try:
        if path.exists():
          paths.append(path.as_posix())
          break
      except OSError:
        continue
  return paths


_METERS_PER_MILE = 1609.344
_segment_meters_cache: dict = {}


def _event_tags(raw: bytes):
  import struct
  from iqpilot.cereal import log as capnp_log
  node = capnp_log.Event.schema.node.struct
  tag_byte = node.discriminantOffset * 2
  pos = 0
  size = len(raw)
  while pos + 8 <= size:
    count = struct.unpack_from("<I", raw, pos)[0] + 1
    table = 4 + 4 * count
    table += table % 8
    words = sum(struct.unpack_from("<%dI" % count, raw, pos + 4))
    end = pos + table + words * 8
    root = struct.unpack_from("<Q", raw, pos + table)[0]
    if end > size or root & 3:
      raise ValueError("unsupported capnp framing")
    offset = ((root & 0xFFFFFFFF) >> 2)
    if offset & (1 << 29):
      offset -= 1 << 30
    data = pos + table + 8 + offset * 8
    yield pos, end, struct.unpack_from("<H", raw, data + tag_byte)[0]
    pos = end


def _segment_meters_fast(raw: bytes, cancel) -> float:
  from iqpilot.cereal import log as capnp_log
  wanted = capnp_log.Event.schema.fields["carState"].proto.discriminantValue
  total = 0.0
  last_t = None
  for start, end, tag in _event_tags(raw):
    if tag != wanted:
      continue
    if cancel is not None and cancel.is_set():
      break
    with capnp_log.Event.from_bytes(raw[start:end]) as evt:
      t = evt.logMonoTime * 1e-9
      v = float(evt.carState.vEgo)
    if last_t is not None and 0.0 < t - last_t < 1.0:
      total += v * (t - last_t)
    last_t = t
  return total


def _segment_meters_slow(path: str, cancel) -> float:
  from iqpilot.tools.lib.logreader import LogReader

  total = 0.0
  last_t = None
  for msg in LogReader(path):
    if cancel is not None and cancel.is_set():
      break
    if msg.which() != "carState":
      continue
    t = msg.logMonoTime * 1e-9
    v = float(msg.carState.vEgo)
    if last_t is not None and 0.0 < t - last_t < 1.0:
      total += v * (t - last_t)
    last_t = t
  return total


def _segment_meters(path: str, cancel) -> float | None:
  import zstandard

  stat = Path(path).stat()
  key = (path, stat.st_size, stat.st_mtime_ns)
  if key in _segment_meters_cache:
    return _segment_meters_cache[key]
  try:
    with open(path, "rb") as f:
      raw = zstandard.ZstdDecompressor().stream_reader(f).read() if path.endswith(".zst") else f.read()
    try:
      meters = _segment_meters_fast(raw, cancel)
    except (ValueError, struct_error):
      meters = _segment_meters_slow(path, cancel)
  except Exception:
    from iqpilot.common.swaglog import cloudlog
    cloudlog.exception(f"route distance: could not read {path}")
    return None
  if cancel is None or not cancel.is_set():
    _segment_meters_cache[key] = meters
  return meters


def compute_route_distance_miles(route_name: str, log_root: str | Path | None = None, cancel=None) -> float | None:
  total_m = 0.0
  readable = 0
  for qlog_path in local_route_qlog_paths(route_name, log_root):
    if cancel is not None and cancel.is_set():
      break
    meters = _segment_meters(qlog_path, cancel)
    if meters is None:
      continue
    readable += 1
    total_m += meters
  if not readable:
    return None
  return total_m / _METERS_PER_MILE


def get_local_route(route_name: str, log_root: str | Path | None = None) -> LocalRouteInfo | None:
  root = Path(log_root or Paths.log_root())
  segments = _scan_segments(root).get(route_name)
  if not segments:
    return None
  return _build_info(route_name, segments)



_TRUNCATED_BELOW_BYTES = 10 << 20
_bytes_per_second: list = [0.0]


def _preview_rate(seg_dir: Path) -> float:
  if _bytes_per_second[0]:
    return _bytes_per_second[0]
  root = seg_dir.parent
  try:
    entries = sorted(root.iterdir())
  except OSError:
    return 0.0
  for d in entries:
    road = _segment_file(d, CAMERA_FILES["road"])
    try:
      size = road.stat().st_size if road is not None else 0
    except OSError:
      continue
    if size >= _TRUNCATED_BELOW_BYTES:
      _bytes_per_second[0] = size / NOMINAL_SEGMENT_SECONDS
      return _bytes_per_second[0]
  return 0.0


def _last_segment_seconds(seg_dir: Path) -> float:
  road = _segment_file(seg_dir, CAMERA_FILES["road"])
  if road is None:
    return NOMINAL_SEGMENT_SECONDS
  try:
    size = road.stat().st_size
  except OSError:
    return NOMINAL_SEGMENT_SECONDS
  if size >= _TRUNCATED_BELOW_BYTES:
    return NOMINAL_SEGMENT_SECONDS
  rate = _preview_rate(seg_dir)
  if rate <= 0.0:
    return NOMINAL_SEGMENT_SECONDS
  return max(0.0, min(NOMINAL_SEGMENT_SECONDS, size / rate))


def _build_info(route_name: str, segments: dict[int, Path]) -> LocalRouteInfo:
  seg_nums = sorted(segments)
  mtimes = []
  for seg_num in seg_nums:
    try:
      mtimes.append(segments[seg_num].stat().st_mtime)
    except OSError:
      pass
  modified_at = max(mtimes) if mtimes else 0.0
  started_at = min(mtimes) if mtimes else 0.0

  cameras: list[str] = []
  for cam in CAMERA_FILES:
    if any(_segment_file(segments[s], CAMERA_FILES[cam]) is not None for s in seg_nums):
      cameras.append(cam)

  segment_count = len(seg_nums)
  duration_s = max(0, segment_count - 1) * NOMINAL_SEGMENT_SECONDS
  if seg_nums:
    duration_s += _last_segment_seconds(segments[seg_nums[-1]])
  cam_names = ", ".join(CAMERA_LABELS[c] for c in cameras) if cameras else "no cameras"
  subtitle = f"{_format_duration(duration_s)}  ·  {cam_names}"

  return LocalRouteInfo(
    name=route_name,
    label=format_local_time(started_at),
    subtitle=subtitle,
    segment_count=segment_count,
    cameras=tuple(cameras),
    modified_at=modified_at,
    duration_s=duration_s,
  )


def list_local_routes(log_root: str | Path | None = None, limit: int = 100) -> list[LocalRouteInfo]:
  root = Path(log_root or Paths.log_root())
  routes = _scan_segments(root)
  infos = [_build_info(name, segs) for name, segs in routes.items()]
  infos.sort(key=lambda info: info.modified_at, reverse=True)
  return infos[:limit]
