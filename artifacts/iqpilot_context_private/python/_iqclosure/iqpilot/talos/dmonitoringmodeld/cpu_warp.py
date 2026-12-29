# Copyright (c) 2026 IQ.Lvbs. All rights reserved.
import ctypes
from pathlib import Path

import numpy as np

from iqpilot.common.swaglog import cloudlog

TRANSFORMS = Path(__file__).parent / 'transforms'


def _load() -> ctypes.CDLL | None:
  for name in ('libcpu_warp.so', 'libcpu_warp.dylib'):
    if (TRANSFORMS / name).exists():
      try:
        lib = ctypes.CDLL(str(TRANSFORMS / name))
      except OSError:
        break
      lib.warp_perspective.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_void_p]
      return lib
  cloudlog.warning("compiled camera warp did not load, using numpy")
  return None


class CPUWarpPerspective:

  def __init__(self, dst_cols: int, dst_rows: int):
    self.dst_cols, self.dst_rows = dst_cols, dst_rows
    self.out = np.empty(dst_cols * dst_rows, dtype=np.uint8)
    self.lib = _load()
    self.dx = np.tile(np.arange(dst_cols, dtype=np.float32), dst_rows)
    self.dy = np.repeat(np.arange(dst_rows, dtype=np.float32), dst_cols)
    self.key = None

  def _tables(self, M: np.ndarray, cols: int, rows: int, stride: int):
    dx, dy = self.dx, self.dy
    x0 = M[0] * dx + M[1] * dy + M[2]
    y0 = M[3] * dx + M[4] * dy + M[5]
    w = M[6] * dx + M[7] * dy + M[8]
    with np.errstate(divide="ignore"):
      w = np.where(w != 0, np.float32(32.0) / w, np.float32(0.0)).astype(np.float32)
    X = np.rint(x0 * w).astype(np.int64); Y = np.rint(y0 * w).astype(np.int64)
    sx = np.clip(X >> 5, -32768, 32767); sy = np.clip(Y >> 5, -32768, 32767)
    x0c, x1c = np.clip(sx, 0, cols - 1), np.clip(sx + 1, 0, cols - 1)
    y0c, y1c = np.clip(sy, 0, rows - 1), np.clip(sy + 1, 0, rows - 1)
    taby = (Y & 31).astype(np.float32) * np.float32(1.0 / 32); tabx = (X & 31).astype(np.float32) * np.float32(1.0 / 32)
    one = np.float32(1.0); scale = np.float32(32768)
    tab = lambda v: np.clip(np.rint(v * scale), -32768, 32767).astype(np.int32)
    idx = [(y0c * stride + x0c).astype(np.int32), (y0c * stride + x1c).astype(np.int32), (y1c * stride + x0c).astype(np.int32), (y1c * stride + x1c).astype(np.int32)]
    wts = [tab((one - taby) * (one - tabx)), tab((one - taby) * tabx), tab(taby * (one - tabx)), tab(taby * tabx)]
    return idx, wts

  def warp(self, src: np.ndarray, cols: int, rows: int, stride: int, M: np.ndarray, out: np.ndarray | None = None) -> np.ndarray:
    dst = self.out if out is None else out
    if self.lib is not None:
      M = np.ascontiguousarray(M, dtype=np.float32)
      if self.lib.warp_perspective(src.ctypes.data, stride, rows, cols, dst.ctypes.data, self.dst_cols, self.dst_rows, M.ctypes.data) != 0:
        raise MemoryError("warp plan allocation failed")
      return dst
    key = (M.tobytes(), cols, rows, stride)
    if key != self.key:
      self.idx, self.wts = self._tables(M, cols, rows, stride)
      self.key = key
    val = src[self.idx[0]].astype(np.int32) * self.wts[0]
    for i, w in zip(self.idx[1:], self.wts[1:]): val += src[i].astype(np.int32) * w
    dst[...] = np.clip((val + 16384) >> 15, 0, 255).astype(np.uint8).reshape(dst.shape)
    return dst
