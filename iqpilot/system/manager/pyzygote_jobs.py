# Copyright (c) 2026 IQ.Lvbs. All rights reserved. https://iqlvbs.com/terms
import os

from iqpilot.common.boot_phase import mark as mark_boot_phase


def boot_phase(tag: str) -> None:
  mark_boot_phase(f"manager: {tag}")


def build_metadata(args: dict) -> dict:
  from iqpilot.system.version import get_build_metadata
  meta = get_build_metadata()
  op = meta.openpilot
  return {"channel": meta.channel, "version": op.version, "git_commit": op.git_commit, "git_origin": op.git_origin,
          "git_commit_date": op.git_commit_date, "git_normalized_origin": op.git_normalized_origin, "is_dirty": bool(op.is_dirty),
          "release_channel": bool(meta.release_channel), "tested_channel": bool(meta.tested_channel),
          "development_channel": bool(meta.development_channel)}


def registration(args: dict) -> dict:
  from iqpilot.konn3kt.registration import RegistrationRateLimited, register
  try:
    return {"status": "ok", "dongle_id": register(show_spinner=bool(args.get("spinner", True)))}
  except RegistrationRateLimited as e:
    return {"status": "rate_limited", "retry_after": float(e.retry_after)}


def model_init(args: dict) -> bool:
  from iqpilot.common.basedir import BASEDIR
  from iqpilot.common.params import Params
  from iqpilot.common.swaglog import cloudlog
  from iqpilot.system.hardware import PC
  from iqpilot.system.manager.model_identity import model_identity
  params = Params()
  before = model_identity(params)
  initialized = {key: params.get(key) for key in args.get("keys", [])}
  if not PC:
    try:
      from iqpilot.talos.iqmodeld import shipped_models
      shipped_models.heal_at_boot(BASEDIR)
    except Exception:
      cloudlog.exception("shipped model store check failed")
  try:
    from iqpilot.talos.iqmodeld.models.helpers import initialize_active_model
    initialize_active_model(params)
  except Exception:
    cloudlog.exception("failed to seed default model bundle")
  for key, value in initialized.items():
    if value is not None and params.get(key) is None:
      params.put(key, value)
  from iqpilot.common.ui_defaults import cleanup_legacy_ui_params
  cleanup_legacy_ui_params(params)
  boot_phase("models initialized")
  return model_identity(params) != before


def usb(args: dict) -> bool:
  from iqpilot.common.params import Params
  from iqpilot.common.swaglog import cloudlog
  params = Params()
  try:
    from iqpilot.system.hardware import TICI
    if TICI:
      from iqpilot.system.hardware.tici.usb_storage import ensure_ncm_gadget, prepare_emac_usb, suspend_usb_input
      ensure_ncm_gadget()
      if params.get_bool("IQEmacEnabled"):
        prepare_emac_usb()
      elif params.get_bool("IQEgpuEnabled"):
        suspend_usb_input(True)
  except Exception:
    cloudlog.exception("emac usb setup failed")
  boot_phase("usb gadget set")
  return True


def recover_segments(args: dict) -> bool:
  from iqpilot.common.swaglog import cloudlog
  from iqpilot.system.loggerd.config import recover_unclean_segments
  try:
    recover_unclean_segments()
  except Exception:
    cloudlog.exception("recover_unclean_segments failed")
  boot_phase("unclean segments recovered")
  return True


def readahead(args: dict) -> bool:
  from iqpilot.common import boot_readahead
  from iqpilot.common.basedir import BASEDIR
  ui_roots = (os.path.join(BASEDIR, "iqpilot", "talos", "ui"), os.path.join(BASEDIR, "iqpilot", "system", "ui"))
  paths = boot_readahead.module_paths() | boot_readahead.mapped_paths() | boot_readahead.tree_files(ui_roots)
  ok = bool(boot_readahead.write_list(args.get("path", "/data/.iqpilot_boot_readahead"), paths))
  if ok:
    boot_phase("readahead list written")
  return ok


def serial(args: dict) -> str:
  from iqpilot.system.hardware import HARDWARE
  return HARDWARE.get_serial()


def power(args: dict) -> bool:
  from iqpilot.system.hardware import HARDWARE
  action = args.get("action")
  if action == "uninstall":
    HARDWARE.uninstall()
  elif action == "reboot":
    HARDWARE.reboot()
  elif action == "shutdown":
    HARDWARE.shutdown()
  else:
    return False
  return True


def collector(args: dict) -> bool:
  import time
  from iqpilot.system import crashcap
  crashcap.install("manager")
  crashcap.start_collector()
  while True:
    time.sleep(3600)


def native_fallbacks(args: dict) -> bool:
  from iqpilot.common.params import Params
  from iqpilot.common.swaglog import cloudlog
  from iqpilot.system.manager import native_runtime
  try:
    from iqpilot.talos.talosd.alertmanager import set_offroad_alert
    native_runtime.report(Params(), dict(args.get("reasons") or {}), native_runtime.os_versions(), cloudlog, set_offroad_alert)
  except Exception:
    cloudlog.exception("could not report the native process fallbacks")
  return True


def _safe(fn, default):
  try:
    return bool(fn())
  except Exception:
    return default


def probe(args: dict):
  from iqpilot.common.params import Params
  params = Params()
  if args.get("name") != "batch":
    raise ValueError(f"unknown probe {args.get('name')}")
  from iqpilot.cereal import custom
  from iqpilot.common.superuser_claim import verified_superuser
  from iqpilot.talos.iqmodeld.models.helpers import get_active_model_runner
  tinygrad = custom.IQModelManager.Runner.tinygrad
  out = {
    "runner_is_tinygrad_onroad": _safe(lambda: get_active_model_runner(params, False) == tinygrad, True),
    "runner_is_tinygrad_offroad": _safe(lambda: get_active_model_runner(params, True) == tinygrad, True),
    "verified_superuser": _safe(lambda: verified_superuser(params), False),
  }
  try:
    from iqpilot.talos.iqlfgd import paths
    out["lfg_models_ready"] = _safe(paths.models_ready, False)
    out["lfg_source_ready"] = _safe(paths.source_ready, False)
    out["lfg_row_ready"] = _safe(lambda: paths.row_ready(params), False)
  except Exception:
    out.update(lfg_models_ready=False, lfg_source_ready=False, lfg_row_ready=False)
  return out


def alert(args: dict) -> bool:
  from iqpilot.talos.talosd.alertmanager import set_offroad_alert
  set_offroad_alert("Offroad_UnregisteredHardware", bool(args.get("show")),
                    " Registration failed while driving. It is checked again when the car is parked.")
  return True


def power_save_off(args: dict) -> bool:
  from iqpilot.system.hardware import HARDWARE
  HARDWARE.set_power_save(False, amplifier=False)
  return True


JOBS = {"build_metadata": build_metadata, "registration": registration, "model_init": model_init, "usb": usb,
        "recover_segments": recover_segments, "readahead": readahead, "serial": serial,
        "power": power, "collector": collector, "probe": probe, "alert": alert,
        "power_save_off": power_save_off, "native_fallbacks": native_fallbacks}


def run(name: str, args: dict):
  return JOBS[name](args)


def main(argv: list[str]) -> int:
  import json
  import traceback
  try:
    result = run(argv[1], json.loads(argv[2]) if len(argv) > 2 else {})
  except Exception:
    traceback.print_exc()
    return 1
  print(json.dumps(result), flush=True)
  if argv[1] == "model_init" and result is True:
    from iqpilot.system.manager.model_identity import CHANGED_EXIT
    return CHANGED_EXIT
  return 0


if __name__ == "__main__":
  import sys
  sys.exit(main(sys.argv))
