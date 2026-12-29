#!/usr/bin/env python3
"""
Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms
"""
import os
import sys
from pathlib import Path

CAMERA_MODEL_CORES = frozenset({6, 7})
PF_KTHREAD = 0x00200000


def is_kernel_thread(stat: str) -> bool:
  fields = stat[stat.rindex(")") + 2:].split()
  return bool(int(fields[6]) & PF_KTHREAD)


def confine(proc: Path = Path("/proc")) -> int:
  moved = 0
  for task in proc.glob("[0-9]*/task/[0-9]*"):
    try:
      if is_kernel_thread((task / "stat").read_text()):
        continue
      tid = int(task.name)
      mask = frozenset(os.sched_getaffinity(tid))
      if not CAMERA_MODEL_CORES <= mask or not mask - CAMERA_MODEL_CORES:
        continue
      os.sched_setaffinity(tid, mask - CAMERA_MODEL_CORES)
      moved += 1
    except (OSError, ValueError):
      continue
  return moved


if __name__ == "__main__":
  print(f"shared_cores: moved {confine()} unpinned threads off the camera and model cores", file=sys.stderr)
