"""
Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms
"""
import builtins
import datetime
import json
import operator
import os
import struct
from enum import IntEnum, IntFlag

from iqpilot.common.params_decode import decode, report_unreadable, unreadable_value
from iqpilot.common.themis import _themis


class ParamKeyFlag(IntFlag):
  PERSISTENT = 0x02
  CLEAR_ON_MANAGER_START = 0x04
  CLEAR_ON_ONROAD_TRANSITION = 0x08
  CLEAR_ON_OFFROAD_TRANSITION = 0x10
  DONT_LOG = 0x20
  DEVELOPMENT_ONLY = 0x40
  CLEAR_ON_IGNITION_ON = 0x80
  GROUP_READABLE = 0x100
  ALL = 0xFFFFFFFF


class ParamKeyType(IntEnum):
  STRING = 0
  BOOL = 1
  INT = 2
  FLOAT = 3
  TIME = 4
  JSON = 5
  BYTES = 6


STRING, BOOL, INT, FLOAT, TIME, JSON, BYTES = (ParamKeyType.STRING, ParamKeyType.BOOL, ParamKeyType.INT, ParamKeyType.FLOAT,
                                              ParamKeyType.TIME, ParamKeyType.JSON, ParamKeyType.BYTES)

PYTHON_2_CPP = {
  (str, STRING): lambda v: v,
  (builtins.bool, BOOL): lambda v: "1" if v else "0",
  (int, INT): str,
  (float, FLOAT): str,
  (datetime.datetime, TIME): lambda v: v.isoformat(),
  (dict, JSON): json.dumps,
  (list, JSON): json.dumps,
  (bytes, BYTES): lambda v: v,
  (int, STRING): str,
  (float, STRING): str,
  (int, FLOAT): str,
  (str, INT): lambda v: str(int(v)),
  (str, FLOAT): lambda v: str(float(v)),
}
CPP_2_PYTHON = {
  STRING: lambda v: v.decode("utf-8"),
  BOOL: lambda v: v == b"1",
  INT: int,
  FLOAT: float,
  TIME: lambda v: datetime.datetime.fromisoformat(v.decode("utf-8")),
  JSON: json.loads,
  BYTES: lambda v: v,
}

INT_MIN, INT_MAX = -(1 << 31), (1 << 31) - 1


def ensure_bytes(v):
  return v.encode() if isinstance(v, str) else v


def c_int(value) -> int:
  if isinstance(value, float):
    value = int(value)
  else:
    try:
      value = operator.index(value)
    except TypeError:
      raise TypeError("an integer is required") from None
  if not INT_MIN <= value <= INT_MAX:
    raise OverflowError("value too large to convert to int")
  return value


def c_float(value) -> float:
  if isinstance(value, (str, bytes)) or not hasattr(type(value), "__float__") and not hasattr(type(value), "__index__"):
    raise TypeError(f"must be real number, not {type(value).__name__}")
  return struct.unpack("f", struct.pack("f", float(value)))[0]


def c_float_str(value: float) -> str:
  return f"{c_float(value):.6f}"


class UnknownKeyName(Exception):
  pass


def _warn(message):
  from iqpilot.common.swaglog import cloudlog
  cloudlog.warning(message)


def _read_scalar(kind, raw, key):
  if kind == ParamKeyType.INT:
    whole, point, fraction = raw.partition(b".")
    if point and fraction.strip().isdigit():
      raw = whole
  value = decode(kind, raw, key)
  return struct.unpack("<f", struct.pack("<f", value))[0] if kind == ParamKeyType.FLOAT else value


class Params:
  __slots__ = ("_s", "d")

  def __init__(self, d=""):
    self._s = _themis.Store(d)
    self.d = d

  def __reduce__(self):
    return (type(self), (self.d,))

  def _key(self, key):
    info = _themis.key(key)
    if info is None:
      raise UnknownKeyName(ensure_bytes(key))
    return info

  def clear_all(self, tx_flag=ParamKeyFlag.ALL):
    self._s.clear_all(int(tx_flag))

  def check_key(self, key):
    key = ensure_bytes(key)
    if _themis.key(key) is None:
      raise UnknownKeyName(key)
    return key

  def python2cpp(self, proposed_type, expected_type, value, key):
    cast = PYTHON_2_CPP.get((proposed_type, expected_type))
    if cast:
      return cast(value)
    expected_type = ParamKeyType(expected_type)
    raise TypeError(f"Type mismatch while writing param {key}: {proposed_type=} {expected_type=} {value=}")

  def validate_value(self, key, value):
    t = self._key(key)[1]
    if t == BOOL:
      return type(value) is builtins.bool
    if t == INT:
      if type(value) is not int:
        return False
    elif t == FLOAT:
      if type(value) not in (int, float):
        return False
    else:
      return False
    try:
      return _themis.value_in_range(key, float(value))
    except OverflowError:
      return False

  def _cpp2python(self, t, value, default, key, strict=False):
    if value is None:
      return None
    try:
      if strict and t == BOOL and value not in (b"0", b"1"):
        raise ValueError(f"Invalid boolean parameter: {key}")
      parsed = decode(t, value, key)
      if strict and t in (BOOL, INT, FLOAT) and not self.validate_value(key, parsed):
        raise ValueError(f"Invalid parameter value: {key}")
      return parsed
    except (KeyError, TypeError, ValueError):
      if strict:
        raise
      report_unreadable(_warn, key, value)
      return self._cpp2python(t, default, None, key)

  def get(self, key, block=False, return_default=False, encoding=None, strict=False):
    _, t, default, _, _, _, _ = self._key(key)
    val = self._s.get(key, bool(block))
    default_val = default if return_default else None
    default = unreadable_value(key, val, default)
    if val == b"" and not block and not strict and t not in (ParamKeyType.STRING, ParamKeyType.BYTES) and os.path.lexists(self.get_param_path(key)):
      report_unreadable(_warn, key, val)
      return self._cpp2python(t, default, None, key)
    if val == b"":
      if block:
        raise KeyboardInterrupt
      if strict:
        try:
          os.lstat(self.get_param_path(key))
        except FileNotFoundError:
          pass
        else:
          raise ValueError(f"Empty or unreadable parameter: {key}")
      return self._cpp2python(t, default_val, None, key, strict)
    return self._cpp2python(t, val, default, key, strict)

  def _scalar(self, key, kind, block, zero):
    self.check_key(key)
    _, t, default, default_on_read, _, _, _ = self._key(key)
    raw = self._s.get(key, bool(block))
    if raw == b"" and kind == ParamKeyType.BOOL and t != ParamKeyType.BOOL:
      return default_on_read and not block and default is not None and ensure_bytes(default) == b"1"
    if raw == b"" and (block or not os.path.lexists(self.get_param_path(key))):
      if block or not default_on_read or default is None:
        return zero
      raw = ensure_bytes(default)
    if kind == ParamKeyType.BOOL and t != ParamKeyType.BOOL:
      return raw == b"1"
    try:
      return _read_scalar(kind, raw, key)
    except (ValueError, OverflowError):
      report_unreadable(_warn, key, raw)
    try:
      default = unreadable_value(key, raw, default)
      return zero if default is None else _read_scalar(kind, ensure_bytes(default), key)
    except (ValueError, OverflowError):
      return zero

  def get_bool(self, key, block=False):
    return self._scalar(key, ParamKeyType.BOOL, block, False)

  def get_int(self, key, block=False):
    return self._scalar(key, ParamKeyType.INT, block, 0)

  def get_float(self, key, block=False):
    return self._scalar(key, ParamKeyType.FLOAT, block, 0.0)

  def _put_cast(self, key, dat):
    t = self._key(key)[1]
    return ensure_bytes(self.python2cpp(type(dat), t, dat, key))

  def _write(self, key, value):
    result, err = self._s.put(key, value)
    if result != 0:
      raise OSError(err, "Could not write parameter", key)

  def put(self, key, dat):
    self.check_key(key)
    self._write(key, self._put_cast(key, dat))

  def put_bool(self, key, val):
    self.check_key(key)
    self._write(key, b"1" if val else b"0")

  def put_int(self, key, val):
    self.check_key(key)
    self._write(key, str(c_int(val)).encode())

  def put_float(self, key, val):
    self.check_key(key)
    self._write(key, c_float_str(val).encode())

  def put_nonblocking(self, key, dat):
    self.check_key(key)
    self._s.put_nonblocking(key, self._put_cast(key, dat))

  def put_bool_nonblocking(self, key, val):
    self.check_key(key)
    self._s.put_nonblocking(key, b"1" if val else b"0")

  def put_int_nonblocking(self, key, val):
    self.check_key(key)
    self._s.put_nonblocking(key, str(c_int(val)).encode())

  def put_float_nonblocking(self, key, val):
    self.check_key(key)
    self._s.put_nonblocking(key, c_float_str(val).encode())

  def remove(self, key):
    self.check_key(key)
    self._s.remove(key)

  def get_param_path(self, key=""):
    return self._s.path(ensure_bytes(key))

  def get_type(self, key):
    return ParamKeyType(self._key(key)[1])

  def get_flags(self, key):
    return ParamKeyFlag(self._key(key)[0])

  def all_keys(self):
    return _themis.all_keys()

  def get_default_value(self, key):
    _, t, default, _, _, _, _ = self._key(key)
    return self._cpp2python(t, default, None, key) if default is not None else None

  def uses_default_on_read(self, key):
    return self._key(key)[3]

  def migrate_setting_defaults(self):
    self._s.migrate()

  def reset_setting(self, key):
    self.check_key(key)
    self._s.reset(key)

  def cpp2python(self, key, value):
    t = self._key(key)[1]
    return self._cpp2python(t, value, None, key)
