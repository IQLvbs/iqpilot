import os
from iqpilot.common.swaglog import cloudlog
from iqpilot.system.hardware.hw import Paths


CAMERA_FPS = 20
SEGMENT_LENGTH = 60


def get_available_percent(default: float) -> float:
  try:
    statvfs = os.statvfs(Paths.log_root())
    available_percent = 100.0 * statvfs.f_bavail / statvfs.f_blocks
  except OSError:
    available_percent = default

  return available_percent


def get_available_bytes(default: int) -> int:
  try:
    statvfs = os.statvfs(Paths.log_root())
    available_bytes = statvfs.f_bavail * statvfs.f_frsize
  except OSError:
    available_bytes = default

  return available_bytes


PRESERVE_ATTR_NAME = b"user.preserve"
PRESERVE_ATTR_VALUE = b"1"
COMPACTING_SUFFIX = ".compacting"


def recover_unclean_segments(log_root: str | None = None) -> list[str]:
  root = log_root if log_root is not None else Paths.log_root()
  recovered = []
  try:
    dirs = os.listdir(root)
  except OSError:
    return recovered

  for d in dirs:
    seg_path = os.path.join(root, d)
    if not os.path.isdir(seg_path):
      continue
    try:
      names = os.listdir(seg_path)
      for leftover in (f for f in names if f.endswith(COMPACTING_SUFFIX)):
        os.unlink(os.path.join(seg_path, leftover))
      locks = [f for f in names if f.endswith(".lock")]
      if not locks:
        continue
      for lock in locks:
        os.unlink(os.path.join(seg_path, lock))
      setxattr = getattr(os, "setxattr", None)
      if setxattr is not None:
        try:
          setxattr(seg_path, PRESERVE_ATTR_NAME, PRESERVE_ATTR_VALUE)
        except OSError:
          pass
      recovered.append(d)
    except OSError:
      cloudlog.exception(f"crash_recovery: failed to recover {seg_path}")

  if recovered:
    cloudlog.event("crash_recovery.recovered_unclean_segments", segments=sorted(recovered), error=True)
  return recovered
