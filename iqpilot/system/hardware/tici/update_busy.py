# Copyright (c) 2026 IQ.Lvbs. All rights reserved. https://iqlvbs.com/terms
import functools
import os
import subprocess
import threading
from contextlib import contextmanager

from iqpilot.common.swaglog import cloudlog

MARKER = "/run/iqos-update"
HOLDER = "/tmp/iqos-update.holder"
SPACE_HOLD = "/tmp/iqos-update.space.holder"

_lock = threading.Lock()
_depth = 0
_stages = 0
_mine = threading.local()


def _marker(take: bool) -> None:
  if take:
    proc = subprocess.run(["sudo", "-n", "touch", MARKER], check=False, capture_output=True, text=True)
  else:
    proc = subprocess.run(["sudo", "-n", "rm", "-f", MARKER], check=False, capture_output=True, text=True)
  if proc.returncode:
    cloudlog.warning(f"update marker: {'taking' if take else 'releasing'} {MARKER} failed ({proc.returncode}): {(proc.stderr or '').strip()}")


def _write_holder(path: str) -> None:
  tmp = f"{path}.{os.getpid()}"
  try:
    with open(tmp, "w") as f:
      f.write(f"{os.getpid()}\n")
    os.replace(tmp, path)
  except OSError as err:
    cloudlog.warning(f"update marker: holder {path} not written: {err}")


def _remove_holder(path: str) -> None:
  try:
    os.unlink(path)
  except FileNotFoundError:
    pass
  except OSError as err:
    cloudlog.warning(f"update marker: holder {path} not removed: {err}")


def refresh() -> None:
  try:
    os.utime(SPACE_HOLD)
  except OSError:
    pass


def acquire() -> None:
  global _depth
  with _lock:
    _depth += 1
    _mine.depth = getattr(_mine, "depth", 0) + 1
    if _depth == 1:
      _write_holder(HOLDER)
      _write_holder(SPACE_HOLD)
      _marker(True)
    else:
      refresh()


def release() -> None:
  global _depth
  with _lock:
    _depth = max(0, _depth - 1)
    _mine.depth = max(0, getattr(_mine, "depth", 0) - 1)
    if _depth == 0:
      _marker(False)
      _remove_holder(HOLDER)
      if _stages == 0:
        _remove_holder(SPACE_HOLD)


@contextmanager
def staging():
  global _stages
  with _lock:
    _stages += 1
    _write_holder(SPACE_HOLD)
  try:
    yield
  finally:
    with _lock:
      _stages -= 1
      if _stages == 0 and _depth == 0:
        _remove_holder(SPACE_HOLD)


def held_here() -> bool:
  return getattr(_mine, "depth", 0) > 0


@contextmanager
def held():
  acquire()
  try:
    yield
  finally:
    release()


def holding(fn):
  @functools.wraps(fn)
  def wrapper(*args, **kwargs):
    with held():
      return fn(*args, **kwargs)
  return wrapper
