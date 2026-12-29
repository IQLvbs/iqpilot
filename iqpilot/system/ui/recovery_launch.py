# Copyright (c) 2026 IQ.Lvbs. All rights reserved.
import os
import subprocess
import sys
import time

NATIVE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "talos", "ui", "onroad", "native", "iqonroad")
NATIVE_RETRY_CODES = (3, 5, 7, 127)
NATIVE_CRASH_SIGNALS = (4, 6, 7, 8, 11)
NATIVE_FAULT_BACKOFF = (1, 2, 4, 8, 16)
NATIVE_FAULT_STEADY = 30


def crashed(code: int) -> bool:
  return code < 0 and -code in NATIVE_CRASH_SIGNALS or code in (128 + sig for sig in NATIVE_CRASH_SIGNALS)


def run_native(argv) -> int | None:
  if not os.access(NATIVE, os.X_OK):
    return None
  assets = os.path.join(os.path.dirname(NATIVE), "..", "..", "..", "assets")
  attempt = 0
  while True:
    try:
      code = subprocess.run([NATIVE, "--recovery", "1", "--assets", assets, "--python", sys.executable], check=False).returncode
    except OSError:
      return None
    if code not in NATIVE_RETRY_CODES and not crashed(code):
      return code
    delay = NATIVE_FAULT_BACKOFF[attempt] if attempt < len(NATIVE_FAULT_BACKOFF) else NATIVE_FAULT_STEADY
    print(f"recovery: native screen fault {attempt + 1}, retrying in {delay}s", file=sys.stderr, flush=True)
    attempt += 1
    time.sleep(delay)
