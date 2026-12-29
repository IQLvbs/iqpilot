# Copyright (c) 2026 IQ.Lvbs. All rights reserved. https://iqlvbs.com/terms
from __future__ import annotations

import os
import re
import shutil
import signal
import subprocess
import threading
import time

from iqpilot.system.crashcap import apport, fingerprint
from iqpilot.system.crashcap.store import CrashEvent, CrashStore

NATIVE_MAGIC = "IQCRASH1"
MAX_NATIVE_FILES = 64
MAX_REPORT_BYTES = 64 * 1024
REJECTED_REPORT = "rejected_report"
SYMBOLIZE_TIMEOUT_S = 8.0
TICK_S = 5.0
FLUSH_CHECK_S = 60.0


def signal_label(number: int) -> str:
  try:
    return f"{number} ({signal.Signals(number).name})"
  except ValueError:
    return str(number)


def _alive(pid: int) -> bool:
  if pid <= 0:
    return False
  try:
    os.kill(pid, 0)
    return True
  except ProcessLookupError:
    return False
  except PermissionError:
    return True


def parse_native_report(text: str) -> dict | None:
  lines = text.splitlines()
  if not lines or lines[0].strip() != NATIVE_MAGIC:
    return None
  fields: dict[str, str] = {}
  frames: list[str] = []
  in_frames = False
  for line in lines[1:]:
    if in_frames:
      if line.strip():
        frames.append(line.strip())
    elif line.strip() == "frames":
      in_frames = True
    elif "=" in line:
      key, value = line.split("=", 1)
      fields[key] = value
  return {"fields": fields, "frames": frames}


SYSTEM_MODULE = re.compile(r"(?:^|/)(?:libc|libm|libstdc\+\+|libgcc_s|libpthread|ld-linux[^/]*)[^/]*\.so|vdso")


def meaningful_frames(frames: list[str]) -> list[str]:
  index = 0
  while index < len(frames) and SYSTEM_MODULE.search(frames[index]):
    index += 1
  return frames[index:] or frames


def symbolize(frames: list[str], timeout: float = SYMBOLIZE_TIMEOUT_S) -> list[str]:
  tool = shutil.which("addr2line")
  deadline = time.monotonic() + timeout
  out = []
  for index, frame in enumerate(frames):
    module, _, rest = frame.partition("|")
    symbol = rest.strip()
    if not symbol and tool and "+0x" in module and os.path.isfile(module.split("+0x")[0]) and time.monotonic() < deadline:
      path, offset = module.split("+0x", 1)
      try:
        result = subprocess.run([tool, "-f", "-C", "-e", path, "0x" + offset], capture_output=True, text=True,
                                timeout=max(0.5, deadline - time.monotonic()))
        lines = result.stdout.splitlines()
        if lines and lines[0] != "??":
          symbol = lines[0] + (f" {lines[1]}" if len(lines) > 1 and lines[1] != "??:0" else "")
      except (subprocess.SubprocessError, OSError):
        pass
    out.append(f"#{index} {module}" + (f" ({symbol})" if symbol else ""))
  return out


def event_from_native(parsed: dict, extra_context: list[str] | None = None) -> CrashEvent:
  fields = parsed["fields"]
  number = int(fields.get("signal", "0") or 0)
  raw = [f for f in parsed["frames"][1:] if "__kernel_rt_sigreturn" not in f]
  frames = symbolize(raw)
  key_frames = meaningful_frames(frames)
  label = signal_label(number)
  name = signal.Signals(number).name if number in {s.value for s in signal.Signals} else str(number)
  process = fields.get("process", "unknown")
  extra = {"Signal": label, "pid": fields.get("pid", "0"), "fault_addr": fields.get("addr", "")}
  if fields.get("assert"):
    extra["assert"] = fields["assert"][:300]
  top = key_frames[0] if key_frames else "no backtrace"
  return CrashEvent(fingerprint.native_fingerprint(name, key_frames), "native", process, f"{process} {label} {top}"[:300],
                    "\n".join(frames) or "no backtrace", extra_context or [], extra, int(fields.get("pid", "0") or 0))


def event_from_fault_file(path: str, text: str) -> CrashEvent | None:
  lines = [line for line in text.splitlines() if line.strip()]
  if not lines:
    return None
  base = os.path.basename(path).rsplit(".", 2)
  process = base[0] if len(base) == 3 else "unknown"
  pid = int(base[1]) if len(base) == 3 and base[1].isdigit() else 0
  start = next((i for i, line in enumerate(lines) if line.startswith("Current thread")), 0)
  frames = [line.strip() for line in lines[start:] if line.strip().startswith("File ")][:12]
  keys = [fingerprint.short_path(f.split('"')[1]) + ":" + f.rsplit(" in ", 1)[-1] for f in frames[:3] if '"' in f]
  fp = fingerprint.native_fingerprint(lines[0][:80], [f"({k})" for k in keys])
  return CrashEvent(fp, "native", process, lines[0][:300], text[:MAX_REPORT_BYTES], [],
                    {"Signal": lines[0][:80], "pid": str(pid)}, pid)


def ingest_native_dir(store: CrashStore) -> int:
  directory = store.config.native_dir
  count = 0
  try:
    entries = sorted(os.scandir(directory), key=lambda e: e.stat().st_mtime)
  except OSError:
    return 0
  for index, entry in enumerate(entries):
    if not entry.is_file():
      continue
    name = entry.name
    try:
      if index >= MAX_NATIVE_FILES and name.endswith((".crash", ".fault")):
        os.unlink(entry.path)
        continue
      if name.endswith(".crash"):
        with open(entry.path, errors="replace") as f:
          text = f.read(MAX_REPORT_BYTES)
        parsed = parse_native_report(text)
        if parsed is not None:
          store.record(event_from_native(parsed))
          count += 1
        os.unlink(entry.path)
      elif name.endswith(".fault"):
        parts = name.rsplit(".", 2)
        pid = int(parts[1]) if len(parts) == 3 and parts[1].isdigit() else 0
        if _alive(pid):
          continue
        if entry.stat().st_size == 0:
          os.unlink(entry.path)
          continue
        with open(entry.path, errors="replace") as f:
          event = event_from_fault_file(entry.path, f.read(MAX_REPORT_BYTES))
        if event is not None:
          store.record(event)
          count += 1
        os.unlink(entry.path)
    except OSError:
      continue
    except ValueError:
      try:
        os.replace(entry.path, os.path.join(store.config.state_dir, REJECTED_REPORT))
      except OSError:
        os.unlink(entry.path)
  return count


def report_exit(store: CrashStore, process: str, exitcode: int, pid: int = 0, uptime_s: float = 0.0,
                context: list[str] | None = None) -> str | None:
  if exitcode == 0 or (pid and store.recorded_pid(pid)):
    return None
  if exitcode < 0:
    label = signal_label(-exitcode)
    kind = "exit_signal"
    extra = {"Signal": label}
  else:
    label = f"exit code {exitcode}"
    kind = "exit_code"
    extra = {"exit_code": str(exitcode)}
  extra["uptime_s"] = f"{uptime_s:.0f}"
  summary = f"{process} terminated with {label}"
  lines = list(context or [])
  body = "\n".join([summary, *lines]) if lines else summary
  event = CrashEvent(fingerprint.exit_fingerprint(process, exitcode), kind, process, summary, body, lines, extra, pid)
  return store.record(event)


class Collector:
  def __init__(self, store: CrashStore):
    self.store = store
    self.apport = apport.ApportWatcher(store)
    self._last_flush = 0.0

  def tick(self) -> None:
    ingest_native_dir(self.store)
    self.apport.poll()
    now = time.monotonic()
    if now - self._last_flush >= FLUSH_CHECK_S:
      self._last_flush = now
      self.store.flush_due()

  def run_forever(self) -> None:
    while True:
      try:
        self.tick()
      except Exception:
        pass
      time.sleep(TICK_S)

  def start(self) -> threading.Thread:
    thread = threading.Thread(target=self.run_forever, name="iq_crashcollector", daemon=True)
    thread.start()
    return thread
