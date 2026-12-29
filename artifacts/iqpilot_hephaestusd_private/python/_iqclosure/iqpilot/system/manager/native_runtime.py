# Copyright (c) 2026 IQ.Lvbs. All rights reserved. https://iqlvbs.com/terms
from __future__ import annotations

import json
import os
import stat
from pathlib import Path

VERIFIED_LOADER_LIBRARY = Path("/usr/libexec/iqpilot/libiq_verified_loader.so")
BUNDLE_RUNNER = Path("/usr/libexec/iqpilot/iqpilot_bundle_runner")
NATIVE_EXEC_MARKER = b"native-exec"
FALLBACK_PARAM = "NativeFallback"
FALLBACK_ALERT = "Offroad_NativeFallback"
OS_VERSION_FILE = Path("/VERSION")
IDENTITY_DIR = Path("/run/iq-identity")
DAEMON_LAUNCHER = Path("/usr/iq/iqpilot_daemon.sh")
SV_ROOT = Path("/etc/sv")
DAEMON_LAUNCHER_MARKER = b"NATIVE_ENTRY"
SEALED_STATE = "sealed_state"
CONTROLS_PROCESS = "iqhecated"
OPTIONAL_PROCESSES = frozenset({
  "iqreasond", "iqegpumodeld", "maciqmodeld", "egpu_prefetch", "iqlfgd", "iqsentryd", "canlived",
  "webrtcd", "tailnetd", "mapd_manager", "iqoffroadd", "backup_manager_k3", "iqtelemetryd",
  "navd", "iqmapd", "iqvd", "k3wgd",
})
EXEC_FAILURES = {126: "could not be executed", 127: "could not load its shared libraries"}

BUILT = "built"
VERIFIED_LOADER = "verified-loader"
NATIVE_EXEC = "native-exec"

NATIVE_PROCESSES = {
  "loggerd": BUILT,
  "encoderd": BUILT,
  "stream_encoderd": BUILT,
  "iqhestiad": BUILT,
  "pandad": BUILT,
  "dmonitoringmodeld": BUILT,
  "camerad": BUILT,
  "soundd": BUILT,
  "iqlocalizerd": BUILT,
  "dmonitoringd": BUILT,
  "qcomgpsd": BUILT,
  "phonegpsd": BUILT,
  "plannerd": BUILT,
  "radard": BUILT,
  "bridge": BUILT,
  "webrtcd": BUILT,
  "iqlocd": BUILT,
  "mapd_manager": BUILT,
  "tailnetd": BUILT,
  "ubloxd": BUILT,
  "pigeond": BUILT,
  "canlived": BUILT,
  "hardwared": BUILT,
  "egpu_prefetch": BUILT,
  "modeld_selector": BUILT,
  "iqonroad": BUILT,
  "iqhecated": VERIFIED_LOADER,
  "iqmodeld": NATIVE_EXEC,
  "navd": NATIVE_EXEC,
  "iqmapd": NATIVE_EXEC,
  "iqvd": NATIVE_EXEC,
  "iquploaderd": NATIVE_EXEC,
  "k3wgd": NATIVE_EXEC,
  "iqlfgd": NATIVE_EXEC,
  "iqtelemetryd": NATIVE_EXEC,
  "iqsentryd": NATIVE_EXEC,
  "iqoffroadd": NATIVE_EXEC,
  "models_manager": NATIVE_EXEC,
  "backup_manager_k3": NATIVE_EXEC,
  "maciqmodeld": NATIVE_EXEC,
  "uihome": BUILT,
}

SV_NATIVE_DAEMONS: dict[str, tuple[str, str]] = {
  "manage_hephaestusd": ("iqpilot_hephaestusd_private", "iqpilot_private.konn3kt.hephaestus.hephaestusd_native"),
  "k3wgd": ("iqpilot_hephaestusd_private", "iqpilot_private.konn3kt.hephaestus.k3wgd_native"),
  "iqwgd": ("iqpilot_hephaestusd_private", "iqpilot_private.konn3kt.hephaestus.wireguardd_native"),
  "flockd": ("iqpilot_hephaestusd_private", "iqpilot_private.konn3kt.flockd.flockd_native"),
  "ble_transportd": ("iqpilot_hephaestusd_private", "iqpilot_private.konn3kt.hephaestus.ble_transportd_native"),
}

SV_SERVICE_DIRS = {"manage_hephaestusd": "hephaestusd", "ble_transportd": "ble-transportd"}


def loader_problem(library: Path = VERIFIED_LOADER_LIBRARY, owner: int = 0) -> str | None:
  try:
    info = library.lstat()
  except FileNotFoundError:
    return f"{library} is missing"
  except OSError as e:
    return f"{library} is unreadable ({e.strerror})"
  if stat.S_ISLNK(info.st_mode):
    return f"{library} is a symlink"
  if not stat.S_ISREG(info.st_mode):
    return f"{library} is not a regular file"
  if info.st_uid != owner:
    return f"{library} is owned by uid {info.st_uid}, not {owner}"
  if info.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
    return f"{library} is group or world writable"
  return None


def runner_problem(runner: Path = BUNDLE_RUNNER) -> str | None:
  try:
    image = runner.read_bytes()
  except FileNotFoundError:
    return f"{runner} is missing"
  except OSError as e:
    return f"{runner} is unreadable ({e.strerror})"
  if NATIVE_EXEC_MARKER not in image:
    return f"{runner} predates native-exec"
  return None


def launcher_problem(script: Path = DAEMON_LAUNCHER) -> str | None:
  try:
    if script.is_symlink():
      return f"{script} is a symlink"
    text = script.read_bytes()
  except FileNotFoundError:
    return f"{script} is missing"
  except OSError as e:
    return f"{script} is unreadable ({e.strerror})"
  if DAEMON_LAUNCHER_MARKER not in text:
    return "IQ.OS predates native private daemons"
  return None


def manifest_entries(root: str | os.PathLike | None) -> dict:
  if root is None:
    return {}
  path = Path(root) / "manifest.json"
  try:
    if path.is_symlink():
      return {}
    manifest = json.loads(path.read_text(encoding="utf-8"))
  except (OSError, ValueError):
    return {}
  runtime = manifest.get("runtime") if isinstance(manifest, dict) else None
  entries = runtime.get("entries") if isinstance(runtime, dict) else None
  return entries if isinstance(entries, dict) else {}


def bundle_entry_problem(bundle: str, entry: str, root: str | os.PathLike | None) -> str | None:
  if root is None:
    return f"{bundle} is not installed"
  found = manifest_entries(root).get(entry)
  if not isinstance(found, dict) or found.get("type") != NATIVE_EXEC:
    return f"{bundle} has no native entry {entry.rsplit('.', 1)[-1]}"
  return None


def native_exec_problem(bundle: str, entry: str, root: str | os.PathLike | None, runner: Path = BUNDLE_RUNNER) -> str | None:
  return runner_problem(runner) or bundle_entry_problem(bundle, entry, root)


def _run_script(services: Path, name: str) -> Path:
  return services / SV_SERVICE_DIRS.get(name, name) / "run"


def run_script_problem(script: Path, entry: str) -> str | None:
  try:
    text = script.read_bytes()
  except OSError as e:
    return f"{script} is unreadable ({e.strerror})"
  if entry.encode() not in text:
    return f"{script} does not pass {entry.rsplit('.', 1)[-1]} to the daemon launcher"
  return None


def sv_daemon_fallbacks(root_of, runner: Path = BUNDLE_RUNNER, script: Path = DAEMON_LAUNCHER,
                        daemons: dict[str, tuple[str, str]] | None = None, services: Path = SV_ROOT) -> dict[str, str]:
  table = {name: row for name, row in (SV_NATIVE_DAEMONS if daemons is None else daemons).items() if _run_script(services, name).is_file()}
  if not table:
    return {}
  shared = launcher_problem(script) or runner_problem(runner)
  reasons = {}
  for name, (bundle, entry) in sorted(table.items()):
    problem = shared or run_script_problem(_run_script(services, name), entry) or bundle_entry_problem(bundle, entry, root_of(bundle))
    if problem:
      reasons[name] = f"{problem}, so {name} cannot start"
  return reasons


def requirement_fallbacks(names, loader: str | None, runner: str | None) -> dict[str, str]:
  problems = {VERIFIED_LOADER: loader, NATIVE_EXEC: runner}
  return {name: problems[NATIVE_PROCESSES[name]] for name in names if problems.get(NATIVE_PROCESSES.get(name, BUILT))}


def fallback_reasons(native_controlsd: bool, library: Path = VERIFIED_LOADER_LIBRARY, process: str = "controlsd",
                     degraded: str = "") -> dict[str, str]:
  if native_controlsd:
    return {}
  reason = loader_problem(library) or f"native {process} was not selected"
  return {process: f"{reason}, {degraded}" if degraded else reason}


LINKAGE_FAILURE = "which this IQ.OS does not provide on the loader path"
EXEC_FAILURE = "exited on start"
START_FAILURE = "keeps dying right after start"
START_FAILURE_WINDOW_S = 30.0
START_FAILURE_LIMIT = 3


def linkage_problem(binary: Path, resolver) -> str | None:
  missing = resolver.unresolved(binary)
  if not missing:
    return None
  return f"{binary.name} needs {', '.join(missing)}, {LINKAGE_FAILURE}"


def exec_failure_reason(name: str, exitcode: int | None) -> str | None:
  what = EXEC_FAILURES.get(exitcode) if isinstance(exitcode, int) else None
  return f"{name} {EXEC_FAILURE} with {exitcode}: it {what}" if what else None


def start_failure_reason(name: str, exitcode: int, exits: int) -> str:
  how = f"signal {-exitcode}" if exitcode < 0 else f"exit code {exitcode}"
  return f"{name} {START_FAILURE}: {exits} exits within {START_FAILURE_WINDOW_S:.0f}s of starting, last with {how}"


def is_fatal(reason: str) -> bool:
  return LINKAGE_FAILURE in reason or EXEC_FAILURE in reason or START_FAILURE in reason


def runtime_reasons(reasons: dict[str, str]) -> dict[str, str]:
  return {name: reason for name, reason in reasons.items() if name not in OPTIONAL_PROCESSES or START_FAILURE not in reason}


def recorded_reasons(params) -> dict[str, str]:
  try:
    record = params.get(FALLBACK_PARAM)
  except Exception:
    return {}
  processes = record.get("processes") if isinstance(record, dict) else None
  return {k: v for k, v in processes.items() if isinstance(k, str) and isinstance(v, str)} if isinstance(processes, dict) else {}


def record_exec_failure(params, name: str, exitcode: int | None, versions: dict[str, str], log, set_alert) -> bool:
  reason = exec_failure_reason(name, exitcode)
  if reason is None:
    return False
  return record_native_failure(params, name, reason, versions, log, set_alert)


def record_native_failure(params, name: str, reason: str, versions: dict[str, str], log, set_alert) -> bool:
  reasons = recorded_reasons(params)
  if reasons.get(name) == reason:
    return False
  reasons[name] = reason
  report(params, reasons, versions, log, set_alert)
  return True


def controls_unavailable(record) -> str | None:
  processes = record.get("processes") if isinstance(record, dict) else None
  reason = processes.get(CONTROLS_PROCESS) if isinstance(processes, dict) else None
  return reason if isinstance(reason, str) and is_fatal(reason) else None


def identity_problem(directory: Path = IDENTITY_DIR) -> str | None:
  if directory.is_dir():
    return None
  return f"{directory} is missing, so sealed modem state stays read-only until IQ.OS is updated"


def os_versions(version_file: Path = OS_VERSION_FILE) -> dict[str, str]:
  try:
    current = version_file.read_text().strip()
  except OSError:
    current = ""
  return {"os": current, "expected_os": os.environ.get("AGNOS_VERSION", "")}


def report(params, reasons: dict[str, str], versions: dict[str, str], log, set_alert) -> None:
  if not reasons:
    params.remove(FALLBACK_PARAM)
    set_alert(FALLBACK_ALERT, False)
    return
  record = {"processes": dict(sorted(reasons.items())), **versions}
  params.put(FALLBACK_PARAM, record)
  log.event("native fallback", error=True, **record)
  shown = runtime_reasons(reasons)
  if not shown:
    set_alert(FALLBACK_ALERT, False)
    return
  names = ", ".join(sorted(shown))
  detail = f"{names}: {'; '.join(shown[name] for name in sorted(shown))}"
  if versions.get("os") and versions.get("expected_os") and versions["os"] != versions["expected_os"]:
    detail += f"; running {versions['os']}, this release needs {versions['expected_os']}"
  set_alert(FALLBACK_ALERT, True, detail[:300])
