import os as _os

try:
  if _os.environ.get("IQ_THEMIS") != "1":
    raise ImportError
  from iqpilot.common.themis.params import Params, ParamKeyFlag, ParamKeyType, UnknownKeyName
except ImportError:
  try:
    from iqpilot.common.params_pyx import Params, ParamKeyFlag, ParamKeyType, UnknownKeyName
  except ImportError:
    Params = None
if Params is None:
  import datetime
  import os
  import threading
  from enum import IntEnum, IntFlag

  class UnknownKeyName(Exception):
    pass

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

  def _registered_keys() -> frozenset[str] | None:
    import re
    try:
      with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "params_keys.h")) as f:
        return frozenset(re.findall(r'^\s*\{"([^"]+)", \{', f.read(), re.M))
    except OSError:
      return None

  _KEYS = _registered_keys()

  _FLAGS = {}

  def _registered_types() -> dict:
    import re
    try:
      with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "params_keys.h")) as f:
        text = f.read()
    except OSError:
      return {}
    out = {}
    for name, body in re.findall(r'^\s*\{"([^"]+)", \{(.*)\}\},?\s*$', text, re.M):
      match = re.search(r'\b(STRING|BOOL|INT|FLOAT|TIME|JSON|BYTES)\b(?:\s*,\s*"((?:[^"\\]|\\.)*)"(\s*,\s*true\b)?)?', body)
      if match:
        default = match.group(2)
        if default is not None:
          default = default.replace('\\"', '"').replace("\\\\", "\\")
        out[name] = (ParamKeyType[match.group(1)], default, bool(match.group(3)))
        flags = 0
        for token in body[:match.start()].replace(",", "|").split("|"):
          token = token.strip()
          if token in ParamKeyFlag.__members__:
            flags |= int(ParamKeyFlag[token])
        _FLAGS[name] = flags
    return out

  _TYPES = _registered_types()

  def _decode_typed(kind, raw: bytes):
    import json
    if kind == ParamKeyType.STRING:
      return raw.decode("utf-8")
    if kind == ParamKeyType.BOOL:
      return raw == b"1"
    if kind == ParamKeyType.INT:
      return int(raw)
    if kind == ParamKeyType.FLOAT:
      return float(raw)
    if kind == ParamKeyType.TIME:
      return datetime.datetime.fromisoformat(raw.decode("utf-8"))
    if kind == ParamKeyType.JSON:
      return json.loads(raw)
    return raw

  def _encode_typed(kind, value):
    import json
    if kind == ParamKeyType.BOOL and isinstance(value, bool):
      return b"1" if value else b"0"
    if kind == ParamKeyType.JSON and isinstance(value, (dict, list)):
      return json.dumps(value).encode("utf-8")
    if kind == ParamKeyType.INT and isinstance(value, str):
      return str(int(value)).encode("utf-8")
    if kind == ParamKeyType.FLOAT and isinstance(value, str):
      return str(float(value)).encode("utf-8")
    return None

  class Params:
    def __init__(self, path: str = ""):
      if path:
        root = path
      else:
        from iqpilot.system.hardware.hw import Paths
        root = Paths.params()
      self._d = os.path.join(root, os.environ.get("OPENPILOT_PREFIX", "d"))
      self._lock = threading.Lock()

    def _p(self, key):
      if isinstance(key, bytes):
        key = key.decode()
      if _KEYS is not None and key not in _KEYS:
        raise UnknownKeyName(key)
      return os.path.join(self._d, key)

    def check_key(self, key):
      return _KEYS is None or (key.decode() if isinstance(key, bytes) else key) in _KEYS

    def get(self, key, block: bool = False, return_default: bool = False, encoding=None):
      name = key.decode() if isinstance(key, bytes) else key
      typed = _TYPES.get(name)
      try:
        with open(self._p(key), "rb") as f:
          dat = f.read()
      except (FileNotFoundError, NotADirectoryError, IsADirectoryError):
        dat = b""
        if typed is None:
          return None
      if typed is not None and encoding is None:
        kind, default, _ = typed
        if dat == b"":
          dat = default.encode("utf-8") if return_default and default is not None else b""
          if dat == b"":
            return None
        try:
          return _decode_typed(kind, dat)
        except (TypeError, ValueError):
          return None if default is None else _decode_typed(kind, default.encode("utf-8"))
      if encoding is not None:
        return dat.decode(encoding)
      try:
        return dat.decode("utf-8")
      except UnicodeDecodeError:
        return dat

    def _raw_with_default(self, key, block):
      try:
        with open(self._p(key), "rb") as f:
          raw = f.read()
      except (FileNotFoundError, NotADirectoryError, IsADirectoryError):
        raw = b""
      typed = _TYPES.get(key.decode() if isinstance(key, bytes) else key)
      if raw == b"" and not block and typed is not None and typed[2] and typed[1] is not None:
        return typed[1].encode("utf-8")
      return raw

    def get_bool(self, key, block: bool = False) -> bool:
      return self._raw_with_default(key, block) == b"1"

    def get_int(self, key, block: bool = False) -> int:
      raw = self._raw_with_default(key, block)
      return int(raw) if raw else 0

    def get_float(self, key, block: bool = False) -> float:
      raw = self._raw_with_default(key, block)
      return float(raw) if raw else 0.0

    def put(self, key, dat):
      name = key.decode() if isinstance(key, bytes) else key
      typed = _TYPES.get(name)
      encoded = _encode_typed(typed[0], dat) if typed is not None else None
      if encoded is not None:
        dat = encoded
      if isinstance(dat, datetime.datetime):
        dat = dat.isoformat()
      if isinstance(dat, (int, float)):
        dat = str(dat)
      if isinstance(dat, str):
        dat = dat.encode("utf-8")
      with self._lock:
        os.makedirs(self._d, exist_ok=True)
        p = self._p(key)
        tmp = f"{p}.{os.getpid()}.{threading.get_ident()}.tmp"
        with open(tmp, "wb") as f:
          f.write(dat)
          f.flush()
          os.fsync(f.fileno())
        os.rename(tmp, p)

    def put_bool(self, key, val: bool):
      self.put(key, b"1" if val else b"0")

    def put_int(self, key, val: int):
      self.put(key, str(val))

    def put_float(self, key, val: float):
      self.put(key, str(val))

    def put_nonblocking(self, key, dat):
      self.put(key, dat)

    def put_bool_nonblocking(self, key, val: bool):
      self.put_bool(key, val)

    def put_int_nonblocking(self, key, val: int):
      self.put_int(key, val)

    def put_float_nonblocking(self, key, val: float):
      self.put_float(key, val)

    def remove(self, key):
      try:
        os.remove(self._p(key))
      except FileNotFoundError:
        pass

    def clear_all(self, tx_type=ParamKeyFlag.ALL):
      for name, flags in _FLAGS.items():
        if flags & int(tx_type):
          self.remove(name)

    def get_param_path(self, key: str = "") -> str:
      return self._p(key) if key else self._d

    def all_keys(self):
      try:
        return [k.encode() for k in os.listdir(self._d)]
      except FileNotFoundError:
        return []

assert Params
assert ParamKeyFlag
assert ParamKeyType
assert UnknownKeyName

if __name__ == "__main__":
  import sys

  params = Params()
  key = sys.argv[1]
  assert params.check_key(key), f"unknown param: {key}"

  if len(sys.argv) == 3:
    val = sys.argv[2]
    print(f"SET: {key} = {val}")
    params.put(key, val)
  elif len(sys.argv) == 2:
    print(f"GET: {key} = {params.get(key)}")
