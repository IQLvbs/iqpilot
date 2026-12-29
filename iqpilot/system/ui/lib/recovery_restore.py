# Copyright (c) 2026 IQ.Lvbs. All rights reserved.
import os
import sys

from iqpilot.system.ui.lib.recovery import system_restore


def probe(restore=None) -> bool:
  restore = restore if restore is not None else system_restore()
  if restore is None:
    return False
  from iqpilot.system.updated import slot_revert
  try:
    return slot_revert.storage_blocker(restore[0]()) is None
  except Exception:
    return False


def run(params_dir: str, restore=None) -> bool:
  restore = restore if restore is not None else system_restore()
  if restore is None:
    return False
  from iqpilot.system.updated import slot_revert
  facts, switch = restore
  try:
    return slot_revert.revert_to_previous_slot(
      facts, lambda: _onroad(params_dir), lambda: False,
      switch, lambda: None, lambda: None, lambda message: None)
  except Exception:
    return False


def _onroad(params_dir: str) -> bool:
  try:
    with open(os.path.join(params_dir, "IsOnroad")) as f:
      return f.read().strip() == "1"
  except OSError:
    return False


def main(argv: list[str]) -> int:
  if len(argv) >= 2 and argv[1] == "probe":
    return 0 if probe() else 1
  if len(argv) >= 3 and argv[1] == "run":
    return 0 if run(argv[2]) else 1
  return 2


if __name__ == "__main__":
  sys.exit(main(sys.argv))
