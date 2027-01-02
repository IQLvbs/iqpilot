# Copyright (c) 2026 IQ.Lvbs. All rights reserved. https://iqlvbs.com/terms
from __future__ import annotations

import os
import threading

FRAME_PATH = "/data/.iqpilot_boot_frame"
RECORD_ENV = "IQ_BOOT_FRAME_RECORD"
BUILD_ENV = "IQ_BOOT_FRAME_BUILD"
MAGIC = b"IQBOOTFRAME 1\n"
FNV_OFFSET = 0xcbf29ce484222325
FNV_PRIME = 0x100000001b3
MASK = (1 << 64) - 1


def fnv64(data: bytes) -> int:
  h = FNV_OFFSET
  for b in data:
    h = ((h ^ b) * FNV_PRIME) & MASK
  return h


def file_hash(path: str) -> int | None:
  try:
    with open(path, "rb") as f:
      return fnv64(f.read())
  except OSError:
    return None


def pair_state_files() -> list[str]:
  from iqpilot.system.hardware.hw import Paths
  return [os.path.join(Paths.persist_root(), "comma", "konn3kt_pair_state"), os.path.join(Paths.config_root(), "konn3kt_pair_state"),
          os.path.join(Paths.params(), "d", "Konn3ktPairState")]


def encode(pixels: bytes, geometry: tuple[int, int, int, int, int], build: int, params: dict[str, int | None],
           files: dict[str, int | None] | None = None) -> bytes:
  pw, ph, pitch, rot, half = geometry
  if len(pixels) != pitch * ph:
    raise ValueError("pixels do not match the geometry")
  lines = [MAGIC, f"geometry {pw} {ph} {pitch} {rot} {half}\n".encode(), f"build {build:016x}\n".encode()]
  for key in sorted(params):
    value = params[key]
    lines.append(f"param {key} {'-' if value is None else format(value, '016x')}\n".encode())
  for path in sorted(files or {}):
    value = (files or {})[path]
    if not path.startswith("/") or any(c.isspace() for c in path) or "/../" in path or "/./" in path or len(path.encode()) > 255:
      raise ValueError(f"unkeyable file {path!r}")
    lines.append(f"file {path} {'-' if value is None else format(value, '016x')}\n".encode())
  lines.append(f"pixels {len(pixels)}\n".encode())
  return b"".join(lines) + pixels


def build_hash(path: str | None) -> int:
  if path:
    found = file_hash(path)
    if found is not None:
      return found
  return fnv64(b"")


class Recorder:
  def __init__(self, params_dir: str, build_path: str | None, frame_path: str = FRAME_PATH, files: list[str] | None = None):
    self.params_dir = params_dir
    self.build_path = build_path
    self.frame_path = frame_path
    self.keys: set[str] = set()
    self.files = list(files or [])
    self.active = True
    self.thread: threading.Thread | None = None

  def saw(self, key) -> None:
    if self.active:
      self.keys.add(key.decode() if isinstance(key, bytes) else str(key))

  def snapshot(self, pixels: bytes, geometry: tuple[int, int, int, int, int]) -> bytes:
    self.active = False
    params = {k: file_hash(os.path.join(self.params_dir, k)) for k in self.keys if "/" not in k and k not in (".", "..")}
    files = {os.path.abspath(f): file_hash(f) for f in self.files}
    return encode(pixels, geometry, build_hash(self.build_path), params, files)

  def write(self, blob: bytes) -> bool:
    try:
      with open(self.frame_path, "rb") as f:
        if f.read() == blob:
          return False
    except OSError:
      pass
    tmp = self.frame_path + ".tmp"
    with open(tmp, "wb") as f:
      f.write(blob)
      f.flush()
      os.fsync(f.fileno())
    os.replace(tmp, self.frame_path)
    return True

  def capture(self, pixels: bytes, geometry: tuple[int, int, int, int, int], background: bool = True) -> None:
    if not self.active:
      return
    blob = self.snapshot(pixels, geometry)

    def run():
      try:
        self.write(blob)
      except OSError:
        pass
    if background:
      self.thread = threading.Thread(target=run, name="boot-frame", daemon=True)
      self.thread.start()
    else:
      run()


_recorder: Recorder | None = None


def recorder() -> Recorder | None:
  return _recorder


def install(params_dir: str | None = None, build_path: str | None = None, frame_path: str = FRAME_PATH, files: list[str] | None = None) -> Recorder:
  global _recorder
  import iqpilot.common.params as params_module
  base = getattr(params_module.Params, "_boot_frame_base", params_module.Params)
  if params_dir is None:
    params_dir = base().get_param_path()
  rec = Recorder(params_dir, build_path if build_path is not None else os.environ.get(BUILD_ENV), frame_path,
                 files if files is not None else pair_state_files())

  class RecordingParams(base):
    _boot_frame_base = base

    def get(self, key, *args, **kwargs):
      rec.saw(key)
      return super().get(key, *args, **kwargs)

    def get_bool(self, key, *args, **kwargs):
      rec.saw(key)
      return super().get_bool(key, *args, **kwargs)

    def get_int(self, key, *args, **kwargs):
      rec.saw(key)
      return super().get_int(key, *args, **kwargs)

    def get_float(self, key, *args, **kwargs):
      rec.saw(key)
      return super().get_float(key, *args, **kwargs)

  params_module.Params = RecordingParams
  _recorder = rec
  return rec


def uninstall() -> None:
  global _recorder
  import iqpilot.common.params as params_module
  base = getattr(params_module.Params, "_boot_frame_base", None)
  if base is not None:
    params_module.Params = base
  _recorder = None
