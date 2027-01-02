"""
Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms

Puts the CPU rasterizer in front of raylib for the whole process.

The UI reaches raylib through `import raylib_nb as rl` in a few dozen modules, so the substitution has
to happen in sys.modules before the first of them is imported -- after that, each module holds its
own reference and swapping the name changes nothing.
"""
from __future__ import annotations

import os
import sys

_ENV = "IQ_SOFT_UI"


def enabled() -> bool:
  v = os.environ.get(_ENV)
  if v is not None:
    return v not in ("0", "", "false", "False")
  return os.path.exists("/usr/iq/zeus") and os.path.exists("/dev/dri/card0")


def install() -> bool:
  if not enabled():
    return False
  loaded = sys.modules.get("raylib_nb")
  if loaded is not None and not loaded.__name__.endswith("rl_compat"):
    print("[soft-ui] raylib was already imported, staying on the GPU path", file=sys.stderr)
    return False
  from iqpilot.system.ui.soft import rl_compat
  sys.modules["raylib_nb"] = rl_compat
  return True
