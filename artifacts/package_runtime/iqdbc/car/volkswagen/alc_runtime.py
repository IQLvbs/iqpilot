"""
Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms
"""
import json
import os

from iqdbc.car.carlog import carlog

ALC_BUNDLE = "iqpilot_alc_private"
ALC_MODULE = "iqpilot_private.konn3kt.iqlvbs.alc"
ALC_UNAVAILABLE_PARAM = "AngleLateralControlUnavailable"
ALC_FEATURE_DIRECT_RELEASE = 1
ALC_FEATURE_DIRECT_PLA = 2
ALC_TOGGLE = "AngleLateralControl"
ALC_TOGGLE_LATCH = "VwAlcToggle"
ALC_REPORT_DIR = "/data/iqpilot_private"
# measured: stock cruise engages at most 22 card frames after a button edge, plus 3 frames card to talosd and back
TURN_ON_PRESS_FRAMES = 30
# talosd re-engages AOL by itself within 3 frames of a cruise fault ending
TURN_ON_FAULT_QUIET_FRAMES = 10


class DriverTurnOn:
  def __init__(self):
    self.engaged = False
    self.credit = False
    self.pending = False
    self.since_edge = 0
    self.since_fault = TURN_ON_FAULT_QUIET_FRAMES
    self.latched = False
    self.cancel_held = False

  def latch(self, latched: bool) -> None:
    if latched and not self.latched:
      self.credit = self.pending = False
    self.latched = latched

  def update(self, engaged: bool | None, faulted: bool, presses: list, consumed: bool, cancels: list = ()) -> bool:
    now = self.engaged if engaged is None else engaged
    self.since_fault = 0 if faulted else min(self.since_fault + 1, TURN_ON_FAULT_QUIET_FRAMES)
    self.since_edge += 1
    self.credit = self.credit and self.since_edge <= TURN_ON_PRESS_FRAMES
    for pressed in presses:
      if pressed:
        self.credit = not now
        self.since_edge = 0
      elif self.credit:
        self.since_edge = 0
    for pressed in cancels:
      self.cancel_held = pressed
    if self.cancel_held:
      self.credit = self.pending = False
    self.credit = self.credit and self.since_fault >= TURN_ON_FAULT_QUIET_FRAMES
    self.pending = (self.pending or (self.credit and now and not self.engaged)) and self.since_fault > 0
    self.credit = self.credit and not now
    self.engaged = now
    pending = self.pending
    self.pending = pending and not consumed
    return pending


def alc_has_direct_release(module) -> bool:
  # a module without this releases its latch by itself, whatever the host sends
  features = getattr(module, "IQLVBS_ALC_FEATURES", 0)
  return isinstance(features, int) and bool(features & ALC_FEATURE_DIRECT_RELEASE)


def alc_has_direct_pla(module) -> bool:
  features = getattr(module, "IQLVBS_ALC_FEATURES", 0)
  return alc_has_direct_release(module) and bool(features & ALC_FEATURE_DIRECT_PLA)


def angle_toggle(params) -> bool:
  latched = params.get(ALC_TOGGLE_LATCH)
  return latched == "1" if latched else params.get_bool(ALC_TOGGLE)


def latch_angle_toggle(params) -> bool:
  if params.get(ALC_TOGGLE_LATCH):
    return False
  params.put(ALC_TOGGLE_LATCH, "1" if params.get_bool(ALC_TOGGLE) else "0")
  return True


class LatchedToggle:
  def __init__(self, params):
    self.params = params

  def get_bool(self, key, *args, **kwargs):
    return angle_toggle(self.params) if key == ALC_TOGGLE else self.params.get_bool(key, *args, **kwargs)

  def __getattr__(self, name):
    return getattr(self.params, name)


def report_direct_alc(CP, module) -> None:
  available, vin = alc_has_direct_pla(module), str(CP.carVin)
  try:
    os.makedirs(ALC_REPORT_DIR, exist_ok=True)
    path = os.path.join(ALC_REPORT_DIR, "vw_alc_available")
    with open(path, "w") as stream:
      stream.write("1" if available else "0")
    if vin.strip("0") and vin.isalnum():
      with open(path + ".json.tmp", "w") as stream:
        json.dump({"fingerprint": str(CP.carFingerprint), "vin": vin, "available": available}, stream)
      os.replace(path + ".json.tmp", path + ".json")
  except OSError:
    carlog.error("could not record whether this car can steer by angle")


def load_alc_module():
  try:
    from iqpilot.system.proprietary_runtime._verified_import import import_verified_module
    module = import_verified_module("iqpilot_alc_private", "iqpilot_private.konn3kt.iqlvbs.alc")
  except Exception:
    carlog.exception("ALC bundle failed to load, angle lateral control is off")
    return None
  if module is None:
    carlog.error("ALC bundle import returned nothing, angle lateral control is off")
  return module


def report_alc_unavailable(params, module) -> bool:
  if module is not None or not params.get_bool("AngleLateralControl"):
    return False
  carlog.error("AngleLateralControl is on but the ALC bundle is not loaded, driving without angle lateral control")
  params.put_bool(ALC_UNAVAILABLE_PARAM, True)
  return True
