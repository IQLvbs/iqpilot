# Copyright (c) 2026 IQ.Lvbs. All rights reserved. https://iqlvbs.com/terms
import glob
import json
import os
import subprocess
import sys

BUNDLES = os.path.join(".iqpilot", "bundles")
ASIDE = "iqpilot_bundles_from_1.0"


def aside_folder(root: str) -> str:
  return os.path.join(os.path.dirname(os.path.realpath(root)), ASIDE)


def _git(root: str, *args: str) -> str:
  return subprocess.check_output(["git", "-C", root, *args], text=True, timeout=30)


def _free_name(path: str) -> str:
  candidate, number = path, 1
  while os.path.lexists(candidate):
    candidate, number = f"{path}.{number}", number + 1
  return candidate


def set_aside_bundles(root: str) -> list[str]:
  folder = os.path.join(root, BUNDLES)
  if not os.path.isfile(os.path.join(root, "prebuilt")) or not os.path.isdir(folder):
    return []
  shipped = {path.split("/")[2] for path in _git(root, "ls-files", "-z", "--", BUNDLES).split("\0") if path}
  moved = []
  for name in sorted(set(os.listdir(folder)) - shipped):
    os.makedirs(aside_folder(root), exist_ok=True)
    os.rename(os.path.join(folder, name), _free_name(os.path.join(aside_folder(root), name)))
    moved.append(name)
  return moved


def restore_bundles(root: str) -> None:
  aside, folder = aside_folder(root), os.path.join(root, BUNDLES)
  if not os.path.isdir(aside):
    return
  os.makedirs(folder, exist_ok=True)
  for name in sorted(os.listdir(aside)):
    target = os.path.join(folder, name)
    if not os.path.lexists(target):
      os.rename(os.path.join(aside, name), target)


def _commits(root: str) -> set[str]:
  found = set()
  try:
    with open(os.path.join(root, ".iqpilot-release.json")) as f:
      found.add(str(json.load(f)["commit"]))
  except (OSError, ValueError, KeyError, TypeError):
    pass
  for path in glob.glob(os.path.join(glob.escape(root), "*_COMMIT")):
    try:
      with open(path) as f:
        found.add(f.read().strip())
    except OSError:
      pass
  try:
    found.add(_git(root, "rev-parse", "HEAD").strip())
  except (OSError, subprocess.SubprocessError):
    pass
  return found - {""}


def rolled_back(root: str) -> bool:
  state = os.environ.get("BOOTGUARD_STATE", "/data/iqos")
  try:
    with open(os.path.join(state, "failed_commit")) as f:
      failed = f.read().strip()
  except OSError:
    return False
  return bool(glob.glob(os.path.join(state, "failed_slot_*"))) and failed in _commits(root)


def main(argv: list[str]) -> int:
  action, root = argv
  if action == "rolled-back":
    return 0 if rolled_back(root) else 1
  if action == "restore-bundles":
    restore_bundles(root)
    return 0
  return 2


if __name__ == "__main__":
  sys.exit(main(sys.argv[1:]))
