# Copyright (c) 2026 IQ.Lvbs. All rights reserved. https://iqlvbs.com/terms
from __future__ import annotations

import json
import os

from iqpilot.system.daemon_client import exchange, read_state

SOCK_PATH = "/run/iq-bluetooth/sock"
STATE_PATH = "/run/iq-bluetooth/state.json"


def available() -> bool:
  return os.path.exists(SOCK_PATH)


def state(max_age: float = 45.0) -> dict | None:
  return read_state(STATE_PATH, max_age)


def request(op: str, timeout: float = 15.0, **kwargs) -> dict:
  try:
    buf = exchange(SOCK_PATH, timeout, {"op": op, **kwargs})
    return json.loads(buf or b"{}")
  except OSError as e:
    return {"ok": False, "error": str(e)}
