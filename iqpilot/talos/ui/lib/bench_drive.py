"""
Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms
"""
from __future__ import annotations

import os
import subprocess
import sys
import threading
from bisect import bisect_right

from iqpilot.cereal import log, messaging
from iqpilot.common.swaglog import cloudlog
from iqpilot.talos.ui.lib import bench_load
from iqpilot.system.hardware import dev_bench
from iqpilot.common.realtime import place_worker

LIVE_ONLY = frozenset({
  "pandaStates", "deviceState", "managerState", "carParams", "roadCameraState", "wideRoadCameraState",
  "driverMonitoringState", "driverStateV2", "egpuDockState", "iqModelManager",
})
PARKED_S = 3.0
PROC_LOG = "procLog"
MANAGER_STATE = "managerState"


def read_drive(path: str, services: frozenset[str]) -> dict[str, tuple[list[int], list[bytes]]]:
  from iqpilot.common import iqlog
  with open(path, "rb") as f:
    raw = iqlog.decompress(f.read())
  if iqlog.is_iqlog(raw):
    events = ((m.service or messaging.log_from_bytes(m.data).which(), m.data) for m in iqlog.decode_raw(raw))
  else:
    events = ((messaging.log_from_bytes(data).which(), data) for data in iqlog.split_capnp_stream(raw))
  tracks: dict[str, list] = {}
  for which, data in events:
    if which in services:
      tracks.setdefault(which, []).append((iqlog.event_mono_time(data), bytes(data)))
  out = {}
  for which, stamped in tracks.items():
    stamped.sort(key=lambda e: e[0])
    out[which] = ([t for t, _ in stamped], [data for _, data in stamped])
  return out


def ignition_states(sm) -> tuple[bool, bool]:
  states = sm["pandaStates"]
  on = any(s.ignitionLine or s.ignitionCan for s in states)
  known = len(states) > 0 and all(s.pandaType != log.PandaState.PandaType.unknown for s in states)
  return on, bool(sm.alive["pandaStates"] and known and not on)


class BenchDrive:
  def __init__(self, sm, path: str = dev_bench.BENCH_DRIVE_LOG, read=read_drive, decode=messaging.log_from_bytes,
               spawn=subprocess.Popen):
    self._sm = sm
    self._path = path
    self._read = read
    self._decode = decode
    self._spawn = spawn
    self._services = frozenset(sm.services) - LIVE_ONLY
    self._shares: dict[int, dict[str, float]] = {}
    self._load_procs: list = []
    self._lock = threading.Lock()
    self._tracks: dict[str, tuple[list[int], list[bytes]]] | None = None
    self._cursor: dict[str, int] = {}
    self._loader: threading.Thread | None = None
    self._parked_since: float | None = None
    self._ignition_seen = False
    self._start = 0.0
    self._log_start = 0
    self._span = 0
    self._elapsed = 0
    self.active = False

  def update(self, requested: bool, bench_ignition: bool, started: bool, now: float) -> bool:
    if not requested or self._ignition_seen:
      self._parked_since = None
      return self._stop()
    ignition, parked = ignition_states(self._sm)
    if ignition:
      self._ignition_seen = True
    if ignition or not (bench_ignition and started and parked):
      self._parked_since = None
      return self._stop()
    if self._parked_since is None:
      self._parked_since = now
    if now - self._parked_since < PARKED_S:
      return self._stop()
    if self._tracks is None:
      if self._loader is None:
        self._loader = threading.Thread(target=self._load, name="bench_drive", daemon=True)
        self._loader.start()
      return self._stop()
    if not self._tracks:
      return self._stop()
    if not self.active:
      self.active = True
      self._start = now
      self._elapsed = 0
      self._cursor = dict.fromkeys(self._tracks, 0)
      self._sm.replaced = frozenset(self._tracks)
      threading.Thread(target=self._start_load, name="bench_load", daemon=True).start()
      cloudlog.error(f"{dev_bench.BENCH_DRIVE_FILE} is feeding the UI a recorded drive; the screen does not show this device")
    self._feed(now)
    return True

  def _stop(self) -> bool:
    if self.active:
      self.active = False
      self._sm.replaced = frozenset()
      with self._lock:
        procs, self._load_procs = self._load_procs, []
      for proc in procs:
        proc.terminate()
    return False

  def _start_load(self) -> None:
    place_worker()
    env = dict(os.environ, PYTHONPATH=os.pathsep.join(p for p in sys.path if p))
    for core, daemons in self._shares.items():
      proc = self._spawn([sys.executable, "-m", bench_load.__name__, str(core), f"{sum(daemons.values()):.4f}", *daemons], env=env)
      with self._lock:
        if self.active:
          self._load_procs.append(proc)
          continue
      proc.terminate()

  def _load(self) -> None:
    place_worker()
    try:
      tracks = self._read(self._path, self._services | {PROC_LOG, MANAGER_STATE})
      proc_logs = tracks.pop(PROC_LOG, ([], []))[1]
      manager_states = tracks.pop(MANAGER_STATE, ([], []))[1]
      if len(proc_logs) > 1 and manager_states:
        self._shares = bench_load.recorded_shares(self._decode(proc_logs[0]), self._decode(proc_logs[-1]),
                                                  self._decode(manager_states[-1]).managerState)
    except Exception:
      cloudlog.exception(f"bench drive: {self._path} is unreadable")
      tracks = {}
    if tracks:
      self._log_start = min(stamps[0] for stamps, _ in tracks.values())
      self._span = max(1, max(stamps[-1] for stamps, _ in tracks.values()) - self._log_start)
    self._tracks = tracks

  def _feed(self, now: float) -> None:
    elapsed = int((now - self._start) * 1e9) % self._span
    if elapsed < self._elapsed:
      self._cursor = dict.fromkeys(self._tracks, 0)
    self._elapsed = elapsed
    t = self._log_start + elapsed
    raw_inject = getattr(self._sm, "inject_raw", None)
    due = []
    for which, (stamps, events) in self._tracks.items():
      at = bisect_right(stamps, t, self._cursor[which])
      if at > self._cursor[which]:
        self._cursor[which] = at
        due.append((which, events[at - 1]) if raw_inject else self._decode(events[at - 1]))
    if due:
      (raw_inject or self._sm.inject)(now, due)
