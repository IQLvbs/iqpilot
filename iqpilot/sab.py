"""
Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms
"""
from iqpilot.common.params import Params
from iqdbc.car import structs
from iqdbc.safety import ALTERNATIVE_EXPERIENCE
from iqdbc.car.hyundai.values import HyundaiFlags, HyundaiFlagsIQ, HyundaiSafetyFlagsIQ

class DriverInterventionMode:
  CONTINUE = 0
  SUSPEND = 1
  CANCEL = 2

_FORCED_BRAKE_CANCEL = frozenset({"rivian"})
BRANDS_WITHOUT_MAIN_CRUISE_TOGGLE = ("rivian", "tesla")
_HYUNDAI_MAIN_CRUISE_FLAG_BRANDS = frozenset({"hyundai"})
SAFETY_MAIN_FROM_CRUISE_AVAILABLE_BRANDS = frozenset({"tesla"})

_EXPERIENCE_BY_BRAKE_MODE = {
  DriverInterventionMode.CANCEL: ALTERNATIVE_EXPERIENCE.AOL_DISENGAGE_LATERAL_ON_BRAKE,
  DriverInterventionMode.SUSPEND: ALTERNATIVE_EXPERIENCE.AOL_PAUSE_LATERAL_ON_BRAKE,
}


def uses_forced_brake_cancel(CP: structs.CarParams, CP_IQ: structs.IQCarParams):
  del CP_IQ
  return CP.brand in _FORCED_BRAKE_CANCEL


def read_aol_enabled_pref(params: Params):
  return params.get_bool("AolEnabled")


def read_main_cruise_pref(params: Params):
  return params.get_bool("AolMainCruiseAllowed")


def read_joint_engagement_pref(params: Params):
  return params.get_bool("AolUnifiedEngagementMode")


def read_lateral_override_pause_pref(params: Params):
  return params.get_bool("AolPauseOnSteeringOverride")


def resolve_brake_intervention_mode(CP: structs.CarParams, CP_IQ: structs.IQCarParams, params: Params):
  if uses_forced_brake_cancel(CP, CP_IQ):
    return DriverInterventionMode.CANCEL
  return params.get("AolSteeringMode", return_default=True)


def apply_aol_experience_flags(CP: structs.CarParams, CP_IQ: structs.IQCarParams, params: Params):
  if not read_aol_enabled_pref(params):
    return
  CP.alternativeExperience |= ALTERNATIVE_EXPERIENCE.ENABLE_AOL
  mode = resolve_brake_intervention_mode(CP, CP_IQ, params)
  CP.alternativeExperience |= _EXPERIENCE_BY_BRAKE_MODE.get(mode, 0)


def apply_aol_brand_overrides(CP: structs.CarParams, CP_IQ: structs.IQCarParams, params: Params):
  if CP.brand in _HYUNDAI_MAIN_CRUISE_FLAG_BRANDS:
    CP_IQ.flags |= HyundaiFlagsIQ.MAIN_BTN_LONG_TOGGLE.value
    CP_IQ.iqSafetyFlags |= HyundaiSafetyFlagsIQ.MAIN_BTN_LONG_TOGGLE

  if uses_forced_brake_cancel(CP, CP_IQ):
    params.put("AolSteeringMode", DriverInterventionMode.CANCEL)
    params.put_bool("AolUnifiedEngagementMode", True)

  if CP.brand in BRANDS_WITHOUT_MAIN_CRUISE_TOGGLE:
    params.remove("AolMainCruiseAllowed")
