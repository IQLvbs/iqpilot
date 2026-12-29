"""
Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms
"""
import importlib
import json
import os
import struct
import sys

MAGIC = 0x31484943
KIND_BYTES, KIND_BOOL, KIND_TEXT, KIND_REMOVE = 0, 1, 2, 3


class RecordingParams:
  def __init__(self, inner):
    self._inner = inner
    self._overlay = {}
    self.writes = []

  def _record(self, op, key, value, repr_text):
    if isinstance(value, bool):
      kind, raw = KIND_BOOL, b"1" if value else b"0"
    elif isinstance(value, bytes):
      kind, raw = KIND_BYTES, value
    elif isinstance(value, (dict, list)):
      kind, raw = KIND_TEXT, json.dumps(value).encode()
      repr_text = raw.decode()
    else:
      kind, raw = KIND_TEXT, str(value).encode()
    self.writes.append((op, key, kind, raw, repr_text))
    self._overlay[key] = value

  def get(self, key, *args, **kwargs):
    if key in self._overlay:
      value = self._overlay[key]
      return None if value is _REMOVED else value
    return self._inner.get(key, *args, **kwargs)

  def get_bool(self, key, block=False):
    if key in self._overlay:
      value = self._overlay[key]
      return value is not _REMOVED and value in (True, "1", b"1", 1)
    return self._inner.get_bool(key, block)

  def put(self, key, value):
    self._record("put", key, value, repr(value))

  def put_nonblocking(self, key, value):
    self._record("put_nonblocking", key, value, repr(value))

  def put_bool(self, key, value):
    self._record("put_bool", key, bool(value), repr(bool(value)))

  def put_bool_nonblocking(self, key, value):
    self._record("put_bool_nonblocking", key, bool(value), repr(bool(value)))

  def remove(self, key):
    self.writes.append(("remove", key, KIND_REMOVE, b"", ""))
    self._overlay[key] = _REMOVED

  def __getattr__(self, name):
    return getattr(self._inner, name)


_REMOVED = object()


def _blob(data):
  return struct.pack("<I", len(data)) + data


def encode_handoff(brand, cp, cp_iq, cp_event, iq_event, initial_output, flags, cruise_car, cruise_config, writes):
  out = struct.pack("<I", MAGIC)
  for part in (brand.encode(), cp, cp_iq, cp_event, iq_event, initial_output):
    out += _blob(part)
  out += struct.pack("<B", flags)
  out += struct.pack("<5i", *cruise_car) + struct.pack("<6i", *cruise_config)
  out += struct.pack("<I", len(writes))
  for op, key, kind, raw, repr_text in writes:
    out += _blob(op.encode()) + _blob(key.encode()) + struct.pack("<B", kind) + _blob(raw) + _blob(repr_text.encode())
  return out


def decode_handoff(data):
  pos = 0

  def take(n):
    nonlocal pos
    chunk = data[pos:pos + n]
    pos += n
    return chunk

  def blob():
    return take(struct.unpack("<I", take(4))[0])

  assert struct.unpack("<I", take(4))[0] == MAGIC
  brand, cp, cp_iq, cp_event, iq_event, initial = (blob() for _ in range(6))
  flags = take(1)[0]
  cruise_car = list(struct.unpack("<5i", take(20)))
  cruise_config = list(struct.unpack("<6i", take(24)))
  writes = []
  for _ in range(struct.unpack("<I", take(4))[0]):
    op, key = blob().decode(), blob().decode()
    kind = take(1)[0]
    raw, repr_text = blob(), blob().decode()
    writes.append((op, key, kind, raw, repr_text))
  return dict(brand=brand.decode(), cp=cp, cp_iq=cp_iq, cp_event=cp_event, iq_event=iq_event, initial=initial, flags=flags,
              cruise_car=cruise_car, cruise_config=cruise_config, writes=writes)


def pack_flags(handle):
  return (int(handle.CP.passive) | int(handle.controller_available) << 1 | int(handle.stock_autosteer_standby) << 2 |
          int(handle.is_metric) << 3 | int(handle.joystick_debug_mode) << 4 | int(handle.experimental_mode) << 5)


def build_handoff(handle, recorder):
  from iqpilot.talos.car.step_bridge import StepBridge
  bridge = StepBridge(handle)
  return encode_handoff(handle.CP.brand, handle.cp_bytes, handle.cp_iq_bytes, bridge.car_params_event(), bridge.iq_car_params_event(),
                        bridge.initial_output(), pack_flags(handle), bridge.cruise_car(), bridge.cruise_config(), recorder.writes)


def main(argv):
  run_factory(argv[1], int(argv[2]))


def run_factory(factory, fd):
  module_name, attr = factory.split(":")
  handle, recorder = getattr(importlib.import_module(module_name), attr)(lambda data: None)
  data = build_handoff(handle, recorder)
  side = os.environ.get("CARD_HELPER_SIDE")
  if side and hasattr(handle, "side_dump"):
    with open(side, "w") as out:
      json.dump(handle.side_dump(), out)
  with os.fdopen(fd, "wb") as pipe:
    pipe.write(data)


if __name__ == "__main__":
  main(sys.argv)
