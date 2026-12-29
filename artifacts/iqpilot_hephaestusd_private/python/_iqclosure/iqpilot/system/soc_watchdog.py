# Copyright (c) 2026 IQ.Lvbs. All rights reserved. https://iqlvbs.com/terms
import contextlib
import os
import re
import time
from collections.abc import Iterator

HOLD_PARAM = "SocWatchdogHoldUntil"
OS_UPDATE_HOLD_S = 3600
RECORD_PARAM = "SocHangRecord"
CLEAR_PARAM = "SocHangClearCount"

COUNTER_TICK_NS = 10_000_000
BOOT_ID_PATH = "/proc/sys/kernel/random/boot_id"
SWAGLOG_BOUNDARY = "/dev/shm/iqpilot_swaglog_boot_index"
SWAGLOG_NAME = re.compile(r"^swaglog\.(\d+)$")


def boottime() -> float:
  clock = getattr(time, "CLOCK_BOOTTIME", time.CLOCK_MONOTONIC)
  return time.clock_gettime(clock)


def boot_id(path: str = BOOT_ID_PATH) -> str:
  try:
    with open(path) as f:
      return f.read().strip()
  except OSError:
    return ""


def boot_session(boot_id_text: str) -> int:
  digits = boot_id_text.replace("-", "")[:8]
  try:
    return int(digits, 16) if len(digits) == 8 else 0
  except ValueError:
    return 0


class Liveness:
  def __init__(self, session: int):
    self.session = session & 0xFFFFFFFF
    self.last: tuple[int, int] | None = None

  def next(self, boottime_ns: int) -> tuple[int, int]:
    ticks = boottime_ns // COUNTER_TICK_NS
    session = self.session ^ ((ticks >> 32) & 0xFFFFFFFF)
    counter = ticks & 0xFFFFFFFF
    if self.last is not None and self.last[0] == session and counter <= self.last[1]:
      counter = self.last[1] + 1
    self.last = (session, counter)
    return session, counter


def _params(params=None):
  if params is not None:
    return params
  from iqpilot.common.params import Params
  return Params()


def request_hold(seconds: float, params=None) -> float:
  params = _params(params)
  until = boottime() + max(0.0, float(seconds))
  current = params.get(HOLD_PARAM)
  if current is not None and float(current) > until:
    until = float(current)
  params.put(HOLD_PARAM, until)
  return until


def release_hold(params=None) -> None:
  _params(params).remove(HOLD_PARAM)


@contextlib.contextmanager
def maintenance_hold(seconds: float, params=None) -> Iterator[None]:
  try:
    request_hold(seconds, params)
  except Exception:
    pass
  try:
    yield
  finally:
    with contextlib.suppress(Exception):
      release_hold(params)


def request_clear(count: int, params=None) -> None:
  _params(params).put(CLEAR_PARAM, int(count))


def pending_record(params=None) -> dict | None:
  record = _params(params).get(RECORD_PARAM)
  return record if isinstance(record, dict) else None


def swaglog_indexes(swaglog_dir: str) -> list[int]:
  try:
    names = os.listdir(swaglog_dir)
  except OSError:
    return []
  return sorted(int(m.group(1)) for m in map(SWAGLOG_NAME.match, names) if m)


def record_swaglog_boundary(swaglog_dir: str, marker: str = SWAGLOG_BOUNDARY) -> None:
  if os.path.exists(marker):
    return
  indexes = swaglog_indexes(swaglog_dir)
  try:
    with open(marker, "w") as f:
      f.write(str(indexes[-1] if indexes else -1))
  except OSError:
    pass
