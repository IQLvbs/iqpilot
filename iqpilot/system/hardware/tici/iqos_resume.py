#!/usr/bin/env python3
# Copyright (c) 2026 IQ.Lvbs. All rights reserved. https://iqlvbs.com/terms
import contextlib
import inspect
import logging
import os
import re
import shutil
import sys
import time
from email.utils import parsedate_to_datetime
from pathlib import Path

_REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "..", ".."))
for _source in (_REPO_ROOT, os.path.join(os.path.dirname(_REPO_ROOT), "iqdbc"), os.path.join(_REPO_ROOT, "artifacts", "package_runtime")):
  if os.path.isdir(_source) and _source not in sys.path:
    sys.path.insert(0, _source)

import requests

from iqpilot.common import data_usage, device_update
from iqpilot.system.hardware.tici import iqos

PARTS_DIR = os.getenv("IQOS_IMAGE_PARTS_DIR", "/data/iqos_image_parts")
RETRIES = 6
PROGRESS_BYTES = 1 << 20
READ_BYTES = 1 << 16
IDLE_WAIT_S = 60.0
DROPPED = (requests.exceptions.ChunkedEncodingError, requests.exceptions.ConnectionError, requests.exceptions.Timeout)

PUBLISHED = os.path.join(os.path.dirname(os.path.abspath(__file__)), "iqos.py")
REPLACED = {
  "_open_image_response": ("url", "cloudlog", "start"),
  "_image_stream": ("url", "cloudlog", "chunk_size"),
  "_ChainedParts": ("urls", "cloudlog"),
  "extract_compressed_image": ("target_slot_number", "partition", "cloudlog"),
}

GAVE_UP = "Maximum retries exceeded"

_open_once = iqos._open_image_response
_extract_once = iqos.extract_compressed_image
_chain: list = []
_idle_s = [0.0]
_server_error: list = []


def drop_parts() -> None:
  shutil.rmtree(PARTS_DIR, ignore_errors=True)


def _refusal(error: BaseException) -> requests.Response | None:
  cause = error if isinstance(error, requests.exceptions.HTTPError) else error.__cause__
  return cause.response if isinstance(cause, requests.exceptions.HTTPError) else None


def line_trouble(error: BaseException) -> bool:
  return (isinstance(error, (requests.exceptions.RequestException, ConnectionError, TimeoutError)) or
          _refusal(error) is not None or any(error is known for known in _server_error) or str(error) == GAVE_UP)


def _adopt_server_time(date: str | None) -> None:
  try:
    ahead = int(parsedate_to_datetime(date).timestamp()) - device_update._local_now()
  except (AttributeError, TypeError, ValueError, OverflowError):
    return
  device_update._CLOCK_OFFSET[:] = [ahead if abs(ahead) > 60 else 0]
  device_update.invalidate_image_token()


def open_response(url: str, cloudlog, start: int = 0) -> requests.Response:
  try:
    return _open_once(url, cloudlog, start)
  except (requests.exceptions.HTTPError, RuntimeError) as error:
    refused = _refusal(error)
    if refused is not None:
      refused.close()
    if refused is None or refused.status_code != 401:
      raise
    _adopt_server_time(refused.headers.get("Date"))
  try:
    return _open_once(url, cloudlog, start)
  except (requests.exceptions.HTTPError, RuntimeError) as error:
    if (refused := _refusal(error)) is not None:
      refused.close()
    raise


def _retry_after_s(response: requests.Response) -> float:
  value = response.headers.get("Retry-After", "").strip()
  try:
    seconds = float(value) if value.isdigit() else (
      parsedate_to_datetime(value) - parsedate_to_datetime(response.headers["Date"])).total_seconds()
  except (KeyError, TypeError, ValueError, OverflowError):
    return 0.0
  return min(max(seconds, 0.0), IDLE_WAIT_S)


def stream(url: str, cloudlog, chunk_size: int = 1 << 20):
  pos = progressed_to = failures = 0
  meter = data_usage.Meter("os_update")
  while True:
    response = None
    try:
      response = open_response(url, cloudlog, pos)
      skip = pos if response.status_code != 206 else 0
      length = response.headers.get("content-length", "")
      expected = int(length) if length.isdigit() and response.headers.get("content-encoding") in (None, "identity") else None
      received = 0
      for data in response.iter_content(chunk_size=min(chunk_size, READ_BYTES)):
        meter.add(rx=len(data))
        received += len(data)
        dropped = min(skip, len(data))
        skip -= dropped
        if dropped < len(data):
          pos += len(data) - dropped
          yield data[dropped:]
      if expected is not None and received < expected:
        raise requests.exceptions.ConnectionError(f"response ended after {received} of {expected} bytes")
      return
    except (*DROPPED, requests.exceptions.HTTPError, RuntimeError) as error:
      _server_error[:] = [error]
      refused = _refusal(error)
      if not isinstance(error, DROPPED) and (refused is None or not (refused.status_code in (401, 429) or refused.status_code >= 500)):
        raise
      if pos - progressed_to >= PROGRESS_BYTES:
        progressed_to, failures = pos, 0
        _idle_s[0] = 0.0
      if failures == RETRIES:
        raise
      delay = max(min(2 ** failures, 20), _retry_after_s(refused) if refused is not None else 0)
      delay = min(delay, IDLE_WAIT_S - _idle_s[0])
      if delay <= 0:
        raise
      _idle_s[0] += delay
      failures += 1
      if cloudlog is not None:
        cloudlog.warning(f"IQ.OS image stream dropped at byte {pos}, resuming (attempt {failures}/{RETRIES}): {error}")
      time.sleep(delay)
    finally:
      if response is not None:
        response.close()
      meter.flush()


def _kept_directory(partition: dict) -> Path | None:
  name = str(partition.get("hash", "")).lower()
  if int(partition.get("url_parts", 0)) <= 1 or not re.fullmatch(r"[0-9a-f]{64}", name):
    return None
  directory = Path(PARTS_DIR) / name
  try:
    directory.mkdir(parents=True, exist_ok=True)
    for other in directory.parent.iterdir():
      if other != directory:
        shutil.rmtree(other, ignore_errors=True)
    for unfinished in directory.glob("*.partial"):
      unfinished.unlink()
  except OSError:
    return None
  return directory


class KeptParts:
  def __init__(self, urls: list[str], cloudlog) -> None:
    self.urls, self.cloudlog = urls, cloudlog
    self.directory, self.size = _chain[0]
    self.reused = False
    _chain.append(self)
    self.keep_new = False
    if self.directory is not None:
      with contextlib.suppress(iqos.NotEnoughSpace):
        iqos.require_free_space(max(0, self.size - iqos.tree_bytes(str(self.directory))), "keeping the downloaded image parts")
        self.keep_new = True

  def iter_content(self, chunk_size: int):
    for index, url in enumerate(self.urls):
      path = None if self.directory is None else self.directory / f"p{index:02d}"
      if path is not None and path.is_file():
        self.reused = True
        yield from self._read_kept(path, chunk_size)
      elif path is not None and self.keep_new:
        yield from self._download_and_keep(url, path, chunk_size)
      else:
        yield from stream(url, self.cloudlog, chunk_size)

  @staticmethod
  def _read_kept(path: Path, chunk_size: int):
    with open(path, "rb") as part:
      while True:
        try:
          data = part.read(chunk_size)
        except OSError:
          drop_parts()
          raise
        if not data:
          return
        yield data

  def _download_and_keep(self, url: str, path: Path, chunk_size: int):
    unfinished = path.with_suffix(".partial")
    out = None
    try:
      with contextlib.suppress(OSError):
        out = os.fdopen(os.open(unfinished, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o644), "wb")
      for data in stream(url, self.cloudlog, chunk_size):
        if out is not None:
          try:
            out.write(data)
          except OSError:
            self.keep_new = False
            out = self._discard(out, unfinished)
        yield data
      if out is not None:
        with contextlib.suppress(OSError):
          out.flush()
          os.fsync(out.fileno())
          out.close()
          os.replace(unfinished, path)
          out = None
    finally:
      if out is not None:
        self._discard(out, unfinished)

  @staticmethod
  def _discard(out, unfinished: Path) -> None:
    with contextlib.suppress(OSError):
      out.close()
    with contextlib.suppress(OSError):
      unfinished.unlink()


def extract(target_slot_number: int, partition: dict, cloudlog) -> None:
  for starting_clean in (False, True):
    directory = _kept_directory(partition)
    _chain[:] = [(directory, partition["size"])]
    try:
      _extract_once(target_slot_number, partition, cloudlog)
    except (requests.exceptions.RequestException, OSError):
      raise
    except Exception as error:
      if directory is None or line_trouble(error):
        raise
      drop_parts()
      if starting_clean or not any(part.reused for part in _chain[1:]):
        raise
      if cloudlog is not None:
        cloudlog.exception("IQ.OS image built from kept parts does not check out, downloading it again from the start")
      continue
    if directory is not None:
      drop_parts()
    return


def install() -> None:
  for name, parameters in REPLACED.items():
    if tuple(inspect.signature(getattr(iqos, name)).parameters) != parameters:
      raise RuntimeError(f"iqos.{name} is not the function this file replaces")
  iqos._open_image_response = open_response
  iqos._image_stream = stream
  iqos._ChainedParts = KeptParts
  iqos.extract_compressed_image = extract


def run_published(arguments: list[str]) -> None:
  logging.exception("the resuming download failed on its own, running the published iqos.py")
  drop_parts()
  os.execv(sys.executable, [sys.executable, PUBLISHED, *arguments])


def main(arguments: list[str]) -> None:
  if arguments == ["--check"]:
    install()
    from iqpilot.system.updated import chunk_table, release_artifact, release_client, slot_guard, slot_revert  # noqa: F401
    print("ready")
    return
  try:
    install()
  except Exception:
    run_published(arguments)
    return
  try:
    iqos.main(arguments)
  except Exception as error:
    if line_trouble(error) or isinstance(error, iqos.NotEnoughSpace):
      raise
    run_published(arguments)
    return
  drop_parts()


if __name__ == "__main__":
  main(sys.argv[1:])
