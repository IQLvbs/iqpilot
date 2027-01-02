# Copyright (c) 2026 IQ.Lvbs. All rights reserved. https://iqlvbs.com/terms
import time

BOOT_PHASES = "/run/boot-phases"
_BOOTTIME = getattr(time, "CLOCK_BOOTTIME", time.CLOCK_MONOTONIC)


def _append(line: str) -> None:
  try:
    with open(BOOT_PHASES, "a") as f:
      f.write(line + "\n")
  except OSError:
    pass


def mark(tag: str) -> None:
  try:
    with open("/proc/uptime") as f:
      uptime = f.read().split()[0]
  except OSError:
    return
  _append(f"{uptime} {tag}")


def mark_monotonic(tag: str, monotonic_s: float) -> None:
  boottime = time.clock_gettime(_BOOTTIME) - (time.monotonic() - monotonic_s)
  _append(f"{boottime:.2f} {tag}")


def seen(tag: str, path: str = BOOT_PHASES) -> bool:
  try:
    with open(path) as f:
      return any(line.rstrip("\n").partition(" ")[2] == tag for line in f)
  except OSError:
    return False
