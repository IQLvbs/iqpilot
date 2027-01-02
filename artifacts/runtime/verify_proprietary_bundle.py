#!/usr/bin/env python3
import argparse
import hashlib
import json
import os
import stat
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path


def parse_args() -> argparse.Namespace:
  p = argparse.ArgumentParser(description="Verify IQ Pilot proprietary bundle manifest")
  p.add_argument("bundle_root", nargs="+", help="Bundle directories containing manifest.json")
  p.add_argument("--apply-modes", action="store_true", help="Restore each manifest entry's mode before verifying")
  p.add_argument("--report", action="store_true", help="Print one OK/FAILED line per bundle instead of a single verdict")
  return p.parse_args()


def sha256(path: Path) -> str:
  h = hashlib.sha256()
  with path.open("rb") as f:
    while True:
      b = f.read(1024 * 1024)
      if not b:
        break
      h.update(b)
  return h.hexdigest()


def verify_one(root: Path, apply_modes: bool) -> list[str]:
  manifest_path = root / "manifest.json"
  if not manifest_path.exists():
    raise SystemExit(f"manifest not found: {manifest_path}")

  manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
  failures: list[str] = []

  if apply_modes:
    for rel, meta in manifest.items():
      if rel in {"signatures", "runtime"} or not isinstance(meta, dict) or "mode" not in meta:
        continue
      path = root / rel
      if path.exists():
        os.chmod(path, int(meta["mode"]))

  for rel, meta in manifest.items():
    if rel in {"signatures", "runtime", "bundle_version"} or not isinstance(meta, dict):
      continue
    f = root / rel
    if not f.exists():
      failures.append(f"missing: {rel}")
      continue

    got = sha256(f)
    exp = str(meta["sha256"])
    if got != exp:
      failures.append(f"sha256 mismatch: {rel}")

    got_size = f.stat().st_size
    exp_size = int(meta["size"])
    if got_size != exp_size:
      failures.append(f"size mismatch: {rel} ({got_size} != {exp_size})")

    if "mode" in meta:
      got_mode = stat.S_IMODE(f.stat().st_mode)
      exp_mode = int(meta["mode"])
      if got_mode != exp_mode:
        failures.append(f"mode mismatch: {rel} ({got_mode:o} != {exp_mode:o})")

  return failures


def main() -> None:
  args = parse_args()
  roots = [Path(r).resolve() for r in args.bundle_root]

  if len(roots) > 1:
    with ThreadPoolExecutor(max_workers=min(len(roots), (os.cpu_count() or 1))) as pool:
      results = list(zip(roots, pool.map(lambda r: verify_one(r, args.apply_modes), roots), strict=True))
  else:
    results = [(root, verify_one(root, args.apply_modes)) for root in roots]

  if args.report:
    for root, failures in results:
      print(f"{'FAILED' if failures else 'OK'} {root}")
    raise SystemExit(1 if any(f for _, f in results) else 0)

  failures = [x for _, fs in results for x in fs]
  if failures:
    print("FAILED")
    for x in failures:
      print(x)
    raise SystemExit(1)

  print("OK")


if __name__ == "__main__":
  main()
