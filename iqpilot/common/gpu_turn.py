"""
Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms
"""
import os
import stat
import struct
import time

from iqpilot.system.hardware.hw import Paths

GPU_TURN_NAME = "iq_drive_gpu_turn"
TURN_MODE = 0o640
_STAMP = struct.Struct("<Q")
_MARKED_AT = 8
_SIZE = 16
_CLOCK = getattr(time, "CLOCK_BOOTTIME", time.CLOCK_MONOTONIC)


def _open_turn(path: str) -> int | None:
  try:
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NONBLOCK | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0), TURN_MODE)
  except OSError:
    return None
  try:
    st = os.fstat(fd)
    if not stat.S_ISREG(st.st_mode):
      raise OSError(f"{path} is not a regular file")
    if st.st_uid == os.getuid() and stat.S_IMODE(st.st_mode) != TURN_MODE:
      os.fchmod(fd, TURN_MODE)
    if st.st_size < _SIZE:
      os.ftruncate(fd, _SIZE)
  except OSError:
    os.close(fd)
    return None
  return fd


class GpuTurn:
  def __init__(self, path: str | None = None):
    self._fd = _open_turn(path or os.path.join(Paths.shm_path(), GPU_TURN_NAME))

  @property
  def usable(self) -> bool:
    return self._fd is not None

  def close(self) -> None:
    if self._fd is not None:
      os.close(self._fd)
      self._fd = None

  @staticmethod
  def now_ns() -> int:
    return time.clock_gettime_ns(_CLOCK)

  def _write(self, offset: int, value: int) -> None:
    if self._fd is None:
      return
    try:
      os.pwrite(self._fd, _STAMP.pack(value), offset)
    except OSError:
      pass

  def _read(self, offset: int) -> int:
    if self._fd is None:
      return 0
    try:
      data = os.pread(self._fd, _STAMP.size, offset)
    except OSError:
      return 0
    return _STAMP.unpack(data)[0] if len(data) == _STAMP.size else 0

  def mark(self, sof_ns: int) -> None:
    self._write(_MARKED_AT, self.now_ns())
    self._write(0, sof_ns)

  def last(self) -> int:
    return self._read(0)

  def marked_at(self) -> int:
    return self._read(_MARKED_AT)

  def wait_for(self, sof_ns: int, deadline_ns: int, tolerance_ns: int = 20_000_000, poll_s: float = 0.0005) -> bool:
    while self.last() < sof_ns - tolerance_ns:
      if self.now_ns() >= deadline_ns:
        return False
      time.sleep(poll_s)
    return True
