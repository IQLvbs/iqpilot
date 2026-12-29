#!/usr/bin/env python3
import csv
import importlib.util
import sys
from importlib import metadata
from pathlib import Path

PREBUILT = Path(__file__).resolve().parents[2].joinpath("prebuilt").is_file()
PACKAGES = ("iqdbc", "msgq", "panda", "pycapnp", "raylib-nanobind", *(() if PREBUILT else ("meowgrad",)))
IMPORT_NAME = {"pycapnp": "capnp", "raylib-nanobind": "raylib_nb"}
REQUIRED_DATA = {"iqdbc": ("car/car.capnp", "car/rlog.capnp", "car/include/c++.capnp")}


def _verify_import(name):
  imp = IMPORT_NAME.get(name, name)
  spec = importlib.util.find_spec(imp)
  if spec is None or spec.origin is None:
    return [f"{name}: not installed"]
  base = Path(spec.origin).parent
  return [f"{name}: {rel}" for rel in REQUIRED_DATA.get(imp, ()) if not (base / rel).is_file()]


missing = []
for name in PACKAGES:
  missing.extend(_verify_import(name))
  try:
    dist = metadata.distribution(name)
  except metadata.PackageNotFoundError:
    continue
  record = dist.read_text("RECORD")
  if not record:
    missing.append(f"{name}: no RECORD")
    continue
  base = Path(str(dist._path)).parent
  for row in csv.reader(record.splitlines()):
    if not row or row[0].endswith((".pyc", "/")):
      continue
    if not (base / row[0]).exists():
      missing.append(f"{name}: {row[0]}")

if missing:
  print("\n".join(missing[:20]), file=sys.stderr)
  print(f"runtime packages damaged: {len(missing)} missing files", file=sys.stderr)
  sys.exit(1)
