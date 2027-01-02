# Copyright (c) 2026 IQ.Lvbs. All rights reserved. https://iqlvbs.com/terms
from __future__ import annotations

import fcntl
import json
import os
import platform
import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from iqpilot.common.time_helpers import wall_time

# Copyright (c) 2026 IQ.Lvbs. All rights reserved. https://iqlvbs.com/terms


_CACHE: dict = {"at": 0.0, "value": {}}
CACHE_TTL_S = 30.0


def _param(name: str) -> str:
  try:
    from iqpilot.common.params import Params
    value = Params().get(name)
    if isinstance(value, bytes):
      value = value.decode("utf-8", "replace")
    return str(value or "")
  except Exception:
    return ""


def _os_version() -> str:
  try:
    with open("/etc/os-release") as f:
      fields = dict(line.rstrip().split("=", 1) for line in f if "=" in line)
    name = fields.get("PRETTY_NAME", "").strip('"')
    build = fields.get("BUILD_ID", fields.get("VERSION_ID", "")).strip('"')
    return f"{name} {build} kernel {platform.release()}".strip()
  except OSError:
    return f"{platform.system()} {platform.release()}"


def _board() -> str:
  try:
    from iqpilot.system.hardware import HARDWARE
    return str(HARDWARE.get_device_type())
  except Exception:
    pass
  try:
    with open("/sys/firmware/devicetree/base/model", "rb") as f:
      return f.read().rstrip(b"\0").decode("utf-8", "replace")
  except OSError:
    return platform.machine()


def _release() -> str:
  try:
    from iqpilot.system.version import get_version
    return get_version()
  except Exception:
    return "unknown"


def collect_metadata(now: float | None = None) -> dict[str, str]:
  now = time.monotonic() if now is None else now
  if _CACHE["value"] and now - _CACHE["at"] < CACHE_TTL_S:
    value = dict(_CACHE["value"])
  else:
    value = {
      "release": _release(),
      "commit": _param("GitCommit")[:12] or "nocommit",
      "os": _os_version(),
      "board": _board(),
      "dongle_id": _param("DongleId"),
    }
    _CACHE["value"] = value
    _CACHE["at"] = now
    value = dict(value)
  value["route"] = _param("CurrentRoute")
  return value




def process_name() -> str:
  return os.environ.get("MANAGER_DAEMON") or os.path.basename(os.environ.get("_IQ_PROC", "")) or ""

_lock_fds: set[int] = set()
_lock_fds_guard = threading.Lock()


class StoreBusy(OSError):
  pass


def _drop_inherited_locks() -> None:
  for fd in _lock_fds:
    try:
      os.close(fd)
    except OSError:
      pass
  _lock_fds.clear()
  _lock_fds_guard.release()


os.register_at_fork(before=_lock_fds_guard.acquire, after_in_parent=_lock_fds_guard.release, after_in_child=_drop_inherited_locks)

HEADER = "IQ.Pilot crash record v1"
NATIVE_KINDS = {"native", "exit_signal"}


@dataclass
class CrashConfig:
  state_dir: str
  upload_dir: str
  native_dir: str
  immediate_per_window: int = 12
  window_s: float = 3600.0
  aggregate_interval_s: float = 3600.0
  max_fingerprints: int = 256
  max_upload_files: int = 40
  max_upload_bytes: int = 512 * 1024
  max_record_bytes: int = 16 * 1024
  max_context_lines: int = 25
  legacy_keep: int = 20
  stale_lock_s: float = 60.0
  lock_wait_s: float = 1.0
  coalesce_s: float = 3.0

  @property
  def state_path(self) -> str:
    return os.path.join(self.state_dir, "crashcap_state.json")

  @property
  def lock_path(self) -> str:
    return os.path.join(self.state_dir, "crashcap.lock")


def default_config() -> CrashConfig:
  from iqpilot.system.hardware.hw import Paths
  root = Paths.crash_log_root()
  return CrashConfig(state_dir=root, upload_dir=os.path.join(Paths.log_root(), "crash"), native_dir=os.path.join(root, "native"))


@dataclass
class CrashEvent:
  fingerprint: str
  kind: str
  process: str
  summary: str
  body: str
  context: list[str] = field(default_factory=list)
  extra: dict[str, str] = field(default_factory=dict)
  pid: int = 0

  def to_dict(self) -> dict:
    return {"fingerprint": self.fingerprint, "kind": self.kind, "process": self.process, "summary": self.summary,
            "body": self.body, "context": self.context, "extra": self.extra, "pid": self.pid}

  @staticmethod
  def from_dict(data: dict) -> CrashEvent:
    return CrashEvent(data["fingerprint"], data["kind"], data["process"], data["summary"], data["body"],
                      list(data.get("context", [])), dict(data.get("extra", {})), int(data.get("pid", 0)))


def _iso(ts: float) -> str:
  return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _safe(name: str) -> str:
  return re.sub(r"[^A-Za-z0-9_]", "_", name)[:32] or "unknown"


def render_record(event: CrashEvent, entry: dict, count: int, meta: dict[str, str], config: CrashConfig, now: float) -> str:
  native = event.kind in NATIVE_KINDS
  head = [
    HEADER,
    f"fingerprint: {event.fingerprint}",
    f"kind: {event.kind}",
    f"process: {event.process}",
    f"count: {count}",
    f"total: {entry['total']}",
    f"first_seen: {_iso(entry['first'])}",
    f"last_seen: {_iso(entry['last'])}",
    f"reported_at: {_iso(now)}",
    f"release: {meta.get('release', '')}",
    f"commit: {meta.get('commit', '')}",
    f"os: {meta.get('os', '')}",
    f"board: {meta.get('board', '')}",
    f"route: {meta.get('route', '')}",
  ]
  head += [f"{k}: {v}" for k, v in sorted(event.extra.items())]
  context = [line[:300] for line in event.context[-config.max_context_lines:]]
  sections = ["\n".join(head)]
  if context:
    sections.append("--- context ---\n" + "\n".join(context))
  sections.append("--- native backtrace ---" if native else "--- traceback ---")
  tail = event.body.rstrip("\n") or event.summary
  text = "\n".join(sections) + "\n" + tail + "\n"
  encoded = text.encode("utf-8", "replace")
  if len(encoded) > config.max_record_bytes:
    keep = config.max_record_bytes - len(tail.encode("utf-8", "replace")[-4096:]) - 64
    keep = max(keep, 1024)
    text = encoded[:keep].decode("utf-8", "ignore") + "\n--- truncated ---\n" + tail[-4096:] + "\n"
  return text


class CrashStore:
  def __init__(self, config: CrashConfig, clock: Callable[[], float] = wall_time,
               meta_fn: Callable[[], dict[str, str]] = collect_metadata):
    self.config = config
    self.clock = clock
    self.meta_fn = meta_fn

  def _locked(self) -> int:
    os.makedirs(self.config.state_dir, exist_ok=True)
    with _lock_fds_guard:
      fd = os.open(self.config.lock_path, os.O_CREAT | os.O_RDWR, 0o644)
      _lock_fds.add(fd)
    deadline = time.monotonic() + self.config.lock_wait_s
    while True:
      try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return fd
      except OSError:
        if time.monotonic() >= deadline:
          self._unlock(fd)
          raise StoreBusy(f"{self.config.lock_path} stayed locked for {self.config.lock_wait_s} s") from None
        time.sleep(0.005)

  def _unlock(self, fd: int) -> None:
    with _lock_fds_guard:
      _lock_fds.discard(fd)
      os.close(fd)

  def _load(self) -> dict:
    try:
      with open(self.config.state_path) as f:
        data = json.load(f)
      if isinstance(data, dict) and isinstance(data.get("fps"), dict):
        return data
    except (OSError, ValueError):
      pass
    return {"fps": {}, "window_start": 0.0, "window_count": 0, "pids": []}

  def _save(self, state: dict) -> None:
    tmp = self.config.state_path + ".tmp"
    with open(tmp, "w") as f:
      json.dump(state, f, separators=(",", ":"))
    os.replace(tmp, self.config.state_path)

  def _window_allows(self, state: dict, now: float) -> bool:
    if now - state["window_start"] >= self.config.window_s or now < state["window_start"]:
      state["window_start"] = now
      state["window_count"] = 0
    return state["window_count"] < self.config.immediate_per_window

  def _evict(self, state: dict) -> None:
    fps = state["fps"]
    while len(fps) > self.config.max_fingerprints:
      oldest = min(fps, key=lambda k: fps[k]["last"])
      del fps[oldest]

  def record(self, event: CrashEvent) -> str | None:
    now = self.clock()
    try:
      fd = self._locked()
    except StoreBusy:
      return None
    try:
      state = self._load()
      if event.pid:
        state["pids"] = (state["pids"] + [event.pid])[-64:]
      entry = state["fps"].get(event.fingerprint)
      if event.kind == "python_stderr" and entry is not None and now - entry["last"] < self.config.coalesce_s:
        return None
      if entry is None:
        entry = {"total": 0, "first": now, "last": now, "pending": 0, "uploaded_at": 0.0, "uploaded": False, "sample": None}
        state["fps"][event.fingerprint] = entry
      entry["total"] += 1
      entry["last"] = now
      entry["sample"] = event.to_dict()
      written = None
      if not entry["uploaded"] and self._window_allows(state, now):
        written = self._write(event, entry, 1, now)
        entry["uploaded"] = True
        entry["uploaded_at"] = now
        state["window_count"] += 1
      else:
        entry["pending"] += 1
      self._evict(state)
      self._save(state)
      return written
    finally:
      self._unlock(fd)

  def flush_due(self) -> list[str]:
    now = self.clock()
    written: list[str] = []
    try:
      fd = self._locked()
    except StoreBusy:
      return written
    try:
      state = self._load()
      dirty = False
      for fp, entry in sorted(state["fps"].items(), key=lambda kv: kv[1]["last"]):
        if entry["pending"] <= 0 or entry["sample"] is None:
          continue
        if entry["uploaded"] and now - entry["uploaded_at"] < self.config.aggregate_interval_s:
          continue
        if not self._window_allows(state, now):
          break
        name = self._write(CrashEvent.from_dict(entry["sample"]), entry, entry["pending"], now)
        entry["pending"] = 0
        entry["uploaded"] = True
        entry["uploaded_at"] = now
        state["window_count"] += 1
        written.append(name)
        dirty = True
      if dirty:
        self._save(state)
    finally:
      self._unlock(fd)
    return written

  def recorded_pid(self, pid: int) -> bool:
    try:
      fd = self._locked()
    except StoreBusy:
      return False
    try:
      return pid in self._load()["pids"]
    finally:
      self._unlock(fd)

  def _write(self, event: CrashEvent, entry: dict, count: int, now: float) -> str:
    meta = self.meta_fn()
    text = render_record(event, entry, count, meta, self.config, now)
    stamp = datetime.fromtimestamp(now).strftime("%Y-%m-%d--%H-%M-%S")
    suffix = "native" if event.kind in NATIVE_KINDS else "python"
    agg = f"_x{count}" if count > 1 else ""
    name = f"{stamp}_{meta.get('commit', 'nocommit')[:8]}_{_safe(event.process)}_{event.fingerprint[:8]}{agg}_{suffix}.log"
    os.makedirs(self.config.upload_dir, exist_ok=True)
    lock = os.path.join(self.config.upload_dir, ".crashcap.lock")
    with open(lock, "w"):
      pass
    try:
      with open(os.path.join(self.config.upload_dir, name), "w") as f:
        f.write(text)
    finally:
      try:
        os.unlink(lock)
      except OSError:
        pass
    self.prune()
    return name

  def prune(self) -> None:
    cfg = self.config
    try:
      lock = os.path.join(cfg.upload_dir, ".crashcap.lock")
      if time.time() - os.stat(lock).st_mtime > cfg.stale_lock_s:
        os.unlink(lock)
    except OSError:
      pass
    try:
      files = []
      for entry in os.scandir(cfg.upload_dir):
        if entry.name.endswith(".log") and entry.is_file():
          st = entry.stat()
          files.append((st.st_mtime, entry.path, st.st_size))
      files.sort()
      total = sum(f[2] for f in files)
      while files and (len(files) > cfg.max_upload_files or total > cfg.max_upload_bytes):
        _, path, size = files.pop(0)
        try:
          os.unlink(path)
          total -= size
        except OSError:
          pass
    except OSError:
      pass
    try:
      legacy = sorted(
        (e for e in os.scandir(cfg.state_dir) if e.name.endswith(".log") and e.name != "error.log" and e.is_file()),
        key=lambda e: e.stat().st_mtime)
      for entry in legacy[:max(0, len(legacy) - cfg.legacy_keep)]:
        try:
          os.unlink(entry.path)
        except OSError:
          pass
    except OSError:
      pass
