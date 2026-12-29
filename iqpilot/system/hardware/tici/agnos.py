#!/usr/bin/env python3
# Copyright (c) 2026 IQ.Lvbs. All rights reserved. https://iqlvbs.com/terms
import os
import sys

_REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "..", ".."))
for _source in (_REPO_ROOT, os.path.join(os.path.dirname(_REPO_ROOT), "iqdbc"), os.path.join(_REPO_ROOT, "artifacts", "package_runtime")):
  if os.path.isdir(_source) and _source not in sys.path:
    sys.path.insert(0, _source)

if __name__ == "__main__":
  from iqpilot.system.hardware.tici.iqos import *
  import runpy
  runpy.run_module("iqpilot.system.hardware.tici.iqos", run_name="__main__")
else:
  # Only a 1.0 updater imports this, after resetting the tree under itself: its loaded modules are too old for iqos.py.
  from iqpilot.system.hardware.tici.fresh_process import flash_agnos_update, get_target_slot_number  # noqa: F401
