"""

Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms

"""
from __future__ import annotations

import ctypes
import glob
import os
import select
import struct
import time
from dataclasses import dataclass

EV_SYN, EV_KEY, EV_ABS = 0x00, 0x01, 0x03
SYN_REPORT = 0
BTN_TOUCH = 0x14a
ABS_X, ABS_Y = 0x00, 0x01
ABS_MT_SLOT = 0x2f
ABS_MT_POSITION_X, ABS_MT_POSITION_Y = 0x35, 0x36
ABS_MT_TRACKING_ID = 0x39

_EVENT = struct.Struct("llHHi")
EVIOCGRAB = 0x40044590
EVIOCSCLOCKID = 0x400445a0
CLOCK_MONOTONIC = 1


@dataclass
class TouchState:
  x: int = 0
  y: int = 0
  pressed: bool = False
  just_pressed: bool = False
  just_released: bool = False
  t: float = 0.0


class TouchReader:

  def __init__(self, device: str | None = None, width: int | None = None, height: int | None = None,
               swap_xy: bool = False, flip_x: bool = False, flip_y: bool = False):
    self.fd = -1
    self.state = TouchState()
    self._raw_x = 0
    self._raw_y = 0
    self._slot = 0
    self._down = False
    self._held = b""
    self.width, self.height = width, height
    self.swap_xy, self.flip_x, self.flip_y = swap_xy, flip_x, flip_y
    path = device or self._find_touch_node()
    if path:
      self.fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
      self._monotonic_events()
    self.script_fd = -1
    script = os.environ.get("IQ_TOUCH_SCRIPT")
    if script:
      try:
        if not os.path.exists(script):
          os.mkfifo(script, 0o666)
        self.script_fd = os.open(script, os.O_RDONLY | os.O_NONBLOCK)
      except OSError:
        self.script_fd = -1

  def _monotonic_events(self) -> None:
    try:
      import fcntl
      fcntl.ioctl(self.fd, EVIOCSCLOCKID, struct.pack("i", CLOCK_MONOTONIC))
    except (OSError, ImportError):
      pass

  @staticmethod
  def _reports_mt_positions(event: str, sysfs: str = "/sys/class/input") -> bool:
    try:
      with open(f"{sysfs}/{event}/device/capabilities/abs") as f:
        words = f.read().split()
    except OSError:
      return False
    bits = 0
    for word in words:
      bits = (bits << 64) | int(word, 16)
    return bool(bits >> ABS_MT_POSITION_X & 1 and bits >> ABS_MT_POSITION_Y & 1)

  @staticmethod
  def _find_touch_node(dev: str = "/dev/input", sysfs: str = "/sys/class/input") -> str | None:
    for node in sorted(glob.glob(f"{dev}/event*"), key=lambda n: int(n.rsplit("event", 1)[1])):
      try:
        with open(node, "rb"):
          pass
      except OSError:
        continue
      if TouchReader._reports_mt_positions(os.path.basename(node), sysfs):
        return node
    return None

  def _scale(self, x: int, y: int) -> tuple[int, int]:
    if self.swap_xy:
      x, y = y, x
    if self.width and self.flip_x:
      x = self.width - 1 - x
    if self.height and self.flip_y:
      y = self.height - 1 - y
    return x, y

  def _drain_script(self) -> bool:
    try:
      data = os.read(self.script_fd, 4096)
    except (BlockingIOError, OSError):
      return False
    if not data:
      return False
    spoke = False
    self.state.t = time.monotonic()
    for line in data.decode(errors="replace").split("\n"):
      parts = line.split()
      if not parts:
        continue
      if parts[0] in ("down", "move") and len(parts) >= 3:
        self.state.x, self.state.y = int(parts[1]), int(parts[2])
        if len(parts) >= 4:
          try:
            self.state.t = float(parts[3])
          except ValueError:
            pass
        if parts[0] == "down" and not self._down:
          self._down = True
          self.state.just_pressed = True
        self.state.pressed = True
      elif parts[0] == "up":
        if self._down:
          self.state.just_released = True
        self._down = False
        self.state.pressed = False
      else:
        continue
      spoke = True
    return spoke

  def wait(self, timeout: float) -> bool:
    if self._held:
      return True
    fds = [fd for fd in (self.fd, self.script_fd) if fd >= 0]
    if not fds:
      time.sleep(timeout)
      return False
    try:
      return bool(select.select(fds, [], [], timeout)[0])
    except (OSError, ValueError):
      time.sleep(timeout)
      return False

  def poll(self) -> TouchState:
    self.state.just_pressed = False
    self.state.just_released = False
    if self.script_fd >= 0 and self._drain_script():
      return self.state
    if self.fd < 0:
      return self.state
    data, self._held = self._held, b""
    while True:
      try:
        chunk = os.read(self.fd, _EVENT.size * 64)
      except OSError:
        break
      if not chunk:
        break
      data += chunk
    frame_start = 0
    frame = (self._raw_x, self._raw_y, self._down, self._slot)
    for off in range(0, len(data) - _EVENT.size + 1, _EVENT.size):
      sec, usec, etype, code, value = _EVENT.unpack_from(data, off)
      down = None
      if etype == EV_ABS:
        if code == ABS_MT_SLOT:
          self._slot = value
        elif self._slot != 0:
          continue
        elif code in (ABS_MT_POSITION_X, ABS_X):
          self._raw_x = value
        elif code in (ABS_MT_POSITION_Y, ABS_Y):
          self._raw_y = value
        elif code == ABS_MT_TRACKING_ID:
          down = value != -1
      elif etype == EV_KEY and code == BTN_TOUCH:
        down = value != 0
      elif etype == EV_SYN and code == SYN_REPORT:
        self.state.x, self.state.y = self._scale(self._raw_x, self._raw_y)
        self.state.pressed = self._down
        self.state.t = sec + usec * 1e-6
        frame_start = off + _EVENT.size
        frame = (self._raw_x, self._raw_y, self._down, self._slot)
      if down is None or down == self._down:
        continue
      if self.state.just_released if down else self.state.just_pressed:
        if frame_start == 0:
          self._held = data[off:]
          return self.state
        self._raw_x, self._raw_y, self._down, self._slot = frame
        self._held = data[frame_start:]
        return self.state
      self._down = down
      if down:
        self.state.just_pressed = True
      else:
        self.state.just_released = True
    return self.state

  def grab(self, exclusive: bool = True):
    if self.fd >= 0:
      try:
        ctypes.CDLL(None).ioctl(self.fd, EVIOCGRAB, 1 if exclusive else 0)
      except OSError:
        pass

  def close(self):
    if self.fd >= 0:
      os.close(self.fd)
      self.fd = -1
