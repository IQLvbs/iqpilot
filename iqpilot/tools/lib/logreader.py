#!/usr/bin/env python3
import bz2
from functools import partial
import capnp
import enum
import os
import sys
import urllib.parse
import warnings
import zstandard as zstd
import numpy as np

from collections.abc import Callable, Iterable, Iterator
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from iqpilot.cereal import log as capnp_log, messaging
from iqpilot.common import iqlog
from iqpilot.cereal.services import SERVICE_LIST
from iqpilot.common.swaglog import cloudlog
from iqpilot.tools.lib.url_file import DATA_ENDPOINT, FileReader, file_exists, internal_source_available
from iqpilot.tools.lib.route import Route, SegmentRange, FileName

LogMessage = type[capnp._DynamicStructReader]
LogIterable = Iterable[LogMessage]
RawLogIterable = Iterable[bytes]
FileNames = tuple[str, ...]
LogPath = str | tuple[str, ...]
Source = Callable[[SegmentRange, list[int], FileNames], dict[int, LogPath]]
InternalUnavailableException = Exception("Internal source not available")
OPENPILOT_CI_BASE_URL = "https://commadataci.blob.core.windows.net/openpilotci/"
OPENPILOT_CI_ACCOUNT_URL = "https://commadataci.blob.core.windows.net"


def get_url(route_name: str, segment_num: str | int, filename: str) -> str:
  return f"{OPENPILOT_CI_BASE_URL}{route_name.replace('|', '/')}/{segment_num}/{filename}"


def upload_file(path: str, blob_name: str, overwrite=False) -> str:
  from azure.identity import AzureCliCredential
  from azure.storage.blob import BlobClient
  token_path = Path("/data/azure_token")
  credential = os.environ.get("AZURE_TOKEN") or (token_path.read_text().strip() if token_path.is_file() else AzureCliCredential())
  client = BlobClient(OPENPILOT_CI_ACCOUNT_URL, container_name="openpilotci", blob_name=blob_name, credential=credential)
  with open(path, "rb") as f:
    client.upload_blob(f, overwrite=overwrite)
  return OPENPILOT_CI_BASE_URL + blob_name


SPLIT_LOG_ALTERNATIVES: dict[FileNames, tuple[tuple[str, ...], ...]] = {
  FileName.RLOG: ((FileName.ILOG[0], FileName.CLOG[0]),),
  FileName.QLOG: (FileName.SLOG[0],),
}


def file_alternatives(fns: FileNames) -> list[str | tuple[str, ...]]:
  return [*fns, *SPLIT_LOG_ALTERNATIVES.get(fns, ())]


def iq_api_source(sr: SegmentRange, seg_idxs: list[int], fns: FileNames) -> dict[int, LogPath]:
  route = Route(sr.route_name)
  paths = route.log_paths() if fns == FileName.RLOG else route.qlog_paths()
  return {seg: paths[seg] for seg in seg_idxs if paths[seg] is not None}


def _alternative_urls(make_url: Callable[[str], str], fns: FileNames) -> list[LogPath]:
  return [make_url(alt) if isinstance(alt, str) else tuple(make_url(fn) for fn in alt) for alt in file_alternatives(fns)]


def internal_source(sr: SegmentRange, seg_idxs: list[int], fns: FileNames, endpoint_url: str = DATA_ENDPOINT) -> dict[int, LogPath]:
  if not internal_source_available(endpoint_url):
    raise InternalUnavailableException

  def internal_url(seg, file):
    return f"{endpoint_url.rstrip('/')}/{sr.dongle_id}/{sr.log_id}/{seg}/{file}"

  return eval_source({seg: _alternative_urls(partial(internal_url, seg), fns) for seg in seg_idxs})


def openpilotci_source(sr: SegmentRange, seg_idxs: list[int], fns: FileNames) -> dict[int, LogPath]:
  return eval_source({seg: _alternative_urls(partial(get_url, sr.route_name, seg), fns) for seg in seg_idxs})


def eval_source(files: dict[int, list[LogPath] | LogPath]) -> dict[int, LogPath]:
  valid_files: dict[int, LogPath] = {}
  for seg_idx, urls in files.items():
    if isinstance(urls, (str, tuple)):
      urls = [urls]
    for url in urls:
      if all(file_exists(u) for u in ((url,) if isinstance(url, str) else url)):
        valid_files[seg_idx] = url
        break
  return valid_files


ALL_SERVICES = list(SERVICE_LIST.keys())


def raw_live_logreader(services: list[str] = ALL_SERVICES, addr: str = '127.0.0.1') -> RawLogIterable:
  if addr != "127.0.0.1":
    os.environ["ZMQ"] = "1"
    messaging.reset_context()
  poller = messaging.Poller()
  for service in services:
    messaging.sub_sock(service, poller, addr=addr)
  while True:
    for sock in poller.poll(100):
      yield sock.receive()


def live_logreader(services: list[str] = ALL_SERVICES, addr: str = '127.0.0.1') -> LogIterable:
  for msg in raw_live_logreader(services, addr):
    with capnp_log.Event.from_bytes(msg) as evt:
      yield evt


def flatten_type_dict(data, sep="/", prefix=None):
  result = {}
  if isinstance(data, dict):
    for key, value in data.items():
      result.update(flatten_type_dict(value, sep, key if prefix is None else prefix + sep + key))
    return result
  if isinstance(data, list):
    return {prefix: np.array(data)}
  return {prefix: data}


def get_message_dict(message, typ):
  valid = message.valid
  message = message._get(typ)
  if not hasattr(message, 'to_dict') or typ in ('qcomGnss', 'ubloxGnss'):
    return None
  result = flatten_type_dict(message.to_dict(verbose=True))
  result['_valid'] = valid
  return result


def potentially_ragged_array(values, dtype=None, **kwargs):
  try:
    return np.array(values, dtype=dtype, **kwargs)
  except ValueError:
    return np.array(values, dtype=object, **kwargs)


def msgs_to_time_series(msgs):
  values = {}
  for msg in msgs:
    typ = msg.which()
    msg_dict = get_message_dict(msg, typ)
    if msg_dict is None:
      continue
    group = values.setdefault(typ, {"t": [], **{key: [] for key in msg_dict}})
    group["t"].append(msg.logMonoTime / 1.0e9)
    for key, value in msg_dict.items():
      group[key].append(value)
  for group in values.values():
    order = np.argsort(group["t"])
    for name, group_values in group.items():
      group[name] = potentially_ragged_array(group_values)[order]
  return values


def save_log(dest, log_msgs, compress=True):
  dat = b"".join(msg.as_builder().to_bytes() for msg in log_msgs)

  if compress and dest.endswith(".bz2"):
    dat = bz2.compress(dat)
  elif compress and dest.endswith(".zst"):
    dat = zstd.compress(dat, 10)

  with open(dest, "wb") as f:
    f.write(dat)


class CachedEventReader:
  __slots__ = ('_evt', '_enum')

  def __init__(self, evt: capnp._DynamicStructReader, _enum: str | None = None):
    self._evt = evt
    self._enum: str | None = _enum

  def __reduce__(self):
    return CachedEventReader._reducer, (self._evt.as_builder().to_bytes(), self._enum)

  @staticmethod
  def _reducer(data: bytes, _enum: str | None = None):
    with capnp_log.Event.from_bytes(data) as evt:
      return CachedEventReader(evt, _enum)

  def __repr__(self):
    return self._evt.__repr__()

  def __str__(self):
    return self._evt.__str__()

  def __dir__(self):
    return dir(self._evt)

  def which(self) -> str:
    if self._enum is None:
      self._enum = self._evt.which()
    return self._enum

  def __getattr__(self, name: str):
    if name.startswith("__") and name.endswith("__"):
      return getattr(self, name)
    return getattr(self._evt, name)


def _read_log_bytes(fn, dat=None) -> bytes:
  ext = None
  if not dat:
    _, ext = os.path.splitext(urllib.parse.urlparse(fn).path)
    if ext not in ('', '.bz2', '.zst'):
      raise ValueError(f"unknown extension {ext}")

    with FileReader(fn) as f:
      dat = f.read()

  if ext == ".bz2" or dat.startswith(b'BZh9'):
    dat = bz2.decompress(dat)
  elif ext == ".zst" or dat.startswith(b'\x28\xB5\x2F\xFD'):
    dat = iqlog.decompress(dat)
  return dat


def _combine_logs(parts: list[bytes]) -> bytes:
  if not any(iqlog.is_iqlog(p) for p in parts):
    return b"".join(parts)
  streams = [list(iqlog.decode_raw(p)) if iqlog.is_iqlog(p) else [iqlog.IqlogMessage("", p, None)] for p in parts]
  if all(m.seq is not None for s in streams for m in s):
    return b"".join(m.data for m in iqlog.merge_messages(*streams))
  return b"".join(m.data for s in streams for m in s)


class _LogFileReader:
  def __init__(self, fn, only_union_types=False, sort_by_time=False, dat=None):
    self.data_version = None
    self._only_union_types = only_union_types

    if isinstance(fn, (tuple, list)) and not dat:
      dat = _combine_logs([_read_log_bytes(part) for part in fn])
    else:
      dat = _combine_logs([_read_log_bytes(fn, dat)])

    ents = capnp_log.Event.read_multiple_bytes(dat)

    self._ents = []
    try:
      for e in ents:
        self._ents.append(CachedEventReader(e))
    except capnp.KjException:
      warnings.warn("Corrupted events detected", RuntimeWarning, stacklevel=1)

    if sort_by_time:
      self._ents.sort(key=lambda x: x.logMonoTime)

  def __iter__(self) -> Iterator[capnp._DynamicStructReader]:
    for ent in self._ents:
      if self._only_union_types:
        try:
          ent.which()
          yield ent
        except (capnp.lib.capnp.KjException, RuntimeError):
          pass
      else:
        yield ent


class ReadMode(enum.StrEnum):
  RLOG = "r"
  QLOG = "q"
  AUTO = "a"
  AUTO_INTERACTIVE = "i"


class LogsUnavailable(Exception):
  pass


def local_segment_log(segment_dir: str, qlog: bool = False) -> LogPath | None:
  for alt in file_alternatives(FileName.QLOG if qlog else FileName.RLOG):
    paths = tuple(os.path.join(segment_dir, fn) for fn in ((alt,) if isinstance(alt, str) else alt))
    if all(os.path.isfile(p) for p in paths):
      return paths[0] if len(paths) == 1 else paths
  return None


def auto_source(identifier: str, sources: list[Source], default_mode: ReadMode) -> list[str]:
  exceptions = {}

  sr = SegmentRange(identifier)
  needed_seg_idxs = sr.seg_idxs

  mode = default_mode if sr.selector is None else ReadMode(sr.selector)
  if mode == ReadMode.QLOG:
    try_fns = [FileName.QLOG]
  else:
    try_fns = [FileName.RLOG]

  if mode in (ReadMode.AUTO, ReadMode.AUTO_INTERACTIVE):
    try_fns.append(FileName.QLOG)

  valid_files: dict[int, str] = {}
  for fn in try_fns:
    for source in sources:
      try:
        files = source(sr, needed_seg_idxs, fn)

        valid_files |= files

        needed_seg_idxs = [idx for idx in needed_seg_idxs if idx not in valid_files]

        if len(needed_seg_idxs) == 0:
          return list(valid_files.values())
        else:
          raise FileNotFoundError(f"Did not find {fn} for seg idxs {needed_seg_idxs} of {sr.route_name}")

      except Exception as e:
        exceptions[source.__name__] = e

    if fn == try_fns[0]:
      missing_logs = len(needed_seg_idxs)
      if mode == ReadMode.AUTO:
        cloudlog.warning(f"{missing_logs}/{len(sr.seg_idxs)} rlogs were not found, falling back to qlogs for those segments...")
      elif mode == ReadMode.AUTO_INTERACTIVE:
        if input(f"{missing_logs}/{len(sr.seg_idxs)} rlogs were not found, would you like to fallback to qlogs for those segments? (y/N) ").lower() != "y":
          break

  missing_logs = len(needed_seg_idxs)
  raise LogsUnavailable(f"{missing_logs}/{len(sr.seg_idxs)} logs were not found, please ensure all logs " +
                        "are uploaded. You can fall back to qlogs with '/a' selector at the end of the route name.\n\n" +
                        "Exceptions for sources:\n  - " + "\n  - ".join([f"{k}: {repr(v)}" for k, v in exceptions.items()]))


def parse_indirect(identifier: str) -> str:
  if "useradmin.comma.ai" in identifier:
    query = parse_qs(urlparse(identifier).query)
    identifier = query["onebox"][0]
  elif "konn3kt.com" in identifier:
    path = urlparse(identifier).path.strip("/").split("/")
    if path and path[0] == "connectdata":
      return identifier
    path = ['/'.join(path[:2]), *path[2:]]

    identifier = path[0]
    if len(path) > 2:
      start, end = int(path[1]) // 60, int(path[2]) // 60 + 1
      identifier = f"{identifier}/{start}:{end}"

      if len(path) > 3:
        identifier += f"/{path[3]}"
    else:
      identifier = "/".join(path)

  return identifier


class LogReader:
  def _parse_identifier(self, identifier: LogPath) -> list[LogPath]:
    if isinstance(identifier, tuple):
      return [identifier]

    identifier = parse_indirect(identifier)

    if identifier.startswith(("http://", "https://", "cd:/")) or Path(identifier).exists():
      return [identifier]
    return auto_source(identifier, self.sources, self.default_mode)

  def __init__(self, identifier: LogPath | list[LogPath], default_mode: ReadMode = ReadMode.RLOG,
               sources: list[Source] | None = None, sort_by_time=False, only_union_types=False):
    if sources is None:
      sources = [internal_source, iq_api_source, openpilotci_source]

    self.default_mode = default_mode
    self.sources = sources
    self.identifier = identifier
    if isinstance(identifier, (str, tuple)):
      self.identifier = [identifier]

    self.sort_by_time = sort_by_time
    self.only_union_types = only_union_types

    self.__lrs: dict[int, _LogFileReader] = {}
    self.reset()

  def _get_lr(self, i):
    if i not in self.__lrs:
      self.__lrs[i] = _LogFileReader(self.logreader_identifiers[i], sort_by_time=self.sort_by_time, only_union_types=self.only_union_types)
    return self.__lrs[i]

  def __iter__(self):
    for i in range(len(self.logreader_identifiers)):
      yield from self._get_lr(i)

  def reset(self):
    self.logreader_identifiers = []
    for identifier in self.identifier:
      self.logreader_identifiers.extend(self._parse_identifier(identifier))

  @staticmethod
  def from_bytes(dat):
    return _LogFileReader("", dat=dat)

  def filter(self, msg_type: str):
    return (getattr(m, m.which()) for m in filter(lambda m: m.which() == msg_type, self))

  def first(self, msg_type: str):
    return next(self.filter(msg_type), None)

if __name__ == "__main__":
  import codecs

  codecs.register_error("strict", codecs.backslashreplace_errors)
  if sys.argv[1] == "--sources":
    lr = LogReader(sys.argv[2], default_mode=ReadMode.AUTO, sort_by_time=True)
    print("\n".join(i if isinstance(i, str) else "\t".join(i) for i in lr.logreader_identifiers))
  else:
    lr = LogReader(sys.argv[1], sort_by_time=True)
    for msg in lr:
      print(msg)
