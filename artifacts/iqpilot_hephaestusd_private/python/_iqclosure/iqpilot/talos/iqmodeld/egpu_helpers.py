"""
Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms
"""
from __future__ import annotations

import struct
from iqpilot.cereal import messaging
import glob
from dataclasses import dataclass
import hashlib
import json
import os
import signal
import tempfile
import time

from iqpilot.common.restricted_connection import restricted_connection
from iqpilot.common.swaglog import cloudlog
import urllib.request
from pathlib import Path

from iqpilot.talos.iqmodeld.selector_status import PRECOMPILED_FIELDS
from iqpilot.system.hardware.usb import egpu_dock_ready

USB_SYSFS_ROOT = "/sys/bus/usb/devices"

COMMA_LFS_BATCH_URL = "https://gitlab.com/commaai/openpilot-lfs.git/info/lfs/objects/batch"

DOWNLOAD_CHUNK = 4 * 1024 * 1024
EGPU_POWER_LIMIT_W = 100
DOCK_LOCK_GLOB = "am_usb*.lock"
DOCK_LOCK_OURS = ("egpu_prefetch",)
DOCK_LOCK_FREE_TIMEOUT_S = 15.0


def dock_lock_holders(proc_root: str = "/proc", tmp_dir: str | None = None) -> list[tuple[int, str]]:
  locks = {os.path.realpath(p) for p in glob.glob(os.path.join(tmp_dir or tempfile.gettempdir(), DOCK_LOCK_GLOB))}
  if not locks:
    return []
  me, holders = os.getpid(), []
  for pid in os.listdir(proc_root):
    if not pid.isdigit() or int(pid) == me:
      continue
    fd_dir = os.path.join(proc_root, pid, "fd")
    try:
      fds = os.listdir(fd_dir)
    except OSError:
      continue
    for fd in fds:
      try:
        target = os.path.realpath(os.readlink(os.path.join(fd_dir, fd)))
      except OSError:
        continue
      if target in locks:
        try:
          with open(os.path.join(proc_root, pid, "cmdline"), "rb") as f:
            cmd = f.read().replace(b"\0", b" ").decode(errors="replace").strip()
        except OSError:
          cmd = "?"
        holders.append((int(pid), cmd))
        break
  return holders


def free_dock_lock(timeout_s: float = DOCK_LOCK_FREE_TIMEOUT_S, proc_root: str = "/proc", tmp_dir: str | None = None,
                   kill=os.kill, sleep=time.sleep, clock=lambda: time.monotonic()) -> list[tuple[int, str]]:
  deadline = clock() + timeout_s
  while True:
    holders = dock_lock_holders(proc_root, tmp_dir)
    if not holders:
      return []
    for pid, cmd in holders:
      if any(tag in cmd for tag in DOCK_LOCK_OURS):
        cloudlog.warning(f"egpu dock lock held by our own {cmd!r} (pid {pid}); killing it")
        try:
          kill(pid, signal.SIGKILL)
        except OSError:
          pass
    if clock() >= deadline:
      return holders
    sleep(0.25)


def apply_dock_power_limit() -> None:
  os.environ.setdefault("AM_POWER_LIMIT", str(EGPU_POWER_LIMIT_W))


def usbgpu_present(sysfs_root: str = USB_SYSFS_ROOT) -> bool:
  return egpu_dock_ready(Path(sysfs_root))


def egpu_present_consented(params, sysfs_root: str = USB_SYSFS_ROOT) -> bool:
  try:
    if params is not None and params.get_bool("IQEgpuDisabled"):
      return False
  except Exception:
    pass
  return usbgpu_present(sysfs_root)


def egpu_selected(params, sysfs_root: str = USB_SYSFS_ROOT) -> bool:
  try:
    if params is not None and params.get_bool("IQEgpuDisabled"):
      return False
    if params is not None and params.get_bool("IQEgpuEnabled"):
      return True
  except Exception:
    pass
  return usbgpu_present(sysfs_root)


def resolve_backend(emac_enabled: bool, egpu_enabled: bool, egpu_present: bool = False) -> str | None:
  if egpu_present:
    return "egpu"
  if emac_enabled:
    return "emac"
  if egpu_enabled:
    return "egpu"
  return None


def egpu_native_path(meta: dict) -> str:
  from iqpilot.system.hardware.hw import Paths
  return os.path.join(Paths.model_root(), f"egpu_{meta['key']}_{meta['sha256'][:8]}_amd_native.meow")


def onnx_cache_path(meta: dict) -> str:
  from iqpilot.system.hardware.hw import Paths
  return os.path.join(Paths.model_root(), f"{meta['model_name']}_{meta['sha256'][:8]}.onnx")


def _sha256_file(path: str) -> str:
  digest = hashlib.sha256()
  with open(path, "rb") as f:
    while chunk := f.read(DOWNLOAD_CHUNK):
      digest.update(chunk)
  return digest.hexdigest()


def quarantine_artifact(path: str, why: str) -> None:
  try:
    if os.path.isfile(path):
      os.replace(path, path + ".unusable")
  except OSError:
    try:
      os.remove(path)
    except OSError:
      pass


def local_onnx(meta: dict) -> str | None:
  path = onnx_cache_path(meta)
  if not os.path.isfile(path):
    return None
  size = int(meta.get("download", {}).get("size", 0))
  if size and os.path.getsize(path) != size:
    quarantine_artifact(path, "onnx size mismatch")
    return None
  if _sha256_file(path) != meta["sha256"]:
    quarantine_artifact(path, "onnx sha256 mismatch")
    return None
  return path


def resolve_download_url(download_url: str, sha256: str, size: int, timeout: float = 30.0) -> str:
  if download_url.startswith("commalfs:"):
    oid = download_url.split(":", 1)[1]
    body = json.dumps({"operation": "download", "transfers": ["basic"],
                       "objects": [{"oid": oid, "size": size}]}).encode()
    req = urllib.request.Request(COMMA_LFS_BATCH_URL, data=body, headers={
      "Accept": "application/vnd.git-lfs+json", "Content-Type": "application/vnd.git-lfs+json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
      d = json.load(r)
    return d["objects"][0]["actions"]["download"]["href"]
  return download_url


class BigModelDeferred(RuntimeError):
  pass


def ensure_big_model_download_allowed(meta: dict) -> None:
  if restricted_connection():
    raise BigModelDeferred(f"big model {meta.get('key', '')} downloads wait for an unrestricted connection")


def make_room_for_big_artifact(meta: dict, needed: int) -> None:
  from iqpilot.talos.iqmodeld.model_cache import evict_big_artifacts
  from iqpilot.system.hardware.hw import Paths
  keep = tuple(os.path.basename(path(meta)) for path in (egpu_native_path, onnx_cache_path))
  freed = evict_big_artifacts(Paths.model_root(), keep, int(needed or 0))
  if freed:
    cloudlog.warning(f"evicted {freed // (1024 * 1024)} MiB of other big-model artifacts to fit {meta.get('key', '')}")


def download_onnx(meta: dict, progress_cb=None) -> str:
  from iqpilot.talos.iqmodeld.egpu_model import download_descriptor
  ensure_big_model_download_allowed(meta)
  download_url, size = download_descriptor(meta)
  if not download_url:
    raise RuntimeError(f"model {meta['key']} has no download source; stage the onnx at {onnx_cache_path(meta)}")

  path = onnx_cache_path(meta)
  os.makedirs(os.path.dirname(path), exist_ok=True)
  make_room_for_big_artifact(meta, size)
  try:
    from iqpilot.talos.iqmodeld.model_bundle_downloader import download_hf_file
    return download_hf_file(f"onnx/{meta['sha256']}.onnx", path, meta["sha256"], int(size or 0), progress_cb=progress_cb)
  except Exception as e:
    cloudlog.warning(f"onnx {meta['key']} unavailable from HF ({e}); falling back to {download_url.split(':', 1)[0]}")
  url = resolve_download_url(download_url, meta["sha256"], size)
  tmp = path + ".part"
  digest = hashlib.sha256()
  got = 0
  with urllib.request.urlopen(url, timeout=60) as r, open(tmp, "wb") as f:
    while chunk := r.read(DOWNLOAD_CHUNK):
      f.write(chunk)
      digest.update(chunk)
      got += len(chunk)
      if progress_cb is not None and size:
        progress_cb(got / size)
  if size and got != size:
    os.remove(tmp)
    raise RuntimeError(f"onnx download truncated: {got}/{size} bytes")
  if digest.hexdigest() != meta["sha256"]:
    os.remove(tmp)
    raise RuntimeError(f"onnx sha256 mismatch for {meta['key']}")
  os.replace(tmp, path)
  return path


ARTIFACT_PATHS = {"egpu_native_artifact": egpu_native_path}


def download_precompiled(meta: dict, progress_cb=None, field: str = "egpu_native_artifact") -> str | None:
  art = meta.get(field)
  if not art or not (art.get("objects") or art.get("hf_path")):
    return None
  from iqpilot.talos.iqmodeld.model_bundle_downloader import download_hf_file, download_lfs_bundle
  ensure_big_model_download_allowed(meta)
  dest = ARTIFACT_PATHS[field](meta)
  make_room_for_big_artifact(meta, int(art.get("size", 0)))
  if art.get("hf_path"):
    try:
      return download_hf_file(art["hf_path"], dest, art["sha256"], int(art.get("size", 0)), progress_cb=progress_cb)
    except Exception as e:
      cloudlog.warning(f"precompiled {meta['key']} unavailable from HF ({e}); trying LFS")
      if not art.get("objects"):
        raise
  return download_lfs_bundle(art["objects"], dest, art["sha256"], int(art.get("size", 0)), progress_cb=progress_cb)


DOCK_ABSENT_POLLS = 3


class DockWatch:
  def __init__(self, misses_allowed: int = DOCK_ABSENT_POLLS):
    self.misses_allowed = misses_allowed
    self.misses = 0

  def lost(self, present: bool) -> bool:
    self.misses = 0 if present else self.misses + 1
    return self.misses >= self.misses_allowed


LOCAL_ARTIFACTS = (egpu_native_path,)
NATIVE_FIELD = "egpu_native_artifact"


@dataclass(frozen=True)
class EgpuArtifactStatus:
  on_device: bool
  precompiled: bool
  download_bytes: int


def egpu_artifact_status(meta: dict) -> EgpuArtifactStatus:
  on_device = any(os.path.isfile(path(meta)) for path in LOCAL_ARTIFACTS)
  for field in (NATIVE_FIELD, *PRECOMPILED_FIELDS):
    artifact = meta.get(field)
    if artifact:
      size = artifact.get("size", 0) if isinstance(artifact, dict) else 0
      return EgpuArtifactStatus(on_device, True, int(size or 0))
  return EgpuArtifactStatus(on_device, False, 0)


METRICS_REFRESH_EVERY = 100


class EgpuDockTelemetry:

  def __init__(self, pm, big: bool):
    self.pm = pm
    self.big = big
    self.valid = True
    self.sends = 0
    self.metrics: dict[str, float] = {}
    self._power_limit: int | None = None
    self._asm_usb = None

  def _open_asm_usb(self):
    import usb1
    from iqpilot.system.hardware.usb import EGPU_DOCK_USB_IDS
    context = usb1.USBContext()
    for vendor_id, product_id in EGPU_DOCK_USB_IDS:
      handle = context.openByVendorIDAndProductID(vendor_id, product_id, skip_on_error=True)
      if handle is not None:
        return handle
    context.close()
    return None

  def send(self) -> None:
    from iqpilot.talos.iqmodeld.egpu_native import current_device, parse_smu_metrics, smu_metrics_layout
    dev = current_device()
    msg = messaging.new_message("egpuDockState")
    state = msg.egpuDockState
    self.sends += 1
    if self.big and dev is not None and self.sends % METRICS_REFRESH_EVERY == 1:
      try:
        layout = smu_metrics_layout()
        m = parse_smu_metrics(dev.smu_table(layout["msg_transfer_table"], layout["table_id"], layout["size"]), layout)
        if self._power_limit is None:
          self._power_limit = dev.smu_message(layout["msg_get_ppt_limit"], 0)
        self.metrics = {"tempC": m["AvgTemperature"][layout["temp_hotspot"]], "memoryTempC": m["AvgTemperature"][layout["temp_mem"]],
                        "powerDrawW": m["AverageSocketPower"], "powerLimitW": self._power_limit, "gpuUsagePercent": m["AverageGfxActivity"],
                        "gpuClockMhz": m["AverageGfxclkFrequencyPostDs"], "fanSpeedRpm": m["AvgFanRpm"]}
        self.valid = True
      except Exception:
        if self.valid:
          cloudlog.exception("egpu dock state read failed")
        self.valid = False
        self.metrics.clear()
    if self.big:
      for k, v in self.metrics.items():
        setattr(state, k, v)
    asm_valid = False
    try:
      if dev is not None:
        state.supplyVoltage, state.supplyCurrent, state.supplyFault = struct.unpack("<Hh?", dev.asm_control_read(0xC0, 5))
      else:
        state.supplyVoltage, state.supplyCurrent, state.supplyFault = self._read_ina()
      asm_valid = True
    except Exception:
      pass
    if dev is not None:
      try:
        state.pcieLtssm = dev.xdata_read(0xB450, 1)[0]
      except Exception:
        pass
    msg.valid = asm_valid and (not self.big or self.valid)
    self.pm.send("egpuDockState", msg)

  def _read_ina(self):
    if self._asm_usb is None:
      self._asm_usb = self._open_asm_usb()
    if self._asm_usb is None:
      raise RuntimeError("no egpu ASM usb handle")
    try:
      raw = self._asm_usb.controlRead(0xC0, 0xC0, 0, 0, 5, timeout=100)
    except Exception:
      self._asm_usb = None
      raise
    return struct.unpack("<Hh?", bytes(raw))
