# Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms
import os

ALERT = "Offroad_OnroadTokenFailed"


def path() -> str:
  return os.environ.get("IQPILOT_ONROAD_TOKEN", "/dev/shm/iqpilot_onroad_boot")


def _read(file: str) -> str:
  try:
    fd = os.open(file, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW)
  except OSError:
    return ""
  try:
    return os.read(fd, 128).decode(errors="replace").rstrip("\n ")
  finally:
    os.close(fd)


def boot_id() -> str:
  return _read(os.environ.get("IQPILOT_BOOT_ID_PATH", "/proc/sys/kernel/random/boot_id"))


def armed() -> bool:
  current = boot_id()
  return bool(current) and _read(path()) == current


def mark_drive_seen() -> None:
  mark = os.environ.get("IQPILOT_DRIVE_MARK", "/dev/shm/iqpilot_drive_seen")
  try:
    os.close(os.open(mark, os.O_WRONLY | os.O_CREAT | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK, 0o644))
  except OSError:
    pass


def arm() -> bool:
  mark_drive_seen()
  current = boot_id()
  if not current:
    return False
  target = path()
  tmp = f"{target}.tmp.{os.getpid()}"
  try:
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_CLOEXEC | os.O_NOFOLLOW, 0o644)
    with os.fdopen(fd, "w") as f:
      f.write(current + "\n")
    os.replace(tmp, target)
  except OSError:
    try:
      os.unlink(tmp)
    except OSError:
      pass
    return False
  return True
