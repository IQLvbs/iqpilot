# Copyright (c) 2026 IQ.Lvbs. All rights reserved. https://iqlvbs.com/terms
import ctypes
from pathlib import Path

import numpy as np

SIDE_KEYS = ('face_descs', 'face_prob', 'left_eye_prob', 'right_eye_prob', 'left_blink_prob', 'right_blink_prob',
             'sunglasses_prob', 'using_phone_prob')
SLICE_KEYS = ('wheel_on_right',) + tuple(f'{k}_{side}' for side in ('lhd', 'rhd') for k in SIDE_KEYS)
BUFFER_BYTES = 1 << 16


def _load() -> ctypes.CDLL:
  here = Path(__file__).parent
  for name in ('libdm_host.so', 'libdm_host.dylib'):
    if (here / name).exists():
      return ctypes.CDLL(str(here / name))
  raise OSError('libdm_host is not built; run scons')


class NativeHost:
  def __init__(self, output_slices: dict):
    self.lib = _load()
    self.lib.dm_host_init.argtypes = [ctypes.c_void_p]
    self.lib.dm_host_build.restype = ctypes.c_long
    self.lib.dm_host_build.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_uint32, ctypes.c_double, ctypes.c_double,
                                       ctypes.c_char_p, ctypes.c_size_t, ctypes.c_void_p, ctypes.c_size_t]
    bounds = np.array([[output_slices[k].start, output_slices[k].stop] for k in SLICE_KEYS], dtype=np.int32)
    self.lib.dm_host_init(bounds.ctypes.data)
    self.buf = np.empty(BUFFER_BYTES, dtype=np.uint8)

  def build(self, output: np.ndarray, frame_id: int, exec_time: float, gpu_exec_time: float, raw_pred: bytes = b'') -> bytes:
    output = np.ascontiguousarray(output, dtype=np.float32)
    n = self.lib.dm_host_build(output.ctypes.data, output.size, frame_id, exec_time, gpu_exec_time, raw_pred, len(raw_pred),
                               self.buf.ctypes.data, self.buf.size)
    if n < 0:
      raise ValueError(f'dm_host_build failed: {n}')
    return self.buf[:n].tobytes()
