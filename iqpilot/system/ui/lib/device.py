# Copyright (c) 2026 IQ.Lvbs. All rights reserved. https://iqlvbs.com/terms
import functools
import os
import time

TICI = os.path.isfile('/TICI')
PC = not TICI


@functools.cache
def get_device_type():
  try:
    with open("/sys/firmware/devicetree/base/model") as f:
      return f.read().strip('\x00').split('comma ')[-1]
  except FileNotFoundError:
    return "unknown"


EGL_DMA_BUF_SUPPORTED = TICI and get_device_type() in ("tici", "tizi")


_force_small_ui_read = [float("-inf"), False]


def force_small_ui(*, refresh: bool = False) -> bool:
  now = time.monotonic()
  if not refresh and now - _force_small_ui_read[0] < 1.0:
    return _force_small_ui_read[1]
  try:
    with open(os.path.join(os.getenv("PARAMS_ROOT", "/data/params/d"), "ForceSmallUI"), "rb") as f:
      value = f.read().strip() not in (b"", b"0")
  except OSError:
    value = False
  _force_small_ui_read[0], _force_small_ui_read[1] = now, value
  return value
