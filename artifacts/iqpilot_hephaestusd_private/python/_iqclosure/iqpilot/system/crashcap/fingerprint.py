# Copyright (c) 2026 IQ.Lvbs. All rights reserved. https://iqlvbs.com/terms
from __future__ import annotations

import hashlib
import re
import traceback
from types import TracebackType

TOP_FRAMES = 3
PACKAGE_MARKERS = ("/iqpilot/", "/iqpilot_private/", "/site-packages/", "/lib/python")
_NUMBER = re.compile(r"0x[0-9a-fA-F]+|\d+")
_QUOTED = re.compile(r"'[^']*'|\"[^\"]*\"")


def short_path(path: str) -> str:
  for marker in PACKAGE_MARKERS:
    idx = path.rfind(marker)
    if idx >= 0:
      return path[idx + len(marker):]
  return path.rsplit("/", 1)[-1]


def normalize_message(message: str) -> str:
  return _NUMBER.sub("N", _QUOTED.sub("Q", message))[:200]


def _digest(parts: list[str]) -> str:
  return hashlib.sha1("|".join(parts).encode("utf-8", "replace")).hexdigest()[:16]


def python_frames(tb: TracebackType | None) -> list[traceback.FrameSummary]:
  return list(traceback.extract_tb(tb))


def traceback_fingerprint(exc_name: str, frames: list[tuple[str, str]]) -> str:
  name = exc_name.removeprefix("builtins.")
  return _digest([name] + [f"{short_path(path)}:{func}" for path, func in frames[-TOP_FRAMES:]])


def python_fingerprint(exc_type: type[BaseException] | None, tb: TracebackType | None) -> str:
  name = f"{exc_type.__module__}.{exc_type.__qualname__}" if exc_type is not None else "unknown"
  return traceback_fingerprint(name, [(f.filename, f.name) for f in python_frames(tb)])


def message_fingerprint(origin: str, message: str) -> str:
  return _digest(["msg", origin, normalize_message(message)])


def _native_key(frame: str) -> str:
  frame = re.sub(r"^#\d+\s+", "", frame)
  match = re.search(r"\(([^()+]+)(?:\+0x[0-9a-fA-F]+)?\)", frame)
  if match:
    return match.group(1)
  return frame.rsplit("/", 1)[-1]


def native_fingerprint(signal_name: str, frames: list[str]) -> str:
  return _digest(["native", signal_name] + [_native_key(f) for f in frames[:TOP_FRAMES]])


def exit_fingerprint(process: str, exitcode: int) -> str:
  return _digest(["exit", process, str(exitcode)])
