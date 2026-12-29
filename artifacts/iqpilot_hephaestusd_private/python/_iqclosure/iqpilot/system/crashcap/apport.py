# Copyright (c) 2026 IQ.Lvbs. All rights reserved. https://iqlvbs.com/terms
from __future__ import annotations

import os
import re
import shutil
import signal
import subprocess
import tempfile
from collections.abc import Iterable

from iqpilot.common.swaglog import cloudlog
from iqpilot.system.crashcap import fingerprint
from iqpilot.system.crashcap.store import CrashEvent, CrashStore

APPORT_DIR = "/var/crash"
MAX_REPORT_FILE_BYTES = 100_000_000
MAX_BODY_BYTES = 64 * 1024
MAX_DIR_ENTRIES = 1000
RETRACE_TIMEOUT_S = 30
APPORT_MODE = 0o100640
EXCLUDED_SECTIONS = {"CoreDump", "ProcMaps"}
FRAME_ADDRESS = re.compile(r"\s0x[0-9a-fA-F]+")


def read_apport_metadata(lines: Iterable[str]) -> tuple[str, str, str]:
  section = ""
  retained = []
  fields = {}
  for line in lines:
    if line and not line[0].isspace():
      key, separator, value = line.partition(":")
      if separator and key.replace("_", "").isalnum():
        section = key
        if key in {"ExecutablePath", "Signal"}:
          fields[key] = value.strip()
    if section not in EXCLUDED_SECTIONS:
      retained.append(line)
  return "".join(retained), fields.get("ExecutablePath", ""), fields.get("Signal", "")


def retrace(path: str) -> str:
  tool = shutil.which("apport-retrace")
  if tool is None:
    return ""
  try:
    with open(path, errors="replace") as src, tempfile.NamedTemporaryFile("w", suffix=".crash") as tmp:
      tmp.write("Package: iqpilot\n")
      shutil.copyfileobj(src, tmp)
      tmp.flush()
      return subprocess.run([tool, "-s", tmp.name], capture_output=True, text=True, timeout=RETRACE_TIMEOUT_S).stdout
  except (subprocess.SubprocessError, OSError):
    return ""


def crash_function(stacktrace: str) -> str:
  lines = stacktrace.splitlines()
  if len(lines) < 2:
    return "no stacktrace"
  line = next((candidate for candidate in lines if "at talos/" in candidate), lines[1])
  words = [word for word in line.split(" ")[1:] if not word.startswith("0x")]
  return re.sub(r"\(.*?\)", "", " ".join(words)).strip() or "no stacktrace"


def signal_label(raw: str) -> str:
  try:
    return f"{raw} ({signal.Signals(int(raw)).name})"
  except ValueError:
    return raw


def event_from_apport(path: str) -> CrashEvent:
  with open(path, errors="replace") as f:
    contents, executable, raw_signal = read_apport_metadata(f)
  process = executable.removeprefix("/data/openpilot/") or os.path.basename(path)
  stacktrace = retrace(path)
  where = crash_function(stacktrace)
  label = signal_label(raw_signal) if raw_signal else ""
  summary = f"{process} - Signal: {label} - {where}" if label else f"{process} - {where}"
  frames = [FRAME_ADDRESS.sub("", line) for line in stacktrace.splitlines()[1:4]] or [where]
  name = label.split("(")[-1].rstrip(")") if label else "apport"
  body = (stacktrace + "\n\n" + contents)[:MAX_BODY_BYTES]
  return CrashEvent(fingerprint.native_fingerprint(name, [process] + frames), "native", process, summary[:300], body, [],
                    {"Signal": label, "source": "apport"}, 0)


def event_from_tombstone(path: str) -> CrashEvent:
  with open(path, errors="replace") as f:
    text = f.read(MAX_BODY_BYTES)
  lines = [line for line in text.splitlines() if line.strip()]
  head = lines[0][:200] if lines else "empty tombstone"
  return CrashEvent(fingerprint.native_fingerprint("tombstone", lines[:3]), "native", "tombstone", f"tombstone {head}",
                    text, [], {"source": "tombstone"}, 0)


def candidates(directory: str) -> list[tuple[str, os.stat_result]]:
  found = []
  with os.scandir(directory) as entries:
    for _, entry in zip(range(MAX_DIR_ENTRIES), entries, strict=False):
      try:
        stat = entry.stat()
      except OSError:
        continue
      if entry.name.startswith("tombstone") or (entry.name.endswith(".crash") and stat.st_mode == APPORT_MODE):
        found.append((entry.path, stat))
  return found


class ApportWatcher:
  def __init__(self, store: CrashStore, directory: str = APPORT_DIR):
    self.store = store
    self.directory = directory
    self.seen_mtime_ns = -1
    self.failed: set[tuple[str, int]] = set()

  def poll(self) -> int:
    try:
      mtime_ns = os.stat(self.directory).st_mtime_ns
    except OSError:
      self.seen_mtime_ns = -1
      return 0
    if mtime_ns == self.seen_mtime_ns:
      return 0
    self.seen_mtime_ns = mtime_ns
    count = 0
    try:
      found = candidates(self.directory)
    except OSError:
      self.seen_mtime_ns = -1
      return 0
    self.failed.intersection_update({(path, int(stat.st_ctime)) for path, stat in found})
    for path, stat in sorted(found, key=lambda item: item[1].st_ctime):
      key = (path, int(stat.st_ctime))
      if key in self.failed:
        continue
      if stat.st_size > MAX_REPORT_FILE_BYTES:
        cloudlog.error(f"crash report {path} too big, {stat.st_size}. Skipping...")
        self.failed.add(key)
        continue
      try:
        event = event_from_apport(path) if path.endswith(".crash") else event_from_tombstone(path)
        self.store.record(event)
        count += 1
      except Exception:
        cloudlog.exception(f"crash report collection failed: {path}")
        self.failed.add(key)
        continue
      try:
        os.unlink(path)
      except OSError:
        self.failed.add(key)
    return count
