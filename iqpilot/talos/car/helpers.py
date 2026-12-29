"""
Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms
"""
from iqpilot.common.params import Params as _Store, UnknownKeyName as _UnknownKey
from iqpilot.common.swaglog import cloudlog as _log

from iqpilot.talos.car import native_can as _native_can


import capnp
from enum import Enum
from typing import Any

from iqpilot.cereal import custom
from iqdbc.car import structs

_FIELDS = '__dataclass_fields__'
LONGITUDINAL_COMFORT_MAX_AGE_NS = 100_000_000


def _convert_longitudinal_comfort(struct) -> structs.IQCarControl.LongitudinalComfort:
  comfort = struct.longitudinalComfort
  return structs.IQCarControl.LongitudinalComfort(
    **{name: getattr(comfort, name) for name in structs.IQCarControl.LongitudinalComfort.__dataclass_fields__}
  )


def invalidate_stale_longitudinal_comfort(control: structs.IQCarControl, now_nanos: int, message_nanos: int, message_valid: bool) -> None:
  if not message_valid or not 0 <= now_nanos - message_nanos <= LONGITUDINAL_COMFORT_MAX_AGE_NS:
    control.longitudinalComfort.valid = False


def is_dataclass(obj):
  return hasattr(obj, _FIELDS)


def _asdictref_inner(obj) -> dict[str, Any] | Any:
  if isinstance(obj, Enum):
    return _asdictref_inner(obj.value)
  elif is_dataclass(obj):
    ret = {}
    for field in getattr(obj, _FIELDS):
      ret[field] = _asdictref_inner(getattr(obj, field))
    return ret
  elif isinstance(obj, (tuple, list)):
    return type(obj)(_asdictref_inner(v) for v in obj)
  elif isinstance(obj, dict):
    return {key: _asdictref_inner(value) for key, value in obj.items()}
  else:
    return obj


def asdictref(obj) -> dict[str, Any]:
  if not is_dataclass(obj):
    raise TypeError("asdictref() should be called on dataclass instances")

  return _asdictref_inner(obj)


_FILL_NAMES: dict[type, tuple[str, ...]] = {}


def _fill_names(cls) -> tuple[str, ...]:
  names = _FILL_NAMES.get(cls)
  if names is None:
    names = _FILL_NAMES[cls] = tuple(getattr(cls, _FIELDS))
  return names


def _fill_builder(builder, obj) -> None:
  for name in _fill_names(type(obj)):
    value = getattr(obj, name)
    if is_dataclass(value):
      _fill_builder(getattr(builder, name), value)
    else:
      setattr(builder, name, value.value if isinstance(value, Enum) else value)


def convert_iq_car_state(struct: structs.IQCarState) -> capnp.lib.capnp._DynamicStructBuilder:
  builder = custom.IQCarState.new_message()
  _fill_builder(builder, struct)
  return builder


def convert_to_capnp(struct: structs.IQCarParams | structs.IQCarState) -> capnp.lib.capnp._DynamicStructBuilder:
  if isinstance(struct, structs.IQCarState):
    return convert_iq_car_state(struct)
  struct_dict = asdictref(struct)

  if isinstance(struct, structs.IQCarParams):
    struct_capnp = custom.IQCarParams.new_message(**struct_dict)
  elif isinstance(struct, structs.IQCarState):
    struct_capnp = custom.IQCarState.new_message(**struct_dict)
  else:
    raise ValueError(f"Unsupported struct type: {type(struct)}")

  return struct_capnp


def _convert_lead(lead) -> structs.LeadData:
  return structs.LeadData(
    dRel=lead.dRel,
    yRel=lead.yRel,
    vRel=lead.vRel,
    aRel=lead.aRel,
    vLead=lead.vLead,
    dPath=lead.dPath,
    vLat=lead.vLat,
    vLeadK=lead.vLeadK,
    aLeadK=lead.aLeadK,
    fcw=lead.fcw,
    status=lead.status,
    aLeadTau=lead.aLeadTau,
    modelProb=lead.modelProb,
    radar=lead.radar,
    radarTrackId=lead.radarTrackId,
  )


def convert_iq_car_control(struct: capnp.lib.capnp._DynamicStructReader) -> structs.IQCarControl:
  return convert_iq_car_control_compact(struct, include_leads=True)


def convert_iq_car_control_compact(struct: capnp.lib.capnp._DynamicStructReader, *, include_leads: bool) -> structs.IQCarControl:
  struct_dataclass = structs.IQCarControl()
  struct_dataclass.longitudinalComfort = _convert_longitudinal_comfort(struct)

  aol = struct.aol
  struct_dataclass.aol = structs.AlwaysOnLateral(
    state=str(aol.state),
    enabled=aol.enabled,
    active=aol.active,
    available=aol.available,
  )

  struct_dataclass.params = [
    structs.IQCarControl.Param(
      key=p.key,
      value=bytes(p.value),
      type=str(p.type),
    ) for p in struct.params
  ]

  if include_leads:
    struct_dataclass.leadOne = _convert_lead(struct.leadOne)
    struct_dataclass.leadTwo = _convert_lead(struct.leadTwo)

  struct_dataclass.angleOffsetDeg = struct.angleOffsetDeg

  struct_dataclass.radarBlendActive = bool(getattr(struct, "radarBlendActive", False))
  struct_dataclass.radarEngageReq = bool(getattr(struct, "radarEngageReq", False))
  struct_dataclass.radarCancelReq = bool(getattr(struct, "radarCancelReq", False))
  struct_dataclass.useRadarAccel = bool(getattr(struct, "useRadarAccel", False))
  struct_dataclass.radarSetSpeedKph = float(getattr(struct, "radarSetSpeedKph", 0.0))
  struct_dataclass.radarGapBars = int(getattr(struct, "radarGapBars", 0))

  return struct_dataclass


_TUNABLES = (
  "IQSubaruCreepAssist",
  "IQSubaruCreepAssistManualBrake",
  "IQTeslaFsdVisualization",
  "IQTeslaTorqueBlend",
  "IQToyotaFactoryLong",
  "ToyotaSnGHack",
)


def initialize_params(store):
  return [{name: store.get(name, return_default=True)} for name in _TUNABLES]


def log_fingerprint(cp) -> None:
  _log.info({"vehicle_identification": cp.carFingerprint, "brand": cp.brand, "matched": cp.carFingerprint != "MOCK"})


def set_speed_limit_controller_availability(cp, cp_iq, store=None) -> bool:
  store = store or _Store()
  brand = cp.brand
  off = (brand == "rivian"
         or (brand == "tesla" and store.get_bool("IsReleaseIqBranch"))
         or (not cp.openpilotLongitudinalControl and cp_iq.pcmCruiseSpeed))
  if off and store.get("IQSpeedAssistMode", return_default=True) != 1:
    store.put("IQSpeedAssistMode", 1)
  return not off


def _cleanup_unsupported_params(cp, cp_iq, store=None) -> None:
  store = store or _Store()
  if not cp.openpilotLongitudinalControl and cp_iq.pcmCruiseSpeed:
    _log.warning("unsupported on this port, clearing LongIncrementsEnabled")
    store.remove("LongIncrementsEnabled")
  set_speed_limit_controller_availability(cp, cp_iq, store)


def _apply_radar_scan_switch(cp, store) -> None:
  if cp.brand != "honda" or cp.radarUnavailable:
    return
  try:
    switch = store.get("IQHondaRadarScan")
  except _UnknownKey:
    return
  if switch in (b"0", "0"):
    _log.warning("IQHondaRadarScan disabled, running without the radar object scan")
    cp.radarUnavailable = True


def _normalize_hyundai_camera_scc(cp, store) -> None:
  if cp.brand != "hyundai":
    return
  from iqdbc.car.hyundai.values import CAMERA_SCC_CAR

  supported = cp.carFingerprint in CAMERA_SCC_CAR
  mode = store.get_int("HyundaiCameraSCC")
  if supported and mode != 2:
    store.put("HyundaiCameraSCC", 2)
  elif not supported and mode != 0:
    store.put("HyundaiCameraSCC", 0)


def apply_iq_car_config(ci, store=None) -> None:
  _native_can.install()
  store = store or _Store()
  _normalize_hyundai_camera_scc(ci.CP, store)
  if ci.CP.brand == "rivian":
    store.put("AolSteeringMode", 2)
  _cleanup_unsupported_params(ci.CP, ci.CP_IQ, store)
  _apply_radar_scan_switch(ci.CP, store)
