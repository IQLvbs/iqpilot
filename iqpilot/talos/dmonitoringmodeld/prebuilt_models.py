#!/usr/bin/env python3
"""
Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms
"""
import hashlib
import json
import sys
from pathlib import Path

BASEDIR = Path(__file__).resolve().parents[3]
CHECK_PATH = Path(__file__).resolve().parent / 'models' / 'prebuilt_check.json'
LFS_POINTER = b"version https://git-lfs.github.com/spec/v1"
SHIPPED_MODELS = (
  "iqpilot/talos/dmonitoringmodeld/models/dmonitoring_model.meow",
  "iqpilot/talos/dmonitoringmodeld/models/dmonitoring_model_raw_ar_ox.meow",
  "iqpilot/talos/dmonitoringmodeld/models/dmonitoring_model_raw_os.meow",
  "iqpilot/talos/dmonitoringmodeld/models/dmonitoring_model_metadata.pkl",
  "iqpilot/konn3kt/sentry/yolox_nano.meow",
  "iqpilot/talos/iqmodeld/default_model/novaspark.meow",
)
STORED_PREFIX = "store:"


def file_sha256(path: Path) -> str:
  h = hashlib.sha256()
  with open(path, 'rb') as f:
    for chunk in iter(lambda: f.read(1 << 20), b''):
      h.update(chunk)
  return h.hexdigest()


def shipped_models() -> list[str]:
  return list(SHIPPED_MODELS)


def stored_models() -> dict[str, dict]:
  try:
    from iqpilot.talos.iqmodeld import shipped_models
  except ImportError:
    with open(BASEDIR / "iqpilot/talos/iqmodeld/shipped_models.json") as f:
      return json.load(f)["models"]
  return shipped_models.load_manifest()


def store_problems(checks: dict, root: Path | None = None, verify_files: bool = False) -> list[str]:
  found = []
  for role, entry in stored_models().items():
    key = STORED_PREFIX + role
    if checks.get(key) != entry["sha256"]:
      found.append(f"{key}: manifest sha256 differs from prebuilt_check.json")
    elif verify_files and not _store_has(entry, root):
      found.append(f"{key}: {entry['file']} missing or corrupt in the model store")
  return found


def _store_has(entry: dict, root: Path | None) -> bool:
  from iqpilot.talos.iqmodeld import shipped_models
  return shipped_models.is_present(entry, root, full=True)


def problems(checks: dict) -> list[str]:
  found = []
  for rel in shipped_models():
    path = BASEDIR / rel
    if not path.is_file() or path.stat().st_size == 0:
      found.append(f"{rel}: missing")
    elif path.read_bytes()[:len(LFS_POINTER)] == LFS_POINTER:
      found.append(f"{rel}: unresolved LFS pointer")
    elif checks.get(rel) != file_sha256(path):
      found.append(f"{rel}: sha256 differs from prebuilt_check.json")
  return found


def write_checks() -> None:
  checks = {rel: file_sha256(BASEDIR / rel) for rel in shipped_models()}
  checks.update({STORED_PREFIX + role: entry["sha256"] for role, entry in stored_models().items()})
  CHECK_PATH.write_text(json.dumps(checks, indent=2) + "\n")


if __name__ == '__main__':
  if (sys.argv[1] if len(sys.argv) > 1 else 'verify') == 'write':
    write_checks()
    sys.exit(0)
  checks = json.loads(CHECK_PATH.read_text()) if CHECK_PATH.is_file() else {}
  bad = problems(checks) + store_problems(checks, verify_files='--store' in sys.argv)
  for line in bad:
    print(f"STALE {line}")
  print("OK shipped models" if not bad else f"STALE {len(bad)} shipped model files")
  print(f"GUARD-END prebuilt_models checked={len(shipped_models())}")
