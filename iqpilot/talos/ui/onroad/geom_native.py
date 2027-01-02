# Copyright (c) 2026 IQ.Lvbs. All rights reserved.
import ctypes
import functools
import os
from pathlib import Path

import numpy as np

from iqpilot.system.ui.soft import canvas

HERE = Path(__file__).resolve().parent
SOURCE = HERE / "geom.c"
LIB_NAME = "libiqgeom.so"
_NO_POLYGON = np.empty((0, 2), dtype=np.float32)
_F = ctypes.c_float
_P = ctypes.c_void_p


def _build() -> Path:
  out = HERE / LIB_NAME
  if canvas._fresh(out, [SOURCE]):
    return out
  target = canvas.build_target(out)
  if canvas._fresh(target, [SOURCE]):
    return target
  return canvas._compile(target, [SOURCE], [SOURCE])


def record_shipped_library(directory: Path = HERE) -> None:
  lib = directory / LIB_NAME
  if not lib.is_file() or lib.stat().st_size == 0:
    raise FileNotFoundError(f"{lib} was not built")
  canvas._digest_path(lib).write_text(f"{canvas._sources_digest([directory / SOURCE.name])} {canvas._file_digest(lib)}\n")


@functools.cache
def _lib():
  try:
    lib = ctypes.CDLL(str(_build()))
  except Exception:
    return None
  fn = lib.iq_map_line_to_polygon
  fn.argtypes = [_P, ctypes.c_int, ctypes.c_int, ctypes.c_int, _F, _F, _P, _F, _F, _F, ctypes.c_int, _F, _F, _F, _F, _P]
  fn.restype = ctypes.c_int
  route = lib.iq_route_runs
  route.argtypes = [_P, ctypes.c_int] + [ctypes.c_double] * 8 + [_P, _P]
  route.restype = ctypes.c_int
  return fn, route


def available() -> bool:
  return _lib() is not None


def map_line_to_polygon(line, y_off, z_off, max_idx, max_distance, transform, camera_offset, clip,
                        allow_invert=True, min_x=0.5, interpolate=True):
  fn = _lib()[0]
  n = line.shape[0]
  if n == 0:
    return _NO_POLYGON
  line = np.ascontiguousarray(line, dtype=np.float32)
  transform = np.ascontiguousarray(transform, dtype=np.float32)
  total = min(max_idx + 1, n) + 1
  out = np.empty(6 * total, dtype=np.float32)
  m = fn(line.ctypes.data, n, int(max_idx), int(interpolate), float(max_distance), float(min_x),
         transform.ctypes.data, float(camera_offset), float(y_off), float(z_off), int(allow_invert),
         clip.x, clip.y, clip.x + clip.width, clip.y + clip.height, out.ctypes.data)
  if m == 0:
    return _NO_POLYGON
  return out[:4 * m].reshape(2 * m, 2)


def route_runs(points, marker_x, marker_y, scale, offset_x, offset_y, mid_x, mid_y, radius):
  route = _lib()[1]
  pts = np.ascontiguousarray(points, dtype=np.float64).reshape(-1, 2)
  n = pts.shape[0]
  screen = np.empty((n, 2), dtype=np.float64)
  runs = np.empty((n // 2 + 2, 2), dtype=np.int32)
  count = route(pts.ctypes.data, n, marker_x, marker_y, scale, offset_x, offset_y, mid_x, mid_y, radius,
                screen.ctypes.data, runs.ctypes.data)
  return screen, runs[:count]
