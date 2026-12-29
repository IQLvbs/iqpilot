# Copyright (c) 2026 IQ.Lvbs. All rights reserved. https://iqlvbs.com/terms
from __future__ import annotations

import os

DEV_DIR = "/data/iq_dev"
BENCH_IGNITION_FILE = os.path.join(DEV_DIR, "bench_ignition")
BENCH_IGNITION_ONCE = "bench_ignition_once"
VOLATILE_BENCH_IGNITION = "/tmp/iq_bench_ignition"
BENCH_DRIVE_FILE = os.path.join(DEV_DIR, "bench_drive")
BENCH_DRIVE_LOG = os.path.join(DEV_DIR, "bench_drive.ilog.zst")
ACTIVE_PARAM = "DevBenchIgnitionActive"
PUBLIC_TEST_BRANCHES = ("alpha", "beta")


def developer_switches_blocked(params) -> bool:
  return params.get_bool("IsReleaseIqBranch") or params.get("GitBranch") in PUBLIC_TEST_BRANCHES


def dev_flag_allowed(params=None) -> bool:
  try:
    if params is None:
      from iqpilot.common.params import Params
      params = Params()
    return not developer_switches_blocked(params)
  except Exception:
    return False


def read_dev_flag(name: str, params=None, dev_dir: str = DEV_DIR) -> str | None:
  if not dev_flag_allowed(params):
    return None
  try:
    with open(os.path.join(dev_dir, name), encoding="utf8") as fh:
      return fh.read().strip()
  except OSError:
    return None


def bench_ignition_requested(params, path: str = BENCH_IGNITION_FILE) -> bool:
  dongle_id = params.get("DongleId")
  if not dongle_id:
    return False
  request = read_dev_flag(os.path.basename(path), params, os.path.dirname(path))
  return request is not None and request == dongle_id


def bench_drive_requested(params, path: str = BENCH_DRIVE_FILE) -> bool:
  return bool(params.get_bool(ACTIVE_PARAM)) and bench_ignition_requested(params, path)


def consume_bench_ignition_once(params, dev_dir: str = DEV_DIR, volatile_path: str = VOLATILE_BENCH_IGNITION) -> bool:
  request = read_dev_flag(BENCH_IGNITION_ONCE, params, dev_dir)
  if request is None:
    return False
  try:
    os.unlink(os.path.join(dev_dir, BENCH_IGNITION_ONCE))
    dir_fd = os.open(dev_dir, os.O_RDONLY | os.O_DIRECTORY)
    try:
      os.fsync(dir_fd)
    finally:
      os.close(dir_fd)
  except OSError:
    return False
  dongle_id = params.get("DongleId")
  if not dongle_id or request != dongle_id:
    return False
  link = os.path.join(dev_dir, os.path.basename(BENCH_IGNITION_FILE))
  try:
    with open(volatile_path, "w", encoding="utf8") as fh:
      fh.write(dongle_id + "\n")
    os.symlink(volatile_path, link + ".tmp")
    os.replace(link + ".tmp", link)
  except OSError:
    return False
  return True


def scrub(params, dev_dir: str = DEV_DIR) -> bool:
  params.put_bool(ACTIVE_PARAM, False)
  if not developer_switches_blocked(params):
    return False
  removed = False
  try:
    entries = list(os.scandir(dev_dir))
  except OSError:
    return False
  for entry in entries:
    try:
      if entry.is_symlink() or entry.is_file(follow_symlinks=False):
        os.unlink(entry.path)
        removed = True
    except OSError:
      continue
  return removed
