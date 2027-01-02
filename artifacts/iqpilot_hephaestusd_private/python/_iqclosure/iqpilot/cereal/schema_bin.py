# Copyright (c) 2026 IQ.Lvbs. All rights reserved. https://iqlvbs.com/terms
import importlib.util
import os
import types
import zlib

import capnp
from capnp.lib import capnp as _capnp

SCHEMA_BIN = os.path.join(os.path.dirname(os.path.abspath(__file__)), "schema.bin")
_LOADERS: list = []


def package_dir(name: str) -> str | None:
  spec = importlib.util.find_spec(name)
  for location in (spec.submodule_search_locations or []) if spec else []:
    if os.path.isfile(os.path.join(location, "car", "car.capnp")):
      return location
  return None


def source_files(cereal_path: str, car_path: str) -> list[str]:
  return [
    os.path.join(car_path, "car.capnp"),
    os.path.join(car_path, "include", "c++.capnp"),
    os.path.join(cereal_path, "log.capnp"),
    os.path.join(cereal_path, "legacy.capnp"),
    os.path.join(cereal_path, "custom.capnp"),
    os.path.join(cereal_path, "include", "c++.capnp"),
  ]


def source_key(cereal_path: str, car_path: str) -> bytes:
  key = b""
  for path in source_files(cereal_path, car_path):
    with open(path, "rb") as f:
      data = f.read()
    key += len(data).to_bytes(8, "little") + zlib.crc32(data).to_bytes(4, "little") + zlib.adler32(data).to_bytes(4, "little")
  return key


KEY_SIZE = 16 * 6


class _Nested:
  def __getattr__(self, name):
    nested = self.__dict__.get("_iq_nested")
    if nested is None or name not in nested:
      raise AttributeError(name)
    value = _build(self.__dict__["_iq_loader"], name, nested[name])
    setattr(self, name, value)
    return value


class _LazyModule(_Nested, types.ModuleType):
  pass


class _LazyStructModule(_Nested, _capnp._StructModule):
  pass


def _attach(module, loader, schema, proto) -> None:
  module._nodeSchema = schema
  module._nodeProto = proto
  module._iq_loader = loader
  module._iq_nested = {n.name: n.id for n in proto.nestedNodes}


def _build(loader, name: str, node_id: int):
  schema = loader.get(node_id)
  proto = schema.get_proto()
  if proto.isConst:
    return schema.as_const_value()
  if proto.isStruct:
    module = _LazyStructModule(schema.as_struct(), name)

    class Reader(_capnp._DynamicStructReader, metaclass=_capnp._StructABCMeta):
      __slots__ = []
      _schema = module.schema

      def __new__(cls):
        raise TypeError('This is an abstract base class')

    class Builder(_capnp._DynamicStructBuilder, metaclass=_capnp._StructABCMeta):
      __slots__ = []
      _schema = module.schema

      def __new__(cls):
        raise TypeError('This is an abstract base class')

    module.Reader = Reader
    module.Builder = Builder
    _attach(module, loader, schema, proto)
    return module
  if proto.isEnum or proto.isInterface:
    if proto.isEnum:
      module = _capnp._EnumModule(schema.as_enum(), name)
    else:
      module = _capnp._InterfaceModule(schema.as_interface(), name)
    module._nodeSchema = schema
    module._nodeProto = proto
    for n in proto.nestedNodes:
      setattr(module, n.name, _build(loader, n.name, n.id))
    return module
  module = _LazyModule(name)
  _attach(module, loader, schema, proto)
  return module


_FILES: dict = {}


def _module_by_id(node_id: int):
  parser = _capnp._global_schema_parser
  if parser is not None and node_id in parser.modules_by_id:
    return parser.modules_by_id[node_id]
  for loader in _LOADERS:
    try:
      display = loader.get(node_id).get_proto().displayName
    except Exception:
      continue
    file_name, _, path = display.partition(":")
    module = _FILES[file_name]
    for part in path.split(".") if path else []:
      module = getattr(module, part)
    return module
  raise KeyError(node_id)


def _struct_reducer(schema_id, data):
  with _module_by_id(schema_id).from_bytes(data) as msg:
    return msg


_struct_reducer.__module__ = _capnp.__name__


_LOADED: dict = {}


def load_schemas(cereal_path: str, car_path: str):
  key = (os.path.realpath(cereal_path), os.path.realpath(car_path))
  if key not in _LOADED:
    prebuilt = load_prebuilt(cereal_path, car_path)
    if prebuilt is None:
      prebuilt = (capnp.load(os.path.join(car_path, "car.capnp"), imports=[car_path]),
                  capnp.load(os.path.join(cereal_path, "log.capnp"), imports=[car_path]),
                  capnp.load(os.path.join(cereal_path, "custom.capnp"), imports=[car_path]))
    _LOADED[key] = prebuilt
  return _LOADED[key]


def load_prebuilt(cereal_path: str, car_path: str):
  try:
    with open(SCHEMA_BIN, "rb") as f:
      data = f.read()
    if data[:KEY_SIZE] != source_key(cereal_path, car_path):
      return None
  except OSError:
    return None

  include_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "include")
  try:
    schema_capnp = capnp.SchemaParser().load(os.path.join(include_dir, "capnp", "schema.capnp"), imports=[include_dir])
    loader = capnp.SchemaLoader()
  except (OSError, AttributeError):
    return None
  with schema_capnp.CodeGeneratorRequest.from_bytes(data[KEY_SIZE:]) as request:
    for node in request.nodes:
      loader.load_dynamic(node)
    requested = [(rf.filename, rf.id) for rf in request.requestedFiles]

  paths = {"car.capnp": car_path, "log.capnp": cereal_path, "custom.capnp": cereal_path}
  files = {}
  for filename, file_id in requested:
    module = _LazyModule(filename)
    schema = loader.get(file_id)
    _attach(module, loader, schema, schema.get_proto())
    module.schema = schema
    module.__file__ = os.path.join(paths[filename], filename)
    module.__path__ = [paths[filename]]
    files[filename] = module

  _LOADERS.append(loader)
  _FILES.update(files)
  _capnp._struct_reducer = _struct_reducer
  return files["car.capnp"], files["log.capnp"], files["custom.capnp"]
