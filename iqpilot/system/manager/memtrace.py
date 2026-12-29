# Copyright (c) 2026 IQ.Lvbs. All rights reserved. https://iqlvbs.com/terms
import os
import threading
import time

from iqpilot.system.hardware.dev_bench import DEV_DIR, dev_flag_allowed

FLAG_NAME = "mem_trace"
OUT_DIR = "/tmp/iq_mem"
INTERVAL_S = 5.0
SMAPS_ROLLUP = "/proc/self/smaps_rollup"


def flag_present(dev_dir: str = DEV_DIR) -> bool:
  return os.path.exists(os.path.join(dev_dir, FLAG_NAME))


def write_snapshot(name: str, out_dir: str = OUT_DIR, source: str = SMAPS_ROLLUP) -> None:
  with open(source, encoding="utf8") as fh:
    body = fh.read()
  os.makedirs(out_dir, exist_ok=True)
  tmp = os.path.join(out_dir, f".{name}.tmp")
  with open(tmp, "w", encoding="utf8") as fh:
    fh.write(f"name {name}\npid {os.getpid()}\ntime {time.time():.3f}\n{body}")
  os.replace(tmp, os.path.join(out_dir, name))


def _loop(name: str, out_dir: str, source: str, interval: float, stop: threading.Event) -> None:
  while not stop.is_set():
    try:
      write_snapshot(name, out_dir, source)
    except OSError:
      pass
    stop.wait(interval)


def start_if_enabled(name: str, dev_dir: str = DEV_DIR, out_dir: str = OUT_DIR, source: str = SMAPS_ROLLUP,
                     interval: float = INTERVAL_S, params=None,
                     stop: threading.Event | None = None) -> threading.Thread | None:
  if not flag_present(dev_dir) or not dev_flag_allowed(params):
    return None
  stop = stop if stop is not None else threading.Event()
  thread = threading.Thread(target=_loop, args=(name, out_dir, source, interval, stop), name="memtrace", daemon=True)
  thread.start()
  return thread
