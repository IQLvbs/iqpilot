"""
Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms
"""
from __future__ import annotations

import os
import shutil
from functools import cache

RUNIT_SERVICE_DIR = "/etc/sv"

_RUNIT_NAMES = {
  "bluetooth": "bluetoothd",
  "ssh": "sshd",
  "systemd-resolved": "",
}


@cache
def uses_runit() -> bool:
  return shutil.which("systemctl") is None and os.path.isdir(RUNIT_SERVICE_DIR)


def service_argv(action: str, unit: str, block: bool = True) -> list[str]:
  name = unit.removesuffix(".service")
  if not uses_runit():
    argv = ["systemctl", action]
    if not block and action in ("start", "stop", "restart"):
      argv.append("--no-block")
    return argv + [f"{name}.service"]

  name = _RUNIT_NAMES.get(name, name)
  if not name or not os.path.isdir(os.path.join(RUNIT_SERVICE_DIR, name)):
    return []
  return ["sv", "status" if action == "is-active" else action, name]
