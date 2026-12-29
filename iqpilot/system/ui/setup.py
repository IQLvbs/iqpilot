#!/usr/bin/env python3
import os
import subprocess
import sys
import time

if __name__ == "__main__" and "--recover" in sys.argv[1:]:
  from iqpilot.system.ui import recovery_launch
  native_code = recovery_launch.run_native(sys.argv)
  if native_code is not None:
    sys.exit(native_code)

NATIVE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "talos", "ui", "onroad", "native", "iqonroad")
NATIVE_RETRY_CODES = (3, 5, 7, 127)
NATIVE_CRASH_SIGNALS = (4, 6, 7, 8, 11)
NATIVE_FAULT_BACKOFF = (1, 2, 4, 8, 16)
NATIVE_FAULT_STEADY = 30
PACKAGE = __name__.split(".")[0] if "." in __name__ else "iqpilot"


def crashed(code: int) -> bool:
  return code < 0 and -code in NATIVE_CRASH_SIGNALS or code in (128 + sig for sig in NATIVE_CRASH_SIGNALS)


def run_native(argv) -> bool:
  args = argv[1:]
  if "--recover" in args or not os.access(NATIVE, os.X_OK):
    return False
  assets = os.path.join(os.path.dirname(NATIVE), "..", "..", "..", "assets")
  env = dict(os.environ, PYTHONPATH=os.pathsep.join(p for p in sys.path if p))
  attempt = 0
  while True:
    try:
      run = subprocess.run([NATIVE, "--setup", "1", *(["--os-move", "1"] if "--os-move" in args else []), "--assets", assets,
                            "--engine-python", sys.executable, "--engine-package", PACKAGE],
                           stdout=subprocess.PIPE, text=True, check=False, env=env)
    except OSError:
      return False
    if run.returncode not in NATIVE_RETRY_CODES and not crashed(run.returncode):
      return True
    delay = NATIVE_FAULT_BACKOFF[attempt] if attempt < len(NATIVE_FAULT_BACKOFF) else NATIVE_FAULT_STEADY
    print(f"setup: native screen fault {attempt + 1}, retrying in {delay}s", file=sys.stderr, flush=True)
    attempt += 1
    time.sleep(delay)


def main():
  if run_native(sys.argv):
    return
  from iqpilot.system.ui.soft.install import install as _install_soft_ui
  _install_soft_ui()
  from iqpilot.system.ui.lib.application import gui_app

  os_move_only = "--os-move" in sys.argv[1:]
  if "--recover" in sys.argv[1:]:
    if gui_app.big_ui():
      import iqpilot.system.ui.tici_recovery as tici_recovery
      tici_recovery.main()
    else:
      import iqpilot.system.ui.mici_recovery as mici_recovery
      mici_recovery.main()
    return
  if gui_app.big_ui():
    import iqpilot.system.ui.tici_setup as tici_setup
    tici_setup.main(os_move_only)
  else:
    import iqpilot.system.ui.mici_setup as mici_setup
    mici_setup.main(os_move_only)


if __name__ == "__main__":
  main()
