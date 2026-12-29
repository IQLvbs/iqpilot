# Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms
import os
import time

from iqpilot.system.hardware import HARDWARE

MIC_SAFE_IQOS = (5, 0, 12)
IQOS_OTA_HELPER = "/usr/libexec/iqos/iq-ota"
TIZI_MIC_CAPTURE_FIXED = "/usr/share/iqos/tizi-mic-capture-fixed"
OS_SOUNDD_MARKER = "/usr/share/iqos/provides-soundd"


BEAT_STALE_S = 5.0
BEAT_DIR = "/run/iq-soundd"


def beat_dir() -> str:
  return os.environ.get("SOUNDD_RUN_DIR", BEAT_DIR)


def write_beat(role: str, now=lambda: time.monotonic()) -> None:
  directory = beat_dir()
  tmp = os.path.join(directory, f".{role}-alive.{os.getpid()}")
  try:
    with open(tmp, "w") as f:
      f.write(repr(now()))
    os.replace(tmp, os.path.join(directory, f"{role}-alive"))
  except OSError:
    pass


def beat_fresh(role: str, now=lambda: time.monotonic()) -> bool:
  try:
    with open(os.path.join(beat_dir(), f"{role}-alive")) as f:
      age = now() - float(f.read())
  except (OSError, ValueError):
    return False
  return 0 <= age <= BEAT_STALE_S


def os_provides_soundd(marker: str | None = None) -> bool:
  return os.path.isfile(marker or OS_SOUNDD_MARKER) and beat_fresh("os") and not beat_fresh("manager")


def _iqos_version(version_path: str = "/VERSION") -> tuple[int, ...] | None:
  try:
    with open(version_path) as f:
      text = f.read().strip()
  except OSError:
    return None
  if not text.startswith("IQ.OS "):
    return None
  try:
    return tuple(int(p) for p in text.removeprefix("IQ.OS ").split(".")[:3])
  except ValueError:
    return None


def _kernel_release() -> str:
  return os.uname().release


def mic_capture_safe(started=None, params=None, CP=None, version_path: str = "/VERSION") -> bool:
  device_type = HARDWARE.get_device_type()
  if device_type in ("tici", "tizi") or (device_type == "mici" and _kernel_release().startswith("7.4.")):
    return os.path.isfile(TIZI_MIC_CAPTURE_FIXED)
  if device_type != "mici":
    return True
  version = _iqos_version(version_path)
  return version is None or version[0] != 5 or os.path.isfile(IQOS_OTA_HELPER) or version >= MIC_SAFE_IQOS


def playback_safe(started=None, params=None, CP=None) -> bool:
  if HARDWARE.get_device_type() in ("tici", "tizi", "mici") and _kernel_release().startswith("7.4."):
    return os.path.isfile(TIZI_MIC_CAPTURE_FIXED)
  return True


SAMPLE_RATE = 16000
SAMPLE_BUFFER = 800
