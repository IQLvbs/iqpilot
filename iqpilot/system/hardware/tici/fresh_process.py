# Copyright (c) 2026 IQ.Lvbs. All rights reserved. https://iqlvbs.com/terms
import collections
import ctypes
import os
import signal
import subprocess
import sys

TICI_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(TICI_DIR, "..", "..", "..", ".."))
# the 1.0 manager kills the updater 5 s after asking it to stop
STOP_GRACE_S = 4.0
PR_SET_PDEATHSIG = 1
_libc = ctypes.CDLL(None)


def _stop_with_parent() -> None:
  if hasattr(_libc, "prctl"):
    _libc.prctl(PR_SET_PDEATHSIG, signal.SIGTERM)


def _environment() -> dict[str, str]:
  runtime = os.path.join(ROOT, "artifacts", "package_runtime")
  paths = [runtime] if os.path.isdir(runtime) else []
  paths += [ROOT, *filter(None, [os.environ.get("PYTHONPATH")])]
  return {**os.environ, "PYTHONPATH": os.pathsep.join(paths), "PYTHONUNBUFFERED": "1"}


def _run(args: list[str], cloudlog=None) -> list[str]:
  tail: collections.deque[str] = collections.deque(maxlen=40)
  with subprocess.Popen([sys.executable, *args], cwd=ROOT, env=_environment(), stdout=subprocess.PIPE,
                        stderr=subprocess.STDOUT, text=True, errors="replace", preexec_fn=_stop_with_parent) as proc:
    try:
      for line in proc.stdout:
        tail.append(line.rstrip())
        if cloudlog is not None:
          cloudlog.info(tail[-1])
      code = proc.wait()
    except BaseException:
      proc.terminate()
      try:
        proc.communicate(timeout=STOP_GRACE_S)
      except subprocess.TimeoutExpired:
        proc.kill()
        proc.communicate()
      raise
  if code != 0:
    raise subprocess.CalledProcessError(code, proc.args, "\n".join(tail))
  return list(tail)


def get_target_slot_number() -> int:
  out = _run(["-c", "from iqpilot.system.hardware.tici.iqos import get_target_slot_number as slot; print(slot())"])
  return int(out[-1])


def _flasher() -> str:
  resuming = os.path.join(TICI_DIR, "iqos_resume.py")
  try:
    check = subprocess.run([sys.executable, resuming, "--check"], cwd=ROOT, env=_environment(), stdin=subprocess.DEVNULL,
                           capture_output=True, text=True, errors="replace", timeout=60, check=False)
    if check.stdout.strip() == "ready":
      return resuming
  except (OSError, subprocess.SubprocessError):
    pass
  return os.path.join(TICI_DIR, "iqos.py")


def flash_agnos_update(manifest_path: str, target_slot_number: int, cloudlog, standalone=False) -> None:
  from iqpilot.system.hardware.tici import from_1_0
  if from_1_0.rolled_back(ROOT):
    raise RuntimeError("IQ.OS 5 started this checkout and was rolled back; not switching to it again")
  _run([_flasher(), manifest_path], cloudlog)
