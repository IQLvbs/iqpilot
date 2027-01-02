import os
import re
import requests
from functools import cache
from urllib.parse import urlparse
from collections import defaultdict
from itertools import chain

from iqpilot.tools.lib.api import APIError, IQApi, get_token


class RE:
  DONGLE_ID = r'(?P<dongle_id>[a-f0-9]{16})'
  TIMESTAMP = r'(?P<timestamp>[0-9]{4}-[0-9]{2}-[0-9]{2}--[0-9]{2}-[0-9]{2}-[0-9]{2})'
  LOG_ID_V2 = r'(?P<count>[a-f0-9]{8})--(?P<uid>[a-z0-9]{10})'
  LOG_ID = fr'(?P<log_id>(?:{TIMESTAMP}|{LOG_ID_V2}))'
  ROUTE_NAME = fr'(?P<route_name>{DONGLE_ID}[|_/]{LOG_ID})'
  SEGMENT_NAME = fr'{ROUTE_NAME}(?:--|/)(?P<segment_num>[0-9]+)'
  INDEX = r'-?[0-9]+'
  SLICE = fr'(?P<start>{INDEX})?:?(?P<end>{INDEX})?:?(?P<step>{INDEX})?'
  SEGMENT_RANGE = fr'{ROUTE_NAME}(?:(--|/)(?P<slice>({SLICE})))?(?:/(?P<selector>([qra])))?'
  BOOTLOG_NAME = ROUTE_NAME
  LOCAL_SEGMENT = fr'{SEGMENT_NAME}(?:--(?P<file_name>[a-z]+\.[a-z0-9]+))?'


class FileName:
  RLOG = ("rlog.zst", "rlog.bz2")
  QLOG = ("qlog.zst", "qlog.bz2")
  CLOG = ("clog.zst",)
  ILOG = ("ilog.zst",)
  SLOG = ("slog.zst",)
  QCAMERA = ('dashcam.ts', 'qcamera.ts')
  FCAMERA = ('fcamera.hevc',)
  ECAMERA = ('ecamera.hevc',)
  DCAMERA = ('dcamera.hevc',)
  BOOTLOG = ('bootlog.zst', 'bootlog.bz2')


class Route:
  def __init__(self, name, data_dir=None):
    self._name = RouteName(name)
    self.files = None
    if data_dir is not None:
      self._segments = self._get_segments_local(data_dir)
    else:
      self._segments = self._get_segments_remote()
    self.max_seg_number = self._segments[-1].name.segment_num

  @property
  def name(self):
    return self._name

  @property
  def segments(self):
    return self._segments

  def _paths(self, field):
    paths = [None] * (self.max_seg_number + 1)
    for segment in self._segments:
      if segment.name.segment_num >= 0:
        paths[segment.name.segment_num] = getattr(segment, field)
    return paths

  def log_paths(self):
    return self._paths("log_path")

  def qlog_paths(self):
    return self._paths("qlog_path")

  def camera_paths(self):
    return self._paths("camera_path")

  def dcamera_paths(self):
    return self._paths("dcamera_path")

  def ecamera_paths(self):
    return self._paths("ecamera_path")

  def qcamera_paths(self):
    return self._paths("qcamera_path")

  def _get_segments_remote(self):
    api = IQApi(get_token())
    route_files = api.get('v1/route/' + self.name.canonical_name + '/files')
    self.files = [f['url'] if isinstance(f, dict) else f
                  for f in chain.from_iterable(route_files.values())]

    segment_files = defaultdict(list)
    for url in self.files:
      _, dongle_id, time_str, segment_num, fn = urlparse(url).path.rsplit('/', maxsplit=4)
      segment_files[f'{dongle_id}|{time_str}--{segment_num}'].append((url, fn))

    return sorted((Segment.from_files(name, files) for name, files in segment_files.items()), key=lambda seg: seg.name.segment_num)

  def _get_segments_local(self, data_dir):
    segment_files = defaultdict(list)
    route = self.name.canonical_name

    def add_directory(segment_name, directory):
      with os.scandir(directory) as entries:
        for entry in entries:
          segment_files[segment_name].append((entry.path, entry.name))

    with os.scandir(data_dir) as entries:
      for entry in entries:
        if entry.name == route and entry.is_dir():
          with os.scandir(entry.path) as children:
            for child in children:
              if child.name.isdigit() and child.is_dir():
                add_directory(f'{route}--{child.name}', child.path)
          continue

        match = re.fullmatch(RE.LOCAL_SEGMENT, entry.name)
        if match and match['route_name'].replace('_', '|') == route:
          name = f"{route}--{match['segment_num']}"
          if match['file_name']:
            segment_files[name].append((entry.path, match['file_name']))
          elif entry.is_dir():
            add_directory(name, entry.path)

    segments = [Segment.from_files(segment, files) for segment, files in segment_files.items()]

    if len(segments) == 0:
      raise ValueError(f'Could not find segments for route {self.name.canonical_name} in data directory {data_dir}')
    return sorted(segments, key=lambda seg: seg.name.segment_num)


def _first_path(files, names):
  return next((path for path, filename in files if filename in names), None)


def _preferred_path(files, names):
  ranked = sorted((names.index(filename), path) for path, filename in files if filename in names)
  return ranked[0][1] if ranked else None


class Segment:
  def __init__(self, name, log_path, qlog_path, camera_path, dcamera_path, ecamera_path, qcamera_path,
               clog_path=None, ilog_path=None, slog_path=None):
    self._events = None
    self._name = SegmentName(name)
    self.clog_path = clog_path
    self.ilog_path = ilog_path
    self.slog_path = slog_path
    if log_path is None and ilog_path is not None and clog_path is not None:
      log_path = (ilog_path, clog_path)
    self.log_path = log_path
    self.qlog_path = qlog_path if qlog_path is not None else slog_path
    self.camera_path = camera_path
    self.dcamera_path = dcamera_path
    self.ecamera_path = ecamera_path
    self.qcamera_path = qcamera_path

  @classmethod
  def from_files(cls, name, files):
    return cls(
      name,
      _first_path(files, FileName.RLOG),
      _first_path(files, FileName.QLOG),
      _first_path(files, FileName.FCAMERA),
      _first_path(files, FileName.DCAMERA),
      _first_path(files, FileName.ECAMERA),
      _preferred_path(files, FileName.QCAMERA),
      clog_path=_first_path(files, FileName.CLOG),
      ilog_path=_first_path(files, FileName.ILOG),
      slog_path=_first_path(files, FileName.SLOG),
    )

  @property
  def name(self):
    return self._name

  @staticmethod
  @cache
  def _get_route_metadata(route_name: str):
    api = IQApi(get_token())
    return api.get(f'v1/route/{route_name}')

  @property
  def url(self):
    route_name = self._name.route_name.canonical_name
    metadata = self._get_route_metadata(route_name)
    return f'{metadata["url"]}/{self._name.segment_num}'

  @property
  def events(self):
    if not self._events:
      try:
        resp = requests.get(f'{self.url}/events.json')
        resp.raise_for_status()
        self._events = resp.json()
      except Exception as e:
        raise APIError(f'error getting events for segment {self._name}') from e
    return self._events


class RouteName:
  def __init__(self, name_str: str):
    self._name_str = name_str
    delim = next(c for c in self._name_str if c in ("|", "/"))
    self._dongle_id, self._time_str = self._name_str.split(delim)

    assert len(self._dongle_id) == 16, self._name_str
    assert len(self._time_str) == 20, self._name_str
    self._canonical_name = f"{self._dongle_id}|{self._time_str}"

  @property
  def canonical_name(self) -> str: return self._canonical_name

  @property
  def dongle_id(self) -> str: return self._dongle_id

  @property
  def log_id(self) -> str: return self._time_str

  @property
  def time_str(self) -> str: return self._time_str

  def __str__(self) -> str: return self._canonical_name


class SegmentName:
  def __init__(self, name_str: str, allow_route_name=False):
    data_dir_path_separator_index = name_str.rsplit("|", 1)[0].rfind("/")
    use_data_dir = (data_dir_path_separator_index != -1) and ("|" in name_str)
    self._name_str = name_str[data_dir_path_separator_index + 1:] if use_data_dir else name_str
    self._data_dir = name_str[:data_dir_path_separator_index] if use_data_dir else None

    seg_num_delim = "--" if self._name_str.count("--") == 2 else "/"
    name_parts = self._name_str.rsplit(seg_num_delim, 1)
    if allow_route_name and len(name_parts) == 1:
      name_parts.append("-1")
    self._route_name = RouteName(name_parts[0])
    self._num = int(name_parts[1])
    self._canonical_name = f"{self._route_name._dongle_id}|{self._route_name._time_str}--{self._num}"

  @property
  def canonical_name(self) -> str: return self._canonical_name

  @property
  def dongle_id(self) -> str: return self._route_name.dongle_id

  @property
  def time_str(self) -> str: return self._route_name.time_str

  @property
  def log_id(self) -> str: return self._route_name.time_str

  @property
  def segment_num(self) -> int: return self._num

  @property
  def route_name(self) -> RouteName: return self._route_name

  @property
  def data_dir(self) -> str | None: return self._data_dir

  def __str__(self) -> str: return self._canonical_name

@cache
def get_max_seg_number_cached(sr: 'SegmentRange') -> int:
  try:
    api = IQApi(get_token())
    max_seg_number = api.get("/v1/route/" + sr.route_name.replace("/", "|"))["maxqlog"]
    assert isinstance(max_seg_number, int)
    return max_seg_number
  except Exception as e:
    raise Exception("unable to get max_segment_number. ensure you have access to this route or the route is public.") from e


class SegmentRange:
  def __init__(self, segment_range: str):
    m = re.fullmatch(RE.SEGMENT_RANGE, segment_range)
    assert m is not None, f"Segment range is not valid {segment_range}"
    self.m = m

  @property
  def route_name(self) -> str:
    return self.m.group("route_name")

  @property
  def dongle_id(self) -> str:
    return self.m.group("dongle_id")

  @property
  def log_id(self) -> str:
    return self.m.group("log_id")

  @property
  def slice(self) -> str:
    return self.m.group("slice") or ""

  @property
  def selector(self) -> str | None:
    return self.m.group("selector")

  @property
  def seg_idxs(self) -> list[int]:
    m = re.fullmatch(RE.SLICE, self.slice)
    assert m is not None, f"Invalid slice: {self.slice}"
    start, end, step = (None if s is None else int(s) for s in m.groups())

    if start is not None and end is None and ':' not in self.slice:
      if start < 0:
        start += get_max_seg_number_cached(self) + 1
      return [start]

    last = get_max_seg_number_cached(self) if end is None or end < 0 or (start is not None and start < 0) else end
    return list(range(last + 1)[slice(start, end, step)])

  def __str__(self) -> str:
    return f"{self.dongle_id}/{self.log_id}" + (f"/{self.slice}" if self.slice else "") + (f"/{self.selector}" if self.selector else "")

  def __repr__(self) -> str:
    return self.__str__()
