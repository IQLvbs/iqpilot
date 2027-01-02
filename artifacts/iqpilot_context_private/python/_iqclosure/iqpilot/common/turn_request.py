# Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms
import os
import stat
import struct
import time

from iqpilot.system.hardware.hw import Paths

DM_TURN_NAME = "iq_dm_gpu_turn"
REQUEST_NAME = "iq_dm_gpu_turn_request"
FRESH_NS = 2_000_000_000
_MODE = 0o640
_STAMP = struct.Struct("<Q")
_FLAGS = getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0) | os.O_NONBLOCK
_CLOCK = getattr(time, "CLOCK_BOOTTIME", time.CLOCK_MONOTONIC)


class TurnRequest:
  def __init__(self, directory: str | None = None, now_ns=lambda: time.clock_gettime_ns(_CLOCK)):
    directory = directory or Paths.shm_path()
    self.path = os.path.join(directory, REQUEST_NAME)
    self.turn_path = os.path.join(directory, DM_TURN_NAME)
    self.now_ns = now_ns

  def ask(self) -> None:
    try:
      fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | _FLAGS, _MODE)
    except OSError:
      return
    try:
      os.pwrite(fd, _STAMP.pack(self.now_ns()), 0)
    except OSError:
      pass
    finally:
      os.close(fd)

  def withdraw(self) -> None:
    try:
      os.unlink(self.path)
    except OSError:
      pass

  def asked(self) -> bool:
    try:
      fd = os.open(self.path, os.O_RDONLY | _FLAGS)
    except OSError:
      return False
    try:
      info = os.fstat(fd)
      if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
        return False
      raw = os.pread(fd, _STAMP.size, 0)
    except OSError:
      return False
    finally:
      os.close(fd)
    return len(raw) == _STAMP.size and 0 <= self.now_ns() - _STAMP.unpack(raw)[0] <= FRESH_NS

  def ready(self) -> bool:
    return os.path.isfile(self.turn_path)
