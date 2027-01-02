from __future__ import annotations

import os
import time

from iqpilot.common.utils import CallbackReader, get_upload_stream

MIB = 1024 * 1024
DOWNLOAD_MARGIN = 512 * MIB
UPDATER_MIN_FREE = 512 * MIB
STALE_DOWNLOAD_AGE_S = 24 * 3600
STALE_SUFFIXES = (".hfpart", ".hfranges", ".hfranges.state", ".parts", ".tmp", ".part")


class LowDiskError(OSError):
  pass


def available_bytes(path: str, default: int = 1 << 62) -> int:
  try:
    st = os.statvfs(path)
  except OSError:
    return default
  return st.f_bavail * st.f_frsize


def has_room(path: str, needed: int, margin: int = DOWNLOAD_MARGIN) -> bool:
  return available_bytes(path) >= max(0, needed) + margin


def require_room(path: str, needed: int, what: str, margin: int = DOWNLOAD_MARGIN) -> None:
  free = available_bytes(path)
  if free < max(0, needed) + margin:
    raise LowDiskError(f"{what}: {needed // MIB} MiB needed with a {margin // MIB} MiB margin, {free // MIB} MiB free on {path}")


def reclaim_stale_downloads(root: str, now: float | None = None, max_age_s: float = STALE_DOWNLOAD_AGE_S) -> int:
  now = time.time() if now is None else now
  freed = 0
  try:
    entries = list(os.scandir(root))
  except OSError:
    return 0
  for entry in entries:
    if not entry.name.endswith(STALE_SUFFIXES):
      continue
    try:
      if now - entry.stat().st_mtime < max_age_s:
        continue
      if entry.is_dir(follow_symlinks=False):
        for sub in os.scandir(entry.path):
          freed += sub.stat().st_size
          os.remove(sub.path)
        os.rmdir(entry.path)
      else:
        freed += entry.stat().st_size
        os.remove(entry.path)
    except OSError:
      continue
  return freed
