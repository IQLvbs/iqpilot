"""
Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms
"""
import threading
from collections.abc import Callable

from iqpilot.common.params import Params
from iqpilot.common.swaglog import cloudlog
from iqpilot.system.hardware import HARDWARE

MANAGER_GRACE_S = 10.0


def request_reboot(params: Params | None = None) -> threading.Timer:
  return _request("DoReboot", HARDWARE.reboot, params)


def staged_slot_awaits_arming(params: Params) -> bool:
  runtime = params.get("UpdaterRuntimeState")
  return isinstance(runtime, dict) and runtime.get("disabled") is False and bool(runtime.get("void_slot_staged")) \
    and runtime.get("void_slot_armed") is False


def request_install(params: Params | None = None) -> threading.Timer | None:
  params = params or Params()
  if staged_slot_awaits_arming(params):
    params.put("UpdaterManualRequest", "install")
    return None
  return request_reboot(params)


def request_shutdown(params: Params | None = None) -> threading.Timer:
  return _request("DoShutdown", HARDWARE.shutdown, params)


def _request(param: str, action: Callable[[], object], params: Params | None) -> threading.Timer:
  params = params or Params()
  params.put_bool(param, True)

  def fallback():
    if not params.get_bool(param):
      return
    cloudlog.error(f"manager did not act on {param} within {MANAGER_GRACE_S:.0f}s, running it from the UI")
    try:
      action()
    except Exception:
      cloudlog.exception(f"{param} fallback failed")

  # the manager kills the UI while it shuts down, so this only fires when the manager loop never got to the flag
  timer = threading.Timer(MANAGER_GRACE_S, fallback)
  timer.daemon = True
  timer.start()
  return timer
