"""
Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms
"""
from __future__ import annotations

import os
import sys
import time

from iqpilot.common.realtime import Priority

CONTROL_DAEMONS = ("iqhecated", "card", "talosd", "controlsd", "plannerd", "radard")
# above both UI threads so it takes a core from them the way a control loop does, below every control loop
LOAD_PRIORITY = Priority.CTRL_BACKGROUND
PERIOD_S = 0.01
MAX_BURST_S = 0.006
MEASURE_EVERY = 200


def daemon_pids(manager_state) -> dict[str, int]:
  return {p.name: int(p.pid) for p in manager_state.processes if p.name in CONTROL_DAEMONS and p.running and p.pid > 0}


def live_daemon_pids(manager_state, names) -> list[int]:
  return [pid for name, pid in daemon_pids(manager_state).items() if name in names or (name == "iqhecated" and "card" in names)]


def recorded_shares(first, last, manager_state) -> dict[int, dict[str, float]]:
  window = (last.logMonoTime - first.logMonoTime) / 1e9
  if window <= 0:
    return {}
  names = {pid: name for name, pid in daemon_pids(manager_state).items()}
  before = {p.pid: p.cpuUser + p.cpuSystem for p in first.procLog.procs}
  shares: dict[int, dict[str, float]] = {}
  for p in last.procLog.procs:
    if p.pid in names and p.pid in before:
      shares.setdefault(int(p.processor), {})[names[p.pid]] = (p.cpuUser + p.cpuSystem - before[p.pid]) / window
  return shares


def burst_s(recorded_share: float, live_share: float) -> float:
  return min(MAX_BURST_S, max(0.0, (recorded_share - live_share) * PERIOD_S))


def cpu_seconds(pids, proc: str = "/proc") -> float:
  ticks = 0
  for pid in pids:
    try:
      with open(os.path.join(proc, str(pid), "stat")) as f:
        fields = f.read().rsplit(") ", 1)[1].split()
    except (OSError, IndexError):
      continue
    ticks += int(fields[11]) + int(fields[12])
  return ticks / os.sysconf("SC_CLK_TCK")


def run(recorded_share: float, live_pids, requested, parent: int, clock=lambda: time.monotonic(), sleep=time.sleep) -> None:
  pids: list[int] = []
  burst = 0.0
  measured_at = cpu = 0.0
  tick = clock()
  n = 0
  while os.getppid() == parent:
    if n % MEASURE_EVERY == 0:
      if not requested():
        return
      now, used = clock(), cpu_seconds(pids)
      if pids and now > measured_at:
        burst = burst_s(recorded_share, (used - cpu) / (now - measured_at))
      pids = live_pids()
      measured_at, cpu = now, cpu_seconds(pids)
    n += 1
    end = clock() + burst
    while clock() < end:
      pass
    tick += PERIOD_S
    sleep(max(0.0, tick - clock()))


def main(argv: list[str]) -> int:
  from iqpilot.cereal import messaging
  from iqpilot.common.params import Params
  from iqpilot.system.hardware import dev_bench
  core, recorded_share, names = int(argv[1]), float(argv[2]), set(argv[3:])
  params = Params()
  if not dev_bench.bench_drive_requested(params):
    return 1
  sm = messaging.SubMaster(["managerState"])

  def live_pids() -> list[int]:
    sm.update(0)
    return live_daemon_pids(sm["managerState"], names)

  os.sched_setaffinity(0, {core})
  os.sched_setscheduler(0, os.SCHED_FIFO, os.sched_param(LOAD_PRIORITY))
  run(recorded_share, live_pids, lambda: dev_bench.bench_drive_requested(params), os.getppid())
  return 0


if __name__ == "__main__":
  sys.exit(main(sys.argv))
