"""
Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms
"""
import importlib
import importlib.util
import os
from dataclasses import fields, is_dataclass
from enum import Enum

from iqdbc.car.can_definitions import CanData

NATIVE_BRANDS = ("volkswagen", "tesla")
SELECT_ENV = "IQDBC_NATIVE_CAR"
LIBRARY_ENV = "IQDBC_BRAND_NATIVE_LIB"
MODULE_NAME = "iqdbc.car._brand_native"
DEVICE_MARKER = "/TICI"
_modules = {}


def native_requested() -> bool:
  return os.environ.get(SELECT_ENV, "") == "1"


def load_extension():
  path = "" if os.path.isfile(DEVICE_MARKER) else os.environ.get(LIBRARY_ENV, "")
  module = _modules.get(path)
  if module is not None:
    return module
  if path:
    spec = importlib.util.spec_from_file_location(MODULE_NAME, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
  else:
    module = importlib.import_module(MODULE_NAME)
  _modules[path] = module
  return module


def _schemas():
  from iqpilot.cereal import custom, log
  return custom, log


def _dataclass_dict(obj):
  if isinstance(obj, Enum):
    return _dataclass_dict(obj.value)
  if is_dataclass(obj):
    return {f.name: _dataclass_dict(getattr(obj, f.name)) for f in fields(obj)}
  if isinstance(obj, (tuple, list)):
    return type(obj)(_dataclass_dict(v) for v in obj)
  return obj


def dataclass_to_capnp(schema, obj):
  return schema.new_message(**_dataclass_dict(obj))


def capnp_to_dataclass(cls, reader):
  out = cls()
  for f in fields(cls):
    default = getattr(out, f.name)
    raw = getattr(reader, f.name)
    if is_dataclass(default):
      setattr(out, f.name, capnp_to_dataclass(type(default), raw))
    elif isinstance(default, list):
      setattr(out, f.name, [capnp_to_dataclass(type(default[0]), item) if default and is_dataclass(default[0]) else item for item in raw])
    elif isinstance(default, Enum):
      setattr(out, f.name, type(default)(str(raw)))
    else:
      setattr(out, f.name, raw)
  return out


class _ParamsAdapter:
  def __init__(self, params):
    self._params = params

  def get_bool(self, key):
    return self._params.get_bool(key)

  def get(self, key, return_default=False):
    return self._params.get(key, return_default=True) if return_default else self._params.get(key)

  def put_bool_nonblocking(self, key, value):
    self._params.put_bool_nonblocking(key, value)

  def put_bool(self, key, value):
    self._params.put_bool(key, value)

  def put_nonblocking(self, key, value):
    self._params.put_nonblocking(key, value.decode() if isinstance(value, bytes) else value)

  def put(self, key, value):
    self._params.put(key, value.decode() if isinstance(value, bytes) else value)


params_factory = None


def _default_params():
  if params_factory is not None:
    return params_factory()
  from iqpilot.common.params import Params
  return Params()


def _open_handle(CP, CP_IQ, params):
  from iqdbc.car.structs import IQCarParams  # noqa: F401
  custom, _ = _schemas()
  module = load_extension()
  car_params = (CP.as_reader() if hasattr(CP, "as_reader") else CP).as_builder().to_bytes()
  iq_car_params = dataclass_to_capnp(custom.IQCarParams, CP_IQ).to_bytes()
  handle = module.open(CP.brand, car_params, iq_car_params, _ParamsAdapter(params if params is not None else _default_params()))
  return module, handle


class NativeBrand:
  def __init__(self, module, handle):
    self._module = module
    self._handle = handle
    self.raw = {}

  def update(self, can_packets):
    from iqdbc.car.structs import IQCarState
    custom, log = _schemas()
    packets = [(int(mono), frames) for mono, frames in can_packets]
    cs_raw, iq_raw, radar_raw, can_valid = self._module.update(self._handle, packets)
    self.raw.update(cs=cs_raw, iq=iq_raw, radar=radar_raw, can_valid=can_valid)
    with log.Event.from_bytes(cs_raw) as event:
      CS = event.carState.as_builder()
    with log.Event.from_bytes(iq_raw) as event:
      CS_IQ = capnp_to_dataclass(IQCarState, event.iqCarState)
    return CS, CS_IQ

  def apply(self, CC, CC_IQ, now_nanos):
    custom, log = _schemas()
    control = log.Event.new_message(valid=True, logMonoTime=0)
    control.init("carControl")
    control.carControl = CC
    iq = log.Event.new_message(valid=True, logMonoTime=0)
    iq.init("iqCarControl")
    iq.iqCarControl = dataclass_to_capnp(custom.IQCarControl, CC_IQ)
    out_raw, sendcan_raw = self._module.apply(self._handle, control.to_bytes(), iq.to_bytes(), int(now_nanos))
    self.raw.update(out=out_raw, sendcan=sendcan_raw)
    with log.Event.from_bytes(out_raw) as event:
      actuators = event.carOutput.actuatorsOutput.as_builder()
    with log.Event.from_bytes(sendcan_raw) as event:
      sends = [CanData(frame.address, bytes(frame.dat), frame.src) for frame in event.sendcan]
    return actuators, sends


class NativeRadar:
  def __init__(self, module, handle):
    self._module = module
    self._handle = handle
    self.raw = {}

  def update(self, can_packets):
    _, log = _schemas()
    packets = [(int(mono), frames) for mono, frames in can_packets]
    _, _, radar_raw, _ = self._module.update(self._handle, packets)
    self.raw["radar"] = radar_raw
    if radar_raw is None:
      return None
    with log.Event.from_bytes(radar_raw) as event:
      return event.radarTracks.as_builder()


def open_native(CP, CP_IQ, params=None):
  if not native_requested() or CP.brand not in NATIVE_BRANDS:
    return None
  module, handle = _open_handle(CP, CP_IQ, params)
  return NativeBrand(module, handle) if handle is not None else None


def open_radar(CP, CP_IQ, params=None):
  if not native_requested() or CP.brand not in NATIVE_BRANDS:
    return None
  module, handle = _open_handle(CP, CP_IQ, params)
  return NativeRadar(module, handle) if handle is not None else None
