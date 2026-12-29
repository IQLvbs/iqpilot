# Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms
import hashlib
import json
import os
from pathlib import Path

ACTIVE_BUNDLE = "ModelManager_ActiveBundle"
CHANGED_EXIT = 4


def model_roots() -> list[Path]:
  from iqpilot.system.hardware.hw import Paths
  return [Path(Paths.shipped_model_store()), Path(Paths.model_root())]


def _files(root: Path):
  for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
    dirnames.sort()
    for name in sorted(filenames):
      path = Path(dirpath) / name
      try:
        st = path.lstat()
      except OSError:
        continue
      yield str(path.relative_to(root)), st.st_mode, st.st_size, st.st_mtime_ns, st.st_ino


def model_identity(params, roots: list[Path] | None = None) -> str:
  digest = hashlib.sha256()
  try:
    bundle = params.get(ACTIVE_BUNDLE)
  except Exception as e:
    bundle = f"unreadable: {type(e).__name__}"
  digest.update(json.dumps(bundle, sort_keys=True, default=str).encode())
  for root in model_roots() if roots is None else roots:
    digest.update(b"\0root\0" + str(root).encode())
    for entry in _files(root):
      digest.update(json.dumps(entry).encode())
  return digest.hexdigest()
