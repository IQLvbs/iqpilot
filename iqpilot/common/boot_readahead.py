# Copyright (c) 2026 IQ.Lvbs. All rights reserved. https://iqlvbs.com/terms
import os
import sys
from collections.abc import Iterable

from iqpilot.common.utils import atomic_write


def canonical_file(path: str, dirs: dict[str, str]) -> str | None:
  head, tail = os.path.split(os.path.abspath(path))
  real_dir = dirs.get(head)
  if real_dir is None:
    real_dir = dirs[head] = os.path.realpath(head)
  real = os.path.join(real_dir, tail)
  if os.path.islink(real):
    real = os.path.realpath(real)
  return real if os.path.isfile(real) else None


def module_paths() -> set[str]:
  dirs: dict[str, str] = {}
  paths = set()
  for module in list(sys.modules.values()):
    for attr in ("__cached__", "__file__"):
      f = getattr(module, attr, None)
      if isinstance(f, str) and (real := canonical_file(f, dirs)) is not None:
        paths.add(real)
  return paths


def mapped_paths(pid: int | str = "self") -> set[str]:
  paths = set()
  try:
    with open(f"/proc/{pid}/maps") as maps:
      for line in maps:
        parts = line.split(None, 5)
        if len(parts) == 6 and parts[5].startswith("/") and os.path.isfile(path := parts[5].strip()):
          paths.add(path)
  except OSError:
    pass
  return paths


def tree_files(roots: Iterable[str]) -> set[str]:
  paths = set()
  for root in roots:
    for dirpath, _, files in os.walk(os.path.realpath(root)):
      paths.update(os.path.join(dirpath, f) for f in files)
  return paths


def write_list(path: str, paths: Iterable[str]) -> bool:
  try:
    with atomic_write(path, overwrite=True) as f:
      f.write("\n".join(sorted(paths)) + "\n")
  except OSError:
    return False
  return True
