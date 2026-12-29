"""
Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms
"""
from __future__ import annotations

import glob
import os
os.environ.setdefault("XDG_CACHE_HOME", "/data/.cache")
import sys
import time

from iqpilot.common.params import Params
from iqpilot.common.restricted_connection import restricted_connection
from iqpilot.common.swaglog import cloudlog
from iqpilot.talos.iqmodeld.egpu_helpers import ARTIFACT_PATHS, download_precompiled
from iqpilot.talos.iqmodeld.egpu_model import resolve_egpu_model

POLL_S = 30.0
RETRY_S = 120.0
PREFETCH_FIELD = "egpu_native_artifact"
ONCE_FLAG = "--once"
ONCE_EXIT = {"ready": 0, "disabled": 10, "no_artifact": 10, "no_source": 13, "restricted": 11, "unresolved": 12}
ONCE_FAILED = 1


def _selected_meta(params: Params) -> dict | None:
  key = params.get("IQEmacModel", encoding="utf8")
  try:
    return resolve_egpu_model(params, key)
  except Exception as e:
    cloudlog.warning(f"egpu_prefetch cannot resolve {key!r}: {e}")
    return None


def _drop_stale_partials(keep: str) -> None:
  root = os.path.dirname(keep)
  partial_globs = ("egpu_*_amd_native.meow.part", "egpu_*_amd_policy.pkl.part", "egpu_*_amd_policy_oob.pkl.part", "egpu_*_amd_model_oob.pkl.part",
                   "egpu_*_amd_model_oob2.pkl.part",
                   "big_driving_supercombo_*.onnx.part")
  for path in [p for g in partial_globs for p in glob.glob(os.path.join(root, g))]:
    if not path.startswith(keep):
      try:
        os.remove(path)
      except OSError:
        pass


def prefetch_outcome(params: Params) -> tuple[str, str | None]:
  if params.get_bool("IQEgpuDisabled"):
    return "disabled", None
  meta = _selected_meta(params)
  if meta is None:
    return "unresolved", None
  field = PREFETCH_FIELD
  if not meta.get(field):
    return "no_artifact", None
  dst = ARTIFACT_PATHS[field](meta)
  if os.path.isfile(dst):
    return "ready", dst
  if restricted_connection():
    return "restricted", None
  _drop_stale_partials(dst)
  params.put("UsbGpuSetupProgress", "0.0")
  last = [-1.0]

  def _prog(p: float) -> None:
    if p - last[0] >= 0.02 or p >= 1.0:
      last[0] = p
      params.put("UsbGpuSetupProgress", f"{p:.3f}")

  cloudlog.warning(f"egpu_prefetch downloading {meta['key']} {field} offroad")
  out = download_precompiled(meta, progress_cb=_prog, field=field)
  cloudlog.warning(f"egpu_prefetch ready -> {out}")
  return ("ready", dst) if out is not None else ("no_source", None)


def prefetch_once(params: Params) -> bool:
  return prefetch_outcome(params)[0] == "ready"


def run_once() -> int:
  params = Params()
  try:
    outcome, dst = prefetch_outcome(params)
  except Exception as e:
    cloudlog.warning(f"egpu_prefetch failed: {e}")
    params.put("UsbGpuLastError", str(e)[:512])
    return ONCE_FAILED
  if dst is not None:
    sys.stdout.write(f"ready {dst}\n")
    sys.stdout.flush()
  return ONCE_EXIT[outcome]


def main() -> None:
  if ONCE_FLAG in sys.argv:
    sys.exit(run_once())
  params = Params()
  while True:
    try:
      prefetch_once(params)
    except Exception as e:
      cloudlog.warning(f"egpu_prefetch failed: {e}")
      params.put("UsbGpuLastError", str(e)[:512])
      time.sleep(RETRY_S)
      continue
    time.sleep(POLL_S)


if __name__ == "__main__":
  main()
