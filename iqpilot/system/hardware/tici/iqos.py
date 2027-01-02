#!/usr/bin/env python3
import base64
import functools
import glob
import hashlib
import importlib.machinery
import importlib.util
import json
import lzma
import os
import re
import shlex
import shutil
import signal
import struct
import subprocess
import tempfile
import threading
import time
import uuid
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urljoin

import sys
_VENV_PY = "/usr/local/venv/bin/python3"
if __name__ == "__main__" and sys.executable != _VENV_PY and os.path.exists(_VENV_PY):
  try:
    import Crypto  # noqa: F401
  except ImportError:
    os.execv(_VENV_PY, [_VENV_PY, os.path.abspath(__file__), *sys.argv[1:]])

_REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "..", ".."))
for _source in (_REPO_ROOT, os.path.join(os.path.dirname(_REPO_ROOT), "iqdbc"), os.path.join(_REPO_ROOT, "artifacts", "package_runtime")):
  if os.path.isdir(_source) and _source not in sys.path:
    sys.path.insert(0, _source)

import requests

from iqpilot.common import data_usage
from iqpilot.system.updated import casync
from iqpilot.system.soc_watchdog import OS_UPDATE_HOLD_S, maintenance_hold
from iqpilot.common.time_helpers import wall_time


from iqpilot.system.hardware.tici import update_busy

try:
  from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
except Exception as exc:
  Ed25519PublicKey = None
  _CRYPTO_IMPORT_ERROR = exc
else:
  _CRYPTO_IMPORT_ERROR = None

SPARSE_CHUNK_FMT = struct.Struct('H2xI4x')
CAIBX_URL = "https://commadist.azureedge.net/agnosupdate/"
IQPILOT_MANIFEST_PUBLIC_KEY = bytes.fromhex("40ae3f81b77506ecc4982a1ca37ba1d6f8765d2ae510eae9039577206c3e5732")

OTA_HELPER = "/usr/libexec/iqos/iq-ota"
OTA_HELPER_TIMEOUT_S = 3600
DELTA_CACHE_DIR = os.getenv("IQOS_DELTA_CACHE_DIR", "/data/iqos/delta")
DELTA_CACHE_FALLBACK = "/data/iqos-delta"
DELTA_INDEX_LIMIT = 64 << 20
DELTA_RANGE_GAP = 4 << 20
DELTA_RANGE_WORKERS = 6
DELTA_RANGE_MISMATCH_ATTEMPTS = 2
DELTA_REDIRECT_TTL_S = 600.0
DELTA_PARTITIONS = ("boot", "system")
VERSIONED_PARTITIONS = ("system",)


CLEARED_MARKER = bytes(64)
_signed_manifest: tuple[str, str] | None = None


def manifest_basename(device_type: str | None = None, hardware_dir: str | None = None) -> str:
  return "iqos.json"

LFS_POINTER_MAGIC = b"version https://git-lfs"
UPDATE_SERVICE = "http://update-service/"

STAGING_FILESYSTEM = "/data"
DELETER_HOLD_FLOOR = 1 << 30
STAGING_RESERVE = DELETER_HOLD_FLOOR + (256 << 20)
_refresh_space_hold = getattr(update_busy, "refresh", lambda: None)


class NotEnoughSpace(RuntimeError):
  pass


def free_space() -> int:
  try:
    status = os.statvfs(STAGING_FILESYSTEM)
  except OSError:
    return sys.maxsize
  return status.f_bavail * status.f_frsize


def space_shortage(what: str, needed: int, free: int) -> NotEnoughSpace:
  return NotEnoughSpace(f"Update waiting for free space: {what} needs {needed >> 20} MB free and {max(0, free) >> 20} MB is free. " +
                        "Remove unused models or maps to free space.")


def require_free_space(size: int, what: str) -> None:
  free = free_space()
  if free < size + STAGING_RESERVE:
    raise space_shortage(what, size + STAGING_RESERVE, free)


def tree_bytes(root: str) -> int:
  total = 0
  for folder, folders, files in os.walk(root):
    for name in folders + files:
      try:
        total += os.lstat(os.path.join(folder, name)).st_size
      except OSError:
        pass
  return total


def _device_update():
  from iqpilot.common import device_update
  if not all(hasattr(device_update, name) for name in ("registration_error", "mount_forwarder")):
    device_update = _load_from_disk(device_update)
  return device_update


def _load_from_disk(loaded):
  name = loaded.__name__
  spec = importlib.machinery.PathFinder.find_spec(name.rpartition(".")[2], [os.path.dirname(loaded.__file__)])
  if spec is None or not isinstance(spec.loader, importlib.machinery.ExtensionFileLoader):
    return importlib.reload(loaded)
  descriptor = os.open(spec.origin, os.O_RDONLY | os.O_CLOEXEC)
  try:
    # the dynamic linker answers a path it has already loaded with the old library, even after the file was replaced
    unseen = f"/proc/self/fd/{descriptor}"
    path = unseen if os.path.exists(unseen) else spec.origin
    loader = importlib.machinery.ExtensionFileLoader(name, path)
    fresh = importlib.util.module_from_spec(importlib.util.spec_from_file_location(name, path, loader=loader))
    loader.exec_module(fresh)
  finally:
    os.close(descriptor)
  vars(loaded).update({key: value for key, value in vars(fresh).items() if not key.startswith("__")})
  return loaded


def _open_image_response(url: str, cloudlog, start: int = 0) -> requests.Response:
  device_update = _device_update()
  image_request, registration_error = device_update.image_request, device_update.registration_error
  original_url = url
  url, auth = image_request(url)
  headers = {'Accept-Encoding': None, **auth}
  if start > 0:
    headers['Range'] = f'bytes={start}-'
  get = device_update.http_get if url.startswith(UPDATE_SERVICE) else requests.get
  req = get(url, stream=True, headers=headers, timeout=60)
  try:
    req.raise_for_status()
  except requests.exceptions.HTTPError as error:
    if req.status_code in (401, 403) and auth:
      device_update.invalidate_image_token(rejected=True)
    refused_after = registration_error() if url != original_url else ""
    if req.status_code in (401, 403) and refused_after:
      raise RuntimeError(f"konn3kt refused the IQ.OS download (HTTP {req.status_code}) after {refused_after}") from error
    raise
  if start > 0:
    return req
  if url != original_url:
    if cloudlog is not None:
      cloudlog.info("IQ.OS image download uses the device broker")
    return req
  if int(req.headers.get('content-length') or 0) >= 1024:
    return req

  body = req.content
  if not body.startswith(LFS_POINTER_MAGIC):
    raise requests.exceptions.InvalidURL(f"unexpected tiny response ({len(body)} bytes) for {url}")
  if url != original_url:
    req.close()
    raise requests.exceptions.InvalidURL("IQ.OS broker returned an unresolved LFS pointer")
  meta = dict(line.split(" ", 1) for line in body.decode().strip().splitlines() if " " in line)
  oid = meta["oid"].split(":", 1)[1]
  size = int(meta["size"])
  lfs_base = url.split("/raw/", 1)[0] + ".git/info/lfs"

  req = requests.get(f"{lfs_base}/objects/{oid}", stream=True,
                     headers={'Accept-Encoding': None, 'Accept': 'application/vnd.git-lfs', **auth}, timeout=60)
  if req.status_code == 200:
    return req

  batch = requests.post(f"{lfs_base}/objects/batch",
                        data=json.dumps({"operation": "download", "transfers": ["basic"],
                                         "objects": [{"oid": oid, "size": size}]}),
                        headers={"Content-Type": "application/vnd.git-lfs+json",
                                 "Accept": "application/vnd.git-lfs+json", **auth},
                        timeout=60)
  batch.raise_for_status()
  action = batch.json()["objects"][0]["actions"]["download"]
  req = requests.get(action["href"], stream=True,
                     headers={'Accept-Encoding': None, **action.get("header", {})}, timeout=60)
  req.raise_for_status()
  return req


_IMAGE_STREAM_RETRIES = 6
_IMAGE_RESUME_EXC = (requests.exceptions.ChunkedEncodingError, requests.exceptions.ConnectionError, requests.exceptions.Timeout)

def _image_stream(url: str, cloudlog, chunk_size: int = 1024 * 1024) -> Generator[bytes, None, None]:
  pos = 0
  meter = data_usage.Meter("os_update")
  for attempt in range(_IMAGE_STREAM_RETRIES + 1):
    resp = None
    try:
      resp = _open_image_response(url, cloudlog, start=pos)
      skip = pos if (pos and resp.status_code != 206) else 0
      for data in resp.iter_content(chunk_size=chunk_size):
        meter.add(rx=len(data))
        if skip:
          drop = min(skip, len(data))
          skip -= drop
          data = data[drop:]
          if not data:
            continue
        pos += len(data)
        yield data
      return
    except _IMAGE_RESUME_EXC as err:
      if attempt == _IMAGE_STREAM_RETRIES:
        raise
      if cloudlog is not None:
        cloudlog.warning(f"IQ.OS image stream dropped at byte {pos}, resuming (attempt {attempt + 1}/{_IMAGE_STREAM_RETRIES}): {err}")
      time.sleep(min(2 ** attempt, 20))
    finally:
      if resp is not None:
        resp.close()
      meter.flush()


def verify_manifest_signature(manifest_path: str) -> None:
  sig_path = f"{manifest_path}.sig"
  if not os.path.exists(sig_path):
    raise RuntimeError(f"missing IQ.OS manifest signature: {sig_path}")
  if Ed25519PublicKey is None:
    raise RuntimeError(f"cryptography import failed: {_CRYPTO_IMPORT_ERROR}")

  with open(manifest_path, "rb") as f:
    manifest_bytes = f.read()
  with open(sig_path, "rb") as f:
    signature_text = f.read().strip()
  digest = hashlib.sha256(manifest_bytes).digest()
  public_key = Ed25519PublicKey.from_public_bytes(IQPILOT_MANIFEST_PUBLIC_KEY)
  public_key.verify(base64.b64decode(signature_text), digest)
  global _signed_manifest
  _signed_manifest = (manifest_bytes.decode(), signature_text.decode())


def manifest_signature_valid(manifest_path: str) -> bool:
  # The inactive slot's raw partitions are unreadable outside iq-ota on IQ.OS 5, so eligibility uses the signed manifest.
  global _signed_manifest
  previous = _signed_manifest
  try:
    verify_manifest_signature(manifest_path)
    return True
  except Exception:
    return False
  finally:
    _signed_manifest = previous


def signed_system_capabilities(manifest_path: str) -> set[str]:
  global _signed_manifest
  previous = _signed_manifest
  try:
    verify_manifest_signature(manifest_path)
    entries = select_for_board(json.loads(_signed_manifest[0]))
    declared = [entry.get("capabilities") for entry in entries if entry["name"] == "system"]
    return {name for names in declared if isinstance(names, list) for name in names if isinstance(name, str)}
  except Exception:
    return set()
  finally:
    _signed_manifest = previous


def ota_helper() -> bool:
  return running_iqos5() and os.geteuid() != 0 and os.access(OTA_HELPER, os.X_OK)


class OsFlashUnavailable(PermissionError):
  pass


class PartitionUnreadable(PermissionError):
  pass


class PartitionUnhashable(PartitionUnreadable):
  pass


class SwitchUnconfirmed(RuntimeError):
  pass


HELPER_CANNOT_HASH = ("refused: unknown op", "is not a partition this op hashes", "is not an OS partition")


DIGEST = re.compile(r"[0-9a-f]{64}")
PROBE_BYTES = 4096
_helper_verified: dict[str, tuple[str, int]] = {}
_partition_names: dict[str, str] = {}


def require_partition_access() -> None:
  if running_iqos5() and os.geteuid() != 0 and not os.access(OTA_HELPER, os.X_OK):
    raise OsFlashUnavailable(f"IQ.OS partitions are written only through {OTA_HELPER}, and this image does not let this user run it")


def _partition_name(path: str) -> str:
  return _partition_names.get(path) or re.sub(r"_[ab]$", "", os.path.basename(path))


def helper_reads(path: str) -> bool:
  return ota_helper() and not os.access(path, os.R_OK)


def _remember_written(path: str, partition: dict) -> None:
  _helper_verified[path] = (str(partition["hash_raw"]).lower(), int(partition["size"]))


def _helper_digest(path: str, name: str, size: int, fresh: bool = False) -> str:
  known = _helper_verified.get(path)
  written = known[0] if known is not None and known[1] == size else None
  if written is not None and not fresh:
    return written
  try:
    reply = json.loads(ota("hash", name=name, device=path, size=size))
  except (RuntimeError, OSError, ValueError, subprocess.SubprocessError) as err:
    cannot = any(mark in str(err) for mark in HELPER_CANNOT_HASH)
    if cannot and written is not None:
      return written
    refusal = PartitionUnhashable if cannot else PartitionUnreadable
    raise refusal(f"{name} ({path}) is not readable by this user and iq-ota cannot hash it: {err}") from err
  digest = reply.get("sha256") if isinstance(reply, dict) else None
  if not isinstance(digest, str) or DIGEST.fullmatch(digest) is None or reply.get("size") != size:
    raise PartitionUnreadable(f"iq-ota returned an unusable hash for {name} ({path})")
  if written not in (None, digest):
    _helper_verified.pop(path, None)
  return digest


def partition_digest(path: str, name: str, size: int) -> str:
  if helper_reads(path):
    return _helper_digest(path, name, size)
  return get_raw_hash(path, size)


def _ota_request(op: str, **fields) -> bytes:
  request = {"op": op, **fields}
  if op in ("write", "clear", "verify", "plan", "assemble") or (op == "copy" and "hash" not in fields):
    if _signed_manifest is None:
      raise RuntimeError(f"iq-ota {op} needs a verified manifest")
    request["manifest"], request["signature"] = _signed_manifest
  return (json.dumps(request) + "\n").encode()


OTA_ABANDON_GRACE_S = 10


def _ota_abandon(proc: subprocess.Popen) -> None:
  # iq-ota runs as root under sudo: only EOF on its stdin or a SIGTERM that sudo relays reaches it, never a SIGKILL of sudo
  try:
    proc.stdin.close()
  except OSError:
    pass
  for stop in (None, proc.terminate, proc.kill):
    if stop is not None and proc.poll() is None:
      try:
        stop()
      except OSError:
        pass
    try:
      proc.wait(timeout=OTA_ABANDON_GRACE_S)
      break
    except subprocess.TimeoutExpired:
      continue
  for stream in (proc.stdout, proc.stderr):
    if stream is not None:
      stream.close()


class HelperFailed(RuntimeError):
  pass


class HelperDenied(HelperFailed):
  pass


HELPER_DENIALS = ("[Errno 1]", "[Errno 13]", "Operation not permitted", "Permission denied", "avc:")


def _ota_run(proc: subprocess.Popen, op: str, files=None) -> str:
  try:
    out, err = proc.communicate(timeout=OTA_HELPER_TIMEOUT_S)
  except BaseException:
    _ota_abandon(proc)
    raise
  if files is not None and out is None:
    for file in files:
      file.seek(0)
    out, err = (file.read() for file in files)
  if proc.returncode:
    reason = err.decode(errors='replace').strip()
    if any(mark in reason for mark in HELPER_DENIALS):
      raise HelperDenied(f"iq-ota {op} was denied the device by this image ({proc.returncode}): {reason}")
    raise HelperFailed(f"iq-ota {op} failed ({proc.returncode}): {reason}")
  return out.decode(errors="replace")


def _ota_spawn(request: bytes, stdout=subprocess.PIPE, stderr=subprocess.PIPE, shield=()) -> subprocess.Popen:
  proc = subprocess.Popen([*shield, "sudo", "-n", OTA_HELPER], stdin=subprocess.PIPE, stdout=stdout, stderr=stderr, start_new_session=True)
  try:
    proc.stdin.write(request)
  except BrokenPipeError:
    pass
  except BaseException:
    _ota_abandon(proc)
    raise
  return proc


def ota(op: str, **fields) -> str:
  if op != "activate":
    return _ota_run(_ota_spawn(_ota_request(op, **fields)), op)
  with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
    shield = ["/bin/sh", "-c", f'{KEEP_THROUGH_SIGTERM}exec "$@"', "sh"]
    return _ota_run(_ota_spawn(_ota_request(op, **fields), out, err, shield), op, (out, err))


def ota_with_input(op: str, payload, **fields) -> str:
  proc = _ota_spawn(_ota_request(op, **fields))
  try:
    for block in payload:
      proc.stdin.write(block)
  except BrokenPipeError:
    _ota_run(proc, op)
    raise
  except BaseException:
    _ota_abandon(proc)
    raise
  return _ota_run(proc, op)


@contextmanager
def _ota_writer(path: str, partition: dict):
  _helper_verified.pop(path, None)
  proc = _ota_spawn(_ota_request("write", name=partition["name"], device=path))
  try:
    yield _PartitionPipe(proc.stdin, 0)
  except BrokenPipeError:
    _ota_run(proc, "write")
    raise
  except BaseException:
    _ota_abandon(proc)
    raise
  _ota_run(proc, "write")
  _remember_written(path, partition)

class _ChainedParts:
  def __init__(self, urls: list[str], cloudlog) -> None:
    self.urls = urls
    self.cloudlog = cloudlog
    self.req: requests.Response | None = None

  def raise_for_status(self) -> None:
    if self.req is not None:
      self.req.raise_for_status()

  def iter_content(self, chunk_size: int) -> Generator[bytes, None, None]:
    for u in self.urls:
      yield from _image_stream(u, self.cloudlog, chunk_size)

class StreamingRawImage:
  def __init__(self, partition: dict, cloudlog) -> None:
    self.cloudlog = cloudlog
    if partition.get('sparse') is not False or type(partition.get('size')) is not int or partition['size'] <= 0:
      raise ValueError('Raw images require a positive size and non-sparse format')
    chunks = partition.get('chunks')
    if chunks is None:
      chunks = [{'url': partition.get('url'), 'size': partition['size']}]
    elif partition.get('url'):
      raise ValueError('Raw image declares both a URL and chunks')
    if not isinstance(chunks, list) or not chunks:
      raise ValueError('Raw image requires at least one source')
    for chunk in chunks:
      if (not isinstance(chunk, dict) or not isinstance(chunk.get('url'), str) or not chunk['url']
          or type(chunk.get('size')) is not int or chunk['size'] <= 0):
        raise ValueError('Invalid raw image chunk')
    if sum(chunk['size'] for chunk in chunks) != partition['size']:
      raise ValueError('Raw image chunk sizes do not match the image size')
    self.buf = b''
    self.sha256 = hashlib.sha256()
    self.it = self._content(chunks)

  def _content(self, chunks: list[dict]) -> Generator[bytes, None, None]:
    for chunk in chunks:
      received = 0
      for data in _image_stream(chunk['url'], self.cloudlog, 1024 * 1024):
        received += len(data)
        if received > chunk['size']:
          raise ValueError('Raw image chunk exceeds its declared size')
        yield data
      if received != chunk['size']:
        raise ValueError('Raw image chunk is truncated')

  def read(self, length: int) -> bytes:
    while len(self.buf) < length:
      try:
        self.buf += next(self.it)
      except StopIteration:
        break
    result, self.buf = self.buf[:length], self.buf[length:]
    self.sha256.update(result)
    return result


class StreamingDecompressor:
  def __init__(self, url: str, cloudlog, parts: int = 0) -> None:
    self.buf = b""

    if parts > 1:
      self.it = _ChainedParts([f"{url}.p{i:02d}" for i in range(parts)], cloudlog).iter_content(1024 * 1024)
    else:
      self.it = _image_stream(url, cloudlog, 1024 * 1024)
    self.decompressor = lzma.LZMADecompressor(format=lzma.FORMAT_AUTO)
    self.eof = False
    self.sha256 = hashlib.sha256()

  def read(self, length: int) -> bytes:
    while len(self.buf) < length and not self.eof:
      if self.decompressor.needs_input:
        try:
          compressed = next(self.it)
        except StopIteration:
          self.eof = True
          break
      else:
        compressed = b''

      self.buf += self.decompressor.decompress(compressed, max_length=length)

      if self.decompressor.eof:
        self.eof = True
        break

    result = self.buf[:length]
    self.buf = self.buf[length:]

    self.sha256.update(result)
    return result

def unsparsify(f: StreamingDecompressor) -> Generator[bytes, None, None]:
  magic = struct.unpack("I", f.read(4))[0]
  assert(magic == 0xed26ff3a)

  major = struct.unpack("H", f.read(2))[0]
  minor = struct.unpack("H", f.read(2))[0]
  assert(major == 1 and minor == 0)

  f.read(2)
  f.read(2)

  block_sz = struct.unpack("I", f.read(4))[0]
  f.read(4)
  num_chunks = struct.unpack("I", f.read(4))[0]
  f.read(4)

  for _ in range(num_chunks):
    chunk_type, out_blocks = SPARSE_CHUNK_FMT.unpack(f.read(12))

    if chunk_type == 0xcac1:
      yield f.read(out_blocks * block_sz)
    elif chunk_type == 0xcac2:
      filler = f.read(4) * (block_sz // 4)
      for _ in range(out_blocks):
        yield filler
    elif chunk_type == 0xcac3:
      yield b""
    else:
      raise Exception("Unhandled sparse chunk type")

def noop(f: StreamingDecompressor) -> Generator[bytes, None, None]:
  while len(chunk := f.read(1024 * 1024)) > 0:
    yield chunk

_ABCTL_PY = os.path.join(os.path.dirname(os.path.abspath(__file__)), "abctl.py")
IMAGE_ABCTL = "/usr/bin/abctl"
VERSION_FILE = "/VERSION"


def running_iqos5() -> bool:
  try:
    with open(VERSION_FILE) as f:
      return f.read().strip().startswith("IQ.OS 5")
  except OSError:
    return False


def abctl_argv() -> list[str]:
  if running_iqos5():
    return [IMAGE_ABCTL]
  if os.path.isfile("/AGNOS") and os.path.isfile(_ABCTL_PY):
    return [sys.executable, _ABCTL_PY]
  return ["abctl"]

# IQ.OS 4.9.9.4 workaround: its narrow sudo runs only the stock abctl, so swap() switches only once the new slot's loader is ours.
STOCK_ABCTL = "/usr/sbin/abctl"

@functools.cache
def _sudo_runs(argv: tuple[str, ...]) -> bool:
  return subprocess.run(["sudo", "-n", *argv, "--boot_slot"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0


def abctl_command(*args: str) -> str:
  argv = abctl_argv()
  if os.geteuid() == 0 or argv == [IMAGE_ABCTL]:
    return " ".join(argv + list(args))
  return _iqos4_abctl_command(argv, args)


def _iqos4_abctl_command(argv: list[str], args: tuple[str, ...]) -> str:
  if argv != ["abctl"] and os.path.isfile(STOCK_ABCTL) and not _sudo_runs(tuple(argv)):
    if args[:1] == ("--capabilities",):
      command = " ".join(argv + list(args))
      if _route_for(get_partition_path(0, {"name": "abl"})) == "sg":
        return shlex.join(_route_command("sg", command))
      return command
    return " ".join(["sudo", "-n", STOCK_ABCTL, *args])
  return " ".join(["sudo", "-n", *argv, *args])

@contextmanager
def _sigterm_held(what: str):
  if threading.current_thread() is not threading.main_thread():
    yield
    return
  import logging
  held: list[int] = []
  previous = signal.signal(signal.SIGTERM, lambda signum, _frame: held.append(signum))
  try:
    yield
  except BaseException as err:
    logging.warning(f"{what} failed: {err}")
    raise
  finally:
    signal.signal(signal.SIGTERM, signal.SIG_DFL if previous is None else previous)
    if held:
      logging.warning(f"SIGTERM was held until {what} returned")
      sys.exit(128 + signal.SIGTERM)


KEEP_THROUGH_SIGTERM = "trap '' TERM; "


def _output_to_file(command: str) -> str:
  with tempfile.TemporaryFile() as out:
    code = subprocess.Popen(KEEP_THROUGH_SIGTERM + command, shell=True, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT, start_new_session=True).wait()
    out.seek(0)
    text = out.read().decode(errors="replace")
  if code:
    raise subprocess.CalledProcessError(code, command, text)
  return text


def set_active_slot(slot_number: int) -> str:
  with _sigterm_held(f"the switch to slot {slot_number}"):
    if ota_helper():
      return ota("activate", slot=slot_number)
    return _output_to_file(abctl_command("--set_active", str(slot_number)))


BOOT_SWAP_LIMIT_S = 120
SWITCH_RESERVE_S = 30
DEFERRED_SWITCHES_BEFORE_ALERT = 3
DEFERRED_SWITCH_FILE = "/data/iqos_switch_deferred"
_switch_deadline: float | None = None


class SwitchDeferred(Exception):
  pass


def require_time_to_switch(verify_s: float) -> None:
  if _switch_deadline is None:
    return
  needed = SWITCH_RESERVE_S + (verify_s if ota_helper() else 0)
  left = _switch_deadline - time.monotonic()
  if left < needed:
    raise SwitchDeferred(f"{left:.0f} s left at boot, the slot switch needs {needed:.0f} s")


def deferred_switches() -> int:
  try:
    with open(DEFERRED_SWITCH_FILE) as f:
      return int(f.read())
  except (OSError, ValueError):
    return 0


def deferred_switch_alert() -> str | None:
  return "IQ.OS could not be switched during startup" if deferred_switches() >= DEFERRED_SWITCHES_BEFORE_ALERT else None


def note_deferred_switch() -> int:
  count = deferred_switches() + 1
  with open(f"{DEFERRED_SWITCH_FILE}.tmp", "w") as f:
    f.write(str(count))
    f.flush()
    os.fsync(f.fileno())
  os.replace(f"{DEFERRED_SWITCH_FILE}.tmp", DEFERRED_SWITCH_FILE)
  return count


def forget_deferred_switches() -> None:
  try:
    os.remove(DEFERRED_SWITCH_FILE)
  except OSError:
    pass


def switch_problem(status: dict, slot_number: int) -> str:
  slots = status.get("slots") or {}
  target, other = slots.get("ab"[slot_number]), slots.get("ab"[1 - slot_number])
  if not target or not other:
    return "the helper reports no boot flags for both slots"
  if not target.get("active") or other.get("active"):
    return f"slot {'ab'[slot_number]} is not the only active slot (target {target}, other {other})"
  if target.get("unbootable"):
    return f"slot {'ab'[slot_number]} is marked unbootable after the switch"
  if not target.get("tries"):
    return f"slot {'ab'[slot_number]} has no boot tries left after the switch"
  return ""


HELPER_LACKS_OP = "refused: unknown op"
STATUS_ATTEMPTS = 3
STATUS_RETRY_S = 1.0


def confirm_active_slot(slot_number: int, cloudlog=None) -> None:
  if not ota_helper():
    return
  for attempt in range(1, STATUS_ATTEMPTS + 1):
    try:
      status = json.loads(ota("status"))
      break
    except (RuntimeError, OSError, ValueError, subprocess.SubprocessError) as err:
      if HELPER_LACKS_OP in str(err):
        if cloudlog is not None:
          cloudlog.warning(f"this image's iq-ota has no status op; slot {slot_number} is trusted on the activate result alone")
        return
      if attempt == STATUS_ATTEMPTS:
        raise SwitchUnconfirmed(f"slot {slot_number} was activated but its boot flags cannot be read back: {err}") from err
      time.sleep(STATUS_RETRY_S)
  problem = switch_problem(status, slot_number)
  if problem:
    raise RuntimeError(f"slot switch did not take: {problem}")


def set_unbootable(slot_number: int) -> None:
  if ota_helper():
    ota("unbootable", slot=slot_number)
    return
  subprocess.run(abctl_command("--set_unbootable", str(slot_number)), shell=True, check=True)


def restore_bootable(slot_number: int, cloudlog) -> None:
  if not ota_helper():
    return
  try:
    ota("restore", slot=slot_number)
    cloudlog.warning(f"the flash failed before writing slot {slot_number}; it is bootable again")
  except Exception:
    cloudlog.exception(f"slot {slot_number} stays unbootable after the failed flash")


def get_target_slot_number() -> int:
  current_slot = subprocess.check_output(abctl_argv() + ["--boot_slot"], encoding='utf-8').strip()
  if current_slot not in ("_a", "_b"):
    raise ValueError(f"invalid boot slot {current_slot!r}")
  return 1 if current_slot == "_a" else 0

def slot_number_to_suffix(slot_number: int) -> str:
  assert slot_number in (0, 1)
  return '_a' if slot_number == 0 else '_b'

def _boot_lun_partition(name: str, target_slot_number: int) -> str:
  want = "xbl_config" if name == "xbl_config" else "xbl"
  disks = []
  for blk in sorted(os.listdir("/sys/block")):
    if not blk.startswith("sd"):
      continue
    labels = subprocess.run(["lsblk", "-rno", "PARTLABEL", f"/dev/{blk}"], capture_output=True, text=True).stdout.split()
    stems = sorted(re.sub(r"_[ab]$", "", lb) for lb in labels)
    if stems == ["xbl", "xbl_config"]:
      try:
        lun = int(os.path.basename(os.readlink(f"/sys/block/{blk}/device")).split(":")[-1])
      except (OSError, ValueError):
        lun = len(disks) + 1
      disks.append((lun, blk))
  disks.sort()
  if len(disks) != 2:
    raise RuntimeError(f"expected two UFS boot LUNs, found {disks}")
  blk = disks[target_slot_number][1]
  for part in sorted(glob.glob(f"/dev/{blk}[0-9]*")):
    label = subprocess.run(["lsblk", "-rno", "PARTLABEL", part], capture_output=True, text=True).stdout.strip()
    if re.sub(r"_[ab]$", "", label) == want:
      return part
  raise RuntimeError(f"{want} not found on {blk}")

def get_partition_path(target_slot_number: int, partition: dict) -> str:
  if partition['name'] in ("xbl", "xbl_config") and partition.get('has_ab', False):
    try:
      return _boot_lun_partition(partition['name'], target_slot_number)
    except RuntimeError:
      pass
  path = f"/dev/disk/by-partlabel/{partition['name']}"

  if partition.get('has_ab', True):
    path += slot_number_to_suffix(target_slot_number)

  _partition_names[path] = partition['name']
  return path

OTAFLASH_GROUP = "otaflash"
PARTITION_ROUTES = ("direct", "sg", "root")
_partition_routes: dict[str, str] = {}


def partition_routes() -> tuple[str, ...]:
  return ("direct",) if running_iqos5() else PARTITION_ROUTES


def _route_command(route: str, command: str) -> list[str]:
  if route == "sg":
    return ["sg", OTAFLASH_GROUP, "-c", command]
  return ["sudo", "-n", *shlex.split(command)]


def _route_works(route: str, path: str) -> bool:
  try:
    if route == "direct":
      with open(path, 'rb') as f:
        f.read(1)
      with open(path, 'r+b'):
        pass
      return True
    quoted = shlex.quote(path)
    for command in (f"dd if={quoted} of=/dev/null bs=4096 count=1 status=none",
                    f"dd if=/dev/null of={quoted} bs=4096 count=0 conv=notrunc status=none"):
      subprocess.run(_route_command(route, command), check=True, stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30)
    return True
  except (OSError, subprocess.SubprocessError):
    return False


def _find_route(path: str) -> str | None:
  return next((route for route in partition_routes() if _route_works(route, path)), None)


def preflight_partition_io(paths: list[str], cloudlog) -> None:
  require_partition_access()
  if ota_helper():
    missing = [path for path in paths if not os.path.exists(path)]
    unreadable = [path for path in paths if path not in missing and not os.access(path, os.R_OK)]
    cloudlog.info(f"partition I/O preflight: {len(paths)} partitions through iq-ota, {len(unreadable)} read through iq-ota")
    if missing:
      raise PartitionUnreadable(f"no such partition: {', '.join(missing)}")
    return
  refused = []
  for path in paths:
    route = _find_route(path)
    cloudlog.info(f"partition I/O preflight: {path} via {route or 'nothing'}")
    if route is None:
      refused.append(path)
    else:
      _partition_routes[path] = route
  if refused:
    raise PermissionError(f"no route can read and write {', '.join(refused)} (tried {', '.join(partition_routes())})")


def _route_for(path: str) -> str:
  if not os.path.exists(path):
    return "direct"
  if path not in _partition_routes:
    _partition_routes[path] = _find_route(path) or "direct"
  return _partition_routes[path]


COSMETIC_PARTITIONS = frozenset(("splash",))


def _partition_reachable(path: str) -> bool:
  if ota_helper():
    if os.access(path, os.R_OK):
      return True
    try:
      _helper_digest(path, _partition_name(path), PROBE_BYTES)
    except PartitionUnreadable:
      return False
    return True
  return _find_route(path) is not None


def drop_unwritable_cosmetic(update: list[dict], target_slot_number: int, cloudlog=None) -> list[dict]:
  kept = []
  for partition in update:
    if partition['name'] in COSMETIC_PARTITIONS and not _partition_reachable(get_partition_path(target_slot_number, partition)):
      if cloudlog is not None:
        cloudlog.warning(f"IQ.OS move: {partition['name']} is not writable on this OS, keeping the current one")
      continue
    kept.append(partition)
  return kept


def read_partition(path: str, offset: int, length: int) -> Generator[bytes, None, None]:
  require_partition_access()
  if helper_reads(path):
    raise PartitionUnreadable(f"{path} is not readable by this user; only iq-ota can hash it")
  chunk_size = 1024 * 1024
  route = _route_for(path)
  if route == "direct":
    with open(path, 'rb') as f:
      f.seek(offset)
      while length > 0 and (chunk := f.read(min(chunk_size, length))):
        length -= len(chunk)
        yield chunk
    return
  command = f"dd if={shlex.quote(path)} bs=1M skip={offset} count={length} iflag=skip_bytes,count_bytes status=none"
  proc = subprocess.Popen(_route_command(route, command), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, start_new_session=True)
  try:
    while chunk := proc.stdout.read(chunk_size):
      yield chunk
  finally:
    proc.stdout.close()
    if proc.wait() != 0:
      raise PermissionError(f"reading {path} through {route} failed ({proc.returncode})")


def get_raw_hash(path: str, partition_size: int) -> str:
  raw_hash = hashlib.sha256()
  for chunk in read_partition(path, 0, partition_size):
    raw_hash.update(chunk)
  return raw_hash.hexdigest().lower()

def verify_partition(target_slot_number: int, partition: dict[str, str | int], force_full_check: bool = False) -> bool:
  full_check = partition['full_check'] or force_full_check
  path = get_partition_path(target_slot_number, partition)

  if not isinstance(partition['size'], int):
    return False

  partition_size: int = partition['size']

  if not isinstance(partition['hash_raw'], str):
    return False

  partition_hash: str = partition['hash_raw']

  if helper_reads(path):
    try:
      return _helper_digest(path, str(partition['name']), partition_size, fresh=force_full_check) == partition_hash.lower()
    except PartitionUnhashable:
      return False
  if full_check:
    return get_raw_hash(path, partition_size) == partition_hash.lower()
  marker = b"".join(read_partition(path, partition_size, len(CLEARED_MARKER)))
  if marker == CLEARED_MARKER:
    return get_raw_hash(path, partition_size) == partition_hash.lower()
  return marker == partition_hash.lower().encode()

class _PartitionPipe:
  def __init__(self, stream, offset: int):
    self.stream, self.position = stream, offset

  def write(self, data: bytes) -> None:
    self.stream.write(data)
    self.position += len(data)

  def tell(self) -> int:
    return self.position


@contextmanager
def _partition_writer(path: str, offset: int = 0):
  route = _route_for(path)
  if route == "direct":
    with open(path, 'r+b' if os.path.exists(path) else 'w+b') as out:
      out.seek(offset)
      yield out
      out.flush()
      os.fsync(out.fileno())
    return
  command = f"dd of={shlex.quote(path)} bs=1M seek={offset} oflag=seek_bytes conv=notrunc,fsync status=none"
  proc = subprocess.Popen(_route_command(route, command), stdin=subprocess.PIPE, stderr=subprocess.DEVNULL, start_new_session=True)
  try:
    yield _PartitionPipe(proc.stdin, offset)
    proc.stdin.close()
    result = proc.wait(timeout=60)
    if result:
      raise subprocess.CalledProcessError(result, proc.args)
  except BaseException:
    if not proc.stdin.closed:
      try:
        proc.stdin.close()
      except OSError:
        pass
    if proc.poll() is None:
      proc.kill()
    proc.wait()
    raise


def _write_partition_at(path: str, offset: int, data: bytes) -> None:
  with _partition_writer(path, offset) as out:
    out.write(data)


def clear_partition_hash(target_slot_number: int, partition: dict) -> None:
  if ota_helper():
    path = get_partition_path(target_slot_number, partition)
    _helper_verified.pop(path, None)
    ota("clear", name=partition['name'], device=path)
    return
  _write_partition_at(get_partition_path(target_slot_number, partition), partition['size'], CLEARED_MARKER)
  os.sync()

def extract_compressed_image(target_slot_number: int, partition: dict, cloudlog):
  path = get_partition_path(target_slot_number, partition)
  compression = partition.get('compression', 'xz')
  if compression == 'none':
    downloader = StreamingRawImage(partition, cloudlog)
  elif compression == 'xz':
    downloader = StreamingDecompressor(partition['url'], cloudlog, parts=int(partition.get('url_parts', 0)))
  else:
    raise ValueError(f'Unsupported image compression: {compression}')

  with (_ota_writer(path, partition) if ota_helper() else _partition_writer(path)) as out:
    last_p = 0
    raw_hash = hashlib.sha256()
    f = unsparsify if partition['sparse'] else noop
    for chunk in f(downloader):
      if out.tell() + len(chunk) > partition['size']:
        raise ValueError('Image exceeds its declared partition size')
      raw_hash.update(chunk)
      out.write(chunk)
      p = int(out.tell() / partition['size'] * 100)
      if p != last_p:
        last_p = p
        print(f"Installing {partition['name']}: {p}", flush=True)
        _refresh_space_hold()

    if raw_hash.hexdigest().lower() != partition['hash_raw'].lower():
      raise Exception(f"Raw hash mismatch '{raw_hash.hexdigest().lower()}'")

    if downloader.sha256.hexdigest().lower() != partition['hash'].lower():
      raise Exception("Uncompressed hash mismatch")

    if out.tell() != partition['size']:
      raise Exception("Uncompressed size mismatch")

    os.sync()

def extract_casync_image(target_slot_number: int, partition: dict, cloudlog):
  path = get_partition_path(target_slot_number, partition)
  seed_path = path[:-1] + ('b' if path[-1] == 'a' else 'a')

  target = casync.parse_caibx(partition['casync_caibx'])

  sources: list[tuple[str, casync.ChunkReader, casync.ChunkDict]] = []

  try:
    raw_hash = get_raw_hash(seed_path, partition['size'])
    caibx_url = f"{CAIBX_URL}{partition['name']}-{raw_hash}.caibx"

    try:
      cloudlog.info(f"casync fetching {caibx_url}")
      sources += [('seed', casync.FileChunkReader(seed_path), casync.build_chunk_dict(casync.parse_caibx(caibx_url)))]
    except requests.RequestException:
      cloudlog.error(f"casync failed to load {caibx_url}")
  except Exception:
    cloudlog.exception("casync failed to hash seed partition")

  sources += [('target', casync.FileChunkReader(path), casync.build_chunk_dict(target))]

  sources += [('remote', casync.RemoteChunkReader(partition['casync_store']), casync.build_chunk_dict(target))]

  last_p = 0

  def progress(cur):
    nonlocal last_p
    p = int(cur / partition['size'] * 100)
    if p != last_p:
      last_p = p
      print(f"Installing {partition['name']}: {p}", flush=True)

  stats = casync.extract(target, sources, path, progress)
  cloudlog.error(f'casync done {json.dumps(stats)}')

  os.sync()
  if not verify_partition(target_slot_number, partition, force_full_check=True):
    raise Exception(f"Raw hash mismatch '{partition['hash_raw'].lower()}'")

_delta_session = None
_delta_session_lock = threading.Lock()
_delta_clock = time.monotonic
_delta_redirects: dict[str, tuple[str, float]] = {}


def _delta_get(url: str, headers: dict, allow_redirects: bool = True):
  from iqpilot.system.updated import release_client as rc
  global _delta_session
  with _delta_session_lock:
    if _delta_session is None:
      _delta_session = requests.Session()
    if url.startswith(UPDATE_SERVICE):
      _device_update().mount_forwarder(_delta_session)
  return _delta_session.get(url, headers={"Accept-Encoding": None, **headers}, stream=True, allow_redirects=allow_redirects,
                            timeout=(rc.CONNECT_TIMEOUT, rc.READ_TIMEOUT))


def _redacted_delta_get(url: str, headers: dict, what: str):
  try:
    return _delta_get(url, headers)
  except requests.exceptions.RequestException as error:
    raise type(error)(f"{what} failed: {type(error).__name__}") from None


def _cached_delta_fetch(url: str, headers: dict):
  entry = _delta_redirects.get(url)
  if entry is None:
    return None
  location, expires = entry
  if _delta_clock() >= expires:
    _delta_redirects.pop(url, None)
    return None
  try:
    resp = _redacted_delta_get(location, headers, "cached chunk pack location")
  except requests.exceptions.RequestException:
    _delta_redirects.pop(url, None)
    raise
  if 200 <= resp.status_code < 300:
    return resp
  resp.close()
  _delta_redirects.pop(url, None)
  return None


def _delta_fetch(url: str, headers: dict):
  if (cached := _cached_delta_fetch(url, headers)) is not None:
    return cached
  device_update = _device_update()
  target, auth = device_update.image_request(url)
  if not auth:
    return _redacted_delta_get(target, headers, "chunk pack location")
  resp = _delta_get(target, {**auth, **headers}, allow_redirects=False)
  if resp.status_code in (401, 403):
    device_update.invalidate_image_token(rejected=True)
  if not resp.is_redirect:
    return resp
  location = requests.utils.requote_uri(urljoin(target, _delta_session.get_redirect_target(resp)))
  resp.close()
  strips_auth = _delta_session.should_strip_auth(target, location)
  forward = headers if strips_auth else {**auth, **headers}
  redirected = _redacted_delta_get(location, forward, "chunk pack location")
  if strips_auth and location != target and 200 <= redirected.status_code < 300:
    _delta_redirects[url] = (location, _delta_clock() + DELTA_REDIRECT_TTL_S)
  return redirected


def _pack_part_spans(start: int, end: int, part_size: int) -> list[tuple[int, int, int]]:
  return [(i, max(start, i * part_size) - i * part_size, min(end, (i + 1) * part_size - 1) - i * part_size)
          for i in range(start // part_size, end // part_size + 1)]


class _PartedPackRange:
  def __init__(self, url: str, parts: int, part_size: int, total: int, start: int, end: int) -> None:
    self.url, self.parts, self.part_size = url, parts, part_size
    self.spans = _pack_part_spans(start, end, part_size)
    self.status_code = 206
    self.headers = {"Content-Range": f"bytes {start}-{end}/{total}"}
    self.current = None

  def iter_content(self, block: int):
    from iqpilot.system.updated import release_client as rc
    for index, start, end in self.spans:
      if index >= self.parts:
        raise rc.RangeUnusable("range reaches past the last chunk pack part", (self.url, index))
      resp = self.current = _delta_fetch(f"{self.url}.p{index:02d}", {"Range": f"bytes={start}-{end}"})
      try:
        if resp.status_code in (408, 429) or resp.status_code >= 500:
          raise rc.TransientError(f"chunk pack part returned {resp.status_code}")
        if resp.status_code != 206 or not resp.headers.get("Content-Range", "").startswith(f"bytes {start}-{end}/"):
          raise rc.RangeUnusable("chunk pack part does not cover the request", (self.url, index, start, end))
        received, length = 0, end - start + 1
        for data in resp.iter_content(block):
          received += len(data)
          if received > length:
            raise rc.RangeUnusable("chunk pack part is longer than requested", (self.url, index, start, end))
          yield data
        if received != length:
          raise rc.TransientError("chunk pack part ended early")
      finally:
        resp.close()
        self.current = None

  def close(self) -> None:
    if self.current is not None:
      self.current.close()


def _parted_pack_fetch(cpack: dict):
  from iqpilot.system.updated import release_artifact as ra
  parts, part_size, total = cpack.get("url_parts", 0), cpack.get("part_size"), cpack.get("size")
  if parts == 0 and part_size is None:
    return _delta_fetch
  if (type(parts) is not int or type(part_size) is not int or type(total) is not int or parts < 2 or part_size <= 0
      or not (parts - 1) * part_size < total <= parts * part_size):
    raise ra.ReleaseError("chunk pack parts do not match their manifest entry")

  def fetch(url: str, headers: dict):
    start, end = (int(x) for x in headers["Range"].removeprefix("bytes=").split("-"))
    return _PartedPackRange(cpack["url"], parts, part_size, total, start, end)
  return fetch


def _delta_entry(entry) -> dict | None:
  if not isinstance(entry, dict):
    return None
  sha, size = entry.get("sha256"), entry.get("size")
  if (not isinstance(entry.get("url"), str) or not entry["url"] or not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{64}", sha)
      or type(size) is not int or not 0 < size <= DELTA_INDEX_LIMIT):
    return None
  return entry


def _delta_index(entry: dict, directory: Path, meter) -> bytes:
  from iqpilot.system.updated import release_artifact as ra
  cached = directory / f"{entry['sha256']}.cidx"
  try:
    data = cached.read_bytes()
    if len(data) == entry["size"] and hashlib.sha256(data).hexdigest() == entry["sha256"]:
      return data
  except OSError:
    pass
  resp = _delta_fetch(entry["url"], {})
  try:
    if resp.status_code != 200:
      raise ra.ReleaseError(f"chunk index returned {resp.status_code}")
    out = bytearray()
    for block in resp.iter_content(1 << 20):
      meter.add(rx=len(block))
      out += block
      if len(out) > entry["size"]:
        raise ra.ReleaseError("chunk index is larger than its manifest entry")
  finally:
    resp.close()
  data = bytes(out)
  if len(data) != entry["size"] or hashlib.sha256(data).hexdigest() != entry["sha256"]:
    raise ra.ReleaseError("chunk index does not match its manifest entry")
  directory.mkdir(parents=True, exist_ok=True)
  tmp = directory / f".{entry['sha256']}.tmp"
  tmp.write_bytes(data)
  os.replace(tmp, cached)
  return data


def running_os_version() -> str:
  try:
    with open(VERSION_FILE) as f:
      return f.read().strip()
  except OSError:
    return ""


def _delta_base(entry, name: str) -> dict | None:
  if not isinstance(entry, dict) or entry.get("name", name) != name:
    return None
  digest, size, cidx = entry.get("hash_raw"), entry.get("size"), _delta_entry(entry.get("cidx"))
  if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", digest) or type(size) is not int or size <= 0 or cidx is None:
    return None
  version = entry.get("version")
  return {"hash_raw": digest.lower(), "size": size, "version": version if isinstance(version, str) else "", "cidx": cidx}


def _tree_delta_base(name: str) -> dict | None:
  try:
    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), manifest_basename())) as f:
      manifest = select_for_board(json.load(f))
  except (OSError, ValueError, TypeError, AttributeError):
    return None
  for entry in manifest:
    if isinstance(entry, dict) and entry.get("name") == name:
      return _delta_base(entry, name)
  return None


def _delta_bases(partition: dict, running_version: str) -> list[dict]:
  name = partition["name"]
  listed = partition.get("delta_bases")
  candidates = [_delta_base(partition, name), *(_delta_base(b, name) for b in (listed if isinstance(listed, list) else [])),
                _tree_delta_base(name)]
  bases: dict[str, dict] = {}
  for base in candidates:
    if base is not None:
      bases.setdefault(base["hash_raw"], base)
  if name in VERSIONED_PARTITIONS and running_version:
    return [b for b in bases.values() if b["version"] in ("", running_version)]
  return list(bases.values())


def _running_seed(partition: dict, target_slot_number: int, directory: Path, meter, cloudlog) -> bytes:
  from iqpilot.system.updated import chunk_table as ct
  from iqpilot.system.updated import release_artifact as ra
  name = partition["name"]
  running_version = running_os_version()
  active = get_partition_path(1 - target_slot_number, partition)
  measured: dict[int, str] = {}
  for base in _delta_bases(partition, running_version):
    if base["size"] not in measured:
      measured[base["size"]] = partition_digest(active, name, base["size"])
    if measured[base["size"]] != base["hash_raw"]:
      continue
    try:
      seed = _delta_index(base["cidx"], directory, meter)
      parsed = ct.parse_cidx(seed)
    except ra.ReleaseError as err:
      cloudlog.warning(f"{name}: the chunk index of the running image {base['hash_raw'][:12]} is unusable ({err})")
      continue
    if parsed.image_sha256.hex() == base["hash_raw"] and parsed.image_size == base["size"]:
      cloudlog.info(f"{name}: seeding the delta from the running image {base['hash_raw'][:12]} ({running_version or 'unknown OS'})")
      return seed
  cloudlog.info(f"{name}: no delta base of this release matches the running image ({running_version or 'unknown OS'}), using the whole image")
  return b""


def delta_cache_root() -> Path:
  for root in dict.fromkeys((DELTA_CACHE_DIR, DELTA_CACHE_FALLBACK)):
    path = Path(root)
    try:
      path.mkdir(parents=True, exist_ok=True)
    except OSError:
      continue
    if os.access(path, os.W_OK | os.X_OK):
      return path
  raise PermissionError(f"no writable delta cache at {DELTA_CACHE_DIR} or {DELTA_CACHE_FALLBACK}")


def _delta_plan(partition: dict, target: bytes, seed: bytes) -> dict:
  out = json.loads(ota_with_input("plan", [target, seed], name=partition["name"], target_index_size=len(target), seed_index_size=len(seed)))
  missing = out.get("missing")
  if not isinstance(missing, list) or any(type(p) is not int for p in missing) or type(out.get("seed_bytes")) is not int:
    raise RuntimeError("iq-ota plan returned an unusable answer")
  return out


def flash_delta(target_slot_number: int, partition: dict, cloudlog) -> bool:
  from iqpilot.system.updated import chunk_table as ct
  from iqpilot.system.updated import release_artifact as ra
  from iqpilot.system.updated import release_client as rc
  name = partition["name"]
  cidx, cpack = _delta_entry(partition.get("cidx")), partition.get("cpack")
  if name not in DELTA_PARTITIONS or cidx is None or not isinstance(cpack, dict) or not isinstance(cpack.get("url"), str) or not cpack["url"]:
    return False
  try:
    directory = delta_cache_root() / f"{name}-{partition['hash_raw'].lower()}"
  except OSError as err:
    cloudlog.warning(f"{name}: {err}, using the whole image")
    return False
  meter = data_usage.Meter("os_update")
  try:
    try:
      seed = _running_seed(partition, target_slot_number, directory, meter, cloudlog)
      if not seed:
        return False
      target = _delta_index(cidx, directory, meter)
      parsed = ct.parse_cidx(target)
      table = ct.ChunkTable.from_cidx(parsed, partition["hash_raw"].lower(), os.path.basename(cpack["url"]))
      if parsed.image_sha256.hex() != partition["hash_raw"].lower() or parsed.image_size != partition["size"]:
        raise ra.ReleaseError("chunk index describes another image")
      if type(cpack.get("size")) is int and sum(c[2] for c in table.chunks) != cpack["size"]:
        raise ra.ReleaseError("chunk pack size does not match the chunk index")
      pack_fetch = _parted_pack_fetch(cpack)
      plan = _delta_plan(partition, target, seed)
      if not plan["seed_bytes"]:
        cloudlog.info(f"{name}: the active slot shares nothing with the target, using the whole image")
        return False
      indexes = table.indexes_for_positions(plan["missing"])
      cloudlog.info(f"{name}: delta update fetches {len(indexes)} chunks, {plan.get('missing_pack_bytes')} bytes, "
                    f"{plan['seed_bytes']} bytes reused from the active slot")
      cached = tree_bytes(str(directory / "chunks"))
      download = max(0, sum(table.chunks[i][2] for i in indexes) - cached)
      if free_space() < download + partition["size"] + STAGING_RESERVE:
        cloudlog.warning(f"{name}: not enough free space to keep the delta chunks next to the staged image, using the whole image")
        shutil.rmtree(directory / "chunks", ignore_errors=True)
        return False
      mismatches: dict = {}

      def received(count: int) -> None:
        meter.add(rx=count)
        _refresh_space_hold()

      while True:
        try:
          cache = ct.fetch_chunks(table, cpack["url"], directory / "chunks", indexes, fetch=pack_fetch,
                                  on_bytes=received, gap=DELTA_RANGE_GAP, workers=DELTA_RANGE_WORKERS)
          break
        except rc.RangeUnusable as err:
          # A one-off bad reply is retried; a request the server keeps answering wrongly will not fix itself on a
          # reconnect, so the whole image (which is verified end to end) takes over instead of exhausting the retries.
          # Repeats are counted per request, so separate one-off failures on different parts each recover.
          mismatches[err.key] = mismatches.get(err.key, 0) + 1
          if mismatches[err.key] >= DELTA_RANGE_MISMATCH_ATTEMPTS:
            raise ra.ReleaseError(f"chunk pack range stayed unusable: {err}") from err
          cloudlog.warning(f"{name}: chunk pack range was unusable ({err}), asking again")
        except (rc.ArtifactUnavailable, rc.TransientError) as err:
          raise requests.exceptions.ConnectionError(f"{name} delta download stalled: {err}") from err
      payload = [target, seed, *(data for _, data in ct.iter_verified_chunks(table, cache, indexes))]
      device = get_partition_path(target_slot_number, partition)
      _helper_verified.pop(device, None)
      ota_with_input("assemble", payload, name=name, device=device,
                     target_index_size=len(target), seed_index_size=len(seed))
      _remember_written(device, partition)
    finally:
      meter.flush()
  except requests.exceptions.RequestException:
    raise
  except (RuntimeError, ValueError, OSError, KeyError, ra.ReleaseError) as err:
    cloudlog.warning(f"{name}: delta update failed ({err}), using the whole image")
    shutil.rmtree(directory / "chunks", ignore_errors=True)
    return False
  shutil.rmtree(directory, ignore_errors=True)
  return True

def flash_partition(target_slot_number: int, partition: dict, cloudlog, standalone=False):
  cloudlog.info(f"Downloading and writing {partition['name']}")

  if verify_partition(target_slot_number, partition):
    cloudlog.info(f"Already flashed {partition['name']}")
    return

  helper = ota_helper()
  full_check = partition['full_check'] or helper
  if not full_check:
    clear_partition_hash(target_slot_number, partition)

  path = get_partition_path(target_slot_number, partition)

  if helper and flash_delta(target_slot_number, partition, cloudlog):
    return

  if ('casync_caibx' in partition) and not standalone and not helper:
    extract_casync_image(target_slot_number, partition, cloudlog)
  else:
    extract_compressed_image(target_slot_number, partition, cloudlog)

  if not full_check:
    _write_partition_at(path, partition['size'], partition['hash_raw'].lower().encode())

def _board_name() -> str:
  try:
    with open("/sys/firmware/devicetree/base/model") as f:
      name = f.read().strip("\x00").strip().split("comma ")[-1]
  except OSError:
    return ""
  return {"three": "tici", "3x": "tizi"}.get(name.lower(), name)


def select_for_board(update: list, device: str | None = None) -> list:
  boards = {p["board"] for p in update if isinstance(p, dict) and p.get("board")}
  if not boards:
    return list(update)
  device = _board_name() if device is None else device
  if not device:
    raise RuntimeError("manifest declares boards but this device's model could not be read")
  device = {"three": "tici", "3x": "tizi"}.get(device.lower(), device)
  chosen = [p for p in update if not p.get("board") or p["board"] == device]
  names = {p["name"] for p in chosen}
  missing = {p["name"] for p in update} - names
  if missing:
    raise RuntimeError(f"manifest has no {'/'.join(sorted(missing))} for {device} (boards {'/'.join(sorted(boards))})")
  return chosen


EPOCH_SANE = 1735689600
STA_UNSYNC = 0x0040


def ntp_synced() -> bool:
  import ctypes
  class Timex(ctypes.Structure):
    _fields_ = [("modes", ctypes.c_uint), ("offset", ctypes.c_long), ("freq", ctypes.c_long), ("maxerror", ctypes.c_long), ("esterror", ctypes.c_long),
                ("status", ctypes.c_int), ("constant", ctypes.c_long), ("precision", ctypes.c_long), ("tolerance", ctypes.c_long),
                ("time_sec", ctypes.c_long), ("time_usec", ctypes.c_long), ("tick", ctypes.c_long), ("ppsfreq", ctypes.c_long), ("jitter", ctypes.c_long),
                ("shift", ctypes.c_int), ("stabil", ctypes.c_long), ("jitcnt", ctypes.c_long), ("calcnt", ctypes.c_long), ("errcnt", ctypes.c_long),
                ("stbcnt", ctypes.c_long), ("tai", ctypes.c_int), ("pad", ctypes.c_int * 11)]
  try:
    libc = ctypes.CDLL(None, use_errno=True)
    tx = Timex()
    if libc.adjtimex(ctypes.byref(tx)) < 0:
      return False
    return not tx.status & STA_UNSYNC
  except (OSError, AttributeError):
    return False


def time_is_sane(now: float | None = None) -> bool:
  return (time.time() if now is None else now) >= EPOCH_SANE


def wait_for_sane_time(deadline_s: float, cloudlog, poll_s: float = 2.0,
                       clock=wall_time, sleep=time.sleep, monotonic=lambda: time.monotonic()) -> bool:
  start = monotonic()
  logged = False
  while True:
    if time_is_sane(clock()):
      if logged:
        cloudlog.info(f"clock is sane ({time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(clock()))}, ntp synced {ntp_synced()}), continuing the update")
      return True
    if not logged:
      cloudlog.warning("clock is not sane yet (still near the epoch); no download until it is")
      logged = True
    if monotonic() - start >= deadline_s:
      cloudlog.warning(f"clock still not sane after {deadline_s:.0f} s; the update waits for a later attempt")
      return False
    sleep(poll_s)


def offroad() -> bool:
  try:
    from iqpilot.common.params import Params
    return bool(Params().get_bool("IsOffroad"))
  except Exception:
    return False


def loader_is_ours(slot_number: int) -> bool:
  return loader_switches_by_attribute(loader_digest(slot_number))


LOADER_CAPABILITIES = ("/usr/share/iqos/abl_capabilities", os.path.join(os.path.dirname(os.path.abspath(__file__)), "abl_capabilities"))
ABL_IMAGE_SIZE = 270336


def loader_capabilities() -> str:
  lists = []
  for path in LOADER_CAPABILITIES:
    if os.path.exists(path):
      with open(path) as f:
        lists.append(f.read())
  return "\n".join(lists)


def loader_switches_by_attribute(digest: str) -> bool:
  return any(line.split()[:1] == [digest] and "attrswitch" in line.split()[1:] for line in loader_capabilities().splitlines())


def running_loader() -> dict:
  current_slot_number = 1 - get_target_slot_number()
  digest = loader_digest(current_slot_number)
  if not loader_switches_by_attribute(digest):
    raise RuntimeError(f"the running slot's loader ({digest[:8]}) is not ours; refusing to leave IQ.OS 5 without it")
  return {"name": "abl", "size": ABL_IMAGE_SIZE, "hash_raw": digest, "hash": digest, "full_check": True, "has_ab": True}


EARLY_FIRMWARE = ("xbl", "xbl_config", "abl", "aop", "devcfg", "boot")


def verify_early_firmware(update: list, target_slot_number: int) -> None:
  bad = [p["name"] for p in update if p["name"] in EARLY_FIRMWARE and not verify_partition(target_slot_number, p, force_full_check=True)]
  if "abl" in bad and loader_stays_live(target_slot_number):
    bad.remove("abl")
  if bad:
    raise RuntimeError(f"{', '.join(bad)} on slot {target_slot_number} did not verify; refusing to switch")


INACTIVE_MARKERS = ("77036cd4-03d5-42bb-8ed1-37e5a88baa34", "4114b077-005d-4e12-ac8c-b493bda684fb")
FACTORY_GUIDS = {
  "aop": "d69e90a5-4cab-0071-f6df-ab977f141a7f",
  "tz": "a053aa7f-40b8-4b1c-ba08-2f68ac71a4f4",
  "hyp": "e1a6a689-0c8d-4cc6-b4e8-55a4320fbd8a",
  "abl": "bd6928a1-4ce0-a038-4f3a-1495e3eddffb",
  "keymaster": "a11d2a7c-d82a-4c2f-8a01-1805240e6626",
  "devcfg": "f65d4b16-343d-4e25-aafc-be99b6556a6d",
  "qupfw": "21d1219f-2ed1-4ab4-930a-41a16ae75f7f",
  "storsec": "02db45fe-ad1b-4cb6-aecc-0042c637defa",
  "cmnlib": "73471795-ab54-43f9-a847-4f72ea5cbef5",
  "cmnlib64": "8ea64893-1267-4a1b-947c-7c362acaad2c",
}
SLOT_CHOSEN = ("boot", "system")


def _real_guid(base: str, guid_a: bytes, guid_b: bytes) -> bytes | None:
  if guid_a == guid_b:
    return None
  markers = {uuid.UUID(g).bytes_le for g in INACTIVE_MARKERS}
  own = [g for g in (guid_a, guid_b) if g not in markers]
  factory = uuid.UUID(FACTORY_GUIDS[base]).bytes_le if base in FACTORY_GUIDS else None
  if len(own) == 2 and factory in own:
    own = [factory]
  if len(own) != 1:
    raise RuntimeError(f"{base}: cannot tell which copy carries the partition's own GUID")
  return own[0]


def firmware_holders() -> dict[str, str | None]:
  out = subprocess.check_output(["lsblk", "-rno", "PARTLABEL,PARTTYPE"], encoding="utf8")
  guids: dict[str, dict[str, bytes]] = {}
  for line in out.splitlines():
    fields = line.split()
    if len(fields) == 2 and fields[0][-2:] in ("_a", "_b"):
      guids.setdefault(fields[0][:-2], {})[fields[0][-1]] = uuid.UUID(fields[1]).bytes_le
  if not guids:
    raise RuntimeError("lsblk reported no partition types; cannot tell which firmware copies are live")
  holders = {}
  for base, pair in guids.items():
    if len(pair) == 2 and (real := _real_guid(base, pair["a"], pair["b"])) is not None:
      holders[base] = next((s for s, g in pair.items() if g == real), None)
  return holders


def refuse_live_firmware_writes(partitions: list, target_slot_number: int) -> None:
  holders = firmware_holders()
  target = "ab"[target_slot_number]
  live = [p["name"] for p in partitions
          if p.get("has_ab", True) and p["name"] not in SLOT_CHOSEN and holders.get(p["name"]) == target
          and not verify_partition(target_slot_number, p, force_full_check=True)]
  if live:
    raise RuntimeError(f"{', '.join(n + '_' + target for n in live)}: the copy the device is running; refusing to overwrite live firmware")


def loader_digest(slot_number: int) -> str:
  return partition_digest(get_partition_path(slot_number, {"name": "abl"}), "abl", ABL_IMAGE_SIZE)


def image_switches_by_attribute(slot_number: int) -> bool:
  try:
    with open(LOADER_CAPABILITIES[0]) as f:
      approved = {line.split()[0] for line in f if "attrswitch" in line.split()[1:]}
    return loader_digest(slot_number) in approved
  except OSError:
    return False


def loader_stays_live(target_slot_number: int) -> bool:
  try:
    if target_slot_number != get_target_slot_number() or firmware_holders().get("abl") != "ab"[target_slot_number]:
      return False
  except (RuntimeError, OSError, subprocess.SubprocessError):
    return False
  return all(image_switches_by_attribute(slot) for slot in (0, 1))


def kept_live_loader(update: list, target_slot_number: int) -> dict | None:
  loader = next((p for p in update if p["name"] == "abl" and p.get("has_ab", True)), None)
  if loader is None or verify_partition(target_slot_number, loader, force_full_check=True):
    return None
  return loader if loader_stays_live(target_slot_number) else None


def writable_update(update: list, target_slot_number: int, cloudlog=None) -> list:
  kept = kept_live_loader(update, target_slot_number)
  if kept is None:
    return update
  if cloudlog is not None:
    running = loader_digest(target_slot_number)[:8]
    cloudlog.warning(f"abl_{'ab'[target_slot_number]} is the loader this device runs ({running}) and stays live through the switch; "
                     + f"keeping it instead of writing {kept['hash_raw'][:8]} over it")
  return [p for p in update if p is not kept]


def require_staging_space(partitions: list, target_slot_number: int) -> None:
  if not ota_helper():
    return
  free = free_space()
  for partition in sorted(partitions, key=lambda p: p.get('size', 0), reverse=True):
    if partition.get('size', 0) + STAGING_RESERVE <= free:
      return
    if not verify_partition(target_slot_number, partition):
      raise space_shortage(f"installing {partition['name']}", partition['size'] + STAGING_RESERVE, free)


def copy_partition_between_slots(partition: dict, source_slot_number: int, dest_slot_number: int) -> bool:
  if not verify_partition(source_slot_number, partition, force_full_check=True):
    return False
  size = partition['size']
  if ota_helper():
    source, dest = get_partition_path(source_slot_number, partition), get_partition_path(dest_slot_number, partition)
    require_free_space(size, f"copying {partition['name']}")
    _helper_verified.pop(dest, None)
    if 'url' in partition:
      ota("copy", name=partition['name'], source=source, device=dest)
    else:
      ota("copy", name=partition['name'], source=source, device=dest, hash=partition['hash_raw'], size=size)
    _remember_written(dest, partition)
    return verify_partition(dest_slot_number, partition, force_full_check=True)
  data = b"".join(read_partition(get_partition_path(source_slot_number, partition), 0, size))
  if len(data) != size:
    return False
  with _partition_writer(get_partition_path(dest_slot_number, partition)) as dest:
    dest.write(data)
  return verify_partition(dest_slot_number, partition, force_full_check=True)




SLOT_NOT_VOUCHED = "did not install from a signed manifest"
OS_PARTITION_NAMES = ("boot", "system")


def vouch_for_slot(update: list, target_slot_number: int, cloudlog) -> None:
  try:
    ota("verify", slot=target_slot_number)
    return
  except RuntimeError as err:
    cloudlog.info(f"iq-ota cannot verify slot {target_slot_number} in place ({err}); re-installing its OS from the running slot")
  source = 1 - target_slot_number
  for partition in update:
    if partition['name'] in OS_PARTITION_NAMES and not copy_partition_between_slots(partition, source, target_slot_number):
      raise RuntimeError(f"could not install {partition['name']} on slot {target_slot_number} from slot {source}")


def soc_watchdog_held(fn):
  @functools.wraps(fn)
  def wrapper(*args, **kwargs):
    with maintenance_hold(OS_UPDATE_HOLD_S):
      return fn(*args, **kwargs)
  return wrapper


def verify_whole_slot(update: list, target_slot_number: int) -> None:
  rest = [p for p in update if p.get("has_ab", True) and p["name"] not in EARLY_FIRMWARE]
  bad = [p["name"] for p in rest if not verify_partition(target_slot_number, p, force_full_check=True)]
  if bad:
    raise RuntimeError(f"{', '.join(bad)} on slot {target_slot_number} is not the image of this update; refusing to switch")


def holds_running_os(target_slot_number: int) -> bool:
  from iqpilot.system.updated.slot_revert import os_manifest_path

  global _signed_manifest
  previous = _signed_manifest
  try:
    manifest_path = os_manifest_path(1 - target_slot_number)
    verify_manifest_signature(manifest_path)
    with open(manifest_path) as f:
      running = [p for p in select_for_board(json.load(f)) if p.get("has_ab", True)]
    return bool(running) and all(verify_partition(target_slot_number, p, force_full_check=True) for p in running)
  except PartitionUnreadable:
    raise
  except Exception:
    return False
  finally:
    _signed_manifest = previous


def discard_refused_slot(target_slot_number: int, cloudlog) -> None:
  try:
    if target_slot_number != get_target_slot_number() or holds_running_os(target_slot_number):
      return
    cloudlog.error(f"slot {target_slot_number} was written but cannot be switched to; marking it unbootable so it is written again")
    set_unbootable(target_slot_number)
  except Exception:
    cloudlog.exception(f"slot {target_slot_number} could not be marked unbootable")


@update_busy.holding
@soc_watchdog_held
def swap(manifest_path: str, target_slot_number: int, cloudlog) -> None:
  verify_manifest_signature(manifest_path)
  with open(manifest_path) as f:
    update = select_for_board(json.load(f))
  with slot_write(target_slot_number):
    vouched = False
    while True:
      try:
        if not loader_is_ours(target_slot_number):
          raise RuntimeError("the target slot's loader is not ours; refusing the legacy GUID swap")
        started = time.monotonic()
        verify_early_firmware(update, target_slot_number)
        verify_whole_slot(update, target_slot_number)
        verify_s = time.monotonic() - started
      except RuntimeError:
        discard_refused_slot(target_slot_number, cloudlog)
        raise
      require_time_to_switch(verify_s)
      for partition in update:
        if not partition.get('full_check', False):
          clear_partition_hash(target_slot_number, partition)

      try:
        out = set_active_slot(target_slot_number)
      except RuntimeError as err:
        if SLOT_NOT_VOUCHED not in str(err) or vouched:
          raise
        vouched = True
        vouch_for_slot(update, target_slot_number, cloudlog)
        continue
      if ("No such file or directory" not in out) and ("lun as boot lun" in out):
        confirm_active_slot(target_slot_number, cloudlog)
        cloudlog.info(f"Swap successful {out}")
        break
      else:
        cloudlog.error(f"Swap failed {out}")

def agnos_manifest_basename(device_type: str) -> str:
  return "agnos_tici_15_1.json" if device_type in ("tici", "three") else "agnos.json"


def our_loader(manifest_path: str) -> dict:
  verify_manifest_signature(manifest_path)
  with open(manifest_path) as f:
    return next(p for p in select_for_board(json.load(f)) if p["name"] == "abl")


@update_busy.holding
@soc_watchdog_held
def flash_os4_update(manifest_path: str, loader: dict, target_slot_number: int, cloudlog) -> None:
  require_partition_access()
  verify_manifest_signature(manifest_path)
  with open(manifest_path) as f:
    update = [p for p in select_for_board(json.load(f)) if p["name"] != "abl"]
  update = drop_unwritable_cosmetic(update, target_slot_number, cloudlog)
  current_slot_number = 1 - target_slot_number
  preflight_partition_io([get_partition_path(target_slot_number, p) for p in update + [loader]], cloudlog)
  if not verify_partition(current_slot_number, loader, force_full_check=True):
    raise RuntimeError("the running slot's loader is not ours; refusing to leave IQ.OS 5 without it")
  refuse_live_firmware_writes(update + [loader], target_slot_number)
  require_staging_space(update + [loader], target_slot_number)

  cloudlog.info(f"IQ.OS 4 target slot {target_slot_number}, keeping our loader")
  with slot_write(target_slot_number):
    set_unbootable(target_slot_number)
    _flash_partitions(update, target_slot_number, cloudlog)
    if not copy_partition_between_slots(loader, current_slot_number, target_slot_number):
      raise RuntimeError("our loader did not verify on the IQ.OS 4 slot")
    if not all(verify_partition(target_slot_number, p) for p in update):
      raise RuntimeError("the IQ.OS 4 slot did not verify after flashing")
    verify_early_firmware(update + [loader], target_slot_number)
  cloudlog.info(f"IQ.OS 4 ready on slot {target_slot_number}")


@update_busy.holding
@soc_watchdog_held
def switch_slot(target_slot_number: int, cloudlog) -> None:
  if not loader_is_ours(target_slot_number):
    raise RuntimeError("the target slot's loader is not ours; refusing the legacy GUID swap")
  out = set_active_slot(target_slot_number)
  if "No such file or directory" in out or "lun as boot lun" not in out:
    raise RuntimeError(f"slot switch failed: {out}")
  confirm_active_slot(target_slot_number, cloudlog)
  cloudlog.info(f"Swap successful {out}")


@soc_watchdog_held
def preflight_image_auth(manifest_path: str) -> None:
  image_request = _device_update().image_request
  verify_manifest_signature(manifest_path)
  with open(manifest_path) as manifest:
    partitions = select_for_board(json.load(manifest))
  for url in dict.fromkeys(partition['url'] for partition in partitions):
    image_request(url)


def refuse_activated_slot(target_slot_number: int) -> None:
  if ota_helper() and json.loads(ota("status"))["slots"]["ab"[target_slot_number]].get("active"):
    raise RuntimeError(f"slot {slot_number_to_suffix(target_slot_number)} became the boot slot while waiting to write it; nothing was written")


@contextmanager
def slot_write(target_slot_number: int):
  from iqpilot.system.updated import slot_guard
  with slot_guard.slot_lock() as lock:
    if lock.contended:
      refuse_activated_slot(target_slot_number)
    yield




@update_busy.holding
@soc_watchdog_held
def flash_agnos_update(manifest_path: str, target_slot_number: int, cloudlog, standalone=False) -> None:
  require_partition_access()
  verify_manifest_signature(manifest_path)
  with open(manifest_path) as f:
    update = select_for_board(json.load(f))
  update = drop_unwritable_cosmetic(update, target_slot_number, cloudlog)
  update = writable_update(update, target_slot_number, cloudlog)

  cloudlog.info(f"Target slot {target_slot_number}")

  preflight_partition_io([get_partition_path(target_slot_number, p) for p in update], cloudlog)
  refuse_live_firmware_writes(update, target_slot_number)
  require_staging_space(update, target_slot_number)
  with slot_write(target_slot_number):
    set_unbootable(target_slot_number)
    try:
      _flash_partitions(update, target_slot_number, cloudlog, standalone)
    except BaseException:
      restore_bootable(target_slot_number, cloudlog)
      raise
  cloudlog.info(f"AGNOS ready on slot {target_slot_number}")


def _flash_partitions(update: list, target_slot_number: int, cloudlog, standalone=False) -> None:
  for partition in update:
    success = False

    for retries in range(10):
      try:
        flash_partition(target_slot_number, partition, cloudlog, standalone)
        success = True
        break

      except requests.exceptions.RequestException:
        cloudlog.exception("Failed")
        cloudlog.info(f"Failed to download {partition['name']}, retrying ({retries})")
        time.sleep(10)

    if not success:
      cloudlog.info(f"Failed to flash {partition['name']}, aborting")
      raise Exception("Maximum retries exceeded")

def verify_agnos_update(manifest_path: str, target_slot_number: int) -> bool:
  require_partition_access()
  verify_manifest_signature(manifest_path)
  with open(manifest_path) as f:
    update = select_for_board(json.load(f))
  update = writable_update(drop_unwritable_cosmetic(update, target_slot_number), target_slot_number)
  return all(verify_partition(target_slot_number, p, force_full_check=helper_reads(get_partition_path(target_slot_number, p))) for p in update)


EXIT_TIME_NOT_SANE = 3
EXIT_WAIT_OFFROAD = 4
EXIT_SLOT_REFUSED = 5
SLOT_DATA_ROOT = "/data"
BOOTGUARD_STATE = "/data/iqos"
PROVEN_POLL_S = 10.0


def checkout_agnos(checkout: Path) -> tuple[str, list[str]] | None:
  for name in ("launch_env.sh", "launch_iqpilot.sh"):
    try:
      text = (checkout / name).read_text()
    except OSError:
      continue
    version = re.search(r'AGNOS_VERSION="([^"]*)"', text)
    if version is None:
      continue
    compat = re.search(r'AGNOS_COMPAT_VERSIONS="([^"]*)"', text)
    return version.group(1), [c.strip() for c in (compat.group(1) if compat else "").split(",") if c.strip()]
  return None


IMAGE_CAPABILITIES_FILE = "/usr/share/iqos/image-capabilities"
PAIR_ATTEMPT_FILE = "/data/iqos_pair_attempt"


def checkout_capabilities(checkout: Path) -> list[str]:
  for name in ("launch_env.sh", "launch_iqpilot.sh"):
    try:
      text = (checkout / name).read_text()
    except OSError:
      continue
    declared = re.search(r'^export IQOS_REQUIRED_CAPABILITIES="([^"]*)"', text, re.M)
    if declared is not None:
      return declared.group(1).split()
  return []


def image_capabilities() -> set[str]:
  try:
    return set(Path(IMAGE_CAPABILITIES_FILE).read_text().split("\n"))
  except (OSError, UnicodeError):
    return set()


def missing_capabilities(checkout: Path) -> list[str]:
  if not running_iqos5():
    return []
  provided = image_capabilities()
  return [name for name in checkout_capabilities(checkout) if name not in provided]


def running_os_is(manifest_path: str) -> bool:
  try:
    return verify_agnos_update(manifest_path, 1 - get_target_slot_number())
  except (RuntimeError, OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
    return False


def manifest_pair_problem(manifest_path: str, checkout: Path) -> str | None:
  needed = checkout_capabilities(checkout)
  if not needed:
    return None
  declared = None
  try:
    with open(manifest_path) as f:
      for entry in select_for_board(json.load(f)):
        if entry["name"] == "system" and "capabilities" in entry:
          declared = entry["capabilities"] if isinstance(entry["capabilities"], list) else []
  except (OSError, ValueError, KeyError, TypeError):
    declared = []
  if declared is None:
    if set(needed) <= image_capabilities() and running_os_is(manifest_path):
      return None
    declared = []
  missing = [name for name in needed if name not in declared]
  if not missing:
    return None
  return f"the system update for this version is missing {', '.join(missing)}; not installing half of it"


def pair_manifest(checkout: Path) -> Path:
  return checkout / "iqpilot" / "system" / "hardware" / "tici" / "iqos.json"


def pair_attempt_spent(manifest_path: str | Path) -> bool:
  try:
    return Path(PAIR_ATTEMPT_FILE).read_text() == hashlib.sha256(Path(manifest_path).read_bytes()).hexdigest()
  except (OSError, UnicodeError):
    return False


def note_pair_attempt(manifest_path: str, cloudlog) -> None:
  try:
    if not missing_capabilities(requesting_checkout(manifest_path)):
      return
    staged = Path(PAIR_ATTEMPT_FILE + ".tmp")
    staged.write_text(hashlib.sha256(Path(manifest_path).read_bytes()).hexdigest())
    os.replace(staged, PAIR_ATTEMPT_FILE)
  except (OSError, IndexError):
    cloudlog.exception("the system update attempt was not recorded")


def forget_pair_attempt(cloudlog) -> None:
  try:
    Path(PAIR_ATTEMPT_FILE).unlink(missing_ok=True)
  except OSError:
    cloudlog.exception("the system update attempt record was not removed")


def pair_repair_wanted(checkout: Path) -> bool:
  return bool(missing_capabilities(checkout)) and not pair_attempt_spent(pair_manifest(checkout))


def launcher_pair_problem(manifest_path: str) -> str | None:
  try:
    checkout = requesting_checkout(manifest_path)
  except IndexError:
    return None
  if missing_capabilities(checkout) and pair_attempt_spent(manifest_path):
    return "this system update was already installed once and did not add what this version needs; waiting for a newer version"
  return manifest_pair_problem(manifest_path, checkout)


def agnos_version_allowed(current: str, expected: str, compat: list[str]) -> bool:
  current = current.removeprefix("IQ.OS ")
  expected = expected.removeprefix("IQ.OS ")
  if current == expected or current.startswith(expected + "-"):
    return True
  return any(current == c.removeprefix("IQ.OS ") for c in compat)


def requesting_checkout(manifest_path: str) -> Path:
  return Path(manifest_path).resolve().parents[4]


def slot_pairing_problem(manifest_path: str, target_slot_number: int, data_root: str = SLOT_DATA_ROOT) -> str | None:
  requester = requesting_checkout(manifest_path)
  target = Path(data_root) / f"iqpilot{slot_number_to_suffix(target_slot_number)}"
  try:
    if not target.is_dir() or not any(target.iterdir()):
      return None
    if target.resolve() == requester:
      return None
  except OSError as err:
    return f"cannot read the slot {slot_number_to_suffix(target_slot_number)} checkout {target}: {err.strerror}"
  wanted = checkout_agnos(requester)
  if wanted is None:
    return f"the requesting checkout {requester} pins no IQ.OS version"
  paired = checkout_agnos(target)
  if paired is None:
    return f"the slot {slot_number_to_suffix(target_slot_number)} checkout {target} pins no IQ.OS version"
  if not agnos_version_allowed(wanted[0], *paired):
    slot = slot_number_to_suffix(target_slot_number)
    return f"slot {slot} would boot {wanted[0]} with {target}, which pins {paired[0]}; the flash was requested by {requester}"
  if not set(checkout_capabilities(requester)) <= set(checkout_capabilities(target)):
    slot = slot_number_to_suffix(target_slot_number)
    return f"slot {slot} would boot an older app in {target} on the new system; the flash was requested by {requester}"
  return None


RUNNING_IDENTITY_HELPER = "/usr/libexec/iqos/iq-running-identity"
PILOT_IDENTITY_HELPER = str(Path(__file__).resolve().parent / "iq-running-identity")
RUNNING_IDENTITY_TIMEOUT_S = 10.0


def _identity_helper() -> str | None:
  for path in (RUNNING_IDENTITY_HELPER, PILOT_IDENTITY_HELPER):
    if path and os.access(path, os.X_OK):
      return path
  return None


def running_root() -> str:
  return os.path.realpath(os.getenv("IQ_RUNNING_REPO", "/data/iqpilot"))


def _running_proven_identity(root: str) -> str | None:
  helper = _identity_helper()
  if helper is None:
    return None
  try:
    proc = subprocess.run([helper], capture_output=True, text=True, timeout=RUNNING_IDENTITY_TIMEOUT_S,
                          env={**os.environ, "IQ_RUNNING_REPO": root})
  except (OSError, subprocess.SubprocessError):
    return None
  if proc.returncode != 0:
    return None
  head = proc.stdout.strip()
  return head or None


def running_identity(root: str, recorded: str, head: str | None = None) -> str:
  from iqpilot.system.updated import slot_revert
  if head is None:
    head = _running_proven_identity(root) or ""
  if slot_revert.has_release_receipt(root):
    release = slot_revert.signed_release(root)
    return head if release is not None and release.commit == head else ""
  if head and recorded and head != recorded and slot_revert.git_output(root, "rev-parse", "HEAD") == recorded \
     and slot_revert.build_mark(root) == head:
    return recorded
  return head


def unproven_flash_problem(manifest_path: str, target_slot_number: int, state: str = BOOTGUARD_STATE, tree_intact=None) -> str | None:
  from iqpilot.system.updated import slot_guard
  return slot_guard.unproven_reason(running_root(), slot_number_to_suffix(target_slot_number), state, tree_intact)


def report_refusal(reason: str, cloudlog) -> None:
  status = f"iqos_update_refused: {reason}"
  cloudlog.error(status)
  try:
    from iqpilot.common.swaglog import cloudlog as swaglog
    swaglog.error(status)
  except Exception:
    cloudlog.exception("IQ.OS update refusal was not logged")


def wait_until_proven(manifest_path: str, target_slot_number: int, time_wait: float, cloudlog) -> str | None:
  deadline = time.monotonic() + max(0.0, time_wait)
  from iqpilot.system.updated import slot_guard
  from iqpilot.system.updated import slot_revert
  root = running_root()
  tree_intact = slot_guard.remembered_failures(slot_revert.release_tree_intact)
  while (problem := unproven_flash_problem(manifest_path, target_slot_number, tree_intact=tree_intact)) is not None:
    if slot_guard.wait_is_over(root, BOOTGUARD_STATE, offroad(), flasher=True):
      cloudlog.warning(f"IQ.OS update goes ahead although {problem}: the boot guard had its time and counted no failed start")
      return None
    if time.monotonic() >= deadline:
      break
    time.sleep(PROVEN_POLL_S)
  return problem

def set_aside_1_0_bundles(cloudlog) -> None:
  if running_iqos5():
    return
  from iqpilot.system.hardware.tici import from_1_0
  moved = from_1_0.set_aside_bundles(str(Path(__file__).resolve().parents[4]))
  if moved:
    cloudlog.warning(f"set aside bundles left by the old system, IQ.OS 5 cannot accept them: {moved}")


def main(argv=None):
  import argparse
  import logging

  parser = argparse.ArgumentParser(description="Flash and verify IQ.OS update",
                                   formatter_class=argparse.ArgumentDefaultsHelpFormatter)

  parser.add_argument("--check-auth", action="store_true", help="Validate image authentication without flashing")
  parser.add_argument("--verify", action="store_true", help="Verify and perform swap if update ready")
  parser.add_argument("--swap", action="store_true", help="Verify and perform swap, downloads if necessary")
  parser.add_argument("--time-wait", type=float, default=90.0, help="seconds to wait for a sane clock before downloading")
  parser.add_argument("--offroad-only", action="store_true", help="flash only while the car is offroad; exit 4 otherwise")
  parser.add_argument("--no-flash", action="store_true", help="swap only if the target slot already verifies; never download or flash, exit 3 otherwise")
  parser.add_argument("manifest", help="Manifest json")
  args = parser.parse_args(argv)
  global _switch_deadline
  _switch_deadline = time.monotonic() + BOOT_SWAP_LIMIT_S if args.no_flash else None

  logging.basicConfig(level=logging.INFO)
  signal.signal(signal.SIGTERM, lambda signum, _frame: sys.exit(128 + signum))

  if args.check_auth:
    try:
      preflight_image_auth(args.manifest)
    except Exception as error:
      logging.exception("IQ.OS image authentication failed")
      print(f"Error: {error}")
      sys.exit(1)
    sys.exit(0)

  target_slot_number = get_target_slot_number()
  if args.verify or args.swap:
    problem = launcher_pair_problem(args.manifest)
    if problem is not None:
      report_refusal(problem, logging)
      exit(EXIT_SLOT_REFUSED)
  if running_iqos5() and (args.verify or args.swap):
    problem = slot_pairing_problem(args.manifest, target_slot_number)
    if problem is not None:
      report_refusal(problem, logging)
      exit(EXIT_SLOT_REFUSED)
  if args.verify:
    if verify_agnos_update(args.manifest, target_slot_number):
      set_aside_1_0_bundles(logging)
      swap(args.manifest, target_slot_number, logging)
      note_pair_attempt(args.manifest, logging)
      exit(0)
    exit(1)
  elif args.swap:
    attempts = 0
    while not verify_agnos_update(args.manifest, target_slot_number):
      if args.no_flash:
        logging.warning("target slot does not verify; the update is deferred to the background flash")
        exit(EXIT_TIME_NOT_SANE)
      if args.offroad_only and not offroad():
        logging.warning("car is not offroad; the update waits")
        exit(EXIT_WAIT_OFFROAD)
      if not wait_for_sane_time(args.time_wait, logging):
        exit(EXIT_TIME_NOT_SANE)
      attempts += 1
      if attempts > 1:
        time.sleep(min(600, 30 * 2 ** (attempts - 2)))
      if running_iqos5():
        problem = wait_until_proven(args.manifest, target_slot_number, args.time_wait, logging)
        if problem is not None:
          report_refusal(problem, logging)
          exit(EXIT_SLOT_REFUSED)
      logging.error("Verification failed. Flashing AGNOS")
      from iqpilot.system.updated import slot_guard
      if slot_guard.hold_update():
        refuse_activated_slot(target_slot_number)
      flash_agnos_update(args.manifest, target_slot_number, logging, standalone=True)

    logging.warning(f"Verification succeeded. Swapping to slot {target_slot_number}")
    set_aside_1_0_bundles(logging)
    try:
      swap(args.manifest, target_slot_number, logging)
    except SwitchDeferred as deferred:
      logging.warning(f"{deferred}; deferred {note_deferred_switch()} time(s)")
      exit(EXIT_TIME_NOT_SANE)
    note_pair_attempt(args.manifest, logging)
    forget_deferred_switches()
  else:
    if not wait_for_sane_time(args.time_wait, logging):
      exit(EXIT_TIME_NOT_SANE)
    flash_agnos_update(args.manifest, target_slot_number, logging, standalone=True)


if __name__ == "__main__":
  main()
