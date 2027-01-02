"""
Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms
"""
from __future__ import annotations

import json
import os
import threading

PATH = os.environ.get("IQ_UI_STATS", "/data/tmp/ui_stats.json")
INTERVAL_S = 10.0

_lock = threading.Lock()
_counts: dict[str, float] = {}
_next_write = [0.0]


def add(key: str, amount: float = 1) -> None:
  with _lock:
    _counts[key] = _counts.get(key, 0) + amount


def counts() -> dict:
  with _lock:
    return dict(_counts)


def reset() -> None:
  with _lock:
    _counts.clear()
  _next_write[0] = 0.0


def write(snapshot, path: str | None = None) -> bool:
  target = path or PATH
  data = counts()
  data.update(snapshot())
  tmp = target + ".tmp"
  try:
    with open(tmp, "w") as f:
      json.dump(data, f, sort_keys=True)
    os.replace(tmp, target)
  except OSError:
    return False
  return True


def tick(now: float, snapshot, path: str | None = None) -> bool:
  if now < _next_write[0]:
    return False
  _next_write[0] = now + INTERVAL_S
  return write(snapshot, path)
