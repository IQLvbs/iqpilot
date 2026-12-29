import ctypes
import sys
import io
import os
import tempfile
import contextlib
import math
import subprocess
import time
import functools
import zstandard as zstd

LOG_COMPRESSION_LEVEL = 10

KGSL_DEV = "/dev/kgsl-3d0"

INDIGO_WIDE_BELOW = 15 * (1.609344 * (1. / 3.6))
INDIGO_NARROW_ABOVE = 20 * (1.609344 * (1. / 3.6))


class IndigoCamera:
  def __init__(self):
    self.narrow = False

  def reset(self) -> None:
    self.narrow = False

  def wide(self, v_ego: float) -> bool:
    if math.isfinite(v_ego):
      if v_ego > INDIGO_NARROW_ABOVE:
        self.narrow = True
      elif v_ego < INDIGO_WIDE_BELOW:
        self.narrow = False
    return not self.narrow

def on_mainline_kernel() -> bool:
  return not os.path.exists(KGSL_DEV)



def sudo_write(val: str, path: str) -> None:
  try:
    with open(path) as f:
      if f.read().strip() == str(val).strip():
        return
  except (OSError, UnicodeDecodeError):
    pass
  try:
    with open(path, 'w') as f:
      f.write(str(val))
  except OSError:
    pass


def sudo_read(path: str) -> str:
  try:
    with open(path, encoding='utf8') as f:
      return f.read().strip()
  except OSError:
    return ""


class MovingAverage:
  def __init__(self, window_size: int):
    self.window_size: int = window_size
    self.buffer: list[float] = [0.0] * window_size
    self.index: int = 0
    self.count: int = 0
    self.sum: float = 0.0

  def add_value(self, new_value: float):
    self.sum -= self.buffer[self.index]
    self.buffer[self.index] = new_value
    self.sum += new_value

    self.index = (self.index + 1) % self.window_size

    self.count = min(self.count + 1, self.window_size)

  def get_average(self) -> float:
    if self.count == 0:
      return float('nan')
    return self.sum / self.count


class CallbackReader:

  def __init__(self, f, callback, *args):
    self.f = f
    self.callback = callback
    self.cb_args = args
    self.total_read = 0

  def __getattr__(self, attr):
    return getattr(self.f, attr)

  def read(self, *args, **kwargs):
    chunk = self.f.read(*args, **kwargs)
    self.total_read += len(chunk)
    self.callback(*self.cb_args, self.total_read)
    return chunk


@contextlib.contextmanager
def atomic_write(path: str, mode: str = 'w', buffering: int = -1, encoding: str | None = None, newline: str | None = None,
                 overwrite: bool = False):
  dir_name = os.path.dirname(path)

  if not overwrite and os.path.exists(path):
    raise FileExistsError(f"File '{path}' already exists. To overwrite it, set 'overwrite' to True.")

  with tempfile.NamedTemporaryFile(mode=mode, buffering=buffering, encoding=encoding, newline=newline, dir=dir_name, delete=False) as tmp_file:
    yield tmp_file
    tmp_file_name = tmp_file.name
  os.replace(tmp_file_name, path)


def get_upload_stream(filepath: str, should_compress: bool) -> tuple[io.BufferedIOBase, int]:
  if not should_compress:
    file_size = os.path.getsize(filepath)
    file_stream = open(filepath, "rb")
    return file_stream, file_size

  compressed_stream = io.BytesIO()
  compressor = zstd.ZstdCompressor(level=LOG_COMPRESSION_LEVEL)

  with open(filepath, "rb") as f:
    compressor.copy_stream(f, compressed_stream)
    compressed_size = compressed_stream.tell()
    compressed_stream.seek(0)
    return compressed_stream, compressed_size


def strip_deprecated_keys(d):
  for k in list(d.keys()):
    if isinstance(k, str):
      if k.endswith('DEPRECATED'):
        d.pop(k)
      elif isinstance(d[k], dict):
        strip_deprecated_keys(d[k])
  return d


def run_cmd(cmd: list[str], cwd=None, env=None) -> str:
  return subprocess.check_output(cmd, encoding='utf8', cwd=cwd, env=env).strip()


def run_cmd_default(cmd: list[str], default: str = "", cwd=None, env=None) -> str:
  try:
    return run_cmd(cmd, cwd=cwd, env=env)
  except subprocess.CalledProcessError:
    return default


def retry(attempts=3, delay=1.0, ignore_failure=False):
  def decorator(func):
    @functools.wraps(func)
    def wrapper(*args, **kwargs):
      for _ in range(attempts):
        try:
          return func(*args, **kwargs)
        except Exception:
          print(f"{func.__name__} failed, trying again")
          time.sleep(delay)

      if ignore_failure:
        print(f"{func.__name__} failed after retry")
      else:
        raise Exception(f"{func.__name__} failed after retry")
    return wrapper
  return decorator


_libc = None


def release_heap() -> None:
  global _libc
  if sys.platform != "linux":
    return
  try:
    if _libc is None:
      _libc = ctypes.CDLL("libc.so.6")
    _libc.malloc_trim(0)
  except (OSError, AttributeError):
    pass


def mem_available_mb() -> int:
  try:
    with open("/proc/meminfo") as f:
      for line in f:
        if line.startswith("MemAvailable:"):
          return int(line.split()[1]) // 1024
  except OSError:
    pass
  return 1 << 20
