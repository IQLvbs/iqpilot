# Copyright (c) 2026 IQ.Lvbs. All rights reserved. https://iqlvbs.com/terms
import os
import time

from iqpilot.common.basedir import BASEDIR

HOME_CWD = os.path.join("iqpilot", "talos", "ui", "onroad", "native")
HOME_ARGV = ["./iqonroad", "--home", "1", "--display", "1", "--big", "1", "--assets", "../../../assets"]
HOME_PID = "/tmp/iqpilot_native_home.pid"
HOME_DRAWN = "/tmp/iqpilot_native_home.drawn"
HANDOVER_PARAM = "IQHomeHandover"
HANDOVER_S = 15.0
MODEL_PATH = "/sys/firmware/devicetree/base/model"


def mici_panel(path: str = MODEL_PATH) -> bool:
  try:
    with open(path, "rb") as f:
      model = f.read().rstrip(b"\0\n").decode(errors="replace")
  except OSError:
    return False
  return model.rsplit(" ", 1)[-1] == "mici"


def home_argv(mici: bool | None = None) -> list[str]:
  if mici is None:
    mici = mici_panel()
  return [a for i, a in enumerate(HOME_ARGV) if not (mici and (a == "--big" or HOME_ARGV[i - 1] == "--big"))]


def home_available(basedir: str = BASEDIR) -> bool:
  if os.environ.get("IQ_NATIVE_HOME", "1") != "1":
    return False
  binary = os.path.join(basedir, HOME_CWD, "iqonroad")
  return os.access(binary, os.X_OK)


class UiHome:
  NATIVE, TO_ONROAD, ONROAD, TO_NATIVE = "native", "to_onroad", "onroad", "to_native"

  def __init__(self, available: bool, drawn: str = HOME_DRAWN, clock=lambda: time.monotonic()):
    self.available = available
    self.mode = self.NATIVE
    self.since = clock()
    self._drawn, self._clock = drawn, clock
    self.events: list[str] = []

  def _set(self, mode: str, why: str) -> None:
    self.mode = mode
    self.since = self._clock()
    self.events.append(f"{mode}: {why}")

  def update(self, started: bool, home_alive: bool, onroad_alive: bool) -> None:
    now = self._clock()
    if not self.available:
      return
    if self.mode == self.NATIVE:
      if started:
        self._set(self.TO_ONROAD, "onroad")
    elif self.mode == self.TO_ONROAD:
      if not home_alive or now - self.since > HANDOVER_S:
        self._set(self.ONROAD, "onroad has the screen")
    elif self.mode == self.ONROAD:
      if not started:
        self._remove(self._drawn)
        self._set(self.TO_NATIVE, "drive ended")
    elif self.mode == self.TO_NATIVE:
      if started:
        self._set(self.ONROAD, "onroad during the return")
      elif os.path.exists(self._drawn) or not onroad_alive or now - self.since > HANDOVER_S:
        self._set(self.NATIVE, "native home drew")

  @staticmethod
  def _remove(path: str) -> None:
    try:
      os.unlink(path)
    except OSError:
      pass

  def home_should_run(self) -> bool:
    return self.available and self.mode != self.ONROAD

  def adopted(self) -> None:
    if self.available:
      self._set(self.NATIVE, "adopted the native home")
