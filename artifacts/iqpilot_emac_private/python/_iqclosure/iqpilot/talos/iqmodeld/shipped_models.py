"""
Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path

MANIFEST_NAME = "shipped_models.json"
MANIFEST_PATH = Path(os.environ.get("IQ_SHIPPED_MODELS_MANIFEST") or Path(__file__).resolve().parent / MANIFEST_NAME)
MANIFEST_IN_CHECKOUT = Path("iqpilot") / "talos" / "iqmodeld" / MANIFEST_NAME
ALERT_KEY = "Offroad_ModelDownload"
FILE_MODE = 0o644
DIR_MODE = 0o755
RUNTIME_USER = "iq"
LEGACY_DIRS = {
  "default": Path("iqpilot") / "talos" / "iqmodeld" / "default_model",
  "dm": Path("iqpilot") / "talos" / "dmonitoringmodeld" / "models",
  "yolox": Path("iqpilot") / "konn3kt" / "sentry",
}
BACKOFF_S = (5, 10, 20, 40, 60)
BACKOFF_SCALE = float(os.environ.get("IQ_MODEL_BACKOFF_SCALE", "1"))
CHUNK = 4 * 1024 * 1024
SEALED_MAGIC = b"MEOWSEAL"
SEALED_HEADER = struct.Struct("<8sIIQQ16s")
KEY_ATTEMPTS = 3
WAITING_FOR_INTERNET = "Waiting for internet to download the driving model"
DOWNLOAD_REFUSED = "The server refused the driving model download. Trying again."
DOWNLOAD_FAILED = "The driving model download failed. Trying again."
NON_DRIVING_ROLES = ("yolox",)
KEY_PROGRAM_ENTRY = "iqpilot_private.konn3kt.models.iqmodelkey_native"
KEY_STATUS_EXITS = {0: "installed", 10: "absent", 11: "refused", 12: "unknown", 13: "unknown"}
KEY_STATUS_TIMEOUT_S = 40.0


class ModelStoreError(RuntimeError):
  pass


class VersionUnusable(RuntimeError):
  pass


def store_root() -> Path:
  from iqpilot.system.hardware.hw import Paths
  return Path(Paths.shipped_model_store())


def load_manifest(path: Path | str | None = None) -> dict[str, dict]:
  with open(path or MANIFEST_PATH) as f:
    return json.load(f)["models"]


def checkout_manifest(checkout: str | os.PathLike) -> Path:
  return Path(checkout) / MANIFEST_IN_CHECKOUT


def entry_path(entry: dict, root: Path | None = None) -> Path:
  return (root or store_root()) / entry["sha256"] / entry["file"]


def required_roles(manifest: dict[str, dict]) -> tuple[str, ...]:
  return tuple(manifest)


def legacy_path(checkout: str | os.PathLike, role: str, entry: dict) -> Path:
  return Path(checkout) / LEGACY_DIRS.get(role, LEGACY_DIRS["dm"]) / entry["file"]


_checkout_verified: dict[tuple, bool] = {}


def checkout_copy_valid(checkout: str | os.PathLike | None, role: str, entry: dict) -> bool:
  if checkout is None:
    return False
  src = legacy_path(checkout, role, entry)
  try:
    st = src.stat()
    if st.st_size != int(entry["size"]):
      return False
    key = (str(src), st.st_size, st.st_mtime_ns, entry["sha256"])
    if key not in _checkout_verified:
      _checkout_verified[key] = _sha256(src) == entry["sha256"]
    return _checkout_verified[key]
  except OSError:
    return False


def resolve(role: str, checkout: str | os.PathLike, root: Path | None = None) -> Path:
  entry = load_manifest()[role]
  stored = entry_path(entry, root)
  legacy = legacy_path(checkout, role, entry)
  return legacy if not stored.is_file() and legacy.is_file() else stored


def _apply_modes(path: Path, mode: int) -> None:
  os.chmod(path, mode)
  if os.geteuid() == 0:
    try:
      import pwd
      owner = pwd.getpwnam(RUNTIME_USER)
      os.chown(path, owner.pw_uid, owner.pw_gid)
    except (KeyError, OSError):
      pass


def _make_dir(path: Path) -> None:
  missing = [p for p in (path, *path.parents) if not p.exists()]
  path.mkdir(parents=True, exist_ok=True)
  for created in missing:
    _apply_modes(created, DIR_MODE)


def _marker(path: Path) -> Path:
  return path.with_name(path.name + ".ok")


def _sha256(path: Path) -> str:
  h = hashlib.sha256()
  with open(path, "rb") as f:
    for chunk in iter(lambda: f.read(CHUNK), b""):
      h.update(chunk)
  return h.hexdigest()


def _fsync_dir(path: Path) -> None:
  fd = os.open(path, os.O_RDONLY)
  try:
    os.fsync(fd)
  finally:
    os.close(fd)


def _marker_matches(marker: Path, st: os.stat_result) -> bool:
  try:
    recorded = json.loads(marker.read_text())
  except (OSError, ValueError):
    return False
  return isinstance(recorded, dict) and recorded.get("size") == st.st_size and recorded.get("mtime_ns") == st.st_mtime_ns


def _write_marker(marker: Path, text: str) -> None:
  tmp = marker.with_name(f"{marker.name}.{os.getpid()}.tmp")
  try:
    with open(tmp, "w") as f:
      f.write(text)
      f.flush()
      os.fsync(f.fileno())
    _apply_modes(tmp, FILE_MODE)
    os.replace(tmp, marker)
    _fsync_dir(marker.parent)
  except OSError as error:
    tmp.unlink(missing_ok=True)
    _warn(f"model store: marker not written: {error}")


def is_present(entry: dict, root: Path | None = None, full: bool = False) -> bool:
  path = entry_path(entry, root)
  try:
    st = path.stat()
    if st.st_size != int(entry["size"]) or st.st_nlink > 1:
      return False
    marker = _marker(path)
    if not full and marker.is_file() and _marker_matches(marker, st):
      return True
    if _sha256(path) != entry["sha256"]:
      return False
    _write_marker(marker, json.dumps({"size": st.st_size, "mtime_ns": st.st_mtime_ns}))
    return True
  except (OSError, ValueError):
    return False


def broker_fetch(entry: dict, dst: Path, progress=None) -> None:
  from iqpilot.common import device_update
  if device_update.forwarder_installed():
    device_update.fetch_model_file(entry["sha256"], int(entry["size"]), str(dst), progress)
    return
  from iqpilot.talos.iqmodeld.model_bundle_downloader import download_lfs_bundle
  try:
    download_lfs_bundle([{"oid": entry["sha256"], "size": int(entry["size"])}], str(dst), entry["sha256"], int(entry["size"]), progress)
  except RuntimeError as error:
    text = str(error)
    if re.search(r"\b4\d\d Client Error", text):
      raise device_update.DownloadRefused(text) from error
    if "Max retries exceeded" in text or "timed out" in text:
      raise device_update.ServerUnreachable(text) from error
    raise


default_fetch = broker_fetch


def download(entry: dict, fetch=default_fetch, root: Path | None = None, progress=None) -> Path:
  dst = entry_path(entry, root)
  _make_dir(dst.parent)
  tmp = dst.with_name(dst.name + ".download")
  try:
    tmp.unlink()
  except FileNotFoundError:
    pass
  fetch(entry, tmp, progress)
  if not tmp.is_file() or tmp.stat().st_size != int(entry["size"]) or _sha256(tmp) != entry["sha256"]:
    try:
      tmp.unlink()
    except OSError:
      pass
    raise ModelStoreError(f"{entry['file']}: downloaded bytes fail sha256 verification")
  with open(tmp, "rb") as f:
    os.fsync(f.fileno())
  _apply_modes(tmp, FILE_MODE)
  os.replace(tmp, dst)
  _fsync_dir(dst.parent)
  is_present(entry, root, full=True)
  return dst


def ensure(roles, manifest: dict | None = None, fetch=default_fetch, root: Path | None = None, attempts: int = 1,
           progress=None, sleep=None, failure=None) -> list[str]:
  sleep = sleep or (lambda seconds: time.sleep(seconds * BACKOFF_SCALE))
  manifest = manifest or load_manifest()
  missing = [r for r in roles if not is_present(manifest[r], root)]
  reasons: dict[str, str] = {}
  for attempt in range(attempts):
    for role in list(missing):
      try:
        download(manifest[role], fetch, root, (lambda frac, r=role: progress(r, frac)) if progress else None)
        missing.remove(role)
      except Exception as e:
        reasons[role] = str(e)[:160]
        if failure is not None:
          failure(role, e)
    if not missing:
      return []
    if attempt + 1 < attempts:
      sleep(BACKOFF_S[min(attempt, len(BACKOFF_S) - 1)])
  return [f"{r}: {manifest[r]['file']} unavailable ({reasons.get(r, 'unknown')})" for r in missing]


def seed_from_checkout(checkout: str | os.PathLike, manifest: dict[str, dict] | None = None, root: Path | None = None) -> list[str]:
  manifest = manifest or load_manifest()
  seeded = []
  for role, entry in manifest.items():
    if is_present(entry, root):
      continue
    src = legacy_path(checkout, role, entry)
    try:
      if not src.is_file() or src.stat().st_size != int(entry["size"]) or _sha256(src) != entry["sha256"]:
        continue
      dst = entry_path(entry, root)
      _make_dir(dst.parent)
      tmp = dst.with_name(dst.name + ".download")
      try:
        tmp.unlink()
      except FileNotFoundError:
        pass
      shutil.copyfile(src, tmp)
      _apply_modes(tmp, FILE_MODE)
      with open(tmp, "rb") as f:
        os.fsync(f.fileno())
      os.replace(tmp, dst)
      _fsync_dir(dst.parent)
      if is_present(entry, root, full=True):
        seeded.append(role)
    except OSError:
      continue
  return seeded


def referenced_digests(checkouts) -> set[str]:
  keep = set()
  for checkout in checkouts:
    try:
      keep.update(e["sha256"] for e in load_manifest(checkout_manifest(checkout)).values())
    except (OSError, ValueError, KeyError):
      continue
  return keep


def collect_garbage(checkouts, root: Path | None = None) -> list[str]:
  root = root or store_root()
  keep = referenced_digests(checkouts) | {e["sha256"] for e in load_manifest().values()}
  removed = []
  try:
    entries = list(root.iterdir())
  except OSError:
    return removed
  for entry in entries:
    if not entry.is_dir() or entry.name in keep:
      continue
    shutil.rmtree(entry, ignore_errors=True)
    removed.append(entry.name)
  return removed


def _unsatisfied(manifest: dict, checkout, root) -> list[str]:
  return [r for r in required_roles(manifest) if not is_present(manifest[r], root) and not checkout_copy_valid(checkout, r, manifest[r])]


def stage_for_checkout(checkout: str, fetch=default_fetch, root: Path | None = None, attempts: int = 3,
                       sleep=time.sleep) -> None:
  path = checkout_manifest(checkout)
  if not path.is_file():
    return
  manifest = load_manifest(path)
  try:
    seed_from_checkout(checkout, manifest, root)
  except Exception:
    pass
  failed = ensure(_unsatisfied(manifest, checkout, root), manifest, fetch, root, attempts, sleep=sleep)
  if failed:
    raise ModelStoreError("models for the staged slot are not available: " + "; ".join(failed))


def sealed_key_id(path: str | os.PathLike) -> str | None:
  try:
    with open(path, "rb") as f:
      head = f.read(SEALED_HEADER.size)
  except OSError:
    return None
  if len(head) != SEALED_HEADER.size or not head.startswith(SEALED_MAGIC):
    return None
  return SEALED_HEADER.unpack(head)[5].hex()


def _provision_key(key_id: str) -> bool:
  from iqpilot.talos.iqmodeld.models import iqc
  return bool(iqc.provision_key(key_id))


def provision_keys_for_checkout(checkout: str | os.PathLike, provision=_provision_key, root: Path | None = None,
                                attempts: int = KEY_ATTEMPTS, sleep=time.sleep) -> list[str]:
  try:
    manifest = load_manifest(checkout_manifest(checkout))
  except (OSError, ValueError, KeyError):
    return []
  key_ids: dict[str, str] = {}
  for role, entry in manifest.items():
    stored = entry_path(entry, root)
    key_id = sealed_key_id(stored if stored.is_file() else legacy_path(checkout, role, entry))
    if key_id is not None:
      key_ids.setdefault(key_id, entry["file"])
  failed = []
  for key_id, name in key_ids.items():
    for attempt in range(attempts):
      try:
        if provision(key_id):
          break
      except Exception:
        pass
      if attempt + 1 < attempts:
        sleep(BACKOFF_S[min(attempt, len(BACKOFF_S) - 1)] * BACKOFF_SCALE)
    else:
      failed.append(f"{name}: key {key_id} not installed")
  return failed


def key_state(key_id: str) -> str:
  from iqpilot.common.basedir import BASEDIR
  from iqpilot.system.proprietary_runtime.runtime_paths import preferred_runner_path
  env = {name: value for name, value in os.environ.items() if not name.startswith("IQ_MODEL_KEY_")}
  env["IQ_MODEL_KEY_STATUS"] = key_id
  command = [str(preferred_runner_path()), "--bundle", "iqpilot_hephaestusd_private", "--mode", "native-exec",
             "--entry", KEY_PROGRAM_ENTRY, "--daemon-name", "iqmodelkey"]
  try:
    code = subprocess.run(command, cwd=os.path.join(BASEDIR, ".iqpilot-runtime-root"), env=env, check=False, capture_output=True,
                          timeout=KEY_STATUS_TIMEOUT_S).returncode
  except (OSError, subprocess.SubprocessError):
    return "unknown"
  return KEY_STATUS_EXITS.get(code, "unknown")


def driving_keys(checkout: str | os.PathLike, root: Path | None = None) -> dict[str, str]:
  listing = checkout_manifest(checkout)
  if not listing.is_file():
    if listing.with_name("shipped_models.py").is_file():
      raise VersionUnusable("its model list is missing")
    return {}
  keys: dict[str, str] = {}
  try:
    manifest = load_manifest(listing)
    if "default" not in manifest:
      raise VersionUnusable("its model list has no built-in driving model")
    for role, entry in manifest.items():
      if role in NON_DRIVING_ROLES:
        continue
      if is_present(entry, root):
        path = entry_path(entry, root)
      elif checkout_copy_valid(checkout, role, entry):
        path = legacy_path(checkout, role, entry)
      else:
        raise VersionUnusable(f"{entry['file']} is missing or damaged")
      key_id = sealed_key_id(path)
      if key_id is not None:
        keys.setdefault(key_id, entry["file"])
      else:
        with open(path, "rb") as model:
          if model.read(len(SEALED_MAGIC)) == SEALED_MAGIC:
            raise VersionUnusable(f"{entry['file']} has no key id")
  except (FileNotFoundError, ValueError, KeyError, TypeError, AttributeError) as err:
    raise VersionUnusable(f"its model list cannot be read: {err}") from err
  return keys


def missing_driving_keys(checkout: str | os.PathLike, state=key_state, provision=_provision_key,
                         root: Path | None = None) -> list[tuple[str, str]]:
  missing = []
  for key_id, name in driving_keys(checkout, root).items():
    current = state(key_id)
    if current == "installed":
      continue
    cause = f"key program says {current}, fetch returned no key"
    try:
      if provision(key_id):
        continue
    except Exception as err:
      cause = f"key program says {current}, fetch failed: {type(err).__name__}: {err}"
    missing.append((f"{name}: key {key_id} not installed ({cause})", current))
  return missing


def lacks_a_driving_key(checkout: str | os.PathLike, state=key_state, root: Path | None = None) -> bool:
  return any(state(key_id) in ("absent", "refused") for key_id in driving_keys(checkout, root))


def _show(text: str | None) -> None:
  try:
    from iqpilot.talos.talosd.alertmanager import set_offroad_alert
    set_offroad_alert(ALERT_KEY, text is not None, text)
  except Exception:
    pass


def _populate_in_background(checkout, manifest, fetch, root) -> None:
  def work():
    try:
      seed_from_checkout(checkout, manifest, root)
      ensure([r for r in required_roles(manifest) if not is_present(manifest[r], root)], manifest, fetch, root, 1)
    except Exception:
      pass
  threading.Thread(target=work, name="model-store-populate", daemon=True).start()


def _warn(text: str) -> None:
  try:
    from iqpilot.common.swaglog import cloudlog
    cloudlog.warning(text)
  except Exception:
    pass


def download_status(errors: list[Exception]) -> str:
  from iqpilot.common.device_update import DownloadRefused, ServerUnreachable
  if any(isinstance(e, DownloadRefused) for e in errors):
    return DOWNLOAD_REFUSED
  return WAITING_FOR_INTERNET if all(isinstance(e, ServerUnreachable) for e in errors) else DOWNLOAD_FAILED


def heal_at_boot(checkout: str | os.PathLike | None = None, fetch=default_fetch, root: Path | None = None, sleep=time.sleep,
                 max_rounds: int | None = None, show=_show, background=None) -> bool:
  manifest = load_manifest()
  if checkout is not None:
    try:
      seed_from_checkout(checkout, manifest, root)
    except Exception:
      pass
  needed = _unsatisfied(manifest, checkout, root)
  if not needed:
    if any(not is_present(manifest[r], root) for r in manifest):
      if background is None:
        _populate_in_background(checkout, manifest, fetch, root)
      else:
        background(lambda: _populate_in_background(checkout, manifest, fetch, root))
    return True
  rounds = 0
  while True:
    errors: list[Exception] = []

    def failure(role: str, error: Exception, errors=errors) -> None:
      errors.append(error)
      _warn(f"model store: {role} not downloaded: {error}")

    show("Downloading driving model... 0%")
    failed = ensure(needed, manifest, fetch, root, 1,
                    lambda role, frac: show(f"Downloading driving model... {int(frac * 100)}%"), sleep, failure)
    if not failed:
      show(None)
      return True
    show(download_status(errors))
    rounds += 1
    if max_rounds is not None and rounds >= max_rounds:
      return False
    sleep(BACKOFF_S[min(rounds - 1, len(BACKOFF_S) - 1)])


def install_cli() -> int:
  try:
    from iqpilot.konn3kt.registration import register
    register()
  except Exception:
    pass
  manifest = load_manifest()
  checkout = Path(__file__).resolve().parents[3]
  seed_from_checkout(checkout, manifest)
  failed = ensure(required_roles(manifest), manifest, attempts=len(BACKOFF_S) + 1,
                  progress=lambda role, frac: print(f"PROGRESS {role} {int(frac * 100)}", flush=True))
  for line in failed:
    print(f"ERROR {line}", flush=True)
  return 1 if failed else 0


if __name__ == "__main__":
  sys.exit(install_cli())
